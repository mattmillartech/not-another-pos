"""Repository writes must remain atomic when composed."""

from __future__ import annotations

from pathlib import Path

import pytest

from napos.data.catalog import CatalogStore
from napos.data.database import connect, open_encrypted, transaction
from napos.data.payouts import PayoutStore
from napos.data.sales import SaleStore
from napos.data.staff import StaffStore
from napos.data.store import Store
from napos.data.stored_value import StoredValueStore
from napos.domain.access import Person
from napos.domain.money import ONE
from napos.domain.payouts import CASH, Order, Payee, PayeeKind
from napos.domain.sale import Product, Sale

KEY = b"k" * 32


def test_nested_writes_rollback_at_the_right_boundary() -> None:
    db = open_encrypted(":memory:", bytes(32))
    try:
        assert db.execute("PRAGMA trusted_schema").fetchone() == (0,)
        db.execute("CREATE TABLE sample (value INTEGER)")
        with transaction(db):
            db.execute("INSERT INTO sample VALUES (1)")
            with pytest.raises(ValueError), transaction(db):
                with transaction(db):
                    db.execute("INSERT INTO sample VALUES (2)")
                raise ValueError
            db.execute("INSERT INTO sample VALUES (3)")
        with pytest.raises(ValueError), transaction(db):
            with transaction(db):
                db.execute("INSERT INTO sample VALUES (4)")
            raise ValueError
        assert db.execute("SELECT value FROM sample ORDER BY value").fetchall() == [(1,), (3,)]
    finally:
        db.close()


def test_nested_savepoints_use_unique_names_and_never_leak() -> None:
    db = open_encrypted(":memory:", bytes(32))
    sqls: list[str] = []
    try:
        db.execute("CREATE TABLE sample (value INTEGER)")
        db.set_trace_callback(sqls.append)
        with transaction(db):
            db.execute("INSERT INTO sample VALUES (1)")
            with transaction(db):
                db.execute("INSERT INTO sample VALUES (2)")
                with pytest.raises(RuntimeError), transaction(db):
                    db.execute("INSERT INTO sample VALUES (3)")
                    raise RuntimeError("inner failure")
            db.execute("INSERT INTO sample VALUES (4)")
        db.set_trace_callback(None)

        assert not db.in_transaction
        assert db.execute("SELECT value FROM sample ORDER BY value").fetchall() == [(1,), (2,), (4,)]

        created = [s.split()[1] for s in sqls if s.startswith("SAVEPOINT ")]
        released = [s.split()[2] for s in sqls if s.startswith("RELEASE SAVEPOINT ")]
        rolled_back = [s.split()[3] for s in sqls if s.startswith("ROLLBACK TO SAVEPOINT ")]

        assert len(created) == 2
        assert len(set(created)) == 2
        assert set(released) == set(created)
        assert len(rolled_back) == 1
        assert rolled_back[0] == created[1]
        assert sqls[0] == "BEGIN IMMEDIATE"
        assert sqls[-1] == "COMMIT"
    finally:
        db.close()


def test_snapshot_refuses_writes_and_restores_connection_mode() -> None:
    from sqlcipher3 import dbapi2 as sqlcipher

    db = open_encrypted(":memory:", bytes(32))
    try:
        db.execute("CREATE TABLE sample (value INTEGER)")
        store = StoredValueStore(db)
        with store.read_snapshot(), store.read_snapshot(), pytest.raises(sqlcipher.OperationalError), transaction(db):
            db.execute("INSERT INTO sample VALUES (1)")
        db.execute("INSERT INTO sample VALUES (2)")
        assert db.execute("SELECT * FROM sample").fetchall() == [(2,)]
        db.execute("PRAGMA query_only = ON")
        with store.read_snapshot():
            assert db.in_transaction
        assert db.execute("PRAGMA query_only").fetchone() == (1,)
    finally:
        db.close()


