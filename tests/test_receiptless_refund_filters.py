"""Tests for receiptless sales and refund lookup with combined structured filters (Issue #495)."""

from __future__ import annotations

import os
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_BACKEND", "software")

import pytest
from PySide6.QtCore import QRectF
from PySide6.QtGui import QGuiApplication
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest
from trial import wait_for_passcode
from ui_helpers import ScreenHarness

from napos.__main__ import till_for
from napos.domain.access import Person
from napos.domain.methods import OtherMethod
from napos.domain.refunds import (
    CARDS,
    CASH,
    INVOICE,
    parse_filter_amount,
    parse_filter_date,
    parse_filter_time,
    validate_amount_range,
    validate_date_range,
    validate_time_range,
)
from napos.domain.sale import Product
from napos.services.refunds import SALES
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


def _trial_controller(tmp_path: Path) -> tuple[Controller, list[datetime]]:
    now = [datetime(2026, 6, 15, 10, 0).astimezone()]
    till = till_for(["--trial", str(tmp_path)])
    assert isinstance(till, Till)
    till.store.clock = lambda: now[0].isoformat(timespec="seconds")
    app = Controller(till)
    app.now = lambda: now[0].timestamp()
    app.setupToggleConfirm()
    for _ in range(2):
        for digit in "1234":
            app.setupKey(digit)
        app.setupOk()
        wait_for_passcode(app)
    app.start("Alex")
    return app, now


def _record_sale(
    app: Controller,
    *keys: str,
    clerk: str = "Alex",
    method: str = CASH,
    customer_id: int | None = None,
    customer_name: str = "",
    invoice_customer: str = "",
) -> int:
    if app.view["clerk"] != clerk:
        app.go("start")
        app.start(clerk)
    for key in keys:
        app.tap(key)
        if app.view.get("ask"):
            app.answer(True)
    if customer_id is not None:
        app.sale.set_customer(customer_id, customer_name)
    app.go("pay")
    if method == CASH:
        app.quickCash(0)
        app.acceptCash()
    elif method in CARDS:
        app.sale.pay_exact(method, app.sale.due)
        app._finish_or_stay(0)
    elif method == INVOICE:
        app.sale.pay_invoice(app.sale.due, invoice_customer or customer_name or "Invoice Buyer", "INV-1")
        app._finish_or_stay(0)
    else:
        app.payMode("others")
        app.paying.payOther(method)
        app.paying.acceptOther()
    _wait_until(lambda: not app.view["saved"].get("printing"))
    number = int(app.view["saved"]["receipt"])
    app.newSale()
    return number


def _walk_items(node: QQuickItem) -> list[QQuickItem]:
    items = [node]
    for child in node.childItems():
        items.extend(_walk_items(child))
    return items


# ----- Pure domain validation tests -----


def test_filter_parsers_and_range_validators() -> None:
    assert parse_filter_date("") is None
    assert str(parse_filter_date("2026-06-15")) == "2026-06-15"
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        parse_filter_date("06/15/2026")
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        parse_filter_date("2026-02-30")

    assert parse_filter_time("") == ""
    assert parse_filter_time("9:05") == "09:05"
    assert parse_filter_time("17:45") == "17:45"
    with pytest.raises(ValueError, match="24-hour"):
        parse_filter_time("9am")
    with pytest.raises(ValueError, match="00:00 and 23:59"):
        parse_filter_time("24:00")
    with pytest.raises(ValueError, match="00:00 and 23:59"):
        parse_filter_time("12:60")

    assert parse_filter_amount("") is None
    assert parse_filter_amount("$12.50") == 1250
    assert parse_filter_amount("1,234.5") == 123450
    assert parse_filter_amount("0") == 0
    with pytest.raises(ValueError, match="negative"):
        parse_filter_amount("-5.00")
    with pytest.raises(ValueError, match="two decimal"):
        parse_filter_amount("12.345")
    with pytest.raises(ValueError, match="valid amount"):
        parse_filter_amount("twelve")

    assert validate_date_range("2026-06-10", "2026-06-15") == ("2026-06-10", "2026-06-15")
    assert validate_date_range("2026-06-15", "") == ("2026-06-15", "")
    with pytest.raises(ValueError, match="on or before end date"):
        validate_date_range("2026-06-16", "2026-06-15")

    assert validate_time_range("9:00", "17:30") == ("09:00", "17:30")
    with pytest.raises(ValueError, match="on or before end time"):
        validate_time_range("18:00", "09:00")

    assert validate_amount_range(500, 2000) == (500, 2000)
    assert validate_amount_range(1250, 1250) == (1250, 1250)
    with pytest.raises(ValueError, match="less than or equal"):
        validate_amount_range(2000, 500)


