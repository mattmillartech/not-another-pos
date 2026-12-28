"""Tests for persisted receipt reprints, in-place ledger search, and inline payout CSV export."""

from __future__ import annotations

import csv
import io
import os
import threading
from datetime import datetime, timedelta
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_BACKEND", "software")

from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest
from test_screen_fit import Shop
from trial import wait_for_passcode

from napos.data import database
from napos.data.database import MIGRATIONS, backup, check_copy, connect
from napos.data.store import Store
from napos.devices import CashDrawerSimulator, ReceiptPrinterSimulator
from napos.devices.printer import REPRINT_MARKER
from napos.domain.methods import OtherMethod
from napos.domain.money import ONE
from napos.domain.payouts import CASH, OTHER, Order
from napos.domain.sale import Product, Sale
from napos.services.invoices import InvoiceService
from napos.services.payouts import PayoutService
from napos.services.refunds import RefundDesk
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


def test_persisted_receipt_reprint_from_past_sale_and_invoice_after_new_sale() -> None:
    qt = QGuiApplication.instance() or QGuiApplication([])
    assert qt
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
    app.payOther("local")
    app.acceptOther()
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
    app.refundReprint()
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


def test_past_reprint_handles_printer_error_busy_and_missing_printer() -> None:
    qt = QGuiApplication.instance() or QGuiApplication([])
    assert qt
    printer = ReceiptPrinterSimulator()
    app = Controller(printer=printer)
    app.start("Alex")
    sale_id = _make_cash_sale(app, "bread")

    # Printer disconnected -> inline alert, screen and sale stay intact.
    printer.set_connected(False)
    _unlock(app, "refund")
    app.refundOpen(sale_id)
    app.refundReprint()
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
    app.refundReprint()
    assert started.wait(1.0)
    assert app.view["refund"]["printing"] is True
    app.refundReprint()  # ignored while printing
    release.set()
    _wait_until(lambda: not app.view["refund"]["printing"])
    assert calls == 1
    assert app.view["refund"]["reprintStatus"] == "Receipt reprinted."

    # No printer configured -> canReprint is False on both Refund and Invoices screens.
    app.printer = None
    assert app.view["refund"]["canReprint"] is False
    app.refundReprint()  # no-op


def test_sales_list_filters_by_date_preset_and_search_text_and_resets() -> None:
    qt = QGuiApplication.instance() or QGuiApplication([])
    assert qt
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
    app.payOther("cardx")
    app.acceptOther()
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


def test_checkout_invoice_customer_picker_filters_and_resets() -> None:
    qt = QGuiApplication.instance() or QGuiApplication([])
    assert qt
    app = Controller()
    app.start("Alex")
    for name in ("Maple Hall", "Oak Bakery", "Harbour Cafe", "Cedar Farm"):
        _make_invoice_sale(app, "tea", name)

    app.tap("coffee")
    app.go("pay")
    app.payMode("others")
    app.payInvoice()
    assert len(app.view["pay"]["invoice"]["saved"]) == 4

    app.invoiceFilterCustomers()
    _type_name(app, "bak")
    inv = app.view["pay"]["invoice"]
    assert inv["filter"].casefold() == "bak"
    assert [c["name"] for c in inv["saved"]] == ["Oak Bakery"]

    app.invoiceCustomer("Oak Bakery")
    assert app.view["pay"]["invoice"]["customer"] == "Oak Bakery"

    app.invoiceClearFilter()
    assert app.view["pay"]["invoice"]["filter"] == ""
    assert len(app.view["pay"]["invoice"]["saved"]) == 4


