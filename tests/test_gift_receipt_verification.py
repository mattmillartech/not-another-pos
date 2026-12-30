"""Synthetic verification and compatibility tests for price-hidden gift receipts.

Covers:
1. Zero prices and zero payment/barcode leakage of sensitive amounts (text & ESC/POS bytes).
2. No cash drawer opening and no new payment or database row mutations.
3. Receipt, audit, and reprint semantics for both just-completed and saved/historical sales.
4. Scanner and refund compatibility using a gift receipt's barcode and receipt number.
"""

from __future__ import annotations

import os
import re
import threading
from collections.abc import Callable
from dataclasses import replace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_BACKEND", "software")

from PySide6.QtCore import QCoreApplication, QEvent, Qt, QUrl
from PySide6.QtGui import QGuiApplication, QKeyEvent
from PySide6.QtQuick import QQuickView
from PySide6.QtTest import QTest
from trial import wait_for_passcode

from napos import demo
from napos.devices import (
    REPRINT_MARKER,
    BarcodeScannerSimulator,
    CashDrawerSimulator,
    KeyboardScanner,
    ReceiptPrinterSimulator,
    escpos,
)
from napos.devices.printer import EscposPrinter
from napos.domain.receipt import parse_receipt_barcode, receipt_barcode
from napos.domain.sale import Discount, Product
from napos.domain.shop import ShopProfile
from napos.ui.controller import Controller
from napos.ui.window import make_view

_AUDIT_TABLES: tuple[str, ...] = (
    "sale",
    "sale_line",
    "payment",
    "payment_reversal",
    "payment_correction",
    "cash_drawer_event",
    "refund",
    "refund_line",
    "refund_method",
    "stored_value_card",
    "stored_value_entry",
    "invoice",
    "invoice_payment",
    "catalog_audit",
)

_CLOCK = [70000]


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


def _unlock(app: Controller, screen: str | None = None) -> None:
    if screen is not None:
        app.go(screen)
    if app.view["lock"]:
        for digit in demo.ADMIN_PASSCODE:
            app.lockKey(digit)
        app.lockOk()
        wait_for_passcode(app)


def _snapshot_db(app: Controller) -> dict[str, list[tuple[object, ...]]]:
    db = app.till.store.db
    return {table: db.execute(f"SELECT * FROM {table}").fetchall() for table in _AUDIT_TABLES}


def _scan_burst(view: QQuickView, code: str, *, gap: int = 8) -> None:
    _CLOCK[0] += 1000
    for ch in code + "\r":
        _CLOCK[0] += gap
        key = Qt.Key.Key_Return if ch == "\r" else Qt.Key(ord(ch.upper()))
        event = QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier, ch, False)
        event.setTimestamp(_CLOCK[0])
        QCoreApplication.sendEvent(view, event)


# 1. Zero prices and zero payment/barcode leakage of sensitive amounts


