"""The screen facing the customer: their own sale, and nothing that is the shop's."""

from __future__ import annotations

from dataclasses import replace
from typing import Any, cast

import pytest
from PySide6.QtCore import QObject, QRect, QUrl, Signal
from PySide6.QtGui import QGuiApplication, QScreen
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest
from ui_helpers import admin, assert_no_text_overlap, enter, sell, type_keys, visible_words

from napos import demo
from napos.__main__ import controller_for
from napos.domain.sale import Product
from napos.domain.tax import TaxRate, TaxSettings
from napos.services.access import hash_passcode
from napos.services.till import open_demo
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

    # The platform ignored setScreen. Do not return a window on the till display.
    assert make_customer_view(controller, till) is None
    assert activated == 1
    activated = 0
    monkeypatch.setattr(CustomerView, "screen", lambda self: customer_screen)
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


def _custom_controller(
    products: tuple[Product, ...],
    *,
    tax: TaxSettings | None = None,
    cash_step: int = 1,
) -> Controller:
    people = demo.people()
    people[-1].passcode = hash_passcode("1234")
    till = open_demo(products, tax or TaxSettings(), demo.METHODS, people, cash_step=cash_step)
    controller = Controller(till)
    controller.start(till.clerks()[0])
    return controller


def _type_name(controller: Controller, text: str) -> None:
    for ch in text:
        controller.nameKey(ch)
    controller.nameOk()


def test_line_details_weights_and_privacy_boundary() -> None:
    products = (
        Product("bread", "Artisan Sourdough", 450, "Bakery", cost=180),
        Product("water", "Sparkling Water", 180, "Drinks", pack_name="6-pack", pack_size=6, pack_price=900),
        Product("apples", "Organic Apples", 480, "Produce", weighed=True, unit="kg", tare=100),
        Product("honey", "Local Honey", 466, "Pantry"),
    )
    tax = TaxSettings(True, False, (TaxRate("std", "Tax", 800),), "std")
    controller = _custom_controller(products, tax=tax)
    try:
        # 1. Discounted item with internal clerk note.
        controller.tap("bread")
        controller.typeQuantity(0)
        controller.openLineDiscount()
        type_keys(controller, "10")
        controller.applyDiscount()
        controller.editLineNote(0)
        _type_name(controller, "VIP clerk secret note")

        # 2. Pack-priced item.
        controller.tap("water")
        controller.stepPack(1, 1)

        # 3. Weighed item with preset tare.
        controller.tap("apples")
        type_keys(controller, "1.35")
        controller.acceptEntry()

        # 4. Line tax-exempt item.
        controller.tap("honey")
        controller.typeQuantity(3)
        controller.toggleLineTaxExempt()
        enter(controller)
        controller.applyTaxExempt()

        # Add internal sale note, customer name, and hide bread from catalogue.
        controller.editSaleNote()
        _type_name(controller, "Backroom clerk reminder")
        controller.sale.customer_name = "Private Customer Name"
        controller.till.put_product(replace(controller.products["bread"], hidden=True))
        controller.products["bread"] = replace(controller.products["bread"], hidden=True)

        view = shown(controller)
        lines = {line["name"]: line for line in view["lines"]}

        assert "$4.50 each" in lines["Artisan Sourdough"]["detail"]
        assert "10% off" in lines["Artisan Sourdough"]["detail"]
        assert "VIP clerk secret note" not in lines["Artisan Sourdough"]["detail"]
        assert "Note:" not in lines["Artisan Sourdough"]["detail"]
        assert "Removed from catalogue" not in lines["Artisan Sourdough"]["detail"]

        assert "6-pack" in lines["Sparkling Water"]["detail"]
        assert "$9.00 a 6-pack" in lines["Sparkling Water"]["detail"]

        assert "$4.80 / kg" in lines["Organic Apples"]["detail"]
        assert "Gross 1.35" in lines["Organic Apples"]["weights"]
        assert "Tare 0.1" in lines["Organic Apples"]["weights"]

        assert "Tax exempt" in lines["Local Honey"]["detail"]

        # Confirm clerk-only data never reaches any field of the customer payload.
        serialized = repr(view)
        for forbidden in (
            "VIP clerk secret note",
            "Backroom clerk reminder",
            "Removed from catalogue",
            "Private Customer Name",
            "1234",
            "1.80",
        ):
            assert forbidden not in serialized
    finally:
        controller.till.close()


@pytest.mark.parametrize("reload", [False, True])
def test_customer_display_never_exposes_the_full_gift_card_code(reload: bool) -> None:
    controller = signed_in()
    try:
        code = "GC-4829-1037"
        controller.sale.add_gift_card(1000, code, reload=reload)
        payload = shown(controller)
        assert "Gift card" in payload["lines"][-1]["name"]
        assert code not in repr(payload)
        assert "4829" not in repr(payload)
    finally:
        controller.till.close()


def test_customer_partial_cash_balance_matches_rounding_label() -> None:
    controller = _custom_controller((Product("honey", "Honey", 466, "Pantry"),), cash_step=5)
    try:
        controller.tap("honey")
        controller.sale.pay_cash(200)
        controller.go("pay")
        view = shown(controller)
        assert view["due"] == view["cashDue"] == "$2.65"
        assert view["roundedNote"] == "$2.66 before rounding"
        controller.payMode("card")
        assert shown(controller)["due"] == "$2.66"
    finally:
        controller.till.close()


