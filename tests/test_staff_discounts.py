"""Staff authority is measured against the actual allocated cents of each line."""

from napos.domain.discount import STAFF, Discount
from napos.domain.sale import Product, Sale

CLERK = STAFF + "Alex"
LIMIT = 1000  # 10%
BAG = Product("bag", "Paper bag", 100, "Supplies")


def test_combined_staff_discounts_are_checked_per_line() -> None:
    sale = Sale()
    sale.add(BAG)
    sale.add(Product("box", "Storage box", 2000, "Supplies"))
    sale.set_line_discount(0, "percent", 700, CLERK)
    sale.set_discount(Discount(CLERK, points=500))
    assert [line.discount_cents + line.off for line in sale.priced()] == [11, 100]
    assert not sale.staff_discounts_fit(LIMIT)
    sale.remove(1)
    assert not sale.staff_discounts_fit(LIMIT)
    sale.set_discount(Discount(CLERK, points=400))
    assert sale.staff_discounts_fit(LIMIT)
    sale.set_discount(Discount(CLERK, points=400))
    assert sale.total == 90


def test_staff_percentages_round_down_at_the_cent_boundary() -> None:
    sale = Sale()
    sale.add(Product("label", "Paper label", 599, "Supplies"))
    sale.set_discount(Discount(CLERK, points=LIMIT))
    assert sale.staff_discounts_fit(LIMIT) and sale.discount_total == 59
    sale.set_discount(None)
    sale.set_line_discount(0, "percent", LIMIT, CLERK)
    assert sale.staff_discounts_fit(LIMIT) and sale.lines[0].discount_cents == 59
    assert not sale.staff_discounts_fit(0)
    sale.set_line_discount(0, "amount", 1, CLERK)
    assert not sale.staff_discounts_fit(LIMIT)


def test_quantity_change_can_make_a_previously_valid_combination_exceed_the_cap() -> None:
    sale = Sale()
    sale.add(BAG)
    sale.set_line_discount(0, "percent", 600, CLERK)
    sale.set_discount(Discount(CLERK, points=500))
    assert sale.staff_discounts_fit(LIMIT) and sale.total == 90
    sale.set_quantity(0, 10000)
    assert not sale.staff_discounts_fit(LIMIT)
    assert sale.clear_excess_staff_discounts(LIMIT)
    assert sale.total == 1000 and sale.staff_discounts_fit(LIMIT)


def test_rechecking_staff_does_not_rewrite_admin_or_code_approvals() -> None:
    sale = Sale()
    sale.add(BAG)
    sale.add(Product("box", "Storage box", 2000, "Supplies"))
    sale.add(Product("tray", "Paper tray", 1000, "Supplies"))
    sale.set_line_discount(0, "amount", 10, "Admin")
    sale.set_line_discount(1, "amount", 100, "Code 555")
    sale.set_line_discount(2, "percent", 1000, CLERK)
    sale.allow_again("Supervisor")
    assert sale.clear_excess_staff_discounts(500)
    assert [line.discount_label for line in sale.lines] == ["Supervisor", "Code 555", ""]
