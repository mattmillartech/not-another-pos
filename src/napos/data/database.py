"""Open the encrypted database and bring its schema up to date."""

from __future__ import annotations

import secrets
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import quote

from sqlcipher3 import dbapi2 as sqlcipher  # type: ignore[import-untyped]

Connection = Any  # sqlcipher3 ships no type information
BUSY_TIMEOUT_MS = 5000  # milliseconds to wait for a busy database lock before failing

# A migration is never edited once a version has been released. Nothing has been
# released yet, so the first one is still being written.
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
        money_paid INTEGER NOT NULL,
        handover TEXT NOT NULL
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
        given_by TEXT NOT NULL,
        payment INTEGER NOT NULL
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
    # 2: people and their passcodes
    """
    CREATE TABLE person (
        name TEXT PRIMARY KEY,
        admin INTEGER NOT NULL DEFAULT 0,
        passcode TEXT NOT NULL DEFAULT '',
        failures INTEGER NOT NULL DEFAULT 0,
        locked_until REAL NOT NULL DEFAULT 0
    );
    """,
    # 3: discounts
    """
    ALTER TABLE sale ADD COLUMN discount INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE sale ADD COLUMN discount_label TEXT NOT NULL DEFAULT '';
    ALTER TABLE sale_line ADD COLUMN discount INTEGER NOT NULL DEFAULT 0;
    CREATE TABLE discount_code (
        code TEXT PRIMARY KEY,
        points INTEGER NOT NULL DEFAULT 0,
        amount INTEGER NOT NULL DEFAULT 0
    );
    """,
    # 4: products taken off the sale screen
    "ALTER TABLE product ADD COLUMN hidden INTEGER NOT NULL DEFAULT 0;",
    # 5: cover stock sums in the movement index
    """
    DROP INDEX IF EXISTS stock_by_product;
    CREATE INDEX stock_by_product ON stock_movement(product_key, quantity);
    """,
    # 6: durable pending checkouts (frozen basket, partial tenders and pending card attempts)
    """
    CREATE TABLE pending_checkout (
        checkout TEXT PRIMARY KEY,
        at TEXT NOT NULL,
        clerk TEXT NOT NULL,
        total INTEGER NOT NULL CHECK (total >= 0),
        rounding INTEGER NOT NULL,
        discount INTEGER NOT NULL DEFAULT 0 CHECK (discount >= 0),
        discount_label TEXT NOT NULL DEFAULT '',
        discount_points INTEGER NOT NULL DEFAULT 0 CHECK (discount_points >= 0),
        discount_amount INTEGER NOT NULL DEFAULT 0 CHECK (discount_amount >= 0),
        cash_step INTEGER NOT NULL DEFAULT 1 CHECK (cash_step > 0)
    );
    CREATE TABLE pending_line (
        checkout TEXT NOT NULL REFERENCES pending_checkout(checkout) ON DELETE CASCADE,
        position INTEGER NOT NULL CHECK (position >= 0),
        product_key TEXT NOT NULL,
        name TEXT NOT NULL,
        price INTEGER NOT NULL CHECK (price >= 0),
        category TEXT NOT NULL DEFAULT '',
        weighed INTEGER NOT NULL DEFAULT 0 CHECK (weighed IN (0, 1)),
        unit TEXT NOT NULL,
        quantity INTEGER NOT NULL CHECK (quantity > 0),
        net INTEGER NOT NULL,
        typed_weight INTEGER NOT NULL CHECK (typed_weight IN (0, 1)),
        voucher_ok INTEGER NOT NULL CHECK (voucher_ok IN (0, 1)),
        tax_points INTEGER NOT NULL CHECK (tax_points >= 0),
        tax INTEGER NOT NULL,
        tax_included INTEGER NOT NULL CHECK (tax_included IN (0, 1)),
        discount INTEGER NOT NULL DEFAULT 0 CHECK (discount >= 0),
        PRIMARY KEY (checkout, position)
    );
    CREATE TABLE pending_payment (
        checkout TEXT NOT NULL REFERENCES pending_checkout(checkout) ON DELETE CASCADE,
        position INTEGER NOT NULL CHECK (position >= 0),
        method TEXT NOT NULL,
        applied INTEGER NOT NULL CHECK (applied >= 0),
        received INTEGER NOT NULL CHECK (received >= 0),
        vouchers INTEGER NOT NULL CHECK (vouchers >= 0),
        denomination INTEGER NOT NULL CHECK (denomination >= 0),
        restricted INTEGER NOT NULL CHECK (restricted IN (0, 1)),
        same_form INTEGER NOT NULL CHECK (same_form IN (0, 1)),
        pending INTEGER NOT NULL DEFAULT 0 CHECK (pending IN (0, 1)),
        PRIMARY KEY (checkout, position)
    );
    """,
)


