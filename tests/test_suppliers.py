"""The optional supplier of a product: kept with each sale, in reports, files and the agent connector."""

from __future__ import annotations

import csv
import io
from collections.abc import Iterator
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import pytest
from trial import wait_for_passcode

from napos import demo
from napos.agent.server import Connector
from napos.data import database
from napos.data.database import MIGRATIONS, connect
from napos.data.reports import Reach, ReportStore
from napos.data.store import Store
from napos.domain.catalog_csv import auto_map_headers, export_catalog_csv, parse_csv_bytes, validate_import
from napos.domain.sale import Product, Sale
from napos.services.access import hash_passcode
from napos.services.agent import AgentDesk
from napos.services.reports import ReportDesk
from napos.services.till import Till, open_demo
from napos.ui.controller import Controller

FARM = "Example Orchard Co"
DAIRY = "Sample Dairy"
EVER = Reach((0, 1 << 40))


@pytest.fixture
def till() -> Iterator[Till]:
    people = demo.people()
    people[-1].passcode = hash_passcode("1234")
    till = open_demo(demo.PRODUCTS, demo.TAX, demo.METHODS, people)
    yield till
    till.close()


def supply(till: Till, key: str, supplier: str) -> None:
    till.put_product(replace(till.products[key], supplier=supplier))


def basket(till: Till, *keys: str) -> Sale:
    sale = Sale(cash_step=5, tax=till.tax, methods=till.methods)
    for key in keys:
        sale.add(till.products[key])
    return sale


def sell(till: Till, name: str, sale: Sale) -> int:
    sale.pay_exact("Cash", sale.due)
    return till.complete(name, "Alex", sale)


def refund_first_line(till: Till, number: int, lines: int) -> None:
    quote = till.quotes(number, [1000] + [0] * (lines - 1), False)[0]
    till.refund("back", number, "Alex", "Changed their mind", quote, frozenset(), False)


def report(till: Till) -> ReportDesk:
    desk = ReportDesk(till, datetime.now, till.method_name)
    desk.choose_group("supplier")
    desk.show()
    return desk


def net_by_name(desk: ReportDesk) -> dict[str, int]:
    assert desk.table
    at = [column.title for column in desk.table.columns].index("Net")
    return {row[0]: row[at] for row in desk.table.rows}


def test_a_sale_keeps_the_supplier_it_was_made_with_and_refunds_come_off_it(till: Till) -> None:
    supply(till, "bread", FARM)
    supply(till, "cheese", DAIRY)
    number = sell(till, "one", basket(till, "bread", "cheese", "coffee"))
    supply(till, "bread", DAIRY)  # changed afterwards: the past stays as it was

    assert net_by_name(report(till)) == {FARM: 650, DAIRY: 1899, "No supplier": 275}

    refund_first_line(till, number, 3)
    desk = report(till)

    assert net_by_name(desk) == {FARM: 0, DAIRY: 1899, "No supplier": 275}
    assert desk.table and not desk.table.problem
    net = [column.title for column in desk.table.columns].index("Net")
    assert desk.table.total[net] == sum(row[net] for row in desk.table.rows)
    assert [entry.supplier for entry in ReportStore(till.store).entries(EVER)] == [FARM, DAIRY, "", FARM]


def test_supplier_totals_are_in_the_export_with_custom_amounts_apart(till: Till) -> None:
    supply(till, "bread", FARM)
    supply(till, "pie", FARM.upper())  # one supplier, however it was typed
    supply(till, "juice", "=1+1")
    sale = basket(till, "bread", "pie", "juice", "coffee")
    sale.add_custom(500, "Repair")
    sell(till, "one", sale)

    name, text = report(till).export()

    assert name.startswith("sales-by-supplier-")
    rows = list(csv.reader(io.StringIO(text)))
    net = rows[0].index("Net")
    found = {row[0].casefold(): row[net] for row in rows[1:] if len(row) > net}
    assert found[FARM.casefold()] == "23.00"
    assert found["'=1+1"] == "4.50"  # not a formula in a spreadsheet
    assert found["no supplier"] == "2.75"
    assert found["custom amounts"] == "5.00"
    assert found["total"] == "35.25"


