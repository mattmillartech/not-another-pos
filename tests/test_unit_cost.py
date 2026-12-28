"""Optional product unit cost: snapshots, COGS, gross profit, gross margin %, CSV presets, and UI."""

from __future__ import annotations

import csv
import io
import json
import os
import re
from collections.abc import Iterator
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from sqlcipher3 import dbapi2 as sqlcipher  # type: ignore[import-untyped]

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_BACKEND", "software")

from PySide6.QtCore import QRectF, qInstallMessageHandler
from PySide6.QtGui import QGuiApplication
from trial import wait_for_passcode
from ui_helpers import ScreenHarness, admin

from napos import demo
from napos.agent.server import Connector
from napos.data import database
from napos.data.database import MIGRATIONS, connect
from napos.data.reports import Reach, ReportStore
from napos.data.store import Store
from napos.domain.catalog_csv import (
    CANONICAL_HEADERS,
    auto_map_headers,
    export_catalog_csv,
    parse_csv_bytes,
    starter_template_csv,
    validate_import,
)
from napos.domain.reports import (
    BY_METHOD,
    COST_COLUMNS,
    Payments,
    Way,
    columns_for,
    export_csv,
    returned,
    sales_table,
    shown,
    sold,
)
from napos.domain.sale import Product, Sale
from napos.services.access import hash_passcode
from napos.services.agent import AgentDesk
from napos.services.reports import ReportDesk
from napos.services.till import Till, open_demo
from napos.ui.controller import Controller
from napos.ui.window import make_view

EVER = Reach((0, 1 << 40))


@pytest.fixture
def till() -> Iterator[Till]:
    people = demo.people()
    people[-1].passcode = hash_passcode("1234")
    till = open_demo(demo.PRODUCTS, demo.TAX, demo.METHODS, people)
    yield till
    till.close()


def set_cost(till: Till, key: str, cost: int | None, supplier: str | None = None) -> None:
    p = till.products[key]
    updates: dict[str, object] = {"cost": cost}
    if supplier is not None:
        updates["supplier"] = supplier
    till.put_product(replace(p, **updates))  # type: ignore[arg-type]


def sell(till: Till, name: str, sale: Sale) -> int:
    sale.pay_exact("Cash", sale.due)
    return till.complete(name, "Alex", sale)


def make_sale(till: Till, *keys: str) -> Sale:
    sale = Sale(cash_step=5, tax=till.tax, methods=till.methods)
    for key in keys:
        sale.add(till.products[key])
    return sale


# ----- domain and database -----


def test_product_rejects_negative_cost_and_allows_zero_or_none() -> None:
    assert Product("a", "A", 500, "Food").cost is None
    assert Product("a", "A", 500, "Food", cost=0).cost == 0
    assert Product("a", "A", 500, "Food", cost=250).cost == 250
    with pytest.raises(ValueError, match="negative"):
        Product("a", "A", 500, "Food", cost=-1)


