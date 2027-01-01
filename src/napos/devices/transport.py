"""Send bytes to a printer: through the Windows spooler, a Linux device file, CUPS, or TCP/9100.

Stop waiting at the job's deadline and withdraw pending output. If delivery or
withdrawal cannot be confirmed, tell the caller that the job may still run.
"""

from __future__ import annotations

import errno
import ipaddress
import os
import re
import select
import socket
import stat
import subprocess
import sys
import threading
from contextlib import suppress
from pathlib import Path
from time import monotonic, sleep
from typing import Any, Protocol

from . import escpos
from .base import DeviceError, PrinterReadiness, readiness_error, readiness_from_error

SEND_WAIT = 4.0  # seconds for a job to leave, under the 5 the screen waits for a receipt
LOOK_EVERY = 0.05  # seconds between looks at a job in the queue
DEFAULT_TCP_PORT = 9100
DLE_EOT_TIMEOUT = 0.2  # seconds to wait for optional bidirectional ESC/POS status replies
_CUPS_DISCOVERY_WAIT = 2.0
_CUPS_CANCEL_WAIT = 1.0
_HOSTNAME_LABEL = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")
_NUMERIC_HOST_LABEL = re.compile(r"^(?:[0-9]+|0x[0-9a-f]+)$")
_CUPS_JOB_ID = re.compile(r"request id is\s+([A-Za-z0-9][A-Za-z0-9._@+-]*-\d+)(?=\s)")
_CUPS_QUEUE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@+-]*$")


class Transport(Protocol):
    def send(self, data: bytes, *, deadline: float | None = None) -> None:
        """Send the bytes before the monotonic deadline, or raise DeviceError."""

    def probe(self, *, deadline: float | None = None) -> PrinterReadiness:
        """Check printer readiness before the monotonic deadline without submitting a print job."""


def _time_left(deadline: float) -> float:
    left = deadline - monotonic()
    if left <= 0:
        raise DeviceError("The printer is not taking data.", code="printer_busy")
    return left


def _send_by(wait: float, deadline: float | None) -> float:
    limit = monotonic() + wait
    return limit if deadline is None else min(limit, deadline)


def _open_error(path: str, error: OSError) -> DeviceError:
    if isinstance(error, PermissionError) or error.errno == errno.EACCES:
        return DeviceError(
            f"Permission denied for printer at {path}. Check permissions or join the lp group.",
            code="printer_permission",
        )
    if isinstance(error, FileNotFoundError) or error.errno in (errno.ENOENT, errno.ENODEV):
        return DeviceError(
            f"The printer at {path} was not found. It may be unplugged.",
            code="printer_missing",
        )
    if error.errno == errno.EBUSY:
        return DeviceError(f"The printer at {path} is busy.", code="printer_busy")
    return DeviceError(f"The printer at {path} cannot be opened.", code="printer_failed")


def _open_readiness(path: str, error: OSError) -> PrinterReadiness:
    if isinstance(error, PermissionError) or error.errno == errno.EACCES:
        return PrinterReadiness(
            "permission_denied",
            f"Permission denied for printer at {path}. Check permissions or join the lp group.",
        )
    if isinstance(error, FileNotFoundError) or error.errno in (errno.ENOENT, errno.ENODEV):
        return PrinterReadiness("missing", f"The printer at {path} was not found. It may be unplugged.")
    if error.errno == errno.EBUSY:
        return PrinterReadiness("busy", f"The printer at {path} is busy.")
    return PrinterReadiness("offline", f"The printer at {path} cannot be opened.")


def _decode_usb_status(status: int) -> PrinterReadiness:
    """Decode Linux usblp LPGETSTATUS bitmask into a PrinterReadiness."""
    if status & 0x20:
        return PrinterReadiness("paper_out", "The printer is out of paper.")
    if status & 0x18 != 0x18:  # selected (0x10) and no error (0x08)
        return PrinterReadiness("offline", "Check the printer cover and connection.")
    return PrinterReadiness("ready")


def _read_usb_status(number: int) -> PrinterReadiness:
    """Read the Linux printer status byte when supported by the device."""
    if sys.platform != "linux":
        return PrinterReadiness("unknown")
    import fcntl
    from array import array

    status = array("i", [0])
    try:
        fcntl.ioctl(number, 0x060B, status, True)  # LPGETSTATUS
    except OSError as error:
        if error.errno in (errno.ENOTTY, errno.EINVAL, errno.ENOSYS, errno.EOPNOTSUPP):
            return PrinterReadiness("unknown")  # write-only adapters cannot report readiness
        return PrinterReadiness("offline", "Check the printer cover and connection.")
    return _decode_usb_status(status[0])


def _is_bidirectional(number: int) -> bool:
    """Return True when `number` refers to a non-regular file that may answer bidirectional reads."""
    if sys.platform == "win32":
        return False
    try:
        return not stat.S_ISREG(os.fstat(number).st_mode)
    except OSError:
        return False


def _query_dle_eot(
    number: int, *, deadline: float, drawer_sensor_open_high: bool | None = None
) -> PrinterReadiness | None:
    """Send DLE EOT 1..4 with a short bounded timeout; return None when unsupported or silent."""
    if sys.platform == "win32":
        return None
    end = min(deadline, monotonic() + DLE_EOT_TIMEOUT)
    replies: list[int] = []
    for query in escpos.STATUS_QUERIES:
        left = end - monotonic()
        if left <= 0:
            break
        try:
            if not select.select([], [number], [], left)[1]:
                break
            written = os.write(number, query)
            if written != len(query):
                break
            left = end - monotonic()
            if left <= 0:
                break
            if not select.select([number], [], [], left)[0]:
                break
            raw = os.read(number, 1)
        except OSError:
            break
        if not raw or not escpos.is_valid_status_byte(raw[0]):
            break
        replies.append(raw[0])
    if not replies:
        return None
    printer_byte = replies[0]
    offline_byte = replies[1] if len(replies) > 1 else None
    error_byte = replies[2] if len(replies) > 2 else None
    paper_byte = replies[3] if len(replies) > 3 else None
    return escpos.readiness_from_escpos(
        printer_byte,
        offline_byte,
        error_byte,
        paper_byte,
        drawer_sensor_open_high=drawer_sensor_open_high,
    )


