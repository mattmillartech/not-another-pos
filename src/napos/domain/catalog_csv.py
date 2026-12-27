"""Pure-Python CSV catalog import, preset auto-mapping, dry-run validation, and export.

No Qt imports belong here. Prices are parsed into whole cents and stock counts
into thousandths using `parse_decimal`.
"""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Literal

from .money import money, parse_decimal, quantity_text
from .sale import Product
from .tax import NO_TAX

MAX_CSV_BYTES = 5 * 1024 * 1024  # 5 MiB limit for offline till safety

CANONICAL_HEADERS: tuple[str, ...] = (
    "key",
    "name",
    "price",
    "category",
    "weighed",
    "unit",
    "stock",
    "voucher_ok",
    "tax",
    "hidden",
    "barcode",
    "code",
)

FIELD_LABELS: dict[str, str] = {
    "key": "Key",
    "name": "Name (required)",
    "price": "Price (required)",
    "category": "Category",
    "weighed": "Sold by weight",
    "unit": "Unit",
    "stock": "Stock count",
    "voucher_ok": "Voucher eligible",
    "tax": "Tax rate key",
    "hidden": "Hidden",
    "barcode": "Barcode",
    "code": "Short code",
}

PRESET_LABELS: dict[str, str] = {
    "native": "Not Another POS",
    "square": "Square POS",
    "shopify": "Shopify POS",
    "custom": "Custom",
}

ImportMode = Literal["upsert", "add_only"]
PresetName = Literal["native", "square", "shopify", "custom"]

_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_WEIGHT_UNITS = frozenset({"kg", "g", "lb", "lbs", "oz", "mg"})
_DEFAULT_CATEGORY = "Food"

_TRUE_VALUES = frozenset({"true", "yes", "y", "1"})
_FALSE_VALUES = frozenset({"false", "no", "n", "0"})


@dataclass(frozen=True)
class ParsedCsv:
    headers: tuple[str, ...]
    rows: tuple[dict[str, str], ...]


@dataclass(frozen=True)
class RowError:
    row: int  # 1-based spreadsheet row number (header is row 1, first data row is 2)
    column: str
    message: str
    fix: str


@dataclass(frozen=True)
class PreviewRow:
    row: int
    action: Literal["add", "update", "unchanged", "error"]
    key: str
    name: str
    price_text: str
    detail: str


@dataclass(frozen=True)
class DryRunResult:
    new_products: tuple[Product, ...]
    updated_products: tuple[Product, ...]
    unchanged_count: int
    errors: tuple[RowError, ...]
    preview_rows: tuple[PreviewRow, ...]

    @property
    def can_commit(self) -> bool:
        return not self.errors and bool(self.new_products or self.updated_products)

    @property
    def commit_products(self) -> tuple[Product, ...]:
        return (*self.new_products, *self.updated_products)


def sanitize_csv_cell(value: str) -> str:
    """Strip leading spreadsheet formula-injection prefixes from exported text."""
    cleaned = value
    while cleaned and cleaned[0] in _FORMULA_PREFIXES:
        cleaned = cleaned[1:]
    return cleaned


def _norm(header: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", header.strip().casefold()).strip()


def _slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.strip().casefold()).strip("-")
    return slug[:40]


def _format_price(cents: int) -> str:
    whole, part = divmod(cents, 100)
    return f"{whole}.{part:02d}"


def starter_template_csv() -> str:
    """Return a canonical UTF-8 starter CSV template with sample products."""
    samples = (
        Product("apple-pie", "Apple pie", 1450, "Food", stock=10000, voucher_ok=True, barcode="0123456789012", code="101"),
        Product("sourdough", "Sourdough loaf", 725, "Food", stock=6000, voucher_ok=True, code="102"),
        Product("cheddar-kg", "Aged cheddar", 2150, "By weight", weighed=True, unit="kg", tax="none", code="201"),
        Product("canvas-tote", "Canvas tote", 950, "Gifts", barcode="0123456789098", code="301"),
    )
    return export_catalog_csv(samples)