def test_gift_receipt_zero_prices_and_zero_payment_or_barcode_leakage(qt_app: QGuiApplication) -> None:
    assert qt_app
    sink = _Sink()
    printer = EscposPrinter(sink, 48)
    app = Controller(printer=printer)
    app.till.set_shop_profile(
        ShopProfile(
            name="Oakridge Market",
            receipt_header="100 Main Street",
            receipt_footer="Exchange within 30 days.",
            cash_step=5,
        )
    )
    app.till.set_tax(replace(app.till.tax, enabled=True))
    app.sale.cash_step = 5
    app.sale.tax = app.till.tax
    # Add a synthetic taxed product whose price triggers cash rounding after discount.
    candle = Product("candle", "Beeswax Candle", 1237, "Gifts", tax="standard")
    app.till.put_product(candle)
    app.start("Alex")

    # Issue a synthetic gift card first so we can redeem part of it in the main sale.
    redeem_code = "GC-9012-3456"
    app.sale.add_gift_card(5000, redeem_code)
    app.sale.pay_cash(5000)
    app._finish_or_stay(0)
    _wait_until(lambda: len(sink.sent) == 1 and not app.view["saved"]["printing"])
    app.newSale()

    # Build a rich sale with: taxed + rounded item, tax-exempt item with price-bearing/contact note,
    # newly issued gift card, discount, customer name, contact/price sale note, and split gift-card + cash payment.
    app.sale.cash_step = 5
    app.sale.add(candle)
    app.tap("bread")
    line_note = "Price matched to $5.50 (20% off) for Casey Morgan"
    sale_note = "Hold for Casey Morgan 555-0199 / casey@example.test, paid 20 deposit"
    app.sale.set_line_note(1, line_note)
    app.sale.set_line_tax_exempt(1, True, reason="Resale", ref="EX-77", by="Owner")
    issued_code = "GC-7788-9900"
    app.sale.add_gift_card(2500, issued_code)
    app.sale.set_discount(Discount("10% off", points=1000))
    app.sale.set_note(sale_note)
    customer = app.till.store.customers.create("Casey Morgan")
    app.sale.set_customer(customer.id, customer.name)
    app.sale.pay_gift_card(redeem_code, 1000, 5000)
    remaining_due = app.sale.due
    assert remaining_due > 0
    # Overpay in cash (in cash_step increments) so both cash rounding and change are non-zero.
    assert app.sale.tax_total > 0
    cash_tender = app.sale.cash_due + 1000
    cash_payment = app.sale.pay_cash(cash_tender)
    assert app.sale.rounding != 0
    change = cash_payment.change
    assert change > 0
    app._finish_or_stay(change)
    _wait_until(lambda: len(sink.sent) == 2 and not app.view["saved"]["printing"])
    sale_id = int(app.view["saved"]["receipt"])

    # Sanity-check: the standard receipt contains prices, totals, tax, rounding, tenders, change, balances, and notes.
    standard_bytes = sink.sent[-1]
    assert b"$" in standard_bytes
    assert b"Total" in standard_bytes
    assert b"Tax" in standard_bytes
    assert b"Discounts" in standard_bytes
    assert b"Cash rounding" in standard_bytes
    assert b"Change" in standard_bytes
    assert b"Balance" in standard_bytes
    assert b"Remaining" in standard_bytes
    assert b"Casey Morgan" in standard_bytes
    assert b"Price matched to $5.50" in standard_bytes
    assert b"casey@example.test" in standard_bytes

    # Print gift receipt from SavedScreen and inspect raw ESC/POS bytes.
    app.printGiftReceipt()
    _wait_until(lambda: len(sink.sent) == 3 and not app.view["saved"]["printing"])
    post_sale_gift_bytes = sink.sent[-1]

    expected_token = receipt_barcode(sale_id)
    expected_barcode_cmd = escpos.code128(expected_token)
    assert expected_barcode_cmd in post_sale_gift_bytes
    assert post_sale_gift_bytes.count(escpos.GS + b"k") == 1
    assert escpos.KICK_DRAWER not in post_sale_gift_bytes

    # Strip the barcode command and inspect the text body for zero leakage.
    body_text = post_sale_gift_bytes.replace(expected_barcode_cmd, b"").decode("cp437", errors="replace")
    assert "GIFT RECEIPT" in body_text
    assert f"Receipt #{sale_id}" in body_text
    assert "Beeswax Candle" in body_text
    assert "Bread loaf" in body_text
    assert "Exchange within 30 days." in body_text
    for forbidden in (
        "$",
        "Total",
        "Subtotal",
        "Discount",
        "Tax",
        "Tax-exempt",
        "Resale",
        "EX-77",
        "Cash rounding",
        "Rounding",
        "Cash",
        "Change",
        "Balance",
        "Remaining",
        "Casey Morgan",
        "Note:",
        "Price matched",
        "5.50",
        "20%",
        "555-0199",
        "casey@example.test",
        "deposit",
        "12.37",
        "25.00",
        "40.00",
        "50.00",
        "10.00",
    ):
        assert forbidden not in body_text, f"Leaked {forbidden!r} in post-sale gift receipt:\n{body_text}"

    # Verify historical preview and print from RefundScreen emit identical zero-leakage gift slip and barcode.
    app.newSale()
    _unlock(app, "refund")
    app.refundOpen(sale_id)
    app.refundViewReceipt()
    assert line_note in app.view["receiptPreview"]["text"]
    assert sale_note in app.view["receiptPreview"]["text"]
    app.setReceiptPreviewMode("gift")
    preview = app.view["receiptPreview"]
    assert preview["mode"] == "gift"
    assert preview["barcode"] == expected_token
    for forbidden in (
        "$",
        "Total",
        "Discount",
        "Tax",
        "Rounding",
        "Cash",
        "Change",
        "Balance",
        "Remaining",
        "Casey Morgan",
        "Note:",
        "Price matched",
        "5.50",
        "555-0199",
        "casey@example.test",
        "deposit",
    ):
        assert forbidden not in preview["text"]

    app.reprintReceiptPreview()
    _wait_until(lambda: len(sink.sent) == 4 and not app.view["receiptPreview"]["printing"])
    historical_gift_bytes = sink.sent[-1]
    assert expected_barcode_cmd in historical_gift_bytes
    assert historical_gift_bytes.count(escpos.GS + b"k") == 1
    assert escpos.KICK_DRAWER not in historical_gift_bytes
    hist_body = historical_gift_bytes.replace(expected_barcode_cmd, b"").decode("cp437", errors="replace")
    assert "$" not in hist_body
    assert "GIFT RECEIPT" in hist_body
    for forbidden in ("Casey Morgan", "Note:", "Price matched", "555-0199", "casey@example.test"):
        assert forbidden not in hist_body
    app.closeReceiptPreview()

    # Verify invoice sale gift preview/print from InvoiceScreen omits customer, unpaid amount, PO note, and checkout notes.
    app.go("sell")
    app.tap("coffee")
    inv_line_note = "Invoice trade price $3.80 (15% off)"
    inv_sale_note = "Billing contact: alex.harbour@example.test / 555-0177"
    app.sale.set_line_note(0, inv_line_note)
    app.sale.set_note(inv_sale_note)
    app.go("pay")
    app.sale.pay_invoice(app.sale.due, "Harbour Catering", "PO-908")
    app._finish_or_stay(0)
    _wait_until(lambda: len(sink.sent) == 5 and not app.view["saved"]["printing"])
    inv_sale_id = int(app.view["saved"]["receipt"])
    app.newSale()

    _unlock(app, "invoices")
    app.invoiceLook(inv_sale_id)
    app.invoiceViewReceipt()
    assert inv_line_note in app.view["receiptPreview"]["text"]
    assert inv_sale_note in app.view["receiptPreview"]["text"]
    app.setReceiptPreviewMode("gift")
    inv_preview = app.view["receiptPreview"]
    assert inv_preview["barcode"] == receipt_barcode(inv_sale_id)
    for forbidden in (
        "$",
        "Harbour Catering",
        "Invoice",
        "not paid yet",
        "PO-908",
        "Total",
        "Note:",
        "3.80",
        "15%",
        "alex.harbour@example.test",
        "555-0177",
    ):
        assert forbidden not in inv_preview["text"]
    app.reprintReceiptPreview()
    _wait_until(lambda: len(sink.sent) == 6 and not app.view["receiptPreview"]["printing"])
    inv_gift_bytes = sink.sent[-1]
    inv_barcode_cmd = escpos.code128(receipt_barcode(inv_sale_id))
    assert inv_barcode_cmd in inv_gift_bytes
    assert escpos.KICK_DRAWER not in inv_gift_bytes
    inv_body = inv_gift_bytes.replace(inv_barcode_cmd, b"").decode("cp437", errors="replace")
    for forbidden in (
        "$",
        "Harbour Catering",
        "Note:",
        "3.80",
        "15%",
        "alex.harbour@example.test",
        "555-0177",
    ):
        assert forbidden not in inv_body
    app.closeReceiptPreview()


