"""A scale on a serial port that sends its weight over and over, as many retail scales can (often called the
CAS "PD-II" or "AP" data format). The till only listens: it never sends a command, so it can never zero or tare.

One frame is 15 bytes: SOH STX, status (S steady, U not), sign (space, - for below zero, F too heavy), six
characters of weight, two of unit, a check byte (the XOR of status through unit), ETX EOT.
"""

from __future__ import annotations

import errno
import logging
import os
import re
import sys
import threading
from collections.abc import Callable
from contextlib import suppress
from decimal import Decimal, InvalidOperation
from functools import reduce
from operator import xor
from pathlib import Path
from sys import platform
from typing import Protocol

import serial
from serial.tools import list_ports

from ..domain.scale import MAX_READING_AGE, ScaleReading, scale_time
from .base import DeviceStatus

HEAD = b"\x01\x02"
TAIL = b"\x03\x04"
LENGTH = 15
UNITS = ("kg", "lb", "g", "oz")
_DIGITS_RE = re.compile(r"[0-9]+(?:\.[0-9]+)?")
READ_WAIT = 0.2  # seconds a read waits for bytes, so that closing the till never waits longer
RETRY_WAIT = 2.0  # seconds before a port that failed is opened again


def reading_of(frame: bytes, at: float) -> ScaleReading | None:
    """What one frame says, or nothing if it is damaged."""
    body = frame[2:12]
    if len(frame) != LENGTH or not frame.startswith(HEAD) or not frame.endswith(TAIL) or reduce(xor, body) != frame[12]:
        return None
    status, sign, digits, unit = chr(body[0]), chr(body[1]), body[2:8], body[8:10].decode("ascii", "replace")
    unit = unit.strip().lower()
    if unit not in UNITS or sign not in " -F":
        return None
    if sign == "F":
        return ScaleReading(weight=0, unit=unit, stable=False, at=at, overloaded=True)
    try:
        text = digits.decode("ascii").strip(" ")
        if not _DIGITS_RE.fullmatch(text):
            return None
        value = Decimal(text)
        if not value.is_finite():
            return None
        weight = int(value.scaleb(3))
    except (InvalidOperation, ValueError, UnicodeDecodeError):
        return None
    return ScaleReading(weight=-weight if sign == "-" else weight, unit=unit, stable=status == "S", at=at)


def take_frames(buffer: bytes, at: float) -> tuple[ScaleReading | None, bytes]:
    """The newest whole frame in `buffer`, and the bytes still waiting for the rest of theirs."""
    latest = None
    while (start := buffer.find(HEAD)) >= 0 and len(buffer) - start >= LENGTH:
        reading = reading_of(buffer[start : start + LENGTH], at)
        latest = reading or latest
        buffer = buffer[start + (LENGTH if reading else 1) :]
    start = buffer.find(HEAD)
    return latest, buffer[start:] if start >= 0 else buffer[-1:]


class Link(Protocol):
    """The part of an open serial port that is used."""

    @property
    def in_waiting(self) -> int: ...

    def read(self, size: int = 1) -> bytes: ...

    def close(self) -> None: ...


def open_port(port: str, baud: int) -> Link:
    return serial.Serial(port, baud, timeout=READ_WAIT, exclusive=True)  # 8 data bits, no parity, 1 stop bit


# How pyserial's Windows backend begins what it says when a port it had open stops working.
_LOST_ON_WINDOWS = ("ClearCommError failed", "ReadFile failed", "GetOverlappedResult failed", "WriteFile failed")


