"""Choosing a category or supplier in Admin Products from a list, instead of going round with one button."""

from __future__ import annotations

import os

import pytest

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
    for digit in demo.ADMIN_PASSCODE:
        app.lockKey(digit)
    app.lockOk()
    wait_for_passcode(app)
    assert app.view["screen"] == "admin" and not app.view["admin"]["picker"]["open"]


def gifts() -> list[Product]:
    return [
        Product("mug", "Mug", 900, "Crockery", group_name="Gifts"),
        Product("jam", "Jam", 600, "Pantry", group_name="Gifts"),
        Product("tea", "Tea", 500, "Drinks"),
        Product("pot", "Pot", 2000, "Crockery", group_name="Kitchen"),
    ]


def editor(app: Controller) -> dict:
    return app.view["admin"]["groupEdit"]


def groups(app: Controller) -> dict[str, str]:
    return {key: product.group_name for key, product in app.products.items()}


def test_an_existing_group_is_tapped_not_typed() -> None:
    app = controller(gifts())
    app.pick("tea")
    app.openPicker("group")
    assert labels(app) == ["Gifts", "Kitchen"]
    assert [c["note"] for c in picker(app)["choices"]] == ["2 products", "1 product"]
    app.choose("Gifts")
    assert groups(app)["tea"] == "Gifts"
    app.openPicker("group")
    app.choose("")
    assert groups(app)["tea"] == ""


def test_a_new_group_typed_like_one_in_use_is_that_group() -> None:
    app = controller(gifts())
    app.pick("tea")
    app.openPicker("group")
    app.newChoice()
    name(app, "gifts")
    assert groups(app)["tea"] == "Gifts" and not picker(app)["open"]


def test_the_list_says_which_group_and_can_show_one() -> None:
    app = controller(gifts())
    assert [(row["key"], row["note"]) for row in app.view["admin"]["list"]][:3] == [
        ("mug", "Group: Gifts"),
        ("jam", "Group: Gifts"),
        ("tea", ""),
    ]
    app.openPicker("filter_group")
    app.choose("Gifts")
    assert [row["key"] for row in app.view["admin"]["list"]] == ["mug", "jam"]
    app.openPicker("filter_group")
    app.choose(next(c["value"] for c in picker(app)["choices"] if c["label"] == "Not grouped"))
    assert [row["key"] for row in app.view["admin"]["list"]] == ["tea"]
    app.clearAdminFilters()
    assert len(app.view["admin"]["list"]) == 4


def test_several_products_are_put_in_a_group_by_tapping_them() -> None:
    app = controller(gifts())
    app.openPicker("groups")
    app.newChoice()
    name(app, "Picnic")
    assert editor(app)["open"] and editor(app)["members"] == 0
    app.toggleMember("tea")
    app.toggleMember("jam")  # moves from Gifts
    assert (groups(app)["tea"], groups(app)["jam"]) == ("Picnic", "Picnic")
    app.toggleMember("tea")
    assert groups(app)["tea"] == ""
    app.closeGroup()
    assert labels(app) == ["Gifts", "Kitchen", "Picnic"]


def test_the_members_come_first_and_a_tap_moves_nothing() -> None:
    app = controller(gifts())
    app.openPicker("groups")
    app.choose("Gifts")
    before = [p["value"] for p in editor(app)["products"]]
    assert before == ["jam", "mug", "pot", "tea"]
    app.toggleMember("tea")
    assert [p["value"] for p in editor(app)["products"]] == before


def test_a_group_is_renamed_but_not_onto_another() -> None:
    app = controller(gifts())
    app.openPicker("filter_group")
    app.choose("Gifts")
    app.openPicker("groups")
    app.choose("Gifts")
    app.renameGroup()
    name(app, "kitchen")
    assert app.view["naming"]["message"] == "There is already a group called Kitchen."
    name(app, "Presents")
    assert editor(app)["name"] == "Presents" and app.view["admin"]["groupFilter"] == "Presents"
    assert (groups(app)["mug"], groups(app)["jam"], groups(app)["pot"]) == ("Presents", "Presents", "Kitchen")


def test_removing_a_group_keeps_its_products() -> None:
    app = controller(gifts())
    app.openPicker("groups")
    app.choose("Gifts")
    app.removeGroup()  # not without being asked
    assert groups(app)["mug"] == "Gifts"
    app.askRemoveGroup(True)
    app.removeGroup()
    assert len(app.products) == 4 and (groups(app)["mug"], groups(app)["jam"]) == ("", "")
    assert not editor(app)["open"] and labels(app) == ["Kitchen"]


def test_one_group_is_one_tile_with_all_its_members_whatever_their_categories() -> None:
    app = controller(gifts())
    app.go("sell")
    everything = {tile["name"]: tile["price"] for tile in app.view["tiles"]}
    assert everything == {"Gifts": "2 choices", "Tea": "$5.00", "Pot": "$20.00"}
    app.category("Pantry")  # only the jam is filed here, and it is still the group that is offered
    (tile,) = app.view["tiles"]
    assert (tile["name"], tile["price"]) == ("Gifts", "2 choices")
    app.tap(tile["key"])
    assert [o["label"] for o in app.view["sizes"]["options"]] == ["Mug", "Jam"]


def test_a_search_that_finds_one_member_offers_that_product() -> None:
    app = controller(gifts())
    app.go("sell")
    app.openSearch()
    name(app, "jam")
    assert [(t["name"], t["grouped"]) for t in app.view["tiles"]] == [("Jam", False)]


