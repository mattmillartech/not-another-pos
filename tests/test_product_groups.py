"""Tests for product parent group_name and size_label across DB migration, CSV, search, Sell, and Admin."""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtGui import QGuiApplication
from PySide6.QtQuick import QQuickView
from trial import wait_for_passcode
from ui_helpers import assert_no_text_overlap

from napos import demo
from napos.data import database
from napos.data.database import MIGRATIONS, connect
from napos.data.store import Store
from napos.domain.catalog_csv import (
    CANONICAL_HEADERS,
    auto_map_headers,
    export_catalog_csv,
    parse_csv_bytes,
    validate_import,
)
from napos.domain.money import ONE
from napos.domain.sale import Product, scanned
from napos.services.access import hash_passcode
from napos.services.catalog import filter_products
from napos.services.till import open_demo
from napos.ui.controller import Controller
from napos.ui.window import make_view


def _coffee_catalog() -> list[Product]:
    return [
        Product(
            "cof-s",
            "Coffee",
            275,
            "Drinks",
            stock=18 * ONE,
            barcode="9001",
            code="CS",
            group_name="Coffee",
            size_label="Small",
        ),
        Product(
            "cof-m",
            "Coffee",
            350,
            "Drinks",
            stock=12 * ONE,
            barcode="9002",
            code="CM",
            group_name="Coffee",
            size_label="Medium",
        ),
        Product(
            "cof-l",
            "Coffee",
            425,
            "Drinks",
            stock=5 * ONE,
            barcode="9003",
            code="CL",
            group_name="Coffee",
            size_label="Large",
        ),
        Product(
            "cof-xl",
            "Coffee",
            495,
            "Drinks",
            stock=0,
            barcode="9004",
            code="CXL",
            group_name="Coffee",
            size_label="Extra Large",
        ),
        Product("bread", "Bread loaf", 650, "Food", stock=8 * ONE, barcode="9010", code="BR"),
        Product(
            "honey-l",
            "Honey jar",
            1500,
            "Food",
            stock=4 * ONE,
            barcode="9020",
            code="HL",
            group_name="Honey jar",
            size_label="Large",
        ),
        Product(
            "honey-s",
            "Honey jar",
            900,
            "Food",
            stock=3 * ONE,
            hidden=True,
            barcode="9021",
            code="HS",
            group_name="Honey jar",
            size_label="Small",
        ),
    ]


def _controller(products: list[Product]) -> Controller:
    people = demo.people()
    for person in people:
        if person.admin:
            person.passcode = hash_passcode(demo.ADMIN_PASSCODE)
    till = open_demo(products, demo.TAX, demo.METHODS, people)
    app = Controller(till)
    app.start("Alex")
    return app


def test_migration_19_upgrades_v18_database_and_preserves_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "till.db"
    key = bytes(range(32))

    # Build a v18 database with a product, stock movement, and sale.
    with monkeypatch.context() as old:
        old.setattr(database, "MIGRATIONS", MIGRATIONS[:18])
        conn = connect(db_path, key)
        conn.execute(
            "INSERT INTO product (key, name, price, category, weighed, unit, counted, eligible, tax, hidden, tare, barcode, code)"
            " VALUES ('coffee', 'Coffee', 350, 'Drinks', 0, '', 1, '', '', 0, 0, '1234', 'CF')"
        )
        conn.execute(
            "INSERT INTO stock_movement (at, product_key, kind, quantity, sale_id, note)"
            " VALUES ('2026-03-14T10:00:00+00:00', 'coffee', 'received', 10000, NULL, 'opening')"
        )
        conn.execute(
            "INSERT INTO sale (id, checkout, at, clerk, total, rounding, discount, discount_label)"
            " VALUES (1, 'chk-1', '2026-03-14T10:05:00+00:00', 'Alex', 350, 0, 0, '')"
        )
        conn.execute(
            "INSERT INTO sale_line (sale_id, position, product_key, name, price, unit, quantity, net,"
            " typed_weight, eligible, tax_points, tax, tax_included, discount, discount_kind,"
            " discount_value, discount_cents, discount_label, gross_weight, tare_weight, tare_source, category)"
            " VALUES (1, 0, 'coffee', 'Coffee', 350, '', 1000, 350, 0, '', 0, 0, 0, 0, '', 0, 0, '', 0, 0, '', 'Drinks')"
        )
        conn.execute(
            "INSERT INTO stock_movement (at, product_key, kind, quantity, sale_id, note)"
            " VALUES ('2026-03-14T10:05:00+00:00', 'coffee', 'sold', -1000, 1, '')"
        )
        conn.close()

    upgraded = connect(db_path, key)
    try:
        assert upgraded.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)
        assert (tmp_path / f"till.db.before-{len(MIGRATIONS)}-from-18").exists()
        store = Store(upgraded)
        products = store.products()
        assert len(products) == 1
        assert products[0].key == "coffee"
        assert products[0].group_name == ""
        assert products[0].size_label == ""
        assert products[0].stock == 9 * ONE
        assert upgraded.execute("SELECT count(*) FROM sale").fetchone()[0] == 1

        # Persisting group_name and size_label works cleanly.
        store.put_product(
            Product(
                "coffee-m",
                "Coffee",
                350,
                "Drinks",
                stock=12 * ONE,
                group_name="Coffee",
                size_label="Medium",
            )
        )
        by_key = {p.key: p for p in store.products()}
        assert by_key["coffee-m"].group_name == "Coffee"
        assert by_key["coffee-m"].size_label == "Medium"
        assert by_key["coffee-m"].stock == 12 * ONE
    finally:
        upgraded.close()


