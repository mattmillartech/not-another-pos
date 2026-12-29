"""The screen facing the customer: their own sale, and nothing that is the shop's."""

from __future__ import annotations

from typing import Any, cast

import pytest
from PySide6.QtCore import QObject, QRect, QUrl, Signal
from PySide6.QtGui import QGuiApplication, QScreen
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


class _FakeScreen(QObject):
    geometryChanged = Signal(QRect)

    def __init__(self, rect: QRect) -> None:
        super().__init__()
        self._rect = rect

    def geometry(self) -> QRect:
        return self._rect

    def set_geometry(self, rect: QRect) -> None:
        self._rect = rect
        self.geometryChanged.emit(rect)


def _adjacent_rect(other: QRect) -> QRect:
    return QRect(other.x() + other.width(), other.y(), 1024, 768)


def test_customer_view_closes_when_its_screen_is_removed(app: QGuiApplication, monkeypatch: pytest.MonkeyPatch) -> None:
    controller = signed_in()
    till = make_view(controller)
    customer_screen = app.screens()[0]
    till_screen = _FakeScreen(_adjacent_rect(customer_screen.geometry()))
    monkeypatch.setattr(till, "screen", lambda: till_screen)
    monkeypatch.setattr(QGuiApplication, "screens", staticmethod(lambda: [till_screen, customer_screen]))

    activated = 0
    real_activate = till.requestActivate

    def count_activate() -> None:
        nonlocal activated
        activated += 1
        real_activate()

    monkeypatch.setattr(till, "requestActivate", count_activate)

    customer = make_customer_view(controller, till)
    assert customer is not None
    try:
        till.show()
        customer.show()
        QTest.qWait(20)
        assert till.isVisible()
        assert customer.isVisible()
        assert not customer.source().isEmpty()

        app.screenRemoved.emit(customer_screen)
        QTest.qWait(20)

        assert not customer.isVisible()
        assert customer.source().isEmpty()
        assert till.isVisible()
        assert activated == 1

        # Handlers are disconnected and subsequent signals or close calls are safe no-ops.
        app.screenRemoved.emit(customer_screen)
        customer_screen.geometryChanged.emit(till_screen.geometry())
        assert activated == 1
        customer.close()
    finally:
        customer.close()
        till.close()


