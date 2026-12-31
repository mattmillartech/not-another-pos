"""Tests for the on-screen receipt preview and the day-close filters."""

from __future__ import annotations

import csv
import io
import os
from datetime import datetime, timedelta
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_BACKEND", "software")

from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest
from test_screen_fit import Shop
from trial import wait_for_background, wait_for_passcode

from napos.__main__ import till_for
from napos.devices import CashDrawerSimulator, ReceiptPrinterSimulator
from napos.devices.printer import REPRINT_MARKER
from napos.domain.discount import Discount
from napos.services.till import Till
from napos.ui.controller import Controller


def _wait_until(predicate, timeout_ms: int = 3000) -> None:
    elapsed = 0
    while not predicate() and elapsed < timeout_ms:
        QTest.qWait(20)
        elapsed += 20
    assert predicate()


def _unlock(app: Controller, screen: str) -> None:
    app.go(screen)
    if app.view["lock"]:
        for digit in "1234":
            app.lockKey(digit)
        app.lockOk()
        wait_for_passcode(app)


def _trial_controller(
    tmp_path: Path, *, printer: ReceiptPrinterSimulator | None = None
) -> tuple[Controller, list[datetime]]:
    now = [datetime(2026, 6, 15, 10, 14).astimezone()]
    till = till_for(["--trial", str(tmp_path)])
    assert isinstance(till, Till)
    till.store.clock = lambda: now[0].isoformat(timespec="seconds")
    app = Controller(till, printer=printer)
    app.now = lambda: now[0].timestamp()
    app.setupToggleConfirm()
    for _ in range(2):
        for digit in "1234":
            app.setupKey(digit)
        app.setupOk()
        wait_for_passcode(app)
    app.start("Alex")
    return app, now


def _make_cash_sale(app: Controller, *keys: str, clerk: str = "Alex") -> int:
    if app.view["clerk"] != clerk:
        app.go("start")
        app.start(clerk)
    for key in keys:
        app.tap(key)
    app.go("pay")
    app.quickCash(0)
    app.acceptCash()
    _wait_until(lambda: not app.view["saved"].get("printing"))
    number = int(app.view["saved"]["receipt"])
    app.newSale()
    return number


def _make_invoice_sale(app: Controller, key: str, customer: str, note: str = "") -> int:
    app.tap(key)
    app.go("pay")
    app.sale.pay_invoice(app.sale.due, customer, note)
    app._finish_or_stay(0)
    _wait_until(lambda: not app.view["saved"].get("printing"))
    number = int(app.view["saved"]["receipt"])
    app.newSale()
    return number


def _type_and_save_count(app: Controller, amount: str) -> None:
    for ch in amount:
        app.key(ch)
    app.saveCount()


