"""Tests for per-product low-stock thresholds, low-stock filter, inline stock history, and CSV support."""

from __future__ import annotations

import os
from collections.abc import Iterator
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_BACKEND", "software")

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QColor, QGuiApplication, QImage
from PySide6.QtQml import QQmlComponent, QQmlEngine
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest
from sqlcipher3 import dbapi2 as sqlcipher  # type: ignore[import-untyped]
from ui_helpers import ScreenHarness, admin, sell, type_keys

from napos.data.database import MIGRATIONS, connect
from napos.data.store import Store
from napos.domain.catalog_csv import (
    CANONICAL_HEADERS,
    auto_map_headers,
    export_catalog_csv,
    parse_csv_bytes,
    starter_template_csv,
    validate_import,
)
from napos.domain.money import ONE
from napos.domain.sale import Product, Sale
from napos.domain.tax import TaxSettings
from napos.ui.controller import HISTORY_ROWS, Controller
from napos.ui.window import make_view


def _memory_store() -> Store:
    return Store(connect(Path(":memory:"), b"\x00" * 32))


def _app() -> QGuiApplication:
    existing = QGuiApplication.instance()
    if isinstance(existing, QGuiApplication):
        return existing
    return QGuiApplication([])


# ----- Database migration & Store.stock_history -----


