"""Money and quantity arithmetic.

Money is whole cents. Quantities are thousandths of the unit, so 7.5 hours is 7500.
Nothing here uses floating point.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

ONE = 1000  # one unit, in thousandths
CASH_STEPS = (1, 5, 10)  # supported cash rounding steps in cents (1 means off)


def line_total(price_cents: int, quantity: int) -> int:
    """Price of `quantity` thousandths at `price_cents` each, halves up."""
    if price_cents < 0 or quantity < 0:
        raise ValueError("price and quantity cannot be negative")
    return (price_cents * quantity + ONE // 2) // ONE


def round_cash(cents: int, step: int) -> int:
    """Round a cash amount to the nearest `step` cents (1 means no rounding)."""
    if cents < 0 or step < 1:
        raise ValueError("bad amount or step")
    return (cents + step // 2) // step * step


def parse_decimal(text: str, places: int) -> int:
    """Turn typed text into an integer scaled by 10**places.

    Raises ValueError for anything that is not a plain non-negative number or
    that has more decimal places than allowed.
    """
    if not text or any(c not in "0123456789." for c in text):
        raise ValueError(f"not a number: {text!r}")
    try:
        value = Decimal(text).scaleb(places)
    except InvalidOperation as error:
        raise ValueError(f"not a number: {text!r}") from error
    if value != value.to_integral_value():
        raise ValueError(f"too many decimal places: {text!r}")
    return int(value)


def money(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    whole, part = divmod(abs(cents), 100)
    return f"{sign}${whole:,}.{part:02d}"


def quantity_text(quantity: int) -> str:
    sign = "-" if quantity < 0 else ""
    whole, part = divmod(abs(quantity), ONE)
    if not part:
        return f"{sign}{whole}"
    return f"{sign}{whole}.{part:03d}".rstrip("0")
