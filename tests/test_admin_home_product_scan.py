"""Regression tests for Issue #425: three-choice product barcode prompt on Admin home."""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import replace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_BACKEND", "software")

from PySide6.QtCore import QCoreApplication, QEvent, Qt, QUrl
from PySide6.QtGui import QGuiApplication, QKeyEvent
from PySide6.QtQuick import QQuickItem, QQuickView
from PySide6.QtTest import QTest
from trial import wait_for_passcode

from napos import demo
from napos.devices import BarcodeScannerSimulator, KeyboardScanner
from napos.domain.receipt import SAMPLE_RECEIPT_BARCODE
from napos.ui.controller import Controller
from napos.ui.window import make_view

_CLOCK = [90000]


def _wait_until(predicate: Callable[[], object], timeout_ms: int = 3000) -> None:
    elapsed = 0
    while not predicate() and elapsed < timeout_ms:
        QTest.qWait(20)
        elapsed += 20
    assert predicate()


def _unlock(controller: Controller) -> None:
    for digit in demo.ADMIN_PASSCODE:
        controller.lockKey(digit)
    controller.lockOk()
    wait_for_passcode(controller)


def _make_cash_sale(controller: Controller, key: str = "bread") -> int:
    controller.tap(key)
    controller.go("pay")
    controller.quickCash(0)
    controller.acceptCash()
    _wait_until(lambda: not controller.view["saved"].get("printing"))
    number = int(controller.view["saved"]["receipt"])
    controller.newSale()
    return number


def _scan_burst(view: QQuickView, code: str, *, suffix: str = "\r", gap: int = 8) -> None:
    _CLOCK[0] += 1000
    for ch in code + suffix:
        _CLOCK[0] += gap
        if ch == "\r":
            key = Qt.Key.Key_Return
        elif ch == "\n":
            key = Qt.Key.Key_Enter
        elif ch == "\t":
            key = Qt.Key.Key_Tab
        else:
            key = Qt.Key(ord(ch.upper()))
        event = QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier, ch, False)
        event.setTimestamp(_CLOCK[0])
        QCoreApplication.sendEvent(view, event)


def _send_key(view: QQuickView, key: Qt.Key, text: str = "", *, delay_ms: int = 400) -> None:
    _CLOCK[0] += delay_ms
    event = QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier, text, False)
    event.setTimestamp(_CLOCK[0])
    QCoreApplication.sendEvent(view, event)


def _open_admin_home(app: Controller, *, clerk: str | None = "Alex") -> None:
    if clerk is not None:
        app.start(clerk)
    app.go("admin_home")
    _unlock(app)
    assert app.view["screen"] == "admin_home" and app._elevated


# ----- Three choices: Add to sale, Find in Products, Stay in Admin -----


def test_admin_home_product_scan_add_to_sale_preserves_basket_and_customer_display(qt_app: QGuiApplication) -> None:
    assert qt_app
    scanner = BarcodeScannerSimulator()
    app = Controller(scanner=scanner)
    app.start("Alex")
    app.tap("coffee")
    assert [line.product.key for line in app.sale.lines] == ["coffee"]
    customer_before = app.customer

    app.go("admin_home")
    _unlock(app)
    scanner.scan("0001001")  # Bread loaf

    prompt = app.navigation["adminHomeScan"]
    assert prompt["open"] is True
    assert prompt["key"] == "bread"
    assert prompt["name"] == "Bread loaf"
    assert "$6.50" in prompt["detail"]
    assert "0001001" in prompt["detail"]
    assert app.view["screen"] == "admin_home"
    assert app._elevated
    assert [line.product.key for line in app.sale.lines] == ["coffee"]
    assert app.customer == customer_before  # customer display does not leak admin prompt

    app.addAdminHomeScanToSale()
    assert app.view["screen"] == "sell"
    assert not app._elevated
    assert not app.navigation["adminHomeScan"]
    assert [line.product.key for line in app.sale.lines] == ["coffee", "bread"]
    assert len(app.customer["lines"]) == 2


