"""Unit and persistence tests for preset, live scale, and manual tare weights."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from sqlcipher3 import dbapi2 as sqlcipher  # type: ignore[import-untyped]

from napos.data import database
from napos.data.database import MIGRATIONS, connect
from napos.data.keys import create_key
from napos.data.store import Store
from napos.domain.discount import Discount
from napos.domain.receipt import ReceiptLine, format_receipt_line
from napos.domain.sale import Product, Sale
from napos.domain.scale import (
    MAX_READING_AGE,
    TARE_MANUAL,
    TARE_PRESET,
    TARE_SCALE,
    ScaleReading,
    ScaleSimulator,
    WeighSettings,
    check_reading,
    scale_time,
)
from napos.domain.tax import TaxRate, TaxSettings

STRAWBERRIES = Product("strawberries", "Strawberries", 1200, "By weight", weighed=True, unit="kg", tare=25)
OATS = Product("oats", "Bulk oats", 640, "By weight", weighed=True, unit="kg")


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
    saved = "SELECT gross_weight, tare_weight, quantity, tare_source, net, discount, tax FROM sale_line"
    assert store.db.execute(saved).fetchall() == [(525, 25, 500, TARE_PRESET, 594, 60, 54)]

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
    assert store.db.execute(saved).fetchall() == [(525, 25, 500, TARE_PRESET, 594, 60, 54)]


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
    assert check_reading(ScaleReading(500, "kg", True, now + 0.1), "kg", now) == (None, "Scale reading is stale.")
    assert check_reading(ScaleReading(500, "kg", True, now - MAX_READING_AGE), "kg", now) == (500, "")
    assert check_reading(ScaleReading(500, "kg", False, now), "kg", now)[1] == "Wait for the scale to settle."
    assert check_reading(ScaleReading(500, "lb", True, now), "kg", now) == (227, "")
    assert check_reading(ScaleReading(0, "kg", True, now), "kg", now)[1] == "Place item on the scale."
    assert check_reading(ScaleReading(500, "kg", True, now), "kg", now) == (500, "")

    sim = ScaleSimulator(clock=lambda: now)
    sim.set_reading(250, unit="kg", stable=True)
    assert sim.read() == ScaleReading(250, "kg", True, now)
    sim.set_connected(False)
    assert sim.read() is None


def test_scale_simulator_live_mode_refreshes_timestamp() -> None:
    clock = [1000.0]
    live_sim = ScaleSimulator(clock=lambda: clock[0], live=True)
    static_sim = ScaleSimulator(clock=lambda: clock[0])
    live_sim.set_reading(350, unit="kg", stable=True)
    static_sim.set_reading(350, unit="kg", stable=True)

    clock[0] += MAX_READING_AGE + 1.0

    live_reading = live_sim.read()
    assert live_reading == ScaleReading(350, "kg", True, clock[0])
    assert check_reading(live_reading, "kg", clock[0]) == (350, "")

    static_reading = static_sim.read()
    assert static_reading == ScaleReading(350, "kg", True, 1000.0)
    assert check_reading(static_reading, "kg", clock[0]) == (None, "Scale reading is stale.")

    live_sim.clear()
    assert live_sim.read() is None
    live_sim.set_reading(350, unit="kg", stable=True)
    live_sim.set_connected(False)
    assert live_sim.read() is None


def test_scale_simulator_defaults_to_monotonic_clock() -> None:
    before = scale_time()
    sim = ScaleSimulator()
    sim.set_reading(425, unit="kg", stable=True)
    reading = sim.read()
    after = scale_time()
    assert sim._clock is scale_time
    assert reading is not None
    assert before <= reading.at <= after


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
    assert products["cheese"].tare == 0 and products["cheese"].picture == b""
    assert products["cheese"].price == 1899

    past = store.past_sale(1)
    assert (past.gross_weights, past.tare_weights, past.tare_sources) == ([500], [0], [""])
    migrated.close()


def test_weigh_settings_and_receipt_line_formatting(tmp_path: Path) -> None:
    key = create_key(tmp_path / "till.key")
    store = Store(connect(tmp_path / "till.db", key))
    assert store.weigh_settings() == WeighSettings(False, False)

    store.put_weigh_settings(WeighSettings(manual_weight_admin=True, manual_tare_admin=True))
    assert store.weigh_settings() == WeighSettings(True, True)

    tared = format_receipt_line(ReceiptLine("Strawberries", "kg", 500, 525, 25, TARE_MANUAL, True, 600))
    assert "Net 0.5 kg" in tared
    assert "Gross 0.525 kg" in tared
    assert "Tare 0.025 kg Manual" in tared
    assert "Typed" in tared
    assert "$6.00" in tared


def test_line_features_are_saved_and_refunded_together(tmp_path: Path) -> None:
    store = Store(connect(tmp_path / "till.db", create_key(tmp_path / "till.key")))
    store.put_product(replace(STRAWBERRIES, stock=5000))
    sale = Sale()
    sale.add_custom(1000, "Basket")
    sale.add_weighed(replace(STRAWBERRIES, stock=5000), 525, 25, TARE_PRESET, typed_weight=True)
    sale.set_line_discount(0, "percent", 1000, "Code 555")  # 9.00
    sale.set_line_discount(1, "override", 1000, "Admin")  # 0.5 kg at 10.00 = 5.00
    sale.set_discount(Discount("Code 777", amount=140))  # shared 0.90 and 0.50
    sale.pay_exact("Debit", 1260)
    number = store.save_sale("all", "Alex", sale)
    rows = store.db.execute(
        "SELECT quantity, net, discount_cents, discount_label, gross_weight, tare_weight FROM sale_line ORDER BY position"
    ).fetchall()
    assert rows == [(1000, 810, 100, "Discount code", 0, 0), (500, 450, 100, "Admin", 525, 25)]
    assert store.stock("strawberries") == 4500  # the container is not stock
    quote = store.quotes(number, [1000, 500])[0]
    assert quote.handover.other[0].amount == 1260
    store.save_refund("r", number, "Alex", "Damaged", quote, frozenset({0, 1}))
    assert store.stock("strawberries") == 5000


def test_custom_amounts_from_before_tares_get_no_weight(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    key = create_key(tmp_path / "till.key")
    with monkeypatch.context() as old:
        old.setattr(database, "MIGRATIONS", MIGRATIONS[:7])
        db = connect(tmp_path / "till.db", key)
        db.execute("INSERT INTO sale (id, checkout, at, clerk, total, rounding) VALUES (1, 'c', 'then', 'Alex', 5, 0)")
        db.execute(
            "INSERT INTO sale_line (sale_id, position, product_key, name, price, unit, quantity, net, typed_weight,"
            " voucher_ok, tax_points, tax, tax_included) VALUES (1, 0, '', 'Basket', 5, 'each', 1000, 5, 0, 0, 0, 0, 0)"
        )
        db.close()
    assert Store(connect(tmp_path / "till.db", key)).past_sale(1).gross_weights == [0]

@pytest.mark.parametrize(
    "source,target,expected",
    [
        ("kg", "kg", 1000),
        ("kg", "lb", 2205),
        ("kg", "g", 1_000_000),
        ("kg", "oz", 35_274),
        ("lb", "kg", 454),
        ("lb", "lb", 1000),
        ("lb", "g", 453_592),
        ("lb", "oz", 16_000),
        ("g", "kg", 1),
        ("g", "lb", 2),
        ("g", "g", 1000),
        ("g", "oz", 35),
        ("oz", "kg", 28),
        ("oz", "lb", 63),
        ("oz", "g", 28_350),
        ("oz", "oz", 1000),
    ],
)
def test_scale_conversion_all_unit_pairs(source: str, target: str, expected: int) -> None:
    assert check_reading(ScaleReading(1000, source.upper(), True, 1.0), target, 1.0) == (expected, "")


@pytest.mark.parametrize(
    "weight,source,target,expected",
    [
        (499, "g", "kg", None),
        (500, "g", "kg", 1),
        (501, "g", "kg", 1),
        (1499, "g", "kg", 1),
        (1500, "g", "kg", 2),
        (1000, "oz", "lb", 63),
        (2000, "oz", "lb", 125),
        (0, "lb", "kg", None),
        (-500, "lb", "kg", None),
    ],
)
def test_scale_conversion_rounding_and_nonpositive(weight: int, source: str, target: str, expected: int | None) -> None:
    value, fault = check_reading(ScaleReading(weight, source, True, 1.0), target, 1.0)
    assert value == expected
    assert fault == ("Place item on the scale." if expected is None else "")


@pytest.mark.parametrize("tare_source", [TARE_PRESET, TARE_SCALE])
def test_converted_weight_persists_in_pricing_unit(tmp_path: Path, tare_source: str) -> None:
    store = Store(connect(tmp_path / "till.db", create_key(tmp_path / "till.key")))
    store.put_product(STRAWBERRIES)
    gross, fault = check_reading(ScaleReading(1157, "lb", True, 1.0), "kg", 1.0)
    assert (gross, fault) == (525, "")
    captured_tare, fault = check_reading(ScaleReading(55, "lb", True, 1.0), "kg", 1.0)
    assert (captured_tare, fault) == (25, "")
    tare = STRAWBERRIES.tare if tare_source == TARE_PRESET else captured_tare
    assert gross is not None and tare is not None
    sale = Sale()
    sale.add_weighed(STRAWBERRIES, gross, tare, tare_source)
    line = sale.lines[0]
    assert (line.gross_weight, line.tare_weight, line.quantity, sale.total) == (525, 25, 500, 600)
    sale.pay_exact("Debit", sale.total)
    number = store.save_sale("converted-sale", "Alex", sale)
    assert store.db.execute("SELECT unit, gross_weight, tare_weight, quantity, net FROM sale_line").fetchall() == [
        ("kg", 525, 25, 500, 600)
    ]
    past = store.past_sale(number)
    assert past.lines[0].quantity == 500
    assert (past.gross_weights, past.tare_weights, past.tare_sources) == ([525], [25], [tare_source])
    assert "Net 0.5 kg" in format_receipt_line(
        ReceiptLine("Strawberries", "kg", 500, 525, 25, tare_source, False, 600)
    )
    quote = store.quotes(number, [250])[0]
    assert quote.choice.money == 300
    store.save_refund("converted-refund", number, "Alex", "Half returned", quote)
    assert store.quotes(number, [250])[0].choice.money == 300
    store.db.close()