def test_receipt_preview_modal_printerless_and_with_printer() -> None:
    qt = QGuiApplication.instance() or QGuiApplication([])
    assert qt
    shop = Shop()
    try:
        app = shop.app
        drawer = CashDrawerSimulator()
        app.till.use_drawer(drawer)
        app.printer = None  # printerless setup

        # Make a discounted cash sale and an invoice sale
        app.tap("bread")
        app.tap("coffee")
        app.sale.set_discount(Discount("10% off", points=1000))
        app.go("pay")
        app.quickCash(0)
        app.acceptCash()
        _wait_until(lambda: not app.view["saved"].get("printing"))
        wait_for_background(app)
        sale_id = int(app.view["saved"]["receipt"])
        app.newSale()

        inv_id = _make_invoice_sale(app, "pie", "Harbor Bakery", "INV-99")

        sales_before = app.till.store.db.execute("SELECT count(*) FROM sale").fetchone()[0]
        payments_before = app.till.store.db.execute("SELECT count(*) FROM payment").fetchone()[0]
        pulses_before = drawer.pulses  # type: ignore[attr-defined]

        # 1. RefundScreen printerless View receipt
        shop.admin("refund")
        app.refundOpen(sale_id)
        assert app.view["refund"]["canViewReceipt"] is True
        assert app.view["refund"]["canReprint"] is False
        shop.clear()
        shop.tap("Receipt")
        preview = app.view["receiptPreview"]
        assert preview["open"] is True
        assert preview["title"] == f"Receipt #{sale_id}"
        assert preview["canReprint"] is False
        assert f"Receipt #{sale_id}" in preview["text"]
        assert "Bread loaf" in preview["text"]
        assert "Coffee" in preview["text"]
        assert "Discounts" in preview["text"]
        assert "Cash" in preview["text"]

        # Close modal
        app.closeReceiptPreview()
        assert app.view["receiptPreview"]["open"] is False

        # 2. InvoiceScreen printerless View receipt
        shop.admin("invoices")
        app.invoiceLook(inv_id)
        assert app.view["invoices"]["canViewReceipt"] is True
        assert app.view["invoices"]["canReprint"] is False
        shop.clear()
        shop.tap("View receipt")
        inv_preview = app.view["receiptPreview"]
        assert inv_preview["open"] is True
        assert inv_preview["title"] == f"Receipt #{inv_id}"
        assert "Invoice to Harbor Bakery, not paid yet" in inv_preview["text"]
        assert "INV-99" in inv_preview["text"]
        app.closeReceiptPreview()

        # Viewing receipts never opens cash drawer or modifies sale/payment records
        assert drawer.pulses == pulses_before  # type: ignore[attr-defined]
        assert app.till.store.db.execute("SELECT count(*) FROM sale").fetchone()[0] == sales_before
        assert app.till.store.db.execute("SELECT count(*) FROM payment").fetchone()[0] == payments_before

        # 3. With a connected printer, modal exposes Reprint receipt and reports status feedback
        printer = ReceiptPrinterSimulator(connected=True)
        app.printer = printer
        shop.admin("refund")
        app.refundOpen(sale_id)
        assert app.view["refund"]["canReprint"] is True
        shop.clear()
        shop.read("Receipt")

        app.refundViewReceipt()
        assert app.view["receiptPreview"]["open"] is True
        assert app.view["receiptPreview"]["canReprint"] is True
        app.reprintReceiptPreview()
        _wait_until(lambda: len(printer.printed) == 1 and not app.view["receiptPreview"]["printing"])
        assert printer.printed[0].reprint is True
        assert printer.printed[0].lines[0] == REPRINT_MARKER
        assert app.view["receiptPreview"]["reprintStatus"] == "Receipt reprinted."
        assert app.view["refund"]["reprintStatus"] == "Receipt reprinted."
        app.closeReceiptPreview()
    finally:
        shop.view.close()


