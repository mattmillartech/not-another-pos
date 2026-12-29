"""The screen facing the customer: their own sale, and nothing that is the shop's."""

from __future__ import annotations

from typing import Any, cast

from PySide6.QtCore import QRect
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest
from ui_helpers import admin, assert_no_text_overlap, sell, visible_words

from napos.__main__ import controller_for
from napos.ui.controller import CUSTOMER_ROWS, Controller
from napos.ui.window import CustomerView, make_customer_view, make_view, other_screen


def shown(controller: Controller) -> dict[str, Any]:
    return cast(dict[str, Any], controller.customer)


def signed_in() -> Controller:
    controller = controller_for(None)
    controller.start(controller.till.clerks()[0])
    return controller


def test_it_follows_a_sale_from_welcome_to_change() -> None:
    controller = signed_in()
    assert shown(controller)["mode"] == "idle"
    controller.tap("bread")
    controller.tap("coffee")
    view = shown(controller)
    assert view["mode"] == "sale"
    assert [line["name"] for line in view["lines"]] == ["Bread loaf", "Coffee"]
    assert view["total"] == cast(dict[str, Any], controller.view)["total"]
    sell(controller)
    done = shown(controller)
    assert done["mode"] == "done"
    assert done["total"] == view["total"]
    controller.newSale()
    assert shown(controller)["mode"] == "idle"


def test_only_the_newest_lines_of_a_long_sale_are_shown() -> None:
    controller = signed_in()
    keys = ["bread", "pie", "sandwich", "coffee", "lemonade", "juice", "honey", "soap", "candle"]
    for key in keys:
        controller.tap(key)
    view = shown(controller)
    assert len(view["lines"]) == CUSTOMER_ROWS
    assert view["earlier"] == len(keys) - CUSTOMER_ROWS
    assert view["lines"][-1]["name"] == "Candle"


def test_nothing_of_the_shops_reaches_it() -> None:
    controller = signed_in()
    controller.tap("bread")
    before = shown(controller)
    controller.go("admin")
    controller.lockKey("9")
    assert shown(controller) == before
    controller.lockCancel()
    admin(controller)
    assert set(shown(controller)) == set(before)


def test_the_window_draws_every_state_without_words_over_words(app: QGuiApplication) -> None:
    controller = signed_in()
    till = make_view(controller)
    view = CustomerView(controller, till.screen())
    view.setGeometry(0, 0, 1024, 768)
    view.show()

    def words() -> list[str]:
        QTest.qWait(50)
        assert_no_text_overlap(view)
        return [word.text for word in visible_words(view)]

    try:
        assert "Welcome" in words()
        for key in ["bread", "pie", "sandwich", "coffee", "lemonade", "juice", "honey", "soap"]:
            controller.tap(key)
        assert "Soap bar" in words()
        controller.tap("cheese")
        assert any(word.startswith("Net ") for word in words())
        controller.cancelEntry()
        sell(controller)
        assert "Thank you" in words()
    finally:
        view.close()
        till.close()


def test_a_duplicated_display_is_not_a_second_screen() -> None:
    class Shown:
        def __init__(self, x: int) -> None:
            self.rect = QRect(x, 0, 1024, 768)

        def geometry(self) -> QRect:
            return self.rect

    mine, copy, beside = Shown(0), Shown(0), Shown(1024)
    assert other_screen([mine, copy], mine) is None  # type: ignore[arg-type,list-item]
    assert other_screen([mine, copy, beside], mine) is beside  # type: ignore[arg-type,list-item,comparison-overlap]


def test_one_screen_opens_no_customer_window(app: QGuiApplication) -> None:
    controller = signed_in()
    till = make_view(controller)
    try:
        assert len(QGuiApplication.screens()) == 1
        assert make_customer_view(controller, till) is None
    finally:
        till.close()
