"""Finding products for the sale screen."""

from __future__ import annotations

from collections.abc import Iterable

from ..domain.sale import Product


def filter_products(
    products: Iterable[Product],
    query: str,
    category: str = "",
    *,
    include_hidden: bool = False,
) -> list[Product]:
    """The products whose name, barcode or short code has `query` in it.

    Without a query, those in the category, or all of them when that is empty too.
    Hidden products are excluded unless `include_hidden` is true.
    """
    wanted = " ".join(query.split()).casefold()
    return [
        product
        for product in products
        if (include_hidden or not product.hidden)
        and (
            any(wanted in text.casefold() for text in (product.name, product.barcode, product.code))
            if wanted
            else category in ("", product.category)
        )
    ]
