"""Bulk product selection and atomic batch editing in Admin Products."""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest
from ui_helpers import ScreenHarness

from napos.data.database import connect
from napos.data.store import Store
from napos.domain.sale import Product
from napos.domain.tax import NO_TAX, TaxRate, TaxSettings
from napos.services.till import Till


def _make_till(tmp_path: Path) -> Till:
    store = Store(connect(tmp_path / "till.db", key=b"\x01" * 32))
    store.put_tax_settings(
        TaxSettings(
            enabled=True,
            included=False,
            rates=(TaxRate("std", "Standard", 1000), TaxRate("red", "Reduced", 500)),
            default="std",
        )
    )
    till = Till(store)
    for prod in (
        Product("bread", "Bread loaf", 650, "Bakery", supplier="Old Mill"),
        Product("cookie", "Cookie", 175, "Bakery", supplier="Old Mill"),
        Product("coffee", "Coffee", 275, "Drinks", supplier="Roasters"),
        Product("lemonade", "Lemonade", 350, "Drinks", supplier="Citrus Co"),
        Product("sandwich", "Sandwich", 825, "Food"),
    ):
        till.put_product(prod)
    return till


def test_bulk_update_products_atomic_fields_audit_and_revisions(tmp_path: Path) -> None:
    till = _make_till(tmp_path)
    rev_before = {k: till.catalog_revisions.get(k) for k in ("bread", "cookie", "coffee")}

    updated = till.bulk_update_products(
        ["bread", "cookie"],
        category="Pastries",
        tax="red",
        supplier="Valley Mill",
        hidden=True,
        price_percent=10,
        actor="Admin",
    )

    assert updated == 2
    assert till.products["bread"].category == "Pastries"
    assert till.products["bread"].tax == "red"
    assert till.products["bread"].supplier == "Valley Mill"
    assert till.products["bread"].hidden is True
    assert till.products["bread"].price == 715  # 650 * 1.10 = 715
    assert till.products["cookie"].price == 193  # 175 * 1.10 = 192.5 -> 193 (ROUND_HALF_UP)

    # Unselected product untouched
    assert till.products["coffee"].category == "Drinks"
    assert till.products["coffee"].price == 275
    assert till.catalog_revisions.get("coffee") == rev_before["coffee"]
    assert till.catalog_revisions["bread"] != rev_before["bread"]
    assert till.catalog_revisions["cookie"] != rev_before["cookie"]

    # Audit rows recorded for both changed products
    rows = till.store.db.execute("SELECT actor, product_key, before, after FROM catalog_audit ORDER BY id").fetchall()
    assert len(rows) == 2
    assert {row[1] for row in rows} == {"bread", "cookie"}
    for actor, _, before_json, after_json in rows:
        assert actor == "Admin"
        assert json.loads(before_json)["hidden"] is False
        assert json.loads(after_json)["hidden"] is True
        assert json.loads(after_json)["category"] == "Pastries"


def test_bulk_update_products_rejects_invalid_price_without_partial_writes(tmp_path: Path) -> None:
    till = _make_till(tmp_path)
    before_prices = {k: p.price for k, p in till.products.items()}
    before_cats = {k: p.category for k, p in till.products.items()}

    # Fixed delta -$2.00 drops Cookie ($1.75) below $0.00 -> must fail atomically
    with pytest.raises(ValueError, match="must stay above \\$0\\.00"):
        till.bulk_update_products(
            ["bread", "cookie"],
            category="Sale",
            price_delta_cents=-200,
            actor="Admin",
        )

    # Percent drop -100% drops every item to $0.00 -> must fail atomically
    with pytest.raises(ValueError, match="must stay above \\$0\\.00"):
        till.bulk_update_products(
            ["bread", "cookie"],
            price_percent=-100,
            actor="Admin",
        )

    # Reload directly from SQLite to confirm zero partial writes
    persisted = {p.key: p for p in till.store.products()}
    assert {k: p.price for k, p in persisted.items()} == before_prices
    assert {k: p.category for k, p in persisted.items()} == before_cats
    assert till.store.db.execute("SELECT count(*) FROM catalog_audit").fetchone()[0] == 0


