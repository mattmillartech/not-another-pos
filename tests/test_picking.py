"""Choosing a category or supplier in Admin Products from a list, instead of going round with one button."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_BACKEND", "software")

from trial import wait_for_passcode

from napos import demo
from napos.domain.sale import Product
from napos.services.access import hash_passcode
from napos.services.till import open_demo
from napos.ui.controller import Controller


def controller(products: list[Product]) -> Controller:
    """Signed in to Admin Products with these products."""
    people = demo.people()
    for person in people:
        if person.admin:
            person.passcode = hash_passcode(demo.ADMIN_PASSCODE)
    app = Controller(open_demo(products, demo.TAX, demo.METHODS, people))
    app.start("Alex")
    app.go("admin")
    for digit in demo.ADMIN_PASSCODE:
        app.lockKey(digit)
    app.lockOk()
    wait_for_passcode(app)
    assert app.view["screen"] == "admin"
    return app


def name(app: Controller, text: str) -> None:
    app.nameClear()
    for letter in text:
        app.nameKey(letter)
    app.nameOk()


def picker(app: Controller) -> dict:
    return app.view["admin"]["picker"]


def labels(app: Controller) -> list[str]:
    return [choice["label"] for choice in picker(app)["choices"]]


def shelves(count: int = 30) -> list[Product]:
    return [Product(f"p{n:02}", f"Item {n:02}", 100, f"Shelf {n:02}") for n in range(count)]


def test_the_category_of_a_product_is_picked_from_a_paged_list() -> None:
    app = controller(shelves())
    app.pick("p25")
    app.openPicker("category")
    assert picker(app)["pages"] == 2 and picker(app)["page"] == 1  # opens where the current one is
    assert [c["label"] for c in picker(app)["choices"] if c["on"]] == ["Shelf 25"]
    app.turnPicker(-1)
    assert labels(app)[:2] == ["Shelf 00", "Shelf 01"]
    app.choose("Shelf 01")
    assert app.products["p25"].category == "Shelf 01" and not picker(app)["open"]
    app.openPicker("category")  # the one it left is still offered
    app.turnPicker(1)
    assert "Shelf 25" in labels(app)


def test_the_list_is_filtered_by_a_picked_category() -> None:
    app = controller(shelves())
    app.openPicker("filter_category")
    assert picker(app)["noneLabel"] == "All categories"
    app.choose("Shelf 07")
    assert [row["key"] for row in app.view["admin"]["list"]] == ["p07"]
    app.openPicker("filter_category")
    app.choose("")
    assert app.view["admin"]["categoryFilter"] == ""


def test_the_picker_is_searched_and_a_new_category_is_typed_from_it() -> None:
    app = controller(shelves())
    app.openPicker("category")
    app.searchPicker()
    name(app, "f 2")
    assert labels(app) == [f"Shelf 2{n}" for n in range(10)]
    app.searchPicker()  # Show all
    assert picker(app)["pages"] == 2
    app.newChoice()
    app.nameCancel()
    assert picker(app)["open"]  # still choosing
    app.newChoice()
    name(app, "Window")
    assert app.products["p00"].category == "Window" and not picker(app)["open"]


def test_the_supplier_is_picked_from_those_in_use() -> None:
    app = controller([Product("a", "A", 1, "C", supplier="Southgate"), Product("b", "B", 1, "C")])
    app.pick("b")
    app.openPicker("supplier")
    assert labels(app) == ["Southgate"]
    app.choose("Southgate")
    assert app.products["b"].supplier == "Southgate"
    app.openPicker("supplier")
    app.choose("")
    assert app.products["b"].supplier == ""
    app.openPicker("supplier")
    app.newChoice()
    name(app, "northwind")
    assert app.products["b"].supplier == "Northwind" and not picker(app)["open"]


def test_leaving_the_products_closes_the_picker() -> None:
    app = controller(shelves())
    app.openPicker("category")
    app.go("sell")
    app.go("admin")
    assert not app.view["admin"]["picker"]["open"]
