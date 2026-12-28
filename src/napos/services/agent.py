"""Publish the catalogue allowlist and prepare authenticated proposal decisions."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from contextlib import suppress
from dataclasses import dataclass, replace
from pathlib import Path
from uuid import uuid4

from ..agent.exchange import ACCESS, CATALOG, LOCK_WAIT, REQUEST, RESULTS, CachedProposals, Exchange, ExchangeBusy
from ..agent.protocol import MAX_CATALOG, MAX_RESULTS, CatalogItem, Proposal, decode_image
from ..data.store import CatalogDecision
from ..domain.sale import Product
from .till import SaveFailed, Till, writing

# A connector call holds the lock briefly, and an approval follows a passcode, so it is worth
# a short wait. The wait runs off the UI thread when invoked via Controller.
DECIDE_WAIT = 2.0


@dataclass(frozen=True)
class _PublishPlan:
    epoch: str
    revisions: dict[str, str]
    results: list[dict[str, str]]
    write_results: bool
    write_catalog: bool
    products: tuple[Product, ...]
    request: str
    request_keys: list[str] | None


@dataclass(frozen=True)
class EnableSnapshot:
    epoch: str
    publish: _PublishPlan


@dataclass(frozen=True)
class AskSnapshot:
    epoch: str
    request: str
    missing: list[str]
    publish: _PublishPlan


@dataclass(frozen=True)
class RefreshSnapshot:
    epoch: str
    cleanup_pending: bool
    publish: _PublishPlan | None
    cache: CachedProposals


@dataclass(frozen=True)
class RefreshResult:
    epoch: str
    cleaned: bool
    publish: _PublishPlan | None
    queued: dict[Path, Proposal]
    cache: CachedProposals
    problems: list[str]


@dataclass(frozen=True)
class DecidePrepared:
    epoch: str
    pending: dict[str, tuple[Path, Proposal]]
    unreadable: list[str]
    decoded: dict[str, bytes | Exception]


@dataclass(frozen=True)
class DecideCommitted:
    epoch: str
    count: int
    problems: list[str]
    unlink_paths: list[Path]
    discard_paths: list[Path]
    publish: _PublishPlan | None


@dataclass(frozen=True)
class DecidePublished:
    problems: list[str]
    published: bool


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
        }
        for p in products
    ]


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

    def revoke_access(self) -> bool:
        """Revoke access.json if the exchange is initialised. Safe to call off-thread."""
        initialised = self.exchange.initialised()
        if initialised:
            self.exchange.revoke()
        return initialised

    def clear_state(self, *, cleanup_pending: bool = True) -> None:
        """Clear in-memory session state on the UI thread."""
        self.epoch = self.request = self.problem = ""
        self.requested = frozenset()
        self.proposals.clear()
        self._cache.clear()
        self._exported.clear()
        self._results = None
        self.cleanup_pending = cleanup_pending

    def run_cleanup(self, *, wait: float = 0) -> None:
        """Remove exchange files under lock. Safe to call off-thread."""
        with self.exchange.locked(inbox=False, wait=wait):
            self.exchange.clear()

    def reset(self, *, wait: bool = False) -> None:
        """Revoke the exchange, including after an unclean previous exit."""
        initialised = self.revoke_access()
        # Access is off from here, even if another process keeps the files from being cleared.
        self.clear_state(cleanup_pending=initialised)
        if initialised:
            self.run_cleanup(wait=LOCK_WAIT if wait else 0)
            self.cleanup_pending = False

    def _publish_snapshot(
        self,
        *,
        epoch: str | None = None,
        exported: dict[str, str] | None = None,
        last_results: list[dict[str, str]] | None = None,
        use_defaults: bool = True,
    ) -> _PublishPlan:
        """Capture SQLite results and catalogue state on the UI thread for off-thread export."""
        active_epoch = self.epoch if epoch is None else epoch
        prev_exported = self._exported if use_defaults else (exported or {})
        prev_results = self._results if use_defaults else last_results
        revisions = self.till.catalog_revisions.copy()
        if len(revisions) > MAX_CATALOG:
            raise ValueError("This catalogue exceeds the connector’s product limit.")
        if not active_epoch:
            raise ValueError("Agent access is off.")
        with writing():
            results = self.till.store.proposal_results(active_epoch, MAX_RESULTS)
        write_results = prev_results != results
        write_catalog = prev_exported != revisions or not prev_exported
        products = tuple(self.till.products.values()) if write_catalog else ()
        request_keys = (
            [key for key in self.missing() if key in self.requested] if write_catalog and self.request else None
        )
        return _PublishPlan(
            epoch=active_epoch,
            revisions=revisions,
            results=results,
            write_results=write_results,
            write_catalog=write_catalog,
            products=products,
            request=self.request,
            request_keys=request_keys,
        )

    def _write_publish(self, plan: _PublishPlan) -> None:
        """Write planned exchange files under lock. Safe to call off-thread."""
        if plan.write_results:
            self.exchange.write(RESULTS, plan.results)
        if plan.write_catalog:
            self.exchange.write(CATALOG, catalogue(plan.products))
            if plan.request and plan.request_keys is not None:
                self.exchange.write(REQUEST, {"id": plan.request, "product_keys": plan.request_keys})
            self.exchange.write(ACCESS, {"epoch": plan.epoch, "revisions": plan.revisions})

    def _apply_publish(self, plan: _PublishPlan) -> None:
        """Record completed publication state on the UI thread."""
        if self.epoch != plan.epoch:
            return
        if plan.write_results:
            self._results = plan.results
        if plan.write_catalog:
            self._exported = plan.revisions.copy()

    def begin_enable(self) -> EnableSnapshot | None:
        """UI-thread phase for enable(): validate and snapshot catalogue/results."""
        if self.epoch:
            return None
        epoch = uuid4().hex
        publish = self._publish_snapshot(epoch=epoch, exported={}, last_results=None, use_defaults=False)
        return EnableSnapshot(epoch=epoch, publish=publish)

    def run_enable(self, snapshot: EnableSnapshot) -> None:
        """Off-thread phase for enable(): initialise exchange and write initial files."""
        self.exchange.initialise()
        with self.exchange.locked():
            self.exchange.clear()
            try:
                self._write_publish(snapshot.publish)
            except (ValueError, OSError, SaveFailed):
                self.exchange.clear()
                raise

    def finish_enable(self, snapshot: EnableSnapshot) -> None:
        """UI-thread phase for enable(): activate the new epoch."""
        self._exported.clear()
        self._results = None
        self.cleanup_pending = False
        self.epoch = snapshot.epoch
        self._apply_publish(snapshot.publish)

    def enable(self) -> None:
        snapshot = self.begin_enable()
        if snapshot is None:
            return
        self.run_enable(snapshot)
        self.finish_enable(snapshot)

    def missing(self) -> list[str]:
        return [p.key for p in self.till.products.values() if not p.hidden and not p.picture]

    def begin_ask(self) -> AskSnapshot:
        """UI-thread phase for ask(): snapshot publish state and missing picture keys."""
        publish = self._publish_snapshot()
        missing = self.missing()
        if not self.epoch or not missing:
            raise ValueError("There are no products to request.")
        return AskSnapshot(epoch=self.epoch, request=uuid4().hex, missing=missing, publish=publish)

    def run_ask(self, snapshot: AskSnapshot) -> None:
        """Off-thread phase for ask(): publish and write request.json under lock."""
        with self.exchange.locked():
            self._write_publish(snapshot.publish)
            self.exchange.write(REQUEST, {"id": snapshot.request, "product_keys": snapshot.missing})

    def finish_ask(self, snapshot: AskSnapshot) -> bool:
        """UI-thread phase for ask(): apply request state if the epoch still matches."""
        if self.epoch != snapshot.epoch:
            return False
        self._apply_publish(snapshot.publish)
        self.request, self.requested = snapshot.request, frozenset(snapshot.missing)
        return True

    def ask(self) -> None:
        snapshot = self.begin_ask()
        self.run_ask(snapshot)
        self.finish_ask(snapshot)

    def begin_refresh(self) -> RefreshSnapshot:
        """UI-thread phase for refresh(): snapshot publish plan and cache copy."""
        if not self.epoch:
            return RefreshSnapshot(epoch="", cleanup_pending=self.cleanup_pending, publish=None, cache={})
        return RefreshSnapshot(
            epoch=self.epoch,
            cleanup_pending=False,
            publish=self._publish_snapshot(),
            cache=self._cache.copy(),
        )

    def run_refresh(self, snapshot: RefreshSnapshot) -> RefreshResult:
        """Off-thread phase for refresh(): run cleanup or publish + cached pending() under lock."""
        if not snapshot.epoch:
            cleaned = False
            if snapshot.cleanup_pending:
                with suppress(ExchangeBusy):  # try again at the next poll
                    self.run_cleanup()
                    cleaned = True
            return RefreshResult(epoch="", cleaned=cleaned, publish=None, queued={}, cache={}, problems=[])
        problems: list[str] = []
        cache = snapshot.cache
        with self.exchange.locked():
            assert snapshot.publish is not None
            self._write_publish(snapshot.publish)
            queued = self.exchange.pending(snapshot.epoch, cache=cache, problems=problems)
        return RefreshResult(
            epoch=snapshot.epoch,
            cleaned=False,
            publish=snapshot.publish,
            queued=queued,
            cache=cache,
            problems=problems,
        )

    def finish_refresh(self, result: RefreshResult) -> tuple[bool, list[Path]]:
        """UI-thread phase for refresh(): reconcile proposals against SQLite and return stale paths to unlink."""
        if result.epoch != self.epoch:
            return False, []
        if not result.epoch:
            if result.cleaned:
                self.cleanup_pending = False
            return False, []
        if result.publish is not None:
            self._apply_publish(result.publish)
        self._cache = result.cache
        pending: dict[str, Proposal] = {}
        stale_paths: list[Path] = []
        for path, item in result.queued.items():
            with writing():
                decided = self.till.store.proposal_decided(item.id)
            if decided:
                stale_paths.append(path)
                self._cache.pop(path, None)
            else:
                pending[item.id] = item
        self.problem = result.problems[0] if result.problems else ""
        changed = pending != self.proposals
        self.proposals = pending
        return changed, stale_paths

    def unlink_paths(self, paths: list[Path]) -> None:
        """Remove already-decided proposal files off-thread."""
        if not paths:
            return
        with suppress(ExchangeBusy, OSError, ValueError), self.exchange.locked():
            for path in paths:
                with suppress(OSError):
                    path.unlink(missing_ok=True)

    def refresh(self) -> bool:
        snapshot = self.begin_refresh()
        result = self.run_refresh(snapshot)
        changed, stale_paths = self.finish_refresh(result)
        for path in stale_paths:
            path.unlink(missing_ok=True)
        return changed

    def validate_picture(self, item: Proposal) -> Product:
        """Validate a picture proposal against the live catalogue without decoding image bytes."""
        current = self.till.products.get(item.product_key)
        if current is None or self.till.catalog_revisions.get(item.product_key) != item.revision:
            raise ValueError("The product changed since this proposal. Reject it and ask for a new one.")
        if (
            not self.request
            or item.request_id != self.request
            or item.product_key not in self.requested
            or current.hidden
            or current.picture
        ):
            raise ValueError("The picture request no longer covers this product.")
        return current

    def prepare(
        self,
        item: Proposal,
        decode: Callable[[bytes], bytes],
        *,
        predecoded: bytes | Exception | None = None,
    ) -> Product:
        """Validate again against the live catalogue and sanitize any image before use."""
        if item.kind == "picture":
            existing = self.validate_picture(item)
            if isinstance(predecoded, Exception):
                raise predecoded
            picture = predecoded if predecoded is not None else decode(decode_image(item.fields["image_base64"]))
            return replace(existing, picture=picture)
        current = self.till.products.get(item.product_key)
        fields = item.fields
        if item.kind != "product" and (
            current is None or self.till.catalog_revisions.get(item.product_key) != item.revision
        ):
            raise ValueError("The product changed since this proposal. Reject it and ask for a new one.")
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

    def begin_decide(self, actor: str) -> str:
        """UI-thread pre-check for decide()."""
        if not self.epoch or not actor:
            raise ValueError("Agent access and administrator authorization are required.")
        return self.epoch

    def prepare_decide(
        self,
        epoch: str,
        requested: list[Proposal],
        approve: bool,
        decode: Callable[[bytes], bytes],
    ) -> DecidePrepared:
        """Phase 1 (off-thread): decode pictures without holding the lock, then verify on-disk proposals uncached."""
        decoded: dict[str, bytes | Exception] = {}
        if approve:
            for item in requested:
                if item.kind == "picture":
                    try:
                        decoded[item.id] = decode(decode_image(item.fields["image_base64"]))
                    except (ValueError, OSError) as error:
                        decoded[item.id] = error
        with self.exchange.locked(wait=DECIDE_WAIT):
            unreadable: list[str] = []
            queued = self.exchange.pending(epoch, problems=unreadable)
        pending = {item.id: (path, item) for path, item in queued.items()}
        return DecidePrepared(epoch=epoch, pending=pending, unreadable=unreadable, decoded=decoded)

    def commit_decide(
        self,
        prepared: DecidePrepared,
        requested: list[Proposal],
        approve: bool,
        actor: str,
        decode: Callable[[bytes], bytes],
    ) -> DecideCommitted:
        """Phase 2 (UI thread): commit validated decisions to SQLite and snapshot the updated export."""
        count = 0
        problems: list[str] = []
        unlink_paths: list[Path] = []
        discard_paths: list[Path] = []
        for item in requested:
            found = prepared.pending.get(item.id)
            try:
                if found is None and prepared.unreadable:  # it may be the one that could not be read
                    problems.append(prepared.unreadable[0])
                    continue
                if found is None or found[1] != item:
                    problems.append("A proposal changed or was already reviewed.")
                    continue
                with writing():
                    decided = self.till.store.proposal_decided(item.id)
                if decided:
                    discard_paths.append(found[0])
                    problems.append("A proposal changed or was already reviewed.")
                    continue
                predecoded = prepared.decoded.get(item.id)
                product = self.prepare(item, decode, predecoded=predecoded) if approve else None
                decision = CatalogDecision(item.id, prepared.epoch, item.kind, item.product_key)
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
            unlink_paths.append(found[0])
        publish: _PublishPlan | None = None
        try:
            publish = self._publish_snapshot()
        except (ValueError, OSError, SaveFailed) as error:
            problems.append(f"The agent export could not be updated: {error}")
        return DecideCommitted(
            epoch=prepared.epoch,
            count=count,
            problems=problems,
            unlink_paths=unlink_paths,
            discard_paths=discard_paths,
            publish=publish,
        )

    def finish_decide_io(self, committed: DecideCommitted) -> DecidePublished:
        """Phase 3 (off-thread): unlink decided proposal files and publish updated exchange files under lock."""
        problems: list[str] = []
        published = False
        needs_write = committed.publish is not None and (
            committed.publish.write_results or committed.publish.write_catalog
        )
        if not committed.unlink_paths and not committed.discard_paths and not needs_write:
            return DecidePublished(problems=problems, published=True)
        try:
            with self.exchange.locked(wait=DECIDE_WAIT):
                for path in committed.discard_paths:
                    with suppress(OSError):
                        path.unlink(missing_ok=True)
                for path in committed.unlink_paths:
                    try:
                        path.unlink(missing_ok=True)
                    except OSError as error:
                        problems.append(f"The saved decision could not be removed from the queue: {error}")
                if committed.publish is not None:
                    try:
                        self._write_publish(committed.publish)
                        published = True
                    except (ValueError, OSError, SaveFailed) as error:
                        problems.append(f"The agent export could not be updated: {error}")
        except (ValueError, OSError) as error:
            if committed.unlink_paths:
                problems.append(f"The saved decision could not be removed from the queue: {error}")
            if committed.publish is not None:
                problems.append(f"The agent export could not be updated: {error}")
        return DecidePublished(problems=problems, published=published)

    def finalize_decide(self, committed: DecideCommitted, published: DecidePublished) -> tuple[int, list[str]]:
        """UI-thread finalization: apply publication state and return (count, problems)."""
        if published.published and committed.publish is not None:
            self._apply_publish(committed.publish)
        for path in (*committed.unlink_paths, *committed.discard_paths):
            self._cache.pop(path, None)
        return committed.count, [*committed.problems, *published.problems]

    def decide(
        self, requested: list[Proposal], approve: bool, actor: str, decode: Callable[[bytes], bytes]
    ) -> tuple[int, list[str]]:
        """Apply exactly the proposals captured before the administrator's passcode prompt."""
        epoch = self.begin_decide(actor)
        prepared = self.prepare_decide(epoch, requested, approve, decode)
        committed = self.commit_decide(prepared, requested, approve, actor, decode)
        published = self.finish_decide_io(committed)
        return self.finalize_decide(committed, published)
