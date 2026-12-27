"""Open the encrypted database and bring its schema up to date."""

from __future__ import annotations

import secrets
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlcipher3 import dbapi2 as sqlcipher  # type: ignore[import-untyped]

Connection = Any  # sqlcipher3 ships no type information

MIGRATIONS = (
    # 1: catalogue, sales, refunds and stock
    """
    CREATE TABLE product (
        key TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        price INTEGER NOT NULL CHECK (price >= 0),
        category TEXT NOT NULL,
        weighed INTEGER NOT NULL DEFAULT 0,
        unit TEXT NOT NULL DEFAULT '',
        counted INTEGER NOT NULL DEFAULT 0,
        voucher_ok INTEGER NOT NULL DEFAULT 0,
        tax TEXT NOT NULL DEFAULT ''
    );
    CREATE TABLE tax_rate (
        key TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        points INTEGER NOT NULL CHECK (points >= 0)
    );
    CREATE TABLE setting (
        name TEXT PRIMARY KEY,
        value TEXT NOT NULL
    );
    CREATE TABLE sale (
        id INTEGER PRIMARY KEY,
        checkout TEXT NOT NULL UNIQUE,
        at TEXT NOT NULL,
        clerk TEXT NOT NULL,
        total INTEGER NOT NULL,
        rounding INTEGER NOT NULL
    );
    CREATE TABLE sale_line (
        sale_id INTEGER NOT NULL REFERENCES sale(id),
        position INTEGER NOT NULL,
        product_key TEXT NOT NULL,
        name TEXT NOT NULL,
        price INTEGER NOT NULL,
        unit TEXT NOT NULL,
        quantity INTEGER NOT NULL CHECK (quantity > 0),
        net INTEGER NOT NULL,
        typed_weight INTEGER NOT NULL,
        voucher_ok INTEGER NOT NULL,
        tax_points INTEGER NOT NULL,
        tax INTEGER NOT NULL,
        tax_included INTEGER NOT NULL,
        PRIMARY KEY (sale_id, position)
    );
    CREATE TABLE payment (
        sale_id INTEGER NOT NULL REFERENCES sale(id),
        position INTEGER NOT NULL,
        method TEXT NOT NULL,
        applied INTEGER NOT NULL,
        received INTEGER NOT NULL,
        vouchers INTEGER NOT NULL,
        denomination INTEGER NOT NULL,
        restricted INTEGER NOT NULL,
        same_form INTEGER NOT NULL,
        PRIMARY KEY (sale_id, position)
    );
    CREATE TABLE refund (
        id INTEGER PRIMARY KEY,
        request TEXT NOT NULL UNIQUE,
        sale_id INTEGER NOT NULL REFERENCES sale(id),
        at TEXT NOT NULL,
        clerk TEXT NOT NULL,
        reason TEXT NOT NULL,
        money INTEGER NOT NULL,
        money_paid INTEGER NOT NULL
    );
    CREATE TABLE refund_line (
        refund_id INTEGER NOT NULL REFERENCES refund(id),
        position INTEGER NOT NULL,
        quantity INTEGER NOT NULL CHECK (quantity > 0),
        amount INTEGER NOT NULL,
        tax INTEGER NOT NULL,
        PRIMARY KEY (refund_id, position)
    );
    CREATE TABLE refund_method (
        refund_id INTEGER NOT NULL REFERENCES refund(id),
        method TEXT NOT NULL,
        held INTEGER NOT NULL,
        amount INTEGER NOT NULL,
        vouchers INTEGER NOT NULL,
        forfeited INTEGER NOT NULL,
        given_by TEXT NOT NULL
    );
    CREATE TABLE stock_movement (
        id INTEGER PRIMARY KEY,
        product_key TEXT NOT NULL REFERENCES product(key),
        at TEXT NOT NULL,
        kind TEXT NOT NULL CHECK (kind IN ('received', 'sold', 'returned', 'corrected', 'thrown out')),
        quantity INTEGER NOT NULL,
        sale_id INTEGER REFERENCES sale(id),
        note TEXT NOT NULL DEFAULT ''
    );
    CREATE INDEX stock_by_product ON stock_movement(product_key);
    """,
)


class WrongKey(Exception):
    pass


def connect(path: Path, key: bytes) -> Connection:
    """Open the database, creating it if needed, and apply any migrations."""
    connection = sqlcipher.connect(str(path), isolation_level=None)
    try:
        # A raw key: the hex form skips key stretching, which random bytes do not need.
        connection.execute(f"PRAGMA key = \"x'{key.hex()}'\"")
        if not connection.execute("PRAGMA cipher_version").fetchone():
            raise RuntimeError("this database library cannot encrypt")
        try:
            connection.execute("SELECT count(*) FROM sqlite_master").fetchone()
        except sqlcipher.DatabaseError as error:
            # Only this message means the key: a busy or failing disk must not look like a wrong one.
            if "file is not a database" not in str(error):
                raise
            raise WrongKey(f"{path} cannot be read with this key") from error
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA synchronous = FULL")
        connection.execute("PRAGMA foreign_keys = ON")
        _migrate(connection, path, key)
    except BaseException:
        connection.close()
        raise
    return connection


def _migrate(connection: Connection, path: Path, key: bytes) -> None:
    version = connection.execute("PRAGMA user_version").fetchone()[0]
    if version > len(MIGRATIONS):
        raise RuntimeError("this database was made by a newer version")
    if 0 < version < len(MIGRATIONS):
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        backup(connection, path.with_name(f"{path.name}.before-{len(MIGRATIONS)}-{stamp}"), key)
    for number in range(version, len(MIGRATIONS)):
        with transaction(connection):
            for statement in MIGRATIONS[number].split(";"):
                if statement.strip():
                    connection.execute(statement)
            connection.execute(f"PRAGMA user_version = {number + 1}")


@contextmanager
def transaction(connection: Connection) -> Iterator[None]:
    """All of it is written, or none of it."""
    connection.execute("BEGIN IMMEDIATE")
    try:
        yield
        connection.execute("COMMIT")
    except BaseException:
        # SQLite may have rolled back already, as on a full disk; keep the real error.
        if connection.in_transaction:
            connection.execute("ROLLBACK")
        raise


def backup(connection: Connection, destination: Path, key: bytes) -> None:
    """Write a consistent, encrypted copy and check that it reads back."""
    if destination.exists():
        raise FileExistsError(destination)
    version = connection.execute("PRAGMA user_version").fetchone()[0]
    # Written beside the destination and renamed, so a half copy never takes its name.
    partial = destination.with_name(f"{destination.name}.partial-{secrets.token_hex(4)}")
    try:
        connection.execute(f"ATTACH DATABASE ? AS copy KEY \"x'{key.hex()}'\"", (str(partial),))
        try:
            connection.execute("SELECT sqlcipher_export('copy')").fetchone()
            connection.execute(f"PRAGMA copy.user_version = {version}")
        finally:
            connection.execute("DETACH DATABASE copy")
        check = sqlcipher.connect(str(partial))
        try:
            check.execute(f"PRAGMA key = \"x'{key.hex()}'\"")
            if check.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise RuntimeError("the backup does not read back")
        finally:
            check.close()
        partial.rename(destination)
    finally:
        partial.unlink(missing_ok=True)
