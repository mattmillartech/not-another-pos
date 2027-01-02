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
from sqlcipher3 import dbapi2 as sqlcipher  # type: ignore[import-untyped]
from trial import wait_for_passcode
from ui_helpers import ScreenHarness

from napos.__main__ import till_for
from napos.data import database
from napos.data.database import MIGRATIONS, connect
from napos.data.store import Store
from napos.domain.access import Person
from napos.domain.methods import OtherMethod
from napos.domain.refunds import (
    CARDS,
    CASH,
    INVOICE,
    SaleFilter,
    local_date_bounds,
    parse_filter_amount,
    parse_filter_date,
    parse_filter_time,
    validate_amount_range,
    validate_date_range,
    validate_time_range,
)
from napos.domain.sale import ONE, Product, Sale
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
    with pytest.raises(ValueError, match="outside the supported range"):
        validate_date_range("", "9999-12-31")
    with pytest.raises(ValueError, match="outside the supported range"):
        validate_date_range("2026-06-15", "9999-12-31")
    with pytest.raises(ValueError, match="outside the supported range"):
        local_date_bounds("", "9999-12-31")
    with pytest.raises(ValueError, match="outside the supported range"):
        validate_date_range("0001-01-01", "")
    with pytest.raises(ValueError, match="outside the supported range"):
        validate_date_range("0001-01-01", "2026-06-15")
    with pytest.raises(ValueError, match="outside the supported range"):
        local_date_bounds("0001-01-01", "")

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
        assert v["searchFilterCount"] == 0
        assert v["activeFilters"] == []
        assert [s["number"] for s in v["sales"]] == [s6, s5, s4, s3, s2, s1]

        # 6. Combine quick preset (Today) + text search + structured filters in one AND state
        rf.refundDatePreset("today")
        assert app.view["refund"]["searchFilterCount"] == 0
        assert app.view["refund"]["filtered"] is True
        rf.refundSetItemQuery("bread")
        rf.refundSetClerkFilter("Alex")
        rf.refundSetAmountExact("6.50")
        v = app.view["refund"]
        assert [s["number"] for s in v["sales"]] == [s4, s3]
        assert v["structuredFilterCount"] == 3
        assert v["searchFilterCount"] == 3
        assert any("Today" in chip["label"] for chip in v["activeFilters"])
        assert any("Item: bread" in chip["label"] for chip in v["activeFilters"])
        assert any("Clerk: Alex" in chip["label"] for chip in v["activeFilters"])
        assert any("Total: $6.50" in chip["label"] for chip in v["activeFilters"])

        # Add free-text search on top of structured filters (AND) -> narrows to s4 (Casey Brook)
        rf.desk.set_query("Casey")
        v = app.view["refund"]
        assert [s["number"] for s in v["sales"]] == [s4]
        assert v["structuredFilterCount"] == 3
        assert v["searchFilterCount"] == 4
        assert v["countLabel"] == "1 matching sale"
        assert any("Search: Casey" in chip["label"] for chip in v["activeFilters"])

        # Clear just the text search -> returns to [s4, s3] while keeping structured filters
        rf.refundClearFilter("query")
        v = app.view["refund"]
        assert [s["number"] for s in v["sales"]] == [s4, s3]
        assert v["searchFilterCount"] == 3
        assert not any("Search:" in chip["label"] for chip in v["activeFilters"])

        # Quick date shortcuts (Yesterday, 7 days, All) combine with text search cleanly
        rf.refundResetFilters()
        rf.desk.set_query("Sam")
        assert [s["number"] for s in app.view["refund"]["sales"]] == [s6, s2]
        assert app.view["refund"]["searchFilterCount"] == 1
        rf.refundDatePreset("yesterday")
        assert [s["number"] for s in app.view["refund"]["sales"]] == [s2]
        assert app.view["refund"]["searchFilterCount"] == 1
        rf.refundDatePreset("week")
        assert [s["number"] for s in app.view["refund"]["sales"]] == [s6, s2]
        rf.refundDatePreset("all")
        assert [s["number"] for s in app.view["refund"]["sales"]] == [s6, s2]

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

        # 10. Invalid, reversed, and unrepresentable date ranges return clear errors without corrupting state
        rf.refundResetFilters()
        rf.refundSetDateRange("2026-06-14", "2026-06-15")
        rf.refundSetClerkFilter("Alex")
        rf.refundSetDateRange("2026-06-20", "2026-06-10")
        assert "on or before end date" in app.view["message"]
        assert app.view["refund"]["filters"]["dateFrom"] == "2026-06-14"
        assert app.view["refund"]["filters"]["dateTo"] == "2026-06-15"
        assert app.view["refund"]["filters"]["clerk"] == "Alex"

        # 9999-12-31 and 0001-01-01 are unrepresentable: must reject before committing state and never crash
        for bad_from, bad_to in (("2026-06-14", "9999-12-31"), ("0001-01-01", "2026-06-15")):
            rf.refundSetDateRange(bad_from, bad_to)
            assert "outside the supported range" in app.view["message"]
            assert app.view["refund"]["filters"]["dateFrom"] == "2026-06-14"
            assert app.view["refund"]["filters"]["dateTo"] == "2026-06-15"
            assert app.view["refund"]["filters"]["clerk"] == "Alex"
            assert app.view["refund"]["datePreset"] == "custom"
            assert [s["number"] for s in app.view["refund"]["sales"]] == [s5, s4, s3]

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


