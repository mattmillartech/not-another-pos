import sqlite3
import stat
from dataclasses import replace
from pathlib import Path

import pytest

from napos.data.database import WrongKey, backup, connect
from napos.data.keys import create_key, key_from_recovery, read_key, recovery_text
from napos.data.store import CASH, Store
from napos.domain.refunds import Method
from napos.domain.sale import Product, Sale
from napos.domain.tax import TaxRate, TaxSettings

VOUCHER = Method("Voucher", denomination=500, restricted=True, same_form=True)
METHODS = {m.key: m for m in (CASH, VOUCHER)}
BREAD = Product("bread", "Bread", 650, "Food", stock=0, voucher_ok=True)
SOAP = Product("soap", "Soap", 599, "Gifts")


@pytest.fixture
def key(tmp_path: Path) -> bytes:
    return create_key(tmp_path / "till.key")


@pytest.fixture
def store(tmp_path: Path, key: bytes) -> Store:
    result = Store(connect(tmp_path / "till.db", key))
    result.put_product(BREAD)
    result.put_product(SOAP)
    result.move_stock("bread", "received", 8000)
    return result


def paid_sale() -> Sale:
    sale = Sale(cash_step=5)
    sale.add(BREAD, 2000)
    sale.add(SOAP)
    sale.pay_vouchers(500)
    sale.pay_cash(2000)
    return sale


def test_key_file_is_private_and_never_overwritten(tmp_path: Path, key: bytes) -> None:
    path = tmp_path / "till.key"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert read_key(path) == key == key_from_recovery(recovery_text(key))
    with pytest.raises(FileExistsError):
        create_key(path)


def test_the_file_on_disk_is_encrypted(tmp_path: Path, store: Store, key: bytes) -> None:
    store.save_sale("c1", "Alex", paid_sale(), METHODS)
    store.db.close()
    raw = (tmp_path / "till.db").read_bytes()
    assert not raw.startswith(b"SQLite format 3") and b"Bread" not in raw and b"Alex" not in raw
    with pytest.raises(sqlite3.DatabaseError):
        sqlite3.connect(tmp_path / "till.db").execute("SELECT * FROM sale")
    with pytest.raises(WrongKey):
        connect(tmp_path / "till.db", bytes(32))


def test_a_sale_is_saved_once_with_its_stock(store: Store) -> None:
    first = store.save_sale("c1", "Alex", paid_sale(), METHODS)
    again = store.save_sale("c1", "Alex", paid_sale(), METHODS)
    assert first == again
    assert store.stock("bread") == 6000
    assert store.db.execute("SELECT count(*) FROM payment").fetchone()[0] == 2
    assert [p.stock for p in store.products()] == [6000, None]


def test_a_failed_save_writes_nothing(store: Store) -> None:
    store.db.execute("CREATE TRIGGER fail BEFORE INSERT ON payment BEGIN SELECT RAISE(ABORT, 'disk'); END")
    with pytest.raises(Exception, match="disk"):
        store.save_sale("c1", "Alex", paid_sale(), METHODS)
    assert store.db.execute("SELECT count(*) FROM sale").fetchone()[0] == 0
    assert store.stock("bread") == 8000


def test_an_unpaid_sale_is_not_saved(store: Store) -> None:
    sale = Sale()
    sale.add(SOAP)
    with pytest.raises(ValueError):
        store.save_sale("c1", "Alex", sale, METHODS)


def test_refund_restocks_only_when_asked_and_cannot_be_repeated(store: Store) -> None:
    number = store.save_sale("c1", "Alex", paid_sale(), METHODS)
    paid = store.save_refund("r1", number, "Alex", "stale", [1000, 0], 0, cash_step=5)
    assert store.save_refund("r1", number, "Alex", "stale", [1000, 0], 0, cash_step=5) == paid
    assert store.stock("bread") == 6000
    store.save_refund("r2", number, "Alex", "stale", [1000, 0], 0, restock=frozenset({0}), cash_step=5)
    assert store.stock("bread") == 7000
    with pytest.raises(ValueError):
        store.save_refund("r3", number, "Alex", "stale", [1000, 0], 0)
    with pytest.raises(ValueError):
        store.save_refund("r4", number, "Alex", " ", [0, 1000], 0)


def test_returning_everything_gives_everything_back(store: Store) -> None:
    number = store.save_sale("c1", "Alex", paid_sale(), METHODS)
    paid = store.save_refund("r1", number, "Alex", "event cancelled", [2000, 1000], 0, cash_step=5)
    money, vouchers = store.db.execute(
        "SELECT (SELECT sum(money_paid) FROM refund), (SELECT sum(vouchers) FROM refund_method)"
    ).fetchone()
    assert (paid, money, vouchers) == (1400, 1400, 1)  # 18.99 less one 5.00 voucher, cash rounded


def test_backup_reads_back_with_its_schema_version(tmp_path: Path, store: Store, key: bytes) -> None:
    store.save_sale("c1", "Alex", paid_sale(), METHODS)
    backup(store.db, tmp_path / "copy.db", key)
    copy = connect(tmp_path / "copy.db", key)
    assert copy.execute("SELECT count(*) FROM sale").fetchone()[0] == 1
    assert copy.execute("PRAGMA user_version").fetchone()[0] == 1
    with pytest.raises(FileExistsError):
        backup(store.db, tmp_path / "copy.db", key)


def test_tax_settings_are_kept_and_a_full_return_reverses_every_cent(store: Store) -> None:
    settings = TaxSettings(True, False, (TaxRate("standard", "Standard", 725),), "standard")
    store.put_tax_settings(settings)
    assert store.tax_settings() == settings
    sale = Sale(tax=settings)
    sale.add(SOAP, 3000)  # 17.97 plus 1.30 tax
    sale.pay_exact("Debit", sale.total)
    number = store.save_sale("t1", "Alex", sale, METHODS)
    for request in ("r1", "r2", "r3"):
        store.save_refund(request, number, "Alex", "returned", [1000], 0)
    assert store.db.execute("SELECT sum(amount), sum(tax) FROM refund_line").fetchone() == (1927, 130)


def test_a_tax_rate_in_use_cannot_be_removed(store: Store) -> None:
    store.put_tax_settings(TaxSettings(True, False, (TaxRate("low", "Low", 500),), ""))
    store.put_product(replace(SOAP, tax="low"))
    with pytest.raises(ValueError):
        store.put_tax_settings(TaxSettings(True, False, (), ""))
