"""ESC/POS Code 128 receipt barcodes, simulator recording, scan lookup, and UI previews."""

from __future__ import annotations

import os
from collections.abc import Callable
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_BACKEND", "software")

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, Qt, QUrl
from PySide6.QtGui import QGuiApplication, QKeyEvent
from PySide6.QtQuick import QQuickItem, QQuickView
from PySide6.QtTest import QTest
from trial import wait_for_passcode

from napos import demo
from napos.devices import BarcodeScannerSimulator, DeviceError, KeyboardScanner, ReceiptPrinterSimulator, escpos
from napos.devices.printer import EscposPrinter
from napos.domain.receipt import (
    SAMPLE_RECEIPT_BARCODE,
    code128b_bars,
    is_sample_receipt_barcode,
    parse_receipt_barcode,
    receipt_barcode,
    sample_receipt_barcode,
)
from napos.ui.controller import Controller
from napos.ui.window import make_view


class _Sink:
    def __init__(self) -> None:
        self.sent: list[bytes] = []

    def send(self, data: bytes, *, deadline: float | None = None) -> None:
        self.sent.append(data)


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


_CLOCK = [50000]


def _scan_burst(view: QQuickView, code: str, *, gap: int = 8) -> None:
    _CLOCK[0] += 1000
    for ch in code + "\r":
        _CLOCK[0] += gap
        key = Qt.Key.Key_Return if ch == "\r" else Qt.Key(ord(ch.upper()))
        event = QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier, ch, False)
        event.setTimestamp(_CLOCK[0])
        QCoreApplication.sendEvent(view, event)


# ----- Domain: receipt barcode token generation, parsing, and Code 128B bars -----


def test_receipt_barcode_token_meets_scanner_minimum_length() -> None:
    assert receipt_barcode(1) == "R-1"
    assert len(receipt_barcode(1)) >= KeyboardScanner.SHORTEST
    assert receipt_barcode(104) == "R-104"
    assert sample_receipt_barcode() == SAMPLE_RECEIPT_BARCODE == "R-SAMPLE"
    assert len(sample_receipt_barcode()) >= KeyboardScanner.SHORTEST
    assert is_sample_receipt_barcode("R-SAMPLE")
    assert is_sample_receipt_barcode("  r-sample  ")
    assert not is_sample_receipt_barcode("R-104")
    with pytest.raises(ValueError):
        receipt_barcode(0)
    with pytest.raises(ValueError):
        receipt_barcode(-5)


def test_parse_receipt_barcode_strict_and_plain_modes() -> None:
    assert parse_receipt_barcode("R-1") == 1
    assert parse_receipt_barcode("R-104") == 104
    assert parse_receipt_barcode("  r-205  ") == 205
    assert parse_receipt_barcode("104") is None
    assert parse_receipt_barcode("104", allow_plain_number=True) == 104
    assert parse_receipt_barcode("0", allow_plain_number=True) is None
    for invalid in (
        "",
        "R-",
        "R-0",
        "R-abc",
        SAMPLE_RECEIPT_BARCODE,
        "r-sample",
        "4006381333931",
        "GC-1234-5678",
        "SC-1234-5678",
        "R-12-34",
    ):
        assert parse_receipt_barcode(invalid) is None
    assert parse_receipt_barcode(SAMPLE_RECEIPT_BARCODE, allow_plain_number=True) is None


def test_code128b_bars_fit_58mm_and_80mm_thermal_paper() -> None:
    tokens = [receipt_barcode(number) for number in (1, 104, 999999, 99999999)] + [sample_receipt_barcode()]
    for token in tokens:
        bars, modules = code128b_bars(token)
        assert bars and modules == 11 * (len(token) + 2) + 13
        # 2 dots/module + 10-module quiet zones on each side must fit 58 mm (384 dots) and 80 mm (576 dots).
        dots = (modules + 20) * 2
        assert dots <= 384
    assert code128b_bars("") == ([], 0)
    assert code128b_bars("\x1b\x00") == ([], 0)


# ----- ESC/POS framing and printers -----


