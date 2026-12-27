"""What a customer owes for a sale put on an invoice, and how it was paid. Plain rules, no storage."""

from __future__ import annotations

from dataclasses import dataclass

from .money import round_cash
from .refunds import CARDS, CASH

WAYS = (CASH, *CARDS, "Cheque", "Bank transfer", "Another way")  # how an invoice can be paid
CUSTOMER_LENGTH = 40
NOTE_LENGTH = 80


@dataclass(frozen=True)
class InvoicePayment:
    """An invoice marked as paid, or the entry that takes that back (its amounts are below zero)."""

    id: int
    at: str
    way: str
    amount: int  # what was owed
    paid: int  # after cash rounding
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
    payment: InvoicePayment | None = None  # the one that stands
    refunded: bool = False  # goods came back after it was paid, so that payment stands for good

    @property
    def owed(self) -> int:
        return 0 if self.payment else self.amount - self.returned

    @property
    def state(self) -> str:
        if self.payment:
            return "Paid"
        return "Unpaid" if self.owed else "Returned"  # everything on it came back before it was paid


def to_take(owed: int, way: str, cash_step: int) -> int:
    """What changes hands: cash is rounded to the smallest coin in use, anything else is exact."""
    return round_cash(owed, cash_step) if way == CASH else owed