def test_migration_33_adds_nullable_low_stock_threshold(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.db"
    key = b"\x42" * 32
    raw = sqlcipher.connect(str(db_path), isolation_level=None)
    raw.execute(f"PRAGMA key = \"x'{key.hex()}'\"")
    for number, script in enumerate(MIGRATIONS[:32], start=1):
        raw.executescript(script)
        raw.execute(f"PRAGMA user_version = {number}")
    raw.execute(
        "INSERT INTO product (key, name, price, category, weighed, unit, counted)"
        " VALUES ('loaf', 'Sourdough Loaf', 650, 'Food', 0, '', 1)"
    )
    raw.close()

    conn = connect(db_path, key)
    try:
        store = Store(conn)
        products = store.products()
        assert len(products) == 1
        assert products[0].key == "loaf"
        assert products[0].low_stock_threshold is None

        updated = replace(products[0], low_stock_threshold=5 * ONE)
        store.put_product(updated)
        assert store.products(["loaf"])[0].low_stock_threshold == 5 * ONE

        with pytest.raises(sqlcipher.IntegrityError):
            conn.execute("UPDATE product SET low_stock_threshold = -1 WHERE key = 'loaf'")
    finally:
        conn.close()


def test_product_rejects_negative_threshold() -> None:
    with pytest.raises(ValueError, match="negative"):
        Product("loaf", "Loaf", 650, "Food", stock=5 * ONE, low_stock_threshold=-1)


def test_store_stock_history_newest_first_running_balances_and_paging() -> None:
    base = datetime(2026, 3, 14, 9, 0).astimezone()
    tick = 0

    def clock() -> str:
        nonlocal tick
        tick += 1
        return (base + timedelta(minutes=tick * 15)).isoformat()

    store = _memory_store()
    store.clock = clock
    loaf = Product("loaf", "Sourdough Loaf", 650, "Food", stock=0, low_stock_threshold=5 * ONE)
    store.initialise([loaf], TaxSettings())

    # 1: received +10 -> balance 10
    store.move_stock("loaf", "received", 10 * ONE, "Hearth Bakery delivery")
    # 2: sold -4 (via save_sale) -> balance 6
    sale = Sale()
    sale.add(loaf, 4 * ONE)
    sale.pay_cash(sale.total)
    sale_id = store.save_sale("chk-1", "Alex", sale)
    # 3: thrown out -2 -> balance 4
    store.move_stock("loaf", "thrown out", -2 * ONE, "End of day stale")
    # 4: corrected to 5 (+1) -> balance 5
    store.correct_stock("loaf", 5 * ONE, "Morning shelf count")
    # 5: returned +1 -> balance 6 (insert via refund or direct check)
    store._movement("loaf", "returned", 1 * ONE, sale_id, "Customer return")

    assert store.stock("loaf") == 6 * ONE

    page1, total = store.stock_history("loaf", limit=3, offset=0)
    assert total == 5
    assert len(page1) == 3
    assert [(m.kind, m.quantity, m.balance, m.sale_id, m.note) for m in page1] == [
        ("returned", 1 * ONE, 6 * ONE, sale_id, "Customer return"),
        ("corrected", 1 * ONE, 5 * ONE, None, "Morning shelf count"),
        ("thrown out", -2 * ONE, 4 * ONE, None, "End of day stale"),
    ]
    assert page1[0].balance == store.stock("loaf")

    page2, total2 = store.stock_history("loaf", limit=3, offset=3)
    assert total2 == 5
    assert len(page2) == 2
    assert [(m.kind, m.quantity, m.balance, m.sale_id, m.note) for m in page2] == [
        ("sold", -4 * ONE, 6 * ONE, sale_id, ""),
        ("received", 10 * ONE, 10 * ONE, None, "Hearth Bakery delivery"),
    ]

    empty, total_empty = store.stock_history("unknown", limit=10, offset=0)
    assert empty == [] and total_empty == 0

    with pytest.raises(ValueError):
        store.stock_history("loaf", limit=-1)
    with pytest.raises(ValueError):
        store.stock_history("loaf", offset=-1)


# ----- CSV round-trip & preset mapping -----


def test_csv_native_round_trip_and_template_include_low_stock_threshold() -> None:
    assert "low_stock_threshold" in CANONICAL_HEADERS
    template = starter_template_csv()
    parsed_tpl = parse_csv_bytes(template.encode("utf-8"))
    preset, mapping = auto_map_headers(parsed_tpl.headers)
    assert preset == "native"
    assert mapping["low_stock_threshold"] == "low_stock_threshold"
    dry_tpl = validate_import(parsed_tpl, mapping, {}, ())
    assert not dry_tpl.errors
    by_key = {p.key: p for p in dry_tpl.new_products}
    assert by_key["apple-pie"].low_stock_threshold == 3 * ONE
    assert by_key["sourdough"].low_stock_threshold == 5 * ONE
    assert by_key["canvas-tote"].low_stock_threshold is None

    products = [
        Product("loaf", "Sourdough Loaf", 650, "Food", stock=3 * ONE, low_stock_threshold=5 * ONE),
        Product("cheese", "Cheddar", 1850, "By weight", weighed=True, unit="kg", stock=1500, low_stock_threshold=2500),
        Product("mug", "Ceramic Mug", 1200, "Gifts", stock=10 * ONE, low_stock_threshold=None),
    ]
    exported = export_catalog_csv(products)
    parsed = parse_csv_bytes(exported.encode("utf-8"))
    _, mapping2 = auto_map_headers(parsed.headers)
    dry = validate_import(parsed, mapping2, {}, ())
    assert not dry.errors
    imported = {p.key: p for p in dry.new_products}
    assert imported["loaf"].low_stock_threshold == 5 * ONE
    assert imported["cheese"].low_stock_threshold == 2500
    assert imported["mug"].low_stock_threshold is None

    # Clearing threshold via blank cell in mapped column
    cleared_csv = "key,name,price,category,stock,low_stock_threshold\nloaf,Sourdough Loaf,6.50,Food,3,\n"
    parsed_clear = parse_csv_bytes(cleared_csv.encode("utf-8"))
    _, clear_map = auto_map_headers(parsed_clear.headers)
    dry_clear = validate_import(parsed_clear, clear_map, {"loaf": products[0]}, ())
    assert not dry_clear.errors
    assert dry_clear.updated_products[0].low_stock_threshold is None
    assert "low alert 5 -> none" in dry_clear.preview_rows[0].detail


def test_csv_square_and_shopify_presets_map_low_stock_threshold() -> None:
    square_csv = (
        "Token,Item Name,Variation Name,SKU,Category,Price,Current Quantity Main Shop,Stock Alert Count Main Shop\n"
        "TOK1,Sourdough Loaf,Regular,LOAF-1,Bakery,6.50,3,5\n"
        "TOK2,Oat Milk 1L,Regular,OAT-1,Dairy,4.20,0,4\n"
    )
    parsed_sq = parse_csv_bytes(square_csv.encode("utf-8"))
    preset_sq, map_sq = auto_map_headers(parsed_sq.headers)
    assert preset_sq == "square"
    assert map_sq["low_stock_threshold"] == "Stock Alert Count Main Shop"
    dry_sq = validate_import(parsed_sq, map_sq, {}, (), source=preset_sq)
    assert not dry_sq.errors
    sq_by_key = {p.key: p for p in dry_sq.new_products}
    assert sq_by_key["LOAF-1"].low_stock_threshold == 5 * ONE
    assert sq_by_key["OAT-1"].low_stock_threshold == 4 * ONE

    shopify_csv = (
        "Handle,Title,Type,Variant SKU,Variant Price,Variant Inventory Qty,Reorder Point,Status\n"
        "espresso,Whole Bean Espresso,Coffee,ESP-1,18.00,2,6,active\n"
        "croissant,Almond Croissant,Bakery,CROI-1,4.80,4,5,active\n"
    )
    parsed_sh = parse_csv_bytes(shopify_csv.encode("utf-8"))
    preset_sh, map_sh = auto_map_headers(parsed_sh.headers)
    assert preset_sh == "shopify"
    assert map_sh["low_stock_threshold"] == "Reorder Point"
    dry_sh = validate_import(parsed_sh, map_sh, {}, (), source=preset_sh)
    assert not dry_sh.errors
    sh_by_key = {p.key: p for p in dry_sh.new_products}
    assert sh_by_key["ESP-1"].low_stock_threshold == 6 * ONE
    assert sh_by_key["CROI-1"].low_stock_threshold == 5 * ONE


def test_csv_rejects_invalid_low_stock_thresholds() -> None:
    bad_csv = (
        "key,name,price,category,stock,low_stock_threshold\n"
        "a,Item A,5.00,Food,3,-2\n"
        "b,Item B,5.00,Food,3,1000001\n"
        "c,Item C,5.00,Food,3,1.2345\n"
    )
    parsed = parse_csv_bytes(bad_csv.encode("utf-8"))
    _, mapping = auto_map_headers(parsed.headers)
    dry = validate_import(parsed, mapping, {}, ())
    assert not dry.can_commit
    assert [e.column for e in dry.errors] == ["low_stock_threshold", "low_stock_threshold", "low_stock_threshold"]


# ----- Controller & QML UI tests -----


def test_admin_threshold_low_stock_filter_and_uncounted_guard() -> None:
    controller = Controller()
    try:
        controller.start("Alex")
        admin(controller)

        # Initially no product has a threshold set
        v = cast(dict[str, Any], controller.view)["admin"]
        assert v["lowStockCount"] == 0
        assert not v["lowStockFilter"]

        # Bread loaf has stock=8. Set low alert to 10 -> becomes low stock immediately.
        controller.pick("bread")
        controller.editThreshold()
        assert cast(dict[str, Any], controller.view)["admin"]["editingThreshold"] is True
        type_keys(controller, "10")
        controller.saveThreshold()

        v = cast(dict[str, Any], controller.view)["admin"]
        assert v["editingThreshold"] is False
        assert v["threshold"] == "10"
        assert v["lowStockCount"] == 1

        # Cookie has stock=0. Set low alert to 4 -> out of stock + low stock.
        controller.pick("cookie")
        controller.editThreshold()
        type_keys(controller, "4")
        controller.saveThreshold()
        assert cast(dict[str, Any], controller.view)["admin"]["lowStockCount"] == 2

        # Toggle Low stock filter: only bread & cookie appear, with badges
        controller.toggleAdminLowStock()
        v = cast(dict[str, Any], controller.view)["admin"]
        assert v["lowStockFilter"] is True
        assert v["filtered"] is True
        assert [row["key"] for row in v["list"]] == ["bread", "cookie"]
        assert v["list"][0]["badge"] == "8 left · Alert 10"
        assert v["list"][1]["badge"] == "0 left · Out"

        # Combine with search
        controller.openAdminSearch()
        for ch in "bread":
            controller.nameKey(ch)
        controller.nameOk()
        v = cast(dict[str, Any], controller.view)["admin"]
        assert [row["key"] for row in v["list"]] == ["bread"]

        # Clear resets search, category, and low-stock filter
        controller.clearAdminFilters()
        v = cast(dict[str, Any], controller.view)["admin"]
        assert not v["lowStockFilter"]
        assert v["search"] == ""
        assert v["categoryFilter"] == ""
        assert not v["filtered"]

        # Clear threshold on bread -> lowStockCount drops to 1
        controller.pick("bread")
        controller.editThreshold()
        controller.clearThreshold()
        v = cast(dict[str, Any], controller.view)["admin"]
        assert v["threshold"] == ""
        assert v["lowStockCount"] == 1

        # Uncounted product ("sandwich") ignores editThreshold and openStockHistory
        controller.pick("sandwich")
        assert cast(dict[str, Any], controller.view)["admin"]["counted"] is False
        controller.editThreshold()
        assert cast(dict[str, Any], controller.view)["admin"]["editingThreshold"] is False
        controller.openStockHistory()
        assert cast(dict[str, Any], controller.view)["admin"]["viewingHistory"] is False
    finally:
        controller.close()
        controller.till.close()


def test_admin_inline_stock_history_and_paging() -> None:
    now = datetime(2026, 3, 14, 15, 0).astimezone()
    controller = Controller()
    try:
        controller.now = now.timestamp
        controller.till.store.clock = lambda: now.isoformat()
        controller.start("Alex")

        # Create enough movements on bread (> HISTORY_ROWS) to test paging
        sell(controller, "bread", new_sale=True)
        admin(controller)
        controller.pick("bread")
        for i in range(HISTORY_ROWS):
            controller.till.receive_stock("bread", 1 * ONE, f"Delivery #{i + 1}")

        controller.openStockHistory()
        v = cast(dict[str, Any], controller.view)["admin"]
        assert v["viewingHistory"] is True
        hist = v["history"]
        assert hist["total"] == HISTORY_ROWS + 2  # opening + sale + receives
        assert hist["page"] == 0
        assert hist["pages"] == 2
        assert len(hist["rows"]) == HISTORY_ROWS
        assert hist["rows"][0]["kind"] == "Received"
        assert hist["rows"][0]["delta"] == "+1"
        assert hist["rows"][0]["positive"] is True
        assert hist["rows"][0]["note"] == f"Delivery #{HISTORY_ROWS}"
        assert hist["rows"][0]["at"].startswith("Today ")

        # Page to older movements
        controller.turnStockHistory(1)
        hist2 = cast(dict[str, Any], controller.view)["admin"]["history"]
        assert hist2["page"] == 1
        assert len(hist2["rows"]) == 2
        assert hist2["rows"][0]["kind"] == "Sold"
        assert hist2["rows"][0]["delta"] == "-1"
        assert hist2["rows"][0]["negative"] is True
        assert hist2["rows"][0]["note"].startswith("Sale #")

        # Page back to newer and close history
        controller.turnStockHistory(-1)
        assert cast(dict[str, Any], controller.view)["admin"]["history"]["page"] == 0
        controller.closeStockHistory()
        assert cast(dict[str, Any], controller.view)["admin"]["viewingHistory"] is False
    finally:
        controller.close()
        controller.till.close()


def test_sell_screen_low_stock_indicator_amber_vs_red() -> None:
    controller = Controller()
    try:
        # Set threshold=5 on honey (stock=5) and threshold=5 on cookie (stock=0)
        controller.till.put_product(replace(controller.products["honey"], low_stock_threshold=5 * ONE))
        controller.till.put_product(replace(controller.products["cookie"], low_stock_threshold=5 * ONE))
        controller.till.put_product(replace(controller.products["bread"], low_stock_threshold=7 * ONE))

        controller.start("Alex")
        controller.category("Food")
        tiles = {t["key"]: t for t in cast(dict[str, Any], controller.view)["tiles"]}

        # honey: 5 left <= 5 -> amber lowStock True
        assert tiles["honey"]["left"] == "5 left"
        assert tiles["honey"]["lowStock"] is True

        # cookie: 0 left -> red (lowStock False so red wins)
        assert tiles["cookie"]["left"] == "0 left"
        assert tiles["cookie"]["lowStock"] is False

        # bread: 8 left > 7 -> normal (lowStock False); adding 1 to basket drops it to 7 -> lowStock True
        assert tiles["bread"]["left"] == "8 left"
        assert tiles["bread"]["lowStock"] is False
        controller.tap("bread")
        tiles_after = {t["key"]: t for t in cast(dict[str, Any], controller.view)["tiles"]}
        assert tiles_after["bread"]["left"] == "7 left"
        assert tiles_after["bread"]["lowStock"] is True
    finally:
        controller.close()
        controller.till.close()


def test_qml_admin_and_sell_screens_render_cleanly() -> None:
    _app()
    controller = Controller()
    view = make_view(controller)
    try:
        controller.till.put_product(replace(controller.products["bread"], low_stock_threshold=10 * ONE))
        controller.till.put_product(replace(controller.products["cookie"], low_stock_threshold=4 * ONE))
        view.show()
        controller.start("Alex")
        controller.category("Food")
        QTest.qWait(50)

        # Open Admin Products, filter Low stock, open Low alert keypad, then open Stock history
        admin(controller)
        controller.toggleAdminLowStock()
        QTest.qWait(50)
        controller.pick("bread")
        controller.editThreshold()
        QTest.qWait(50)
        controller.pick("bread")
        controller.openStockHistory()
        QTest.qWait(50)
        assert cast(dict[str, Any], controller.view)["admin"]["viewingHistory"] is True
    finally:
        view.setSource(QUrl())
        view.close()
        controller.close()
        controller.till.close()


# ----- Review fixes -----


def _admin_view(controller: Controller) -> dict[str, Any]:
    return cast(dict[str, Any], controller.view)["admin"]


def _set_alert(controller: Controller, key: str, typed: str) -> None:
    controller.pick(key)
    controller.editThreshold()
    type_keys(controller, typed)
    controller.saveThreshold()


@pytest.fixture
def screen(qt_app: QGuiApplication, qt_messages: list[str]) -> Iterator[ScreenHarness]:
    assert qt_app
    harness = ScreenHarness(messages=qt_messages, start_clerk="Alex")
    yield harness
    harness.close(clear_source=True)
    harness.app.close()
    harness.app.till.close()


def test_header_back_closes_the_stock_history(screen: ScreenHarness) -> None:
    screen.admin()
    screen.app.pick("bread")
    screen.app.openStockHistory()
    screen.read("Edit alert")
    assert "Back" not in [words.text for words in screen.words()]  # the header's is the only one

    screen.tap("\u2039 Products")
    assert screen.app.view["screen"] == "admin"
    assert not _admin_view(screen.app)["viewingHistory"]
    screen.read("\u2039 Admin")


def test_in_stock_opens_the_history_and_nothing_collides(screen: ScreenHarness, tmp_path: Path) -> None:
    image = QImage(20, 20, QImage.Format.Format_RGB32)
    image.fill(Qt.GlobalColor.green)
    path = tmp_path / "tile.jpg"
    assert image.save(str(path))
    product = replace(
        screen.app.products["bread"],
        name="Stoneground seeded sourdough loaf, extra large",
        picture=path.read_bytes(),
        # Test data, not a limit: any alert above the 8 the demo shop holds shows the low-stock state.
        low_stock_threshold=9 * ONE,
    )
    screen.app.till.put_product(product)
    screen.admin()
    screen.app.pick("bread")
    screen.clear()
    said = [words.text for words in screen.words()]
    assert "Stock history" not in said
    assert not [text for text in said if text.startswith("Low alert")]
    remove, history = screen.button("Remove picture"), screen.button("In stock: 8")
    assert not history.mapRectToScene(history.boundingRect()).intersects(remove.mapRectToScene(remove.boundingRect()))

    screen.tap("In stock: 8")
    assert _admin_view(screen.app)["viewingHistory"]
    screen.clear()
    screen.tap("Edit alert")
    assert _admin_view(screen.app)["editingThreshold"]


def test_typing_replaces_the_saved_alert() -> None:
    controller = Controller()
    try:
        controller.start("Alex")
        admin(controller)
        _set_alert(controller, "bread", "20")
        controller.editThreshold()
        assert cast(dict[str, Any], controller.view)["entry"] == "20"
        type_keys(controller, "5")
        assert cast(dict[str, Any], controller.view)["entry"] == "5"
        type_keys(controller, "0")  # only the first key replaces
        controller.saveThreshold()
        assert _admin_view(controller)["threshold"] == "50"

        controller.editThreshold()
        controller.key("back")  # rubbing out keeps the rest, and what follows is added
        type_keys(controller, "7")
        assert cast(dict[str, Any], controller.view)["entry"] == "57"
    finally:
        controller.close()
        controller.till.close()


def test_an_item_sold_by_count_refuses_a_fractional_alert() -> None:
    controller = Controller()
    try:
        controller.start("Alex")
        admin(controller)
        _set_alert(controller, "bread", "1.5")
        assert controller.products["bread"].low_stock_threshold is None
        assert cast(dict[str, Any], controller.view)["message"] == "Set the alert in whole items."
        assert _admin_view(controller)["editingThreshold"]

        controller.till.put_product(Product("oats", "Oats", 500, "Food", weighed=True, unit="kg", stock=4 * ONE))
        _set_alert(controller, "oats", "1.5")
        assert controller.products["oats"].low_stock_threshold == 1500

        # A weighed item that stops being counted and is then sold by piece drops the part.
        controller.toggleCounted()
        controller.toggleWeighed()
        assert not controller.products["oats"].weighed
        assert controller.products["oats"].low_stock_threshold is None
    finally:
        controller.close()
        controller.till.close()


def test_csv_refuses_a_fractional_alert_for_items_sold_by_count() -> None:
    text = (
        "key,name,price,category,weighed,unit,stock,low_stock_threshold\n"
        "mug,Mug,5.00,Gifts,false,,3,1.5\n"
        "oats,Oats,5.00,Food,true,kg,3,1.5\n"
    )
    parsed = parse_csv_bytes(text.encode("utf-8"))
    _, mapping = auto_map_headers(parsed.headers)
    dry = validate_import(parsed, mapping, {}, ())
    assert [(e.row, e.column) for e in dry.errors] == [(2, "low_stock_threshold")]

    # A file without the column that turns a weighed product into pieces drops the part of a kilogram.
    old = Product("oats", "Oats", 500, "Food", weighed=True, unit="kg", low_stock_threshold=1500)
    parsed = parse_csv_bytes(b"key,name,price,category,weighed,unit\noats,Oats,5.00,Food,false,\n")
    _, mapping = auto_map_headers(parsed.headers)
    dry = validate_import(parsed, mapping, {"oats": old}, ())
    assert not dry.errors
    assert dry.updated_products[0].low_stock_threshold is None


def test_stock_exactly_at_the_threshold_is_low() -> None:
    controller = Controller()
    try:
        controller.start("Alex")
        admin(controller)
        _set_alert(controller, "bread", "8")  # there are 8
        assert controller.products["bread"].is_low_stock
        assert _admin_view(controller)["lowStockCount"] == 1
        controller.toggleAdminLowStock()
        rows = _admin_view(controller)["list"]
        assert [(row["key"], row["badge"]) for row in rows] == [("bread", "8 left \u00b7 Alert 8")]
        controller.go("sell")
        controller.category("Food")
        tiles = {tile["key"]: tile for tile in cast(dict[str, Any], controller.view)["tiles"]}
        assert tiles["bread"]["lowStock"]
    finally:
        controller.close()
        controller.till.close()


def test_a_scan_leaves_the_saved_alert_to_be_replaced() -> None:
    controller = Controller()
    try:
        controller.start("Alex")
        admin(controller)
        _set_alert(controller, "bread", "20")
        controller.editThreshold()
        before = controller.field_snapshot()
        type_keys(controller, "400")  # a scanner's digits reach the keypad before it is known to be a scan
        controller.field_restore(before)
        type_keys(controller, "5")
        assert cast(dict[str, Any], controller.view)["entry"] == "5"
    finally:
        controller.close()
        controller.till.close()


def test_store_stock_history_offsets_negative_balances_and_limit_zero() -> None:
    store = _memory_store()
    loaf = Product("loaf", "Sourdough Loaf", 650, "Food", stock=0)
    store.initialise([loaf], TaxSettings())

    # Sequence producing negative, zero, and positive running balances:
    # 1: -3 -> -3
    # 2: -2 -> -5
    # 3: +5 -> 0
    # 4: -4 -> -4
    # 5: +6 -> 2
    # 6: -3 -> -1
    store._movement("loaf", "sold", -3 * ONE, None, "oversell 1")
    store._movement("loaf", "sold", -2 * ONE, None, "oversell 2")
    store.move_stock("loaf", "received", 5 * ONE, "restock")
    store.move_stock("loaf", "thrown out", -4 * ONE, "spoiled")
    store.move_stock("loaf", "received", 6 * ONE, "delivery")
    store._movement("loaf", "sold", -3 * ONE, None, "oversell 3")

    assert store.stock("loaf") == -1 * ONE

    expected_newest_first = [
        ("sold", -3 * ONE, -1 * ONE, "oversell 3"),
        ("received", 6 * ONE, 2 * ONE, "delivery"),
        ("thrown out", -4 * ONE, -4 * ONE, "spoiled"),
        ("received", 5 * ONE, 0, "restock"),
        ("sold", -2 * ONE, -5 * ONE, "oversell 2"),
        ("sold", -3 * ONE, -3 * ONE, "oversell 1"),
    ]
    total_expected = len(expected_newest_first)

    # limit=0 returns count without rows
    rows_zero, total_zero = store.stock_history("loaf", limit=0, offset=0)
    assert rows_zero == [] and total_zero == total_expected
    rows_zero_off, total_zero_off = store.stock_history("loaf", limit=0, offset=2)
    assert rows_zero_off == [] and total_zero_off == total_expected

    # Verify page 0 and every non-zero offset against expected running balances
    for offset in range(total_expected):
        page, total = store.stock_history("loaf", limit=2, offset=offset)
        assert total == total_expected
        assert [(m.kind, m.quantity, m.balance, m.note) for m in page] == expected_newest_first[offset : offset + 2]

    # Out-of-range offsets return empty list and accurate total
    for offset in (total_expected, total_expected + 5):
        empty, total = store.stock_history("loaf", limit=2, offset=offset)
        assert empty == [] and total == total_expected


def test_store_stock_history_uses_indexes_without_temp_btree() -> None:
    store = _memory_store()
    loaf = Product("loaf", "Sourdough Loaf", 650, "Food", stock=0)
    store.initialise([loaf], TaxSettings())
    for i in range(20):
        store.move_stock("loaf", "received", 1 * ONE, f"batch {i}")

    executed: list[str] = []
    store.db.set_trace_callback(executed.append)
    try:
        # limit=0 and offset>=total execute only the single aggregate query
        executed.clear()
        assert store.stock_history("loaf", limit=0, offset=0) == ([], 20)
        assert len(executed) == 1

        executed.clear()
        assert store.stock_history("loaf", limit=7, offset=20) == ([], 20)
        assert len(executed) == 1

        # Page 0 executes aggregate + page query (no newer-row sum query)
        executed.clear()
        page0, total0 = store.stock_history("loaf", limit=7, offset=0)
        assert len(page0) == 7 and total0 == 20
        assert len(executed) == 2

        # Non-zero offset executes aggregate + page query + newer-row sum query
        executed.clear()
        page1, total1 = store.stock_history("loaf", limit=7, offset=7)
        assert len(page1) == 7 and total1 == 20
        assert len(executed) == 3
    finally:
        store.db.set_trace_callback(None)

    count_plan = " ".join(
        str(row[3])
        for row in store.db.execute(
            "EXPLAIN QUERY PLAN SELECT count(*), coalesce(sum(quantity), 0) FROM stock_movement WHERE product_key = ?",
            ("loaf",),
        ).fetchall()
    )
    assert "COVERING INDEX stock_by_product" in count_plan
    assert "TEMP B-TREE" not in count_plan

    page_plan = " ".join(
        str(row[3])
        for row in store.db.execute(
            "EXPLAIN QUERY PLAN SELECT id, product_key, at, kind, quantity, sale_id, note"
            " FROM stock_movement WHERE product_key = ? ORDER BY id DESC LIMIT ? OFFSET ?",
            ("loaf", 7, 7),
        ).fetchall()
    )
    assert "stock_by_product_id" in page_plan
    assert "TEMP B-TREE" not in page_plan

    newer_plan = " ".join(
        str(row[3])
        for row in store.db.execute(
            "EXPLAIN QUERY PLAN SELECT coalesce(sum(quantity), 0) FROM stock_movement WHERE product_key = ? AND id > ?",
            ("loaf", 10),
        ).fetchall()
    )
    assert "stock_by_product_id" in newer_plan
    assert "TEMP B-TREE" not in newer_plan


def test_stock_history_view_makes_single_store_call_and_clamps_out_of_range_page() -> None:
    controller = Controller()
    try:
        controller.start("Alex")
        admin(controller)
        controller.pick("bread")
        for i in range(HISTORY_ROWS + 1):
            controller.till.receive_stock("bread", 1 * ONE, f"Delivery #{i + 1}")

        calls: list[tuple[str, int, int]] = []
        original = controller.till.stock_history

        def spy(key: str, *, limit: int = 50, offset: int = 0) -> Any:
            calls.append((key, limit, offset))
            return original(key, limit=limit, offset=offset)

        controller.till.stock_history = spy  # type: ignore[method-assign]
        bread = controller.products["bread"]

        # Page 0: single call
        controller._history_page = 0
        calls.clear()
        view0 = controller._stock_history_view(bread)
        assert calls == [("bread", HISTORY_ROWS, 0)]
        assert view0["page"] == 0
        assert view0["pages"] == 2
        assert view0["total"] == HISTORY_ROWS + 2
        assert len(view0["rows"]) == HISTORY_ROWS

        # Page 1 (in range): single call
        controller._history_page = 1
        calls.clear()
        view1 = controller._stock_history_view(bread)
        assert calls == [("bread", HISTORY_ROWS, HISTORY_ROWS)]
        assert view1["page"] == 1
        assert view1["pages"] == 2
        assert len(view1["rows"]) == 2

        # Out-of-range page: clamps to last page and re-fetches once
        controller._history_page = 5
        calls.clear()
        view_clamped = controller._stock_history_view(bread)
        assert calls == [
            ("bread", HISTORY_ROWS, 5 * HISTORY_ROWS),
            ("bread", HISTORY_ROWS, HISTORY_ROWS),
        ]
        assert view_clamped["page"] == 1
        assert view_clamped["pages"] == 2
        assert len(view_clamped["rows"]) == 2

        # Empty history with out-of-range page: single call (no redundant re-fetch)
        empty_product = Product("empty-item", "Empty Item", 500, "Food", stock=0)
        controller._history_page = 3
        calls.clear()
        view_empty = controller._stock_history_view(empty_product)
        assert calls == [("empty-item", HISTORY_ROWS, 3 * HISTORY_ROWS)]
        assert view_empty == {"rows": [], "page": 0, "pages": 1, "total": 0}
    finally:
        controller.close()
        controller.till.close()


def test_direct_stock_writes_follow_product_quantity_steps() -> None:
    store = _memory_store()
    try:
        store.initialise(
            [
                Product("piece", "Piece", 100, "Food", stock=0),
                Product("decimal", "Decimal", 100, "Food", stock=0, decimals=True),
                Product("weight", "Weight", 100, "Food", stock=0, weighed=True, unit="kg"),
            ],
            TaxSettings(),
        )
        for key, step in (("piece", ONE), ("decimal", 10)):
            for kind, sign in (("received", 1), ("thrown out", -1), ("corrected", 1)):
                with pytest.raises(ValueError, match="quantity"):
                    store.move_stock(key, kind, sign * (step // 2))
            with pytest.raises(ValueError, match="quantity"):
                store.correct_stock(key, step // 2, "Recount")
            with pytest.raises(ValueError, match="quantity"):
                store.receive(key, step // 2, "Delivery")
            assert store.stock(key) == 0
            store.receive(key, step, "Delivery")
            assert store.stock(key) == step
        store.receive("weight", 1, "Delivery")
        assert store.stock("weight") == 1
    finally:
        store.db.close()


def test_warned_button_note_uses_warning_text_color(qt_app: QGuiApplication) -> None:
    assert qt_app
    qml_dir = Path(__file__).resolve().parent.parent / "src" / "napos" / "ui" / "qml"
    engine = QQmlEngine()
    component = QQmlComponent(engine, QUrl.fromLocalFile(str(qml_dir / "Btn.qml")))
    assert component.status() == QQmlComponent.Status.Ready, component.errorString()
    obj = component.createWithInitialProperties(
        {
            "text": "Low stock (2)",
            "note": "Below alert",
            "warning": True,
            "selected": True,
        }
    )
    assert isinstance(obj, QQuickItem)
    try:
        note = obj.findChild(QQuickItem, "btnNote")
        label = obj.findChild(QQuickItem, "btnLabel")
        assert note is not None and label is not None
        assert QColor(obj.property("color")) == QColor("#fff8eb")
        assert QColor(label.property("color")) == QColor("#8a4b08")
        assert QColor(note.property("color")) == QColor("#8a4b08")
    finally:
        obj.deleteLater()
        QTest.qWait(10)


def test_stock_history_uses_pager_with_left_to_right_navigation(screen: ScreenHarness) -> None:
    screen.admin()
    screen.app.pick("bread")
    for i in range(HISTORY_ROWS):
        screen.app.till.receive_stock("bread", 1 * ONE, f"Delivery #{i + 1}")
    screen.app.openStockHistory()
    screen.clear()

    newer = screen.button("Newer")
    older = screen.button("Older")
    receive = screen.button("Receive stock")
    newer_box = newer.mapRectToScene(newer.boundingRect())
    older_box = older.mapRectToScene(older.boundingRect())
    receive_box = receive.mapRectToScene(receive.boundingRect())

    assert newer_box.right() < older_box.left()
    assert older_box.right() <= receive_box.left() - 8
    assert not newer.isEnabled()
    assert older.isEnabled()

    screen.tap("Older")
    assert _admin_view(screen.app)["history"]["page"] == 1
    assert newer.isEnabled()
    assert not older.isEnabled()

    screen.tap("Newer")
    assert _admin_view(screen.app)["history"]["page"] == 0
    assert not newer.isEnabled()
    assert older.isEnabled()