@pytest.mark.parametrize("columns", [32, 48])
def test_escpos_receipt_emits_centered_code128_before_cut(columns: int) -> None:
    sink = _Sink()
    EscposPrinter(sink, columns).print_receipt(["Demo Shop", "Receipt #104", "Total  $9.25"], barcode="R-104")
    (data,) = sink.sent
    assert data.startswith(escpos.RESET + escpos.TABLE_437)
    assert data.endswith(escpos.FEED_AND_CUT)
    expected_barcode = (
        b"\n"
        + escpos.ALIGN_CENTER
        + escpos.BARCODE_HEIGHT
        + escpos.BARCODE_WIDTH
        + escpos.BARCODE_HRI_BELOW
        + escpos.GS
        + b"k"
        + bytes((escpos.CODE128, len(b"{BR-104")))
        + b"{BR-104"
        + b"\n"
        + escpos.ALIGN_LEFT
    )
    assert expected_barcode in data
    assert data.index(b"Total") < data.index(expected_barcode) < data.index(escpos.FEED_AND_CUT)


def test_escpos_code128_sanitizes_control_bytes_and_escapes_braces() -> None:
    assert escpos.KICK_DRAWER not in escpos.code128("R-104\x1bp\x00\x19\xfa")
    assert escpos.code128("\x1b\x00") == b""
    escaped = escpos.code128("R-{1}")
    assert b"{BR-{{1}" in escaped


def test_printer_simulator_records_barcode_for_sale_refund_and_test_receipts(qt_app: QGuiApplication) -> None:
    assert qt_app
    printer = ReceiptPrinterSimulator()
    app = Controller(printer=printer)
    app.start("Alex")

    # 1. Sale receipt
    sale_number = _make_cash_sale(app, "bread")
    assert printer.printed[-1].barcode == f"R-{sale_number}"
    assert not printer.printed[-1].reprint

    # 2. Past sale reprint
    app.go("refund")
    _unlock(app)
    app.refundOpen(sale_number)
    app.refundViewReceipt()
    app.reprintReceiptPreview()
    _wait_until(lambda: not app.view["refund"]["printing"])
    assert printer.printed[-1].barcode == f"R-{sale_number}"
    assert printer.printed[-1].reprint
    app.closeReceiptPreview()

    # 3. Refund receipt encodes original sale number
    app.refundAll(True)
    app.refundReason("Changed their mind")
    app.refundReview()
    app.refundConfirm()
    _wait_until(lambda: not app.view["refund"]["printing"])
    assert printer.printed[-1].barcode == f"R-{sale_number}"
    assert "REFUND RECEIPT" in printer.printed[-1].text

    # 4. Refund reprint also encodes original sale number
    app.refundReprintSlip(0)
    _wait_until(lambda: not app.view["refund"]["printing"])
    assert printer.printed[-1].barcode == f"R-{sale_number}"
    assert printer.printed[-1].reprint

    # 5. Shop test receipt emits reserved sample-only barcode R-SAMPLE
    app.go("shop")
    app.printTestReceipt()
    _wait_until(lambda: not app.view["shopSettings"]["printing"])
    assert printer.printed[-1].barcode == SAMPLE_RECEIPT_BARCODE


def test_escpos_printer_used_for_sale_and_refund_receipts(qt_app: QGuiApplication) -> None:
    assert qt_app
    sink = _Sink()
    printer = EscposPrinter(sink, 32)
    app = Controller(printer=printer)
    app.start("Alex")

    sale_number = _make_cash_sale(app, "coffee")
    expected_payload = f"{{BR-{sale_number}".encode("ascii")
    assert expected_payload in sink.sent[-1]
    assert sink.sent[-1].endswith(escpos.FEED_AND_CUT)

    app.go("refund")
    _unlock(app)
    app.refundOpen(sale_number)
    app.refundAll(True)
    app.refundReason("Damaged or spoiled")
    app.refundReview()
    app.refundConfirm()
    _wait_until(lambda: not app.view["refund"]["printing"])
    assert expected_payload in sink.sent[-1]
    assert b"REFUND RECEIPT" in sink.sent[-1]


# ----- Scanner routing: RefundScreen, refund_search modal, SellScreen -----


def test_refund_screen_scan_opens_sale_and_handles_missing_and_invalid_codes(qt_app: QGuiApplication) -> None:
    assert qt_app
    scanner = BarcodeScannerSimulator()
    app = Controller(scanner=scanner)
    app.start("Alex")
    sale_number = _make_cash_sale(app, "bread")

    app.go("refund")
    _unlock(app)
    assert app.view["refund"]["mode"] == "list"

    # Non-receipt barcode stays on list with helpful feedback.
    scanner.scan("4006381333931")
    assert app.view["refund"]["mode"] == "list"
    assert "R-104" in app.view["message"]

    # Missing sale number shows exact missing-sale message and stays on list view.
    scanner.scan("R-99999")
    assert app.view["refund"]["mode"] == "list"
    assert app.view["message"] == "There is no sale 99999."

    # Valid receipt barcode opens that sale immediately.
    scanner.scan(f"R-{sale_number}")
    assert app.view["refund"]["mode"] == "sale"
    assert app.view["refund"]["sale"] == sale_number


