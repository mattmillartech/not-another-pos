"""Prepare the selected proposal's display without exposing any raw agent image."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any
from uuid import uuid4

from ..agent.protocol import Proposal, decode_image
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
    decoding: bool = False
    decode_async: Callable[[Callable[[], bytes], Callable[[Any, Exception | None], None]], None] | None = None
    on_ready: Callable[[], None] | None = None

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
            self._problem = ""
            self.decoding = False
            return view
        current = self.desk.till.products.get(item.product_key)
        preview = self._identity(item)
        changed = preview != self._preview
        if changed:
            self._ticket = uuid4().hex
            self._preview = preview
            self._after, self._problem, self.decoding = None, "", False
            if item.kind != "picture":
                try:
                    self._after = self.desk.prepare(item, decode_picture)
                except ValueError as error:
                    self._problem = str(error)
            else:
                try:
                    current_product = self.desk.validate_picture(item)
                except ValueError as error:
                    self._problem = str(error)
                else:
                    raw = item.fields["image_base64"]
                    if self.decode_async is not None:
                        self.decoding = True
                        ticket = self._ticket
                        sync = True

                        def work(encoded: str | int | bool = raw) -> bytes:
                            return decode_picture(decode_image(encoded))

                        def done(
                            result: Any,
                            error: Exception | None,
                            *,
                            expected_ticket: str = ticket,
                            expected_preview: tuple[Proposal, str, str] = preview,
                            product_snapshot: Product = current_product,
                        ) -> None:
                            if self._ticket != expected_ticket or self._preview != expected_preview:
                                return
                            self.decoding = False
                            if error is not None:
                                if isinstance(error, ValueError):
                                    self._problem = str(error)
                                else:
                                    raise error
                            else:
                                self._after = replace(product_snapshot, picture=result)
                            if not sync and self.on_ready is not None:
                                self.on_ready()

                        self.decode_async(work, done)
                        sync = False
                    else:
                        try:
                            self._after = replace(current_product, picture=decode_picture(decode_image(raw)))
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
            "current": picture_source(current.picture) if current and item.kind == "picture" else "",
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
