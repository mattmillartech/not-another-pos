"""Catalogue search and barcode lookup for the selling screen. Plain Python, no Qt."""

from __future__ import annotations

from collections.abc import Iterable

from ..domain.sale import Product


def filter_products(products: Iterable[Product], query: str, category: str = "Favourites") -> list[Product]:
    """Return visible products matching `query` (by name, barcode, or short code), or by category when empty."""
    visible = [product for product in products if not product.hidden]
    cleaned = query.strip().casefold()
    if not cleaned:
        if category == "Favourites":
            return visible
        return [product for product in visible if product.category == category]
    return [
        product
        for product in visible
        if cleaned in product.name.casefold()
        or (product.barcode and cleaned in product.barcode.casefold())
        or (product.code and cleaned in product.code.casefold())
    ]


def lookup_code(products: Iterable[Product], raw_code: str) -> Product | None:
    """Find the visible product with an exact barcode or case-insensitive short code match."""
    cleaned = raw_code.strip()
    if not cleaned:
        return None
    folded = cleaned.casefold()
    for product in products:
        if product.hidden:
            continue
        if product.barcode and product.barcode == cleaned:
            return product
    for product in products:
        if product.hidden:
            continue
        if product.code and product.code.casefold() == folded:
            return product
    return None


class CatalogSearch:
    """State for interactive search and barcode scanning on the selling screen."""

    def __init__(self) -> None:
        self.query = ""
        self.unknown_code = ""

    def set_query(self, text: str) -> None:
        self.query = text
        if text.strip():
            self.unknown_code = ""

    def clear(self) -> None:
        self.query = ""
        self.unknown_code = ""

    def dismiss_unknown(self) -> None:
        self.unknown_code = ""

    def submit_scan(self, products: Iterable[Product], raw_code: str | None = None) -> Product | None:
        """Resolve a scanned or entered barcode/code. Sets `unknown_code` when nothing matches."""
        candidate = (self.query if raw_code is None else raw_code).strip()
        if not candidate:
            return None
        matched = lookup_code(products, candidate)
        if matched is not None:
            self.query = ""
            self.unknown_code = ""
            return matched
        self.query = ""
        self.unknown_code = candidate
        return None
