"""Cash drawer protocol, callable compatibility helper, and in-memory simulator."""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol, runtime_checkable

from .base import DeviceError, DeviceStatus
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


DrawerDevice = CashDrawer | Callable[[], None]


def open_cash_drawer(drawer: DrawerDevice, *, deadline: float | None = None) -> None:
    """Open a cash drawer via either a `CashDrawer` protocol object or a plain callable."""
    if isinstance(drawer, PrinterDrawer):
        drawer.open(deadline=deadline)
    elif callable(drawer):
        drawer()
    else:
        drawer.open()


def drawer_simulated(drawer: DrawerDevice | None) -> bool:
    """Whether opening this drawer only counts it, with no real drawer behind it."""
    return drawer is not None and not callable(drawer) and drawer.status().simulated


def drawer_connected(drawer: DrawerDevice | None) -> bool:
    """Return whether a configured drawer protocol or callable is available."""
    if drawer is None:
        return False
    if callable(drawer):
        return True
    return drawer.connected


class CashDrawerSimulator:
    """In-memory cash drawer simulator for tests and demo/trial runs."""

    def __init__(self, connected: bool = True, name: str = "Simulated cash drawer") -> None:
        self._connected = connected
        self._name = name
        self.pulses = 0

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
        return DeviceStatus(self._name, connected=False, message="Cash drawer is unplugged.", simulated=True)

    def open(self) -> None:
        if not self._connected:
            raise DeviceError("Cash drawer is unplugged.", code="drawer_unplugged")
        self.pulses += 1


class PrinterDrawer:
    """A cash drawer plugged into the receipt printer, which pulses it open. Nothing reports whether it opened."""

    def __init__(self, transport: Transport) -> None:
        self._transport = transport
        self._problem = ""

    @property
    def connected(self) -> bool:
        return not self._problem

    def status(self) -> DeviceStatus:
        return DeviceStatus("Cash drawer", connected=self.connected, message=self._problem)

    def open(self, *, deadline: float | None = None) -> None:
        try:
            self._transport.send(KICK_DRAWER, deadline=deadline)
        except DeviceError as error:
            self._problem = str(error)
            raise
        self._problem = ""
