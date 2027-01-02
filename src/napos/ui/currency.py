"""Shared currency presentation and input helpers for Controller and its sub-controllers."""

from __future__ import annotations

from typing import Any

from ..domain.money import (
    CURRENCIES,
    active_currency,
    currency_spec,
    denomination_text,
    format_entry,
    money,
    parse_decimal,
)
from .state import SellPanel

__all__ = [
    "active_currency",
    "bulk_price_currency_fields",
    "currency_picker_view",
    "currency_summary",
    "currency_view",
    "entry_places",
    "format_entry",
    "parse_pack_price",
    "parse_typed_decimal",
    "quick_cash_entry",
]


def currency_summary(code: str) -> str:
    """Return the one-line summary shown on Setup and Shop screens."""
    spec = currency_spec(code)
    decimals = "0 decimals" if spec.decimals == 0 else f"{spec.decimals} decimals"
    return f"{spec.code} ({spec.symbol}) \u00b7 {spec.name} \u00b7 {decimals}"


def currency_picker_view(
    selected_code: str,
    page: int,
    *,
    is_open: bool,
    locked: bool,
    all_blocked: bool = False,
    lock_note: str = "",
) -> dict[str, Any]:
    """Build the paged currency preset picker view dict."""
    if not is_open:
        return {"open": False}
    current_spec = currency_spec(selected_code)
    per_page = 6
    specs = list(CURRENCIES.values())
    pages = max((len(specs) - 1) // per_page + 1, 1)
    clamped_page = max(0, min(page, pages - 1))
    choices = []
    for spec in specs[clamped_page * per_page : (clamped_page + 1) * per_page]:
        is_current = spec.code == current_spec.code
        blocked = (not is_current) and (all_blocked or (locked and spec.decimals != current_spec.decimals))
        decimals = "0 decimals" if spec.decimals == 0 else f"{spec.decimals} decimals"
        choices.append(
            {
                "code": spec.code,
                "label": f"{spec.code} ({spec.symbol})",
                "note": f"{spec.name} \u00b7 {decimals}",
                "on": is_current,
                "enabled": not blocked,
            }
        )
    resolved_note = lock_note or (
        "Switching between 0-decimal and 2-decimal currencies is locked after products or monetary records exist. "
        "You can still switch currencies with the same decimal places, or start a new till database."
        if locked
        else ""
    )
    return {
        "open": True,
        "choices": choices,
        "page": clamped_page,
        "pages": pages,
        "locked": locked or all_blocked,
        "lockNote": resolved_note,
    }


def currency_view(entry: str) -> dict[str, Any]:
    """Build the active currency view dict bound by QML screens."""
    spec = active_currency()
    return {
        "code": spec.code,
        "name": spec.name,
        "symbol": spec.symbol,
        "placement": spec.placement,
        "space": spec.space,
        "decimals": spec.decimals,
        "allowDecimal": spec.decimals > 0,
        "zero": money(0, spec),
        "entry": format_entry(entry, spec),
        "quickCash": [{"amount": amount, "label": denomination_text(amount, spec)} for amount in spec.quick_cash],
        "giftCardQuick": [
            {"amount": amount, "label": denomination_text(amount, spec)} for amount in spec.gift_card_quick
        ],
    }


def parse_typed_decimal(entry: str, places: int) -> int | None:
    """Parse a keypad entry string at the requested decimal precision, or return None."""
    try:
        return parse_decimal(entry, places)
    except ValueError:
        return None


def entry_places(controller: Any) -> int:
    """Return allowed decimal places for a non-quantity keypad entry (2 for percents, else active currency)."""
    is_percent = controller._drawer_action is None and (
        (controller._screen == "tax" and controller._rate is not None)
        or (controller._screen == "staff" and controller._editing_staff_limit)
        or (controller._screen == "settings" and bool(controller._new_code) and not controller._by_amount)
        or (
            controller._screen == "sell"
            and controller._sell_panel == SellPanel.DISCOUNT
            and (
                not controller._approver
                or (
                    controller._discount_kind == "percent"
                    if controller._discount_line is not None
                    else not controller._by_amount
                )
            )
        )
    )
    return 2 if is_percent else active_currency().decimals


def parse_pack_price(text: str) -> int:
    """Parse a pack price string at the active currency's decimal precision, returning 0 on error."""
    try:
        return parse_decimal(text, active_currency().decimals)
    except ValueError:
        return 0


def quick_cash_entry(value: int) -> str:
    """Format a minor-unit amount as a keypad entry string for the active currency."""
    return str(value) if active_currency().decimals == 0 else f"{value // 100}.{value % 100:02d}"


def bulk_price_currency_fields(bulk_price_mode: str) -> dict[str, Any]:
    """Return currency-matched bulk price labels, step values, and rounding hints."""
    spec = active_currency()
    fixed_small = 10 if spec.decimals == 0 else 25
    fixed_big = 100
    is_percent = bulk_price_mode == "percent"
    return {
        "bulkPriceFixedLabel": f"Fixed {spec.symbol}",
        "bulkPricePrompt": f"Choose Percent % or Fixed {spec.symbol} to adjust prices",
        "bulkPriceStepBigDown": -5 if is_percent else -fixed_big,
        "bulkPriceStepSmallDown": -1 if is_percent else -fixed_small,
        "bulkPriceStepSmallUp": 1 if is_percent else fixed_small,
        "bulkPriceStepBigUp": 5 if is_percent else fixed_big,
        "bulkPriceStepBigDownLabel": "-5%" if is_percent else f"-{money(fixed_big, spec)}",
        "bulkPriceStepSmallDownLabel": "-1%" if is_percent else f"-{money(fixed_small, spec)}",
        "bulkPriceStepSmallUpLabel": "+1%" if is_percent else f"+{money(fixed_small, spec)}",
        "bulkPriceStepBigUpLabel": "+5%" if is_percent else f"+{money(fixed_big, spec)}",
        "bulkPriceHint": f"Prices round to nearest {money(1, spec)} and stay above {money(0, spec)}",
    }