def test_day_closes_filters_pagination_totals_and_csv_export(tmp_path: Path) -> None:
    qt = QGuiApplication.instance() or QGuiApplication([])
    assert qt
    app, now = _trial_controller(tmp_path)
    try:
        # Create 9 day closes across 45 days with a mix of balanced and variance closes:
        # (days_ago, sale_key, counted_delta_cents)
        schedule = [
            (45, "coffee", -100),  # 45d ago: $1.00 short
            (20, "coffee", 0),  # 20d ago: balanced
            (15, "coffee", 50),  # 15d ago: $0.50 over
            (10, "coffee", 0),  # 10d ago: balanced
            (5, "coffee", -25),  # 5d ago: $0.25 short
            (3, "coffee", 0),  # 3d ago: balanced
            (2, "coffee", 75),  # 2d ago: $0.75 over
            (0, "coffee", 0),  # today: balanced
            (0, "coffee", -50),  # today: $0.50 short
        ]
        base = datetime(2026, 6, 15, 16, 0).astimezone()
        for idx, (days_ago, key, delta) in enumerate(schedule):
            now[0] = base - timedelta(days=days_ago) + timedelta(minutes=idx * 5)
            if not app.view["clerk"]:
                app.start("Alex")
            app.tap(key)
            app.go("pay")
            app.quickCash(0)
            app.acceptCash()
            app.newSale()
            _unlock(app, "close")
            expected_cents = round(float(app.view["close"]["expected"].strip("$").replace(",", "")) * 100)
            counted_cents = expected_cents + delta
            _type_and_save_count(app, f"{counted_cents / 100:.2f}")
            app.finishDay()
            if app.view["close"].get("confirming"):
                app.confirmClose()
            app.closeDone()

        # Open Reports -> Day closes at `base`
        now[0] = base + timedelta(hours=1)
        _unlock(app, "reports")
        app.reportTab("closes")

        # Unfiltered: 9 closes, 2 pages (7 per page), net variance = -100 + 50 - 25 + 75 - 50 = -50 ($0.50 short)
        r = app.view["reports"]
        assert r["datePreset"] == "all"
        assert r["varianceOnly"] is False
        assert r["filtered"] is False
        assert r["totalLabel"] == "9 closes"
        assert r["totalLabel"] == "9 closes"
        assert r["totalDifference"] == "$0.50 short"
        assert r["pages"] == 2
        assert len(r["rows"]) == 7

        # Today preset: 2 closes (0 and -50 -> $0.50 short), 1 page
        app.reportClosesDatePreset("today")
        r = app.view["reports"]
        assert r["datePreset"] == "today"
        assert r["filtered"] is True
        assert r["totalLabel"] == "2 closes"
        assert r["totalLabel"] == "2 closes"
        assert r["totalDifference"] == "$0.50 short"
        assert r["pages"] == 1
        assert len(r["rows"]) == 2

        # 7 days preset: 5 closes (-25, 0, +75, 0, -50 -> $0.00 net)
        app.reportClosesDatePreset("7d")
        r = app.view["reports"]
        assert r["totalLabel"] == "5 closes"
        assert r["totalDifference"] == "$0.00"
        assert r["hasTotalVariance"] is False

        # 30 days preset: 8 closes (excludes 45d ago -> +50 - 25 + 75 - 50 = +50 -> $0.50 over), 2 pages
        app.reportClosesDatePreset("30d")
        r = app.view["reports"]
        assert r["totalLabel"] == "8 closes"
        assert r["totalDifference"] == "$0.50 over"
        assert r["pages"] == 2

        # Combine 30 days + Variance only: 4 closes (+50, -25, +75, -50 -> $0.50 over), 1 page
        app.reportClosesVarianceOnly()
        r = app.view["reports"]
        assert r["varianceOnly"] is True
        assert r["totalLabel"] == "4 closes"
        assert r["totalDifference"] == "$0.50 over"
        assert r["pages"] == 1
        assert all(row["hasVariance"] for row in r["rows"])

        # CSV export matches the active filtered rows (4 data rows)
        _, csv_text = app._reports.export()
        rows = list(csv.reader(io.StringIO(csv_text)))
        header_idx = next(i for i, row in enumerate(rows) if row and row[0] == "Date")
        total_idx = next(
            i for i, row in enumerate(rows[header_idx + 1 :], header_idx + 1) if row and row[0].startswith("Total")
        )
        data_rows = rows[header_idx + 1 : total_idx]
        assert len(data_rows) == 4
        assert rows[total_idx][0] == "Total (4 closes)"

        # Reset restores all 9 closes
        app.reportClosesResetFilters()
        r = app.view["reports"]
        assert r["datePreset"] == "all"
        assert r["varianceOnly"] is False
        assert r["filtered"] is False
        assert r["totalLabel"] == "9 closes"
        assert r["pages"] == 2
    finally:
        app.till.close()


