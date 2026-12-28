"""Admin > Devices, and a sale in a trial reaching the printer and drawer that were chosen there."""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

import pytest
from PySide6.QtCore import QCoreApplication
from PySide6.QtGui import QGuiApplication
from test_trial import admin, sell
from trial import open_past_setup

from napos.__main__ import controller_for
from napos.devices import escpos
from napos.devices.drawer import PrinterDrawer
from napos.devices.hardware import Devices, Hardware
from napos.devices.printer import EscposPrinter
from napos.domain.devices import DeviceSettings
from napos.domain.sale import Payment
from napos.domain.scale import ScaleReading
from napos.ui.controller import Controller


class Sink:
    def __init__(self) -> None:
        self.sent: list[bytes] = []

    def send(self, data: bytes, *, deadline: float | None = None) -> None:
        self.sent.append(data)


class Scale:
    def __init__(self) -> None:
        self.weight = 1500
        self.closed = False

    @property
    def connected(self) -> bool:
        return True

    def read(self) -> ScaleReading:
        return ScaleReading(self.weight, "lb", True, time.time())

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


@pytest.fixture
def app() -> QCoreApplication:
    return QGuiApplication.instance() or QGuiApplication([])


def open_app(folder: Path, hardware: MadeUp) -> Controller:
    till, _ = open_past_setup(folder)
    return controller_for(till, hardware)


def test_a_chosen_printer_gets_the_receipt_and_the_drawer_pulse(tmp_path: Path, app: QCoreApplication) -> None:
    hardware = MadeUp()
    controller = open_app(tmp_path, hardware)
    assert controller.printer is None and not controller.till.has_drawer
    admin(controller, "devices")
    until(lambda: controller._found_printers and controller._found_ports)
    controller.nextPrinter()
    controller.toggleDrawerPluggedIn()
    until(lambda: controller.printer is not None and controller.till.has_drawer)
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
    until(lambda: controller._found_printers and controller._found_ports)
    controller.nextPrinter()
    controller.togglePaper()
    controller.nextScalePort()
    controller.nextScaleSpeed()
    controller.toggleWeightUnit()
    until(lambda: controller.scale is not None)
    assert controller.scaleLine == "Scale reads 1.5 lb, steady."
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
    until(lambda: controller._found_ports)
    controller.nextScalePort()
    controller.toggleWeightUnit()
    until(lambda: controller.scale is not None)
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
    until(lambda: controller._found_printers)
    controller.nextPrinter()
    until(lambda: controller.printer is not None)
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


def test_device_discovery_and_teardown_run_off_the_main_thread(tmp_path: Path, app: QCoreApplication) -> None:
    main_thread = threading.get_ident()
    probe_threads: dict[str, list[int]] = {"printers": [], "ports": [], "open": [], "close": []}

    class TrackedScale(Scale):
        def close(self) -> None:
            probe_threads["close"].append(threading.get_ident())
            super().close()

    class TrackedHardware(MadeUp):
        def printers(self) -> list[str]:
            probe_threads["printers"].append(threading.get_ident())
            return super().printers()

        def ports(self) -> list[str]:
            probe_threads["ports"].append(threading.get_ident())
            return super().ports()

        def open(self, settings: DeviceSettings) -> Devices:
            probe_threads["open"].append(threading.get_ident())
            printer = EscposPrinter(self.sink, settings.columns) if settings.printer else None
            drawer = PrinterDrawer(self.sink) if printer and settings.drawer else None
            scale = None
            if settings.scale_port:
                scale = TrackedScale()
                self.scales.append(scale)
            return Devices(printer, drawer, scale)  # type: ignore[arg-type]

    hardware = TrackedHardware()
    controller = open_app(tmp_path, hardware)
    try:
        # Initial __init__ open runs synchronously; no discovery yet.
        assert probe_threads["printers"] == [] and probe_threads["ports"] == []
        probe_threads["open"].clear()

        # Navigating to devices while unauthenticated must not probe hardware.
        controller.go("devices")
        assert controller.view["lock"] and controller.view["devices"] == {}
        time.sleep(0.05)
        QCoreApplication.processEvents()
        assert probe_threads["printers"] == [] and probe_threads["ports"] == []

        # Once admin elevation succeeds, discovery runs off the main thread.
        admin(controller, "devices")
        until(lambda: bool(probe_threads["printers"]) and bool(probe_threads["ports"]))
        until(lambda: controller._found_printers == ["Counter printer"] and controller._found_ports == ["COM7"])
        assert all(tid != main_thread for tid in probe_threads["printers"])
        assert all(tid != main_thread for tid in probe_threads["ports"])

        # Toggling scale port and speed runs open() and previous scale.close() off the main thread.
        controller.nextScalePort()
        until(lambda: controller.scale is not None)
        controller.nextScaleSpeed()
        until(lambda: len(probe_threads["close"]) == 1 and controller.scale is not None)
        assert all(tid != main_thread for tid in probe_threads["open"])
        assert all(tid != main_thread for tid in probe_threads["close"])
    finally:
        controller.close()
        controller.till.close()