def test_stored_value_has_no_in_tx_methods_and_runs_explicit_transactions(tmp_path: Path) -> None:
    assert [name for name in dir(StoredValueStore) if name.endswith("_in_tx")] == []

    db = connect(tmp_path / "sv.db", KEY)
    try:
        store = Store(db)
        sv = store.stored_value

        def trace(fn: object) -> list[str]:
            assert callable(fn)
            statements: list[str] = []
            db.set_trace_callback(statements.append)
            try:
                fn()
            finally:
                db.set_trace_callback(None)
            return statements

        # Standalone issue, reload, redeem, reverse each open BEGIN IMMEDIATE ... COMMIT
        for action in (
            lambda: sv.issue(request="st:1", code="GC-1000-0001", amount=5000, clerk="Owner"),
            lambda: sv.reload(request="st:2", code="GC-1000-0001", amount=1000, clerk="Owner"),
            lambda: sv.redeem(request="st:3", code="GC-1000-0001", amount=1500, clerk="Owner", checkout="c1"),
            lambda: sv.reverse(
                request="st:4", code="GC-1000-0001", amount=1500, clerk="Owner", authorised_by="Owner", checkout="c1"
            ),
        ):
            statements = trace(action)
            assert "BEGIN IMMEDIATE" in statements
            assert "COMMIT" in statements
            assert not db.in_transaction

        assert sv.balance("GC-1000-0001") == 6000

        # Create a real sale + refund row to satisfy foreign keys for refund_credit / refund_debit
        sale = Sale()
        sale.add(Product("mug", "Mug", 1000, "Goods"))
        sale.pay_cash(1000)
        sale_id = store.save_sale("chk-sv", "Owner", sale)
        quote = store.quotes(sale_id, [ONE])[0]
        store.save_refund("ref-sv", sale_id, "Owner", "Return", quote)
        refund_id = store.sale_refund_ids(sale_id)[0]

        for action in (
            lambda: sv.refund_credit(
                request="st:5", code="SC-2000-0001", amount=1000, clerk="Owner", refund_id=refund_id
            ),
            lambda: sv.refund_debit(
                request="st:6", code="GC-1000-0001", amount=500, clerk="Owner", refund_id=refund_id
            ),
        ):
            statements = trace(action)
            assert "BEGIN IMMEDIATE" in statements
            assert "COMMIT" in statements
            assert not db.in_transaction

        assert sv.balance("SC-2000-0001") == 1000
        assert sv.balance("GC-1000-0001") == 5500

        # Caught inner failure inside an outer transaction rolls back only the inner savepoint
        with transaction(db):
            sv.reload(request="st:outer", code="GC-1000-0001", amount=500, clerk="Owner")
            with pytest.raises(ValueError, match="exceeds"):
                sv.redeem(request="st:bad", code="GC-1000-0001", amount=999_999, clerk="Owner")
        assert sv.balance("GC-1000-0001") == 6000
    finally:
        db.close()


