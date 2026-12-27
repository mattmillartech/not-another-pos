"""Unit and persistence tests for preset, live scale, and manual tare weights."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from sqlcipher3 import dbapi2 as sqlcipher  # type: ignore[import-untyped]

from napos.data.database import MIGRATIONS, connect
from napos.data.keys import create_key
from napos.data.store import Store
from napos.domain.discount import Discount
from napos.domain.reports import ReceiptLine, format_receipt_line
from napos.domain.sale import Product, Sale
from napos.domain.scale import (
    TARE_MANUAL,
    TARE_PRESET,
    TARE_SCALE,
    ScaleReading,
    ScaleSimulator,
    WeighSettings,
    check_reading,
)
from napos.domain.tax import TaxRate, TaxSettings

STRAWBERRIES = Product("strawberries", "Strawberries", 1200, "By weight", weighed=True, unit="kg", tare=25)
OATS = Product("oats", "Bulk oats", 640, "By weight", weighed=True, unit="kg")
BREAD = Product("bread", "Bread loaf", 650, "Food")


def test_product_and_line_validate_tare() -> None:
    with pytest.raises(ValueError):
        Product("bad", "Bad", 500, "By weight", weighed=True, unit="kg", tare=-1)
    with pytest.raises(ValueError):
        Product("piece", "Piece", 500, "Food", weighed=False, tare=10)

    sale = Sale()
    with pytest.raises(ValueError):
        sale.add_weighed(STRAWBERRIES, gross_weight=25, tare_weight=25, tare_source=TARE_PRESET)
    with pytest.raises(ValueError):
        sale.add_weighed(STRAWBERRIES, gross_weight=20, tare_weight=25, tare_source=TARE_PRESET)
    with pytest.raises(ValueError):
        sale.add(STRAWBERRIES, 500, tare_weight=25, tare_source="")


def test_fixed_point_net_weight_pricing_discount_tax_and_partial_refund(tmp_path: Path) -> None:
    key = create_key(tmp_path / "till.key")
    store = Store(connect(tmp_path / "till.db", key))
    tax = TaxSettings(enabled=True, included=False, rates=(TaxRate("std", "Standard", 1000),), default="std")
    store.put_tax_settings(tax)
    store.put_product(STRAWBERRIES)

    # Gross 0.525 kg - 0.025 kg preset tare = 0.500 kg net @ $12.00/kg = $6.00 shelf
    # 10% discount -> $0.60 off -> $5.40 taxable -> $0.54 tax -> $5.94 total
    sale = Sale(tax=tax)
    sale.add_weighed(STRAWBERRIES, gross_weight=525, tare_weight=25, tare_source=TARE_PRESET)
    sale.set_discount(Discount("10% off", points=1000))
    assert sale.lines[0].quantity == 500
    assert sale.lines[0].gross_weight == 525
    assert sale.lines[0].tare_weight == 25
    assert sale.lines[0].tare_source == TARE_PRESET
    assert sale.shelf_total == 600
    assert sale.discount_total == 60
    assert sale.tax_total == 54
    assert sale.total == 594

    sale.pay_exact("Debit", sale.total)
    number = store.save_sale("tare-sale-1", "Alex", sale)

    # Updating the product's preset tare later must not alter the saved sale line.
    store.put_product(replace(STRAWBERRIES, tare=40))
    report = store.weighed_sales_report()
    assert len(report) == 1
    row = report[0]
    assert (row.gross_weight, row.tare_weight, row.net_weight, row.tare_source) == (525, 25, 500, TARE_PRESET)
    assert (row.line_total, row.discount, row.tax) == (594, 60, 54)

    # Partial refund of 0.250 kg (half of net 0.500 kg) -> $2.97, then remaining 0.250 kg -> $2.97.
    past = store.past_sale(number)
    assert past.lines[0].quantity == 500
    assert past.gross_weights == [525]
    assert past.tare_weights == [25]
    assert past.tare_sources == [TARE_PRESET]

    q1 = store.quotes(number, [250])[0]
    assert q1.choice.money == 297
    store.save_refund("ref-1", number, "Alex", "Half spoiled", q1)

    q2 = store.quotes(number, [250])[0]
    assert q2.choice.money == 297
    store.save_refund("ref-2", number, "Alex", "Rest spoiled", q2)

    # Cannot refund beyond net weight (500), even though gross was 525.
    with pytest.raises(ValueError):
        store.quotes(number, [1])

    # Original sale line remains immutable.
    assert store.weighed_sales_report()[0].gross_weight == 525
    assert store.weighed_sales_report()[0].tare_weight == 25
    assert store.weighed_sales_report()[0].net_weight == 500


def test_tax_included_net_weight_pricing() -> None:
    tax = TaxSettings(enabled=True, included=True, rates=(TaxRate("std", "Standard", 1000),), default="std")
    sale = Sale(tax=tax)
    # Gross 1.150 kg - 0.150 kg scale tare = 1.000 kg net @ $6.40/kg = $6.40 tax-included
    sale.add_weighed(OATS, gross_weight=1150, tare_weight=150, tare_source=TARE_SCALE)
    assert sale.total == 640
    assert sale.tax_total == 58  # 640 - round(640 / 1.1)


def test_scale_reading_validation() -> None:
    now = 1000.0
    assert check_reading(None, "kg", now)[1] == "No reading from the scale."
    assert check_reading(ScaleReading(500, "kg", True, now - 6.0), "kg", now)[1] == "Scale reading is stale."
    assert check_reading(ScaleReading(500, "kg", False, now), "kg", now)[1] == "Wait for the scale to settle."
    assert check_reading(ScaleReading(500, "lb", True, now), "kg", now)[1] == "Scale is in lb, expected kg."
    assert check_reading(ScaleReading(0, "kg", True, now), "kg", now)[1] == "Place item on the scale."
    assert check_reading(ScaleReading(500, "kg", True, now), "kg", now) == (500, "")

    sim = ScaleSimulator(clock=lambda: now)
    sim.set_reading(250, unit="kg", stable=True)
    assert sim.read() == ScaleReading(250, "kg", True, now)
    sim.set_connected(False)
    assert sim.read() is None


def test_migration_from_v4_preserves_catalog_and_sales(tmp_path: Path) -> None:
    key = create_key(tmp_path / "till.key")
    db_path = tmp_path / "till.db"

    # Build a v4 database directly using migrations 1..4.
    conn = sqlcipher.connect(str(db_path), isolation_level=None)
    conn.execute(f"PRAGMA key = \"x'{key.hex()}'\"")
    for idx in range(4):
        conn.execute("BEGIN IMMEDIATE")
        for stmt in MIGRATIONS[idx].split(";"):
            if stmt.strip():
                conn.execute(stmt)
        conn.execute(f"PRAGMA user_version = {idx + 1}")
        conn.execute("COMMIT")
    conn.execute(
        "INSERT INTO product (key, name, price, category, weighed, unit, counted, voucher_ok, tax, hidden)"
        " VALUES ('cheese', 'Cheese', 1899, 'By weight', 1, 'kg', 0, 1, '', 0)"
    )
    conn.execute(
        "INSERT INTO sale (id, checkout, at, clerk, total, rounding, discount, discount_label)"
        " VALUES (1, 'old-chk', '2026-01-01T10:00:00+00:00', 'Alex', 950, 0, 0, '')"
    )
    conn.execute(
        "INSERT INTO sale_line (sale_id, position, product_key, name, price, unit, quantity, net,"
        " typed_weight, voucher_ok, tax_points, tax, tax_included, discount)"
        " VALUES (1, 0, 'cheese', 'Cheese', 1899, 'kg', 500, 950, 1, 1, 0, 0, 0, 0)"
    )
    conn.close()

    # Reopen through connect() to trigger Migration 5 (with automatic backup).
    migrated = connect(db_path, key)
    assert migrated.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)
    assert (tmp_path / f"till.db.before-{len(MIGRATIONS)}-from-4").exists()

    store = Store(migrated)
    products = {p.key: p for p in store.products()}
    assert products["cheese"].tare == 0
    assert products["cheese"].price == 1899

    rows = store.weighed_sales_report()
    assert len(rows) == 1
    assert (rows[0].gross_weight, rows[0].tare_weight, rows[0].net_weight, rows[0].tare_source) == (500, 0, 500, "")
    migrated.close()


def test_catalogue_export_and_import_includes_tare_and_excludes_sales(tmp_path: Path) -> None:
    key1 = create_key(tmp_path / "k1.key")
    store1 = Store(connect(tmp_path / "s1.db", key1))
    store1.put_product(STRAWBERRIES)
    store1.put_product(BREAD)

    sale = Sale()
    sale.add_weighed(STRAWBERRIES, gross_weight=525, tare_weight=25, tare_source=TARE_PRESET)
    sale.pay_exact("Debit", sale.total)
    store1.save_sale("chk-1", "Alex", sale)

    exported = store1.export_catalogue()
    assert set(exported.keys()) == {"version", "products"}
    assert exported["products"][0]["tare"] == 25
    assert exported["products"][1]["tare"] == 0

    key2 = create_key(tmp_path / "k2.key")
    store2 = Store(connect(tmp_path / "s2.db", key2))
    store2.import_catalogue(exported)
    imported = {p.key: p for p in store2.products()}
    assert imported["strawberries"].tare == 25
    assert imported["bread"].tare == 0
    assert store2.sale_count() == 0


def test_weigh_settings_and_receipt_line_formatting(tmp_path: Path) -> None:
    key = create_key(tmp_path / "till.key")
    store = Store(connect(tmp_path / "till.db", key))
    assert store.weigh_settings() == WeighSettings(False, False)

    store.put_weigh_settings(WeighSettings(manual_weight_admin=True, manual_tare_admin=True))
    assert store.weigh_settings() == WeighSettings(True, True)

    tared = format_receipt_line(
        ReceiptLine("Strawberries", "kg", 500, 525, 25, TARE_MANUAL, True, 600)
    )
    assert "Net 0.5 kg" in tared
    assert "Gross 0.525 kg" in tared
    assert "Tare 0.025 kg Manual" in tared
    assert "Typed" in tared
    assert "$6.00" in tared
