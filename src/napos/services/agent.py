"""Publish the catalogue allowlist and prepare authenticated proposal decisions."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from contextlib import suppress
from dataclasses import replace
from pathlib import Path
from typing import Any
from uuid import uuid4

from ..agent.exchange import ACCESS, CATALOG, LOCK_WAIT, REQUEST, RESULTS, CachedProposals, Exchange, ExchangeBusy
from ..agent.protocol import (
    MAX_CATALOG,
    MAX_PENDING,
    MAX_RESULTS,
    SHOP_FIELD_LIMITS,
    CatalogItem,
    Proposal,
    decode_image,
    text,
)
from ..data.store import CatalogDecision
from ..domain import shop as shop_domain
from ..domain.sale import Product
from ..domain.shop import ShopProfile
from .till import SaveFailed, Till, writing


def _shop_field_limits() -> dict[str, int]:
    limits: object = getattr(shop_domain, "SHOP_FIELD_MAX_LENGTHS", None)
    if isinstance(limits, dict):
        return {str(k): int(v) for k, v in limits.items()}
    return SHOP_FIELD_LIMITS


# A connector call holds the lock briefly, and an approval follows a passcode, so it is worth
# a short wait. The screen is frozen meanwhile.
DECIDE_WAIT = 2.0


def catalogue(products: Iterable[Product]) -> list[CatalogItem]:
    return [
        {
            "product_key": p.key,
            "name": p.name,
            "category": p.category,
            "unit": p.unit,
            "weighed": p.weighed,
            "price_cents": p.price,
            "hidden": p.hidden,
            "has_picture": bool(p.picture),
            "barcode": p.barcode,
            "short_code": p.code,
            "pack_name": p.pack_name,
            "pack_size": p.pack_size,
            "pack_price_cents": p.pack_price,
            "decimals": p.decimals,
        }
        for p in products
    ]


def load_web_proposals(till: Till) -> dict[str, Proposal]:
    """Load durable pending web-admin proposals, pruning any already recorded in catalog_audit."""
    with writing():
        raw_items = till.store.pending_web_proposals()
    pending: dict[str, Proposal] = {}
    pruned = False
    for raw in raw_items:
        try:
            item = Proposal.parse_internal(raw)
        except ValueError:
            pruned = True
            continue
        with writing():
            decided = till.store.proposal_decided(item.id)
        if decided or item.id in pending:
            pruned = True
            continue
        pending[item.id] = item
    if pruned:
        with writing():
            till.store.put_pending_web_proposals([item.internal_json() for item in pending.values()])
    return pending


def enqueue_web_proposals(till: Till, incoming: list[Proposal]) -> list[Proposal]:
    """Persist authenticated web-admin proposals into the shared durable review queue."""
    if not incoming:
        raise ValueError("There are no changes to submit for review.")
    existing = load_web_proposals(till)
    fingerprints = {
        (item.kind, item.product_key, item.revision, tuple(sorted(item.fields.items()))) for item in existing.values()
    }
    accepted: list[Proposal] = []
    for item in incoming:
        if item.source != "web_admin":
            raise ValueError("Only authenticated web-admin proposals may be queued here.")
        if item.id in existing or till.store.proposal_decided(item.id):
            raise ValueError("This change was already submitted or reviewed.")
        fp = (item.kind, item.product_key, item.revision, tuple(sorted(item.fields.items())))
        if fp in fingerprints:
            raise ValueError("An identical pending change is already waiting for review on the till.")
        fingerprints.add(fp)
        accepted.append(item)
    if len(existing) + len(accepted) > MAX_PENDING:
        raise ValueError(f"At most {MAX_PENDING} web changes may be pending review. Review existing changes first.")
    combined = [*existing.values(), *accepted]
    with writing():
        till.store.put_pending_web_proposals([item.internal_json() for item in combined])
    return accepted


class AgentDesk:
    def __init__(self, till: Till, folder: Path) -> None:
        self.till = till
        self.exchange = Exchange(folder)
        self.epoch = ""
        self.request = ""
        self.requested: frozenset[str] = frozenset()
        self.proposals: dict[str, Proposal] = {}
        self.problem = ""  # why a proposal in the queue could not be read
        self.cleanup_pending = False  # access is revoked, but the files are still there
        self._exported: dict[str, str] = {}
        self._cache: CachedProposals = {}
        self._results: list[dict[str, str]] | None = None

    def reset(self, *, wait: bool = False) -> None:
        """Revoke the MCP exchange, preserving durable web-admin pending changes."""
        initialised = self.exchange.initialised()
        if initialised:
            self.exchange.revoke()
        # Access is off from here, even if another process keeps the files from being cleared.
        self.epoch = self.request = self.problem = ""
        self.requested = frozenset()
        self.proposals = {pid: item for pid, item in self.proposals.items() if item.source == "web_admin"}
        self._cache.clear()
        self._exported.clear()
        self._results = None
        self.cleanup_pending = initialised
        self._clean_up(wait=LOCK_WAIT if wait else 0)

    def _clean_up(self, *, wait: float = 0) -> None:
        if self.cleanup_pending:
            with self.exchange.locked(inbox=False, wait=wait):
                self.exchange.clear()
            self.cleanup_pending = False

    def enable(self) -> None:
        if self.epoch:
            return
        self._exported.clear()
        self._results = None
        self.exchange.initialise()
        with self.exchange.locked():
            self.exchange.clear()
            self.cleanup_pending = False
            self.epoch = uuid4().hex
            try:
                self._publish()
            except (ValueError, OSError, SaveFailed):
                self.epoch = ""
                self.exchange.clear()
                raise

    def missing(self) -> list[str]:
        return [p.key for p in self.till.products.values() if not p.hidden and not p.picture]

    def ask(self) -> None:
        with self.exchange.locked():
            self._publish()
            missing = self.missing()
            if not self.epoch or not missing:
                raise ValueError("There are no products to request.")
            request = uuid4().hex
            self.exchange.write(REQUEST, {"id": request, "product_keys": missing})
            self.request, self.requested = request, frozenset(missing)

    def cancel_request(self) -> None:
        if not self.epoch:
            raise ValueError("Agent access is off.")
        if not self.request:
            return
        with self.exchange.locked():
            self.exchange.remove(REQUEST)
            self.request = ""
            self.requested = frozenset()

    def _publish(self) -> None:
        revisions = self.till.catalog_revisions
        if len(revisions) > MAX_CATALOG:
            raise ValueError("This catalogue exceeds the connector’s product limit.")
        if not self.epoch:
            raise ValueError("Agent access is off.")
        with writing():
            results = self.till.store.proposal_results(self.epoch, MAX_RESULTS)
        if self._results != results:
            self.exchange.write(RESULTS, results)
            self._results = results
        if self._exported != revisions or not self._exported:
            self.exchange.write(CATALOG, catalogue(self.till.products.values()))
            if self.request:
                keys = [key for key in self.missing() if key in self.requested]
                self.exchange.write(REQUEST, {"id": self.request, "product_keys": keys})
            self.exchange.write(ACCESS, {"epoch": self.epoch, "revisions": revisions})
            self._exported = revisions.copy()

    def refresh(self) -> bool:
        web_pending = load_web_proposals(self.till)
        if not self.epoch:
            with suppress(ExchangeBusy):  # try again at the next poll
                self._clean_up()
            changed = web_pending != self.proposals
            self.proposals = web_pending
            return changed
        with self.exchange.locked():
            self._publish()
            problems: list[str] = []
            agent_pending = {
                item.id: item
                for path, item in self.exchange.pending(self.epoch, cache=self._cache, problems=problems).items()
                if not self._discard_decided(path, item)
            }
        self.problem = problems[0] if problems else ""
        pending = {**web_pending, **agent_pending}
        changed = pending != self.proposals
        self.proposals = pending
        return changed

    def _discard_decided(self, path: Path, item: Proposal) -> bool:
        with writing():
            decided = self.till.store.proposal_decided(item.id)
        if decided:
            path.unlink(missing_ok=True)
        return decided

    def prepare_shop(self, item: Proposal) -> ShopProfile:
        """Validate a queued shop profile proposal against the live shop profile."""
        if item.kind != "shop":
            raise ValueError("Not a shop profile proposal.")
        if self.till.shop_profile_revision() != item.revision:
            raise ValueError("Shop settings changed since this proposal. Reject it and submit a new one.")
        current = self.till.shop_profile
        fields = item.fields
        if not fields:
            raise ValueError("Shop proposal has no changes.")
        limits = _shop_field_limits()
        updates: dict[str, Any] = {}
        for key, raw_value in fields.items():
            limit = limits.get(key)
            if limit is None or not hasattr(current, key):
                raise ValueError(f"Unsupported shop field: {key}.")
            updates[key] = text(raw_value, key, limit, optional=True)
        name = updates.get("name", current.name)
        if current.name.strip() and not name.strip():
            raise ValueError("Shop name cannot be cleared once set.")
        profile = replace(current, **updates)
        profile.check()
        return profile.normalized()

    def prepare(self, item: Proposal, decode: Callable[[bytes], bytes]) -> Product:
        """Validate again against the live catalogue and sanitize any image before use."""
        if item.kind == "shop":
            raise ValueError("Use prepare_shop for shop profile proposals.")
        current = self.till.products.get(item.product_key)
        fields = item.fields
        expected_revision = (
            self.till.product_revision(item.product_key)
            if item.source == "web_admin"
            else self.till.catalog_revisions.get(item.product_key, "")
        )
        if item.kind != "product" and (current is None or expected_revision != item.revision):
            raise ValueError("The product changed since this proposal. Reject it and ask for a new one.")
        if item.kind == "picture":
            if (
                not self.request
                or item.request_id != self.request
                or item.product_key not in self.requested
                or current is None
                or current.hidden
                or current.picture
            ):
                raise ValueError("The picture request no longer covers this product.")
            return replace(current, picture=decode(decode_image(fields["image_base64"])))
        if str(fields.get("category", "")).casefold() == "favourites" and not (
            current is not None and current.category.casefold() == "favourites"
        ):
            raise ValueError("Favourites is the till's own tab. Choose another category.")
        name = str(fields["name"]) if "name" in fields else None
        if name is not None and any(
            p.key != item.product_key and p.name.casefold() == name.casefold() for p in self.till.products.values()
        ):
            raise ValueError("There is already a product with that name.")
        if item.kind == "product":
            unit = str(fields["unit"])
            if unit and unit != self.till.weigh.unit:
                raise ValueError(f"Weighed products must use {self.till.weigh.unit}.")
            key = uuid4().hex
            return Product(
                key,
                str(name),
                int(fields["price_cents"]),
                str(fields["category"]),
                weighed=bool(fields["weighed"]),
                unit=unit,
            )
        assert current is not None
        return replace(
            current,
            name=name if name is not None else current.name,
            price=int(fields.get("price_cents", current.price)),
            category=str(fields.get("category", current.category)),
            hidden=bool(fields.get("hidden", current.hidden)),
        )

    def _decide_web_items(self, items: list[Proposal], approve: bool, actor: str) -> tuple[int, list[str]]:
        count = 0
        problems: list[str] = []
        web_pending = load_web_proposals(self.till)
        changed_queue = False
        for item in items:
            found = web_pending.get(item.id)
            try:
                if found is None or found != item or self.till.store.proposal_decided(item.id):
                    problems.append("A proposal changed or was already reviewed.")
                    continue
                decision = CatalogDecision(item.id, "", item.kind, item.product_key)
                if not approve:
                    with writing():
                        self.till.store.reject_product_proposal(actor, decision)
                elif item.kind == "shop":
                    profile = self.prepare_shop(item)
                    self.till.set_shop_profile(profile, actor=actor, proposal=decision)
                else:
                    product = self.prepare(item, bytes)
                    self.till.put_product(product, actor=actor, proposal=decision)
            except (ValueError, OSError, SaveFailed) as error:
                problems.append(str(error))
                continue
            web_pending.pop(item.id, None)
            self.proposals.pop(item.id, None)
            changed_queue = True
            count += 1
        if changed_queue:
            try:
                with writing():
                    self.till.store.put_pending_web_proposals([p.internal_json() for p in web_pending.values()])
            except (OSError, SaveFailed) as error:
                problems.append(f"The saved decision could not be removed from the queue: {error}")
        return count, problems

    def decide(
        self, requested: list[Proposal], approve: bool, actor: str, decode: Callable[[bytes], bytes]
    ) -> tuple[int, list[str]]:
        """Apply exactly the proposals captured before the administrator's passcode prompt."""
        if not actor:
            raise ValueError("Agent access and administrator authorization are required.")
        web_items = [item for item in requested if item.source == "web_admin"]
        agent_items = [item for item in requested if item.source != "web_admin"]
        if agent_items and not self.epoch:
            raise ValueError("Agent access and administrator authorization are required.")
        count = 0
        problems: list[str] = []
        if web_items:
            web_count, web_problems = self._decide_web_items(web_items, approve, actor)
            count += web_count
            problems.extend(web_problems)
        if agent_items:
            with self.exchange.locked(wait=DECIDE_WAIT):
                unreadable: list[str] = []
                queued = self.exchange.pending(self.epoch, problems=unreadable)
                pending = {item.id: (path, item) for path, item in queued.items()}
                for item in agent_items:
                    found = pending.get(item.id)
                    try:
                        if found is None and unreadable:  # it may be the one that could not be read
                            problems.append(unreadable[0])
                            continue
                        if found is None or found[1] != item or self._discard_decided(found[0], item):
                            problems.append("A proposal changed or was already reviewed.")
                            continue
                        product = self.prepare(item, decode) if approve else None
                        decision = CatalogDecision(item.id, self.epoch, item.kind, item.product_key)
                        with writing():
                            if product is None:
                                self.till.store.reject_product_proposal(actor, decision)
                            else:
                                self.till.put_product(product, actor=actor, proposal=decision)
                    except (ValueError, OSError, SaveFailed) as error:
                        problems.append(str(error))
                        continue
                    self.proposals.pop(item.id, None)
                    count += 1
                    try:
                        found[0].unlink(missing_ok=True)
                    except OSError as error:
                        problems.append(f"The saved decision could not be removed from the queue: {error}")
                try:
                    self._publish()
                except (ValueError, OSError, SaveFailed) as error:
                    problems.append(f"The agent export could not be updated: {error}")
        elif web_items and self.epoch and count > 0:
            with suppress(ExchangeBusy, ValueError, OSError, SaveFailed), self.exchange.locked(wait=DECIDE_WAIT):
                self._publish()
        return count, problems