def test_cash_rounding_and_pending_card_payload() -> None:
    products = (Product("honey", "Local Honey", 466, "Pantry"),)
    controller = _custom_controller(products, cash_step=5)
    try:
        controller.tap("honey")
        # Not on pay screen yet: rounding cue stays off.
        on_sell = shown(controller)
        assert on_sell["total"] == "$4.66"
        assert on_sell["cashDue"] == "$4.65"
        assert on_sell["cashRounded"] is False
        assert on_sell["roundedNote"] == ""
        assert on_sell["hasPending"] is False

        # On pay screen in cash mode: rounding cue is active.
        controller.go("pay")
        on_cash = shown(controller)
        assert on_cash["cashRounded"] is True
        assert on_cash["cashDue"] == "$4.65"
        assert on_cash["roundedNote"] == "$4.66 before rounding"

        # Switching to card turns off cash rounding; starting card exposes pending state.
        controller.payMode("card")
        assert shown(controller)["cashRounded"] is False
        controller.paying.stageCard("Debit")
        controller.paying.startCard()
        pending = shown(controller)
        assert pending["hasPending"] is True
        assert pending["pendingMethod"] == "Debit"
        assert pending["pending"] == "$4.66"

        # Decline card and finish with rounded cash ($5.00 tendered -> $0.35 change).
        controller.cardResult("declined")
        assert shown(controller)["hasPending"] is False
        controller.payMode("cash")
        type_keys(controller, "5")
        controller.acceptCash()

        done = shown(controller)
        assert done["mode"] == "done"
        assert done["total"] == "$4.65"
        assert done["cashRounded"] is True
        assert done["roundedNote"] == "$4.66 before rounding"
        assert done["hasChange"] is True
        assert done["change"] == "$0.35"
    finally:
        controller.till.close()


def test_rich_layout_and_stress_states_have_no_text_overlap(app: QGuiApplication) -> None:
    products = (
        Product(
            "long",
            "Extraordinary Heirloom Stoneground Artisan Sourdough Country Boule With Rosemary",
            12345678,
            "Bakery",
        ),
        Product("water", "Sparkling Water", 180, "Drinks", pack_name="6-pack", pack_size=6, pack_price=900),
        Product("apples", "Organic Apples", 480, "Produce", weighed=True, unit="kg", tare=100),
        Product("honey", "Local Honey", 466, "Pantry"),
        Product("cheddar", "Aged Cheddar", 1800, "Deli", weighed=True, unit="kg", tare=50),
    )
    tax = TaxSettings(True, False, (TaxRate("std", "Tax", 825),), "std")
    controller = _custom_controller(products, tax=tax, cash_step=5)
    till = make_view(controller)
    view = CustomerView(controller, till.screen())
    view.setGeometry(0, 0, 1024, 768)
    view.show()

    def words() -> list[str]:
        QTest.qWait(50)
        assert_no_text_overlap(view)
        return [word.text for word in visible_words(view)]

    try:
        # 1. Idle weighing with active tare centers the weighing card vertically and shows Gross/Tare/Net.
        controller.tap("cheddar")
        type_keys(controller, "0.42")
        idle_weigh = words()
        assert "Welcome" not in idle_weigh
        assert any("Gross 0.42 kg" in w and "Tare 0.05 kg" in w for w in idle_weigh)
        assert any(w.startswith("Net 0.37 kg") for w in idle_weigh)
        root = view.rootObject()
        assert root is not None
        card = root.findChild(QObject, "weighingCard")
        assert isinstance(card, QQuickItem)
        expected_center_y = 96 + (768 - 96) / 2
        actual_center_y = float(card.property("y")) + float(card.property("height")) / 2
        assert abs(actual_center_y - expected_center_y) <= 2
        controller.cancelEntry()

        # 2. Six-figure sale with long names, packs, weighed tare, line tax-exempt, sale discount, and live weighing.
        controller.tap("long")
        controller.tap("water")
        controller.stepPack(1, 1)
        controller.tap("apples")
        type_keys(controller, "1.35")
        controller.acceptEntry()
        controller.tap("honey")
        controller.typeQuantity(3)
        controller.toggleLineTaxExempt()
        enter(controller)
        controller.applyTaxExempt()
        controller.openDiscount()
        type_keys(controller, "5")
        controller.applyDiscount()

        # Open live weighing card with active tare during the sale.
        controller.tap("cheddar")
        type_keys(controller, "0.42")
        sale_weigh = words()
        assert any("Gross 0.42 kg" in w and "Tare 0.05 kg" in w for w in sale_weigh)
        assert any("Gross 1.35" in w and "Tare 0.1" in w for w in sale_weigh)
        assert any("Tax exempt" in w for w in sale_weigh)
        controller.cancelEntry()

        # 3. Split tender + cash rounding cue on six-figure total.
        controller.go("pay")
        type_keys(controller, "50000")
        controller.acceptCash()
        pay_cash = words()
        assert any(w.startswith("Paid $50,000.00") and "Still to pay" in w for w in pay_cash)
        if shown(controller)["cashRounded"]:
            assert any(w.startswith("Cash due (rounded)") for w in pay_cash)

        # 4. Pending card terminal cue with split payment already recorded.
        controller.payMode("card")
        controller.paying.stageCard("Debit")
        controller.paying.startCard()
        pay_card = words()
        assert any(w.startswith("Waiting for Debit") for w in pay_card)
        assert any(w.startswith("Paid $50,000.00") for w in pay_card)

        # 5. Finish with cash rounding and verify completion screen has no overlap.
        controller.cardResult("declined")
        controller.payMode("cash")
        controller.quickCash(0)
        controller.acceptCash()
        done_words = words()
        assert "Thank you" in done_words
        if shown(controller)["cashRounded"]:
            assert any("before rounding" in w for w in done_words)
    finally:
        view.close()
        till.close()
        controller.till.close()
