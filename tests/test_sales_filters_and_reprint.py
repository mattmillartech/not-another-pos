"""Tests for inline sales filters, 10k-sale query latency, receipt reconstruction, and historical reprint."""

from __future__ import annotations

import os
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_BACKEND", "software")

from PySide6.QtCore import QCoreApplication
from PySide6.QtGui import QGuiApplication
from test_screen_fit import Shop
from test_trial import admin

from napos import demo
from napos.data.store import SalesFilter
from napos.devices.base import DeviceError, DeviceStatus
from napos.domain.discount import Discount
from napos.domain.methods import OtherMethod
from napos.domain.money import ONE
from napos.domain.receipt import ReceiptData, ReceiptLine, ReceiptPayment, build_receipt
from napos.domain.sale import Line, Product, Sale
from napos.domain.scale import TARE_PRESET
from napos.services.refunds import RefundDesk
from napos.services.till import Till
from napos.ui.controller import Controller, demo_till


class SpyPrinter:
    def __init__(self, *, fail_with: Exception | None = None, simulated: bool = False) -> None:
        self.calls: list[tuple[tuple[str, ...], bool]] = []
        self.fail_with = fail_with
        self._simulated = simulated

    def status(self) -> DeviceStatus:
        return DeviceStatus(name="spy-printer", connected=True, simulated=self._simulated)

    def print_receipt(self, lines: tuple[str, ...], *, reprint: bool = False) -> None:
        if self.fail_with is not None:
            raise self.fail_with
        self.calls.append((lines, reprint))

    def close(self) -> None:
        pass


class SpyDrawer:
    def __init__(self) -> None:
        self.opens = 0

    def status(self) -> DeviceStatus:
        return DeviceStatus(name="spy-drawer", connected=True, simulated=False)

    def open(self) -> None:
        self.opens += 1

    def close(self) -> None:
        pass


def _until(done: object) -> None:
    deadline = time.monotonic() + 5
    while not done():  # type: ignore[operator]
        assert time.monotonic() < deadline
        QCoreApplication.processEvents()
        time.sleep(0.01)


def _make_sale(
    till: Till,
    items: list[tuple[Product, int]],
    method: str,
    *,
    received: int | None = None,
    invoice_customer: str = "",
    invoice_note: str = "",
    discount: Discount | None = None,
) -> Sale:
    sale = Sale(cash_step=demo.CASH_STEP, tax=till.tax, methods=till.methods)
    for product, qty in items:
        sale.lines.append(Line(product, qty))
    if discount is not None:
        sale.set_discount(discount)
    due = sale.due_for(method)
    if method == "Cash":
        sale.pay_cash(received if received is not None else due)
    elif method == "Invoice":
        sale.pay_invoice(due, invoice_customer or "Acme Co", invoice_note)
    elif method in ("Debit", "Credit"):
        sale.start_card(method, due)
        sale.settle_card(True)
    else:
        sale.pay_other(method, received if received is not None else due)
    return sale


# ----- 1. SQL filters & RefundDesk pagination -----


