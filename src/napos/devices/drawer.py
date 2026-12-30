"""Cash drawer protocol, in-memory simulator, and printer-attached drawer."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from .base import DeviceError, DeviceStatus, PrinterReadiness, _SimulatedDevice, readiness_from_error
from .escpos import KICK_DRAWER
from .transport import Transport


@runtime_checkable
class CashDrawer(Protocol):
    """Interface for a cash drawer or simulator."""

    @property
    def connected(self) -> bool: ...

    def status(self) -> DeviceStatus: ...

    def open(self) -> None:
        """Send one pulse to open the cash drawer."""


class CashDrawerSimulator(_SimulatedDevice):
    """In-memory cash drawer simulator for tests and demo/trial runs."""

    def __init__(self, connected: bool = True, name: str = "Simulated cash drawer") -> None:
        super().__init__(connected=connected, name=name)
        self.pulses = 0

    def status(self) -> DeviceStatus:
        if self._connected:
            return DeviceStatus(name=self._name, connected=True, simulated=True)
        return DeviceStatus(self._name, connected=False, message="Cash drawer is unplugged.", simulated=True)

    def open(self) -> None:
        if not self._connected:
            raise DeviceError("Cash drawer is unplugged.", code="drawer_unplugged")
        self.pulses += 1


class PrinterDrawer:
    """A cash drawer plugged into the receipt printer, sharing its transport readiness and optional sensor state."""

    def __init__(self, transport: Transport) -> None:
        self._transport = transport
        self._readiness: PrinterReadiness | None = None

    @property
    def readiness(self) -> PrinterReadiness | None:
        return self._readiness

    @property
    def drawer_open(self) -> bool | None:
        readiness = self._readiness
        return readiness.drawer_open if readiness is not None else None

    @property
    def connected(self) -> bool:
        readiness = self._readiness
        if readiness is None or readiness.state == "ready":
            return True
        if readiness.state == "unknown":
            return not readiness.message
        return False

    def status(self) -> DeviceStatus:
        readiness = self._readiness
        if readiness is None or readiness.state == "ready":
            return DeviceStatus("Cash drawer", connected=True)
        if readiness.state == "unknown" and not readiness.message:
            return DeviceStatus("Cash drawer", connected=True)
        return DeviceStatus("Cash drawer", connected=False, message=readiness.message)

    def update_readiness(self, readiness: PrinterReadiness) -> None:
        self._readiness = readiness

    def refresh_status(self, *, deadline: float | None = None) -> PrinterReadiness:
        readiness = self._transport.probe(deadline=deadline)
        self._readiness = readiness
        return readiness

    def _clear_fault(self) -> None:
        readiness = self._readiness
        if readiness is None or readiness.state == "ready":
            return
        if readiness.state == "unknown" and not readiness.message:
            return
        self._readiness = None

    def open(self, *, deadline: float | None = None) -> None:
        try:
            self._transport.send(KICK_DRAWER, deadline=deadline)
        except DeviceError as error:
            self._readiness = readiness_from_error(error)
            raise
        self._clear_fault()