def test_admin_home_product_scan_add_to_sale_respects_stock_weight_and_hidden_checks(qt_app: QGuiApplication) -> None:
    assert qt_app
    scanner = BarcodeScannerSimulator()
    app = Controller(scanner=scanner)
    _open_admin_home(app)

    # 1. Zero-stock product triggers normal stock confirmation prompt without adding yet.
    scanner.scan("0001003")  # Cookie (stock=0)
    assert app.navigation["adminHomeScan"]["key"] == "cookie"
    app.addAdminHomeScanToSale()
    assert app.view["screen"] == "sell"
    assert not app._elevated
    assert app.view["ask"] == "Cookie"
    assert app.sale.lines == []
    app.answer(True)
    assert [line.product.key for line in app.sale.lines] == ["cookie"]

    # 2. Weighed product opens normal weighing panel.
    app.go("admin_home")
    _unlock(app)
    scanner.scan("0001009")  # Cheese (weighed=True)
    assert app.navigation["adminHomeScan"]["key"] == "cheese"
    assert "/ kg" in app.navigation["adminHomeScan"]["detail"]
    app.addAdminHomeScanToSale()
    assert app.view["screen"] == "sell"
    assert app.view["activePanel"] == "weigh"
    assert [line.product.key for line in app.sale.lines] == ["cookie"]

    # 3. Hidden product is not added and shows normal Sell feedback.
    app.cancelEntry()
    app.go("admin_home")
    _unlock(app)
    hidden_jam = replace(app.products["jam"], hidden=True)
    app.till.put_product(hidden_jam)
    scanner.scan(hidden_jam.barcode)
    assert app.navigation["adminHomeScan"]["key"] == "jam"
    assert app.navigation["adminHomeScan"]["hidden"] is True
    app.addAdminHomeScanToSale()
    assert app.view["screen"] == "sell"
    assert "not on sale" in app.view["message"]
    assert [line.product.key for line in app.sale.lines] == ["cookie"]


def test_admin_home_product_scan_add_to_sale_requires_sign_in_without_stale_carryover(qt_app: QGuiApplication) -> None:
    assert qt_app
    scanner = BarcodeScannerSimulator()
    app = Controller(scanner=scanner)
    # Open Admin directly from Start (no clerk signed in).
    _open_admin_home(app, clerk=None)

    scanner.scan("0001001")  # Bread loaf
    assert app.navigation["adminHomeScan"]["open"] is True
    assert "sign in" in app.navigation["adminHomeScan"]["addNote"].lower()

    app.addAdminHomeScanToSale()
    assert app.view["screen"] == "start"
    assert not app._elevated
    assert not app.navigation["adminHomeScan"]
    assert app.sale.lines == []
    assert "Sign in" in app.view["message"]

    # Signing in afterward must NOT auto-add the earlier scanned product (no stale identity).
    app.start("Alex")
    assert app.view["screen"] == "sell"
    assert app.sale.lines == []


def test_admin_home_product_scan_find_in_products_retains_elevation_and_clears_hiding_filters(
    qt_app: QGuiApplication,
) -> None:
    assert qt_app
    scanner = BarcodeScannerSimulator()
    app = Controller(scanner=scanner)
    app.start("Alex")
    app.tap("coffee")
    customer_before = app.customer

    # Apply a filter in Admin Products that excludes "bag" (Gifts, barcode 0001016).
    app.go("admin")
    _unlock(app)
    app._admin_category = "Food"
    app._admin_page = 0
    app.go("admin_home")
    assert app._elevated

    scanner.scan("0001016")  # Cloth bag (Gifts)
    assert app.navigation["adminHomeScan"]["key"] == "bag"
    app.findAdminHomeScanInProducts()

    assert app.view["screen"] == "admin"
    assert app._elevated
    assert not app.view["lock"]
    assert not app.navigation["adminHomeScan"]
    assert app.view["admin"]["key"] == "bag"
    assert app.view["admin"]["categoryFilter"] == ""
    assert app.view["adminNotice"] == "Found Cloth bag."
    # Active sale and customer display remain untouched.
    assert [line.product.key for line in app.sale.lines] == ["coffee"]
    assert app.customer == customer_before


def test_admin_home_product_scan_stay_in_admin_makes_no_mutation(qt_app: QGuiApplication) -> None:
    assert qt_app
    scanner = BarcodeScannerSimulator()
    app = Controller(scanner=scanner)
    app.start("Alex")
    app.tap("bread")
    customer_before = app.customer

    app.go("admin_home")
    _unlock(app)
    scanner.scan("0001005")  # Coffee
    assert app.navigation["adminHomeScan"]["open"] is True

    app.dismissAdminHomeScan()
    assert app.view["screen"] == "admin_home"
    assert app._elevated
    assert not app.navigation["adminHomeScan"]
    assert [line.product.key for line in app.sale.lines] == ["bread"]
    assert app.customer == customer_before


# ----- Unknown barcode and #424 receipt barcode preservation -----


