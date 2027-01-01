"""Admin > Devices, and a sale in a trial reaching the printer and drawer that were chosen there."""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

import pytest
from PySide6.QtCore import QCoreApplication
from test_trial import admin, sell
from trial import open_past_setup

from napos.__main__ import controller_for
from napos.devices import DeviceError, PrinterReadiness, escpos
from napos.devices.drawer import PrinterDrawer
from napos.devices.hardware import Devices, Hardware
from napos.devices.printer import EscposPrinter
from napos.domain.devices import DeviceSettings
from napos.domain.sale import Payment
from napos.domain.scale import ScaleReading, scale_time
from napos.services.till import SaveFailed
from napos.ui.controller import Controller
from napos.ui.devices import devices_view, scan_summary


class Sink:
    def __init__(self) -> None:
        self.sent: list[bytes] = []

    def send(self, data: bytes, *, deadline: float | None = None) -> None:
        self.sent.append(data)

    def probe(self, *, deadline: float | None = None) -> PrinterReadiness:
        return PrinterReadiness("ready")


class Scale:
    def __init__(self) -> None:
        self.weight = 1500
        self.closed = False

    @property
    def connected(self) -> bool:
        return True

    def read(self) -> ScaleReading:
        return ScaleReading(self.weight, "lb", True, scale_time())

    def close(self) -> None:
        self.closed = True


class MadeUp(Hardware):
    def __init__(self) -> None:
        self.sink = Sink()
        self.scales: list[Scale] = []

    def printers(self) -> list[str]:
        return ["Counter printer"]

    def ports(self) -> list[str]:
        return ["COM7"]

    def open(self, settings: DeviceSettings) -> Devices:
        printer = EscposPrinter(self.sink, settings.columns) if settings.printer else None
        drawer = PrinterDrawer(self.sink) if printer and settings.drawer else None
        scale = None
        if settings.scale_port:
            scale = Scale()
            self.scales.append(scale)
        return Devices(printer, drawer, scale)  # type: ignore[arg-type]


def until(true: object) -> None:
    deadline = time.monotonic() + 5
    while not true():  # type: ignore[operator]
        assert time.monotonic() < deadline
        QCoreApplication.processEvents()
        time.sleep(0.01)


def open_app(folder: Path, hardware: Hardware) -> Controller:
    till, _ = open_past_setup(folder)
    return controller_for(till, hardware)


def test_a_chosen_printer_gets_the_receipt_and_the_drawer_pulse(tmp_path: Path, app: QCoreApplication) -> None:
    hardware = MadeUp()
    controller = open_app(tmp_path, hardware)
    assert controller.printer is None and not controller.till.has_drawer
    admin(controller, "devices")
    until(lambda: not controller.view["devices"]["scanning"])
    controller.nextPrinter()
    controller.toggleDrawerPluggedIn()
    assert controller.view["devices"]["printer"] == "Counter printer" and controller.till.has_drawer
    controller.testPrinter()
    until(lambda: hardware.sink.sent)
    assert b"Test slip" in hardware.sink.sent.pop()
    controller.go("sell")
    if controller.view["screen"] == "start":
        controller.start(controller.view["clerks"][0])
    sell(controller, "coffee")
    until(lambda: len(hardware.sink.sent) == 2)
    pulse, slip = hardware.sink.sent
    assert pulse == escpos.KICK_DRAWER
    assert b"TRIAL: not a real sale" in slip and b"Coffee" in slip
    assert controller.view["saved"]["simulated"] == ""
    controller.close()


def test_the_choices_are_kept(tmp_path: Path, app: QCoreApplication) -> None:
    hardware = MadeUp()
    controller = open_app(tmp_path, hardware)
    admin(controller, "devices")
    until(lambda: not controller.view["devices"]["scanning"])
    controller.nextPrinter()
    controller.togglePaper()
    controller.nextScalePort()
    controller.nextScaleSpeed()
    controller.toggleWeightUnit()
    until(lambda: controller.scaleLine == "Scale reads 1.5 lb, steady.")
    controller.till.close()
    controller.close()
    assert all(scale.closed for scale in hardware.scales)
    again = open_app(tmp_path, MadeUp())
    assert again.till.devices == DeviceSettings("Counter printer", 32, False, "COM7", 2400)
    assert again.till.weigh.unit == "lb" and again.printer is not None and again.scale is not None
    again.close()


def test_nothing_is_changed_from_outside_the_screen(tmp_path: Path, app: QCoreApplication) -> None:
    controller = open_app(tmp_path, MadeUp())
    controller.nextPrinter()
    controller.nextScalePort()
    controller.toggleWeightUnit()
    controller.testPrinter()
    assert controller.till.devices == DeviceSettings() and controller.till.weigh.unit == "kg"
    controller.go("devices")
    assert controller.view["lock"] and controller.view["devices"] == {}