def test_customer_view_closes_when_moved_onto_till_screen(
    app: QGuiApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller = signed_in()
    till = make_view(controller)
    till_screen = till.screen()
    customer_screen = _FakeScreen(_adjacent_rect(till_screen.geometry()))
    real_set_screen = CustomerView.setScreen

    def set_screen_or_ignore(self: CustomerView, screen: QScreen) -> None:
        if isinstance(screen, QScreen):
            real_set_screen(self, screen)

    monkeypatch.setattr(CustomerView, "setScreen", set_screen_or_ignore)
    monkeypatch.setattr(QGuiApplication, "screens", staticmethod(lambda: [till_screen, customer_screen]))

    activated = 0
    real_activate = till.requestActivate

    def count_activate() -> None:
        nonlocal activated
        activated += 1
        real_activate()

    monkeypatch.setattr(till, "requestActivate", count_activate)

    customer = make_customer_view(controller, till)
    assert customer is not None
    try:
        till.show()
        customer.show()
        QTest.qWait(20)
        assert till.isVisible()
        assert customer.isVisible()

        customer.screenChanged.emit(till_screen)
        QTest.qWait(20)

        assert not customer.isVisible()
        assert customer.source().isEmpty()
        assert till.isVisible()
        assert activated == 1
    finally:
        customer.close()
        till.close()


def test_customer_view_closes_when_till_moves_onto_customer_screen(
    app: QGuiApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller = signed_in()
    till = make_view(controller)
    customer_screen = app.screens()[0]
    till_screen = _FakeScreen(_adjacent_rect(customer_screen.geometry()))
    monkeypatch.setattr(till, "screen", lambda: till_screen)
    monkeypatch.setattr(QGuiApplication, "screens", staticmethod(lambda: [till_screen, customer_screen]))

    activated = 0
    real_activate = till.requestActivate

    def count_activate() -> None:
        nonlocal activated
        activated += 1
        real_activate()

    monkeypatch.setattr(till, "requestActivate", count_activate)

    customer = make_customer_view(controller, till)
    assert customer is not None
    try:
        till.show()
        customer.show()
        QTest.qWait(20)
        assert customer.isVisible()

        till.screenChanged.emit(customer_screen)
        QTest.qWait(20)

        assert not customer.isVisible()
        assert customer.source().isEmpty()
        assert till.isVisible()
        assert activated == 1
    finally:
        customer.close()
        till.close()


@pytest.mark.parametrize("which_screen", ["customer", "till"])
def test_customer_view_closes_when_geometry_overlaps_till(
    app: QGuiApplication, monkeypatch: pytest.MonkeyPatch, which_screen: str
) -> None:
    controller = signed_in()
    till = make_view(controller)
    customer_screen = app.screens()[0]
    till_screen = _FakeScreen(_adjacent_rect(customer_screen.geometry()))
    monkeypatch.setattr(till, "screen", lambda: till_screen)
    monkeypatch.setattr(QGuiApplication, "screens", staticmethod(lambda: [till_screen, customer_screen]))

    activated = 0
    real_activate = till.requestActivate

    def count_activate() -> None:
        nonlocal activated
        activated += 1
        real_activate()

    monkeypatch.setattr(till, "requestActivate", count_activate)

    customer = make_customer_view(controller, till)
    assert customer is not None
    try:
        till.show()
        customer.show()
        QTest.qWait(20)
        assert customer.isVisible()

        # A non-overlapping geometry change keeps the customer display open.
        if which_screen == "customer":
            customer_screen.geometryChanged.emit(
                QRect(customer_screen.geometry().x(), customer_screen.geometry().y(), 640, 480)
            )
        else:
            till_screen.set_geometry(QRect(till_screen.geometry().x() + 100, 0, 1024, 768))
        QTest.qWait(20)
        assert customer.isVisible()
        assert activated == 0

        # Switching into mirrored/overlapping geometry closes the customer display.
        if which_screen == "customer":
            customer_screen.geometryChanged.emit(till_screen.geometry())
        else:
            till_screen.set_geometry(customer_screen.geometry())
        QTest.qWait(20)

        assert not customer.isVisible()
        assert customer.source().isEmpty()
        assert till.isVisible()
        assert activated == 1
    finally:
        customer.close()
        till.close()


def test_closing_customer_view_early_keeps_till_running_and_shuts_down_cleanly(
    app: QGuiApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller = signed_in()
    till = make_view(controller)
    customer_screen = app.screens()[0]
    till_screen = _FakeScreen(_adjacent_rect(customer_screen.geometry()))
    monkeypatch.setattr(till, "screen", lambda: till_screen)
    monkeypatch.setattr(QGuiApplication, "screens", staticmethod(lambda: [till_screen, customer_screen]))

    quit_calls = 0
    till.visibleChanged.connect(lambda shown: None if shown else _increment())

    def _increment() -> None:
        nonlocal quit_calls
        quit_calls += 1

    customer = make_customer_view(controller, till)
    assert customer is not None
    try:
        till.show()
        customer.show()
        QTest.qWait(20)

        app.screenRemoved.emit(customer_screen)
        QTest.qWait(20)

        assert not customer.isVisible()
        assert till.isVisible()
        assert quit_calls == 0

        # Final cleanup mirroring __main__.py runs cleanly even after CustomerView closed earlier.
        customer.close()
        if not customer.source().isEmpty():
            customer.setSource(QUrl())
        assert customer.source().isEmpty()

        # Closing TillView afterwards triggers the app quit signal.
        till.close()
        QTest.qWait(20)
        assert quit_calls == 1
    finally:
        customer.close()
        till.close()
