"""QML screen and controller tests for simulated printer, cash drawer, and barcode scanner."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QObject, QPoint, QPointF, QRectF, Qt
from PySide6.QtGui import QGuiApplication, QKeyEvent
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest
from trial import open_past_setup, wait_for_passcode
from ui_helpers import tap as click_view

from napos import demo
from napos.__main__ import controller_for
from napos.devices import (
    REPRINT_MARKER,
    UNPLUGGED_SCANNER_HINT,
    BarcodeScannerSimulator,
    CashDrawerSimulator,
    DeviceError,
    KeyboardScanner,
    PrinterReadiness,
    ReceiptPrinterSimulator,
)
from napos.devices.drawer import PrinterDrawer
from napos.devices.escpos import KICK_DRAWER
from napos.domain.discount import Discount
from napos.domain.scale import ScaleSimulator
from napos.services.access import hash_passcode
from napos.services.till import open_trial
from napos.ui.controller import Controller, demo_till
from napos.ui.window import make_view

_MESSAGES: list[str] = []


@pytest.fixture(autouse=True)
def _capture_qt_messages(qt_messages: list[str]) -> Iterator[None]:
    global _MESSAGES
    _MESSAGES = qt_messages
    yield


def _mount(controller: Controller):
    _MESSAGES.clear()
    view = make_view(controller)
    view.show()
    QTest.qWait(40)
    return view


def printed(controller: Controller) -> None:
    """Let the printer's thread report back."""
    for _ in range(300):
        QTest.qWait(10)
        if not controller.view["saved"].get("printing"):
            return
    raise AssertionError("the printer never reported back")


def settled(controller: Controller) -> None:
    """Let off-thread hardware tasks (drawer pulses, printing) report back."""
    for _ in range(300):
        QTest.qWait(10)
        if not controller._bg_callbacks:
            return
    raise AssertionError("background work never reported back")


HELD = 30  # seconds a held device waits to be let go, so that a blocked screen fails and does not hang
LONGER_THAN_HELD = 2 * HELD  # a wait the till cannot give up within while the device is held
# Either the till is still waiting when the device answers, or it gives up on one that never does.
ANSWERS = pytest.mark.parametrize("gives_up", [False, True], ids=["fails late", "never answers"])


def _named(view, name: str) -> QQuickItem:
    """The one visible item with this objectName, walking what is drawn rather than the object tree."""
    items = [view.rootObject()]
    while items:
        item = items.pop()
        if item.isVisible():
            if item.objectName() == name:
                return item
            items += item.childItems()
    raise AssertionError(f"nothing visible is called {name}")


def _centre(view, name: str) -> tuple[int, int]:
    QTest.qWait(40)
    item = _named(view, name)
    point = item.mapToScene(QPointF(item.width() / 2, item.height() / 2))
    return int(point.x()), int(point.y())


def _past_double_tap() -> None:
    QTest.qWait(QGuiApplication.styleHints().mouseDoubleClickInterval() + 50)


def _unmount(view) -> None:
    view.close()
    errors = [m for m in _MESSAGES if ".qml" in m]
    assert not errors, errors


def test_cash_sale_prints_receipt_and_pulses_drawer_once_after_commit(app: QGuiApplication) -> None:
    printer = ReceiptPrinterSimulator(connected=True)
    drawer = CashDrawerSimulator(connected=True)
    scanner = BarcodeScannerSimulator(connected=True)
    controller = Controller(demo_till(drawer), printer=printer, scanner=scanner)
    view = _mount(controller)
    try:
        controller.start("Alex")
        controller.tap("bread")
        controller.go("pay")
        controller.quickCash(1000)
        controller.acceptCash()
        printed(controller)

        assert controller.view["screen"] == "saved"
        assert controller.till.sale_count() == 1
        assert len(printer.printed) == 1
        assert not printer.printed[0].reprint
        assert "Receipt #1" in printer.printed[0].text
        assert "Bread loaf" in printer.printed[0].text
        assert drawer.pulses == 1
        saved = controller.view["saved"]
        assert saved["printerAlert"] == ""
        assert saved["drawerAlert"] == ""
    finally:
        _unmount(view)


def test_non_cash_sale_prints_receipt_without_pulsing_drawer(app: QGuiApplication) -> None:
    printer = ReceiptPrinterSimulator(connected=True)
    drawer = CashDrawerSimulator(connected=True)
    controller = Controller(demo_till(drawer), printer=printer)
    view = _mount(controller)
    try:
        controller.start("Alex")
        controller.tap("bread")
        controller.go("pay")
        controller.payMode("card")
        controller.paying.stageCard("Debit")
        controller.paying.startCard()
        controller.cardResult("approved")
        printed(controller)

        assert controller.view["screen"] == "saved"
        assert len(printer.printed) == 1
        assert drawer.pulses == 0
        assert controller.view["saved"]["drawerAlert"] == ""
    finally:
        _unmount(view)


def test_unplugged_printer_and_drawer_commit_sale_show_alerts_and_reprint_without_drawer_pulse(
    app: QGuiApplication,
) -> None:
    printer = ReceiptPrinterSimulator(connected=False)
    drawer = CashDrawerSimulator(connected=False)
    controller = Controller(demo_till(drawer), printer=printer)
    view = _mount(controller)
    try:
        controller.start("Alex")
        controller.tap("bread")
        controller.go("pay")
        controller.quickCash(1000)
        controller.acceptCash()
        printed(controller)

        assert controller.view["screen"] == "saved"
        assert controller.till.sale_count() == 1
        assert len(printer.printed) == 0
        assert drawer.pulses == 0
        saved = controller.view["saved"]
        assert saved["receipt"] == "1"
        assert "Receipt printer is unplugged" in saved["printerAlert"]
        assert "sale is saved" in saved["printerAlert"]
        assert "Cash drawer is unplugged" in saved["drawerAlert"]

        # Reprinting while still unplugged keeps the alert and never pulses the drawer.
        controller.reprintReceipt()
        printed(controller)
        assert len(printer.printed) == 0
        assert drawer.pulses == 0
        assert controller.till.sale_count() == 1

        # Reconnect printer and drawer, then reprint: prints a marked copy, never pulses drawer, never duplicates sale.
        printer.connected = True
        drawer.connected = True
        controller.reprintReceipt()
        printed(controller)
        assert len(printer.printed) == 1
        assert printer.printed[0].reprint
        assert printer.printed[0].lines[0] == REPRINT_MARKER
        assert "Receipt #1" in printer.printed[0].text
        assert drawer.pulses == 0
        assert controller.till.sale_count() == 1
        assert controller.view["saved"]["printerAlert"] == ""
        assert controller.view["saved"]["reprintStatus"] == "Receipt reprinted."
    finally:
        _unmount(view)