# ----- Combined AND filtering, boundaries, historical rename/archive, pagination, security -----


def test_combined_and_filters_boundaries_and_similar_sales(tmp_path: Path) -> None:
    qt = QGuiApplication.instance() or QGuiApplication([])
    assert qt
    app, now = _trial_controller(tmp_path)
    try:
        app.till.put_method(OtherMethod("localpass", "Local Pass"))
        app.sale.methods = app.till.methods

        jordan = app.till.store.customers.create("Jordan River", phone="555-0199", email="jordan@example.test")
        casey = app.till.store.customers.create("Casey Brook", phone="555-0188")

        # Day 1 (2026-06-10): 09:00 Alex, Cash, Bread ($6.50), Jordan River
        now[0] = datetime(2026, 6, 10, 9, 0, 0).astimezone()
        s1 = _record_sale(app, "bread", clerk="Alex", method=CASH, customer_id=jordan.id, customer_name=jordan.name)

        # Day 2 (2026-06-14): 14:30 Sam, Debit, Coffee + Pie ($11.25), no customer
        now[0] = datetime(2026, 6, 14, 14, 30, 0).astimezone()
        s2 = _record_sale(app, "coffee", "pie", clerk="Sam", method="Debit")

        # Day 3 (2026-06-15): Three similar sales by Alex to distinguish without a receipt!
        # s3: 09:15, Cash, Bread ($6.50), no customer
        now[0] = datetime(2026, 6, 15, 9, 15, 0).astimezone()
        s3 = _record_sale(app, "bread", clerk="Alex", method=CASH)

        # s4: 09:45, Debit, Bread ($6.50), Casey Brook
        now[0] = datetime(2026, 6, 15, 9, 45, 0).astimezone()
        s4 = _record_sale(app, "bread", clerk="Alex", method="Debit", customer_id=casey.id, customer_name=casey.name)

        # s5: 15:20, Cash, Coffee + Lemonade ($6.25), invoice to Maple Cafe
        now[0] = datetime(2026, 6, 15, 15, 20, 0).astimezone()
        s5 = _record_sale(app, "coffee", "lemonade", clerk="Alex", method=INVOICE, invoice_customer="Maple Cafe")

        # s6: 16:00, Local Pass, Honey ($9.50)
        now[0] = datetime(2026, 6, 15, 16, 0, 0).astimezone()
        s6 = _record_sale(app, "honey", clerk="Sam", method="localpass")

        now[0] = datetime(2026, 6, 15, 17, 0, 0).astimezone()
        _unlock(app, "refund")
        rf = app.refunds

        # Unfiltered: newest first, all 6 sales with item/payment/customer context
        v = app.view["refund"]
        assert [s["number"] for s in v["sales"]] == [s6, s5, s4, s3, s2, s1]
        assert v["totalCount"] == 6
        assert v["filtered"] is False
        by_num = {s["number"]: s for s in v["sales"]}
        assert "Bread loaf" in by_num[s4]["items"]
        assert by_num[s4]["payment"] == "Debit"
        assert by_num[s4]["customer"] == "Casey Brook"
        assert by_num[s5]["customer"] == "Maple Cafe"

        # 1. Custom local date range (inclusive boundaries)
        rf.refundSetDateRange("2026-06-14", "2026-06-15")
        v = app.view["refund"]
        assert v["datePreset"] == "custom"
        assert [s["number"] for s in v["sales"]] == [s6, s5, s4, s3, s2]
        assert v["totalCount"] == 5

        # 2. Combine custom date range + time-of-day range (AND)
        rf.refundSetTimeRange("09:00", "10:00")
        v = app.view["refund"]
        assert [s["number"] for s in v["sales"]] == [s4, s3]
        assert v["structuredFilterCount"] == 2

        # 3. Narrow further with payment method -> distinguishes s4 from s3!
        rf.refundSetPaymentMethod("Debit")
        v = app.view["refund"]
        assert [s["number"] for s in v["sales"]] == [s4]
        assert v["countLabel"] == "1 matching sale"

        # 4. Add non-matching customer -> explicit no-results (AND semantics, not OR)
        rf.refundSetCustomerFilter("Jordan")
        v = app.view["refund"]
        assert v["sales"] == []
        assert v["totalCount"] == 0
        assert v["filtered"] is True
        assert v["countLabel"] == "0 matching sales"

        # 5. One-tap reset restores all sales
        rf.refundResetFilters()
        v = app.view["refund"]
        assert v["filtered"] is False
        assert v["structuredFilterCount"] == 0
        assert v["activeFilters"] == []
        assert [s["number"] for s in v["sales"]] == [s6, s5, s4, s3, s2, s1]

        # 6. Combine quick preset (Today) + item + clerk + exact amount
        rf.refundDatePreset("today")
        rf.refundSetItemQuery("bread")
        rf.refundSetClerkFilter("Alex")
        rf.refundSetAmountExact("6.50")
        v = app.view["refund"]
        assert [s["number"] for s in v["sales"]] == [s4, s3]
        assert any("Today" in chip["label"] for chip in v["activeFilters"])
        assert any("Item: bread" in chip["label"] for chip in v["activeFilters"])
        assert any("Clerk: Alex" in chip["label"] for chip in v["activeFilters"])
        assert any("Total: $6.50" in chip["label"] for chip in v["activeFilters"])

        # 7. Amount range filter (min & max): s6 is $9.50 (honey), s2 is $19.25 (coffee + pie)
        rf.refundResetFilters()
        rf.refundSetAmountRange("9.00", "20.00")
        assert [s["number"] for s in app.view["refund"]["sales"]] == [s6, s2]

        # 8. Customer filter matches phone, email, and invoice customer
        rf.refundResetFilters()
        rf.refundSetCustomerFilter("555-0199")
        assert [s["number"] for s in app.view["refund"]["sales"]] == [s1]
        rf.refundSetCustomerFilter("jordan@example.test")
        assert [s["number"] for s in app.view["refund"]["sales"]] == [s1]
        rf.refundSetCustomerFilter("Maple Cafe")
        assert [s["number"] for s in app.view["refund"]["sales"]] == [s5]

        # 9. Custom payment method filter
        rf.refundResetFilters()
        rf.refundSetPaymentMethod("localpass")
        assert [s["number"] for s in app.view["refund"]["sales"]] == [s6]

        # 10. Invalid & reversed ranges return clear error messages without corrupting existing state
        rf.refundResetFilters()
        rf.refundSetDateRange("2026-06-14", "2026-06-15")
        rf.refundSetDateRange("2026-06-20", "2026-06-10")
        assert "on or before end date" in app.view["message"]
        assert app.view["refund"]["filters"]["dateFrom"] == "2026-06-14"
        assert app.view["refund"]["filters"]["dateTo"] == "2026-06-15"

        rf.refundSetTimeRange("16:00", "08:00")
        assert "on or before end time" in app.view["message"]
        assert app.view["refund"]["filters"]["timeFrom"] == ""

        rf.refundSetAmountRange("25.00", "5.00")
        assert "less than or equal" in app.view["message"]
        assert app.view["refund"]["filters"]["amountMin"] == ""

        # 11. Parameterized SQL safety: injection-like inputs match nothing and never fail
        rf.refundResetFilters()
        rf.refundSetItemQuery("'; DROP TABLE sale; --")
        rf.refundSetCustomerFilter("%_'; SELECT 1; --")
        assert app.view["refund"]["totalCount"] == 0
        assert app.till.sale_count() == 6
    finally:
        app.close()
        app.till.close()


