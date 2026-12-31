"""Discounts come off before tax, to the cent."""

import secrets
from collections.abc import Sequence
from pathlib import Path

import pytest

from napos.data.database import connect
from napos.data.store import Store
from napos.domain.discount import Discount, shares
from napos.domain.refunds import Method
from napos.domain.sale import Product, Sale
from napos.domain.tax import TaxRate, TaxSettings

BREAD = Product("bread", "Bread", 650, "Food")
TEA = Product("tea", "Tea", 333, "Food")


def test_shares_add_up_to_the_discount_and_never_exceed_a_line() -> None:
    for off in range(101):
        parts = shares(off, [33, 1, 66])
        assert sum(parts) == off and all(0 <= p <= t for p, t in zip(parts, [33, 1, 66], strict=True))


def test_a_percentage_comes_off_before_tax() -> None:
    tax = TaxSettings(True, False, (TaxRate("standard", "Standard", 1000),), "standard")
    sale = Sale(tax=tax)
    sale.add(BREAD)
    sale.add(TEA)
    sale.set_discount(Discount("Code 555", points=1000))
    assert sale.discount_total == 98
    assert sum(line.total for line in sale.priced()) == 885
    assert sale.tax_total == sum(line.tax for line in sale.priced())
    assert sale.total == 885 + sale.tax_total


def test_an_amount_never_takes_the_sale_below_nothing() -> None:
    sale = Sale()
    sale.add(TEA)
    sale.set_discount(Discount("Admin", amount=5000))
    assert sale.total == 0 and sale.discount_total == 333
    assert sale.due == 0


def test_a_selected_line_and_the_whole_cart_each_change_the_amount_due() -> None:
    """Issue #429: one selected line, then the whole cart, and the amount due never goes below zero."""
    sale = Sale()
    sale.add(BREAD)
    sale.add(TEA)
    shelf = sale.due
    assert shelf == 650 + 333

    sale.set_line_discount(0, "amount", 200, "Admin")
    after_line = sale.due
    assert after_line == shelf - 200
    assert after_line > 0

    sale.set_discount(Discount("Admin", amount=100))
    after_cart = sale.due
    assert after_cart == after_line - 100
    assert 0 < after_cart < after_line

    sale.set_line_discount(1, "amount", 99999, "Admin")
    capped = sale.due
    assert capped == 650 - 200 - 100
    assert capped >= 0

    sale.set_discount(Discount("Admin", amount=99999))
    assert sale.due == 0
    assert sale.total == 0


def test_the_basket_keeps_its_discount_when_it_changes_and_not_after_money_is_taken() -> None:
    sale = Sale()
    sale.add(BREAD)
    sale.set_discount(Discount("Admin", points=5000))
    sale.add(BREAD)
    assert sale.total == 650
    sale.pay_cash(100)
    with pytest.raises(ValueError):
        sale.set_discount(None)


@pytest.mark.parametrize("points, amount", [(0, 0), (10001, 0), (100, 100), (-1, 0), (0, -1)])
def test_a_discount_that_makes_no_sense_is_refused(points: int, amount: int) -> None:
    with pytest.raises(ValueError):
        Discount("x", points, amount)


def test_shares_assigns_spare_cents_by_largest_remainder() -> None:
    assert shares(1, [49, 1, 50]) == [0, 0, 1]


def test_shares_breaks_equal_remainder_ties_by_original_line_order() -> None:
    assert shares(1, [50, 50]) == [1, 0]
    assert shares(2, [10, 10, 10]) == [1, 1, 0]
    assert shares(1, [33, 33, 33]) == [1, 0, 0]


def test_shares_handles_empty_and_zero_total_lines() -> None:
    assert shares(1, []) == []
    assert shares(1, [0, 0]) == [0, 0]
    assert shares(1, [0, 1, 1]) == [0, 1, 0]
    assert shares(2, [0, 1, 1]) == [0, 1, 1]
    assert shares(1, [0, 49, 0, 50]) == [0, 0, 0, 1]


def test_mixed_basket_sale_uses_largest_remainder_for_tax_and_voucher_due() -> None:
    tax = TaxSettings(True, False, (TaxRate("standard", "Standard", 1500),), "none")
    apple = Product("apple", "Apple", 49, "Produce", tax="none", eligible=frozenset())
    bag = Product("bag", "Bag", 1, "Packaging", tax="none", eligible=frozenset())
    juice = Product("juice", "Juice", 50, "Drinks", tax="standard", eligible=frozenset({"Voucher"}))
    sale = Sale(tax=tax, methods={"Voucher": Method("Voucher", 500, restricted=True, same_form=True)})
    sale.add(apple)
    sale.add(bag)
    sale.add(juice)
    sale.set_discount(Discount("Admin", amount=1))
    assert [line.off for line in sale.priced()] == [0, 0, 1]
    assert sale.tax_total == 7
    assert sale.due_for("Voucher") == 56
    assert sale.total == 106


