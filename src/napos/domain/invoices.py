"""What a customer owes for a sale put on an invoice, and how it was paid. Plain rules, no storage."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from .money import round_cash
from .refunds import CARDS, CASH

WAYS = (CASH, *CARDS, "Cheque", "Bank transfer", "Another way")  # how an invoice can be paid
CUSTOMER_LENGTH = 40
NOTE_LENGTH = 80
TERMS: tuple[tuple[str, str, int], ...] = (
    ("due_today", "Due today", 0),
    ("net_7", "Net 7", 7),
    ("net_15", "Net 15", 15),
    ("net_30", "Net 30", 30),
)
TERM_DAYS: dict[str, int] = {key: days for key, _, days in TERMS}
TERM_LABELS: dict[str, str] = {key: label for key, label, _ in TERMS}
DEFAULT_TERM = "net_30"


def due_date_for(today: date, term: str) -> str:
    """Compute the ISO due date (YYYY-MM-DD) for a named payment term."""
    if term not in TERM_DAYS:
        raise ValueError(f"unknown payment term: {term!r}")
    return (today + timedelta(days=TERM_DAYS[term])).isoformat()


def term_label(sale_at: str, due_at: str) -> str:
    """Human-readable payment term derived from sale timestamp and due date."""
    if not due_at:
        return ""
    try:
        due = date.fromisoformat(due_at)
        sold = datetime.fromisoformat(sale_at).astimezone().date()
    except ValueError:
        return due_at
    days = (due - sold).days
    if days == 0:
        return "Due today"
    if days > 0:
        return f"Net {days}"
    return due_at


@dataclass(frozen=True)
class InvoicePayment:
    """A payment on an invoice, in full or in part, or the entry that takes one back (its amounts are below zero)."""

    id: int
    at: str
    way: str
    amount: int  # principal applied to the invoice
    paid: int  # actual amount taken after cash rounding
    note: str
    clerk: str
    authorised_by: str


@dataclass(frozen=True)
class Invoice:
    """The part of a sale that was put on an invoice. Its number is that of the sale's receipt."""

    number: int
    at: str
    clerk: str
    customer: str
    note: str
    amount: int
    returned: int = 0  # taken off it by refunds made while it was owed
    payments: tuple[InvoicePayment, ...] = ()  # all standing payments, oldest first
    refunded: bool = False  # goods came back after money was paid, so payments stand for good
    due_at: str = ""  # ISO date YYYY-MM-DD, empty for pre-migration invoices

    @property
    def payment(self) -> InvoicePayment | None:
        """Most recent standing payment, or None if unpaid."""
        return self.payments[-1] if self.payments else None

    @property
    def paid_amount(self) -> int:
        """Total invoice principal settled across all standing payments."""
        return sum(p.amount for p in self.payments)

    @property
    def paid_received(self) -> int:
        """Total tendered (after cash rounding) across all standing payments."""
        return sum(p.paid for p in self.payments)

    @property
    def owed(self) -> int:
        return max(self.amount - self.returned - self.paid_amount, 0)

    @property
    def state(self) -> str:
        if self.owed == 0:
            return "Paid" if self.payments else "Returned"
        return "Partial" if self.payments else "Unpaid"

    def overdue_days(self, today: date) -> int:
        """Whole days past due_at when still owed; 0 when not due, paid, or without a due date."""
        if not self.due_at or self.owed <= 0:
            return 0
        try:
            due = date.fromisoformat(self.due_at)
        except ValueError:
            return 0
        return max((today - due).days, 0)

    def is_overdue(self, today: date) -> bool:
        return self.overdue_days(today) > 0

    @property
    def terms(self) -> str:
        return term_label(self.at, self.due_at)


def to_take(owed: int, way: str, cash_step: int) -> int:
    """What changes hands: cash is rounded to the smallest coin in use, anything else is exact."""
    return round_cash(owed, cash_step) if way == CASH else owed
