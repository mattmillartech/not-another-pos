"""Open the devices this till is set up to use."""

from __future__ import annotations

from dataclasses import dataclass, replace

from ..domain.devices import DeviceSettings
from .drawer import PrinterDrawer
from .printer import EscposPrinter
from .serial_scale import SerialScale, list_serial_ports
from .transport import Transport, list_printers, transport_for


@dataclass(frozen=True)
class Devices:
    printer: EscposPrinter | None
    drawer: PrinterDrawer | None
    scale: SerialScale | None

    def close(self) -> None:
        if self.scale is not None:
            self.scale.close()


class Hardware:
    """This computer's ports and printers. A test or a picture stands a made-up one in its place."""

    def __init__(self) -> None:
        self._transports: dict[str, Transport] = {}

    def printers(self) -> list[str]:
        return list_printers()

    def ports(self) -> list[str]:
        return list_serial_ports()

    def open(self, settings: DeviceSettings) -> Devices:
        printer = drawer = None
        if settings.printer:
            if settings.printer not in self._transports:
                self._transports[settings.printer] = transport_for(settings.printer)
            transport = self._transports[settings.printer]
            printer = EscposPrinter(transport, settings.columns)
            drawer = PrinterDrawer(transport) if settings.drawer else None
        scale = SerialScale(settings.scale_port, settings.scale_baud) if settings.scale_port else None
        return Devices(printer, drawer, scale)

    def open_printer(self, settings: DeviceSettings) -> tuple[EscposPrinter | None, PrinterDrawer | None]:
        opened = self.open(replace(settings, scale_port=""))
        return opened.printer, opened.drawer

    def open_scale(self, settings: DeviceSettings) -> SerialScale | None:
        if not settings.scale_port:
            return None
        return self.open(replace(settings, printer="", drawer=False)).scale