def test_invoice_ledger_filters_unpaid_and_paid_and_keeps_total_owed_accurate() -> None:
    qt = QGuiApplication.instance() or QGuiApplication([])
    assert qt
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
    assert app.view["invoices"]["tabs"] == ["Unpaid (2)", "Paid (1)"]

    # Filter by customer "Ada" -> Unpaid (1) $2.75, Paid (1)
    app.invoicesSearch()
    _type_name(app, "Ada")
    assert app.view["invoices"]["tabs"] == ["Unpaid (1)", "Paid (1)"]
    assert app.view["invoices"]["totalOwed"] == "$9.25"  # "in all", whatever is filtered
    assert [r["id"] for r in app.view["invoices"]["rows"]] == [n1]

    # Switch to Paid tab while filtered
    app.invoicesShow(False)
    assert [r["id"] for r in app.view["invoices"]["rows"]] == [n3]

    # Filter by note "Deliver" on Unpaid
    app.invoicesShow(True)
    app.invoicesResetFilters()
    app.invoicesSearch()
    _type_name(app, "Deliver")
    assert [r["id"] for r in app.view["invoices"]["rows"]] == [n2]
    assert app.view["invoices"]["totalOwed"] == "$9.25"  # "in all", whatever is filtered

    # Filter by date preset "today"
    app.invoicesResetFilters()
    app.invoicesDatePreset("today")
    assert app.view["invoices"]["tabs"] == ["Unpaid (1)", "Paid (1)"]
    assert app.view["invoices"]["totalOwed"] == "$9.25"  # "in all", whatever is filtered

    # Filter by receipt number
    app.invoicesResetFilters()
    app.invoicesSearch()
    _type_name(app, str(n1))
    assert [r["id"] for r in app.view["invoices"]["rows"]] == [n1]

    # Reset restores full totals
    app.invoicesResetFilters()
    assert app.view["invoices"]["totalOwed"] == "$9.25"
    assert app.view["invoices"]["tabs"] == ["Unpaid (2)", "Paid (1)"]


def test_payout_history_filters_totals_and_inline_csv_export(tmp_path: Path) -> None:
    qt = QGuiApplication.instance() or QGuiApplication([])
    assert qt
    app = Controller()
    app.start("Alex")
    service = PayoutService(app.till, app.sale.cash_step)
    kinds_by_name = {k.name: k.id for k in service.kinds.values()}
    kit = next(p for p in service.payees.values() if p.kind_id == kinds_by_name["Pickers"])
    supplier = next(p for p in service.payees.values() if p.kind_id == kinds_by_name["Suppliers"])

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
    # Cycle kind until we hit Suppliers
    for _ in range(5):
        app.payoutFilterKind()
        if app.view["payouts"]["kindFilter"] == "Suppliers":
            break
    assert app.view["payouts"]["kindFilter"] == "Suppliers"
    assert len(app.view["payouts"]["rows"]) == 1
    assert app.view["payouts"]["all"]["paid"] == "$100.00"


def test_updated_screens_fit_1024x768_without_overlap() -> None:
    qt = QGuiApplication.instance() or QGuiApplication([])
    assert qt
    shop = Shop()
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
        shop.read("Reprint receipt")

        # 2. PayMethods invoice customer picker with filter
        app.go("sell")
        app.tap("tea")
        app.go("pay")
        app.payMode("others")
        app.payInvoice()
        shop.clear()
        app.invoiceFilterCustomers()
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
    finally:
        shop.view.close()


def _save_cash_sale(till: Till, product_key: str, clerk: str = "Alex", checkout: str = "") -> int:
    sale = Sale(methods=till.methods)
    sale.add(till.products[product_key])
    sale.pay_cash(sale.due)
    return till.complete(checkout or f"chk-{till.sale_count() + 1}", clerk, sale)