def test_historical_renamed_archived_product_and_renamed_clerk(tmp_path: Path) -> None:
    qt = QGuiApplication.instance() or QGuiApplication([])
    assert qt
    app, now = _trial_controller(tmp_path)
    try:
        # Add a synthetic product with code and barcode
        sourdough = Product(
            key="sourdough_loaf",
            name="Sourdough Loaf",
            price=750,
            category="Bakery",
            code="SRD-42",
            barcode="990042001",
        )
        app.till.put_product(sourdough)

        now[0] = datetime(2026, 6, 15, 10, 30, 0).astimezone()
        sale_historical = _record_sale(app, "sourdough_loaf", clerk="Sam", method=CASH)

        # Rename AND archive the product
        app.till.put_product(replace(sourdough, name="Country Boule", hidden=True))

        # Rename clerk "Sam" -> "Samira" and make a new sale under the new name
        app.go("start")
        app.start("Alex")
        app.till.rename_clerk("Sam", "Samira")
        now[0] = datetime(2026, 6, 15, 11, 30, 0).astimezone()
        sale_new = _record_sale(app, "coffee", clerk="Samira", method=CASH)

        _unlock(app, "refund")
        rf = app.refunds

        # Historical sold product name matches even after rename + archive
        rf.refundSetItemQuery("Sourdough")
        assert [s["number"] for s in app.view["refund"]["sales"]] == [sale_historical]
        assert "Sourdough Loaf" in app.view["refund"]["sales"][0]["items"]

        # Product lookup code and barcode still match even after rename + archive
        rf.refundSetItemQuery("SRD-42")
        assert [s["number"] for s in app.view["refund"]["sales"]] == [sale_historical]
        rf.refundSetItemQuery("990042001")
        assert [s["number"] for s in app.view["refund"]["sales"]] == [sale_historical]

        # Historical clerk attribution "Sam" is offered in clerkOptions and matches only historical sales
        rf.refundResetFilters()
        assert "Sam" in app.view["refund"]["clerkOptions"]
        assert "Samira" in app.view["refund"]["clerkOptions"]
        rf.refundSetClerkFilter("Sam")
        assert [s["number"] for s in app.view["refund"]["sales"]] == [sale_historical]
        rf.refundSetClerkFilter("Samira")
        assert [s["number"] for s in app.view["refund"]["sales"]] == [sale_new]

        # Combine historical item + historical clerk (AND)
        rf.refundSetClerkFilter("Sam")
        rf.refundSetItemQuery("Sourdough")
        assert [s["number"] for s in app.view["refund"]["sales"]] == [sale_historical]
    finally:
        app.close()
        app.till.close()


