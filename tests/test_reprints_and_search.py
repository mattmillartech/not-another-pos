"""Tests for persisted receipt reprints, in-place ledger search, and inline payout CSV export."""

from __future__ import annotations

import csv
import io
import logging
import threading
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest
from trial import wait_for_passcode
from ui_helpers import ScreenHarness

from napos.data.invoices import InvoiceStore
from napos.devices import CashDrawerSimulator, DeviceError, ReceiptPrinterSimulator
from napos.devices.printer import REPRINT_MARKER
from napos.domain.methods import OtherMethod
from napos.domain.payouts import CASH, OTHER, Order
from napos.services.invoices import InvoiceService
from napos.services.payouts import PayoutService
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


def _type_name(app: Controller, text: str) -> None:
    for ch in text:
        app.nameKey(ch.lower())
    app.nameOk()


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


def test_persisted_receipt_reprint_from_past_sale_and_invoice_after_new_sale(qt_app: QGuiApplication) -> None:
    assert qt_app
    printer = ReceiptPrinterSimulator()
    drawer = CashDrawerSimulator()
    app = Controller(printer=printer)
    app.till.use_drawer(drawer)
    app.start("Alex")

    # Create a custom payment method, make a sale with it, then rename the method.
    app.till.put_method(OtherMethod("local", "Market Bucks"))
    app.sale.methods = app.till.methods
    app.tap("pie")
    app.go("pay")
    app.payMode("others")
    app.paying.payOther("local")
    app.paying.acceptOther()
    _wait_until(lambda: not app.view["saved"].get("printing"))
    first_sale = int(app.view["saved"]["receipt"])
    app.newSale()

    # Start and complete a second sale (an invoice) so _last_receipt is cleared / overwritten.
    invoice_sale = _make_invoice_sale(app, "coffee", "Sample Customer", "PO-42")
    assert app._last_receipt == ()

    # Rename the custom payment method; historical reprints must show current display name.
    app.till.put_method(OtherMethod("local", "Valley Bucks"))

    # Snapshot DB counts and drawer pulses before reprinting.
    sales_before = app.till.store.db.execute("SELECT count(*) FROM sale").fetchone()[0]
    payments_before = app.till.store.db.execute("SELECT count(*) FROM payment").fetchone()[0]
    pulses_before = drawer.pulses  # type: ignore[attr-defined]
    printed_before = len(printer.printed)

    # 1. Reprint from opened past sale on RefundScreen.
    _unlock(app, "refund")
    app.refundOpen(first_sale)
    assert app.view["refund"]["canReprint"] is True
    app.refundViewReceipt()
    app.reprintReceiptPreview()
    _wait_until(lambda: len(printer.printed) == printed_before + 1 and not app.view["refund"]["printing"])
    reprint = printer.printed[-1]
    assert reprint.reprint is True
    assert reprint.lines[0] == REPRINT_MARKER
    assert f"Receipt #{first_sale}" in reprint.text
    assert "Valley Bucks" in reprint.text
    assert app.view["refund"]["reprintStatus"] == "Receipt reprinted."
    assert app.view["refund"]["printerAlert"] == ""

    # 2. Reprint from opened invoice on InvoiceScreen.
    _unlock(app, "invoices")
    app.invoiceLook(invoice_sale)
    assert app.view["invoices"]["canReprint"] is True
    app.invoiceReprint()
    _wait_until(lambda: len(printer.printed) == printed_before + 2 and not app.view["invoices"]["printing"])
    inv_reprint = printer.printed[-1]
    assert inv_reprint.reprint is True
    assert inv_reprint.lines[0] == REPRINT_MARKER
    assert f"Receipt #{invoice_sale}" in inv_reprint.text
    assert "Invoice to Sample Customer, not paid yet" in inv_reprint.text
    assert "PO-42" in inv_reprint.text
    assert app.view["invoices"]["reprintStatus"] == "Receipt reprinted."

    # Cash drawer never opened and no sale/payment rows were added.
    assert drawer.pulses == pulses_before  # type: ignore[attr-defined]
    assert app.till.store.db.execute("SELECT count(*) FROM sale").fetchone()[0] == sales_before
    assert app.till.store.db.execute("SELECT count(*) FROM payment").fetchone()[0] == payments_before


