"""Plain-text receipt lines and weighed sales report rows."""

from __future__ import annotations

from dataclasses import dataclass

from .money import money, quantity_text
from .scale import tare_source_label


@dataclass(frozen=True)
class ReceiptLine:
    name: str
    unit: str
    quantity: int  # billed quantity (net weight for weighed lines)
    gross_weight: int
    tare_weight: int
    tare_source: str
    typed_weight: bool
    total_cents: int


@dataclass(frozen=True)
class WeighedReportRow:
    sale_id: int
    at: str
    clerk: str
    product_key: str
    name: str
    unit: str
    gross_weight: int
    tare_weight: int
    net_weight: int
    tare_source: str
    typed_weight: bool
    line_total: int
    discount: int
    tax: int


def format_weight_breakdown(
    net_weight: int,
    gross_weight: int,
    tare_weight: int,
    tare_source: str,
    unit: str,
) -> str:
    """Format gross, tare (with source), and net weight for receipts, cart and reports."""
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