def test_pagination_preserved_on_return_from_sale_and_barcode_still_works(tmp_path: Path) -> None:
    qt = QGuiApplication.instance() or QGuiApplication([])
    assert qt
    app, now = _trial_controller(tmp_path)
    try:
        bread_sales: list[int] = []
        for idx in range(SALES + 3):  # 9 bread sales -> 2 pages
            now[0] = datetime(2026, 6, 15, 9, 0, 0).astimezone() + timedelta(minutes=idx * 5)
            bread_sales.append(_record_sale(app, "bread", clerk="Alex", method=CASH))
        # Also 2 coffee sales by Sam that should be filtered out
        for idx in range(2):
            now[0] = datetime(2026, 6, 15, 13, 0, 0).astimezone() + timedelta(minutes=idx * 5)
            _record_sale(app, "coffee", clerk="Sam", method="Debit")

        _unlock(app, "refund")
        rf = app.refunds
        rf.refundSetItemQuery("bread")
        rf.refundSetClerkFilter("Alex")
        rf.refundSetPaymentMethod(CASH)

        v = app.view["refund"]
        assert v["totalCount"] == SALES + 3
        assert v["pages"] == 2
        assert v["page"] == 0
        assert len(v["sales"]) == SALES

        # Go to page 1 (older matching bread sales)
        rf.refundTurn(1)
        v = app.view["refund"]
        assert v["page"] == 1
        assert [s["number"] for s in v["sales"]] == list(reversed(bread_sales[:3]))

        # Open a sale on page 1, then return via refundBack()
        target = v["sales"][0]["number"]
        rf.refundOpen(target)
        assert app.view["refund"]["mode"] == "sale"
        assert app.view["refund"]["sale"] == target

        rf.refundBack()
        v = app.view["refund"]
        assert v["mode"] == "list"
        assert v["page"] == 1
        assert v["filters"]["itemQuery"] == "bread"
        assert v["filters"]["clerk"] == "Alex"
        assert v["filters"]["paymentMethod"] == CASH
        assert [s["number"] for s in v["sales"]] == list(reversed(bread_sales[:3]))

        # Receipt barcode scan still opens any sale directly while filters are active
        rf.handle_scan(f"R-{bread_sales[-1]}")
        assert app.view["refund"]["mode"] == "sale"
        assert app.view["refund"]["sale"] == bread_sales[-1]
    finally:
        app.close()
        app.till.close()


