import pytest

from napos.domain.sale import Product, Sale
from napos.domain.tax import TaxRate, TaxSettings, tax_on

RATES = (TaxRate("standard", "Standard", 1000), TaxRate("reduced", "Reduced", 500))
ADDED = TaxSettings(True, False, RATES, "standard")
INCLUDED = TaxSettings(True, True, RATES, "standard")
PLAIN = Product("a", "A", 1099, "X")
EXEMPT = Product("b", "B", 500, "X", tax="none")
REDUCED = Product("c", "C", 500, "X", tax="reduced")


def test_tax_added_and_included_round_halves_up() -> None:
    assert tax_on(1099, 1000, False) == 110
    assert tax_on(1099, 1000, True) == 100  # 10.99 holds 9.99 and 1.00
    assert tax_on(5, 1000, False) == 1


def test_off_for_the_whole_till_means_no_tax_on_any_item() -> None:
    sale = Sale(tax=TaxSettings(False, False, RATES, "standard"))
    sale.add(PLAIN)
    sale.add(REDUCED)
    assert (sale.tax_total, sale.total) == (0, 1599)


def test_each_item_uses_the_default_no_tax_or_its_own_rate() -> None:
    sale = Sale(tax=ADDED)
    for product in (PLAIN, EXEMPT, REDUCED):
        sale.add(product)
    assert [line.tax for line in sale.lines] == [110, 0, 25]
    assert sale.total == 1099 + 500 + 500 + 135


def test_included_tax_does_not_change_the_price() -> None:
    sale = Sale(tax=INCLUDED)
    sale.add(PLAIN, 2000)
    assert (sale.total, sale.tax_total) == (2198, 200)


def test_no_default_taxes_only_items_that_name_a_rate() -> None:
    sale = Sale(tax=TaxSettings(True, False, RATES, ""))
    sale.add(PLAIN)
    sale.add(REDUCED)
    assert sale.tax_total == 25


def test_a_changed_rate_leaves_lines_already_in_the_basket() -> None:
    sale = Sale(tax=ADDED)
    sale.add(PLAIN)
    sale.tax = TaxSettings(True, False, (TaxRate("standard", "Standard", 2000),), "standard")
    sale.add(PLAIN)
    assert [line.tax for line in sale.lines] == [110, 220]


def test_an_unknown_rate_is_an_error_not_silent() -> None:
    with pytest.raises(KeyError):
        Sale(tax=ADDED).add(Product("d", "D", 100, "X", tax="gone"))


def test_line_discounts_and_overrides_in_tax_added_and_included_modes() -> None:
    added = Sale(tax=ADDED)
    added.add(PLAIN)  # 10.99, 10% added
    added.set_line_discount(0, "amount", 99)  # 10.00 -> tax 1.00 -> gross 11.00
    assert (added.lines[0].subtotal, added.tax_total, added.total) == (1000, 100, 1100)

    added.set_line_discount(0, "percent", 5000)  # 50% of 10.99 = 5.50 off -> 5.49 -> tax 0.55 -> gross 6.04
    assert (added.lines[0].subtotal, added.tax_total, added.total) == (549, 55, 604)

    added.set_line_discount(0, "override", 800)  # 8.00 -> tax 0.80 -> gross 8.80
    assert (added.lines[0].subtotal, added.tax_total, added.total) == (800, 80, 880)

    included = Sale(tax=INCLUDED)
    included.add(PLAIN, 2000)  # 21.98, 10% included
    included.set_line_discount(0, "override", 550)  # 11.00 gross holds 10.00 net + 1.00 tax
    assert (included.lines[0].subtotal, included.tax_total, included.total) == (1100, 100, 1100)


def test_sale_separates_added_and_included_tax() -> None:
    sale = Sale(tax=ADDED)
    sale.add(PLAIN)  # 10.99, +1.10 added
    assert (sale.subtotal, sale.tax_added, sale.tax_included, sale.total) == (1099, 110, 0, 1209)

    sale.tax = INCLUDED
    sale.add(PLAIN)  # 10.99, 1.00 included
    assert (sale.subtotal, sale.tax_added, sale.tax_included, sale.tax_total, sale.total) == (
        2198,
        110,
        100,
        210,
        2308,
    )

    included_only = Sale(tax=INCLUDED)
    included_only.add(PLAIN)  # 10.99, 1.00 included
    assert (included_only.subtotal, included_only.tax_added, included_only.tax_included, included_only.total) == (
        1099,
        0,
        100,
        1099,
    )