def _merge_readiness(usb: PrinterReadiness, escpos_status: PrinterReadiness | None) -> PrinterReadiness:
    if escpos_status is None:
        return usb
    if escpos_status.state == "unknown":
        if usb.state in ("paper_out", "offline", "ready"):
            return PrinterReadiness(usb.state, usb.message, drawer_open=escpos_status.drawer_open)
        return escpos_status
    if escpos_status.state != "ready":
        if usb.state == "paper_out" and escpos_status.state == "offline":
            return PrinterReadiness(usb.state, usb.message, drawer_open=escpos_status.drawer_open)
        return escpos_status
    if usb.state in ("paper_out", "offline"):
        return PrinterReadiness(usb.state, usb.message, drawer_open=escpos_status.drawer_open)
    return escpos_status


class DeviceFile:
    """A printer that Linux shows as a file, such as /dev/usb/lp0. The user needs the right to write to it."""

    def __init__(
        self,
        path: str,
        wait: float = SEND_WAIT,
        *,
        drawer_sensor_open_high: bool | None = None,
    ) -> None:
        self.path = path
        self._wait = wait
        self._drawer_sensor_open_high = drawer_sensor_open_high
        self._one_at_a_time = threading.Lock()

    def _open_device(self, *, append: bool) -> tuple[int, bool]:
        nonblock = getattr(os, "O_NONBLOCK", 0)
        extra = (os.O_APPEND if append else 0) | nonblock
        try:
            return os.open(self.path, os.O_RDWR | extra), True
        except OSError as error:
            if error.errno not in (errno.EACCES, errno.EPERM, errno.EROFS, errno.EINVAL):
                raise
            return os.open(self.path, os.O_WRONLY | extra), False

    def _probe_fd(self, number: int, *, can_read: bool, deadline: float) -> PrinterReadiness:
        usb = _read_usb_status(number)
        escpos_status = (
            _query_dle_eot(number, deadline=deadline, drawer_sensor_open_high=self._drawer_sensor_open_high)
            if can_read and _is_bidirectional(number)
            else None
        )
        return _merge_readiness(usb, escpos_status)

    def probe(self, *, deadline: float | None = None) -> PrinterReadiness:
        deadline = _send_by(self._wait, deadline)
        left = deadline - monotonic()
        if left <= 0 or not self._one_at_a_time.acquire(timeout=left):
            return PrinterReadiness("busy", "The printer is busy.")
        try:
            if monotonic() >= deadline:
                return PrinterReadiness("busy", "The printer is busy.")
            try:
                number, can_read = self._open_device(append=False)
            except OSError as error:
                return _open_readiness(self.path, error)
            try:
                return self._probe_fd(number, can_read=can_read, deadline=deadline)
            finally:
                os.close(number)
        finally:
            self._one_at_a_time.release()

    def send(self, data: bytes, *, deadline: float | None = None) -> None:
        deadline = _send_by(self._wait, deadline)
        if not self._one_at_a_time.acquire(timeout=_time_left(deadline)):
            raise DeviceError("The printer is busy.", code="printer_busy")
        try:
            _time_left(deadline)
            try:
                # Never made if missing. Nonblocking writes let us close and cancel a pending USB transfer.
                number, can_read = self._open_device(append=True)
            except OSError as error:
                raise _open_error(self.path, error) from error
            try:
                if data:
                    problem = readiness_error(self._probe_fd(number, can_read=can_read, deadline=deadline))
                    if problem is not None:
                        raise problem
                    self._write(number, data, deadline)
            except OSError as error:
                raise DeviceError("The printer stopped taking data.", code="printer_failed") from error
            finally:
                os.close(number)
        finally:
            self._one_at_a_time.release()

    def _write(self, number: int, data: bytes, deadline: float) -> None:
        # usblp_release kills outstanding transfers. After the last data write, wait for
        # usblp_wtest to confirm it finished. A zero-length write checks for an outstanding
        # transfer without submitting another, even if poll woke for paper-out.
        submitted = False
        try:
            while True:
                left = _time_left(deadline)
                if sys.platform != "win32" and not select.select([], [number], [], left)[1]:
                    raise DeviceError("The printer is not taking data.", code="printer_busy")
                _time_left(deadline)
                try:
                    written = os.write(number, data)
                except BlockingIOError:
                    sleep(min(LOOK_EVERY, _time_left(deadline)))
                    continue
                if not data:
                    return
                if not written:
                    raise DeviceError("The printer stopped taking data.", code="printer_failed")
                data = data[written:]
                submitted = True
        except (DeviceError, OSError) as error:
            if submitted:
                raise DeviceError(
                    "The printer did not confirm delivery. Check the printer before retrying.",
                    code="printer_status_unknown",
                ) from error
            raise


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    class _DocInfo(ctypes.Structure):
        _fields_ = [("name", wintypes.LPWSTR), ("output", wintypes.LPWSTR), ("datatype", wintypes.LPWSTR)]

    class _JobInfo(ctypes.Structure):  # JOB_INFO_1W, as far as its status
        _fields_ = [
            ("job", wintypes.DWORD),
            ("printer", wintypes.LPWSTR),
            ("machine", wintypes.LPWSTR),
            ("user", wintypes.LPWSTR),
            ("document", wintypes.LPWSTR),
            ("datatype", wintypes.LPWSTR),
            ("status_text", wintypes.LPWSTR),
            ("status", wintypes.DWORD),
        ]

    class _PrinterInfo(ctypes.Structure):  # PRINTER_INFO_4W
        _fields_ = [("name", wintypes.LPWSTR), ("server", wintypes.LPWSTR), ("attributes", wintypes.DWORD)]

    class _PrinterInfo2(ctypes.Structure):  # PRINTER_INFO_2W
        _fields_ = [
            ("server", wintypes.LPWSTR),
            ("name", wintypes.LPWSTR),
            ("share", wintypes.LPWSTR),
            ("port", wintypes.LPWSTR),
            ("driver", wintypes.LPWSTR),
            ("comment", wintypes.LPWSTR),
            ("location", wintypes.LPWSTR),
            ("devmode", ctypes.c_void_p),
            ("sep_file", wintypes.LPWSTR),
            ("print_processor", wintypes.LPWSTR),
            ("datatype", wintypes.LPWSTR),
            ("parameters", wintypes.LPWSTR),
            ("security_descriptor", ctypes.c_void_p),
            ("attributes", wintypes.DWORD),
            ("priority", wintypes.DWORD),
            ("default_priority", wintypes.DWORD),
            ("start_time", wintypes.DWORD),
            ("until_time", wintypes.DWORD),
            ("status", wintypes.DWORD),
            ("jobs", wintypes.DWORD),
            ("average_ppm", wintypes.DWORD),
        ]

    _spooler = ctypes.WinDLL("winspool.drv", use_last_error=True)
    _spooler.OpenPrinterW.argtypes = [wintypes.LPWSTR, ctypes.POINTER(wintypes.HANDLE), ctypes.c_void_p]
    _spooler.GetPrinterW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    _spooler.ClosePrinter.argtypes = [wintypes.HANDLE]
    _spooler.StartDocPrinterW.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(_DocInfo)]
    _spooler.StartDocPrinterW.restype = wintypes.DWORD
    _spooler.StartPagePrinter.argtypes = [wintypes.HANDLE]
    _spooler.EndPagePrinter.argtypes = [wintypes.HANDLE]
    _spooler.EndDocPrinter.argtypes = [wintypes.HANDLE]
    _spooler.WritePrinter.argtypes = [wintypes.HANDLE, ctypes.c_char_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    _spooler.GetJobW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    _spooler.SetJobW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
    _spooler.EnumPrintersW.argtypes = [
        wintypes.DWORD,
        wintypes.LPWSTR,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(wintypes.DWORD),
    ]

    _ACCESS_DENIED = 5  # ERROR_ACCESS_DENIED
    _INVALID_PARAMETER = 87  # ERROR_INVALID_PARAMETER, returned for a job ID that has left the queue
    _INSUFFICIENT_BUFFER = 122  # ERROR_INSUFFICIENT_BUFFER
    _RPC_SERVER_UNAVAILABLE = 1722  # RPC_S_SERVER_UNAVAILABLE
    _RPC_SERVER_TOO_BUSY = 1723  # RPC_S_SERVER_TOO_BUSY
    _INVALID_PRINTER_NAME = 1801  # ERROR_INVALID_PRINTER_NAME
    _DELETE_JOB = 5  # JOB_CONTROL_DELETE
    _PRINTED = 0x80  # JOB_STATUS_PRINTED: done, on a queue that keeps finished jobs
    # Paused, error, deleting, offline, out of paper, deleted, blocked or awaiting intervention.
    _INTERRUPTED = 0x1 | 0x2 | 0x4 | 0x20 | 0x40 | 0x100 | 0x200 | 0x400

    # GetPrinter level 2 (PRINTER_INFO_2W). Allow normal activity, warm-up, low toner and power saving.
    # Stop on faults (including server offline), work-offline, or any state we cannot interpret.
    _NORMAL_PRINTER_STATES = 0x100 | 0x200 | 0x400 | 0x2000 | 0x4000 | 0x8000 | 0x10000 | 0x20000 | 0x1000000
    _WORK_OFFLINE = 0x00000400  # PRINTER_ATTRIBUTE_WORK_OFFLINE
    _PRINTER_STATUS_PAUSED = 0x1
    _PRINTER_STATUS_ERROR = 0x2
    _PRINTER_STATUS_PAPER_JAM = 0x8
    _PRINTER_STATUS_PAPER_OUT = 0x10
    _PRINTER_STATUS_MANUAL_FEED = 0x20
    _PRINTER_STATUS_PAPER_PROBLEM = 0x40
    _PRINTER_STATUS_OFFLINE = 0x80
    _PRINTER_STATUS_NOT_AVAILABLE = 0x1000
    _PRINTER_STATUS_DOOR_OPEN = 0x400000
    _PRINTER_STATUS_SERVER_OFFLINE = 0x02000000

    def _windows_readiness(flags: int, attributes: int = 0) -> PrinterReadiness:
        if flags & _PRINTER_STATUS_DOOR_OPEN:
            return PrinterReadiness("cover_open", "The printer cover is open.")
        if flags & (_PRINTER_STATUS_PAPER_OUT | _PRINTER_STATUS_MANUAL_FEED):
            return PrinterReadiness("paper_out", "The printer is out of paper.")
        if flags & (_PRINTER_STATUS_PAPER_JAM | _PRINTER_STATUS_PAPER_PROBLEM):
            return PrinterReadiness("paper_out", "Check the printer paper.")
        if flags & _PRINTER_STATUS_PAUSED:
            return PrinterReadiness("offline", "The printer is paused.")
        if flags & (_PRINTER_STATUS_OFFLINE | _PRINTER_STATUS_SERVER_OFFLINE) or attributes & _WORK_OFFLINE:
            return PrinterReadiness("offline", "The printer is offline.")
        if flags & _PRINTER_STATUS_NOT_AVAILABLE:
            return PrinterReadiness("missing", "The printer is not available.")
        if flags & _PRINTER_STATUS_ERROR:
            return PrinterReadiness("offline", "The printer reported an error.")
        if flags & ~_NORMAL_PRINTER_STATES:
            return PrinterReadiness("offline", "Check the printer cover and connection.")
        return PrinterReadiness("ready")

    def _win_spooler_error(error: int, *, permission_message: str, fallback_message: str) -> DeviceError:
        if error in (_RPC_SERVER_UNAVAILABLE, _RPC_SERVER_TOO_BUSY):
            return DeviceError(
                "The Windows Print Spooler is not available. Check that the Print Spooler service is running.",
                code="printer_spooler_unavailable",
            )
        if error == _ACCESS_DENIED:
            return DeviceError(permission_message, code="printer_permission")
        return DeviceError(fallback_message, code="printer_failed")

    def _win_open_error(name: str, error: int) -> DeviceError:
        if error == _INVALID_PRINTER_NAME:
            return DeviceError(f"Windows has no printer named {name}.", code="printer_missing")
        return _win_spooler_error(
            error,
            permission_message=f"Permission denied for printer {name}. Check Windows printer permissions.",
            fallback_message=f"Windows could not open printer {name}.",
        )

    def _win_enum_error(error: int) -> DeviceError:
        return _win_spooler_error(
            error,
            permission_message="Permission denied listing Windows printers. Check Windows printer permissions.",
            fallback_message="Windows could not list printers.",
        )

    class WindowsQueue:
        """A printer installed in Windows, sent its own bytes, past the driver (the RAW data type)."""

        def __init__(self, name: str, wait: float = SEND_WAIT) -> None:
            self.name = name
            self._wait = wait
            self._one_at_a_time = threading.Lock()

        def probe(self, *, deadline: float | None = None) -> PrinterReadiness:
            deadline = _send_by(self._wait, deadline)
            left = deadline - monotonic()
            if left <= 0 or not self._one_at_a_time.acquire(timeout=left):
                return PrinterReadiness("busy", "The printer is busy.")
            try:
                if monotonic() >= deadline:
                    return PrinterReadiness("busy", "The printer is busy.")
                handle = wintypes.HANDLE()
                if not _spooler.OpenPrinterW(self.name, ctypes.byref(handle), None):
                    return readiness_from_error(_win_open_error(self.name, ctypes.get_last_error()))
                try:
                    status, attributes = self._printer_state(handle, deadline)
                    return _windows_readiness(status, attributes)
                except DeviceError as error:
                    return readiness_from_error(error)
                finally:
                    _spooler.ClosePrinter(handle)
            finally:
                self._one_at_a_time.release()

        def send(self, data: bytes, *, deadline: float | None = None) -> None:
            deadline = _send_by(self._wait, deadline)
            if not self._one_at_a_time.acquire(timeout=_time_left(deadline)):
                raise DeviceError("The printer is busy.", code="printer_busy")
            try:
                _time_left(deadline)
                handle = wintypes.HANDLE()
                if not _spooler.OpenPrinterW(self.name, ctypes.byref(handle), None):
                    raise _win_open_error(self.name, ctypes.get_last_error())
                try:
                    _time_left(deadline)
                    status, attributes = self._printer_state(handle, deadline)
                    problem = readiness_error(_windows_readiness(status, attributes))
                    if problem is not None:
                        raise problem
                    _time_left(deadline)
                    job = self._submit(handle, data, deadline)
                    self._follow(handle, job, deadline)
                finally:
                    _spooler.ClosePrinter(handle)
            finally:
                self._one_at_a_time.release()

        def _printer_state(self, handle: wintypes.HANDLE, deadline: float) -> tuple[int, int]:
            needed = wintypes.DWORD()
            buffer = None
            size = 0
            # GetPrinter with a zero-sized buffer reports the size. Retry if the info grows between calls.
            for _ in range(3):
                _time_left(deadline)
                if _spooler.GetPrinterW(handle, 2, buffer, size, ctypes.byref(needed)) and buffer is not None:
                    info = _PrinterInfo2.from_buffer(buffer)
                    return int(info.status), int(info.attributes)
                error = ctypes.get_last_error()
                if error != _INSUFFICIENT_BUFFER or needed.value < ctypes.sizeof(_PrinterInfo2) or needed.value <= size:
                    raise DeviceError("Windows could not check the printer.", code="printer_status")
                size = needed.value
                buffer = ctypes.create_string_buffer(size)
            raise DeviceError("Windows could not check the printer.", code="printer_status")

        def _submit(self, handle: wintypes.HANDLE, data: bytes, deadline: float) -> int:
            document = _DocInfo("Not Another POS", None, "RAW")
            _time_left(deadline)
            job: int = _spooler.StartDocPrinterW(handle, 1, ctypes.byref(document))
            if not job:
                raise DeviceError("Windows did not take the print job.", code="printer_failed")
            written = wintypes.DWORD()
            writing = False
            try:
                _time_left(deadline)
                if not _spooler.StartPagePrinter(handle):
                    raise DeviceError("Windows did not start the print job.", code="printer_failed")
                _time_left(deadline)
                writing = True
                if not _spooler.WritePrinter(handle, data, len(data), ctypes.byref(written)):
                    raise DeviceError("Windows did not take the print job.", code="printer_failed")
                _time_left(deadline)
                if written.value != len(data) or not _spooler.EndPagePrinter(handle):
                    raise DeviceError("Windows did not take the whole print job.", code="printer_failed")
                _time_left(deadline)
                if not _spooler.EndDocPrinter(handle):
                    raise DeviceError("Windows did not finish submitting the print job.", code="printer_failed")
            except DeviceError as error:
                self._cancel(handle, job)
                if writing:
                    raise DeviceError(
                        "Windows could not confirm submission. Check the printer and its queue before retrying.",
                        code="printer_status_unknown",
                    ) from error
                raise
            return job

        def _follow(self, handle: wintypes.HANDLE, job: int, deadline: float) -> None:
            """Wait until the job leaves the queue, or withdraw it."""
            try:
                while True:
                    # A final look after sleeping can see a job finish at the deadline.
                    status = self._status(handle, job)
                    if status is None or status & _PRINTED:
                        return
                    if status & _INTERRUPTED:
                        # A successful cancellation cannot retract bytes already delivered.
                        raise DeviceError(
                            "Delivery is unconfirmed. Check the printer and queue before retrying.",
                            code="printer_status_unknown",
                        )
                    sleep(min(LOOK_EVERY, _time_left(deadline)))
            except DeviceError as error:
                self._cancel(handle, job)
                if error.code == "printer_busy":
                    raise DeviceError(
                        "The printer did not confirm delivery. Check the printer and its queue before retrying.",
                        code="printer_status_unknown",
                    ) from error
                raise

        def _status(self, handle: wintypes.HANDLE, job: int) -> int | None:
            needed = wintypes.DWORD()
            buffer = None
            size = 0
            # GetJob with a zero-sized buffer reports the size. The job can leave or change
            # between calls, so check the error on both calls and retry on the next look if it grew.
            for _ in range(2):
                if _spooler.GetJobW(handle, job, 1, buffer, size, ctypes.byref(needed)) and buffer is not None:
                    return int(_JobInfo.from_buffer(buffer).status)
                error = ctypes.get_last_error()
                if error == _INVALID_PARAMETER:
                    return None  # known handle and level: the spooler no longer has this job ID
                if error != _INSUFFICIENT_BUFFER or needed.value < ctypes.sizeof(_JobInfo):
                    raise DeviceError("Windows could not check the print job.", code="printer_status_unknown")
                if buffer is None:
                    size = needed.value
                    buffer = ctypes.create_string_buffer(size)
            return 0  # the buffer size changed, so the job is still present

        def _cancel(self, handle: wintypes.HANDLE, job: int) -> None:
            if not _spooler.SetJobW(handle, job, 0, None, _DELETE_JOB):
                raise DeviceError(
                    "Windows could not confirm cancellation. The job may still run. Check the print queue.",
                    code="printer_cancel_unconfirmed",
                )


def _cups_env() -> dict[str, str]:
    env = dict(os.environ)
    env["LC_ALL"] = "C"
    return env


def _validate_host(host: str) -> tuple[str, bool]:
    """Validate an IPv4, IPv6, or DNS hostname and return (canonical_host, is_ipv6)."""
    if not host or any(ord(ch) < 0x20 or ch.isspace() for ch in host):
        raise ValueError("Enter a valid host or IP address.")
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        return str(addr), addr.version == 6
    lowered = host.lower()
    if len(lowered) > 253:
        raise ValueError("Printer host name is too long.")
    labels = lowered.split(".")
    if any(not _HOSTNAME_LABEL.match(label) for label in labels):
        raise ValueError("Enter a valid host or IP address.")
    if _NUMERIC_HOST_LABEL.match(labels[-1]):
        raise ValueError("Enter a valid host or IP address.")
    return lowered, False


def _validate_port(port_text: str) -> int:
    if not port_text or not port_text.isascii() or not port_text.isdigit():
        raise ValueError("Port must be a number from 1 to 65535.")
    port = int(port_text)
    if not (1 <= port <= 65535):
        raise ValueError("Port must be a number from 1 to 65535.")
    return port


def _split_host_port(authority: str) -> tuple[str, int, bool]:
    if not authority:
        raise ValueError("Type a printer address, such as 192.0.2.10 or 192.0.2.10:9100.")
    if any(ch in authority for ch in ("/", "\\", "?", "#", "@")) or any(
        ord(ch) < 0x20 or ch.isspace() for ch in authority
    ):
        raise ValueError("Enter only a host or IP address and optional port, such as 192.0.2.10:9100.")
    if authority.startswith("["):
        end = authority.find("]")
        if end < 0:
            raise ValueError("IPv6 address must end with ']'.")
        host_raw = authority[1:end]
        rest = authority[end + 1 :]
        if not rest:
            port = DEFAULT_TCP_PORT
        elif rest.startswith(":"):
            port = _validate_port(rest[1:])
        else:
            raise ValueError("Enter a valid IPv6 address and optional port, such as [::1]:9100.")
        host, is_ipv6 = _validate_host(host_raw)
        if not is_ipv6:
            raise ValueError("Brackets may only be used around an IPv6 address.")
        return host, port, True
    if authority.count(":") >= 2:
        host, is_ipv6 = _validate_host(authority)
        return host, DEFAULT_TCP_PORT, is_ipv6
    if ":" in authority:
        host_raw, port_text = authority.rsplit(":", 1)
        port = _validate_port(port_text)
    else:
        host_raw = authority
        port = DEFAULT_TCP_PORT
    host, is_ipv6 = _validate_host(host_raw)
    return host, port, is_ipv6


def normalize_tcp_printer(raw: str) -> str:
    """Validate a user-entered network printer address and normalize to tcp://<host>:<port>."""
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw):
        raise ValueError("Enter only a host or IP address and optional port, such as 192.0.2.10:9100.")
    cleaned = raw.strip()
    if not cleaned:
        raise ValueError("Type a printer address, such as 192.0.2.10 or 192.0.2.10:9100.")
    if "://" in cleaned:
        scheme, authority = cleaned.split("://", 1)
        if scheme.lower() != "tcp":
            raise ValueError("Network printer addresses must use tcp:// or a plain host and port.")
    else:
        authority = cleaned
    host, port, is_ipv6 = _split_host_port(authority)
    if is_ipv6:
        return f"tcp://[{host}]:{port}"
    return f"tcp://{host}:{port}"