def test_past_reprint_handles_printer_error_busy_and_missing_printer(qt_app: QGuiApplication) -> None:
    assert qt_app
    printer = ReceiptPrinterSimulator()
    app = Controller(printer=printer)
    app.start("Alex")
    sale_id = _make_cash_sale(app, "bread")

    # Printer disconnected -> inline alert, screen and sale stay intact.
    printer.set_connected(False)
    _unlock(app, "refund")
    app.refundOpen(sale_id)
    app.refundViewReceipt()
    app.reprintReceiptPreview()
    _wait_until(lambda: not app.view["refund"]["printing"] and bool(app.view["refund"]["printerAlert"]))
    assert "unplugged" in app.view["refund"]["printerAlert"].lower()
    assert app.view["screen"] == "refund"
    assert app.view["refund"]["mode"] == "sale"

    # Printer busy -> printing is True and repeat taps are ignored.
    started = threading.Event()
    release = threading.Event()
    calls = 0

    class BlockingPrinter(ReceiptPrinterSimulator):
        def print_receipt(self, lines, *, reprint: bool = False) -> None:  # type: ignore[override]
            nonlocal calls
            calls += 1
            started.set()
            release.wait(2.0)
            super().print_receipt(lines, reprint=reprint)

    app.printer = BlockingPrinter()
    app.refundViewReceipt()
    app.reprintReceiptPreview()
    assert started.wait(1.0)
    assert app.view["refund"]["printing"] is True
    app.refundViewReceipt()
    app.reprintReceiptPreview()  # ignored while printing
    release.set()
    _wait_until(lambda: not app.view["refund"]["printing"])
    assert calls == 1
    assert app.view["refund"]["reprintStatus"] == "Receipt reprinted."

    # No printer configured -> canReprint is False on both Refund and Invoices screens.
    app.printer = None
    assert app.view["refund"]["canReprint"] is False
    app.refundViewReceipt()
    app.reprintReceiptPreview()  # no-op


def test_sales_list_filters_by_date_preset_and_search_text_and_resets(qt_app: QGuiApplication) -> None:
    assert qt_app
    base = datetime(2026, 6, 15, 12, 0).astimezone()
    clock = [base]
    app = Controller()
    app.now = lambda: clock[0].timestamp()
    app.till.store.clock = lambda: clock[0].isoformat(timespec="seconds")
    app.start("Alex")

    # Sale 1: 10 days ago, Alex, bread ($6.50), Cash
    clock[0] = base - timedelta(days=10)
    s_old = _make_cash_sale(app, "bread", clerk="Alex")

    # Sale 2: yesterday, Sam, coffee ($2.75), Cash
    clock[0] = base - timedelta(days=1)
    s_yest = _make_cash_sale(app, "coffee", clerk="Sam")

    # Sale 3: today, Alex, pie ($22.99), renamed custom method
    clock[0] = base
    app.till.put_method(OtherMethod("cardx", "Farm Pass"))
    app.sale.methods = app.till.methods
    app.go("start")
    app.start("Alex")
    app.tap("pie")
    app.go("pay")
    app.payMode("others")
    app.paying.payOther("cardx")
    app.paying.acceptOther()
    _wait_until(lambda: not app.view["saved"].get("printing"))
    s_today = int(app.view["saved"]["receipt"])
    app.newSale()
    app.till.put_method(OtherMethod("cardx", "Harvest Pass"))

    _unlock(app, "refund")
    assert [s["number"] for s in app.view["refund"]["sales"]] == [s_today, s_yest, s_old]

    # Date presets
    app.refundDatePreset("today")
    assert [s["number"] for s in app.view["refund"]["sales"]] == [s_today]
    app.refundDatePreset("yesterday")
    assert [s["number"] for s in app.view["refund"]["sales"]] == [s_yest]
    app.refundDatePreset("week")
    assert [s["number"] for s in app.view["refund"]["sales"]] == [s_today, s_yest]
    app.refundResetFilters()
    assert [s["number"] for s in app.view["refund"]["sales"]] == [s_today, s_yest, s_old]

    # Search by clerk
    app.refundSearch()
    _type_name(app, "Sam")
    assert [s["number"] for s in app.view["refund"]["sales"]] == [s_yest]

    # Search by product name
    app.refundResetFilters()
    app.refundSearch()
    _type_name(app, "Bread")
    assert [s["number"] for s in app.view["refund"]["sales"]] == [s_old]

    # Search by renamed payment method display name
    app.refundResetFilters()
    app.refundSearch()
    _type_name(app, "Harvest")
    assert [s["number"] for s in app.view["refund"]["sales"]] == [s_today]

    # Search by amount
    app.refundResetFilters()
    app.refundSearch()
    _type_name(app, "$2.75")
    assert [s["number"] for s in app.view["refund"]["sales"]] == [s_yest]

    # Reset restores all
    app.refundResetFilters()
    assert app.view["refund"]["filtered"] is False
    assert [s["number"] for s in app.view["refund"]["sales"]] == [s_today, s_yest, s_old]


