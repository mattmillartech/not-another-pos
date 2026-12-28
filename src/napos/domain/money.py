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


def shelf_total(price_cents: int, quantity: int, pack_size: int = 0, pack_price: int = 0) -> int:
    """What `quantity` thousandths cost before any discount, with the pack rule.

    A line that reaches the pack size is charged the pack's rate for every piece on it, worked out from the pack
    price and rounded once for the line, halves up. Below that, or without a pack, it is price times quantity.
    """
    if pack_size and quantity >= pack_size * ONE:
        if pack_price < 0:
            raise ValueError("price and quantity cannot be negative")
        size = pack_size * ONE
        return (pack_price * quantity + size // 2) // size
    return line_total(price_cents, quantity)


def quantity_step(weighed: bool, decimals: bool = False) -> int:
    """The smallest amount of a product that can be sold, in thousandths."""
    return 1 if weighed else ONE // 100 if decimals else ONE


def pack_text(quantity: int, pack_name: str, pack_size: int) -> str:
    """A quantity as packs and single pieces, such as "1 dozen + 6". Empty below one pack."""
    if not pack_size or quantity < pack_size * ONE:
        return ""
    packs, rest = divmod(quantity, pack_size * ONE)
    return f"{packs} {pack_name}" + (f" + {quantity_text(rest)}" if rest else "")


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