def _parse_tcp_address(address: str) -> tuple[str, int]:
    if not address.lower().startswith("tcp://"):
        raise DeviceError(f"Invalid network printer address: {address}.", code="printer_invalid")
    try:
        host, port, _ = _split_host_port(address[6:])
    except ValueError as error:
        raise DeviceError(f"Invalid network printer address: {address}.", code="printer_invalid") from error
    return host, port


def _validate_cups_queue(queue: str) -> str:
    name = queue.removeprefix("cups:")
    if not name or not _CUPS_QUEUE_NAME.match(name):
        raise DeviceError(f"Invalid CUPS printer queue: {queue}.", code="printer_invalid")
    return name


def _cups_error(queue: str, stderr: str, *, fallback: str) -> DeviceError:
    lowered = stderr.lower()
    if any(token in lowered for token in ("permission denied", "forbidden", "unauthorized", "not authorized")):
        return DeviceError(
            f"Permission denied for CUPS printer {queue}. Check CUPS permissions.",
            code="printer_permission",
        )
    if any(token in lowered for token in ("unknown destination", "does not exist", "invalid destination")):
        return DeviceError(f"CUPS has no printer named {queue}.", code="printer_missing")
    if any(token in lowered for token in ("scheduler is not running", "cannot connect", "connection refused")):
        return DeviceError("The CUPS print service is not available.", code="printer_cups_unavailable")
    return DeviceError(fallback, code="printer_failed")