def export_catalog_csv(products: Iterable[Product]) -> str:
    """Export products in the canonical UTF-8 CSV format."""
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(CANONICAL_HEADERS)
    for p in products:
        writer.writerow(
            [
                sanitize_csv_cell(p.key),
                sanitize_csv_cell(p.name),
                _format_price(p.price),
                sanitize_csv_cell(p.category),
                "true" if p.weighed else "false",
                sanitize_csv_cell(p.unit),
                "" if p.stock is None else quantity_text(p.stock),
                "true" if p.voucher_ok else "false",
                sanitize_csv_cell(p.tax),
                "true" if p.hidden else "false",
                sanitize_csv_cell(p.barcode),
                sanitize_csv_cell(p.code),
            ]
        )
    return buf.getvalue()


def export_errors_csv(errors: Iterable[RowError]) -> str:
    """Export dry-run validation errors as a sanitized CSV report."""
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(["row", "column", "error", "suggested_fix"])
    for err in errors:
        writer.writerow(
            [
                str(err.row),
                sanitize_csv_cell(err.column),
                sanitize_csv_cell(err.message),
                sanitize_csv_cell(err.fix),
            ]
        )
    return buf.getvalue()


def parse_csv_bytes(data: bytes, *, max_bytes: int = MAX_CSV_BYTES) -> ParsedCsv:
    """Decode and parse UTF-8 CSV bytes with a strict size limit."""
    if len(data) > max_bytes:
        limit_mb = max_bytes / (1024 * 1024)
        raise ValueError(f"CSV file is too large (limit is {limit_mb:.1f} MB).")
    if not data.strip():
        raise ValueError("CSV file is empty.")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise ValueError("CSV file must be saved as UTF-8 text.") from error

    reader = csv.reader(io.StringIO(text, newline=""))
    raw_headers = next(reader, None)
    if not raw_headers or not any(h.strip() for h in raw_headers):
        raise ValueError("CSV file has no header row.")

    headers: list[str] = []
    seen: dict[str, int] = {}
    for index, raw in enumerate(raw_headers):
        name = raw.strip() or f"Column {index + 1}"
        if name in seen:
            seen[name] += 1
            name = f"{name} ({seen[name]})"
        else:
            seen[name] = 1
        headers.append(name)

    rows: list[dict[str, str]] = []
    for raw_row in reader:
        if not any(cell.strip() for cell in raw_row):
            continue
        padded = raw_row + [""] * max(0, len(headers) - len(raw_row))
        rows.append({headers[i]: padded[i] for i in range(len(headers))})

    if not rows:
        raise ValueError("CSV file has headers but no product rows.")
    return ParsedCsv(tuple(headers), tuple(rows))


def _find_header(headers: tuple[str, ...], aliases: tuple[str, ...], *, prefix: str = "") -> str:
    by_norm = {_norm(h): h for h in headers}
    for alias in aliases:
        match = by_norm.get(_norm(alias))
        if match:
            return match
    if prefix:
        norm_prefix = _norm(prefix)
        for h in headers:
            if _norm(h).startswith(norm_prefix):
                return h
    return ""


def detect_preset(headers: tuple[str, ...]) -> PresetName:
    """Detect whether headers match Not Another POS, Square POS, or Shopify POS."""
    normed = {_norm(h) for h in headers}
    square_hits = sum(
        1
        for sig in ("token", "item name", "variation name", "gtin", "reporting category")
        if sig in normed
    )
    if any(h.startswith("current quantity") for h in normed):
        square_hits += 1
    shopify_hits = sum(
        1
        for sig in ("handle", "title", "variant sku", "variant price", "variant inventory qty", "variant barcode", "variant taxable")
        if sig in normed
    )
    native_hits = sum(
        1
        for sig in ("key", "name", "price", "category", "weighed", "voucher ok", "tax", "hidden")
        if sig in normed
    )
    if shopify_hits >= 2 and shopify_hits >= square_hits and shopify_hits >= native_hits:
        return "shopify"
    if square_hits >= 2 and square_hits >= native_hits:
        return "square"
    if native_hits >= 2:
        return "native"
    return "custom"


