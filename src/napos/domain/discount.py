"""Discounts on a whole sale, shared out over its lines before tax."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class Discount:
    label: str
    points: int = 0  # hundredths of a percent, so 10% is 1000
    amount: int = 0  # or a fixed number of cents

    def __post_init__(self) -> None:
        if (self.points > 0) == (self.amount > 0) or not 0 <= self.points <= 10000 or self.amount < 0:
            raise ValueError("a discount is a percentage up to 100 or an amount, above zero")

    def off(self, total: int) -> int:
        """Cents taken off a sale of `total` cents, never more than the sale."""
        if self.points:
            return (total * self.points + 5000) // 10000
        return min(self.amount, total)


CODE = "Code "  # starts the label of a discount that a code allowed
STAFF = "Staff: "  # followed by the clerk's name in the saved discount label
AUTO = "Auto: "  # starts the label of an automatic promotion rule
PERCENT_POINTS = 10000  # a full percentage, in hundredths of a percent
DEFAULT_STAFF_LIMIT = 1000  # 10% on a till with no saved setting


def admin_discount_label(label: str) -> bool:
    return not label.startswith((CODE, STAFF, AUTO))


def code_in(label: str) -> str:
    """The discount code in a label, or nothing when an admin allowed the discount."""
    return label.removeprefix(CODE) if label.startswith(CODE) else ""


def shares(off: int, totals: Sequence[int]) -> list[int]:
    """Split `off` over the lines in proportion to their totals, assigning spare cents by largest remainder."""
    if not off:
        return [0] * len(totals)
    whole = sum(totals)
    if not whole:
        return [0] * len(totals)
    pairs = [divmod(off * total, whole) for total in totals]
    out = [base for base, _ in pairs]
    spare = off - sum(out)
    if spare:
        order = sorted(range(len(totals)), key=lambda i: (-pairs[i][1], i))
        for i in order[:spare]:
            out[i] += 1
    return out