def _resolve_tcp(host: str, port: int, deadline: float) -> list[tuple[int, int, int, str, Any]]:
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        if addr.version == 6:
            return [(socket.AF_INET6, socket.SOCK_STREAM, 0, "", (str(addr), port, 0, 0))]
        return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", (str(addr), port))]

    left = deadline - monotonic()
    if left <= 0:
        raise TimeoutError("timed out")

    done = threading.Event()
    resolved: list[tuple[int, int, int, str, Any]] = []
    failure: list[BaseException] = []

    def lookup() -> None:
        try:
            resolved.extend(socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM))
        except BaseException as error:  # noqa: BLE001
            failure.append(error)
        finally:
            done.set()

    threading.Thread(target=lookup, name="napos-tcp-dns", daemon=True).start()
    if not done.wait(timeout=left):
        raise TimeoutError("timed out")
    if failure:
        raise failure[0]
    if not resolved:
        raise socket.gaierror(f"Could not resolve {host}")
    return resolved


def _connect_tcp(host: str, port: int, deadline: float) -> socket.socket:
    infos = _resolve_tcp(host, port, deadline)
    last_error: OSError | None = None
    for family, socktype, proto, _canonname, sockaddr in infos:
        left = deadline - monotonic()
        if left <= 0:
            raise TimeoutError("timed out") from last_error
        sock: socket.socket | None = None
        try:
            sock = socket.socket(family, socktype, proto)
            sock.settimeout(left)
            sock.connect(sockaddr)
            return sock
        except OSError as error:
            if sock is not None:
                with suppress(OSError):
                    sock.close()
            last_error = error
            if monotonic() >= deadline:
                raise TimeoutError("timed out") from error
    if last_error is not None:
        raise last_error
    raise OSError("Could not connect to printer.")


