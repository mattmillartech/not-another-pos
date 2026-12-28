"""Plain-text receipt lines."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from .money import ONE, money, quantity_text, round_cash
from .scale import tare_source_label
from .shop import ShopProfile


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


def format_receipt(
    shop: ShopProfile,
    *,
    number: int,
    clerk: str,
    when: str,
    lines: Sequence[str],
    total: int,
    payments: Sequence[tuple[str, int, str]],
    discounts: int = 0,
    tax_total: int = 0,
    rounding: int = 0,
    change: int = 0,
    prefix: Sequence[str] = (),
) -> tuple[str, ...]:
    """Format a complete plain-text receipt from shop identity, sale lines, totals, and payments."""
    clean = shop.normalized()
    receipt: list[str] = [line for line in prefix if line]
    if clean.name:
        receipt.append(clean.name)
    receipt.extend(clean.header_lines)
    receipt.extend((f"Receipt #{number}  \u00b7  {clerk}", when, *lines))
    if discounts > 0:
        receipt.append(f"Discounts, taken off above  {money(discounts)}")
    receipt.append(f"Total  {money(total)}")
    if tax_total:
        receipt.append(f"Tax, included above  {money(tax_total)}")
    if rounding:
        receipt.append(f"Cash rounding  {money(rounding)}")
    for label, amount_cents, note in payments:
        receipt.append(f"{label}  {money(amount_cents)}")
        if note:
            receipt.append(note)
    if change:
        receipt.append(f"Change  {money(change)}")
    if clean.receipt_footer:
        receipt.append(clean.receipt_footer)
    return tuple(receipt)


def format_exchange_receipt(
    shop: ShopProfile,
    *,
    original_number: int,
    replacement_number: int,
    clerk: str,
    when: str,
    returned_lines: Sequence[tuple[str, str, int]],
    replacement_lines: Sequence[str],
    return_credit: int,
    replacement_total: int,
    net_balance: int,
    settlement_lines: Sequence[tuple[str, int, str]],
    reason: str = "",
    tax_total: int = 0,
    rounding: int = 0,
    prefix: Sequence[str] = (),
) -> tuple[str, ...]:
    """Format a unified plain-text exchange receipt listing returned items, replacements, and net settlement."""
    clean = shop.normalized()
    receipt: list[str] = [line for line in prefix if line]
    if clean.name:
        receipt.append(clean.name)
    receipt.extend(clean.header_lines)
    receipt.extend(
        (
            f"Exchange  \u00b7  Sale #{original_number} \u2192 #{replacement_number}  \u00b7  {clerk}",
            when,
            "Returned items",
            *(f"{name}  \u00d7 {qty}  -{money(amount)}" for name, qty, amount in returned_lines),
            "Replacement items",
            *replacement_lines,
            f"Return credit  -{money(return_credit)}",
            f"Replacement total  {money(replacement_total)}",
        )
    )
    if tax_total:
        receipt.append(f"Replacement tax, included above  {money(tax_total)}")
    if rounding:
        receipt.append(f"Cash rounding  {money(rounding)}")
    if net_balance == 0:
        receipt.append("Net settlement  $0.00 (Even exchange)")
    elif net_balance > 0:
        receipt.append(f"Net balance collected  {money(net_balance + rounding)}")
    else:
        receipt.append(f"Net balance refunded  {money(-net_balance)}")
    for label, amount_cents, note in settlement_lines:
        receipt.append(f"{label}  {money(amount_cents)}" if amount_cents else label)
        if note:
            receipt.append(note)
    if reason:
        receipt.append(f"Reason: {reason}")
    if clean.receipt_footer:
        receipt.append(clean.receipt_footer)
    return tuple(receipt)


def sample_receipt(shop: ShopProfile, *, when: str = "2026-12-27 14:20", clerk: str = "Alex") -> tuple[str, ...]:
    """Format a sample receipt for live preview and test printing."""
    items = (
        ReceiptLine("Bread loaf", "", ONE, 0, 0, "", False, 650),
        ReceiptLine("Coffee", "", ONE, 0, 0, "", False, 275),
    )
    total = sum(item.total_cents for item in items)
    rounded = round_cash(total, shop.cash_step)
    rounding = rounded - total
    tendered = 1000
    change = tendered - rounded
    return format_receipt(
        shop,
        number=104,
        clerk=clerk,
        when=when,
        lines=[format_receipt_line(item) for item in items],
        total=total,
        rounding=rounding,
        payments=(("Cash", tendered, ""),),
        change=change,
    )
