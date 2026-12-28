"""Optional product unit cost: snapshots, COGS, gross profit, gross margin %, CSV presets, and UI."""

from __future__ import annotations

import csv
import io
import os
from collections.abc import Iterator
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path

import pytest
from sqlcipher3 import dbapi2 as sqlcipher  # type: ignore[import-untyped]

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_BACKEND", "software")

from PySide6.QtCore import QRectF, qInstallMessageHandler
from PySide6.QtGui import QGuiApplication
from trial import wait_for_passcode

from napos import demo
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


def test_migration_33_adds_nullable_non_negative_cost_columns(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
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

    # Partial refund of 1 bread (not restocked, default) and 0.25 kg cheese (restocked).
    quote = till.quotes(number, [1000, 250, 0, 0], False)[0]
    till.refund("ref-1", number, "Alex", "Returned", quote, frozenset({1}), False)

    entries = ReportStore(till.store).entries(EVER)
    # 4 sold + 2 returned: non-restocked bread keeps its cost (0 reversed); restocked cheese reverses 300.
    assert [(e.key, e.quantity, e.cogs) for e in entries] == [
        ("bread", 3000, 960),
        ("cheese", 750, 900),
        ("coffee", 1000, None),
        ("", 1000, None),
        ("bread", -1000, 0),
        ("cheese", -250, -300),
    ]


def test_non_restocked_refund_keeps_cost_and_partial_weighed_restocked_refunds_leave_zero_cost(till: Till) -> None:
    set_cost(till, "bread", 200)
    set_cost(till, "cheese", 100)  # $1.00/kg -> 0.334 + 0.334 + 0.332 kg would lose 1c without cumulative tracking

    # Spoiled return (default restock=frozenset()): cost is NOT taken back, so gross profit reflects the loss.
    s1 = Sale(cash_step=5, tax=till.tax, methods=till.methods)
    s1.add(till.products["bread"], 1000)
    n1 = sell(till, "spoiled-sale", s1)
    q1 = till.quotes(n1, [1000], False)[0]
    till.refund("spoiled-ref", n1, "Alex", "Spoiled", q1, frozenset(), False)

    entries1 = ReportStore(till.store).entries(EVER)
    t1 = sales_table("product", ("net", "cogs", "gross_profit", "margin"), entries1, Payments())
    assert t1.rows[0][1:] == (0, 200, -200, None)

    # Partial weighed refunds that are all restocked must reverse every cent of COGS with zero rounding drift.
    s2 = Sale(cash_step=5, tax=till.tax, methods=till.methods)
    s2.add_weighed(till.products["cheese"], 1000)  # 1.000 kg -> sold COGS = 100
    n2 = sell(till, "weighed-sale", s2)
    for idx, qty in enumerate((334, 334, 332)):
        q = till.quotes(n2, [qty], False)[0]
        till.refund(f"weighed-ref-{idx}", n2, "Alex", "Back", q, frozenset({0}), False)

    cheese_entries = [e for e in ReportStore(till.store).entries(EVER) if e.key == "cheese"]
    assert [e.cogs for e in cheese_entries] == [100, -33, -34, -33]
    assert sum(e.cogs or 0 for e in cheese_entries) == 0

    # Mixed partial weighed refunds: 0.500 kg spoiled (not restocked) + 0.500 kg restocked on $1.01/kg.
    set_cost(till, "cheese", 101)
    s3 = Sale(cash_step=5, tax=till.tax, methods=till.methods)
    s3.add_weighed(till.products["cheese"], 1000)  # sold COGS = 101
    n3 = sell(till, "mixed-sale", s3)
    q_spoiled = till.quotes(n3, [500], False)[0]
    till.refund("mixed-ref-spoiled", n3, "Alex", "Damaged", q_spoiled, frozenset(), False)
    q_restock = till.quotes(n3, [500], False)[0]
    till.refund("mixed-ref-restock", n3, "Alex", "Good", q_restock, frozenset({0}), False)

    mixed_cogs = [
        cogs
        for (cogs,) in till.store.db.execute(
            "SELECT l.cogs_back FROM refund r JOIN refund_line l ON l.refund_id = r.id"
            " WHERE r.sale_id = ? ORDER BY r.id",
            (n3,),
        )
    ]
    assert mixed_cogs == [0, 51]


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

    # Fully refunded costed sale (restocked): net 0, cogs 0, gross profit 0, margin None (no division by zero)
    refunded_entries = [
        sold(day, "Alex", "p1", "Item", "Food", "", False, 1000, 500, 500, 0, 0, False, "", 200),
        returned(day, "Alex", "p1", "Item", "Food", "", False, 1000, 500, 0, "", 200, restocked=True),
    ]
    ref_table = sales_table("product", ("net", "cogs", "gross_profit", "margin"), refunded_entries, Payments())
    assert ref_table.rows[0][1:] == (0, 0, 0, None)

    # Fully refunded costed sale (not restocked, default): net 0, cogs 200, gross profit -200, margin None
    spoiled_entries = [
        sold(day, "Alex", "p1", "Item", "Food", "", False, 1000, 500, 500, 0, 0, False, "", 200),
        returned(day, "Alex", "p1", "Item", "Food", "", False, 1000, 500, 0, "", 200),
    ]
    spoiled_table = sales_table("product", ("net", "cogs", "gross_profit", "margin"), spoiled_entries, Payments())
    assert spoiled_table.rows[0][1:] == (0, 200, -200, None)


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
        "wholesale,Bulk Tea,Drinks,tea-1,6.00,1.234,8,active\n"
        "wholesale-up,Bulk Spice,Food,spc-1,6.00,1.235,8,active\n"
    )
    parsed = parse_csv_bytes(shopify_csv.encode())
    preset, mapping = auto_map_headers(parsed.headers)
    assert preset == "shopify"
    assert mapping["cost"] == "Cost per item"
    res = validate_import(parsed, mapping, {}, ())
    assert not res.errors
    costs = {p.key: p.cost for p in res.new_products}
    assert costs == {"sd-1": 325, "samp-1": 0, "mys-1": None, "tea-1": 123, "spc-1": 124}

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

    bad_csv = "key,name,price,cost\nbad1,Neg,5.00,-1.00\nbad2,Text,5.00,abc\n"
    bad_parsed = parse_csv_bytes(bad_csv.encode())
    _, bad_mapping = auto_map_headers(bad_parsed.headers)
    bad_res = validate_import(bad_parsed, bad_mapping, {}, ())
    assert not bad_res.can_commit
    assert [e.column for e in bad_res.errors] == ["cost", "cost"]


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

        # Saving unchanged cost or clearing unset cost does not write bogus catalog_audit rows.
        ctrl.editCost()
        ctrl.clearCost()
        assert ctrl.till.store.db.execute("SELECT count(*) FROM catalog_audit").fetchone()[0] == 0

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
