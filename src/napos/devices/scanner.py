"""Barcode scanner protocol, the USB scanner that types like a keyboard, and an in-memory simulator."""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol, runtime_checkable

from .base import DeviceError, DeviceStatus, _SimulatedDevice

UNPLUGGED_SCANNER_HINT = "Barcode scanner is unplugged. Tap items to sell."


@runtime_checkable
class BarcodeScanner(Protocol):
    """Interface for a barcode scanner or simulator."""

    @property
    def connected(self) -> bool: ...

    def status(self) -> DeviceStatus: ...

    def subscribe(self, listener: Callable[[str], None]) -> None: ...

    def unsubscribe(self, listener: Callable[[str], None]) -> None: ...


class _ScannerListeners:
    """Shared listener subscription and delivery helper for barcode scanners."""

    def __init__(self) -> None:
        self._listeners: list[Callable[[str], None]] = []

    def subscribe(self, listener: Callable[[str], None]) -> None:
        if listener not in self._listeners:
            self._listeners.append(listener)

    def unsubscribe(self, listener: Callable[[str], None]) -> None:
        if listener in self._listeners:
            self._listeners.remove(listener)

    def _notify(self, code: str) -> None:
        for listener in list(self._listeners):
            listener(code)


class KeyboardScanner(_ScannerListeners):
    """Finds scans among key presses: a USB scanner types the code, then Enter or Tab.

    A scan is told from typing by its speed alone. Every key has to follow the one
    before it within `GAP`, which nobody types for a whole code. Anything slower is
    ignored, and so is a code with a control character in it: half a code could be
    another product's.
    """

    GAP = 50  # milliseconds
    SPLIT_GUARD = 250  # milliseconds
    SHORTEST = 3
    LONGEST = 64

    def __init__(self) -> None:
        super().__init__()
        self._typed = ""
        self._last = 0
        self._spoilt = False
        self._split_prefix = False

    @property
    def connected(self) -> bool:
        return True  # the computer sees one more keyboard, so an unplugged one cannot be noticed

    def status(self) -> DeviceStatus:
        return DeviceStatus(name="Keyboard barcode scanner", connected=True)

    def reset(self) -> None:
        """Drop any half-typed keys when the window moves away from a scan-eligible screen."""
        self._typed = ""
        self._last = 0
        self._spoilt = False
        self._split_prefix = False

    def starts_burst(self, at: int) -> bool:
        """Whether a key at this time would be the first of what may turn out to be a scan."""
        gap = at - self._last
        if not self._typed or not 0 <= gap <= self.SPLIT_GUARD:
            return True
        # Later than GAP, it goes on a scan that stalled only if the keys before came faster than a hand types.
        return gap > self.GAP and not self._split_prefix and len(self._typed.strip()) < 2

    def follows_lone_key(self, at: int) -> bool:
        """Whether a key at this time comes after a stall that left one key on its own.

        That key was a scan's first if the rest turns out to be one: no hand types a key and scans this soon after.
        """
        alone = len(self._typed.strip()) == 1 and not self._spoilt  # no other key shortly before it either
        return alone and self.GAP < at - self._last <= self.SPLIT_GUARD

    def ends_burst(self, at: int) -> bool:
        """Whether Enter or Tab at this time would end a scan, good or spoilt, rather than typing."""
        return 0 <= at - self._last <= self.GAP and (len(self._typed.strip()) >= self.SHORTEST or self._split_prefix)

    def take(self) -> str | None:
        """Drop what is typed and give it to the caller, or None if it cannot be trusted as a scan."""
        code, spoilt = self._typed.strip(), self._spoilt
        self.reset()
        return code if not spoilt and self.SHORTEST <= len(code) <= self.LONGEST else None

    def key(self, text: str, at: int, repeated: bool = False) -> bool:
        """One key press: what it types, and when in milliseconds. `repeated` is a key held down."""
        if not text:
            return False  # Shift and the like
        gap = at - self._last
        if not 0 <= gap <= self.GAP:
            if self._typed and self.GAP < gap <= self.SPLIT_GUARD:
                if len(self._typed.strip()) >= self.SHORTEST:
                    self._split_prefix = True
                self._typed, self._spoilt = "", True
            else:
                self._typed, self._spoilt, self._split_prefix = "", False, False
        self._last = at
        if text in ("\r", "\n", "\t", "\r\n"):
            code, spoilt = self._typed.strip(), self._spoilt
            self._typed, self._spoilt, self._split_prefix = "", False, False
            if not spoilt and self.SHORTEST <= len(code) <= self.LONGEST:
                self._notify(code)
                return True
            return False
        if repeated or not text.isprintable() or len(self._typed) >= self.LONGEST:
            self._spoilt = True
        else:
            self._typed += text
        return False


class BarcodeScannerSimulator(_SimulatedDevice, _ScannerListeners):
    """In-memory barcode scanner simulator for tests and demo/trial runs."""

    def __init__(self, connected: bool = True, name: str = "Simulated barcode scanner") -> None:
        _SimulatedDevice.__init__(self, connected=connected, name=name)
        _ScannerListeners.__init__(self)
        self.scans: list[str] = []

    def status(self) -> DeviceStatus:
        if self._connected:
            return DeviceStatus(name=self._name, connected=True)
        return DeviceStatus(name=self._name, connected=False, message=UNPLUGGED_SCANNER_HINT)

    def scan(self, barcode: str) -> str:
        """Deliver one scanned barcode to all subscribed listeners."""
        if not self._connected:
            raise DeviceError("Barcode scanner is unplugged.", code="scanner_unplugged")
        cleaned = barcode.strip()
        if not cleaned:
            raise DeviceError("Empty barcode scan.", code="scanner_empty")
        self.scans.append(cleaned)
        self._notify(cleaned)
        return cleaned
