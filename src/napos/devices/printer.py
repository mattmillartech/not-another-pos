"""Receipt printer protocol and in-memory simulator."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from ..domain.money import CurrencySpec
from . import escpos
from .base import DeviceError, DeviceStatus, PrinterReadiness, _SimulatedDevice, readiness_from_error
from .transport import Transport

REPRINT_MARKER = "*** REPRINT ***"


@dataclass(frozen=True)
class PrintedReceipt:
    """One receipt captured by the in-memory printer simulator."""

    lines: tuple[str, ...]
    reprint: bool = False
    barcode: str = ""
    logo: bytes = b""

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


@runtime_checkable
class ReceiptPrinter(Protocol):
    """Interface for a receipt printer or simulator."""

    @property
    def connected(self) -> bool: ...

    def status(self) -> DeviceStatus: ...

    def print_receipt(
        self,
        lines: Sequence[str],
        *,
        reprint: bool = False,
        barcode: str = "",
        logo: bytes = b"",
    ) -> None:
        """Print `lines`. When `reprint` is True, mark the copy as a reprint."""


class ReceiptPrinterSimulator(_SimulatedDevice):
    """In-memory receipt printer simulator for tests and demo/trial runs."""

    def __init__(self, connected: bool = True, name: str = "Simulated receipt printer") -> None:
        super().__init__(connected=connected, name=name)
        self.printed: list[PrintedReceipt] = []

    def status(self) -> DeviceStatus:
        if self._connected:
            return DeviceStatus(name=self._name, connected=True, simulated=True)
        return DeviceStatus(self._name, connected=False, message="Receipt printer is unplugged.", simulated=True)

    def print_receipt(
        self,
        lines: Sequence[str],
        *,
        reprint: bool = False,
        barcode: str = "",
        logo: bytes = b"",
    ) -> None:
        if not self._connected:
            raise DeviceError("Receipt printer is unplugged.", code="printer_unplugged")
        output = list(lines)
        if reprint and (not output or "REPRINT" not in output[0].upper()):
            output.insert(0, REPRINT_MARKER)
        self.printed.append(PrintedReceipt(lines=tuple(output), reprint=reprint, barcode=barcode, logo=logo))


class EscposPrinter:
    """An ESC/POS receipt printer backed by a Transport with cached pre-flight readiness."""

    def __init__(
        self,
        transport: Transport,
        columns: int,
        name: str = "Receipt printer",
        *,
        supports_raster_logo: bool = True,
    ) -> None:
        self._transport = transport
        self._columns = columns
        self._name = name
        self._supports_raster_logo = supports_raster_logo
        self._readiness: PrinterReadiness | None = None

    @property
    def readiness(self) -> PrinterReadiness | None:
        return self._readiness

    @property
    def supports_raster_logo(self) -> bool:
        return self._supports_raster_logo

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
            return DeviceStatus(self._name, connected=True)
        if readiness.state == "unknown" and not readiness.message:
            return DeviceStatus(self._name, connected=True)
        return DeviceStatus(self._name, connected=False, message=readiness.message)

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

    def print_receipt(
        self,
        lines: Sequence[str],
        *,
        reprint: bool = False,
        barcode: str = "",
        logo: bytes = b"",
        deadline: float | None = None,
        currency: CurrencySpec | str | None = None,
    ) -> None:
        output = list(lines)
        if reprint and (not output or "REPRINT" not in output[0].upper()):
            output.insert(0, REPRINT_MARKER)
        raster_logo = logo if self._supports_raster_logo else b""
        try:
            self._transport.send(
                escpos.receipt(output, self._columns, currency=currency, barcode=barcode, logo=raster_logo),
                deadline=deadline,
            )
        except DeviceError as error:
            self._readiness = readiness_from_error(error)
            raise
        self._clear_fault()