def test_bulk_update_products_validates_tax_supplier_and_category(tmp_path: Path) -> None:
    till = _make_till(tmp_path)

    with pytest.raises(ValueError, match="tax rate"):
        till.bulk_update_products(["bread"], tax="bogus")

    with pytest.raises(ValueError, match="Reports use"):
        till.bulk_update_products(["bread"], supplier="No supplier")

    with pytest.raises(ValueError, match="Favourites"):
        till.bulk_update_products(["bread"], category="Favourites")

    with pytest.raises(ValueError, match="either a percentage or a fixed"):
        till.bulk_update_products(["bread"], price_percent=10, price_delta_cents=50)

    # Clearing supplier to "" and setting NO_TAX both work
    updated = till.bulk_update_products(["bread"], tax=NO_TAX, supplier="")
    assert updated == 1
    assert till.products["bread"].tax == NO_TAX
    assert till.products["bread"].supplier == ""


def test_store_bulk_update_products_rolls_back_on_error(tmp_path: Path) -> None:
    till = _make_till(tmp_path)
    good = replace(till.products["bread"], price=999)
    bad = replace(till.products["cookie"], tax="nonexistent_rate")

    with pytest.raises(ValueError, match="no tax rate"):
        till.store.bulk_update_products([good, bad], actor="Admin")

    persisted = {p.key: p for p in till.store.products()}
    assert persisted["bread"].price == 650
    assert persisted["cookie"].tax == ""
    assert till.store.db.execute("SELECT count(*) FROM catalog_audit").fetchone()[0] == 0


@pytest.fixture
def shop(qt_app: QGuiApplication, qt_messages: list[str]) -> Iterator[ScreenHarness]:
    assert qt_app
    harness = ScreenHarness(messages=qt_messages, start_clerk="Alex")
    harness.app.till.set_tax(
        TaxSettings(
            enabled=True,
            included=False,
            rates=(TaxRate("std", "Standard", 1000), TaxRate("red", "Reduced", 500)),
            default="std",
        )
    )
    yield harness
    harness.close()
    assert not [message for message in qt_messages if ".qml" in message]


def test_filtered_select_visible_and_confirmation_flow(shop: ScreenHarness) -> None:
    app = shop.app
    # Add an item to the active basket first to verify existing line prices stay intact.
    app.tap("coffee")
    basket_price_before = app.sale.lines[0].product.price

    shop.admin("admin")
    app.toggleBulkMode()
    assert not app._admin_scan_active()
    assert app.view["admin"]["bulkMode"] is True

    # Filter by category and use Select visible
    target_category = app.products["coffee"].category
    app.openPicker("filter_category")
    app.choose(target_category)
    app.selectVisibleBulk()

    expected_keys = {p.key for p in app.products.values() if p.category.casefold() == target_category.casefold()}
    assert app.view["admin"]["bulkCount"] == len(expected_keys)
    assert app.view["admin"]["bulkMode"] is True

    # Stage category, tax, supplier, visibility, and +10% price
    app.openPicker("bulk_category")
    app.choose("Bakery")
    app.cycleBulkTax()  # Default ("")
    app.cycleBulkTax()  # None (NO_TAX)
    app.openPicker("bulk_supplier")
    app.newChoice()
    for ch in "Valley Mill":
        app.nameKey(ch)
    app.nameOk()
    app.setBulkVisibility("hide")
    app.editBulkPrice("percent", 5)
    app.editBulkPrice("percent", 5)

    admin_view = app.view["admin"]
    assert admin_view["bulkCategoryLabel"] == "Bakery"
    assert admin_view["bulkTaxLabel"] == "none"
    assert admin_view["bulkSupplierLabel"] == "Valley Mill"
    assert admin_view["bulkVisibility"] == "hide"
    assert admin_view["bulkPriceText"] == "+10%"
    assert admin_view["canReviewBulk"] is True
    assert admin_view["bulkConfirming"] is False

    # Review -> Cancel keeps staged edits -> Review -> Apply commits atomically
    app.reviewBulkEdit()
    assert app.view["admin"]["bulkConfirming"] is True
    app.cancelBulkEdit()
    assert app.view["admin"]["bulkConfirming"] is False
    assert app.view["admin"]["bulkPriceText"] == "+10%"

    coffee_price_before = app.products["coffee"].price
    app.applyBulkEdit()
    assert app.view["admin"]["bulkMode"] is True
    assert app.products["coffee"].price == coffee_price_before
    app.reviewBulkEdit()
    app.applyBulkEdit()

    assert app.view["admin"]["bulkMode"] is False
    assert app.products["coffee"].category == "Bakery"
    assert app.products["coffee"].tax == NO_TAX
    assert app.products["coffee"].supplier == "Valley Mill"
    assert app.products["coffee"].hidden is True
    assert app.products["coffee"].price == (coffee_price_before * 110 + 50) // 100

    # Existing basket line price is preserved
    assert app.sale.lines[0].product.price == basket_price_before


