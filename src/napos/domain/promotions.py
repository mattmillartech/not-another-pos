"""Automatic promotion rules, local schedules, and deterministic best-deal evaluation.

All pricing math uses integer cents and thousandths of units with zero floating-point arithmetic.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING

from .discount import AUTO, PERCENT_POINTS, admin_discount_label, shares
from .money import ONE, money, quantity_text

if TYPE_CHECKING:
    from .sale import Line, Product

RULE_TYPES = ("percent", "amount", "threshold", "bxgy")
TARGET_KINDS = ("all", "category", "product")
MAX_NAME_LENGTH = 48
DAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TIME_RE = re.compile(r"^\d{2}:\d{2}$")


def _valid_date(text: str) -> bool:
    if not text:
        return True
    if not _DATE_RE.match(text):
        return False
    try:
        date.fromisoformat(text)
    except ValueError:
        return False
    return True


def _valid_time(text: str) -> bool:
    if not text:
        return True
    if not _TIME_RE.match(text):
        return False
    hh, mm = int(text[:2]), int(text[3:5])
    return 0 <= hh <= 23 and 0 <= mm <= 59


def _percent_text(points: int) -> str:
    whole, part = divmod(points, 100)
    return f"{whole}.{part:02d}".rstrip("0").rstrip(".") + "%" if part else f"{whole}%"


@dataclass(frozen=True)
class Promotion:
    """One local automatic promotion rule stored in SQLite."""

    id: int = 0
    name: str = ""
    active: bool = True
    rule_type: str = "percent"  # "percent", "amount", "threshold", or "bxgy"
    discount_points: int = 0  # hundredths of a percent (20% = 2000)
    discount_amount: int = 0  # fixed cents off
    target_kind: str = "all"  # "all", "category", or "product"
    target_value: str = ""  # category name or product key; empty for "all"
    min_spend: int = 0  # cents; minimum eligible spend required
    min_qty: int = 0  # thousandths of units; minimum eligible quantity required
    buy_qty: int = 0  # whole units to buy for "bxgy"
    get_qty: int = 0  # whole units rewarded for "bxgy"
    reward_kind: str = ""  # "", "all", "category", or "product" ("" means same as target)
    reward_value: str = ""
    start_date: str = ""  # optional "YYYY-MM-DD"
    end_date: str = ""  # optional "YYYY-MM-DD"
    days: tuple[int, ...] = ()  # 0=Mon .. 6=Sun; empty means all days
    start_time: str = ""  # optional "HH:MM" (24h local time)
    end_time: str = ""  # optional "HH:MM" (24h local time)
    created_at: str = ""

    def __post_init__(self) -> None:
        clean_name = " ".join(self.name.split())
        if not clean_name:
            raise ValueError("A promotion needs a name.")
        if len(clean_name) > MAX_NAME_LENGTH:
            raise ValueError(f"Use {MAX_NAME_LENGTH} characters or fewer for the promotion name.")
        if self.rule_type not in RULE_TYPES:
            raise ValueError(f"Unknown promotion rule type: {self.rule_type!r}")
        if self.target_kind not in TARGET_KINDS:
            raise ValueError(f"Unknown promotion target kind: {self.target_kind!r}")
        if self.target_kind != "all" and not self.target_value.strip():
            raise ValueError("Choose a category or product target.")
        if self.reward_kind and self.reward_kind not in TARGET_KINDS:
            raise ValueError(f"Unknown reward target kind: {self.reward_kind!r}")
        if self.reward_kind in ("category", "product") and not self.reward_value.strip():
            raise ValueError("Choose a reward category or product.")
        if not 0 <= self.discount_points <= PERCENT_POINTS:
            raise ValueError("Discount percentage must be between 0% and 100%.")
        if self.discount_amount < 0:
            raise ValueError("Discount amount cannot be negative.")
        if self.min_spend < 0 or self.min_qty < 0:
            raise ValueError("Minimum threshold cannot be negative.")
        if self.buy_qty < 0 or self.get_qty < 0:
            raise ValueError("Buy and get quantities cannot be negative.")

        if self.rule_type == "percent":
            if self.discount_points <= 0 or self.discount_amount != 0:
                raise ValueError("A percent-off promotion needs a percentage above zero.")
        elif self.rule_type == "amount":
            if self.discount_amount <= 0 or self.discount_points != 0:
                raise ValueError("An amount-off promotion needs an amount above zero.")
        elif self.rule_type == "threshold":
            if (self.discount_points > 0) == (self.discount_amount > 0):
                raise ValueError("A threshold promotion needs either a percentage or a fixed amount.")
            if self.min_spend <= 0 and self.min_qty <= 0:
                raise ValueError("A threshold promotion needs a minimum spend or minimum quantity.")
        elif self.rule_type == "bxgy":
            if self.buy_qty <= 0 or self.get_qty <= 0:
                raise ValueError("Buy X Get Y needs both Buy and Get quantities above zero.")
            if (self.discount_points > 0) == (self.discount_amount > 0):
                raise ValueError("Buy X Get Y needs either a reward percentage or fixed amount off.")

        if not _valid_date(self.start_date) or not _valid_date(self.end_date):
            raise ValueError("Dates must use YYYY-MM-DD format.")
        if self.start_date and self.end_date and self.end_date < self.start_date:
            raise ValueError("End date cannot be before start date.")
        if not _valid_time(self.start_time) or not _valid_time(self.end_time):
            raise ValueError("Times must use HH:MM 24-hour format.")
        if bool(self.start_time) != bool(self.end_time):
            raise ValueError("Set both a start time and an end time, or leave both blank.")
        if self.start_time and self.start_time == self.end_time:
            raise ValueError("Start time and end time cannot be the same.")
        if any(day not in range(7) for day in self.days):
            raise ValueError("Days of week must be between 0 (Mon) and 6 (Sun).")

    @property
    def checkout_label(self) -> str:
        return f"{AUTO}{self.name}"

    @property
    def effective_reward_kind(self) -> str:
        return self.reward_kind or self.target_kind

    @property
    def effective_reward_value(self) -> str:
        return self.reward_value if self.reward_kind else self.target_value

    def is_scheduled_at(self, when: datetime) -> bool:
        """Whether this promotion is active and inside its local date, day, and time window.

        Time windows are half-open ``[start_time, end_time)`` in local till time.
        Overnight windows (``start_time > end_time``, e.g. ``22:00`` to ``02:00``) are
        anchored to the start day: times before ``end_time`` belong to the previous
        calendar day for ``start_date``, ``end_date``, and ``days`` checks.
        """
        if not self.active:
            return False
        anchor_date = when.date()
        if self.start_time and self.end_time:
            hhmm = f"{when.hour:02d}:{when.minute:02d}"
            if self.start_time < self.end_time:
                if not (self.start_time <= hhmm < self.end_time):
                    return False
            elif hhmm < self.end_time:
                # Overnight tail after midnight belongs to the day the window started.
                anchor_date -= timedelta(days=1)
            elif hhmm < self.start_time:
                return False
        day_iso = anchor_date.isoformat()
        if self.start_date and day_iso < self.start_date:
            return False
        if self.end_date and day_iso > self.end_date:
            return False
        return not (self.days and anchor_date.weekday() not in self.days)

    def discount_text(self) -> str:
        if self.discount_points:
            return f"{_percent_text(self.discount_points)} off"
        return f"{money(self.discount_amount)} off"

    def target_text(self, products: Mapping[str, Product] | None = None) -> str:
        return _scope_text(self.target_kind, self.target_value, products)

    def reward_text(self, products: Mapping[str, Product] | None = None) -> str:
        return _scope_text(self.effective_reward_kind, self.effective_reward_value, products)

    def schedule_text(self) -> str:
        parts: list[str] = []
        if self.days and len(set(self.days)) < 7:
            ordered = sorted(set(self.days))
            parts.append(", ".join(DAY_NAMES[d] for d in ordered))
        else:
            parts.append("All days")
        if self.start_time and self.end_time:
            parts.append(f"{self.start_time} to {self.end_time}")
        if self.start_date and self.end_date:
            parts.append(f"{self.start_date} to {self.end_date}")
        elif self.start_date:
            parts.append(f"From {self.start_date}")
        elif self.end_date:
            parts.append(f"Until {self.end_date}")
        return " ".join(parts)

    def summary_text(self, products: Mapping[str, Product] | None = None) -> str:
        if self.rule_type == "bxgy":
            buy_scope = self.target_text(products)
            get_scope = self.reward_text(products)
            reward = "free" if self.discount_points == PERCENT_POINTS else self.discount_text()
            deal = f"Buy {self.buy_qty} {buy_scope}, Get {self.get_qty} {get_scope} {reward}"
        elif self.rule_type == "threshold":
            conds: list[str] = []
            if self.min_spend:
                conds.append(f"{money(self.min_spend)}+")
            if self.min_qty:
                conds.append(f"{quantity_text(self.min_qty)}+ items")
            deal = f"{self.discount_text()} {' & '.join(conds)} \u00b7 {self.target_text(products)}"
        else:
            deal = f"{self.discount_text()} \u00b7 {self.target_text(products)}"
            conds = []
            if self.min_spend:
                conds.append(f"{money(self.min_spend)}+")
            if self.min_qty:
                conds.append(f"{quantity_text(self.min_qty)}+ items")
            if conds:
                deal += f" ({' & '.join(conds)})"
        tail = "Paused" if not self.active else self.schedule_text()
        return f"{deal} \u00b7 {tail}"

    def preview_label(self) -> str:
        if self.discount_points:
            return f"Checkout label: {self.checkout_label} (-{_percent_text(self.discount_points)})"
        return f"Checkout label: {self.checkout_label} (-{money(self.discount_amount)})"


def _scope_text(kind: str, value: str, products: Mapping[str, Product] | None = None) -> str:
    if kind == "all":
        return "All items"
    if kind == "category":
        return value or "Category"
    if products and value in products:
        return products[value].display_name
    return value or "Product"


def next_schedule_boundary(promotions: Sequence[Promotion], when: datetime) -> datetime | None:
    """Return the earliest local datetime strictly after `when` where any active schedule can change."""
    candidates: list[datetime] = []
    next_midnight = (when + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    for promo in promotions:
        if not promo.active:
            continue
        has_date_or_day = bool(promo.start_date or promo.end_date or promo.days)
        if promo.start_time and promo.end_time:
            for hhmm in (promo.start_time, promo.end_time):
                hour, minute = int(hhmm[:2]), int(hhmm[3:])
                for offset in (0, 1):
                    candidate = when.replace(hour=hour, minute=minute, second=0, microsecond=0) + timedelta(days=offset)
                    if candidate > when:
                        candidates.append(candidate)
            if has_date_or_day:
                candidates.append(next_midnight)
        elif has_date_or_day:
            candidates.append(next_midnight)
    return min(candidates) if candidates else None


@dataclass(frozen=True)
class AppliedPromotion:
    """The winning automatic promotion applied to a sale's lines."""

    promotion_id: int
    name: str
    label: str
    discount_cents: int
    line_offs: tuple[int, ...]