def build_mapping(headers: tuple[str, ...], preset: PresetName) -> dict[str, str]:
    """Build a field -> CSV header mapping for the given preset."""
    if preset == "square":
        key_col = _find_header(headers, ("sku", "token", "key"))
        code_col = _find_header(headers, ("token", "code", "short code")) if _norm(key_col) == "sku" else _find_header(headers, ("sku", "code", "short code"))
        if code_col == key_col:
            code_col = ""
        return {
            "key": key_col,
            "name": _find_header(headers, ("item name", "name", "title")),
            "price": _find_header(headers, ("price", "default unit price", "unit price")),
            "category": _find_header(headers, ("category", "reporting category")),
            "weighed": _find_header(headers, ("weighed", "sold by weight")),
            "unit": _find_header(headers, ("unit", "sellable unit", "unit and precision")),
            "stock": _find_header(headers, ("current quantity", "stock", "quantity"), prefix="current quantity"),
            "voucher_ok": _find_header(headers, ("voucher ok", "voucher_ok", "voucher")),
            "tax": _find_header(headers, ("tax", "tax rate", "tax_rate")),
            "hidden": _find_header(headers, ("archived", "hidden")),
            "barcode": _find_header(headers, ("gtin", "barcode", "upc", "ean")),
            "code": code_col,
        }

    if preset == "shopify":
        key_col = _find_header(headers, ("variant sku", "handle", "sku", "key"))
        code_col = _find_header(headers, ("handle", "code", "short code")) if _norm(key_col) != "handle" else ""
        return {
            "key": key_col,
            "name": _find_header(headers, ("title", "name", "item name")),
            "price": _find_header(headers, ("variant price", "price")),
            "category": _find_header(headers, ("type", "product category", "category")),
            "weighed": _find_header(headers, ("weighed", "sold by weight")),
            "unit": _find_header(headers, ("unit", "variant weight unit")),
            "stock": _find_header(headers, ("variant inventory qty", "stock", "quantity")),
            "voucher_ok": _find_header(headers, ("voucher ok", "voucher_ok", "voucher")),
            "tax": _find_header(headers, ("variant taxable", "tax", "tax rate")),
            "hidden": _find_header(headers, ("status", "archived", "hidden")),
            "barcode": _find_header(headers, ("variant barcode", "barcode", "gtin", "upc")),
            "code": code_col,
        }

    # Native or custom: match canonical names and common aliases.
    return {
        "key": _find_header(headers, ("key", "product key", "id", "sku", "handle", "token")),
        "name": _find_header(headers, ("name", "product name", "item name", "title")),
        "price": _find_header(headers, ("price", "unit price", "variant price", "sell price")),
        "category": _find_header(headers, ("category", "department", "type")),
        "weighed": _find_header(headers, ("weighed", "sold by weight", "by weight")),
        "unit": _find_header(headers, ("unit", "measure")),
        "stock": _find_header(headers, ("stock", "stock count", "quantity", "qty", "current quantity"), prefix="current quantity"),
        "voucher_ok": _find_header(headers, ("voucher ok", "voucher_ok", "voucher", "voucher eligible")),
        "tax": _find_header(headers, ("tax", "tax key", "tax rate", "tax_rate", "variant taxable")),
        "hidden": _find_header(headers, ("hidden", "archived", "status")),
        "barcode": _find_header(headers, ("barcode", "gtin", "upc", "ean", "variant barcode")),
        "code": _find_header(headers, ("code", "short code", "lookup code", "plu")),
    }


def auto_map_headers(headers: tuple[str, ...]) -> tuple[PresetName, dict[str, str]]:
    """Detect the best header preset and return (preset_name, mapping)."""
    preset = detect_preset(headers)
    return preset, build_mapping(headers, preset)


def _parse_bool(raw: str, *, field_name: str, header: str) -> bool:
    text = raw.strip().casefold()
    if not text:
        return False
    if field_name == "hidden" and _norm(header) == "status":
        if text == "active":
            return False
        if text in ("archived", "draft"):
            return True
    if text in _TRUE_VALUES:
        return True
    if text in _FALSE_VALUES:
        return False
    raise ValueError(f"Unrecognized yes/no value '{raw.strip()}'")


def _parse_price(raw: str) -> int:
    text = raw.strip()
    if not text:
        raise ValueError("Missing price")
    if text.startswith("$"):
        text = text[1:].strip()
    if text.startswith("-"):
        raise ValueError(f"Negative price '{raw.strip()}'")
    try:
        return parse_decimal(text, 2)
    except ValueError as error:
        if "too many decimal places" in str(error):
            raise ValueError(f"Too many decimal places in price '{raw.strip()}'") from error
        raise ValueError(f"Invalid price '{raw.strip()}'") from error