def test_admin_home_preserves_unknown_barcode_sample_receipt_and_real_receipt_routing(qt_app: QGuiApplication) -> None:
    assert qt_app
    scanner = BarcodeScannerSimulator()
    app = Controller(scanner=scanner)
    app.start("Alex")
    sale_number = _make_cash_sale(app, "bread")

    app.go("admin_home")
    _unlock(app)

    # Unknown barcode stays on Admin home without opening the three-choice prompt.
    scanner.scan("9999999")
    assert app.view["screen"] == "admin_home"
    assert not app.navigation["adminHomeScan"]
    assert "Open Products" in app.view["message"]
    assert app.sale.lines == []

    # Reserved sample receipt barcode stays on Admin home without opening the prompt.
    scanner.scan(SAMPLE_RECEIPT_BARCODE)
    assert app.view["screen"] == "admin_home"
    assert not app.navigation["adminHomeScan"]
    assert "sample test receipt" in app.view["message"]

    # Unread scan gives feedback when no prompt is open.
    app.scan_not_read()
    assert app.view["message"] == "Not read. Scan again."

    # Real receipt barcode still opens Sales & refunds directly without a second PIN.
    scanner.scan(f"R-{sale_number}")
    assert app.view["screen"] == "refund"
    assert app.view["refund"]["sale"] == sale_number
    assert app._elevated and not app.view["lock"]


# ----- Keyboard-scanner burst, duplicate/delayed scan safety, focus & accessibility -----


def test_keyboard_scanner_burst_duplicate_and_delayed_enter_cannot_confirm_choice(qt_app: QGuiApplication) -> None:
    assert qt_app
    app = Controller(scanner=KeyboardScanner())
    view = make_view(app)
    view.resize(1024, 768)
    view.show()
    QTest.qWait(40)
    try:
        _open_admin_home(app)
        root = view.rootObject()
        assert root is not None

        # Initial real keyboard-scanner burst with trailing CRLF opens prompt without confirming a choice.
        _scan_burst(view, "0001001", suffix="\r\n")
        QTest.qWait(40)
        assert app.view["screen"] == "admin_home"
        assert app.navigation["adminHomeScan"]["open"] is True
        assert app.navigation["adminHomeScan"]["key"] == "bread"
        assert app.sale.lines == []

        # Verify all three buttons are mounted inside 1024x768 and NONE has initial activeFocus.
        add_btn = root.findChild(QQuickItem, "adminHomeScanAddBtn")
        products_btn = root.findChild(QQuickItem, "adminHomeScanProductsBtn")
        stay_btn = root.findChild(QQuickItem, "adminHomeScanStayBtn")
        assert isinstance(add_btn, QQuickItem)
        assert isinstance(products_btn, QQuickItem)
        assert isinstance(stay_btn, QQuickItem)
        for btn in (add_btn, products_btn, stay_btn):
            assert btn.isVisible()
            assert not btn.hasActiveFocus()

        # Delayed standalone Return / Enter keys must NOT accidentally confirm any choice.
        _send_key(view, Qt.Key.Key_Return, "\r", delay_ms=150)
        _send_key(view, Qt.Key.Key_Enter, "\r", delay_ms=150)
        QTest.qWait(20)
        assert app.navigation["adminHomeScan"]["open"] is True
        assert app.view["screen"] == "admin_home"
        assert app.sale.lines == []

        # Duplicate and different product scan bursts while open must not confirm or overwrite the prompt.
        _scan_burst(view, "0001001", suffix="\r")
        _scan_burst(view, "0001005", suffix="\r")
        app.scan_not_read()
        QTest.qWait(20)
        assert app.navigation["adminHomeScan"]["key"] == "bread"
        assert app.view["screen"] == "admin_home"
        assert app.sale.lines == []

        # Even after Tab explicitly focuses "Add to sale", a duplicate scanner burst with trailing Return
        # must NOT activate the focused button.
        _send_key(view, Qt.Key.Key_Tab, "\t", delay_ms=300)
        QTest.qWait(20)
        assert add_btn.hasActiveFocus()
        _scan_burst(view, "0001001", suffix="\r")
        QTest.qWait(20)
        assert app.navigation["adminHomeScan"]["open"] is True
        assert app.view["screen"] == "admin_home"
        assert app.sale.lines == []

        # Tab cycles through all three choices and Escape closes without mutation (Stay in Admin).
        _send_key(view, Qt.Key.Key_Tab, "\t", delay_ms=300)
        QTest.qWait(20)
        assert products_btn.hasActiveFocus()
        _send_key(view, Qt.Key.Key_Tab, "\t", delay_ms=300)
        QTest.qWait(20)
        assert stay_btn.hasActiveFocus()
        _send_key(view, Qt.Key.Key_Escape, "", delay_ms=300)
        QTest.qWait(20)
        assert not app.navigation["adminHomeScan"]
        assert app.view["screen"] == "admin_home"
        assert app._elevated
        assert app.sale.lines == []
    finally:
        view.setSource(QUrl())
        view.close()
        QTest.qWait(20)