def _line_excluded(line: Line) -> bool:
    """Gift cards, admin price overrides, and admin line discounts never receive automatic promotions."""
    if line.is_gift_card:
        return True
    if line.discount_kind == "override":
        return True
    return bool(line.discount_kind and admin_discount_label(line.discount_label))


def _line_matches(line: Line, kind: str, value: str) -> bool:
    if _line_excluded(line) or line.subtotal <= 0:
        return False
    if kind == "all":
        return True
    if line.custom:
        return False
    if kind == "category":
        return line.product.category.casefold() == value.casefold()
    if kind == "product":
        return line.product.key == value
    return False


def _evaluate_standard(lines: Sequence[Line], promo: Promotion) -> list[int]:
    """Evaluate percent, amount, or threshold promotion across matching lines."""
    matching_totals = [
        line.subtotal if _line_matches(line, promo.target_kind, promo.target_value) else 0 for line in lines
    ]
    eligible_spend = sum(matching_totals)
    if eligible_spend <= 0:
        return [0] * len(lines)
    if promo.min_spend > 0 and eligible_spend < promo.min_spend:
        return [0] * len(lines)
    if promo.min_qty > 0:
        eligible_qty = sum(line.quantity for line, sub in zip(lines, matching_totals, strict=True) if sub > 0)
        if eligible_qty < promo.min_qty:
            return [0] * len(lines)
    if promo.discount_points > 0:
        off = (eligible_spend * promo.discount_points + PERCENT_POINTS // 2) // PERCENT_POINTS
    else:
        off = min(promo.discount_amount, eligible_spend)
    if off <= 0:
        return [0] * len(lines)
    return shares(off, matching_totals)


def _line_unit_buckets(line: Line) -> tuple[tuple[int, int], ...]:
    """Represent a line's whole-unit prices as at most two (unit_price, count) buckets.

    Sums exactly to `line.subtotal` using integer division and remainder distribution without
    materializing individual units. Weighed or fractional lines below 1 unit count as 1 unit.
    """
    units = max(1, line.quantity // ONE) if line.product.weighed or line.quantity % ONE != 0 else line.quantity // ONE
    if units <= 0:
        return ()
    base, rem = divmod(line.subtotal, units)
    if rem == 0:
        return ((base, units),)
    return ((base, units - rem), (base + 1, rem))


def _evaluate_bxgy(lines: Sequence[Line], promo: Promotion) -> list[int]:
    """Evaluate a Buy X Get Y promotion across aggregated line buckets.

    Maximizes the number of qualifying bundles while reserving overlapping trigger capacity,
    then discounts the lowest-priced eligible reward units in O(L log L) time.
    """
    reward_kind = promo.effective_reward_kind
    reward_value = promo.effective_reward_value

    trigger_only_units = 0
    reward_only_units = 0
    both_units = 0
    # Each reward bucket: (unit_price, line_index, count, is_both)
    reward_buckets: list[tuple[int, int, int, bool]] = []

    for idx, line in enumerate(lines):
        is_trigger = _line_matches(line, promo.target_kind, promo.target_value)
        is_reward = _line_matches(line, reward_kind, reward_value)
        if not (is_trigger or is_reward):
            continue
        buckets = _line_unit_buckets(line)
        line_units = sum(count for _, count in buckets)
        if line_units <= 0:
            continue
        if is_trigger and is_reward:
            both_units += line_units
            for unit_price, count in buckets:
                reward_buckets.append((unit_price, idx, count, True))
        elif is_trigger:
            trigger_only_units += line_units
        else:
            reward_only_units += line_units
            for unit_price, count in buckets:
                reward_buckets.append((unit_price, idx, count, False))

    buy_qty = promo.buy_qty
    get_qty = promo.get_qty
    bundles = min(
        (trigger_only_units + both_units) // buy_qty,
        (reward_only_units + both_units) // get_qty,
        (trigger_only_units + reward_only_units + both_units) // (buy_qty + get_qty),
    )
    if bundles <= 0:
        return [0] * len(lines)

    rewards_needed = bundles * get_qty
    # Reserve enough overlapping units to satisfy all bundle triggers not covered by trigger-only units.
    reserved_triggers_from_both = max(0, bundles * buy_qty - trigger_only_units)
    both_reward_cap = both_units - reserved_triggers_from_both

    # Discount the lowest-priced eligible reward units first, breaking ties by line order.
    reward_buckets.sort(key=lambda bucket: (bucket[0], bucket[1]))
    offs = [0] * len(lines)

    for unit_price, line_idx, count, is_both in reward_buckets:
        if rewards_needed <= 0:
            break
        if is_both:
            take = min(count, rewards_needed, both_reward_cap)
            both_reward_cap -= take
        else:
            take = min(count, rewards_needed)
        if take <= 0:
            continue
        if promo.discount_points > 0:
            unit_off = (unit_price * promo.discount_points + PERCENT_POINTS // 2) // PERCENT_POINTS
        else:
            unit_off = min(promo.discount_amount, unit_price)
        offs[line_idx] += take * unit_off
        rewards_needed -= take

    # Clamp each line's discount to its subtotal (defensive integer guarantee).
    return [min(off, line.subtotal) for off, line in zip(offs, lines, strict=True)]


def evaluate_promotions(
    lines: Sequence[Line],
    promotions: Sequence[Promotion],
    when: datetime,
) -> AppliedPromotion | None:
    """Select the single active promotion yielding the highest cent savings; break ties by creation order."""
    if not lines or not promotions:
        return None
    best: AppliedPromotion | None = None
    best_order: tuple[int, int] = (0, 0)

    for order_idx, promo in enumerate(promotions):
        if not promo.is_scheduled_at(when):
            continue
        offs = _evaluate_bxgy(lines, promo) if promo.rule_type == "bxgy" else _evaluate_standard(lines, promo)
        total_off = sum(offs)
        if total_off <= 0:
            continue
        order_key = (promo.id if promo.id > 0 else order_idx + 1, order_idx)
        if (
            best is None
            or total_off > best.discount_cents
            or (total_off == best.discount_cents and order_key < best_order)
        ):
            best = AppliedPromotion(
                promotion_id=promo.id,
                name=promo.name,
                label=promo.checkout_label,
                discount_cents=total_off,
                line_offs=tuple(offs),
            )
            best_order = order_key

    return best