def test_parked_and_unfinished_baskets_keep_the_supplier(till: Till) -> None:
    supply(till, "bread", FARM)
    till.park("Alex", basket(till, "bread"), "held")
    supply(till, "bread", DAIRY)
    assert till.store.parked_carts()[0].sale.lines[0].product.supplier == FARM

    part = basket(till, "bread", "coffee")
    part.pay_exact("Cash", 100)
    till.save_pending("part", "Alex", part)
    supply(till, "bread", "")
    [kept] = till.store.pending_checkouts()
    assert [line.product.supplier for line in kept.sale.lines] == [DAIRY, ""]


def test_a_supplier_changed_mid_sale_starts_a_new_line(till: Till) -> None:
    supply(till, "bread", FARM)
    sale = basket(till, "bread")
    supply(till, "bread", DAIRY)
    sale.add(till.products["bread"])
    assert [(line.product.supplier, line.quantity) for line in sale.lines] == [(FARM, 1000), (DAIRY, 1000)]


PRODUCTS = {
    "bread": Product("bread", "Bread loaf", 650, "Food", supplier=FARM),
    "juice": Product("juice", "Juice bottle", 450, "Drinks", supplier="=Formula Farm"),
    "tea": Product("tea", "Tea tin", 999, "Gifts"),
}


def check(text: str) -> tuple[list[Product], list[str]]:
    parsed = parse_csv_bytes(text.encode())
    _, mapping = auto_map_headers(parsed.headers)
    result = validate_import(parsed, mapping, PRODUCTS, ())
    assert not result.errors
    return list(result.commit_products), [row.detail for row in result.preview_rows]


def test_the_catalogue_file_carries_suppliers_both_ways() -> None:
    text = export_catalog_csv(PRODUCTS.values())
    assert text.splitlines()[0].endswith(",supplier")
    assert check(text)[0] == []  # nothing changes on the way back

    changed, details = check("key,name,price,supplier\ntea,Tea tin,9.99,  Sample   Dairy \n")
    assert [p.supplier for p in changed] == [DAIRY]
    assert details == [f"Update · supplier none -> {DAIRY}"]


def test_a_file_without_the_column_leaves_suppliers_alone() -> None:
    changed, details = check("key,name,price\nbread,Bread loaf,7.00\njuice,Juice bottle,4.50\n")
    assert [(p.key, p.supplier) for p in changed] == [("bread", FARM)]
    assert "supplier" not in " ".join(details)


def test_a_blank_supplier_cell_clears_it_and_the_preview_says_so() -> None:
    changed, details = check("key,name,price,supplier\nbread,Bread loaf,6.50,\n")
    assert [p.supplier for p in changed] == [""]
    assert details == [f"Update · supplier {FARM} -> none"]


def test_approving_an_agent_change_keeps_the_supplier(till: Till, tmp_path: Path) -> None:
    supply(till, "bread", FARM)
    desk = AgentDesk(till, tmp_path / "agent")
    desk.enable()
    connector = Connector(desk.exchange.folder)
    assert all("supplier" not in item for item in connector.list_products(False))
    proposal = connector.propose("change", "bread", "", {"price_cents": 700, "name": "Rye loaf"})["id"]
    desk.refresh()

    assert desk.decide([desk.proposals[proposal]], True, "Example admin", bytes) == (1, [])

    saved = till.store.products(["bread"])[0]
    assert (saved.price, saved.name, saved.supplier) == (700, "Rye loaf", FARM)


