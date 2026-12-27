"""Counting the drawer and closing the day."""

from __future__ import annotations

from dataclasses import dataclass

from ..data.store import DayClose, DayTotals
from ..domain.refunds import CASH
from .till import Till

# The demo opens in the middle of a made-up day.
DEMO_FLOAT, DEMO_SALES, DEMO_PAYOUTS = 15000, 42635, 6000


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
        return sum(amount for _, amount in self.sales_by_method)

    @property
    def total_refunds(self) -> int:
        return sum(amount for _, amount in self.totals.refunds_by_method)

    @property
    def expected(self) -> int:
        day = self.totals
        came = self.cash_sales + day.invoice_cash + day.top_ups
        return self.opening_float + came - day.cash_refunds - self.payouts - day.drops


class DayCloseService:
    """The drawer count for the day that is open, and whether it still holds.

    `activity` goes up with every change to the drawer, so a count made before one is stale.
    """

    def __init__(self, till: Till) -> None:
        self.till = till
        self.counted: int | None = None
        self._counted_at: tuple[int, str] = (0, "")

    def summary(self, unsaved_cash: int = 0) -> DaySummary:
        """The day so far. `unsaved_cash` is in the drawer for a sale that is not finished."""
        day = self.till.day_totals()
        made_up = not self.till.saves and not day.since
        opening, sales, payouts = (DEMO_FLOAT, DEMO_SALES, DEMO_PAYOUTS) if made_up else (day.opening_float, 0, 0)
        cash = sales + day.cash_sales + unsaved_cash
        others = tuple((method, amount) for method, amount in day.sales_by_method if method != CASH)
        return DaySummary(day, opening, ((CASH, cash), *others) if cash else others, cash, payouts + day.payouts)

    def _now(self, activity: int) -> tuple[int, str]:
        return activity, self.till.day_totals().since

    def save_count(self, cents: int, activity: int) -> None:
        self.counted, self._counted_at = cents, self._now(activity)

    def is_stale(self, activity: int) -> bool:
        return self.counted is not None and self._counted_at != self._now(activity)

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
        if problem or self.counted is None:
            raise ValueError(problem)
        summary = self.summary()
        closed = self.till.close_day(admin, summary.totals, summary.expected, self.counted)
        self.counted = None
        return closed
