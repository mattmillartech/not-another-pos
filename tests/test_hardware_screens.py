"""Admin > Devices, and a sale in a trial reaching the printer and drawer that were chosen there."""

from __future__ import annotations

import sys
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
    controller.till.set_receipt_mode("auto_print")
    assert controller.printer is None and not controller.till.has_drawer
    admin(controller, "devices")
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
    controller.nextPrinter()
    controller.togglePaper()
    controller.nextScalePort()
    controller.nextScaleSpeed()
    controller.toggleWeightUnit()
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
    controller.nextScalePort()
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
    till.set_receipt_mode("auto_print")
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
