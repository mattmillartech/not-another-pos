"""Counting the drawer and closing the day."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from ..data.store import DayClose, DayTotals, DrawerCount, LedgerPosition
from ..domain.money import CurrencySpec, currency_spec, denomination_text, money
from ..domain.refunds import CASH
from ..domain.stored_value import StoredValueSummary
from .till import Till

# The demo opens in the middle of a made-up day.
DEMO_FLOAT, DEMO_SALES, DEMO_PAYOUTS = 15000, 42635, 6000

# Default USD cash denominations in minor units, ordered from largest bill to smallest coin.
DENOMINATIONS: tuple[int, ...] = currency_spec("USD").denominations


def denominations_for(currency: CurrencySpec | str | None = None) -> tuple[int, ...]:
    """Cash denominations in minor units for the active or specified currency."""
    return currency_spec(currency).denominations


def denomination_label(cents: int, currency: CurrencySpec | str | None = None) -> str:
    """Short touch-friendly label for a denomination in minor units (e.g. '$100', '25c', '€5', '¥1,000')."""
    return denomination_text(cents, currency)


def denomination_total(counts: Mapping[int, int]) -> int:
    """Validate non-negative integer denomination counts and return their total in minor units."""
    total = 0
    for denom, qty in counts.items():
        if type(denom) is not int or denom <= 0:
            raise ValueError("denomination value must be a positive integer")
        if type(qty) is not int or qty < 0:
            raise ValueError("denomination counts cannot be negative")
        total += denom * qty
    return total


def denomination_lines(
    counts: Mapping[int, int] | None,
    *,
    currency: CurrencySpec | str | None = None,
) -> list[tuple[str, int, int]]:
    """Non-zero denomination rows as (label, count, subtotal_minor), largest denomination first."""
    if not counts:
        return []
    return [
        (denomination_label(denom, currency), qty, denom * qty)
        for denom, qty in sorted(counts.items(), reverse=True)
        if qty > 0
    ]


@dataclass(frozen=True)
class DaySummary:
    """The day as the screen shows it."""

    totals: DayTotals
    opening_float: int
    sales_by_method: tuple[tuple[str, int], ...]
    cash_sales: int
    payouts: int

    @property
    def total_sales(self) -> int:
        """Goods sold. Money for a card is counted when the card is spent, not also when it is bought."""
        cards = self.totals.stored_value
        return sum(amount for _, amount in self.sales_by_method) - cards.issued - cards.reloaded

    @property
    def total_refunds(self) -> int:
        return sum(amount for _, amount in self.totals.refunds_by_method) - self.totals.stored_value.refunded

    @property
    def expected(self) -> int:
        day = self.totals
        came = self.cash_sales + day.invoice_cash + day.top_ups + day.drawer_corrections
        return self.opening_float + came - day.cash_refunds - self.payouts - day.drops


class DayCloseService:
    """The drawer count for the day that is open, and whether it still holds.

    `activity` goes up with every change to the drawer, so a count made before one is stale.
    """

    def __init__(self, till: Till) -> None:
        self.till = till
        saved = till.drawer_count()
        self.counted: int | None = saved.counted if saved is not None else None
        self.denominations: dict[int, int] | None = (
            dict(saved.denominations) if saved is not None and saved.denominations is not None else None
        )
        self._counted_activity: int = 0
        self._counted_position: LedgerPosition | None = saved.position if saved is not None else None

    def summary(self, unsaved_cash: int = 0) -> DaySummary:
        """The day so far. `unsaved_cash` is in the drawer for a sale that is not finished."""
        day = self.till.day_totals()
        made_up = not self.till.saves and not day.since
        opening, sales, payouts = (DEMO_FLOAT, DEMO_SALES, DEMO_PAYOUTS) if made_up else (day.opening_float, 0, 0)
        cash = sales + day.cash_sales + unsaved_cash
        others = tuple((method, amount) for method, amount in day.sales_by_method if method != CASH)
        return DaySummary(day, opening, ((CASH, cash), *others) if cash else others, cash, payouts + day.payouts)

    def _position(self) -> LedgerPosition:
        return self.till.day_totals().position

    def save_count(self, cents: int, activity: int, denominations: Mapping[int, int] | None = None) -> None:
        normalized: dict[int, int] | None = None
        if denominations is not None:
            if denomination_total(denominations) != cents:
                raise ValueError("denomination total does not match counted cash")
            normalized = {denom: qty for denom, qty in sorted(denominations.items(), reverse=True) if qty > 0}
        position = self._position()
        self.till.save_drawer_count(DrawerCount(cents, position, normalized))
        self.counted = cents
        self.denominations = normalized
        self._counted_activity = activity
        self._counted_position = position

    def reset_count(self) -> None:
        """Clear in-memory open-day drawer count state after storage has already invalidated it."""
        self.counted = None
        self.denominations = None
        self._counted_activity = 0
        self._counted_position = None

    def clear_count(self) -> None:
        """Clear any saved open-day drawer count from storage and memory."""
        self.till.clear_drawer_count()
        self.reset_count()

    def is_stale(self, activity: int) -> bool:
        if self.counted is None:
            return False
        return self._counted_activity != activity or self._counted_position != self._position()

    def blocked(self, activity: int, unfinished: bool) -> str:
        """Why the day cannot be closed, or nothing when it can. `unfinished`: a checkout has taken money."""
        if unfinished:
            return "Settle the unfinished checkout first."
        if self.counted is None:
            return "Save a drawer count before finishing the day."
        if self.is_stale(activity):
            return "The drawer changed after this count. Count again."
        return ""

    def finish(self, admin: str, activity: int, unfinished: bool) -> DayClose:
        """Record the close. The next day starts with what was counted in the drawer."""
        problem = self.blocked(activity, unfinished)
        if problem or self.counted is None or self._counted_position is None:
            raise ValueError(problem)
        summary = self.summary()
        if summary.totals.position != self._counted_position:
            raise ValueError("The drawer changed after this count. Count again.")
        closed = self.till.close_day(
            admin, summary.totals, summary.expected, self.counted, denominations=self.denominations
        )
        self.counted = None
        self.denominations = None
        self._counted_activity = 0
        self._counted_position = None
        return closed


def corrections_listed(
    corrections: Sequence[tuple[str, int]],
    drawer_cash: int,
    method_name: Callable[[str], str],
    *,
    currency: CurrencySpec | str | None = None,
) -> tuple[str, list[tuple[str, str]]]:
    """What is said of the cash for closed days, and what each way of paying gained or lost."""

    def signed(cents: int) -> str:
        return f"{'-' if cents < 0 else '+'}{money(abs(cents), currency)}"

    # Cash first, then by name, so that a close reads the same when it is looked at again.
    ordered = sorted(corrections, key=lambda pair: (pair[0] != CASH, method_name(pair[0]).casefold()))
    earlier = dict(corrections).get(CASH, 0) - drawer_cash
    note = f"Cash {signed(earlier)} is for closed days, not in the drawer figures." if earlier else ""
    return note, [(method_name(way), signed(amount)) for way, amount in ordered]


def corrections_text(
    corrections: Sequence[tuple[str, int]],
    drawer_cash: int,
    method_name: Callable[[str], str],
    *,
    currency: CurrencySpec | str | None = None,
) -> str:
    """What the close says of payments put right in the day, or nothing when there were none."""
    if not corrections and not drawer_cash:
        return ""
    note, ways = corrections_listed(corrections, drawer_cash, method_name, currency=currency)
    listed = ", ".join(f"{way} {amount}" for way, amount in ways)
    text = "Payments corrected: " + (listed or "no change in the totals by way of paying")
    return f"{note} {text}" if note else text


def _stored_value_lines(
    stored_value: StoredValueSummary | None,
    *,
    currency: CurrencySpec | str | None = None,
) -> list[str]:
    if stored_value is None or not stored_value.any_activity:
        return []
    lines = [
        "-" * 32,
        "Gift cards & store credit",
    ]
    if stored_value.issued:
        lines.append(f"Issued  {money(stored_value.issued, currency)}")
    if stored_value.reloaded:
        lines.append(f"Reloaded  {money(stored_value.reloaded, currency)}")
    if stored_value.refunded:
        lines.append(f"Card sales refunded  {money(stored_value.refunded, currency)}")
    if stored_value.refund_credited:
        lines.append(f"Refund credit  {money(stored_value.refund_credited, currency)}")
    if stored_value.redeemed:
        lines.append(f"Redeemed  {money(stored_value.redeemed, currency)}")
    if stored_value.reversed_amount:
        lines.append(f"Reversed  {money(stored_value.reversed_amount, currency)}")
    if stored_value.adjusted:
        sign = "-" if stored_value.adjusted < 0 else "+"
        lines.append(f"Adjustments  {sign}{money(abs(stored_value.adjusted), currency)}")
    lines.append(f"Outstanding liability  {money(stored_value.outstanding, currency)}")
    return lines


def format_x_report(
    *,
    shop: str,
    when: str,
    by_method: Sequence[tuple[str, int, int]],
    total_sales: int,
    total_refunds: int,
    tax_net: int,
    opening_float: int,
    cash_sales: int,
    invoice_cash: int,
    top_ups: int,
    cash_refunds: int,
    payouts: int,
    drops: int,
    expected: int,
    invoices_paid: str = "",
    cash_corrections: int = 0,
    corrections: str = "",
    stored_value: StoredValueSummary | None = None,
    parked_count: int = 0,
    trial: bool = False,
    currency: CurrencySpec | str | None = None,
) -> tuple[str, ...]:
    """Format a plain-text non-closing mid-day X-report slip for ReceiptPrinter.print_receipt()."""
    tax_text = f"-{money(abs(tax_net), currency)}" if tax_net < 0 else money(tax_net, currency)
    lines: list[str] = ["TRIAL: not a real close"] if trial else []
    lines += [
        shop,
        "X-REPORT (MID-DAY SNAPSHOT - NOT CLOSED)",
        when,
        "-" * 32,
        "Sales & refunds",
    ]
    if by_method:
        for name, sales, refunds in by_method:
            lines.append(f"{name}  Sales {money(sales, currency)}  Ref {money(refunds, currency)}")
    else:
        lines.append("No sales or refunds")
    lines += [
        f"Total  Sales {money(total_sales, currency)}  Ref {money(total_refunds, currency)}",
        f"Net tax  {tax_text}",
    ]
    if invoices_paid:
        lines.append(f"Invoices paid: {invoices_paid}")
    if corrections:
        lines.append(corrections)
    lines += [
        "-" * 32,
        "Cash drawer",
        f"Opening float  {money(opening_float, currency)}",
        f"Cash sales  {money(cash_sales, currency)}",
    ]
    if invoice_cash:
        lines.append(f"Invoices paid in cash  {money(invoice_cash, currency)}")
    if cash_corrections:
        lines.append(f"Cash corrections  {money(cash_corrections, currency)}")
    lines += [
        f"Float top-ups  {money(top_ups, currency)}",
        f"Cash refunds  {money(cash_refunds, currency)}",
        f"Cash payouts  {money(payouts, currency)}",
        f"Cash drops  {money(drops, currency)}",
        f"Expected in drawer  {money(expected, currency)}",
    ]
    lines += _stored_value_lines(stored_value, currency=currency)
    if parked_count:
        noun = "parked basket" if parked_count == 1 else "parked baskets"
        lines.append(f"{parked_count} {noun} held")
    return tuple(lines)


def format_z_report(
    *,
    shop: str,
    when: str,
    closed_by: str,
    by_method: Sequence[tuple[str, int, int]],
    total_sales: int,
    total_refunds: int,
    opening_float: int,
    cash_sales: int,
    invoice_cash: int,
    top_ups: int,
    cash_refunds: int,
    payouts: int,
    drops: int,
    expected: int,
    counted: int,
    denominations: Mapping[int, int] | None = None,
    invoices_paid: str = "",
    cash_corrections: int = 0,
    corrections: str = "",
    stored_value: StoredValueSummary | None = None,
    parked_count: int = 0,
    trial: bool = False,
    currency: CurrencySpec | str | None = None,
) -> tuple[str, ...]:
    """Format a plain-text Z-report slip for ReceiptPrinter.print_receipt()."""
    diff = counted - expected
    diff_text = money(abs(diff), currency) + (" over" if diff > 0 else " short" if diff < 0 else "")
    lines: list[str] = ["TRIAL: not a real close"] if trial else []
    lines += [
        shop,
        "Z-REPORT  \u00b7  Day close",
        f"{when}  \u00b7  Closed by {closed_by}",
        "-" * 32,
        "Sales & refunds",
    ]
    if by_method:
        for name, sales, refunds in by_method:
            lines.append(f"{name}  Sales {money(sales, currency)}  Ref {money(refunds, currency)}")
    else:
        lines.append("No sales or refunds")
    lines.append(f"Total  Sales {money(total_sales, currency)}  Ref {money(total_refunds, currency)}")
    if invoices_paid:
        lines.append(f"Invoices paid: {invoices_paid}")
    if corrections:
        lines.append(corrections)
    lines += [
        "-" * 32,
        "Cash drawer",
        f"Opening float  {money(opening_float, currency)}",
        f"Cash sales  {money(cash_sales, currency)}",
    ]
    if invoice_cash:
        lines.append(f"Invoices paid in cash  {money(invoice_cash, currency)}")
    if cash_corrections:
        lines.append(f"Cash corrections  {money(cash_corrections, currency)}")
    lines += [
        f"Float top-ups  {money(top_ups, currency)}",
        f"Cash refunds  {money(cash_refunds, currency)}",
        f"Cash payouts  {money(payouts, currency)}",
        f"Cash drops  {money(drops, currency)}",
        f"Expected in drawer  {money(expected, currency)}",
        f"Counted  {money(counted, currency)}",
    ]
    for label, qty, subtotal in denomination_lines(denominations, currency=currency):
        lines.append(f"  {label} x {qty}  {money(subtotal, currency)}")
    lines += [
        f"Difference  {diff_text}",
        f"Next opening float  {money(counted, currency)}",
    ]
    lines += _stored_value_lines(stored_value, currency=currency)
    if parked_count:
        noun = "parked basket" if parked_count == 1 else "parked baskets"
        lines.append(f"{parked_count} {noun} held")
    return tuple(lines)
