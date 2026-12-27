"""Finding products for the sale screen."""

from __future__ import annotations

from collections.abc import Iterable

from ..domain.sale import Product


def filter_products(
    products: Iterable[Product],
    query: str,
    category: str = "",
    favourites_only: bool = False,
) -> list[Product]:
    """The products on sale whose name, barcode or short code has `query` in it.

    Without a query, pinned favourites in their chosen order when `favourites_only` is set (falling back
    to every product on sale if none are pinned), or those in the category.
    """
    wanted = " ".join(query.split()).casefold()
    visible = [product for product in products if not product.hidden]
    if wanted:
        return [
            product
            for product in visible
            if any(wanted in text.casefold() for text in (product.name, product.barcode, product.code))
        ]
    if favourites_only:
        pinned = [product for product in visible if product.favourite]
        return sorted(pinned, key=lambda product: product.favourite_order) if pinned else visible
    return [product for product in visible if category in ("", product.category)]