def test_migration_34_adds_nullable_non_negative_cost_columns(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path, key = tmp_path / "till.db", bytes(range(32))
    with monkeypatch.context() as old:
        old.setattr(database, "MIGRATIONS", MIGRATIONS[:32])
        db = connect(path, key)
        with database.transaction(db):
            db.execute("INSERT INTO product (key, name, price, category) VALUES ('coffee', 'Coffee', 350, 'Drinks')")
            db.execute(
                "INSERT INTO sale (id, checkout, at, clerk, total, rounding, cash_step)"
                " VALUES (1, 'c1', '2026-03-11T12:00:00+00:00', 'Alex', 350, 0, 5)"
            )
            db.execute(
                "INSERT INTO sale_line (sale_id, position, product_key, name, price, unit, quantity, net,"
                " typed_weight, tax_points, tax, tax_included, category)"
                " VALUES (1, 0, 'coffee', 'Coffee', 350, '', 1000, 350, 0, 0, 0, 0, 'Drinks')"
            )
        db.close()

    upgraded = connect(path, key)
    try:
        store = Store(upgraded)
        assert store.products(["coffee"])[0].cost is None
        assert ReportStore(store).entries(EVER)[0].cogs is None

        # Non-negative CHECK constraint on product, sale_line, parked_line, pending_line
        with pytest.raises(sqlcipher.IntegrityError):
            upgraded.execute("UPDATE product SET cost = -1 WHERE key = 'coffee'")
        with pytest.raises(sqlcipher.IntegrityError):
            upgraded.execute("UPDATE sale_line SET cost = -5 WHERE sale_id = 1 AND position = 0")
    finally:
        upgraded.close()


def test_sale_snapshots_cost_and_preserves_through_parked_pending_and_refunds(till: Till) -> None:
    set_cost(till, "bread", 310, supplier="Valley Bakery")
    set_cost(till, "cheese", 1200, supplier="Greenfield Dairy")
    till.put_product(replace(till.products["cheese"], stock=5000))

    # Parked basket keeps original cost snapshot even if product cost changes later.
    parked_sale = make_sale(till, "bread")
    till.park("Alex", parked_sale, "held")
    set_cost(till, "bread", 400)
    assert till.store.parked_carts()[0].sale.lines[0].product.cost == 310

    # Pending checkout keeps cost snapshot too.
    pending_sale = make_sale(till, "bread", "coffee")
    pending_sale.pay_exact("Cash", 100)
    till.save_pending("pend-1", "Alex", pending_sale)
    set_cost(till, "bread", 500)
    [kept] = till.store.pending_checkouts()
    assert [line.product.cost for line in kept.sale.lines] == [400, None]

    # Mid-sale cost change starts a separate line.
    sale = make_sale(till, "bread")  # cost 500
    set_cost(till, "bread", 320)
    sale.add(till.products["bread"])  # cost 320
    assert [(line.product.cost, line.quantity) for line in sale.lines] == [(500, 1000), (320, 1000)]

    # Completed sale snapshots cost; later product edits do not change historical sale_line.
    sale2 = Sale(cash_step=5, tax=till.tax, methods=till.methods)
    sale2.add(till.products["bread"], 3000)  # 3 pieces at cost 320 -> COGS 960
    sale2.add_weighed(till.products["cheese"], 750)  # 0.75 kg at cost 1200 -> COGS 900
    sale2.add(till.products["coffee"], 1000)  # uncosted
    sale2.add_custom(500, "Delivery")  # custom amount -> uncosted
    number = sell(till, "s2", sale2)

    set_cost(till, "bread", 600)
    set_cost(till, "cheese", 1500)

    # Partial refund of 1 bread and 0.25 kg cheese reduces COGS proportionally.
    quote = till.quotes(number, [1000, 250, 0, 0], False)[0]
    till.refund("ref-1", number, "Alex", "Returned", quote, frozenset({0, 1}), False)

    entries = ReportStore(till.store).entries(EVER)
    # 4 sold + 2 returned
    assert [(e.key, e.quantity, e.cogs) for e in entries] == [
        ("bread", 3000, 960),
        ("cheese", 750, 900),
        ("coffee", 1000, None),
        ("", 1000, None),
        ("bread", -1000, -320),
        ("cheese", -250, -300),
    ]


# ----- reports math and formatting -----


def test_sales_report_cogs_gross_profit_margin_and_uncosted_handling() -> None:
    day = date(2026, 12, 21)
    entries = [
        # Valley Bakery: net 68450, cogs 31240, profit 37210, margin 54.4%
        sold(day, "Alex", "p1", "Loaf", "Food", "", False, 142_000, 68450, 68450, 0, 0, False, "Valley Bakery", 220),
        # Roastery Co.: net 144000, cogs 76800, profit 67200, margin 46.7%
        sold(day, "Alex", "p2", "Beans", "Drinks", "", False, 96_000, 144000, 144000, 0, 0, False, "Roastery Co.", 800),
        # Uncosted lines under No supplier: 2 lines totaling net 11400
        sold(day, "Alex", "p3", "Bun", "Food", "", False, 10_000, 6000, 6000, 0, 0, False, "", None),
        sold(day, "Alex", "p4", "Roll", "Food", "", False, 9_000, 5400, 5400, 0, 0, False, "", None),
    ]
    total_net = 68450 + 144000 + 11400
    paid = Payments((Way("Cash", 1, total_net, 0),), total_net, 0, 0, 0)
    cols = ("quantity", "net", "cogs", "gross_profit", "margin")
    table = sales_table("supplier", cols, entries, paid)

    assert [c.title for c in table.columns] == ["Supplier", "Quantity", "Net", "COGS", "Gross profit", "Margin %"]
    by_supplier = {row[0]: row for row in table.rows}
    assert by_supplier["Valley Bakery"][2:] == (68450, 31240, 37210, 544)
    assert by_supplier["Roastery Co."][2:] == (144000, 76800, 67200, 467)
    assert by_supplier["No supplier"][2:] == (11400, None, None, None)

    # Screen display uses em-dash for missing cost metrics.
    assert shown(None, "optional_money") == "\u2014"
    assert shown(None, "percent") == "\u2014"
    assert shown(544, "percent") == "54.4%"
    assert shown(-125, "percent") == "-12.5%"

    # Total excludes uncosted lines from gross profit and margin % (costed net = 212450, cogs = 108040, profit = 104410).
    assert table.total[2:] == (total_net, 108040, 212450 - 108040, 491)
    assert "2 lines have no unit cost and are excluded from COGS, Gross profit and Margin %." in table.notes
    lines_map = dict(table.lines)
    assert lines_map["Costed net sales"] == 212450
    assert lines_map["Uncosted net sales"] == 11400

    # CSV export outputs bare numbers, formatted percent, and blank cells for missing costs.
    exported = list(csv.reader(io.StringIO(export_csv(table))))
    assert exported[0] == ["Supplier", "Quantity", "Net", "COGS", "Gross profit", "Margin %"]
    csv_by_name = {row[0]: row for row in exported[1:] if len(row) == 6}
    assert csv_by_name["Valley Bakery"] == ["Valley Bakery", "142", "684.50", "312.40", "372.10", "54.4%"]
    assert csv_by_name["No supplier"] == ["No supplier", "19", "114.00", "", "", ""]
    assert csv_by_name["Total"] == ["Total", "257", "2238.50", "1080.40", "1044.10", "49.1%"]


def test_cost_columns_available_for_all_non_method_groupings_and_omitted_for_method() -> None:
    for group in ("product", "category", "supplier", "day", "clerk"):
        assert set(COST_COLUMNS).issubset(columns_for(group))
    assert not (set(COST_COLUMNS) & set(columns_for(BY_METHOD)))

    day = date(2026, 12, 21)
    entries = [sold(day, "Alex", "p1", "Pie", "Food", "", False, 1000, 1000, 1000, 0, 0, False, "Bakery", 400)]
    paid = Payments((Way("Cash", 1, 1000, 0),), 1000, 0, 0, 0)
    method_table = sales_table(BY_METHOD, ("quantity", "net", "cogs", "gross_profit", "margin"), entries, paid)
    assert [c.title for c in method_table.columns] == ["Way of paying", "Payments", "Kept"]


def test_negative_margin_and_zero_costed_net_edge_cases() -> None:
    day = date(2026, 12, 21)
    # Sold below cost: net 500, cost 600 -> gross profit -100, margin -20.0%
    loss_entries = [sold(day, "Alex", "p1", "Loss", "Food", "", False, 1000, 500, 500, 0, 0, False, "", 600)]
    loss_table = sales_table("product", ("net", "cogs", "gross_profit", "margin"), loss_entries, Payments())
    assert loss_table.rows[0][1:] == (500, 600, -100, -200)
    assert shown(-200, "percent") == "-20.0%"

    # Fully refunded costed sale: net 0, cogs 0, gross profit 0, margin None (no division by zero)
    refunded_entries = [
        sold(day, "Alex", "p1", "Item", "Food", "", False, 1000, 500, 500, 0, 0, False, "", 200),
        returned(day, "Alex", "p1", "Item", "Food", "", False, 1000, 500, 0, "", 200),
    ]
    ref_table = sales_table("product", ("net", "cogs", "gross_profit", "margin"), refunded_entries, Payments())
    assert ref_table.rows[0][1:] == (0, 0, 0, None)


def test_saved_report_layout_persists_cost_columns(till: Till) -> None:
    desk = ReportDesk(till, datetime.now, till.method_name)
    desk.choose_group("supplier")
    for col in ("cogs", "gross_profit", "margin"):
        assert desk.toggle_column(col) == ""
    assert desk.save_as("Supplier margin") == ""
    saved_id = desk.picked

    desk2 = ReportDesk(till, datetime.now, till.method_name)
    desk2.pick_layout(saved_id)
    assert desk2.group == "supplier"
    assert {"cogs", "gross_profit", "margin"}.issubset(desk2.columns)


# ----- catalog CSV import / export / presets -----


def test_catalog_csv_round_trip_template_and_clear_vs_preserve() -> None:
    assert "cost" in CANONICAL_HEADERS
    template = parse_csv_bytes(starter_template_csv().encode())
    assert "cost" in template.headers

    existing = {
        "bread": Product("bread", "Bread loaf", 650, "Food", cost=310),
        "coffee": Product("coffee", "Coffee", 275, "Drinks", cost=0),
        "tea": Product("tea", "Tea", 400, "Drinks", cost=None),
    }
    exported = export_catalog_csv(existing.values())
    parsed = parse_csv_bytes(exported.encode())
    _, mapping = auto_map_headers(parsed.headers)
    assert mapping["cost"] == "cost"
    result = validate_import(parsed, mapping, existing, ())
    assert not result.errors
    assert result.unchanged_count == 3

    # File without cost column leaves existing costs alone.
    no_cost = parse_csv_bytes(b"key,name,price\nbread,Bread loaf,7.00\n")
    _, map_no_cost = auto_map_headers(no_cost.headers)
    res_keep = validate_import(no_cost, map_no_cost, existing, ())
    assert not res_keep.errors
    assert res_keep.updated_products[0].cost == 310

    # Blank cost cell clears existing cost and preview notes it.
    clear_cost = parse_csv_bytes(b"key,name,price,cost\nbread,Bread loaf,6.50,\n")
    _, map_clear = auto_map_headers(clear_cost.headers)
    res_clear = validate_import(clear_cost, map_clear, existing, ())
    assert not res_clear.errors
    assert res_clear.updated_products[0].cost is None
    assert "cost $3.10 -> none" in res_clear.preview_rows[0].detail


def test_shopify_and_square_presets_map_unit_cost_and_validate_errors() -> None:
    shopify_csv = (
        "Handle,Title,Type,Variant SKU,Variant Price,Cost per item,Variant Inventory Qty,Status\n"
        "sourdough,Sourdough,Food,sd-1,7.50,3.25,10,active\n"
        "free-sample,Sample,Food,samp-1,0.00,0.00,5,active\n"
        "uncosted,Mystery,Food,mys-1,5.00,,2,active\n"
    )
    parsed = parse_csv_bytes(shopify_csv.encode())
    preset, mapping = auto_map_headers(parsed.headers)
    assert preset == "shopify"
    assert mapping["cost"] == "Cost per item"
    res = validate_import(parsed, mapping, {}, ())
    assert not res.errors
    costs = {p.key: p.cost for p in res.new_products}
    assert costs == {"sd-1": 325, "samp-1": 0, "mys-1": None}

    square_csv = (
        "Token,Item Name,Variation Name,SKU,Category,Price,Unit Cost,Current Quantity Main Shop,Archived\n"
        "T1,Oat Milk,Regular,oat-1,Drinks,$4.50,$2.10,12,N\n"
    )
    sq_parsed = parse_csv_bytes(square_csv.encode())
    sq_preset, sq_mapping = auto_map_headers(sq_parsed.headers)
    assert sq_preset == "square"
    assert sq_mapping["cost"] == "Unit Cost"
    sq_res = validate_import(sq_parsed, sq_mapping, {}, ())
    assert not sq_res.errors
    assert sq_res.new_products[0].cost == 210

    square_default_csv = (
        "Token,Item Name,Variation Name,SKU,Category,Default Unit Price,Default Unit Cost,Archived\n"
        "T2,Honey,Regular,hon-1,Food,12.00,6.40,N\n"
    )
    sqd_parsed = parse_csv_bytes(square_default_csv.encode())
    sqd_preset, sqd_mapping = auto_map_headers(sqd_parsed.headers)
    assert sqd_preset == "square"
    assert sqd_mapping["cost"] == "Default Unit Cost"
    sqd_res = validate_import(sqd_parsed, sqd_mapping, {}, ())
    assert not sqd_res.errors
    assert sqd_res.new_products[0].cost == 640

    bad_csv = "key,name,price,cost\nbad1,Neg,5.00,-1.00\nbad2,Text,5.00,abc\nbad3,Decimals,5.00,1.234\n"
    bad_parsed = parse_csv_bytes(bad_csv.encode())
    _, bad_mapping = auto_map_headers(bad_parsed.headers)
    bad_res = validate_import(bad_parsed, bad_mapping, {}, ())
    assert not bad_res.can_commit
    assert [e.column for e in bad_res.errors] == ["cost", "cost", "cost"]


# ----- UI controller and 1024x768 screen fit -----


def test_admin_cost_editor_and_reports_ui_fit_1024x768() -> None:
    app_qt = QGuiApplication.instance() or QGuiApplication([])
    assert app_qt
    messages: list[str] = []
    before = qInstallMessageHandler(lambda kind, context, text: messages.append(text))
    ctrl = Controller()
    view = make_view(ctrl)
    view.show()
    try:
        ctrl.start("Alex")
        ctrl.go("admin")
        for d in "1234":
            ctrl.lockKey(d)
        ctrl.lockOk()
        wait_for_passcode(ctrl)

        ctrl.pick("bread")
        assert ctrl.view["admin"]["cost"] == ""
        ctrl.editCost()
        assert ctrl.view["admin"]["editingCost"] is True
        for ch in "3.25":
            ctrl.key(ch)
        assert ctrl.view["admin"]["canSaveCost"] is True
        ctrl.saveCost()
        assert ctrl.products["bread"].cost == 325
        assert ctrl.view["admin"]["cost"] == "$3.25"

        # Allow $0.00 cost
        ctrl.editCost()
        ctrl.key("0")
        ctrl.saveCost()
        assert ctrl.products["bread"].cost == 0
        assert ctrl.view["admin"]["cost"] == "$0.00"

        # Clear cost back to None
        ctrl.editCost()
        ctrl.clearCost()
        assert ctrl.products["bread"].cost is None
        assert ctrl.view["admin"]["cost"] == ""

        # Check reports setup and table with all cost columns enabled
        ctrl.till.put_product(replace(ctrl.products["bread"], cost=310, supplier="Valley Bakery"))
        sale = Sale(cash_step=5, tax=ctrl.till.tax, methods=ctrl.till.methods)
        sale.add(ctrl.products["bread"], 2000)
        sale.add(ctrl.products["coffee"], 1000)
        sale.pay_exact("Cash", sale.due)
        ctrl.till.complete("ui-sale", "Alex", sale)

        ctrl.go("reports")
        ctrl.reportGroup("supplier")
        for col in ("cogs", "gross_profit", "margin"):
            ctrl.reportColumn(col)
        ctrl.reportShow()
        r = ctrl.view["reports"]
        assert r["mode"] == "table"
        assert "COGS" in r["heads"] and "Gross profit" in r["heads"] and "Margin %" in r["heads"]
        assert "1 line has no unit cost" in r["notes"]

        # Verify no QML warnings or errors
        qml_errors = [m for m in messages if ".qml" in m]
        assert not qml_errors, qml_errors
        assert QRectF(0, 0, 1024, 768).contains(QRectF(0, 0, view.width(), view.height()))
    finally:
        view.close()
        qInstallMessageHandler(before)


# ----- what a refund does to cost -----


def refund(till: Till, number: int, quantities: list[int], restock: set[int] | None = None) -> None:
    quote = till.quotes(number, quantities, False)[0]
    till.refund(uuid4().hex, number, "Alex", "Returned", quote, frozenset(restock or ()), False)


def cogs(till: Till, reach: Reach = EVER) -> list[int | None]:
    return [entry.cogs for entry in ReportStore(till.store).entries(reach)]


def sell_weighed_cheese(till: Till) -> int:
    """A kilogram of cheese that cost $1.00, so that three part returns cannot each be a third of a cent short."""
    cheese = till.products["cheese"]
    till.put_product(replace(cheese, cost=100, stock=5000))
    sale = Sale(cash_step=5, tax=till.tax, methods=till.methods)
    sale.add_weighed(till.products["cheese"], 1000)
    return sell(till, "cheese-sale", sale)


def test_goods_not_put_back_keep_their_cost(till: Till) -> None:
    set_cost(till, "bread", 310)
    number = sell(till, "s", make_sale(till, "bread"))
    refund(till, number, [1000])  # "Put back in stock?" is off unless chosen
    assert cogs(till) == [310, 0]
    table = sales_table("product", ("net", "cogs", "gross_profit"), ReportStore(till.store).entries(EVER), Payments())
    assert table.total[1:] == (0, 310, -310)


def test_goods_put_back_take_their_cost_back_and_uncounted_goods_never_do(till: Till) -> None:
    set_cost(till, "bread", 310)  # counted
    set_cost(till, "coffee", 90)  # not counted: there is no stock for it to go back into
    number = sell(till, "s", make_sale(till, "bread", "coffee"))
    refund(till, number, [1000, 1000], {0, 1})
    assert cogs(till) == [310, 90, -310, 0]
    assert till.store.db.execute("SELECT restocked, cost_back FROM refund_line ORDER BY position").fetchall() == [
        (1, 310),
        (0, 0),
    ]
    # What was chosen at the time stands, however the product is counted afterwards.
    till.put_product(replace(till.products["coffee"], stock=0))
    till.put_product(replace(till.products["bread"], stock=None))
    assert cogs(till) == [310, 90, -310, 0]


def test_part_returns_of_a_weighed_line_leave_no_cent_behind(till: Till) -> None:
    number = sell_weighed_cheese(till)
    days = ["2026-03-10T12:00:00+00:00", "2026-03-11T12:00:00+00:00", "2026-03-12T12:00:00+00:00"]
    for at, quantity in zip(days, (333, 333, 334), strict=True):
        till.store.clock = lambda at=at: at
        refund(till, number, [quantity], {0})
    assert cogs(till) == [100, -33, -34, -33]
    assert sum(c for c in cogs(till) if c is not None) == 0
    # A period holding only the last return counts what came back in it, earlier returns allowed for.
    last = int(datetime.fromisoformat(days[2]).timestamp())
    where = Reach((last, last + 1))
    assert [e.cogs for e in ReportStore(till.store).entries(where) if e.quantity < 0] == [-33]


def test_only_the_part_put_back_takes_cost_back(till: Till) -> None:
    number = sell_weighed_cheese(till)
    refund(till, number, [333], {0})
    refund(till, number, [333])
    refund(till, number, [334], {0})
    assert cogs(till) == [100, -33, 0, -34]  # 0.667 kg came back: 67 cents, and 33 stay with the sale


def test_a_refund_of_a_line_without_cost_stays_unknown(till: Till) -> None:
    number = sell(till, "s", make_sale(till, "bread"))
    set_cost(till, "bread", 310)
    refund(till, number, [1000], {0})
    assert cogs(till) == [None, None]


def test_a_version_32_database_keeps_its_rows_and_reports_old_refunds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path, key = tmp_path / "till.db", bytes(range(32))
    with monkeypatch.context() as old:
        old.setattr(database, "MIGRATIONS", MIGRATIONS[:32])
        db = connect(path, key)
        with database.transaction(db):
            db.execute(
                "INSERT INTO product (key, name, price, category, counted) VALUES ('pie', 'Pie', 500, 'Food', 1)"
            )
            db.execute(
                "INSERT INTO sale (id, checkout, at, clerk, total, rounding, cash_step)"
                " VALUES (1, 'c1', '2026-03-11T12:00:00+00:00', 'Alex', 1000, 0, 5)"
            )
            db.execute(
                "INSERT INTO sale_line (sale_id, position, product_key, name, price, unit, quantity, net,"
                " typed_weight, tax_points, tax, tax_included, category)"
                " VALUES (1, 0, 'pie', 'Pie', 500, '', 2000, 1000, 0, 0, 0, 0, 'Food')"
            )
            for number in (1, 2):  # one pie went back into stock, the other was spoiled
                db.execute(
                    "INSERT INTO refund (id, request, sale_id, at, clerk, reason, money, money_paid, handover)"
                    " VALUES (?, ?, 1, '2026-03-12T12:00:00+00:00', 'Alex', 'Returned', 500, 500, '')",
                    (number, f"old-{number}"),
                )
                db.execute("INSERT INTO refund_line VALUES (?, 0, 1000, 500, 0)", (number,))
            db.execute(
                "INSERT INTO stock_movement (product_key, at, kind, quantity, sale_id)"
                " VALUES ('pie', '2026-03-12T12:00:00+00:00', 'returned', 1000, 1)"
            )
        tables = ("product", "sale", "sale_line", "refund", "refund_line", "stock_movement")
        before = {t: db.execute(f"SELECT * FROM {t}").fetchall() for t in tables}
        db.close()

    upgraded = connect(path, key)
    try:
        assert upgraded.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)
        for table, rows in before.items():
            after = upgraded.execute(f"SELECT * FROM {table}").fetchall()
            assert [row[: len(rows[0])] for row in after] == rows, table  # new columns are added at the end
            assert all(value in (None, "") for row in after for value in row[len(rows[0]) :]), table
        assert upgraded.execute("SELECT cost FROM product").fetchall() == [(None,)]
        assert upgraded.execute("SELECT cost FROM sale_line").fetchall() == [(None,)]
        assert upgraded.execute("SELECT restocked, cost_back FROM refund_line").fetchall() == [
            (None, None),
            (None, None),
        ]
        store = Store(upgraded)
        entries = ReportStore(store).entries(EVER)
        assert [(e.quantity, e.cogs) for e in entries] == [(2000, None), (-1000, None), (-1000, None)]
        assert sales_table("product", ("net", "cogs", "gross_profit", "margin"), entries, Payments()).rows == (
            ("Pie", 0, None, None, None),
        )
        # A refund row without the choice, against a line with a cost, reverses nothing.
        upgraded.execute("UPDATE sale_line SET cost = 200")
        assert [e.cogs for e in ReportStore(store).entries(EVER)] == [400, 0, 0]
    finally:
        upgraded.close()


