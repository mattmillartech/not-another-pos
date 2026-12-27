"""Finding products for the sale screen."""

from __future__ import annotations

from collections.abc import Iterable

from ..domain.sale import Product


def filter_products(products: Iterable[Product], query: str, category: str = "") -> list[Product]:
    """The products on sale whose name, group, size, barcode or short code has `query` in it.

    Without a query, those in the category, or all of them when that is empty too.
    """
    wanted = " ".join(query.split()).casefold()
    return [
        product
        for product in products
        if not product.hidden
        and (
            any(
                wanted in text.casefold()
                for text in (
                    product.name,
                    product.group_name,
                    product.size_label,
                    product.display_name,
                    product.barcode,
                    product.code,
                )
            )
            if wanted
            else category in ("", product.category)
        )
    ]