def test_checkout_invoice_customer_picker_filters_and_resets(
    qt_app: QGuiApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert qt_app
    app = Controller()
    app.start("Alex")
    for name in ("Maple Hall", "Oak Bakery", "Harbour Cafe", "Cedar Farm"):
        _make_invoice_sale(app, "tea", name)

    app.tap("coffee")
    app.go("pay")
    app.payMode("others")
    app.paying.payInvoice()
    assert len(app.view["pay"]["invoice"]["saved"]) == 4

    app.paying.invoiceFilterCustomers()
    _type_name(app, "bak")

    customer_queries: list[tuple[str, int, int]] = []
    original_customer_page = InvoiceStore.customer_page

    def tracked_customer_page(
        store: InvoiceStore, query: str = "", limit: int = 4, offset: int = 0
    ) -> tuple[list[str], int]:
        customer_queries.append((query, limit, offset))
        return original_customer_page(store, query, limit, offset)

    monkeypatch.setattr(InvoiceStore, "customer_page", tracked_customer_page)
    inv = app.view["pay"]["invoice"]
    assert len(customer_queries) == 1
    assert customer_queries[0][0].casefold() == "bak"
    assert customer_queries[0][1:] == (4, 0)
    assert "hasSaved" not in inv
    assert inv["filter"].casefold() == "bak"
    assert [c["name"] for c in inv["saved"]] == ["Oak Bakery"]

    app.paying.invoiceCustomer("Oak Bakery")
    assert app.view["pay"]["invoice"]["customer"] == "Oak Bakery"
    assert len(customer_queries) == 1

    app.paying.invoiceClearFilter()
    assert app.view["pay"]["invoice"]["filter"] == ""
    assert len(app.view["pay"]["invoice"]["saved"]) == 4
    assert len(customer_queries) == 2


def test_checkout_invoice_customer_picker_caches_page_and_avoids_duplicate_queries(qt_app: QGuiApplication) -> None:
    assert qt_app
    app = Controller()
    app.start("Alex")
    for idx in range(1, 7):
        _make_invoice_sale(app, "tea", f"Customer {idx}")

    app.tap("coffee")
    app.go("pay")
    app.payMode("others")
    app.paying.payInvoice()
    first_view = app.view["pay"]["invoice"]
    assert [c["name"] for c in first_view["saved"]] == ["Customer 6", "Customer 5", "Customer 4", "Customer 3"]
    assert first_view["pages"] == 2

    db = app.till.store.db

    def trace(action: object) -> list[str]:
        seen: list[str] = []
        db.set_trace_callback(seen.append)
        try:
            assert callable(action)
            action()
            _ = app.view["pay"]["invoice"]
        finally:
            db.set_trace_callback(None)
        return [q for q in seen if any(t in q for t in ("FROM customer", "FROM invoice", "FROM sale"))]

    # Repeated view reads, term changes, and on-screen keyboard keystrokes run zero SQL queries.
    assert trace(lambda: None) == []
    assert trace(lambda: app.paying.invoiceTerm("net30")) == []
    assert trace(app.paying.invoiceFilterCustomers) == []
    for key in ("c", "u"):
        assert trace(lambda key=key: app.nameKey(key)) == []
    assert trace(app.nameShift) == []
    assert trace(app.nameBack) == []
    assert trace(app.nameClear) == []
    assert trace(app.nameCancel) == []

    # Turning a page runs at most 1 SQL query; clamping at the end runs 0.
    turn_queries = trace(lambda: app.paying.invoiceCustomersTurn(1))
    assert len(turn_queries) == 1
    assert [c["name"] for c in app.view["pay"]["invoice"]["saved"]] == ["Customer 2", "Customer 1"]
    assert trace(lambda: app.paying.invoiceCustomersTurn(1)) == []

    # Picking a saved customer runs at most 1 indexed lookup (0 picker scans).
    pick_queries = trace(lambda: app.paying.invoiceCustomer("Customer 2"))
    assert len(pick_queries) == 1
    assert app.view["pay"]["invoice"]["customer"] == "Customer 2"

    # Typing a new customer name runs 1 lookup on confirm, and completing resets the cache for the next checkout.
    assert trace(app.paying.invoiceTypeCustomer) == []
    for ch in "NewCo":
        assert trace(lambda ch=ch: app.nameKey(ch)) == []
    confirm_queries = trace(app.nameOk)
    assert len(confirm_queries) == 1
    assert app.view["pay"]["invoice"]["customer"] == "NewCo"

    app.paying.acceptInvoice()
    assert app.view["screen"] == "saved"
    app.newSale()
    app.tap("coffee")
    app.go("pay")
    app.payMode("others")
    app.paying.payInvoice()
    assert app.view["pay"]["invoice"]["saved"][0]["name"] == "NewCo"


def test_invoice_ledger_filters_unpaid_and_paid_and_keeps_total_owed_accurate(qt_app: QGuiApplication) -> None:
    assert qt_app
    base = datetime(2026, 6, 15, 12, 0).astimezone()
    clock = [base]
    app = Controller()
    app.now = lambda: clock[0].timestamp()
    app.till.store.clock = lambda: clock[0].isoformat(timespec="seconds")
    app.start("Alex")

    # Yesterday unpaid invoice: Ada, coffee ($2.75), note "Morning"
    clock[0] = base - timedelta(days=1)
    n1 = _make_invoice_sale(app, "coffee", "Ada", "Morning")
    # Today unpaid invoice: Ben, bread ($6.50), note "Deliver"
    clock[0] = base
    n2 = _make_invoice_sale(app, "bread", "Ben", "Deliver")
    # Today paid invoice: Ada, tea ($3.50), note "Paid note"
    n3 = _make_invoice_sale(app, "tea", "Ada", "Paid note")
    service = InvoiceService(app.till, app.sale.cash_step)
    assert service.mark_paid("p1", service.book.invoice(n3), "Cash", "", "Alex", "1234", clock[0].timestamp())[0]

    _unlock(app, "invoices")
    assert app.view["invoices"]["totalOwed"] == "$9.25"
    assert app.view["invoices"]["tabs"] == ["Unpaid (2)", "Overdue (0)", "Paid (1)"]

    # Filter by customer "Ada" -> Unpaid (1) $2.75, Paid (1)
    app.invoicesSearch()
    _type_name(app, "Ada")
    assert app.view["invoices"]["tabs"] == ["Unpaid (1)", "Overdue (0)", "Paid (1)"]
    assert app.view["invoices"]["totalOwed"] == "$9.25"  # "in all", whatever is filtered
    assert [r["id"] for r in app.view["invoices"]["rows"]] == [n1]

    # Switch to Paid tab while filtered
    app.invoicesTab("paid")
    assert [r["id"] for r in app.view["invoices"]["rows"]] == [n3]

    # Filter by note "Deliver" on Unpaid
    app.invoicesTab("unpaid")
    app.invoicesResetFilters()
    app.invoicesSearch()
    _type_name(app, "Deliver")
    assert [r["id"] for r in app.view["invoices"]["rows"]] == [n2]
    assert app.view["invoices"]["totalOwed"] == "$9.25"  # "in all", whatever is filtered

    # Filter by date preset "today"
    app.invoicesResetFilters()
    app.invoicesDatePreset("today")
    assert app.view["invoices"]["tabs"] == ["Unpaid (1)", "Overdue (0)", "Paid (1)"]
    assert app.view["invoices"]["totalOwed"] == "$9.25"  # "in all", whatever is filtered

    # Filter by receipt number
    app.invoicesResetFilters()
    app.invoicesSearch()
    _type_name(app, str(n1))
    assert [r["id"] for r in app.view["invoices"]["rows"]] == [n1]

    # Reset restores full totals
    app.invoicesResetFilters()
    assert app.view["invoices"]["totalOwed"] == "$9.25"
    assert app.view["invoices"]["tabs"] == ["Unpaid (2)", "Overdue (0)", "Paid (1)"]


def test_payout_history_filters_totals_and_inline_csv_export(qt_app: QGuiApplication, tmp_path: Path) -> None:
    assert qt_app
    app = Controller()
    app.start("Alex")
    service = PayoutService(app.till, app.sale.cash_step)
    kinds_by_name = {k.name: k.id for k in service.kinds.values()}
    kit = next(p for p in service.payees.values() if p.kind_id == kinds_by_name["Pickers"])
    supplier = next(p for p in service.payees.values() if p.kind_id == kinds_by_name["Inventory"])

    # Record 3 payouts: picker cash $40, picker other $25, supplier cash $100
    assert service.pay("r1", Order(kit.id, 4000, CASH, "AM"), "Alex", "1234", 0.0)[0]
    assert service.pay("r2", Order(kit.id, 2500, OTHER, "PM"), "Alex", "1234", 0.0)[0]
    assert service.pay("r3", Order(supplier.id, 10000, CASH, "Flour"), "Alex", "1234", 0.0)[0]

    _unlock(app, "payouts")
    app.payoutTab("history")
    p = app.view["payouts"]
    assert len(p["rows"]) == 3
    assert (p["all"]["cash"], p["all"]["other"], p["all"]["paid"]) == ("$140.00", "$25.00", "$165.00")

    # Filter by source -> Cash drawer
    app.payoutFilterSource()
    p = app.view["payouts"]
    assert p["sourceFilter"] == CASH
    assert len(p["rows"]) == 2
    assert (p["all"]["cash"], p["all"]["other"], p["all"]["paid"]) == ("$140.00", "$0.00", "$140.00")

    # Also filter by payee -> kit.name
    app.payoutFilterPayee()
    _type_name(app, kit.name)
    p = app.view["payouts"]
    assert len(p["rows"]) == 1
    assert [(t["payee"], t["cash"], t["other"]) for t in p["totals"]] == [(kit.name, "$40.00", "$0.00")]
    assert p["all"]["paid"] == "$40.00"

    # Inline CSV export through FolderPicker
    app.payoutExport()
    assert app.view["payouts"]["mode"] == "export"
    app.payoutBrowse(str(tmp_path))
    app.payoutSaveHere()
    _wait_until(lambda: app.view["payouts"]["mode"] == "history")
    assert "Saved " in app.view["message"]
    assert app.view["payouts"]["filtered"] is True  # filters preserved after export

    exported = list(tmp_path.glob("payouts-*.csv"))
    assert len(exported) == 1
    rows = list(csv.reader(io.StringIO(exported[0].read_text(encoding="utf-8-sig"))))
    # Header + 1 filtered payout row + Total row + blank + metadata
    assert rows[0][0] == "Payee"
    assert rows[1][0] == kit.name
    assert rows[1][3] == "40.00"
    assert rows[2][0] == "Total"
    assert rows[2][3] == "40.00"
    assert any(len(r) >= 2 and r[0] == "Payee filter" and r[1].casefold() == kit.name.casefold() for r in rows)
    assert any(r == ["Source filter", "Cash drawer"] for r in rows)

    # Filter by kind & reset
    app.payoutResetFilters()
    assert app.view["payouts"]["filtered"] is False
    assert len(app.view["payouts"]["rows"]) == 3
    # Cycle kind until we hit Inventory
    for _ in range(5):
        app.payoutFilterKind()
        if app.view["payouts"]["kindFilter"] == "Inventory":
            break
    assert app.view["payouts"]["kindFilter"] == "Inventory"
    assert len(app.view["payouts"]["rows"]) == 1
    assert app.view["payouts"]["all"]["paid"] == "$100.00"


def test_updated_screens_fit_1024x768_without_overlap(qt_app: QGuiApplication) -> None:
    assert qt_app
    shop = ScreenHarness(start_clerk="Alex")
    try:
        app = shop.app
        app.printer = ReceiptPrinterSimulator()
        n1 = _make_cash_sale(app, "bread", "coffee")
        n2 = _make_invoice_sale(app, "pie", "Maple Hall", "PO 9")

        # 1. RefundScreen list + opened sale with Reprint receipt
        shop.admin("refund")
        shop.clear()
        app.refundOpen(n1)
        shop.clear()
        shop.tap("Receipt")
        shop.read("Reprint receipt")
        app.closeReceiptPreview()

        # 2. PayMethods invoice customer picker with filter
        app.go("sell")
        app.tap("tea")
        app.go("pay")
        app.payMode("others")
        app.paying.payInvoice()
        shop.clear()
        app.paying.invoiceFilterCustomers()
        shop.write("Map")
        shop.clear()
        app.payMode("cash")
        app.go("sell")
        app.clear()

        # 3. InvoiceScreen list + opened invoice with Reprint receipt
        shop.admin("invoices")
        shop.clear()
        app.invoiceLook(n2)
        shop.clear()
        shop.read("Reprint receipt")

        # 4. PayoutHistory with filters & Export CSV + FolderPicker
        shop.admin("payouts")
        app.payoutTab("history")
        shop.clear()
        shop.read("Export CSV")
        app.payoutExport()
        shop.clear()
        app.payoutCancelExport()

        # 5. AdminScreen Export CSV + FolderPicker
        app.go("admin")
        shop.clear()
        app.exportCatalog()
        shop.clear()
        shop.read("Save here")
        app.adminExportCancel()
    finally:
        shop.view.close()


def test_payout_screen_renders_busy_overlay_during_export(qt_app: QGuiApplication, monkeypatch, tmp_path: Path) -> None:
    from napos.ui import paying_out

    assert qt_app
    started = threading.Event()
    release = threading.Event()
    original_write = paying_out.write_report_file

    def slow_write(folder: Path, name: str, text: str) -> Path:
        started.set()
        release.wait(timeout=5)
        return original_write(folder, name, text)

    monkeypatch.setattr(paying_out, "write_report_file", slow_write)

    shop = ScreenHarness(start_clerk="Alex")
    try:
        app = shop.app
        app.set_import_folder(tmp_path)
        shop.admin("payouts")
        app.payoutTab("history")
        app.payoutExport()
        app.payoutBrowse(str(tmp_path))
        app.payoutSaveHere()

        assert started.wait(timeout=2)
        QTest.qWait(30)

        p = app.view["payouts"]
        assert p["mode"] == "export"
        assert p["files"]["busy"] is True
        assert p["files"]["busyText"] == "Saving the payouts..."
        shop.read("Saving the payouts...")

        # Navigation and cancel are blocked while export is running
        app.go("admin")
        app.payoutCancelExport()
        assert app.view["screen"] == "payouts"
        assert app.view["payouts"]["mode"] == "export"

        release.set()
        _wait_until(lambda: app.view["payouts"]["mode"] == "history")
        assert "Saved " in app.view["message"]
    finally:
        release.set()
        shop.view.close()


def test_payout_save_here_emits_busy_before_csv_and_avoids_main_db_on_worker(
    qt_app: QGuiApplication, monkeypatch, tmp_path: Path
) -> None:
    from napos.__main__ import till_for
    from napos.services import payouts as payouts_svc
    from napos.services.till import Till
    from napos.ui.paying_out import demo_payees

    assert qt_app
    till_dir = tmp_path / "till"
    export_dir = tmp_path / "exports"
    export_dir.mkdir()
    now = datetime(2026, 12, 27, 11, 30)
    till = till_for(["--trial", str(till_dir)])
    assert isinstance(till, Till)
    assert till.backups is not None
    till.store.clock = lambda: now.astimezone().isoformat()
    demo_payees(till)
    app = Controller(till)
    app.now = lambda: now.timestamp()
    csv_started = threading.Event()
    csv_release = threading.Event()
    try:
        app.setupToggleConfirm()
        for _ in range(2):
            for digit in "1234":
                app.setupKey(digit)
            app.setupOk()
            wait_for_passcode(app)
        app.start("Alex")

        service = app._payout_service
        payee = next(iter(service.payees.values()))
        assert service.pay("off-1", Order(payee.id, 4500, CASH, "AM"), "Alex", "1234", 0.0)[0]
        assert service.pay("off-2", Order(payee.id, 2000, OTHER, "PM"), "Alex", "1234", 0.0)[0]

        _unlock(app, "payouts")
        app.payoutTab("history")
        expected_name, expected_csv = app._payouts.export_history_csv(now)

        app.payoutExport()
        app.payoutBrowse(str(export_dir))

        main_thread = threading.get_ident()
        busy_emitted_before_csv: list[bool] = []
        csv_threads: list[int] = []
        original_export_csv = payouts_svc.export_csv

        def on_changed() -> None:
            if not csv_started.is_set():
                files = app.view["payouts"].get("files") or {}
                if files.get("busy") is True:
                    busy_emitted_before_csv.append(True)

        app.changed.connect(on_changed)

        def slow_export_csv(table, about) -> str:
            csv_threads.append(threading.get_ident())
            csv_started.set()
            csv_release.wait(timeout=5)
            return original_export_csv(table, about)

        def forbid_main_db(*args, **kwargs):
            raise AssertionError("worker must not touch till.store.db on file-backed till")

        monkeypatch.setattr(payouts_svc, "export_csv", slow_export_csv)
        monkeypatch.setattr(app._payouts.service.book, "all_between", forbid_main_db)

        app.payoutSaveHere()
        assert csv_started.wait(timeout=3)
        assert busy_emitted_before_csv == [True]
        assert csv_threads == [csv_threads[0]]
        assert csv_threads[0] != main_thread
        assert app.view["payouts"]["files"]["busy"] is True

        csv_release.set()
        _wait_until(lambda: app.view["payouts"]["mode"] == "history")
        exported = export_dir / expected_name
        assert exported.exists()
        assert exported.read_bytes() == expected_csv.encode("utf-8-sig")
    finally:
        csv_release.set()
        app.close()
        till.close()


def test_payout_save_here_demo_in_memory_and_error_handling(
    qt_app: QGuiApplication, monkeypatch, tmp_path: Path
) -> None:
    from napos.services import payouts as payouts_svc

    assert qt_app
    now = datetime(2026, 12, 27, 12, 0)
    app = Controller()
    app.now = lambda: now.timestamp()
    try:
        assert app.till.backups is None
        app.start("Alex")
        _unlock(app, "payouts")
        app.payoutTab("history")
        expected_name, expected_csv = app._payouts.export_history_csv(now)

        main_thread = threading.get_ident()
        csv_threads: list[int] = []
        original_export_csv = payouts_svc.export_csv

        def track_export_csv(table, about) -> str:
            csv_threads.append(threading.get_ident())
            return original_export_csv(table, about)

        monkeypatch.setattr(payouts_svc, "export_csv", track_export_csv)

        app.payoutExport()
        app.payoutBrowse(str(tmp_path))
        app.payoutSaveHere()
        _wait_until(lambda: app.view["payouts"]["mode"] == "history")

        assert len(csv_threads) == 1
        assert csv_threads[0] != main_thread
        exported = tmp_path / expected_name
        assert exported.read_bytes() == expected_csv.encode("utf-8-sig")

        # Off-thread error clears busy, displays error, and keeps picker open
        def fail_export_csv(table, about) -> str:
            raise RuntimeError("boom during payout csv")

        monkeypatch.setattr(payouts_svc, "export_csv", fail_export_csv)
        app.payoutExport()
        app.payoutBrowse(str(tmp_path))
        app.payoutSaveHere()
        _wait_until(lambda: not app._payout_busy and bool(app.view["payouts"]["files"]["error"]))
        assert app.view["payouts"]["mode"] == "export"
        assert app.view["payouts"]["files"]["busy"] is False
        assert "boom during payout csv" in app.view["payouts"]["files"]["error"]
    finally:
        app.close()


def test_payout_history_export_and_prepare_parity_with_filters() -> None:
    from napos import demo
    from napos.services.access import hash_passcode
    from napos.services.payouts import SOURCE_NAMES, PayoutDesk
    from napos.services.till import open_demo
    from napos.ui.paying_out import demo_payees

    now = datetime(2026, 12, 27, 15, 30)
    people = demo.people()
    people[-1].passcode = hash_passcode("1234")
    till = open_demo(demo.PRODUCTS, demo.TAX, demo.METHODS, people)
    try:
        till.store.clock = lambda: now.astimezone().isoformat()
        demo_payees(till)
        service = PayoutService(till, 5)
        payees = list(service.payees.values())
        payee_a, payee_b = payees[0], payees[1]
        kind_a_name = service.kinds[payee_a.kind_id].name if payee_a.kind_id else ""
        assert kind_a_name
        assert service.pay("p-1", Order(payee_a.id, 1500, CASH, "Paper"), "Alex", "1234", 0.0)[0]
        assert service.pay("p-2", Order(payee_a.id, 2200, OTHER, "Ink"), "Alex", "1234", 0.0)[0]
        assert service.pay("p-3", Order(payee_b.id, 3000, CASH, "Locks"), "Alex", "1234", 0.0)[0]

        desk = PayoutDesk(service, lambda: now.date())
        desk.choose_tab("history")
        desk.set_payee_filter(payee_a.name)
        while desk.kind_filter != kind_a_name:
            desk.next_kind_filter()
        while desk.source_filter != OTHER:
            desk.next_source_filter()

        sync_name, sync_csv = desk.export_history_csv(now)
        prepared = desk.prepare_history_export(now)

        # Mutating filters after prepare_history_export must not alter the snapshotted export.
        desk.reset_history_filters()
        prep_name, prep_csv = prepared()

        assert sync_name == prep_name == desk.history_export_name()
        assert sync_csv == prep_csv
        rows = list(csv.reader(io.StringIO(sync_csv)))
        assert ["Payee filter", payee_a.name] in rows
        assert ["Kind filter", kind_a_name] in rows
        assert ["Source filter", SOURCE_NAMES[OTHER]] in rows
        assert ["Made", "2026-12-27 15:30"] in rows
        assert any("Ink" in row for row in rows)
        assert not any("Paper" in row for row in rows)
        assert not any("Locks" in row for row in rows)
    finally:
        till.close()


@pytest.mark.parametrize("code", ["printer_status_unknown", "printer_cancel_unconfirmed"])
def test_past_reprint_unconfirmed_code_shows_unconfirmed_banner_off_screen(
    qt_app: QGuiApplication,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    code: str,
) -> None:
    assert qt_app
    printer = ReceiptPrinterSimulator()
    app = Controller(printer=printer)
    started, release = threading.Event(), threading.Event()
    try:
        app.start("Alex")
        sale_id = _make_cash_sale(app, "bread")

        def fail_unconfirmed(lines: tuple[str, ...], *, reprint: bool = False) -> None:
            started.set()
            release.wait(2.0)
            raise DeviceError("Printer state uncertain.", code=code)

        monkeypatch.setattr(printer, "print_receipt", fail_unconfirmed)
        _unlock(app, "refund")
        app.refundOpen(sale_id)
        app.refundViewReceipt()
        with caplog.at_level(logging.WARNING, logger="napos.ui.controller"):
            app.reprintReceiptPreview()
            assert started.wait(1.0)
            app.go("sell")
            release.set()
            _wait_until(lambda: bool(app.view["message"]))

        assert app.view["message"] == f"Receipt {sale_id} unconfirmed. Check the printer and its queue."
        assert any(
            record.name == "napos.ui.controller" and record.getMessage() == f"the past receipt did not print: {code}"
            for record in caplog.records
        )
    finally:
        release.set()
        app.close()
        app.till.close()


def test_reprint_past_keeps_printer_and_gate_paired_on_reentrant_device_change(
    qt_app: QGuiApplication,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert qt_app
    printer_a = ReceiptPrinterSimulator()
    printer_b = ReceiptPrinterSimulator()
    app = Controller(printer=printer_a)
    try:
        app.till.set_devices(replace(app.till.devices, printer="Printer A"))
        app.start("Alex")
        sale_id = _make_cash_sale(app, "bread")

        _unlock(app, "refund")
        app.refundOpen(sale_id)
        app.refundViewReceipt()

        original_gate = app._printer_gate()
        dispatched: list[tuple[object, object]] = []
        original_send = app._send_receipt

        def record_send(printer, gate, lines, *, reprint=False, barcode="", currency=None):
            dispatched.append((printer, gate))
            return original_send(printer, gate, lines, reprint=reprint, barcode=barcode, currency=currency)

        monkeypatch.setattr(app, "_send_receipt", record_send)

        switched = False

        def switch_device_on_emit() -> None:
            nonlocal switched
            if not switched and app._past_reprint.get("printing"):
                switched = True
                app.till.set_devices(replace(app.till.devices, printer="Printer B"))
                app.printer = printer_b

        app.changed.connect(switch_device_on_emit)
        try:
            app.reprintReceiptPreview()
            _wait_until(lambda: not app._past_reprint.get("printing"))
        finally:
            app.changed.disconnect(switch_device_on_emit)

        assert switched is True
        assert app._printer_gate() is not original_gate
        assert dispatched == [(printer_a, original_gate)]
    finally:
        app.close()
        app.till.close()