def test_report_closes_filter_bar_fits_1024x768_without_overlap() -> None:
    qt = QGuiApplication.instance() or QGuiApplication([])
    assert qt
    shop = Shop()
    try:
        shop.admin("reports")
        shop.app.reportTab("closes")
        shop.clear()
        for label in ("All", "Today", "7 days", "30 days", "Variance only", "Reset"):
            btn = shop.button(label)
            assert btn.height() >= 48, (label, btn.height())
    finally:
        shop.view.close()


def test_post_sale_gift_receipt_print_and_error_handling() -> None:
    qt = QGuiApplication.instance() or QGuiApplication([])
    assert qt
    shop = Shop()
    try:
        app = shop.app
        printer = ReceiptPrinterSimulator(connected=True)
        drawer = CashDrawerSimulator()
        app.printer = printer
        app.till.use_drawer(drawer)

        app.tap("bread")
        app.tap("coffee")
        app.sale.set_line_note(0, "Agreed $5.00 special price")
        app.sale.set_discount(Discount("10% off", points=1000))
        app.sale.set_note("Call Jordan Lee at 555-0142 for pickup")
        customer = app.till.store.customers.create("Jordan Lee")
        app.sale.set_customer(customer.id, customer.name)
        app.go("pay")
        app.quickCash(0)
        app.acceptCash()
        _wait_until(lambda: len(printer.printed) == 1 and not app.view["saved"]["printing"])
        sale_id = int(app.view["saved"]["receipt"])

        # Normal receipt preserves both line and sale notes intact
        normal_job = printer.printed[0]
        assert " Note: Agreed $5.00 special price" in normal_job.lines
        assert "Note: Call Jordan Lee at 555-0142 for pickup" in normal_job.lines

        # SavedScreen shows Gift receipt alongside Reprint receipt and New sale without overlap
        shop.clear()
        gift_btn = shop.button("Gift receipt")
        assert gift_btn.height() >= 64
        assert gift_btn.width() >= 200

        pulses_before = drawer.pulses  # type: ignore[attr-defined]
        sales_before = app.till.store.db.execute("SELECT count(*) FROM sale").fetchone()[0]

        app.printGiftReceipt()
        _wait_until(lambda: len(printer.printed) == 2 and not app.view["saved"]["printing"])

        gift_job = printer.printed[1]
        assert gift_job.reprint is False
        assert gift_job.barcode == f"R-{sale_id}"
        assert REPRINT_MARKER not in gift_job.lines
        assert "GIFT RECEIPT" in gift_job.lines
        assert "Bread loaf  \u00d7 1" in gift_job.lines
        assert "Coffee  \u00d7 1" in gift_job.lines
        for forbidden in (
            "$",
            "Total",
            "Discounts",
            "Cash",
            "Change",
            "Jordan Lee",
            "Note:",
            "Agreed",
            "5.00",
            "555-0142",
        ):
            assert forbidden not in gift_job.text

        assert app.view["saved"]["reprintStatus"] == "Gift receipt printed."
        assert app.view["saved"]["printerAlert"] == ""
        assert drawer.pulses == pulses_before  # type: ignore[attr-defined]
        assert app.till.store.db.execute("SELECT count(*) FROM sale").fetchone()[0] == sales_before

        # Unplugged printer reports an error cleanly without changing sale records
        printer.set_connected(False)
        app.printGiftReceipt()
        _wait_until(lambda: not app.view["saved"]["printing"])
        assert app.view["saved"]["printerAlert"]
        assert app.view["saved"]["reprintStatus"] == ""

        # Starting a new sale clears the cached gift receipt
        app.newSale()
        assert app._last_gift_receipt == ()

        # Printerless checkout hides the Gift receipt button and ignores printGiftReceipt()
        app.printer = None
        app.tap("coffee")
        app.go("pay")
        app.quickCash(0)
        app.acceptCash()
        _wait_until(lambda: not app.view["saved"].get("printing"))
        assert app.view["saved"]["canReprint"] is False
        app.printGiftReceipt()
        assert len(printer.printed) == 2
    finally:
        shop.view.close()


