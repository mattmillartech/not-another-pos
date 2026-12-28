"""Tests for per-product low-stock thresholds, low-stock filter, inline stock history, and CSV support."""

from __future__ import annotations

import os
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_BACKEND", "software")

from PySide6.QtCore import QRectF, QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtQuick import QQuickItem, QQuickView
from PySide6.QtTest import QTest
from sqlcipher3 import dbapi2 as sqlcipher  # type: ignore[import-untyped]
from ui_helpers import admin, header_buttons, sell, tap, type_keys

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


def test_product_is_low_stock_boundary_at_threshold() -> None:
    at_threshold = Product("loaf", "Loaf", 650, "Food", stock=5 * ONE, low_stock_threshold=5 * ONE)
    above_threshold = Product("loaf", "Loaf", 650, "Food", stock=6 * ONE, low_stock_threshold=5 * ONE)
    below_threshold = Product("loaf", "Loaf", 650, "Food", stock=4 * ONE, low_stock_threshold=5 * ONE)
    zero_at_zero = Product("loaf", "Loaf", 650, "Food", stock=0, low_stock_threshold=0)
    one_above_zero = Product("loaf", "Loaf", 650, "Food", stock=1 * ONE, low_stock_threshold=0)
    weighed_exact = Product(
        "cheese", "Cheese", 1850, "By weight", weighed=True, unit="kg", stock=2500, low_stock_threshold=2500
    )
    weighed_above = Product(
        "cheese", "Cheese", 1850, "By weight", weighed=True, unit="kg", stock=2501, low_stock_threshold=2500
    )

    assert at_threshold.is_low_stock is True
    assert above_threshold.is_low_stock is False
    assert below_threshold.is_low_stock is True
    assert zero_at_zero.is_low_stock is True
    assert one_above_zero.is_low_stock is False
    assert weighed_exact.is_low_stock is True
    assert weighed_above.is_low_stock is False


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
        "d,Item D,5.00,Food,3,2.5\n"
    )
    parsed = parse_csv_bytes(bad_csv.encode("utf-8"))
    _, mapping = auto_map_headers(parsed.headers)
    dry = validate_import(parsed, mapping, {}, ())
    assert not dry.can_commit
    assert [e.column for e in dry.errors] == [
        "low_stock_threshold",
        "low_stock_threshold",
        "low_stock_threshold",
        "low_stock_threshold",
    ]
    assert "whole number" in dry.errors[3].message.casefold()

    # Weighed items still accept fractional thresholds like 2.5
    weighed_csv = (
        "key,name,price,category,weighed,unit,stock,low_stock_threshold\ncheese,Cheese,18.50,By weight,true,kg,3,2.5\n"
    )
    parsed_w = parse_csv_bytes(weighed_csv.encode("utf-8"))
    _, mapping_w = auto_map_headers(parsed_w.headers)
    dry_w = validate_import(parsed_w, mapping_w, {}, ())
    assert dry_w.can_commit
    assert dry_w.new_products[0].low_stock_threshold == 2500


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

        # Bread loaf has stock=8. Threshold=7 -> not low stock; threshold=8 (exact match) -> low stock.
        controller.pick("bread")
        controller.editThreshold()
        assert cast(dict[str, Any], controller.view)["admin"]["editingThreshold"] is True
        assert cast(dict[str, Any], controller.view)["entry"] == ""
        type_keys(controller, "7")
        controller.saveThreshold()
        v = cast(dict[str, Any], controller.view)["admin"]
        assert v["threshold"] == "7"
        assert v["lowStockCount"] == 0

        # Editing an existing threshold starts empty and replaces (20 then 5 -> 5, not 205).
        controller.editThreshold()
        assert cast(dict[str, Any], controller.view)["entry"] == ""
        type_keys(controller, "20")
        controller.saveThreshold()
        assert cast(dict[str, Any], controller.view)["admin"]["threshold"] == "20"

        controller.editThreshold()
        assert cast(dict[str, Any], controller.view)["entry"] == ""
        type_keys(controller, "8")
        controller.saveThreshold()

        v = cast(dict[str, Any], controller.view)["admin"]
        assert v["editingThreshold"] is False
        assert v["threshold"] == "8"
        assert v["lowStockCount"] == 1

        # Piece item refuses decimal key and fractional saveThreshold (e.g. 2.5)
        controller.editThreshold()
        controller.key("2")
        controller.key(".")
        controller.key("5")
        assert cast(dict[str, Any], controller.view)["entry"] == "25"
        controller._entry = "2.5"
        controller.saveThreshold()
        assert cast(dict[str, Any], controller.view)["admin"]["editingThreshold"] is True
        assert "whole number" in cast(dict[str, Any], controller.view)["message"].casefold()
        assert cast(dict[str, Any], controller.view)["admin"]["threshold"] == "8"
        controller.pick("bread")

        # Weighed item accepts fractional threshold (2.5)
        controller.till.put_product(replace(controller.products["cheese"], stock=3 * ONE))
        controller.pick("cheese")
        controller.editThreshold()
        type_keys(controller, "2.5")
        assert cast(dict[str, Any], controller.view)["entry"] == "2.5"
        controller.saveThreshold()
        assert cast(dict[str, Any], controller.view)["admin"]["threshold"] == "2.5"
        controller.pick("bread")

        # Cookie has stock=0. Set low alert to 4 -> out of stock + low stock.
        controller.pick("cookie")
        controller.editThreshold()
        type_keys(controller, "4")
        controller.saveThreshold()
        assert cast(dict[str, Any], controller.view)["admin"]["lowStockCount"] == 2

        # Toggle Low stock filter: bread (exact at threshold 8==8) & cookie appear, with badges
        controller.toggleAdminLowStock()
        v = cast(dict[str, Any], controller.view)["admin"]
        assert v["lowStockFilter"] is True
        assert v["filtered"] is True
        assert [row["key"] for row in v["list"]] == ["bread", "cookie"]
        assert v["list"][0]["badge"] == "8 left · Alert 8"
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


