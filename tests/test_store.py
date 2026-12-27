import os
import sqlite3
import stat
from dataclasses import replace
from pathlib import Path

import pytest
from sqlcipher3 import dbapi2 as sqlcipher

from napos.data.database import MIGRATIONS, WrongKey, backup, connect
from napos.data.keys import create_key, key_from_recovery, read_key, recovery_text
from napos.data.store import Back, Handover, Quote, RefundChanged, Store
from napos.domain.refunds import Choice, Method
from napos.domain.sale import Product, Sale
from napos.domain.tax import TaxRate, TaxSettings

VOUCHER = Method("Voucher", denomination=500, restricted=True, same_form=True)
METHODS = {VOUCHER.key: VOUCHER}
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


def refund(store: Store, request: str, number: int, quantities: list[int], **options: object) -> Handover:
    found = store.db.execute("SELECT 1 FROM refund WHERE request = ?", (request,)).fetchone()
    restock = options.pop("restock", frozenset())
    if found:
        quote = Quote(tuple(quantities), Choice(0), Handover(0, (), 0, 0))
    else:
        quote = store.quotes(number, quantities, **options)[0]  # type: ignore[arg-type]
    return store.save_refund(request, number, "Alex", "returned", quote, restock=restock, **options)  # type: ignore[arg-type]


def paid_sale() -> Sale:
    sale = Sale(cash_step=5, methods=METHODS)
    sale.add(BREAD, 2000)
    sale.add(SOAP)
    sale.pay_vouchers(500)
    sale.pay_cash(2000)
    return sale


def test_key_file_is_private_and_never_overwritten(tmp_path: Path, key: bytes) -> None:
    path = tmp_path / "till.key"
    if os.name != "nt":  # Windows has no file modes; the folder's permissions decide who reads it
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert read_key(path) == key == key_from_recovery(recovery_text(key))
    with pytest.raises(FileExistsError):
        create_key(path)


def test_the_file_on_disk_is_encrypted(tmp_path: Path, store: Store, key: bytes) -> None:
    store.save_sale("c1", "Alex", paid_sale())
    store.db.close()
    raw = (tmp_path / "till.db").read_bytes()
    assert not raw.startswith(b"SQLite format 3") and b"Bread" not in raw and b"Alex" not in raw
    with pytest.raises(sqlite3.DatabaseError):
        sqlite3.connect(tmp_path / "till.db").execute("SELECT * FROM sale")
    with pytest.raises(WrongKey):
        connect(tmp_path / "till.db", bytes(32))


def test_a_sale_is_saved_once_with_its_stock(store: Store) -> None:
    first = store.save_sale("c1", "Alex", paid_sale())
    again = store.save_sale("c1", "Alex", paid_sale())
    assert first == again
    assert store.stock("bread") == 6000
    assert store.db.execute("SELECT count(*) FROM payment").fetchone()[0] == 2
    assert [p.stock for p in store.products()] == [6000, None]


def test_a_failed_save_writes_nothing(store: Store) -> None:
    store.db.execute("CREATE TRIGGER fail BEFORE INSERT ON payment BEGIN SELECT RAISE(ABORT, 'disk'); END")
    with pytest.raises(Exception, match="disk"):
        store.save_sale("c1", "Alex", paid_sale())
    assert store.db.execute("SELECT count(*) FROM sale").fetchone()[0] == 0
    assert store.stock("bread") == 8000


def test_an_unpaid_sale_is_not_saved(store: Store) -> None:
    sale = Sale()
    sale.add(SOAP)
    with pytest.raises(ValueError):
        store.save_sale("c1", "Alex", sale)


def test_refund_restocks_only_when_asked_and_cannot_be_repeated(store: Store) -> None:
    number = store.save_sale("c1", "Alex", paid_sale())
    paid = refund(store, "r1", number, [1000, 0], cash_step=5)
    assert refund(store, "r1", number, [1000, 0], cash_step=5) == paid
    assert store.stock("bread") == 6000
    refund(store, "r2", number, [1000, 0], restock=frozenset({0}), cash_step=5)
    assert store.stock("bread") == 7000
    with pytest.raises(ValueError):
        refund(store, "r3", number, [1000, 0])
    with pytest.raises(ValueError):
        store.save_refund("r4", number, "Alex", " ", store.quotes(number, [0, 1000])[0])


