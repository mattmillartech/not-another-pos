"""Money and quantity arithmetic.

Money is whole minor units (cents for 2-decimal currencies, whole units for 0-decimal currencies).
Quantities are thousandths of the unit, so 7.5 hours is 7500.
Nothing here uses floating point.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

ONE = 1000  # one unit, in thousandths
CASH_STEPS = (1, 5, 10, 50, 100)  # supported cash rounding steps in minor units (1 means off)
DEFAULT_CURRENCY = "USD"
QUICK_CURRENCIES: tuple[str, ...] = ("USD", "EUR", "GBP", "JPY")


@dataclass(frozen=True)
class CurrencySpec:
    """Offline currency preset with matched formatting, denominations, and ESC/POS codepage."""

    code: str
    name: str
    symbol: str
    placement: str  # "prefix" or "suffix"
    space: bool
    decimals: int  # 0 or 2
    minor_unit: str  # short label for cash rounding (e.g. "¢", "c", "p", "Rp", "öre", "")
    minor_space: bool
    coin_unit: str  # short ASCII-friendly label for drawer coins (e.g. "c", "p", "Rp", "öre", "")
    cash_steps: tuple[int, ...]
    quick_cash: tuple[int, ...]
    gift_card_quick: tuple[int, ...]
    denominations: tuple[int, ...]
    escpos_codepage: str  # "cp437" or "cp858"
    escpos_fallback: str  # ASCII token if symbol cannot be encoded in target codepage
    escpos_note: str


CURRENCIES: dict[str, CurrencySpec] = {
    spec.code: spec
    for spec in (
        CurrencySpec(
            code="USD",
            name="US Dollar",
            symbol="$",
            placement="prefix",
            space=False,
            decimals=2,
            minor_unit="\u00a2",
            minor_space=False,
            coin_unit="c",
            cash_steps=(1, 5, 10),
            quick_cash=(500, 1000, 2000, 5000, 10000),
            gift_card_quick=(1000, 2500, 5000, 10000),
            denominations=(10000, 5000, 2000, 1000, 500, 200, 100, 50, 25, 10, 5, 1),
            escpos_codepage="cp437",
            escpos_fallback="USD ",
            escpos_note="Printer codepage: PC437 (prints $ cleanly)",
        ),
        CurrencySpec(
            code="EUR",
            name="Euro",
            symbol="\u20ac",
            placement="prefix",
            space=False,
            decimals=2,
            minor_unit="c",
            minor_space=False,
            coin_unit="c",
            cash_steps=(1, 5, 10),
            quick_cash=(500, 1000, 2000, 5000, 10000),
            gift_card_quick=(1000, 2500, 5000, 10000),
            denominations=(10000, 5000, 2000, 1000, 500, 200, 100, 50, 20, 10, 5, 2, 1),
            escpos_codepage="cp858",
            escpos_fallback="EUR ",
            escpos_note="Printer codepage: PC858 (prints \u20ac cleanly)",
        ),
        CurrencySpec(
            code="GBP",
            name="British Pound",
            symbol="\u00a3",
            placement="prefix",
            space=False,
            decimals=2,
            minor_unit="p",
            minor_space=False,
            coin_unit="p",
            cash_steps=(1, 5, 10),
            quick_cash=(500, 1000, 2000, 5000, 10000),
            gift_card_quick=(1000, 2500, 5000, 10000),
            denominations=(5000, 2000, 1000, 500, 200, 100, 50, 20, 10, 5, 2, 1),
            escpos_codepage="cp858",
            escpos_fallback="GBP ",
            escpos_note="Printer codepage: PC858 (prints \u00a3 cleanly)",
        ),
        CurrencySpec(
            code="JPY",
            name="Japanese Yen",
            symbol="\u00a5",
            placement="prefix",
            space=False,
            decimals=0,
            minor_unit="",
            minor_space=False,
            coin_unit="",
            cash_steps=(1, 5, 10),
            quick_cash=(1000, 2000, 5000, 10000, 20000),
            gift_card_quick=(1000, 3000, 5000, 10000),
            denominations=(10000, 5000, 2000, 1000, 500, 100, 50, 10, 5, 1),
            escpos_codepage="cp437",
            escpos_fallback="JPY ",
            escpos_note="Printer codepage: PC437 (prints \u00a5 cleanly)",
        ),
        CurrencySpec(
            code="CAD",
            name="Canadian Dollar",
            symbol="CA$",
            placement="prefix",
            space=False,
            decimals=2,
            minor_unit="\u00a2",
            minor_space=False,
            coin_unit="c",
            cash_steps=(1, 5, 10),
            quick_cash=(500, 1000, 2000, 5000, 10000),
            gift_card_quick=(1000, 2500, 5000, 10000),
            denominations=(10000, 5000, 2000, 1000, 500, 200, 100, 25, 10, 5),
            escpos_codepage="cp437",
            escpos_fallback="CAD ",
            escpos_note="Printer codepage: PC437 (prints CA$ cleanly)",
        ),
        CurrencySpec(
            code="AUD",
            name="Australian Dollar",
            symbol="A$",
            placement="prefix",
            space=False,
            decimals=2,
            minor_unit="\u00a2",
            minor_space=False,
            coin_unit="c",
            cash_steps=(1, 5, 10),
            quick_cash=(500, 1000, 2000, 5000, 10000),
            gift_card_quick=(1000, 2500, 5000, 10000),
            denominations=(10000, 5000, 2000, 1000, 500, 200, 100, 50, 20, 10, 5),
            escpos_codepage="cp437",
            escpos_fallback="AUD ",
            escpos_note="Printer codepage: PC437 (prints A$ cleanly)",
        ),
        CurrencySpec(
            code="NZD",
            name="New Zealand Dollar",
            symbol="NZ$",
            placement="prefix",
            space=False,
            decimals=2,
            minor_unit="\u00a2",
            minor_space=False,
            coin_unit="c",
            cash_steps=(1, 5, 10),
            quick_cash=(500, 1000, 2000, 5000, 10000),
            gift_card_quick=(1000, 2500, 5000, 10000),
            denominations=(10000, 5000, 2000, 1000, 500, 200, 100, 50, 20, 10),
            escpos_codepage="cp437",
            escpos_fallback="NZD ",
            escpos_note="Printer codepage: PC437 (prints NZ$ cleanly)",
        ),
        CurrencySpec(
            code="CHF",
            name="Swiss Franc",
            symbol="CHF",
            placement="prefix",
            space=True,
            decimals=2,
            minor_unit="Rp",
            minor_space=True,
            coin_unit="Rp",
            cash_steps=(1, 5, 10),
            quick_cash=(1000, 2000, 5000, 10000, 20000),
            gift_card_quick=(1000, 2500, 5000, 10000),
            denominations=(20000, 10000, 5000, 2000, 1000, 500, 200, 100, 50, 20, 10, 5),
            escpos_codepage="cp437",
            escpos_fallback="CHF ",
            escpos_note="Printer codepage: PC437 (prints CHF cleanly)",
        ),
        CurrencySpec(
            code="MXN",
            name="Mexican Peso",
            symbol="MX$",
            placement="prefix",
            space=False,
            decimals=2,
            minor_unit="\u00a2",
            minor_space=False,
            coin_unit="c",
            cash_steps=(1, 50, 100),
            quick_cash=(2000, 5000, 10000, 20000, 50000),
            gift_card_quick=(10000, 25000, 50000, 100000),
            denominations=(100000, 50000, 20000, 10000, 5000, 2000, 1000, 500, 200, 100, 50),
            escpos_codepage="cp437",
            escpos_fallback="MXN ",
            escpos_note="Printer codepage: PC437 (prints MX$ cleanly)",
        ),
        CurrencySpec(
            code="SEK",
            name="Swedish Krona",
            symbol="kr",
            placement="suffix",
            space=True,
            decimals=2,
            minor_unit="\u00f6re",
            minor_space=True,
            coin_unit="\u00f6re",
            cash_steps=(1, 50, 100),
            quick_cash=(2000, 5000, 10000, 20000, 50000),
            gift_card_quick=(10000, 25000, 50000, 100000),
            denominations=(100000, 50000, 20000, 10000, 5000, 2000, 1000, 500, 200, 100),
            escpos_codepage="cp437",
            escpos_fallback="SEK",
            escpos_note="Printer codepage: PC437 (prints kr cleanly)",
        ),
    )
}

_active_currency: CurrencySpec = CURRENCIES[DEFAULT_CURRENCY]


def currency_spec(currency: CurrencySpec | str | None = None) -> CurrencySpec:
    """Resolve a CurrencySpec from an ISO code, spec instance, or the active currency."""
    if currency is None:
        return _active_currency
    if isinstance(currency, CurrencySpec):
        return currency
    code = currency.strip().upper()
    if code not in CURRENCIES:
        raise ValueError(f"unsupported currency: {currency!r}")
    return CURRENCIES[code]


def active_currency() -> CurrencySpec:
    """Return the currently active till currency specification."""
    return _active_currency


def set_active_currency(currency: CurrencySpec | str) -> CurrencySpec:
    """Set the active till currency used by default in money() and parse_decimal().

    Process-global by design; Till enforces a single-open-till-per-process invariant so
    no second open Till can mutate the active currency under an existing instance.
    """
    global _active_currency
    spec = currency_spec(currency)
    _active_currency = spec
    return spec


def _attach_symbol(number: str, spec: CurrencySpec, *, sign: str = "") -> str:
    gap = " " if spec.space else ""
    if spec.placement == "suffix":
        return f"{sign}{number}{gap}{spec.symbol}"
    return f"{sign}{spec.symbol}{gap}{number}"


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
    """Round a cash amount to the nearest `step` minor units (1 means no rounding)."""
    if cents < 0 or step < 1:
        raise ValueError("bad amount or step")
    return (cents + step // 2) // step * step


def parse_decimal(text: str, places: int | None = None, *, currency: CurrencySpec | str | None = None) -> int:
    """Turn typed text into an integer scaled by 10**places.

    When `places` is omitted, uses the active (or specified) currency's decimal places.
    Raises ValueError for anything that is not a plain non-negative number or
    that has more decimal places than allowed.
    """
    resolved_places = currency_spec(currency).decimals if places is None else places
    if not text or any(c not in "0123456789." for c in text):
        raise ValueError(f"not a number: {text!r}")
    if resolved_places == 0 and "." in text:
        raise ValueError(f"too many decimal places: {text!r}")
    try:
        value = Decimal(text).scaleb(resolved_places)
    except InvalidOperation as error:
        raise ValueError(f"not a number: {text!r}") from error
    if value != value.to_integral_value():
        raise ValueError(f"too many decimal places: {text!r}")
    return int(value)


def money(cents: int, currency: CurrencySpec | str | None = None) -> str:
    """Format an integer amount in minor units using the specified or active currency."""
    spec = currency_spec(currency)
    sign = "-" if cents < 0 else ""
    magnitude = abs(cents)
    if spec.decimals == 0:
        return _attach_symbol(f"{magnitude:,}", spec, sign=sign)
    factor = 10**spec.decimals
    whole, part = divmod(magnitude, factor)
    return _attach_symbol(f"{whole:,}.{part:0{spec.decimals}d}", spec, sign=sign)


def format_entry(entry: str, currency: CurrencySpec | str | None = None) -> str:
    """Format a raw keypad entry string (e.g. '12.5' or '') with the currency symbol."""
    spec = currency_spec(currency)
    return _attach_symbol(entry or "0", spec)


def cash_step_label(step: int, currency: CurrencySpec | str | None = None) -> str:
    """Short touch-friendly label for a cash rounding button (e.g. 'Off (1¢)', '5c', '1 kr', 'Off (¥1)')."""
    spec = currency_spec(currency)
    if spec.decimals == 0:
        unit = _attach_symbol(str(step), spec)
    else:
        factor = 10**spec.decimals
        if step >= factor and step % factor == 0:
            unit = _attach_symbol(str(step // factor), spec)
        else:
            gap = " " if spec.minor_space else ""
            unit = f"{step}{gap}{spec.minor_unit}"
    return f"Off ({unit})" if step == 1 else unit


def denomination_text(minor_units: int, currency: CurrencySpec | str | None = None) -> str:
    """Short touch-friendly label for a bill or coin (e.g. '$100', '25c', '€5', '£20', '¥1,000')."""
    spec = currency_spec(currency)
    if spec.decimals == 0:
        return money(minor_units, spec)
    factor = 10**spec.decimals
    if minor_units >= factor and minor_units % factor == 0:
        return _attach_symbol(f"{minor_units // factor:,}", spec)
    gap = " " if spec.minor_space else ""
    return f"{minor_units}{gap}{spec.coin_unit}"


def quantity_text(quantity: int) -> str:
    sign = "-" if quantity < 0 else ""
    whole, part = divmod(abs(quantity), ONE)
    if not part:
        return f"{sign}{whole}"
    return f"{sign}{whole}.{part:03d}".rstrip("0")