def test_the_schema_before_suppliers_upgrades_without_loss(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path, key = tmp_path / "till.db", bytes(range(32))
    columns = (
        "product_key, name, price, category, weighed, unit, eligible, tax, custom, quantity, typed_weight,"
        " tax_points, tax_included, discount_kind, discount_value, discount_label, tare_weight, tare_source,"
        " barcode, code, group_name, size_label"
    )
    values = "'coffee', 'Coffee', 350, 'Drinks', 0, '', '', '', 0, 1000, 0, 0, 0, '', 0, '', 0, '', '', '', '', ''"
    with monkeypatch.context() as old:
        old.setattr(database, "MIGRATIONS", MIGRATIONS[:28])
        db = connect(path, key)
        db.execute("INSERT INTO product (key, name, price, category) VALUES ('coffee', 'Coffee', 350, 'Drinks')")
        db.execute(
            "INSERT INTO sale (id, checkout, at, clerk, total, rounding)"
            " VALUES (1, 'sold', '2026-03-14T10:05:00+00:00', 'Alex', 700, 0)"
        )
        db.execute(
            "INSERT INTO sale_line (sale_id, position, product_key, name, price, unit, quantity, net,"
            " typed_weight, tax_points, tax, tax_included, category)"
            " VALUES (1, 0, 'coffee', 'Coffee', 350, '', 2000, 700, 0, 0, 0, 0, 'Drinks')"
        )
        db.execute(
            "INSERT INTO refund (id, request, sale_id, at, clerk, reason, money, money_paid, handover)"
            " VALUES (1, 'back', 1, '2026-03-14T11:00:00+00:00', 'Alex', 'Cold', 350, 350, '{}')"
        )
        db.execute("INSERT INTO refund_line VALUES (1, 0, 1000, 350, 0)")
        db.execute("INSERT INTO parked_cart (id, checkout, at, clerk) VALUES (1, 'held', '2026-03-14', 'Alex')")
        db.execute(f"INSERT INTO parked_line (parked_id, position, {columns}) VALUES (1, 0, {values})")
        db.execute("INSERT INTO pending_checkout VALUES ('part', '2026-03-14', 'Alex', NULL, 350, 0, 5, '', 0, 0)")
        db.execute(f"INSERT INTO pending_line (checkout, position, {columns}) VALUES ('part', 0, {values})")
        db.close()

    upgraded = connect(path, key)
    try:
        assert upgraded.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)
        assert (tmp_path / f"till.db.before-{len(MIGRATIONS)}-from-28").exists()
        store = Store(upgraded)
        assert [(p.key, p.price, p.supplier) for p in store.products()] == [("coffee", 350, "")]
        entries = ReportStore(store).entries(EVER)
        assert [(e.total, e.supplier) for e in entries] == [(700, ""), (-350, "")]
        assert [line.product.name for line in store.parked_carts()[0].sale.lines] == ["Coffee"]
        [pending] = store.pending_checkouts()
        assert [line.product.supplier for line in pending.sale.lines] == [""]
        store.put_product(replace(store.products()[0], supplier=FARM))
        assert store.products()[0].supplier == FARM
    finally:
        upgraded.close()


def preview(text: str) -> tuple[dict[str, str], list[str]]:
    parsed = parse_csv_bytes(text.encode())
    _, mapping = auto_map_headers(parsed.headers)
    result = validate_import(parsed, mapping, {}, ())
    return {p.key: p.supplier for p in result.commit_products}, [error.column for error in result.errors]


def test_shopify_variants_take_the_supplier_of_the_first_row() -> None:
    header = "Handle,Title,Option1 Value,Variant SKU,Variant Price"
    rows = ["mug,Mug,Small,mug-s,5.00", "mug,,Large,mug-l,7.00", "mug,,Huge,mug-h,9.00"]

    found, errors = preview("\n".join([f"{header},supplier", f"{rows[0]},{FARM}", f"{rows[1]},", f"{rows[2]},{DAIRY}"]))
    assert not errors
    assert found == {"mug-s": FARM, "mug-l": FARM, "mug-h": DAIRY}

    # The same when another column was matched by hand.
    parsed = parse_csv_bytes("\n".join([f"{header},Vendor", f"{rows[0]},{FARM}", f"{rows[1]},"]).encode())
    preset, mapping = auto_map_headers(parsed.headers)
    result = validate_import(parsed, {**mapping, "supplier": "Vendor"}, {}, (), source=preset)
    assert [p.supplier for p in result.commit_products] == [FARM, FARM]


