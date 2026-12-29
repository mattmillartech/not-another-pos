"""Admin > Settings > Promotions: paged rule list and touch editor state."""

from __future__ import annotations

from typing import Any

from ..domain.discount import PERCENT_POINTS
from ..domain.money import ONE, money, parse_decimal, quantity_text
from ..domain.promotions import DAY_NAMES, Promotion
from .till import Till

PER_PAGE = 4
PICKER_PER_PAGE = 6


def _percent_display(points: int) -> str:
    whole, part = divmod(points, 100)
    return f"{whole}.{part:02d}%".rstrip("0").rstrip(".") + "%" if part else f"{whole}%"


def _scope_display(kind: str, value: str, till: Till) -> str:
    if kind == "all":
        return "All items"
    if kind == "category":
        return f"Category: {value}" if value else "Category: (choose)"
    product = till.products.get(value)
    return f"Product: {product.display_name}" if product else (f"Product: {value}" if value else "Product: (choose)")


class PromotionDesk:
    """Editable state for the Admin Promotions screen."""

    def __init__(self, till: Till) -> None:
        self.till = till
        self.page = 0
        self.selected_id: int | None = None
        self.creating = False
        self.subpanel = ""  # "", "keypad", "target", "reward"
        self.keypad_field = ""  # "discount", "min_spend", "min_qty", "buy_qty", "get_qty", "start_time", "end_time"
        self.picker_tab = "category"  # "category" or "product"
        self.picker_page = 0
        self.draft: dict[str, Any] = self._blank_draft()
        if self.till.promotions:
            self.pick(self.till.promotions[0].id)

    def _blank_draft(self) -> dict[str, Any]:
        return {
            "id": 0,
            "name": "New Promotion",
            "active": True,
            "rule_type": "percent",
            "discount_mode": "percent",  # "percent" or "amount"
            "discount_points": 1000,
            "discount_amount": 0,
            "target_kind": "all",
            "target_value": "",
            "min_spend": 0,
            "min_qty": 0,
            "buy_qty": 2,
            "get_qty": 1,
            "reward_kind": "",
            "reward_value": "",
            "days": [],
            "start_time": "",
            "end_time": "",
            "start_date": "",
            "end_date": "",
            "created_at": "",
        }

    def _draft_from(self, promo: Promotion) -> dict[str, Any]:
        mode = "amount" if promo.discount_amount > 0 and promo.discount_points == 0 else "percent"
        return {
            "id": promo.id,
            "name": promo.name,
            "active": promo.active,
            "rule_type": promo.rule_type,
            "discount_mode": mode,
            "discount_points": promo.discount_points,
            "discount_amount": promo.discount_amount,
            "target_kind": promo.target_kind,
            "target_value": promo.target_value,
            "min_spend": promo.min_spend,
            "min_qty": promo.min_qty,
            "buy_qty": promo.buy_qty or 2,
            "get_qty": promo.get_qty or 1,
            "reward_kind": promo.reward_kind,
            "reward_value": promo.reward_value,
            "days": list(promo.days),
            "start_time": promo.start_time,
            "end_time": promo.end_time,
            "start_date": promo.start_date,
            "end_date": promo.end_date,
            "created_at": promo.created_at,
        }

    def _pages(self) -> int:
        return max(1, (len(self.till.promotions) + PER_PAGE - 1) // PER_PAGE)

    def turn(self, delta: int) -> None:
        self.page = max(0, min(self._pages() - 1, self.page + delta))

    def pick(self, promo_id: int) -> None:
        for idx, promo in enumerate(self.till.promotions):
            if promo.id == promo_id:
                self.selected_id = promo.id
                self.creating = False
                self.subpanel = ""
                self.keypad_field = ""
                self.draft = self._draft_from(promo)
                self.page = idx // PER_PAGE
                return

    def start_new(self) -> None:
        self.selected_id = None
        self.creating = True
        self.subpanel = ""
        self.keypad_field = ""
        self.draft = self._blank_draft()

    def cancel(self) -> None:
        self.subpanel = ""
        self.keypad_field = ""
        if self.selected_id is not None:
            self.pick(self.selected_id)
        elif self.till.promotions:
            self.pick(self.till.promotions[0].id)
        else:
            self.creating = False
            self.draft = self._blank_draft()

    def toggle_active(self) -> None:
        self.draft["active"] = not bool(self.draft["active"])

    def set_name(self, name: str) -> None:
        clean = " ".join(name.split())
        if not clean:
            raise ValueError("A promotion needs a name.")
        self.draft["name"] = clean

    def set_rule_type(self, rule_type: str) -> None:
        if rule_type not in ("percent", "amount", "threshold", "bxgy"):
            return
        self.draft["rule_type"] = rule_type
        if rule_type == "percent":
            self.draft["discount_mode"] = "percent"
            if self.draft["discount_points"] <= 0:
                self.draft["discount_points"] = 1000
            self.draft["discount_amount"] = 0
        elif rule_type == "amount":
            self.draft["discount_mode"] = "amount"
            if self.draft["discount_amount"] <= 0:
                self.draft["discount_amount"] = 500
            self.draft["discount_points"] = 0
        elif rule_type == "threshold":
            if self.draft["min_spend"] <= 0 and self.draft["min_qty"] <= 0:
                self.draft["min_spend"] = 2500
            if self.draft["discount_points"] <= 0 and self.draft["discount_amount"] <= 0:
                self.draft["discount_mode"] = "amount"
                self.draft["discount_amount"] = 500
        elif rule_type == "bxgy":
            if self.draft["buy_qty"] <= 0:
                self.draft["buy_qty"] = 2
            if self.draft["get_qty"] <= 0:
                self.draft["get_qty"] = 1
            if self.draft["discount_points"] <= 0 and self.draft["discount_amount"] <= 0:
                self.draft["discount_mode"] = "percent"
                self.draft["discount_points"] = 5000

    def toggle_discount_mode(self) -> None:
        if self.draft["rule_type"] not in ("threshold", "bxgy"):
            return
        if self.draft["discount_mode"] == "percent":
            self.draft["discount_mode"] = "amount"
            self.draft["discount_points"] = 0
            if self.draft["discount_amount"] <= 0:
                self.draft["discount_amount"] = 500
        else:
            self.draft["discount_mode"] = "percent"
            self.draft["discount_amount"] = 0
            if self.draft["discount_points"] <= 0:
                self.draft["discount_points"] = 2000

    def toggle_day(self, day: int) -> None:
        if day not in range(7):
            return
        days = set(self.draft["days"])
        if day in days:
            days.remove(day)
        else:
            days.add(day)
        self.draft["days"] = sorted(days)

    def open_keypad(self, field: str) -> None:
        self.subpanel = "keypad"
        self.keypad_field = field

    def close_subpanel(self) -> None:
        self.subpanel = ""
        self.keypad_field = ""

    def apply_keypad(self, entry: str) -> None:
        field = self.keypad_field
        if field in ("start_time", "end_time"):
            digits = "".join(c for c in entry if c.isdigit())
            if not digits:
                self.draft[field] = ""
            else:
                padded = digits.zfill(4)
                if len(padded) != 4:
                    raise ValueError("Enter time as 4 digits, such as 1500 for 15:00.")
                hh, mm = int(padded[:2]), int(padded[2:])
                if not (0 <= hh <= 23 and 0 <= mm <= 59):
                    raise ValueError("Enter a valid 24-hour time (0000 to 2359).")
                self.draft[field] = f"{hh:02d}:{mm:02d}"
        elif field == "discount":
            if self.draft["discount_mode"] == "percent":
                points = parse_decimal(entry, 2)
                if not 0 < points <= PERCENT_POINTS:
                    raise ValueError("Enter a percentage between 0.01 and 100.")
                self.draft["discount_points"] = points
                self.draft["discount_amount"] = 0
            else:
                cents = parse_decimal(entry, 2)
                if cents <= 0:
                    raise ValueError("Enter an amount above zero.")
                self.draft["discount_amount"] = cents
                self.draft["discount_points"] = 0
        elif field == "min_spend":
            cents = parse_decimal(entry, 2) if entry else 0
            if cents < 0:
                raise ValueError("Minimum spend cannot be negative.")
            self.draft["min_spend"] = cents
        elif field == "min_qty":
            whole = parse_decimal(entry, 0) if entry else 0
            if whole < 0:
                raise ValueError("Minimum quantity cannot be negative.")
            self.draft["min_qty"] = whole * ONE
        elif field == "buy_qty":
            whole = parse_decimal(entry, 0)
            if whole <= 0:
                raise ValueError("Buy quantity must be at least 1.")
            self.draft["buy_qty"] = whole
        elif field == "get_qty":
            whole = parse_decimal(entry, 0)
            if whole <= 0:
                raise ValueError("Get quantity must be at least 1.")
            self.draft["get_qty"] = whole
        self.subpanel = ""
        self.keypad_field = ""

    def clear_keypad_field(self) -> None:
        field = self.keypad_field
        if field in ("start_time", "end_time"):
            self.draft["start_time"] = ""
            self.draft["end_time"] = ""
        elif field == "min_spend":
            self.draft["min_spend"] = 0
        elif field == "min_qty":
            self.draft["min_qty"] = 0
        self.subpanel = ""
        self.keypad_field = ""

    def set_dates(self, start_date: str, end_date: str) -> None:
        self.draft["start_date"] = start_date.strip()
        self.draft["end_date"] = end_date.strip()

    def open_picker(self, which: str) -> None:
        self.subpanel = which  # "target" or "reward"
        self.picker_tab = "category"
        self.picker_page = 0

    def set_picker_tab(self, tab: str) -> None:
        if tab in ("category", "product"):
            self.picker_tab = tab
            self.picker_page = 0

    def turn_picker(self, delta: int) -> None:
        total = len(self._picker_items())
        pages = max(1, (total + PICKER_PER_PAGE - 1) // PICKER_PER_PAGE)
        self.picker_page = max(0, min(pages - 1, self.picker_page + delta))

    def choose_scope(self, kind: str, value: str) -> None:
        if self.subpanel == "reward":
            self.draft["reward_kind"] = kind
            self.draft["reward_value"] = value
        else:
            self.draft["target_kind"] = kind
            self.draft["target_value"] = value
        self.subpanel = ""

    def _picker_items(self) -> list[dict[str, str]]:
        if self.picker_tab == "category":
            cats = sorted(
                {p.category for p in self.till.products.values() if p.category and not p.hidden}, key=str.casefold
            )
            return [{"kind": "category", "value": c, "label": c} for c in cats]
        prods = sorted(
            (p for p in self.till.products.values() if not p.hidden), key=lambda p: p.display_name.casefold()
        )
        return [{"kind": "product", "value": p.key, "label": p.display_name} for p in prods]

    def build_promotion(self) -> Promotion:
        d = self.draft
        rule_type = str(d["rule_type"])
        use_pct = d["discount_mode"] == "percent"
        points = int(d["discount_points"]) if use_pct else 0
        amount = int(d["discount_amount"]) if not use_pct else 0
        return Promotion(
            id=int(d["id"]),
            name=str(d["name"]),
            active=bool(d["active"]),
            rule_type=rule_type,
            discount_points=points,
            discount_amount=amount,
            target_kind=str(d["target_kind"]),
            target_value=str(d["target_value"]),
            min_spend=int(d["min_spend"]) if rule_type in ("threshold", "percent", "amount") else 0,
            min_qty=int(d["min_qty"]) if rule_type in ("threshold", "percent", "amount") else 0,
            buy_qty=int(d["buy_qty"]) if rule_type == "bxgy" else 0,
            get_qty=int(d["get_qty"]) if rule_type == "bxgy" else 0,
            reward_kind=str(d["reward_kind"]) if rule_type == "bxgy" else "",
            reward_value=str(d["reward_value"]) if rule_type == "bxgy" else "",
            start_date=str(d["start_date"]),
            end_date=str(d["end_date"]),
            days=tuple(sorted({int(x) for x in d["days"]})),
            start_time=str(d["start_time"]),
            end_time=str(d["end_time"]),
            created_at=str(d["created_at"]),
        )

    def save(self) -> Promotion:
        promo = self.build_promotion()
        saved = self.till.save_promotion(promo)
        self.pick(saved.id)
        return saved

    def delete(self) -> None:
        if self.selected_id is None:
            return
        promo_id = self.selected_id
        self.till.delete_promotion(promo_id)
        self.selected_id = None
        self.creating = False
        self.subpanel = ""
        self.page = min(self.page, self._pages() - 1)
        if self.till.promotions:
            first_on_page = min(self.page * PER_PAGE, len(self.till.promotions) - 1)
            self.pick(self.till.promotions[first_on_page].id)
        else:
            self.draft = self._blank_draft()

    def _preview_text(self) -> str:
        try:
            return self.build_promotion().preview_label()
        except ValueError:
            name = " ".join(str(self.draft["name"]).split()) or "Promotion"
            return f"Checkout label: Auto: {name}"

    def _dates_text(self) -> str:
        start = str(self.draft["start_date"])
        end = str(self.draft["end_date"])
        if start and end:
            return f"Dates: {start} to {end}"
        if start:
            return f"Dates: From {start}"
        if end:
            return f"Dates: Until {end}"
        return "Dates: Always active"

    def _keypad_title(self) -> str:
        titles = {
            "discount": "Discount percentage (%)"
            if self.draft["discount_mode"] == "percent"
            else "Discount amount ($)",
            "min_spend": "Minimum spend ($)",
            "min_qty": "Minimum items",
            "buy_qty": "Buy quantity",
            "get_qty": "Get quantity",
            "start_time": "Start time (HHMM, 24h)",
            "end_time": "End time (HHMM, 24h)",
        }
        return titles.get(self.keypad_field, "Enter value")

    def view(self) -> dict[str, Any]:
        promos = self.till.promotions
        pages = self._pages()
        self.page = max(0, min(pages - 1, self.page))
        start = self.page * PER_PAGE
        shown = promos[start : start + PER_PAGE]
        rows = [
            {
                "id": p.id,
                "name": p.name,
                "summary": p.summary_text(self.till.products),
                "active": p.active,
                "status": "Active" if p.active else "Paused",
                "selected": not self.creating and self.selected_id == p.id,
            }
            for p in shown
        ]
        d = self.draft
        has_editor = self.creating or self.selected_id is not None
        discount_display = (
            _percent_display(int(d["discount_points"]))
            if d["discount_mode"] == "percent"
            else money(int(d["discount_amount"]))
        )
        reward_kind = str(d["reward_kind"]) or str(d["target_kind"])
        reward_value = str(d["reward_value"]) if d["reward_kind"] else str(d["target_value"])
        picker_all = self._picker_items() if self.subpanel in ("target", "reward") else []
        picker_pages = max(1, (len(picker_all) + PICKER_PER_PAGE - 1) // PICKER_PER_PAGE)
        self.picker_page = max(0, min(picker_pages - 1, self.picker_page))
        p_start = self.picker_page * PICKER_PER_PAGE
        days_set = set(d["days"])
        return {
            "rows": rows,
            "count": len(promos),
            "page": self.page,
            "pages": pages,
            "hasEditor": has_editor,
            "creating": self.creating,
            "canDelete": not self.creating and self.selected_id is not None,
            "subpanel": self.subpanel,
            "keypadField": self.keypad_field,
            "keypadTitle": self._keypad_title(),
            "keypadDecimal": self.keypad_field in ("discount", "min_spend"),
            "keypadClearable": self.keypad_field in ("start_time", "end_time", "min_spend", "min_qty"),
            "pickerTab": self.picker_tab,
            "pickerRows": picker_all[p_start : p_start + PICKER_PER_PAGE],
            "pickerPage": self.picker_page,
            "pickerPages": picker_pages,
            "editTitle": ("New: " if self.creating else "Edit: ") + str(d["name"]),
            "name": str(d["name"]),
            "active": bool(d["active"]),
            "ruleType": str(d["rule_type"]),
            "discountMode": str(d["discount_mode"]),
            "discountDisplay": discount_display,
            "targetDisplay": _scope_display(str(d["target_kind"]), str(d["target_value"]), self.till),
            "rewardDisplay": _scope_display(reward_kind, reward_value, self.till),
            "minSpendDisplay": money(int(d["min_spend"])) if int(d["min_spend"]) else "None",
            "minQtyDisplay": quantity_text(int(d["min_qty"])) if int(d["min_qty"]) else "None",
            "buyQtyDisplay": str(int(d["buy_qty"])),
            "getQtyDisplay": str(int(d["get_qty"])),
            "days": [{"day": i, "label": DAY_NAMES[i], "on": i in days_set} for i in range(7)],
            "startTimeDisplay": f"Start: {d['start_time']}" if d["start_time"] else "Start: Any",
            "endTimeDisplay": f"End: {d['end_time']}" if d["end_time"] else "End: Any",
            "datesDisplay": self._dates_text(),
            "previewLabel": self._preview_text(),
        }
