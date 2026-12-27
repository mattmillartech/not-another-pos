"""Plain-text receipt lines."""

from __future__ import annotations

from dataclasses import dataclass

from .money import money, quantity_text
from .scale import tare_source_label


@dataclass(frozen=True)
class ReceiptLine:
    name: str
    unit: str  # the unit of weight, empty for a line not sold by weight
    quantity: int  # billed quantity (net weight for weighed lines)
    gross_weight: int
    tare_weight: int
    tare_source: str
    typed_weight: bool
    total_cents: int


@dataclass(frozen=True)
class ReceiptPayment:
    method: str  # display name of the payment method
    amount_cents: int  # received or applied
    invoice_customer: str = ""
    note: str = ""


@dataclass(frozen=True)
class ReceiptData:
    shop: str
    number: int
    clerk: str
    when: str
    lines: tuple[ReceiptLine, ...]
    discount_cents: int
    total_cents: int
    tax_cents: int
    rounding_cents: int
    payments: tuple[ReceiptPayment, ...]
    change_cents: int
    trial: bool = False


def format_weight_breakdown(
    net_weight: int,
    gross_weight: int,
    tare_weight: int,
    tare_source: str,
    unit: str,
) -> str:
    """Format gross, tare (with source), and net weight for receipts and refunds."""
    suffix = f" {unit}" if unit else ""
    if tare_weight <= 0:
        return f"{quantity_text(net_weight)}{suffix}"
    source = tare_source_label(tare_source)
    return (
        f"Net {quantity_text(net_weight)}{suffix}"
        f" (Gross {quantity_text(gross_weight)}{suffix}, Tare {quantity_text(tare_weight)}{suffix} {source})"
    )


def format_receipt_line(line: ReceiptLine) -> str:
    """Format one sale line for printed receipts and saved sale summaries."""
    if line.unit:
        weight = format_weight_breakdown(
            line.quantity,
            line.gross_weight or (line.quantity + line.tare_weight),
            line.tare_weight,
            line.tare_source,
            line.unit,
        )
        typed = " · Typed" if line.typed_weight else ""
        return f"{line.name}  {weight}{typed}  {money(line.total_cents)}"
    return f"{line.name}  × {quantity_text(line.quantity)}  {money(line.total_cents)}"


def build_receipt(data: ReceiptData) -> tuple[str, ...]:
    """Build all printable plain-text lines for a live or historical receipt."""
    receipt = ["TRIAL: not a real sale"] if data.trial else []
    receipt += [
        data.shop,
        f"Receipt #{data.number}  \u00b7  {data.clerk}",
        data.when,
        *(format_receipt_line(line) for line in data.lines),
    ]
    if data.discount_cents > 0:
        receipt.append(f"Discounts, taken off above  {money(data.discount_cents)}")
    receipt.append(f"Total  {money(data.total_cents)}")
    if data.tax_cents:
        receipt.append(f"Tax, included above  {money(data.tax_cents)}")
    if data.rounding_cents:
        receipt.append(f"Cash rounding  {money(data.rounding_cents)}")
    for payment in data.payments:
        label = f"Invoice to {payment.invoice_customer}, not paid yet" if payment.invoice_customer else payment.method
        receipt.append(f"{label}  {money(payment.amount_cents)}")
        if payment.note:
            receipt.append(payment.note)
    if data.change_cents:
        receipt.append(f"Change  {money(data.change_cents)}")
    return tuple(receipt)