def keys(view, text: str, gap: int = 10, at: list[int] = [1000]) -> None:  # noqa: B006 - one clock for all
    """Type into the window as a scanner does, or slower."""
    at[0] += 1000
    for letter in text:
        code = Qt.Key.Key_Return if letter == "\r" else Qt.Key(ord(letter.upper()))
        event = QKeyEvent(QEvent.Type.KeyPress, code, Qt.KeyboardModifier.NoModifier, letter)
        event.setTimestamp(at[0])
        QCoreApplication.sendEvent(view, event)
        at[0] += gap


def basket(controller: Controller) -> list[tuple[str, int]]:
    return [(line.product.key, line.quantity) for line in controller.sale.lines]


def test_a_scan_sells_and_typing_does_not(app: QGuiApplication) -> None:
    controller = Controller(scanner=KeyboardScanner())
    view = _mount(controller)
    try:
        controller.start("Alex")
        keys(view, "0001005\r")
        keys(view, "0001005\r")
        assert basket(controller) == [("coffee", 2000)]
        keys(view, "0001001\r", gap=90)
        assert basket(controller) == [("coffee", 2000)]
        keys(view, "5901234\r")
        assert "5901234" in controller.view["message"] and basket(controller) == [("coffee", 2000)]
        controller.till.put_product(replace(controller.products["bread"], hidden=True))
        keys(view, "0001001\r")
        assert "not on sale" in controller.view["message"] and basket(controller) == [("coffee", 2000)]
        keys(view, "0001003\r")  # none left: asks as a tap does
        assert controller.view["ask"] == "Cookie"
        keys(view, "0001005\r")
        assert controller.view["ask"] == "Cookie" and basket(controller) == [("coffee", 2000)]
    finally:
        _unmount(view)


def test_a_scan_reaches_no_field_panel_or_locked_screen(app: QGuiApplication) -> None:
    scanner = BarcodeScannerSimulator()
    controller = Controller(scanner=scanner)
    view = _mount(controller)

    def nothing_from_a_scan() -> None:
        before = basket(controller), controller._entry, controller.view["lock"], controller.view["naming"]
        scanner.scan("0001005")
        assert (basket(controller), controller._entry, controller.view["lock"], controller.view["naming"]) == before

    try:
        nothing_from_a_scan()  # nobody is signed in
        controller.start("Alex")
        controller.tap("bread")
        controller.typeQuantity(0)
        nothing_from_a_scan()
        assert "Not added" in controller.view["message"]
        controller.cancelEntry()
        controller.tap("cheese")
        nothing_from_a_scan()
        controller.cancelEntry()
        controller.openDiscount()
        nothing_from_a_scan()
        controller.closeDiscount()
        controller.openCustomAmount()  # asks for the passcode
        assert controller.view["lock"]
        nothing_from_a_scan()
        for digit in demo.ADMIN_PASSCODE:
            controller.lockKey(digit)
        controller.lockOk()
        wait_for_passcode(controller)
        assert controller.view["custom"]["open"]
        nothing_from_a_scan()
        controller.editCustomLabel()
        nothing_from_a_scan()
        controller.nameCancel()
        controller.cancelCustomAmount()
        controller.openDrawer("cash_drop")
        nothing_from_a_scan()
        controller.drawerCancel()
        controller.toggleParked()
        nothing_from_a_scan()
        controller.toggleParked()
        controller.go("pay")
        nothing_from_a_scan()
        controller.quickCash(500)
        controller.acceptCash()  # part paid, so the basket is frozen
        controller.go("sell")
        nothing_from_a_scan()
    finally:
        _unmount(view)


def test_a_till_without_a_scanner_is_not_told_that_one_is_unplugged(app: QGuiApplication) -> None:
    c1 = Controller()
    assert c1.view["scannerProblem"] == ""
    c1.till.close()
    c2 = Controller(scanner=KeyboardScanner())
    assert c2.view["scannerProblem"] == ""
    c2.till.close()
    scanner = BarcodeScannerSimulator(connected=False)
    controller = Controller(scanner=scanner)
    view = _mount(controller)
    try:
        controller.start("Alex")
        assert controller.view["scannerProblem"] == UNPLUGGED_SCANNER_HINT
        controller.tap("bread")
        assert controller.view["count"] == 1
    finally:
        _unmount(view)


@ANSWERS
def test_a_printer_that_hangs_leaves_the_till_selling(
    app: QGuiApplication, monkeypatch: pytest.MonkeyPatch, gives_up: bool
) -> None:
    monkeypatch.setattr("napos.ui.controller.PRINTER_WAIT", 0.2 if gives_up else LONGER_THAN_HELD)
    stuck, answered = threading.Event(), threading.Event()

    def print_receipt(lines: tuple[str, ...], reprint: bool = False) -> None:
        stuck.wait(HELD)
        answered.set()
        raise OSError("no paper")

    printer = ReceiptPrinterSimulator()
    monkeypatch.setattr(printer, "print_receipt", print_receipt)
    controller = Controller(printer=printer)
    view = _mount(controller)
    try:
        controller.start("Alex")
        controller.tap("bread")
        controller.go("pay")
        controller.quickCash(1000)
        controller.acceptCash()
        assert not answered.is_set()  # the screen did not wait for the printer
        assert controller.view["screen"] == "saved" and controller.view["saved"]["printing"]
        controller.newSale()
        controller.tap("coffee")  # and the clerk still hears of it
        if not gives_up:
            stuck.set()
        for _ in range(300):
            QTest.qWait(10)
            if controller.view["message"]:
                break
        assert "sale 1 did not print" in controller.view["message"] and controller.till.sale_count() == 1
        assert answered.is_set() != gives_up
        assert basket(controller) == [("coffee", 1000)]
    finally:
        stuck.set()
        _unmount(view)


def test_the_receipt_adds_up_with_discounts_and_two_payments(app: QGuiApplication) -> None:
    printer = ReceiptPrinterSimulator()
    controller = Controller(printer=printer)
    controller.start("Alex")
    controller.tap("bread")
    controller.sale.set_discount(Discount("code 555", points=1000))
    controller.go("pay")
    controller.quickCash(300)
    controller.acceptCash()
    controller.quickCash(1000)
    controller.acceptCash()
    printed(controller)
    lines = printer.printed[0].lines
    assert "Discounts, taken off above  $0.65" in lines and "Total  $5.85" in lines
    assert "Cash  $3.00" in lines and "Cash  $10.00" in lines and lines[-1] == "Change  $7.15"