# ----- Fresh product state, expired elevation, idle lock, active checkout & unsaved edits -----


def test_admin_home_product_scan_uses_fresh_product_state_and_handles_removal(qt_app: QGuiApplication) -> None:
    assert qt_app
    scanner = BarcodeScannerSimulator()
    app = Controller(scanner=scanner)
    _open_admin_home(app)

    scanner.scan("0001001")
    assert app.navigation["adminHomeScan"]["name"] == "Bread loaf"

    # Update product metadata while prompt is open: view reflects fresh product state.
    renamed = replace(app.products["bread"], name="Country sourdough", price=725)
    app.till.put_product(renamed)
    app._emit()
    assert app.navigation["adminHomeScan"]["name"] == "Country sourdough"
    assert "$7.25" in app.navigation["adminHomeScan"]["detail"]

    # If the product disappears before choosing, executing a choice fails safely without mutation.
    app.till.products.pop("bread")
    app.addAdminHomeScanToSale()
    assert app.view["screen"] == "admin_home"
    assert app._elevated
    assert not app.navigation["adminHomeScan"]
    assert app.sale.lines == []
    assert "no longer available" in app.view["message"]


def test_admin_home_product_scan_recovers_after_visible_modal_product_disappears(qt_app: QGuiApplication) -> None:
    assert qt_app
    scanner = BarcodeScannerSimulator()
    app = Controller(scanner=scanner)
    app.start("Alex")
    sale_number = _make_cash_sale(app, "coffee")

    view = make_view(app)
    view.resize(1024, 768)
    view.show()
    QTest.qWait(40)
    try:
        app.go("admin_home")
        _unlock(app)
        root = view.rootObject()
        assert root is not None

        # Open visible prompt for bread.
        scanner.scan("0001001")
        QTest.qWait(30)
        assert app.navigation["adminHomeScan"]["open"] is True
        assert app._admin_home_scan_key == "bread"
        assert not app._admin_home_scan_active()
        add_btn = root.findChild(QQuickItem, "adminHomeScanAddBtn")
        assert isinstance(add_btn, QQuickItem) and add_btn.isVisible()

        # Product disappears and a normal view refresh runs (no direct stale choice call).
        app.till.products.pop("bread")
        app._emit()
        QTest.qWait(30)
        assert app.navigation["adminHomeScan"] == {}
        assert app._admin_home_scan_key == ""
        assert app._admin_home_scan_active() is True
        assert "no longer available" in app.view["message"]
        assert root.findChild(QQuickItem, "adminHomeScanAddBtn") is None

        # Scanner immediately recovers for another known product.
        scanner.scan("0001005")  # Coffee
        QTest.qWait(30)
        assert app.navigation["adminHomeScan"]["open"] is True
        assert app.navigation["adminHomeScan"]["key"] == "coffee"
        assert not app._admin_home_scan_active()

        # Vanishing again + view refresh also recovers sample and real receipt scans.
        app.till.products.pop("coffee")
        app._emit()
        QTest.qWait(30)
        assert app.navigation["adminHomeScan"] == {}
        assert app._admin_home_scan_key == ""
        assert app._admin_home_scan_active() is True
        assert "no longer available" in app.view["message"]

        scanner.scan(SAMPLE_RECEIPT_BARCODE)
        assert app.view["screen"] == "admin_home"
        assert not app.navigation["adminHomeScan"]
        assert "sample test receipt" in app.view["message"]

        scanner.scan(f"R-{sale_number}")
        assert app.view["screen"] == "refund"
        assert app.view["refund"]["sale"] == sale_number
        assert app._elevated and not app.view["lock"]

        # Locked / un-elevated guards remain enforced when a prompt product disappears.
        app.go("admin_home")
        scanner.scan("0001002")  # Meat pie
        assert app.navigation["adminHomeScan"]["key"] == "pie"
        app.till.products.pop("pie")
        app._elevated = False
        app._emit()
        assert app._admin_home_scan_key == ""
        assert app.navigation["adminHomeScan"] == {}
        assert not app._admin_home_scan_active()
        scanner.scan("0001004")
        assert not app.navigation["adminHomeScan"]
        assert app.view["screen"] == "admin_home"

        app.go("admin_home")
        _unlock(app)
        scanner.scan("0001004")  # Cake
        cake_key = app.navigation["adminHomeScan"]["key"]
        assert cake_key
        app.till.products.pop(cake_key)
        app.idle()
        assert app.view["screen"] == "locked"
        assert app._admin_home_scan_key == ""
        assert app.navigation["adminHomeScan"] == {}
        assert not app._admin_home_scan_active()
    finally:
        view.setSource(QUrl())
        view.close()
        QTest.qWait(20)