def test_devices_navigation_and_toggles_return_without_waiting_for_slow_hardware(
    tmp_path: Path, app: QCoreApplication
) -> None:
    probe_started = threading.Event()
    probe_release = threading.Event()
    close_started = threading.Event()
    close_release = threading.Event()
    drawer_started = threading.Event()
    drawer_release = threading.Event()
    close_release.set()

    class BlockingScale(Scale):
        def close(self) -> None:
            close_started.set()
            assert close_release.wait(5.0)
            super().close()

    class BlockingHardware(MadeUp):
        def printers(self) -> list[str]:
            probe_started.set()
            assert probe_release.wait(5.0)
            return super().printers()

        def ports(self) -> list[str]:
            assert probe_release.wait(5.0)
            return super().ports()

        def open(self, settings: DeviceSettings) -> Devices:
            printer = EscposPrinter(self.sink, settings.columns) if settings.printer else None
            drawer = PrinterDrawer(self.sink) if printer and settings.drawer else None
            scale = None
            if settings.scale_port:
                scale = BlockingScale()
                self.scales.append(scale)
            return Devices(printer, drawer, scale)  # type: ignore[arg-type]

    hardware = BlockingHardware()
    controller = open_app(tmp_path, hardware)
    try:
        admin(controller, "admin")

        # go("devices") returns on the main thread while printers()/ports() remain blocked.
        controller.go("devices")
        assert probe_started.wait(2.0)
        assert controller._found_printers == [] and controller._found_ports == []
        probe_release.set()
        until(lambda: controller._found_printers == ["Counter printer"] and controller._found_ports == ["COM7"])

        controller.nextPrinter()
        controller.nextScalePort()
        until(lambda: controller.printer is not None and controller.scale is not None)

        # togglePaper() returns on the main thread while scale.close() remains blocked.
        close_started.clear()
        close_release.clear()
        controller.togglePaper()
        assert close_started.wait(2.0)
        close_release.set()
        until(lambda: controller.printer is not None and controller.scale is not None)

        # toggleDrawerPluggedIn() returns on the main thread while a drawer job and scale.close() remain blocked.
        def slow_drawer() -> None:
            drawer_started.set()
            assert drawer_release.wait(5.0)

        controller._drawer_executor.submit(slow_drawer)
        assert drawer_started.wait(2.0)

        close_started.clear()
        close_release.clear()
        controller.toggleDrawerPluggedIn()
        assert not close_started.is_set()
        drawer_release.set()
        assert close_started.wait(2.0)
        close_release.set()
        until(lambda: controller.till.has_drawer and controller.scale is not None)

        # nextScaleSpeed() returns on the main thread while scale.close() remains blocked.
        close_started.clear()
        close_release.clear()
        controller.nextScaleSpeed()
        assert close_started.wait(2.0)
        close_release.set()
        until(lambda: controller.scale is not None)
    finally:
        probe_release.set()
        drawer_release.set()
        close_release.set()
        controller.close()
        controller.till.close()
    assert all(scale.closed for scale in hardware.scales)


def test_rapid_device_toggles_serialize_close_before_open_and_close_superseded_devices(
    tmp_path: Path, app: QCoreApplication
) -> None:
    events: list[str] = []

    class OrderedScale(Scale):
        def __init__(self, label: str) -> None:
            super().__init__()
            self.label = label

        def close(self) -> None:
            time.sleep(0.02)
            events.append(f"close:{self.label}")
            super().close()

    class OrderedHardware(MadeUp):
        def open(self, settings: DeviceSettings) -> Devices:
            scale = None
            if settings.scale_port:
                label = f"{settings.scale_port}@{settings.scale_baud}"
                events.append(f"open:{label}")
                scale = OrderedScale(label)
                self.scales.append(scale)
            return Devices(None, None, scale)  # type: ignore[arg-type]

    hardware = OrderedHardware()
    controller = open_app(tmp_path, hardware)
    try:
        admin(controller, "devices")
        until(lambda: controller._found_ports == ["COM7"])
        controller.nextScalePort()
        until(lambda: controller.scale is not None)

        # Rapidly tap scale speed multiple times before earlier reopens finish.
        controller.nextScaleSpeed()
        controller.nextScaleSpeed()
        controller.nextScaleSpeed()
        until(lambda: controller.scale is not None)

        # Every open after the first must be preceded by closing the previous scale.
        active = 0
        for event in events:
            active += 1 if event.startswith("open:") else -1
            assert active in (0, 1), f"overlapping scales on port: {events}"
        assert active == 1
        assert all(scale.closed for scale in hardware.scales[:-1])
        assert not hardware.scales[-1].closed
    finally:
        controller.close()
        controller.till.close()
    assert all(scale.closed for scale in hardware.scales)


def test_close_during_inflight_reopen_closes_undelivered_devices(tmp_path: Path, app: QCoreApplication) -> None:
    open_started = threading.Event()
    allow_finish = threading.Event()

    class BlockingHardware(MadeUp):
        def open(self, settings: DeviceSettings) -> Devices:
            if settings.scale_port:
                open_started.set()
                allow_finish.wait(5.0)
            return super().open(settings)

    hardware = BlockingHardware()
    controller = open_app(tmp_path, hardware)
    try:
        admin(controller, "devices")
        until(lambda: controller._found_ports == ["COM7"])
        controller.nextScalePort()
        assert open_started.wait(2.0)
        allow_finish.set()
        # Close immediately without pumping Qt events so the reopened Devices is undelivered.
        controller.close()
    finally:
        allow_finish.set()
        controller.till.close()
    assert hardware.scales
    assert all(scale.closed for scale in hardware.scales)