# ----- audit, import and what others are told -----


def audit(till: Till) -> list[tuple[str, str]]:
    return till.store.db.execute("SELECT before, after FROM catalog_audit ORDER BY id").fetchall()


def test_a_save_that_changes_nothing_is_not_audited(till: Till) -> None:
    bread = till.products["bread"]
    till.put_product(bread, actor="Alex")
    assert audit(till) == []
    till.put_product(replace(bread, cost=310), actor="Alex")
    till.put_product(replace(bread, cost=310), actor="Alex")
    ((before, after),) = audit(till)
    assert (json.loads(before)["cost_cents"], json.loads(after)["cost_cents"]) == (None, 310)
    till.put_product(replace(bread, cost=0), actor="Alex")
    till.put_product(replace(bread, cost=None), actor="Alex")  # no cost is not a cost of nothing
    assert len(audit(till)) == 3


def test_shopify_costs_with_more_places_are_rounded_to_the_cent() -> None:
    header = "Handle,Title,Type,Variant SKU,Variant Price,Cost per item,Status\n"
    rows = "a,A,Food,a-1,7.50,3.255,active\nb,B,Food,b-1,7.50,3.2549,active\nc,C,Food,c-1,7.50,2,active\n"
    parsed = parse_csv_bytes((header + rows).encode())
    preset, mapping = auto_map_headers(parsed.headers)
    assert preset == "shopify"
    result = validate_import(parsed, mapping, {}, ())
    assert not result.errors
    assert [p.cost for p in result.new_products] == [326, 325, 200]

    bad = "d,D,Food,d-1,7.50,-3.255,active\ne,E,Food,e-1,7.50,3.2.5,active\n"
    parsed = parse_csv_bytes((header + bad).encode())
    result = validate_import(parsed, mapping, {}, ())
    assert [e.column for e in result.errors] == ["cost", "cost"]