def test_refund_desk_single_query_render_and_page_turn() -> None:
    store = Store(connect(Path(":memory:"), b"k" * 32))
    till = Till(store)
    till.put_product(Product("bread", "Sourdough Bread", 650, "Bakery"))
    till.put_product(Product("coffee", "Coffee", 275, "Drinks"))
    ids = [_save_cash_sale(till, "bread" if i % 2 == 0 else "coffee", checkout=f"c-{i}") for i in range(10)]
    desk = RefundDesk(till)

    queries: list[str] = []
    store.db.set_trace_callback(lambda sql: None if sql.startswith("-- ") else queries.append(sql))
    try:
        # Initial list render executes 1 query.
        queries.clear()
        v0 = desk.view()
        assert len(queries) == 1
        assert v0["page"] == 0 and v0["pages"] == 2
        assert [s["number"] for s in v0["sales"]] == list(reversed(ids[2:]))

        # Turning to page 1 + view executes 1 query total (0 in turn, 1 in view).
        queries.clear()
        desk.turn(1)
        v1 = desk.view()
        assert len(queries) == 1
        assert v1["page"] == 1 and v1["pages"] == 2
        assert [s["number"] for s in v1["sales"]] == list(reversed(ids[:2]))

        # Turning past the last page still executes 1 query and clamps back to page 1 with its rows.
        queries.clear()
        desk.turn(1)
        v_clamped = desk.view()
        assert len(queries) == 1
        assert v_clamped["page"] == 1 and v_clamped["pages"] == 2
        assert [s["number"] for s in v_clamped["sales"]] == list(reversed(ids[:2]))

        # Searching + view executes 1 query.
        queries.clear()
        desk.set_query("Bread")
        v_search = desk.view()
        assert len(queries) == 1
        assert v_search["page"] == 0 and v_search["pages"] == 1
        assert len(v_search["sales"]) == 5
    finally:
        store.db.set_trace_callback(None)


def test_sales_page_fts5_explain_query_plan() -> None:
    store = Store(connect(Path(":memory:"), b"k" * 32))
    till = Till(store)
    till.put_product(Product("bread", "Sourdough Bread", 650, "Bakery"))
    _save_cash_sale(till, "bread", checkout="c-1")

    for method_keys in ((), ("cardx",)):
        cte, params = store._sales_cte(bounds=None, query="Bread", method_keys=method_keys)
        sql = (
            f"EXPLAIN QUERY PLAN WITH {cte}, stats AS (SELECT count(*) AS total FROM matched) "
            "SELECT m.id, m.at, m.clerk, m.total,"
            " (SELECT count(*) FROM refund r WHERE r.sale_id = m.id), stats.total"
            " FROM matched m, stats ORDER BY m.id DESC LIMIT ? OFFSET ("
            "SELECT CASE WHEN total = 0 THEN 0 WHEN ? > (total - 1) / ? THEN ((total - 1) / ?) * ?"
            " ELSE ? * ? END FROM stats)"
        )
        plan_lines = [row[3] for row in store.db.execute(sql, (*params, 8, 0, 8, 8, 8, 0, 8)).fetchall()]
        plan_text = "\n".join(plan_lines)
        assert "sale_search VIRTUAL TABLE INDEX" in plan_text
        assert all(line != "SCAN s" and not line.startswith("SCAN s ") for line in plan_lines)
        assert "sale_line" not in plan_text
        if not method_keys:
            assert "payment" not in plan_text
        else:
            assert "payment_by_method_sale" in plan_text


def test_sales_search_fts5_parity_edge_cases() -> None:
    store = Store(connect(Path(":memory:"), b"k" * 32))
    till = Till(store)
    till.put_product(Product("spec", 'Tea "Earl" (50% _raw_ \\+*) AND OR NOT: $5-pack', 2500, "Drinks"))
    till.put_product(Product("big", "Catering Box", 145650, "Catering"))
    till.put_product(Product("coffee", "Coffee", 275, "Drinks"))
    till.put_method(OtherMethod("cardx", "Farm Pass"))

    n_spec = _save_cash_sale(till, "spec", clerk="Sam", checkout="c-spec")
    n_big = _save_cash_sale(till, "big", clerk="Alex", checkout="c-big")

    sale_custom = Sale(methods=till.methods)
    sale_custom.add(till.products["coffee"])
    sale_custom.pay_other("cardx", sale_custom.due)
    n_custom = till.complete("c-custom", "Zoe", sale_custom)
    till.put_method(OtherMethod("cardx", "Harvest Pass"))

    desk = RefundDesk(till)

    def search_ids(query: str) -> list[int]:
        desk.set_query(query)
        method_keys = desk._matched_methods()
        rows, count = store.sales_page(20, 0, query=query, method_keys=method_keys)
        assert count == store.sale_count(query=query, method_keys=method_keys)
        assert rows == store.recent_sales(20, 0, query=query, method_keys=method_keys)
        return [row[0] for row in rows]

    # 1-2 character queries
    assert search_ids("Sa") == [n_spec]
    assert search_ids("Zo") == [n_custom]
    assert search_ids("Ha") == [n_custom]  # renamed method via method_keys
    assert search_ids("$2") == [n_custom, n_spec]  # 2.75 and 25.00
    assert search_ids(str(n_custom)) == [n_custom]  # receipt ID 3

    # 3+ character queries including amounts and renamed methods
    assert search_ids("Harvest") == [n_custom]
    assert search_ids("$2.75") == [n_custom]
    assert search_ids("$25") == [n_spec]  # 3-char query with 2-char numeric amount_text
    assert search_ids("1,456.50") == [n_big]
    assert search_ids("Catering") == [n_big]

    # Special characters & FTS5 operator words must not error and must match literally
    for term in ('"Earl"', "50%", "_raw_", "\\+*", "AND OR", "NOT:", "$5-pack", "(50%"):
        assert search_ids(term) == [n_spec], f"Failed literal search for {term!r}"