def test_only_the_demo_simulates_devices_and_it_says_so(app: QGuiApplication, tmp_path: Path) -> None:
    def sell(controller: Controller) -> dict:
        controller.start("Alex")
        controller.tap("bread")
        controller.go("pay")
        controller.quickCash(1000)
        controller.acceptCash()
        printed(controller)
        return controller.view["saved"]

    demo_ctrl = controller_for(None)
    shown = sell(demo_ctrl)
    demo_ctrl.till.close()
    assert "simulated" in shown["simulated"] and shown["canReprint"]
    till, _ = open_past_setup(tmp_path)
    try:
        trial = controller_for(till)
        shown = sell(trial)
        assert trial.printer is None and not till.has_drawer
        assert not (shown["simulated"] or shown["canReprint"] or shown["printerAlert"] or shown["drawerAlert"])
    finally:
        till.close()


def test_demo_simulates_a_connected_scale_and_trial_does_not(app: QGuiApplication, tmp_path: Path) -> None:
    demo_controller = controller_for(None)
    assert isinstance(demo_controller.scale, ScaleSimulator)
    assert demo_controller.scale.connected
    demo_controller.start("Alex")
    demo_controller.tap("cheese")
    weigh = demo_controller.view["weigh"]
    assert weigh["mode"] == "scale"
    assert weigh["scaleConnected"]
    assert weigh["valid"]
    assert not weigh["blocked"]
    demo_controller.acceptEntry()
    assert basket(demo_controller) == [("cheese", 350)]
    demo_controller.till.close()

    till, _ = open_past_setup(tmp_path)
    try:
        trial = controller_for(till)
        assert trial.scale is None
    finally:
        till.close()


def test_a_new_till_is_set_up_and_a_day_closed_by_touch(app: QGuiApplication, tmp_path: Path) -> None:
    till = open_trial(tmp_path, demo.PRODUCTS, demo.TAX, demo.people())
    scanner = BarcodeScannerSimulator()
    controller = Controller(till, scanner=scanner)
    view = _mount(controller)

    def tap(x: int, y: int) -> None:
        click_view(view, x, y)

    try:
        assert controller.view["screen"] == "setup"
        tap(*_centre(view, "setupConfirmBtn"))  # the key is written down
        for _ in range(2):
            for _ in range(4):
                tap(690, 405)  # 1
            tap(920, 485)  # OK
        wait_for_passcode(controller)
        assert controller.view["screen"] == "start" and not till.needs_setup
        clerk = next(item for item in _drawn(view) if item.property("text") == "Alex")
        middle = clerk.mapToScene(QPointF(clerk.width() / 2, clerk.height() / 2))
        tap(int(middle.x()), int(middle.y()))
        assert controller.view["screen"] == "sell"
        scanner.scan("777888999")
        assert controller.view["unknownCode"] == "777888999"
        dismiss = _centre(view, "unknownDismissBtn")
        for _ in range(3):
            tap(*dismiss)  # Dismiss, and again by mistake
        assert controller.view["unknownCode"] == "" and controller.view["count"] == 0
        controller.go("close")
        for _ in range(4):
            controller.lockKey("1")
        controller.lockOk()
        wait_for_passcode(controller)
        assert controller.view["screen"] == "close"
        tap(780, 452)  # 0
        tap(708, 540)  # Save count
        assert controller.view["close"]["canFinish"]
        tap(916, 540)  # Finish day
        assert controller.view["screen"] == "close_done" and till.day_totals().since
        tap(512, 720)  # Done
        assert controller.view["screen"] == "start" and till.day_totals().since
    finally:
        _unmount(view)


def test_a_drawer_that_stays_shut_is_said_on_the_saved_refund(app: QGuiApplication) -> None:
    drawer = CashDrawerSimulator()
    controller = Controller(demo_till(drawer))
    view = _mount(controller)
    try:
        controller.start("Alex")
        controller.tap("coffee")
        controller.go("pay")
        controller.quickCash(0)
        controller.acceptCash()
        controller.newSale()
        controller.go("refund")
        for digit in demo.ADMIN_PASSCODE:
            controller.lockKey(digit)
        controller.lockOk()
        wait_for_passcode(controller)
        controller.refundOpen(1)
        controller.refundAll(True)
        controller.refundReason("Damaged or spoiled")
        controller.refundReview()
        drawer.connected = False
        controller.refundConfirm()
        settled(controller)
        QTest.qWait(30)

        def shown(item: QQuickItem) -> list[str]:
            texts = [str(item.property("text"))] if item.isVisible() and item.property("text") else []
            return texts + [text for child in item.childItems() for text in shown(child)]

        assert "Refund saved. Give back:" in shown(view.rootObject())
        assert any("did not open" in text for text in shown(view.rootObject()))
    finally:
        _unmount(view)


def texts(view) -> list[str]:
    QTest.qWait(40)
    found, items = [], [view.rootObject()]
    while items:
        item = items.pop()
        if item.isVisible():
            items += item.childItems()
            if isinstance(item.property("text"), str):
                found.append(item.property("text"))
    return found


def unlock(controller: Controller) -> None:
    for digit in demo.ADMIN_PASSCODE:
        controller.lockKey(digit)
    controller.lockOk()
    wait_for_passcode(controller)


def test_a_scan_that_adds_nothing_is_said_on_every_selling_screen(app: QGuiApplication) -> None:
    scanner = BarcodeScannerSimulator()
    scale = ScaleSimulator()
    controller = Controller(scale=scale, scanner=scanner)
    view = _mount(controller)

    def said() -> bool:
        scanner.scan("0001005")
        return any(text.startswith("Not added") for text in texts(view))

    try:
        controller.start("Alex")
        controller.tap("cheese")  # nothing on the scale yet, which is also said there
        assert controller.view["weigh"]["mode"] == "scale" and controller.view["weigh"]["blocked"] and said()
        controller.useManualWeight()
        assert controller.view["weigh"]["blocked"] and said()
        controller.cancelEntry()
        controller.tap("bread")
        controller.go("pay")
        assert said()
        for mode in ("others", "voucher", "cash"):
            controller.payMode(mode)
            assert said(), mode
        controller.quickCash(500)
        controller.acceptCash()
        assert said() and "finish" in controller.view["message"].lower()
        controller.startReverse()
        assert said()
        controller.cancelReverse()
        controller.quickCash(500)
        controller.acceptCash()
        assert controller.view["screen"] == "saved" and said()
        assert controller.view["saved"]["change"] == "$3.50"
        controller.newSale()
        assert basket(controller) == [] and controller.view["message"] == ""
    finally:
        _unmount(view)


def test_a_barcode_is_scanned_into_its_field(app: QGuiApplication) -> None:
    controller = Controller(scanner=KeyboardScanner())
    view = _mount(controller)
    try:
        controller.start("Alex")
        controller.go("admin")
        unlock(controller)
        controller.pick("coffee")
        controller.editBarcode()
        keys(view, "0001001\r")  # the bread's
        assert controller.view["naming"]["text"] == "0001001"
        assert "Bread loaf already has that code" in controller.view["naming"]["message"]
        keys(view, "5901234\r")
        assert controller.view["naming"]["text"] == "5901234" and not controller.view["naming"]["message"]
        assert controller.products["coffee"].barcode == "0001005"  # not before OK
        controller.nameOk()
        assert controller.products["coffee"].barcode == "5901234"
        controller.renameProduct()  # no other field takes a scan
        controller._on_scan("0001001")
        assert controller.view["naming"]["text"] == "Coffee"
    finally:
        _unmount(view)