def test_the_agent_connector_is_told_no_cost_or_margin(tmp_path: Path, till: Till) -> None:
    set_cost(till, "bread", 731)
    desk = AgentDesk(till, tmp_path / "agent")
    desk.enable()
    connector = Connector(desk.exchange.folder)
    rows = connector.list_products(False)
    assert rows

    def told() -> str:
        said = [path.read_text(errors="replace") for path in desk.exchange.folder.glob("**/*") if path.is_file()]
        assert said
        return "\n".join([*said, json.dumps(connector.list_products(False)), json.dumps(connector.list_proposals())])

    def assert_nothing_of_cost(text: str) -> None:
        assert not re.search(r"cost|cogs|margin|(?<![0-9a-f])731(?![0-9a-f])|7\.31", text, re.IGNORECASE), text

    assert_nothing_of_cost(told())
    connector.propose("change", "bread", "", {"price_cents": 800})
    desk.refresh()
    assert_nothing_of_cost(told())
    assert desk.decide(list(desk.proposals.values()), True, "Alex", bytes) == (1, [])
    desk.refresh()
    assert_nothing_of_cost(told())


def test_cost_is_shown_to_nobody_without_the_admin_passcode() -> None:
    ctrl = Controller()

    def assert_hidden() -> None:
        shown_now = json.dumps(ctrl.view, default=str)
        assert "7.31" not in shown_now and "Unit cost" not in shown_now

    try:
        ctrl.till.put_product(replace(ctrl.products["bread"], cost=731))
        ctrl.start("Alex")
        ctrl.category("Food")
        ctrl.tap("bread")
        assert_hidden()
        for screen in ("admin", "reports"):
            ctrl.go(screen)
            assert ctrl.view["lock"]
            assert_hidden()
            ctrl.go("sell")
        admin(ctrl)
        ctrl.pick("bread")
        assert "7.31" in json.dumps(ctrl.view, default=str)  # the admin is told
        ctrl.go("sell")
        assert_hidden()
        ctrl.go("pay")
        assert_hidden()
    finally:
        ctrl.close()
        ctrl.till.close()


