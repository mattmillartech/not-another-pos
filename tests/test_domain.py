import pytest

from napos.domain.money import line_total, parse_decimal, quantity_text, round_cash
from napos.domain.refunds import Method
from napos.domain.sale import Product, Sale

BREAD = Product("bread", "Bread", 650, "Food", voucher_ok=True)
SOAP = Product("soap", "Soap", 599, "Gifts")
CHEESE = Product("cheese", "Cheese", 1899, "By weight", weighed=True, unit="kg")


def test_line_total_rounds_halves_up() -> None:
    assert line_total(825, 7500) == 6188  # 61.875
    assert line_total(1899, 250) == 475  # 4.7475


@pytest.mark.parametrize(
    "amount,expected", [(100, 100), (101, 100), (102, 100), (103, 105), (104, 105), (107, 105), (108, 110)]
)
def test_cash_rounding_to_five(amount: int, expected: int) -> None:
    assert round_cash(amount, 5) == expected


def test_typed_numbers_are_exact() -> None:
    assert parse_decimal("7.5", 3) == 7500
    assert parse_decimal("0.29", 2) == 29
    for bad in ("", ".", "1.2.3", "-1", "1e3", "1.234"):
        with pytest.raises(ValueError):
            parse_decimal(bad, 2)
    assert quantity_text(7500) == "7.5"


def test_cash_sale_gives_change_after_rounding() -> None:
    sale = Sale(cash_step=5)
    sale.add(SOAP, 2000)  # 11.98
    payment = sale.pay_cash(2000)
    assert (payment.applied, payment.change, sale.rounding) == (1200, 800, 2)
    assert sale.complete


def test_part_cash_then_exact_rest() -> None:
    sale = Sale(cash_step=5)
    sale.add(SOAP, 2000)
    sale.pay_cash(500)
    assert (sale.due, sale.complete) == (698, False)
    sale.pay_cash(700)
    assert (sale.due, sale.rounding, sale.complete) == (0, 2, True)


def test_vouchers_pay_only_eligible_goods_and_give_no_change() -> None:
    voucher = Method("Voucher", denomination=500, restricted=True, same_form=True)
    sale = Sale(cash_step=5, methods={"Voucher": voucher})
    sale.add(BREAD)
    sale.add(SOAP)
    payment = sale.pay_vouchers(1000)
    assert (payment.applied, payment.unused, payment.change) == (650, 350, 0)
    assert sale.due == 599
    with pytest.raises(ValueError):
        sale.pay_vouchers(500)


def test_basket_is_frozen_after_a_payment() -> None:
    sale = Sale()
    sale.add(SOAP, 2000)
    sale.pay_exact("Debit", 100)
    for change in (lambda: sale.add(BREAD), lambda: sale.set_quantity(0, 1000), lambda: sale.remove(0)):
        with pytest.raises(ValueError):
            change()


def test_card_cannot_take_more_than_is_due() -> None:
    sale = Sale()
    sale.add(SOAP)
    with pytest.raises(ValueError):
        sale.pay_exact("Debit", 600)


def test_weighed_goods_stay_on_their_own_lines() -> None:
    sale = Sale()
    sale.add(CHEESE, 250, typed_weight=True)
    sale.add(CHEESE, 300, typed_weight=True)
    assert len(sale.lines) == 2
    assert sale.in_basket("cheese") == 550


def test_cash_that_no_coins_could_make_is_refused() -> None:
    sale = Sale(cash_step=5)
    sale.add(SOAP, 2000)  # 11.98, cash due 12.00
    with pytest.raises(ValueError):
        sale.pay_cash(1199)
    sale.pay_cash(1195)
    assert (sale.due, sale.cash_due) == (3, 5)


def test_a_balance_too_small_for_coins_settles_for_nothing() -> None:
    sale = Sale(cash_step=5)
    sale.add(SOAP)
    sale.pay_exact("Debit", 597)
    assert sale.cash_due == 0
    sale.pay_cash(0)
    assert (sale.due, sale.rounding, sale.complete) == (0, -2, True)


def test_a_pending_card_payment_freezes_everything() -> None:
    sale = Sale(cash_step=5)
    sale.add(SOAP)
    sale.start_card("Debit", 599)
    for action in (lambda: sale.add(BREAD), lambda: sale.remove(0), lambda: sale.pay_cash(600)):
        with pytest.raises(ValueError):
            action()
    sale.settle_card(False)
    sale.add(BREAD)
    assert sale.payments == []


def test_negative_quantities_keep_their_value() -> None:
    assert quantity_text(-500) == "-0.5"
    assert quantity_text(-2000) == "-2"


def test_a_method_is_checked_before_money_is_taken() -> None:
    sale = Sale()
    sale.add(SOAP)
    for attempt in (lambda: sale.pay_exact("Cheque", 599), lambda: sale.start_card("Cheque", 599)):
        with pytest.raises(ValueError, match="not set up"):
            attempt()
    with pytest.raises(ValueError, match="not set up"):
        sale.pay_vouchers(500)
    assert sale.payments == [] and sale.pending is None


def test_vouchers_and_restricted_methods_cannot_pay_as_a_plain_amount() -> None:
    methods = {
        "Voucher": Method("Voucher", denomination=500, restricted=True, same_form=True),
        "Card": Method("Card", restricted=True),
    }
    sale = Sale(methods=methods)
    sale.add(BREAD)
    sale.add(SOAP)
    with pytest.raises(ValueError, match="whole"):
        sale.pay_exact("Voucher", 599)
    with pytest.raises(ValueError, match="marked"):
        sale.start_card("Card", 651)
    sale.pay_exact("Card", 650)
    with pytest.raises(ValueError):
        sale.pay_vouchers(500)


def test_reversing_partial_payments_unlocks_the_basket() -> None:
    sale = Sale(cash_step=5)
    sale.add(SOAP, 2000)  # 11.98
    sale.pay_cash(500)
    assert sale.frozen and sale.due == 698
    reversed_payments = sale.reverse_payments()
    assert len(reversed_payments) == 1 and reversed_payments[0].applied == 500
    assert not sale.frozen and sale.payments == [] and sale.due == 1198 and sale.rounding == 0
    sale.add(BREAD)
    assert len(sale.lines) == 2


def test_reversing_payments_requires_recorded_payments_and_no_pending_card() -> None:
    sale = Sale()
    sale.add(SOAP)
    with pytest.raises(ValueError, match="no payments"):
        sale.reverse_payments()
    sale.pay_exact("Debit", 200)
    sale.start_card("Debit", 399)
    with pytest.raises(ValueError, match="pending"):
        sale.reverse_payments()
    sale.settle_card(True)
    with pytest.raises(ValueError, match="paid in full"):
        sale.reverse_payments()
