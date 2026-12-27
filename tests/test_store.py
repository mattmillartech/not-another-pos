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


def test_reversals_are_recorded_once_and_never_changed(tmp_path: Path, store: Store, key: bytes) -> None:
    sale = Sale(cash_step=5, methods=METHODS)
    sale.add(BREAD, 2000)
    sale.pay_vouchers(500)
    sale.pay_exact("Debit", 300)
    with pytest.raises(ValueError):
        store.save_reversal("v1", "c1", "Alex", "", sale)
    for _ in range(2):
        store.save_reversal("v1", "c1", "Alex", "Admin", sale)
    rows = "SELECT request, position, checkout, clerk, method, amount, authorised_by FROM payment_reversal ORDER BY id"
    expected = [
        ("v1", 0, "c1", "Alex", "Voucher", 500, "Admin"),
        ("v1", 1, "c1", "Alex", "Debit", 300, "Admin"),
    ]
    backup(store.db, tmp_path / "copy.db", key)
    copy = connect(tmp_path / "copy.db", key)
    for db in (store.db, copy):  # a backup keeps the same guard
        for change in (
            "UPDATE payment_reversal SET amount = 0",
            "DELETE FROM payment_reversal",
            "INSERT OR REPLACE INTO payment_reversal SELECT * FROM payment_reversal",
        ):
            with pytest.raises(sqlcipher.DatabaseError, match="never"):
                db.execute(change)
        assert db.execute(rows).fetchall() == expected
    copy.close()


def test_a_saved_sale_is_refunded_not_reversed(store: Store) -> None:
    store.save_sale("c1", "Alex", paid_sale())
    with pytest.raises(ValueError, match="no payments"):
        store.save_reversal("v1", "c1", "Alex", "Admin", paid_sale())
    part = Sale()
    part.add(SOAP)
    part.pay_cash(100)
    with pytest.raises(ValueError, match="refund"):
        store.save_reversal("v1", "c1", "Alex", "Admin", part)


def test_line_discounts_snapshot_in_sqlcipher_and_reverse_discounted_net_and_tax(store: Store) -> None:
    settings = TaxSettings(True, False, (TaxRate("standard", "Standard", 1000),), "standard")
    store.put_tax_settings(settings)
    sale = Sale(tax=settings, methods=METHODS)
    sale.add(BREAD, 2000)  # 13.00 shelf, voucher_ok=True
    sale.add(SOAP)  # 5.99 shelf
    sale.set_line_discount(0, "override", 500, "Admin")  # 10.00 subtotal + 1.00 tax = 11.00 gross
    sale.set_line_discount(1, "amount", 99, "Code 777")  # 5.00 subtotal + 0.50 tax = 5.50 gross
    sale.pay_vouchers(500)
    sale.pay_exact("Debit", sale.due)
    number = store.save_sale("ld1", "Alex", sale)

    # Catalogue prices are untouched
    assert {p.key: p.price for p in store.products()} == {"bread": 650, "soap": 599}

    rows = store.db.execute(
        "SELECT price, net, tax, discount_kind, discount_value, discount_cents, discount_label FROM sale_line"
        " WHERE sale_id = ? ORDER BY position",
        (number,),
    ).fetchall()
    assert rows == [
        (650, 1100, 100, "override", 500, 300, "Admin"),
        (599, 550, 50, "amount", 99, 99, "Code 777"),
    ]

    # Partial then full return reverses exact discounted net and tax
    first = refund(store, "ldr1", number, [1000, 0])
    assert (first.vouchers, first.other) == (0, (Back("Debit", 550, 1, 1150),))
    second = refund(store, "ldr2", number, [1000, 1000])
    assert (second.vouchers, second.other) == (1, (Back("Debit", 600, 1, 1150),))
    assert store.db.execute("SELECT sum(amount), sum(tax) FROM refund_line").fetchone() == (1650, 150)