def test_every_report_heading_stays_in_its_column_with_all_columns(
    qt_app: QGuiApplication, qt_messages: list[str]
) -> None:
    assert qt_app
    screen = ScreenHarness(messages=qt_messages, start_clerk="Alex")
    try:
        screen.app.till.put_product(replace(screen.app.products["bread"], cost=310))
        screen.app.tap("bread")
        screen.app.go("pay")
        screen.app.quickCash(0)
        screen.app.acceptCash()
        screen.app.newSale()
        screen.admin("reports")
        for column in COST_COLUMNS:
            screen.app.reportColumn(column)
        screen.app.reportShow()
        names = screen.app.view["reports"]["heads"][1:]
        assert len(names) == 10
        # ReportTable.qml gives ten columns 70 pixels each, after 300 for the name, with 6 between them.
        heads = {w.text: w for w in screen.words() if w.at.top() >= 112 and w.at.bottom() <= 154 and w.at.left() > 290}
        for number, name in enumerate(names):
            left = 8 + 300 + number * 70
            words = heads[name]
            assert not words.cut, name
            assert words.at.left() >= left - 0.5 and words.at.right() <= left + 64 + 0.5, (name, words.at)
        # Two words in a narrow column take two lines, not smaller type than one long word beside them.
        assert heads["Gross profit"].size >= heads["Discounts"].size, (heads["Gross profit"], heads["Discounts"])
        screen.view.grabWindow().save(os.environ.get("NAPOS_SHOT", os.devnull), "PNG")
    finally:
        screen.close(clear_source=True)
        screen.app.close()
        screen.app.till.close()