def test_catalog_search_matches_group_name_and_size_label() -> None:
    catalog = _coffee_catalog()
    assert {p.key for p in filter_products(catalog, "coffee")} == {"cof-s", "cof-m", "cof-l", "cof-xl"}
    assert [p.key for p in filter_products(catalog, "extra large")] == ["cof-xl"]
    assert [p.key for p in filter_products(catalog, "9002")] == ["cof-m"]
    assert [p.key for p in filter_products(catalog, "CL")] == ["cof-l"]
    # Hidden variant is excluded from search.
    assert [p.key for p in filter_products(catalog, "honey")] == ["honey-l"]


def test_csv_round_trip_and_shopify_square_preserve_group_and_size() -> None:
    assert "group_name" in CANONICAL_HEADERS
    assert "size_label" in CANONICAL_HEADERS

    shopify_csv = (
        "Handle,Title,Type,Option1 Name,Option1 Value,Option2 Name,Option2 Value,Variant SKU,Variant Price,Status\n"
        "latte,Latte,Drinks,Size,Small,Milk,Oat,lat-s-oat,4.50,active\n"
        "latte,,,,Large,,Oat,lat-l-oat,5.50,\n"
    )
    parsed = parse_csv_bytes(shopify_csv.encode("utf-8"))
    preset, mapping = auto_map_headers(parsed.headers)
    assert preset == "shopify"
    res = validate_import(parsed, mapping, {}, ())
    assert not res.errors and len(res.new_products) == 2
    assert [(p.key, p.name, p.group_name, p.size_label) for p in res.new_products] == [
        ("lat-s-oat", "Latte", "Latte", "Small / Oat"),
        ("lat-l-oat", "Latte", "Latte", "Large / Oat"),
    ]

    # Export and re-import cleanly with zero changes.
    exported = export_catalog_csv(res.new_products)
    parsed2 = parse_csv_bytes(exported.encode("utf-8"))
    preset2, mapping2 = auto_map_headers(parsed2.headers)
    assert preset2 == "native"
    res2 = validate_import(parsed2, mapping2, {p.key: p for p in res.new_products}, ())
    assert not res2.errors and res2.unchanged_count == 2 and not res2.can_commit


def test_fifteen_grouped_items_fit_on_one_sell_grid_page() -> None:
    products = [
        Product(
            f"item-{i}-{size.lower()}",
            f"Item {i}",
            300 + idx * 100,
            "Food",
            group_name=f"Item {i}",
            size_label=size,
        )
        for i in range(1, 16)
        for idx, size in enumerate(("Small", "Medium", "Large"))
    ]
    app = _controller(products)
    view = app.view
    assert view["pages"] == 1
    assert len(view["tiles"]) == 15
    assert all(tile["price"] == "3 choices" and tile["grouped"] for tile in view["tiles"])