@pytest.mark.parametrize("name", ["No supplier", "  no   SUPPLIER ", "Custom Amounts", "x" * 41])
def test_a_file_cannot_give_a_supplier_the_screen_would_refuse(name: str) -> None:
    assert preview(f"key,name,price,supplier\ntea,Tea tin,9.99,{name}\n") == ({}, ["supplier"])


def test_a_file_takes_a_supplier_as_long_as_can_be_typed() -> None:
    assert preview(f"key,name,price,supplier\ntea,Tea tin,9.99,{'x' * 40}\n") == ({"tea": "x" * 40}, [])


def type_supplier(app: Controller, key: str, name: str) -> None:
    app.pick(key)
    app.editSupplier()
    app.nameClear()
    for letter in name:
        app.nameKey(letter)
    app.nameOk()


def test_the_product_screen_corrects_capitals_and_refuses_the_report_rows(till: Till) -> None:
    supply(till, "bread", "sample dairy")
    supply(till, "pie", "sample dairy")
    app = Controller(till)
    app.start("Alex")
    app.go("admin")
    for digit in "1234":
        app.lockKey(digit)
    app.lockOk()
    wait_for_passcode(app)

    type_supplier(app, "bread", DAIRY)  # only the capitals differ from its own: taken as typed
    assert app.products["bread"].supplier == DAIRY
    type_supplier(app, "coffee", DAIRY.upper())  # new to this product: spelled as one already used
    assert app.products["coffee"].supplier in (DAIRY, "sample dairy")

    for reserved in ("no supplier", "Custom amounts"):
        type_supplier(app, "tea", reserved)
        assert "Reports use" in app.view["naming"]["message"]
        assert app.products["tea"].supplier == ""
        app.nameCancel()


def test_a_row_is_named_as_its_latest_sale_has_it_not_as_a_refund_does(till: Till) -> None:
    supply(till, "bread", "sample dairy")
    number = sell(till, "one", basket(till, "bread"))
    supply(till, "bread", DAIRY)
    till.put_product(replace(till.products["bread"], name="Rye loaf"))
    sell(till, "two", basket(till, "bread"))
    refund_first_line(till, number, 1)

    assert net_by_name(report(till)) == {DAIRY: 650}
    desk = report(till)
    desk.change()
    desk.choose_group("product")
    desk.show()
    assert net_by_name(desk) == {"Rye loaf": 650}


def _open_admin(till: Till) -> Controller:
    app = Controller(till)
    app.start("Alex")
    app.go("admin")
    for digit in "1234":
        app.lockKey(digit)
    app.lockOk()
    wait_for_passcode(app)
    return app


def test_filter_products_only_matches_supplier_when_opted_in(till: Till) -> None:
    from napos.services.catalog import filter_products

    supply(till, "bread", FARM)
    products = list(till.products.values())

    assert filter_products(products, "orchard") == []
    assert [p.key for p in filter_products(products, "orchard", include_supplier=True)] == ["bread"]

    app = _open_admin(till)
    app.go("sell")
    app._search_for("orchard")
    assert app._shown() == []

    app.go("admin")
    for digit in "1234":
        app.lockKey(digit)
    app.lockOk()
    wait_for_passcode(app)
    app.openAdminSearch()
    for ch in "orchard":
        app.nameKey(ch)
    app.nameOk()
    assert [row["key"] for row in app.view["admin"]["list"]] == ["bread"]


