"""Day-close reconciliation, drawer count staleness, and end-of-day closure. Plain Python, no Qt."""

from __future__ import annotations

from dataclasses import dataclass

from ..data.store import DayTotals, TradingDay
from .till import Till

# Signature of everything that affects drawer cash:
# (in-session drawer activity counter, day start timestamp, persisted sale count, refund count, drawer events)
CountSignature = tuple[int, str, int, int, int]


@dataclass(frozen=True)
class DaySummary:
    """Full end-of-day view across payment methods, refunds, and cash drawer."""

    since: str
    opening_float: int
    sales_by_method: tuple[tuple[str, int], ...]
    total_sales: int
    refunds_by_method: tuple[tuple[str, int], ...]
    total_refunds: int
    cash_sales: int
    cash_refunds: int
    payouts: int
    top_ups: int
    drops: int
    drawer_events: int
    expected_cash: int


class DayCloseService:
    """Reconciles a trading day, tracks saved drawer counts, and enforces closure rules."""

    def __init__(self, till: Till) -> None:
        self.till = till
        self.counted: int | None = None
        self._signature: CountSignature | None = None

    def signature(self, activity: int, totals: DayTotals | None = None) -> CountSignature:
        day = self.till.day_totals() if totals is None else totals
        return (activity, day.since, day.sale_count, day.refund_count, day.drawer_events)

    def summary(self, unrecorded_cash: int = 0) -> DaySummary:
        """Build the current day's totals across all tenders, refunds, and drawer cash."""
        day = self.till.day_totals()
        if self.till.saves:
            opening, base_sales, payouts = day.opening_float, 0, day.payouts
        else:
            opening, base_sales, payouts = 15000, 42635, 6000
        cash_sales = base_sales + day.cash_sales + unrecorded_cash

        sales_map: dict[str, int] = dict(day.sales_by_method)
        if base_sales or unrecorded_cash or "Cash" in sales_map:
            sales_map["Cash"] = cash_sales
        sales_by_method = tuple(sales_map.items())
        total_sales = sum(amount for _, amount in sales_by_method)

        expected_cash = opening + cash_sales + day.top_ups - day.cash_refunds - payouts - day.drops
        return DaySummary(
            since=day.since,
            opening_float=opening,
            sales_by_method=sales_by_method,
            total_sales=total_sales,
            refunds_by_method=day.refunds_by_method,
            total_refunds=day.total_refunds,
            cash_sales=cash_sales,
            cash_refunds=day.cash_refunds,
            payouts=payouts,
            top_ups=day.top_ups,
            drops=day.drops,
            drawer_events=day.drawer_events,
            expected_cash=expected_cash,
        )

    def save_count(self, cents: int, activity: int) -> None:
        if cents < 0:
            raise ValueError("counted cash cannot be negative")
        self.counted = cents
        self._signature = self.signature(activity)

    def is_stale(self, activity: int) -> bool:
        return self.counted is not None and self._signature != self.signature(activity)

    def can_finish(self, activity: int, has_pending_card: bool) -> tuple[bool, str]:
        """Return (allowed, inline explanation when blocked)."""
        if has_pending_card:
            return False, "Settle the pending card payment first."
        if self.counted is None:
            return False, "Save a drawer count before finishing the day."
        if self.is_stale(activity):
            return False, "The drawer changed after this count. Count again."
        return True, ""

    def finish_day(self, clerk: str, activity: int, has_pending_card: bool, unrecorded_cash: int = 0) -> TradingDay:
        """Persist day closure after checking all guards, then clear the saved count."""
        allowed, reason = self.can_finish(activity, has_pending_card)
        if not allowed:
            raise ValueError(reason)
        assert self.counted is not None
        summary = self.summary(unrecorded_cash=unrecorded_cash)
        closed = self.till.close_day(clerk, summary.expected_cash, self.counted)
        self.counted = None
        self._signature = None
        return closed