def test_sell_grouped_tile_size_picker_stock_and_single_variant_fallback() -> None:
    app = _controller(_coffee_catalog())
    tiles = {t["name"]: t for t in app.view["tiles"]}

    # 4 coffee sizes collapse into 1 tile that says how many there are.
    assert tiles["Coffee"]["price"] == "4 choices"
    assert tiles["Coffee"]["grouped"] is True
    # Flat product renders as a single-tap tile with price.
    assert tiles["Bread loaf"]["price"] == "$6.50"
    assert tiles["Bread loaf"]["grouped"] is False
    # Group with only 1 visible non-hidden variant renders as a single-tap tile with price.
    assert tiles["Honey jar (Large)"]["price"] == "$15.00"
    assert tiles["Honey jar (Large)"]["grouped"] is False

    # Tapping Coffee opens the inline size picker with all 4 sizes and stock counts.
    app.tap(tiles["Coffee"]["key"])
    sizes = app.view["sizes"]
    assert sizes["open"] is True
    assert sizes["group"] == "Coffee"
    assert [(o["label"], o["price"], o["left"]) for o in sizes["options"]] == [
        ("Small", "$2.75", "18 left"),
        ("Medium", "$3.50", "12 left"),
        ("Large", "$4.25", "5 left"),
        ("Extra Large", "$4.95", "0 left"),
    ]

    # Tapping Medium adds Coffee (Medium) to cart and returns to the product grid.
    app.chooseSize("cof-m")
    assert app.view["sizes"]["open"] is False
    assert app.view["cart"][0]["name"] == "Coffee (Medium)"
    assert app.view["cart"][0]["total"] == "$3.50"

    # Re-opening Coffee shows decremented stock count for Medium (11 left).
    app.tap(tiles["Coffee"]["key"])
    opts = {o["key"]: o for o in app.view["sizes"]["options"]}
    assert opts["cof-m"]["left"] == "11 left"

    # Tapping exhausted Extra Large (0 left) triggers stock confirmation.
    app.chooseSize("cof-xl")
    assert app.view["ask"] == "Coffee (Extra Large)"
    # Declining keeps the size picker open so cashier can pick another size.
    app.answer(False)
    assert app.view["ask"] == ""
    assert app.view["sizes"]["open"] is True
    assert len(app.sale.lines) == 1

    # Accepting Sell anyway adds Extra Large and returns to product grid.
    app.chooseSize("cof-xl")
    app.answer(True)
    assert app.view["sizes"]["open"] is False
    assert app.view["cart"][-1]["name"] == "Coffee (Extra Large)"


def test_size_picker_pages_when_more_than_eight_sizes() -> None:
    products = [
        Product(f"tea-{i}", "Tea", 200 + i * 25, "Drinks", group_name="Tea", size_label=f"Size {i}")
        for i in range(1, 11)
    ]
    app = _controller(products)
    app.tap(app.view["tiles"][0]["key"])
    assert app.view["sizes"]["open"] is True
    assert app.view["sizes"]["pages"] == 2
    assert len(app.view["sizes"]["options"]) == 8
    app.turnSizes(1)
    assert app.view["sizes"]["page"] == 1
    assert len(app.view["sizes"]["options"]) == 2
    assert [o["label"] for o in app.view["sizes"]["options"]] == ["Size 9", "Size 10"]
    app.closeSizes()
    assert app.view["sizes"]["open"] is False


def test_scanning_variant_barcode_or_short_code_bypasses_size_picker() -> None:
    catalog = _coffee_catalog()
    assert scanned(catalog, "9020") == catalog[5]
    assert scanned(catalog, "CM") == catalog[1]

    app = _controller(catalog)
    # Direct scan on main grid adds exact variant without opening size picker.
    app._on_scan("9002")
    assert app.view["sizes"]["open"] is False
    assert app.view["cart"][0]["name"] == "Coffee (Medium)"

    # Scan while size picker is open also adds exact variant directly and closes size picker.
    coffee_tile = next(t for t in app.view["tiles"] if t["name"] == "Coffee")
    app.tap(coffee_tile["key"])
    assert app.view["sizes"]["open"] is True
    app._on_scan("9020")
    assert app.view["sizes"]["open"] is False
    assert app.view["cart"][-1]["name"] == "Honey jar (Large)"


def test_admin_can_set_and_clear_group_and_size() -> None:
    app = _controller(_coffee_catalog())
    app.go("admin")
    for digit in demo.ADMIN_PASSCODE:
        app.lockKey(digit)
    app.lockOk()
    wait_for_passcode(app)
    assert app.view["screen"] == "admin"

    app.pick("bread")
    assert app.view["admin"]["groupName"] == ""
    assert app.view["admin"]["sizeLabel"] == ""

    app.openPicker("group")
    app.newChoice()
    for ch in "loaves":
        app.nameKey(ch)
    app.nameOk()
    assert app.products["bread"].group_name == "Loaves"
    assert app.view["admin"]["groupName"] == "Loaves"

    app.editSize()
    for ch in "large":
        app.nameKey(ch)
    app.nameOk()
    assert app.products["bread"].size_label == "Large"
    assert app.view["admin"]["sizeLabel"] == "Large"

    # No group is one tap; the label is cleared by deleting it.
    app.openPicker("group")
    app.choose("")
    assert app.products["bread"].group_name == ""

    app.editSize()
    for _ in range(10):
        app.nameBack()
    app.nameOk()
    assert app.products["bread"].size_label == ""


