"""Context-aware physical key routing, scanner gating, and expanded NameScreen tests."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt, QUrl
from PySide6.QtGui import QGuiApplication, QKeyEvent
from PySide6.QtQuick import QQuickItem, QQuickView
from PySide6.QtTest import QTest
from trial import wait_for_passcode

from napos import demo
from napos.devices import KeyboardScanner
from napos.services.till import open_trial
from napos.ui.controller import NAME_KEYS, Controller
from napos.ui.window import make_view


@pytest.fixture(scope="module")
def app() -> QGuiApplication:
    return QGuiApplication.instance() or QGuiApplication([])  # type: ignore[return-value]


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


# ----- NameScreen physical keyboard routing -----


def test_name_screen_physical_keyboard_typing_backspace_clear_enter_and_escape(
    mounted: tuple[Controller, QQuickView],
) -> None:
    controller, view = mounted
    controller.start("Alex")
    controller.tap("bread")
    controller.go("pay")
    controller.payMode("others")
    controller.payInvoice()
    controller.invoiceTypeNote()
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
    controller.invoiceTypeNote()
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

    # Settings -> staff discount limit keypad
    controller.go("settings")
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


# ----- Keypad Clear, Enter, Escape, auto-repeat, and CloseScreen safety -----


def test_keypad_clear_shortcuts_across_screens(mounted: tuple[Controller, QQuickView]) -> None:
    controller, view = mounted
    controller.start("Alex")
    controller.tap("bread")
    controller.typeQuantity(0)
    assert controller.input_mode == "keypad"

    # Key_Delete clears entry without closing the panel
    _type_text(view, "123", gap=120)
    assert controller.view["entry"] == "123"
    _send_key(view, Qt.Key.Key_Delete)
    assert controller.view["entry"] == ""
    assert controller.input_mode == "keypad"

    # Ctrl+Backspace clears entry
    _type_text(view, "45", gap=120)
    _send_key(view, Qt.Key.Key_Backspace, modifiers=Qt.KeyboardModifier.ControlModifier)
    assert controller.view["entry"] == ""

    # Ctrl+U clears entry
    _type_text(view, "67", gap=120)
    _send_key(view, Qt.Key.Key_U, modifiers=Qt.KeyboardModifier.ControlModifier)
    assert controller.view["entry"] == ""

    # Ctrl+K clears entry
    _type_text(view, "89", gap=120)
    _send_key(view, Qt.Key.Key_K, modifiers=Qt.KeyboardModifier.ControlModifier)
    assert controller.view["entry"] == ""
    assert controller.sale.lines[0].quantity == 1000

    # Escape cancels panel
    _send_key(view, Qt.Key.Key_Escape)
    assert controller.input_mode == "scan"


def test_keypad_enter_and_escape_sell_pay_and_drawer(mounted: tuple[Controller, QQuickView]) -> None:
    controller, view = mounted
    controller.start("Alex")

    # 1. Sell -> piece quantity: invalid Enter does nothing, valid Return commits, Escape cancels
    controller.tap("bread")
    controller.typeQuantity(0)
    assert controller.input_mode == "keypad"
    _send_key(view, Qt.Key.Key_Return, "\r")
    assert controller.input_mode == "keypad"
    assert controller.sale.lines[0].quantity == 1000
    _type_text(view, "3", gap=120)
    _send_key(view, Qt.Key.Key_Return, "\r")
    assert controller.sale.lines[0].quantity == 3000
    assert controller.input_mode == "scan"

    # Sell -> weighed product manual tare and manual weight
    controller.tap("cheese")
    assert controller.input_mode == "keypad"
    controller.startTypeTare()
    _type_text(view, "0.100", gap=120)
    _send_key(view, Qt.Key.Key_Escape)
    assert not controller.view["weigh"]["enteringTare"]
    controller.startTypeTare()
    _type_text(view, "0.150", gap=120)
    _send_key(view, Qt.Key.Key_Enter, "\r")
    assert not controller.view["weigh"]["enteringTare"]
    assert controller.view["weigh"]["hasTare"]
    _type_text(view, "1.150", gap=120)
    _send_key(view, Qt.Key.Key_Return, "\r")
    assert len(controller.sale.lines) == 2
    assert controller.sale.lines[1].product.key == "cheese"

    # Sell -> custom amount: Escape cancels, Enter commits
    controller.openCustomAmount()
    _unlock(controller)
    assert controller.input_mode == "keypad"
    _type_text(view, "4.50", gap=120)
    _send_key(view, Qt.Key.Key_Escape)
    assert not controller.view["custom"]
    controller.openCustomAmount()
    _unlock(controller)
    _type_text(view, "4.50", gap=120)
    _send_key(view, Qt.Key.Key_Enter, "\r")
    assert not controller.view["custom"]
    assert len(controller.sale.lines) == 3

    # Sell -> discount code: Escape closes, Return applies code
    controller.openDiscount()
    controller.discountCode()
    assert controller.input_mode == "keypad"
    _type_text(view, "555", gap=120)
    _send_key(view, Qt.Key.Key_Escape)
    assert not controller.view["discount"]
    controller.openDiscount()
    controller.discountCode()
    _type_text(view, "555", gap=120)
    _send_key(view, Qt.Key.Key_Return, "\r")
    assert not controller.view["discount"]
    assert controller.sale.discount is not None

    # Sell -> staff discount: Return applies discount
    controller.openDiscount()
    assert controller.view["discount"]["mode"] == "staff"
    _type_text(view, "10", gap=120)
    _send_key(view, Qt.Key.Key_Return, "\r")
    assert not controller.view["discount"]
    assert controller.sale.discount is not None

    # 2. Drawer -> cash top-up: Escape cancels, empty Enter does nothing, valid Enter confirms
    controller.openDrawer("float_top_up")
    assert controller.input_mode == "keypad"
    _send_key(view, Qt.Key.Key_Return, "\r")
    assert controller.view["drawer"] and not controller.view["drawer"]["done"]
    _send_key(view, Qt.Key.Key_Escape)
    assert not controller.view["drawer"]
    controller.openDrawer("float_top_up")
    controller.drawerReason(controller.view["drawer"]["reasons"][0])
    _type_text(view, "25", gap=120)
    _send_key(view, Qt.Key.Key_Return, "\r")
    assert controller.input_mode == "lock"
    _unlock(controller)
    assert controller.view["drawer"]["done"]
    controller.drawerCancel()

    # 3. Pay -> others (no staged card / staged card), amount (other method), and cash
    controller.go("pay")
    assert controller.input_mode == "keypad"
    # Cash: empty Enter does nothing, Escape clears entry
    _send_key(view, Qt.Key.Key_Return, "\r")
    assert controller.view["screen"] == "pay"
    _type_text(view, "10", gap=120)
    assert controller.view["entry"] == "10"
    _send_key(view, Qt.Key.Key_Escape)
    assert controller.view["entry"] == ""
    assert controller.view["pay"]["mode"] == "cash"

    # Pay -> others: Enter with no staged card does nothing; Escape returns to cash
    controller.payMode("others")
    assert controller.input_mode == "keypad"
    _send_key(view, Qt.Key.Key_Return, "\r")
    assert controller.view["pay"]["mode"] == "others"
    _send_key(view, Qt.Key.Key_Escape)
    assert controller.view["pay"]["mode"] == "cash"

    # Pay -> others with staged card: Escape cancels card, Enter starts card
    controller.payMode("others")
    card_name = controller.view["pay"]["cards"][0]
    controller.stageCard(card_name)
    assert controller.view["pay"]["stagedCard"] == card_name
    _send_key(view, Qt.Key.Key_Escape)
    assert controller.view["pay"]["stagedCard"] == ""
    assert controller.view["pay"]["mode"] == "others"
    controller.stageCard(card_name)
    _type_text(view, "1.00", gap=120)
    _send_key(view, Qt.Key.Key_Return, "\r")
    assert controller.view["pay"]["mode"] == "card"
    controller.cardResult("declined")

    # Pay -> amount (custom "any amount" payment method): Escape returns to others, Enter commits
    controller.go("methods")
    _unlock(controller)
    controller.methodAdd()
    controller.nameKey("C")
    controller.nameKey("h")
    controller.nameKey("q")
    controller.nameOk()
    controller.methodToggle("active")
    other_key = controller.view["methods"]["key"]
    controller.go("pay")
    controller.payMode("others")
    controller.payOther(other_key)
    assert controller.view["pay"]["mode"] == "amount"
    assert controller.input_mode == "keypad"
    _send_key(view, Qt.Key.Key_Escape)
    assert controller.view["pay"]["mode"] == "others"
    controller.payOther(other_key)
    _type_text(view, "1.00", gap=120)
    _send_key(view, Qt.Key.Key_Return, "\r")
    assert len(controller.sale.payments) == 1

    # Pay -> cash: Enter completes sale
    controller.payMode("cash")
    _type_text(view, "50", gap=120)
    _send_key(view, Qt.Key.Key_Return, "\r")
    assert controller.view["screen"] == "saved"


def test_keypad_enter_and_escape_admin_settings_refund_payouts_methods(
    mounted: tuple[Controller, QQuickView],
) -> None:
    controller, view = mounted
    controller.start("Alex")

    # Record a sale first so Refund has a receipt to look up
    controller.tap("bread")
    controller.tap("bread")
    controller.go("pay")
    controller.quickCash(0)
    controller.acceptCash()
    receipt_number = controller.till.store.recent_sales(1)[0][0]
    controller.newSale()

    # 4. Admin -> price, receive, correction, and tare
    controller.go("admin")
    _unlock(controller)
    controller.pick("bread")
    old_price = controller.products["bread"].price
    controller.editPrice()
    assert controller.input_mode == "keypad"
    _type_text(view, "9.99", gap=120)
    _send_key(view, Qt.Key.Key_Escape)
    assert not controller.view["admin"]["pricing"]
    assert controller.products["bread"].price == old_price
    controller.editPrice()
    _type_text(view, "7.25", gap=120)
    _send_key(view, Qt.Key.Key_Return, "\r")
    assert not controller.view["admin"]["pricing"]
    assert controller.products["bread"].price == 725

    controller.startReceive()
    assert controller.input_mode == "keypad"
    _type_text(view, "5", gap=120)
    _send_key(view, Qt.Key.Key_Escape)
    assert not controller.view["admin"]["receiving"]
    stock_before = controller.products["bread"].stock or 0
    controller.startReceive()
    _type_text(view, "4", gap=120)
    _send_key(view, Qt.Key.Key_Return, "\r")
    assert not controller.view["admin"]["receiving"]
    assert controller.products["bread"].stock == stock_before + 4000

    controller.startCorrection()
    assert controller.input_mode == "keypad"
    _send_key(view, Qt.Key.Key_Escape)
    assert not controller.view["admin"]["correcting"]
    controller.startCorrection()
    controller.setCorrectionReason(controller.view["admin"]["correctionReasons"][0])
    _type_text(view, "10", gap=120)
    _send_key(view, Qt.Key.Key_Return, "\r")
    assert not controller.view["admin"]["correcting"]
    assert controller.products["bread"].stock == 10000

    controller.pick("cheese")
    controller.editTare()
    assert controller.input_mode == "keypad"
    _type_text(view, "0.250", gap=120)
    _send_key(view, Qt.Key.Key_Escape)
    assert not controller.view["admin"]["editingTare"]
    controller.editTare()
    _type_text(view, "0.050", gap=120)
    _send_key(view, Qt.Key.Key_Return, "\r")
    assert not controller.view["admin"]["editingTare"]
    assert controller.products["cheese"].tare == 50

    # 5. Settings -> discount code, tax rate, and staff discount limit
    controller.go("settings")
    controller.startCode()
    assert controller.input_mode == "keypad"
    _type_text(view, "777", gap=120)
    _send_key(view, Qt.Key.Key_Escape)
    assert not controller.view["newCode"]
    controller.startCode()
    _type_text(view, "777", gap=120)
    _send_key(view, Qt.Key.Key_Return, "\r")
    assert controller.view["newCode"]["code"] == "777"
    _type_text(view, "15", gap=120)
    _send_key(view, Qt.Key.Key_Return, "\r")
    assert not controller.view["newCode"]
    assert "777" in controller.till.codes

    controller.toggleTax()
    rate_key = controller.till.tax.rates[0].key
    controller.editRate(rate_key)
    assert controller.input_mode == "keypad"
    _type_text(view, "12", gap=120)
    _send_key(view, Qt.Key.Key_Escape)
    assert controller.view["taxSettings"]["editing"] == ""
    controller.editRate(rate_key)
    _type_text(view, "8.5", gap=120)
    _send_key(view, Qt.Key.Key_Return, "\r")
    assert controller.view["taxSettings"]["editing"] == ""
    assert controller.till.tax.rates[0].points == 850

    controller.editStaffDiscountLimit()
    assert controller.input_mode == "keypad"
    _type_text(view, "25", gap=120)
    _send_key(view, Qt.Key.Key_Escape)
    assert not controller.view["editingStaffLimit"]
    controller.editStaffDiscountLimit()
    _type_text(view, "15", gap=120)
    _send_key(view, Qt.Key.Key_Return, "\r")
    assert not controller.view["editingStaffLimit"]
    assert controller.till.staff_discount_limit == 1500

    # 6. Refund -> receipt lookup and line quantity typing
    controller.go("refund")
    assert controller.input_mode == "keypad"
    _type_text(view, str(receipt_number), gap=120)
    _send_key(view, Qt.Key.Key_Escape)
    assert controller.view["entry"] == ""
    _type_text(view, str(receipt_number), gap=120)
    _send_key(view, Qt.Key.Key_Return, "\r")
    assert controller.view["refund"]["mode"] == "sale"

    controller.refundType(0)
    assert controller.input_mode == "keypad"
    _type_text(view, "1", gap=120)
    _send_key(view, Qt.Key.Key_Escape)
    assert not controller.view["refund"]["typing"]
    controller.refundType(0)
    _type_text(view, "1", gap=120)
    _send_key(view, Qt.Key.Key_Return, "\r")
    assert not controller.view["refund"]["typing"]
    assert controller.view["refund"]["rows"][0]["back"] == "1"

    # 7. Payouts -> amount stage, stock stage, and rate pricing
    controller.go("payouts")
    supplier_id = next(
        p.id
        for p in controller._payout_service.payees.values()
        if controller._payout_service.kinds[p.kind_id].brings_stock
    )
    controller.payoutPayee(supplier_id)
    controller.payoutRate(0)
    assert controller.input_mode == "keypad"
    _type_text(view, "12.50", gap=120)
    _send_key(view, Qt.Key.Key_Escape)
    assert controller.view["entry"] == ""
    _type_text(view, "12.50", gap=120)
    _send_key(view, Qt.Key.Key_Return, "\r")
    assert controller.view["payouts"]["mode"] == "review"
    controller.payoutChange()

    controller.payoutStock()
    controller.payoutStockPick("bread")
    assert controller.input_mode == "keypad"
    _type_text(view, "3", gap=120)
    _send_key(view, Qt.Key.Key_Escape)
    assert not controller.view["payouts"]["stock"]["counting"]
    controller.payoutStockPick("bread")
    _type_text(view, "3", gap=120)
    _send_key(view, Qt.Key.Key_Return, "\r")
    assert not controller.view["payouts"]["stock"]["counting"]

    controller.payoutTab("rates")
    rate_row = controller.view["payouts"]["rows"][0]
    controller.payoutPick(rate_row["id"])
    controller.payoutPrice()
    assert controller.input_mode == "keypad"
    _type_text(view, "22.00", gap=120)
    _send_key(view, Qt.Key.Key_Escape)
    assert not controller.view["payouts"]["pricing"]
    controller.payoutPick(rate_row["id"])
    controller.payoutPrice()
    _type_text(view, "22.50", gap=120)
    _send_key(view, Qt.Key.Key_Return, "\r")
    assert not controller.view["payouts"]["pricing"]

    # 8. Methods -> face value pricing
    controller.go("methods")
    controller.methodAdd()
    controller.nameKey("V")
    controller.nameOk()
    controller.methodTypeFace()
    assert controller.input_mode == "keypad"
    _type_text(view, "10.00", gap=120)
    _send_key(view, Qt.Key.Key_Escape)
    assert not controller.view["methods"]["pricing"]
    controller.methodTypeFace()
    _type_text(view, "10.00", gap=120)
    _send_key(view, Qt.Key.Key_Return, "\r")
    assert not controller.view["methods"]["pricing"]
    assert controller.view["methods"]["one"]["face"] == "$10.00"


def test_keypad_auto_repeat_scanner_isolation_and_close_screen_safety(
    mounted: tuple[Controller, QQuickView],
) -> None:
    controller, view = mounted
    controller.start("Alex")

    # Auto-repeat Enter and Escape are ignored on keypad screens
    controller.tap("bread")
    controller.typeQuantity(0)
    _type_text(view, "4", gap=120)
    _send_key(view, Qt.Key.Key_Return, "\r", repeated=True)
    _send_key(view, Qt.Key.Key_Enter, "\r", repeated=True)
    _send_key(view, Qt.Key.Key_Escape, repeated=True)
    assert controller.input_mode == "keypad"
    assert controller.view["entry"] == "4"
    assert controller.sale.lines[0].quantity == 1000

    # Scanner burst while keypad has valid entry restores entry and does NOT confirm
    _type_text(view, "0001005\r", gap=10)
    assert controller.input_mode == "keypad"
    assert controller.view["entry"] == "4"
    assert controller.sale.lines[0].quantity == 1000
    _send_key(view, Qt.Key.Key_Escape)
    assert controller.input_mode == "scan"

    # Clear cart and test CloseScreen Enter/Escape/Clear and confirmation safety
    controller.remove(0)
    controller.go("close")
    _unlock(controller)
    assert controller.input_mode == "keypad"

    # Escape clears entry on CloseScreen when not confirming
    _type_text(view, "50", gap=120)
    assert controller.view["entry"] == "50"
    _send_key(view, Qt.Key.Key_Escape)
    assert controller.view["entry"] == ""

    # Enter saves count via saveCount() and never invokes finishDay()
    _type_text(view, "12.00", gap=120)
    _send_key(view, Qt.Key.Key_Return, "\r")
    assert controller.view["screen"] == "close"
    assert controller.view["close"]["counted"] == "$12.00"
    assert not controller.view["close"]["confirming"]

    # Enter again with empty entry does not trigger finishDay()
    _send_key(view, Qt.Key.Key_Return, "\r")
    assert controller.view["screen"] == "close"
    assert not controller.view["close"]["confirming"]

    # Trigger cash variance confirmation panel via finishDay()
    controller.finishDay()
    assert controller.view["close"]["confirming"]

    # While confirming: typing digits, Backspace, Delete, and pressing Enter do nothing
    _type_text(view, "99", gap=120)
    _send_key(view, Qt.Key.Key_Backspace)
    _send_key(view, Qt.Key.Key_Delete)
    _send_key(view, Qt.Key.Key_Return, "\r")
    _send_key(view, Qt.Key.Key_Enter, "\r")
    assert controller.view["screen"] == "close"
    assert controller.view["close"]["confirming"]
    assert controller.view["entry"] == ""

    # Auto-repeated Escape does not cancel confirmation
    _send_key(view, Qt.Key.Key_Escape, repeated=True)
    assert controller.view["close"]["confirming"]

    # Non-repeating Escape cancels confirmation so operator can keep editing
    _send_key(view, Qt.Key.Key_Escape)
    assert not controller.view["close"]["confirming"]
    _type_text(view, "0", gap=120)
    assert controller.view["entry"] == "0"
