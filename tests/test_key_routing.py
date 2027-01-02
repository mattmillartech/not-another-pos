"""Context-aware physical key routing, scanner gating, and expanded NameScreen tests."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt, QUrl
from PySide6.QtGui import QGuiApplication, QKeyEvent
from PySide6.QtQuick import QQuickItem, QQuickView
from PySide6.QtTest import QTest
from trial import wait_for_passcode
from ui_helpers import wait_out_shield

from napos import demo
from napos.devices import KeyboardScanner
from napos.services.till import open_trial
from napos.ui.controller import NAME_KEYS, Controller
from napos.ui.window import make_view


def _mount(controller: Controller) -> QQuickView:
    view = make_view(controller)
    view.show()
    QTest.qWait(40)
    return view


def _unmount(view: QQuickView) -> None:
    view.setSource(QUrl())
    view.close()
    QTest.qWait(20)


@pytest.fixture
def mounted(app: QGuiApplication) -> Iterator[tuple[Controller, QQuickView]]:
    controller = Controller(scanner=KeyboardScanner())
    view = _mount(controller)
    try:
        yield controller, view
    finally:
        _unmount(view)


_CLOCK = [1000]


def _send_key(
    view: QQuickView,
    key: Qt.Key,
    text: str = "",
    *,
    modifiers: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier,
    gap: int = 120,
    repeated: bool = False,
) -> None:
    _CLOCK[0] += gap
    event = QKeyEvent(QEvent.Type.KeyPress, key, modifiers, text, repeated)
    event.setTimestamp(_CLOCK[0])
    QCoreApplication.sendEvent(view, event)


def _type_text(view: QQuickView, text: str, *, gap: int = 120) -> None:
    _CLOCK[0] += 1000
    for ch in text:
        if ch == "\r":
            key = Qt.Key.Key_Return
        elif ch == "\t":
            key = Qt.Key.Key_Tab
        elif ch == "\b":
            key = Qt.Key.Key_Backspace
        else:
            key = Qt.Key(ord(ch.upper()))
        _send_key(view, key, ch if ch != "\b" else "", gap=gap)


def _unlock(controller: Controller) -> None:
    for digit in demo.ADMIN_PASSCODE:
        controller.lockKey(digit)
    controller.lockOk()
    wait_for_passcode(controller)


def _items(root: QQuickItem) -> list[QQuickItem]:
    found = [root]
    for child in root.childItems():
        found.extend(_items(child))
    return found


def _tap_button(view: QQuickView, screen: QQuickItem, label: str) -> None:
    for item in _items(screen):
        if item.isVisible() and item.property("text") == label:
            center = item.mapToScene(QPoint(int(item.width() // 2), int(item.height() // 2)))
            wait_out_shield(view)
            QTest.mouseClick(view, Qt.MouseButton.LeftButton, pos=QPoint(int(center.x()), int(center.y())))
            QTest.qWait(20)
            return
    raise AssertionError(f"button {label!r} not found")


# ----- NAME_KEYS and nameClear -----


def test_name_keys_includes_expanded_punctuation() -> None:
    for ch in "#@$%:_+":
        assert ch in NAME_KEYS


def test_name_screen_touch_punctuation_and_clear(mounted: tuple[Controller, QQuickView]) -> None:
    controller, view = mounted
    controller.start("Alex")
    controller.go("admin")
    _unlock(controller)
    controller.pick("coffee")
    controller.renameProduct()
    QTest.qWait(30)
    assert controller.view["naming"]["text"] == "Coffee"
    screen = view.rootObject().findChild(QQuickItem, "nameScreen")
    assert screen is not None

    # Tap Clear button on NameScreen.qml
    _tap_button(view, screen, "Clear")
    assert controller.view["naming"]["text"] == ""

    # Tap each new punctuation key on NameScreen.qml
    for ch in "#@$%:_+":
        _tap_button(view, screen, ch)
    assert controller.view["naming"]["text"] == "#@$%:_+"

    # Clear again via slot
    controller.nameClear()
    assert controller.view["naming"]["text"] == ""


def test_name_screen_touch_network_printer_brackets_and_ipv6_port(tmp_path: Path, app: QGuiApplication) -> None:
    from trial import open_past_setup
    from ui_helpers import admin

    from napos.devices.hardware import Devices, Hardware
    from napos.domain.devices import DeviceSettings

    class StubHardware(Hardware):
        def printers(self) -> list[str]:
            return []

        def ports(self) -> list[str]:
            return []

        def open(self, settings: DeviceSettings) -> Devices:
            return Devices(None, None, None)

    till, _ = open_past_setup(tmp_path / "shop")
    controller = Controller(till=till, hardware=StubHardware())
    view = _mount(controller)
    try:
        controller.start("Alex")
        admin(controller, "devices")
        controller.editNetworkPrinter()
        QTest.qWait(30)
        screen = view.rootObject().findChild(QQuickItem, "nameScreen")
        assert screen is not None

        for ch in "[::1]:9101":
            _tap_button(view, screen, ch)
        assert controller.view["naming"]["text"] == "[::1]:9101"
        _tap_button(view, screen, "OK")
        assert controller.view["naming"] == {}
        assert controller.till.devices.printer == "tcp://[::1]:9101"
    finally:
        _unmount(view)
        controller.close()
        till.close()


# ----- NameScreen physical keyboard routing -----


def test_name_screen_physical_keyboard_typing_backspace_clear_enter_and_escape(
    mounted: tuple[Controller, QQuickView],
) -> None:
    controller, view = mounted
    controller.start("Alex")
    controller.tap("bread")
    controller.go("pay")
    controller.payMode("others")
    controller.paying.payInvoice()
    controller.paying.invoiceTypeNote()
    assert controller.input_mode == "name"

    # Type a cheque/reference note with expanded punctuation and mixed case
    _type_text(view, "Chq #1042 a@b.com $5 +10% _ok:1")
    assert controller.view["naming"]["text"] == "Chq #1042 a@b.com $5 +10% _ok:1"

    # Backspace erases last char
    _send_key(view, Qt.Key.Key_Backspace)
    assert controller.view["naming"]["text"] == "Chq #1042 a@b.com $5 +10% _ok:"

    # Clear shortcuts: Delete, Ctrl+U, Ctrl+Backspace
    _send_key(view, Qt.Key.Key_Delete)
    assert controller.view["naming"]["text"] == ""

    _type_text(view, "temp")
    _send_key(view, Qt.Key.Key_U, modifiers=Qt.KeyboardModifier.ControlModifier)
    assert controller.view["naming"]["text"] == ""

    _type_text(view, "again")
    _send_key(view, Qt.Key.Key_Backspace, modifiers=Qt.KeyboardModifier.ControlModifier)
    assert controller.view["naming"]["text"] == ""

    # Type final note and confirm with Enter
    _type_text(view, "#1042")
    _send_key(view, Qt.Key.Key_Return, "\r")
    assert not controller.view["naming"]
    assert controller.view["pay"]["invoice"]["note"] == "#1042"

    # Escape cancels NameScreen without saving
    controller.paying.invoiceTypeNote()
    _send_key(view, Qt.Key.Key_Delete)
    _type_text(view, "discard me")
    _send_key(view, Qt.Key.Key_Escape)
    assert not controller.view["naming"]
    assert controller.view["pay"]["invoice"]["note"] == "#1042"


# ----- Barcode naming modal: scan bursts vs manual typing -----


def test_barcode_naming_accepts_fast_scan_and_manual_typing(mounted: tuple[Controller, QQuickView]) -> None:
    controller, view = mounted
    controller.start("Alex")
    controller.go("admin")
    _unlock(controller)
    controller.pick("coffee")
    controller.editBarcode()
    assert controller.input_mode == "barcode"

    # Fast scanner burst populates the field without confirming OK
    _type_text(view, "5901234\r", gap=10)
    assert controller.view["naming"]["text"] == "5901234"
    assert controller.products["coffee"].barcode == "0001005"

    # Backspace and slow manual typing edit the barcode, Enter confirms it
    _send_key(view, Qt.Key.Key_Backspace)
    assert controller.view["naming"]["text"] == "590123"
    _type_text(view, "9", gap=120)
    assert controller.view["naming"]["text"] == "5901239"
    _send_key(view, Qt.Key.Key_Return, "\r", gap=120)
    assert not controller.view["naming"]
    assert controller.products["coffee"].barcode == "5901239"

    # Escape cancels barcode modal
    controller.editBarcode()
    _send_key(view, Qt.Key.Key_Delete)
    _type_text(view, "999999", gap=120)
    _send_key(view, Qt.Key.Key_Escape)
    assert not controller.view["naming"]
    assert controller.products["coffee"].barcode == "5901239"


def _open_naming_modal(controller: Controller, mode: str) -> None:
    controller.start("Alex")
    if mode == "barcode":
        controller.go("admin")
        _unlock(controller)
        controller.pick("coffee")
        controller.editBarcode()
    else:
        controller.tap("bread")
        controller.go("pay")
        controller.payMode("others")
        controller.paying.payInvoice()
        controller.paying.invoiceTypeNote()
    assert controller.input_mode == mode


@pytest.mark.parametrize("mode", ["name", "barcode"])
def test_naming_modal_cursor_navigation_and_auto_repeat(
    mounted: tuple[Controller, QQuickView],
    mode: str,
) -> None:
    controller, view = mounted
    _open_naming_modal(controller, mode)

    _send_key(view, Qt.Key.Key_Delete)
    _type_text(view, "1234", gap=120)
    assert controller.view["naming"]["text"] == "1234"

    # Left/Right move the insertion point one character at a time
    _send_key(view, Qt.Key.Key_Left)
    _send_key(view, Qt.Key.Key_Left)
    _type_text(view, "X", gap=120)
    assert controller.view["naming"]["text"] == "12X34"

    _send_key(view, Qt.Key.Key_Right)
    _type_text(view, "Y", gap=120)
    assert controller.view["naming"]["text"] == "12X3Y4"

    # Home/End jump to the start and end of the field
    _send_key(view, Qt.Key.Key_Home)
    _type_text(view, "A", gap=120)
    assert controller.view["naming"]["text"] == "A12X3Y4"

    _send_key(view, Qt.Key.Key_End)
    _type_text(view, "Z", gap=120)
    assert controller.view["naming"]["text"] == "A12X3Y4Z"

    # Auto-repeated Escape and Return are ignored (modal stays open)
    _send_key(view, Qt.Key.Key_Escape, repeated=True)
    assert controller.view["naming"]
    assert controller.view["naming"]["text"] == "A12X3Y4Z"

    _send_key(view, Qt.Key.Key_Return, "\r", repeated=True)
    assert controller.view["naming"]
    assert controller.view["naming"]["text"] == "A12X3Y4Z"

    # Non-repeated Return confirms the edit
    _send_key(view, Qt.Key.Key_Return, "\r", repeated=False)
    assert not controller.view["naming"]


@pytest.mark.parametrize("mode", ["name", "barcode"])
def test_naming_modal_ordinary_tab_forwards_and_scanner_tab_is_consumed(
    mounted: tuple[Controller, QQuickView],
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
) -> None:
    controller, view = mounted
    _open_naming_modal(controller, mode)
    _send_key(view, Qt.Key.Key_Delete)
    _type_text(view, "1234", gap=120)

    super_calls: list[tuple[Qt.Key, str]] = []
    original_key_press = QQuickView.keyPressEvent

    def _spy_super(self: QQuickView, event: QKeyEvent) -> None:
        super_calls.append((Qt.Key(event.key()), event.text()))
        original_key_press(self, event)

    monkeypatch.setattr(QQuickView, "keyPressEvent", _spy_super)

    # Ordinary non-burst Tab forwards to QML focus navigation in both modes
    _send_key(view, Qt.Key.Key_Tab, "\t", gap=120)

    assert controller.view["naming"]
    assert controller.view["naming"]["text"] == "1234"
    assert super_calls == [(Qt.Key.Key_Tab, "\t")]

    # Fast scanner burst ending with Tab is consumed by TillView (never forwarded to QML)
    super_calls.clear()
    _type_text(view, "5901234\t", gap=10)

    assert super_calls == []
    assert controller.view["naming"]
    if mode == "barcode":
        assert controller.view["naming"]["text"] == "5901234"
    else:
        assert controller.view["naming"]["text"] == "1234"


# ----- LockScreen and SetupScreen physical keyboard routing -----


def test_lock_screen_physical_keyboard(mounted: tuple[Controller, QQuickView]) -> None:
    controller, view = mounted
    controller.start("Alex")
    controller.go("admin")
    assert controller.input_mode == "lock"

    # Escape cancels lock screen
    _type_text(view, "12", gap=100)
    assert controller.view["lock"]["dots"].count("\u25cf") == 2
    _send_key(view, Qt.Key.Key_Escape)
    assert not controller.view["lock"]
    assert controller.view["screen"] == "sell"

    # Digits, Backspace, and Enter unlock
    controller.go("admin")
    assert controller.input_mode == "lock"
    _type_text(view, demo.ADMIN_PASSCODE + "9", gap=100)
    _send_key(view, Qt.Key.Key_Backspace)
    _send_key(view, Qt.Key.Key_Return, "\r")
    wait_for_passcode(controller)
    assert not controller.view["lock"]
    assert controller.view["screen"] == "admin"


def test_setup_screen_physical_keyboard(app: QGuiApplication, tmp_path: Path) -> None:
    till = open_trial(tmp_path / "shop", demo.PRODUCTS, demo.TAX, demo.people())
    controller = Controller(till=till, scanner=KeyboardScanner())
    view = _mount(controller)
    try:
        assert controller.view["screen"] == "setup"
        assert controller.input_mode == "setup"
        controller.setupToggleConfirm()

        # Enter passcode with backspace correction and confirm twice via Enter
        _type_text(view, "24680", gap=100)
        _send_key(view, Qt.Key.Key_Backspace)
        _send_key(view, Qt.Key.Key_Return, "\r")
        assert controller.view["screen"] == "setup"

        _type_text(view, "2468", gap=100)
        _send_key(view, Qt.Key.Key_Enter, "\r")
        wait_for_passcode(controller)
        assert controller.view["screen"] == "start"
    finally:
        _unmount(view)
        till.store.db.close()


# ----- Keypad screens and scanner gating -----


def test_keypad_physical_keyboard_across_screens(mounted: tuple[Controller, QQuickView]) -> None:
    controller, view = mounted
    controller.start("Alex")
    assert controller.input_mode == "scan"

    # Sell -> piece quantity keypad
    controller.tap("bread")
    controller.typeQuantity(0)
    assert controller.input_mode == "keypad"
    _type_text(view, "123", gap=10)
    _send_key(view, Qt.Key.Key_Backspace)
    assert controller.view["entry"] == "12"
    assert "Not added" not in controller.view["message"]
    controller.cancelEntry()

    # Sell -> custom amount keypad (with decimal)
    controller.openCustomAmount()
    _unlock(controller)
    assert controller.input_mode == "keypad"
    _type_text(view, "4.50", gap=10)
    assert controller.view["entry"] == "4.50"
    controller.cancelCustomAmount()

    # Sell -> discount code keypad
    controller.openDiscount()
    assert controller.input_mode == "keypad"
    _type_text(view, "555", gap=10)
    assert controller.view["entry"] == "555"
    controller.closeDiscount()

    # Pay -> cash keypad
    controller.go("pay")
    assert controller.input_mode == "keypad"
    _type_text(view, "20.00", gap=10)
    assert controller.view["entry"] == "20.00"
    assert "Not added" not in controller.view["message"]

    # Pay -> others split keypad
    controller.payMode("others")
    assert controller.input_mode == "keypad"
    _type_text(view, "5.25", gap=10)
    assert controller.view["entry"] == "5.25"

    # Close day keypad (requires admin unlock)
    controller.go("close")
    assert controller.input_mode == "lock"
    _unlock(controller)
    assert controller.input_mode == "keypad"
    _type_text(view, "100.5", gap=10)
    assert controller.view["entry"] == "100.5"

    # Admin -> edit price keypad
    controller.go("admin")
    assert controller.input_mode == "none"
    controller.pick("bread")
    controller.editPrice()
    assert controller.input_mode == "keypad"
    _type_text(view, "6.75", gap=10)
    assert controller.view["entry"] == "6.75"
    controller.pick("bread")

    # Staff -> staff discount limit keypad
    controller.go("staff")
    assert controller.input_mode == "none"
    controller.editStaffDiscountLimit()
    assert controller.input_mode == "keypad"
    _type_text(view, "15", gap=10)
    assert controller.view["entry"] == "15"
    controller.cancelStaffDiscountLimit()
    assert controller.input_mode == "none"

    # Drawer -> cash drop keypad vs no-sale (no keypad)
    controller.go("sell")
    controller.openDrawer("no_sale")
    assert controller.input_mode == "none"
    controller.drawerKind("cash_drop")
    assert controller.input_mode == "keypad"
    _type_text(view, "25", gap=10)
    assert controller.view["entry"] == "25"
    controller.drawerCancel()


def test_physical_keyboard_colon_routing_for_hourly_payouts_and_other_keypads(
    mounted: tuple[Controller, QQuickView],
) -> None:
    controller, view = mounted
    controller.start("Alex")

    # Non-time integer keypad (piece quantity) rejects ':' without changing entry or raising an error message
    controller.tap("bread")
    controller.typeQuantity(0)
    assert controller.input_mode == "keypad"
    _type_text(view, "7:2", gap=120)
    assert controller.view["entry"] == "72"
    assert controller.view["message"] == ""
    controller.cancelEntry()

    # Non-time decimal keypad (cash payment) rejects ':' without changing entry
    controller.go("pay")
    assert controller.input_mode == "keypad"
    _type_text(view, "12:50", gap=120)
    assert controller.view["entry"] == "1250"
    assert controller.view["message"] == ""

    # Hourly payout keypad forwards ':' so physical keyboard typing matches the on-screen ':' key
    controller.go("payouts")
    _unlock(controller)
    sam_id = next(p.id for p in controller._payout_service.payees.values() if p.name == "Sam")
    hour_rate_id = next(r.id for r in controller._payout_service.rates.values() if r.unit == "hour")
    controller.payoutPayee(sam_id)
    controller.payoutRate(hour_rate_id)
    assert controller.input_mode == "keypad"
    _type_text(view, "7:20", gap=120)
    assert controller.view["entry"] == "7:20"
    payout = controller.view["payouts"]
    assert payout["shown"].startswith("7:20 ")
    assert payout["sum"].startswith("7 h 20 min ")
    assert controller.view["message"] == ""

    # Non-time payout keypad ("Type an amount") still rejects ':'
    controller.payoutRate(0)
    assert controller.input_mode == "keypad"
    _type_text(view, "15:25", gap=120)
    assert controller.view["entry"] == "1525"
    assert controller.view["message"] == ""


def test_fast_typing_on_non_selling_screens_types_nothing_and_says_so_where_it_should(
    mounted: tuple[Controller, QQuickView],
) -> None:
    controller, view = mounted
    controller.start("Alex")
    controller.tap("bread")

    # Sell sub-panel: parked baskets (input_mode == "none")
    controller.toggleParked()
    assert controller.input_mode == "none"
    _type_text(view, "0001005\r", gap=10)
    assert "Not added" in controller.view["message"]
    controller.closeParked()

    # Sell sub-panel: quantity keypad (input_mode == "keypad")
    controller.typeQuantity(0)
    _type_text(view, "0001005\r", gap=10)
    assert controller.view["entry"] == "" and controller.sale.lines[0].quantity == 1000
    assert "Not added" in controller.view["message"]
    controller.cancelEntry()

    # Pay screen: card pending (input_mode == "none") and cash (input_mode == "keypad")
    controller.go("pay")
    _type_text(view, "0001005\r", gap=10)
    assert "Not added" in controller.view["message"]

    # Saved screen (input_mode == "none")
    controller.quickCash(0)
    controller.acceptCash()
    assert controller.view["screen"] == "saved"
    assert controller.input_mode == "none"
    _type_text(view, "0001005\r", gap=10)
    assert "Not added" in controller.view["message"]

    # Back to bare sell screen: scanning still adds the product
    controller.newSale()
    assert controller.input_mode == "scan"
    _type_text(view, "0001005\r", gap=10)
    assert [(line.product.key, line.quantity) for line in controller.sale.lines] == [("coffee", 1000)]


def _send_split_scan(view: QQuickView, prefix: str, suffix: str, *, split_gap: int = 55, end: str = "\r") -> None:
    _CLOCK[0] += 1000
    for ch in prefix:
        _send_key(view, Qt.Key(ord(ch.upper())), ch, gap=10)
    for idx, ch in enumerate(suffix):
        _send_key(view, Qt.Key(ord(ch.upper())), ch, gap=split_gap if idx == 0 else 10)
    end_key = Qt.Key.Key_Tab if end == "\t" else Qt.Key.Key_Return
    _send_key(view, end_key, end, gap=10)


@pytest.mark.parametrize("end", ["\r", "\t"])
def test_jitter_split_scan_restores_keypad_and_search_modal_without_emitting(
    mounted: tuple[Controller, QQuickView], end: str
) -> None:
    controller, view = mounted
    assert isinstance(controller.scanner, KeyboardScanner)
    delivered: list[str] = []
    controller.scanner.subscribe(delivered.append)

    controller.start("Alex")
    controller.tap("bread")

    # Quantity keypad open with pre-scan entry: 55 ms mid-scan split restores exact entry and delivers no scan
    controller.typeQuantity(0)
    assert controller.input_mode == "keypad"
    _type_text(view, "2", gap=120)
    assert controller.view["entry"] == "2"
    _send_split_scan(view, "123456", "7890128", split_gap=55, end=end)
    assert controller.view["entry"] == "2"
    assert delivered == []
    controller.cancelEntry()

    # Scan-accepting search modal open: 55 ms mid-scan split restores pre-scan text and shows retry message
    controller._query = "bread"
    controller.openSearch()
    assert controller.field_takes_scan
    assert controller.view["naming"]["text"] == "bread"
    _send_split_scan(view, "123456", "7890128", split_gap=55, end=end)
    assert controller.view["naming"]
    assert controller.view["naming"]["text"] == "bread"
    assert controller.view["naming"]["message"] == "Not read. Scan again."
    assert delivered == []
    controller.nameCancel()


def test_manual_typing_at_90ms_with_quick_enter_submits_normally(
    mounted: tuple[Controller, QQuickView],
) -> None:
    controller, view = mounted
    controller.start("Alex")
    controller.openSearch()
    assert controller.field_takes_scan

    _type_text(view, "bread", gap=90)
    _send_key(view, Qt.Key.Key_Return, "\r", gap=40)
    assert not controller.view["naming"]
    assert controller._query == "bread"


def test_a_stalled_scan_on_the_sell_screen_asks_for_another(mounted: tuple[Controller, QQuickView]) -> None:
    controller, view = mounted
    controller.start("Alex")
    assert controller.input_mode == "scan"

    _send_split_scan(view, "000", "1005")
    assert controller.view["message"] == "Not read. Scan again."
    assert not controller.sale.lines


def test_a_scan_that_stalls_after_its_first_key_leaves_nothing_behind(
    mounted: tuple[Controller, QQuickView],
) -> None:
    controller, view = mounted
    controller.start("Alex")
    controller.tap("bread")
    controller.typeQuantity(0)

    _send_split_scan(view, "4", "0001005", split_gap=100)
    assert controller.view["entry"] == ""


def test_what_was_typed_just_before_a_scan_is_kept(mounted: tuple[Controller, QQuickView]) -> None:
    controller, view = mounted
    controller.start("Alex")
    controller.openSearch()

    _type_text(view, "br", gap=100)
    for number, digit in enumerate("0001005"):
        _send_key(view, Qt.Key(ord(digit)), digit, gap=100 if number == 0 else 10)
    _send_key(view, Qt.Key.Key_Return, "\r", gap=10)

    assert controller.view["naming"]["text"].casefold() == "br"
    assert controller.view["naming"]["message"] == "Not read. Scan again."


def test_colon_preserves_prefilled_low_stock_alert(mounted: tuple[Controller, QQuickView]) -> None:
    controller, view = mounted
    controller.start("Alex")
    controller.go("admin")
    _unlock(controller)
    controller.pick("bread")
    controller.editThreshold()
    controller.key("1")
    controller.key("0")
    controller.saveThreshold()
    controller.editThreshold()
    assert controller._threshold_prefilled
    _type_text(view, ":")
    assert controller._threshold_prefilled
    controller.saveThreshold()
    assert controller.view["admin"]["threshold"] == "10"