def _query_socket_dle_eot(sock: socket.socket, *, deadline: float) -> PrinterReadiness | None:
    """Send DLE EOT 1..4 over a TCP/9100 socket with a bounded timeout; return None when unsupported or silent."""
    end = min(deadline, monotonic() + DLE_EOT_TIMEOUT)
    replies: list[int] = []
    for query in escpos.STATUS_QUERIES:
        left = end - monotonic()
        if left <= 0:
            break
        try:
            view = memoryview(query)
            sent = 0
            while sent < len(view):
                left = end - monotonic()
                if left <= 0:
                    break
                sock.settimeout(left)
                written = sock.send(view[sent:])
                if written <= 0:
                    break
                sent += written
            if sent < len(view):
                break
            left = end - monotonic()
            if left <= 0:
                break
            sock.settimeout(left)
            raw = sock.recv(1)
        except (TimeoutError, OSError):
            break
        if not raw or not escpos.is_valid_status_byte(raw[0]):
            break
        replies.append(raw[0])
    if not replies:
        return None
    printer_byte = replies[0]
    offline_byte = replies[1] if len(replies) > 1 else None
    error_byte = replies[2] if len(replies) > 2 else None
    paper_byte = replies[3] if len(replies) > 3 else None
    return escpos.readiness_from_escpos(printer_byte, offline_byte, error_byte, paper_byte)


