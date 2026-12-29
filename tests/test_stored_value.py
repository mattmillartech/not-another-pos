"""Tests for the offline append-only stored-value ledger (gift cards and store credit)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import pytest
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest
from sqlcipher3 import dbapi2 as sqlcipher
from ui_helpers import ScreenHarness, admin, assert_no_text_overlap, enter

from napos.data import database
from napos.data.database import MIGRATIONS, connect, transaction
from napos.data.reports import ReportStore
from napos.data.store import Store
from napos.domain.access import Person
from napos.domain.corrections import Standing, refused_target
from napos.domain.corrections import blocked as correction_blocked
from napos.domain.discount import Discount
from napos.domain.methods import OtherMethod
from napos.domain.money import ONE
from napos.domain.refunds import CASH, GIFT_CARD, INVOICE, Choice, MethodReturn, store_credit_eligible
from napos.domain.reports import reconcile
from napos.domain.sale import Product, Sale
from napos.domain.stored_value import (
    MAX_LOAD,
    check_adjustment,
    check_load_amount,
    check_redemption,
    entry_kind_label,
    generate_code,
    normalize_code,
    validate_code,
)
from napos.domain.tax import TaxRate, TaxSettings
from napos.services.access import hash_passcode
from napos.services.day_close import DayCloseService, format_z_report
from napos.services.till import SaveFailed, Till, open_trial
from napos.ui.controller import Controller


def _open_store(tmp_path: Path) -> Store:
    return Store(connect(tmp_path / "shop.db", b"k" * 32))


def _open_till(tmp_path: Path) -> Till:
    clerk = Person("Alex", admin=False)
    owner = Person("Owner", admin=True, passcode=hash_passcode("1234"))
    products = [
        Product("mug", "Ceramic Mug", 2374, "Goods"),
        Product("shirt", "Shirt", 1500, "Goods"),
    ]
    till = open_trial(tmp_path / "shop", products, TaxSettings(), people=[clerk, owner])
    if till.needs_setup:
        till.complete_setup("1234")
    return till


# ---------------------------------------------------------------------------
# 1. Pure-Python domain rules
# ---------------------------------------------------------------------------


def test_code_normalization_validation_and_generation() -> None:
    assert normalize_code("  gc-4829-1037  ") == "GC-4829-1037"
    assert validate_code("gc-4829-1037") == "GC-4829-1037"
    assert validate_code("SC123456") == "SC123456"

    with pytest.raises(ValueError, match="Enter or scan"):
        validate_code("   ")
    with pytest.raises(ValueError, match="8 to 32"):
        validate_code("AB")
    with pytest.raises(ValueError, match="letters, digits, and hyphens"):
        validate_code("GC 4829!")

    code = generate_code("GC")
    assert code.startswith("GC-")
    assert validate_code(code) == code

    sc = generate_code("SC")
    assert sc.startswith("SC-")
    assert validate_code(sc) == sc


def test_load_redemption_and_adjustment_rules() -> None:
    check_load_amount(5000)
    with pytest.raises(ValueError):
        check_load_amount(0)
    with pytest.raises(ValueError):
        check_load_amount(-100)
    with pytest.raises(ValueError):
        check_load_amount(MAX_LOAD + 1)

    assert check_redemption(5000, 2374, 2374) == 2374
    with pytest.raises(ValueError):
        check_redemption(5000, 0, 2374)
    with pytest.raises(ValueError):
        check_redemption(5000, 6000, 6000)
    with pytest.raises(ValueError):
        check_redemption(5000, 3000, 2374)

    assert check_adjustment(1000, 500, "Customer goodwill", "Owner") == "Customer goodwill"
    assert check_adjustment(1000, -500, "Correction", "Owner") == "Correction"
    with pytest.raises(ValueError):
        check_adjustment(1000, 0, "Zero", "Owner")
    with pytest.raises(ValueError):
        check_adjustment(1000, -1500, "Too much", "Owner")
    with pytest.raises(ValueError):
        check_adjustment(1000, 500, "   ", "Owner")
    with pytest.raises(ValueError):
        check_adjustment(1000, 500, "Valid reason", "")

    assert entry_kind_label("issue") == "Issued"
    assert entry_kind_label("reload") == "Reloaded"
    assert entry_kind_label("redeem") == "Redeemed"
    assert entry_kind_label("reversal") == "Reversed"
    assert entry_kind_label("refund_credit") == "Store credit"
    assert entry_kind_label("adjustment") == "Adjustment"


def test_sale_gift_card_line_is_non_taxable_and_not_discounted() -> None:
    tax = TaxSettings(enabled=True, rates=(TaxRate("std", "HST", 1300),), default="std")
    coffee = Product("coffee", "Coffee", 1000, "Drinks", tax="std")
    sale = Sale(tax=tax)
    sale.add(coffee)
    sale.add_gift_card(5000, "gc-4829-1037")

    assert len(sale.lines) == 2
    gc_line = sale.lines[1]
    assert gc_line.is_gift_card
    assert gc_line.gift_card_code == "GC-4829-1037"
    assert gc_line.gift_card_action == "issue"
    assert gc_line.product.price == 5000
    assert gc_line.quantity == ONE

    # Coffee $10.00 + 13% tax ($1.30) = $11.30; Gift card $50.00 + $0.00 tax = $50.00
    assert sale.tax_total == 130
    assert sale.total == 6130

    # A 10% basket discount applies only to merchandise, not to gift card stored value
    sale.set_discount(Discount(label="10% off", points=1000))
    assert sale.discount_total == 100  # 10% of $10.00 coffee only
    assert sale.tax_total == 117  # 13% of $9.00 coffee
    assert sale.total == 6017  # $9.00 + $1.17 + $50.00


def test_sale_pay_gift_card_preserves_remaining_balance() -> None:
    sale = Sale()
    sale.add(Product("mug", "Ceramic Mug", 2374, "Goods"))

    payment = sale.pay_gift_card("gc-4829-1037", 2374, 5000)
    assert payment.method == GIFT_CARD
    assert payment.gift_card_code == "GC-4829-1037"
    assert payment.applied == 2374
    assert payment.unused == 0
    assert sale.due == 0
    assert sale.paid == 2374

    # Overdraw is rejected
    sale2 = Sale()
    sale2.add(Product("coat", "Coat", 6000, "Goods"))
    with pytest.raises(ValueError, match="balance"):
        sale2.pay_gift_card("GC-4829-1037", 6000, 5000)

    # Partial redemption leaves remainder due for split payment
    partial = sale2.pay_gift_card("GC-4829-1037", 5000, 5000)
    assert partial.applied == 5000
    assert partial.unused == 0
    assert sale2.due == 1000


def test_store_credit_eligibility_and_correction_blocking() -> None:
    cash_choice = Choice(money=1000, money_parts=(MethodReturn(CASH, 1000),))
    assert store_credit_eligible(cash_choice) == 1000

    restricted_choice = Choice(money=0, methods=(MethodReturn("Meal voucher", 1000),))
    assert store_credit_eligible(restricted_choice) == 0

    invoice_choice = Choice(money=1000, money_parts=(MethodReturn(INVOICE, 1000),))
    assert store_credit_eligible(invoice_choice, invoice_paid=False) == 0
    assert store_credit_eligible(invoice_choice, invoice_paid=True) == 1000

    # Gift card payments cannot be edited via payment corrections
    standing = Standing(
        position=1,
        method=GIFT_CARD,
        amount=1000,
        received=1000,
        denomination=0,
        restricted=False,
        same_form=False,
        gives_change=False,
        correction=0,
    )
    assert correction_blocked(standing, GIFT_CARD) != ""
    assert refused_target(GIFT_CARD, None, GIFT_CARD, False, standing, True, 5) != ""


# ---------------------------------------------------------------------------
# 2. Database immutability & overdraw triggers
# ---------------------------------------------------------------------------


def test_stored_value_tables_are_append_only_and_prevent_overdraw(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    conn = store.db

    store.stored_value.issue(
        request="test:issue:1",
        code="GC-1001-2002",
        amount=5000,
        clerk="Owner",
    )

    # UPDATE on stored_value_card is blocked
    with pytest.raises(sqlcipher.IntegrityError, match="never changed"):
        conn.execute("UPDATE stored_value_card SET kind = 'store_credit' WHERE code = 'GC-1001-2002'")

    # DELETE on stored_value_card is blocked
    with pytest.raises(sqlcipher.IntegrityError, match="never deleted"):
        conn.execute("DELETE FROM stored_value_card WHERE code = 'GC-1001-2002'")

    # UPDATE on stored_value_entry is blocked
    with pytest.raises(sqlcipher.IntegrityError, match="never changed"):
        conn.execute("UPDATE stored_value_entry SET amount = 9999 WHERE code = 'GC-1001-2002'")

    # DELETE on stored_value_entry is blocked
    with pytest.raises(sqlcipher.IntegrityError, match="never deleted"):
        conn.execute("DELETE FROM stored_value_entry WHERE code = 'GC-1001-2002'")

    # Overdraw is blocked at the SQLite trigger level
    with pytest.raises(sqlcipher.IntegrityError, match="below zero"):
        conn.execute(
            """
            INSERT INTO stored_value_entry (request, code, at, kind, amount, checkout, clerk, authorised_by, note)
            VALUES ('test:overdraw', 'GC-1001-2002', '2026-12-28T10:00:00Z', 'redeem', -5001, '', 'Owner', '', '')
            """
        )

    # Adjustment without note or authorised_by is blocked by CHECK constraint
    with pytest.raises(sqlcipher.IntegrityError):
        conn.execute(
            """
            INSERT INTO stored_value_entry (request, code, at, kind, amount, checkout, clerk, authorised_by, note)
            VALUES ('test:bad-adj', 'GC-1001-2002', '2026-12-28T10:00:00Z', 'adjustment', 100, '', 'Owner', '', '')
            """
        )

    assert store.stored_value.balance("GC-1001-2002") == 5000


# ---------------------------------------------------------------------------
# 3. End-to-end store & service workflows
# ---------------------------------------------------------------------------


def test_sell_and_reload_gift_card_atomic_and_receipt(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    tax = TaxSettings(enabled=True, rates=(TaxRate("std", "HST", 1300),), default="std")

    # 1. Sell a new $50.00 gift card alongside a taxable $10.00 item
    sale = Sale(tax=tax)
    sale.add(Product("tea", "Tea", 1000, "Drinks", tax="std"))
    sale.add_gift_card(5000, "GC-4829-1037")
    sale.pay_cash(6130)
    sale_id = store.save_sale("sale-gc-issue-1", "Owner", sale)

    assert store.stored_value.balance("GC-4829-1037") == 5000
    assert store.stored_value.total_liability() == 5000

    receipt = store.sale_receipt(sale_id)
    assert receipt is not None
    gc_lines = [line for line in receipt.lines if "1037" in line.name and "1037" in line.detail]
    assert len(gc_lines) == 1
    assert "$50.00" in gc_lines[0].detail

    # 2. Reload the same card with $25.00
    reload_sale = Sale(tax=tax)
    reload_sale.add_gift_card(2500, "GC-4829-1037", reload=True)
    reload_sale.pay_cash(2500)
    store.save_sale("sale-gc-reload-1", "Owner", reload_sale)

    assert store.stored_value.balance("GC-4829-1037") == 7500
    entries = store.stored_value.entries("GC-4829-1037")
    assert [e.kind for e in entries] == ["issue", "reload"]
    assert [e.amount for e in entries] == [5000, 2500]


def test_partial_redemption_split_payment_crash_recovery_and_reversal(tmp_path: Path) -> None:
    store = _open_store(tmp_path)

    # Issue a $50.00 gift card
    issue_sale = Sale()
    issue_sale.add_gift_card(5000, "GC-4829-1037")
    issue_sale.pay_cash(5000)
    store.save_sale("issue-50", "Owner", issue_sale)
    assert store.stored_value.balance("GC-4829-1037") == 5000

    # 1. Partial redemption ($23.74) with pending checkout crash-recovery idempotency
    sale1 = Sale()
    sale1.add(Product("mug", "Mug", 2374, "Goods"))
    sale1.pay_gift_card("GC-4829-1037", 2374, 5000)

    store.save_pending("chk-1", "Owner", sale1)
    # Balance is already reserved in ledger during pending checkout
    assert store.stored_value.balance("GC-4829-1037") == 2626

    # Completing the sale with the same checkout id is idempotent (no double-deduction)
    store.save_sale("chk-1", "Owner", sale1)
    assert store.stored_value.balance("GC-4829-1037") == 2626

    # 2. Split payment: $26.26 gift card + $13.74 cash on a $40.00 basket, then reversed!
    sale2 = Sale()
    sale2.add(Product("kettle", "Kettle", 4000, "Goods"))
    sale2.pay_gift_card("GC-4829-1037", 2626, 2626)
    store.save_pending("chk-2", "Owner", sale2)
    assert store.stored_value.balance("GC-4829-1037") == 0

    # Reverse the pending payment before unlocking the basket
    store.save_reversal("rev-chk-2", "chk-2", "Owner", "Owner", sale2)
    assert store.stored_value.balance("GC-4829-1037") == 2626
    assert store.pending_checkouts() == []

    entries = store.stored_value.entries("GC-4829-1037")
    assert [e.kind for e in entries] == ["issue", "redeem", "redeem", "reversal"]
    assert sum(e.amount for e in entries) == 2626


def test_refund_to_store_credit_no_cash_drawer_and_restricted_voucher_guard(tmp_path: Path) -> None:
    store = _open_store(tmp_path)

    # 1. Normal cash sale -> refund to new store credit card
    sale = Sale()
    sale.add(Product("shirt", "Shirt", 3000, "Goods"))
    sale.pay_cash(3000)
    sale_id = store.save_sale("sale-shirt", "Owner", sale)

    totals_before = store.day_totals()
    assert dict(totals_before.sales_by_method).get(CASH, 0) == 3000
    assert dict(totals_before.refunds_by_method).get(CASH, 0) == 0

    sc_code = store.stored_value.generate_unique_code("SC")
    quotes = store.quotes(sale_id, [ONE], to_store_credit=True, store_credit_code=sc_code)
    assert len(quotes) == 1
    hand = store.save_refund(
        "refund-to-sc-1",
        sale_id,
        "Owner",
        "Customer returned shirt",
        quotes[0],
        to_store_credit=True,
        store_credit_code=sc_code,
    )
    assert hand.cash == 0
    assert hand.other[0].method == GIFT_CARD
    assert hand.other[0].gift_card_code == sc_code
    assert hand.other[0].amount == 3000

    # Expected cash is unchanged because no cash left the drawer
    totals_after = store.day_totals()
    assert dict(totals_after.refunds_by_method).get(CASH, 0) == 0
    assert store.stored_value.balance(sc_code) == 3000
    summary = store.stored_value.summary(sc_code)
    assert summary is not None
    assert summary.card.kind == "store_credit"

    # 2. Restricted voucher sale -> store credit option does not override restricted voucher rules
    voucher = OtherMethod(key="meal", name="Meal voucher", restricted=True, same_form=True, change=False)
    store.put_method(voucher)
    v_sale = Sale(methods={voucher.key: voucher.rules})
    v_sale.add(Product("soup", "Soup", 1200, "Food", eligible=frozenset({"meal"})))
    v_sale.pay_other(voucher.key, 1200)
    v_sale_id = store.save_sale("sale-voucher", "Owner", v_sale)

    v_quotes = store.quotes(v_sale_id, [ONE], to_store_credit=True, store_credit_code="SC-9999-8888")
    assert all(part.method != GIFT_CARD for quote in v_quotes for part in quote.handover.other)


def test_split_debit_and_cash_full_refund_to_store_credit(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    reports = ReportStore(store)

    sale = Sale()
    sale.add(Product("hat", "Hat", 2000, "Goods"))
    sale.pay_exact("Debit", 1200)
    sale.pay_cash(800)
    sale_id = store.save_sale("sale-split-full", "Owner", sale)

    sc_code = store.stored_value.generate_unique_code("SC")
    quotes = store.quotes(sale_id, [ONE], to_store_credit=True, store_credit_code=sc_code)
    assert len(quotes) == 1
    hand = store.save_refund(
        "refund-split-full",
        sale_id,
        "Owner",
        "Customer returned hat",
        quotes[0],
        to_store_credit=True,
        store_credit_code=sc_code,
    )
    assert hand.cash == 0
    assert len(hand.other) == 1
    assert hand.other[0].method == GIFT_CARD
    assert hand.other[0].gift_card_code == sc_code
    assert hand.other[0].amount == 2000

    rows = store.db.execute("SELECT method, given_by, payment, amount FROM refund_method ORDER BY rowid").fetchall()
    assert rows == [("Debit", GIFT_CARD, 0, 1200), (CASH, GIFT_CARD, 0, 800)]
    assert sum(amount for _, _, _, amount in rows) == 2000
    assert store.stored_value.balance(sc_code) == 2000

    totals = store.day_totals()
    assert dict(totals.refunds_by_method).get(GIFT_CARD, 0) == 2000
    assert dict(totals.refunds_by_method).get(CASH, 0) == 0

    reach = reports.between_closes(0)
    entries = reports.entries(reach)
    payments = reports.payments(reach)
    check = reconcile(entries, payments)
    gc_way = next(way for way in payments.ways if way.method == GIFT_CARD)
    assert gc_way.back == 2000
    assert payments.back == 2000
    assert check.rounding == 0
    assert check.missing == 0


def test_split_debit_and_cash_partial_refunds_to_store_credit(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    reports = ReportStore(store)

    sale = Sale()
    sale.add(Product("item-a", "Item A", 1400, "Goods"))
    sale.add(Product("item-b", "Item B", 600, "Goods"))
    sale.pay_exact("Debit", 1200)
    sale.pay_cash(800)
    sale_id = store.save_sale("sale-split-partial", "Owner", sale)

    sc_code_1 = store.stored_value.generate_unique_code("SC")
    quotes_1 = store.quotes(sale_id, [ONE, 0], to_store_credit=True, store_credit_code=sc_code_1)
    assert len(quotes_1) == 1
    hand_1 = store.save_refund(
        "refund-split-partial-1",
        sale_id,
        "Owner",
        "Returned item A",
        quotes_1[0],
        to_store_credit=True,
        store_credit_code=sc_code_1,
    )
    assert hand_1.cash == 0
    assert hand_1.other[0].method == GIFT_CARD
    assert hand_1.other[0].amount == 1400

    sc_code_2 = store.stored_value.generate_unique_code("SC")
    quotes_2 = store.quotes(sale_id, [0, ONE], to_store_credit=True, store_credit_code=sc_code_2)
    assert len(quotes_2) == 1
    hand_2 = store.save_refund(
        "refund-split-partial-2",
        sale_id,
        "Owner",
        "Returned item B",
        quotes_2[0],
        to_store_credit=True,
        store_credit_code=sc_code_2,
    )
    assert hand_2.cash == 0
    assert hand_2.other[0].method == GIFT_CARD
    assert hand_2.other[0].amount == 600

    rows = store.db.execute(
        "SELECT refund_id, method, given_by, payment, amount FROM refund_method ORDER BY rowid"
    ).fetchall()
    assert [(m, g, p, a) for _, m, g, p, a in rows] == [
        ("Debit", GIFT_CARD, 0, 1200),
        (CASH, GIFT_CARD, 0, 200),
        (CASH, GIFT_CARD, 0, 600),
    ]
    assert store.stored_value.balance(sc_code_1) == 1400
    assert store.stored_value.balance(sc_code_2) == 600
    assert dict(store.day_totals().refunds_by_method).get(GIFT_CARD, 0) == 2000

    reach = reports.between_closes(0)
    check = reconcile(reports.entries(reach), reports.payments(reach))
    assert check.rounding == 0
    assert check.missing == 0


def test_split_debit_and_gift_card_to_store_credit_and_standard_split_refund(tmp_path: Path) -> None:
    store = _open_store(tmp_path)

    # Issue a gift card for $10.00
    gc_issue = Sale()
    gc_issue.add_gift_card(1000, "GC-2222-3333")
    gc_issue.pay_cash(1000)
    store.save_sale("sale-issue-gc", "Owner", gc_issue)

    # 1. Split sale: Debit at position 0 + Gift card at position 1 -> refunded to store credit
    sale_1 = Sale()
    sale_1.add(Product("scarf", "Scarf", 2000, "Goods"))
    sale_1.pay_exact("Debit", 1200)
    sale_1.pay_gift_card("GC-2222-3333", 800, 1000)
    sale_1_id = store.save_sale("sale-debit-gc", "Owner", sale_1)

    sc_code = store.stored_value.generate_unique_code("SC")
    quotes_1 = store.quotes(sale_1_id, [ONE], to_store_credit=True, store_credit_code=sc_code)
    assert len(quotes_1) == 1
    hand_1 = store.save_refund(
        "refund-debit-gc-to-sc",
        sale_1_id,
        "Owner",
        "Returned scarf",
        quotes_1[0],
        to_store_credit=True,
        store_credit_code=sc_code,
    )
    assert hand_1.cash == 0
    assert len(hand_1.other) == 1
    assert hand_1.other[0].method == GIFT_CARD
    assert hand_1.other[0].amount == 2000
    assert store.stored_value.balance(sc_code) == 2000

    rows_1 = store.db.execute(
        "SELECT method, given_by, payment, amount FROM refund_method"
        " WHERE refund_id = (SELECT id FROM refund WHERE request = ?)"
        " ORDER BY rowid",
        ("refund-debit-gc-to-sc",),
    ).fetchall()
    assert rows_1 == [("Debit", GIFT_CARD, 0, 1200), (GIFT_CARD, GIFT_CARD, 1, 800)]

    # 2. Non-store-credit split refund: Debit at position 0 + Cash at position 1
    sale_2 = Sale()
    sale_2.add(Product("belt", "Belt", 2000, "Goods"))
    sale_2.pay_exact("Debit", 1200)
    sale_2.pay_cash(800)
    sale_2_id = store.save_sale("sale-debit-cash-std", "Owner", sale_2)

    quotes_2 = store.quotes(sale_2_id, [ONE])
    assert len(quotes_2) == 1
    hand_2 = store.save_refund(
        "refund-debit-cash-std",
        sale_2_id,
        "Owner",
        "Returned belt",
        quotes_2[0],
    )
    assert hand_2.cash == 800
    assert len(hand_2.other) == 1
    assert hand_2.other[0].method == "Debit"
    assert hand_2.other[0].amount == 1200
    assert hand_2.other[0].payment == 0

    rows_2 = store.db.execute(
        "SELECT method, given_by, payment, amount FROM refund_method"
        " WHERE refund_id = (SELECT id FROM refund WHERE request = ?)"
        " ORDER BY rowid",
        ("refund-debit-cash-std",),
    ).fetchall()
    assert rows_2 == [("Debit", "Debit", 0, 1200), (CASH, CASH, 0, 800)]


def test_reports_and_day_close_separate_gift_cards_from_merchandise_with_zero_drift(tmp_path: Path) -> None:
    till = _open_till(tmp_path)
    try:
        store = till.store
        reports = ReportStore(store)
        day_close = DayCloseService(till)

        # Sale 1: $50.00 gift card paid in cash (liability, NOT merchandise revenue)
        s1 = Sale()
        s1.add_gift_card(5000, "GC-1111-2222")
        s1.pay_cash(5000)
        store.save_sale("rep-s1", "Owner", s1)

        # Sale 2: $20.00 coffee paid with $15.00 gift card + $5.00 cash
        s2 = Sale()
        s2.add(Product("coffee", "Coffee", 2000, "Drinks"))
        s2.pay_gift_card("GC-1111-2222", 1500, 5000)
        s2.pay_cash(500)
        store.save_sale("rep-s2", "Owner", s2)

        # Check report reconciliation: zero drift!
        reach = reports.between_closes(0)
        entries = reports.entries(reach)
        payments = reports.payments(reach)
        check = reconcile(entries, payments)

        assert payments.gift_cards_sold == 5000
        assert payments.stored_value.issued == 5000
        assert payments.stored_value.redeemed == 1500
        assert payments.stored_value.outstanding == 3500
        assert check.goods == 2000  # Merchandise revenue only
        assert check.gift_cards_sold == 5000
        assert check.missing == 0  # Zero drift!

        # Check Day Close Z-report
        totals = store.day_totals()
        assert totals.stored_value.issued == 5000
        assert totals.stored_value.redeemed == 1500
        assert totals.stored_value.outstanding == 3500

        summary = day_close.summary()
        refunds_map = dict(summary.totals.refunds_by_method)
        by_method = [(method, amount, refunds_map.get(method, 0)) for method, amount in summary.sales_by_method]
        z_lines = format_z_report(
            shop="Test Shop",
            when="2026-12-28 18:00",
            closed_by="Owner",
            by_method=by_method,
            total_sales=summary.total_sales,
            total_refunds=summary.total_refunds,
            opening_float=summary.opening_float,
            cash_sales=summary.cash_sales,
            invoice_cash=summary.totals.invoice_cash,
            top_ups=summary.totals.top_ups,
            cash_refunds=summary.totals.cash_refunds,
            payouts=summary.payouts,
            drops=summary.totals.drops,
            expected=summary.expected,
            counted=5500,
            stored_value=totals.stored_value,
        )
        z_text = "\n".join(z_lines)
        assert "Gift cards & store credit" in z_text
        assert "$50.00" in z_text
        assert "$15.00" in z_text
        assert "$35.00" in z_text
    finally:
        till.close()


def test_admin_adjustment_records_audit_entry_and_updates_liability(tmp_path: Path) -> None:
    till = _open_till(tmp_path)
    try:
        owner = till.people["Owner"]

        # Issue card via sale
        sale = Sale()
        sale.add_gift_card(2000, "GC-7777-8888")
        sale.pay_cash(2000)
        till.store.save_sale("adj-issue", "Owner", sale)

        # Positive adjustment with admin passcode
        entry, attempt, problem = till.adjust_gift_card(
            "adj-1",
            "GC-7777-8888",
            500,
            "Owner",
            "Damaged card bonus",
            "1234",
            100.0,
        )
        assert problem == ""
        assert attempt.person is not None
        assert entry is not None
        assert entry.kind == "adjustment"
        assert entry.amount == 500
        assert entry.note == "Damaged card bonus"
        assert entry.authorised_by == owner.name
        assert till.gift_card_balance("GC-7777-8888") == 2500
        assert till.gift_card_liability() == 2500

        # Negative adjustment beyond balance fails
        with pytest.raises(SaveFailed, match="below"):
            till.adjust_gift_card("adj-2", "GC-7777-8888", -3000, "Owner", "Too large", "1234", 101.0)
    finally:
        till.close()


# ---------------------------------------------------------------------------
# 4. QML ScreenHarness UI end-to-end tests
# ---------------------------------------------------------------------------


def _find_visible(root: QQuickItem, object_name: str) -> QQuickItem:
    stack: list[QQuickItem] = [root]
    while stack:
        item = stack.pop()
        if item.objectName() == object_name:
            assert item.isVisible(), f"QML item {object_name!r} is not visible"
            return item
        stack.extend(item.childItems())
    raise AssertionError(f"Could not find QML item {object_name!r}")


def test_ui_sell_redeem_refund_and_admin_gift_card_workflow(
    tmp_path: Path,
    qt_app: object,
    qt_messages: list[str],
) -> None:
    del qt_app
    till = _open_till(tmp_path)
    ctrl = Controller(till)
    harness = ScreenHarness(ctrl, messages=qt_messages)
    try:
        ctrl.start("Alex")
        QTest.qWait(50)
        assert cast(dict[str, Any], ctrl.view)["screen"] == "sell"
        root = cast(QQuickItem, harness.view.rootObject())
        assert root is not None

        # 1. Sell screen: open Gift card overlay and add a $50.00 card (GC-4829-1037)
        _find_visible(root, "sellGiftCardBtn")
        ctrl.openGiftCardSell()
        QTest.qWait(30)
        _find_visible(root, "sellGiftCardPanel")

        ctrl.giftCardSellEnterCode()
        ctrl.nameClear()
        for ch in "GC-4829-1037":
            ctrl.nameKey(ch)
        ctrl.nameOk()
        ctrl.giftCardSellQuick(5000)
        ctrl.acceptGiftCardSell()
        QTest.qWait(30)

        view = cast(dict[str, Any], ctrl.view)
        assert view["total"] == "$50.00"
        assert len(view["cart"]) == 1
        assert "GC-4829-1037" in str(view["cart"][0])

        # Pay cash to activate card
        ctrl.go("pay")
        ctrl.quickCash(0)
        ctrl.acceptCash()
        ctrl.newSale()
        assert till.gift_card_balance("GC-4829-1037") == 5000

        # 2. Ring up a $23.74 item and redeem from GC-4829-1037
        ctrl.tap("mug")
        ctrl.go("pay")
        ctrl.payMode("others")
        QTest.qWait(30)
        _find_visible(root, "payGiftCardBtn")

        ctrl.paying.payGiftCard()
        QTest.qWait(30)
        _find_visible(root, "payGiftCardView")

        ctrl.paying.giftCardPayLookup("GC-4829-1037")
        QTest.qWait(30)
        gc_view = cast(dict[str, Any], ctrl.view)["pay"]["giftCard"]
        assert gc_view["code"] == "GC-4829-1037"
        assert gc_view["balance"] == "$50.00"
        assert gc_view["applying"] == "$23.74"
        assert gc_view["remaining"] == "$26.26"
        assert gc_view["ready"] is True

        # Redeem -> completes sale and leaves $26.26 on card
        ctrl.paying.redeemGiftCard()
        QTest.qWait(30)
        assert till.gift_card_balance("GC-4829-1037") == 2626
        ctrl.newSale()

        # 3. Refund a cash sale to store credit via RefundScreen
        ctrl.tap("shirt")
        ctrl.go("pay")
        ctrl.quickCash(0)
        ctrl.acceptCash()
        ctrl.newSale()

        admin(ctrl, "refund")
        QTest.qWait(30)
        sales = cast(dict[str, Any], ctrl.view)["refund"]["sales"]
        assert len(sales) >= 1
        ctrl.refundOpen(sales[0]["number"])
        ctrl.refundLineAll(0)
        QTest.qWait(30)
        _find_visible(root, "refundStoreCreditBtn")
        ctrl.refundStoreCredit()
        QTest.qWait(30)
        refund_view = cast(dict[str, Any], ctrl.view)["refund"]
        assert refund_view["storeCredit"] is True
        sc_code = refund_view["storeCreditCode"]
        assert sc_code.startswith("SC-")
        ctrl.refundReason("Customer returned")
        ctrl.refundReview()
        ctrl.refundConfirm()
        QTest.qWait(30)
        assert till.gift_card_balance(sc_code) == 1500

        # 4. Admin GiftCardScreen: inspect card and apply passcode-protected adjustment
        ctrl.go("gift_cards")
        QTest.qWait(30)
        assert cast(dict[str, Any], ctrl.view)["screen"] == "gift_cards"
        ctrl.giftCardSelect("GC-4829-1037")
        QTest.qWait(30)
        cards_view = cast(dict[str, Any], ctrl.view)["giftCards"]
        assert cards_view["selected"]["code"] == "GC-4829-1037"
        assert cards_view["selected"]["balance"] == "$26.26"
        assert len(cards_view["selected"]["entries"]) == 2

        ctrl.giftCardStartAdjust()
        ctrl.giftCardAdjustSign(1)
        for ch in "3.74":
            ctrl.key(ch)
        ctrl.giftCardAdjustReason()
        for ch in "Loyalty top-up":
            ctrl.nameKey(ch)
        ctrl.nameOk()
        ctrl.giftCardAdjustSave()
        if cast(dict[str, Any], ctrl.view)["lock"]:
            enter(ctrl, "1234")
        QTest.qWait(30)

        assert till.gift_card_balance("GC-4829-1037") == 3000
    finally:
        harness.close()
        till.close()


# ---------------------------------------------------------------------------
# 6. Migration 44 summary tables, triggers, query plans, and entry pagination
# ---------------------------------------------------------------------------


def test_migration_44_backfills_populated_database_and_preserves_ledger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "upgrade_sv.db"
    key = b"k" * 32
    mig_44 = next(i for i, sql in enumerate(MIGRATIONS) if "stored_value_card_by_created" in sql)

    with monkeypatch.context() as old:
        old.setattr(database, "MIGRATIONS", MIGRATIONS[:mig_44])
        prior_db = connect(path, key)
        try:
            assert prior_db.execute("PRAGMA user_version").fetchone()[0] == mig_44
            prior_store = Store(prior_db)
            with transaction(prior_db):
                prior_store.stored_value.issue(
                    request="m44:issue:1",
                    code="GC-1111-1111",
                    amount=5000,
                    clerk="Owner",
                    at="2026-01-01T10:00:00+00:00",
                )
                prior_store.stored_value.reload(
                    request="m44:reload:1",
                    code="GC-1111-1111",
                    amount=2500,
                    clerk="Owner",
                    at="2026-01-01T11:00:00+00:00",
                )
                prior_store.stored_value.redeem(
                    request="m44:redeem:1",
                    code="GC-1111-1111",
                    amount=1200,
                    clerk="Owner",
                    at="2026-01-01T12:00:00+00:00",
                )
                prior_store.stored_value.issue(
                    request="m44:issue:2",
                    code="GC-2222-2222",
                    amount=3000,
                    clerk="Alex",
                    at="2026-01-02T10:00:00+00:00",
                )
            cards_before = prior_db.execute("SELECT * FROM stored_value_card ORDER BY code").fetchall()
            entries_before = prior_db.execute("SELECT * FROM stored_value_entry ORDER BY id").fetchall()
            expected_total = int(
                prior_db.execute("SELECT coalesce(sum(amount), 0) FROM stored_value_entry").fetchone()[0]
            )
            expected_last_id = int(
                prior_db.execute("SELECT coalesce(max(id), 0) FROM stored_value_entry").fetchone()[0]
            )
        finally:
            prior_db.close()

    upgraded = connect(path, key)
    try:
        assert upgraded.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)
        assert upgraded.execute("SELECT * FROM stored_value_card ORDER BY code").fetchall() == cards_before
        assert upgraded.execute("SELECT * FROM stored_value_entry ORDER BY id").fetchall() == entries_before

        totals_row = upgraded.execute(
            "SELECT total_liability, last_entry_id FROM stored_value_totals WHERE id = 1"
        ).fetchone()
        assert totals_row == (expected_total, expected_last_id)
        assert expected_total == 9300

        sv = Store(upgraded).stored_value
        assert sv.total_liability() == 9300
        listed = sv.list_cards(limit=10)
        assert [(card.code, bal) for card, bal in listed] == [
            ("GC-2222-2222", 3000),
            ("GC-1111-1111", 6300),
        ]
    finally:
        upgraded.close()


def test_trigger_tracks_all_entry_kinds_and_rollbacks(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    db = store.db
    sv = store.stored_value

    def assert_summary_matches_ledger() -> None:
        ledger_total, ledger_last_id = db.execute(
            "SELECT coalesce(sum(amount), 0), coalesce(max(id), 0) FROM stored_value_entry"
        ).fetchone()
        summary_total, summary_last_id = db.execute(
            "SELECT total_liability, last_entry_id FROM stored_value_totals WHERE id = 1"
        ).fetchone()
        assert (summary_total, summary_last_id) == (ledger_total, ledger_last_id)
        assert sv.total_liability() == ledger_total

        expected_balances = dict(
            db.execute("SELECT code, coalesce(sum(amount), 0) FROM stored_value_entry GROUP BY code").fetchall()
        )
        actual_balances = dict(db.execute("SELECT code, balance FROM stored_value_balance").fetchall())
        assert actual_balances == expected_balances

    try:
        assert_summary_matches_ledger()

        # Issue
        sv.issue(request="tr:issue:1", code="GC-1000-0001", amount=5000, clerk="Owner")
        assert_summary_matches_ledger()

        # Reload
        sv.reload(request="tr:reload:1", code="GC-1000-0001", amount=2000, clerk="Owner")
        assert_summary_matches_ledger()

        # Redeem
        sv.redeem(request="tr:redeem:1", code="GC-1000-0001", amount=1500, clerk="Owner", checkout="chk-1")
        assert_summary_matches_ledger()

        # Reversal
        sv.reverse(
            request="tr:rev:1",
            code="GC-1000-0001",
            amount=1500,
            clerk="Owner",
            authorised_by="Owner",
            checkout="chk-1",
        )
        assert_summary_matches_ledger()

        # Refund credit (store credit on a real refund)
        sale = Sale()
        sale.add(Product("mug", "Ceramic Mug", 1200, "Goods"))
        sale.pay_cash(1200)
        sale_id = store.save_sale("chk-sale-1", "Owner", sale)
        quote = store.quotes(sale_id, [ONE], to_store_credit=True, store_credit_code="SC-1000-0002")[0]
        store.save_refund(
            "tr:ref-credit:1",
            sale_id,
            "Owner",
            "Returned",
            quote,
            to_store_credit=True,
            store_credit_code="SC-1000-0002",
        )
        assert_summary_matches_ledger()

        # Refund debit (refunding an unused gift card sale)
        gc_sale = Sale()
        gc_sale.add_gift_card(4000, "GC-1000-0003")
        gc_sale.pay_cash(4000)
        gc_sale_id = store.save_sale("chk-gc-sale", "Owner", gc_sale)
        gc_quote = store.quotes(gc_sale_id, [ONE])[0]
        store.save_refund("tr:ref-debit:1", gc_sale_id, "Owner", "Cancelled", gc_quote)
        assert_summary_matches_ledger()

        # Positive and negative adjustments
        sv.adjust("tr:adj:pos", "GC-1000-0001", 500, "Alex", "Owner", "Goodwill")
        assert_summary_matches_ledger()
        sv.adjust("tr:adj:neg", "GC-1000-0001", -1000, "Alex", "Owner", "Correction")
        assert_summary_matches_ledger()

        # Overdraw attempt rejected by BEFORE INSERT trigger must leave summary unchanged
        with pytest.raises(sqlcipher.IntegrityError, match="below zero"):
            db.execute(
                "INSERT INTO stored_value_entry"
                " (request, code, at, kind, amount, checkout, clerk, authorised_by, note)"
                " VALUES ('tr:overdraw', 'GC-1000-0001', '2026-12-28T10:00:00+00:00', 'redeem', -999999, '', 'Owner', '', '')"
            )
        assert_summary_matches_ledger()

        # Rolled-back transaction must leave summary unchanged
        with pytest.raises(RuntimeError, match="abort tx"), transaction(db):
            sv.reload(request="tr:rollback:1", code="GC-1000-0001", amount=3333, clerk="Owner")
            raise RuntimeError("abort tx")
        assert_summary_matches_ledger()
    finally:
        db.close()


def test_period_summary_outstanding_exact_across_as_of_slices(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    db = store.db
    sv = store.stored_value
    try:
        with transaction(db):
            sv.issue(request="ps:1", code="GC-3000-0001", amount=5000, clerk="Owner", at="2026-01-01T10:00:00+00:00")
            for idx in range(2, 11):
                amount = 1000 if idx % 2 == 0 else 400
                at = f"2026-01-{idx:02d}T10:00:00+00:00"
                if idx % 2 == 0:
                    sv.reload(request=f"ps:{idx}", code="GC-3000-0001", amount=amount, clerk="Owner", at=at)
                else:
                    sv.redeem(request=f"ps:{idx}", code="GC-3000-0001", amount=amount, clerk="Owner", at=at)

        # Default open-day as_of=("1", ())
        expected_all = int(db.execute("SELECT coalesce(sum(amount), 0) FROM stored_value_entry").fetchone()[0])
        assert sv.period_summary("e.id > ?", (0,)).outstanding == expected_all

        # Closed-day e.id <= ? across empty, older half, midpoint, near-head, exact head, and past head
        for upto_id in (0, 1, 3, 5, 6, 8, 9, 10, 99):
            expected = int(
                db.execute(
                    "SELECT coalesce(sum(amount), 0) FROM stored_value_entry WHERE id <= ?", (upto_id,)
                ).fetchone()[0]
            )
            actual = sv.period_summary("e.id > ? AND e.id <= ?", (0, upto_id), ("e.id <= ?", (upto_id,))).outstanding
            assert actual == expected, f"mismatch for upto_id={upto_id}"

        # Timestamp-based as_of fallback
        cutoff = int(db.execute("SELECT CAST(strftime('%s', '2026-01-05T12:00:00+00:00') AS INTEGER)").fetchone()[0])
        expected_ts = int(
            db.execute(
                "SELECT coalesce(sum(amount), 0) FROM stored_value_entry WHERE CAST(strftime('%s', at) AS INTEGER) < ?",
                (cutoff,),
            ).fetchone()[0]
        )
        actual_ts = sv.period_summary(
            "e.id > ?", (0,), ("CAST(strftime('%s', e.at) AS INTEGER) < ?", (cutoff,))
        ).outstanding
        assert actual_ts == expected_ts
    finally:
        db.close()


def test_query_plans_use_card_index_and_summary_tables(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    db = store.db
    sv = store.stored_value
    try:
        with transaction(db):
            for i in range(20):
                sv.issue(
                    request=f"qp:issue:{i}",
                    code=f"GC-4000-{i:04d}",
                    amount=1000,
                    clerk="Owner",
                    at=f"2026-02-{(i % 28) + 1:02d}T10:00:00+00:00",
                )

        def trace_plans(fn: Any) -> list[list[str]]:
            sqls: list[str] = []
            db.set_trace_callback(sqls.append)
            try:
                fn()
            finally:
                db.set_trace_callback(None)
            plans: list[list[str]] = []
            for sql in sqls:
                if sql.lstrip().upper().startswith("SELECT"):
                    plan = [str(row[3]) for row in db.execute(f"EXPLAIN QUERY PLAN {sql}").fetchall()]
                    plans.append(plan)
            return plans

        # 1. Unfiltered list_cards(limit=7): uses stored_value_card_by_created, no temp B-tree, no table scan
        list_plans = trace_plans(lambda: sv.list_cards(limit=7))
        assert len(list_plans) == 1
        joined_list = " | ".join(list_plans[0])
        assert "USING INDEX stored_value_card_by_created" in joined_list
        assert "TEMP B-TREE" not in joined_list
        assert "SCAN c USING INDEX stored_value_card_by_created" in joined_list
        assert "stored_value_entry" not in joined_list

        # 2. total_liability(): primary-key lookup on stored_value_totals, no scan of stored_value_entry
        liab_plans = trace_plans(sv.total_liability)
        assert len(liab_plans) == 1
        joined_liab = " | ".join(liab_plans[0])
        assert "SEARCH stored_value_totals USING INTEGER PRIMARY KEY" in joined_liab
        assert "stored_value_entry" not in joined_liab

        # 3. Default period_summary(): outstanding uses PK lookup on stored_value_totals (not full scan of entries)
        ps_plans = trace_plans(lambda: sv.period_summary("e.id > ?", (15,)))
        assert len(ps_plans) == 2
        joined_outstanding = " | ".join(ps_plans[1])
        assert "SEARCH stored_value_totals USING INTEGER PRIMARY KEY" in joined_outstanding
        assert "stored_value_entry" not in joined_outstanding

        # 4. entries_page(): uses stored_value_entry_by_code with no temp B-tree
        ep_plans = trace_plans(lambda: sv.entries_page("GC-4000-0001", 6, 0))
        assert len(ep_plans) == 2
        assert "stored_value_entry_by_code" in " | ".join(ep_plans[0])
        joined_ep_rows = " | ".join(ep_plans[1])
        assert "stored_value_entry_by_code" in joined_ep_rows
        assert "TEMP B-TREE" not in joined_ep_rows
    finally:
        db.close()


def test_entries_page_and_gift_cards_view_pagination(tmp_path: Path, qt_app: object) -> None:
    till = _open_till(tmp_path)
    ctrl = Controller(till)
    try:
        code = "GC-5555-6666"
        with transaction(till.store.db):
            till.store.stored_value.issue(
                request="pg:0", code=code, amount=1000, clerk="Owner", at="2026-03-01T10:00:00+00:00"
            )
            for idx in range(1, 11):
                till.store.stored_value.reload(
                    request=f"pg:{idx}",
                    code=code,
                    amount=100 * idx,
                    clerk="Owner",
                    at=f"2026-03-01T10:{idx:02d}:00+00:00",
                )

        page0, total0 = till.gift_card_entries_page(code, 6, 0)
        page1, total1 = till.gift_card_entries_page(code, 6, 6)
        assert total0 == total1 == 11
        assert [e.id for e in page0] == [11, 10, 9, 8, 7, 6]
        assert [e.id for e in page1] == [5, 4, 3, 2, 1]

        ctrl.start("Alex")
        admin(ctrl, "gift_cards")
        ctrl.giftCardSelect(code)
        view0 = cast(dict[str, Any], ctrl.view)["giftCards"]
        assert view0["selected"]["code"] == code
        assert view0["selected"]["entryPage"] == 0
        assert view0["selected"]["entryPages"] == 2
        assert len(view0["selected"]["entries"]) == 6
        assert view0["selected"]["entries"][0]["amount"] == "+$10.00"

        ctrl.giftCardHistoryTurn(1)
        view1 = cast(dict[str, Any], ctrl.view)["giftCards"]
        assert view1["selected"]["entryPage"] == 1
        assert view1["selected"]["entryPages"] == 2
        assert len(view1["selected"]["entries"]) == 5
        assert view1["selected"]["entries"][-1]["kind"] == "Issued"
    finally:
        ctrl.close()
        till.close()


def test_retries_must_match_the_original_card_entry(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    sv = store.stored_value
    code = "GC-1000-0001"
    assert sv.issue(request="one", code=code, amount=500, clerk="Alex") == 500
    assert sv.issue(request="one", code=code, amount=500, clerk="Alex") == 500
    with pytest.raises(ValueError, match="already used"):
        sv.issue(request="one", code=code, amount=501, clerk="Alex")
    with pytest.raises(ValueError, match="already used"):
        sv.issue(request="one", code=code, amount=500, clerk="Alex", kind="")
    with pytest.raises(ValueError, match="already used"):
        sv.reload(request="one", code=code, amount=500, clerk="Alex")
    with pytest.raises(ValueError, match="already used"):
        sv.issue(request="one", code="GC-1000-0002", amount=500, clerk="Alex")
    assert sv.balance(code) == 500
    store.db.close()


def test_ui_gift_card_reload_hides_new_code_fits_amount_and_tightens_gap(
    tmp_path: Path,
    qt_app: object,
    qt_messages: list[str],
) -> None:
    del qt_app
    from PySide6.QtCore import QRectF
    from ui_helpers import assert_no_text_overlap

    def find_visible_btn(root: QQuickItem, text: str) -> QQuickItem | None:
        stack: list[QQuickItem] = [root]
        while stack:
            item = stack.pop()
            if item.isVisible() and item.metaObject().className().startswith("Btn_") and item.property("text") == text:
                return item
            stack.extend(item.childItems())
        return None

    def find_visible_keypad(root: QQuickItem) -> QQuickItem:
        stack: list[QQuickItem] = [root]
        while stack:
            item = stack.pop()
            if item.isVisible() and item.metaObject().className().startswith("Keypad_"):
                return item
            stack.extend(item.childItems())
        raise AssertionError("Visible Keypad not found")

    till = _open_till(tmp_path)
    ctrl = Controller(till)
    harness = ScreenHarness(ctrl, messages=qt_messages)
    try:
        ctrl.start("Alex")
        QTest.qWait(50)
        root = cast(QQuickItem, harness.view.rootObject())
        assert root is not None

        # Issue a card first so we can reload it.
        ctrl.openGiftCardSell()
        QTest.qWait(30)
        assert find_visible_btn(root, "New code") is not None
        ctrl.giftCardSellEnterCode()
        ctrl.nameClear()
        for ch in "GC-4829-1037":
            ctrl.nameKey(ch)
        ctrl.nameOk()
        ctrl.giftCardSellQuick(2500)
        ctrl.acceptGiftCardSell()
        ctrl.go("pay")
        ctrl.quickCash(0)
        ctrl.acceptCash()
        ctrl.newSale()

        # Open Gift card panel, switch to Reload existing card, and enter card + $1,000.00.
        ctrl.openGiftCardSell()
        ctrl.giftCardSellMode("reload")
        ctrl.giftCardSellEnterCode()
        ctrl.nameClear()
        for ch in "GC-4829-1037":
            ctrl.nameKey(ch)
        ctrl.nameOk()
        for ch in "1000":
            ctrl.key(ch)
        QTest.qWait(40)

        # New code button is hidden in reload mode, and calling giftCardSellNewCode is a no-op.
        assert find_visible_btn(root, "New code") is None
        assert find_visible_btn(root, "Enter code") is not None
        ctrl.giftCardSellNewCode()
        assert ctrl._gc_sell_action == "reload"
        assert ctrl._gc_sell_code == "GC-4829-1037"

        # $1,000.00 fits inside the 264px amount card (panel x=8..272) with zero overlap against Keypad.
        keypad = find_visible_keypad(root)
        keypad_rect = keypad.mapRectToScene(QRectF(0, 0, keypad.width(), keypad.height()))
        amount_words = [w for w in harness.words() if w.text == "$1,000.00"]
        assert amount_words
        amount_word = amount_words[0]
        assert not amount_word.cut
        assert amount_word.at.right() <= 8 + 264
        assert amount_word.at.right() < keypad_rect.left()

        # Vertical gap between Keypad bottom and Cancel/Reload action row top is under 48px.
        add_btn = _find_visible(root, "sellGiftCardAddBtn")
        add_rect = add_btn.mapRectToScene(QRectF(0, 0, add_btn.width(), add_btn.height()))
        gap = add_rect.top() - keypad_rect.bottom()
        assert 0 <= gap < 48, f"Expected gap < 48px, got {gap}px"

        assert_no_text_overlap(harness.view)
        assert not qt_messages
    finally:
        harness.close()


def _find_item(root: QQuickItem, object_name: str) -> QQuickItem:
    stack: list[QQuickItem] = [root]
    while stack:
        item = stack.pop()
        if item.objectName() == object_name:
            return item
        stack.extend(item.childItems())
    raise AssertionError(f"Could not find QML item {object_name!r}")


def _visible_texts(root: QQuickItem) -> list[str]:
    texts: list[str] = []
    stack: list[QQuickItem] = [root]
    while stack:
        item = stack.pop()
        if not item.isVisible():
            continue
        text = item.property("text")
        if isinstance(text, str) and text:
            texts.append(text)
        stack.extend(item.childItems())
    return texts


def test_checkout_gift_card_typed_amount_and_distinct_cta_reasons(
    tmp_path: Path,
    qt_app: object,
    qt_messages: list[str],
) -> None:
    del qt_app
    till = _open_till(tmp_path)
    # Seed a $25.00 card and a $0.00 depleted card
    issue_25 = Sale()
    issue_25.add_gift_card(2500, "GC-4829-1037")
    issue_25.pay_cash(2500)
    till.store.save_sale("seed-25", "Owner", issue_25)

    issue_zero = Sale()
    issue_zero.add_gift_card(1500, "GC-0000-0000")
    issue_zero.pay_cash(1500)
    till.store.save_sale("seed-zero", "Owner", issue_zero)
    spend_zero = Sale()
    spend_zero.add(Product("shirt", "Shirt", 1500, "Goods"))
    spend_zero.pay_gift_card("GC-0000-0000", 1500, 1500)
    till.store.save_sale("spend-zero", "Owner", spend_zero)

    ctrl = Controller(till)
    harness = ScreenHarness(ctrl, messages=qt_messages)
    try:
        ctrl.start("Alex")
        ctrl.tap("mug")
        ctrl.tap("shirt")  # $38.74 total due
        ctrl.go("pay")
        ctrl.paying.payGiftCard()
        QTest.qWait(30)
        root = cast(QQuickItem, harness.view.rootObject())
        assert root is not None

        # 1. Empty state: distinct label and reason, never duplicated
        redeem_btn = _find_visible(root, "payGiftCardRedeemBtn")
        assert redeem_btn.property("text") == "Redeem gift card"
        assert redeem_btn.property("reason") == "Enter a gift card code"
        assert not redeem_btn.isEnabled()

        ctrl.key("1")
        ctrl.key("back")
        ctrl.paying.giftCardPayLookup("GC-4829-1037")
        assert not ctrl.view["pay"]["giftCard"]["ready"]
        assert ctrl.view["pay"]["giftCard"]["applying"] == "$0.00"

        # 2. Depleted ($0.00) card: keeps redemption label and reports Card has no balance
        ctrl.paying.giftCardPayLookup("GC-0000-0000")
        QTest.qWait(30)
        gc_view = cast(dict[str, Any], ctrl.view)["pay"]["giftCard"]
        assert gc_view["ready"] is False
        assert gc_view["action"] == "Redeem gift card"
        assert gc_view["reason"] == "Card has no balance"
        assert "$0.00 remaining" in gc_view["problem"]
        assert redeem_btn.property("text") == "Redeem gift card"
        assert redeem_btn.property("reason") == "Card has no balance"

        # 3. Loaded $25.00 card: defaults to $25.00 before typing
        ctrl.paying.giftCardPayLookup("GC-4829-1037")
        QTest.qWait(30)
        gc_view = cast(dict[str, Any], ctrl.view)["pay"]["giftCard"]
        assert gc_view["ready"] is True
        assert gc_view["applying"] == "$25.00"
        assert gc_view["action"] == "Redeem $25.00 from gift card"

        # 4. Typing an amount over balance ($30.00): shows typed box, inline error, Check amount
        for ch in "30":
            ctrl.key(ch)
        QTest.qWait(30)
        gc_view = cast(dict[str, Any], ctrl.view)["pay"]["giftCard"]
        assert gc_view["typed"] == "$30.00"
        assert gc_view["applying"] == "$30.00"
        assert gc_view["remaining"] == "$0.00"
        assert gc_view["ready"] is False
        assert gc_view["action"] == "Redeem gift card"
        assert gc_view["reason"] == "Check amount"
        assert gc_view["problem"] == "Redemption amount exceeds the card balance."
        typed_label = _find_visible(root, "payGiftCardTypedLabel")
        assert typed_label.property("text") == "$30.00"
        assert_no_text_overlap(harness.view)

        # 5. Backspacing to empty does NOT snap Applying to sale back to $25.00
        ctrl.key("back")
        ctrl.key("back")
        QTest.qWait(30)
        gc_view = cast(dict[str, Any], ctrl.view)["pay"]["giftCard"]
        assert gc_view["typed"] == "$0.00"
        assert gc_view["applying"] == "$0.00"
        assert gc_view["ready"] is False
        assert gc_view["action"] == "Redeem gift card"
        assert gc_view["reason"] == "Check amount"
        assert gc_view["problem"] == "Redemption amount must be above zero."
        assert typed_label.property("text") == "$0.00"

        ctrl.paying.giftCardPayLookup("GC-4829-1037")
        assert ctrl.view["pay"]["giftCard"]["applying"] == "$0.00"
        assert not ctrl.view["pay"]["giftCard"]["ready"]

        # 6. Typing "0" also stays at $0.00 without snapping back
        ctrl.key("0")
        QTest.qWait(30)
        gc_view = cast(dict[str, Any], ctrl.view)["pay"]["giftCard"]
        assert gc_view["typed"] == "$0.00"
        assert gc_view["applying"] == "$0.00"
        assert gc_view["ready"] is False
        assert gc_view["reason"] == "Check amount"

        # 7. Typing a valid split ($10.00) enables redemption for $10.00
        ctrl.key("back")
        for ch in "10":
            ctrl.key(ch)
        QTest.qWait(30)
        gc_view = cast(dict[str, Any], ctrl.view)["pay"]["giftCard"]
        assert gc_view["typed"] == "$10.00"
        assert gc_view["applying"] == "$10.00"
        assert gc_view["remaining"] == "$15.00"
        assert gc_view["ready"] is True
        assert gc_view["action"] == "Redeem $10.00 from gift card"
    finally:
        harness.close()
        till.close()


def test_sell_screen_reload_hides_new_code_and_guards_slot(
    tmp_path: Path,
    qt_app: object,
    qt_messages: list[str],
) -> None:
    del qt_app
    till = _open_till(tmp_path)
    ctrl = Controller(till)
    harness = ScreenHarness(ctrl, messages=qt_messages)
    try:
        ctrl.start("Alex")
        ctrl.openGiftCardSell()
        QTest.qWait(30)
        root = cast(QQuickItem, harness.view.rootObject())
        assert root is not None

        new_code_btn = _find_item(root, "sellGiftCardNewCodeBtn")
        code_box = _find_item(root, "sellGiftCardCodeBox")
        assert new_code_btn.isVisible()
        assert code_box.width() == 376

        # Switch to Reload mode: hides New code, expands code box, guards slot
        ctrl.giftCardSellMode("reload")
        QTest.qWait(30)
        assert not new_code_btn.isVisible()
        assert code_box.width() == 488
        assert_no_text_overlap(harness.view)

        before = cast(dict[str, Any], ctrl.view)["giftCardSell"]
        assert before["action"] == "reload"
        ctrl.giftCardSellNewCode()
        after = cast(dict[str, Any], ctrl.view)["giftCardSell"]
        assert after["action"] == "reload"
        assert after["code"] == before["code"]
    finally:
        harness.close()
        till.close()


def test_admin_gift_card_activity_history_and_inline_max_load_validation(
    tmp_path: Path,
    qt_app: object,
    qt_messages: list[str],
) -> None:
    del qt_app
    till = _open_till(tmp_path)
    issue = Sale()
    issue.add_gift_card(5000, "GC-4829-1037")
    issue.pay_cash(5000)
    till.store.save_sale("seed-admin", "Owner", issue)

    ctrl = Controller(till)
    harness = ScreenHarness(ctrl, messages=qt_messages)
    try:
        ctrl.start("Alex")
        admin(ctrl, "gift_cards")
        QTest.qWait(30)
        root = cast(QQuickItem, harness.view.rootObject())
        assert root is not None

        # Plain history heading without storage jargon
        texts = _visible_texts(root)
        assert "Activity history" in texts
        assert "Ledger history (append-only)" not in texts
        assert_no_text_overlap(harness.view)

        # Inline MAX_LOAD validation before submission
        ctrl.giftCardStartAdjust()
        ctrl.giftCardAdjustSign(1)
        ctrl.giftCardAdjustReason()
        for ch in "Correction":
            ctrl.nameKey(ch)
        ctrl.nameOk()
        for ch in "1000.01":
            ctrl.key(ch)
        QTest.qWait(30)

        adj = cast(dict[str, Any], ctrl.view)["giftCards"]["adjust"]
        assert adj["problem"] == "Adjustment amount cannot exceed $1,000.00."
        assert adj["ready"] is False
        assert_no_text_overlap(harness.view)

        # Deduct over MAX_LOAD also triggers the inline limit error
        ctrl.giftCardAdjustSign(-1)
        adj = cast(dict[str, Any], ctrl.view)["giftCards"]["adjust"]
        assert adj["problem"] == "Adjustment amount cannot exceed $1,000.00."
        assert adj["ready"] is False

        # At exact MAX_LOAD ($1,000.00) with Add (+1), it becomes ready
        ctrl.giftCardAdjustSign(1)
        for _ in range(3):
            ctrl.key("back")
        adj = cast(dict[str, Any], ctrl.view)["giftCards"]["adjust"]
        assert adj["amount"] == "$1,000.00"
        assert adj["problem"] == ""
        assert adj["ready"] is True
    finally:
        harness.close()
        till.close()