def test_a_scale_in_pounds_weighs_an_item_priced_in_pounds(tmp_path: Path, app: QCoreApplication) -> None:
    controller = open_app(tmp_path, MadeUp())
    admin(controller, "devices")
    until(lambda: not controller.view["devices"]["scanning"])
    controller.nextScalePort()
    until(lambda: controller.scale is not None)
    controller.toggleWeightUnit()
    admin(controller, "admin")
    controller.pick("cheese")
    controller.toggleWeighed()  # by the piece
    controller.toggleWeighed()  # and by weight again, in the unit now set
    assert controller.till.products["cheese"].unit == "lb"
    controller.go("sell")
    if controller.view["screen"] == "start":
        controller.start(controller.view["clerks"][0])
    controller.tap("cheese")
    controller.acceptEntry()
    assert controller.sale.lines[0].quantity == 1500
    controller.close()


@pytest.mark.skipif(sys.platform == "win32", reason="a device file stands for the printer")
def test_a_sale_reaches_a_device_file(tmp_path: Path, app: QCoreApplication) -> None:
    port = tmp_path / "lp0"
    port.write_bytes(b"")
    till, _ = open_past_setup(tmp_path / "till")
    till.set_devices(DeviceSettings(printer=str(port), drawer=True))
    controller = controller_for(till, Hardware())
    controller.start(controller.view["clerks"][0])
    sell(controller, "coffee")
    until(lambda: port.read_bytes().endswith(escpos.FEED_AND_CUT))
    assert port.read_bytes().startswith(escpos.KICK_DRAWER + escpos.RESET)
    controller.close()