def test_bulk_edit_rejects_zero_price_in_review(shop: ScreenHarness) -> None:
    app = shop.app
    shop.admin("admin")
    app.toggleBulkMode()
    app.toggleBulkProduct("coffee")
    app.editBulkPrice("set_fixed", -app.products["coffee"].price)
    app.reviewBulkEdit()
    assert app.view["admin"]["bulkConfirming"] is False
    assert "must stay above $0.00" in app.view["message"]


def test_bulk_mode_clears_on_back_switch_screen_and_idle(shop: ScreenHarness) -> None:
    app = shop.app
    shop.admin("admin")

    # 1. Back button exits bulk mode and clears staged edits
    app.toggleBulkMode()
    app.toggleBulkProduct("coffee")
    app.setBulkVisibility("hide")
    QTest.qWait(500)
    shop.tap("\u2039 Products")
    assert app.view["admin"]["bulkMode"] is False
    assert app.view["admin"]["bulkCount"] == 0
    assert app.view["admin"]["bulkVisibility"] == "unchanged"

    # 2. Switching screens clears bulk mode
    app.toggleBulkMode()
    app.toggleBulkProduct("coffee")
    app.editBulkPrice("percent", 5)
    app.go("admin_home")
    app.go("admin")
    assert app.view["admin"]["bulkMode"] is False
    assert app.view["admin"]["bulkCount"] == 0
    assert app.view["admin"]["bulkPriceMode"] == "none"

    # 3. Locking admin on inactivity clears bulk mode
    app.toggleBulkMode()
    app.toggleBulkProduct("coffee")
    app.setBulkVisibility("hide")
    app.idle()
    assert app.view["screen"] == "locked"
    shop.enter()
    assert app.view["admin"]["bulkMode"] is False
    assert app.view["admin"]["bulkCount"] == 0
    assert app.view["admin"]["bulkVisibility"] == "unchanged"


def test_supplier_only_change_is_audited(tmp_path: Path) -> None:
    till = _make_till(tmp_path)
    try:
        assert till.bulk_update_products(["bread"], supplier="New farm", actor="Admin") == 1
        actor, after = till.store.db.execute("SELECT actor, after FROM catalog_audit").fetchone()
        assert actor == "Admin"
        assert json.loads(after)["supplier"] == "New farm"
    finally:
        till.close()


def test_select_visible_excludes_products_on_other_pages(shop: ScreenHarness) -> None:
    app = shop.app
    shop.admin("admin")
    app.toggleBulkMode()
    app.selectVisibleBulk()
    assert app._bulk_keys == {row["key"] for row in app.view["admin"]["list"]}


def test_metadata_only_edit_preserves_zero_price(tmp_path: Path) -> None:
    till = _make_till(tmp_path)
    try:
        till.put_product(Product("free", "Sample", 0, "Food"))
        assert till.bulk_update_products(["free"], hidden=True, actor="Admin") == 1
        assert till.products["free"].price == 0
        assert till.products["free"].hidden
    finally:
        till.close()


def test_bulk_price_limit_is_atomic(tmp_path: Path) -> None:
    from napos.domain.catalog_csv import MAX_PRICE

    till = _make_till(tmp_path)
    try:
        till.put_product(Product("limit", "At limit", MAX_PRICE, "Food"))
        with pytest.raises(ValueError, match="exceed"):
            till.bulk_update_products(["bread", "limit"], price_delta_cents=1, actor="Admin")
        assert till.products["bread"].price == 650
    finally:
        till.close()


