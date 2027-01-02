"""Bounded catalogue and proposal records with no till dependencies."""

from __future__ import annotations

import base64
import re
from dataclasses import asdict, dataclass
from typing import Literal, TypedDict
from uuid import uuid4

MAX_PENDING = 16  # a batch small enough to review on the till
MAX_RESULTS = 100  # recent decisions visible to the connector
MAX_CATALOG = 10_000
MAX_CATALOG_BYTES = 8 * 1024 * 1024
MAX_IMAGE = 2 * 1024 * 1024  # encoded image bytes before decoding pixels
MAX_BASE64 = ((MAX_IMAGE + 2) // 3) * 4
MAX_PROPOSAL = MAX_BASE64 + 8192  # JSON envelope and escaped text
MAX_PRICE = 100_000_000  # cents, matches the catalogue import limit
MAX_NAME = 48
MAX_CATEGORY = 48
MAX_KEY = 128
MAX_UNIT = 12
MAX_NOTE = 240
TOKEN_LENGTH = 32  # UUID hex encoding
# Mirrors napos.domain.shop.SHOP_FIELD_MAX_LENGTHS (napos.agent stays domain-free).
SHOP_FIELD_LIMITS: dict[str, int] = {
    "name": 160,
    "short_name": 80,
    "phone": 120,
    "website": 120,
    "address": 120,
    "social": 120,
    "receipt_footer": 160,
}

Kind = Literal["picture", "change", "product", "shop"]
Source = Literal["agent", "web_admin"]


class CatalogItem(TypedDict):
    product_key: str
    name: str
    category: str
    unit: str
    weighed: bool
    price_cents: int
    hidden: bool
    has_picture: bool
    barcode: str
    short_code: str
    pack_name: str  # empty, with a size and price of 0, for a product with no pack
    pack_size: int
    pack_price_cents: int
    decimals: bool


def mapping(value: object) -> dict[str, object]:
    if not isinstance(value, dict) or any(type(key) is not str for key in value):
        raise ValueError("Expected a JSON object.")
    return value


def text(value: object, label: str, limit: int, *, optional: bool = False) -> str:
    if not isinstance(value, str) or len(value) > limit or any(not char.isprintable() for char in value):
        raise ValueError(f"Invalid {label}.")
    clean = " ".join(value.split())
    if not clean and not optional:
        raise ValueError(f"Enter {label}.")
    return clean


def boolean(value: object, label: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{label} must be true or false.")
    return value


def token(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(rf"[0-9a-f]{{{TOKEN_LENGTH}}}", value):
        raise ValueError("Invalid exchange identifier.")
    return value


def decode_image(value: object) -> bytes:
    if not isinstance(value, str) or not 0 < len(value) <= MAX_BASE64:
        raise ValueError("Picture is empty or exceeds the upload limit.")
    try:
        decoded = base64.b64decode(value, validate=True)
    except ValueError as error:
        raise ValueError("Picture must be plain base64.") from error
    if not 0 < len(decoded) <= MAX_IMAGE:
        raise ValueError("Picture is empty or exceeds the upload limit.")
    return decoded


def _price(value: object) -> int:
    if type(value) is not int or not 0 < value <= MAX_PRICE:
        raise ValueError("Price must be a positive integer in cents within the catalogue limit.")
    return value


def _fields(kind: Kind, raw: object) -> dict[str, str | int | bool]:
    data = mapping(raw)
    if kind == "picture":
        if data.keys() != {"image_base64"} or not isinstance(encoded := data["image_base64"], str):
            raise ValueError("Expected a picture upload.")
        decode_image(encoded)
        return {"image_base64": encoded}
    if kind == "shop":
        if not data or data.keys() - SHOP_FIELD_LIMITS.keys():
            raise ValueError("Invalid shop fields.")
        shop_values: dict[str, str | int | bool] = {}
        for name, value in data.items():
            shop_values[name] = text(value, name, SHOP_FIELD_LIMITS[name], optional=True)
        return shop_values
    required = {"name", "price_cents", "category", "weighed", "unit"}
    editable = {"name", "price_cents", "category", "hidden"}
    if (kind == "change" and (not data or data.keys() - editable)) or (kind == "product" and data.keys() != required):
        raise ValueError("Invalid product fields.")
    values: dict[str, str | int | bool] = {}
    for name, value in data.items():
        if name == "price_cents":
            values[name] = _price(value)
        elif name in ("hidden", "weighed"):
            values[name] = boolean(value, name)
        elif name == "unit":
            values[name] = text(value, name, MAX_UNIT, optional=True)
        else:
            values[name] = text(value, name, MAX_NAME if name == "name" else MAX_CATEGORY)
    if kind == "product" and values["weighed"] != bool(values["unit"]):
        raise ValueError("Give a unit for weighed products and leave it empty for products sold by the piece.")
    return values


@dataclass(frozen=True)
class Proposal:
    id: str
    epoch: str
    kind: Kind
    product_key: str
    revision: str
    request_id: str
    note: str
    fields: dict[str, str | int | bool]
    source: Source = "agent"
    submitted_by: str = ""
    submitted_at: str = ""

    def summary(self) -> dict[str, str]:
        return {"id": self.id, "kind": self.kind, "product_key": self.product_key}

    @classmethod
    def parse(cls, raw: object) -> Proposal:
        """Parse an untrusted MCP exchange proposal record (never trusts source or shop kind)."""
        data = mapping(raw)
        if data.keys() != {"id", "epoch", "kind", "product_key", "revision", "request_id", "note", "fields"}:
            raise ValueError("Invalid proposal record.")
        kind = data["kind"]
        if kind != "picture" and kind != "change" and kind != "product":
            raise ValueError("Invalid proposal kind.")
        key, revision, request = data["product_key"], data["revision"], data["request_id"]
        if kind == "product":
            if key != "" or revision != "":
                raise ValueError("New products cannot target an existing product.")
            key = revision = ""
        else:
            if not isinstance(key, str) or not 0 < len(key) <= MAX_KEY or not key.isprintable():
                raise ValueError("Invalid product key.")
            revision = token(revision)
        if kind == "picture":
            request = token(request)
        elif request != "":
            raise ValueError("Only pictures belong to a picture request.")
        else:
            request = ""
        return cls(
            token(data["id"]),
            token(data["epoch"]),
            kind,
            key,
            revision,
            request,
            text(data["note"], "note", MAX_NOTE, optional=True),
            _fields(kind, data["fields"]),
        )

    @classmethod
    def parse_internal(cls, raw: object) -> Proposal:
        """Parse a till-internal durable web-admin proposal record."""
        data = mapping(raw)
        expected = {
            "id",
            "epoch",
            "kind",
            "product_key",
            "revision",
            "request_id",
            "note",
            "fields",
            "source",
            "submitted_by",
            "submitted_at",
        }
        if data.keys() != expected:
            raise ValueError("Invalid internal proposal record.")
        if data["source"] != "web_admin":
            raise ValueError("Invalid internal proposal source.")
        kind = data["kind"]
        if kind != "change" and kind != "shop":
            raise ValueError("Invalid web proposal kind.")
        key, revision = data["product_key"], data["revision"]
        if kind == "shop":
            if key != "":
                raise ValueError("Shop proposals cannot target a product.")
            key = ""
        elif not isinstance(key, str) or not 0 < len(key) <= MAX_KEY or not key.isprintable():
            raise ValueError("Invalid product key.")
        if data["epoch"] != "" or data["request_id"] != "":
            raise ValueError("Web proposals do not carry an agent epoch or picture request.")
        return cls(
            token(data["id"]),
            "",
            kind,
            key,
            token(revision),
            "",
            text(data["note"], "note", MAX_NOTE, optional=True),
            _fields(kind, data["fields"]),
            source="web_admin",
            submitted_by=text(data["submitted_by"], "submitted_by", 40),
            submitted_at=text(data["submitted_at"], "submitted_at", 40),
        )

    @classmethod
    def create(
        cls,
        epoch: str,
        kind: Kind,
        product_key: str,
        revision: str,
        request_id: str,
        note: str,
        fields: dict[str, object],
    ) -> Proposal:
        return cls.parse(
            {
                "id": uuid4().hex,
                "epoch": epoch,
                "kind": kind,
                "product_key": product_key,
                "revision": revision,
                "request_id": request_id,
                "note": note,
                "fields": fields,
            }
        )

    @classmethod
    def create_web(
        cls,
        kind: Literal["change", "shop"],
        product_key: str,
        revision: str,
        fields: dict[str, object],
        *,
        submitted_by: str,
        submitted_at: str,
        note: str = "",
    ) -> Proposal:
        return cls.parse_internal(
            {
                "id": uuid4().hex,
                "epoch": "",
                "kind": kind,
                "product_key": product_key,
                "revision": revision,
                "request_id": "",
                "note": note,
                "fields": fields,
                "source": "web_admin",
                "submitted_by": submitted_by,
                "submitted_at": submitted_at,
            }
        )

    def json(self) -> dict[str, object]:
        """Serialize strictly for the MCP exchange protocol."""
        return {
            "id": self.id,
            "epoch": self.epoch,
            "kind": self.kind,
            "product_key": self.product_key,
            "revision": self.revision,
            "request_id": self.request_id,
            "note": self.note,
            "fields": dict(self.fields),
        }

    def internal_json(self) -> dict[str, object]:
        """Serialize for till-internal durable web-admin storage."""
        return asdict(self)