def test_size_picker_and_admin_group_controls_fit_without_overlap(qt_app: QGuiApplication) -> None:
    assert qt_app

    def check_no_overlap(view: QQuickView) -> None:
        assert_no_text_overlap(view, check_truncated=True)

    products = [
        *_coffee_catalog(),
        Product(
            "cheese",
            "Cheese",
            1899,
            "By weight",
            weighed=True,
            unit="kg",
            stock=5 * ONE,
            tare=25,
            group_name="Cheese",
            size_label="Wheel",
        ),
    ]
    app = _controller(products)
    view = make_view(app)
    view.show()
    try:
        # Open inline size picker with items in cart.
        app.tap("bread")
        coffee_tile = next(t for t in app.view["tiles"] if t["name"] == "Coffee")
        app.tap(coffee_tile["key"])
        check_no_overlap(view)

        # Open Admin screen on weighed + counted + grouped product (maximum detail rows).
        app.go("admin")
        for digit in demo.ADMIN_PASSCODE:
            app.lockKey(digit)
        app.lockOk()
        wait_for_passcode(app)
        app.pick("cheese")
        check_no_overlap(view)
    finally:
        view.close()


def test_sell_view_and_turn_page_index_groups_without_members_scans(monkeypatch: pytest.MonkeyPatch) -> None:
    products: list[Product] = [
        Product("lat-s", "Latte", 400, "Drinks", favourite=True, group_name="Latte", size_label="Oat Small"),
        Product("lat-m", "Latte", 450, "Drinks", favourite=True, group_name="latte", size_label="Oat Medium"),
        Product("lat-l", "Latte", 500, "Drinks", group_name="LATTE", size_label="Dairy Large"),
        Product("lat-h", "Latte", 550, "Drinks", hidden=True, group_name="Latte", size_label="Oat Secret"),
    ]
    for i in range(1, 18):
        products.extend(
            [
                Product(
                    f"g{i:02d}-a", f"Blend {i:02d}", 300, "Drinks", group_name=f"Blend {i:02d}", size_label="Small"
                ),
                Product(
                    f"g{i:02d}-b", f"Blend {i:02d}", 350, "Drinks", group_name=f"Blend {i:02d}", size_label="Large"
                ),
                Product(
                    f"g{i:02d}-h",
                    f"Blend {i:02d}",
                    400,
                    "Drinks",
                    hidden=True,
                    group_name=f"Blend {i:02d}",
                    size_label="Hidden",
                ),
            ]
        )

    app = _controller(products)
    calls = 0

    def forbid_members(group: str) -> list[Product]:
        nonlocal calls
        calls += 1
        raise AssertionError(f"Unexpected _members({group!r}) scan")

    monkeypatch.setattr(app, "_members", forbid_members)

    # Category browsing: page 1 and page 2
    app.category("Drinks")
    page1 = app.view
    assert page1["pages"] == 2
    assert len(page1["tiles"]) == 16
    assert page1["tiles"][0]["name"] == "Latte"
    assert page1["tiles"][0]["price"] == "3 choices"
    assert page1["tiles"][0]["grouped"] is True
    assert [t["name"] for t in page1["tiles"][1:4]] == ["Blend 01", "Blend 02", "Blend 03"]
    assert all(t["price"] == "2 choices" for t in page1["tiles"][1:])

    app.turnPage(1)
    page2 = app.view
    assert page2["page"] == 1
    assert [t["name"] for t in page2["tiles"]] == ["Blend 16", "Blend 17"]
    assert all(t["price"] == "2 choices" for t in page2["tiles"])

    # Favourites filtering: 2 of 3 visible Latte variants pinned -> tile still shows 3 choices
    app.category("Favourites")
    fav_tiles = app.view["tiles"]
    assert len(fav_tiles) == 1
    assert fav_tiles[0]["name"] == "Latte"
    assert fav_tiles[0]["price"] == "3 choices"
    assert fav_tiles[0]["grouped"] is True

    # Search filtering: matching 2 of 3 visible Latte variants -> tile still shows 3 choices
    app.category("Drinks")
    app.openSearch()
    for ch in "oat":
        app.nameKey(ch)
    app.nameOk()
    search_tiles = app.view["tiles"]
    assert len(search_tiles) == 1
    assert search_tiles[0]["name"] == "Latte"
    assert search_tiles[0]["price"] == "3 choices"
    assert search_tiles[0]["grouped"] is True

    assert calls == 0