def test_sql_filters_combine_date_clerk_method_item_and_amount() -> None:
    base = datetime(2026, 3, 14, 14, 0, tzinfo=UTC).astimezone()
    clock_value = [base.isoformat(timespec="seconds")]
    till = demo_till()
    store = till.store
    store.clock = lambda: clock_value[0]

    jam = demo.PRODUCTS[0]
    for p in demo.PRODUCTS:
        if p.key == "jam":
            jam = p
    bread = next(p for p in demo.PRODUCTS if p.key == "bread")
    coffee = next(p for p in demo.PRODUCTS if p.key == "coffee")
    special = Product("pct_item", "100% Pure_Honey", 1200, "Pantry")
    store.put_product(special)

    # Sale 1: yesterday, Alex, Debit, jam
    clock_value[0] = (base - timedelta(days=1)).isoformat(timespec="seconds")
    s1 = _make_sale(till, [(jam, ONE)], "Debit")
    n1 = store.save_sale("c1", "Alex", s1)

    # Sale 2: today, Sam, Cash, bread + coffee
    clock_value[0] = base.isoformat(timespec="seconds")
    s2 = _make_sale(till, [(bread, ONE), (coffee, ONE)], "Cash")
    n2 = store.save_sale("c2", "Sam", s2)

    # Sale 3: 5 days ago, Alex, Cash, 100% Pure_Honey
    clock_value[0] = (base - timedelta(days=5)).isoformat(timespec="seconds")
    s3 = _make_sale(till, [(special, ONE)], "Cash")
    n3 = store.save_sale("c3", "Alex", s3)

    # Sale 4: 10 days ago, Alex, Debit, jam
    clock_value[0] = (base - timedelta(days=10)).isoformat(timespec="seconds")
    s4 = _make_sale(till, [(jam, ONE)], "Debit")
    n4 = store.save_sale("c4", "Alex", s4)

    desk = RefundDesk(till, demo.CASH_STEP, now=lambda: base)

    # Unfiltered newest-first
    assert [r["number"] for r in desk.view()["sales"]] == [n4, n3, n2, n1]
    assert desk.view()["matchCount"] == 4

    # Date presets
    desk.set_date_preset("today")
    assert [r["number"] for r in desk.view()["sales"]] == [n2]

    desk.set_date_preset("yesterday")
    assert [r["number"] for r in desk.view()["sales"]] == [n1]

    desk.set_date_preset("last7")
    assert [r["number"] for r in desk.view()["sales"]] == [n3, n2, n1]

    # Combined filters: yesterday + Alex + Debit + case-insensitive item "JAM" + exact total
    desk.set_date_preset("yesterday")
    desk.set_clerk("Alex")
    desk.set_method("Debit")
    desk.set_item("JAM")
    desk.set_amount(s1.total)
    view = desk.view()
    assert [r["number"] for r in view["sales"]] == [n1]
    assert view["matchCount"] == 1
    assert view["hasFilters"] is True

    # Wrong amount yields 0 matches
    desk.set_amount(s1.total + 1)
    assert desk.view()["sales"] == []
    assert desk.view()["matchCount"] == 0

    # Clear filters restores all 4 newest-first
    desk.clear_filters()
    view = desk.view()
    assert [r["number"] for r in view["sales"]] == [n4, n3, n2, n1]
    assert view["hasFilters"] is False

    # LIKE wildcard escaping: "%" and "_" must match literally, not as wildcards
    desk.set_item("100%")
    assert [r["number"] for r in desk.view()["sales"]] == [n3]
    desk.set_item("Pure_Honey")
    assert [r["number"] for r in desk.view()["sales"]] == [n3]
    desk.set_item("PureXHoney")
    assert desk.view()["sales"] == []


def test_filter_change_resets_pagination_and_updates_page_counts() -> None:
    till = demo_till()
    bread = till.products["bread"]
    coffee = till.products["coffee"]
    for i in range(12):
        s = _make_sale(till, [(bread if i < 10 else coffee, ONE)], "Cash")
        till.store.save_sale(f"chk-{i}", "Alex" if i < 10 else "Sam", s)

    desk = RefundDesk(till, demo.CASH_STEP)
    assert desk.view()["pages"] == 2
    desk.turn(1)
    assert desk.view()["page"] == 1

    # Applying a filter resets page back to 0 and updates total pages
    desk.set_clerk("Sam")
    view = desk.view()
    assert view["page"] == 0
    assert view["pages"] == 1
    assert view["matchCount"] == 2