def test_gift_receipt_omits_ordinary_checkout_notes_while_normal_receipt_keeps_them(qt_app: QGuiApplication) -> None:
    """Ordinary checkout line and sale notes (price-bearing, contact-bearing, or plain) are omitted from gift receipts
    structurally while remaining intact on normal receipts, standard reprints, and persisted sale records."""
    assert qt_app
    printer = ReceiptPrinterSimulator(connected=True)
    app = Controller(printer=printer)
    app.start("Alex")

    price_line_note = "Agreed 25 percent off, 14.50 net"
    contact_line_note = "Call Taylor Brooks 555-0188"
    plain_line_note = "Back shelf box"
    sale_note = "Invoice contact taylor.brooks@example.test — manager override $9.00"

    app.tap("bread")
    app.tap("coffee")
    app.tap("tea")
    app.sale.set_line_note(0, price_line_note)
    app.sale.set_line_note(1, contact_line_note)
    app.sale.set_line_note(2, plain_line_note)
    app.sale.set_note(sale_note)

    app.go("pay")
    app.quickCash(0)
    app.acceptCash()
    _wait_until(lambda: len(printer.printed) == 1 and not app.view["saved"]["printing"])
    sale_id = int(app.view["saved"]["receipt"])

    # 1. Normal post-sale receipt preserves all line and sale notes intact.
    normal_receipt = printer.printed[0].text
    for expected in (price_line_note, contact_line_note, plain_line_note, sale_note):
        assert expected in normal_receipt

    # 2. Post-sale gift receipt omits every ordinary checkout line and sale note (not just $-bearing text).
    app.printGiftReceipt()
    _wait_until(lambda: len(printer.printed) == 2 and not app.view["saved"]["printing"])
    post_sale_gift = printer.printed[1].text
    assert "GIFT RECEIPT" in post_sale_gift
    assert "Bread loaf  \u00d7 1" in post_sale_gift
    assert "Coffee  \u00d7 1" in post_sale_gift
    assert "Tea tin  \u00d7 1" in post_sale_gift
    for omitted in (
        "Note:",
        price_line_note,
        contact_line_note,
        plain_line_note,
        sale_note,
        "14.50",
        "Taylor Brooks",
        "555-0188",
        "taylor.brooks@example.test",
        "Back shelf",
        "$",
    ):
        assert omitted not in post_sale_gift

    # 3. Post-sale standard reprint still keeps all notes intact.
    app.reprintReceipt()
    _wait_until(lambda: len(printer.printed) == 3 and not app.view["saved"]["printing"])
    post_sale_reprint = printer.printed[2].text
    for expected in (price_line_note, contact_line_note, plain_line_note, sale_note):
        assert expected in post_sale_reprint

    # 4. Saved/historical RefundScreen preview and print: standard keeps notes, gift omits all ordinary notes.
    app.newSale()
    _unlock(app, "refund")
    app.refundOpen(sale_id)
    app.refundViewReceipt()
    standard_preview = app.view["receiptPreview"]["text"]
    for expected in (price_line_note, contact_line_note, plain_line_note, sale_note):
        assert expected in standard_preview

    app.setReceiptPreviewMode("gift")
    gift_preview = app.view["receiptPreview"]["text"]
    assert "GIFT RECEIPT" in gift_preview
    for omitted in (
        "Note:",
        price_line_note,
        contact_line_note,
        plain_line_note,
        sale_note,
        "14.50",
        "Taylor Brooks",
        "555-0188",
        "taylor.brooks@example.test",
        "Back shelf",
        "$",
    ):
        assert omitted not in gift_preview

    app.reprintReceiptPreview()
    _wait_until(lambda: len(printer.printed) == 4 and not app.view["receiptPreview"]["printing"])
    saved_gift_print = printer.printed[3].text
    for omitted in ("Note:", price_line_note, contact_line_note, plain_line_note, sale_note, "$"):
        assert omitted not in saved_gift_print

    app.setReceiptPreviewMode("standard")
    app.reprintReceiptPreview()
    _wait_until(lambda: len(printer.printed) == 5 and not app.view["receiptPreview"]["printing"])
    saved_standard_reprint = printer.printed[4].text
    for expected in (price_line_note, contact_line_note, plain_line_note, sale_note):
        assert expected in saved_standard_reprint
    app.closeReceiptPreview()

    # 5. Persisted sale record retains the original notes untouched.
    persisted = app.till.sale_receipt(sale_id)
    assert persisted.note == sale_note
    assert [line.note for line in persisted.lines] == [price_line_note, contact_line_note, plain_line_note]


