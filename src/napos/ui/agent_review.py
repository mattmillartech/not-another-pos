"""Prepare the selected proposal's display without exposing any raw agent image."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

from ..agent.protocol import Proposal
from ..domain.money import money
from ..domain.sale import Product
from ..services.agent import AgentDesk
from .pictures import decode_picture, product_picture_url, proposal_picture_url

type _BatchIdentity = tuple[Proposal, str, str, bool]


@dataclass
class AgentReview:
    desk: AgentDesk
    selected: str = ""
    _preview: tuple[Proposal, str, str] | None = None
    _ticket: str = ""
    _after: Product | None = None
    _problem: str = ""
    _batch_cache: dict[str, tuple[_BatchIdentity, dict[str, Any] | None]] = field(default_factory=dict)
    _batch_pictures: dict[str, bytes] = field(default_factory=dict)

    def picture_bytes(self, proposal_id: str) -> bytes:
        current = self.current()
        if current is not None and current.id == proposal_id and self._after is not None and self._after.picture:
            return self._after.picture
        return self._batch_pictures.get(proposal_id, b"")

    def current(self) -> Proposal | None:
        proposals = self.desk.proposals
        item = proposals.get(self.selected) or next(iter(proposals.values()), None)
        self.selected = item.id if item else ""
        return item

    def _identity(self, item: Proposal) -> tuple[Proposal, str, str]:
        return item, self.desk.till.catalog_revisions.get(item.product_key, ""), self.desk.request

    def _picture_batch(self) -> list[tuple[Proposal, dict[str, Any]]]:
        proposals = self.desk.proposals
        next_cache: dict[str, tuple[_BatchIdentity, dict[str, Any] | None]] = {}
        next_pictures: dict[str, bytes] = {}
        batch: list[tuple[Proposal, dict[str, Any]]] = []
        for item in proposals.values():
            if item.kind != "picture":
                continue
            identity: _BatchIdentity = (
                item,
                self.desk.till.catalog_revisions.get(item.product_key, ""),
                self.desk.request,
                item.product_key in self.desk.requested,
            )
            cached = self._batch_cache.get(item.id)
            if cached is not None and cached[0] == identity:
                entry = cached[1]
                picture = self._batch_pictures.get(item.id, b"")
            else:
                try:
                    after = self.desk.prepare(item, decode_picture)
                except ValueError:
                    entry = None
                    picture = b""
                else:
                    current = self.desk.till.products.get(item.product_key)
                    picture = after.picture
                    entry = {
                        "id": item.id,
                        "name": current.display_name if current else after.display_name,
                        "proposed": proposal_picture_url(item.id, picture, item.revision),
                        "note": item.note,
                    }
            next_cache[item.id] = (identity, entry)
            if picture:
                next_pictures[item.id] = picture
            if entry is not None:
                batch.append((item, entry))
        self._batch_cache = next_cache
        self._batch_pictures = next_pictures
        return batch

    def valid_pictures(self) -> list[Proposal]:
        return [item for item, _ in self._picture_batch()]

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
        batch = self._picture_batch()
        view: dict[str, Any] = {
            "enabled": bool(self.desk.epoch),
            "exchangeFolder": str(self.desk.exchange.folder),
            "missing": len(self.desk.missing()),
            "request": bool(self.desk.request),
            "requestedCount": len(self.desk.requested) if self.desk.request else 0,
            "count": len(proposals),
            "pictures": sum(p.kind == "picture" for p in proposals.values()),
            "validPictures": len(batch),
            "pictureBatch": [entry for _, entry in batch],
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
            "current": (
                product_picture_url(
                    current.key,
                    current.picture,
                    self.desk.till.catalog_revisions.get(current.key, ""),
                )
                if current and item.kind == "picture"
                else ""
            ),
            "proposed": proposal_picture_url(item.id, after.picture, item.revision)
            if after and item.kind == "picture"
            else "",
            "note": item.note,
            "details": details,
            "problem": self._problem,
        }
        return view


def _product_fields(p: Product) -> dict[str, str]:
    pack = f"{p.pack_name} of {p.pack_size} for {money(p.pack_price)}" if p.pack_size else "None"
    return {
        "Name": p.name,
        "Price": money(p.price),
        "Category": p.category,
        "Sale screen": "Hidden" if p.hidden else "Visible",
        "Sold by": p.unit if p.weighed else "Piece",
        "Pack": pack,
        "Quantities": "Any weight" if p.weighed else "Up to 2 decimals" if p.decimals else "Whole",
    }