def test_filtered_query_performance_on_10000_sales() -> None:
    base = datetime(2026, 3, 14, 12, 0, tzinfo=UTC)
    till = demo_till()
    store = till.store
    db = store.db
    store.clock = lambda: base.isoformat(timespec="seconds")

    # Bulk-insert 10,000 sales, lines, and payments directly for fast test setup
    sale_rows = []
    line_rows = []
    pay_rows = []
    for i in range(1, 10_001):
        at = (base - timedelta(minutes=i)).isoformat(timespec="seconds")
        clerk = "Alex" if i % 2 == 0 else "Sam"
        total = 1250 if i % 5 == 0 else 899
        sale_rows.append((i, f"bulk-{i}", at, clerk, total, 0, 0, ""))
        item_name = "Strawberry Jam" if i % 20 == 0 else "Sourdough Loaf"
        line_rows.append((i, 0, "jam", item_name, total, "", ONE, total, 0, "", 0, 0, 1, 0, "", 0, 0, "", 0, 0, "", ""))
        method = "Debit" if i % 3 == 0 else "Cash"
        pay_rows.append((i, 0, method, total, total, 0, 0, 0, 0, 1 if method == "Cash" else 0))

    with db:
        db.executemany(
            "INSERT INTO sale (id, checkout, at, clerk, total, rounding, discount, discount_label)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            sale_rows,
        )
        db.executemany(
            "INSERT INTO sale_line (sale_id, position, product_key, name, price, unit, quantity, net,"
            " typed_weight, eligible, tax_points, tax, tax_included, discount, discount_kind, discount_value,"
            " discount_cents, discount_label, gross_weight, tare_weight, tare_source, category)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            line_rows,
        )
        db.executemany(
            "INSERT INTO payment (sale_id, position, method, applied, received, vouchers, denomination,"
            " restricted, same_form, gives_change) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            pay_rows,
        )

    filters = SalesFilter(
        start_epoch=int((base - timedelta(days=7)).timestamp()),
        end_epoch=int((base + timedelta(days=1)).timestamp()),
        clerk="Alex",
        method="Debit",
        item="jam",
        amount_cents=1250,
    )
    t0 = time.perf_counter()
    count = store.search_sales_count(filters)
    rows = store.search_sales(8, 0, filters)
    elapsed_ms = (time.perf_counter() - t0) * 1000
    assert count > 0 and len(rows) > 0
    assert elapsed_ms < 100.0, f"Filtered 10k query took {elapsed_ms:.1f} ms (limit: 100 ms)"


# ----- 2. Shared receipt builder & persisted snapshot reconstruction -----


def test_historical_receipt_matches_live_receipt_with_weights_discounts_tax_rounding_and_change() -> None:
    app = QGuiApplication.instance() or QGuiApplication([])
    assert app
    fixed = datetime(2026, 3, 14, 14, 22, tzinfo=UTC).astimezone()
    drawer = SpyDrawer()
    printer = SpyPrinter()
    till = demo_till(drawer=drawer)
    till.store.clock = lambda: fixed.isoformat(timespec="seconds")

    controller = Controller(till=till, printer=printer)
    controller.now = fixed.timestamp
    controller.start("Alex")

    # Build a rich sale: weighed item with tare + typed weight, piece item with line discount, whole-sale discount, tax, cash rounding & change
    cheese = till.products["cheese"]
    bread = till.products["bread"]
    controller.sale.lines.append(
        Line(cheese, 350, typed_weight=True, tare_weight=50, tare_source=TARE_PRESET, tax_points=500, tax_included=True)
    )
    controller.sale.lines.append(
        Line(bread, 2 * ONE, discount_kind="amount", discount_value=100, discount_label="Admin")
    )
    controller.sale.set_discount(Discount("Admin", amount=50))
    due = controller.sale.due_for("Cash")
    received = due + 200
    payment = controller.sale.pay_cash(received)
    controller._finish_or_stay(payment.change)
    _until(lambda: len(printer.calls) == 1)

    live_receipt, live_reprint = printer.calls[0]
    assert live_reprint is False

    # Clear in-memory _last_receipt via newSale()
    controller.newSale()
    assert controller._last_receipt == ()

    # Reconstruct from persisted snapshot
    reconstructed = controller._historical_receipt(1)
    assert reconstructed == live_receipt
    text = "\n".join(reconstructed)
    assert demo.SHOP in text
    assert "Receipt #1  \u00b7  Alex" in text
    assert fixed.strftime("%Y-%m-%d %H:%M") in text
    assert "Net 0.35" in text and "Gross 0.4" in text and "Tare 0.05" in text and "Typed" in text
    assert "Discounts, taken off above" in text
    assert "Tax, included above" in text
    assert "Change  $2.00" in text