def _walk(item: QQuickItem) -> list[QQuickItem]:
    items = [item]
    for child in item.childItems():
        items.extend(_walk(child))
    return items


def _visible_btns(view: QQuickView) -> list[QQuickItem]:
    root = view.rootObject()
    assert root is not None
    return [item for item in _walk(root) if item.isVisible() and item.metaObject().className().startswith("Btn_")]


def test_qml_admin_and_sell_screens_render_cleanly() -> None:
    _app()
    controller = Controller()
    view = make_view(controller)
    try:
        # Give bread a picture so "Remove picture" is visible alongside counted stock controls at 1024x768
        controller.till.put_product(
            replace(controller.products["bread"], low_stock_threshold=10 * ONE, picture=b"\xff\xd8\xff\xd9")
        )
        controller.till.put_product(replace(controller.products["cookie"], low_stock_threshold=4 * ONE))
        view.show()
        controller.start("Alex")
        controller.category("Food")
        QTest.qWait(50)

        # Open Admin Products, filter Low stock, inspect buttons at 1024x768
        admin(controller)
        controller.toggleAdminLowStock()
        QTest.qWait(50)
        controller.pick("bread")
        QTest.qWait(50)

        btns = _visible_btns(view)
        btn_texts = [b.property("text") for b in btns]
        assert "Stock history" not in btn_texts
        in_stock_btn = next(b for b in btns if b.property("text") == "In stock: 8")
        remove_pic_btn = next(b for b in btns if b.property("text") == "Remove picture")
        in_stock_rect = in_stock_btn.mapRectToScene(QRectF(0, 0, in_stock_btn.width(), in_stock_btn.height()))
        remove_pic_rect = remove_pic_btn.mapRectToScene(QRectF(0, 0, remove_pic_btn.width(), remove_pic_btn.height()))
        assert not in_stock_rect.intersects(remove_pic_rect)
        assert QRectF(0, 0, 1024, 768).contains(in_stock_rect)
        assert QRectF(0, 0, 1024, 768).contains(remove_pic_rect)

        # Piece-item Low alert keypad hides decimal key
        controller.editThreshold()
        QTest.qWait(50)
        assert "." not in [b.property("text") for b in _visible_btns(view)]
        controller.pick("bread")
        QTest.qWait(50)

        # Tapping "In stock: 8" opens Stock history
        center = in_stock_rect.center()
        tap(view, int(center.x()), int(center.y()), after_ms=50)
        assert cast(dict[str, Any], controller.view)["admin"]["viewingHistory"] is True

        # No duplicate "Back" button in the history pane; header Back shows "< Products" and closes history
        assert "Back" not in [b.property("text") for b in _visible_btns(view)]
        hdr = header_buttons(view)
        assert "\u2039 Products" in hdr
        back_rect, back_enabled = hdr["\u2039 Products"]
        assert back_enabled is True
        tap(view, int(back_rect.center().x()), int(back_rect.center().y()), after_ms=50)
        assert cast(dict[str, Any], controller.view)["screen"] == "admin"
        assert cast(dict[str, Any], controller.view)["admin"]["viewingHistory"] is False
    finally:
        view.setSource(QUrl())
        view.close()
        controller.close()
        controller.till.close()
