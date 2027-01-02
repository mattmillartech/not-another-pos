"""Settings > Other payment methods: one visit to the list the owner edits. No Qt."""

from __future__ import annotations

from dataclasses import replace
from typing import Any
from uuid import uuid4

from ..domain.methods import MAX_FACE, OtherMethod
from ..domain.money import active_currency, money, parse_decimal
from ..domain.payouts import tidy
from ..domain.reports import NO_CATEGORY
from .till import Till

ROWS = 8  # methods on one page
MARK_PRODUCTS = 5  # individual products on one page of the inline marking panel
MARK_CATEGORIES = 4  # category buttons on one page of the inline marking panel


def about(method: OtherMethod) -> str:
    """Its rules in a few words, for the list."""
    parts = [f"{money(method.face)} each" if method.face else "any amount"]
    if method.restricted:
        parts.append("marked products")
    if method.change:
        parts.append("gives change")
    return ", ".join(parts)


class MethodDesk:
    """What is picked and typed on the screen. Every change is saved at once, and touches no past sale."""

    def __init__(self, till: Till) -> None:
        self.till = till
        self.page = 0
        self.picked = ""
        self.pricing = False  # the value of one voucher is being typed
        self.marking = False  # products for this restricted method are being marked inline
        self.mark_page = 0
        self.cat_page = 0

    @property
    def one(self) -> OtherMethod | None:
        return self.till.others.get(self.picked)

    def turn(self, by: int) -> None:
        self.page = max(0, min(self.page + by, self._pages() - 1))

    def pick(self, key: str) -> None:
        self.picked = key if key in self.till.others else ""
        self.pricing, self.marking, self.mark_page, self.cat_page = False, False, 0, 0

    def add(self, name: str) -> None:
        """Add one, switched off until the owner has gone over its rules."""
        method = OtherMethod(f"other-{uuid4().hex[:8]}", tidy(name), active=False)
        self.till.put_method(method)
        self.pick(method.key)
        self.page = self._pages() - 1

    def rename(self, name: str) -> None:
        if self.one:
            self.till.put_method(replace(self.one, name=tidy(name)))

    def any_amount(self) -> None:
        if self.one:
            self.till.put_method(replace(self.one, face=0))
            self.pricing = False

    def type_face(self) -> None:
        if self.one is not None:
            self.pricing, self.marking = True, False

    def set_face(self, typed: str) -> None:
        """Make it vouchers worth this much each."""
        if not self.one or not self.pricing:
            return
        try:
            face = parse_decimal(typed, active_currency().decimals)
        except ValueError:
            face = 0
        if not 0 < face <= MAX_FACE:
            raise ValueError(f"Type what one voucher is worth, up to {money(MAX_FACE)}.")
        self.till.put_method(self._without_barred(replace(self.one, face=face)))
        self.pricing = False

    def open_marking(self) -> None:
        if self.one is not None and self.one.restricted:
            self.marking, self.pricing, self.mark_page, self.cat_page = True, False, 0, 0

    def close_marking(self) -> None:
        self.marking = False

    def turn_products(self, by: int) -> None:
        if self.marking:
            self.mark_page = max(0, min(self.mark_page + by, self._mark_pages() - 1))

    def turn_categories(self, by: int) -> None:
        if self.marking:
            self.cat_page = max(0, min(self.cat_page + by, self._cat_pages() - 1))

    def toggle_category(self, category: str) -> None:
        """Mark all products in a category, or clear all of them when every one is already marked."""
        one = self.one
        if one is None or not one.restricted:
            return
        items = [p for p in self.till.products.values() if (p.category or NO_CATEGORY) == category]
        if not items:
            return
        all_marked = all(one.key in p.eligible for p in items)
        self.till.set_eligible([p.key for p in items], one.key, not all_marked)

    def toggle_product(self, key: str) -> None:
        """Mark or unmark one product for the selected restricted method."""
        one = self.one
        product = self.till.products.get(key)
        if one is None or not one.restricted or product is None:
            return
        self.till.set_eligible([key], one.key, one.key not in product.eligible)

    @staticmethod
    def _without_barred(method: OtherMethod) -> OtherMethod:
        """Without the change that its other rules leave no room for."""
        return replace(method, change=False) if method.change_barred else method

    def _marked_count(self, key: str) -> int:
        return sum(key in product.eligible for product in self.till.products.values())

    def toggle(self, rule: str) -> None:
        one = self.one
        if one is None:
            return
        if rule == "active":
            if not one.active and one.restricted and self._marked_count(one.key) == 0:
                raise ValueError("Mark at least one product before using it. Tap Mark products.")
            changed = replace(one, active=not one.active)
        elif rule == "restricted":
            becoming_restricted = not one.restricted
            active = one.active and (not becoming_restricted or self._marked_count(one.key) > 0)
            changed = replace(
                one,
                restricted=becoming_restricted,
                same_form=one.same_form or becoming_restricted,
                active=active,
            )
            if not becoming_restricted:
                self.marking = False
        elif rule == "same_form":
            if one.form_fixed:
                raise ValueError(one.form_fixed)
            changed = replace(one, same_form=not one.same_form)
        elif rule == "change":
            if one.change_barred:
                raise ValueError(one.change_barred)
            changed = replace(one, change=not one.change)
        else:
            raise ValueError(rule)
        self.till.put_method(self._without_barred(changed))

    def _pages(self) -> int:
        return max((len(self.till.others) - 1) // ROWS + 1, 1)

    def _categories(self) -> list[str]:
        return list(dict.fromkeys(p.category or NO_CATEGORY for p in self.till.products.values()))

    def _mark_pages(self) -> int:
        return max((len(self.till.products) - 1) // MARK_PRODUCTS + 1, 1)

    def _cat_pages(self) -> int:
        return max((len(self._categories()) - 1) // MARK_CATEGORIES + 1, 1)

    def view(self) -> dict[str, Any]:
        every = list(self.till.others.values())
        one = self.one
        marked = self._marked_count(self.picked)
        categories = self._categories()
        cat_pages = self._cat_pages()
        cat_page = min(self.cat_page, cat_pages - 1)
        products = list(self.till.products.values())
        mark_pages = self._mark_pages()
        mark_page = min(self.mark_page, mark_pages - 1)
        marking = self.marking and one is not None and one.restricted
        cat_rows = []
        if marking and one is not None:
            for name in categories[cat_page * MARK_CATEGORIES : (cat_page + 1) * MARK_CATEGORIES]:
                items = [p for p in products if (p.category or NO_CATEGORY) == name]
                count = sum(one.key in p.eligible for p in items)
                cat_rows.append(
                    {"name": name, "marked": count, "total": len(items), "all": bool(items) and count == len(items)}
                )
        prod_rows = (
            [
                {"key": p.key, "name": p.display_name, "on": one.key in p.eligible}
                for p in products[mark_page * MARK_PRODUCTS : (mark_page + 1) * MARK_PRODUCTS]
            ]
            if marking and one is not None
            else []
        )
        return {
            "rows": [
                {
                    "key": method.key,
                    "name": method.name,
                    "detail": about(method) + ("" if method.active else "   (off)"),
                    "on": method.key == self.picked,
                }
                for method in every[self.page * ROWS : (self.page + 1) * ROWS]
            ],
            "page": self.page,
            "pages": self._pages(),
            "pricing": self.pricing,
            "marking": marking,
            "markCategories": cat_rows,
            "catPage": cat_page,
            "catPages": cat_pages,
            "markProducts": prod_rows,
            "markPage": mark_page,
            "markPages": mark_pages,
            "key": self.picked,
            "one": {
                "name": one.name,
                "face": money(one.face) if one.face else "",
                "restricted": one.restricted,
                "sameForm": one.same_form,
                "formFixed": one.form_fixed,
                "change": one.change,
                "changeBarred": one.change_barred,
                "active": one.active,
                "marked": f"{marked} {'product is' if marked == 1 else 'products are'} marked for it."
                if one.restricted
                else "",
            }
            if one
            else {},
        }