# 2. No cash drawer opening and no new payment or database mutation


def test_gift_receipt_never_opens_drawer_or_mutates_database(qt_app: QGuiApplication) -> None:
    assert qt_app
    printer = ReceiptPrinterSimulator(connected=True)
    drawer = CashDrawerSimulator()
    app = Controller(printer=printer)
    app.till.use_drawer(drawer)
    app.start("Alex")

    # Complete a cash sale (drawer pulses once for the sale itself).
    app.tap("bread")
    app.tap("coffee")
    app.go("pay")
    app.quickCash(0)
    app.acceptCash()
    _wait_until(lambda: len(printer.printed) == 1 and not app.view["saved"]["printing"])
    cash_sale_id = int(app.view["saved"]["receipt"])

    # Snapshot drawer pulses, day totals, and every accounting/audit table before gift receipt actions.
    pulses_before = drawer.pulses  # type: ignore[attr-defined]
    totals_before = app.till.day_totals()
    db_before = _snapshot_db(app)

    # Print gift receipt twice from SavedScreen.
    app.printGiftReceipt()
    _wait_until(lambda: len(printer.printed) == 2 and not app.view["saved"]["printing"])
    app.printGiftReceipt()
    _wait_until(lambda: len(printer.printed) == 3 and not app.view["saved"]["printing"])

    assert drawer.pulses == pulses_before  # type: ignore[attr-defined]
    assert app.till.day_totals() == totals_before
    assert _snapshot_db(app) == db_before

    # Also create an invoice sale so we can test InvoiceScreen gift preview/print as well.
    app.newSale()
    app.tap("tea")
    app.go("pay")
    app.sale.pay_invoice(app.sale.due, "Pine Cafe", "INV-12")
    app._finish_or_stay(0)
    _wait_until(lambda: len(printer.printed) == 4 and not app.view["saved"]["printing"])
    inv_sale_id = int(app.view["saved"]["receipt"])
    app.newSale()

    pulses_after_sales = drawer.pulses  # type: ignore[attr-defined]
    totals_after_sales = app.till.day_totals()
    db_after_sales = _snapshot_db(app)

    # Preview, toggle modes, and print gift receipt from RefundScreen.
    _unlock(app, "refund")
    app.refundOpen(cash_sale_id)
    app.refundViewReceipt()
    app.setReceiptPreviewMode("gift")
    app.setReceiptPreviewMode("standard")
    app.setReceiptPreviewMode("gift")
    app.reprintReceiptPreview()
    _wait_until(lambda: len(printer.printed) == 5 and not app.view["receiptPreview"]["printing"])
    app.closeReceiptPreview()

    # Preview, toggle mode, and print gift receipt from InvoiceScreen.
    _unlock(app, "invoices")
    app.invoiceLook(inv_sale_id)
    app.invoiceViewReceipt()
    app.setReceiptPreviewMode("gift")
    app.reprintReceiptPreview()
    _wait_until(lambda: len(printer.printed) == 6 and not app.view["receiptPreview"]["printing"])
    app.closeReceiptPreview()

    assert drawer.pulses == pulses_after_sales  # type: ignore[attr-defined]
    assert app.till.day_totals() == totals_after_sales
    assert _snapshot_db(app) == db_after_sales


