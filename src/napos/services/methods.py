"""Settings > Other payment methods: one visit to the list the owner edits. No Qt."""

from __future__ import annotations

from dataclasses import replace
from typing import Any
from uuid import uuid4

from ..domain.methods import MAX_FACE, OtherMethod
from ..domain.money import money, parse_decimal
from ..domain.payouts import tidy
from .till import Till

ROWS = 8  # methods on one page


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

    @property
    def one(self) -> OtherMethod | None:
        return self.till.others.get(self.picked)

    def turn(self, by: int) -> None:
        self.page = max(0, min(self.page + by, self._pages() - 1))

    def pick(self, key: str) -> None:
        self.picked, self.pricing = key if key in self.till.others else "", False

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
        self.pricing = self.one is not None

    def set_face(self, typed: str) -> None:
        """Make it vouchers worth this much each."""
        if not self.one or not self.pricing:
            return
        try:
            face = parse_decimal(typed, 2)
        except ValueError:
            face = 0
        if not 0 < face <= MAX_FACE:
            raise ValueError(f"Type what one voucher is worth, up to {money(MAX_FACE)}.")
        self.till.put_method(self._without_barred(replace(self.one, face=face)))
        self.pricing = False

    @staticmethod
    def _without_barred(method: OtherMethod) -> OtherMethod:
        """Without the change that its other rules leave no room for."""
        return replace(method, change=False) if method.change_barred else method

    def toggle(self, rule: str) -> None:
        one = self.one
        if one is None:
            return
        if rule == "active":
            changed = replace(one, active=not one.active)
        elif rule == "restricted":
            changed = replace(one, restricted=not one.restricted, same_form=one.same_form or not one.restricted)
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

    def view(self) -> dict[str, Any]:
        every = list(self.till.others.values())
        one = self.one
        marked = sum(self.picked in product.eligible for product in self.till.products.values())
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
                " Mark them one by one under Products."
                if one.restricted
                else "",
            }
            if one
            else {},
        }