def test_historical_receipt_includes_invoice_customer_and_note() -> None:
    app = QGuiApplication.instance() or QGuiApplication([])
    assert app
    fixed = datetime(2026, 3, 14, 11, 5, tzinfo=UTC).astimezone()
    printer = SpyPrinter()
    till = demo_till()
    till.store.clock = lambda: fixed.isoformat(timespec="seconds")
    controller = Controller(till=till, printer=printer)
    controller.now = fixed.timestamp
    controller.start("Alex")

    controller.sale.lines.append(Line(till.products["bread"], ONE))
    controller.sale.pay_invoice(controller.sale.due_for("Invoice"), "Harbour Cafe", "PO-441")
    controller._finish_or_stay(0)
    _until(lambda: len(printer.calls) == 1)
    live_receipt, _ = printer.calls[0]

    controller.newSale()
    reconstructed = controller._historical_receipt(1)
    assert reconstructed == live_receipt
    assert any("Invoice to Harbour Cafe, not paid yet" in line for line in reconstructed)
    assert "PO-441" in reconstructed


def test_build_receipt_formats_trial_banner_and_rounding() -> None:
    lines = build_receipt(
        ReceiptData(
            shop="Corner Shop",
            number=42,
            clerk="Sam",
            when="2026-03-14 09:15",
            lines=(ReceiptLine("Coffee", "", ONE, 0, 0, "", False, 297),),
            discount_cents=0,
            total_cents=297,
            tax_cents=0,
            rounding_cents=-2,
            payments=(ReceiptPayment("Cash", 500),),
            change_cents=205,
            trial=True,
        )
    )
    assert lines[0] == "TRIAL: not a real sale"
    assert "Cash rounding  -$0.02" in lines
    assert "Change  $2.05" in lines


# ----- 3. Controller historical reprint safety & error handling -----


def test_historical_reprint_after_new_sale_does_not_open_drawer_or_alter_refund_quantities() -> None:
    app = QGuiApplication.instance() or QGuiApplication([])
    assert app
    drawer = SpyDrawer()
    printer = SpyPrinter()
    till = demo_till(drawer=drawer)
    controller = Controller(till=till, printer=printer)
    controller.start("Alex")

    controller.tap("bread")
    controller.tap("bread")
    controller.go("pay")
    controller.quickCash(0)
    controller.acceptCash()
    _until(lambda: len(printer.calls) == 1)
    controller.newSale()
    assert controller._last_receipt == ()
    opens_after_sale = drawer.opens
    count_after_sale = till.sale_count()

    # Open Sales, filter by item via NameScreen, open sale 1, select 1 return, then reprint
    admin(controller, "refund")
    controller.refundSearchItem()
    assert controller.view["naming"]["title"] == "Filter sales by item name"
    for ch in "bread":
        controller.nameKey(ch)
    controller.nameOk()
    assert controller.view["refund"]["itemFilter"] == "bread"
    assert len(controller.view["refund"]["sales"]) == 1

    controller.refundOpen(1)
    controller.refundStep(0, 1)
    controller.refundRestock(0)
    controller.refundReason("Changed their mind")
    assert controller._desk.back == [ONE]
    assert controller._desk.restock == {0}

    controller.refundReprint()
    _until(lambda: len(printer.calls) == 2 and not controller.view["refund"]["printing"])

    reprinted_lines, is_reprint = printer.calls[1]
    assert is_reprint is True
    assert reprinted_lines == printer.calls[0][0]
    assert drawer.opens == opens_after_sale  # cash drawer stayed shut
    assert till.sale_count() == count_after_sale  # no new sale recorded
    assert controller._desk.back == [ONE]  # return quantity untouched
    assert controller._desk.restock == {0}  # restock toggle untouched
    assert controller._desk.reason == "Changed their mind"
    assert controller.view["refund"]["reprintStatus"] == "Receipt reprinted."
    assert controller.view["refund"]["printerAlert"] == ""