def test_bulk_price_editing_currency_labels_steps_and_validation_jpy_and_eur(
    qt_app: QGuiApplication, tmp_path: Path
) -> None:
    from napos.domain.shop import ShopProfile
    from napos.ui.controller import Controller

    assert qt_app

    # 1. JPY (0-decimal): steps are ±¥10 / ±¥100 and validation references ¥0 (never $0.00).
    jpy_store = Store(connect(tmp_path / "jpy.db", key=b"\x02" * 32))
    jpy_till = Till(jpy_store)
    jpy_till.set_shop_profile(ShopProfile(name="Tokyo Tea", currency_code="JPY"))
    jpy_till.put_product(Product("matcha", "Matcha", 500, "Drinks"))
    with pytest.raises(ValueError, match="Prices must stay above ¥0\\."):
        jpy_till.bulk_update_products(["matcha"], price_delta_cents=-500, actor="Admin")

    jpy_ctrl = Controller(jpy_till)
    try:
        jpy_ctrl._elevated = True
        jpy_ctrl._screen = "admin"
        jpy_ctrl.toggleBulkMode()
        jpy_ctrl.toggleBulkProduct("matcha")
        jpy_ctrl.editBulkPrice("fixed", 0)
        admin = jpy_ctrl.view["admin"]
        assert admin["bulkPriceFixedLabel"] == "Fixed ¥"
        assert "Fixed ¥" in admin["bulkPricePrompt"]
        assert admin["bulkPriceStepBigDownLabel"] == "-¥100"
        assert admin["bulkPriceStepSmallDownLabel"] == "-¥10"
        assert admin["bulkPriceStepSmallUpLabel"] == "+¥10"
        assert admin["bulkPriceStepBigUpLabel"] == "+¥100"
        assert admin["bulkPriceStepSmallUp"] == 10
        assert admin["bulkPriceStepBigUp"] == 100
        assert admin["bulkPriceHint"] == "Prices round to nearest ¥1 and stay above ¥0"

        jpy_ctrl.editBulkPrice("fixed", admin["bulkPriceStepSmallUp"])
        assert jpy_ctrl.view["admin"]["bulkPriceText"] == "+¥10"
        jpy_ctrl.editBulkPrice("fixed", -600)
        assert "Prices must stay above ¥0." in jpy_ctrl._bulk_price_problem(["matcha"])
    finally:
        jpy_ctrl.close()
        jpy_till.close()

    # 2. EUR (2-decimal): steps are ±€0.25 / ±€1.00 and validation references €0.00.
    eur_store = Store(connect(tmp_path / "eur.db", key=b"\x03" * 32))
    eur_till = Till(eur_store)
    eur_till.set_shop_profile(ShopProfile(name="Paris Bakery", currency_code="EUR"))
    eur_till.put_product(Product("croissant", "Croissant", 250, "Bakery"))
    with pytest.raises(ValueError, match="Prices must stay above €0\\.00\\."):
        eur_till.bulk_update_products(["croissant"], price_delta_cents=-250, actor="Admin")

    eur_ctrl = Controller(eur_till)
    try:
        eur_ctrl._elevated = True
        eur_ctrl._screen = "admin"
        eur_ctrl.toggleBulkMode()
        eur_ctrl.toggleBulkProduct("croissant")
        eur_ctrl.editBulkPrice("fixed", 0)
        admin = eur_ctrl.view["admin"]
        assert admin["bulkPriceFixedLabel"] == "Fixed €"
        assert admin["bulkPriceStepBigDownLabel"] == "-€1.00"
        assert admin["bulkPriceStepSmallDownLabel"] == "-€0.25"
        assert admin["bulkPriceStepSmallUpLabel"] == "+€0.25"
        assert admin["bulkPriceStepBigUpLabel"] == "+€1.00"
        assert admin["bulkPriceStepSmallUp"] == 25
        assert admin["bulkPriceHint"] == "Prices round to nearest €0.01 and stay above €0.00"
    finally:
        eur_ctrl.close()
        eur_till.close()