# 3. Correct receipt, audit, and reprint semantics


def test_gift_receipt_preserves_receipt_audit_and_reprint_semantics(qt_app: QGuiApplication) -> None:
    assert qt_app
    printer = ReceiptPrinterSimulator(connected=True)
    app = Controller(printer=printer)
    app.start("Alex")

    # Complete a sale on SavedScreen.
    app.tap("bread")
    app.go("pay")
    app.quickCash(0)
    app.acceptCash()
    _wait_until(lambda: len(printer.printed) == 1 and not app.view["saved"]["printing"])
    sale_id = int(app.view["saved"]["receipt"])
    original_job = printer.printed[0]
    assert original_job.reprint is False
    assert REPRINT_MARKER not in original_job.lines
    saved_last_receipt = app._last_receipt

    # 1. Post-sale gift receipt uses reprint=False (no *** REPRINT ***), leaves _last_receipt intact.
    app.printGiftReceipt()
    _wait_until(lambda: len(printer.printed) == 2 and not app.view["saved"]["printing"])
    gift_job = printer.printed[1]
    assert gift_job.reprint is False
    assert REPRINT_MARKER not in gift_job.lines
    assert "GIFT RECEIPT" in gift_job.lines
    assert app.view["saved"]["reprintStatus"] == "Gift receipt printed."
    assert app._last_receipt == saved_last_receipt

    # 2. Subsequent standard reprint on SavedScreen still prints full receipt with *** REPRINT ***.
    app.reprintReceipt()
    _wait_until(lambda: len(printer.printed) == 3 and not app.view["saved"]["printing"])
    reprint_job = printer.printed[2]
    assert reprint_job.reprint is True
    assert reprint_job.lines[0] == REPRINT_MARKER
    assert "$" in reprint_job.text
    assert app.view["saved"]["reprintStatus"] == "Receipt reprinted."

    # 3. Concurrent double-tap on printGiftReceipt() while busy is ignored.
    started = threading.Event()
    release = threading.Event()
    calls = 0

    class BlockingPrinter(ReceiptPrinterSimulator):
        def print_receipt(self, lines, *, reprint: bool = False, barcode: str = "") -> None:
            nonlocal calls
            calls += 1
            started.set()
            release.wait(2.0)
            super().print_receipt(lines, reprint=reprint, barcode=barcode)

    blocking = BlockingPrinter(connected=True)
    app.printer = blocking
    app.printGiftReceipt()
    assert started.wait(1.0)
    assert app.view["saved"]["printing"] is True
    app.printGiftReceipt()  # ignored while printing
    release.set()
    _wait_until(lambda: not app.view["saved"]["printing"])
    assert calls == 1
    assert app.view["saved"]["reprintStatus"] == "Gift receipt printed."

    # 4. Historical receipt semantics on RefundScreen: gift vs standard reprint, mode reset, persisted state intact.
    app.printer = printer
    app.newSale()
    persisted_receipt_before = app.till.sale_receipt(sale_id)
    past_sale_before = app.till.past_sale(sale_id)

    _unlock(app, "refund")
    app.refundOpen(sale_id)
    app.refundViewReceipt()
    assert app.view["receiptPreview"]["mode"] == "standard"

    app.setReceiptPreviewMode("gift")
    app.reprintReceiptPreview()
    _wait_until(lambda: len(printer.printed) == 4 and not app.view["receiptPreview"]["printing"])
    hist_gift = printer.printed[3]
    assert hist_gift.reprint is False
    assert REPRINT_MARKER not in hist_gift.lines
    assert "GIFT RECEIPT" in hist_gift.lines
    assert app.view["receiptPreview"]["reprintStatus"] == "Gift receipt printed."

    app.setReceiptPreviewMode("standard")
    app.reprintReceiptPreview()
    _wait_until(lambda: len(printer.printed) == 5 and not app.view["receiptPreview"]["printing"])
    hist_standard = printer.printed[4]
    assert hist_standard.reprint is True
    assert hist_standard.lines[0] == REPRINT_MARKER
    assert "$" in hist_standard.text
    assert app.view["receiptPreview"]["reprintStatus"] == "Receipt reprinted."

    # Closing and reopening preview always resets mode to "standard".
    app.setReceiptPreviewMode("gift")
    app.closeReceiptPreview()
    app.refundViewReceipt()
    assert app.view["receiptPreview"]["mode"] == "standard"
    app.closeReceiptPreview()

    assert app.till.sale_receipt(sale_id) == persisted_receipt_before
    assert app.till.past_sale(sale_id) == past_sale_before

    # 5. Historical semantics on InvoiceScreen: gift preview print vs direct invoiceReprint().
    app.go("sell")
    app.tap("coffee")
    app.go("pay")
    app.sale.pay_invoice(app.sale.due, "Cedar Bistro", "PO-11")
    app._finish_or_stay(0)
    _wait_until(lambda: len(printer.printed) == 6 and not app.view["saved"]["printing"])
    inv_sale_id = int(app.view["saved"]["receipt"])
    app.newSale()

    _unlock(app, "invoices")
    app.invoiceLook(inv_sale_id)
    app.invoiceViewReceipt()
    app.setReceiptPreviewMode("gift")
    app.reprintReceiptPreview()
    _wait_until(lambda: len(printer.printed) == 7 and not app.view["receiptPreview"]["printing"])
    inv_gift = printer.printed[6]
    assert inv_gift.reprint is False
    assert REPRINT_MARKER not in inv_gift.lines
    assert "GIFT RECEIPT" in inv_gift.lines
    assert app.view["invoices"]["reprintStatus"] == "Gift receipt printed."
    app.closeReceiptPreview()

    app.invoiceReprint()
    _wait_until(lambda: len(printer.printed) == 8 and not app.view["invoices"]["printing"])
    inv_reprint = printer.printed[7]
    assert inv_reprint.reprint is True
    assert inv_reprint.lines[0] == REPRINT_MARKER
    assert "Invoice to Cedar Bistro, not paid yet" in inv_reprint.text
    assert app.view["invoices"]["reprintStatus"] == "Receipt reprinted."