def test_authorization_invariants_and_no_mutations_while_filtering(tmp_path: Path) -> None:
    qt = QGuiApplication.instance() or QGuiApplication([])
    assert qt
    app, _now = _trial_controller(tmp_path)
    try:
        app.till.keep([*app.till.people.values(), Person("Jordan", admin=False)])
        s1 = _record_sale(app, "bread", clerk="Alex", method=CASH)
        _record_sale(app, "coffee", clerk="Jordan", method="Debit")

        def snapshot_counts() -> tuple[int, int, int, int, int]:
            db = app.till.store.db
            return (
                int(db.execute("SELECT count(*) FROM sale").fetchone()[0]),
                int(db.execute("SELECT count(*) FROM sale_line").fetchone()[0]),
                int(db.execute("SELECT count(*) FROM payment").fetchone()[0]),
                int(db.execute("SELECT count(*) FROM refund").fetchone()[0]),
                int(db.execute("SELECT count(*) FROM stock_movement").fetchone()[0]),
            )

        before = snapshot_counts()

        # 1. Non-admin clerk WITHOUT refund permission cannot access refund list or mutate filters
        app.go("start")
        app.start("Jordan")
        app.go("refund")
        assert app.view["screen"] != "refund"
        app.refunds.refundSetClerkFilter("Alex")
        assert app.refunds.view == {}

        # 2. Grant clerk refund permission -> can filter & open sales, but NEVER gains admin/correction privileges
        app.till.set_clerk_can_refund("Jordan", True)
        app.go("refund")
        assert app.view["screen"] == "refund"
        v = app.view["refund"]
        assert v["clerkRefunds"] is True
        assert app.view["admin"] == {}

        app.refunds.refundSetClerkFilter("Alex")
        app.refunds.refundSetPaymentMethod(CASH)
        assert [s["number"] for s in app.view["refund"]["sales"]] == [s1]

        app.refunds.refundOpen(s1)
        sale_view = app.view["refund"]
        assert sale_view["mode"] == "sale"
        assert sale_view["clerkRefunds"] is True
        assert sale_view["showCorrect"] is False  # payment corrections remain admin-only

        # Filtering and inspecting caused zero database mutations
        assert snapshot_counts() == before
    finally:
        app.close()
        app.till.close()


