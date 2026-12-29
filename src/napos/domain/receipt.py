"""Plain-text receipt lines."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from .money import ONE, money, pack_text, quantity_text, round_cash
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
    note: str = ""
    tax_exempt: bool = False
    tax_exempt_reason: str = ""
    tax_exempt_ref: str = ""
    detail: str = ""  # a gift card line's card and balance
    pack_name: str = ""  # the pack the product had when sold, if any
    pack_size: int = 0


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


def format_receipt_line_parts(line: ReceiptLine, *, currency: str | None = None) -> tuple[str, str]:
    """Split one sale line into its description and formatted price."""
    exempt = " · Tax-exempt" if line.tax_exempt else ""
    if line.unit:
        weight = format_weight_breakdown(
            line.quantity,
            line.gross_weight or (line.quantity + line.tare_weight),
            line.tare_weight,
            line.tare_source,
            line.unit,
        )
        typed = " · Typed" if line.typed_weight else ""
        return f"{line.name}  {weight}{typed}{exempt}", money(line.total_cents, currency)
    packs = pack_text(line.quantity, line.pack_name, line.pack_size)
    packs = f" ({packs})" if packs else ""
    return f"{line.name}  × {quantity_text(line.quantity)}{packs}{exempt}", money(line.total_cents, currency)


def format_receipt_line(line: ReceiptLine, *, currency: str | None = None) -> str:
    """Format one sale line for printed receipts and saved sale summaries."""
    label, price = format_receipt_line_parts(line, currency=currency)
    base = f"{label}  {price}"
    return f"{base}\n  {line.detail}" if line.detail else base


def format_receipt_lines(lines: Sequence[ReceiptLine]) -> list[str]:
    """Format sale lines for printed receipts, placing any per-line note directly underneath its line."""
    formatted: list[str] = []
    for line in lines:
        formatted.append(format_receipt_line(line))
        if line.note:
            formatted.append(f" Note: {line.note}")
    return formatted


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
    tax_exempt: bool = False,
    tax_exempt_reason: str = "",
    tax_exempt_ref: str = "",
    exempt_lines: Sequence[tuple[str, str, str]] = (),
    rounding: int = 0,
    change: int = 0,
    sale_note: str = "",
    prefix: Sequence[str] = (),
    customer: str = "",
) -> tuple[str, ...]:
    """Format a complete plain-text receipt from shop identity, sale lines, totals, and payments."""
    clean = shop.normalized()
    receipt: list[str] = [line for line in prefix if line]
    if clean.name:
        receipt.append(clean.name)
    receipt.extend(clean.header_lines)
    receipt.extend((f"Receipt #{number}  \u00b7  {clerk}", when))
    if customer:
        receipt.append(f"Customer: {customer}")
    receipt.extend(lines)
    if sale_note:
        receipt.append(f"Note: {sale_note}")
    if discounts > 0:
        receipt.append(f"Discounts, taken off above  {money(discounts, clean.currency_code)}")
    receipt.append(f"Total  {money(total, clean.currency_code)}")
    if tax_total:
        receipt.append(f"Tax, included above  {money(tax_total, clean.currency_code)}")
    if tax_exempt:
        reason = " ".join(tax_exempt_reason.split())
        ref = " ".join(tax_exempt_ref.split())
        if reason and ref:
            receipt.append(f"Tax-exempt  {reason} ({ref})")
        elif reason:
            receipt.append(f"Tax-exempt  {reason}")
        elif ref:
            receipt.append(f"Tax-exempt  ({ref})")
        else:
            receipt.append("Tax-exempt")
    else:
        for line_name, line_reason, line_ref in exempt_lines:
            reason = " ".join(line_reason.split())
            ref = " ".join(line_ref.split())
            prefix_label = f"Tax-exempt ({line_name})" if line_name else "Tax-exempt"
            if reason and ref:
                receipt.append(f"{prefix_label}  {reason} ({ref})")
            elif reason:
                receipt.append(f"{prefix_label}  {reason}")
            elif ref:
                receipt.append(f"{prefix_label}  ({ref})")
            else:
                receipt.append(prefix_label)
    if rounding:
        receipt.append(f"Cash rounding  {money(rounding, clean.currency_code)}")
    for label, amount_cents, note in payments:
        receipt.append(f"{label}  {money(amount_cents, clean.currency_code)}")
        if note:
            receipt.append(note)
    if change:
        receipt.append(f"Change  {money(change, clean.currency_code)}")
    if clean.receipt_footer:
        receipt.append(clean.receipt_footer)
    return tuple(receipt)


def format_refund_receipt(
    shop: ShopProfile,
    *,
    refund_id: int,
    sale_number: int,
    clerk: str,
    when: str,
    lines: Sequence[str],
    total: int,
    tenders: Sequence[tuple[str, int, str]],
    tax_total: int = 0,
    forfeited: int = 0,
    reason: str = "",
    prefix: Sequence[str] = (),
) -> tuple[str, ...]:
    """Format a complete plain-text refund receipt from shop identity, returned lines, tax, tenders, and reason."""
    clean = shop.normalized()
    receipt: list[str] = [line for line in prefix if line]
    if clean.name:
        receipt.append(clean.name)
    receipt.extend(clean.header_lines)
    receipt.extend(
        (
            "REFUND RECEIPT",
            f"Refund #{refund_id}  \u00b7  {clerk}",
            f"Original sale #{sale_number}",
            when,
            *lines,
        )
    )
    receipt.append(f"Refund total  {money(total, clean.currency_code)}")
    if tax_total:
        receipt.append(f"Tax returned, included above  {money(tax_total, clean.currency_code)}")
    for label, amount_cents, note in tenders:
        receipt.append(f"{label}  {money(amount_cents, clean.currency_code)}" if amount_cents else label)
        if note:
            receipt.append(note)
    if forfeited > 0:
        receipt.append(f"Forfeited  {money(forfeited, clean.currency_code)}")
    if reason:
        receipt.append(f"Reason: {reason}")
    if clean.receipt_footer:
        receipt.append(clean.receipt_footer)
    return tuple(receipt)


def sample_receipt(shop: ShopProfile, *, when: str = "2026-12-27 14:20", clerk: str = "Alex") -> tuple[str, ...]:
    """Format a sample receipt for live preview and test printing."""
    clean = shop.normalized()
    items = (
        ReceiptLine("Bread loaf", "", ONE, 0, 0, "", False, 650),
        ReceiptLine("Coffee", "", ONE, 0, 0, "", False, 275),
    )
    total = sum(item.total_cents for item in items)
    rounded = round_cash(total, clean.cash_step)
    rounding = rounded - total
    tendered = 1000
    change = tendered - rounded
    return format_receipt(
        clean,
        number=104,
        clerk=clerk,
        when=when,
        lines=[format_receipt_line(item, currency=clean.currency_code) for item in items],
        total=total,
        rounding=rounding,
        payments=(("Cash", tendered, ""),),
        change=change,
    )
