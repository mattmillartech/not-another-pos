"""Load the real screens off screen and drive a sale through them."""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_BACKEND", "software")

from PySide6.QtCore import QPoint, Qt, qInstallMessageHandler
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest

from napos.ui.controller import Controller
from napos.ui.window import make_view

MESSAGES: list[str] = []


@pytest.fixture(scope="module")
def app() -> QGuiApplication:
    qInstallMessageHandler(lambda kind, context, text: MESSAGES.append(text))
    return QGuiApplication.instance() or QGuiApplication([])


@pytest.fixture
def screen(app):
    MESSAGES.clear()
    controller = Controller()
    view = make_view(controller)
    view.show()
    QTest.qWait(50)

    def tap(x: int, y: int) -> None:
        QTest.mouseClick(view, Qt.MouseButton.LeftButton, pos=QPoint(x, y))
        QTest.qWait(30)

    yield controller, view, tap
    view.close()
    errors = [m for m in MESSAGES if ".qml" in m]
    assert not errors, errors


def test_a_cash_sale_by_touch(screen) -> None:
    controller, _, tap = screen
    tap(512, 270)  # first clerk
    assert controller.view["screen"] == "sell"
    tap(80, 250)  # first product tile
    tap(80, 250)
    assert controller.view["total"] == "$13.00"
    tap(815, 728)  # Pay
    assert controller.view["screen"] == "pay"
    tap(178, 276)  # $5 ... part payment
    assert controller.view["pay"]["part"]
    tap(178, 356)  # $20
    assert controller.view["pay"]["change"] == "$7.00"
    tap(412, 716)  # Accept cash
    assert controller.view["screen"] == "saved"


def test_every_screen_loads(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    for name in ("sell", "admin", "refund", "close", "sell"):
        controller.go(name)
        QTest.qWait(30)
    controller.tap("cheese")
    for pressed in "0.35":
        controller.key(pressed)
    controller.acceptEntry()
    controller.tap("bread")
    controller.go("pay")
    for mode in ("others", "voucher", "card", "cash"):
        controller.payMode(mode)
        QTest.qWait(30)


def test_stock_falls_only_when_a_sale_completes(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.tap("bread")
    assert controller.products["bread"].stock == 8000
    controller.go("pay")
    controller.quickCash(0)
    controller.acceptCash()
    assert controller.products["bread"].stock == 7000


def test_typed_quantity_replaces_the_line(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.tap("coffee")
    controller.typeQuantity(0)
    for pressed in "10":
        controller.key(pressed)
    controller.acceptEntry()
    assert controller.view["total"] == "$27.50"


def test_new_price_leaves_the_basket_line_alone(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.tap("coffee")
    controller.go("admin")
    controller.pick("coffee")
    controller.editPrice()
    for pressed in "3.00":
        controller.key(pressed)
    controller.savePrice()
    controller.go("sell")
    controller.tap("coffee")
    assert [row["total"] for row in controller.view["cart"]] == ["$2.75", "$3.00"]


def test_cart_shows_the_newest_four_lines(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    for key in ("bread", "pie", "honey", "sandwich", "coffee", "lemonade"):
        controller.tap(key)
    assert [row["name"] for row in controller.view["cart"]][-1] == "Lemonade"
    assert len(controller.view["cart"]) == 4
    assert controller.view["cartBefore"] and not controller.view["cartAfter"]
    controller.turnCart(-1)
    assert controller.view["cart"][0]["name"] == "Bread loaf"


def test_selling_past_the_count_asks_once(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.tap("cookie")
    assert controller.view["ask"] == "Cookie" and controller.view["count"] == 0
    controller.answer(False)
    assert controller.view["count"] == 0
    controller.tap("cookie")
    controller.answer(True)
    controller.tap("cookie")
    assert controller.view["ask"] == "" and controller.view["total"] == "$3.50"


def test_cart_cannot_change_on_the_pay_screen(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.tap("bread")
    controller.go("pay")
    controller.typeQuantity(0)
    controller.step(0, 1)
    controller.remove(0)
    assert controller.view["total"] == "$6.50" and controller.view["weigh"] == {}
    controller.quickCash(0)
    controller.acceptCash()
    controller.newSale()
    assert controller.view["count"] == 0


def test_an_unsure_card_payment_stays_until_settled(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.tap("bread")
    controller.go("pay")
    controller.payMode("others")
    controller.payMode("card")
    controller.cardResult("unsure")
    controller.go("sell")
    controller.payMode("cash")
    assert controller.view["screen"] == "pay" and controller.view["pay"]["mode"] == "card"
    controller.cardResult("approved")
    assert controller.view["screen"] == "saved"


def test_undo_never_reverts_a_later_change(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.tap("bread")
    controller.tap("soap")
    controller.remove(0)
    controller.step(0, 1)
    controller.undo()
    assert [row["quantity"] for row in controller.view["cart"]] == ["2"]


def test_refunding_everything_leaves_nothing_kept(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.go("refund")
    controller.refundAll(True)
    assert controller.view["refund"]["keep"] == "$0.00"


def test_every_product_can_be_reached_in_admin(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.go("admin")
    names = [row["name"] for row in controller.view["admin"]["list"]]
    controller.turnAdmin(1)
    names += [row["name"] for row in controller.view["admin"]["list"]]
    assert len(set(names)) == len(controller.products)


def test_undo_is_off_on_the_pay_screen_and_keeps_a_typed_weight(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.tap("bread")
    controller.tap("soap")
    controller.remove(1)
    controller.go("pay")
    assert not controller.view["canUndo"]
    controller.go("sell")
    controller.tap("cheese")
    for pressed in "0.35":
        controller.key(pressed)
    controller.undo()
    assert controller.view["entry"] == "0.35" and controller.view["weigh"]["name"] == "Cheese"
    assert controller.view["count"] == 2


def test_declining_sell_anyway_keeps_undo(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.tap("soap")
    controller.tap("cookie")
    controller.answer(True)
    controller.remove(0)
    controller._allowed.clear()
    controller.step(0, 1)
    controller.answer(False)
    assert controller.view["canUndo"]


def test_the_clerk_is_told_why_cash_is_refused(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.tap("soap")
    controller.go("pay")
    for pressed in "5.99":
        controller.key(pressed)
    assert controller.view["pay"]["hint"] == "Cash must be a multiple of $0.05"


def test_nothing_changes_while_sell_anyway_is_asked(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.tap("soap")
    controller.tap("bread")
    controller.remove(0)
    controller.tap("cookie")
    controller.undo()
    controller.tap("soap")
    assert [row["name"] for row in controller.view["cart"]] == ["Bread loaf"]
    controller.answer(True)
    assert [row["name"] for row in controller.view["cart"]] == ["Bread loaf", "Cookie"]


def test_tax_is_switched_on_for_the_till_and_set_per_item(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.tap("coffee")
    assert controller.view["total"] == "$2.75"
    controller.clear()
    controller.go("settings")
    controller.toggleTax()
    controller.go("sell")
    controller.tap("coffee")
    assert controller.view["total"] == "$3.03" and controller.view["taxText"] == "$0.28 tax in total"
    controller.clear()
    controller.go("admin")
    controller.pick("coffee")
    controller.cycleTax()
    controller.go("sell")
    controller.tap("coffee")
    assert controller.view["total"] == "$2.75" and controller.view["taxText"] == ""


def test_a_rate_can_be_typed(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.go("settings")
    controller.toggleTax()
    controller.editRate("standard")
    for pressed in "7.25":
        controller.key(pressed)
    controller.saveRate()
    assert controller.view["taxSettings"]["rates"][0]["percent"] == "7.25%"