def test_admin_home_receipt_scan_opens_sale_without_second_pin(qt_app: QGuiApplication) -> None:
    assert qt_app
    app = Controller(scanner=KeyboardScanner())
    view = make_view(app)
    view.show()
    QTest.qWait(40)
    try:
        app.start("Alex")
        sale_number = _make_cash_sale(app, "bread")
        app.go("admin_home")
        _unlock(app)
        assert app.view["screen"] == "admin_home" and app._elevated
        _scan_burst(view, "9999999")
        assert app.view["screen"] == "admin_home"
        assert not app.navigation["adminHomeScan"]
        assert "Open Products" in app.view["message"]
        _scan_burst(view, "R-SAMPLE")
        assert app.view["screen"] == "admin_home"
        assert "sample test receipt" in app.view["message"]
        _scan_burst(view, f"R-{sale_number}")
        assert app.view["screen"] == "refund"
        assert app.view["refund"]["sale"] == sale_number
        assert app._elevated and not app.view["lock"]
        app.go("admin_home")
        app.idle()
        assert app.view["screen"] == "locked" and app.view["lock"]
        _scan_burst(view, f"R-{sale_number}")
        assert app.view["screen"] == "locked" and app.view["lock"]
        assert not app._elevated
    finally:
        view.setSource(QUrl())
        view.close()
        QTest.qWait(20)


def test_open_refund_scan_gives_feedback_without_reauth_or_mutation(qt_app: QGuiApplication) -> None:
    assert qt_app
    scanner = BarcodeScannerSimulator()
    app = Controller(scanner=scanner)
    app.start("Alex")
    sale_number = _make_cash_sale(app, "bread")
    app.go("refund")
    _unlock(app)
    scanner.scan(f"R-{sale_number}")
    assert app.view["refund"]["mode"] == "sale"
    assert app._elevated and not app.view["lock"]
    app.refundAll(True)
    before = app.view["refund"]
    # A QTimer.start(msec) call changes its interval; spy on the existing
    # restart path instead of relying on an elapsed-time threshold.
    with patch.object(app._idle, "start", wraps=app._idle.start) as restart_idle:
        scanner.scan("0001001")
        restart_idle.assert_called_once_with()
    assert app.view["message"] == "Scan products on the selling screen."
    assert app.view["refund"]["mode"] == "sale"
    assert app.view["refund"]["sale"] == sale_number
    assert app.view["refund"]["rows"] == before["rows"]
    assert app._elevated and not app.view["lock"]
    assert app._idle.isActive()
    scanner.scan(f"R-{sale_number}")
    assert app.view["message"] == "Go back to Sales list to scan another receipt."
    assert app.view["refund"]["rows"] == before["rows"]
    assert app._elevated and not app.view["lock"]
    scanner.scan(SAMPLE_RECEIPT_BARCODE)
    assert app.view["message"] == "That is a sample test receipt barcode, not a real sale."
    assert app.view["refund"]["sale"] == sale_number
    assert app.view["refund"]["rows"] == before["rows"]
    with patch.object(app._idle, "start", wraps=app._idle.start) as restart_idle:
        app.scan_not_read()
        restart_idle.assert_called_once_with()
    assert app.view["message"] == "Not read. Scan again."
    assert app.view["refund"]["sale"] == sale_number
    assert app.view["refund"]["rows"] == before["rows"]
    assert app._elevated and not app.view["lock"]
    app.idle()
    assert app.view["screen"] == "locked" and app.view["lock"]
    assert not app._elevated