# 4. Scanner and refund compatibility


def test_gift_receipt_barcode_and_number_resolve_sale_in_scanner_and_refund_flow(qt_app: QGuiApplication) -> None:
    assert qt_app
    printer = ReceiptPrinterSimulator(connected=True)
    scanner = BarcodeScannerSimulator()
    app = Controller(printer=printer, scanner=scanner)
    app.start("Alex")

    app.tap("bread")
    app.tap("coffee")
    app.sale.set_discount(Discount("10% off", points=1000))
    app.go("pay")
    app.quickCash(0)
    app.acceptCash()
    _wait_until(lambda: len(printer.printed) == 1 and not app.view["saved"]["printing"])
    sale_id = int(app.view["saved"]["receipt"])
    expected_total = app.till.sale_receipt(sale_id).total

    # Print the gift receipt and verify prices stay hidden while lookup token & receipt number are present.
    app.printGiftReceipt()
    _wait_until(lambda: len(printer.printed) == 2 and not app.view["saved"]["printing"])
    gift_job = printer.printed[1]
    assert "$" not in gift_job.text
    gift_barcode = gift_job.barcode
    assert parse_receipt_barcode(gift_barcode) == sale_id
    match = re.search(r"Receipt #(\d+)", gift_job.text)
    assert match is not None
    gift_receipt_number = int(match.group(1))
    assert gift_receipt_number == sale_id

    app.newSale()

    # A. Scanning the gift receipt barcode on SellScreen enforces admin passcode, then opens the original sale.
    scanner.scan(gift_barcode)
    assert app.view["screen"] == "sell"
    assert app.view["lock"]
    assert app._elevated is False
    _unlock(app)
    assert app.view["screen"] == "refund"
    assert app.view["refund"]["mode"] == "sale"
    assert app.view["refund"]["sale"] == sale_id

    # B. Scanning the gift receipt barcode directly on RefundScreen list view opens the original sale.
    app.refundBack()
    assert app.view["refund"]["mode"] == "list"
    scanner.scan(gift_barcode)
    assert app.view["refund"]["mode"] == "sale"
    assert app.view["refund"]["sale"] == sale_id

    # C. Completing a refund from the sale opened via the gift receipt barcode refunds the full original amount.
    app.refundAll(True)
    app.refundReason("Gift return")
    app.refundReview()
    app.refundConfirm()
    _wait_until(lambda: len(printer.printed) == 3 and not app.view["refund"]["printing"])
    refund_job = printer.printed[2]
    assert "REFUND RECEIPT" in refund_job.text
    assert refund_job.barcode == gift_barcode
    refunds = app.till.store.sale_refund_summaries(sale_id)
    assert len(refunds) == 1
    assert refunds[0][2] == expected_total
    # Gift slip itself remained price-free.
    assert "$" not in gift_job.text


