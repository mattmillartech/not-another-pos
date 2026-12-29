"""A checkout that has taken money, or may have, survives a crash and is finished exactly once."""

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest
from sqlcipher3 import dbapi2 as sqlcipher
from trial import open_past_setup

from napos.domain.discount import Discount
from napos.domain.sale import Sale
from napos.domain.tax import TaxRate, TaxSettings
from napos.services.till import Till

TAX = TaxSettings(enabled=True, included=False, rates=(TaxRate("r", "Rate", 1300),), default="r")


def open_in(folder: Path) -> Till:
    return open_past_setup(folder)[0]


def full_basket(till: Till) -> Sale:
    """One line of every kind that a basket can hold."""
    sale = Sale(cash_step=5, tax=TAX, methods=till.methods)
    products = till.products
    sale.add(replace(products["pie"], barcode="501", code="P1"), 2000)
    sale.add(products["honey"])
    sale.set_line_discount(1, "override", 1000, "Admin")
    sale.add_weighed(products["cheese"], 400, 50, "manual", typed_weight=True)
    sale.set_line_discount(2, "percent", 1500, "Code 555")
    sale.add_custom(333, "Odd bits", "none")
    sale.set_line_discount(3, "amount", 100, "Admin")
    sale.set_discount(Discount("Admin", points=700))
    return sale


def test_everything_about_a_pending_checkout_comes_back(tmp_path: Path) -> None:
    till = open_in(tmp_path)
    sale = full_basket(till)
    sale.pay_other("Voucher", 500)
    sale.pay_cash(700)
    sale.start_card("Debit", 250)
    till.save_pending("c1", "Alex", sale)
    till.close()

    again = open_in(tmp_path)
    pending = again.restore_pending()
    back = pending.sale
    assert (pending.checkout, pending.clerk, pending.parked_id) == ("c1", "Alex", None)
    assert [replace(line, product=replace(line.product, stock=None)) for line in back.lines] == [
        replace(line, product=replace(line.product, stock=None)) for line in sale.lines
    ]
    assert (back.payments, back.pending, back.rounding, back.discount, back.cash_step) == (
        sale.payments, sale.pending, sale.rounding, sale.discount, sale.cash_step,
    )  # fmt: skip
    assert back.expected == back.total == sale.total and not back.mismatch and back.due == sale.due
    assert again.store.sale_count() == 0 and again.products["honey"].stock == 5000  # stock has not moved
    again.close()


def test_a_saved_or_reversed_checkout_is_not_kept(tmp_path: Path) -> None:
    till = open_in(tmp_path)
    store = till.store
    sale = full_basket(till)
    sale.pay_cash(500)
    till.save_pending("c1", "Alex", sale)
    store.save_reversal("r1", "c1", "Alex", "Admin", sale)
    store.save_reversal("r1", "c1", "Alex", "Admin", sale)
    with pytest.raises(ValueError, match="already used"):
        store.save_reversal("r1", "c2", "Alex", "Admin", sale)
    assert store.pending_checkouts() == []
    sale.reverse_payments()
    sale.pay_cash(sale.cash_due)
    till.save_pending("c1", "Alex", sale)
    assert till.complete("c1", "Alex", sale) == 1
    assert store.pending_checkouts() == []
    till.save_pending("c1", "Alex", sale)  # the first save was not seen to succeed
    assert store.pending_checkouts() == [] and till.complete("c1", "Alex", sale) == 1
    left = [store.db.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in ("pending_line", "pending_payment")]
    assert left == [0, 0]
    store.db.close()


@pytest.mark.parametrize("step", ["sale", "reversal"])
def test_a_failed_step_keeps_the_checkout(tmp_path: Path, step: str) -> None:
    till = open_in(tmp_path)
    sale = full_basket(till)
    sale.pay_cash(sale.cash_due if step == "sale" else 500)
    till.save_pending("c1", "Alex", sale)
    table = "payment" if step == "sale" else "payment_reversal"
    till.store.db.execute(f"CREATE TRIGGER fail BEFORE INSERT ON {table} BEGIN SELECT RAISE(ABORT, 'disk'); END")
    act: Callable[[], object] = (
        (lambda: till.store.save_sale("c1", "Alex", sale))
        if step == "sale"
        else (lambda: till.store.save_reversal("r1", "c1", "Alex", "Admin", sale))
    )
    with pytest.raises(sqlcipher.Error, match="disk"):
        act()
    assert [pending.checkout for pending in till.store.pending_checkouts()] == ["c1"]
    till.close()


def test_taken_payments_are_never_dropped_without_a_reversal(tmp_path: Path) -> None:
    till = open_in(tmp_path)
    sale = full_basket(till)
    sale.start_card("Debit", 500)
    till.save_pending("c1", "Alex", sale)
    sale.settle_card(True)
    till.save_pending("c1", "Alex", sale)
    with pytest.raises(ValueError, match="reverse"):
        till.store.save_pending("c1", "Alex", full_basket(till))
    assert till.store.pending_checkouts()[0].sale.paid == 500
    till.close()


def test_a_declined_card_with_nothing_else_paid_leaves_nothing(tmp_path: Path) -> None:
    till = open_in(tmp_path)
    sale = full_basket(till)
    sale.start_card("Debit", 500)
    till.save_pending("c1", "Alex", sale)
    sale.settle_card(False)
    till.save_pending("c1", "Alex", sale)
    assert till.store.pending_checkouts() == []
    till.close()


def test_a_total_that_no_longer_matches_cannot_be_completed(tmp_path: Path) -> None:
    till = open_in(tmp_path)
    sale = full_basket(till)
    sale.pay_cash(sale.cash_due)
    till.save_pending("c1", "Alex", sale)
    till.store.db.execute("UPDATE pending_checkout SET total = total + 1")
    back = till.store.pending_checkouts()[0].sale
    assert back.mismatch and back.due == 0 and not back.complete and back.reversible
    with pytest.raises(ValueError, match="not paid"):
        till.store.save_sale("c1", "Alex", back)
    till.save_pending("c1", "Alex", back)  # what was saved first is what it is compared with
    assert till.store.pending_checkouts()[0].sale.mismatch
    back.reverse_payments()
    assert not back.mismatch
    till.close()