def _port_fault(port: str, error: BaseException) -> str:
    unplugged = f"{port} was not found or the scale was unplugged."
    in_use = f"{port} cannot be read. Another program may be using it."
    # pyserial raises its own error inside the handler for the system's, mostly without `from`.
    cause = error.__cause__ or error.__context__
    code = getattr(error, "errno", None)
    if code is None and cause is not None:
        code = getattr(cause, "errno", None)
    # pyserial's Windows backend embeds WinError's repr in SerialException.
    detail = str(error) if isinstance(error, serial.SerialException) else ""
    # The port was open and was ours, so "access denied" here does not mean that another program has it.
    if detail.startswith(_LOST_ON_WINDOWS):
        return unplugged
    if "device disconnected or multiple access" in detail:  # pyserial cannot tell which
        return f"{port} was unplugged, or another program is reading it too."
    if (
        isinstance(error, PermissionError)
        or isinstance(cause, PermissionError)
        or code == errno.EACCES
        or ": PermissionError(" in detail
    ):
        if platform == "win32":
            return f"Access denied on {port}. Close any other program using the port and try again."
        return f"Permission denied on {port}. Check access or join the dialout or uucp group."
    if (
        isinstance(error, FileNotFoundError)
        or isinstance(cause, FileNotFoundError)
        or code in (errno.ENOENT, errno.ENODEV, errno.EIO)
        or ": FileNotFoundError(" in detail
    ):
        return unplugged
    return in_use


class SerialScale:
    """Listens on a thread of its own, so that asking for the weight never waits for the port."""

    def __init__(
        self,
        port: str,
        baud: int,
        clock: Callable[[], float] = scale_time,
        opener: Callable[[str, int], Link] = open_port,
    ) -> None:
        self.port = port
        self._baud = baud
        self._clock = clock
        self._opener = opener
        self._reading: ScaleReading | None = None
        self._fault = ""
        self._stop = threading.Event()
        self._link_lock = threading.Lock()
        self._link: Link | None = None
        self._thread = threading.Thread(target=self._listen, daemon=True)
        self._thread.start()

    def _listen(self) -> None:
        while not self._stop.is_set():
            try:
                link = self._opener(self.port, self._baud)
                try:
                    with self._link_lock:
                        if self._stop.is_set():
                            return
                        self._link = link
                    self._fault = ""
                    waiting = b""
                    while not self._stop.is_set():
                        waiting += link.read(max(1, link.in_waiting))
                        reading, waiting = take_frames(waiting, self._clock())
                        self._reading = reading or self._reading
                finally:
                    with self._link_lock:
                        if self._link is link:
                            self._link = None
                    link.close()
            except (serial.SerialException, OSError, ValueError) as error:
                if self._stop.is_set():
                    return
                if not self._fault:
                    logging.getLogger(__name__).warning("the scale port failed: %s", type(error).__name__)
                self._fault = _port_fault(self.port, error)
                self._reading = None
                self._stop.wait(RETRY_WAIT)

    def close(self) -> None:
        """Stop listening and give the port back."""
        with self._link_lock:
            self._stop.set()
            link = self._link
            cancel = getattr(link, "cancel_read", None)
            if callable(cancel):
                with suppress(serial.SerialException, OSError, ValueError):
                    cancel()
        self._thread.join(RETRY_WAIT)

    @property
    def connected(self) -> bool:
        return self.read() is not None

    def read(self) -> ScaleReading | None:
        reading = self._reading
        if reading is None:
            return None
        age = self._clock() - reading.at
        return reading if 0 <= age <= MAX_READING_AGE else None

    def status(self) -> DeviceStatus:
        if self.connected:
            return DeviceStatus("Scale", connected=True)
        return DeviceStatus("Scale", connected=False, message=self._fault or f"Nothing heard on {self.port}.")


# Linux's names for a serial adapter that stay the same however it is numbered after being plugged in again.
# pyserial looks for links only directly in /dev.
_SERIAL_BY_ID_DIR = Path("/dev/serial/by-id")


def list_serial_ports() -> list[str]:
    def number(name: str) -> tuple[str, int, str]:
        head = name.rstrip("0123456789")
        return head, int(name[len(head) :] or 0), name

    found = {port.device for port in list_ports.comports(include_links=True)}
    if sys.platform.startswith("linux"):
        targets = {os.path.realpath(port) for port in found}
        # A folder that is missing or cannot be read gives nothing.
        found |= {str(link) for link in _SERIAL_BY_ID_DIR.glob("*") if os.path.realpath(link) in targets}
    return sorted(found, key=number)
