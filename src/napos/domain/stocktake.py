"""Stocktake session domain types and pure variance calculations."""

from __future__ import annotations

from dataclasses import dataclass

from .money import line_total, money, quantity_text

SCOPE_ALL = "all"
SCOPE_CATEGORY = "category"
SCOPE_SUPPLIER = "supplier"
SCOPE_KINDS = (SCOPE_ALL, SCOPE_CATEGORY, SCOPE_SUPPLIER)

STATUS_DRAFT = "draft"
STATUS_COMMITTED = "committed"


@dataclass(frozen=True)
class StocktakeLine:
    """One counted product inside a stocktake session."""

    session_id: int
    product_key: str
    product_name: str
    category: str
    supplier: str
    weighed: bool
    unit: str
    decimals: bool
    snapshot_qty: int
    counted_qty: int | None
    unit_cost: int | None
    committed_expected_qty: int | None = None
    variance_qty: int | None = None
    cost_impact: int | None = None
    movement_id: int | None = None

    @property
    def counted(self) -> bool:
        return self.counted_qty is not None


@dataclass(frozen=True)
class StocktakeSession:
    """A full stocktake session with all of its lines."""

    id: int
    status: str
    scope_kind: str
    scope_value: str
    created_at: str
    updated_at: str
    committed_at: str
    started_by: str
    committed_by: str
    reason: str
    note: str
    lines: tuple[StocktakeLine, ...] = ()

    @property
    def scope_label(self) -> str:
        return scope_label(self.scope_kind, self.scope_value)


@dataclass(frozen=True)
class StocktakeSummary:
    """Summary row for an active draft or completed stocktake session."""

    id: int
    status: str
    scope_kind: str
    scope_value: str
    created_at: str
    updated_at: str
    committed_at: str
    started_by: str
    committed_by: str
    reason: str
    total_lines: int
    counted_lines: int
    changed_lines: int
    net_cost_impact: int
    missing_cost_lines: int = 0

    @property
    def scope_label(self) -> str:
        return scope_label(self.scope_kind, self.scope_value)


@dataclass(frozen=True)
class StocktakeCommitResult:
    """What committing a stocktake session changed."""

    session_id: int
    counted_lines: int
    adjusted_lines: int
    drifted_lines: int
    net_cost_impact: int
    affected_keys: tuple[str, ...]


def scope_label(scope_kind: str, scope_value: str) -> str:
    """Human-readable label for a stocktake scope."""
    if scope_kind == SCOPE_CATEGORY and scope_value:
        return scope_value
    if scope_kind == SCOPE_SUPPLIER and scope_value:
        return f"Supplier: {scope_value}"
    return "All counted products"


def signed_cost_impact(unit_cost: int | None, variance_qty: int) -> int | None:
    """Signed cost variance in cents for a quantity delta in thousandths."""
    if unit_cost is None:
        return None
    if variance_qty == 0:
        return 0
    cents = line_total(unit_cost, abs(variance_qty))
    return -cents if variance_qty < 0 else cents


def format_qty(qty: int, unit: str = "") -> str:
    """Format a quantity in thousandths with optional unit."""
    text = quantity_text(qty)
    return f"{text} {unit}" if unit else text


def format_signed_qty(qty: int, unit: str = "") -> str:
    """Format a signed variance quantity with explicit + or - when non-zero."""
    if qty == 0:
        return f"0 {unit}".strip()
    prefix = "+" if qty > 0 else ""
    text = f"{prefix}{quantity_text(qty)}"
    return f"{text} {unit}" if unit else text


def format_signed_money(cents: int) -> str:
    """Format a signed dollar amount with explicit + or - when non-zero."""
    if cents > 0:
        return f"+{money(cents)}"
    return money(cents)
