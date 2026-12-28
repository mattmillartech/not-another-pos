"""Customer directory domain models and validation rules. Plain Python, no storage."""

from __future__ import annotations

from dataclasses import dataclass

from .invoices import CUSTOMER_LENGTH, NOTE_LENGTH

CUSTOMER_NAME_LENGTH = CUSTOMER_LENGTH
PHONE_LENGTH = 30
EMAIL_LENGTH = 80
CUSTOMER_NOTE_LENGTH = NOTE_LENGTH


def tidy_text(value: str) -> str:
    """Collapse internal whitespace and trim ends."""
    return " ".join(value.split())


def tidy_customer_name(name: str) -> str:
    """Validate and normalize a customer's display name."""
    cleaned = tidy_text(name)
    if not cleaned:
        raise ValueError("Type a name.")
    if len(cleaned) > CUSTOMER_NAME_LENGTH:
        raise ValueError(f"Use {CUSTOMER_NAME_LENGTH} letters or fewer.")
    return cleaned


def tidy_phone(phone: str) -> str:
    """Validate and normalize an optional customer phone number."""
    cleaned = tidy_text(phone)
    if len(cleaned) > PHONE_LENGTH:
        raise ValueError(f"Use {PHONE_LENGTH} characters or fewer for phone.")
    return cleaned


def tidy_email(email: str) -> str:
    """Validate and normalize an optional customer email address."""
    cleaned = tidy_text(email)
    if len(cleaned) > EMAIL_LENGTH:
        raise ValueError(f"Use {EMAIL_LENGTH} characters or fewer for email.")
    if cleaned and (" " in cleaned or "@" not in cleaned or cleaned.startswith("@") or cleaned.endswith("@")):
        raise ValueError("Enter a valid email address, or leave it blank.")
    return cleaned


def tidy_customer_note(note: str) -> str:
    """Validate and normalize an optional customer note."""
    cleaned = tidy_text(note)
    if len(cleaned) > CUSTOMER_NOTE_LENGTH:
        raise ValueError(f"Use {CUSTOMER_NOTE_LENGTH} letters or fewer.")
    return cleaned


@dataclass(frozen=True)
class Customer:
    """A canonical customer profile stored in the encrypted directory."""

    id: int
    name: str
    phone: str = ""
    email: str = ""
    note: str = ""
    active: bool = True
    created_at: str = ""


@dataclass(frozen=True)
class CustomerPurchase:
    """One sale in a customer's unified purchase, invoice, and refund history."""

    sale_id: int
    at: str
    clerk: str
    total: int
    methods: tuple[str, ...]
    invoice_state: str = ""  # "", "Unpaid", "Part paid", "Paid", or "Returned"
    refund_count: int = 0


@dataclass(frozen=True)
class CustomerSummary:
    """Aggregate activity for a customer profile."""

    sale_count: int
    lifetime_spend: int
    unpaid_invoices: int
    refund_count: int