@pytest.mark.parametrize("change", ["leave", "return", "printer", "paper"])
def test_test_print_feedback_is_ignored_when_its_context_changes(
    tmp_path: Path, app: QCoreApplication, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    controller = open_app(tmp_path, MadeUp())
    admin(controller, "devices")
    until(lambda: not controller.view["devices"]["scanning"])
    controller.nextPrinter()
    callbacks = []
    with monkeypatch.context() as patch:
        patch.setattr(controller, "_run_off_thread", lambda work, done: callbacks.append(done))
        controller.testPrinter()
    if change == "printer":
        controller.nextPrinter()
        controller.nextPrinter()  # restore the original selection
    elif change == "paper":
        controller.togglePaper()
    else:
        controller.go("sell")
        if change == "return":
            admin(controller, "devices")
            until(lambda: not controller.view["devices"]["scanning"])
    controller._emit("A newer message")
    callbacks[0](None, None)
    assert controller.view["message"] == "A newer message"
    controller.close()


@pytest.mark.parametrize("has_drawer", [True, False])
def test_a_cash_reversal_keeps_the_result_and_drawer_guidance(
    tmp_path: Path, app: QCoreApplication, has_drawer: bool
) -> None:
    controller = open_app(tmp_path, MadeUp())
    passcode = "Passcode attempt count not saved."
    if has_drawer:
        controller.till.use_drawer(PrinterDrawer(Sink()))
        guidance = "Drawer pulse unconfirmed. Check queue before using key."
        problem = f"{guidance}\n{passcode}"
    else:
        guidance = "Open the drawer with its key."
        problem = passcode
    controller._reversed([Payment("Cash", 500, 500)], problem)
    assert controller.view["message"].splitlines() == [
        "Payments reversed. The basket is unlocked.",
        guidance,
        passcode,
    ]
    controller.till.close()
    controller.close()


def test_switching_printers_clears_a_hung_printer_gate(
    tmp_path: Path, app: QCoreApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = threading.Event()
    healthy_sink = Sink()

    class HangingSink:
        def send(self, data: bytes, *, deadline: float | None = None) -> None:
            release.wait(timeout=5)

        def probe(self, *, deadline: float | None = None) -> PrinterReadiness:
            return PrinterReadiness("ready")

    class TwoPrinters(Hardware):
        def printers(self) -> list[str]:
            return ["Hung printer", "Healthy printer"]

        def ports(self) -> list[str]:
            return []

        def open(self, settings: DeviceSettings) -> Devices:
            if settings.printer == "Hung printer":
                printer: EscposPrinter | None = EscposPrinter(HangingSink(), settings.columns)
            elif settings.printer == "Healthy printer":
                printer = EscposPrinter(healthy_sink, settings.columns)
            else:
                printer = None
            return Devices(printer, None, None)

    monkeypatch.setattr("napos.ui.controller.PRINTER_WAIT", 0.05)
    controller = open_app(tmp_path, TwoPrinters())
    try:
        admin(controller, "devices")
        until(lambda: not controller.view["devices"]["scanning"])
        controller.nextPrinter()
        assert controller.view["devices"]["printer"] == "Hung printer"
        controller.testPrinter()
        until(lambda: controller.view["message"] != "")
        assert controller.view["message"] == (
            "The printer did not answer. Check the printer and its queue before retrying."
        )

        # Switch to a healthy replacement printer while the old print call is still hung.
        controller.nextPrinter()
        assert controller.view["devices"]["printer"] == "Healthy printer"
        controller.testPrinter()
        until(lambda: bool(healthy_sink.sent))
        until(lambda: controller.view["message"] == "Sent to the printer. Check the paper.")
        assert b"Test slip" in healthy_sink.sent[0]
    finally:
        release.set()
        controller.till.close()
        controller.close()


def test_another_setting_does_not_send_a_second_job_to_a_hung_printer(tmp_path: Path, app: QCoreApplication) -> None:
    controller = open_app(tmp_path, MadeUp())
    try:
        admin(controller, "devices")
        until(lambda: not controller.view["devices"]["scanning"])
        controller.nextPrinter()
        gate = controller._printer_gate()
        controller.togglePaper()
        controller.nextScaleSpeed()
        assert controller._printer_gate() is gate
        controller.nextPrinter()
        assert controller._printer_gate() is not gate
    finally:
        controller.till.close()
        controller.close()


def test_coming_back_to_a_hung_printer_does_not_send_it_a_second_job(
    tmp_path: Path, app: QCoreApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = threading.Event()
    jobs: list[bytes] = []

    class HangingSink:
        def send(self, data: bytes, *, deadline: float | None = None) -> None:
            jobs.append(data)
            release.wait(timeout=30)

        def probe(self, *, deadline: float | None = None) -> PrinterReadiness:
            return PrinterReadiness("ready")

    class TwoPrinters(Hardware):
        def printers(self) -> list[str]:
            return ["Hung printer", "Other printer"]

        def ports(self) -> list[str]:
            return []

        def open(self, settings: DeviceSettings) -> Devices:
            sink = HangingSink() if settings.printer == "Hung printer" else Sink()
            printer = EscposPrinter(sink, settings.columns) if settings.printer else None
            return Devices(printer, None, None)

    monkeypatch.setattr("napos.ui.controller.PRINTER_WAIT", 0.05)
    controller = open_app(tmp_path, TwoPrinters())
    try:
        admin(controller, "devices")
        until(lambda: not controller.view["devices"]["scanning"])
        controller.nextPrinter()
        controller.testPrinter()
        until(lambda: controller.view["message"] != "")
        for _ in range(3):  # the other one, none, and round to the hung one
            controller.nextPrinter()
        assert controller.view["devices"]["printer"] == "Hung printer"
        controller.testPrinter()
        until(lambda: controller.view["message"] != "")
        assert controller.view["message"] == "The printer is still not answering."
        assert len(jobs) == 1
    finally:
        release.set()
        controller.till.close()
        controller.close()


def test_devices_view_exposes_printing_and_scanning_flags() -> None:
    default = devices_view(DeviceSettings(), "kg")
    assert default["printing"] is False
    assert default["scanning"] is False
    assert default["scanned"] is False

    busy = devices_view(DeviceSettings(printer="Counter printer"), "lb", printing=True, scanning=True, scanned=True)
    assert busy["hasPrinter"] is True
    assert busy["printing"] is True
    assert busy["scanning"] is True
    assert busy["scanned"] is True

    assert scan_summary(0, 0) == "Found 0 printers and 0 scale ports."
    assert scan_summary(1, 1) == "Found 1 printer and 1 scale port."
    assert scan_summary(2, 1) == "Found 2 printers and 1 scale port."


def test_rescan_discovers_newly_connected_devices_off_thread_and_keeps_selection(
    tmp_path: Path, app: QCoreApplication
) -> None:
    started = threading.Event()
    release = threading.Event()
    worker_threads: list[int] = []
    scan_calls = 0

    class DynamicHardware(MadeUp):
        def __init__(self) -> None:
            super().__init__()
            self.available_printers = ["Counter printer"]
            self.available_ports = ["COM7"]
            self.block_next = False

        def printers(self) -> list[str]:
            nonlocal scan_calls
            scan_calls += 1
            if self.block_next:
                worker_threads.append(threading.get_ident())
                started.set()
                release.wait(5)
            return list(self.available_printers)

        def ports(self) -> list[str]:
            return list(self.available_ports)

    hardware = DynamicHardware()
    controller = open_app(tmp_path, hardware)
    try:
        admin(controller, "devices")
        until(lambda: not controller.view["devices"]["scanning"])
        controller.nextPrinter()
        controller.nextScalePort()
        assert controller.view["devices"]["printer"] == "Counter printer"
        assert controller.view["devices"]["port"] == "COM7"
        assert controller.view["devices"]["scanning"] is False

        # Unplug Counter printer, plug in Back printer and COM9.
        hardware.available_printers = ["Back printer"]
        hardware.available_ports = ["COM7", "COM9"]
        hardware.block_next = True
        calls_before = scan_calls

        controller.rescanDevices()
        assert started.wait(5)
        assert worker_threads == [worker_threads[0]] and worker_threads[0] != threading.get_ident()
        assert controller.view["devices"]["scanning"] is True

        # Overlapping rescan requests are ignored while active.
        controller.rescanDevices()
        assert scan_calls == calls_before + 1

        release.set()
        until(lambda: not controller.view["devices"]["scanning"])

        assert controller.view["message"] == "Found 1 printer and 2 scale ports."
        assert controller.view["messageGood"] is True
        # Existing selections stay intact even though Counter printer was unplugged.
        assert controller.view["devices"]["printer"] == "Counter printer"
        assert controller.view["devices"]["port"] == "COM7"

        # Tapping the selectors now cycles through the newly discovered lists.
        controller.nextPrinter()
        assert controller.view["devices"]["printer"] == "No printer"
        controller.nextPrinter()
        assert controller.view["devices"]["printer"] == "Back printer"

        controller.nextScalePort()
        assert controller.view["devices"]["port"] == "COM9"
    finally:
        release.set()
        controller.till.close()
        controller.close()


def test_rescan_error_reports_plain_language_message(tmp_path: Path, app: QCoreApplication) -> None:
    class FailingHardware(MadeUp):
        def __init__(self) -> None:
            super().__init__()
            self.fail = False

        def printers(self) -> list[str]:
            if self.fail:
                raise OSError("spooler offline")
            return super().printers()

    hardware = FailingHardware()
    controller = open_app(tmp_path, hardware)
    try:
        admin(controller, "devices")
        until(lambda: not controller.view["devices"]["scanning"])
        controller._found_ports = []
        hardware.fail = True
        controller.rescanDevices()
        until(lambda: not controller.view["devices"]["scanning"])
        assert controller.view["message"] == "Could not scan for devices."
        assert controller.view["messageGood"] is False
    finally:
        controller.till.close()
        controller.close()


def test_rescan_device_error_reports_specific_message(tmp_path: Path, app: QCoreApplication) -> None:
    spooler_message = "The Windows Print Spooler is not available. Check that the Print Spooler service is running."

    class FailingHardware(MadeUp):
        def __init__(self) -> None:
            super().__init__()
            self.fail = False

        def printers(self) -> list[str]:
            if self.fail:
                raise DeviceError(spooler_message, code="printer_spooler_unavailable")
            return super().printers()

    hardware = FailingHardware()
    controller = open_app(tmp_path, hardware)
    try:
        admin(controller, "devices")
        until(lambda: not controller.view["devices"]["scanning"])
        controller._found_ports = []
        hardware.fail = True
        controller.rescanDevices()
        until(lambda: not controller.view["devices"]["scanning"])
        assert controller._found_ports == ["COM7"]
        assert controller.view["message"] == spooler_message
        assert controller.view["messageGood"] is False
    finally:
        controller.till.close()
        controller.close()


@pytest.mark.parametrize("change", ["leave", "return"])
def test_stale_rescan_callback_is_ignored_after_leaving_devices(
    tmp_path: Path, app: QCoreApplication, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    controller = open_app(tmp_path, MadeUp())
    try:
        admin(controller, "devices")
        until(lambda: not controller.view["devices"]["scanning"])
        callbacks = []
        with monkeypatch.context() as patch:
            patch.setattr(controller, "_run_off_thread", lambda work, done: callbacks.append(done))
            controller.rescanDevices()
        assert controller.view["devices"]["scanning"] is True
        controller.go("sell")
        if change == "return":
            admin(controller, "devices")
            until(lambda: not controller.view["devices"]["scanning"])
            assert controller.view["devices"]["scanning"] is False
        controller._emit("A newer message")
        callbacks[0]((["Late printer"], ["COM9"]), None)
        assert controller.view["message"] == "A newer message"
        assert controller._found_printers == ["Counter printer"]
        assert controller._found_ports == ["COM7"]
    finally:
        controller.till.close()
        controller.close()


def test_rescan_is_ignored_outside_devices_screen(tmp_path: Path, app: QCoreApplication) -> None:
    calls = 0

    class CountingHardware(MadeUp):
        def printers(self) -> list[str]:
            nonlocal calls
            calls += 1
            return super().printers()

    controller = open_app(tmp_path, CountingHardware())
    try:
        controller.rescanDevices()
        assert calls == 0
    finally:
        controller.till.close()
        controller.close()


def test_test_printer_exposes_printing_state_and_suppresses_duplicate_taps(
    tmp_path: Path, app: QCoreApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller = open_app(tmp_path, MadeUp())
    try:
        admin(controller, "devices")
        until(lambda: not controller.view["devices"]["scanning"])
        controller.nextPrinter()
        assert controller.view["devices"]["printing"] is False

        dispatched = []
        with monkeypatch.context() as patch:
            patch.setattr(controller, "_run_off_thread", lambda work, done: dispatched.append((work, done)))
            controller.testPrinter()
            assert controller.view["devices"]["printing"] is True
            # Repeated tap while printing is ignored.
            controller.testPrinter()
            assert len(dispatched) == 1

            # Completing the print clears printing state and reports status.
            dispatched[0][1](None, None)
            assert controller.view["devices"]["printing"] is False
            assert controller.view["message"] == "Sent to the printer. Check the paper."
            assert controller.view["messageGood"] is True

            # Changing printer/paper clears printing state so another test slip can run.
            controller.testPrinter()
            assert controller.view["devices"]["printing"] is True
            assert len(dispatched) == 2
            controller.togglePaper()
            assert controller.view["devices"]["printing"] is False
            controller.testPrinter()
            assert len(dispatched) == 3
    finally:
        controller.till.close()
        controller.close()


def test_unauthenticated_devices_navigation_does_not_scan_hardware(tmp_path: Path, app: QCoreApplication) -> None:
    printer_calls = 0
    port_calls = 0

    class FailingHardware(MadeUp):
        def printers(self) -> list[str]:
            nonlocal printer_calls
            printer_calls += 1
            raise OSError("spooler offline")

        def ports(self) -> list[str]:
            nonlocal port_calls
            port_calls += 1
            raise OSError("ports unavailable")

    controller = open_app(tmp_path, FailingHardware())
    try:
        controller.go("devices")
        assert printer_calls == 0
        assert port_calls == 0
        assert controller.view["lock"]
        assert controller.view["devices"] == {}
    finally:
        controller.till.close()
        controller.close()


def test_entering_devices_scans_off_thread_after_auth_and_while_elevated(tmp_path: Path, app: QCoreApplication) -> None:
    started = threading.Event()
    release = threading.Event()
    printer_threads: list[int] = []
    port_threads: list[int] = []

    class BlockingHardware(MadeUp):
        def printers(self) -> list[str]:
            printer_threads.append(threading.get_ident())
            started.set()
            release.wait(5)
            return super().printers()

        def ports(self) -> list[str]:
            port_threads.append(threading.get_ident())
            return super().ports()

    controller = open_app(tmp_path, BlockingHardware())
    main_thread = threading.get_ident()
    try:
        # Post-auth entry via Controller._open("devices").
        admin(controller, "devices")
        assert started.wait(5)
        assert printer_threads == [printer_threads[0]] and printer_threads[0] != main_thread
        assert controller.view["devices"]["scanning"] is True
        release.set()
        until(lambda: not controller.view["devices"]["scanning"])
        assert port_threads == [printer_threads[0]]
        assert controller.view["message"] == "Found 1 printer and 1 scale port."
        assert controller.view["messageGood"] is True
        controller.nextPrinter()
        assert controller.view["devices"]["printer"] == "Counter printer"

        # Elevated entry via Controller.go("devices") from another admin screen.
        controller.go("admin")
        started.clear()
        release.clear()
        printer_threads.clear()
        port_threads.clear()

        controller.go("devices")
        assert started.wait(5)
        assert printer_threads == [printer_threads[0]] and printer_threads[0] != main_thread
        assert controller.view["devices"]["scanning"] is True
        release.set()
        until(lambda: not controller.view["devices"]["scanning"])
        assert port_threads == [printer_threads[0]]
        assert controller.view["message"] == "Found 1 printer and 1 scale port."
        assert controller.view["messageGood"] is True
    finally:
        release.set()
        controller.till.close()
        controller.close()


def test_initial_devices_scan_error_reports_plain_language_message(tmp_path: Path, app: QCoreApplication) -> None:
    class FailingHardware(MadeUp):
        def printers(self) -> list[str]:
            raise OSError("spooler offline")

    controller = open_app(tmp_path, FailingHardware())
    try:
        admin(controller, "devices")
        until(lambda: not controller.view["devices"]["scanning"])
        assert controller.view["screen"] == "devices"
        assert controller.view["message"] == "Could not scan for devices."
        assert controller.view["messageGood"] is False
    finally:
        controller.till.close()
        controller.close()


def test_printer_and_scale_port_buttons_ignore_taps_until_a_scan_succeeds(
    tmp_path: Path, app: QCoreApplication
) -> None:
    started = threading.Event()
    release = threading.Event()

    class BlockingHardware(MadeUp):
        def __init__(self) -> None:
            super().__init__()
            self.fail = True

        def printers(self) -> list[str]:
            started.set()
            release.wait(5)
            if self.fail:
                raise OSError("spooler offline")
            return ["Counter printer", "Back printer"]

        def ports(self) -> list[str]:
            return ["COM7", "COM9"]

    hardware = BlockingHardware()
    controller = open_app(tmp_path, hardware)
    controller.till.set_devices(DeviceSettings(printer="Counter printer", scale_port="COM7"))
    try:
        admin(controller, "devices")
        assert started.wait(5)
        assert controller.view["devices"]["scanning"] is True
        assert controller.view["devices"]["scanned"] is False

        # Tapping while the first scan is blocked must not overwrite configured devices.
        controller.nextPrinter()
        controller.nextScalePort()
        assert controller.till.devices.printer == "Counter printer"
        assert controller.till.devices.scale_port == "COM7"
        assert controller.view["devices"]["printer"] == "Counter printer"
        assert controller.view["devices"]["port"] == "COM7"

        # If the first scan fails, taps must still keep the configured devices intact.
        release.set()
        until(lambda: not controller.view["devices"]["scanning"])
        assert controller.view["devices"]["scanned"] is False
        assert controller.view["message"] == "Could not scan for devices."
        controller.nextPrinter()
        controller.nextScalePort()
        assert controller.till.devices.printer == "Counter printer"
        assert controller.till.devices.scale_port == "COM7"

        # Once a scan succeeds, cycling works normally.
        hardware.fail = False
        controller.rescanDevices()
        until(lambda: not controller.view["devices"]["scanning"])
        assert controller.view["devices"]["scanned"] is True
        controller.nextPrinter()
        controller.nextScalePort()
        assert controller.view["devices"]["printer"] == "Back printer"
        assert controller.view["devices"]["port"] == "COM9"
    finally:
        release.set()
        controller.till.close()
        controller.close()


def test_entering_devices_preserves_unsaved_warning_across_initial_scan(
    tmp_path: Path, app: QCoreApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = threading.Event()
    release = threading.Event()

    class BlockingHardware(MadeUp):
        def __init__(self) -> None:
            super().__init__()
            self.fail = False

        def printers(self) -> list[str]:
            started.set()
            release.wait(5)
            if self.fail:
                raise OSError("spooler offline")
            return super().printers()

    hardware = BlockingHardware()
    controller = open_app(tmp_path, hardware)
    try:
        # Set the initial admin passcode first so the next admin() call verifies it via keep_attempt().
        admin(controller, "admin")
        controller.go("sell")

        def fail_keep(_people: object) -> None:
            raise SaveFailed("disk full")

        with monkeypatch.context() as patch:
            patch.setattr(controller.till, "keep", fail_keep)
            admin(controller, "devices")

        assert started.wait(5)
        assert controller.view["devices"]["scanning"] is True
        assert controller.view["message"] == "Not saved: disk full"
        assert controller.view["messageGood"] is False

        release.set()
        until(lambda: not controller.view["devices"]["scanning"])
        assert controller.view["message"] == "Not saved: disk full Found 1 printer and 1 scale port."
        assert controller.view["messageGood"] is False

        # Also preserve the warning if the initial scan fails.
        controller.go("sell")
        started.clear()
        release.clear()
        hardware.fail = True
        with monkeypatch.context() as patch:
            patch.setattr(controller.till, "keep", fail_keep)
            admin(controller, "devices")

        assert started.wait(5)
        assert controller.view["message"] == "Not saved: disk full"
        assert controller.view["messageGood"] is False
        release.set()
        until(lambda: not controller.view["devices"]["scanning"])
        assert controller.view["message"] == "Not saved: disk full Could not scan for devices."
        assert controller.view["messageGood"] is False
    finally:
        release.set()
        controller.till.close()
        controller.close()


def test_printer_paper_and_drawer_toggles_do_not_block_on_drawer_or_reopen_scale(
    tmp_path: Path, app: QCoreApplication
) -> None:
    scale_opens: list[tuple[str, int]] = []

    class TrackingHardware(MadeUp):
        def open(self, settings: DeviceSettings) -> Devices:
            if settings.scale_port:
                scale_opens.append((settings.scale_port, settings.scale_baud))
            return super().open(settings)

    hardware = TrackingHardware()
    till, _ = open_past_setup(tmp_path)
    till.set_devices(DeviceSettings(printer="Counter printer", columns=48, drawer=False, scale_port="COM7"))
    controller = controller_for(till, hardware)
    drawer_started = threading.Event()
    release_drawer = threading.Event()
    drawer_finished = threading.Event()

    def blocked_drawer_job() -> None:
        drawer_started.set()
        release_drawer.wait(timeout=10)
        drawer_finished.set()

    try:
        assert len(scale_opens) == 1
        initial_scale = controller.scale
        assert initial_scale is not None

        admin(controller, "devices")
        until(lambda: not controller.view["devices"]["scanning"])

        controller._drawer_executor.submit(blocked_drawer_job)
        assert drawer_started.wait(timeout=5)

        controller.togglePaper()
        controller.toggleDrawerPluggedIn()
        controller.nextPrinter()

        assert not release_drawer.is_set()
        assert not drawer_finished.is_set()
        assert len(scale_opens) == 1
        assert controller.scale is initial_scale
        assert hardware.scales == [initial_scale]
        assert not hardware.scales[0].closed
        assert controller.till.devices.columns == 32
        assert controller.till.devices.drawer is True
        assert controller.till.devices.printer == ""
    finally:
        release_drawer.set()
        controller.till.close()
        controller.close()
    assert hardware.scales[0].closed


def test_scale_toggles_run_off_thread_without_touching_drawer_and_serialize_swaps(
    tmp_path: Path, app: QCoreApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    events: list[tuple[str, str, int]] = []
    worker_threads: list[int] = []
    close_started = threading.Event()
    release_close = threading.Event()
    close_finished = threading.Event()
    open_started = threading.Event()
    release_open = threading.Event()
    open_finished = threading.Event()
    block_next_close = False
    block_next_open = False

    class TrackedScale(Scale):
        def __init__(self, port: str, baud: int) -> None:
            super().__init__()
            self.port = port
            self.baud = baud

        def close(self) -> None:
            nonlocal block_next_close
            if block_next_close:
                block_next_close = False
                close_started.set()
                release_close.wait(timeout=10)
                close_finished.set()
            events.append(("close", self.port, self.baud))
            super().close()

    class MultiPortHardware(MadeUp):
        def ports(self) -> list[str]:
            return ["COM7", "COM9"]

        def open(self, settings: DeviceSettings) -> Devices:
            printer = EscposPrinter(self.sink, settings.columns) if settings.printer else None
            drawer = PrinterDrawer(self.sink) if printer and settings.drawer else None
            scale = None
            if settings.scale_port:
                worker_threads.append(threading.get_ident())
                nonlocal block_next_open
                if block_next_open:
                    block_next_open = False
                    open_started.set()
                    release_open.wait(timeout=10)
                    open_finished.set()
                events.append(("open", settings.scale_port, settings.scale_baud))
                scale = TrackedScale(settings.scale_port, settings.scale_baud)
                self.scales.append(scale)
            return Devices(printer, drawer, scale)  # type: ignore[arg-type]

    hardware = MultiPortHardware()
    controller = open_app(tmp_path, hardware)
    main_thread = threading.get_ident()
    drawer_started = threading.Event()
    release_drawer = threading.Event()
    drawer_finished = threading.Event()

    def blocked_drawer_job() -> None:
        drawer_started.set()
        release_drawer.wait(timeout=10)
        drawer_finished.set()

    try:
        admin(controller, "devices")
        until(lambda: not controller.view["devices"]["scanning"])
        controller.nextPrinter()
        existing_printer = controller.printer
        assert existing_printer is not None

        use_drawer_calls = 0
        original_use_drawer = controller.till.use_drawer

        def spy_use_drawer(drawer: object) -> None:
            nonlocal use_drawer_calls
            use_drawer_calls += 1
            original_use_drawer(drawer)  # type: ignore[arg-type]

        monkeypatch.setattr(controller.till, "use_drawer", spy_use_drawer)

        controller._drawer_executor.submit(blocked_drawer_job)
        assert drawer_started.wait(timeout=5)

        # First scale port selection runs off the UI thread without touching drawer or printer.
        block_next_open = True
        controller.nextScalePort()
        assert not release_open.is_set()
        assert not open_finished.is_set()
        assert not drawer_finished.is_set()
        assert open_started.wait(timeout=5)
        release_open.set()
        until(lambda: controller.scale is not None)
        assert controller._poll.isActive()
        assert worker_threads[-1] != main_thread
        assert use_drawer_calls == 0
        assert controller.printer is existing_printer
        assert events == [("open", "COM7", 9600)]

        # Changing baud rate returns immediately on the UI thread and closes old scale before opening new one.
        block_next_close = True
        controller.nextScaleSpeed()
        assert not release_close.is_set()
        assert not close_finished.is_set()
        assert not drawer_finished.is_set()
        assert close_started.wait(timeout=5)
        assert events == [("open", "COM7", 9600)]
        release_close.set()
        until(lambda: controller.scale is not None and getattr(controller.scale, "baud", None) == 2400)
        assert events == [("open", "COM7", 9600), ("close", "COM7", 9600), ("open", "COM7", 2400)]
        assert use_drawer_calls == 0

        # Rapid toggles while an open is in flight close the superseded scale before opening the latest one.
        open_started.clear()
        release_open.clear()
        open_finished.clear()
        block_next_open = True
        controller.nextScalePort()  # COM9 @ 2400 (blocks in open)
        assert open_started.wait(timeout=5)
        controller.nextScaleSpeed()  # COM9 @ 4800 (supersedes the in-flight open)
        release_open.set()
        until(lambda: controller.scale is not None and getattr(controller.scale, "baud", None) == 4800)
        assert getattr(controller.scale, "port", None) == "COM9"
        assert events == [
            ("open", "COM7", 9600),
            ("close", "COM7", 9600),
            ("open", "COM7", 2400),
            ("close", "COM7", 2400),
            ("open", "COM9", 2400),
            ("close", "COM9", 2400),
            ("open", "COM9", 4800),
        ]
        assert all(scale.closed for scale in hardware.scales[:-1])
        assert not hardware.scales[-1].closed
    finally:
        release_close.set()
        release_open.set()
        release_drawer.set()
        controller.till.close()
        controller.close()
    assert all(scale.closed for scale in hardware.scales)


def test_controller_close_closes_in_flight_scale_and_ignores_late_completion(
    tmp_path: Path, app: QCoreApplication
) -> None:
    open_started = threading.Event()
    release_open = threading.Event()

    class SlowScaleHardware(MadeUp):
        def open(self, settings: DeviceSettings) -> Devices:
            if settings.scale_port:
                open_started.set()
                release_open.wait(timeout=5)
            return super().open(settings)

    hardware = SlowScaleHardware()
    controller = open_app(tmp_path, hardware)
    try:
        admin(controller, "devices")
        until(lambda: not controller.view["devices"]["scanning"])
        controller.nextScalePort()
        assert open_started.wait(timeout=5)

        def release_once_closing() -> None:
            deadline = time.monotonic() + 5
            while not controller._closed and time.monotonic() < deadline:
                time.sleep(0.01)
            release_open.set()

        releaser = threading.Thread(target=release_once_closing, daemon=True)
        releaser.start()
        controller.close()
        releaser.join(timeout=5)
        assert not releaser.is_alive()
        assert controller.scale is None
        assert len(hardware.scales) == 1
        assert hardware.scales[0].closed
    finally:
        release_open.set()
        controller.till.close()
        controller.close()


def _type_on_name_screen(controller: Controller, text: str) -> None:
    controller.nameClear()
    for ch in text:
        controller.nameKey(ch)
    controller.nameOk()


def test_network_printer_entry_validates_normalizes_persists_and_survives_rescan_and_cycle(
    tmp_path: Path, app: QCoreApplication
) -> None:
    hardware = MadeUp()
    controller = open_app(tmp_path, hardware)
    try:
        # Outside the devices screen, editNetworkPrinter does nothing.
        controller.editNetworkPrinter()
        assert controller.view["naming"] == {}

        admin(controller, "devices")
        until(lambda: not controller.view["devices"]["scanning"])

        # Open touch keyboard for network printer; initial case is lowercase.
        controller.editNetworkPrinter()
        naming = controller.view["naming"]
        assert naming["title"] == "Network printer address"
        assert naming["upper"] is False

        # Invalid address stays on the keyboard with an inline error and leaves settings unchanged.
        _type_on_name_screen(controller, "http://192.0.2.10:9100")
        assert controller.view["naming"]["message"]
        assert controller.till.devices.printer == ""

        # Valid IP without port defaults to 9100, persists, and opens the printer for test printing.
        _type_on_name_screen(controller, "192.0.2.10")
        assert controller.view["naming"] == {}
        assert controller.till.devices.printer == "tcp://192.0.2.10:9100"
        assert controller.view["devices"]["printer"] == "tcp://192.0.2.10:9100"
        assert controller.view["devices"]["hasPrinter"] is True

        controller.testPrinter()
        until(lambda: hardware.sink.sent)
        assert b"Test slip" in hardware.sink.sent.pop()

        # Rescanning discovered local printers keeps the saved network printer selected.
        controller.rescanDevices()
        until(lambda: not controller.view["devices"]["scanning"])
        assert controller.till.devices.printer == "tcp://192.0.2.10:9100"

        # Cycling printers preserves the saved network address in the cycle order.
        controller.nextPrinter()
        assert controller.till.devices.printer == ""
        controller.nextPrinter()
        assert controller.till.devices.printer == "Counter printer"
        controller.nextPrinter()
        assert controller.till.devices.printer == "tcp://192.0.2.10:9100"

        # Editing again pre-fills the saved network address and supports custom ports.
        controller.editNetworkPrinter()
        assert controller.view["naming"]["text"] == "tcp://192.0.2.10:9100"
        _type_on_name_screen(controller, "printer.local:9101")
        assert controller.view["naming"] == {}
        assert controller.till.devices.printer == "tcp://printer.local:9101"
    finally:
        controller.till.close()
        controller.close()

    # Reopening the trial preserves the saved network printer and keeps it in the cycle.
    reopened = open_app(tmp_path, MadeUp())
    try:
        assert reopened.till.devices.printer == "tcp://printer.local:9101"
        admin(reopened, "devices")
        until(lambda: not reopened.view["devices"]["scanning"])
        reopened.nextPrinter()
        assert reopened.till.devices.printer == ""
        reopened.nextPrinter()
        assert reopened.till.devices.printer == "Counter printer"
        reopened.nextPrinter()
        assert reopened.till.devices.printer == "tcp://printer.local:9101"

        # Submitting blank clears the saved network printer when it is the active printer.
        reopened.editNetworkPrinter()
        _type_on_name_screen(reopened, "")
        assert reopened.view["naming"] == {}
        assert reopened.till.devices.printer == ""
    finally:
        reopened.till.close()
        reopened.close()


def test_clearing_network_editor_preserves_unrelated_local_printer_selection(
    tmp_path: Path, app: QCoreApplication
) -> None:
    controller = open_app(tmp_path, MadeUp())
    try:
        admin(controller, "devices")
        until(lambda: not controller.view["devices"]["scanning"])

        # Save a network printer, then cycle to the local printer.
        controller.editNetworkPrinter()
        _type_on_name_screen(controller, "192.0.2.10:9100")
        assert controller.till.devices.printer == "tcp://192.0.2.10:9100"

        controller.nextPrinter()
        assert controller.till.devices.printer == ""
        controller.nextPrinter()
        assert controller.till.devices.printer == "Counter printer"

        # Clearing the network editor clears the saved network address without disturbing the local printer.
        controller.editNetworkPrinter()
        assert controller.view["naming"]["text"] == "tcp://192.0.2.10:9100"
        _type_on_name_screen(controller, "")
        assert controller.view["naming"] == {}
        assert controller.till.devices.printer == "Counter printer"
        assert controller.view["devices"]["printer"] == "Counter printer"

        # Cycling printers no longer includes the cleared network printer.
        controller.nextPrinter()
        assert controller.till.devices.printer == ""
        controller.nextPrinter()
        assert controller.till.devices.printer == "Counter printer"

        # Clearing again when no network printer is saved also keeps the local printer intact.
        controller.editNetworkPrinter()
        assert controller.view["naming"]["text"] == ""
        _type_on_name_screen(controller, "")
        assert controller.till.devices.printer == "Counter printer"
    finally:
        controller.till.close()
        controller.close()


def test_network_printer_editor_accepts_long_hostnames_and_bracketed_ipv6_with_port(
    tmp_path: Path, app: QCoreApplication
) -> None:
    controller = open_app(tmp_path, MadeUp())
    try:
        admin(controller, "devices")
        until(lambda: not controller.view["devices"]["scanning"])

        long_host = "receipt-printer-front-counter-building-a.shop.example.com:9101"
        assert len(long_host) > 40
        controller.editNetworkPrinter()
        assert controller.view["naming"]["purpose"] == "network_printer"
        _type_on_name_screen(controller, long_host)
        assert controller.view["naming"] == {}
        assert controller.till.devices.printer == f"tcp://{long_host}"

        controller.editNetworkPrinter()
        _type_on_name_screen(controller, "[2001:db8::1]:9102")
        assert controller.view["naming"] == {}
        assert controller.till.devices.printer == "tcp://[2001:db8::1]:9102"
    finally:
        controller.till.close()
        controller.close()