def test_known_suppliers_merges_catalog_and_active_stock_payees_case_insensitively(till: Till) -> None:
    from napos.domain.payouts import Payee, PayeeKind
    from napos.services.payouts import PayoutService

    supply(till, "bread", "example honey")
    supply(till, "coffee", DAIRY)
    service = PayoutService(till, till.cash_step)
    suppliers_kind = service.put_kind(PayeeKind(0, "Suppliers", brings_stock=True))
    workers_kind = service.put_kind(PayeeKind(0, "Pickers", brings_stock=False))
    inactive_kind = service.put_kind(PayeeKind(0, "Old suppliers", brings_stock=True, active=False))
    service.put_payee(Payee(0, suppliers_kind, "Example Honey", active=True))  # duplicate casing of catalog
    service.put_payee(Payee(0, suppliers_kind, "Made-up Preserves", active=True))
    service.put_payee(Payee(0, suppliers_kind, "Inactive Farm", active=False))
    service.put_payee(Payee(0, workers_kind, "Pat Picker", active=True))
    service.put_payee(Payee(0, inactive_kind, "Closed Co-op", active=True))

    app = _open_admin(till)
    assert app._known_suppliers() == ["example honey", DAIRY, "Made-up Preserves"]


def test_inline_supplier_picker_assigns_clears_paginates_and_handles_errors(
    till: Till, monkeypatch: pytest.MonkeyPatch
) -> None:
    from napos.services.till import SaveFailed
    from napos.ui.paying_out import demo_payees

    demo_payees(till)
    # Add enough catalog suppliers to require 2 picker pages (> 8 suppliers).
    keys = list(till.products)
    for i in range(8):
        supply(till, keys[i], f"Supplier {i + 1}")

    app = _open_admin(till)
    app.pick("tea")
    app.openSupplierPicker()
    admin_view = app.view["admin"]
    assert admin_view["pickingSupplier"] is True
    assert admin_view["supplierPages"] == 2
    assert len(admin_view["supplierChoices"]) == 8

    # Paginate to page 2 and pick a Payouts supplier in one tap without keyboard
    app.turnSupplierPicker(1)
    assert app.view["admin"]["supplierPage"] == 1
    page2_names = [row["name"] for row in app.view["admin"]["supplierChoices"]]
    assert "Example Honey" in page2_names
    app.pickSupplier("Example Honey")
    assert app.products["tea"].supplier == "Example Honey"
    assert app.view["admin"]["pickingSupplier"] is False
    assert app.view["naming"] == {}

    # Clear supplier via No supplier
    app.openSupplierPicker()
    app.pickSupplier("")
    assert app.products["tea"].supplier == ""
    assert app.view["admin"]["pickingSupplier"] is False

    # New supplier from picker matches existing Payouts capitalization and rejects reserved names
    app.openSupplierPicker()
    app.editSupplier()
    app.nameClear()
    for ch in "  made-up   preserves ":
        app.nameKey(ch)
    app.nameOk()
    assert app.products["tea"].supplier == "Made-up Preserves"
    assert app.view["admin"]["pickingSupplier"] is False

    # Surface SaveFailed in Admin error banner
    def fail_put(_product: Product) -> None:
        raise SaveFailed("disk full")

    monkeypatch.setattr(till, "put_product", fail_put)
    app.openSupplierPicker()
    app.pickSupplier("Example Honey")
    assert "disk full" in app.view["message"]
    assert app.view["admin"]["pickingSupplier"] is True
    app.closeSupplierPicker()
    assert app.view["admin"]["pickingSupplier"] is False


