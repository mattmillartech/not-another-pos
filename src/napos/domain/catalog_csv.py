"""Pure-Python CSV catalog import, preset auto-mapping, dry-run validation, and export.

No Qt imports belong here. Prices are parsed into whole cents and stock counts
into thousandths using `parse_decimal`.
"""

from __future__ import annotations

import csv
import io
import re
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any, Literal

from .money import active_currency, money, parse_decimal, quantity_text
from .sale import Product, pack_problem, part_of_a_piece, supplier_problem
from .tax import NO_TAX

MAX_CSV_BYTES = 5 * 1024 * 1024  # 5 MiB limit for offline till safety

CANONICAL_HEADERS: tuple[str, ...] = (
    "key",
    "name",
    "price",
    "cost",
    "category",
    "weighed",
    "unit",
    "stock",
    "low_stock_threshold",
    "voucher_ok",
    "tax",
    "hidden",
    "barcode",
    "code",
    "tare",
    "picture",
    "group_name",
    "size_label",
    "supplier",
    "pack_name",
    "pack_size",
    "pack_price",
    "decimals",
)

FIELD_LABELS: dict[str, str] = {
    "key": "Key",
    "name": "Name (required)",
    "price": "Price (required)",
    "cost": "Unit cost",
    "category": "Category",
    "weighed": "Sold by weight",
    "unit": "Unit",
    "stock": "Stock count",
    "low_stock_threshold": "Low stock alert",
    "voucher_ok": "Eligible for",
    "tax": "Tax rate key",
    "hidden": "Hidden",
    "barcode": "Barcode",
    "code": "Short code",
    "tare": "Container weight",
    "picture": "Picture file",
    "group_name": "Group name",
    "size_label": "Option label",
    "supplier": "Supplier",
    "pack_name": "Pack name",
    "pack_size": "Pieces in a pack",
    "pack_price": "Pack price",
    "decimals": "Decimal quantities",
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
_WEIGHT_UNITS = {"kg": "kg", "g": "g", "lb": "lb", "lbs": "lb", "oz": "oz", "mg": "mg"}
_PIECE_UNITS = frozenset({"each", "ea", "item", "per item", "piece", "unit"})
_DEFAULT_CATEGORY = "Food"
MAX_PRICE = 100_000_000  # cents
MAX_COUNT = 1_000_000_000  # thousandths
# What a spreadsheet makes of a long barcode: 5.01235E+12. The lost digits cannot be recovered.
_EXPONENT = re.compile(r"\d+(\.\d+)?E\+\d+|\d+\.\d+E\d+", re.IGNORECASE)

_TRUE_VALUES = frozenset({"true", "yes", "y", "1"})
_FALSE_VALUES = frozenset({"false", "no", "n", "0"})


@dataclass(frozen=True)
class ParsedCsv:
    headers: tuple[str, ...]
    rows: tuple[dict[str, str], ...]
    numbers: tuple[int, ...] = ()  # the spreadsheet row of each; blank rows are left out but still counted
    too_long: Mapping[int, int] = field(default_factory=dict)  # spreadsheet row: cells, where more than headers

    samples: dict[str, str] = field(default_factory=dict, init=False, compare=False, repr=False)

    def __post_init__(self) -> None:
        """Collect mapping hints once on the CSV parsing thread."""
        remaining = set(self.headers)
        for row in self.rows:
            if not remaining:
                break
            for column in tuple(remaining):
                if value := row.get(column, "").strip():
                    self.samples[column] = value
                    remaining.remove(column)

    def number(self, index: int) -> int:
        return self.numbers[index] if self.numbers else index + 2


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
    stock_counts: Mapping[str, int] = field(default_factory=dict)  # new counts for products already counted
    skipped: int = 0  # rows that hold only a picture

    @property
    def can_commit(self) -> bool:
        return not self.errors and bool(self.new_products or self.updated_products)

    @property
    def commit_products(self) -> tuple[Product, ...]:
        return (*self.new_products, *self.updated_products)


def sanitize_csv_cell(value: str) -> str:
    """Put an apostrophe before text a spreadsheet would run as a formula. `plain_csv_cell` takes it off."""
    return "'" + value if value.startswith((*_FORMULA_PREFIXES, "'")) else value


def plain_csv_cell(value: str) -> str:
    """The text as it was before `sanitize_csv_cell`."""
    return value[1:] if value.startswith("'") and value[1:].startswith((*_FORMULA_PREFIXES, "'")) else value


def _norm(header: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", header.strip().casefold()).strip()


def _slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.strip().casefold()).strip("-")
    return slug[:40]


def _format_price(cents: int) -> str:
    decimals = active_currency().decimals
    if decimals == 0:
        return str(cents)
    whole, part = divmod(cents, 10**decimals)
    return f"{whole}.{part:0{decimals}d}"


def _price_fix(error: ValueError, *, kind: str, example_minor: int) -> str:
    decimals = active_currency().decimals
    example = _format_price(example_minor)
    decimal_err = "decimal" in str(error)
    if decimals == 0:
        if kind == "pack_price":
            return "Enter a whole-number price without decimal places."
        if decimal_err:
            return f"Use a whole number without decimal places, such as {example}."
        if kind == "cost":
            return "Enter 0 or a positive whole number, or leave blank."
        return f"Enter 0 or a positive whole number, such as {example}."
    places_word = "two" if decimals == 2 else str(decimals)
    if kind == "pack_price":
        return f"Enter a price with at most {places_word} decimal places."
    if decimal_err:
        return f"Use at most {places_word} decimal places, such as {example}."
    if kind == "cost":
        return "Enter 0 or a positive unit cost, or leave blank."
    return f"Enter 0 or a positive price, such as {example}."


def starter_template_csv() -> str:
    """Return a canonical UTF-8 starter CSV template with sample products."""
    samples = (
        Product(
            "apple-pie",
            "Apple pie",
            1450,
            "Food",
            stock=10000,
            barcode="0123456789012",
            code="101",
            low_stock_threshold=3000,
        ),
        Product("sourdough", "Sourdough loaf", 725, "Food", stock=6000, code="102", low_stock_threshold=5000),
        Product("cheddar-kg", "Aged cheddar", 2150, "By weight", weighed=True, unit="kg", tax="none", code="201"),
        Product("canvas-tote", "Canvas tote", 950, "Gifts", barcode="0123456789098", code="301"),
    )
    return export_catalog_csv(samples)


def _names(eligible: frozenset[str], methods: Mapping[str, str]) -> str:
    return "; ".join(name for key, name in methods.items() if key in eligible)


def export_catalog_csv(
    products: Iterable[Product],
    methods: Mapping[str, str] | None = None,
    picture_files: Mapping[str, str] | None = None,
) -> str:
    """Export products in the canonical UTF-8 CSV format.

    `methods` names the ways of paying that are for marked products only, by key. A product is
    written with those it is marked for.
    """
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(CANONICAL_HEADERS)
    for p in products:
        writer.writerow(
            [
                sanitize_csv_cell(p.key),
                sanitize_csv_cell(p.name),
                _format_price(p.price),
                "" if p.cost is None else _format_price(p.cost),
                sanitize_csv_cell(p.category),
                "true" if p.weighed else "false",
                sanitize_csv_cell(p.unit),
                "" if p.stock is None else quantity_text(p.stock),
                "" if p.low_stock_threshold is None else quantity_text(p.low_stock_threshold),
                sanitize_csv_cell(_names(p.eligible, methods or {})) or "false",
                sanitize_csv_cell(p.tax),
                "true" if p.hidden else "false",
                sanitize_csv_cell(p.barcode),
                sanitize_csv_cell(p.code),
                quantity_text(p.tare) if p.tare else "",
                sanitize_csv_cell((picture_files or {}).get(p.key, "")),
                sanitize_csv_cell(p.group_name),
                sanitize_csv_cell(p.size_label),
                sanitize_csv_cell(p.supplier),
                sanitize_csv_cell(p.pack_name),
                str(p.pack_size) if p.pack_size else "",
                _format_price(p.pack_price) if p.pack_size else "",
                "true" if p.decimals else "false",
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

    reader = csv.reader(io.StringIO(text, newline=""), strict=True)  # a quote left open is an error
    try:
        raw_headers, *raw_rows = reader
    except csv.Error as error:
        raise ValueError(f"CSV file cannot be read near line {reader.line_num}: {error}.") from error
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
    numbers: list[int] = []
    too_long: dict[int, int] = {}
    for number, raw_row in enumerate(raw_rows, start=2):
        if not any(cell.strip() for cell in raw_row):
            continue
        numbers.append(number)
        if len(raw_row) > len(headers):  # its values may be under the wrong headers
            too_long[number] = len(raw_row)
        padded = raw_row + [""] * max(0, len(headers) - len(raw_row))
        rows.append({headers[i]: padded[i] for i in range(len(headers))})

    if not rows:
        raise ValueError("CSV file has headers but no product rows.")
    return ParsedCsv(tuple(headers), tuple(rows), tuple(numbers), too_long)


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
        1 for sig in ("token", "item name", "variation name", "gtin", "reporting category") if sig in normed
    )
    if any(h.startswith("current quantity") for h in normed):
        square_hits += 1
    shopify_hits = sum(
        1
        for sig in (
            "handle",
            "title",
            "variant sku",
            "variant price",
            "variant inventory qty",
            "variant barcode",
            "variant taxable",
        )
        if sig in normed
    )
    native_hits = sum(
        1 for sig in ("key", "name", "price", "category", "weighed", "voucher ok", "tax", "hidden") if sig in normed
    )
    if shopify_hits >= 2 and shopify_hits >= square_hits and shopify_hits >= native_hits:
        return "shopify"
    if square_hits >= 2 and square_hits >= native_hits:
        return "square"
    if native_hits >= 2:
        return "native"
    return "custom"


def _selling_columns(headers: tuple[str, ...]) -> dict[str, str]:
    """The columns for packs and decimal quantities. Other tills have none, so only our own names match."""
    return {
        "pack_name": _find_header(headers, ("pack name", "pack_name")),
        "pack_size": _find_header(headers, ("pack size", "pack_size", "pieces in a pack")),
        "pack_price": _find_header(headers, ("pack price", "pack_price")),
        "decimals": _find_header(headers, ("decimals", "decimal quantities")),
    }


def build_mapping(headers: tuple[str, ...], preset: PresetName) -> dict[str, str]:
    """Build a field -> CSV header mapping for the given preset."""
    if preset == "square":
        key_col = _find_header(headers, ("sku", "token", "key"))
        code_col = (
            _find_header(headers, ("token", "code", "short code"))
            if _norm(key_col) == "sku"
            else _find_header(headers, ("sku", "code", "short code"))
        )
        if code_col == key_col:
            code_col = ""
        return {
            "key": key_col,
            "name": _find_header(headers, ("item name", "name", "title")),
            "price": _find_header(headers, ("price", "default unit price", "unit price")),
            "cost": _find_header(headers, ("unit cost", "default unit cost", "cost", "cost per item")),
            "category": _find_header(headers, ("category", "reporting category")),
            "weighed": _find_header(headers, ("weighed", "sold by weight")),
            "unit": _find_header(headers, ("unit", "sellable unit", "unit and precision")),
            "stock": _find_header(headers, ("current quantity", "stock", "quantity"), prefix="current quantity"),
            "low_stock_threshold": _find_header(
                headers,
                ("stock alert count", "low stock threshold", "low_stock_threshold", "low stock alert", "reorder point"),
                prefix="stock alert count",
            ),
            "voucher_ok": _find_header(headers, ("voucher ok", "voucher_ok", "voucher")),
            "tax": _find_header(headers, ("tax", "tax rate", "tax_rate")),
            "hidden": _find_header(headers, ("archived", "hidden")),
            "barcode": _find_header(headers, ("gtin", "barcode", "upc", "ean")),
            "code": code_col,
            "tare": _find_header(headers, ("tare", "container weight")),
            "picture": _find_header(headers, ("picture", "picture file")),
            "group_name": _find_header(headers, ("group name", "group_name", "group")),
            "size_label": _find_header(headers, ("size label", "size_label", "size", "option label")),
            "supplier": _find_header(headers, ("supplier",)),
            **_selling_columns(headers),
        }

    if preset == "shopify":
        key_col = _find_header(headers, ("variant sku", "handle", "sku", "key"))
        return {
            "key": key_col,
            "name": _find_header(headers, ("title", "name", "item name")),
            "price": _find_header(headers, ("variant price", "price")),
            "cost": _find_header(headers, ("cost per item", "variant cost", "cost", "unit cost")),
            "category": _find_header(headers, ("type", "product category", "category")),
            "weighed": _find_header(headers, ("weighed", "sold by weight")),
            "unit": _find_header(headers, ("unit",)),  # the variant weight unit is for shipping
            "stock": _find_header(headers, ("variant inventory qty", "stock", "quantity")),
            "low_stock_threshold": _find_header(
                headers,
                (
                    "reorder point",
                    "variant reorder point",
                    "low stock threshold",
                    "low_stock_threshold",
                    "low stock alert",
                    "stock alert count",
                ),
            ),
            "voucher_ok": _find_header(headers, ("voucher ok", "voucher_ok", "voucher")),
            "tax": _find_header(headers, ("variant taxable", "tax", "tax rate")),
            "hidden": _find_header(headers, ("status", "archived", "hidden")),
            "barcode": _find_header(headers, ("variant barcode", "barcode", "gtin", "upc")),
            "code": _find_header(headers, ("code", "short code")),  # one handle covers every variant
            "tare": _find_header(headers, ("tare", "container weight")),
            "picture": _find_header(headers, ("picture", "picture file")),
            "group_name": _find_header(headers, ("group name", "group_name", "group")),
            "size_label": _find_header(headers, ("size label", "size_label", "size", "option label")),
            "supplier": _find_header(headers, ("supplier",)),
            **_selling_columns(headers),
        }

    # Native or custom: match canonical names and common aliases.
    return {
        "key": _find_header(headers, ("key", "product key", "id", "sku", "handle", "token")),
        "name": _find_header(headers, ("name", "product name", "item name", "title")),
        "price": _find_header(headers, ("price", "unit price", "variant price", "sell price")),
        "cost": _find_header(headers, ("cost", "unit cost", "cost per item", "default unit cost", "wholesale cost")),
        "category": _find_header(headers, ("category", "department", "type")),
        "weighed": _find_header(headers, ("weighed", "sold by weight", "by weight")),
        "unit": _find_header(headers, ("unit", "measure")),
        "stock": _find_header(
            headers, ("stock", "stock count", "quantity", "qty", "current quantity"), prefix="current quantity"
        ),
        "low_stock_threshold": _find_header(
            headers,
            (
                "low_stock_threshold",
                "low stock threshold",
                "low stock alert",
                "low alert",
                "stock alert count",
                "reorder point",
                "variant reorder point",
            ),
            prefix="stock alert count",
        ),
        "voucher_ok": _find_header(headers, ("voucher ok", "voucher_ok", "voucher", "voucher eligible")),
        "tax": _find_header(headers, ("tax", "tax key", "tax rate", "tax_rate", "variant taxable")),
        "hidden": _find_header(headers, ("hidden", "archived", "status")),
        "barcode": _find_header(headers, ("barcode", "gtin", "upc", "ean", "variant barcode")),
        "code": _find_header(headers, ("code", "short code", "lookup code", "plu")),
        "tare": _find_header(headers, ("tare", "container weight")),
        "picture": _find_header(headers, ("picture", "picture file")),
        "group_name": _find_header(headers, ("group name", "group_name", "group", "parent")),
        "size_label": _find_header(headers, ("size label", "size_label", "size", "option label", "variant", "option")),
        "supplier": _find_header(headers, ("supplier",)),
        **_selling_columns(headers),
    }


def auto_map_headers(headers: tuple[str, ...]) -> tuple[PresetName, dict[str, str]]:
    """Detect the best header preset and return (preset_name, mapping)."""
    preset = detect_preset(headers)
    return preset, build_mapping(headers, preset)


def _parse_bool(raw: str, *, field_name: str, header: str) -> bool:
    text = raw.strip().casefold()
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


def _strip_currency_symbol(text: str) -> str:
    spec = active_currency()
    for sym in (spec.symbol, "$"):
        if sym and text.startswith(sym):
            return text[len(sym) :].strip()
        if sym and spec.placement == "suffix" and text.endswith(sym):
            return text[: -len(sym)].strip()
    return text


def _parse_price(raw: str) -> int:
    text = raw.strip()
    if not text:
        raise ValueError("Missing price")
    text = _strip_currency_symbol(text)
    if text.startswith("-"):
        raise ValueError(f"Negative price '{raw.strip()}'")
    try:
        cents = parse_decimal(text, active_currency().decimals)
    except ValueError as error:
        if "too many decimal places" in str(error):
            raise ValueError(f"Too many decimal places in price '{raw.strip()}'") from error
        raise ValueError(f"Invalid price '{raw.strip()}'") from error
    if cents > MAX_PRICE:
        raise ValueError(f"Price '{raw.strip()}' is too high")
    return cents


def _parse_cost(raw: str, *, rounded: bool = False) -> int | None:
    """Unit cost in minor units, or None for blank. `rounded` takes more decimal places, to the nearest minor unit."""
    text = raw.strip()
    if not text:
        return None
    text = _strip_currency_symbol(text)
    if text.startswith("-"):
        raise ValueError(f"Negative unit cost '{raw.strip()}'")
    decimals = active_currency().decimals
    places = max(len(text.partition(".")[2]), decimals) if rounded else decimals
    try:
        step = int(10 ** (places - decimals))
        cents = (parse_decimal(text, places) + step // 2) // step  # halves up
    except ValueError as error:
        if "too many decimal places" in str(error):
            raise ValueError(f"Too many decimal places in unit cost '{raw.strip()}'") from error
        raise ValueError(f"Invalid unit cost '{raw.strip()}'") from error
    if cents > MAX_PRICE:
        raise ValueError(f"Unit cost '{raw.strip()}' is too high")
    return cents


def _parse_eligible(raw: str, methods: Mapping[str, str]) -> frozenset[str]:
    """The keys of the methods named, with semicolons between them. Yes means all of them, and no means none."""
    text = raw.strip()
    if text.casefold() in _FALSE_VALUES or text.casefold() == "none":
        return frozenset()
    if text.casefold() in _TRUE_VALUES:
        if not methods:
            raise ValueError("There is no payment method for marked products on this till")
        return frozenset(methods)
    by_name = {name.casefold(): key for key, name in methods.items()}
    found = set()
    for name in filter(None, (" ".join(part.split()) for part in text.split(";"))):
        if name.casefold() not in by_name:
            raise ValueError(f"No payment method for marked products is called '{name}'")
        found.add(by_name[name.casefold()])
    return frozenset(found)


def _parse_count(raw: str, what: str) -> int:
    text = raw.strip()
    digits = text.removeprefix("-")
    try:
        count = parse_decimal(digits, 3)
    except ValueError as error:
        if "too many decimal places" in str(error):
            raise ValueError(f"Too many decimal places in {what} '{text}'") from error
        raise ValueError(f"Invalid {what} '{text}'") from error
    if count > MAX_COUNT:
        raise ValueError(f"The {what} '{text}' is too high")
    return -count if text.startswith("-") else count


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


@dataclass
class _Row:
    """One product row of the file, with what its other-till format leaves to be worked out."""

    number: int
    cells: dict[str, str]
    key: str
    name: str
    group_name: str = ""
    size_label: str = ""
    product: Product | None = None
    barcode: str = ""
    code: str = ""
    errors: list[RowError] = field(default_factory=list)

    def fail(self, column: str, message: str, fix: str) -> None:
        self.errors.append(RowError(self.number, column, message, fix))


def _source_rows(parsed: ParsedCsv, mapping: Mapping[str, str], source: PresetName) -> tuple[list[_Row], int]:
    """The product rows with their keys and names, and how many picture-only rows were left out.

    Square lists each variation of an item on its own row. Shopify writes the
    title, type and status only on a product's first row, and adds rows that
    hold only a picture. In both the SKU may be blank.
    """
    headers = parsed.headers
    key_col, name_col = mapping.get("key", ""), mapping.get("name", "")
    rows: list[_Row] = []
    skipped = 0
    variation = _find_header(headers, ("variation name",)) if source == "square" else ""
    cleaned = [{header: plain_csv_cell(cell.strip()) for header, cell in row.items()} for row in parsed.rows]
    variations = Counter(" ".join(row.get(name_col, "").split()) for row in cleaned)
    handle = _find_header(headers, ("handle",)) if source == "shopify" else ""
    shared = [
        h for h in (_find_header(headers, (alias,)) for alias in ("title", "type", "product category", "status")) if h
    ]
    if supplier := mapping.get("supplier"):  # filled on the first row only, like the title
        shared.append(supplier)
    options = [h for h in (_find_header(headers, (f"option{n} value",)) for n in (1, 2, 3)) if h]
    own = [h for h in (_find_header(headers, (alias,)) for alias in ("title", "variant sku", "variant price")) if h]
    first: dict[str, dict[str, str]] = {}  # the first row of each Shopify product

    for index, row in enumerate(cleaned):
        chosen: list[str] = []
        if handle and row[handle]:
            if not any(row[h] for h in (*own, *options)):
                skipped += 1
                continue
            parent = first.setdefault(row[handle], row)
            row.update({h: row[h] or parent[h] for h in shared})
            chosen = [row[h] for h in options if row[h] and row[h].casefold() != "default title"]
        name = " ".join(row.get(name_col, "").split())
        choice = row[variation] if variation else ""
        # "Regular" is what Square calls the only variation of an item that has none.
        if choice and (choice.casefold() != "regular" or variations[name] > 1):
            chosen = [choice]
        if key_col:
            key = row.get(key_col, "")
            if source == "shopify":
                key = key.removeprefix("'")  # Shopify's own mark for text
            if not key and handle:
                key = "-".join([row[handle], *filter(None, (_slugify(value) for value in chosen))])
            elif not key and source == "square":
                key = row.get(_find_header(headers, ("token",)), "")
        else:
            key = ""
        if chosen and name and _norm(name_col) in ("title", "item name"):
            group_name = name
            size_label = " / ".join(" ".join(value.split()) for value in chosen)
        else:
            group_name, size_label = "", ""
        if not key_col:
            key = _slugify(f"{name}-{size_label}" if size_label else name)
        rows.append(_Row(parsed.number(index), row, key, name, group_name, size_label))
    return rows, skipped


def _read_row(
    row: _Row,
    mapping: Mapping[str, str],
    base: Product | None,
    tax_keys: frozenset[str],
    methods: Mapping[str, str],
    picture_loader: Callable[[str], bytes] | None,
    source: PresetName,
) -> None:
    """Work out the product a row describes, starting from the one the till has.

    Only mapped columns change anything. A blank barcode, code, tax rate, group,
    size or supplier is a value: none, or the till's default tax. Any other blank
    cell leaves the product as it is.
    """

    def cell(name: str) -> str:
        return row.cells.get(mapping.get(name, ""), "")

    def flag(name: str) -> bool | None:
        if not cell(name):
            return None
        try:
            return _parse_bool(cell(name), field_name=name, header=mapping[name])
        except ValueError as error:
            fix = "Use true/false, yes/no, or active/archived." if name == "hidden" else "Use true/false or yes/no."
            row.fail(name, f"{error}.", fix)
            return None

    def count(name: str, what: str, allowed: int | None) -> int | None:
        """A quantity of zero or more. `allowed` may be below zero, as when more was sold than counted."""
        if not cell(name):
            return None
        try:
            value = _parse_count(cell(name), what)
        except ValueError as error:
            decimal = "decimal" in str(error)
            row.fail(name, f"{error}.", "Use at most three decimal places, such as 1.25." if decimal
                     else "Enter 0 or a positive number, or leave blank.")  # fmt: skip
            return None
        if value < 0 and value != allowed:
            row.fail(name, f"Negative {what} '{cell(name)}'.", "Enter 0 or a positive number, or leave blank.")
            return None
        return value

    values: dict[str, Any] = {"name": row.name}
    try:
        values["price"] = _parse_price(cell("price"))
    except ValueError as error:
        row.fail("price", f"{error}.", _price_fix(error, kind="price", example_minor=650))
    if mapping.get("cost"):  # a file without the column leaves each product's cost alone
        try:
            # Shopify keeps costs to more places than money has, such as 3.255.
            values["cost"] = _parse_cost(cell("cost"), rounded=source == "shopify")
        except ValueError as error:
            row.fail("cost", f"{error}.", _price_fix(error, kind="cost", example_minor=325))
    if cell("category").casefold() == "favourites" and not (base and base.category.casefold() == "favourites"):
        row.fail("category", "Favourites is the till's own tab.", "Give the product another category.")
    elif cell("category"):
        values["category"] = cell("category")
    if mapping.get("group_name"):
        values["group_name"] = " ".join(cell("group_name").split())
    elif row.group_name:
        values["group_name"] = row.group_name
    if mapping.get("size_label"):
        values["size_label"] = " ".join(cell("size_label").split())
    elif row.size_label:
        values["size_label"] = row.size_label
    if mapping.get("supplier"):  # a file without the column leaves each product's supplier alone
        values["supplier"] = " ".join(cell("supplier").split())
        if problem := supplier_problem(values["supplier"]):
            row.fail("supplier", f"'{values['supplier']}' cannot be a supplier.", problem)
    if (hidden := flag("hidden")) is not None:
        values["hidden"] = hidden
    if cell("voucher_ok"):
        try:
            marked = _parse_eligible(cell("voucher_ok"), methods)
            values["eligible"] = marked | ((base.eligible if base else frozenset()) - set(methods))
        except ValueError as error:
            known = "; ".join(methods.values())
            row.fail("voucher_ok", f"{error}.", f"Use no, or: {known}." if known else "Use no, or leave it blank.")

    # How it is sold: a weighed product has a unit, and only a weighed one has a container weight.
    was_weighed, was_unit = (base.weighed, base.unit) if base else (False, "")
    said = "" if _norm(mapping.get("unit", "")) == "variant weight unit" else cell("unit")
    said = _WEIGHT_UNITS.get(said.casefold(), said)
    by_flag = flag("weighed")
    weighed = by_flag if by_flag is not None else said in _WEIGHT_UNITS if said else was_weighed
    unit = "" if said.casefold() in _PIECE_UNITS else said or (was_unit if weighed == was_weighed else "")
    if weighed:
        unit = unit or "kg"
    changed_unit = (weighed, unit if weighed else "") != (was_weighed, was_unit if was_weighed else "")
    if base and base.stock is not None and changed_unit:
        row.fail(
            "weighed" if weighed != was_weighed else "unit",
            "This product's stock is counted, and the count is in the old unit.",
            "Turn Count stock off in Admin first, or leave how it is sold as it is.",
        )
    values["weighed"], values["unit"] = weighed, unit
    decimals = _read_selling(row, mapping, base, weighed, flag("decimals"), values)
    tare = count("tare", "container weight", None)
    if tare and not weighed:
        row.fail("tare", "Only a product sold by weight has a container weight.", "Leave the container weight blank.")
        tare = 0
    if tare is not None or changed_unit:
        values["tare"] = tare or 0

    stock = count("stock", "stock count", base.stock if base else None)
    if stock is not None:
        # Pieces are whole; an existing fractional count may only pass through unchanged.
        if part_of_a_piece(stock, weighed, decimals) and not (base and stock == base.stock):
            fix = "Use at most two decimal places." if decimals else "Count whole items."
            what = "has too many decimal places" if decimals else "is not a whole number"
            row.fail("stock", f"Stock count '{cell('stock')}' {what}.", fix)
        values["stock"] = stock

    if mapping.get("low_stock_threshold"):
        if cell("low_stock_threshold"):
            threshold = count("low_stock_threshold", "low stock alert", None)
            if threshold is not None:
                if part_of_a_piece(threshold, weighed, decimals):
                    what = "has too many decimal places" if decimals else "is not a whole number"
                    problem = f"Low stock alert '{cell('low_stock_threshold')}' {what}."
                    fix = "Use at most two decimal places." if decimals else "Count whole items."
                    row.fail("low_stock_threshold", problem, fix)
                values["low_stock_threshold"] = threshold
        else:
            values["low_stock_threshold"] = None
    kept = base.low_stock_threshold if base and "low_stock_threshold" not in values else None
    if kept is not None and part_of_a_piece(kept, weighed, decimals):
        values["low_stock_threshold"] = None  # an alert at part of a kilogram means nothing for pieces

    if mapping.get("tax"):
        try:
            tax = _parse_tax(cell("tax"), header=mapping["tax"], valid_tax_keys=tax_keys)
            if _norm(mapping["tax"]) != "variant taxable":
                values["tax"] = tax
            elif cell("tax") and (tax or base is None or base.tax == NO_TAX):
                values["tax"] = tax  # "taxable" does not say which rate, so it never replaces one
        except ValueError as error:
            row.fail("tax", f"{error}.", f"Use blank, 'none', or: {', '.join(sorted(tax_keys)) or 'none'}.")

    row.barcode, row.code = (base.barcode, base.code) if base else ("", "")
    if mapping.get("barcode"):
        row.barcode = values["barcode"] = cell("barcode").removeprefix("'")
    if mapping.get("code"):
        row.code = values["code"] = cell("code")
    for name, text in (("key", row.key), ("barcode", row.barcode), ("code", row.code)):
        if _EXPONENT.fullmatch(text):
            row.fail(
                name,
                f"'{text}' has lost digits: a spreadsheet turned it into a number.",
                "Format the column as text in the spreadsheet and enter it again.",
            )
    if not row.errors and (picture := cell("picture")):
        try:
            if picture_loader is None:
                raise ValueError("Picture files need a CSV folder.")
            values["picture"] = picture_loader(picture)
        except ValueError as error:
            row.fail("picture", str(error), "Use a JPEG, PNG or WebP file inside the CSV folder.")
    if not row.errors:
        row.product = (
            replace(base, **values) if base else Product(**{"category": _DEFAULT_CATEGORY, **values, "key": row.key})
        )


def _read_selling(
    row: _Row,
    mapping: Mapping[str, str],
    base: Product | None,
    weighed: bool,
    said_decimals: bool | None,
    values: dict[str, Any],
) -> bool:
    """Work out the pack and whether quantities have decimals. Returns the latter, as the product will have it.

    A file without a pack column leaves that part of the pack alone; a blank one in a file that has it says
    there is none. What a weighed product cannot have is dropped, unless the file asks for it.
    """

    def cell(name: str) -> str:
        return row.cells.get(mapping.get(name, ""), "")

    mapped = [name for name in ("pack_name", "pack_size", "pack_price") if mapping.get(name)]
    name, size, price = (base.pack_name, base.pack_size, base.pack_price) if base else ("", 0, 0)
    bad = False
    if "pack_name" in mapped:
        name = " ".join(cell("pack_name").split())
    if "pack_size" in mapped:
        text = cell("pack_size")
        size = int(text) if text.isascii() and text.isdigit() and len(text) <= 8 else 0
        if text and not size:
            bad = True
            row.fail("pack_size", f"Pack size '{text}' is not a whole number.", "Enter 2 or more, or leave it blank.")
    if "pack_price" in mapped:
        try:
            price = _parse_price(cell("pack_price")) if cell("pack_price") else 0
        except ValueError as error:
            bad = True
            row.fail("pack_price", f"{error}.", _price_fix(error, kind="pack_price", example_minor=650))
    asked_pack = any(cell(column) for column in mapped)
    decimals = said_decimals if said_decimals is not None else bool(base and base.decimals)
    if weighed:
        if asked_pack:
            row.fail("pack_size", "A weighed product has no pack.", "Leave the pack columns blank.")
        if said_decimals:
            row.fail("decimals", "A weighed product is already sold in any amount.", "Use false, or leave it blank.")
        name, size, price, decimals = "", 0, 0, False
    else:
        # Turning one on turns off the other the till had, when the file does not say both.
        if asked_pack and said_decimals is None:
            decimals = False
        elif said_decimals and not asked_pack:
            name, size, price = "", 0, 0
        if not bad and (problem := pack_problem(name, size, price)):
            row.fail("pack_size", problem, "Give a pack name, size and price, or leave all three blank.")
            name, size, price = "", 0, 0
        elif size and decimals:
            row.fail("decimals", "A product has a pack or decimal quantities, not both.", "Keep only one of them.")
            decimals = False
    if bad:
        name, size, price = "", 0, 0
    values.update(pack_name=name, pack_size=size, pack_price=price, decimals=decimals)
    return decimals


def _check_unique(rows: list[_Row], existing: Mapping[str, Product]) -> None:
    """Refuse a barcode or code that two products would have once the file is imported."""
    in_file = {row.key for row in rows}
    others = [product for key, product in existing.items() if key not in in_file]
    for column, what in (("barcode", "barcode"), ("code", "short code")):
        taken = {getattr(product, column): f"used by {product.name}" for product in others}
        for row in rows:
            value = getattr(row, column)
            if not value:
                continue
            if value in taken:
                row.fail(
                    column,
                    f"Duplicate {what} '{value}' (already {taken[value]}).",
                    f"Give each product its own {what}, or leave it blank.",
                )
            else:
                taken[value] = f"on row {row.number}"


def _changes(old: Product, new: Product, methods: Mapping[str, str]) -> str:
    """Every difference, so nothing in the file changes a product unseen."""

    def said(value: str) -> str:
        return value or "none"

    changes: list[str] = []
    if old.price != new.price:
        changes.append(f"price {money(old.price)} -> {money(new.price)}")
    if old.cost != new.cost:
        before = "none" if old.cost is None else money(old.cost)
        after = "none" if new.cost is None else money(new.cost)
        changes.append(f"cost {before} -> {after}")
    if old.name != new.name:
        changes.append(f"renamed from {old.name}")
    if old.stock != new.stock:
        before = "not counted" if old.stock is None else quantity_text(old.stock)
        changes.append(f"stock {before} -> {'not counted' if new.stock is None else quantity_text(new.stock)}")
    if old.low_stock_threshold != new.low_stock_threshold:
        before = "none" if old.low_stock_threshold is None else quantity_text(old.low_stock_threshold)
        after = "none" if new.low_stock_threshold is None else quantity_text(new.low_stock_threshold)
        changes.append(f"low alert {before} -> {after}")
    if old.tax != new.tax:
        changes.append(f"tax {old.tax or 'default'} -> {new.tax or 'default'}")
    if old.barcode != new.barcode:
        changes.append(f"barcode {said(old.barcode)} -> {said(new.barcode)}")
    if old.code != new.code:
        changes.append(f"code {said(old.code)} -> {said(new.code)}")
    if old.category != new.category:
        changes.append(f"category {new.category}")
    if old.weighed != new.weighed:
        changes.append("sold by weight" if new.weighed else "sold by piece")
    if old.unit != new.unit:
        changes.append(f"unit {said(old.unit)} -> {said(new.unit)}")
    if old.tare != new.tare:
        changes.append(f"container {quantity_text(old.tare)} -> {quantity_text(new.tare)}")
    if old.eligible != new.eligible:
        changes.append(f"eligible for {_names(new.eligible, methods) or 'no voucher'}")
    if old.picture != new.picture:
        changes.append("picture changed" if old.picture else "picture added")
    if old.hidden != new.hidden:
        changes.append("hidden" if new.hidden else "no longer hidden")
    if old.group_name != new.group_name:
        changes.append(f"group {said(old.group_name)} -> {said(new.group_name)}")
    if old.size_label != new.size_label:
        changes.append(f"option {said(old.size_label)} -> {said(new.size_label)}")
    if (old.pack_name, old.pack_size, old.pack_price) != (new.pack_name, new.pack_size, new.pack_price):

        def pack(p: Product) -> str:
            return f"{p.pack_name} of {p.pack_size} for {money(p.pack_price)}" if p.pack_size else "none"

        changes.append(f"pack {pack(old)} -> {pack(new)}")
    if old.decimals != new.decimals:
        changes.append("decimal quantities" if new.decimals else "whole quantities")
    if old.supplier != new.supplier:
        changes.append(f"supplier {said(old.supplier)} -> {said(new.supplier)}")
    return ", ".join(changes)


def _one_spelling_per_group(rows: list[_Row], existing: Mapping[str, Product]) -> None:
    """Give each group in the file the spelling of the products the file leaves alone, or else its first."""
    in_file = {row.key for row in rows}
    spellings: dict[str, str] = {}
    for key, other in existing.items():
        if key not in in_file:
            spellings.setdefault(other.group_name.casefold(), other.group_name)
    changed: list[_Row] = []
    for row in rows:
        product = row.product
        if product is None or not product.group_name:
            continue
        base = existing.get(row.key)
        if base is not None and base.group_name == product.group_name:
            spellings.setdefault(product.group_name.casefold(), product.group_name)  # left as it is
        else:
            changed.append(row)
    for row in changed:
        assert row.product is not None
        group = spellings.setdefault(row.product.group_name.casefold(), row.product.group_name)
        row.product = replace(row.product, group_name=group)


def validate_import(
    parsed: ParsedCsv,
    mapping: Mapping[str, str],
    existing_products: Mapping[str, Product],
    valid_tax_keys: Iterable[str],
    mode: ImportMode = "upsert",
    source: PresetName | None = None,
    methods: Mapping[str, str] | None = None,
    picture_loader: Callable[[str], bytes] | None = None,
) -> DryRunResult:
    """Validate every CSV row without touching the database.

    `source` is the till the file came from, worked out from its headers when
    not given. Mapping a column by hand does not change it. `methods` names the
    ways of paying that are for marked products only, by key.
    """
    unmapped = [
        RowError(1, name, f"{name.capitalize()} column is not mapped.", f"Map a CSV column to {name.capitalize()}.")
        for name in ("name", "price")
        if not mapping.get(name)
    ]
    if unmapped:
        return DryRunResult((), (), 0, tuple(unmapped), ())

    tax_keys = frozenset(valid_tax_keys)
    source = source or detect_preset(parsed.headers)
    rows, skipped = _source_rows(parsed, mapping, source)
    seen_keys: dict[str, int] = {}
    for row in rows:
        if row.number in parsed.too_long:
            row.fail(
                "row",
                f"This row has {parsed.too_long[row.number]} cells, but there are {len(parsed.headers)} headers.",
                'Put quotes around a value with a comma in it, such as "1,234.50".',
            )
            continue  # nothing in it can be trusted to be in its own column
        if not row.name:
            row.fail("name", "Missing product name.", "Enter a product name on this row.")
        if not row.key and mapping.get("key"):
            row.fail("key", "Missing product key.", "Enter a unique product key or unmap Key to auto-generate.")
        elif not row.key and row.name:
            row.fail(
                "key",
                "Could not generate a key from the product name.",
                "Map a Key column or use letters/digits in the name.",
            )
        elif row.key in seen_keys:
            row.fail(
                "key",
                f"Duplicate product key '{row.key}' (already on row {seen_keys[row.key]}).",
                "Make every product key unique in the CSV file.",
            )
        elif row.key:
            seen_keys[row.key] = row.number
        base = existing_products.get(row.key)
        if base and mode == "add_only":
            row.fail(
                "key",
                f"Product key '{row.key}' already exists.",
                "Switch to 'Update and add' mode or use a new key.",
            )
        _read_row(row, mapping, base, tax_keys, methods or {}, picture_loader, source)
    _check_unique([row for row in rows if row.number not in parsed.too_long], existing_products)
    _one_spelling_per_group(rows, existing_products)

    new_products: list[Product] = []
    updated_products: list[Product] = []
    unchanged_count = 0
    stock_counts: dict[str, int] = {}
    preview_rows: list[PreviewRow] = []
    for row in rows:
        product = row.product
        if row.errors or product is None:
            first = row.errors[0]
            preview_rows.append(
                PreviewRow(
                    row.number,
                    "error",
                    row.key or "(missing)",
                    row.name or "(missing)",
                    row.cells.get(mapping["price"], "") or "-",
                    f"{first.column}: {first.message} {first.fix}",
                )
            )
            continue
        base = existing_products.get(row.key)
        price = money(product.price)
        if base is None:
            new_products.append(product)
            detail = f"New · {product.category}"
            if product.stock is not None:
                detail += f" · stock {quantity_text(product.stock)}"
            if product.picture:
                detail += " · with picture"
            preview_rows.append(PreviewRow(row.number, "add", row.key, product.display_name, price, detail))
        elif base == product:
            unchanged_count += 1
            preview_rows.append(PreviewRow(row.number, "unchanged", row.key, product.display_name, price, "No changes"))
        else:
            updated_products.append(product)
            if base.stock is not None and product.stock is not None and base.stock != product.stock:
                stock_counts[row.key] = product.stock
            detail = "Update · " + _changes(base, product, methods or {})
            preview_rows.append(PreviewRow(row.number, "update", row.key, product.display_name, price, detail))

    return DryRunResult(
        tuple(new_products),
        tuple(updated_products),
        unchanged_count,
        tuple(error for row in rows for error in row.errors),
        tuple(preview_rows),
        stock_counts,
        skipped,
    )
