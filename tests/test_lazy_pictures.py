"""Regression tests for lazy picture BLOB loading, LRU caching, and BLOB preservation."""

from __future__ import annotations

import json
import re
import secrets
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import QEventLoop, Qt, QTimer
from PySide6.QtGui import QGuiApplication, QImage
from ui_helpers import admin

from napos.data.database import connect
from napos.data.store import Store
from napos.domain.access import Person
from napos.domain.methods import OtherMethod
from napos.domain.sale import MAX_PICTURE_BYTES, Product, Sale
from napos.domain.tax import TaxSettings
from napos.services.access import hash_passcode
from napos.services.till import PICTURE_CACHE_SIZE, Till
from napos.ui.controller import Controller
from napos.ui.pictures import read_picture

_SELECTS_PICTURE_BLOB = re.compile(r"\bselect\b.*\b(p\.)?picture\b", re.IGNORECASE)


def _selects_raw_picture_blob(sql: str) -> bool:
    """True when a SQL statement selects the raw `picture` column (not `length(p.picture) > 0`)."""
    stripped = re.sub(r"length\s*\(\s*(?:p\.)?picture\s*\)", "", sql, flags=re.IGNORECASE)
    return bool(_SELECTS_PICTURE_BLOB.search(stripped))


def _make_jpeg(tmp_path: Path, name: str, color: Qt.GlobalColor) -> bytes:
    image = QImage(320, 160, QImage.Format.Format_RGB32)
    image.fill(color)
    path = tmp_path / name
    assert image.save(str(path))
    return read_picture(path)


def _wait_idle(controller: Controller, timeout_ms: int = 10000) -> None:
    waited = 0
    while waited < timeout_ms:
        loop = QEventLoop()
        QTimer.singleShot(20, loop.quit)
        loop.exec()
        waited += 20
        imp = controller.view.get("importing") or {}
        if not imp.get("busy") and not controller._bg_callbacks:
            return


def _preview_file(controller: Controller, path: Path, text: str) -> dict[str, Any]:
    path.write_text(text, encoding="utf-8")
    controller.importSelectFile(str(path))
    _wait_idle(controller)
    controller.importRunPreview()
    _wait_idle(controller)
    return dict(controller.view["importing"])


def _open_store(tmp_path: Path, products: list[Product]) -> Store:
    store = Store(connect(tmp_path / "till.db", secrets.token_bytes(32)))
    store.initialise(products, TaxSettings())
    store.put_people([Person("Alex", admin=True, passcode=hash_passcode("1234"))])
    return store


def test_product_has_picture_invariant_and_sale_line_stripping() -> None:
    p = Product("tea", "Tea", 250, "Drinks", picture=b"jpeg-bytes")
    assert p.has_picture is True
    assert p.picture == b"jpeg-bytes"

    with pytest.raises(ValueError, match="too large"):
        Product("big", "Big", 100, "Food", picture=b"x" * (MAX_PICTURE_BYTES + 1))

    sale = Sale(tax=TaxSettings())
    sale.add(p, 1000)
    assert sale.lines[0].product.picture == b""
    # Adding the same product with metadata-only lazy representation merges lines.
    lazy = Product("tea", "Tea", 250, "Drinks", has_picture=True)
    sale.add(lazy, 1000)
    assert len(sale.lines) == 1
    assert sale.lines[0].quantity == 2000