def _reconstruct_cups_stdout(drained_stdout: bytes, partial_stdout: bytes = b"") -> bytes:
    """Reconstruct complete `lp` stdout from pre-timeout and post-drain chunks."""
    if not partial_stdout:
        return drained_stdout
    if not drained_stdout:
        return partial_stdout
    if drained_stdout.startswith(partial_stdout):
        return drained_stdout
    return partial_stdout + drained_stdout


def _extract_cups_job_id(drained_stdout: bytes, partial_stdout: bytes = b"") -> str | None:
    """Extract a complete CUPS job ID from reconstructed `lp` stdout."""
    combined = _reconstruct_cups_stdout(drained_stdout, partial_stdout)
    if not combined:
        return None
    match = _CUPS_JOB_ID.search(combined.decode("utf-8", errors="replace"))
    return match.group(1) if match else None


def _parse_cups_completed_alerts(stdout: str, job_id: str) -> set[str] | None:
    """Return lowercased `Alerts:` tokens for `job_id` from `lpstat -W completed -l -o` output, or None if absent."""
    found = False
    in_job = False
    alerts: set[str] = set()
    for line in stdout.splitlines():
        if not line.strip():
            continue
        if not line[0].isspace():
            parts = line.split()
            in_job = bool(parts) and parts[0] == job_id
            if in_job:
                found = True
        elif in_job:
            stripped = line.strip()
            if stripped.lower().startswith("alerts:"):
                alerts.update(stripped.split(":", 1)[1].lower().split())
    return alerts if found else None


class Tcp9100Transport:
    """A network ESC/POS printer listening on raw TCP (usually port 9100)."""

    def __init__(self, address: str, wait: float = SEND_WAIT) -> None:
        self.address = address
        self._wait = wait
        self._one_at_a_time = threading.Lock()

    def probe(self, *, deadline: float | None = None) -> PrinterReadiness:
        deadline = _send_by(self._wait, deadline)
        left = deadline - monotonic()
        if left <= 0 or not self._one_at_a_time.acquire(timeout=left):
            return PrinterReadiness("busy", "The printer is busy.")
        try:
            try:
                host, port = _parse_tcp_address(self.address)
            except DeviceError as error:
                return readiness_from_error(error)
            if monotonic() >= deadline:
                return PrinterReadiness("busy", "The printer is busy.")
            try:
                sock = _connect_tcp(host, port, deadline)
            except socket.gaierror:
                return PrinterReadiness("offline", f"Could not find network printer {host}.")
            except ConnectionRefusedError:
                return PrinterReadiness("offline", f"The printer at {self.address} refused the connection.")
            except TimeoutError:
                return PrinterReadiness("offline", f"The printer at {self.address} did not answer.")
            except OSError:
                return PrinterReadiness("offline", f"Could not reach printer at {self.address}.")
            try:
                with suppress(OSError):
                    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                readiness = _query_socket_dle_eot(sock, deadline=deadline)
            finally:
                with suppress(OSError):
                    sock.close()
            return readiness if readiness is not None else PrinterReadiness("unknown")
        finally:
            self._one_at_a_time.release()

    def send(self, data: bytes, *, deadline: float | None = None) -> None:
        deadline = _send_by(self._wait, deadline)
        if not self._one_at_a_time.acquire(timeout=_time_left(deadline)):
            raise DeviceError("The printer is busy.", code="printer_busy")
        try:
            host, port = _parse_tcp_address(self.address)
            _time_left(deadline)
            try:
                sock = _connect_tcp(host, port, deadline)
            except socket.gaierror as error:
                raise DeviceError(f"Could not find network printer {host}.", code="printer_dns") from error
            except ConnectionRefusedError as error:
                raise DeviceError(
                    f"The printer at {self.address} refused the connection.", code="printer_refused"
                ) from error
            except TimeoutError as error:
                raise DeviceError(f"The printer at {self.address} did not answer.", code="printer_timeout") from error
            except OSError as error:
                raise DeviceError(f"Could not reach printer at {self.address}.", code="printer_unreachable") from error

            submitted = False
            try:
                with suppress(OSError):
                    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                view = memoryview(data)
                sent = 0
                while sent < len(view):
                    sock.settimeout(_time_left(deadline))
                    written = sock.send(view[sent:])
                    if written <= 0:
                        raise DeviceError("The printer stopped taking data.", code="printer_failed")
                    sent += written
                    submitted = True
                if data:
                    readiness = _query_socket_dle_eot(sock, deadline=deadline)
                    sock.settimeout(_time_left(deadline))
                    sock.shutdown(socket.SHUT_WR)
                    if readiness is None or readiness.state != "ready":
                        raise DeviceError(
                            "The printer did not confirm delivery. Check the printer before retrying.",
                            code="printer_status_unknown",
                        )
            except (DeviceError, TimeoutError, OSError) as error:
                if submitted:
                    if isinstance(error, DeviceError) and error.code == "printer_status_unknown":
                        raise
                    raise DeviceError(
                        "The printer did not confirm delivery. Check the printer before retrying.",
                        code="printer_status_unknown",
                    ) from error
                if isinstance(error, DeviceError):
                    raise
                if isinstance(error, TimeoutError):
                    raise DeviceError(
                        f"The printer at {self.address} did not answer.", code="printer_timeout"
                    ) from error
                raise DeviceError("The printer stopped taking data.", code="printer_failed") from error
            finally:
                with suppress(OSError):
                    remaining = deadline - monotonic()
                    if remaining > 0:
                        sock.settimeout(remaining)
                with suppress(OSError):
                    sock.close()
        finally:
            self._one_at_a_time.release()


