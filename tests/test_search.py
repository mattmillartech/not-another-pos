"""What a product search matches: name, category, supplier, group, label and codes."""

from __future__ import annotations

from napos.domain.sale import Product
from napos.services.catalog import filter_products

PRODUCTS = [
    Product("mug", "Mug", 900, "Crockery", supplier="Northwind", barcode="111", code="MG"),
    Product("tea", "Leaf tea", 500, "Drinks", supplier="Southgate", group_name="Teas", size_label="Tin"),
    Product("pot", "Teapot", 2000, "Crockery", supplier="Northwind"),
    Product("jam", "Plum jam", 600, "Pantry"),
]


def _keys(query: str) -> list[str]:
    return [p.key for p in filter_products(PRODUCTS, query)]


def test_search_matches_category_and_supplier() -> None:
    assert _keys("crockery") == ["mug", "pot"]
    assert _keys("southgate") == ["tea"]


def test_search_matches_group_label_and_codes() -> None:
    assert _keys("teas") == ["tea"]
    assert _keys("tin") == ["tea"]
    assert _keys("111") == ["mug"]
    assert _keys("MG") == ["mug"]


def test_each_word_may_match_a_different_field() -> None:
    assert _keys("northwind teapot") == ["pot"]
    assert _keys("crockery  NORTH mug") == ["mug"]
    assert _keys("southgate mug") == []


def test_name_matches_come_before_category_matches() -> None:
    products = [
        Product("a", "Saucer", 1, "Teaware"),
        Product("b", "Tea towel", 1, "Linen"),
    ]
    assert [p.key for p in filter_products(products, "tea")] == ["b", "a"]