def test_historical_reprint_in_demo_mode_shows_simulated_feedback() -> None:
    app = QGuiApplication.instance() or QGuiApplication([])
    assert app
    controller = Controller(till=demo_till(), printer=SpyPrinter(simulated=True))
    controller.start("Alex")
    controller.tap("coffee")
    controller.go("pay")
    controller.quickCash(0)
    controller.acceptCash()
    _until(lambda: not controller.view["saved"]["printing"])
    controller.newSale()

    admin(controller, "refund")
    controller.refundOpen(1)
    controller.refundReprint()
    _until(lambda: not controller.view["refund"]["printing"])
    assert controller.view["refund"]["reprintStatus"] == "Receipt reprinted."
    assert "simulated" in controller.view["refund"]["simulated"].lower()


def test_printer_failure_during_historical_reprint_shows_inline_alert_without_blocking_refund() -> None:
    app = QGuiApplication.instance() or QGuiApplication([])
    assert app
    printer = SpyPrinter()
    controller = Controller(till=demo_till(), printer=printer)
    controller.start("Alex")
    controller.tap("coffee")
    controller.go("pay")
    controller.quickCash(0)
    controller.acceptCash()
    _until(lambda: len(printer.calls) == 1)
    controller.newSale()

    admin(controller, "refund")
    controller.refundOpen(1)
    printer.fail_with = DeviceError("Printer paper is out.", code="paper_out")
    controller.refundReprint()
    _until(lambda: not controller.view["refund"]["printing"])

    assert "Printer paper is out." in controller.view["refund"]["printerAlert"]
    assert controller.view["refund"]["reprintStatus"] == ""

    # Cashier can still complete the refund without being blocked
    controller.refundAll(True)
    controller.refundReason("Damaged or spoiled")
    controller.refundReview()
    assert controller.view["refund"]["mode"] == "review"
    controller.refundConfirm()
    assert controller.view["refund"]["mode"] == "done"


# ----- 4. QML screen-fit verification -----


def test_sales_filters_and_reprint_fit_1024x768_without_overlap(tmp_path: Path) -> None:
    gui = QGuiApplication.instance() or QGuiApplication([])
    assert gui
    shop = Shop()
    try:
        app = shop.app
        # Attach a simulated printer so Reprint buttons and banners render
        app.printer = SpyPrinter(simulated=True)
        app._simulated = True
        # Add several custom payment methods to stress-test chip layout
        for i in range(5):
            app.till.put_method(OtherMethod(f"m{i}", f"Custom Method {i}"))
        app.sale.methods = app.till.methods

        app.tap("jam")
        app.go("pay")
        app.quickCash(0)
        app.acceptCash()
        _until(lambda: not app.view["saved"]["printing"])
        app.newSale()

        shop.admin("refund")
        shop.clear()

        # Activate filters & amount mode and verify no overlap
        app.refundDatePreset("today")
        app.refundClerkFilter("Alex")
        app.refundMethodFilter("Cash")
        app.refundKeypadMode("amount")
        shop.press("12.50")
        shop.clear()

        # Switch back, clear filters, open sale 1, trigger reprint, verify no overlap
        app.refundClearFilters()
        app.refundOpen(1)
        app.refundReprint()
        _until(lambda: not app.view["refund"]["printing"])
        shop.clear()
    finally:
        shop.view.close()