def test_returning_everything_gives_everything_back(store: Store) -> None:
    number = store.save_sale("c1", "Alex", paid_sale())
    back = refund(store, "r1", number, [2000, 1000], cash_step=5)
    assert (back.cash, back.vouchers, back.other) == (1400, 1, ())  # 18.99 less one 5.00 voucher, rounded


def test_backup_reads_back_with_its_schema_version(tmp_path: Path, store: Store, key: bytes) -> None:
    store.save_sale("c1", "Alex", paid_sale())
    backup(store.db, tmp_path / "copy.db", key)
    copy = connect(tmp_path / "copy.db", key)
    assert copy.execute("SELECT count(*) FROM sale").fetchone()[0] == 1
    assert copy.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)
    with pytest.raises(FileExistsError):
        backup(store.db, tmp_path / "copy.db", key)


def test_tax_settings_are_kept_and_a_full_return_reverses_every_cent(store: Store) -> None:
    settings = TaxSettings(True, False, (TaxRate("standard", "Standard", 725),), "standard")
    store.put_tax_settings(settings)
    assert store.tax_settings() == settings
    sale = Sale(tax=settings)
    sale.add(SOAP, 3000)  # 17.97 plus 1.30 tax
    sale.pay_exact("Debit", sale.total)
    number = store.save_sale("t1", "Alex", sale)
    for request in ("r1", "r2", "r3"):
        refund(store, request, number, [1000])
    assert store.db.execute("SELECT sum(amount), sum(tax) FROM refund_line").fetchone() == (1927, 130)


def test_a_tax_rate_in_use_cannot_be_removed(store: Store) -> None:
    store.put_tax_settings(TaxSettings(True, False, (TaxRate("low", "Low", 500),), ""))
    store.put_product(replace(SOAP, tax="low"))
    with pytest.raises(ValueError):
        store.put_tax_settings(TaxSettings(True, False, (), ""))


def debit_sale(store: Store, price: int, count: int = 1) -> int:
    sale = Sale(cash_step=5)
    sale.add(replace(SOAP, price=price), count * 1000)
    sale.pay_exact("Debit", sale.total)
    return store.save_sale(f"d{price}-{count}", "Alex", sale)


def test_a_card_refund_is_not_rounded(store: Store) -> None:
    number = debit_sale(store, 597)
    back = refund(store, "r1", number, [1000], cash_step=5)
    assert (back.cash, back.other) == (0, (Back("Debit", 597, 0, 597),))


def test_cash_instead_of_a_card_is_rounded(store: Store) -> None:
    number = debit_sale(store, 597)
    back = refund(store, "r1", number, [1000], cash_step=5, cash_instead_of_card=True)
    assert (back.cash, back.other) == (595, ())


def test_returning_one_at_a_time_never_pays_out_more_than_was_taken(store: Store) -> None:
    sale = Sale(cash_step=5)
    sale.add(replace(SOAP, price=33), 4000)  # 1.32, taken as 1.30
    sale.pay_cash(130)
    number = store.save_sale("c1", "Alex", sale)
    paid = [refund(store, f"r{i}", number, [1000], cash_step=5).cash for i in range(4)]
    assert sum(paid) == 130 and all(amount in (30, 35) for amount in paid)


def test_a_refund_that_changed_since_it_was_shown_is_not_saved(store: Store) -> None:
    number = store.save_sale("c1", "Alex", paid_sale())
    shown = store.quotes(number, [1000, 0])[0]
    refund(store, "r1", number, [1000, 0])  # the voucher must now come back with the next loaf
    with pytest.raises(RefundChanged):
        store.save_refund("r2", number, "Alex", "returned", shown)
    assert store.db.execute("SELECT count(*) FROM refund").fetchone()[0] == 1


def test_a_free_item_can_be_returned_to_stock(store: Store) -> None:
    sale = Sale()
    sale.add(replace(BREAD, price=0))
    sale.add(SOAP)
    sale.pay_exact("Debit", sale.total)
    number = store.save_sale("c1", "Alex", sale)
    refund(store, "r1", number, [1000, 0], restock=frozenset({0}))
    assert store.stock("bread") == 8000


def test_a_product_cannot_name_a_missing_tax_rate(store: Store) -> None:
    with pytest.raises(ValueError):
        store.put_product(replace(SOAP, tax="gone"))


def test_a_locked_database_is_not_called_a_wrong_key(tmp_path: Path, store: Store, key: bytes) -> None:
    store.db.execute("PRAGMA locking_mode = EXCLUSIVE")
    store.db.execute("BEGIN EXCLUSIVE")
    with pytest.raises(sqlcipher.OperationalError, match="locked"):
        connect(tmp_path / "till.db", key)


