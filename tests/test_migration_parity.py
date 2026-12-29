"""Full migration parity matrix and non-empty milestone upgrade tests.

Every prior schema version from v1 through len(MIGRATIONS) - 1 must upgrade cleanly to
match a fresh database's schema, pass PRAGMA integrity_check, and pass PRAGMA foreign_key_check.
Adding a new entry to MIGRATIONS automatically expands the matrix.
"""

from __future__ import annotations

import difflib
import secrets
from pathlib import Path

import pytest

from napos.data import database
from napos.data.database import MIGRATIONS, Connection, DamagedDatabase, connect, open_encrypted
from napos.data.store import Store


def _normalize_sql(sql: str) -> str:
    """Collapse whitespace so formatting-only SQLite DDL differences do not mask real drift."""
    return " ".join(sql.split())


def _normalized_schema(db: Connection) -> list[tuple[str, str, str, str]]:
    """Return normalized (type, name, tbl_name, sql) rows from sqlite_master excluding internal tables."""
    rows = db.execute(
        "SELECT type, name, tbl_name, sql FROM sqlite_master"
        " WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%'"
        " ORDER BY type, name"
    ).fetchall()
    return [(obj_type, name, tbl_name, _normalize_sql(sql)) for obj_type, name, tbl_name, sql in rows]


def _format_schema_diff(
    version: int,
    upgraded: list[tuple[str, str, str, str]],
    fresh: list[tuple[str, str, str, str]],
) -> str:
    upgraded_lines = [f"{t} {n} ({tbl}): {sql}" for t, n, tbl, sql in upgraded]
    fresh_lines = [f"{t} {n} ({tbl}): {sql}" for t, n, tbl, sql in fresh]
    diff = "\n".join(
        difflib.unified_diff(
            fresh_lines,
            upgraded_lines,
            fromfile=f"fresh (v{len(MIGRATIONS)})",
            tofile=f"upgraded from v{version}",
            lineterm="",
        )
    )
    return f"Schema drift when upgrading from v{version} to v{len(MIGRATIONS)}:\n{diff}"


def _create_at_version(folder: Path, version: int) -> tuple[Path, bytes]:
    """Create and close an encrypted SQLCipher database at schema `version`."""
    path = folder / f"v{version}.db"
    key = secrets.token_bytes(32)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(database, "MIGRATIONS", MIGRATIONS[:version])
        db = connect(path, key)
    db.close()
    return path, key


@pytest.fixture(scope="session")
def fresh_reference_schema(tmp_path_factory: pytest.TempPathFactory) -> tuple[int, list[tuple[str, str, str, str]]]:
    """Build one fresh encrypted database per test session as the canonical schema reference."""
    folder = tmp_path_factory.mktemp("fresh_migration_reference")
    db = connect(folder / "fresh.db", secrets.token_bytes(32))
    try:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        assert version == len(MIGRATIONS)
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        return version, _normalized_schema(db)
    finally:
        db.close()


@pytest.mark.parametrize("start_version", range(1, len(MIGRATIONS)), ids=lambda v: f"v{v}")
def test_migration_parity_from_every_prior_version(
    tmp_path: Path,
    fresh_reference_schema: tuple[int, list[tuple[str, str, str, str]]],
    start_version: int,
) -> None:
    expected_version, expected_schema = fresh_reference_schema
    path, key = _create_at_version(tmp_path, start_version)

    upgraded = connect(path, key)
    try:
        actual_version = upgraded.execute("PRAGMA user_version").fetchone()[0]
        assert actual_version == expected_version, (
            f"v{start_version} upgraded to user_version {actual_version}, expected {expected_version}"
        )
        actual_schema = _normalized_schema(upgraded)
        assert actual_schema == expected_schema, _format_schema_diff(start_version, actual_schema, expected_schema)
        assert upgraded.execute("PRAGMA integrity_check").fetchall() == [("ok",)], (
            f"PRAGMA integrity_check failed after upgrading from v{start_version}"
        )
        fk_violations = upgraded.execute("PRAGMA foreign_key_check").fetchall()
        assert fk_violations == [], (
            f"PRAGMA foreign_key_check failed after upgrading from v{start_version}: {fk_violations}"
        )
    finally:
        upgraded.close()


