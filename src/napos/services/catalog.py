"""Finding products for the sale screen."""

from __future__ import annotations

from collections.abc import Iterable

from ..domain.sale import Product


def _named(product: Product) -> tuple[str, ...]:
    return (product.name, product.display_name, product.barcode, product.code)


def _filed(product: Product) -> tuple[str, ...]:
    """What the product is kept under, rather than what it is called."""
    return (product.category, product.supplier, product.group_name, product.size_label)


def _has(words: list[str], texts: tuple[str, ...]) -> bool:
    folded = [text.casefold() for text in texts]
    return all(any(word in text for text in folded) for word in words)


def filter_products(
    products: Iterable[Product],
    query: str,
    category: str = "",
    *,
    include_hidden: bool = False,
    favourites_only: bool = False,
) -> list[Product]:
    """The products that match `query`, those matching by name or code first.

    Every word of the query must be in the name, category, supplier, group, option label, barcode or
    short code; different words may match different ones.

    Without a query, pinned favourites in their chosen order when `favourites_only` is set (falling back
    to every visible product if none are pinned), or those in the category.
    Hidden products are excluded unless requested.
    """
    words = query.casefold().split()
    visible = [product for product in products if include_hidden or not product.hidden]
    if words:
        found = [product for product in visible if _has(words, _named(product) + _filed(product))]
        return sorted(found, key=lambda product: not _has(words, _named(product)))
    if favourites_only:
        pinned = [product for product in visible if product.favourite]
        return sorted(pinned, key=lambda product: product.favourite_order) if pinned else visible
    return [product for product in visible if category in ("", product.category)]
