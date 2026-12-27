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


def enter(controller: Controller, code: str = "1234") -> None:
    for digit in code:
        controller.lockKey(digit)
    controller.lockOk()


def admin(controller: Controller, screen: str = "admin") -> None:
    """Open an admin screen, giving the passcode (or choosing it) when asked."""
    controller.go(screen)
    while controller.view["lock"]:
        enter(controller)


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
    for name in ("start", "sell", "admin", "refund", "close", "sell"):
        admin(controller, name)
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
    admin(controller)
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


def sale(controller: Controller, *keys: str) -> None:
    for key in keys:
        controller.tap(key)
    controller.go("pay")
    controller.quickCash(0)
    controller.acceptCash()
    controller.newSale()


def test_refunding_everything_leaves_nothing_kept(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    sale(controller, "coffee", "bread")
    admin(controller, "refund")
    controller.refundOpen(1)
    controller.refundAll(True)
    view = controller.view["refund"]
    assert view["keep"] == "$0.00" and view["gives"] == [{"label": "Cash", "amount": "$9.25"}]


def test_a_refund_is_reviewed_confirmed_once_and_restocked(screen) -> None:
    controller, _, tap = screen
    controller.start("Alex")
    sale(controller, "bread", "bread", "coffee")
    assert controller.products["bread"].stock == 6000
    admin(controller, "refund")
    QTest.qWait(50)
    assert controller.view["refund"]["sales"][0]["total"] == "$15.75"
    tap(308, 96)  # the sale in the list
    tap(564, 148)  # All on the first line
    tap(130, 148)  # back into stock
    assert controller.view["refund"]["gives"] == [{"label": "Cash", "amount": "$13.00"}]
    tap(820, 724)  # Review is off until there is a reason
    assert controller.view["refund"]["mode"] == "sale"
    tap(720, 590)  # first reason
    tap(820, 724)  # Review
    assert controller.view["refund"]["mode"] == "review"
    tap(820, 724)  # a second tap where Review was saves nothing
    assert controller.view["refund"]["mode"] == "review"
    tap(308, 724)  # Confirm
    assert controller.view["refund"]["mode"] == "done"
    controller.refundConfirm()  # a second press does nothing
    assert controller.till.store.db.execute("SELECT count(*), sum(money_paid) FROM refund").fetchone() == (1, 1300)
    assert controller.products["bread"].stock == 8000
    controller.refundBack()
    assert controller.view["refund"]["sales"][0]["refunded"]
    controller.refundOpen(1)
    assert controller.view["refund"]["rows"][0]["sold"] == "2 sold, 2 already back"


def test_a_quantity_can_be_typed_and_not_more_than_was_sold(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.tap("cheese")
    for pressed in "0.35":
        controller.key(pressed)
    controller.acceptEntry()
    sale(controller)
    admin(controller, "refund")
    for pressed in "1":
        controller.key(pressed)
    controller.refundOpenTyped()
    controller.refundType(0)
    for pressed in "0.5":
        controller.key(pressed)
    controller.refundTyped()
    assert "Only 0.35" in controller.view["message"] and controller.view["refund"]["typing"]
    controller.key("back")
    controller.key("back")
    controller.key("back")
    for pressed in "0.1":
        controller.key(pressed)
    controller.refundTyped()
    assert controller.view["refund"]["rows"][0]["back"] == "0.1"


def test_a_voucher_sale_offers_one_voucher_fewer(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    for key in ("bread", "bread", "jam"):
        controller.tap(key)
    controller.go("pay")
    controller.payMode("voucher")
    controller.voucherStep(1)
    controller.acceptVouchers()
    controller.quickCash(0)
    controller.acceptCash()
    controller.newSale()
    admin(controller, "refund")
    controller.refundOpen(1)
    controller.refundStep(0, 1)
    controller.refundStep(1, 1)
    view = controller.view["refund"]
    assert view["gives"], view
    assert all("voucher" in c.lower() or c == "The usual way" for c in view["choices"])


def test_every_product_can_be_reached_in_admin(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    admin(controller)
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
    admin(controller, "settings")
    controller.toggleTax()
    controller.go("sell")
    controller.tap("coffee")
    assert controller.view["total"] == "$3.03" and controller.view["taxText"] == "$0.28 tax in total"
    controller.clear()
    admin(controller)
    controller.pick("coffee")
    controller.cycleTax()
    controller.go("sell")
    controller.tap("coffee")
    assert controller.view["total"] == "$2.75" and controller.view["taxText"] == ""


def test_a_rate_can_be_typed(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    admin(controller, "settings")
    controller.toggleTax()
    controller.editRate("standard")
    for pressed in "7.25":
        controller.key(pressed)
    controller.saveRate()
    assert controller.view["taxSettings"]["rates"][0]["percent"] == "7.25%"


def test_admin_opens_only_with_the_passcode_and_locks_on_the_way_out(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.tap("coffee")
    controller.go("admin")
    assert controller.view["screen"] == "sell" and controller.view["lock"]["title"] == "Admin passcode"
    enter(controller, "0000")
    assert controller.view["lock"]["message"] == "Wrong passcode." and controller.view["screen"] == "sell"
    enter(controller)
    assert controller.view["screen"] == "admin" and controller.view["clerk"] == "Alex"
    controller.go("settings")
    assert controller.view["screen"] == "settings"  # no second passcode inside admin
    controller.go("sell")
    assert controller.view["total"] == "$2.75"
    controller.go("admin")
    assert controller.view["lock"]


def test_the_lock_screen_is_worked_by_touch(screen) -> None:
    controller, _, tap = screen
    controller.start("Alex")
    controller.go("admin")
    QTest.qWait(50)
    tap(956, 28)  # where Admin or Back would be: covered by the lock screen
    assert controller.view["lock"] and controller.view["screen"] == "sell"


def test_the_passcode_is_never_shown(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.go("admin")
    controller.lockKey("5")
    controller.lockKey("6")
    assert controller.view["lock"]["dots"].split() == ["\u25cf", "\u25cf"]
    assert controller.view["entry"] == "" and "56" not in str(controller.view["lock"])


def test_nothing_is_changed_without_the_passcode(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.pick("coffee")
    controller.editPrice()
    for pressed in "1.00":
        controller.key(pressed)
    controller.savePrice()
    controller.toggleTax()
    controller.toggleCounted()
    controller.choosePasscode("Admin")
    assert controller.products["coffee"].price == 275 and not controller.tax.enabled
    assert controller.products["coffee"].stock is None and not controller.view["lock"]


def test_wrong_tries_make_the_next_one_wait(screen) -> None:
    controller, _, _ = screen
    now = [1000.0]
    controller.now = lambda: now[0]
    controller.start("Alex")
    controller.go("admin")
    for _attempt in range(5):
        enter(controller, "0000")
    assert "Wait 30 seconds" in controller.view["lock"]["message"]
    enter(controller)  # right, but too soon
    assert controller.view["screen"] == "sell"
    controller.lockCancel()
    controller.go("admin")
    enter(controller)
    assert controller.view["screen"] == "sell"
    now[0] += 31
    enter(controller)
    assert controller.view["screen"] == "admin"


def test_an_unattended_admin_screen_locks(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    admin(controller)
    controller.editPrice()
    controller.idle()
    assert controller.view["lock"]["title"] == "Admin passcode" and not controller.view["admin"]["pricing"]
    controller.lockCancel()
    assert controller.view["screen"] == "sell"
    admin(controller)
    controller.idle()
    enter(controller)
    assert controller.view["screen"] == "admin" and not controller.view["lock"]


def test_a_clerk_with_a_passcode_needs_it(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    admin(controller, "settings")
    controller.choosePasscode("Sam")
    enter(controller, "7788")
    enter(controller, "7788")
    controller.go("start")
    controller.start("Sam")
    assert controller.view["screen"] == "start" and controller.view["lock"]["title"] == "Sam's passcode"
    enter(controller, "1234")  # the admin's is not Sam's
    assert controller.view["screen"] == "start"
    enter(controller, "7788")
    assert controller.view["screen"] == "sell" and controller.view["clerk"] == "Sam"
    admin(controller, "settings")
    controller.removePasscode("Sam")
    controller.removePasscode("Admin")
    assert {p["name"]: p["set"] for p in controller.view["people"]} == {
        "Alex": False, "Sam": False, "Riley": False, "Admin": True
    }


def test_setting_a_passcode_signs_nobody_in(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    admin(controller, "settings")
    controller.choosePasscode("Sam")
    enter(controller, "7788")
    enter(controller, "7788")
    controller.go("sell")
    assert controller.view["clerk"] == "Alex"


def test_admin_can_be_reached_before_anyone_signs_in(screen) -> None:
    controller, _, tap = screen
    tap(956, 28)  # Admin on the start screen
    assert controller.view["lock"]["title"] == "Admin passcode"
    enter(controller)
    assert controller.view["screen"] == "admin"
    controller.go("sell")  # "Back to sales" with nobody signed in
    assert controller.view["screen"] == "start"


def test_the_demo_passcode_hint_goes_once_it_is_changed(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    admin(controller, "settings")
    controller.choosePasscode("Admin")
    enter(controller, "5555")
    enter(controller, "5555")
    controller.go("sell")
    controller.go("admin")
    assert controller.view["lock"]["hint"] == ""


def test_an_unset_typed_quantity_cannot_be_reviewed(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    sale(controller, "coffee", "coffee", "coffee")
    admin(controller, "refund")
    controller.refundOpen(1)
    controller.refundStep(0, 1)
    controller.refundReason("Something else")
    controller.refundType(0)
    controller.key("3")
    controller.refundReview()
    assert controller.view["refund"]["mode"] == "sale" and "Set or Cancel" in controller.view["message"]


def test_a_receipt_that_does_not_exist_is_said(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    admin(controller, "refund")
    controller.key("9")
    controller.refundOpenTyped()
    assert controller.view["message"] == "There is no sale 9."
    controller.key("1")
    controller.key(".")
    controller.refundOpenTyped()
    assert controller.view["message"] == "Type a whole receipt number."


def test_cash_refunded_in_the_demo_comes_off_the_drawer(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    sale(controller, "bread", "bread")
    admin(controller, "close")
    before = controller.view["close"]["expected"]
    admin(controller, "refund")
    controller.refundOpen(1)
    controller.refundAll(True)
    controller.refundReason("Something else")
    controller.refundReview()
    controller.refundConfirm()
    admin(controller, "close")
    assert (before, controller.view["close"]["expected"]) == ("$529.35", "$516.35")


def test_a_long_return_is_read_back_in_pages(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    keys = [k for k, p in controller.products.items() if not p.weighed][:13]
    for key in keys:
        controller.tap(key)
        controller.answer(True)
    sale(controller)
    admin(controller, "refund")
    controller.refundOpen(1)
    controller.refundAll(True)
    controller.refundReason("Something else")
    controller.refundReview()
    view = controller.view["refund"]
    assert len(view["returned"]) == 12 and view["reviewPages"] == 2
    controller.refundTurn(1)
    assert len(controller.view["refund"]["returned"]) == 1


def test_a_discount_code_comes_off_the_sale_and_returns_give_back_what_was_paid(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.tap("bread")
    controller.openDiscount()
    for digit in "555":
        controller.key(digit)
    controller.applyCode()
    assert controller.view["total"] == "$5.85" and controller.view["discountText"] == "$0.65 off"
    assert controller.view["cart"][0]["total"] == "$6.50" and not controller.view["discount"]
    sale(controller)
    admin(controller, "refund")
    controller.refundOpen(1)
    controller.refundAll(True)
    assert controller.view["refund"]["gives"] == [{"label": "Cash", "amount": "$5.85"}]


def test_an_admin_discount_needs_the_passcode_and_opens_no_admin_screen(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.tap("bread")
    controller.openDiscount()
    controller.adminDiscount()
    assert controller.view["lock"]["title"] == "Admin passcode"
    enter(controller)
    assert controller.view["screen"] == "sell" and controller.view["discount"]["mode"] == "admin"
    for digit in "25":
        controller.key(digit)
    assert controller.view["discount"]["preview"] == "$6.50 becomes $4.87"
    controller.applyDiscount()
    assert controller.view["total"] == "$4.87"
    controller.go("admin")
    assert controller.view["lock"], "giving a discount must not leave the admin screens open"


def test_wrong_codes_make_the_next_one_wait(screen) -> None:
    controller, _, _ = screen
    now = [100.0]
    controller.now = lambda: now[0]
    controller.start("Alex")
    controller.tap("bread")
    controller.openDiscount()

    def type_code(code: str) -> None:
        for digit in code:
            controller.key(digit)
        controller.applyCode()

    for _attempt in range(5):
        type_code("9")
    type_code("555")
    assert "Wait" in controller.view["message"] and controller.view["total"] == "$6.50"
    now[0] += 31
    type_code("555")
    assert controller.view["total"] == "$5.85"


def test_codes_are_added_and_removed_in_settings(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    admin(controller, "settings")
    controller.startCode()
    for digit in "777":
        controller.key(digit)
    controller.saveCode()
    controller.discountByAmount(True)
    controller.key("2")
    controller.saveCode()
    assert {"code": "777", "off": "$2.00"} in controller.view["codes"]
    controller.removeCode("777")
    assert [c["code"] for c in controller.view["codes"]] == ["555"]


def discounted(controller: Controller, *digits: str) -> None:
    """An admin discount on what is in the basket."""
    controller.openDiscount()
    controller.adminDiscount()
    enter(controller)
    for digit in digits:
        controller.key(digit)
    controller.applyDiscount()


def test_a_discount_does_not_pass_to_the_next_customer_and_undo_brings_it_back(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.tap("soap")
    discounted(controller, "5", "0")
    controller.clear()
    controller.undo()
    assert controller.view["total"] == "$2.99"
    controller.remove(0)
    controller.tap("soap")
    assert controller.view["total"] == "$5.99"


def test_a_sale_discounted_to_nothing_can_be_finished(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.tap("bread")
    discounted(controller, "1", "0", "0")
    controller.go("pay")
    assert controller.view["pay"]["nothingDue"] and controller.view["pay"]["canAccept"]
    controller.acceptCash()
    assert controller.view["screen"] == "saved" and controller.products["bread"].stock == 7000
    controller.newSale()
    admin(controller, "refund")
    controller.refundOpen(1)
    controller.refundAll(True)
    controller.refundReason("Something else")
    controller.refundReview()
    controller.refundConfirm()
    assert controller.view["refund"]["mode"] == "done" and controller.view["refund"]["gives"] == []
    assert controller.products["bread"].stock == 7000


def test_typing_a_quantity_closes_the_discount_panel(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.tap("soap")
    controller.openDiscount()
    controller.typeQuantity(0)
    assert not controller.view["discount"] and controller.view["weigh"]


def test_a_left_behind_new_code_does_not_eat_the_decimal_point(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    admin(controller, "settings")
    controller.startCode()
    controller.idle()
    controller.lockCancel()
    controller.tap("cheese")
    for pressed in "1.25":
        controller.key(pressed)
    assert controller.view["entry"] == "1.25"


def test_editing_a_tax_rate_closes_the_new_code_panel(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    admin(controller, "settings")
    controller.toggleTax()
    controller.startCode()
    controller.editRate("standard")
    for pressed in "8.5":
        controller.key(pressed)
    assert controller.view["entry"] == "8.5" and not controller.view["newCode"]


def test_an_admin_discount_panel_locks_when_left(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.tap("soap")
    controller.openDiscount()
    controller.adminDiscount()
    enter(controller)
    assert controller._idle.isActive()
    controller.idle()
    assert not controller.view["discount"]
    controller.key("9")
    controller.applyDiscount()
    assert controller.view["total"] == "$5.99"


def test_a_known_code_does_not_wipe_the_count_of_wrong_ones(screen) -> None:
    controller, _, _ = screen
    controller.now = lambda: 100.0
    controller.start("Alex")
    controller.tap("bread")
    controller.openDiscount()

    def type_code(code: str) -> None:
        controller.openDiscount()
        for digit in code:
            controller.key(digit)
        controller.applyCode()

    for _attempt in range(4):
        type_code("9")
    type_code("555")
    type_code("9")
    type_code("555")
    assert "Wait" in controller.view["message"]


def test_undo_does_not_change_a_discount_given_after_the_removal(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.tap("soap")
    controller.tap("bread")
    controller.remove(0)
    discounted(controller, "5", "0")
    assert not controller.view["canUndo"] and controller.view["total"] == "$3.25"


def type_name(controller: Controller, name: str) -> None:
    for letter in name:
        controller.nameKey(letter.lower())
    controller.nameOk()


def test_a_new_product_needs_only_a_name_and_a_price_and_sells_at_once(screen) -> None:
    controller, _, tap = screen
    controller.start("Alex")
    controller.tap("coffee")
    admin(controller)
    QTest.qWait(50)
    tap(648, 720)  # New product
    assert controller.view["naming"]["title"] == "Name of the new product"
    type_name(controller, "plum jam")
    for pressed in "8.50":
        controller.key(pressed)
    controller.savePrice()
    assert controller.view["admin"]["name"] == "Plum jam" and controller.view["admin"]["price"] == "$8.50"
    controller.go("sell")
    assert controller.view["total"] == "$2.75", "the basket is left as it was"
    controller.turnPage(1)
    key = controller.view["tiles"][0]["key"]
    controller.tap(key)
    assert controller.view["total"] == "$11.25"


def test_a_product_can_be_renamed_but_not_to_a_name_in_use(screen) -> None:
    controller, _, tap = screen
    controller.start("Alex")
    admin(controller)
    controller.pick("coffee")
    controller.renameProduct()
    for _ in "Coffee":
        controller.nameBack()
    type_name(controller, "lemonade")
    assert "already a product" in controller.view["naming"]["message"]
    for _ in "lemonade":
        controller.nameBack()
    QTest.qWait(50)
    tap(61, 366)  # the q key
    type_name(controller, "uiche")
    assert controller.view["admin"]["name"] == "Quiche" and not controller.view["naming"]


def test_product_details_are_changed_with_a_tap(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    admin(controller)
    controller.pick("cookie")
    controller.cycleCategory()
    controller.toggleCounted()  # a counted item cannot change between pieces and weight
    controller.toggleWeighed()
    controller.toggleVoucherOk()
    p = controller.products["cookie"]
    assert (p.category, p.weighed, p.unit, p.voucher_ok) == ("Drinks", True, "kg", True)
    controller.toggleHidden()
    controller.go("sell")
    assert "cookie" not in [t["key"] for t in controller.view["tiles"]]


def test_stock_is_corrected_to_what_is_on_the_shelf(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    admin(controller)
    controller.pick("bread")
    controller.startCorrection()
    for pressed in "5":
        controller.key(pressed)
    controller.saveCorrection()
    assert controller.view["admin"]["stock"] == "5" and controller.products["bread"].stock == 5000


def test_a_changed_product_does_not_join_the_old_basket_line(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.tap("bread")
    admin(controller)
    controller.pick("bread")
    controller.toggleVoucherOk()
    controller.go("sell")
    controller.tap("bread")
    assert [row["quantity"] for row in controller.view["cart"]] == ["1", "1"]


def test_hiding_the_only_product_on_a_page_shows_the_page_before(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    admin(controller)
    controller.newProduct()
    type_name(controller, "plum")
    controller.key("2")
    controller.savePrice()
    key = controller.view["admin"]["key"]
    controller.go("sell")
    controller.turnPage(1)
    admin(controller)
    controller.pick(key)
    controller.toggleHidden()
    controller.go("sell")
    assert controller.view["page"] == 0 and len(controller.view["tiles"]) == 16


def test_counted_pieces_are_not_turned_into_kilograms_or_halves(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    admin(controller)
    controller.pick("bread")
    controller.toggleWeighed()
    assert not controller.products["bread"].weighed and "Count stock off" in controller.view["message"]
    controller.startCorrection()
    for pressed in "1.5":
        controller.key(pressed)
    controller.saveCorrection()
    assert controller.products["bread"].stock == 8000 and controller.view["message"] == "Count whole items."


def wait_idle(controller: Controller, timeout_ms: int = 3000) -> None:
    """Process Qt events until any off-UI-thread import/export task finishes."""
    waited = 0
    while waited < timeout_ms:
        QTest.qWait(20)
        waited += 20
        imp = controller.view.get("importing") or {}
        if not imp.get("busy") and not controller._bg_callbacks:
            return
    raise AssertionError("background import/export task did not finish in time")


def test_import_screen_requires_admin_passcode_and_locks_on_idle(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.go("import")
    assert controller.view["lock"]["title"] == "Admin passcode"
    assert controller.view["screen"] == "sell"
    enter(controller)
    assert controller.view["screen"] == "import"
    controller.idle()
    assert controller.view["lock"]["title"] == "Admin passcode"


def test_export_template_and_reimport_unchanged_end_to_end(screen, tmp_path) -> None:
    controller, _, _ = screen
    controller.set_import_folder(tmp_path)
    admin(controller)
    controller.exportTemplate()
    wait_idle(controller)
    template = tmp_path / "napos-catalog-template.csv"
    assert template.exists()
    assert "napos-catalog-template.csv" in controller.view["notice"]

    controller.go("import")
    assert controller.view["screen"] == "import"
    assert controller.view["importing"]["step"] == "files"
    controller.importSelectFile(str(template))
    wait_idle(controller)
    assert controller.view["importing"]["step"] == "mapping"
    assert controller.view["importing"]["preset"] == "native"

    controller.importRunPreview()
    wait_idle(controller)
    imp = controller.view["importing"]
    assert imp["step"] == "preview"
    assert imp["errorCount"] == 0 and imp["newCount"] == 4 and imp["canCommit"]

    controller.importCommit()
    wait_idle(controller)
    imp = controller.view["importing"]
    assert imp["step"] == "done" and imp["doneAdded"] == 4
    assert "apple-pie" in controller.products and controller.products["apple-pie"].stock == 10000
    assert controller.products["apple-pie"].barcode == "0123456789012"


def test_square_and_shopify_csv_auto_map_and_import(screen, tmp_path) -> None:
    controller, _, _ = screen
    controller.set_import_folder(tmp_path)
    admin(controller, "import")

    square_file = tmp_path / "square-export.csv"
    square_file.write_text(
        "Token,Item Name,SKU,Category,GTIN,Price,Unit,Current Quantity Main,Archived\n"
        "T1,Cold Brew,cold-brew,Drinks,5550001112223,4.25,Each,9,N\n"
        "T2,Bread loaf,bread,Food,,7.00,Each,8,N\n",
        encoding="utf-8",
    )
    controller.importSelectFile(str(square_file))
    wait_idle(controller)
    assert controller.view["importing"]["preset"] == "square"
    controller.importRunPreview()
    wait_idle(controller)
    imp = controller.view["importing"]
    assert imp["newCount"] == 1 and imp["updateCount"] == 1 and imp["canCommit"]
    controller.importCommit()
    wait_idle(controller)
    assert controller.products["cold-brew"].price == 425
    assert controller.products["bread"].price == 700

    shopify_file = tmp_path / "shopify-export.csv"
    shopify_file.write_text(
        "Handle,Title,Type,Variant SKU,Variant Inventory Qty,Variant Price,Variant Taxable,Variant Barcode,Status\n"
        "matcha,Matcha Tin,Drinks,matcha-tin,5,14.00,FALSE,7778889990001,active\n",
        encoding="utf-8",
    )
    controller.importBack()  # back to files from done
    controller.importSelectFile(str(shopify_file))
    wait_idle(controller)
    assert controller.view["importing"]["preset"] == "shopify"
    controller.importRunPreview()
    wait_idle(controller)
    assert controller.view["importing"]["canCommit"]
    controller.importCommit()
    wait_idle(controller)
    assert controller.products["matcha-tin"].tax == "none"
    assert controller.products["matcha-tin"].stock == 5000


def test_invalid_csv_blocks_commit_exports_error_report_and_leaves_db_unchanged(screen, tmp_path) -> None:
    controller, _, _ = screen
    controller.set_import_folder(tmp_path)
    before = dict(controller.products)
    admin(controller, "import")

    bad_file = tmp_path / "bad-catalog.csv"
    bad_file.write_text(
        "key,name,price,tax\n"
        "good-one,Good One,3.50,\n"
        "neg-one,Neg Price,-1.00,\n"
        "bad-tax,Unknown Tax,4.00,missing_rate\n",
        encoding="utf-8",
    )
    controller.importSelectFile(str(bad_file))
    wait_idle(controller)
    controller.importRunPreview()
    wait_idle(controller)
    imp = controller.view["importing"]
    assert imp["step"] == "preview"
    assert imp["errorCount"] == 2
    assert not imp["canCommit"]

    controller.importCommit()  # blocked; must do nothing
    wait_idle(controller)
    assert controller.view["importing"]["step"] == "preview"

    controller.importExportErrors()
    wait_idle(controller)
    report = tmp_path / "napos-import-errors.csv"
    assert report.exists()
    content = report.read_text(encoding="utf-8")
    assert "neg-one" not in content or "price" in content
    assert "missing_rate" in content

    controller.go("admin")
    assert dict(controller.products) == before


def test_export_catalog_csv_from_admin_products(screen, tmp_path) -> None:
    controller, _, _ = screen
    controller.set_import_folder(tmp_path)
    admin(controller)
    controller.exportCatalog()
    wait_idle(controller)
    dest = tmp_path / "napos-catalog-export.csv"
    assert dest.exists()
    assert "bread,Bread loaf,6.50" in dest.read_text(encoding="utf-8")