def test_refund_search_modal_accepts_receipt_and_numeric_scans(qt_app: QGuiApplication) -> None:
    assert qt_app
    app = Controller(scanner=KeyboardScanner())
    view = make_view(app)
    view.show()
    QTest.qWait(40)
    try:
        app.start("Alex")
        sale_number = _make_cash_sale(app, "coffee")

        app.go("refund")
        _unlock(app)
        app.refundSearch()
        assert app.field_takes_scan is True

        # Scanning R-<sale_number> in refund_search opens that sale directly.
        _scan_burst(view, f"R-{sale_number}")
        assert app.view["naming"] == {}
        assert app.view["refund"]["mode"] == "sale"
        assert app.view["refund"]["sale"] == sale_number

        # Back to list: scanning a plain numeric code in refund_search also opens that sale directly.
        app.refundBack()
        assert app.view["refund"]["mode"] == "list"
        app.refundSearch()
        _scan_burst(view, str(sale_number).zfill(3))
        assert app.view["refund"]["mode"] == "sale"
        assert app.view["refund"]["sale"] == sale_number

        # Back to list: scanning R-<sale_number> via KeyboardScanner directly on list view also opens it
        # without leaking digits into the manual keypad entry.
        app.refundBack()
        app.key("9")
        _scan_burst(view, f"R-{sale_number}")
        assert app.view["refund"]["mode"] == "sale"
        assert app.view["refund"]["sale"] == sale_number
        assert app.view["entry"] == ""
    finally:
        view.setSource(QUrl())
        view.close()
        QTest.qWait(20)


def test_sell_screen_receipt_scan_requires_admin_passcode_and_preserves_product_scans(qt_app: QGuiApplication) -> None:
    assert qt_app
    scanner = BarcodeScannerSimulator()
    app = Controller(scanner=scanner)
    app.start("Alex")
    sale_number = _make_cash_sale(app, "bread")

    # Existing product barcode scan adds the product and never triggers receipt lookup.
    product = next(item for item in app.products.values() if item.barcode and not item.weighed)
    scanner.scan(product.barcode)
    assert app.view["screen"] == "sell"
    assert not app.view["lock"]
    assert any(line.product.key == product.key for line in app.sale.lines)

    # Scanning a receipt barcode on Sell screen prompts for admin passcode (never bypasses gate).
    scanner.scan(f"R-{sale_number}")
    assert app.view["screen"] == "sell"
    assert app.view["lock"]
    assert app._elevated is False

    # Canceling passcode keeps cashier on Sell screen and un-elevated.
    app.lockCancel()
    assert app.view["screen"] == "sell"
    assert not app.view["lock"]
    assert app._elevated is False

    # Scanning again and entering the admin passcode opens that sale in Sales & refunds.
    scanner.scan(f"R-{sale_number}")
    assert app.view["lock"]
    _unlock(app)
    assert app._elevated is True
    assert app.view["screen"] == "refund"
    assert app.view["refund"]["mode"] == "sale"
    assert app.view["refund"]["sale"] == sale_number


def test_qml_shows_refund_scan_banner_and_receipt_barcode_previews(qt_app: QGuiApplication) -> None:
    assert qt_app
    app = Controller()
    view = make_view(app)
    view.show()
    QTest.qWait(40)
    try:
        app.start("Alex")
        sale_number = _make_cash_sale(app, "bread")

        # RefundScreen list view shows scanner-ready banner
        app.go("refund")
        _unlock(app)
        QTest.qWait(40)
        banner = view.rootObject().findChild(QQuickItem, "refundScanBanner")
        assert banner is not None and banner.isVisible()

        # ReceiptPreviewModal shows Code 128 barcode for the sale
        app.refundOpen(sale_number)
        app.refundViewReceipt()
        QTest.qWait(40)
        modal_barcode = view.rootObject().findChild(QQuickItem, "modalReceiptBarcode")
        assert modal_barcode is not None and modal_barcode.isVisible()
        assert modal_barcode.property("code") == f"R-{sale_number}"

        # ShopScreen live preview shows Code 128 barcode for reserved sample token R-SAMPLE
        app.closeReceiptPreview()
        app.go("shop")
        QTest.qWait(40)
        shop_barcode = view.rootObject().findChild(QQuickItem, "shopReceiptBarcode")
        assert shop_barcode is not None and shop_barcode.isVisible()
        assert shop_barcode.property("code") == SAMPLE_RECEIPT_BARCODE
    finally:
        view.setSource(QUrl())
        view.close()
        QTest.qWait(20)