def test_move_stock_and_receive_use_transactions_and_compose_with_payouts(tmp_path: Path) -> None:
    db = connect(tmp_path / "stock.db", KEY)
    try:
        store = Store(db)
        store.put_product(Product("apples", "Apples", 300, "Fruit", stock=10 * ONE))
        store.put_product(Product("uncounted", "Uncounted", 200, "Fruit", stock=None))

        sqls: list[str] = []
        db.set_trace_callback(sqls.append)
        store.move_stock("apples", "received", 5 * ONE, "Morning box")
        db.set_trace_callback(None)
        assert "BEGIN IMMEDIATE" in sqls
        assert "COMMIT" in sqls
        assert store.stock("apples") == 15 * ONE

        sqls.clear()
        db.set_trace_callback(sqls.append)
        store.receive("apples", 3 * ONE, "Farm delivery")
        db.set_trace_callback(None)
        assert "BEGIN IMMEDIATE" in sqls
        assert "COMMIT" in sqls
        assert store.stock("apples") == 18 * ONE

        payouts = PayoutStore(store)
        kind_id = payouts.put_kind(PayeeKind(0, "Grower", True, True))
        payee_id = payouts.put_payee(Payee(0, kind_id, "Hill Farm", True))

        # PayoutStore.save composes with Store.receive via a nested savepoint
        sqls.clear()
        db.set_trace_callback(sqls.append)
        order = Order(
            payee_id=payee_id,
            rate=None,
            unit="",
            quantity=None,
            amount=2500,
            source=CASH,
            note="Fresh apples",
            received=(("apples", 4 * ONE),),
        )
        payout, created = payouts.save("pay-1", order, 2500, "Alex", "Owner")
        db.set_trace_callback(None)
        assert created is True
        assert payout.amount == 2500
        assert store.stock("apples") == 22 * ONE
        assert "BEGIN IMMEDIATE" in sqls
        assert any(s.startswith("SAVEPOINT ") for s in sqls)
        assert any(s.startswith("RELEASE SAVEPOINT ") for s in sqls)
        assert "COMMIT" in sqls

        # If a second receive inside PayoutStore.save fails, the entire payout and first receive roll back
        bad_order = Order(
            payee_id=payee_id,
            rate=None,
            unit="",
            quantity=None,
            amount=1000,
            source=CASH,
            note="Partial bad",
            received=(("apples", 2 * ONE), ("uncounted", 1 * ONE)),
        )
        with pytest.raises(ValueError, match="not counted"):
            payouts.save("pay-2", bad_order, 1000, "Alex", "Owner")
        assert store.stock("apples") == 22 * ONE
        assert not payouts.recorded("pay-2")
    finally:
        db.close()


def test_store_facade_delegates_to_extracted_repositories_and_save_sale_composes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = connect(tmp_path / "facade.db", KEY)
    try:
        store = Store(db)
        assert isinstance(store.catalog, CatalogStore)
        assert isinstance(store.sales, SaleStore)
        assert isinstance(store.staff, StaffStore)

        # Direct repository usage works alongside Store facade
        store.catalog.put_product(Product("bread", "Bread", 450, "Bakery", stock=5 * ONE))
        store.staff.put_person(Person("Owner", True, "hash", 0, 0.0, True))
        assert [p.key for p in store.products()] == ["bread"]
        assert [p.name for p in store.people()] == ["Owner"]

        # Verify Store.save_sale delegates to CustomerStore.ensure_invoice_customer and InvoiceStore.create
        ensure_calls: list[str] = []
        invoice_calls: list[tuple[int, str, int]] = []
        orig_ensure = store.customers.ensure_invoice_customer
        orig_create = store.invoices.create

        def spy_ensure(name: str):
            ensure_calls.append(name)
            return orig_ensure(name)

        def spy_create(
            sale_id: int,
            customer: str,
            note: str,
            amount: int,
            due_at: str = "",
            customer_id: int | None = None,
        ) -> None:
            invoice_calls.append((sale_id, customer, amount))
            orig_create(sale_id, customer, note, amount, due_at, customer_id)

        monkeypatch.setattr(store.customers, "ensure_invoice_customer", spy_ensure)
        monkeypatch.setattr(store.invoices, "create", spy_create)

        sale = Sale()
        sale.add(store.products(["bread"])[0], ONE)
        sale.pay_invoice(450, "Harbour Cafe and Restaurant on the Old Town Waterfront", "Weekly order")
        sale_id = store.save_sale("chk-inv-1", "Owner", sale)

        assert ensure_calls == ["Harbour Cafe and Restaurant on the Old Town Waterfront"]
        assert invoice_calls == [(sale_id, "Harbour Cafe and Restaurant on the Old Town Waterfront", 450)]
        customer = store.customers.find_by_name("Harbour Cafe and Restaurant on the Old Town Waterfront")
        assert customer is not None
        inv = store.invoices.invoice(sale_id)
        assert inv.customer == "Harbour Cafe and Restaurant on the Old Town Waterfront"
        assert inv.amount == 450
        store.put_setting("payouts.clerk_own", "")
        store.rename_person("Owner", "Manager")
        assert [p.name for p in store.people()] == ["Manager"]
    finally:
        db.close()