class WrongKey(Exception):
    pass


def connect(path: Path, key: bytes, *, busy_timeout_ms: int = BUSY_TIMEOUT_MS) -> Connection:
    """Open the database, creating it if needed, and apply any migrations."""
    connection = sqlcipher.connect(str(path), isolation_level=None)
    try:
        # A raw key: the hex form skips key stretching, which random bytes do not need.
        connection.execute(f"PRAGMA key = \"x'{key.hex()}'\"")
        connection.execute(f"PRAGMA busy_timeout = {int(busy_timeout_ms)}")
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
        # One copy per step, refreshed on each try, so a failing upgrade cannot fill the disk.
        backup(connection, path.with_name(f"{path.name}.before-{len(MIGRATIONS)}-from-{version}"), key, replace=True)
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


def _sales_in(connection: Connection) -> int:
    if not connection.execute("SELECT 1 FROM sqlite_master WHERE name = 'sale'").fetchone():
        return 0
    return int(connection.execute("SELECT count(*) FROM sale").fetchone()[0])


def backup(
    connection: Connection,
    destination: Path,
    key: bytes,
    replace: bool = False,
    *,
    busy_timeout_ms: int = BUSY_TIMEOUT_MS,
) -> None:
    """Write a consistent, encrypted copy and check that it reads back.

    The copy is made on a connection of its own, so a failure cannot leave the
    till's connection with a half-written database attached to it.
    """
    if destination.exists() and not replace:
        raise FileExistsError(destination)
    source = next(row[2] for row in connection.execute("PRAGMA database_list").fetchall() if row[1] == "main")
    # Written beside the destination and renamed, so a half copy never takes its name.
    partial = destination.with_name(f"{destination.name}.partial-{secrets.token_hex(4)}")
    try:
        # mode=rw: a database that has been moved or unmounted is an error, not a new empty one.
        reader = sqlcipher.connect(f"file:{quote(source)}?mode=rw", isolation_level=None, uri=True)
        try:
            reader.execute(f"PRAGMA key = \"x'{key.hex()}'\"")
            reader.execute(f"PRAGMA busy_timeout = {int(busy_timeout_ms)}")
            version = reader.execute("PRAGMA user_version").fetchone()[0]
            sales = _sales_in(reader)
            reader.execute(f"ATTACH DATABASE ? AS copy KEY \"x'{key.hex()}'\"", (str(partial),))
            reader.execute("SELECT sqlcipher_export('copy')").fetchone()
            reader.execute(f"PRAGMA copy.user_version = {version}")
            reader.execute("DETACH DATABASE copy")
        finally:
            reader.close()
        check = sqlcipher.connect(str(partial))
        try:
            check.execute(f"PRAGMA key = \"x'{key.hex()}'\"")
            check.execute(f"PRAGMA busy_timeout = {int(busy_timeout_ms)}")
            if check.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise RuntimeError("the backup does not read back")
            if _sales_in(check) < sales or check.execute("PRAGMA user_version").fetchone()[0] != version:
                raise RuntimeError("the backup is missing data")
        finally:
            check.close()
        partial.replace(destination)
    finally:
        partial.unlink(missing_ok=True)
