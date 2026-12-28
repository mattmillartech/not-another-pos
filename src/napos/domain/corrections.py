"""Putting right the way of paying recorded on a saved sale: what may be corrected, and what it then stands at.

A correction is a new record beside the payment, which is left as it was. Vouchers, and any method with rules
of its own, have no correction rule decided yet, so they are refused rather than guessed at.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from .money import round_cash
from .refunds import CARDS, CASH, INVOICE, Method
from .stored_value import GIFT_CARD

REASONS = ("Wrong button", "Card declined, paid cash", "Terminal shows otherwise")


@dataclass(frozen=True)
class Standing:
    """One payment on a saved sale as it stands now."""

    position: int
    method: str
    amount: int  # cents of the sale it covers, after any cash rounding
    received: int
    denomination: int
    restricted: bool
    same_form: bool
    gives_change: bool
    correction: int  # the last correction of it, or 0 while it is as it was rung up


def _own_rules(denomination: int, restricted: bool, same_form: bool, gives_change: bool) -> bool:
    return bool(denomination or restricted or same_form or gives_change)


def blocked(payment: Standing, name: str) -> str:
    """Why this payment cannot be corrected, or nothing when it can."""
    if payment.method == INVOICE:
        return "An invoice is changed on the Invoices screen, not here."
    if payment.method == GIFT_CARD:
        return "A gift card payment is tracked in the gift card ledger and cannot be corrected here."
    if _own_rules(payment.denomination, payment.restricted, payment.same_form, payment.gives_change):
        return f"{name} cannot be corrected: no rule has been decided for vouchers and methods like it."
    return ""


def refused_target(
    method: str,
    rules: Method | None,
    name: str,
    held: Iterable[Standing],
    payment: Standing,
    last: bool,
    cash_step: int,
) -> str:
    """Why `payment` cannot be corrected to this method.

    `rules` is None for one that is not in use, and `held` is the payments on the sale as they stand.
    """
    if method == INVOICE:
        return "An invoice cannot be made after the sale. See the Invoices screen."
    if method == GIFT_CARD:
        return "A payment cannot be corrected to a gift card here."
    if method == CASH:
        if not last and payment.amount % cash_step != 0:
            return "That amount cannot be paid in coins, and only the last payment is rounded."
        return ""
    if method in CARDS:
        return ""
    if rules is None:
        return "That way of paying is not in use."
    if _own_rules(rules.denomination, rules.restricted, rules.same_form, rules.change):
        return f"Nothing can be corrected to {name}: no rule has been decided for vouchers and methods like it."
    # One sale cannot hold one method under two sets of rules.
    if any(p.method == method and _own_rules(p.denomination, p.restricted, p.same_form, p.gives_change) for p in held):
        return f"This sale already holds {name} under other rules, so nothing more can be corrected to it."
    return ""


def corrected_amount(amount: int, method: str, last: bool, rounding: int, cash_step: int) -> int:
    """What a payment comes to once it is in `method`.

    Only the payment that finished a sale is ever rounded, and only when it is cash: `rounding` is what was
    added to it for that. It comes off again, and goes on anew if the new method is cash. Any other payment
    covers what it covered before, so it can only become cash when it is already an amount paid in coins.
    """
    if not last:
        if method == CASH and amount % cash_step != 0:
            raise ValueError("That amount cannot be paid in coins, and only the last payment is rounded.")
        return amount
    exact = amount - rounding
    return round_cash(exact, cash_step) if method == CASH else exact