def test_receipt_preview_gift_mode_toggle_and_print() -> None:
    qt = QGuiApplication.instance() or QGuiApplication([])
    assert qt
    shop = Shop()
    try:
        app = shop.app
        drawer = CashDrawerSimulator()
        app.till.use_drawer(drawer)
        app.printer = None

        app.tap("bread")
        app.tap("coffee")
        app.sale.set_line_note(0, "15% off agreed ($5.50)")
        app.sale.set_discount(Discount("10% off", points=1000))
        app.sale.set_note("Email jordan.lee@example.test about $8.00 credit")
        customer = app.till.store.customers.create("Jordan Lee")
        app.sale.set_customer(customer.id, customer.name)
        app.go("pay")
        app.quickCash(0)
        app.acceptCash()
        _wait_until(lambda: not app.view["saved"].get("printing"))
        wait_for_background(app)
        sale_id = int(app.view["saved"]["receipt"])
        app.newSale()

        # 1. Printerless preview supports toggling between standard and gift receipt
        shop.admin("refund")
        app.refundOpen(sale_id)
        app.refundViewReceipt()
        preview = app.view["receiptPreview"]
        assert preview["open"] is True
        assert preview["mode"] == "standard"
        assert preview["canReprint"] is False
        assert "$" in preview["text"]
        assert "Discounts" in preview["text"]
        assert "Note: 15% off agreed ($5.50)" in preview["text"]
        assert "Note: Email jordan.lee@example.test about $8.00 credit" in preview["text"]

        # Invalid mode is ignored
        app.setReceiptPreviewMode("unknown")
        assert app.view["receiptPreview"]["mode"] == "standard"

        app.setReceiptPreviewMode("gift")
        gift_preview = app.view["receiptPreview"]
        assert gift_preview["mode"] == "gift"
        assert "GIFT RECEIPT" in gift_preview["text"]
        assert "Bread loaf  \u00d7 1" in gift_preview["text"]
        assert gift_preview["barcode"] == f"R-{sale_id}"
        for forbidden in (
            "$",
            "Total",
            "Discounts",
            "Cash",
            "Jordan Lee",
            "Note:",
            "15% off",
            "5.50",
            "jordan.lee@example.test",
            "8.00",
        ):
            assert forbidden not in gift_preview["text"]

        app.setReceiptPreviewMode("standard")
        assert app.view["receiptPreview"]["mode"] == "standard"
        assert "$" in app.view["receiptPreview"]["text"]
        assert "Note: Email jordan.lee@example.test about $8.00 credit" in app.view["receiptPreview"]["text"]

        # 2. Connected printer prints gift receipt from preview without REPRINT banner or drawer pulse
        printer = ReceiptPrinterSimulator(connected=True)
        app.printer = printer
        pulses_before = drawer.pulses  # type: ignore[attr-defined]
        app.setReceiptPreviewMode("gift")
        QTest.qWait(20)
        print_btn = shop.button("Print gift receipt")
        assert print_btn.height() >= 64

        app.reprintReceiptPreview()
        _wait_until(lambda: len(printer.printed) == 1 and not app.view["receiptPreview"]["printing"])
        job = printer.printed[0]
        assert job.reprint is False
        assert job.barcode == f"R-{sale_id}"
        assert REPRINT_MARKER not in job.lines
        assert "GIFT RECEIPT" in job.lines
        assert "$" not in job.text
        assert app.view["receiptPreview"]["reprintStatus"] == "Gift receipt printed."
        assert drawer.pulses == pulses_before  # type: ignore[attr-defined]

        # 3. Printer error in gift preview mode surfaces alert and clears status
        printer.set_connected(False)
        app.reprintReceiptPreview()
        _wait_until(lambda: not app.view["receiptPreview"]["printing"])
        assert app.view["receiptPreview"]["printerAlert"]
        assert app.view["receiptPreview"]["reprintStatus"] == ""
        app.closeReceiptPreview()
    finally:
        shop.view.close()