def test_sample_receipt_barcode_never_opens_real_sale_104(qt_app: QGuiApplication) -> None:
    assert qt_app
    printer = ReceiptPrinterSimulator()
    app = Controller(printer=printer, scanner=KeyboardScanner())
    view = make_view(app)
    view.show()
    QTest.qWait(40)
    try:
        app.start("Alex")

        # Seed a prior sale row with id=103 so the next saved sale is genuine sale #104.
        with app.till.store.db:
            app.till.store.db.execute(
                "INSERT INTO sale (id, checkout, at, clerk, total, rounding)"
                " VALUES (103, 'seed-103', '2026-12-27 12:00', 'Alex', 100, 0)"
            )
        sale_number = _make_cash_sale(app, "bread")
        assert sale_number == 104
        assert printer.printed[-1].barcode == "R-104"

        # Print a Shop & receipts test receipt and confirm it emits the reserved sample barcode.
        app.go("shop")
        _unlock(app)
        app.printTestReceipt()
        _wait_until(lambda: not app.view["shopSettings"]["printing"])
        sample_code = printer.printed[-1].barcode
        assert sample_code == SAMPLE_RECEIPT_BARCODE
        assert sample_code != "R-104"
        assert parse_receipt_barcode(sample_code) is None
        assert parse_receipt_barcode(sample_code, allow_plain_number=True) is None

        # Returning to Sell drops elevation automatically, so we can test Sell un-elevated.
        app.go("sell")
        assert app._elevated is False

        # 1. Sell screen (un-elevated): scanning sample barcode stays on Sell, does not prompt admin gate,
        # does not open sale 104, and does not add anything to the basket.
        _scan_burst(view, sample_code)
        assert app.view["screen"] == "sell"
        assert not app.view["lock"]
        assert app._elevated is False
        assert not app.sale.lines
        assert "sample" in app.view["message"].lower()

        # Product scanner behavior on Sell screen remains intact.
        product = next(item for item in app.products.values() if item.barcode and not item.weighed)
        _scan_burst(view, product.barcode)
        assert app.view["screen"] == "sell"
        assert any(line.product.key == product.key for line in app.sale.lines)
        app.newSale()

        # Genuine R-104 scan on Sell screen still requires admin passcode and then opens real sale 104.
        _scan_burst(view, "R-104")
        assert app.view["screen"] == "sell"
        assert app.view["lock"]
        assert app._elevated is False
        _unlock(app)
        assert app._elevated is True
        assert app.view["screen"] == "refund"
        assert app.view["refund"]["mode"] == "sale"
        assert app.view["refund"]["sale"] == 104

        # 2. Refund list view (elevated): scanning sample barcode stays on list and never opens sale 104.
        app.refundBack()
        assert app.view["refund"]["mode"] == "list"
        _scan_burst(view, sample_code)
        assert app.view["refund"]["mode"] == "list"
        assert "sample" in app.view["message"].lower()

        # Genuine R-104 scan on Refund list opens real sale 104.
        _scan_burst(view, "R-104")
        assert app.view["refund"]["mode"] == "sale"
        assert app.view["refund"]["sale"] == 104

        # 3. Refund search modal: scanning sample barcode keeps modal open with sample notice,
        # never opens sale 104, and does not pollute the list filter.
        app.refundBack()
        app.refundSearch()
        assert app.field_takes_scan is True
        _scan_burst(view, sample_code)
        assert app.view["naming"] != {}
        assert "sample" in app.view["naming"]["message"].lower()
        assert app.view["refund"]["mode"] == "list"
        assert app.view["refund"]["query"] == ""

        # Genuine R-104 scan inside refund_search still opens real sale 104 directly.
        _scan_burst(view, "R-104")
        assert app.view["naming"] == {}
        assert app.view["refund"]["mode"] == "sale"
        assert app.view["refund"]["sale"] == 104

        # 4. Sell screen (already elevated): scanning sample barcode stays on Sell and never opens sale 104.
        app.go("sell")
        app._elevated = True
        _scan_burst(view, sample_code)
        assert app.view["screen"] == "sell"
        assert "sample" in app.view["message"].lower()
        assert not app.sale.lines

        # Genuine R-104 scan while already elevated opens real sale 104 directly.
        _scan_burst(view, "R-104")
        assert app.view["screen"] == "refund"
        assert app.view["refund"]["mode"] == "sale"
        assert app.view["refund"]["sale"] == 104
    finally:
        view.setSource(QUrl())
        view.close()
        QTest.qWait(20)


def test_unplugged_scanner_error_still_raised() -> None:
    scanner = BarcodeScannerSimulator(connected=False)
    with pytest.raises(DeviceError):
        scanner.scan("R-104")
