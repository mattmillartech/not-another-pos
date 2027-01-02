"""Prepare the selected proposal's display without exposing any raw agent image."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

from ..agent.protocol import Proposal
from ..domain.money import money
from ..domain.sale import Product
from ..domain.shop import ShopProfile
from ..services.agent import AgentDesk
from .pictures import decode_picture, product_picture_url, proposal_picture_url

type _BatchIdentity = tuple[Proposal, str, str, bool]


@dataclass
class AgentReview:
    desk: AgentDesk
    selected: str = ""
    source_filter: str = "all"
    _preview: tuple[Proposal, str, str] | None = None
    _ticket: str = ""
    _after: Product | None = None
    _after_shop: ShopProfile | None = None
    _problem: str = ""
    _batch_cache: dict[str, tuple[_BatchIdentity, dict[str, Any] | None]] = field(default_factory=dict)
    _batch_pictures: dict[str, bytes] = field(default_factory=dict)

    def set_source_filter(self, source: str) -> None:
        if source in ("all", "web_admin", "agent"):
            self.source_filter = source

    def _filtered_proposals(self) -> dict[str, Proposal]:
        proposals = self.desk.proposals
        if self.source_filter == "all":
            return proposals
        return {pid: item for pid, item in proposals.items() if item.source == self.source_filter}

    def picture_bytes(self, proposal_id: str) -> bytes:
        current = self.current()
        if current is not None and current.id == proposal_id and self._after is not None and self._after.picture:
            return self._after.picture
        return self._batch_pictures.get(proposal_id, b"")

    def current(self) -> Proposal | None:
        proposals = self._filtered_proposals()
        item = proposals.get(self.selected) or next(iter(proposals.values()), None)
        self.selected = item.id if item else ""
        return item

    def _identity(self, item: Proposal) -> tuple[Proposal, str, str]:
        if item.kind == "shop":
            return item, self.desk.till.shop_profile_revision(), ""
        if item.source == "web_admin":
            return item, self.desk.till.product_revision(item.product_key), ""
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
        ids = list(self._filtered_proposals())
        current = self.current()
        if current is not None:
            index = max(0, min(len(ids) - 1, ids.index(current.id) + step))
            self.selected = ids[index]

    def view(self) -> dict[str, Any]:
        all_proposals = self.desk.proposals
        proposals = self._filtered_proposals()
        item = self.current()
        batch = self._picture_batch()
        view: dict[str, Any] = {
            "enabled": bool(self.desk.epoch),
            "exchangeFolder": str(self.desk.exchange.folder),
            "missing": len(self.desk.missing()),
            "request": bool(self.desk.request),
            "requestedCount": len(self.desk.requested) if self.desk.request else 0,
            "count": len(proposals),
            "totalCount": len(all_proposals),
            "webCount": sum(p.source == "web_admin" for p in all_proposals.values()),
            "agentCount": sum(p.source == "agent" for p in all_proposals.values()),
            "sourceFilter": self.source_filter,
            "pictures": sum(p.kind == "picture" for p in all_proposals.values()),
            "validPictures": len(batch),
            "pictureBatch": [entry for _, entry in batch],
            "page": list(proposals).index(item.id) if item else 0,
            "item": {},
        }
        if item is None:
            self._preview = None
            self._ticket = ""
            self._after = None
            self._after_shop = None
            return view
        current = self.desk.till.products.get(item.product_key) if item.kind != "shop" else None
        preview = self._identity(item)
        changed = preview != self._preview
        if changed:
            self._ticket = uuid4().hex
            self._preview = preview
        if changed or item.kind != "picture":
            self._after, self._after_shop, self._problem = None, None, ""
            try:
                if item.kind == "shop":
                    self._after_shop = self.desk.prepare_shop(item)
                else:
                    self._after = self.desk.prepare(item, decode_picture)
            except ValueError as error:
                self._problem = str(error)
        after = self._after
        after_shop = self._after_shop
        details: list[str] = []
        if item.kind == "shop":
            before_shop = self.desk.till.shop_profile
            shop_diff_fields = (
                ("name", "Shop name"),
                ("short_name", "Short name"),
                ("phone", "Phone"),
                ("website", "Website"),
                ("address", "Address"),
                ("social", "Social"),
                ("receipt_footer", "Receipt footer"),
            )
            if after_shop is not None:
                for field_name, label in shop_diff_fields:
                    if hasattr(before_shop, field_name) and hasattr(after_shop, field_name):
                        before_val = str(getattr(before_shop, field_name))
                        after_val = str(getattr(after_shop, field_name))
                        if before_val != after_val:
                            details.append(f"{label}: {before_val or '(blank)'} → {after_val or '(blank)'}")
                if not details:
                    details = ["The proposed values already match the shop settings."]
            else:
                for field_name, label in shop_diff_fields:
                    if field_name in item.fields and hasattr(before_shop, field_name):
                        before_val = str(getattr(before_shop, field_name))
                        proposed_val = str(item.fields[field_name])
                        details.append(f"{label}: {before_val or '(blank)'} → {proposed_val or '(blank)'}")
        elif current is not None and after is not None and item.kind == "change":
            old, new = _product_fields(current), _product_fields(after)
            details = [f"{label}: {old[label]} → {new[label]}" for label in old if old[label] != new[label]]
            if not details:
                details = ["The proposed values already match the product."]
        elif item.kind == "product" and after is not None:
            details = [f"{label}: {value}" for label, value in _product_fields(after).items()]
        source_label = "Web admin" if item.source == "web_admin" else "MCP agent"
        submitted_by = item.submitted_by if item.source == "web_admin" else (item.submitted_by or "MCP client")
        target_name = (
            "Shop & receipt settings"
            if item.kind == "shop"
            else (current.display_name if current else str(item.fields.get("name", "Product unavailable")))
        )
        view["item"] = {
            "id": item.id,
            "ticket": self._ticket,
            "name": target_name,
            "target": target_name,
            "kind": {
                "picture": "Picture proposal",
                "change": "Product change",
                "product": "New product",
                "shop": "Shop & receipt change",
            }[item.kind],
            "source": item.source,
            "sourceLabel": source_label,
            "submittedBy": submitted_by,
            "submittedAt": item.submitted_at,
            "status": "Pending review",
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
