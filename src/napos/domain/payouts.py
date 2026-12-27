"""Paying workers and suppliers: who, what for, how much, and which days it falls in. Plain rules, no storage."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from .money import line_total, money, round_cash

CASH, OTHER = "cash", "other"  # paid from the drawer, or any other way
SOURCES = (CASH, OTHER)
MAX_CASH = 1_000_000  # cents: the most one payout may take from the drawer
MAX_OTHER = 10_000_000  # and the most any other way
MAX_RATE = 1_000_000
NAME_LENGTH = 40
NOTE_LENGTH = 80
PERIODS = ("day", "week", "month")


@dataclass(frozen=True)
class PayeeKind:
    """A sort of payee the owner has set up, such as pickers or suppliers."""

    id: int
    name: str
    brings_stock: bool = False  # their payouts can go with goods received
    active: bool = True


@dataclass(frozen=True)
class Payee:
    id: int
    kind_id: int
    name: str
    active: bool = True


@dataclass(frozen=True)
class Rate:
    """What one unit pays, such as an hour or a quart."""

    id: int
    unit: str
    cents: int
    kind_id: int | None = None  # None: for every kind of payee
    active: bool = True


@dataclass(frozen=True)
class Order:
    """A payout as it was reviewed. With no rate the amount was typed."""

    payee_id: int
    amount: int  # cents, before cash rounding
    source: str
    note: str = ""
    rate: int | None = None  # cents for each unit
    unit: str = ""
    quantity: int | None = None  # thousandths
    received: tuple[tuple[str, int], ...] = ()  # product key and thousandths, received now with the payout
    receipts: tuple[int, ...] = ()  # stock movements received before, which this pays for

    @property
    def most(self) -> int:
        return MAX_CASH if self.source == CASH else MAX_OTHER


@dataclass(frozen=True)
class Payout:
    """A payout as it was recorded, or the entry that reverses one. Its names and rate never change."""

    id: int
    at: str
    payee_id: int
    payee: str
    kind: str
    rate: int | None
    unit: str
    quantity: int | None
    amount: int  # below zero for a reversal, and so is `paid`
    paid: int  # after cash rounding
    source: str
    note: str
    clerk: str
    authorised_by: str
    reverses: int | None = None
    reversed_by: int | None = None

    @property
    def rounding(self) -> int:
        return self.paid - self.amount


@dataclass(frozen=True)
class PayeeTotal:
    """What one payee was paid in a period, less what was reversed in it."""

    payee: str
    kind: str
    cash: int
    other: int

    @property
    def paid(self) -> int:
        return self.cash + self.other


def tidy(text: str) -> str:
    return " ".join(text.split())


def paid_out(amount: int, source: str, cash_step: int) -> int:
    """What is handed over: cash is rounded to the smallest coin in use, anything else is exact."""
    return round_cash(amount, cash_step) if source == CASH else amount


def check_order(order: Order, cash_step: int) -> int:
    """Refuse a payout that cannot be recorded. Returns what is handed over."""
    if order.source not in SOURCES:
        raise ValueError(f"unknown way of paying: {order.source!r}")
    if type(order.amount) is not int or order.amount <= 0:
        raise ValueError("the amount must be above zero")
    if (order.rate is None) != (order.quantity is None):
        raise ValueError("a rate goes with a quantity")
    if order.rate is not None and order.quantity is not None:
        if order.quantity <= 0 or not order.unit:
            raise ValueError("a rate needs a unit and a quantity above zero")
        if order.amount != line_total(order.rate, order.quantity):
            raise ValueError("the amount is not the rate times the quantity")
    if order.amount > order.most:
        raise ValueError(f"the most for one payout is {money(order.most)}")
    if len(order.note) > NOTE_LENGTH:
        raise ValueError("the note is too long")
    if any(quantity <= 0 for _, quantity in order.received):
        raise ValueError("received quantity must be above zero")
    paid = paid_out(order.amount, order.source, cash_step)
    if not paid:
        raise ValueError("that rounds to no cash at all")
    return paid


@dataclass(frozen=True)
class Period:
    """Whole days, from `first` up to and including `last`."""

    first: date
    last: date
    label: str

    def bounds(self) -> tuple[int, int]:
        """The first second of it, and the first after it, by this computer's clock."""
        midnight = datetime.min.time()
        after = self.last + timedelta(days=1)
        return (
            int(datetime.combine(self.first, midnight).timestamp()),
            int(datetime.combine(after, midnight).timestamp()),
        )


def period(unit: str, today: date, back: int = 0) -> Period:
    """The day, week (from Monday) or month that holds `today`, or the one `back` before it."""
    if unit == "day":
        day = today - timedelta(days=back)
        return Period(day, day, f"{day:%a}, {day:%b} {day.day}, {day.year}")
    if unit == "week":
        first = today - timedelta(days=today.weekday() + 7 * back)
        last = first + timedelta(days=6)
        return Period(first, last, f"{first:%b} {first.day} to {last:%b} {last.day}, {last.year}")
    if unit == "month":
        months = today.year * 12 + today.month - 1 - back
        first = date(months // 12, months % 12 + 1, 1)
        following = date((months + 1) // 12, (months + 1) % 12 + 1, 1)
        return Period(first, following - timedelta(days=1), f"{first:%B} {first.year}")
    raise ValueError(unit)
