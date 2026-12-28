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
    favourites_only: bool = False,
    include_supplier: bool = False,
) -> list[Product]:
    """The products whose name, group, size, barcode or short code has `query` in it.

    When `include_supplier` is set, the product's supplier is matched too.
    Without a query, pinned favourites in their chosen order when `favourites_only` is set (falling back
    to every visible product if none are pinned), or those in the category.
    Hidden products are excluded unless requested.
    """
    wanted = " ".join(query.split()).casefold()
    visible = [product for product in products if include_hidden or not product.hidden]
    if wanted:
        return [
            product
            for product in visible
            if any(
                wanted in text.casefold()
                for text in (
                    product.name,
                    product.group_name,
                    product.size_label,
                    product.display_name,
                    product.barcode,
                    product.code,
                    *(product.supplier for _ in (1,) if include_supplier),
                )
            )
        ]
    if favourites_only:
        pinned = [product for product in visible if product.favourite]
        return sorted(pinned, key=lambda product: product.favourite_order) if pinned else visible
    return [product for product in visible if category in ("", product.category)]