def test_an_unknown_code_is_given_to_a_product_already_there(app: QGuiApplication) -> None:
    scanner = BarcodeScannerSimulator()
    controller = Controller(scanner=scanner)
    view = _mount(controller)

    def tap(x: int, y: int) -> None:
        click_view(view, x, y)

    try:
        controller.start("Alex")
        controller.tap("bread")
        scanner.scan("5901234")
        QTest.qWait(40)
        tap(*_centre(view, "unknownAssignProductBtn"))
        assert controller.view["lock"]
        unlock(controller)
        assert controller.view["screen"] == "admin" and controller.view["admin"]["attaching"] == "5901234"
        controller.saveAttached()  # none is picked yet
        assert all(product.barcode != "5901234" for product in controller.products.values())
        controller.pick("coffee")
        assert any("0001005" in text and "replace" in text for text in texts(view))
        controller.saveAttached()
        assert controller.products["coffee"].barcode == "5901234" and not controller.view["admin"]["attaching"]
        controller.go("sell")
        scanner.scan("5901234")
        assert basket(controller) == [("bread", 1000), ("coffee", 1000)]

        scanner.scan("777888")
        controller.attachUnknownCode()
        unlock(controller)
        controller.openPicker("filter_category")
        controller.choose("")
        assert controller.view["admin"]["attaching"]
        controller.pick("bread")
        controller.openPicker("filter_group")
        controller.closePicker()
        assert controller.view["admin"]["attaching"]
        controller.cancelAttach()
        controller.saveAttached()
        assert controller.products["bread"].barcode == "0001001"
        controller.go("sell")
        scanner.scan("777888")
        controller.attachUnknownCode()
        unlock(controller)
        controller.pick("bread")
        controller.idle()  # an unattended screen forgets it
        unlock(controller)
        assert not controller.view["admin"]["attaching"]
    finally:
        _unmount(view)


def test_unknown_code_card_centers_over_dimmed_grid_without_clipping(app: QGuiApplication) -> None:
    scanner = BarcodeScannerSimulator()
    controller = Controller(scanner=scanner)
    view = _mount(controller)

    def tap(x: int, y: int) -> None:
        click_view(view, x, y)

    try:
        controller.start("Alex")
        scanner.scan("0009999")
        QTest.qWait(40)
        root = view.rootObject()
        assert root is not None

        grid_container = root.findChild(QQuickItem, "productGridContainer")
        card = root.findChild(QQuickItem, "unknownCodeCard")
        dismiss_btn = root.findChild(QQuickItem, "unknownDismissBtn")
        sell_message = root.findChild(QQuickItem, "sellMessage")
        assert grid_container is not None
        assert card is not None
        assert dismiss_btn is not None
        assert sell_message is not None

        grid_pos = grid_container.mapToScene(QPointF(0, 0))
        card_pos = card.mapToScene(QPointF(0, 0))
        assert grid_container.height() == 464
        assert card.isVisible()
        assert dismiss_btn.height() >= 64
        for name in ("unknownAddProductBtn", "unknownAssignProductBtn"):
            assert _named(view, name).height() >= 56, name
        items = [card]
        while items:
            item = items.pop()
            items += item.childItems()
            if item.isVisible() and item.property("font") is not None:
                assert item.property("font").pixelSize() >= 14, item.property("text")
        assert card_pos.x() >= grid_pos.x()
        assert card_pos.y() >= grid_pos.y()
        assert card_pos.x() + card.width() <= grid_pos.x() + grid_container.width()
        assert card_pos.y() + card.height() <= grid_pos.y() + grid_container.height()
        # The till still speaks while the card is up: the cart and header beside it are live.
        assert sell_message.isVisible()
        controller._emit("Something else to say.")
        assert "Something else to say." in texts(view)

        # Tapping the dimmed grid outside the card adds nothing.
        tap(int(grid_pos.x() + 20), int(grid_pos.y() + 20))
        assert controller.view["unknownCode"] == "0009999" and controller.view["count"] == 0

        # Triple-tapping Dismiss closes the card and the tap guard prevents hitting a tile underneath.
        dismiss_pos = dismiss_btn.mapToScene(QPointF(0, 0))
        dismiss_cx = int(dismiss_pos.x() + dismiss_btn.width() / 2)
        dismiss_cy = int(dismiss_pos.y() + dismiss_btn.height() / 2)
        for _ in range(3):
            tap(dismiss_cx, dismiss_cy)
        assert controller.view["unknownCode"] == "" and controller.view["count"] == 0

        # After the guard, one double-tap interval, tapping a product tile adds an item normally.
        guard = root.findChild(QObject, "dismissGuard")
        assert guard is not None
        assert guard.property("interval") == QGuiApplication.styleHints().mouseDoubleClickInterval()
        _past_double_tap()
        tap(int(grid_pos.x() + 70), int(grid_pos.y() + 55))
        assert controller.view["count"] == 1

        # A very long barcode stays inside the 464px container without overflowing.
        scanner.scan("9" * 64)
        QTest.qWait(40)
        long_card_pos = card.mapToScene(QPointF(0, 0))
        assert long_card_pos.y() >= grid_pos.y()
        assert long_card_pos.y() + card.height() <= grid_pos.y() + grid_container.height()
        controller.dismissUnknownCode()
        QTest.qWait(40)

        # With zero matching products, "No matching products" stays hidden behind the unknown-code scrim.
        controller.openSearch()
        for ch in "zzzznoitem":
            controller.nameKey(ch)
        controller.nameOk()
        QTest.qWait(30)
        assert "No matching products" in texts(view)
        scanner.scan("1234567890")
        QTest.qWait(40)
        assert "No matching products" not in texts(view)
    finally:
        _unmount(view)


def _scene_rect(item: QQuickItem) -> QRectF:
    return item.mapRectToScene(QRectF(0, 0, item.width(), item.height()))


def _lock_button(view, text: str) -> QQuickItem:
    return next(
        item
        for item in _drawn(view)
        if item.metaObject().className().startswith("Btn_") and item.property("text") == text
    )


def _shared_point(first: QRectF, second: QRectF) -> tuple[int, int]:
    shared = first.intersected(second)
    assert shared.width() >= 4 and shared.height() >= 4, (first, second)
    return int(shared.center().x()), int(shared.center().y())


def _second_tap(view, x: int, y: int) -> None:
    """A click that does not wait for the input shield, as the second of a double tap does not."""
    QTest.mouseClick(view, Qt.MouseButton.LeftButton, pos=QPoint(x, y))
    QTest.qWait(30)