def test_the_cash_shown_is_the_cash_handed_over(store: Store) -> None:
    sale = Sale(cash_step=5)
    sale.add(replace(SOAP, price=33), 4000)
    sale.pay_cash(130)
    number = store.save_sale("c1", "Alex", sale)
    for index in range(4):
        shown = store.quotes(number, [1000], cash_step=5)[0]
        back = store.save_refund(f"r{index}", number, "Alex", "returned", shown, cash_step=5)
        assert back == shown.handover
        assert store.save_refund(f"r{index}", number, "Alex", "returned", shown, cash_step=5) == back


def test_goods_already_returned_by_someone_else_say_the_sale_changed(store: Store) -> None:
    number = store.save_sale("c1", "Alex", paid_sale())
    shown = store.quotes(number, [0, 1000])[0]
    refund(store, "r1", number, [0, 1000])
    with pytest.raises(RefundChanged):
        store.save_refund("r2", number, "Alex", "returned", shown)


def test_two_debit_cards_are_listed_separately(store: Store) -> None:
    sale = Sale()
    sale.add(replace(SOAP, price=1000))
    sale.pay_exact("Debit", 500)
    sale.pay_exact("Debit", 500)
    number = store.save_sale("c1", "Alex", sale)
    assert refund(store, "r1", number, [1000]).other == (Back("Debit", 500, 0, 500), Back("Debit", 500, 1, 500))


def test_the_till_keeps_saving_after_a_failed_backup(tmp_path: Path, store: Store, key: bytes) -> None:
    cursor = store.db.execute("SELECT key FROM product")
    cursor.fetchone()
    store.db.execute("BEGIN")
    backup(store.db, tmp_path / "during.db", key)
    store.db.execute("ROLLBACK")
    with pytest.raises(sqlcipher.OperationalError):
        backup(store.db, tmp_path / "no-such-folder" / "copy.db", key)
    store.put_product(SOAP)
    store.save_sale("c9", "Alex", paid_sale())
    backup(store.db, tmp_path / "after.db", key)
    assert not list(tmp_path.glob("*.partial-*"))


@pytest.mark.skipif(os.name == "nt", reason="Windows will not rename a database that is open")
def test_a_missing_database_is_not_backed_up_as_empty(tmp_path: Path, store: Store, key: bytes) -> None:
    store.save_sale("c1", "Alex", paid_sale())
    backup(store.db, tmp_path / "copy.db", key)
    good = (tmp_path / "copy.db").read_bytes()
    (tmp_path / "till.db").rename(tmp_path / "moved.db")
    with pytest.raises(sqlcipher.OperationalError):
        backup(store.db, tmp_path / "copy.db", key, replace=True)
    assert (tmp_path / "copy.db").read_bytes() == good and not (tmp_path / "till.db").exists()


def test_products_can_be_loaded_by_key_and_uncounted_items_skip_stock(store: Store) -> None:
    honey = Product("honey", "Honey", 950, "Food", stock=3000)
    store.put_product(honey)
    # Turn bread off counting after it already has stock movements; its stock must read back as None.
    store.put_product(replace(BREAD, stock=None))

    assert [p.key for p in store.products()] == ["bread", "soap", "honey"]
    assert [p.stock for p in store.products()] == [None, None, 3000]
    assert store.products([]) == []

    subset = store.products(["honey", "bread", "honey", "missing"])
    assert [(p.key, p.stock) for p in subset] == [("bread", None), ("honey", 3000)]


def test_stock_queries_use_the_covering_index(store: Store) -> None:
    products_plan = " ".join(
        row[3]
        for row in store.db.execute(
            "EXPLAIN QUERY PLAN SELECT p.key, p.name, p.price, p.category, p.weighed, p.unit, p.counted, p.voucher_ok,"
            " p.tax, p.hidden, CASE WHEN p.counted"
            " THEN (SELECT coalesce(sum(quantity), 0) FROM stock_movement m WHERE m.product_key = p.key)"
            " ELSE NULL END FROM product p ORDER BY p.rowid"
        ).fetchall()
    )
    filtered_plan = " ".join(
        row[3]
        for row in store.db.execute(
            "EXPLAIN QUERY PLAN SELECT p.key, p.name, p.price, p.category, p.weighed, p.unit, p.counted, p.voucher_ok,"
            " p.tax, p.hidden, CASE WHEN p.counted"
            " THEN (SELECT coalesce(sum(quantity), 0) FROM stock_movement m WHERE m.product_key = p.key)"
            " ELSE NULL END FROM product p WHERE p.key IN (?) ORDER BY p.rowid",
            ("bread",),
        ).fetchall()
    )
    stock_plan = " ".join(
        row[3]
        for row in store.db.execute(
            "EXPLAIN QUERY PLAN SELECT coalesce(sum(quantity), 0) FROM stock_movement WHERE product_key = ?",
            ("bread",),
        ).fetchall()
    )
    assert "USING COVERING INDEX stock_by_product" in products_plan
    assert "USING COVERING INDEX stock_by_product" in filtered_plan
    assert "USING COVERING INDEX stock_by_product" in stock_plan