def test_gift_receipt_keyboard_scan_and_number_lookup_in_refund_search(qt_app: QGuiApplication) -> None:
    assert qt_app
    printer = ReceiptPrinterSimulator(connected=True)
    app = Controller(printer=printer, scanner=KeyboardScanner())
    view = make_view(app)
    view.show()
    QTest.qWait(40)
    try:
        app.start("Alex")
        app.tap("coffee")
        app.go("pay")
        app.quickCash(0)
        app.acceptCash()
        _wait_until(lambda: len(printer.printed) == 1 and not app.view["saved"]["printing"])
        sale_id = int(app.view["saved"]["receipt"])

        app.printGiftReceipt()
        _wait_until(lambda: len(printer.printed) == 2 and not app.view["saved"]["printing"])
        gift_job = printer.printed[1]
        assert "$" not in gift_job.text
        gift_barcode = gift_job.barcode
        match = re.search(r"Receipt #(\d+)", gift_job.text)
        assert match is not None
        receipt_num_str = match.group(1)

        app.newSale()
        _unlock(app, "refund")

        # Scan gift receipt barcode into refund_search modal -> resolves original sale.
        app.refundSearch()
        _scan_burst(view, gift_barcode)
        assert app.view["naming"] == {}
        assert app.view["refund"]["mode"] == "sale"
        assert app.view["refund"]["sale"] == sale_id

        # Scan plain receipt number printed on the gift receipt into refund_search modal -> resolves original sale.
        app.refundBack()
        app.refundSearch()
        _scan_burst(view, receipt_num_str.zfill(3))
        assert app.view["naming"] == {}
        assert app.view["refund"]["mode"] == "sale"
        assert app.view["refund"]["sale"] == sale_id
    finally:
        view.setSource(QUrl())
        view.close()
        app.close()
        QTest.qWait(20)