# ----- Offscreen 1024x768 QML layout, touch-target, and end-to-end journey test -----


def test_qml_1024x768_structured_filters_layout_and_journey(qt_app: QGuiApplication) -> None:
    assert qt_app
    shop = ScreenHarness(start_clerk="Alex")
    try:
        app = shop.app
        s1 = _record_sale(app, "bread", "coffee", clerk="Alex", method=CASH)
        s2 = _record_sale(app, "pie", clerk="Sam", method="Debit")

        shop.admin("refund")
        QTest.qWait(40)
        shop.clear()

        # Verify Filters button and DateFilterBar buttons meet 48px touch floor
        for label in ("All", "Today", "Yesterday", "7 days", "Search", "Reset", "Filters"):
            btn = shop.button(label)
            assert btn.height() >= 48, (label, btn.height())

        # Verify candidate rows display item context cleanly with zero overlap
        shop.read(f"Sale {s1}")
        shop.read(f"Sale {s2}")

        # Open Structured Filters modal
        shop.tap("Filters")
        QTest.qWait(40)
        root = shop.view.rootObject()
        assert root is not None
        modal = root.findChild(QQuickItem, "refundFilterModal")
        assert modal is not None and modal.isVisible()

        # Verify every visible Btn inside the modal meets >= 48px touch target and stays inside 1024x768
        modal_btns = [
            item for item in _walk_items(modal) if item.isVisible() and item.metaObject().className().startswith("Btn_")
        ]
        assert len(modal_btns) >= 10
        viewport = QRectF(0, 0, 1024, 768)
        for btn in modal_btns:
            assert btn.height() >= 48 and btn.width() >= 48, (btn.property("text"), btn.width(), btn.height())
            rect = btn.mapRectToScene(QRectF(0, 0, btn.width(), btn.height()))
            assert viewport.contains(rect), (btn.property("text"), rect)

        # Use the in-modal Clerk picker and Payment Method picker
        clerk_btn = root.findChild(QQuickItem, "refundFilterClerkBtn")
        assert clerk_btn is not None
        shop.tap("Any clerk")
        QTest.qWait(30)
        shop.tap("Sam")
        QTest.qWait(30)
        shop.tap("Any method")
        QTest.qWait(30)
        shop.tap("Debit")
        QTest.qWait(30)
        shop.tap("Done")
        QTest.qWait(40)

        # Modal closed; list shows active filter chips, count, and only s2 without overlap
        assert not modal.isVisible()
        shop.clear()
        assert [s["number"] for s in app.view["refund"]["sales"]] == [s2]
        assert app.view["refund"]["structuredFilterCount"] == 2
        chips = root.findChild(QQuickItem, "refundActiveFilterChips")
        assert chips is not None and chips.isVisible()
        shop.read("Filters (2)")

        # Open candidate sale and return -> filters remain intact
        app.refunds.refundOpen(s2)
        QTest.qWait(30)
        assert app.view["refund"]["mode"] == "sale"
        shop.tap("\u2039 Sales list")
        QTest.qWait(40)
        assert app.view["refund"]["mode"] == "list"
        assert [s["number"] for s in app.view["refund"]["sales"]] == [s2]
        assert app.view["refund"]["structuredFilterCount"] == 2

        # Impossible filter shows explicit no-results card cleanly without overlap
        app.refunds.refundSetItemQuery("Nonexistent Item")
        QTest.qWait(30)
        shop.clear()
        shop.read("No sales match the current filters.")

        # One-tap Reset clears everything
        shop.tap("Reset")
        QTest.qWait(30)
        shop.clear()
        assert app.view["refund"]["filtered"] is False
        assert [s["number"] for s in app.view["refund"]["sales"]] == [s2, s1]
    finally:
        shop.view.close()
