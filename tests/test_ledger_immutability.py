"""Regression tests for append-only ledger immutability triggers and refund idempotency."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from sqlcipher3 import dbapi2 as sqlcipher  # type: ignore[import-untyped]

from napos.data import database
from napos.data.corrections import CorrectionStore
from napos.data.database import MIGRATIONS, connect
from napos.data.invoices import InvoiceStore
from napos.data.payouts import PayoutStore
from napos.data.store import Store
from napos.domain.payouts import Order, Payee, PayeeKind
from napos.domain.sale import ONE, Product, Sale

KEY = bytes(range(32))

ALL_APPEND_ONLY_TABLES = (
    "sale",
    "sale_line",
    "payment",
    "refund",
    "refund_line",
    "refund_method",
    "stock_movement",
    "payment_reversal",
    "cash_drawer_event",
    "day_close",
    "payout",
    "payout_receipt",
    "invoice",
    "invoice_payment",
    "catalog_audit",
    "payment_correction",
    "stored_value_card",
    "stored_value_entry",
)


def _seed_all_append_only_tables(store: Store) -> None:
    """Populate at least one real row in every one of the 18 append-only tables."""
    soap = Product("soap", "Soap", 500, "Goods", stock=0)
    jam = Product("jam", "Jam", 600, "Goods", stock=0)
    store.put_product(soap, actor="Alex")
    store.put_product(replace(soap, price=550), actor="Alex")
    store.move_stock("soap", "received", 5 * ONE, "initial delivery")

    # Insert an explicit catalog_audit row with a non-NULL proposal_id as well.
    with database.transaction(store.db):
        store.db.execute(
            "INSERT INTO catalog_audit (at, actor, product_key, kind, decision, proposal_id, epoch, before, after)"
            " VALUES ('2026-03-11T12:00:00+00:00', 'Alex', 'soap', 'price', 'approved', 'prop-1', 'e1', '500', '550')"
        )

    store.put_product(jam, actor="Alex")
    store.move_stock("jam", "received", 5 * ONE, "delivery")

    # Sale 1: paid by Debit (for refund + payment_correction)
    sale1 = Sale()
    sale1.add(replace(soap, price=550), 2 * ONE)
    sale1.pay_exact("Debit", 1100)
    sale1_id = store.save_sale("chk-1", "Alex", sale1)

    # Refund on Sale 1 (populates refund, refund_line, refund_method, stock_movement returned)
    quote = store.quotes(sale1_id, [ONE])[0]
    store.save_refund("ref-1", sale1_id, "Alex", "damaged", quote, restock=frozenset({0}))

    # Payment reversal, cash drawer event, and day close
    with database.transaction(store.db):
        store.db.execute(
            "INSERT INTO payment_reversal"
            " (request, position, checkout, at, clerk, method, amount, received, authorised_by)"
            " VALUES ('rev-1', 0, 'chk-aborted', '2026-03-11T12:10:00+00:00', 'Alex', 'Debit', 400, 400, 'Admin')"
        )
        store.db.execute(
            "INSERT INTO cash_drawer_event (request, at, kind, amount, clerk, reason, authorised_by)"
            " VALUES ('drv-1', '2026-03-11T12:15:00+00:00', 'no_sale', 0, 'Alex', 'check float', 'Admin')"
        )
        store.db.execute(
            "INSERT INTO day_close"
            " (at, closed_by, opening_float, cash_sales, cash_refunds, top_ups, drops, expected, counted,"
            "  last_sale, last_refund, last_event)"
            " VALUES ('2026-03-11T18:00:00+00:00', 'Admin', 10000, 0, 0, 0, 0, 10000, 10000, 1, 1, 1)"
        )

    # Payout + payout_receipt
    payouts = PayoutStore(store)
    kind_id = payouts.put_kind(PayeeKind(0, "Supplier", True))
    payee_id = payouts.put_payee(Payee(0, kind_id, "Valley Farm"))
    movement_id = store.db.execute(
        "SELECT id FROM stock_movement WHERE kind = 'received' ORDER BY id LIMIT 1"
    ).fetchone()[0]
    order = Order(
        payee_id=payee_id,
        rate=None,
        unit="",
        quantity=None,
        amount=500,
        source="cash",
        note="delivery payment",
        receipts=(int(movement_id),),
        received=(),
    )
    payouts.save("pay-1", order, 500, "Alex", "Admin")

    # Sale 2: Invoice + invoice_payment
    sale2 = Sale()
    sale2.add(jam, ONE)
    sale2.pay_invoice(600, "Pat")
    sale2_id = store.save_sale("chk-2", "Alex", sale2)
    invoices = InvoiceStore(store)
    invoices.mark_paid("inv-pay-1", sale2_id, "Cash", 600, 600, "paid in full", "Alex", "Admin")

    # Sale 3: payment_correction (needs an un-refunded sale with a payment)
    sale3 = Sale()
    sale3.add(jam, ONE)
    sale3.pay_exact("Debit", 600)
    sale3_id = store.save_sale("chk-3", "Alex", sale3)
    corrections = CorrectionStore(store)
    standing = corrections.standing(sale3_id)[0]
    corrections.correct("cor-1", sale3_id, standing, "Credit", "wrong card type", "Alex", "Admin")

    # Stored value card + stored value entry
    with database.transaction(store.db):
        store.stored_value.issue(
            request="sv-issue-1",
            code="GC-1000-2000",
            amount=1000,
            clerk="Alex",
            sale_id=sale3_id,
        )


def test_fresh_database_reaches_latest_version_with_all_triggers(tmp_path: Path) -> None:
    db = connect(tmp_path / "till.db", KEY)
    try:
        assert db.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)

        triggers = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'").fetchall()}
        expected = {
            "sale_no_update",
            "sale_no_delete",
            "sale_no_replace",
            "sale_line_no_update",
            "sale_line_no_delete",
            "sale_line_no_replace",
            "refund_no_update",
            "refund_no_delete",
            "refund_no_replace",
            "refund_line_no_update",
            "refund_line_no_delete",
            "refund_line_no_replace",
            "refund_method_no_update",
            "refund_method_no_delete",
            "refund_method_no_replace",
            "payout_receipt_no_replace",
            "stock_movement_no_update",
            "stock_movement_no_delete",
            "stock_movement_no_replace",
            "catalog_audit_no_update",
            "catalog_audit_no_delete",
            "catalog_audit_no_replace",
        }
        assert expected <= triggers
    finally:
        db.close()


def test_all_18_append_only_tables_reject_update_and_delete(tmp_path: Path) -> None:
    db = connect(tmp_path / "till.db", KEY)
    try:
        store = Store(db)
        _seed_all_append_only_tables(store)

        # Verify every one of the 18 tables actually has at least one row.
        for table in ALL_APPEND_ONLY_TABLES:
            count = db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
            assert count >= 1, f"{table} should be populated for immutability verification"

        update_statements = {
            "sale": "UPDATE sale SET total = total + 1",
            "sale_line": "UPDATE sale_line SET net = net + 1",
            "payment": "UPDATE payment SET applied = applied + 1",
            "refund": "UPDATE refund SET reason = 'tampered'",
            "refund_line": "UPDATE refund_line SET amount = amount + 1",
            "refund_method": "UPDATE refund_method SET amount = amount + 1",
            "stock_movement": "UPDATE stock_movement SET quantity = quantity + 1",
            "payment_reversal": "UPDATE payment_reversal SET amount = amount + 1",
            "cash_drawer_event": "UPDATE cash_drawer_event SET reason = 'tampered'",
            "day_close": "UPDATE day_close SET counted = counted + 1",
            "payout": "UPDATE payout SET note = 'tampered'",
            "payout_receipt": "UPDATE payout_receipt SET movement_id = movement_id",
            "invoice": "UPDATE invoice SET note = 'tampered'",
            "invoice_payment": "UPDATE invoice_payment SET note = 'tampered'",
            "catalog_audit": "UPDATE catalog_audit SET decision = 'tampered'",
            "payment_correction": "UPDATE payment_correction SET reason = 'tampered'",
            "stored_value_card": "UPDATE stored_value_card SET kind = 'store_credit'",
            "stored_value_entry": "UPDATE stored_value_entry SET note = 'tampered'",
        }
        assert tuple(update_statements) == ALL_APPEND_ONLY_TABLES

        for table, update_sql in update_statements.items():
            with pytest.raises(sqlcipher.IntegrityError):
                db.execute(update_sql)
            with pytest.raises(sqlcipher.IntegrityError):
                db.execute(f"DELETE FROM {table}")
    finally:
        db.close()


def test_insert_or_replace_blocked_on_keyed_append_only_tables(tmp_path: Path) -> None:
    db = connect(tmp_path / "till.db", KEY)
    try:
        store = Store(db)
        _seed_all_append_only_tables(store)

        # Keyed tables newly protected in migration 43:
        # 1. sale (duplicate id and duplicate checkout)
        with pytest.raises(sqlcipher.IntegrityError):
            db.execute("INSERT OR REPLACE INTO sale SELECT * FROM sale LIMIT 1")
        with pytest.raises(sqlcipher.IntegrityError):
            db.execute(
                "INSERT OR REPLACE INTO sale (id, checkout, at, clerk, total, rounding)"
                " VALUES (9999, 'chk-1', '2026-03-11T12:00:00+00:00', 'Alex', 100, 0)"
            )

        # 2. sale_line (duplicate primary key (sale_id, position))
        with pytest.raises(sqlcipher.IntegrityError):
            db.execute("INSERT OR REPLACE INTO sale_line SELECT * FROM sale_line LIMIT 1")

        # 3. refund (duplicate id and duplicate request)
        with pytest.raises(sqlcipher.IntegrityError):
            db.execute("INSERT OR REPLACE INTO refund SELECT * FROM refund LIMIT 1")
        with pytest.raises(sqlcipher.IntegrityError):
            db.execute(
                "INSERT OR REPLACE INTO refund (id, request, sale_id, at, clerk, reason, money, money_paid, handover)"
                " VALUES (9999, 'ref-1', 1, '2026-03-11T12:00:00+00:00', 'Alex', 'dup', 550, 0, '[0, [], 0, 0]')"
            )

        # 4. refund_line (duplicate primary key (refund_id, position))
        with pytest.raises(sqlcipher.IntegrityError):
            db.execute("INSERT OR REPLACE INTO refund_line SELECT * FROM refund_line LIMIT 1")

        db.execute("PRAGMA recursive_triggers = OFF")
        for table in ("refund_method", "payout_receipt"):
            original = db.execute(f"SELECT rowid, * FROM {table}").fetchall()
            assert original
            with pytest.raises(sqlcipher.IntegrityError, match="never replaced"):
                db.execute(f"INSERT OR REPLACE INTO {table} (rowid) VALUES (?)", (original[0][0],))
            assert db.execute(f"SELECT rowid, * FROM {table}").fetchall() == original
        with pytest.raises(sqlcipher.IntegrityError, match="never replaced"):
            db.execute("INSERT OR REPLACE INTO payout_receipt SELECT * FROM payout_receipt LIMIT 1")

        # 5. stock_movement (duplicate id)
        with pytest.raises(sqlcipher.IntegrityError):
            db.execute("INSERT OR REPLACE INTO stock_movement SELECT * FROM stock_movement LIMIT 1")

        # 6. catalog_audit (duplicate id and duplicate non-NULL proposal_id)
        with pytest.raises(sqlcipher.IntegrityError):
            db.execute("INSERT OR REPLACE INTO catalog_audit SELECT * FROM catalog_audit LIMIT 1")
        with pytest.raises(sqlcipher.IntegrityError):
            db.execute(
                "INSERT OR REPLACE INTO catalog_audit"
                " (id, at, actor, product_key, kind, decision, proposal_id, epoch, before, after)"
                " VALUES (9999, '2026-03-11T12:00:00+00:00', 'Alex', 'soap', 'price', 'approved', 'prop-1', 'e2', '1', '2')"
            )

        # Multiple catalog_audit rows with proposal_id IS NULL remain allowed (manual edits).
        before_count = db.execute("SELECT count(*) FROM catalog_audit WHERE proposal_id IS NULL").fetchone()[0]
        assert before_count >= 2
        with database.transaction(db):
            db.execute(
                "INSERT INTO catalog_audit (at, actor, product_key, kind, decision, proposal_id, epoch, before, after)"
                " VALUES ('2026-03-11T12:05:00+00:00', 'Alex', 'soap', 'price', 'manual', NULL, NULL, '550', '560')"
            )
        after_count = db.execute("SELECT count(*) FROM catalog_audit WHERE proposal_id IS NULL").fetchone()[0]
        assert after_count == before_count + 1
    finally:
        db.close()


def test_upgrade_installing_immutability_triggers_preserves_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "till.db"
    prior_version = next(i for i, sql in enumerate(MIGRATIONS) if "sale_no_update" in sql)
    target_tables = (
        "sale",
        "sale_line",
        "refund",
        "refund_line",
        "refund_method",
        "stock_movement",
        "catalog_audit",
    )

    with monkeypatch.context() as old:
        old.setattr(database, "MIGRATIONS", MIGRATIONS[:prior_version])
        prior_db = connect(path, KEY)
        try:
            assert prior_db.execute("PRAGMA user_version").fetchone()[0] == prior_version
            _seed_all_append_only_tables(Store(prior_db))
            before = {table: prior_db.execute(f"SELECT * FROM {table}").fetchall() for table in target_tables}
        finally:
            prior_db.close()

    upgraded = connect(path, KEY)
    try:
        assert upgraded.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)
        assert (tmp_path / f"till.db.before-{len(MIGRATIONS)}-from-{prior_version}").exists()

        # Historical rows are completely untouched.
        for table in target_tables:
            assert upgraded.execute(f"SELECT * FROM {table}").fetchall() == before[table], table

        # All 7 tables now reject UPDATE and DELETE.
        for table in target_tables:
            with pytest.raises(sqlcipher.IntegrityError):
                upgraded.execute(f"DELETE FROM {table}")
        with pytest.raises(sqlcipher.IntegrityError):
            upgraded.execute("UPDATE sale SET total = total + 1")
        with pytest.raises(sqlcipher.IntegrityError):
            upgraded.execute("UPDATE sale_line SET net = net + 1")
        with pytest.raises(sqlcipher.IntegrityError):
            upgraded.execute("UPDATE refund SET reason = 'changed'")
        with pytest.raises(sqlcipher.IntegrityError):
            upgraded.execute("UPDATE refund_line SET amount = amount + 1")
        with pytest.raises(sqlcipher.IntegrityError):
            upgraded.execute("UPDATE refund_method SET amount = amount + 1")
        with pytest.raises(sqlcipher.IntegrityError):
            upgraded.execute("UPDATE stock_movement SET quantity = quantity + 1")
        with pytest.raises(sqlcipher.IntegrityError):
            upgraded.execute("UPDATE catalog_audit SET decision = 'changed'")
    finally:
        upgraded.close()


def test_save_refund_idempotency_accepts_identical_retry_and_rejects_mismatch(tmp_path: Path) -> None:
    db = connect(tmp_path / "till.db", KEY)
    try:
        store = Store(db)
        soap = Product("soap", "Soap", 500, "Goods", stock=0)
        jam = Product("jam", "Jam", 500, "Goods", stock=0)
        store.put_product(soap)
        store.put_product(jam)

        sale1 = Sale()
        sale1.add(soap, 2 * ONE)
        sale1.add(jam, ONE)
        sale1.pay_cash(1500)
        sale1_id = store.save_sale("s1", "Alex", sale1)

        sale2 = Sale()
        sale2.add(soap, ONE)
        sale2.pay_cash(500)
        sale2_id = store.save_sale("s2", "Alex", sale2)

        quote_s1_one_soap = store.quotes(sale1_id, [ONE, 0])[0]
        quote_s1_two_soap = store.quotes(sale1_id, [2 * ONE, 0])[0]
        quote_s1_one_jam = store.quotes(sale1_id, [0, ONE])[0]
        quote_s2_one_soap = store.quotes(sale2_id, [ONE])[0]

        first = store.save_refund("req-dup", sale1_id, "Alex", "damaged", quote_s1_one_soap)
        assert first == quote_s1_one_soap.handover
        assert db.execute("SELECT count(*) FROM refund").fetchone()[0] == 1

        # Exact retry returns the stored handover and writes nothing.
        retry = store.save_refund("req-dup", sale1_id, "Alex", "damaged", quote_s1_one_soap)
        assert retry == first
        assert db.execute("SELECT count(*) FROM refund").fetchone()[0] == 1

        # Reusing request ID for a different sale raises ValueError and writes nothing.
        with pytest.raises(ValueError, match="already recorded something else"):
            store.save_refund("req-dup", sale2_id, "Alex", "damaged", quote_s2_one_soap)
        assert db.execute("SELECT count(*) FROM refund").fetchone()[0] == 1

        # Reusing request ID for a different amount on the same sale raises ValueError and writes nothing.
        with pytest.raises(ValueError, match="already recorded something else"):
            store.save_refund("req-dup", sale1_id, "Alex", "damaged", quote_s1_two_soap)
        assert db.execute("SELECT count(*) FROM refund").fetchone()[0] == 1

        # Reusing request ID for a different line item (same $5.00 amount) on the same sale raises ValueError.
        with pytest.raises(ValueError, match="already recorded something else"):
            store.save_refund("req-dup", sale1_id, "Alex", "damaged", quote_s1_one_jam)
        assert db.execute("SELECT count(*) FROM refund").fetchone()[0] == 1
    finally:
        db.close()


@pytest.mark.parametrize("only_negative", [False, True])
def test_legacy_negative_rowid_does_not_block_ordinary_refund_appends(
    tmp_path: Path, monkeypatch, only_negative
) -> None:
    path = tmp_path / "negative.db"
    with monkeypatch.context() as old:
        version = next(i for i, migration in enumerate(MIGRATIONS) if "refund_method_reserved_rowid" in migration)
        old.setattr(database, "MIGRATIONS", MIGRATIONS[:version])
        db = connect(path, KEY)
        try:
            _seed_all_append_only_tables(Store(db))
            db.execute("INSERT INTO refund_method SELECT * FROM refund_method LIMIT 1")
            db.execute(
                "INSERT INTO refund_method (rowid, refund_id, method, held, amount, vouchers, forfeited, given_by, payment)"
                " SELECT -1, refund_id, method, held, amount, vouchers, forfeited, given_by, payment FROM refund_method LIMIT 1"
            )
            if only_negative:
                db.execute("DROP TRIGGER refund_method_no_update")
                db.execute("UPDATE refund_method SET rowid = -10 - rowid")
                db.execute(
                    "CREATE TRIGGER refund_method_no_update BEFORE UPDATE ON refund_method"
                    " BEGIN SELECT RAISE(ABORT, 'immutable'); END"
                )
        finally:
            db.close()
    db = connect(path, KEY)
    try:
        db.execute("INSERT INTO refund_method SELECT * FROM refund_method LIMIT 1")
        with pytest.raises(sqlcipher.IntegrityError, match="reserved"):
            db.execute(
                "INSERT OR REPLACE INTO refund_method (rowid, refund_id, method, held, amount, vouchers,"
                " forfeited, given_by, payment) SELECT -1, refund_id, method, held, amount + 1, vouchers,"
                " forfeited, given_by, payment FROM refund_method LIMIT 1"
            )
    finally:
        db.close()
