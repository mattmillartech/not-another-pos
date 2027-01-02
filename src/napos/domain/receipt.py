"""Plain-text receipt lines."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from .money import ONE, money, pack_text, quantity_text, round_cash
from .scale import tare_source_label
from .shop import ShopProfile

RECEIPT_BARCODE_PREFIX = "R-"
SAMPLE_RECEIPT_NUMBER = 104
SAMPLE_RECEIPT_BARCODE = "R-SAMPLE"

# ISO/IEC 15417 Code 128 bar/space module patterns (values 0..106: data 0..94, Start B = 104, Stop = 106).
_CODE128_PATTERNS: tuple[str, ...] = (
    "212222",
    "222122",
    "222221",
    "121223",
    "121322",
    "131222",
    "122213",
    "122312",
    "132212",
    "221213",
    "221312",
    "231212",
    "112232",
    "122132",
    "122231",
    "113222",
    "123122",
    "123221",
    "223211",
    "221132",
    "221231",
    "213212",
    "223112",
    "312131",
    "311222",
    "321122",
    "321221",
    "312212",
    "322112",
    "322211",
    "212123",
    "212321",
    "232121",
    "111323",
    "131123",
    "131321",
    "112313",
    "132113",
    "132311",
    "211313",
    "231113",
    "231311",
    "112133",
    "112331",
    "132131",
    "113123",
    "113321",
    "133121",
    "313121",
    "211331",
    "231131",
    "213113",
    "213311",
    "213131",
    "311123",
    "311321",
    "331121",
    "312113",
    "312311",
    "332111",
    "314111",
    "221411",
    "431111",
    "111224",
    "111422",
    "121124",
    "121421",
    "141122",
    "141221",
    "112214",
    "112412",
    "122114",
    "122411",
    "142112",
    "142211",
    "241211",
    "221114",
    "413111",
    "241112",
    "134111",
    "111242",
    "121142",
    "121241",
    "114212",
    "124112",
    "124211",
    "411212",
    "421112",
    "421211",
    "212141",
    "214121",
    "412121",
    "111143",
    "111341",
    "131141",
    "114113",
    "114311",
    "411113",
    "411311",
    "113141",
    "114131",
    "311141",
    "411131",
    "211412",
    "211214",
    "211232",
    "2331112",
)
_CODE128_START_B = 104
_CODE128_STOP = 106


@dataclass(frozen=True)
class FormattedReceipt:
    """Plain-text receipt lines paired with their deterministic scannable barcode token."""

    lines: tuple[str, ...]
    barcode: str


def receipt_barcode(sale_number: int) -> str:
    """Deterministic Code 128 barcode token for a sale or refund receipt (e.g. 'R-104')."""
    if sale_number <= 0:
        raise ValueError("sale_number must be positive")
    return f"{RECEIPT_BARCODE_PREFIX}{sale_number}"


def parse_receipt_barcode(code: str, *, allow_plain_number: bool = False) -> int | None:
    """Extract the sale number from an 'R-<number>' barcode (or plain digits when allowed)."""
    cleaned = code.strip()
    if not cleaned:
        return None
    if allow_plain_number and cleaned.isascii() and cleaned.isdigit():
        number = int(cleaned)
        return number if number > 0 else None
    if (
        len(cleaned) > len(RECEIPT_BARCODE_PREFIX)
        and cleaned[: len(RECEIPT_BARCODE_PREFIX)].upper() == RECEIPT_BARCODE_PREFIX
    ):
        rest = cleaned[len(RECEIPT_BARCODE_PREFIX) :]
        if rest.isascii() and rest.isdigit():
            number = int(rest)
            return number if number > 0 else None
    return None


def code128b_bars(data: str) -> tuple[list[dict[str, int]], int]:
    """Encode printable ASCII `data` as Code 128B black bar spans `[{x, w}, ...]` and total module width."""
    cleaned = "".join(ch for ch in data.strip() if 0x20 <= ord(ch) <= 0x7E)
    if not cleaned:
        return [], 0
    values = [_CODE128_START_B]
    checksum = _CODE128_START_B
    for position, ch in enumerate(cleaned, start=1):
        val = ord(ch) - 32
        values.append(val)
        checksum += val * position
    values.append(checksum % 103)
    values.append(_CODE128_STOP)
    bars: list[dict[str, int]] = []
    cursor = 0
    for code_val in values:
        for idx, digit in enumerate(_CODE128_PATTERNS[code_val]):
            width = int(digit)
            if idx % 2 == 0:
                bars.append({"x": cursor, "w": width})
            cursor += width
    return bars, cursor


def sample_receipt_barcode() -> str:
    """Reserved, visibly marked sample-only barcode for live previews and test prints.

    Never parses as a real receipt number so scanning a test print cannot open an
    unrelated genuine sale (such as sale #104).
    """
    return SAMPLE_RECEIPT_BARCODE


def is_sample_receipt_barcode(code: str) -> bool:
    """Return True when `code` matches the reserved sample/test receipt barcode."""
    return code.strip().upper() == SAMPLE_RECEIPT_BARCODE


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


def format_receipt_lines(lines: Sequence[ReceiptLine], *, currency: str | None = None) -> list[str]:
    """Format sale lines for printed receipts, placing any per-line note directly underneath its line."""
    formatted: list[str] = []
    for line in lines:
        formatted.append(format_receipt_line(line, currency=currency))
        if line.note:
            formatted.append(f" Note: {line.note}")
    return formatted


def format_gift_receipt_line(line: ReceiptLine) -> str:
    """Format one sale line for a price-hidden gift receipt (omits price, tax status, and gift card detail)."""
    if line.unit:
        weight = format_weight_breakdown(
            line.quantity,
            line.gross_weight or (line.quantity + line.tare_weight),
            line.tare_weight,
            line.tare_source,
            line.unit,
        )
        typed = " \u00b7 Typed" if line.typed_weight else ""
        return f"{line.name}  {weight}{typed}"
    packs = pack_text(line.quantity, line.pack_name, line.pack_size)
    packs = f" ({packs})" if packs else ""
    return f"{line.name}  \u00d7 {quantity_text(line.quantity)}{packs}"


def format_gift_receipt_lines(lines: Sequence[ReceiptLine]) -> list[str]:
    """Format sale lines for price-hidden gift receipts, omitting ordinary checkout line notes."""
    return [format_gift_receipt_line(line) for line in lines]


def format_gift_receipt(
    shop: ShopProfile,
    *,
    number: int,
    clerk: str,
    when: str,
    lines: Sequence[str],
    prefix: Sequence[str] = (),
) -> tuple[str, ...]:
    """Format a price-hidden gift receipt with shop header, receipt number, items, and footer (omits checkout notes)."""
    clean = shop.normalized()
    receipt: list[str] = [line for line in prefix if line]
    if clean.name:
        receipt.append(clean.name)
    receipt.extend(clean.resolved_header_lines)
    receipt.extend(("GIFT RECEIPT", f"Receipt #{number}  \u00b7  {clerk}", when))
    receipt.extend(lines)
    if clean.resolved_footer:
        receipt.append(clean.resolved_footer)
    return tuple(receipt)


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
    currency: str | None = None,
) -> tuple[str, ...]:
    """Format a complete plain-text receipt from shop identity, sale lines, totals, and payments."""
    clean = shop.normalized()
    currency_code = currency or clean.currency_code
    receipt: list[str] = [line for line in prefix if line]
    if clean.name:
        receipt.append(clean.name)
    receipt.extend(clean.resolved_header_lines)
    receipt.extend((f"Receipt #{number}  \u00b7  {clerk}", when))
    if customer:
        receipt.append(f"Customer: {customer}")
    receipt.extend(lines)
    if sale_note:
        receipt.append(f"Note: {sale_note}")
    if discounts > 0:
        receipt.append(f"Discounts, taken off above  {money(discounts, currency_code)}")
    receipt.append(f"Total  {money(total, currency_code)}")
    if tax_total:
        receipt.append(f"Tax, included above  {money(tax_total, currency_code)}")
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
        receipt.append(f"Cash rounding  {money(rounding, currency_code)}")
    for label, amount_cents, note in payments:
        receipt.append(f"{label}  {money(amount_cents, currency_code)}")
        if note:
            receipt.append(note)
    if change:
        receipt.append(f"Change  {money(change, currency_code)}")
    if clean.resolved_footer:
        receipt.append(clean.resolved_footer)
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
    currency: str | None = None,
) -> tuple[str, ...]:
    """Format a complete plain-text refund receipt from shop identity, returned lines, tax, tenders, and reason."""
    clean = shop.normalized()
    currency_code = currency or clean.currency_code
    receipt: list[str] = [line for line in prefix if line]
    if clean.name:
        receipt.append(clean.name)
    receipt.extend(clean.resolved_header_lines)
    receipt.extend(
        (
            "REFUND RECEIPT",
            f"Refund #{refund_id}  \u00b7  {clerk}",
            f"Original sale #{sale_number}",
            when,
            *lines,
        )
    )
    receipt.append(f"Refund total  {money(total, currency_code)}")
    if tax_total:
        receipt.append(f"Tax returned, included above  {money(tax_total, currency_code)}")
    for label, amount_cents, note in tenders:
        receipt.append(f"{label}  {money(amount_cents, currency_code)}" if amount_cents else label)
        if note:
            receipt.append(note)
    if forfeited > 0:
        receipt.append(f"Forfeited  {money(forfeited, currency_code)}")
    if reason:
        receipt.append(f"Reason: {reason}")
    if clean.resolved_footer:
        receipt.append(clean.resolved_footer)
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
        number=SAMPLE_RECEIPT_NUMBER,
        clerk=clerk,
        when=when,
        lines=[format_receipt_line(item, currency=clean.currency_code) for item in items],
        total=total,
        rounding=rounding,
        payments=(("Cash", tendered, ""),),
        change=change,
    )