def _seed_milestone(db: Connection, version: int) -> None:
    """Populate realistic rows available at `version` before running subsequent migrations."""
    db.execute("INSERT INTO setting (name, value) VALUES ('setup.done', '1')")
    db.execute(
        "INSERT INTO product (key, name, price, category, weighed, unit, counted, tax)"
        " VALUES ('coffee', 'Coffee', 450, 'Drinks', 0, '', 1, '')"
    )
    db.execute(
        "INSERT INTO sale (id, checkout, at, clerk, total, rounding)"
        " VALUES (1, 'chk-1', '2026-01-15T10:30:00', 'Alex', 450, 0)"
    )
    if version < 17:
        db.execute(
            "INSERT INTO sale_line"
            " (sale_id, position, product_key, name, price, unit, quantity, net, typed_weight,"
            "  voucher_ok, tax_points, tax, tax_included)"
            " VALUES (1, 0, 'coffee', 'Coffee', 450, '', 1000, 450, 0, 0, 0, 0, 0)"
        )
    else:
        db.execute(
            "INSERT INTO sale_line"
            " (sale_id, position, product_key, name, price, unit, quantity, net, typed_weight,"
            "  tax_points, tax, tax_included)"
            " VALUES (1, 0, 'coffee', 'Coffee', 450, '', 1000, 450, 0, 0, 0, 0)"
        )
    db.execute(
        "INSERT INTO payment"
        " (sale_id, position, method, applied, received, vouchers, denomination, restricted, same_form)"
        " VALUES (1, 0, 'Cash', 450, 500, 0, 0, 0, 0)"
    )
    db.execute(
        "INSERT INTO stock_movement (product_key, at, kind, quantity, sale_id, note)"
        " VALUES ('coffee', '2026-01-15T10:30:00', 'received', 5000, NULL, 'opening stock')"
    )
    if version >= 10:
        db.execute(
            "INSERT INTO parked_cart (id, checkout, at, clerk, note)"
            " VALUES (1, 'park-1', '2026-01-15T10:35:00', 'Alex', 'hold')"
        )
    if version >= 17:
        db.execute(
            "INSERT INTO payment_method (key, name, denomination, restricted, same_form, gives_change, active)"
            " VALUES ('coupon', 'Local coupon', 500, 0, 1, 0, 1)"
        )
    if version >= 20:
        db.execute(
            "INSERT INTO catalog_audit (at, actor, product_key, kind, decision)"
            " VALUES ('2026-01-15T10:40:00', 'Admin', 'coffee', 'change', 'approved')"
        )
    if version >= 35:
        db.execute("UPDATE product SET cost = 150 WHERE key = 'coffee'")
    if version >= 39:
        db.execute(
            "INSERT INTO customer (id, name, phone, email, note, active, created_at)"
            " VALUES (1, 'Ada Lovelace', '555-0100', 'ada@example.com', 'regular', 1, '2026-01-15T10:45:00')"
        )


@pytest.mark.parametrize("milestone", [1, 10, 17, 20, 27, 35, 39], ids=lambda v: f"v{v}")
def test_non_empty_milestone_upgrade_preserves_data_and_integrity(
    tmp_path: Path,
    fresh_reference_schema: tuple[int, list[tuple[str, str, str, str]]],
    milestone: int,
) -> None:
    expected_version, expected_schema = fresh_reference_schema
    path = tmp_path / f"seeded-v{milestone}.db"
    key = secrets.token_bytes(32)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(database, "MIGRATIONS", MIGRATIONS[:milestone])
        db = connect(path, key)
        _seed_milestone(db, milestone)
        db.close()

    upgraded = connect(path, key)
    try:
        assert upgraded.execute("PRAGMA user_version").fetchone()[0] == expected_version
        actual_schema = _normalized_schema(upgraded)
        assert actual_schema == expected_schema, _format_schema_diff(milestone, actual_schema, expected_schema)
        assert upgraded.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert upgraded.execute("PRAGMA foreign_key_check").fetchall() == []

        store = Store(upgraded)
        products = {product.key: product for product in store.products()}
        assert "coffee" in products
        assert products["coffee"].name == "Coffee"
        assert products["coffee"].price == 450
        assert products["coffee"].stock == 5000
        if milestone >= 35:
            assert products["coffee"].cost == 150

        past = store.past_sale(1)
        assert len(past.lines) == 1
        assert past.lines[0].net == 450
        assert past.lines[0].quantity == 1000
        assert len(past.tenders) == 1
        assert past.tenders[0].applied == 450
        assert upgraded.execute("SELECT checkout, clerk, total FROM sale WHERE id = 1").fetchone() == (
            "chk-1",
            "Alex",
            450,
        )

        if milestone >= 10:
            assert upgraded.execute("SELECT checkout, note FROM parked_cart WHERE id = 1").fetchone() == (
                "park-1",
                "hold",
            )
        if milestone >= 17:
            assert upgraded.execute(
                "SELECT name, denomination FROM payment_method WHERE key = 'coupon'"
            ).fetchone() == (
                "Local coupon",
                500,
            )
        if milestone >= 20:
            assert upgraded.execute("SELECT actor, product_key FROM catalog_audit").fetchall() == [("Admin", "coffee")]
        if milestone >= 39:
            assert upgraded.execute("SELECT name, email FROM customer WHERE id = 1").fetchone() == (
                "Ada Lovelace",
                "ada@example.com",
            )
    finally:
        upgraded.close()


def test_migration_with_broken_foreign_keys_fails_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    start_version = len(MIGRATIONS)
    path, key = _create_at_version(tmp_path, start_version)
    older_1 = tmp_path / f"{path.name}.before-2-from-1"
    older_2 = tmp_path / f"{path.name}.before-3-from-2"
    older_1.write_bytes(b"old-1")
    older_2.write_bytes(b"old-2")

    broken_step = """
        PRAGMA defer_foreign_keys = ON;
        INSERT INTO stored_value_balance (code, balance) VALUES ('missing-card', 500);
    """
    monkeypatch.setattr(database, "MIGRATIONS", (*MIGRATIONS, broken_step))

    with pytest.raises(
        DamagedDatabase,
        match=r"failed foreign key check after upgrade: stored_value_balance \(1\)",
    ):
        connect(path, key)

    db = open_encrypted(path, key)
    try:
        assert db.execute("PRAGMA user_version").fetchone()[0] == start_version
    finally:
        db.close()
    assert older_1.exists()
    assert older_2.exists()
    assert (tmp_path / f"{path.name}.before-{start_version + 1}-from-{start_version}").exists()