def test_till_init_and_reloads_never_select_picture_blobs(tmp_path: Path) -> None:
    pic = b"\xff\xd8\xff\xe0" + b"a" * 4096
    products = [Product(f"item-{i}", f"Item {i}", 300, "Food", stock=10_000, picture=pic) for i in range(5)]
    store = _open_store(tmp_path, products)
    store.put_method(OtherMethod("voucher", "Voucher", 0, restricted=True, same_form=True, change=False))

    traced: list[str] = []
    store.db.set_trace_callback(traced.append)
    try:
        till = Till(store)
        assert all(p.has_picture and p.picture == b"" for p in till.products.values())

        # Counted checkout
        sale = Sale(tax=till.tax)
        sale.add(till.products["item-0"], 2000)
        sale.add(till.products["item-1"], 1000)
        sale.pay_cash(sale.total)
        receipt = till.complete("chk-1", "Alex", sale)

        # Stock receive & correction
        till.receive_stock("item-0", 5000, "delivery")
        till.correct_stock("item-1", 12_000, "Stock count")

        # Eligibility update
        till.set_eligible(["item-2"], "voucher", True)

        # Refund with restock
        quote = till.quotes(receipt, [1000, 0], False)[0]
        till.refund("ref-1", receipt, "Alex", "Returned", quote, frozenset({0}), False)

        # Full reload via import_products
        till.import_products([replace(till.products["item-3"], price=350)])
    finally:
        store.db.set_trace_callback(None)
        store.db.close()

    blob_reads = [sql for sql in traced if _selects_raw_picture_blob(sql)]
    assert blob_reads == [], f"Unexpected picture BLOB SQL reads: {blob_reads}"


def test_metadata_edits_preserve_stored_picture_blob(tmp_path: Path) -> None:
    pic = b"\xff\xd8\xff\xe0" + b"preserved-jpeg" * 64
    store = _open_store(
        tmp_path,
        [Product("cheese", "Cheese", 800, "Dairy", weighed=True, unit="kg", stock=5000, tare=100, picture=pic)],
    )
    store.put_method(OtherMethod("voucher", "Voucher", 0, restricted=True, same_form=True, change=False))
    till = Till(store)
    try:
        assert till.products["cheese"].has_picture is True
        assert till.products["cheese"].picture == b""

        # Edit price, name, category, tare
        edited = replace(
            till.products["cheese"],
            name="Aged Cheese",
            price=950,
            category="Deli",
            tare=250,
        )
        till.put_product(edited, actor="Admin")
        assert store.product_picture("cheese") == pic
        assert till.products["cheese"].has_picture is True
        assert till.picture("cheese") == pic

        # Verify audit entry recorded has_picture=True
        audit_row = store.db.execute("SELECT before, after FROM catalog_audit WHERE product_key = 'cheese'").fetchone()
        assert audit_row is not None
        assert json.loads(audit_row[0])["has_picture"] is True
        assert json.loads(audit_row[1])["has_picture"] is True

        # Edit eligibility and stock
        till.set_eligible(["cheese"], "voucher", True)
        till.receive_stock("cheese", 1000, "delivery")
        till.correct_stock("cheese", 4000, "Stock count")
        assert store.product_picture("cheese") == pic
        assert till.picture("cheese") == pic
    finally:
        till.close()


def test_add_replace_and_remove_picture_invalidate_cache(tmp_path: Path) -> None:
    pic1 = b"\xff\xd8\xff\xe0one"
    pic2 = b"\xff\xd8\xff\xe0two"
    pic3 = b"\xff\xd8\xff\xe0three"
    store = _open_store(tmp_path, [Product("mug", "Mug", 500, "Goods")])
    till = Till(store)
    try:
        assert not till.products["mug"].has_picture
        assert till.picture("mug") == b""

        # Add picture
        till.put_product(replace(till.products["mug"], picture=pic1))
        assert till.products["mug"].has_picture
        assert till.products["mug"].picture == b""
        assert till.picture("mug") == pic1
        assert "mug" in till._pictures

        # Replace picture via put_product -> cache invalidated immediately
        till.put_product(replace(till.products["mug"], picture=pic2))
        assert "mug" not in till._pictures
        assert till.picture("mug") == pic2
        assert store.product_picture("mug") == pic2

        # Replace picture via import_products -> cache invalidated immediately
        till.import_products([replace(till.products["mug"], picture=pic3)])
        assert "mug" not in till._pictures
        assert till.picture("mug") == pic3
        assert store.product_picture("mug") == pic3

        # Remove picture -> clears SQLCipher column and invalidates cache
        till.put_product(replace(till.products["mug"], picture=b"", has_picture=False))
        assert "mug" not in till._pictures
        assert not till.products["mug"].has_picture
        assert till.picture("mug") == b""
        assert store.product_picture("mug") == b""
    finally:
        till.close()