def test_admin_home_product_scan_clears_on_idle_lock_and_refuses_expired_elevation(qt_app: QGuiApplication) -> None:
    assert qt_app
    scanner = BarcodeScannerSimulator()
    app = Controller(scanner=scanner)
    _open_admin_home(app)

    scanner.scan("0001001")
    assert app.navigation["adminHomeScan"]["open"] is True

    # Idle lock clears the prompt and locks the screen.
    app.idle()
    assert app.view["screen"] == "locked"
    assert app.view["lock"]
    assert not app._elevated
    assert not app.navigation["adminHomeScan"]

    # Triggering choice slots while locked must not bypass lock or mutate basket.
    app.addAdminHomeScanToSale()
    app.findAdminHomeScanInProducts()
    assert app.view["screen"] == "locked"
    assert not app._elevated
    assert app.sale.lines == []

    # Unlocking back to Admin home must NOT resurrect the stale prompt.
    _unlock(app)
    assert app.view["screen"] == "admin_home"
    assert not app.navigation["adminHomeScan"]

    # Direct expired-elevation guard: if elevation drops before a choice fires, refuse without bypassing.
    scanner.scan("0001001")
    assert app.navigation["adminHomeScan"]["open"] is True
    app._elevated = False
    app.addAdminHomeScanToSale()
    assert app.view["screen"] == "admin_home"
    assert not app._elevated
    assert not app.navigation["adminHomeScan"]
    assert app.sale.lines == []


def test_admin_home_product_scan_preserves_active_checkout_and_unsaved_edits(qt_app: QGuiApplication) -> None:
    assert qt_app
    scanner = BarcodeScannerSimulator()
    app = Controller(scanner=scanner)
    app.start("Alex")

    # Part-paid (frozen) active checkout must not be discarded or modified by Add to sale.
    app.tap("pie")  # $16.50
    app.go("pay")
    app.key("5")
    app.acceptCash()
    assert app.sale.frozen and app.sale.paid == 500
    app._elevated = True
    app._screen = "admin_home"
    app._emit()

    scanner.scan("0001001")
    assert app.navigation["adminHomeScan"]["open"] is True
    assert "active checkout" in app.navigation["adminHomeScan"]["addNote"].lower()
    app.addAdminHomeScanToSale()
    assert app.view["screen"] == "pay"
    assert app.sale.frozen and app.sale.paid == 500
    assert [line.product.key for line in app.sale.lines] == ["pie"]
    assert "finish this sale first" in app.view["message"]

    # Unsaved day close denomination counts must remain intact across prompt choices.
    app.close()
    app.till.close()
    app2 = Controller(scanner=scanner)
    _open_admin_home(app2)
    app2.go("close")
    app2.setCloseMode("denominations")
    app2.stepDenomination(100, 7)
    assert app2._close_denominations[100] == 7
    app2.go("admin_home")
    assert app2._close_denominations[100] == 7

    scanner.scan("0001001")
    app2.dismissAdminHomeScan()
    assert app2._close_denominations[100] == 7

    scanner.scan("0001001")
    app2.findAdminHomeScanInProducts()
    assert app2.view["screen"] == "admin"
    assert app2._close_denominations[100] == 7

    app2.go("admin_home")
    scanner.scan("0001001")
    app2.addAdminHomeScanToSale()
    assert app2.view["screen"] == "sell"
    assert [line.product.key for line in app2.sale.lines] == ["bread"]
    assert app2._close_denominations[100] == 7

    # Unsaved sale (_unsaved) blocks both Add to sale and Find in Products without discarding.
    app2.go("admin_home")
    _unlock(app2)
    app2._unsaved = 100
    scanner.scan("0001005")
    app2.addAdminHomeScanToSale()
    assert app2.view["screen"] == "admin_home"
    assert app2._unsaved == 100
    assert app2.view["message"] == "Save this sale first."
    assert [line.product.key for line in app2.sale.lines] == ["bread"]

    scanner.scan("0001005")
    app2.findAdminHomeScanInProducts()
    assert app2.view["screen"] == "admin_home"
    assert app2._unsaved == 100
    assert app2.view["message"] == "Save this sale first."