def test_local_timestamp_conversion_failure_keeps_previous_filters_intact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    qt = QGuiApplication.instance() or QGuiApplication([])
    assert qt
    app, now = _trial_controller(tmp_path)
    try:
        now[0] = datetime(2026, 6, 15, 10, 0, 0).astimezone()
        s1 = _record_sale(app, "bread", clerk="Alex", method=CASH)
        _unlock(app, "refund")
        rf = app.refunds
        rf.refundSetDateRange("2026-06-14", "2026-06-15")
        rf.refundSetClerkFilter("Alex")
        assert [s["number"] for s in app.view["refund"]["sales"]] == [s1]

        # Simulate platform OSError (e.g. Windows mktime failure on far-future dates like year 3001+)
        from napos.domain import refunds as domain_refunds

        real_datetime = domain_refunds.datetime

        class _FailingTimestampDatetime(real_datetime):
            def timestamp(self) -> float:
                if self.year >= 3000:
                    raise OSError(22, "Invalid argument")
                return super().timestamp()

        monkeypatch.setattr(domain_refunds, "datetime", _FailingTimestampDatetime)
        rf.refundSetDateRange("2026-06-14", "3002-01-01")
        assert "outside the supported range" in app.view["message"]
        assert app.view["refund"]["filters"]["dateFrom"] == "2026-06-14"
        assert app.view["refund"]["filters"]["dateTo"] == "2026-06-15"
        assert app.view["refund"]["filters"]["clerk"] == "Alex"
        assert [s["number"] for s in app.view["refund"]["sales"]] == [s1]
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
            key="bakery_item_42",
            name="Sourdough Loaf",
            price=750,
            category="Bakery",
            code="SRD-42",
            barcode="990042001",
        )
        app.till.put_product(sourdough)

        now[0] = datetime(2026, 6, 15, 10, 30, 0).astimezone()
        sale_historical = _record_sale(app, "bakery_item_42", clerk="Sam", method=CASH)

        # Rename, edit SKU/code & barcode, sell again, then archive the product
        edited_product = replace(
            sourdough,
            name="Country Boule",
            code="BL-99",
            barcode="880099002",
        )
        app.till.put_product(edited_product)
        now[0] = datetime(2026, 6, 15, 11, 0, 0).astimezone()
        sale_after_edit = _record_sale(app, "bakery_item_42", clerk="Alex", method=CASH)
        app.till.put_product(replace(edited_product, hidden=True))

        # Rename clerk "Sam" -> "Samira" and make a new sale under the new name
        app.go("start")
        app.start("Alex")
        app.till.rename_clerk("Sam", "Samira")
        now[0] = datetime(2026, 6, 15, 11, 30, 0).astimezone()
        sale_new = _record_sale(app, "coffee", clerk="Samira", method=CASH)

        _unlock(app, "refund")
        rf = app.refunds

        # Historical sold product name matches ONLY the historical sale even after rename + code edit + archive
        rf.refundSetItemQuery("Sourdough")
        assert [s["number"] for s in app.view["refund"]["sales"]] == [sale_historical]
        assert "Sourdough Loaf" in app.view["refund"]["sales"][0]["items"]

        # Historical product SKU/code and barcode match ONLY the historical sale (not falsely overwritten)
        rf.refundSetItemQuery("SRD-42")
        assert [s["number"] for s in app.view["refund"]["sales"]] == [sale_historical]
        rf.refundSetItemQuery("990042001")
        assert [s["number"] for s in app.view["refund"]["sales"]] == [sale_historical]

        # New product name, edited SKU/code, and edited barcode match ONLY the post-edit sale (never the historical sale!)
        rf.refundSetItemQuery("Country Boule")
        assert [s["number"] for s in app.view["refund"]["sales"]] == [sale_after_edit]
        rf.refundSetItemQuery("BL-99")
        assert [s["number"] for s in app.view["refund"]["sales"]] == [sale_after_edit]
        rf.refundSetItemQuery("880099002")
        assert [s["number"] for s in app.view["refund"]["sales"]] == [sale_after_edit]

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
        rf.refundSetItemQuery("SRD-42")
        assert [s["number"] for s in app.view["refund"]["sales"]] == [sale_historical]
    finally:
        app.close()
        app.till.close()


