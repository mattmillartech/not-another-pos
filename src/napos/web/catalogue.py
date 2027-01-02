"""Review and apply a small catalogue batch on the till's owning thread."""

from __future__ import annotations

from dataclasses import dataclass, replace
from time import monotonic
from typing import Literal
from uuid import uuid4

from ..agent.protocol import MAX_PENDING, MAX_PRICE, Proposal, mapping, text
from ..data.database import transaction
from ..domain.money import CurrencySpec, currency_spec, money
from ..domain.sale import Product
from ..domain.shop import SHOP_FIELD_MAX_LENGTHS, ShopProfile, has_control_char
from ..services.agent import enqueue_web_proposals
from ..services.till import Till

_IDENTITY_FIELDS: tuple[tuple[str, str, str], ...] = (
    ("shortName", "short_name", "Short name"),
    ("phone", "phone", "Phone"),
    ("website", "website", "Website"),
    ("address", "address", "Address"),
    ("social", "social", "Social"),
)

ErrorCode = Literal[
    "stale_revision",
    "invalid_input",
    "invalid_row",
    "batch_limit",
    "no_changes",
    "review_expired",
    "unavailable",
]
ErrorField = Literal["name", "price"]


class CatalogueError(ValueError):
    """Validation or conflict error with structured metadata for HTTP 409 responses."""

    def __init__(
        self,
        message: str,
        *,
        code: ErrorCode,
        key: str | None = None,
        field: ErrorField | None = None,
    ) -> None:
        super().__init__(message)
        self.code: ErrorCode = code
        self.key: str | None = key
        self.field: ErrorField | None = field

    def to_payload(self) -> dict[str, object]:
        payload: dict[str, object] = {"error": str(self), "code": self.code}
        if self.key is not None:
            payload["key"] = self.key
        if self.field is not None:
            payload["field"] = self.field
        return payload


def _web_amount(minor_units: int, spec: CurrencySpec) -> str:
    if spec.decimals == 0 or not spec.minor_unit:
        return money(minor_units, spec)
    gap = " " if spec.minor_space else ""
    return f"{minor_units}{gap}{spec.minor_unit}"


def _currency_meta(spec: CurrencySpec) -> dict[str, object]:
    if spec.decimals == 0:
        return {
            "code": spec.code,
            "symbol": spec.symbol,
            "decimals": spec.decimals,
            "priceColumn": f"Price ({spec.code})",
            "priceAria": f"Price in {spec.code}",
        }
    return {
        "code": spec.code,
        "symbol": spec.symbol,
        "decimals": spec.decimals,
        "priceColumn": f"Price ({spec.code} {spec.minor_unit})",
        "priceAria": f"Price in {spec.code} minor units ({spec.minor_unit})",
    }


def _edited(value: object, original: str, label: str, *, optional: bool = False) -> str:
    if value == original:
        return original
    return text(value, label, 40, optional=optional)


def _product_label(product: Product) -> str:
    return f"{product.display_name} ({product.key})"


@dataclass(frozen=True)
class Draft:
    token: str
    expires: float
    revisions: dict[str, str]
    original: ShopProfile
    profile: ShopProfile
    products: tuple[Product, ...]
    administrator: str = ""


