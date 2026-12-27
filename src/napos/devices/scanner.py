"""Barcode scanner protocol, the USB scanner that types like a keyboard, and an in-memory simulator."""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol, runtime_checkable

from .base import DeviceError, DeviceStatus

UNPLUGGED_SCANNER_HINT = "Barcode scanner is unplugged. Tap items to sell."


@runtime_checkable
class BarcodeScanner(Protocol):
    """Interface for a barcode scanner or simulator."""

    @property
    def connected(self) -> bool: ...

    def status(self) -> DeviceStatus: ...

    def subscribe(self, listener: Callable[[str], None]) -> None: ...

    def unsubscribe(self, listener: Callable[[str], None]) -> None: ...


class KeyboardScanner:
    """Finds scans among key presses: a USB scanner types the code, then Enter or Tab.

    A scan is told from typing by its speed alone. Every key has to follow the one
    before it within `GAP`, which nobody types for a whole code. Anything slower is
    ignored, and so is a code with a control character in it: half a code could be
    another product's.
    """

    GAP = 50  # milliseconds
    SHORTEST = 3
    LONGEST = 64

    def __init__(self) -> None:
        self._listeners: list[Callable[[str], None]] = []
        self._typed = ""
        self._last = 0
        self._spoilt = False

    @property
    def connected(self) -> bool:
        return True  # the computer sees one more keyboard, so an unplugged one cannot be noticed

    def status(self) -> DeviceStatus:
        return DeviceStatus(name="Keyboard barcode scanner", connected=True)

    def subscribe(self, listener: Callable[[str], None]) -> None:
        if listener not in self._listeners:
            self._listeners.append(listener)

    def unsubscribe(self, listener: Callable[[str], None]) -> None:
        if listener in self._listeners:
            self._listeners.remove(listener)

    def reset(self) -> None:
        """Drop any half-typed keys when the window moves away from a scan-eligible screen."""
        self._typed = ""
        self._last = 0
        self._spoilt = False

    def key(self, text: str, at: int, repeated: bool = False) -> bool:
        """One key press: what it types, and when in milliseconds. `repeated` is a key held down."""
        if not text:
            return False  # Shift and the like
        if not 0 <= at - self._last <= self.GAP:
            self._typed, self._spoilt = "", False
        self._last = at
        if text in ("\r", "\n", "\t", "\r\n"):
            code, spoilt = self._typed.strip(), self._spoilt
            self._typed, self._spoilt = "", False
            if not spoilt and self.SHORTEST <= len(code) <= self.LONGEST:
                for listener in list(self._listeners):
                    listener(code)
                return True
            return False
        if repeated or not text.isprintable() or len(self._typed) >= self.LONGEST:
            self._spoilt = True
        else:
            self._typed += text
        return False


class BarcodeScannerSimulator:
    """In-memory barcode scanner simulator for tests and demo/trial runs."""

    def __init__(self, connected: bool = True, name: str = "Simulated barcode scanner") -> None:
        self._connected = connected
        self._name = name
        self._listeners: list[Callable[[str], None]] = []
        self.scans: list[str] = []

    @property
    def connected(self) -> bool:
        return self._connected

    @connected.setter
    def connected(self, value: bool) -> None:
        self._connected = value

    def set_connected(self, connected: bool) -> None:
        self._connected = connected

    def status(self) -> DeviceStatus:
        if self._connected:
            return DeviceStatus(name=self._name, connected=True)
        return DeviceStatus(name=self._name, connected=False, message=UNPLUGGED_SCANNER_HINT)

    def subscribe(self, listener: Callable[[str], None]) -> None:
        if listener not in self._listeners:
            self._listeners.append(listener)

    def unsubscribe(self, listener: Callable[[str], None]) -> None:
        if listener in self._listeners:
            self._listeners.remove(listener)

    def scan(self, barcode: str) -> str:
        """Deliver one scanned barcode to all subscribed listeners."""
        if not self._connected:
            raise DeviceError("Barcode scanner is unplugged.", code="scanner_unplugged")
        cleaned = barcode.strip()
        if not cleaned:
            raise DeviceError("Empty barcode scan.", code="scanner_empty")
        self.scans.append(cleaned)
        for listener in list(self._listeners):
            listener(cleaned)
        return cleaned
