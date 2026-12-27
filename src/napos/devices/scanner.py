"""Barcode scanner protocol and in-memory simulator."""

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