class CupsQueue:
    """A Linux CUPS print queue, sent raw ESC/POS bytes via `lp -d <queue> -o raw`."""

    def __init__(self, queue: str, wait: float = SEND_WAIT) -> None:
        self.queue = queue.removeprefix("cups:")
        self.name = f"cups:{self.queue}"
        self._wait = wait
        self._one_at_a_time = threading.Lock()

    def probe(self, *, deadline: float | None = None) -> PrinterReadiness:
        deadline = _send_by(self._wait, deadline)
        left = deadline - monotonic()
        if left <= 0 or not self._one_at_a_time.acquire(timeout=left):
            return PrinterReadiness("busy", "The printer is busy.")
        try:
            if monotonic() >= deadline:
                return PrinterReadiness("busy", "The printer is busy.")
            try:
                queue = _validate_cups_queue(self.queue)
                self._check_queue(queue, deadline)
            except DeviceError as error:
                return readiness_from_error(error)
            return PrinterReadiness("ready")
        finally:
            self._one_at_a_time.release()

    def send(self, data: bytes, *, deadline: float | None = None) -> None:
        deadline = _send_by(self._wait, deadline)
        if not self._one_at_a_time.acquire(timeout=_time_left(deadline)):
            raise DeviceError("The printer is busy.", code="printer_busy")
        try:
            queue = _validate_cups_queue(self.queue)
            self._check_queue(queue, deadline)
            if not data:
                return
            job_id = self._submit(queue, data, deadline)
            self._follow(queue, job_id, deadline)
        finally:
            self._one_at_a_time.release()

    def _run_lpstat(self, queue: str, args: list[str], deadline: float) -> subprocess.CompletedProcess[str]:
        try:
            result = subprocess.run(
                args,
                capture_output=True,
                text=True,
                timeout=_time_left(deadline),
                check=False,
                env=_cups_env(),
            )
        except FileNotFoundError as error:
            raise DeviceError(
                "CUPS printing tools (lpstat) are not installed.", code="printer_cups_unavailable"
            ) from error
        except PermissionError as error:
            raise DeviceError(
                f"Permission denied for CUPS printer {queue}. Check CUPS permissions.", code="printer_permission"
            ) from error
        except subprocess.TimeoutExpired as error:
            raise DeviceError(f"CUPS did not answer for printer {queue}.", code="printer_busy") from error
        except OSError as error:
            raise DeviceError(f"CUPS could not check printer {queue}.", code="printer_failed") from error

        if result.returncode != 0:
            raise _cups_error(queue, result.stderr, fallback=f"CUPS could not check printer {queue}.")
        return result

    def _check_queue(self, queue: str, deadline: float) -> None:
        printer_state = self._run_lpstat(queue, ["lpstat", "-p", queue], deadline)
        if "disabled since" in printer_state.stdout.lower():
            raise DeviceError(f"CUPS printer {queue} is disabled.", code="printer_offline")
        accept_state = self._run_lpstat(queue, ["lpstat", "-a", queue], deadline)
        accept_out = accept_state.stdout.lower()
        if "not accepting requests" in accept_out:
            raise DeviceError(f"CUPS printer {queue} is not accepting jobs.", code="printer_offline")
        if "accepting requests" not in accept_out:
            raise DeviceError(
                f"CUPS could not confirm whether printer {queue} is accepting jobs.", code="printer_failed"
            )

    def _submit(self, queue: str, data: bytes, deadline: float) -> str:
        try:
            proc = subprocess.Popen(
                ["lp", "-d", queue, "-o", "raw"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=_cups_env(),
            )
        except FileNotFoundError as error:
            raise DeviceError("CUPS printing tools (lp) are not installed.", code="printer_cups_unavailable") from error
        except PermissionError as error:
            raise DeviceError(
                f"Permission denied for CUPS printer {queue}. Check CUPS permissions.", code="printer_permission"
            ) from error
        except OSError as error:
            raise DeviceError(f"CUPS could not start a print job for {queue}.", code="printer_failed") from error

        try:
            stdout_bytes, stderr_bytes = proc.communicate(input=data, timeout=_time_left(deadline))
        except (subprocess.TimeoutExpired, DeviceError, OSError) as error:
            partial_stdout = b""
            if isinstance(error, subprocess.TimeoutExpired) and error.stdout:
                partial_stdout = (
                    error.stdout if isinstance(error.stdout, bytes) else error.stdout.encode("utf-8", errors="replace")
                )
            proc.kill()
            drained_stdout = b""
            with suppress(subprocess.TimeoutExpired, OSError):
                drained_out, _ = proc.communicate(timeout=_CUPS_CANCEL_WAIT)
                if drained_out:
                    drained_stdout = drained_out
            job_id = _extract_cups_job_id(drained_stdout, partial_stdout)
            if job_id is not None:
                self._cancel(job_id)
            raise DeviceError(
                "The printer did not confirm delivery. Check the printer and its CUPS queue before retrying.",
                code="printer_status_unknown",
            ) from error

        stderr = stderr_bytes.decode("utf-8", errors="replace")
        if proc.returncode != 0:
            raise _cups_error(queue, stderr, fallback=f"CUPS did not take the print job for {queue}.")
        job_id = _extract_cups_job_id(stdout_bytes)
        if job_id is None:
            raise DeviceError(
                "CUPS accepted the print job without a job ID. Check the printer and its CUPS queue before retrying.",
                code="printer_status_unknown",
            )
        return job_id

    def _follow(self, queue: str, job_id: str, deadline: float) -> None:
        """Wait until the submitted job leaves the CUPS queue and confirm completed status, or cancel it."""
        try:
            while True:
                result = subprocess.run(
                    ["lpstat", "-o", queue],
                    capture_output=True,
                    text=True,
                    timeout=_time_left(deadline),
                    check=False,
                    env=_cups_env(),
                )
                if result.returncode != 0:
                    raise DeviceError(
                        "CUPS could not check the print job. Check the printer and queue before retrying.",
                        code="printer_status_unknown",
                    )
                active_jobs = {line.split()[0] for line in result.stdout.splitlines() if line.split()}
                if job_id not in active_jobs:
                    break
                sleep(min(LOOK_EVERY, _time_left(deadline)))
        except (subprocess.TimeoutExpired, DeviceError, OSError) as error:
            self._cancel(job_id)
            raise DeviceError(
                "The printer did not confirm delivery. Check the printer and its CUPS queue before retrying.",
                code="printer_status_unknown",
            ) from error
        self._confirm_completed(queue, job_id, deadline)

    def _confirm_completed(self, queue: str, job_id: str, deadline: float) -> None:
        try:
            result = subprocess.run(
                ["lpstat", "-W", "completed", "-l", "-o", queue],
                capture_output=True,
                text=True,
                timeout=_time_left(deadline),
                check=False,
                env=_cups_env(),
            )
        except (subprocess.TimeoutExpired, DeviceError, OSError) as error:
            raise DeviceError(
                "CUPS did not confirm job completion. Check the printer and its CUPS queue before retrying.",
                code="printer_status_unknown",
            ) from error
        if result.returncode != 0:
            raise DeviceError(
                "CUPS did not confirm job completion. Check the printer and its CUPS queue before retrying.",
                code="printer_status_unknown",
            )
        alerts = _parse_cups_completed_alerts(result.stdout, job_id)
        if (
            alerts is None
            or "job-completed-successfully" not in alerts
            or any(bad in token for token in alerts for bad in ("cancel", "abort", "error"))
        ):
            raise DeviceError(
                "CUPS did not confirm job completion. Check the printer and its CUPS queue before retrying.",
                code="printer_status_unknown",
            )

    def _cancel(self, job_id: str) -> None:
        with suppress(OSError, subprocess.TimeoutExpired):
            subprocess.run(
                ["cancel", job_id],
                capture_output=True,
                text=True,
                timeout=_CUPS_CANCEL_WAIT,
                check=False,
                env=_cups_env(),
            )


def transport_for(name: str) -> Transport:
    if name.lower().startswith("tcp://"):
        return Tcp9100Transport(name)
    if sys.platform == "win32":
        return WindowsQueue(name)
    if name.startswith("cups:"):
        return CupsQueue(name)
    return DeviceFile(name)


_DEV_DIR = Path("/dev")


def _cups_printers() -> list[str]:
    try:
        result = subprocess.run(
            ["lpstat", "-p"],
            capture_output=True,
            text=True,
            timeout=_CUPS_DISCOVERY_WAIT,
            check=False,
            env=_cups_env(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if result.returncode != 0:
        return []
    found: set[str] = set()
    for line in result.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0] == "printer" and _CUPS_QUEUE_NAME.match(parts[1]):
            found.add(f"cups:{parts[1]}")
    return sorted(found)


def _linux_printers(dev_dir: Path) -> list[str]:
    usb_dir = dev_dir / "usb"
    found: set[str] = set()
    targets: set[str] = set()
    try:
        with os.scandir(usb_dir) as entries:
            for entry in entries:
                try:
                    if not entry.name.startswith("lp") or entry.is_symlink() or entry.is_dir(follow_symlinks=False):
                        continue
                except OSError:
                    continue
                found.add(entry.path)
                targets.add(os.path.realpath(entry.path))
    except OSError:
        return []
    if not targets:
        return []
    for directory in (dev_dir, usb_dir):
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    try:
                        if not entry.is_symlink():
                            continue
                    except OSError:
                        continue
                    if os.path.realpath(entry.path) in targets:
                        found.add(entry.path)
        except OSError:
            continue
    return sorted(found)


def list_printers() -> list[str]:
    """What this computer could send a receipt to."""
    if sys.platform == "win32":
        flags = 2 | 4  # PRINTER_ENUM_LOCAL and PRINTER_ENUM_CONNECTIONS
        needed, count = wintypes.DWORD(), wintypes.DWORD()
        ok = _spooler.EnumPrintersW(flags, None, 4, None, 0, ctypes.byref(needed), ctypes.byref(count))
        if ok:
            if not needed.value:
                return []
        else:
            error = ctypes.get_last_error()
            if error != _INSUFFICIENT_BUFFER or not needed.value:
                raise _win_enum_error(error)
        retried = False
        while True:
            size = needed.value
            buffer = ctypes.create_string_buffer(size)
            if _spooler.EnumPrintersW(flags, None, 4, buffer, size, ctypes.byref(needed), ctypes.byref(count)):
                found = (_PrinterInfo * count.value).from_buffer(buffer)
                return sorted(str(printer.name) for printer in found)
            error = ctypes.get_last_error()
            if not retried and error == _INSUFFICIENT_BUFFER and needed.value > size:
                retried = True
                continue
            raise _win_enum_error(error)
    return sorted([*_linux_printers(_DEV_DIR), *_cups_printers()])