def test_drawer_events_validate_amounts_and_reasons(store: Store) -> None:
    no_sale = store.record_drawer_event("no_sale", 0, "Alex", "  Make   change  ")
    assert (no_sale.kind, no_sale.amount, no_sale.clerk, no_sale.reason) == ("no_sale", 0, "Alex", "Make change")

    top_up = store.record_drawer_event("float_top_up", 5000, "Alex", "Add coins")
    assert (top_up.kind, top_up.amount) == ("float_top_up", 5000)

    drop = store.record_drawer_event("cash_drop", 12000, "Sam", "Safe drop")
    assert (drop.kind, drop.amount) == ("cash_drop", -12000)

    assert store.drawer_totals() == (5000, 12000)
    assert [e.kind for e in store.drawer_events()] == ["no_sale", "float_top_up", "cash_drop"]

    with pytest.raises(ValueError, match="reason"):
        store.record_drawer_event("no_sale", 0, "Alex", "   ")
    with pytest.raises(ValueError, match="zero"):
        store.record_drawer_event("no_sale", 100, "Alex", "Make change")
    for kind in ("cash_drop", "float_top_up"):
        with pytest.raises(ValueError, match="positive"):
            store.record_drawer_event(kind, 0, "Alex", "Mid-shift")
        with pytest.raises(ValueError, match="positive"):
            store.record_drawer_event(kind, -500, "Alex", "Mid-shift")
        with pytest.raises(ValueError, match="reason"):
            store.record_drawer_event(kind, 500, "Alex", "")
    with pytest.raises(ValueError, match="unknown"):
        store.record_drawer_event("payout", 500, "Alex", "Wages")


def test_drawer_event_commits_before_pulse_and_survives_hardware_fault(store: Store) -> None:
    from napos.services.till import SaveFailed, Till

    pulses: list[int] = []
    till = Till(store, METHODS, drawer=lambda: pulses.append(len(store.drawer_events())))

    event = till.cash_drop(2500, "Alex", "Safe drop")
    assert event.amount == -2500
    assert pulses == [1]  # committed in SQLCipher before the pulse ran

    # A database failure must not pulse the drawer.
    store.db.execute("CREATE TRIGGER fail_drawer BEFORE INSERT ON cash_drawer_event BEGIN SELECT RAISE(ABORT, 'disk'); END")
    with pytest.raises(SaveFailed, match="disk"):
        till.no_sale("Alex", "Check drawer")
    assert pulses == [1]
    store.db.execute("DROP TRIGGER fail_drawer")

    # A hardware fault after commit must preserve the audit record and never duplicate pulses.
    fault_calls = 0

    def broken_drawer() -> None:
        nonlocal fault_calls
        fault_calls += 1
        raise OSError("drawer cable unplugged")

    faulty_till = Till(store, METHODS, drawer=broken_drawer)
    saved = faulty_till.float_top_up(3000, "Sam", "Add change")
    assert saved.amount == 3000
    assert fault_calls == 1
    assert "unplugged" in faulty_till.last_drawer_error
    assert len(store.drawer_events()) == 2


def test_drawer_event_optional_passcode_gating_in_service(store: Store) -> None:
    from napos.domain.access import Person
    from napos.services.access import hash_passcode
    from napos.services.till import SaveFailed, Till

    store.put_people([Person("Admin", admin=True, passcode=hash_passcode("4321")), Person("Alex")])
    pulses = 0

    def pulse() -> None:
        nonlocal pulses
        pulses += 1

    till = Till(store, METHODS, drawer=pulse)
    assert not till.drawer_passcode_required
    till.no_sale("Alex", "Make change")
    assert pulses == 1

    till.set_drawer_passcode_required(True)
    assert store.drawer_passcode_required()

    with pytest.raises(SaveFailed, match="Admin passcode required"):
        till.cash_drop(1000, "Alex", "Safe drop")
    with pytest.raises(SaveFailed, match="Wrong passcode"):
        till.cash_drop(1000, "Alex", "Safe drop", passcode="0000", now=100.0)
    assert pulses == 1

    event = till.cash_drop(1000, "Alex", "Safe drop", passcode="4321", now=101.0)
    assert event.amount == -1000 and pulses == 2

