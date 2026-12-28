"""Stored-value cards (gift cards and store credit): codes, balances, and limits. Plain rules, no storage."""

from __future__ import annotations

import re
import secrets
from collections.abc import Iterable
from dataclasses import dataclass

GIFT_CARD = "Gift card"
STORE_CREDIT = "Store credit"

KIND_GIFT_CARD = "gift_card"
KIND_STORE_CREDIT = "store_credit"
CARD_KINDS = (KIND_GIFT_CARD, KIND_STORE_CREDIT)

ENTRY_ISSUE = "issue"
ENTRY_RELOAD = "reload"
ENTRY_REDEEM = "redeem"
ENTRY_REFUND_CREDIT = "refund_credit"
ENTRY_REFUND_VOID = "refund_void"
ENTRY_REVERSAL = "reversal"
ENTRY_ADJUSTMENT = "adjustment"
ENTRY_KINDS = (
    ENTRY_ISSUE,
    ENTRY_RELOAD,
    ENTRY_REDEEM,
    ENTRY_REFUND_CREDIT,
    ENTRY_REFUND_VOID,
    ENTRY_REVERSAL,
    ENTRY_ADJUSTMENT,
)

MAX_LOAD = 100_000  # cents ($1,000.00): the most one gift card load or reload may be
MIN_CODE_LENGTH = 8
MAX_CODE_LENGTH = 32
LOOKUP_MAX_MISSES = 5
LOOKUP_LOCKOUT_SECONDS = 30.0
_CODE_PATTERN = re.compile(r"^[A-Z0-9][A-Z0-9-]*[A-Z0-9]$")


@dataclass(frozen=True)
class StoredValueCard:
    """One tracked gift card or store credit account."""

    code: str
    created_at: str
    kind: str  # "gift_card" or "store_credit"
    initial_amount: int
    clerk: str
    sale_id: int | None = None
    refund_id: int | None = None


@dataclass(frozen=True)
class StoredValueEntry:
    """One immutable entry in the append-only stored-value ledger."""

    id: int
    request: str
    code: str
    at: str
    kind: str
    amount: int  # signed cents: positive adds value, negative redeems/reduces value
    sale_id: int | None = None
    refund_id: int | None = None
    checkout: str = ""
    clerk: str = ""
    authorised_by: str = ""
    note: str = ""


@dataclass(frozen=True)
class CardSummary:
    """A card with its computed balance and full chronological ledger history."""

    card: StoredValueCard
    balance: int
    entries: tuple[StoredValueEntry, ...]


@dataclass(frozen=True)
class StoredValueSummary:
    """Period stored-value flows and total outstanding liability across all cards."""

    issued: int = 0
    reloaded: int = 0
    refund_credited: int = 0
    refund_voided: int = 0  # positive cents voided when a gift card sale line is refunded
    redeemed: int = 0  # positive cents redeemed
    reversed_amount: int = 0  # positive cents restored by checkout reversals
    adjusted: int = 0  # net signed cents of admin adjustments
    outstanding: int = 0  # total active balance across all cards

    @property
    def total_loaded(self) -> int:
        return self.issued + self.reloaded

    @property
    def net_redeemed(self) -> int:
        return self.redeemed - self.reversed_amount

    @property
    def any_activity(self) -> bool:
        return any(
            (
                self.issued,
                self.reloaded,
                self.refund_credited,
                self.refund_voided,
                self.redeemed,
                self.reversed_amount,
                self.adjusted,
                self.outstanding,
            )
        )


def normalize_code(raw: str) -> str:
    """Strip whitespace and uppercase a card code."""
    return " ".join(raw.split()).upper().replace(" ", "-")


def validate_code(raw: str) -> str:
    """Validate and normalize a gift card or store credit code."""
    code = normalize_code(raw)
    if not code:
        raise ValueError("Enter or scan a card code.")
    if len(code) < MIN_CODE_LENGTH or len(code) > MAX_CODE_LENGTH:
        raise ValueError(f"Use a card code of {MIN_CODE_LENGTH} to {MAX_CODE_LENGTH} characters.")
    if not _CODE_PATTERN.match(code):
        raise ValueError("Use only letters, digits, and hyphens in a card code.")
    if sum(ch.isalnum() for ch in code) < MIN_CODE_LENGTH:
        raise ValueError(f"A card code needs at least {MIN_CODE_LENGTH} letters or digits.")
    return code


