"""A group is a name several products share: how it is stored, changed, imported and carried over."""

from __future__ import annotations

from pathlib import Path

import pytest

from napos import demo
from napos.data import database
from napos.data.database import MIGRATIONS, connect
from napos.domain.catalog_csv import auto_map_headers, parse_csv_bytes, validate_import
from napos.domain.sale import Product, Sale
from napos.services.till import Till, open_demo


def till(*products: Product) -> Till:
    return open_demo(list(products), demo.TAX, demo.METHODS, demo.people())


def test_migration_32_gives_each_group_one_spelling(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path, key = tmp_path / "till.db", bytes(range(32))
    with monkeypatch.context() as old:
        old.setattr(database, "MIGRATIONS", MIGRATIONS[:31])
        db = connect(path, key)
        for name, group in (("a", "Gift sets"), ("b", "gift sets "), ("c", ""), ("d", "GIFT SETS"), ("e", "Teas")):
            db.execute(
                "INSERT INTO product (key, name, price, category, weighed, unit, counted, eligible, tax, hidden,"
                " tare, group_name) VALUES (?, ?, 100, 'C', 0, '', 0, '', '', 0, 0, ?)",
                (name, name, group),
            )
        db.close()
    db = connect(path, key)
    try:
        found = db.execute("SELECT group_name FROM product ORDER BY rowid").fetchall()
        assert [group for (group,) in found] == ["Gift sets", "Gift sets", "", "Gift sets", "Teas"]
        assert (tmp_path / f"till.db.before-{len(MIGRATIONS)}-from-31").exists()
    finally:
        db.close()


def test_products_join_and_leave_a_group_together() -> None:
    shop = till(Product("a", "A", 1, "C"), Product("b", "B", 1, "D", size_label="Red"), Product("c", "C", 1, "C"))
    before = dict(shop.catalog_revisions)
    shop.set_group(["a", "b"], "Gifts")
    assert [shop.products[k].group_name for k in "abc"] == ["Gifts", "Gifts", ""]
    assert [shop.store.products([k])[0].group_name for k in "ab"] == ["Gifts", "Gifts"]
    assert shop.catalog_revisions["a"] != before["a"] and shop.catalog_revisions["c"] == before["c"]
    shop.set_group(["a", "b"], "")
    assert [shop.products[k].group_name for k in "abc"] == ["", "", ""]
    assert shop.products["b"].size_label == "Red"


def test_regrouping_does_not_split_the_line_of_a_product_in_the_basket() -> None:
    shop = till(Product("a", "A", 100, "C"))
    sale = Sale(tax=shop.tax)
    sale.add(shop.products["a"])
    shop.set_group(["a"], "Gifts")
    sale.add(shop.products["a"])
    assert len(sale.lines) == 1
    assert sale.in_basket("a", shop.products["a"]) == 2000


def _imported(csv: str, *existing: Product) -> list[tuple[str, str]]:
    parsed = parse_csv_bytes(csv.encode())
    result = validate_import(parsed, auto_map_headers(parsed.headers)[1], {p.key: p for p in existing}, ())
    assert not result.errors
    return [(p.key, p.group_name) for p in (*result.new_products, *result.updated_products)]


def test_a_file_joins_the_group_already_there_whatever_its_capitals() -> None:
    there = Product("a", "A", 100, "C", group_name="Gift sets")
    csv = "key,name,price,group\nb,B,1.00,gift  SETS\nc,C,1.00,New one\nd,D,1.00,new ONE\n"
    assert _imported(csv, there) == [("b", "Gift sets"), ("c", "New one"), ("d", "New one")]


def test_a_file_with_the_whole_group_can_correct_its_capitals() -> None:
    there = Product("a", "A", 100, "C", group_name="gift sets")
    assert _imported("key,name,price,group\na,A,1.00,Gift sets\n", there) == [("a", "Gift sets")]


def test_a_file_may_head_the_label_column_option_label() -> None:
    parsed = parse_csv_bytes(b"name,price,option label\nA,1.00,Red\n")
    assert auto_map_headers(parsed.headers)[1]["size_label"] == "option label"


@pytest.mark.parametrize(
    "rows", ["a,A,1.00,Gift sets\nb,B,1.00,gift SETS\n", "b,B,1.00,gift SETS\na,A,1.00,Gift sets\n"]
)
def test_a_file_with_an_unchanged_member_adds_others_to_its_group(rows: str) -> None:
    there = Product("a", "A", 100, "Food", group_name="Gift sets")
    assert _imported("key,name,price,group\n" + rows, there) == [("b", "Gift sets")]