def test_migration_49_preserves_legacy_sales_and_snapshot_immutability(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "upgrade_snapshot.db"
    key = bytes(range(32))
    prior_version = len(MIGRATIONS) - 1

    # 1. Seed a legacy sale before migration #49 (no sale_line_product_snapshot table)
    with monkeypatch.context() as old:
        old.setattr(database, "MIGRATIONS", MIGRATIONS[:prior_version])
        prior_db = connect(path, key)
        try:
            assert prior_db.execute("PRAGMA user_version").fetchone()[0] == prior_version
            prior_store = Store(prior_db)
            soap = Product("legacy_soap", "Legacy Soap", 500, "Goods", code="OLD-SKU", barcode="111222333")
            prior_store.put_product(soap)
            sale = Sale()
            sale.add(soap, ONE)
            sale.pay_cash(500)
            legacy_id = prior_store.save_sale("legacy-chk-1", "Alex", sale)
            before_lines = prior_db.execute("SELECT * FROM sale_line").fetchall()
        finally:
            prior_db.close()

    # 2. Upgrade to latest schema (migration #49)
    upgraded = connect(path, key)
    try:
        assert upgraded.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)
        assert upgraded.execute("SELECT * FROM sale_line").fetchall() == before_lines
        # Legacy sale must have NO invented snapshot row (historical code/barcode unknown)
        assert (
            upgraded.execute(
                "SELECT count(*) FROM sale_line_product_snapshot WHERE sale_id = ?", (legacy_id,)
            ).fetchone()[0]
            == 0
        )

        store = Store(upgraded)
        # Edit the product's code and barcode after upgrade
        edited = Product("legacy_soap", "Modern Soap", 500, "Goods", code="NEW-SKU", barcode="999888777")
        store.put_product(edited)

        # Legacy sale still matches by its historical sold name, and does NOT falsely match edited or invented codes
        assert [r[0] for r in store.recent_sales(10, filters=SaleFilter(item_query="Legacy Soap"))] == [legacy_id]
        assert store.recent_sales(10, filters=SaleFilter(item_query="OLD-SKU")) == []
        assert store.recent_sales(10, filters=SaleFilter(item_query="NEW-SKU")) == []
        assert store.recent_sales(10, filters=SaleFilter(item_query="999888777")) == []

        # New sale after upgrade records immutable snapshot of code/barcode at time of sale
        sale2 = Sale()
        sale2.add(edited, ONE)
        sale2.pay_cash(500)
        new_id = store.save_sale("post-mig-chk-2", "Alex", sale2)

        # Edit product again to a third SKU -> post-migration sale keeps its sold snapshot
        store.put_product(replace(edited, code="FUTURE-SKU", barcode="555444333"))
        assert [r[0] for r in store.recent_sales(10, filters=SaleFilter(item_query="NEW-SKU"))] == [new_id]
        assert [r[0] for r in store.recent_sales(10, filters=SaleFilter(item_query="999888777"))] == [new_id]
        assert store.recent_sales(10, filters=SaleFilter(item_query="FUTURE-SKU")) == []

        # Snapshot table is append-only (UPDATE, DELETE, INSERT OR REPLACE blocked by triggers)
        with pytest.raises(sqlcipher.IntegrityError):
            upgraded.execute("UPDATE sale_line_product_snapshot SET code = 'TAMPERED'")
        with pytest.raises(sqlcipher.IntegrityError):
            upgraded.execute("DELETE FROM sale_line_product_snapshot")
        with pytest.raises(sqlcipher.IntegrityError):
            upgraded.execute(
                "INSERT OR REPLACE INTO sale_line_product_snapshot SELECT * FROM sale_line_product_snapshot LIMIT 1"
            )
    finally:
        upgraded.close()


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

        # Verify unified Search / Filters button and DateFilterBar buttons meet 48px touch floor
        for label in ("All", "Today", "Yesterday", "7 days", "Search / Filters", "Reset"):
            btn = shop.button(label)
            assert btn.height() >= 48, (label, btn.height())
            assert btn.width() >= 48, (label, btn.width())

        # Separate legacy Search and Filters buttons must no longer be shown on the lookup bar
        visible_btn_texts = {
            item.property("text")
            for item in _walk_items(shop.view.rootObject())
            if item.isVisible() and item.metaObject().className().startswith("Btn_")
        }
        assert "Search" not in visible_btn_texts
        assert "Filters" not in visible_btn_texts

        # Verify reclaimed vertical space (previously sales list started at y=208)
        root = shop.view.rootObject()
        assert root is not None
        sales_list = root.findChild(QQuickItem, "refundSalesList")
        assert sales_list is not None
        unfiltered_list_y = sales_list.y()
        assert unfiltered_list_y < 160, unfiltered_list_y

        # Verify candidate rows display item context cleanly with zero overlap
        shop.read(f"Sale {s1}")
        shop.read(f"Sale {s2}")

        # Open unified Search / Filters modal
        shop.tap("Search / Filters")
        QTest.qWait(40)
        modal = root.findChild(QQuickItem, "refundFilterModal")
        assert modal is not None and modal.isVisible()

        # Verify every visible Btn inside the modal meets >= 48px touch target and stays inside 1024x768
        modal_btns = [
            item for item in _walk_items(modal) if item.isVisible() and item.metaObject().className().startswith("Btn_")
        ]
        assert len(modal_btns) >= 12
        viewport = QRectF(0, 0, 1024, 768)
        for btn in modal_btns:
            assert btn.height() >= 48 and btn.width() >= 48, (btn.property("text"), btn.width(), btn.height())
            rect = btn.mapRectToScene(QRectF(0, 0, btn.width(), btn.height()))
            assert viewport.contains(rect), (btn.property("text"), rect)

        # Enter text search inside the unified modal, verify clear works, then combine with Clerk + Method (AND)
        shop.tap("Search text: Any")
        QTest.qWait(40)
        assert app.view["naming"]
        shop.write("pie")
        QTest.qWait(40)
        assert app.view["refund"]["query"] == "Pie"
        assert app.view["refund"]["searchFilterCount"] == 1
        search_btn = root.findChild(QQuickItem, "refundFilterSearchBtn")
        assert search_btn is not None and search_btn.property("text") == "Search: Pie"
        search_clear_btn = root.findChild(QQuickItem, "refundFilterSearchClearBtn")
        assert search_clear_btn is not None and search_clear_btn.isEnabled()
        search_clear_btn.tapped.emit()
        QTest.qWait(30)
        assert app.view["refund"]["query"] == ""
        assert app.view["refund"]["searchFilterCount"] == 0

        shop.tap("Search text: Any")
        QTest.qWait(40)
        shop.write("pie")
        QTest.qWait(40)
        assert app.view["refund"]["query"] == "Pie"
        assert app.view["refund"]["searchFilterCount"] == 1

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

        # Modal closed; list shows active filter chips, count, reclaimed vertical space, and only s2 without overlap
        assert not modal.isVisible()
        shop.clear()
        assert [s["number"] for s in app.view["refund"]["sales"]] == [s2]
        assert app.view["refund"]["structuredFilterCount"] == 2
        assert app.view["refund"]["searchFilterCount"] == 3
        chips = root.findChild(QQuickItem, "refundActiveFilterChips")
        assert chips is not None and chips.isVisible()
        assert sales_list.y() < 208, sales_list.y()
        shop.read("Search / Filters (3)")

        # Open candidate sale by tapping the QML ListRow directly, then return via QML back button
        shop.tap(f"Sale {s2}")
        QTest.qWait(40)
        assert app.view["refund"]["mode"] == "sale"
        assert app.view["refund"]["sale"] == s2
        shop.clear()
        shop.tap("\u2039 Sales list")
        QTest.qWait(40)
        assert app.view["refund"]["mode"] == "list"
        assert [s["number"] for s in app.view["refund"]["sales"]] == [s2]
        assert app.view["refund"]["structuredFilterCount"] == 2
        assert app.view["refund"]["searchFilterCount"] == 3
        shop.read("Search / Filters (3)")
        shop.clear()

        # Receipt number keypad still opens any sale directly while unified filters are active
        for digit in str(s1):
            app.key(digit)
        QTest.qWait(20)
        shop.tap("Open that sale")
        QTest.qWait(40)
        assert app.view["refund"]["mode"] == "sale"
        assert app.view["refund"]["sale"] == s1
        shop.tap("\u2039 Sales list")
        QTest.qWait(40)
        assert app.view["refund"]["mode"] == "list"
        assert app.view["refund"]["searchFilterCount"] == 3
        shop.clear()

        # Enter an impossible item filter through the unified modal + NameScreen -> explicit no-results state
        shop.tap("Search / Filters (3)")
        QTest.qWait(40)
        assert modal.isVisible()
        shop.tap("Any product")
        QTest.qWait(40)
        assert app.view["naming"]
        shop.write("NoSuchItem")
        QTest.qWait(40)
        shop.tap("Done")
        QTest.qWait(40)
        assert not modal.isVisible()
        shop.clear()
        shop.read("No sales match the current filters.")
        shop.read("Search / Filters (4)")

        # One-tap Reset in QML clears everything
        shop.tap("Reset")
        QTest.qWait(40)
        shop.clear()
        assert app.view["refund"]["filtered"] is False
        assert app.view["refund"]["searchFilterCount"] == 0
        assert [s["number"] for s in app.view["refund"]["sales"]] == [s2, s1]
        shop.read("Search / Filters")
        shop.read(f"Sale {s1}")
        shop.read(f"Sale {s2}")

        # Cashier authorization journey in QML at 1024x768
        app.till.keep([*app.till.people.values(), Person("Jordan", admin=False)])
        app.go("start")
        app.start("Jordan")
        QTest.qWait(40)

        # 1. Cashier without refund permission is blocked (admin lock shown, RefundScreen inaccessible)
        app.go("refund")
        QTest.qWait(40)
        assert app.view["screen"] != "refund"
        assert app.view["lock"]
        shop.read("Locked")
        shop.tap("Cancel")
        QTest.qWait(30)

        # 2. Grant clerk refund permission -> cashier opens RefundScreen directly without admin passcode
        app.till.set_clerk_can_refund("Jordan", True)
        app.go("refund")
        QTest.qWait(40)
        assert app.view["screen"] == "refund"
        assert app.view["refund"]["clerkRefunds"] is True
        assert not app.view["lock"]
        shop.clear()

        # Cashier uses unified Search / Filters modal to locate s1, taps candidate row, and has no admin controls
        shop.tap("Search / Filters")
        QTest.qWait(40)
        cashier_modal = root.findChild(QQuickItem, "refundFilterModal")
        assert cashier_modal is not None and cashier_modal.isVisible()
        shop.tap("Any clerk")
        QTest.qWait(30)
        shop.tap("Alex")
        QTest.qWait(30)
        shop.tap("Done")
        QTest.qWait(40)
        assert not cashier_modal.isVisible()
        shop.clear()
        assert [s["number"] for s in app.view["refund"]["sales"]] == [s1]
        shop.read("Search / Filters (1)")

        shop.tap(f"Sale {s1}")
        QTest.qWait(40)
        assert app.view["refund"]["mode"] == "sale"
        assert app.view["refund"]["clerkRefunds"] is True
        assert app.view["refund"]["showCorrect"] is False
        visible_texts = {w.text for w in shop.words()}
        assert "Correct payment" not in visible_texts
        assert "Admin" not in visible_texts
        shop.clear()

        # Cashier returns to Sales list -> filter state stays intact
        shop.tap("\u2039 Sales list")
        QTest.qWait(40)
        assert app.view["refund"]["mode"] == "list"
        assert app.view["refund"]["structuredFilterCount"] == 1
        assert [s["number"] for s in app.view["refund"]["sales"]] == [s1]
        shop.clear()
    finally:
        shop.view.close()