class Catalogue:
    def __init__(self, till: Till, administrator: str) -> None:
        self.till = till
        self.administrator = administrator
        self.draft: Draft | None = None

    def _authorize(self, administrator: str | None = None) -> str:
        name = self.administrator if administrator is None else administrator
        if self.till.needs_setup or name not in {p.name for p in self.till.admins()}:
            raise CatalogueError("Web administration is unavailable.", code="unavailable")
        return name

    def snapshot(self, administrator: str | None = None) -> dict[str, object]:
        self._authorize(administrator)
        profile = self.till.shop_profile
        spec = currency_spec(profile.currency_code)
        return {
            "shop": profile.name,
            "shortName": profile.short_name,
            "phone": profile.phone,
            "website": profile.website,
            "address": profile.address,
            "social": profile.social,
            "footer": profile.receipt_footer,
            "currency": _currency_meta(spec),
            "products": [
                {
                    "key": p.key,
                    "name": p.name,
                    "category": p.category,
                    "variant": p.size_label,
                    "cents": p.price,
                    "packSize": p.pack_size,
                    "packCents": p.pack_price,
                    "packLabel": _web_amount(p.pack_price, spec) if p.pack_size else "",
                    "unit": p.unit if p.weighed else "item",
                    "revision": self.till.catalog_revisions[p.key],
                }
                for p in self.till.products.values()
                if not p.hidden
            ],
        }

    def review(self, raw: object, administrator: str | None = None) -> dict[str, object]:
        reviewer = self._authorize(administrator)
        body = mapping(raw)
        rows = body.get("products")
        if not isinstance(rows, list) or len(rows) > MAX_PENDING:
            raise CatalogueError("Review up to 16 products together.", code="batch_limit")
        current = self.till.shop_profile
        has_identity_fields = any(raw_key in body for raw_key, _, _ in _IDENTITY_FIELDS)
        previous = body.get("previous")
        current_base = [current.name, current.receipt_footer]
        current_base_currency = [current.name, current.receipt_footer, current.currency_code]
        current_full_list = [
            current.name,
            current.short_name,
            current.phone,
            current.website,
            current.address,
            current.social,
            current.receipt_footer,
        ]
        current_full_list_currency = [*current_full_list, current.currency_code]
        current_full_dict = {
            "shop": current.name,
            "shortName": current.short_name,
            "phone": current.phone,
            "website": current.website,
            "address": current.address,
            "social": current.social,
            "footer": current.receipt_footer,
        }
        current_full_dict_currency = {**current_full_dict, "currency": current.currency_code}
        if isinstance(previous, dict):
            previous_ok = previous in (current_full_dict, current_full_dict_currency)
        elif isinstance(previous, list):
            if has_identity_fields:
                previous_ok = previous in (current_full_list, current_full_list_currency)
            else:
                previous_ok = previous in (
                    current_base,
                    current_base_currency,
                    current_full_list,
                    current_full_list_currency,
                )
        else:
            previous_ok = False
        if not previous_ok:
            raise CatalogueError("Settings changed. Reload first.", code="stale_revision")

        def _optional_identity(raw_key: str, attr_name: str, current_value: str, label: str) -> str:
            if raw_key not in body:
                return current_value
            value = body.get(raw_key)
            if not isinstance(value, str):
                raise CatalogueError(f"{label} must be text.", code="invalid_input")
            if "\n" in value or "\r" in value:
                raise CatalogueError(f"{label} must be a single line.", code="invalid_input")
            if has_control_char(value) or any(not ch.isprintable() for ch in value):
                raise CatalogueError(f"{label} contains unsupported control characters.", code="invalid_input")
            if value == current_value:
                return current_value
            cleaned = " ".join(value.split())
            limit = SHOP_FIELD_MAX_LENGTHS[attr_name]
            if len(value) > limit or len(cleaned) > limit:
                raise CatalogueError(f"{label} is too long.", code="invalid_input")
            return cleaned

        profile = replace(
            current,
            name=_edited(body.get("shop"), current.name, "shop name", optional=not current.name.strip()),
            short_name=_optional_identity("shortName", "short_name", current.short_name, "Short name"),
            phone=_optional_identity("phone", "phone", current.phone, "Phone"),
            website=_optional_identity("website", "website", current.website, "Website"),
            address=_optional_identity("address", "address", current.address, "Address"),
            social=_optional_identity("social", "social", current.social, "Social"),
            receipt_footer=_edited(body.get("footer"), current.receipt_footer, "footer", optional=True),
        )
        try:
            profile.check()
        except ValueError as error:
            raise CatalogueError(str(error), code="invalid_input") from error
        updates: dict[str, Product] = {}
        summary = []
        for label, before, after in (
            ("Shop", current.name, profile.name),
            ("Short name", current.short_name, profile.short_name),
            ("Phone", current.phone, profile.phone),
            ("Website", current.website, profile.website),
            ("Address", current.address, profile.address),
            ("Social", current.social, profile.social),
            ("Footer", current.receipt_footer, profile.receipt_footer),
        ):
            if before != after:
                summary.append(f"{label} · {before} → {after}")
        spec = currency_spec(current.currency_code)
        seen: set[str] = set()
        for row in rows:
            record = mapping(row)
            key, cents = record.get("key"), record.get("cents")
            if not isinstance(key, str) or key in seen or key not in self.till.products:
                if isinstance(key, str) and key in seen and key in self.till.products:
                    raise CatalogueError(
                        f"{_product_label(self.till.products[key])}: Unknown or repeated product.",
                        code="invalid_row",
                        key=key,
                    )
                raise CatalogueError("Unknown or repeated product.", code="invalid_row")
            seen.add(key)
            old = self.till.products[key]
            label = _product_label(old)
            if old.hidden or record.get("revision") != self.till.catalog_revisions[key]:
                raise CatalogueError(f"{label}: Product changed. Reload first.", code="stale_revision", key=key)
            if type(cents) is not int or not (1 <= cents <= MAX_PRICE or cents == old.price):
                unit_desc = f"whole {spec.code}" if spec.decimals == 0 else f"whole {spec.code} minor units"
                raise CatalogueError(
                    f"{label}: Enter a positive price in {unit_desc}.",
                    code="invalid_input",
                    key=key,
                    field="price",
                )
            try:
                name = _edited(record.get("name"), old.name, "name")
            except ValueError as error:
                raise CatalogueError(f"{label}: {error}", code="invalid_input", key=key, field="name") from error
            changed = replace(old, name=name, price=cents)
            if changed != old:
                updates[key] = changed
                unit = old.unit if old.weighed else "item"
                pack = (
                    f" · Unchanged pack: {old.pack_size} for {_web_amount(old.pack_price, spec)}"
                    if old.pack_size
                    else ""
                )
                summary.append(
                    f"{key} · Size {old.size_label or '—'} · {old.name!r} "
                    f"({_web_amount(old.price, spec)} per {unit}) → {name!r} ({_web_amount(cents, spec)} per {unit}){pack}"
                )
        for key, updated in updates.items():
            if updated.name.casefold() == self.till.products[key].name.casefold():
                continue
            if any(
                other != key and updates.get(other, product).display_name.casefold() == updated.display_name.casefold()
                for other, product in self.till.products.items()
            ):
                raise CatalogueError(
                    f"{_product_label(updated)}: Choose a distinct product and size.",
                    code="invalid_input",
                    key=key,
                    field="name",
                )
        if not summary:
            raise CatalogueError("There are no changes to review.", code="no_changes")
        self.draft = Draft(
            uuid4().hex,
            monotonic() + 120,
            self.till.catalog_revisions.copy(),
            current,
            profile,
            tuple(updates.values()),
            reviewer,
        )
        return {"token": self.draft.token, "summary": summary}

    def approve(self, token: object, administrator: str | None = None) -> dict[str, object]:
        name = self._authorize(administrator)
        draft = self.draft
        # Only the administrator who reviewed the batch may approve it.
        if not draft or token != draft.token or monotonic() >= draft.expires or draft.administrator != name:
            raise CatalogueError("Review this batch again.", code="review_expired")
        self.draft = None
        till = self.till
        if draft.revisions != till.catalog_revisions or draft.original != till.shop_profile:
            raise CatalogueError("Catalogue or settings changed. Reload first.", code="stale_revision")
        # Preserve stock counts which may have changed since the preview.
        products = [replace(till.products[p.key], name=p.name, price=p.price) for p in draft.products]
        with transaction(till.store.db):
            for product in products:
                till.store.put_product(product, actor=name)
            if draft.original != draft.profile:
                till.store.put_shop_profile(draft.profile, actor=name)
        till.shop_profile = draft.profile
        for product in products:
            till.products[product.key] = product
            till.catalog_revisions[product.key] = uuid4().hex
        return {"saved": True}

    def submit_for_review(self, token: object, administrator: str | None = None) -> dict[str, object]:
        """Route a reviewed web-admin batch into the till's durable approval queue."""
        name = self._authorize(administrator)
        draft = self.draft
        if not draft or token != draft.token or monotonic() >= draft.expires or draft.administrator != name:
            raise CatalogueError("Review this batch again.", code="review_expired")
        self.draft = None
        till = self.till
        if draft.revisions != till.catalog_revisions or draft.original != till.shop_profile:
            raise CatalogueError("Catalogue or settings changed. Reload first.", code="stale_revision")
        submitted_at = till.store.clock()
        proposals: list[Proposal] = []
        if draft.original != draft.profile:
            shop_fields: dict[str, object] = {}
            for field_name in SHOP_FIELD_MAX_LENGTHS:
                if hasattr(draft.profile, field_name):
                    before = getattr(draft.original, field_name)
                    after = getattr(draft.profile, field_name)
                    if before != after:
                        shop_fields[field_name] = after
            if shop_fields:
                proposals.append(
                    Proposal.create_web(
                        "shop",
                        "",
                        till.shop_profile_revision(),
                        shop_fields,
                        submitted_by=name,
                        submitted_at=submitted_at,
                    )
                )
        for product in draft.products:
            current = till.products[product.key]
            fields: dict[str, object] = {}
            if product.name != current.name:
                fields["name"] = product.name
            if product.price != current.price:
                fields["price_cents"] = product.price
            if fields:
                proposals.append(
                    Proposal.create_web(
                        "change",
                        product.key,
                        till.product_revision(product.key),
                        fields,
                        submitted_by=name,
                        submitted_at=submitted_at,
                    )
                )
        queued = enqueue_web_proposals(till, proposals)
        return {"queued": True, "count": len(queued), "ids": [item.id for item in queued]}