def _drawn(view) -> list[QQuickItem]:
    found, items = [], [view.rootObject()]
    while items:
        item = items.pop()
        if item.isVisible():
            found.append(item)
            items += item.childItems()
    return found


@pytest.mark.parametrize("key", ["Cancel", "0"])
def test_a_double_tap_on_assign_to_product_does_nothing_on_the_passcode_screen(app: QGuiApplication, key: str) -> None:
    """The button lies under the passcode keypad's 0 and Cancel, so one tap too many must count for nothing."""
    scanner = BarcodeScannerSimulator()
    controller = Controller(scanner=scanner)
    view = _mount(controller)
    try:
        controller.start("Alex")
        scanner.scan("9" * 64)  # a long code, which puts the button lowest
        QTest.qWait(40)
        button = _scene_rect(_named(view, "unknownAssignProductBtn"))
        click_view(view, int(button.center().x()), int(button.center().y()))
        QTest.qWait(40)
        point = _shared_point(button, _scene_rect(_lock_button(view, key)))
        if key == "0":  # the second tap of asking would type a digit
            controller.lockCancel()
            _past_double_tap()
            click_view(view, *point)
            _second_tap(view, *point)
            assert controller.view["lock"] and controller.view["lock"]["digitCount"] == 0
        else:  # the second tap of Cancel would ask again
            _past_double_tap()
            click_view(view, *point)
            assert not controller.view["lock"]
            _second_tap(view, *point)
            assert not controller.view["lock"]
        _past_double_tap()
        click_view(view, *point)  # a tap made after the pause counts
        assert controller.view["lock"]
        assert controller.view["lock"]["digitCount"] == (1 if key == "0" else 0)
    finally:
        _unmount(view)


def test_a_cash_refund_without_a_drawer_says_to_open_it_with_the_key(app: QGuiApplication, tmp_path: Path) -> None:
    till, _ = open_past_setup(tmp_path)
    till.keep([replace(till.admins()[0], passcode=hash_passcode(demo.ADMIN_PASSCODE))])
    controller = Controller(till)
    view = _mount(controller)
    try:
        controller.start("Alex")
        for debit in (False, True):
            controller.tap("coffee")
            controller.go("pay")
            if debit:
                controller.paying.startCard()
                controller.cardResult("approved")
            else:
                controller.quickCash(0)
                controller.acceptCash()
            controller.newSale()
        controller.go("refund")
        unlock(controller)
        for number, key in ((1, True), (2, False)):
            controller.refundOpen(number)
            controller.refundAll(True)
            controller.refundReason("Damaged or spoiled")
            controller.refundReview()
            controller.refundConfirm()
            assert controller.view["refund"]["mode"] == "done"
            assert ("Open the drawer with its key." in texts(view)) == key
            controller.refundBack()
    finally:
        _unmount(view)
        till.close()


class BlockingDrawer(CashDrawerSimulator):
    def __init__(self, pulse: Callable[[], object]) -> None:
        super().__init__()
        self._pulse = pulse

    def open(self) -> None:
        self._pulse()