def test_members_that_share_a_label_are_told_apart_by_name() -> None:
    app = controller(
        [
            Product("a", "Mug", 1, "C", group_name="Gifts", size_label="Large"),
            Product("b", "Tote", 1, "C", group_name="Gifts", size_label="Large"),
        ]
    )
    app.go("sell")
    app.tap(app.view["tiles"][0]["key"])
    assert [o["label"] for o in app.view["sizes"]["options"]] == ["Mug (Large)", "Tote (Large)"]


def full_disk(app: Controller, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args: object, **kwargs: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(app.till.store, "put_product", refuse)
    monkeypatch.setattr(app.till.store, "import_products", refuse)


def test_a_change_that_cannot_be_saved_leaves_the_panel_open_and_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    app = controller(gifts())
    full_disk(app, monkeypatch)
    app.pick("tea")
    app.openPicker("group")
    app.choose("Gifts")
    assert picker(app)["open"] and app.view["message"].startswith("Not saved")
    app.manageGroups()
    app.choose("Gifts")
    app.toggleMember("tea")
    assert editor(app)["open"] and app.view["message"].startswith("Not saved")
    app.askRemoveGroup(True)
    app.removeGroup()
    assert editor(app)["open"] and groups(app)["mug"] == "Gifts"


def test_the_group_editor_searches_like_every_product_search() -> None:
    app = controller([*gifts(), Product("cup", "Cup", 1, "Crockery", supplier="Southgate", hidden=True)])
    app.openPicker("groups")
    app.choose("Gifts")
    for query, found in (("southgate", ["cup"]), ("crockery", ["mug", "cup", "pot"]), ("kitchen", ["pot"])):
        app.searchMembers()
        name(app, query)
        assert [p["value"] for p in editor(app)["products"]] == found, query
        app.searchMembers()  # Show all
    assert "Cup (hidden)" in [p["label"] for p in editor(app)["products"]]


def test_the_category_filter_takes_a_category_however_it_was_spelled() -> None:
    app = controller([Product("a", "A", 1, "Drinks"), Product("b", "B", 1, "drinks")])
    app.openPicker("filter_category")
    assert labels(app) == ["Drinks"]
    app.choose("Drinks")
    assert [row["key"] for row in app.view["admin"]["list"]] == ["a", "b"]


def test_a_new_supplier_is_typed_into_an_empty_field() -> None:
    app = controller([Product("a", "A", 1, "C", supplier="Southgate")])
    app.openPicker("supplier")
    app.newChoice()
    assert app.view["naming"]["text"] == ""
    app.nameOk()  # "No supplier" is how one is taken off
    assert app.view["naming"]["message"] == "Type a supplier name."
    assert app.products["a"].supplier == "Southgate"


def test_emptying_the_group_being_shown_stops_showing_it() -> None:
    app = controller(gifts())
    app.openPicker("groups")
    app.choose("Gifts")
    app._admin_group = "Gifts"
    for key, group in list(groups(app).items()):
        if group == "Gifts":
            app.toggleMember(key)
    assert app._admin_group == ""


def test_group_picker_choices_and_turn_picker_index_without_members_scans(monkeypatch: pytest.MonkeyPatch) -> None:
    from napos.ui.picking import UNGROUPED, Picking

    products: list[Product] = [
        Product("solo", "Solo", 100, "Misc"),
        Product("a1", "A1", 100, "Cat", group_name="Alpha"),
        Product("a2", "A2", 100, "Cat", group_name="alpha"),
        Product("a3", "A3", 100, "Cat", hidden=True, group_name="ALPHA"),
        Product("z1", "Z1", 100, "Cat", group_name="zebra"),
    ]
    for i in range(1, 23):
        products.extend(
            [
                Product(f"m{i:02d}-1", f"M{i:02d} 1", 100, "Cat", group_name=f"Group {i:02d}"),
                Product(f"m{i:02d}-2", f"M{i:02d} 2", 100, "Cat", group_name=f"group {i:02d}"),
            ]
        )

    app = controller(products)
    calls = 0

    def forbid_members(group: str) -> list[Product]:
        nonlocal calls
        calls += 1
        raise AssertionError(f"Unexpected _members({group!r}) scan")

    monkeypatch.setattr(app, "_members", forbid_members)

    # _choices("groups") preserves first-seen casing, includes hidden products, and sorts by folded key
    group_choices = app._choices(Picking("groups"))
    assert len(group_choices) == 24
    assert group_choices[0] == ("Alpha", "Alpha", "3 products")
    assert group_choices[1] == ("Group 01", "Group 01", "2 products")
    assert group_choices[-1] == ("zebra", "zebra", "1 product")

    # _choices("filter_group") prepends UNGROUPED
    filter_choices = app._choices(Picking("filter_group"))
    assert filter_choices[0] == (UNGROUPED, "Not grouped", "")
    assert filter_choices[1] == ("Alpha", "Alpha", "3 products")

    # openPicker, picker view, and turnPicker do not invoke _members
    app.openPicker("groups")
    page1 = picker(app)
    assert page1["pages"] == 2
    assert page1["page"] == 0
    assert page1["choices"][0]["label"] == "Alpha"
    assert page1["choices"][0]["note"] == "3 products"

    app.turnPicker(1)
    page2 = picker(app)
    assert page2["page"] == 1
    assert [c["label"] for c in page2["choices"]] == ["Group 21", "Group 22", "zebra"]
    assert [c["note"] for c in page2["choices"]] == ["2 products", "2 products", "1 product"]

    assert calls == 0


def test_product_filters_preserve_price_entry() -> None:
    app = controller(shelves())
    app.pick("p07")
    app.editPrice()
    app.key("4")
    before = app.view["entry"]
    assert before
    app.openPicker("filter_category")
    app.closePicker()
    assert app.view["entry"] == before
    app.openPicker("filter_group")
    app.choose("")
    assert app.view["entry"] == before