def shared_as_before(off: int, totals: Sequence[int]) -> list[int]:
    """How sales were shared out before largest remainder: each line up to a running total, rounded."""
    whole, out, running, given = sum(totals), [], 0, 0
    for total in totals:
        running += total
        upto = (off * running * 2 + whole) // (whole * 2)
        out.append(upto - given)
        given = upto
    return out


OLD_TAX = TaxSettings(True, False, (TaxRate("standard", "Standard", 1500),))
OLD_METHODS = {"Voucher": Method("Voucher", 500, restricted=True, same_form=True)}


def old_sale() -> Sale:
    """A sale whose spare cent goes to the bag by the old rule and to the marked juice by the new one."""
    sale = Sale(tax=OLD_TAX, methods=OLD_METHODS)
    sale.add(Product("apple", "Apple", 49, "Produce", tax="none"))
    sale.add(Product("bag", "Bag", 1, "Packaging", tax="none"))
    sale.add(Product("juice", "Juice", 50, "Drinks", tax="none", eligible=frozenset({"Voucher"})))
    sale.set_discount(Discount("Admin", amount=1))
    return sale


@pytest.mark.parametrize("order", [(0, 1, 2), (2, 1, 0), (1, 2, 0)])
def test_a_sale_saved_with_the_old_shares_is_refunded_to_the_cent(
    order: tuple[int, ...], monkeypatch: pytest.MonkeyPatch
) -> None:
    store = Store(connect(Path(":memory:"), secrets.token_bytes(32)))
    store.initialise([], OLD_TAX)
    sale = Sale(tax=OLD_TAX)
    for key, price in (("a", 333), ("b", 7), ("c", 1159)):
        sale.add(Product(key, key, price, "", tax="standard"), 3000 if key == "c" else 1000)
    sale.set_discount(Discount("Admin", points=1250))
    with monkeypatch.context() as patched:
        patched.setattr("napos.domain.sale.shares", shared_as_before)
        old_lines = [(line.off, line.gross, line.tax) for line in sale.priced()]
        sale.pay_cash(sale.cash_due)
        number, paid = store.save_sale("old", "Alex", sale), sale.total
    assert old_lines != [(line.off, line.gross, line.tax) for line in sale.priced()]

    back = 0
    for index, position in enumerate(order):
        for step in range(3 if position == 2 else 1):  # the three of one line come back one at a time
            quantities = [1000 if at == position else 0 for at in range(3)]
            quote = store.quotes(number, quantities)[0]
            back += store.save_refund(f"r{index}.{step}", number, "Alex", "Changed mind", quote).cash
    assert back == paid
    returned = store.db.execute(
        "SELECT sum(amount), sum(tax) FROM refund_line GROUP BY position ORDER BY position"
    ).fetchall()
    assert returned == [(gross, tax) for _, gross, tax in old_lines]
    store.db.close()


def test_an_unfinished_checkout_whose_vouchers_now_cover_too_much_is_only_reversed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = Store(connect(Path(":memory:"), secrets.token_bytes(32)))
    store.initialise([], OLD_TAX)
    sale = old_sale()
    with monkeypatch.context() as patched:
        patched.setattr("napos.domain.sale.shares", shared_as_before)
        assert sale.pay_other("Voucher", 500).applied == 50
        store.save_pending("old", "Alex", sale)
        assert not store.pending_checkouts()[0].sale.mismatch  # nothing has changed yet

    back = store.pending_checkouts()[0].sale
    assert back.total == back.expected == 99  # the total alone does not show it
    assert back.mismatch and back.due_for("Voucher") == 0 and back.reversible
    with pytest.raises(ValueError, match="adds up"):
        back.pay_cash(back.cash_due)
    back.reverse_payments()
    back.methods = OLD_METHODS  # as the till gives it when it puts it back on screen
    assert back.pay_other("Voucher", 500).applied == 49
    store.db.close()


def test_shares_never_take_more_than_a_line_costs_and_differ_by_less_than_a_cent() -> None:
    baskets = [[1], [0, 5], [1, 1, 1], [1159, 333, 7], [100000, 1, 0, 1], [2, 3, 5, 7, 11, 13]]
    for totals in baskets:
        whole = sum(totals)
        for off in {0, 1, min(2, whole), whole // 3, whole // 2, whole - 1, whole}:
            parts = shares(off, totals)
            assert sum(parts) == off and all(0 <= part <= total for part, total in zip(parts, totals, strict=True))
            assert all(abs(part * whole - off * total) < whole for part, total in zip(parts, totals, strict=True))