def test_qml_1024x768_pagination_preserved_on_detail_return(qt_app: QGuiApplication) -> None:
    assert qt_app
    shop = ScreenHarness(start_clerk="Alex")
    try:
        app = shop.app
        alex_sales = [_record_sale(app, "bread", clerk="Alex", method=CASH) for _ in range(SALES + 2)]
        _record_sale(app, "pie", clerk="Sam", method="Debit")

        shop.admin("refund")
        QTest.qWait(40)
        shop.clear()

        # Filter to Alex via unified Search / Filters modal
        shop.tap("Search / Filters")
        QTest.qWait(40)
        shop.tap("Any clerk")
        QTest.qWait(30)
        shop.tap("Alex")
        QTest.qWait(30)
        shop.tap("Done")
        QTest.qWait(40)
        shop.clear()

        assert app.view["refund"]["totalCount"] == SALES + 2
        assert app.view["refund"]["pages"] == 2
        assert app.view["refund"]["page"] == 0

        # Navigate to page 2 via QML Pager ("Older")
        shop.tap("Older")
        QTest.qWait(40)
        shop.clear()
        assert app.view["refund"]["page"] == 1
        page2_numbers = [s["number"] for s in app.view["refund"]["sales"]]
        assert page2_numbers == [alex_sales[1], alex_sales[0]]

        # Tap a candidate sale row on page 2 -> open detail view -> return via QML back button
        target_sale = page2_numbers[0]
        shop.tap(f"Sale {target_sale}")
        QTest.qWait(40)
        assert app.view["refund"]["mode"] == "sale"
        assert app.view["refund"]["sale"] == target_sale
        shop.clear()

        shop.tap("\u2039 Sales list")
        QTest.qWait(40)
        shop.clear()
        assert app.view["refund"]["mode"] == "list"
        assert app.view["refund"]["structuredFilterCount"] == 1
        assert app.view["refund"]["filters"]["clerk"] == "Alex"
        assert app.view["refund"]["page"] == 1
        assert [s["number"] for s in app.view["refund"]["sales"]] == page2_numbers
    finally:
        shop.view.close()
