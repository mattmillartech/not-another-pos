"""Discounts come off before tax, to the cent."""

import pytest

from napos.domain.discount import Discount, shares
from napos.domain.sale import Product, Sale
from napos.domain.tax import TaxRate, TaxSettings

BREAD = Product("bread", "Bread", 650, "Food")
TEA = Product("tea", "Tea", 333, "Food")


def test_shares_add_up_to_the_discount_and_never_exceed_a_line() -> None:
    for off in range(101):
        parts = shares(off, [33, 1, 66])
        assert sum(parts) == off and all(0 <= p <= t for p, t in zip(parts, [33, 1, 66]))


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
    apple = Product("apple", "Apple", 49, "Produce", tax="none", voucher_ok=False)
    bag = Product("bag", "Bag", 1, "Packaging", tax="none", voucher_ok=False)
    juice = Product("juice", "Juice", 50, "Drinks", tax="standard", voucher_ok=True)
    sale = Sale(tax=tax)
    sale.add(apple)
    sale.add(bag)
    sale.add(juice)
    sale.set_discount(Discount("Admin", amount=1))
    assert [line.off for line in sale.priced()] == [0, 0, 1]
    assert sale.tax_total == 7
    assert sale.voucher_due == 56
    assert sale.total == 106