def test_parked_cart_round_trip_and_ledger_isolation(store: Store) -> None:
    from napos.domain.discount import Discount

    settings = TaxSettings(True, False, (TaxRate("std", "Standard", 1000),), "std")
    store.put_tax_settings(settings)
    cheese = Product("cheese", "Cheese", 1899, "Food", weighed=True, unit="kg")
    store.put_product(cheese)

    sale = Sale(tax=settings, methods=METHODS)
    sale.add(BREAD, 2000)
    sale.add(cheese, 350, typed_weight=True)
    sale.set_discount(Discount("Admin", points=1000))

    parked = store.park_cart("Alex", sale, note="Blue jacket")
    assert parked.id == 1 and parked.note == "Blue jacket" and parked.item_count == 2
    assert parked.total == sale.total

    # Parking never touches sales, payments, stock movements, or receipt numbers.
    assert store.db.execute("SELECT count(*) FROM sale").fetchone()[0] == 0
    assert store.db.execute("SELECT count(*) FROM payment").fetchone()[0] == 0
    assert store.stock("bread") == 8000

    store.update_parked_note(parked.id, "Red hat")
    listed = store.parked_carts()
    assert len(listed) == 1 and listed[0].note == "Red hat"

    resumed = store.take_parked_cart(parked.id)
    assert len(resumed.lines) == 2
    assert resumed.lines[0].product.price == 650 and resumed.lines[0].quantity == 2000
    assert resumed.lines[0].tax_points == 1000 and not resumed.lines[0].tax_included
    assert resumed.lines[1].quantity == 350 and resumed.lines[1].typed_weight
    assert resumed.discount == Discount("Admin", points=1000)
    assert store.parked_carts() == []
    assert store.db.execute("SELECT count(*) FROM parked_line").fetchone()[0] == 0

    # Hold numbers stay sequential and never consume receipt numbers.
    second = store.park_cart("Sam", sale)
    assert second.id == 2
    store.discard_parked_cart(second.id)
    assert store.parked_carts() == []
    assert store.stock("bread") == 8000
    receipt = store.save_sale("c1", "Alex", paid_sale())
    assert receipt == 1


def test_empty_and_frozen_baskets_cannot_be_parked(store: Store) -> None:
    empty = Sale()
    with pytest.raises(ValueError, match="empty"):
        store.park_cart("Alex", empty)

    partial = Sale(methods=METHODS)
    partial.add(BREAD, 2000)
    partial.pay_vouchers(500)
    assert partial.frozen and not partial.can_park
    with pytest.raises(ValueError, match="payment"):
        store.park_cart("Alex", partial)

    pending = Sale(methods=METHODS)
    pending.add(BREAD)
    pending.start_card("Debit", 650)
    assert pending.frozen and not pending.can_park
    with pytest.raises(ValueError, match="payment"):
        store.park_cart("Alex", pending)


def test_migration_6_upgrades_v5_database_with_backup(tmp_path: Path, key: bytes, monkeypatch: pytest.MonkeyPatch) -> None:
    from napos.data import database

    with monkeypatch.context() as old:
        old.setattr(database, "MIGRATIONS", database.MIGRATIONS[:5])
        db = database.connect(tmp_path / "v5.db", key)
        assert db.execute("PRAGMA user_version").fetchone()[0] == 5
        db.close()
    upgraded = Store(connect(tmp_path / "v5.db", key))
    assert upgraded.db.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)
    assert list(tmp_path.glob(f"v5.db.before-{len(MIGRATIONS)}-from-5*"))
    sale = Sale()
    sale.add(SOAP)
    assert upgraded.park_cart("Alex", sale).id == 1
    upgraded.db.close()