def _parse_stock(raw: str) -> int | None:
    text = raw.strip()
    if not text:
        return None
    if text.startswith("-"):
        raise ValueError(f"Negative stock '{text}'")
    try:
        return parse_decimal(text, 3)
    except ValueError as error:
        if "too many decimal places" in str(error):
            raise ValueError(f"Too many decimal places in stock '{text}'") from error
        raise ValueError(f"Invalid stock count '{text}'") from error


def _parse_tax(raw: str, *, header: str, valid_tax_keys: frozenset[str]) -> str:
    text = raw.strip()
    if not text:
        return ""
    lowered = text.casefold()
    if _norm(header) == "variant taxable":
        if lowered in _TRUE_VALUES:
            return ""
        if lowered in _FALSE_VALUES:
            return NO_TAX
        raise ValueError(f"Invalid taxable flag '{text}'")
    if lowered == NO_TAX:
        return NO_TAX
    if text in valid_tax_keys:
        return text
    raise ValueError(f"Unknown tax rate key '{text}'")


def validate_import(
    parsed: ParsedCsv,
    mapping: Mapping[str, str],
    existing_products: Mapping[str, Product],
    valid_tax_keys: Iterable[str],
    mode: ImportMode = "upsert",
) -> DryRunResult:
    """Validate every CSV row without touching the database."""
    tax_keys = frozenset(valid_tax_keys)
    new_products: list[Product] = []
    updated_products: list[Product] = []
    unchanged_count = 0
    errors: list[RowError] = []
    preview_rows: list[PreviewRow] = []

    name_col = mapping.get("name", "")
    price_col = mapping.get("price", "")
    if not name_col:
        errors.append(RowError(1, "name", "Name column is not mapped.", "Map a CSV column to Name."))
    if not price_col:
        errors.append(RowError(1, "price", "Price column is not mapped.", "Map a CSV column to Price."))
    if errors:
        return DryRunResult((), (), 0, tuple(errors), ())

    seen_keys: dict[str, int] = {}
    key_col = mapping.get("key", "")
    category_col = mapping.get("category", "")
    weighed_col = mapping.get("weighed", "")
    unit_col = mapping.get("unit", "")
    stock_col = mapping.get("stock", "")
    voucher_col = mapping.get("voucher_ok", "")
    tax_col = mapping.get("tax", "")
    hidden_col = mapping.get("hidden", "")
    barcode_col = mapping.get("barcode", "")
    code_col = mapping.get("code", "")

    for idx, row in enumerate(parsed.rows, start=2):
        row_errors: list[RowError] = []

        name = " ".join(row.get(name_col, "").split())
        if not name:
            row_errors.append(RowError(idx, "name", "Missing product name.", "Enter a product name on this row."))

        if key_col:
            key = row.get(key_col, "").strip()
            if not key:
                row_errors.append(RowError(idx, "key", "Missing product key.", "Enter a unique product key or unmap Key to auto-generate."))
        else:
            key = _slugify(name)
            if name and not key:
                row_errors.append(RowError(idx, "key", "Could not generate a key from the product name.", "Map a Key column or use letters/digits in the name."))

        if key:
            if key in seen_keys:
                row_errors.append(
                    RowError(
                        idx,
                        "key",
                        f"Duplicate product key '{key}' (already on row {seen_keys[key]}).",
                        "Make every product key unique in the CSV file.",
                    )
                )
            else:
                seen_keys[key] = idx

        price_cents = 0
        raw_price = row.get(price_col, "")
        try:
            price_cents = _parse_price(raw_price)
        except ValueError as err:
            fix = (
                "Use at most two decimal places, such as 6.50."
                if "decimal" in str(err)
                else "Enter 0 or a positive price, such as 6.50."
            )
            row_errors.append(RowError(idx, "price", str(err) + ".", fix))

        category = row.get(category_col, "").strip() if category_col else ""
        if not category:
            category = existing_products[key].category if key in existing_products else _DEFAULT_CATEGORY

        unit = row.get(unit_col, "").strip() if unit_col else ""
        weighed = False
        if weighed_col:
            try:
                weighed = _parse_bool(row.get(weighed_col, ""), field_name="weighed", header=weighed_col)
            except ValueError as err:
                row_errors.append(RowError(idx, "weighed", str(err) + ".", "Use true/false or yes/no."))
        elif unit_col and _norm(unit_col) != "variant weight unit" and unit.casefold() in _WEIGHT_UNITS:
            weighed = True

        if weighed and not unit:
            unit = "kg"

        stock: int | None = None
        if stock_col:
            try:
                stock = _parse_stock(row.get(stock_col, ""))
            except ValueError as err:
                fix = (
                    "Use at most three decimal places, such as 1.25."
                    if "decimal" in str(err)
                    else "Enter 0 or a positive number, or leave blank."
                )
                row_errors.append(RowError(idx, "stock", str(err) + ".", fix))

        voucher_ok = False
        if voucher_col:
            try:
                voucher_ok = _parse_bool(row.get(voucher_col, ""), field_name="voucher_ok", header=voucher_col)
            except ValueError as err:
                row_errors.append(RowError(idx, "voucher_ok", str(err) + ".", "Use true/false or yes/no."))

        tax = ""
        if tax_col:
            try:
                tax = _parse_tax(row.get(tax_col, ""), header=tax_col, valid_tax_keys=tax_keys)
            except ValueError as err:
                allowed = ", ".join(sorted(tax_keys)) or "none"
                row_errors.append(
                    RowError(
                        idx,
                        "tax",
                        str(err) + ".",
                        f"Use blank, 'none', or: {allowed}.",
                    )
                )

        hidden = False
        if hidden_col:
            try:
                hidden = _parse_bool(row.get(hidden_col, ""), field_name="hidden", header=hidden_col)
            except ValueError as err:
                row_errors.append(RowError(idx, "hidden", str(err) + ".", "Use true/false, yes/no, or active/archived."))

        barcode = row.get(barcode_col, "").strip() if barcode_col else ""
        code = row.get(code_col, "").strip() if code_col else ""

        if key and key in existing_products and mode == "add_only":
            row_errors.append(
                RowError(
                    idx,
                    "key",
                    f"Product key '{key}' already exists.",
                    "Switch to 'Update and add' mode or use a new key.",
                )
            )

        if row_errors:
            errors.extend(row_errors)
            first = row_errors[0]
            preview_rows.append(
                PreviewRow(
                    idx,
                    "error",
                    key or "(missing)",
                    name or "(missing)",
                    raw_price.strip() or "-",
                    f"{first.column}: {first.message} {first.fix}",
                )
            )
            continue

        existing = existing_products.get(key)
        product = Product(
            key=key,
            name=name,
            price=price_cents,
            category=category,
            weighed=weighed,
            unit=unit,
            stock=stock,
            voucher_ok=voucher_ok,
            tax=tax,
            hidden=hidden,
            tare=existing.tare if (existing is not None and weighed) else 0,
            barcode=barcode,
            code=code,
        )
        if existing is None:
            new_products.append(product)
            detail = f"New · {category}" + (f" · stock {quantity_text(stock)}" if stock is not None else "")
            preview_rows.append(PreviewRow(idx, "add", key, name, money(price_cents), detail))
        elif existing == product:
            unchanged_count += 1
            preview_rows.append(PreviewRow(idx, "unchanged", key, name, money(price_cents), "No changes"))
        else:
            updated_products.append(product)
            changes: list[str] = []
            if existing.price != product.price:
                changes.append(f"price {money(existing.price)} -> {money(product.price)}")
            if existing.name != product.name:
                changes.append("renamed")
            if existing.category != product.category:
                changes.append(f"category {product.category}")
            if existing.stock != product.stock:
                changes.append("stock")
            if existing.tax != product.tax:
                changes.append("tax")
            if existing.barcode != product.barcode or existing.code != product.code:
                changes.append("codes")
            if not changes:
                changes.append("details updated")
            preview_rows.append(PreviewRow(idx, "update", key, name, money(price_cents), "Update · " + ", ".join(changes)))

    return DryRunResult(
        tuple(new_products),
        tuple(updated_products),
        unchanged_count,
        tuple(errors),
        tuple(preview_rows),
    )
