"""Send bytes to a printer: through the Windows spooler, or to a device file on Linux.

Stop waiting at the job's deadline and withdraw pending output. If Windows cannot
confirm withdrawal, tell the caller that the job may still run.
"""

from __future__ import annotations

import errno
import os
import select
import stat
import sys
import threading
from pathlib import Path
from time import monotonic, sleep
from typing import Protocol

from . import escpos
from .base import DeviceError, PrinterReadiness, readiness_error, readiness_from_error

SEND_WAIT = 4.0  # seconds for a job to leave, under the 5 the screen waits for a receipt
LOOK_EVERY = 0.05  # seconds between looks at a job in the queue
DLE_EOT_TIMEOUT = 0.2  # seconds to wait for optional bidirectional ESC/POS status replies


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


def transport_for(name: str) -> Transport:
    if sys.platform == "win32":
        return WindowsQueue(name)
    return DeviceFile(name)


_DEV_DIR = Path("/dev")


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
    return _linux_printers(_DEV_DIR)
