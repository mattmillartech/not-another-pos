"""Send bytes to a printer: through the Windows spooler, or to a device file on Linux.

A job that cannot go out now is taken back, so that no receipt prints and no drawer
opens later on, when somebody fixes the printer.
"""

from __future__ import annotations

import glob
import os
import select
import sys
import threading
from time import monotonic, sleep
from typing import Protocol

from .base import DeviceError

SEND_WAIT = 4.0  # seconds for a job to leave, under the 5 the screen waits for a receipt
LOOK_EVERY = 0.05  # seconds between looks at a job in the queue


class Transport(Protocol):
    def send(self, data: bytes) -> None:
        """Send all of `data`, or raise DeviceError and leave nothing waiting."""


class DeviceFile:
    """A printer that Linux shows as a file, such as /dev/usb/lp0. The user needs the right to write to it."""

    def __init__(self, path: str, wait: float = SEND_WAIT) -> None:
        self.path = path
        self._wait = wait
        self._one_at_a_time = threading.Lock()

    def send(self, data: bytes) -> None:
        with self._one_at_a_time:
            try:
                # Never made if it is missing, and never waited on forever if the printer takes nothing.
                number = os.open(self.path, os.O_WRONLY | os.O_APPEND | getattr(os, "O_NONBLOCK", 0))
            except OSError as error:
                raise DeviceError(f"The printer at {self.path} cannot be opened.", code="printer_missing") from error
            try:
                self._write(number, data)
            except OSError as error:
                raise DeviceError("The printer stopped taking data.", code="printer_failed") from error
            finally:
                os.close(number)

    def _write(self, number: int, data: bytes) -> None:
        deadline = monotonic() + self._wait
        while data:
            left = deadline - monotonic()
            if left <= 0 or (sys.platform != "win32" and not select.select([], [number], [], left)[1]):
                raise DeviceError("The printer is not taking data.", code="printer_busy")
            data = data[os.write(number, data) :]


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

    _DELETE_JOB = 5  # JOB_CONTROL_DELETE
    _PRINTED = 0x80  # JOB_STATUS_PRINTED: done, on a queue that keeps finished jobs
    _FAILED = 0x2 | 0x20 | 0x40 | 0x200 | 0x400  # error, offline, out of paper, blocked, needs a person

    class WindowsQueue:
        """A printer installed in Windows, sent its own bytes, past the driver (the RAW data type)."""

        def __init__(self, name: str, wait: float = SEND_WAIT) -> None:
            self.name = name
            self._wait = wait
            self._one_at_a_time = threading.Lock()

        def send(self, data: bytes) -> None:
            with self._one_at_a_time:
                handle = wintypes.HANDLE()
                if not _spooler.OpenPrinterW(self.name, ctypes.byref(handle), None):
                    raise DeviceError(f"Windows has no printer named {self.name}.", code="printer_missing")
                try:
                    self._follow(handle, self._submit(handle, data))
                finally:
                    _spooler.ClosePrinter(handle)

        def _submit(self, handle: wintypes.HANDLE, data: bytes) -> int:
            document = _DocInfo("Not Another POS", None, "RAW")
            job: int = _spooler.StartDocPrinterW(handle, 1, ctypes.byref(document))
            if not job:
                raise DeviceError("Windows did not take the print job.", code="printer_failed")
            written = wintypes.DWORD()
            sent = bool(_spooler.StartPagePrinter(handle)) and bool(
                _spooler.WritePrinter(handle, data, len(data), ctypes.byref(written))
            )
            _spooler.EndPagePrinter(handle)
            _spooler.EndDocPrinter(handle)
            if not sent or written.value != len(data):
                _spooler.SetJobW(handle, job, 0, None, _DELETE_JOB)
                raise DeviceError("Windows did not take the whole print job.", code="printer_failed")
            return job

        def _follow(self, handle: wintypes.HANDLE, job: int) -> None:
            """Wait until the job has gone to the printer, or take it back."""
            deadline = monotonic() + self._wait
            while True:
                needed = wintypes.DWORD()
                _spooler.GetJobW(handle, job, 1, None, 0, ctypes.byref(needed))
                if not needed.value:
                    return  # no longer in the queue
                buffer = ctypes.create_string_buffer(needed.value)
                if not _spooler.GetJobW(handle, job, 1, buffer, needed, ctypes.byref(needed)):
                    return
                status = _JobInfo.from_buffer(buffer).status
                if status & _PRINTED:
                    return
                if status & _FAILED or monotonic() >= deadline:
                    _spooler.SetJobW(handle, job, 0, None, _DELETE_JOB)
                    raise DeviceError("The printer did not take the job. Check power and paper.", code="printer_failed")
                sleep(LOOK_EVERY)


def transport_for(name: str) -> Transport:
    if sys.platform == "win32":
        return WindowsQueue(name)
    return DeviceFile(name)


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
    return sorted(glob.glob("/dev/usb/lp*"))
