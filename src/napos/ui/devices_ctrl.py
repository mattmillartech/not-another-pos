"""Hardware device settings (printer, drawer, scale) as a composed QObject sub-controller."""

from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import suppress
from dataclasses import replace
from time import monotonic
from typing import Any

from PySide6.QtCore import Property, QObject, Signal, Slot
from PySide6.QtQml import QmlElement, QmlUncreatable

from ..devices import DeviceError, Patience, PrinterReadiness, ReceiptPrinter
from ..devices.base import readiness_from_error
from ..devices.drawer import PrinterDrawer
from ..devices.hardware import Hardware
from ..devices.printer import EscposPrinter
from ..devices.transport import normalize_tcp_printer
from ..domain.devices import PAPER_COLUMNS, SCALE_SPEEDS, DeviceSettings
from .devices import TEST_SLIP, after, devices_view, scan_summary
from .state import Good, ShellHost

QML_IMPORT_NAME = "Napos"
QML_IMPORT_MAJOR_VERSION = 1
PRINTER_WAIT = 5.0
MAX_NETWORK_PRINTER_LENGTH = 265  # tcp:// (6) + 253-char hostname + :65535 (6)


@QmlElement
@QmlUncreatable("Use the controller supplied by the till")  # type: ignore[operator]  # PySide omits the decorator call in its stubs.
class DevicesController(QObject):
    """Composed QObject sub-controller behind DevicesScreen.qml."""

    changed = Signal()

    def __init__(
        self,
        host: ShellHost,
        *,
        hardware: Callable[[], Hardware | None],
        printer: Callable[[], ReceiptPrinter | None],
        drawer: Callable[[], PrinterDrawer | None] = lambda: None,
        reopen_printer: Callable[[DeviceSettings], None],
        reopen_scale: Callable[[DeviceSettings], None],
        save: Callable[[Callable[[], Any]], bool],
        get_message: Callable[[], str],
        get_test_print: Callable[[], object | None],
        set_test_print: Callable[[object | None], None],
        printer_gate: Callable[[], Patience],
        send_receipt: Callable[[ReceiptPrinter, Patience, tuple[str, ...]], None],
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._host = host
        self._hardware = hardware
        self._printer = printer
        self._drawer = drawer
        self._reopen_printer = reopen_printer
        self._reopen_scale = reopen_scale
        self._save = save
        self._get_message = get_message
        self._get_test_print = get_test_print
        self._set_test_print = set_test_print
        self._printer_gate = printer_gate
        self._send_receipt = send_receipt
        self.found_printers: list[str] = []
        self.found_ports: list[str] = []
        self.saved_network_printer: str = (
            host.till.devices.printer if host.till.devices.printer.lower().startswith("tcp://") else ""
        )
        self.scanned = False
        self.scan_token: object | None = None
        self.probe_token: object | None = None

    def build_view(self) -> dict[str, Any]:
        if self._host.screen() != "devices" or not self._host.elevated():
            return {}
        printer = self._printer()
        return devices_view(
            self._host.till.devices,
            self._host.till.weigh.unit,
            printing=self._get_test_print() is not None,
            scanning=self.scan_token is not None,
            scanned=self.scanned,
            probing=self.probe_token is not None,
            readiness=printer.readiness if isinstance(printer, EscposPrinter) else None,
        )

    @Property(dict, notify=changed)
    def view(self) -> dict[str, Any]:
        return self.build_view()

    def _set_devices(self, **changes: Any) -> bool:
        if not (self._host.elevated() and self._host.screen() == "devices"):
            return False
        before = self._host.till.devices
        settings = replace(before, **changes)
        printer_selected_changed = settings.printer != before.printer
        printer_changed = (settings.printer, settings.columns) != (before.printer, before.columns)
        printer_or_drawer_changed = printer_changed or settings.drawer != before.drawer
        scale_changed = (settings.scale_port, settings.scale_baud) != (before.scale_port, before.scale_baud)
        if self._save(lambda: self._host.till.set_devices(settings)):
            if printer_changed:
                self._set_test_print(None)
            if printer_selected_changed:
                self.probe_token = None
            if printer_or_drawer_changed:
                self._reopen_printer(settings)
            if scale_changed:
                self._reopen_scale(settings)
            self._host.emit()
            if printer_selected_changed and isinstance(self._printer(), EscposPrinter):
                self.probe_printer()
            return True
        return False

    def _printer_choices(self) -> list[str]:
        choices = ["", *self.found_printers]
        for saved in (self._host.till.devices.printer, self.saved_network_printer):
            if saved and saved.lower().startswith("tcp://") and saved not in choices:
                choices.append(saved)
        return choices

    @Slot()
    def nextPrinter(self) -> None:
        if not self.scanned or self.scan_token is not None:
            return
        self._set_devices(printer=after(self._host.till.devices.printer, self._printer_choices()))

    @Slot()
    def editNetworkPrinter(self) -> None:
        if not (self._host.elevated() and self._host.screen() == "devices"):
            return
        current = (
            self._host.till.devices.printer
            if self._host.till.devices.printer.lower().startswith("tcp://")
            else self.saved_network_printer
        )

        def done(value: str) -> str:
            if not value.strip():
                if self._host.till.devices.printer.lower().startswith("tcp://") and not self._set_devices(printer=""):
                    return self._get_message() or "Could not save printer setting."
                self.saved_network_printer = ""
                return ""
            try:
                normalized = normalize_tcp_printer(value)
            except ValueError as error:
                return str(error)
            if self._set_devices(printer=normalized):
                self.saved_network_printer = normalized
                return ""
            return self._get_message() or "Could not save printer setting."

        self._host.open_naming(
            "network_printer",
            current,
            title="Network printer address",
            hint="Host or IP, with optional port (default 9100). Example: 192.0.2.10:9100 or [::1]:9100",
            done=done,
            max_length=MAX_NETWORK_PRINTER_LENGTH,
        )

    @Slot()
    def togglePaper(self) -> None:
        self._set_devices(columns=after(self._host.till.devices.columns, PAPER_COLUMNS))

    @Slot()
    def toggleDrawerPluggedIn(self) -> None:
        self._set_devices(drawer=not self._host.till.devices.drawer)

    @Slot()
    def nextScalePort(self) -> None:
        if not self.scanned or self.scan_token is not None:
            return
        self._set_devices(scale_port=after(self._host.till.devices.scale_port, ["", *self.found_ports]))

    @Slot()
    def nextScaleSpeed(self) -> None:
        self._set_devices(scale_baud=after(self._host.till.devices.scale_baud, SCALE_SPEEDS))

    @Slot()
    def toggleWeightUnit(self) -> None:
        if not (self._host.elevated() and self._host.screen() == "devices"):
            return
        changed = replace(self._host.till.weigh, unit=after(self._host.till.weigh.unit, ("kg", "lb")))
        if self._save(lambda: self._host.till.set_weigh(changed)):
            self._host.emit()

    @Slot()
    def rescanDevices(self) -> None:
        self.scan_devices()

    def scan_devices(self, *, keep_message: bool = False) -> None:
        if self._host.till.devices.printer.lower().startswith("tcp://"):
            self.saved_network_printer = self._host.till.devices.printer
        hardware = self._hardware()
        if (
            not (self._host.elevated() and self._host.screen() == "devices")
            or hardware is None
            or self.scan_token is not None
        ):
            return
        carried = self._get_message() if keep_message else ""
        request = self.scan_token = object()

        def scan() -> tuple[list[str], list[str], str]:
            try:
                printers = list(hardware.printers())
            except DeviceError as problem:
                return [], list(hardware.ports()), str(problem)
            return printers, list(hardware.ports()), ""

        def done(result: Any, error: Exception | None) -> None:
            if self.scan_token is not request:
                return
            self.scan_token = None
            if not (self._host.elevated() and self._host.screen() == "devices"):
                return
            keep = carried if carried and self._get_message() == carried else ""
            if error is not None:
                problem = str(error) if isinstance(error, DeviceError) else "Could not scan for devices."
                self._host.emit(f"{keep} {problem}" if keep else problem)
                return
            printers, ports, warning = result
            self.found_printers = list(printers)
            self.found_ports = list(ports)
            self.scanned = True
            if warning:
                self._host.emit(f"{keep} {warning}" if keep else warning)
                return
            summary = scan_summary(len(self.found_printers), len(self.found_ports))
            self._host.emit(f"{keep} {summary}" if keep else Good(summary))
            if isinstance(self._printer(), EscposPrinter):
                self.probe_printer()

        self._host.emit(carried)
        self._host.run_off_thread(scan, done)

    def probe_printer(self) -> None:
        printer = self._printer()
        if not (self._host.elevated() and self._host.screen() == "devices") or not isinstance(printer, EscposPrinter):
            self.probe_token = None
            return
        drawer = self._drawer()
        request = self.probe_token = object()
        gate = self._printer_gate()

        def work() -> PrinterReadiness:
            deadline = monotonic() + PRINTER_WAIT
            result: list[PrinterReadiness] = []

            def run_probe() -> None:
                readiness = printer.refresh_status(deadline=deadline)
                if drawer is not None:
                    drawer.update_readiness(readiness)
                result.append(readiness)

            try:
                gate.call(run_probe, deadline=deadline)
            except DeviceError as error:
                readiness = readiness_from_error(error)
                printer.update_readiness(readiness)
                if drawer is not None:
                    drawer.update_readiness(readiness)
                return readiness
            return result[0]

        def done(_result: Any, error: Exception | None) -> None:
            if self.probe_token is not request:
                return
            self.probe_token = None
            if not (self._host.elevated() and self._host.screen() == "devices"):
                return
            if error is not None:
                logging.getLogger(__name__).warning("printer probe failed: %s", type(error).__name__)
            self._host.emit(self._get_message())

        self._host.emit(self._get_message())
        self._host.run_off_thread(work, done)

    @Slot()
    def testPrinter(self) -> None:
        printer = self._printer()
        if (
            not (self._host.elevated() and self._host.screen() == "devices")
            or printer is None
            or self._get_test_print() is not None
        ):
            return

        self.probe_token = None
        drawer = self._drawer()
        request = object()
        self._set_test_print(request)

        def work() -> None:
            self._send_receipt(printer, gate, TEST_SLIP)
            if isinstance(printer, EscposPrinter):
                deadline = monotonic() + PRINTER_WAIT

                def run_probe() -> None:
                    readiness = printer.refresh_status(deadline=deadline)
                    if drawer is not None:
                        drawer.update_readiness(readiness)

                # Print was already accepted; leave readiness unconfirmed if post-print probe fails.
                with suppress(DeviceError):
                    gate.call(run_probe, deadline=deadline)

        def done(_result: Any, error: Exception | None) -> None:
            if self._get_test_print() is not request:
                return
            self._set_test_print(None)
            if drawer is not None and isinstance(printer, EscposPrinter) and printer.readiness is not None:
                drawer.update_readiness(printer.readiness)
            if error is None:
                self._host.emit(Good("Sent to the printer. Check the paper."))
            else:
                self._host.emit(str(error) if isinstance(error, DeviceError) else "The test slip did not print.")

        gate = self._printer_gate()
        self._host.emit()
        self._host.run_off_thread(work, done)
