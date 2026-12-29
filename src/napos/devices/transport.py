"""Send bytes to a printer: through the Windows spooler, or to a device file on Linux.

Stop waiting at the job's deadline and withdraw pending output. If Windows cannot
confirm withdrawal, tell the caller that the job may still run.
"""

from __future__ import annotations

import errno
import os
import select
import sys
import threading
from pathlib import Path
from time import monotonic, sleep
from typing import Protocol

from .base import DeviceError

SEND_WAIT = 4.0  # seconds for a job to leave, under the 5 the screen waits for a receipt
LOOK_EVERY = 0.05  # seconds between looks at a job in the queue


class Transport(Protocol):
    def send(self, data: bytes, *, deadline: float | None = None) -> None:
        """Send the bytes before the monotonic deadline, or raise DeviceError."""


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


class DeviceFile:
    """A printer that Linux shows as a file, such as /dev/usb/lp0. The user needs the right to write to it."""

    def __init__(self, path: str, wait: float = SEND_WAIT) -> None:
        self.path = path
        self._wait = wait
        self._one_at_a_time = threading.Lock()

    def send(self, data: bytes, *, deadline: float | None = None) -> None:
        deadline = _send_by(self._wait, deadline)
        if not self._one_at_a_time.acquire(timeout=_time_left(deadline)):
            raise DeviceError("The printer is busy.", code="printer_busy")
        try:
            _time_left(deadline)
            try:
                # Never made if missing. Nonblocking writes let us close and cancel a pending USB transfer.
                number = os.open(self.path, os.O_WRONLY | os.O_APPEND | getattr(os, "O_NONBLOCK", 0))
            except OSError as error:
                raise _open_error(self.path, error) from error
            try:
                if data:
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

    _spooler = ctypes.WinDLL("winspool.drv", use_last_error=True)
    _spooler.OpenPrinterW.argtypes = [wintypes.LPWSTR, ctypes.POINTER(wintypes.HANDLE), ctypes.c_void_p]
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

    _INVALID_PARAMETER = 87  # ERROR_INVALID_PARAMETER, returned for a job ID that has left the queue
    _INSUFFICIENT_BUFFER = 122  # ERROR_INSUFFICIENT_BUFFER
    _DELETE_JOB = 5  # JOB_CONTROL_DELETE
    _PRINTED = 0x80  # JOB_STATUS_PRINTED: done, on a queue that keeps finished jobs
    # paused, error, deleting, offline, out of paper, deleted, blocked, needs a person
    _FAILED = 0x1 | 0x2 | 0x4 | 0x20 | 0x40 | 0x100 | 0x200 | 0x400

    class WindowsQueue:
        """A printer installed in Windows, sent its own bytes, past the driver (the RAW data type)."""

        def __init__(self, name: str, wait: float = SEND_WAIT) -> None:
            self.name = name
            self._wait = wait
            self._one_at_a_time = threading.Lock()

        def send(self, data: bytes, *, deadline: float | None = None) -> None:
            deadline = _send_by(self._wait, deadline)
            if not self._one_at_a_time.acquire(timeout=_time_left(deadline)):
                raise DeviceError("The printer is busy.", code="printer_busy")
            try:
                _time_left(deadline)
                handle = wintypes.HANDLE()
                if not _spooler.OpenPrinterW(self.name, ctypes.byref(handle), None):
                    raise DeviceError(f"Windows has no printer named {self.name}.", code="printer_missing")
                try:
                    job = self._submit(handle, data, deadline)
                    self._follow(handle, job, deadline)
                finally:
                    _spooler.ClosePrinter(handle)
            finally:
                self._one_at_a_time.release()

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
                    if status & _FAILED:
                        raise DeviceError(
                            "The printer did not take the job. Check power and paper.", code="printer_failed"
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
                if ctypes.get_last_error() == _INVALID_PARAMETER:
                    return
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
        _spooler.EnumPrintersW(flags, None, 4, None, 0, ctypes.byref(needed), ctypes.byref(count))
        if not needed.value:
            return []
        buffer = ctypes.create_string_buffer(needed.value)
        if not _spooler.EnumPrintersW(flags, None, 4, buffer, needed, ctypes.byref(needed), ctypes.byref(count)):
            return []
        found = (_PrinterInfo * count.value).from_buffer(buffer)
        return sorted(str(printer.name) for printer in found)
    return _linux_printers(_DEV_DIR)