def test_bounded_lru_picture_cache_eviction_and_hits(tmp_path: Path) -> None:
    total = PICTURE_CACHE_SIZE + 6
    products = [
        Product(f"p-{i:03d}", f"Product {i}", 100, "Cat", picture=f"jpeg-{i:03d}".encode()) for i in range(total)
    ]
    store = _open_store(tmp_path, products)
    till = Till(store)
    try:
        for i in range(total):
            assert till.picture(f"p-{i:03d}") == f"jpeg-{i:03d}".encode()
        assert len(till._pictures) == PICTURE_CACHE_SIZE
        # Oldest 6 evicted
        for i in range(6):
            assert f"p-{i:03d}" not in till._pictures
        assert "p-006" in till._pictures

        # Cache hit touches p-006 without querying SQLCipher
        traced: list[str] = []
        store.db.set_trace_callback(traced.append)
        try:
            assert till.picture("p-006") == b"jpeg-006"
        finally:
            store.db.set_trace_callback(None)
        assert traced == []

        # Fetching p-000 now evicts p-007 (since p-006 was just touched)
        assert till.picture("p-000") == b"jpeg-000"
        assert "p-006" in till._pictures
        assert "p-007" not in till._pictures
    finally:
        till.close()


def test_sell_page_loads_only_visible_pictures_and_csv_export_import_round_trip(tmp_path: Path) -> None:
    if QGuiApplication.instance() is None:
        QGuiApplication([])
    red = _make_jpeg(tmp_path, "red.png", Qt.GlobalColor.red)
    blue = _make_jpeg(tmp_path, "blue.png", Qt.GlobalColor.blue)
    products = [Product(f"item-{i:02d}", f"Item {i:02d}", 200 + i, "Bakery", picture=red) for i in range(20)]
    store = _open_store(tmp_path, products)
    till = Till(store)
    controller = Controller(till)
    try:
        controller.start("Alex")
        tiles = controller.view["tiles"]
        assert len(tiles) == 16
        assert all(tile["picture"].startswith("data:image/jpeg;base64,") for tile in tiles)
        # Off-page items (16..19) were not loaded into the LRU cache
        assert len(till._pictures) == 16
        for i in range(16, 20):
            assert f"item-{i:02d}" not in till._pictures

        # Export catalogue on main+worker thread: writes sidecar JPEGs despite lazy products
        admin(controller, "import")
        export_dir = tmp_path / "export"
        export_dir.mkdir()
        controller._importer.browse(export_dir)
        controller.exportCatalog()
        _wait_idle(controller)
        exported_csv = export_dir / "napos-catalogue-export.csv"
        assert exported_csv.is_file()
        sidecar_dirs = list(export_dir.glob("napos-pictures-*"))
        assert len(sidecar_dirs) == 1
        assert len(list(sidecar_dirs[0].glob("*.jpg"))) == 20

        # Re-importing the exact exported CSV reports all 20 rows unchanged (pictures match)
        same_preview = _preview_file(controller, exported_csv, exported_csv.read_text(encoding="utf-8"))
        assert same_preview["unchangedCount"] == 20
        assert same_preview["updateCount"] == 0

        # Importing a different picture reports "picture changed"
        (export_dir / "blue.jpg").write_bytes(blue)
        diff_csv = "key,name,price,category,picture\nitem-00,Item 00,2.00,Bakery,blue.jpg\n"
        diff_preview = _preview_file(controller, export_dir / "diff.csv", diff_csv)
        assert diff_preview["updateCount"] == 1
        assert "picture changed" in diff_preview["previewRows"][0]["detail"]
    finally:
        controller.close()
        till.close()
