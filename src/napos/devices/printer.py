"""Receipt printer protocol and in-memory simulator."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from .base import DeviceError, DeviceStatus

REPRINT_MARKER = "*** REPRINT ***"


@dataclass(frozen=True)
class PrintedReceipt:
    """One receipt captured by the in-memory printer simulator."""

    lines: tuple[str, ...]
    reprint: bool = False

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


@runtime_checkable
class ReceiptPrinter(Protocol):
    """Interface for a receipt printer or simulator."""

    @property
    def connected(self) -> bool: ...

    def status(self) -> DeviceStatus: ...

    def print_receipt(self, lines: Sequence[str], *, reprint: bool = False) -> None:
        """Print `lines`. When `reprint` is True, mark the copy as a reprint."""


class ReceiptPrinterSimulator:
    """In-memory receipt printer simulator for tests and demo/trial runs."""

    def __init__(self, connected: bool = True, name: str = "Simulated receipt printer") -> None:
        self._connected = connected
        self._name = name
        self.printed: list[PrintedReceipt] = []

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
            return DeviceStatus(name=self._name, connected=True, simulated=True)
        return DeviceStatus(self._name, connected=False, message="Receipt printer is unplugged.", simulated=True)

    def print_receipt(self, lines: Sequence[str], *, reprint: bool = False) -> None:
        if not self._connected:
            raise DeviceError("Receipt printer is unplugged.", code="printer_unplugged")
        output = list(lines)
        if reprint and (not output or "REPRINT" not in output[0].upper()):
            output.insert(0, REPRINT_MARKER)
        self.printed.append(PrintedReceipt(lines=tuple(output), reprint=reprint))