def generate_code(prefix: str = "GC") -> str:
    """Generate a readable random stored-value code such as GC-4829-1037."""
    clean_prefix = normalize_code(prefix) or "GC"
    first = secrets.randbelow(10_000)
    second = secrets.randbelow(10_000)
    return f"{clean_prefix}-{first:04d}-{second:04d}"


def mask_code(raw: str) -> str:
    """Mask all but the last 4 characters of a card code for printed receipts."""
    code = normalize_code(raw)
    if len(code) <= 4:
        return "****"
    tail = code[-4:]
    return f"****-{tail}" if "-" in code and not tail.startswith("-") else f"****{tail}"


def compute_balance(entries: Iterable[StoredValueEntry]) -> int:
    """Compute a card's current balance from its chronological ledger entries."""
    balance = 0
    for entry in entries:
        if entry.kind not in ENTRY_KINDS:
            raise ValueError(f"unknown stored-value entry kind: {entry.kind!r}")
        if type(entry.amount) is not int or entry.amount == 0:
            raise ValueError("stored-value entry amount must be a non-zero integer")
        if entry.kind in (ENTRY_ISSUE, ENTRY_RELOAD, ENTRY_REFUND_CREDIT, ENTRY_REVERSAL) and entry.amount <= 0:
            raise ValueError(f"{entry.kind} entry amount must be positive")
        if entry.kind in (ENTRY_REDEEM, ENTRY_REFUND_VOID) and entry.amount >= 0:
            raise ValueError(f"{entry.kind} entry amount must be negative")
        balance += entry.amount
        if balance < 0:
            raise ValueError("stored-value balance cannot go below zero")
    return balance


def check_load_amount(cents: int) -> None:
    """Validate an amount to issue or reload onto a gift card."""
    if type(cents) is not int or cents <= 0:
        raise ValueError("Gift card amount must be above zero.")
    if cents > MAX_LOAD:
        raise ValueError("Gift card amount cannot exceed $1,000.00.")


def check_redemption(balance: int, amount: int, due: int) -> int:
    """Validate a gift card redemption against card balance and remaining sale due."""
    if type(balance) is not int or balance < 0:
        raise ValueError("Card balance cannot be negative.")
    if balance == 0:
        raise ValueError("This card has no remaining balance.")
    if type(amount) is not int or amount <= 0:
        raise ValueError("Redemption amount must be above zero.")
    if type(due) is not int or due <= 0:
        raise ValueError("Nothing is due on this sale.")
    if amount > balance:
        raise ValueError("Redemption amount exceeds the card balance.")
    if amount > due:
        raise ValueError("Redemption amount exceeds what is still due.")
    return amount


def check_adjustment(balance: int, delta: int, reason: str, authorised_by: str) -> str:
    """Validate an admin balance adjustment and return the cleaned reason."""
    if type(balance) is not int or balance < 0:
        raise ValueError("Card balance cannot be negative.")
    if type(delta) is not int or delta == 0:
        raise ValueError("Adjustment amount cannot be zero.")
    if abs(delta) > MAX_LOAD:
        raise ValueError("Adjustment amount cannot exceed $1,000.00.")
    if balance + delta < 0:
        raise ValueError("Adjustment cannot take the card balance below $0.00.")
    cleaned = " ".join(reason.split())
    if not cleaned:
        raise ValueError("An adjustment needs a reason.")
    if not authorised_by.strip():
        raise ValueError("An adjustment needs an admin's approval.")
    return cleaned


def entry_kind_label(kind: str) -> str:
    """Human-readable label for a ledger entry kind."""
    return {
        ENTRY_ISSUE: "Issued",
        ENTRY_RELOAD: "Reloaded",
        ENTRY_REDEEM: "Redeemed",
        ENTRY_REFUND_CREDIT: "Store credit",
        ENTRY_REFUND_VOID: "Refunded / voided",
        ENTRY_REVERSAL: "Reversed",
        ENTRY_ADJUSTMENT: "Adjustment",
    }.get(kind, kind)