def test_migration_32_backfills_sale_search_and_backup_passes(tmp_path: Path, monkeypatch) -> None:
    db_path = tmp_path / "till.db"
    key = b"k" * 32
    with monkeypatch.context() as old:
        old.setattr(database, "MIGRATIONS", MIGRATIONS[:31])
        conn = connect(db_path, key)
        conn.execute(
            "INSERT INTO sale (id, checkout, at, clerk, total, rounding, discount, discount_label, cash_step)"
            " VALUES (1, 'c1', '2026-06-15T12:00:00+00:00', 'Sam', 650, 0, 0, '', 1)"
        )
        conn.execute(
            "INSERT INTO sale_line (sale_id, position, product_key, name, price, unit, quantity, net,"
            " typed_weight, eligible, tax_points, tax, tax_included)"
            f" VALUES (1, 0, 'bread', 'Sourdough Bread', 650, '', {ONE}, 650, 0, '', 0, 0, 0)"
        )
        conn.execute(
            "INSERT INTO payment (sale_id, position, method, applied, received, vouchers, denomination,"
            " restricted, same_form, gives_change) VALUES (1, 0, 'Debit', 650, 650, 0, 0, 0, 0, 0)"
        )
        conn.execute(
            "INSERT INTO payment_correction (request, at, sale_id, position, previous, old_method, old_amount,"
            " new_method, new_amount, reason, clerk, authorised_by)"
            " VALUES ('req-1', '2026-06-15T12:05:00+00:00', 1, 0, NULL, 'Debit', 650, 'Cash', 650,"
            " 'Paid cash', 'Sam', 'Alex')"
        )
        conn.close()

    upgraded = connect(db_path, key)
    try:
        assert upgraded.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)
        store = Store(upgraded)
        for q in ("Sam", "Sourdough", "$6.50", "Cash", "1"):
            rows, total = store.sales_page(8, 0, query=q)
            assert total == 1 and [r[0] for r in rows] == [1], f"Backfill search failed for {q!r}"
        # Corrected payment method replaced Debit with Cash before migration 32.
        assert store.sale_count(query="Debit", method_keys=("Debit",)) == 0
        assert store.sale_count(query="De", method_keys=("Debit",)) == 0
        assert store.sale_count(query="Cash", method_keys=("Cash",)) == 1
        assert store.sale_count(query="Ca", method_keys=("Cash",)) == 1

        # Subsequent payment corrections update sale_search via trigger.
        upgraded.execute(
            "INSERT INTO payment_correction (request, at, sale_id, position, previous, old_method, old_amount,"
            " new_method, new_amount, reason, clerk, authorised_by)"
            " VALUES ('req-2', '2026-06-15T12:10:00+00:00', 1, 0, 1, 'Cash', 650, 'Credit', 650,"
            " 'Actually credit', 'Sam', 'Alex')"
        )
        assert store.sale_count(query="Cash", method_keys=("Cash",)) == 0
        assert store.sale_count(query="Credit", method_keys=("Credit",)) == 1
        assert store.sale_count(query="Cr", method_keys=("Credit",)) == 1

        backup_path = tmp_path / "backup.db"
        backup(upgraded, backup_path, key)
        assert check_copy(backup_path, key) == (len(MIGRATIONS), 1)
    finally:
        upgraded.close()
