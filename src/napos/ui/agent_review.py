"""Prepare the selected proposal's display without exposing any raw agent image."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from ..agent.protocol import Proposal
from ..domain.money import money
from ..domain.sale import Product
from ..services.agent import AgentDesk
from .pictures import decode_picture, picture_source


@dataclass
class AgentReview:
    desk: AgentDesk
    selected: str = ""
    _preview: tuple[Proposal, str, str] | None = None
    _ticket: str = ""
    _after: Product | None = None
    _problem: str = ""

    def current(self) -> Proposal | None:
        proposals = self.desk.proposals
        item = proposals.get(self.selected) or next(iter(proposals.values()), None)
        self.selected = item.id if item else ""
        return item

    def _identity(self, item: Proposal) -> tuple[Proposal, str, str]:
        return item, self.desk.till.catalog_revisions.get(item.product_key, ""), self.desk.request

    def reviewed(self, ticket: str) -> Proposal | None:
        item = self.current()
        if item is not None and ticket == self._ticket and self._identity(item) == self._preview:
            return item
        return None

    def turn(self, step: int) -> None:
        ids = list(self.desk.proposals)
        current = self.current()
        if current is not None:
            index = max(0, min(len(ids) - 1, ids.index(current.id) + step))
            self.selected = ids[index]

    def view(self) -> dict[str, Any]:
        proposals = self.desk.proposals
        item = self.current()
        view: dict[str, Any] = {
            "enabled": bool(self.desk.epoch),
            "missing": len(self.desk.missing()),
            "request": bool(self.desk.request),
            "count": len(proposals),
            "pictures": sum(p.kind == "picture" for p in proposals.values()),
            "page": list(proposals).index(item.id) if item else 0,
            "item": {},
        }
        if item is None:
            self._preview = None
            self._ticket = ""
            self._after = None
            return view
        current = self.desk.till.products.get(item.product_key)
        preview = self._identity(item)
        changed = preview != self._preview
        if changed:
            self._ticket = uuid4().hex
            self._preview = preview
        if changed or item.kind != "picture":
            self._after, self._problem = None, ""
            try:
                self._after = self.desk.prepare(item, decode_picture)
            except ValueError as error:
                self._problem = str(error)
        after = self._after
        details: list[str] = []
        if current is not None and after is not None and item.kind == "change":
            old, new = _product_fields(current), _product_fields(after)
            details = [f"{label}: {old[label]} → {new[label]}" for label in old if old[label] != new[label]]
            if not details:
                details = ["The proposed values already match the product."]
        if item.kind == "product" and after is not None:
            details = [f"{label}: {value}" for label, value in _product_fields(after).items()]
        view["item"] = {
            "id": item.id,
            "ticket": self._ticket,
            "name": current.display_name if current else str(item.fields.get("name", "Product unavailable")),
            "kind": {"picture": "Picture proposal", "change": "Product change", "product": "New product"}[item.kind],
            "picture": item.kind == "picture",
            "current": picture_source(self.desk.till.picture(current.key))
            if current and item.kind == "picture"
            else "",
            "proposed": picture_source(after.picture) if after and item.kind == "picture" else "",
            "note": item.note,
            "details": details,
            "problem": self._problem,
        }
        return view


def _product_fields(p: Product) -> dict[str, str]:
    return {
        "Name": p.name,
        "Price": money(p.price),
        "Category": p.category,
        "Sale screen": "Hidden" if p.hidden else "Visible",
        "Sold by": p.unit if p.weighed else "Piece",
    }