def test_drawer_pulses_run_off_the_qt_thread_across_all_cash_workflows(
    app: QGuiApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("napos.services.till.DRAWER_WAIT", LONGER_THAN_HELD)
    gate = threading.Event()
    pulse_threads: list[threading.Thread] = []
    answered: list[threading.Thread] = []

    def slow_drawer() -> None:
        pulse_threads.append(threading.current_thread())
        gate.wait(HELD)
        answered.append(threading.current_thread())

    controller = Controller(demo_till(BlockingDrawer(slow_drawer)))
    controller.start("Alex")

    def run_and_release(label: str, action) -> None:
        gate.clear()
        before = len(pulse_threads)
        action()
        # A passcode is checked first, so the pulse may not have started yet.
        while len(pulse_threads) == before and controller._bg_callbacks:
            QTest.qWait(10)
        assert len(answered) == before, f"{label} made the Qt thread wait for the drawer"
        gate.set()
        settled(controller)
        assert len(pulse_threads) == before + 1, f"{label} did not pulse the drawer"
        assert pulse_threads[-1] is not threading.main_thread(), f"{label} pulsed on the Qt main thread"

    # 1. Cash sale completion
    controller.tap("bread")
    controller.go("pay")
    controller.quickCash(1000)
    run_and_release("cash sale", controller.acceptCash)
    controller.newSale()

    # 2. Drawer event (No-Sale)
    controller.openDrawer("no_sale")
    controller.drawerReason("Make change")
    controller.drawerConfirm()
    for digit in demo.ADMIN_PASSCODE:
        controller.lockKey(digit)
    run_and_release("drawer event", controller.lockOk)
    controller.drawerCancel()

    # 3. Cash refund
    controller.go("refund")
    unlock(controller)
    controller.refundOpen(1)
    controller.refundAll(True)
    controller.refundReason("Damaged or spoiled")
    controller.refundReview()
    run_and_release("cash refund", controller.refundConfirm)
    controller.refundBack()

    # 4. Cash payment reversal
    controller.go("sell")
    controller.tap("bread")
    controller.go("pay")
    controller.quickCash(500)
    controller.acceptCash()
    controller.startReverse()
    controller.confirmReverse()
    for digit in demo.ADMIN_PASSCODE:
        controller.lockKey(digit)
    run_and_release("payment reversal", controller.lockOk)
    controller.clear()
    controller.clear()

    # 5. Cash payout & 6. Cash payout reversal
    controller.go("payouts")
    if controller.view["lock"]:
        unlock(controller)
    sam_id = next(p.id for p in controller._payout_service.payees.values() if p.name == "Sam")
    controller.payoutPayee(sam_id)
    controller.payoutRate(0)
    for digit in "10":
        controller.key(digit)
    controller.payoutFrom("cash")
    controller.payoutReview()
    controller.payoutConfirm()
    for digit in demo.ADMIN_PASSCODE:
        controller.lockKey(digit)
    run_and_release("cash payout", controller.lockOk)
    payout_id = controller._payouts.done.id  # type: ignore[union-attr]
    controller.payoutDone()
    controller.payoutTab("history")
    controller.payoutLook(payout_id)
    controller.payoutReverse()
    controller.payoutReason("Wrong amount")
    controller.payoutConfirm()
    for digit in demo.ADMIN_PASSCODE:
        controller.lockKey(digit)
    run_and_release("payout reversal", controller.lockOk)
    controller.payoutDone()

    # 7. Cash invoice payment & 8. Cash invoice undo
    controller.go("sell")
    controller.tap("bread")
    controller.go("pay")
    controller.paying.payInvoice()
    controller.paying.invoiceTypeCustomer()
    for ch in "alice":
        controller.nameKey(ch)
    controller.nameOk()
    controller.paying.acceptInvoice()
    invoice_number = int(controller.view["saved"]["receipt"])
    controller.newSale()
    controller.go("invoices")
    if controller.view["lock"]:
        unlock(controller)
    controller.invoiceLook(invoice_number)
    controller.invoicePay()
    controller.invoiceWay("Cash")
    controller.invoiceConfirm()
    for digit in demo.ADMIN_PASSCODE:
        controller.lockKey(digit)
    run_and_release("invoice cash payment", controller.lockOk)
    controller.invoiceDone()
    controller.invoiceUndo()
    controller.invoiceReason("Wrong invoice")
    controller.invoiceConfirm()
    for digit in demo.ADMIN_PASSCODE:
        controller.lockKey(digit)
    run_and_release("invoice cash undo", controller.lockOk)


@ANSWERS
def test_stalled_drawer_new_sale_preserves_state_and_surfaces_fallback_alert(
    app: QGuiApplication, monkeypatch: pytest.MonkeyPatch, gives_up: bool
) -> None:
    monkeypatch.setattr("napos.services.till.DRAWER_WAIT", 0.15 if gives_up else LONGER_THAN_HELD)
    stuck, answered = threading.Event(), threading.Event()

    def stalled() -> None:
        stuck.wait(HELD)
        answered.set()
        raise OSError("jammed")

    controller = Controller(demo_till(BlockingDrawer(stalled)))
    view = _mount(controller)
    try:
        controller.start("Alex")
        controller.tap("bread")
        controller.go("pay")
        controller.quickCash(1000)
        controller.acceptCash()
        assert not answered.is_set()  # the screen did not wait for the drawer
        assert controller.view["screen"] == "saved"
        assert controller.till.sale_count() == 1

        controller.newSale()
        controller.tap("coffee")
        if not gives_up:
            stuck.set()
        settled(controller)

        assert controller.view["screen"] == "sell"
        assert basket(controller) == [("coffee", 1000)]
        assert "did not open" in controller.view["message"]
        assert answered.is_set() != gives_up
    finally:
        stuck.set()
        _unmount(view)


def test_disconnected_drawer_commits_and_surfaces_alerts_across_all_cash_workflows(app: QGuiApplication) -> None:
    drawer = CashDrawerSimulator(connected=False)
    controller = Controller(demo_till(drawer))
    controller.start("Alex")

    # 1. Cash sale -> saved.drawerAlert
    controller.tap("bread")
    controller.go("pay")
    controller.quickCash(1000)
    controller.acceptCash()
    settled(controller)
    assert controller.till.sale_count() == 1
    assert "Cash drawer is unplugged" in controller.view["saved"]["drawerAlert"]
    controller.newSale()

    # 2. Drawer event -> drawer.message
    controller.openDrawer("no_sale")
    controller.drawerReason("Make change")
    controller.drawerConfirm()
    unlock(controller)
    settled(controller)
    assert controller.till.day_totals().events == 1
    assert "Cash drawer is unplugged" in controller.view["drawer"]["message"]
    controller.drawerCancel()

    # 3. Cash refund -> fallback message on refund done screen
    controller.go("refund")
    unlock(controller)
    controller.refundOpen(1)
    controller.refundAll(True)
    controller.refundReason("Damaged or spoiled")
    controller.refundReview()
    controller.refundConfirm()
    settled(controller)
    assert controller.view["refund"]["mode"] == "done"
    assert "Cash drawer is unplugged" in controller.view["message"]
    controller.refundBack()

    # 4. Cash payment reversal -> reversal message with drawer error
    controller.go("sell")
    controller.tap("bread")
    controller.go("pay")
    controller.quickCash(500)
    controller.acceptCash()
    controller.startReverse()
    controller.confirmReverse()
    unlock(controller)
    settled(controller)
    assert "Payments reversed" in controller.view["message"]
    assert "Cash drawer is unplugged" in controller.view["message"]
    controller.clear()

    # 5. Cash payout -> payouts.done.drawer & failed
    controller.go("payouts")
    if controller.view["lock"]:
        unlock(controller)
    sam_id = next(p.id for p in controller._payout_service.payees.values() if p.name == "Sam")
    controller.payoutPayee(sam_id)
    controller.payoutRate(0)
    for digit in "10":
        controller.key(digit)
    controller.payoutFrom("cash")
    controller.payoutReview()
    controller.payoutConfirm()
    unlock(controller)
    settled(controller)
    done = controller.view["payouts"]["done"]
    assert done["failed"] and "Cash drawer is unplugged" in done["drawer"]
    payout_id = controller._payouts.done.id  # type: ignore[union-attr]
    controller.payoutDone()

    # 6. Cash payout reversal -> payouts.done.drawer & failed
    controller.payoutTab("history")
    controller.payoutLook(payout_id)
    controller.payoutReverse()
    controller.payoutReason("Wrong amount")
    controller.payoutConfirm()
    unlock(controller)
    settled(controller)
    rev_done = controller.view["payouts"]["done"]
    assert rev_done["failed"] and "Cash drawer is unplugged" in rev_done["drawer"]
    controller.payoutDone()

    # 7. Cash invoice payment -> invoices.done.drawer
    controller.go("sell")
    controller.tap("bread")
    controller.go("pay")
    controller.paying.payInvoice()
    controller.paying.invoiceTypeCustomer()
    for ch in "bob":
        controller.nameKey(ch)
    controller.nameOk()
    controller.paying.acceptInvoice()
    invoice_number = int(controller.view["saved"]["receipt"])
    controller.newSale()
    controller.go("invoices")
    if controller.view["lock"]:
        unlock(controller)
    controller.invoiceLook(invoice_number)
    controller.invoicePay()
    controller.invoiceWay("Cash")
    controller.invoiceConfirm()
    unlock(controller)
    settled(controller)
    assert "Cash drawer is unplugged" in controller.view["invoices"]["done"]["drawer"]
    controller.invoiceDone()

    # 8. Cash invoice undo -> invoices.done.drawer
    controller.invoiceUndo()
    controller.invoiceReason("Wrong invoice")
    controller.invoiceConfirm()
    unlock(controller)
    settled(controller)
    assert "Cash drawer is unplugged" in controller.view["invoices"]["done"]["drawer"]
    assert drawer.pulses == 0


class FlakyTransport:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.sent: list[bytes] = []

    def send(self, data: bytes, *, deadline: float | None = None) -> None:
        if self.fail:
            raise DeviceError("Printer offline.", code="printer_offline")
        self.sent.append(data)

    def probe(self, *, deadline: float | None = None) -> PrinterReadiness:
        if self.fail:
            return PrinterReadiness("offline", "Printer offline.")
        return PrinterReadiness("ready")


def test_reconnected_printer_drawer_clears_fault_without_key_warning(app: QGuiApplication) -> None:
    transport = FlakyTransport()
    drawer = PrinterDrawer(transport)
    controller = Controller(demo_till(drawer))
    controller.start("Alex")

    def break_drawer() -> None:
        transport.fail = True
        with pytest.raises(DeviceError):
            drawer.open()
        assert not drawer.connected
        assert controller.till.has_drawer

    def run_no_sale() -> None:
        controller.openDrawer("no_sale")
        controller.drawerReason("Make change")
        controller.drawerConfirm()
        unlock(controller)
        settled(controller)

    def run_cash_drop() -> None:
        controller.openDrawer("cash_drop")
        for digit in "10":
            controller.key(digit)
        controller.drawerReason("Safe drop")
        controller.drawerConfirm()
        unlock(controller)
        settled(controller)

    def create_invoice(name: str) -> int:
        controller.go("sell")
        controller.tap("bread")
        controller.go("pay")
        controller.paying.payInvoice()
        controller.paying.invoiceTypeCustomer()
        for ch in name:
            controller.nameKey(ch)
        controller.nameOk()
        controller.paying.acceptInvoice()
        number = int(controller.view["saved"]["receipt"])
        controller.newSale()
        return number

    def pay_cash_payout() -> int:
        sam_id = next(p.id for p in controller._payout_service.payees.values() if p.name == "Sam")
        controller.payoutPayee(sam_id)
        controller.payoutRate(0)
        for digit in "10":
            controller.key(digit)
        controller.payoutFrom("cash")
        controller.payoutReview()
        controller.payoutConfirm()
        unlock(controller)
        settled(controller)
        assert controller._payouts.done is not None
        return controller._payouts.done.id

    # 1. No-Sale: broken transport surfaces error; reconnected transport clears fault with no key warning.
    transport.fail = True
    run_no_sale()
    assert not drawer.connected
    assert "Printer offline." in controller.view["drawer"]["message"]
    assert "Open the drawer with its key." not in controller.view["drawer"]["message"]
    assert transport.sent == []
    controller.drawerCancel()

    transport.fail = False
    run_no_sale()
    assert drawer.connected
    assert controller.view["drawer"]["message"] == ""
    assert transport.sent == [KICK_DRAWER]
    controller.drawerCancel()

    # 2. Cash Drop: broken transport surfaces error; reconnected transport clears fault with no key warning.
    transport.fail = True
    run_cash_drop()
    assert not drawer.connected
    assert "Printer offline." in controller.view["drawer"]["message"]
    assert "Open the drawer with its key." not in controller.view["drawer"]["message"]
    assert len(transport.sent) == 1
    controller.drawerCancel()

    transport.fail = False
    run_cash_drop()
    assert drawer.connected
    assert controller.view["drawer"]["message"] == ""
    assert len(transport.sent) == 2
    controller.drawerCancel()

    # 3. Cash invoice payment & undo: broken transport surfaces error; reconnected clears fault cleanly.
    invoice_number = create_invoice("claire")
    controller.go("invoices")
    if controller.view["lock"]:
        unlock(controller)
    controller.invoiceLook(invoice_number)

    transport.fail = True
    controller.invoicePay()
    controller.invoiceWay("Cash")
    controller.invoiceConfirm()
    unlock(controller)
    settled(controller)
    assert not drawer.connected
    assert "Printer offline." in controller.view["invoices"]["done"]["drawer"]
    assert len(transport.sent) == 2
    controller.invoiceDone()

    transport.fail = False
    controller.invoiceUndo()
    controller.invoiceReason("Wrong invoice")
    controller.invoiceConfirm()
    unlock(controller)
    settled(controller)
    assert drawer.connected
    assert controller.view["invoices"]["done"]["drawer"] == ""
    assert len(transport.sent) == 3
    controller.invoiceDone()

    break_drawer()
    transport.fail = False
    controller.invoicePay()
    controller.invoiceWay("Cash")
    controller.invoiceConfirm()
    unlock(controller)
    settled(controller)
    assert drawer.connected
    assert controller.view["invoices"]["done"]["drawer"] == ""
    assert len(transport.sent) == 4
    controller.invoiceDone()

    # 4. Cash payout & reversal: broken transport surfaces error; reconnected clears fault cleanly.
    controller.go("payouts")
    if controller.view["lock"]:
        unlock(controller)

    transport.fail = True
    payout_id = pay_cash_payout()
    done = controller.view["payouts"]["done"]
    assert not drawer.connected
    assert done["failed"] and "Printer offline." in done["drawer"]
    assert len(transport.sent) == 4
    controller.payoutDone()

    transport.fail = False
    controller.payoutTab("history")
    controller.payoutLook(payout_id)
    controller.payoutReverse()
    controller.payoutReason("Wrong amount")
    controller.payoutConfirm()
    unlock(controller)
    settled(controller)
    rev_done = controller.view["payouts"]["done"]
    assert drawer.connected
    assert not rev_done["failed"] and rev_done["drawer"] == ""
    assert len(transport.sent) == 5
    controller.payoutDone()

    break_drawer()
    transport.fail = False
    controller.payoutTab("pay")
    pay_cash_payout()
    done = controller.view["payouts"]["done"]
    assert drawer.connected
    assert not done["failed"] and done["drawer"] == ""
    assert transport.sent == [KICK_DRAWER] * 6
    controller.payoutDone()


@pytest.mark.parametrize(
    ("drawer_kind", "expected"),
    [
        ("none", "Open the drawer with its key."),
        ("simulated", "The demo has a simulated drawer, so nothing opened."),
    ],
)
def test_drawer_guidance_without_drawer_and_with_simulated_drawer(
    app: QGuiApplication, drawer_kind: str, expected: str
) -> None:
    till = demo_till(CashDrawerSimulator())
    if drawer_kind == "none":
        till.use_drawer(None)
    controller = Controller(till)
    controller.start("Alex")

    # No-Sale
    controller.openDrawer("no_sale")
    controller.drawerReason("Make change")
    controller.drawerConfirm()
    unlock(controller)
    settled(controller)
    assert controller.view["drawer"]["message"] == expected
    controller.drawerCancel()

    # Cash Drop
    controller.openDrawer("cash_drop")
    for digit in "10":
        controller.key(digit)
    controller.drawerReason("Safe drop")
    controller.drawerConfirm()
    unlock(controller)
    settled(controller)
    assert controller.view["drawer"]["message"] == expected
    controller.drawerCancel()

    # Cash invoice payment
    controller.tap("bread")
    controller.go("pay")
    controller.paying.payInvoice()
    controller.paying.invoiceTypeCustomer()
    for ch in "dana":
        controller.nameKey(ch)
    controller.nameOk()
    controller.paying.acceptInvoice()
    invoice_number = int(controller.view["saved"]["receipt"])
    controller.newSale()
    controller.go("invoices")
    if controller.view["lock"]:
        unlock(controller)
    controller.invoiceLook(invoice_number)
    controller.invoicePay()
    controller.invoiceWay("Cash")
    controller.invoiceConfirm()
    unlock(controller)
    settled(controller)
    assert controller.view["invoices"]["done"]["drawer"] == expected
    controller.invoiceDone()

    # Cash payout
    controller.go("payouts")
    if controller.view["lock"]:
        unlock(controller)
    sam_id = next(p.id for p in controller._payout_service.payees.values() if p.name == "Sam")
    controller.payoutPayee(sam_id)
    controller.payoutRate(0)
    for digit in "10":
        controller.key(digit)
    controller.payoutFrom("cash")
    controller.payoutReview()
    controller.payoutConfirm()
    unlock(controller)
    settled(controller)
    done = controller.view["payouts"]["done"]
    assert not done["failed"] and done["drawer"] == expected
    controller.payoutDone()


def test_devices_screen_renders_live_printer_readiness_on_scan_selection_and_test_print(
    app: QGuiApplication, tmp_path: Path
) -> None:
    from napos.devices.base import readiness_error
    from napos.devices.hardware import Devices, Hardware
    from napos.devices.printer import EscposPrinter
    from napos.domain.devices import DeviceSettings

    class ProbingTransport:
        def __init__(self, readiness: PrinterReadiness) -> None:
            self.readiness = readiness
            self.sent: list[bytes] = []

        def probe(self, *, deadline: float | None = None) -> PrinterReadiness:
            return self.readiness

        def send(self, data: bytes, *, deadline: float | None = None) -> None:
            problem = readiness_error(self.readiness)
            if problem is not None:
                raise problem
            self.sent.append(data)

    first = ProbingTransport(PrinterReadiness("paper_out", "The printer is out of paper."))
    second = ProbingTransport(PrinterReadiness("ready", drawer_open=False))
    third = ProbingTransport(PrinterReadiness("unknown"))

    class ProbingHardware(Hardware):
        def printers(self) -> list[str]:
            return ["Front printer", "Back printer", "Write-only printer"]

        def ports(self) -> list[str]:
            return []

        def open(self, settings: DeviceSettings) -> Devices:
            if settings.printer == "Front printer":
                return Devices(EscposPrinter(first, settings.columns), PrinterDrawer(first), None)
            if settings.printer == "Back printer":
                return Devices(EscposPrinter(second, settings.columns), PrinterDrawer(second), None)
            if settings.printer == "Write-only printer":
                return Devices(EscposPrinter(third, settings.columns), PrinterDrawer(third), None)
            return Devices(None, None, None)

    till, _ = open_past_setup(tmp_path)
    till.keep([replace(till.admins()[0], passcode=hash_passcode(demo.ADMIN_PASSCODE))])
    till.set_devices(DeviceSettings(printer="Front printer", drawer=True))
    controller = controller_for(till, ProbingHardware())
    view = _mount(controller)
    try:
        controller.start("Alex")
        controller.go("devices")
        unlock(controller)
        settled(controller)

        # 1. After initial scan, pre-selected printer is probed off-thread and shows paper-out fault.
        assert controller.view["devices"]["printerStatus"] == "The printer is out of paper."
        assert controller.view["devices"]["printerStatusBad"] is True
        assert _named(view, "printerReadinessLabel").property("text") == "The printer is out of paper."

        # 2. Selecting another printer probes it off-thread and updates the rendered readiness text.
        controller.nextPrinter()
        settled(controller)
        assert controller.view["devices"]["printer"] == "Back printer"
        assert controller.view["devices"]["printerStatus"] == "Printer ready (drawer closed)."
        assert controller.view["devices"]["printerStatusGood"] is True
        assert _named(view, "printerReadinessLabel").property("text") == "Printer ready (drawer closed)."

        # 3. Print a test slip updates readiness when a fault occurs and again when resolved.
        second.readiness = PrinterReadiness("cover_open", "The printer cover is open.")
        controller.testPrinter()
        settled(controller)
        assert controller.view["devices"]["printerStatus"] == "The printer cover is open."
        assert controller.view["devices"]["printerStatusBad"] is True
        assert _named(view, "printerReadinessLabel").property("text") == "The printer cover is open."

        second.readiness = PrinterReadiness("ready")
        controller.testPrinter()
        settled(controller)
        assert controller.view["devices"]["printerStatus"] == "Printer ready."
        assert controller.view["devices"]["printerStatusGood"] is True
        assert _named(view, "printerReadinessLabel").property("text") == "Printer ready."

        # 4. A write-only / unsupported-probe transport accepts test print without fabricating green readiness.
        controller.nextPrinter()
        settled(controller)
        assert controller.view["devices"]["printer"] == "Write-only printer"
        assert controller.view["devices"]["printerStatus"] == "Printer status unavailable."
        assert controller.view["devices"]["printerStatusGood"] is False
        assert controller.view["devices"]["printerStatusBad"] is False

        controller.testPrinter()
        settled(controller)
        assert len(third.sent) == 1
        assert controller.view["devices"]["printerStatus"] == "Printer status unavailable."
        assert controller.view["devices"]["printerStatusGood"] is False
        assert controller.view["devices"]["printerStatusBad"] is False
        assert _named(view, "printerReadinessLabel").property("text") == "Printer status unavailable."
    finally:
        _unmount(view)
        controller.close()
        till.close()


@pytest.mark.parametrize("code", ["printer_status_unknown", "printer_cancel_unconfirmed"])
def test_sale_receipt_unconfirmed_code_shows_unconfirmed_banner_off_screen(
    app: QGuiApplication,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    code: str,
) -> None:
    assert app
    started, release = threading.Event(), threading.Event()
    printer = ReceiptPrinterSimulator()

    def fail_unconfirmed(lines: tuple[str, ...], *, reprint: bool = False) -> None:
        started.set()
        release.wait(2.0)
        raise DeviceError("Printer state uncertain.", code=code)

    monkeypatch.setattr(printer, "print_receipt", fail_unconfirmed)
    controller = Controller(printer=printer)
    try:
        controller.start("Alex")
        controller.tap("bread")
        controller.go("pay")
        controller.quickCash(1000)
        with caplog.at_level(logging.WARNING, logger="napos.ui.controller"):
            controller.acceptCash()
            assert started.wait(1.0)
            controller.newSale()
            release.set()
            for _ in range(300):
                QTest.qWait(10)
                if controller.view["message"]:
                    break

        assert controller.view["message"] == "Receipt 1 unconfirmed. Check the printer and its queue."
        assert any(
            record.name == "napos.ui.controller" and record.getMessage() == f"the receipt did not print: {code}"
            for record in caplog.records
        )
    finally:
        release.set()
        controller.close()
        controller.till.close()