def test_admin_supplier_filter_cycles_combines_and_resets(till: Till) -> None:
    from napos.ui.paying_out import demo_payees

    demo_payees(till)
    supply(till, "bread", "Example Honey")
    supply(till, "coffee", "Made-up Preserves")

    app = _open_admin(till)
    assert app.view["admin"]["supplierFilter"] == ""
    assert app.view["admin"]["supplierFilterText"] == "All suppliers"
    assert app.view["admin"]["filtered"] is False

    # First tap: No supplier
    app.cycleAdminSupplier()
    assert app.view["admin"]["supplierFilter"] == "No supplier"
    assert app.view["admin"]["filtered"] is True
    unassigned_keys = {p.key for p in app._admin_products()}
    assert "bread" not in unassigned_keys and "coffee" not in unassigned_keys and "tea" in unassigned_keys

    # Second tap: Example Honey
    app.cycleAdminSupplier()
    assert app.view["admin"]["supplierFilter"] == "Example Honey"
    assert [p.key for p in app._admin_products()] == ["bread"]

    # Combine with category filter (Drinks -> empty)
    while app.view["admin"]["categoryFilter"] != "Drinks":
        app.cycleAdminCategory()
    assert app.view["admin"]["list"] == []

    # Clear resets search, category, and supplier filters together
    app.clearAdminFilters()
    assert app.view["admin"]["supplierFilter"] == ""
    assert app.view["admin"]["categoryFilter"] == ""
    assert app.view["admin"]["search"] == ""
    assert app.view["admin"]["filtered"] is False


def test_bulk_supplier_assignment_by_category_and_product(till: Till, monkeypatch: pytest.MonkeyPatch) -> None:
    from napos.services.till import SaveFailed
    from napos.ui.paying_out import demo_payees

    demo_payees(till)
    app = _open_admin(till)
    app.pick("bread")
    app.openSupplierPicker()
    app.openBulkSupplier()

    view = app.view["admin"]
    assert view["bulkSupplier"] is True
    assert view["bulkTarget"] == "Example Honey"
    assert view["bulkProdPages"] > 1

    # Assign a full category in one tap
    app.bulkAssignCategory("Drinks")
    drinks = [p for p in app.products.values() if p.category == "Drinks"]
    assert drinks and all(p.supplier == "Example Honey" for p in drinks)
    drinks_row = next(c for c in app.view["admin"]["bulkCategories"] if c["name"] == "Drinks")
    assert drinks_row["assigned"] == len(drinks) and drinks_row["all"] is True

    # Tapping the fully-assigned category again clears all products in that category
    app.bulkAssignCategory("Drinks")
    assert all(p.supplier == "" for p in app.products.values() if p.category == "Drinks")

    # Toggle individual products across pages
    page0_key = app.view["admin"]["bulkProducts"][0]["key"]
    app.bulkToggleProduct(page0_key)
    assert app.products[page0_key].supplier == "Example Honey"
    app.bulkToggleProduct(page0_key)
    assert app.products[page0_key].supplier == ""

    app.turnBulkProducts(1)
    assert app.view["admin"]["bulkProdPage"] == 1
    page1_key = app.view["admin"]["bulkProducts"][0]["key"]
    app.bulkToggleProduct(page1_key)
    assert app.products[page1_key].supplier == "Example Honey"

    # Switch to a brand-new supplier via New inside bulk panel
    app.editSupplier()
    app.nameOk()  # blank rejected
    assert "Type a supplier name" in app.view["naming"]["message"]
    for ch in "No supplier":
        app.nameKey(ch)
    app.nameOk()  # reserved rejected
    assert "Reports use" in app.view["naming"]["message"]
    app.nameClear()
    for ch in "Fresh Apiaries":
        app.nameKey(ch)
    app.nameOk()
    assert app.view["admin"]["bulkTarget"] == "Fresh Apiaries"
    assert app.view["admin"]["bulkSupplierPages"] == 2
    app.bulkToggleProduct(page1_key)
    assert app.products[page1_key].supplier == "Fresh Apiaries"

    # Switch to No supplier target to clear a category
    app.selectBulkSupplier("")
    assert app.view["admin"]["bulkTarget"] == ""
    app.bulkToggleProduct(page1_key)
    assert app.products[page1_key].supplier == ""

    # Surface SaveFailed on bulk write
    app.selectBulkSupplier("Example Honey")

    def fail_put(_product: Product) -> None:
        raise SaveFailed("storage locked")

    monkeypatch.setattr(till, "put_product", fail_put)
    app.bulkToggleProduct(page1_key)
    assert "storage locked" in app.view["message"]

    app.closeBulkSupplier()
    assert app.view["admin"]["bulkSupplier"] is False
