"""Load the real screens off screen and drive a sale through them."""

import os
import re
from dataclasses import replace
from pathlib import Path
from threading import Event, Thread

import pytest
from PySide6.QtCore import QEventLoop, QObject, QPoint, QPointF, Qt, QTimer, QUrl
from PySide6.QtGui import QFont, QFontDatabase, QFontMetrics, QGuiApplication, QImage
from PySide6.QtTest import QTest
from ui_helpers import admin, enter, labels, sell, type_keys
from ui_helpers import tap as click_view

from napos import demo
from napos.agent.exchange import CATALOG, Exchange
from napos.data.reports import Reach, ReportStore
from napos.domain.access import MAX_WAIT, Person
from napos.domain.discount import CODE, Discount
from napos.domain.sale import Product
from napos.domain.tax import TaxSettings
from napos.services import agent as agent_service
from napos.services.access import hash_passcode
from napos.services.till import CODE_QUIET, open_demo
from napos.ui.controller import ADMIN_ROWS, Controller, demo_till
from napos.ui.window import make_view


@pytest.fixture
def screen(app: QGuiApplication, qt_messages: list[str]):
    qt_messages.clear()
    controller = Controller()
    view = make_view(controller)
    view.show()
    QTest.qWait(50)

    def tap(x: int, y: int) -> None:
        click_view(view, x, y)

    yield controller, view, tap
    view.setSource(QUrl())
    view.close()
    errors = [m for m in qt_messages if ".qml" in m]
    assert not errors, errors


def test_a_cash_sale_by_touch(screen) -> None:
    controller, _, tap = screen
    tap(312, 268)  # first clerk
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
    type_keys(controller, "0.35")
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
    type_keys(controller, "10")
    controller.acceptEntry()
    assert controller.view["total"] == "$27.50"


def test_new_price_leaves_the_basket_line_alone(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.tap("coffee")
    admin(controller)
    controller.pick("coffee")
    controller.editPrice()
    type_keys(controller, "3.00")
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
    sell(controller, "coffee", "bread", new_sale=True)
    admin(controller, "refund")
    controller.refundOpen(1)
    controller.refundAll(True)
    view = controller.view["refund"]
    assert view["keep"] == "$0.00" and view["gives"] == [{"label": "Cash", "amount": "$9.25"}]


def test_a_refund_is_reviewed_confirmed_once_and_restocked(screen) -> None:
    controller, _, tap = screen
    controller.start("Alex")
    sell(controller, "bread", "bread", "coffee", new_sale=True)
    assert controller.products["bread"].stock == 6000
    admin(controller, "refund")
    QTest.qWait(50)
    assert controller.view["refund"]["sales"][0]["total"] == "$15.75"
    tap(308, 152)  # the sale in the list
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
    type_keys(controller, "0.35")
    controller.acceptEntry()
    sell(controller, new_sale=True)
    admin(controller, "refund")
    type_keys(controller, "1")
    controller.refundOpenTyped()
    controller.refundType(0)
    type_keys(controller, "0.5")
    controller.refundTyped()
    assert "Only 0.35" in controller.view["message"] and controller.view["refund"]["typing"]
    controller.key("back")
    controller.key("back")
    controller.key("back")
    type_keys(controller, "0.1")
    controller.refundTyped()
    assert controller.view["refund"]["rows"][0]["back"] == "0.1"


def test_a_voucher_sale_offers_one_voucher_fewer(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    for key in ("bread", "bread", "jam"):
        controller.tap(key)
    controller.go("pay")
    controller.paying.payOther("")
    controller.paying.voucherStep(1)
    controller.paying.acceptOther()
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
    for _ in range(controller.view["admin"]["pages"] - 1):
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
    type_keys(controller, "0.35")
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
    type_keys(controller, "5.99")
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
    controller.clear()
    admin(controller, "settings")
    controller.toggleTax()
    controller.go("sell")
    controller.tap("coffee")
    assert controller.view["subtotal"] == "$2.75"
    assert controller.view["total"] == "$3.03" and controller.view["taxText"] == "+$0.28 tax added"
    controller.clear()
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
    type_keys(controller, "7.25")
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
    type_keys(controller, "1.00")
    controller.savePrice()
    controller.toggleTax()
    controller.toggleCounted()
    controller.choosePasscode("Admin")
    assert controller.products["coffee"].price == 275 and not controller.tax.enabled
    assert controller.products["coffee"].stock is None and not controller.view["lock"]


def test_wrong_tries_make_the_next_one_wait(screen) -> None:
    controller, _, _ = screen
    now = [1000.0]
    controller.monotonic = lambda: now[0]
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


def test_wall_clock_jumps_do_not_bypass_passcode_lockout(screen) -> None:
    controller, _, _ = screen
    wall = [1000.0]
    mono = [500.0]
    controller.now = lambda: wall[0]
    controller.monotonic = lambda: mono[0]
    controller.start("Alex")
    controller.go("admin")
    for _attempt in range(5):
        enter(controller, "0000")
    assert "Wait 30 seconds" in controller.view["lock"]["message"]

    # Forward wall-clock jumps (31s, 900s, 9 hours) must not clear the active lockout.
    for jump in (31.0, 900.0, 9 * 3600.0):
        wall[0] += jump
        enter(controller)
        assert controller.view["screen"] == "sell"
        assert "Wait" in controller.view["lock"]["message"]

    # Backward wall-clock jump must not extend the wait.
    wall[0] -= 86400.0
    enter(controller)
    assert controller.view["screen"] == "sell"
    assert "Wait 31 seconds" in controller.view["lock"]["message"]

    # Advancing monotonic time unlocks normally.
    mono[0] += 31.0
    enter(controller)
    assert controller.view["screen"] == "admin"


def test_an_unattended_admin_screen_locks(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    admin(controller)
    controller.editPrice()
    controller.idle()
    assert controller.view["lock"]["title"] == "Admin passcode" and controller.view["admin"] == {}
    assert controller.admin == {}
    controller.start("Sam")
    assert controller.view["screen"] == "locked"
    enter(controller)
    assert (
        controller.view["screen"] == "admin" and not controller.view["lock"] and not controller.view["admin"]["pricing"]
    )
    controller.idle()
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
        "Alex": False,
        "Sam": False,
        "Riley": False,
        "Admin": True,
    }


@pytest.mark.parametrize("taken", ["1234", "7788"])  # the admin's, and another clerk's
def test_no_two_people_share_a_passcode(screen, taken: str) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    admin(controller, "settings")
    controller.choosePasscode("Sam")
    enter(controller, "7788")
    enter(controller, "7788")
    controller.choosePasscode("Riley")
    enter(controller, taken)
    enter(controller, taken)
    assert controller.view["lock"]["message"] == "That passcode is already used. Choose another."
    assert not controller.till.people["Riley"].passcode
    enter(controller, "4455")
    enter(controller, "4455")
    assert not controller.view["lock"] and controller.till.people["Riley"].passcode
    controller.choosePasscode("Sam")  # keeping one's own is not a clash
    enter(controller, "7788")
    enter(controller, "7788")
    assert not controller.view["lock"]


def test_guessing_at_taken_passcodes_makes_one_wait(screen) -> None:
    controller, _, _ = screen
    now = [1000.0]
    controller.monotonic = lambda: now[0]
    controller.start("Alex")
    admin(controller, "settings")
    controller.choosePasscode("Riley")
    for _attempt in range(5):
        enter(controller, "1234")
        enter(controller, "1234")
    enter(controller, "4455")
    assert controller.view["lock"]["message"] == "Wait 30 seconds."
    now[0] += 31
    enter(controller, "4455")
    enter(controller, "4455")
    assert not controller.view["lock"]
    controller.go("sell")  # an admin unlocking again starts the count afresh
    admin(controller, "settings")
    controller.choosePasscode("Riley")
    enter(controller, "1234")
    enter(controller, "1234")
    enter(controller, "6677")
    enter(controller, "6677")
    assert not controller.view["lock"]


def test_clash_lockout_ignores_wall_clock_jumps_and_clamps_to_max_wait(screen) -> None:
    controller, _, _ = screen
    wall = [100_000.0]
    mono = [500.0]
    controller.now = lambda: wall[0]
    controller.monotonic = lambda: mono[0]
    controller.start("Alex")
    admin(controller, "settings")
    controller.choosePasscode("Riley")
    for _attempt in range(5):
        enter(controller, "1234")
        enter(controller, "1234")

    # Forward wall-clock jump does not bypass clash lockout.
    wall[0] += 9 * 3600.0
    enter(controller, "4455")
    assert controller.view["lock"]["message"] == "Wait 30 seconds."

    # Backward wall-clock jump of 1 day does not extend clash lockout past 30 seconds.
    wall[0] -= 86400.0
    enter(controller, "4455")
    assert controller.view["lock"]["message"] == "Wait 30 seconds."

    # A manually skewed _clash_until clamps to MAX_WAIT (900 seconds).
    controller._clash_until = mono[0] + 86430.0
    enter(controller, "4455")
    assert controller.view["lock"]["message"] == f"Wait {MAX_WAIT} seconds."
    assert controller._clash_until == mono[0] + MAX_WAIT

    # Advancing monotonic time past MAX_WAIT unlocks clash checks.
    mono[0] += MAX_WAIT + 1
    enter(controller, "4455")
    enter(controller, "4455")
    assert not controller.view["lock"]


def test_passcode_set_remove_and_staff_rename_manage_monotonic_lockout(screen) -> None:
    controller, _, _ = screen
    wall = [1000.0]
    mono = [500.0]
    controller.now = lambda: wall[0]
    controller.monotonic = lambda: mono[0]
    controller.start("Alex")
    admin(controller, "settings")
    controller.choosePasscode("Sam")
    enter(controller, "7788")
    enter(controller, "7788")

    # Trigger lockout for Sam.
    controller.go("start")
    controller.start("Sam")
    for _attempt in range(5):
        enter(controller, "0000")
    assert "Wait 30 seconds" in controller.view["lock"]["message"]
    controller.lockCancel()

    # Renaming Sam to Jordan preserves the active monotonic lockout under Jordan.
    admin(controller, "staff")
    controller.staff.pick("Sam")
    controller.staff.rename()
    for _ in range(len("Sam")):
        controller.nameBack()
    for ch in "Jordan":
        controller.nameKey(ch)
    controller.nameOk()
    controller.go("start")
    wall[0] += 900.0  # wall-clock jump must still be blocked under the new name
    controller.start("Jordan")
    enter(controller, "7788")
    assert controller.view["screen"] == "start" and "Wait" in controller.view["lock"]["message"]
    controller.lockCancel()

    # Saving a new passcode clears Jordan's in-process monotonic lockout immediately.
    admin(controller, "settings")
    controller.choosePasscode("Jordan")
    enter(controller, "6677")
    enter(controller, "6677")
    controller.go("start")
    controller.start("Jordan")
    enter(controller, "6677")
    assert controller.view["screen"] == "sell" and controller.view["clerk"] == "Jordan"

    # Trigger lockout again, then removePasscode and set a new one: lockout is cleared.
    controller.go("start")
    controller.start("Jordan")
    for _attempt in range(5):
        enter(controller, "0000")
    assert "Wait 30 seconds" in controller.view["lock"]["message"]
    controller.lockCancel()
    admin(controller, "settings")
    controller.removePasscode("Jordan")
    assert "Jordan" not in controller._locked_monotonic
    controller.go("start")
    controller.start("Jordan")
    assert controller.view["screen"] == "sell" and controller.view["clerk"] == "Jordan"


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
    assert controller.view["screen"] == "admin_home"
    controller.go("sell")  # "Back to sales" with nobody signed in
    assert controller.view["screen"] == "start"


def test_the_demo_passcode_hint_goes_once_it_is_changed(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    admin(controller, "settings")
    controller.choosePasscode("Admin")
    assert controller.view["lock"]["title"] == "Admin passcode"
    enter(controller)
    assert controller.view["lock"]["title"] == "Choose a passcode for Admin"
    enter(controller, "5555")
    enter(controller, "5555")
    controller.go("sell")
    controller.go("admin")
    assert controller.view["lock"]["hint"] == ""
    enter(controller)  # old demo passcode no longer works
    assert controller.view["screen"] == "sell"
    enter(controller, "5555")
    assert controller.view["screen"] == "admin"


def test_changing_an_admin_passcode_requires_reauth_on_settings(screen) -> None:
    controller, _, _ = screen
    now = [1000.0]
    controller.monotonic = lambda: now[0]
    controller.start("Alex")

    # Elevated on non-settings admin screens: rejected without opening a lock prompt.
    for other_screen in ("admin", "staff", "reports", "close"):
        admin(controller, other_screen)
        controller.choosePasscode("Admin")
        assert not controller.view["lock"]

    # On settings, changing an existing admin passcode requires current admin passcode first.
    controller.go("settings")
    controller.choosePasscode("Admin")
    assert controller.view["lock"]["title"] == "Admin passcode"

    # Wrong passcodes increment failures, enforce lockout, and never open Lock("set").
    for _attempt in range(5):
        enter(controller, "0000")
    assert controller.view["lock"]["title"] == "Admin passcode"
    assert "Wait 30 seconds" in controller.view["lock"]["message"]
    assert controller.till.people["Admin"].failures == 5

    # Cancelling closes the lock modal, stays on settings, and leaves passcode unchanged.
    controller.lockCancel()
    assert not controller.view["lock"] and controller.view["screen"] == "settings"

    # After lockout expires, valid current passcode transitions to Lock("set", "Admin").
    now[0] += 31
    controller.choosePasscode("Admin")
    assert controller.view["lock"]["title"] == "Admin passcode"
    enter(controller)
    assert controller.view["lock"]["title"] == "Choose a passcode for Admin"
    enter(controller, "9876")
    enter(controller, "9876")
    assert not controller.view["lock"] and controller.view["screen"] == "settings"
    assert not controller._demo_hint

    # Old passcode is rejected and new passcode is accepted.
    controller.go("sell")
    controller.go("admin")
    enter(controller)
    assert controller.view["screen"] == "sell"
    enter(controller, "9876")
    assert controller.view["screen"] == "admin"


def test_first_time_admin_passcode_setup_on_settings_skips_reauth(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    admin(controller, "settings")
    unset_admin = replace(controller.till.people["Admin"], passcode="", failures=0, locked_until=0.0)
    controller.till.keep([unset_admin])

    controller.choosePasscode("Admin")
    assert controller.view["lock"]["title"] == "Choose a passcode for Admin"
    enter(controller, "6789")
    enter(controller, "6789")
    assert not controller.view["lock"] and controller.view["screen"] == "settings"
    assert controller.till.people["Admin"].passcode

    controller.go("sell")
    controller.go("admin")
    enter(controller, "6789")
    assert controller.view["screen"] == "admin"


def test_an_unset_typed_quantity_cannot_be_reviewed(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    sell(controller, "coffee", "coffee", "coffee", new_sale=True)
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
    assert controller.view["entry"] == "1"
    # Defensive guardrail if a non-digit receipt entry is ever submitted directly.
    controller._entry = "1."
    controller.refundOpenTyped()
    assert controller.view["message"] == "Type a whole receipt number."


def test_cash_refunded_in_the_demo_comes_off_the_drawer(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    sell(controller, "bread", "bread", new_sale=True)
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
    sell(controller, new_sale=True)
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
    controller.discountCode()
    type_keys(controller, "555")
    controller.applyCode()
    assert controller.view["total"] == "$5.85" and controller.view["discountText"] == "$0.65 off"
    assert controller.view["cart"][0]["total"] == "$6.50" and not controller.view["discount"]
    sell(controller, new_sale=True)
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
    type_keys(controller, "25")
    assert controller.view["discount"]["preview"] == "$6.50 becomes $4.87"
    controller.applyDiscount()
    assert controller.view["total"] == "$4.87"
    controller.go("admin")
    assert controller.view["lock"], "giving a discount must not leave the admin screens open"


def test_wrong_codes_make_the_next_one_wait(screen) -> None:
    controller, _, _ = screen
    now = [100.0]
    controller.monotonic = lambda: now[0]
    controller.start("Alex")
    controller.tap("bread")
    controller.openDiscount()
    controller.discountCode()

    def type_code(code: str) -> None:
        type_keys(controller, code)
        controller.applyCode()

    for _attempt in range(5):
        type_code("9")
    type_code("555")
    assert "Wait" in controller.view["message"] and controller.view["total"] == "$6.50"
    now[0] += 31
    type_code("555")
    assert controller.view["total"] == "$5.85"


def test_wall_clock_jumps_do_not_bypass_discount_lockout_or_quiet_window(screen) -> None:
    controller, _, _ = screen
    wall = [1000.0]
    mono = [100.0]
    controller.now = lambda: wall[0]
    controller.monotonic = lambda: mono[0]
    controller.start("Alex")
    controller.tap("bread")
    controller.openDiscount()
    controller.discountCode()

    def type_code(code: str) -> None:
        type_keys(controller, code)
        controller.applyCode()

    for _attempt in range(5):
        type_code("9")

    # Forward wall-clock jumps (31s, 900s, 9 hours) do not clear discount lockout.
    for jump in (31.0, 900.0, CODE_QUIET + 3600.0):
        wall[0] += jump
        type_code("555")
        assert "Wait" in controller.view["message"] and controller.view["total"] == "$6.50"

    # After monotonic passes the 30s wait, the 9-hour wall-clock jump must NOT have reset CODE_QUIET.
    mono[0] += 31.0
    type_code("9")  # 6th wrong code -> 60s wait (not reset to 1)
    type_code("555")
    assert "Wait 61 seconds" in controller.view["message"] and controller.view["total"] == "$6.50"

    # Backward wall-clock jump does not extend the 60s wait.
    wall[0] -= 86400.0
    type_code("555")
    assert "Wait 61 seconds" in controller.view["message"]

    # Advancing monotonic past 60s unlocks the valid discount code.
    mono[0] += 61.0
    type_code("555")
    assert controller.view["total"] == "$5.85"


def test_codes_are_added_and_removed_in_settings(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    admin(controller, "settings")
    controller.startCode()
    type_keys(controller, "777")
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
    type_keys(controller, "".join(digits))
    controller.applyDiscount()


def test_a_discount_does_not_pass_to_the_next_customer_and_undo_brings_it_back(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.tap("soap")
    discounted(controller, "5", "0")
    controller.clear()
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
    type_keys(controller, "1.25")
    assert controller.view["entry"] == "1.25"


def test_editing_a_tax_rate_closes_the_new_code_panel(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    admin(controller, "settings")
    controller.toggleTax()
    controller.startCode()
    controller.editRate("standard")
    type_keys(controller, "8.5")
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
    controller.monotonic = lambda: 100.0
    controller.start("Alex")
    controller.tap("bread")
    controller.openDiscount()

    def type_code(code: str) -> None:
        controller.openDiscount()
        controller.discountCode()
        type_keys(controller, code)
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


def test_adding_items_clears_an_admin_discount(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.tap("coffee")
    discounted(controller, "5", "0")
    assert controller.view["total"] == "$1.37"

    controller.tap("soap")
    assert controller.sale.discount is None
    assert controller.view["total"] == "$8.74"
    assert "Admin discount cleared" in controller.view["message"]

    # Fixed-amount admin discount cleared by adding a weighed product.
    controller.openDiscount()
    controller.adminDiscount()
    enter(controller)
    controller.discountByAmount(True)
    controller.key("2")
    controller.applyDiscount()
    assert controller.view["total"] == "$6.74"

    controller.tap("cheese")
    type_keys(controller, "0.5")
    controller.acceptEntry()
    assert controller.sale.discount is None
    assert controller.view["total"] == "$18.24"
    assert "Admin discount cleared" in controller.view["message"]

    # Admin discount cleared by adding a custom amount.
    discounted(controller, "1", "0")
    assert controller.sale.discount is not None
    controller.openCustomAmount()
    enter(controller)
    controller.key("3")
    controller.acceptCustomAmount()
    assert controller.sale.discount is None
    assert controller.view["total"] == "$21.24"
    assert "Admin discount cleared" in controller.view["message"]


def test_changing_quantity_clears_an_admin_discount(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.tap("bread")
    discounted(controller, "5", "0")
    assert controller.view["total"] == "$3.25"

    controller.step(0, 1)
    assert controller.sale.discount is None
    assert controller.view["total"] == "$13.00"
    assert "Admin discount cleared" in controller.view["message"]

    discounted(controller, "5", "0")
    controller.step(0, -1)
    assert controller.sale.discount is None
    assert controller.view["total"] == "$6.50"
    assert "Admin discount cleared" in controller.view["message"]

    discounted(controller, "5", "0")
    controller.typeQuantity(0)
    controller.key("3")
    controller.acceptEntry()
    assert controller.sale.discount is None
    assert controller.view["total"] == "$19.50"
    assert "Admin discount cleared" in controller.view["message"]

    controller.tap("cheese")
    controller.key("1")
    controller.acceptEntry()
    discounted(controller, "2", "0")
    controller.typeQuantity(1)
    type_keys(controller, "0.5")
    controller.acceptEntry()
    assert controller.sale.discount is None
    assert controller.view["total"] == "$29.00"
    assert "Admin discount cleared" in controller.view["message"]


def test_removing_a_line_clears_admin_discount_and_undo_restores_both(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.tap("coffee")
    controller.tap("bread")
    discounted(controller, "5", "0")
    assert controller.view["total"] == "$4.62"

    controller.remove(0)
    assert controller.sale.discount is None
    assert controller.view["total"] == "$6.50"
    assert "Admin discount cleared" in controller.view["message"]

    controller.undo()
    assert controller.sale.discount is not None and controller.sale.discount.label == "Admin"
    assert controller.view["count"] == 2
    assert controller.view["total"] == "$4.62"


def test_declining_out_of_stock_keeps_admin_discount_and_accepting_clears_it(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.tap("coffee")
    discounted(controller, "5", "0")
    assert controller.view["total"] == "$1.37"

    controller.tap("cookie")  # stock is 0
    assert controller.view["ask"] == "Cookie"
    assert controller.sale.discount is not None

    controller.answer(False)
    assert controller.sale.discount is not None and controller.sale.discount.label == "Admin"
    assert controller.view["total"] == "$1.37"
    assert controller.view["message"] == ""

    controller.tap("cookie")
    controller.answer(True)
    assert controller.sale.discount is None
    assert controller.view["total"] == "$4.50"
    assert "Admin discount cleared" in controller.view["message"]


def test_discount_code_survives_basket_edits(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.tap("bread")
    controller.openDiscount()
    controller.discountCode()
    type_keys(controller, "555")
    controller.applyCode()
    assert controller.view["total"] == "$5.85"

    controller.tap("coffee")
    assert controller.sale.discount is not None and controller.sale.discount.label == "Code 555"
    assert controller.view["total"] == "$8.32"
    assert controller.view["message"] == ""

    controller.step(0, 1)
    assert controller.sale.discount is not None and controller.sale.discount.label == "Code 555"
    assert controller.view["total"] == "$14.17"
    assert controller.view["message"] == ""

    controller.typeQuantity(0)
    controller.key("1")
    controller.acceptEntry()
    assert controller.sale.discount is not None and controller.sale.discount.label == "Code 555"
    assert controller.view["total"] == "$8.32"
    assert controller.view["message"] == ""

    controller.remove(1)
    assert controller.sale.discount is not None and controller.sale.discount.label == "Code 555"
    assert controller.view["total"] == "$5.85"
    assert controller.view["message"] == ""


def test_pr1_coffee_admin_discount_cannot_expand_to_ten_pies(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.tap("coffee")
    discounted(controller, "1", "0", "0")
    assert controller.view["total"] == "$0.00"

    controller.tap("pie")
    assert controller.sale.discount is None
    assert "Admin discount cleared" in controller.view["message"]
    controller.typeQuantity(1)
    type_keys(controller, "10")
    controller.acceptEntry()
    controller.remove(0)
    assert controller.sale.discount is None
    assert controller.view["discountText"] == ""
    assert controller.view["total"] == "$165.00"


def test_a_held_admin_discount_stays_with_its_basket_and_goes_with_the_next_edit(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.tap("bread")
    discounted(controller, "5", "0")
    controller.holdCart()
    controller.resumeParked(controller.till.parked[0].id)
    assert controller.view["total"] == "$3.25"  # the same basket, for the same clerk
    controller.tap("coffee")
    assert controller.sale.discount is None and "Admin discount cleared" in controller.view["message"]


def test_a_part_paid_sale_keeps_its_admin_discount_until_it_is_reversed_and_edited(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.tap("bread")
    discounted(controller, "5", "0")
    controller.go("pay")
    controller.key("1")
    controller.acceptCash()
    controller.tap("coffee")
    controller.step(0, 1)
    controller.remove(0)
    assert controller.sale.discount is not None and controller.sale.total == 325 and len(controller.sale.lines) == 1
    controller.startReverse()
    controller.confirmReverse()
    enter(controller)
    assert controller.view["screen"] == "sell" and controller.view["total"] == "$3.25"
    controller.step(0, 1)
    assert controller.sale.discount is None and controller.view["total"] == "$13.00"


def test_raising_a_set_price_still_says_that_the_admin_discount_is_gone(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.tap("bread")
    line_discount(controller, 0, "override", "4")
    discounted(controller, "5", "0")
    assert controller.view["total"] == "$2.00"
    controller.step(0, 1)
    assert controller.view["lock"]["title"] and controller.sale.discount is not None
    enter(controller)
    assert controller.sale.discount is None and controller.view["total"] == "$8.00"
    assert "Admin discount cleared" in controller.view["message"]


@pytest.mark.parametrize("panel", ["quantity", "custom"])
def test_the_cleared_discount_is_said_while_another_panel_is_open(screen, panel: str) -> None:
    controller, view, _ = screen
    controller.start("Alex")
    controller.tap("bread")
    discounted(controller, "5", "0")
    if panel == "quantity":
        controller.typeQuantity(0)
    else:
        controller.openCustomAmount()
        enter(controller)
    controller.step(0, 1)
    QTest.qWait(30)
    shown = [text for text in visible_texts(view) if "Admin discount cleared" in text]
    assert len(shown) == 1


def visible_texts(view) -> list[str]:
    found, items = [], [view.rootObject()]
    while items:
        item = items.pop()
        if item.isVisible():
            items += item.childItems()
            text = item.property("text")
            if isinstance(text, str):
                found.append(text)
    return found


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
    tap(64, 656)  # New product
    assert controller.view["naming"]["title"] == "Name of the new product"
    type_name(controller, "plum jam")
    type_keys(controller, "8.50")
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
    controller.openPicker("category")
    controller.choose("Drinks")
    controller.toggleCounted()  # a counted item cannot change between pieces and weight
    controller.toggleWeighed()
    controller.openMarks()
    p = controller.products["cookie"]
    assert (p.category, p.weighed, p.unit, p.eligible) == ("Drinks", True, "kg", demo.VOUCHERS)
    controller.toggleHidden()
    controller.go("sell")
    assert "cookie" not in [t["key"] for t in controller.view["tiles"]]


def test_stock_is_corrected_to_what_is_on_the_shelf(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    admin(controller)
    controller.pick("bread")
    controller.startCorrection()
    type_keys(controller, "5")
    controller.saveCorrection()
    assert controller.view["message"] == "Choose or type a reason."
    assert controller.products["bread"].stock == 8000
    controller.setCorrectionReason("Stock count")
    controller.saveCorrection()
    assert controller.view["admin"]["stock"] == "5" and controller.products["bread"].stock == 5000


def test_a_changed_product_does_not_join_the_old_basket_line(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.tap("bread")
    admin(controller)
    controller.pick("bread")
    controller.openMarks()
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
    type_keys(controller, "1.5")
    controller.saveCorrection()
    assert controller.products["bread"].stock == 8000 and controller.view["message"] == "Count whole items."


def test_pay_screen_shows_payment_summary_and_blocks_sell_once_frozen(screen) -> None:
    controller, _, tap = screen
    controller.start("Alex")
    controller.tap("bread")
    controller.tap("bread")
    controller.tap("soap")
    controller.go("pay")
    pay = controller.view["pay"]
    assert pay["total"] == "$18.99"
    assert pay["itemCountText"] == "3 items in basket"
    assert pay["payments"] == []
    assert pay["remainingDue"] == "$18.99"
    assert not pay["canReverse"]
    assert not pay["locked"] and not controller.sale.frozen
    # Before any payment is taken, Back to the sale works normally.
    tap(816, 728)
    assert controller.view["screen"] == "sell"
    # Take a partial voucher payment and verify the basket is locked.
    controller.go("pay")
    controller.paying.payOther("")
    controller.paying.voucherStep(1)  # two $5 vouchers = $10.00
    controller.paying.acceptOther()
    assert controller.view["screen"] == "pay" and controller.sale.frozen
    pay = controller.view["pay"]
    assert pay["locked"]
    assert pay["payments"] == [{"method": "Town voucher", "amount": "$10.00"}]
    assert pay["remainingDue"] == "$8.99"
    assert pay["canReverse"]
    # Tapping disabled Back to the sale does not leave PayScreen.
    tap(816, 728)
    assert controller.view["screen"] == "pay"
    controller.go("sell")
    assert controller.view["screen"] == "pay"
    assert "Reverse payment" in controller.view["message"]


def test_other_methods_inline_split_and_staged_debit_cancel(screen) -> None:
    controller, _, tap = screen
    controller.start("Alex")
    for _ in range(4):
        controller.tap("bread")  # $26.00
    controller.tap("soap")  # + $5.99 = $31.99
    controller.go("pay")
    controller.payMode("others")
    # Tap "2" then "0" on the inline keypad in Other methods -> $20.00.
    tap(444, 436)  # 2
    tap(444, 516)  # 0
    assert controller.view["pay"]["splitAmount"] == "$20.00"
    # Tap Debit -> staged only, not pending and not frozen.
    tap(72, 382)  # Debit
    assert controller.view["pay"]["stagedCard"] == "Debit"
    assert controller.sale.pending is None and not controller.sale.frozen and not controller.view["pay"]["locked"]
    # Accidental Debit tap can be cancelled freely.
    tap(86, 724)  # Cancel
    assert controller.view["pay"]["stagedCard"] == ""
    assert controller.sale.pending is None and not controller.sale.frozen and not controller.view["pay"]["locked"]
    assert controller.view["pay"]["mode"] == "others"
    # Stage Debit again and confirm Start Debit.
    tap(72, 382)  # Debit
    tap(330, 716)  # Start Debit $20.00
    assert controller.view["pay"]["mode"] == "card"
    assert controller.sale.pending is not None and controller.view["pay"]["pending"] == "$20.00"
    assert controller.view["pay"]["locked"] and not controller.view["pay"]["canReverse"]
    controller.cardResult("approved")
    pay = controller.view["pay"]
    assert pay["mode"] == "cash"
    assert pay["payments"] == [{"method": "Debit", "amount": "$20.00"}]
    assert pay["remainingDue"] == "$11.99"
    assert pay["due"] == "$12.00"  # cash due rounded to 5 cents
    assert pay["cashDue"] == "$12.00" and pay["cashRounded"]
    # Complete the rest in cash with Exact + Accept cash.
    controller.quickCash(0)
    controller.acceptCash()
    assert controller.view["screen"] == "saved"


def part_paid_by_debit(controller: Controller, cents: int = 500) -> None:
    controller.go("pay")
    controller.payMode("others")
    type_keys(controller, f"{cents // 100}.{cents % 100:02d}")
    controller.paying.stageCard("Debit")
    controller.paying.startCard()
    controller.cardResult("approved")


def reversals(controller: Controller) -> list[tuple]:
    return controller.till.store.db.execute(
        "SELECT checkout, clerk, method, amount, received, authorised_by FROM payment_reversal ORDER BY id"
    ).fetchall()


def test_reversing_cash_needs_the_passcode_and_leaves_a_record(screen) -> None:
    controller, _, tap = screen
    controller.start("Alex")
    controller.tap("bread")
    controller.tap("soap")
    controller.go("pay")
    controller.quickCash(500)
    controller.acceptCash()
    checkout = controller._checkout
    assert controller.sale.frozen and controller._day().cash_sales == 42635 + 500
    tap(816, 656)  # Reverse payment
    assert controller.view["pay"]["reversing"]
    assert controller.view["pay"]["reversal"]["rows"][0]["todo"] == "Give back $5.00"
    tap(308, 724)  # Confirm reversal
    assert controller.view["lock"]["title"] == "Admin passcode"
    enter(controller, "0000")
    assert controller.view["lock"]["message"] == "Wrong passcode."
    assert controller.sale.paid == 500 and reversals(controller) == []
    controller.lockCancel()
    assert controller.view["pay"]["reversing"] and controller.sale.paid == 500
    tap(308, 724)
    enter(controller)
    assert controller.view["screen"] == "sell" and not controller.view["frozen"]
    assert controller.sale.payments == [] and controller._day().cash_sales == 42635
    assert "unlocked" in controller.view["message"]
    assert not controller._elevated  # the passcode allowed this one step only
    controller.clear()
    controller.clear()
    controller.newSale()
    assert reversals(controller) == [(checkout, "Alex", "Cash", 500, 500, "Admin")]
    assert controller._checkout != checkout


def test_a_double_tap_on_reverse_payment_keeps_the_payments(screen) -> None:
    controller, _, tap = screen
    controller.start("Alex")
    controller.tap("bread")
    controller.go("pay")
    controller.quickCash(500)
    controller.acceptCash()
    for x in (630, 816, 1000):
        tap(x, 656)
        tap(x, 656)
        assert not controller.view["pay"]["reversing"] and not controller.view["lock"]
        assert controller.sale.paid == 500


def test_a_card_reversal_waits_until_the_clerk_says_it_was_voided(screen) -> None:
    controller, _, tap = screen
    controller.start("Alex")
    controller.tap("bread")
    part_paid_by_debit(controller, 250)
    tap(816, 656)  # Reverse payment
    reversal = controller.view["pay"]["reversal"]
    assert reversal["rows"][0]["todo"] == "Void $2.50 on the card terminal" and not reversal["ready"]
    tap(308, 724)  # Confirm reversal is off
    controller.confirmReverse()
    assert not controller.view["lock"] and controller.sale.paid == 250
    tap(484, 204)  # I voided it on the terminal
    assert controller.view["pay"]["reversal"]["ready"]
    tap(308, 724)
    enter(controller)
    assert controller.sale.payments == []
    assert [row[2:] for row in reversals(controller)] == [("Debit", 250, 250, "Admin")]


def test_every_payment_can_be_paged_through_before_reversing(screen) -> None:
    controller, _, tap = screen
    controller.start("Alex")
    controller.tap("pie")
    controller.tap("bread")
    controller.go("pay")
    controller.paying.payOther("")
    controller.paying.acceptOther()
    for _ in range(5):
        controller.quickCash(100)
        controller.acceptCash()
    part_paid_by_debit(controller, 100)
    pay = controller.view["pay"]
    assert (pay["earlier"], pay["earlierTotal"]) == (3, "$7.00")
    controller.startReverse()
    first = controller.view["pay"]["reversal"]
    assert first["pages"] == 2 and first["rows"][0]["todo"] == "Give back 1 \u00d7 $5.00 Town voucher"
    assert not first["ready"]
    tap(512, 604)  # Next
    rows = controller.view["pay"]["reversal"]["rows"]
    assert [row["method"] for row in rows] == ["Cash", "Debit"]
    controller.toggleVoided(0)  # a voucher cannot be voided on the terminal
    assert controller._voided == set()
    tap(484, 284)
    controller.confirmReverse()
    enter(controller)
    assert len(reversals(controller)) == 7


def test_a_reversal_that_cannot_be_saved_leaves_the_payments(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.tap("bread")
    controller.go("pay")
    controller.quickCash(500)
    controller.acceptCash()
    controller.startReverse()
    db = controller.till.store.db
    db.execute("CREATE TRIGGER fail BEFORE INSERT ON payment_reversal BEGIN SELECT RAISE(ABORT, 'disk full'); END")
    controller.confirmReverse()
    enter(controller)
    assert "The disk is full." in controller.view["message"] and controller.view["screen"] == "pay"
    assert controller.sale.paid == 500 and controller._day().cash_sales == 42635 + 500
    db.execute("DROP TRIGGER fail")
    controller.confirmReverse()
    enter(controller)
    assert controller.sale.payments == [] and len(reversals(controller)) == 1


def test_a_paid_sale_that_did_not_save_is_not_called_part_paid(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.tap("bread")
    db = controller.till.store.db
    db.execute("CREATE TRIGGER fail BEFORE INSERT ON sale BEGIN SELECT RAISE(ABORT, 'disk full'); END")
    controller.go("pay")
    controller.quickCash(0)
    controller.acceptCash()
    pay = controller.view["pay"]
    assert pay["unsaved"] and pay["lockReason"] == "Paid in full but not saved. Try saving again."
    assert not pay["canReverse"]
    controller.startReverse()
    assert not controller.view["pay"]["reversing"]
    db.execute("DROP TRIGGER fail")


def test_a_part_paid_sale_goes_back_to_the_pay_screen_from_admin(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.tap("bread")
    controller.go("pay")
    controller.quickCash(500)
    controller.acceptCash()
    admin(controller)
    controller.go("sell")
    assert controller.view["screen"] == "pay" and not controller._elevated


def open_custom(controller: Controller) -> None:
    controller.openCustomAmount()
    enter(controller)


def test_custom_amount_keypad_label_fallback_and_pay_disabled(screen) -> None:
    controller, _, tap = screen
    controller.start("Alex")
    controller.tap("bread")  # keep a catalog item in cart to confirm cart stays visible
    tap(516, 92)  # Custom amount button beside Search or scan
    enter(controller)
    assert controller.view["custom"]["open"]
    assert controller.view["entering"]  # Pay is disabled while entering custom amount
    assert controller.view["count"] == 1  # cart remains visible
    assert controller.view["custom"]["label"] == "Custom amount"
    assert not controller.view["custom"]["valid"]

    # The panel is on the screen, not only in the controller.
    tap(88, 620)  # Cancel
    assert not controller.view["custom"]
    tap(516, 92)
    enter(controller)

    # Zero and excess decimal places are rejected
    controller.key("0")
    assert not controller.view["custom"]["valid"]
    controller.key("back")
    type_keys(controller, "12.345")
    assert controller.view["entry"] == "12.34"
    assert controller.view["custom"]["valid"]
    assert controller.view["custom"]["action"] == "Add $12.34"

    controller.acceptCustomAmount()
    assert not controller.view["custom"]
    assert not controller.view["entering"]
    assert controller.view["count"] == 2
    row = controller.view["cart"][1]
    assert row["name"] == "Custom amount"
    assert row["custom"]
    assert "Custom" in row["detail"]
    assert row["total"] == "$12.34"

    # Custom lines are immutable (stepping or typing quantity does nothing)
    controller.step(1, 1)
    controller.typeQuantity(1)
    assert controller.view["cart"][1]["quantity"] == "1"
    assert not controller.view["entering"]


def test_custom_amount_custom_label_and_tax_toggle(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    admin(controller, "settings")
    controller.toggleTax()  # Standard 10% default, tax added
    controller.go("sell")

    open_custom(controller)
    assert controller.view["custom"]["taxEnabled"]
    assert controller.view["custom"]["taxOn"]
    assert "Standard 10%" in controller.view["custom"]["taxText"]

    # Edit custom label via on-screen keyboard
    controller.editCustomLabel()
    assert controller.view["naming"]["title"] == "Label for custom amount"
    assert not controller.view["naming"]["admin"]
    type_name(controller, "delivery")
    assert controller.view["custom"]["label"] == "Delivery"

    type_keys(controller, "10.00")
    assert controller.view["custom"]["total"] == "$11.00"
    controller.acceptCustomAmount()
    assert controller.view["total"] == "$11.00"
    assert "+$1.00 tax added" in controller.view["taxText"]

    # Add a second custom amount with tax toggled off and label cleared back to default
    open_custom(controller)
    controller.editCustomLabel()
    controller.nameOk()  # empty label falls back to Custom amount
    assert controller.view["custom"]["label"] == "Custom amount"
    controller.toggleCustomTax()
    assert not controller.view["custom"]["taxOn"]
    assert controller.view["custom"]["taxText"] == "Tax: none"
    type_keys(controller, "5.00")
    controller.acceptCustomAmount()
    assert controller.view["total"] == "$16.00"
    assert "+$1.00 tax added" in controller.view["taxText"]


def test_custom_amounts_need_the_passcode_until_the_owner_switches_it_off(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    assert controller.view["customPasscode"]
    controller.openCustomAmount()
    assert controller.view["lock"] and not controller.view["custom"]
    enter(controller)
    assert controller.view["custom"]["open"] and not controller._elevated
    type_keys(controller, "4.50")
    controller.acceptCustomAmount()
    assert controller.view["total"] == "$4.50"

    # The next one asks again.
    controller.openCustomAmount()
    assert controller.view["lock"] and not controller.view["custom"]
    controller.lockCancel()
    assert not controller.view["lock"] and not controller.view["custom"]

    controller.toggleCustomPasscode()  # not without the admin passcode
    assert controller.view["customPasscode"]
    admin(controller, "settings")
    controller.toggleCustomPasscode()
    controller.go("sell")
    controller.openCustomAmount()
    assert controller.view["custom"]["open"] and not controller.view["lock"]


def test_a_custom_amount_is_capped_and_says_so(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    open_custom(controller)
    type_keys(controller, "1000.01")
    custom = controller.view["custom"]
    assert not custom["valid"] and custom["problem"] == "The most for one custom amount is $1,000.00."
    controller.acceptCustomAmount()
    assert controller.view["count"] == 0
    controller.key("back")
    controller.key("0")
    assert controller.view["custom"]["valid"] and not controller.view["custom"]["problem"]
    controller.acceptCustomAmount()
    assert controller.view["total"] == "$1,000.00"


def test_the_passcode_setting_is_on_screen_with_four_discount_codes(screen) -> None:
    controller, _, tap = screen
    controller.start("Alex")
    admin(controller, "settings")
    for code in ("111", "222", "333"):
        controller.startCode()
        type_keys(controller, code)
        controller.saveCode()
        controller.key("5")
        controller.saveCode()
    assert len(controller.view["codes"]) == 4
    tap(130, 464)  # the switch for custom amounts, clear of the codes beside it
    assert not controller.view["customPasscode"]
    tap(900, 464)  # nothing of the switches reaches under the codes
    assert not controller.view["customPasscode"]


def test_large_totals_overlap_nothing(screen) -> None:
    controller, view, _ = screen
    controller.start("Alex")
    admin(controller, "settings")
    controller.toggleTax()
    controller.toggleCustomPasscode()
    controller.go("sell")
    controller.tap("pie")
    controller.typeQuantity(0)
    type_keys(controller, "999")
    controller.acceptEntry()
    controller.answer(True)
    for _ in range(5):
        controller.openCustomAmount()
        type_keys(controller, "999.99")
        controller.acceptCustomAmount()
    controller.turnCart(-1)
    controller.openDiscount()
    controller.discountCode()
    type_keys(controller, "555")
    controller.applyCode()

    def check() -> None:
        QTest.qWait(60)
        shown = labels(view.rootObject())
        assert shown
        for i, (text, left, top, right, bottom) in enumerate(shown):
            assert right <= 1024.5 and bottom <= 768.5, text
            for other, l2, t2, r2, b2 in shown[i + 1 :]:
                # Lines of text sit close together; only a real overlap of the letters counts.
                assert min(right, r2) - max(left, l2) <= 1 or min(bottom, b2) - max(top, t2) <= 6, (text, other)

    check()
    controller.openCustomAmount()
    type_keys(controller, "1000")
    check()
    controller.cancelCustomAmount()
    controller.go("pay")
    controller.quickCash(100)
    controller.acceptCash()
    check()


def test_a_long_label_stays_inside_its_field(screen) -> None:
    controller, view, _ = screen
    controller.start("Alex")
    open_custom(controller)
    controller.editCustomLabel()
    for _ in range(40):
        controller.nameShift()
        controller.nameKey("w")
    QTest.qWait(50)
    typed = view.rootObject().findChild(QObject, "typedText")
    assert typed.property("text").endswith("W") and typed.property("clip")
    cursor = typed.property("cursorRectangle")
    left = typed.mapToScene(QPointF(0, 0)).x()
    assert left >= 16 and left + typed.width() <= 1008
    assert 0 <= cursor.x() <= typed.width()  # the end being typed has scrolled into view


def test_refunding_custom_amount_never_prompts_restock(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    open_custom(controller)
    type_keys(controller, "9.00")
    controller.acceptCustomAmount()
    controller.go("pay")
    controller.quickCash(0)
    controller.acceptCash()
    receipt = int(controller.view["saved"]["receipt"])
    controller.newSale()

    admin(controller, "refund")
    controller.refundOpen(receipt)
    controller.refundLineAll(0)
    row = controller.view["refund"]["rows"][0]
    assert row["custom"]
    assert not row["counted"]  # never asks "Put back in stock?"
    assert "Custom" in row["sold"]
    controller.refundReason("Rang up wrong")
    controller.refundReview()
    controller.refundConfirm()
    assert controller.view["refund"]["mode"] == "done"
    assert controller.view["refund"]["gives"] == [{"label": "Cash", "amount": "$9.00"}]


def test_per_line_discount_with_code_and_undo(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.tap("bread")  # $6.50
    controller.tap("soap")  # $5.99
    controller.typeQuantity(0)
    assert controller.view["weigh"]["replacing"]
    controller.openLineDiscount()
    controller.discountCode()
    assert controller.view["discount"]["mode"] == "code" and controller.view["discount"]["line"]
    type_keys(controller, "555")  # 10% demo code
    controller.applyCode()
    assert controller.view["cart"][0]["total"] == "$5.85"
    assert "10% off" in controller.view["cart"][0]["detail"]
    assert controller.view["cart"][1]["total"] == "$5.99"
    assert controller.view["total"] == "$11.84"
    assert controller.products["bread"].price == 650

    # Undo restores the line's previous state
    assert controller.view["canUndo"]
    controller.undo()
    assert controller.view["cart"][0]["total"] == "$6.50"
    assert "off" not in controller.view["cart"][0]["detail"]
    assert controller.view["total"] == "$12.49"


def test_per_line_admin_discount_modes_preview_with_tax_and_passcode_gating(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    admin(controller, "settings")
    controller.toggleTax()  # 10% tax added
    controller.go("sell")
    controller.tap("bread")  # $6.50 + $0.65 tax = $7.15
    controller.typeQuantity(0)
    controller.openLineDiscount()
    controller.adminDiscount()
    assert controller.view["lock"]["title"] == "Admin passcode"
    enter(controller)
    # Clerk stays signed in, basket stays intact, admin screens stay locked
    assert controller.view["screen"] == "sell" and controller.view["clerk"] == "Alex"
    assert controller.view["discount"]["mode"] == "admin" and controller.view["discount"]["line"]

    # Amount off preview shows updated line total and tax
    controller.discountKind("amount")
    type_keys(controller, "1.50")
    assert "$6.50 becomes $5.00" in controller.view["discount"]["preview"]
    assert "$0.50 tax" in controller.view["discount"]["preview"]
    controller.applyDiscount()
    assert controller.view["cart"][0]["total"] == "$5.00"
    assert "$1.50 off" in controller.view["cart"][0]["detail"]
    assert controller.view["total"] == "$5.50"

    # Set price override (including $0.00 free item and custom price)
    controller.typeQuantity(0)
    assert controller.view["weigh"]["discount"] == "$1.50 off"
    controller.openLineDiscount()
    controller.adminDiscount()
    enter(controller)
    controller.discountKind("override")
    type_keys(controller, "4.00")
    assert "$5.00 becomes $4.00" in controller.view["discount"]["preview"]
    controller.applyDiscount()
    assert controller.view["cart"][0]["total"] == "$4.00"
    assert "Set $4.00" in controller.view["cart"][0]["detail"]
    assert controller.view["total"] == "$4.40"
    assert controller.products["bread"].price == 650

    # Newly tapped bread does NOT merge into the discounted line
    controller.tap("bread")
    assert len(controller.view["cart"]) == 2
    assert [row["total"] for row in controller.view["cart"]] == ["$4.00", "$6.50"]

    # Admin screens are still gated after giving a line discount
    controller.go("admin")
    assert controller.view["lock"]


def line_discount(controller: Controller, index: int, kind: str, typed: str) -> None:
    """The admin gives one line a discount or a price."""
    controller.typeQuantity(index)
    controller.openLineDiscount()
    controller.adminDiscount()
    enter(controller)
    controller.discountKind(kind)
    type_keys(controller, typed)
    controller.applyDiscount()


def give_code(controller: Controller, code: str) -> None:
    controller.discountCode()
    type_keys(controller, code)
    controller.applyCode()


def test_a_fixed_amount_code_works_once_per_sale(screen) -> None:
    controller, _, _ = screen
    controller.till.put_code("777", Discount("Code 777", amount=300))
    controller.start("Alex")
    controller.tap("bread")
    controller.tap("soap")
    controller.typeQuantity(0)
    controller.openLineDiscount()
    give_code(controller, "777")
    assert controller.view["total"] == "$9.49"
    controller.typeQuantity(1)
    controller.openLineDiscount()
    give_code(controller, "777")
    assert controller.view["message"] == "Code 777 is already used on this sale."
    controller.openDiscount()
    give_code(controller, "777")
    assert controller.view["total"] == "$9.49" and "already used" in controller.view["message"]
    controller.closeDiscount()
    controller.typeQuantity(0)  # the same line may have it again
    controller.openLineDiscount()
    give_code(controller, "777")
    assert controller.view["total"] == "$9.49"
    controller.remove(0)  # and once that line is gone the code is free
    controller.openDiscount()
    give_code(controller, "777")
    assert controller.view["total"] == "$2.99"
    controller.typeQuantity(0)
    controller.openLineDiscount()
    give_code(controller, "777")
    assert controller.view["total"] == "$2.99"


def test_a_code_or_undo_cannot_change_a_price_the_admin_set(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.tap("bread")
    line_discount(controller, 0, "override", "4")
    assert controller.sale.lines[0].discount_label == "Admin"
    controller.typeQuantity(0)
    controller.openLineDiscount()
    give_code(controller, "555")
    assert controller.view["total"] == "$4.00" and "admin set this price" in controller.view["message"]
    controller.adminDiscount()
    enter(controller)
    controller.removeDiscount()
    assert controller.view["total"] == "$6.50" and not controller.view["canUndo"]


def test_more_at_an_admin_price_needs_the_admin_again(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.tap("bread")
    line_discount(controller, 0, "override", "4")
    controller.step(0, 1)
    assert controller.view["lock"]["title"] == "Admin passcode"
    controller.lockCancel()
    assert controller.view["total"] == "$4.00"
    controller.typeQuantity(0)
    controller.key("3")
    controller.acceptEntry()
    enter(controller, "0000")
    assert controller.view["total"] == "$4.00"
    enter(controller)
    assert controller.view["total"] == "$12.00" and not controller.view["lock"]
    controller.step(0, -1)  # fewer needs nobody
    assert controller.view["total"] == "$8.00"
    controller.typeQuantity(0)
    controller.key("9")  # more than the 8 counted: the admin first, then the usual question
    controller.acceptEntry()
    enter(controller)
    assert controller.view["ask"] == "Bread loaf" and controller.view["total"] == "$8.00"
    controller.answer(True)
    assert controller.view["total"] == "$36.00"


def test_the_line_preview_shows_the_sale_total_under_a_sale_discount(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.tap("bread")
    controller.tap("soap")
    controller.openDiscount()
    give_code(controller, "555")
    assert controller.view["total"] == "$11.24"
    controller.typeQuantity(0)
    controller.openLineDiscount()
    controller.adminDiscount()
    enter(controller)
    controller.discountKind("override")
    controller.key("4")
    preview = controller.view["discount"]["preview"]
    controller.applyDiscount()
    assert controller.view["total"] == "$8.99"
    assert preview == "$6.50 becomes $4.00\nSale total $11.24 becomes $8.99"


def test_a_custom_amount_can_be_discounted_sold_and_refunded(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.openCustomAmount()
    enter(controller)
    controller.key("9")
    controller.acceptCustomAmount()
    controller.discountCustom(0)
    controller.adminDiscount()
    enter(controller)
    controller.discountKind("override")
    type_keys(controller, "1000.01")
    assert not controller.view["discount"]["preview"]  # the cap on a custom amount holds here too
    controller.discountKind("amount")
    controller.key("2")
    controller.applyDiscount()
    assert controller.view["cart"][0]["detail"] == "$9.00 each \u00b7 Custom \u00b7 $2.00 off"
    assert controller.view["total"] == "$7.00"
    controller.go("pay")
    controller.quickCash(0)
    controller.acceptCash()
    row = controller.till.store.db.execute("SELECT net, discount_kind, discount_label FROM sale_line").fetchone()
    assert row == (700, "amount", "Admin")
    controller.newSale()
    admin(controller, "refund")
    controller.refundOpen(1)
    controller.refundAll(True)
    assert controller.view["refund"]["gives"] == [{"label": "Cash", "amount": "$7.00"}]


def drawer_event(controller: Controller, kind: str, amount: str = "", reason: str = "") -> None:
    """Fill in the drawer panel and confirm it, as far as the passcode."""
    controller.openDrawer(kind)
    type_keys(controller, amount)
    controller.drawerReason(reason or controller.view["drawer"]["reasons"][0])
    controller.drawerConfirm()


def count(controller: Controller, amount: str) -> None:
    type_keys(controller, amount)
    controller.saveCount()


def test_drawer_events_change_the_expected_cash_and_make_a_count_stale(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    admin(controller, "close")
    names = ("float", "sales", "topUps", "refunds", "payouts", "drops", "expected")
    assert [controller.view["close"][name] for name in names] == [
        "$150.00", "$426.35", "$0.00", "$0.00", "$60.00", "$0.00", "$516.35"
    ]  # fmt: skip
    count(controller, "516.35")
    assert controller.view["close"]["difference"] == "$0.00" and not controller.view["close"]["stale"]

    # A no-sale moves no cash, but the drawer was open.
    controller.openDrawer("no_sale")
    assert not controller.view["drawer"]["canConfirm"] and "reason" in controller.view["drawer"]["hint"]
    controller.drawerReason("Make change")
    controller.drawerConfirm()
    assert controller.view["lock"]  # asked for even inside the admin screens
    enter(controller)
    assert "No-Sale recorded." in controller.view["drawer"]["done"]
    assert "key" in controller.view["drawer"]["message"]  # the demo has no drawer to open
    controller.drawerCancel()
    close = controller.view["close"]
    assert close["expected"] == "$516.35" and close["stale"] and close["difference"] == ""

    count(controller, "516.35")
    controller.openDrawer("float_top_up")
    controller.key("0")
    assert not controller.view["drawer"]["canConfirm"]
    controller.key("back")
    type_keys(controller, "50.00")
    controller.drawerTypeReason()
    assert controller.view["naming"]["title"] == "Reason for drawer action"
    type_name(controller, "extra coins")
    assert controller.view["drawer"]["reason"] == "Extra coins"
    controller.drawerConfirm()
    enter(controller)
    controller.drawerCancel()
    assert controller.view["close"]["stale"] and controller.view["close"]["expected"] == "$566.35"

    drawer_event(controller, "cash_drop", "120")
    enter(controller)
    controller.drawerCancel()
    close = controller.view["close"]
    assert (close["topUps"], close["drops"], close["expected"], close["drawerEvents"]) == (
        "$50.00", "$120.00", "$446.35", 3
    )  # fmt: skip
    count(controller, "446.35")
    assert controller.view["close"]["difference"] == "$0.00"


def drawer_rows(controller: Controller) -> list[tuple]:
    return controller.till.store.db.execute(
        "SELECT kind, amount, clerk, authorised_by FROM cash_drawer_event ORDER BY id"
    ).fetchall()


def test_an_approval_covers_only_the_drawer_event_it_was_given_for(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    drawer_event(controller, "no_sale")
    assert controller.view["lock"]["title"] == "Admin passcode"
    assert controller.view["lock"]["message"] == "Record no-sale"
    enter(controller, "0000")
    assert controller.view["lock"]["message"] == "Wrong passcode." and drawer_rows(controller) == []
    enter(controller)
    assert drawer_rows(controller) == [("no_sale", 0, "Alex", "Admin")]
    # The panel is finished: it cannot be turned into something else or confirmed again.
    controller.drawerKind("cash_drop")
    controller.key("5")
    controller.drawerConfirm()
    assert controller.view["drawer"]["kind"] == "no_sale" and len(drawer_rows(controller)) == 1
    controller.drawerCancel()

    # The next event asks again, and nothing typed for one kind carries over to another.
    drawer_event(controller, "float_top_up", "25")
    controller.lockCancel()
    controller.drawerKind("cash_drop")
    assert controller.view["entry"] == "" and not controller.view["drawer"]["reason"]
    controller.drawerCancel()
    drawer_event(controller, "cash_drop", "25")
    assert controller.view["lock"]["message"] == "Record drop $25.00"
    enter(controller)
    assert drawer_rows(controller)[1:] == [("cash_drop", -2500, "Alex", "Admin")]
    assert not controller._elevated


def test_switching_the_drawer_passcode_off_asks_for_it(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    assert controller.view["drawerPasscode"]
    controller.toggleDrawerPasscode()  # not from the sale screen
    assert not controller.view["lock"]
    admin(controller, "settings")
    controller.toggleDrawerPasscode()
    controller.lockCancel()
    assert controller.view["drawerPasscode"]
    controller.toggleDrawerPasscode()
    enter(controller)
    assert not controller.view["drawerPasscode"] and controller.view["screen"] == "settings"
    controller.go("sell")
    drawer_event(controller, "no_sale")
    assert not controller.view["lock"] and drawer_rows(controller) == [("no_sale", 0, "Alex", "")]


def test_a_drop_larger_than_the_expected_cash_asks_first(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    drawer_event(controller, "cash_drop", "516.36")
    assert "$516.35" in controller.view["drawer"]["asking"] and not controller.view["lock"]
    controller.drawerAnswer(False)
    assert not controller.view["drawer"]["asking"] and drawer_rows(controller) == []
    controller.drawerConfirm()
    controller.drawerAnswer(True)
    enter(controller)
    assert drawer_rows(controller) == [("cash_drop", -51636, "Alex", "Admin")]
    controller.drawerCancel()
    controller.openDrawer("float_top_up")
    type_keys(controller, "10000.01")
    assert controller.view["drawer"]["hint"] == "The most for one is $10,000.00."


def test_a_double_tap_in_the_drawer_panel_sets_off_nothing_else(screen) -> None:
    controller, _, tap = screen
    controller.start("Alex")
    admin(controller, "settings")
    controller.toggleDrawerPasscode()
    enter(controller)
    controller.go("sell")
    controller.tap("bread")

    def unchanged() -> None:
        assert controller.view["screen"] == "sell" and controller.view["count"] == 1 and not controller.view["lock"]

    tap(754, 28)  # Drawer
    for _ in range(2):
        tap(300, 704)  # Cancel
    assert not controller.view["drawer"]
    unchanged()
    tap(754, 28)
    tap(300, 280)  # the first reason
    for _ in range(3):
        tap(728, 704)  # Confirm
    assert controller.view["drawer"]["done"] and len(drawer_rows(controller)) == 1
    for _ in range(3):
        tap(300, 704)  # Done
    assert not controller.view["drawer"] and len(drawer_rows(controller)) == 1
    unchanged()
    # A second tap on the keyboard's OK does not reach Confirm.
    controller.openDrawer("no_sale")
    controller.drawerTypeReason()
    controller.nameKey("x")
    for _ in range(2):
        tap(926, 700)
    assert controller.view["drawer"]["reason"] == "X" and not controller.view["drawer"]["done"]


def test_reversed_cash_leaves_the_expected_cash_and_makes_a_count_stale(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.tap("bread")
    controller.go("pay")
    controller.quickCash(500)
    controller.acceptCash()
    admin(controller, "close")
    assert controller.view["close"]["expected"] == "$521.35"
    count(controller, "521.35")
    controller.go("sell")
    controller.startReverse()
    controller.confirmReverse()
    enter(controller)
    admin(controller, "close")
    assert controller.view["close"]["expected"] == "$516.35" and controller.view["close"]["stale"]
    view = screen[1]
    controller.finishDay()
    QTest.qWait(50)
    seen = [text for text in visible_texts(view) if "drawer changed" in text.lower()]
    assert len(seen) == 1, (seen, controller.view["message"])


def test_hold_and_resume_parked_cart_in_demo_mode(screen) -> None:
    controller, _, tap = screen
    controller.start("Alex")
    assert not controller.view["canHold"] and controller.view["parkedCount"] == 0

    # Add items and verify Hold is disabled while entering a weight or quantity
    controller.tap("bread")
    assert controller.view["canHold"]
    controller.tap("cheese")
    assert not controller.view["canHold"]
    type_keys(controller, "0.5")
    controller.acceptEntry()
    assert controller.view["canHold"]

    # Tap Hold in the 400px three-button primary cart footer row (x=616 + 128 + 8 + 64 = 816, y=64 + 378 + 6 + 48 + 6 + 80 + 6 + 24 = 612)
    tap(816, 612)
    assert controller.view["count"] == 0
    assert controller.view["parkedCount"] == 1
    assert controller.products["bread"].stock == 8000

    # Serve next shopper while first cart is parked
    sell(controller, "coffee", new_sale=True)
    assert controller.view["parkedCount"] == 1

    # Open Parked via header button (x=644 + 56 = 700, y=28)
    tap(700, 28)
    assert controller.view["parkedOpen"]
    assert len(controller.view["parked"]) == 1
    assert controller.view["parked"][0]["label"] == "Hold #1"

    # Resume cart 1 and verify weighed line + typed flag restored
    controller.resumeParked(1)
    assert not controller.view["parkedOpen"]
    assert controller.view["parkedCount"] == 0
    assert controller.view["count"] == 2
    assert "Typed" in controller.view["cart"][1]["detail"]


def test_hold_disabled_when_frozen_and_auto_park_on_resume(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.tap("bread")
    controller.holdCart()
    assert controller.view["parkedCount"] == 1

    # Non-empty active basket is auto-parked when resuming another basket
    controller.tap("coffee")
    controller.toggleParked()
    controller.resumeParked(1)
    assert controller.view["cart"][0]["name"] == "Bread loaf"
    assert [cart.id for cart in controller.till.parked] == [2]
    assert controller.view["message"] == "The basket that was here is now Hold #2."

    # Partial tender freezes the basket: Hold is disabled and resume is blocked
    controller.go("pay")
    controller.paying.payOther("")
    controller.paying.acceptOther()
    controller.go("sell")
    assert controller.view["frozen"] and not controller.view["canHold"]
    controller.holdCart()
    assert controller.view["parkedCount"] == 1
    controller.toggleParked()
    controller.resumeParked(2)
    assert "payment" in controller.view["message"].lower()
    assert controller.view["parkedCount"] == 1


def test_parked_list_paging_discard_confirmation_and_close_day_warning(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    for key in ("bread", "coffee", "lemonade", "soap", "candle"):
        controller.tap(key)
        controller.holdCart()
    assert controller.view["parkedCount"] == 5
    assert controller.view["parkedPages"] == 2

    controller.toggleParked()
    assert len(controller.view["parked"]) == 4 and controller.view["parkedPage"] == 0
    controller.turnParked(1)
    assert len(controller.view["parked"]) == 1 and controller.view["parkedPage"] == 1

    # Discard requires confirmation; Keep cancels, Confirm discard deletes without changing stock
    target = controller.view["parked"][0]["id"]
    controller.askDiscardParked(target)
    assert controller.view["parked"][0]["confirming"]
    controller.cancelDiscardParked()
    assert not controller.view["parked"][0]["confirming"]
    controller.askDiscardParked(target)
    controller.confirmDiscardParked(target)
    assert controller.view["parkedCount"] == 4
    assert controller.view["parkedPages"] == 1 and controller.view["parkedPage"] == 0
    assert controller.products["bread"].stock == 8000
    assert controller.till.sale_count() == 0

    # Close day warns when parked baskets remain open
    admin(controller, "close")
    assert controller.view["close"]["parkedCount"] == 4


def test_parked_controls_fit_1024x768_without_overlap(screen) -> None:
    from PySide6.QtQuick import QQuickItem

    controller, view, _ = screen
    controller.start("Alex")
    controller.tap("bread")
    controller.holdCart()
    controller.tap("coffee")
    controller.toggleParked()
    QTest.qWait(50)

    root = view.rootObject()
    assert root is not None

    def buttons_by_text(item: QQuickItem, out: dict[str, tuple[float, float, float, float]]) -> None:
        if not item.isVisible():
            return
        text = item.property("text")
        if isinstance(text, str) and text and item.width() >= 48 and item.height() >= 48 and text not in out:
            pos = item.mapToScene(item.position() * 0)
            out[text] = (pos.x(), pos.y(), pos.x() + item.width(), pos.y() + item.height())
            return  # do not descend into Btn's inner Text child
        for child in item.childItems():
            buttons_by_text(child, out)

    rects: dict[str, tuple[float, float, float, float]] = {}
    buttons_by_text(root, rects)

    expected = (
        "Parked (1)",
        "Switch clerk",
        "Admin",
        "Back",
        "Resume",
        "Note",
        "Discard",
        "Clear",
        "Hold",
        "Discount",
        "Pay $2.75",
    )
    for label in expected:
        assert label in rects, f"missing visible button {label!r}: {sorted(rects)}"
        x1, y1, x2, y2 = rects[label]
        assert 0 <= x1 < x2 <= 1024 and 0 <= y1 < y2 <= 768, f"{label} out of 1024x768 bounds: {rects[label]}"
        assert (x2 - x1) >= 48 and (y2 - y1) >= 48, f"{label} below 48x48 touch target: {rects[label]}"

    for primary in ("Resume", "Pay $2.75"):
        x1, y1, x2, y2 = rects[primary]
        assert (y2 - y1) >= 64, f"{primary} below 64px height: {rects[primary]}"

    # Verify no two checked buttons overlap
    items = [(label, rects[label]) for label in expected]
    for i, (a, ra) in enumerate(items):
        for b, rb in items[i + 1 :]:
            overlaps = ra[0] < rb[2] and ra[2] > rb[0] and ra[1] < rb[3] and ra[3] > rb[1]
            assert not overlaps, f"{a} {ra} overlaps {b} {rb}"


def test_every_action_can_be_reached_from_a_screen() -> None:
    """A merge once dropped a whole panel while its controller tests still passed."""
    from napos.ui import controller as module

    folder = Path(module.__file__).parent
    qml = "".join(path.read_text(encoding="utf-8") for path in (folder / "qml").glob("*.qml"))
    slots = re.findall(r"@Slot\([^)]*\)\n    def (\w+)", Path(module.__file__).read_text(encoding="utf-8"))
    by_timer = {"idle", "refreshScale", "pollAgent", "_on_bg_done"}
    assert slots and [name for name in slots if name not in by_timer and not re.search(rf"app\.{name}\b", qml)] == []


def test_a_parked_basket_shows_its_units_discounts_and_day(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    for _ in range(3):
        controller.tap("bread")
    controller.tap("soap")
    controller.typeQuantity(0)
    controller.openLineDiscount()
    controller.discountCode()
    type_keys(controller, "555")
    controller.applyCode()
    controller.openDiscount()
    controller.discountCode()
    type_keys(controller, "555")
    controller.applyCode()
    total = controller.view["total"]
    controller.holdCart()
    controller.toggleParked()
    row = controller.view["parked"][0]
    assert "4 items" in row["meta"] and not row["earlier"] and row["total"] == total
    assert "off the sale (Code 555)" in row["discounts"] and "Bread loaf: 10% off" in row["discounts"]
    later = controller.now() + 86400
    controller.now = lambda: later
    row = controller.view["parked"][0]
    assert row["earlier"] and "earlier day" in row["meta"]


def test_resuming_says_what_changed_and_checks_the_stock(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    for _ in range(3):
        controller.tap("bread")
    controller.tap("soap")
    controller.typeQuantity(1)
    controller.openLineDiscount()
    controller.discountCode()
    type_keys(controller, "555")
    controller.applyCode()
    controller.holdCart()

    till = controller.till
    till.put_product(replace(till.products["bread"], price=700))
    till.correct_stock("bread", 2000, "Stock count")
    till.put_code("555", None)
    controller.sale.tax = till.tax
    till.set_tax(replace(till.tax, enabled=True))
    controller.resumeParked(1)
    notice = controller.view["notice"]
    text = " ".join(notice["lines"])
    assert "Code 555 on Soap bar" in text and "Bread loaf is $7.00 now. This basket keeps $6.50." in text
    assert "The tax on Soap bar has changed. This basket keeps no tax." in text
    assert "Not enough Bread loaf: 3 in this basket, 2 left." in text and notice["action"] == "Sell anyway"
    assert controller.view["total"] == "$25.49" and not controller.view["canHold"]
    controller.answerNotice(False)  # hold it again
    assert controller.view["count"] == 0 and [cart.id for cart in till.parked] == [1]
    controller.resumeParked(1)
    controller.answerNotice(True)
    controller.step(0, 1)  # already allowed past the count
    assert not controller.view["ask"] and controller.view["cart"][0]["quantity"] == "4"


def test_an_admin_price_needs_the_admin_when_another_clerk_resumes(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.tap("bread")
    controller.typeQuantity(0)
    controller.openLineDiscount()
    controller.adminDiscount()
    enter(controller)
    controller.discountKind("override")
    controller.key("5")
    controller.applyDiscount()
    controller.holdCart()
    controller.go("start")
    controller.start("Sam")
    controller.tap("soap")
    controller.resumeParked(1)
    assert "Alex" in controller.view["lock"]["message"]
    controller.lockCancel()
    assert controller.view["cart"][0]["name"] == "Soap bar" and controller.view["parkedCount"] == 1
    controller.resumeParked(1)
    enter(controller)
    assert controller.view["total"] == "$5.00" and [cart.id for cart in controller.till.parked] == [2]


def test_a_cleared_basket_is_not_kept_and_one_that_cannot_be_dropped_stays(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    for clear in (lambda: (controller.clear(), controller.clear()), lambda: controller.remove(0)):
        controller.tap("bread")
        controller.holdCart()
        controller.resumeParked(controller.till.parked[0].id)
        db = controller.till.store.db
        db.execute("CREATE TRIGGER fail BEFORE DELETE ON parked_cart BEGIN SELECT RAISE(ABORT, 'disk full'); END")
        clear()
        assert controller.view["count"] == 1 and "The disk is full." in controller.view["message"]
        db.execute("DROP TRIGGER fail")
        clear()
        assert controller.view["count"] == 0 and controller.till.store.parked_carts() == []


def test_a_double_tap_on_discard_keeps_the_basket(screen) -> None:
    controller, _, tap = screen
    controller.start("Alex")
    controller.tap("bread")
    controller.holdCart()
    tap(648, 28)  # Parked
    for _ in range(2):
        tap(512, 219)  # Discard, then Keep it in the same place
    assert controller.view["parkedCount"] == 1 and not controller.view["parked"][0]["confirming"]
    tap(512, 219)
    tap(344, 219)  # Discard it
    assert controller.view["parkedCount"] == 0


def test_the_fullest_parked_list_and_notice_fit(screen) -> None:
    controller, view, _ = screen
    controller.start("Alex")
    for _ in range(4):
        for key in ("pie", "bread", "soap", "candle"):
            controller.tap(key)
        controller.typeQuantity(0)
        controller.openLineDiscount()
        controller.discountCode()
        type_keys(controller, "555")
        controller.applyCode()
        controller.openDiscount()
        controller.discountCode()
        type_keys(controller, "555")
        controller.applyCode()
        controller.holdCart()
        controller.editParkedNote(controller.till.parked[0].id)
        for _ in range(40):
            controller.nameKey("w")
        controller.nameOk()
    till = controller.till
    for key in ("pie", "bread", "soap", "candle"):
        till.put_product(replace(till.products[key], price=99999, hidden=True))
    later = controller.now() + 86400
    controller.now = lambda: later
    controller.toggleParked()

    def fits() -> None:
        QTest.qWait(60)
        for text, left, top, right, bottom in labels(view.rootObject()):
            assert left >= -0.5 and top >= -0.5 and right <= 1024.5 and bottom <= 768.5, text

    fits()
    controller.resumeParked(till.parked[0].id)
    assert len(controller.view["notice"]["lines"]) == 6 and controller.view["notice"]["pages"] == 2
    fits()
    controller.turnNotice(1)
    fits()


def wait_idle(controller: Controller, timeout_ms: int = 10000) -> None:
    """Process Qt events until any off-UI-thread import/export task finishes."""
    waited = 0
    while waited < timeout_ms:
        loop = QEventLoop()  # unlike QTest.qWait, lets the worker thread run while it waits
        QTimer.singleShot(20, loop.quit)
        loop.exec()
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
    admin_view = controller.view["admin"]
    assert admin_view["exportFiles"] is not None
    assert admin_view["exportKind"] == "template"
    assert admin_view["exportFileName"] == "napos-catalogue-template.csv"
    controller.adminExportSaveHere()
    wait_idle(controller)
    template = tmp_path / "napos-catalogue-template.csv"
    assert template.exists()
    assert controller.view["admin"]["exportFiles"] is None
    assert "napos-catalogue-template.csv" in controller.view["adminNotice"]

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
    admin_view = controller.view["admin"]
    assert admin_view["exportFiles"] is not None
    assert admin_view["exportKind"] == "catalogue"
    assert admin_view["exportFileName"] == "napos-catalogue-export.csv"
    controller.adminExportSaveHere()
    wait_idle(controller)
    dest = tmp_path / "napos-catalogue-export.csv"
    assert dest.exists()
    assert controller.view["admin"]["exportFiles"] is None
    assert "bread,Bread loaf,6.50" in dest.read_text(encoding="utf-8")


def _visible_texts(root) -> list[str]:
    texts: list[str] = []

    def walk(item) -> None:
        if item is None or not item.isVisible():
            return
        text = item.property("text")
        if isinstance(text, str) and text:
            texts.append(text)
        for child in item.childItems():
            walk(child)

    walk(root)
    return texts


def test_admin_export_folder_picker_busy_overlay_guards_and_error_recovery(
    screen, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from napos.ui import controller as controller_mod

    controller, view, _ = screen
    dest_dir = tmp_path / "exports"
    dest_dir.mkdir()
    controller.set_import_folder(tmp_path)
    admin(controller)

    # Opening picker, browsing, going up, and canceling
    controller.exportTemplate()
    assert controller.view["admin"]["exportFiles"] is not None
    assert controller.view["admin"]["exportKind"] == "template"
    controller.adminExportBrowse(str(dest_dir))
    assert controller.view["admin"]["exportFiles"]["folder"] == str(dest_dir.resolve())
    controller.adminExportUp()
    assert controller.view["admin"]["exportFiles"]["folder"] == str(tmp_path.resolve())
    controller.adminExportCancel()
    assert controller.view["admin"]["exportFiles"] is None

    # Leaving admin via go() resets an open picker so it never reappears on return
    controller.exportCatalog()
    assert controller.view["admin"]["exportFiles"] is not None
    controller.go("reports")
    assert controller.view["screen"] == "reports"
    controller.go("admin")
    assert controller.view["screen"] == "admin"
    assert controller.view["admin"]["exportFiles"] is None

    # Blocking write verifies busy state, overlay text, concurrent tap guards, and go() blocking
    started = Event()
    release = Event()
    calls = 0
    original_write = controller_mod.write_catalog_file

    def slow_write(folder: Path, products, methods) -> Path:
        nonlocal calls
        calls += 1
        started.set()
        release.wait(timeout=5)
        return original_write(folder, products, methods)

    monkeypatch.setattr(controller_mod, "write_catalog_file", slow_write)

    controller.exportCatalog()
    controller.adminExportBrowse(str(dest_dir))
    controller.adminExportSaveHere()
    try:
        assert started.wait(timeout=2)
        QTest.qWait(30)

        files = controller.view["admin"]["exportFiles"]
        assert files is not None
        assert files["busy"] is True
        assert files["busyText"] == "Exporting catalogue..."
        assert "Exporting catalogue..." in _visible_texts(view.rootObject())

        # Concurrent taps and navigation must be blocked while busy
        controller.adminExportSaveHere()
        controller.exportCatalog()
        controller.exportTemplate()
        controller.adminExportCancel()
        controller.go("sell")
        controller.go("reports")
        assert controller.view["screen"] == "admin"
        assert controller.view["admin"]["exportFiles"] is not None
        assert controller.view["admin"]["exportFiles"]["busy"] is True
        assert calls == 1
    finally:
        release.set()

    wait_idle(controller)
    assert controller.view["admin"]["exportFiles"] is None
    assert controller._importer.folder == dest_dir.resolve()
    assert (dest_dir / "napos-catalogue-export.csv").exists()
    assert "napos-catalogue-export.csv" in controller.view["adminNotice"]
    assert "Exporting catalogue..." not in _visible_texts(view.rootObject())

    # Write failure clears busy, keeps picker open, and exposes error in picker.error
    def failing_write(folder: Path) -> Path:
        raise OSError("disk full")

    monkeypatch.setattr(controller_mod, "write_template_file", failing_write)
    controller.exportTemplate()
    controller.adminExportSaveHere()
    wait_idle(controller)
    files = controller.view["admin"]["exportFiles"]
    assert files is not None
    assert files["busy"] is False
    assert "disk full" in files["error"]


def test_import_screen_export_blocks_concurrent_taps(screen, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from napos.ui import controller as controller_mod

    controller, _, _ = screen
    controller.set_import_folder(tmp_path)
    admin(controller, "import")

    started = Event()
    release = Event()
    template_calls = 0
    catalog_calls = 0
    original_template = controller_mod.write_template_file
    original_catalog = controller_mod.write_catalog_file

    def slow_template(folder: Path) -> Path:
        nonlocal template_calls
        template_calls += 1
        started.set()
        release.wait(timeout=5)
        return original_template(folder)

    def counted_catalog(folder: Path, products, methods) -> Path:
        nonlocal catalog_calls
        catalog_calls += 1
        return original_catalog(folder, products, methods)

    monkeypatch.setattr(controller_mod, "write_template_file", slow_template)
    monkeypatch.setattr(controller_mod, "write_catalog_file", counted_catalog)

    controller.exportTemplate()
    try:
        assert started.wait(timeout=2)
        assert controller.view["importing"]["busy"] is True
        assert controller.view["importing"]["busyText"] == "Exporting template..."
        controller.exportTemplate()
        controller.exportCatalog()
        assert template_calls == 1
        assert catalog_calls == 0
    finally:
        release.set()

    wait_idle(controller)
    assert controller.view["importing"]["busy"] is False
    assert (tmp_path / "napos-catalogue-template.csv").exists()


def test_import_screen_export_catalog_completes_and_refreshes_entries(screen, tmp_path: Path) -> None:
    controller, _, _ = screen
    controller.set_import_folder(tmp_path)
    admin(controller, "import")

    controller.exportCatalog()
    wait_idle(controller)

    imp = controller.view["importing"]
    dest = tmp_path / "napos-catalogue-export.csv"
    assert imp["busy"] is False
    assert imp["error"] == ""
    assert imp["notice"] == f"Exported {len(controller.products)} products to napos-catalogue-export.csv"
    assert dest.exists()
    assert "bread,Bread loaf,6.50" in dest.read_text(encoding="utf-8")
    assert any(entry["name"] == "napos-catalogue-export.csv" for entry in imp["entries"])


def test_import_screen_export_write_errors_clear_busy_and_notice(
    screen, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from napos.ui import controller as controller_mod

    controller, _, _ = screen
    controller.set_import_folder(tmp_path)
    admin(controller, "import")

    # Seed a notice before testing template export write failure
    controller.exportTemplate()
    wait_idle(controller)
    assert controller.view["importing"]["notice"] == "Saved template: napos-catalogue-template.csv"

    def failing_template(folder: Path) -> Path:
        raise OSError("disk full")

    monkeypatch.setattr(controller_mod, "write_template_file", failing_template)
    controller.exportTemplate()
    wait_idle(controller)

    imp = controller.view["importing"]
    assert imp["busy"] is False
    assert imp["error"] == "Could not export template: disk full"
    assert imp["notice"] == ""

    # Seed a notice before testing catalogue export write failure
    controller.exportCatalog()
    wait_idle(controller)
    assert controller.view["importing"]["notice"] == (
        f"Exported {len(controller.products)} products to napos-catalogue-export.csv"
    )
    assert controller.view["importing"]["error"] == ""

    def failing_catalog(folder: Path, products, methods) -> Path:
        raise OSError("read-only media")

    monkeypatch.setattr(controller_mod, "write_catalog_file", failing_catalog)
    controller.exportCatalog()
    wait_idle(controller)

    imp = controller.view["importing"]
    assert imp["busy"] is False
    assert imp["error"] == "Could not export catalogue: read-only media"
    assert imp["notice"] == ""


def preview_file(controller: Controller, path: Path, text: str) -> dict:
    path.write_text(text, encoding="utf-8")
    controller.importSelectFile(str(path))
    wait_idle(controller)
    controller.importRunPreview()
    wait_idle(controller)
    return controller.view["importing"]


def test_a_partial_import_and_later_edits_keep_everything_else(screen, tmp_path) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    before = replace(controller.products["cheese"], tare=50, tax="reduced", barcode="501", code="C1")
    controller.till.put_product(before)
    admin(controller, "import")
    imp = preview_file(
        controller, tmp_path / "prices.csv", "key,name,price\ncheese,Cheese,20.00\nbread,Bread loaf,6.50\n"
    )
    assert (imp["updateCount"], imp["unchangedCount"], imp["stockCount"]) == (1, 1, 0)
    controller.importCommit()
    after = replace(before, price=2000)
    assert controller.products["cheese"] == after
    controller.go("admin")
    controller.pick("cheese")
    controller.renameProduct()
    controller.nameKey("s")
    controller.nameOk()
    controller.toggleHidden()
    assert controller.products["cheese"] == replace(after, name="Cheeses", hidden=True)
    assert controller.till.store.products(["cheese"])[0] == controller.products["cheese"]


def test_an_import_says_which_stock_it_corrects(screen, tmp_path) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    admin(controller, "import")
    imp = preview_file(controller, tmp_path / "count.csv", "key,name,price,stock\nbread,Bread loaf,6.50,3\n")
    assert imp["stockCount"] == 1 and "stock 8 -> 3" in imp["previewRows"][0]["detail"]
    controller.importCommit()
    assert controller.view["importing"]["step"] == "done" and controller.products["bread"].stock == 3000


def test_an_import_that_cannot_be_saved_says_so(screen, tmp_path) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    admin(controller, "import")
    preview_file(controller, tmp_path / "new.csv", "key,name,price\nbun,Bun,1.00\n")
    controller.till.store.db.execute(
        "CREATE TRIGGER fail BEFORE INSERT ON product BEGIN SELECT RAISE(ABORT, 'disk full'); END"
    )
    controller.importCommit()
    imp = controller.view["importing"]
    assert imp["step"] == "preview" and "The disk is full." in imp["error"] and not imp["busy"]
    assert "bun" not in controller.products


def test_a_lock_while_a_file_is_read_does_not_lose_it(screen, tmp_path) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    admin(controller, "import")
    path = tmp_path / "new.csv"
    path.write_text("key,name,price\nbun,Bun,1.00\n", encoding="utf-8")
    controller.importSelectFile(str(path))
    controller.go("admin")  # not while it is busy
    assert controller.view["screen"] == "import"
    controller.idle()
    wait_idle(controller)
    enter(controller)
    assert controller.view["importing"]["step"] == "mapping"


def test_names_are_never_read_as_markup() -> None:
    """Qt guesses by default, and an <img> in a product's name made it fetch the picture."""
    from napos.ui.window import QML

    for path in QML.parent.glob("*.qml"):
        source = path.read_text(encoding="utf-8")
        assert len(re.findall(r"\bText \{", source)) == source.count("textFormat: Text.PlainText"), path.name


def test_exact_cash_does_not_become_the_split_amount(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.sale.add_custom(1732, "Basket")
    controller.go("pay")
    for mode in ("others", "cash", "others"):
        controller.quickCash(0)
        controller.payMode(mode)
        assert controller.view["entry"] == ""
    controller.quickCash(0)
    controller.paying.payOther("")
    assert controller.view["entry"] == ""
    controller.paying.stageCard("Debit")
    assert controller.view["pay"]["splitAmount"] == "$17.32"
    controller.paying.startCard()
    assert controller.view["pay"]["pending"] == "$17.32"
    controller.cardResult("declined")
    controller.quickCash(0)
    controller.paying.stageCard("Debit")
    assert controller.view["pay"]["splitAmount"] == "$17.32"


def test_the_important_lines_of_a_resume_notice_come_first_and_the_rest_are_paged(screen) -> None:
    controller, view, _ = screen
    controller.start("Alex")
    keys = ("bread", "pie", "honey", "jam", "juice", "candle", "soap", "tea")
    for key in keys:
        controller.tap(key)
    controller.holdCart()
    for key in keys:
        controller.till.put_product(replace(controller.products[key], price=99999))
    controller.till.correct_stock("candle", 0, "Stock count")
    controller.tap("coffee")
    controller.resumeParked(1)
    notice = controller.view["notice"]
    assert "Hold #2" in notice["lines"][0] and "Not enough Candle" in notice["lines"][1]
    assert (notice["page"], notice["pages"]) == (0, 2) and "more" not in notice["lines"][-1]
    before = {text: spot for text, *spot in labels(view.rootObject())}["Next"]
    seen = notice["lines"]
    controller.turnNotice(1)
    controller.turnNotice(1)
    QTest.qWait(30)
    assert {text: spot for text, *spot in labels(view.rootObject())}["Next"] == before
    seen = seen + controller.view["notice"]["lines"]
    assert len(seen) == 10 and controller.view["notice"]["page"] == 1
    controller.answerNotice(True)
    assert not controller.view["notice"]


def test_categories_come_from_the_products(screen) -> None:
    controller, _, tap = screen
    controller.start("Alex")
    assert controller.view["categories"] == ["Favourites", "Food", "Drinks", "By weight", "Gifts"]
    assert not controller.view["moreCategories"]
    controller.till.put_product(replace(controller.products["tea"], category="Herbs & teas"))
    controller.till.put_product(replace(controller.products["coffee"], category="Hot drinks"))
    controller.till.put_product(replace(controller.products["soap"], category="Unused", hidden=True))
    controller.turnCategories(0)
    QTest.qWait(30)
    assert controller.view["categories"] == ["Favourites", "Food", "Hot drinks", "Drinks"]
    assert controller.view["moreCategories"] == "More (1/2)"
    tap(560, 156)  # More
    assert controller.view["categories"] == ["Favourites", "By weight", "Gifts", "Herbs & teas"]
    tap(438, 156)
    assert [tile["name"] for tile in controller.view["tiles"]] == ["Tea tin"]
    tap(560, 156)
    assert controller.view["categories"][1] == "Food"

    # A tab goes with its last product, and the screen falls back to Favourites.
    controller.till.put_product(replace(controller.products["tea"], category="Gifts"))
    controller.closeParked()
    assert controller.view["category"] == "Favourites" and len(controller.view["tiles"]) == 15


def test_changing_a_category_goes_through_the_products_own_and_back(screen) -> None:
    controller, _, _ = screen
    for key, product in list(controller.products.items()):
        controller.till.put_product(replace(product, category="Herbs" if key == "tea" else "Preserves"))
    admin(controller)
    controller.pick("tea")
    controller.openPicker("category")
    controller.choose("Preserves")
    assert controller.view["admin"]["category"] == "Preserves"
    controller.openPicker("category")
    controller.choose("Herbs")
    assert controller.view["admin"]["category"] == "Herbs"
    controller.newProduct()
    for pressed in "dill":
        controller.nameKey(pressed)
    controller.nameOk()
    controller.key("2")
    controller.savePrice()
    assert controller.view["admin"]["category"] in ("Herbs", "Preserves")


def test_a_long_payment_message_shows_two_lines_clear_of_the_buttons(screen) -> None:
    controller, view, _ = screen
    controller.start("Alex")
    controller.tap("bread")
    controller.go("pay")
    for _ in range(4):
        controller.quickCash(5)
        controller.acceptCash()
    message = "Cash not recorded. Hand it back or try again: the disk is full and nothing more can be written to it"
    controller._emit(message)
    QTest.qWait(30)
    spots = {text: spot for text, *spot in labels(view.rootObject())}
    _, top, _, bottom = spots[message]
    assert bottom - top > 30 and bottom <= 64 + 184.5
    taken = next(spot for text, spot in spots.items() if text.startswith("Taken: "))
    assert taken[3] <= top + 0.5
    assert max(spot[3] for spot in spots.values()) <= 768.5


def test_a_tax_rate_can_be_cancelled_and_a_wrong_one_says_why(screen) -> None:
    controller, _, tap = screen
    admin(controller, "tax")
    controller.toggleTax()
    controller.editRate("standard")
    for wrong in ("101", "."):
        type_keys(controller, wrong)
        controller.saveRate()
        assert "0 to 100" in controller.view["message"]
        assert controller.view["taxSettings"]["editing"] == "Standard"
        for _ in wrong:
            controller.key("back")
    controller.key("9")
    tap(596, 552)  # Cancel
    assert controller.view["taxSettings"]["editing"] == "" and controller.view["entry"] == ""
    assert controller.tax.rates[0].points == 1000
    controller.addRate()
    controller.cancelRate()
    assert len(controller.tax.rates) == 2


def test_a_column_can_be_stepped_back(screen, tmp_path) -> None:
    controller, _, tap = screen
    (tmp_path / "items.csv").write_text("name,price,kind\nJam,5.00,Food\n", encoding="utf-8")
    controller.set_import_folder(tmp_path)
    admin(controller, "import")
    controller.importSelectFile(str(tmp_path / "items.csv"))
    wait_idle(controller)

    def column() -> str:
        return next(row["column"] for row in controller.view["importing"]["mapRows"] if row["field"] == "name")

    assert column() == "name"
    controller.importCycleColumn("name")
    assert column() == "price"
    controller.importCycleColumnBack("name")
    assert column() == "name"
    row = next(i for i, r in enumerate(controller.view["importing"]["mapRows"]) if r["field"] == "name")
    QTest.qWait(30)
    for _ in range(2):
        tap(300, 248 + row * 72)  # the < beside the column
    assert column() == "kind"


def test_a_saved_error_report_is_not_shown_as_an_error(screen, tmp_path) -> None:
    controller, view, _ = screen
    (tmp_path / "bad.csv").write_text("key,name,price\na,Jam,nonsense\n", encoding="utf-8")
    controller.set_import_folder(tmp_path)
    admin(controller, "import")
    controller.importSelectFile(str(tmp_path / "bad.csv"))
    wait_idle(controller)
    controller.importRunPreview()
    wait_idle(controller)
    controller.importExportErrors()
    wait_idle(controller)
    QTest.qWait(30)

    def find(item):
        text = item.property("text")
        if item.isVisible() and isinstance(text, str) and text.startswith("Saved error report"):
            return item
        return next((found for child in item.childItems() if (found := find(child))), None)

    assert find(view.rootObject()).property("color").name() == "#14633f"


def test_screens_say_catalogue() -> None:
    root = Path(__file__).parents[1] / "src/napos"
    for path in (*root.glob("ui/*.py"), *root.glob("ui/qml/*.qml"), *root.glob("domain/*.py")):
        for text in re.findall(r'"([^"\n]*)"', path.read_text(encoding="utf-8")):
            assert text.endswith(".csv") or not re.search(r"\bcatalogs?\b", text, re.IGNORECASE), f"{path.name}: {text}"


def test_screens_use_the_font_that_ships_with_the_app(app: QGuiApplication) -> None:
    controller = Controller()
    view = make_view(controller)
    assert QGuiApplication.font().family().startswith("Inter")
    view.close()


def test_primary_button_labels_fit_in_bundled_font(screen) -> None:
    family = QGuiApplication.font().family()
    assert family.startswith("Inter")
    assert family in QFontDatabase.families()

    # Primary button labels in PayScreen.qml and PayMethods.qml must fit within their inner widths (width - 8px margins).
    primary_buttons = [
        ("Accept cash", 24, 328),
        ("Finish: nothing to pay", 24, 328),
        ("Start Credit $100.00", 22, 316),
        ("Approved", 24, 192),
        ("Accept $10.00 in vouchers", 22, 436),
        ("Accept $100.00 in vouchers", 22, 436),
        ("Record invoice $100.00", 22, 436),
    ]
    for label, pixel_size, button_width in primary_buttons:
        font = QFont(family)
        font.setPixelSize(pixel_size)
        font.setBold(True)
        inner_width = button_width - 8
        assert QFontMetrics(font).horizontalAdvance(label) <= inner_width, (label, inner_width)

    controller, view, _ = screen
    controller.start("Alex")
    controller.tap("bread")
    controller.tap("bread")
    controller.go("pay")
    controller.payMode("others")
    controller.paying.payOther("")
    controller.paying.voucherStep(1)
    check_nothing_covered(view)
    voucher_labels = [
        item for item in shown(view, "Accept $10.00 in vouchers") if item.property("lineCount") is not None
    ]
    assert len(voucher_labels) == 1
    assert voucher_labels[0].property("lineCount") == 1
    assert not voucher_labels[0].property("truncated")


def test_sell_and_admin_pagers_turn_pages_by_touch(screen) -> None:
    controller, _, tap = screen
    base = controller.products["coffee"]
    for i in range(1, 6):
        controller.till.put_product(replace(base, key=f"extra{i}", name=f"Extra {i}", barcode=""))
    controller.start("Alex")
    QTest.qWait(50)

    # SellScreen catalog pager (x=8, y=664, height=56, buttonWidth=196, labelWidth=192)
    assert controller.view["page"] == 0 and controller.view["pages"] >= 2
    tap(106, 692)  # Previous disabled on first page
    assert controller.view["page"] == 0
    tap(510, 692)  # Next
    assert controller.view["page"] == 1
    tap(106, 692)  # Previous
    assert controller.view["page"] == 0

    # SellScreen parked baskets pager (x=8, y=664, height=56)
    for _ in range(5):
        controller.tap("coffee")
        controller.holdCart()
    controller.toggleParked()
    QTest.qWait(50)
    assert controller.view["parkedPage"] == 0 and controller.view["parkedPages"] == 2
    tap(106, 692)  # Previous disabled on first page
    assert controller.view["parkedPage"] == 0
    tap(510, 692)  # Next
    assert controller.view["parkedPage"] == 1
    tap(510, 692)  # Next disabled on last page
    assert controller.view["parkedPage"] == 1
    tap(106, 692)  # Previous
    assert controller.view["parkedPage"] == 0
    controller.closeParked()

    # AdminScreen product list pager (x=8, y=696, height=64, buttonWidth=160, labelWidth=164)
    admin(controller)
    QTest.qWait(50)
    assert controller.view["admin"]["page"] == 0 and controller.view["admin"]["pages"] >= 2
    tap(88, 728)  # Previous disabled on first page
    assert controller.view["admin"]["page"] == 0
    tap(428, 728)  # Next
    assert controller.view["admin"]["page"] == 1
    tap(88, 728)  # Previous
    assert controller.view["admin"]["page"] == 0


def test_refund_pagers_turn_pages_by_touch(screen) -> None:
    controller, _, tap = screen
    controller.start("Alex")
    for _ in range(8):
        sell(controller, "coffee", new_sale=True)
    keys = [k for k, p in controller.products.items() if not p.weighed][:13]
    for key in keys:
        controller.tap(key)
        controller.answer(True)
    sell(controller, new_sale=True)

    admin(controller, "refund")
    QTest.qWait(50)

    # Past sales list pager: Newer / Older (x=8, y=696, height=64)
    assert controller.view["refund"]["mode"] == "list"
    assert controller.view["refund"]["page"] == 0 and controller.view["refund"]["pages"] == 2
    tap(106, 728)  # Newer disabled on first page
    assert controller.view["refund"]["page"] == 0
    tap(510, 728)  # Older
    assert controller.view["refund"]["page"] == 1
    tap(510, 728)  # Older disabled on last page
    assert controller.view["refund"]["page"] == 1
    tap(106, 728)  # Newer
    assert controller.view["refund"]["page"] == 0

    # Sale lines pager: Previous / Next (x=8, y=640, height=56)
    controller.refundOpen(9)
    QTest.qWait(50)
    assert controller.view["refund"]["mode"] == "sale"
    assert controller.view["refund"]["page"] == 0 and controller.view["refund"]["pages"] > 1
    tap(106, 668)  # Previous disabled on first page
    assert controller.view["refund"]["page"] == 0
    tap(510, 668)  # Next
    assert controller.view["refund"]["page"] == 1
    tap(106, 668)  # Previous
    assert controller.view["refund"]["page"] == 0

    # Review lines pager: Previous / Next (x=8, y=520, height=56)
    controller.refundAll(True)
    controller.refundReason("Something else")
    controller.refundReview()
    QTest.qWait(50)
    assert controller.view["refund"]["mode"] == "review"
    assert controller.view["refund"]["reviewPage"] == 0 and controller.view["refund"]["reviewPages"] == 2
    tap(106, 548)  # Previous disabled on first page
    assert controller.view["refund"]["reviewPage"] == 0
    tap(510, 548)  # Next
    assert controller.view["refund"]["reviewPage"] == 1
    tap(510, 548)  # Next disabled on last page
    assert controller.view["refund"]["reviewPage"] == 1
    tap(106, 548)  # Previous
    assert controller.view["refund"]["reviewPage"] == 0

    # Transition to done mode (omits page/pages/reviewPage/reviewPages) to verify zero QML warnings
    controller.refundConfirm()
    QTest.qWait(50)
    assert controller.view["refund"]["mode"] == "done"


def test_every_discount_choice_and_its_keypad_answer_to_touch(screen) -> None:
    controller, _, tap = screen
    controller.start("Alex")
    controller.tap("bread")

    # The whole sale: Percent and Amount, then a key on the keypad.
    controller.openDiscount()
    controller.discountCode()
    tap(196, 324)
    assert controller.view["discount"]["dots"] == "\u25cf " and controller.view["entry"] == ""  # the code
    controller.adminDiscount()
    enter(controller)
    tap(256, 172)
    tap(196, 324)
    assert controller.view["discount"]["byAmount"] and controller.view["entry"] == "7"
    tap(88, 172)
    assert not controller.view["discount"]["byAmount"] and controller.view["entry"] == ""
    controller.closeDiscount()

    # One line: Percent off, Amount off and Set price.
    controller.typeQuantity(0)
    controller.openLineDiscount()
    controller.adminDiscount()
    enter(controller)
    for x, kind in ((504, "override"), (304, "amount"), (104, "percent")):
        tap(x, 172)
        tap(196, 324)
        assert controller.view["discount"]["kind"] == kind and controller.view["entry"] == "7"
    controller.closeDiscount()

    # A new code in Settings has its keypad a little higher.
    admin(controller, "settings")
    controller.startCode()
    for _ in range(3):
        tap(566, 287)
    controller.saveCode()
    tap(764, 140)
    tap(566, 287)
    assert controller.view["newCode"]["byAmount"] and controller.view["entry"] == "7"
    tap(596, 140)
    assert not controller.view["newCode"]["byAmount"] and controller.view["entry"] == ""


def shown(view, text: str) -> list:
    """The visible items with this in their text."""
    found, items = [], [view.rootObject()]
    while items:
        item = items.pop()
        if item.isVisible():
            items += item.childItems()
            if isinstance(item.property("text"), str) and text in item.property("text"):
                found.append(item)
    return found


def check_nothing_covered(view) -> None:
    """No button lies over another or over a text, and all of them are on the screen."""
    QTest.qWait(60)
    buttons, texts, items = [], [], [view.rootObject()]
    while items:
        item = items.pop()
        if not item.isVisible():
            continue
        text = item.property("text")
        box = item.mapRectToScene(item.boundingRect())
        if item.property("primary") is not None:
            buttons.append((text, box))
            continue
        if text and item.property("truncated") is not None:
            assert not item.property("truncated"), text
            texts.append((text, box))
        items += item.childItems()
    for number, (text, box) in enumerate(buttons):
        assert box.bottom() <= 768.5 and box.right() <= 1024.5, text
        for other, theirs in [*buttons[number + 1 :], *texts]:
            over = box.intersected(theirs)
            assert over.width() <= 1 or over.height() <= 1, (text, other)


def pay_by(controller: Controller, vouchers: int, debits: list[int]) -> None:
    """Vouchers, then card amounts, then the rest in cash."""
    controller.go("pay")
    controller.paying.payOther("")
    controller.paying.voucherStep(vouchers - 1)
    controller.paying.acceptOther()
    for cents in debits:
        controller.payMode("others")
        type_keys(controller, f"{cents / 100:.2f}")
        controller.paying.stageCard("Debit")
        controller.paying.startCard()
        controller.cardResult("approved")
    controller.quickCash(0)
    controller.acceptCash()
    controller.newSale()


@pytest.mark.parametrize("debits", [[700], [700, 300], [200, 300, 400, 100, 150]])
def test_a_refund_to_every_way_of_paying_covers_nothing(screen, debits: list[int]) -> None:
    controller, view, _ = screen
    controller.start("Alex")
    for key in ("jam", "jam", "jam", "pie"):
        controller.tap(key)
    pay_by(controller, 4, debits)
    admin(controller, "refund")
    controller.refundOpen(1)
    controller.refundLineAll(1)
    controller.refundStep(0, 2)
    refund = controller.view["refund"]
    assert refund["choices"] and refund["cardPaid"] and len(refund["gives"]) >= 2 + len(debits)
    check_nothing_covered(view)
    assert shown(view, "Customer keeps") and shown(view, "Card money as cash")
    controller.refundReason("Damaged or spoiled")
    controller.refundReview()
    check_nothing_covered(view)
    controller.refundConfirm()
    assert controller.view["refund"]["mode"] == "done"
    check_nothing_covered(view)


def test_an_admin_error_is_shown_once(screen) -> None:
    controller, view, _ = screen
    controller.start("Alex")
    admin(controller)
    controller.pick("bread")
    controller.startReceive()
    controller.key("0")
    controller.saveReceive()
    QTest.qWait(50)
    assert len(shown(view, "above zero")) == 1
    controller.startCorrection()
    controller.key("5")
    controller.saveCorrection()
    QTest.qWait(50)
    assert len(shown(view, "Choose or type a reason.")) == 1
    controller.pick("bread")
    controller.toggleWeighed()  # refused while it is counted
    QTest.qWait(50)
    assert len(shown(view, "Turn Count stock off first")) == 1


RED = "#a3261b"


def test_what_went_well_is_not_shown_as_an_error(screen) -> None:
    controller, view, _ = screen

    def color(text: str) -> str:
        QTest.qWait(50)
        found = shown(view, text)
        assert len(found) == 1, text
        return found[0].property("color").name()

    controller.start("Alex")
    controller.tap("bread")
    controller.holdCart()
    assert color("Basket held as Hold #1") != RED
    controller.tap("coffee")
    controller.resumeParked(1)
    assert color("is now Hold #2") != RED
    controller.go("pay")
    controller.quickCash(500)
    controller.acceptCash()
    controller.go("sell")
    assert color("Part of this sale is paid") == RED
    controller.startReverse()
    controller.confirmReverse()
    enter(controller)
    assert controller.view["screen"] == "sell" and color("Payments reversed") != RED
    admin(controller, "close")
    type_keys(controller, "501.35")
    controller.saveCount()
    controller.finishDay()
    assert controller.view["screen"] == "close" and controller.view["close"]["confirming"]
    controller.confirmClose()
    assert controller.view["screen"] == "close_done"
    controller.closeDone()
    assert controller.view["screen"] == "start" and color("Day closed") != RED


def test_a_difference_says_over_or_short(screen) -> None:
    controller, view, _ = screen
    controller.start("Alex")
    admin(controller, "close")
    expected = parse(controller.view["close"]["expected"])
    for counted, said in ((expected + 3095, "$30.95 over"), (expected - 5, "$0.05 short"), (expected, "$0.00")):
        type_keys(controller, f"{counted / 100:.2f}")
        controller.saveCount()
        assert controller.view["close"]["difference"] == said
        QTest.qWait(50)
        assert _item_named(view, "closeDifferenceAmount").property("text") == said
    type_keys(controller, f"{(expected - 5) / 100:.2f}")
    controller.saveCount()
    controller.finishDay()
    assert controller.view["screen"] == "close" and controller.view["close"]["confirming"]
    controller.confirmClose()
    assert controller.view["screen"] == "close_done" and controller.view["closeDone"]["difference"] == "$0.05 short"
    controller.closeDone()
    assert "$0.05 short" in controller.view["message"]


def parse(shown_money: str) -> int:
    return round(float(shown_money.strip("$").replace(",", "")) * 100)


@pytest.mark.parametrize(("connected", "told"), [(False, True), (True, False)])
def test_reversed_cash_says_to_use_the_key_when_no_drawer_is_connected(screen, connected: bool, told: bool) -> None:
    controller, _, _ = screen
    controller.till._drawer = (lambda: None) if connected else None
    controller.start("Alex")
    controller.tap("bread")
    controller.go("pay")
    controller.quickCash(500)
    controller.acceptCash()
    controller.startReverse()
    controller.confirmReverse()
    enter(controller)
    assert ("Open the drawer with its key." in controller.view["message"]) == told


def test_admin_search_and_category_filter_find_hidden_items_and_handle_empty_results(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    admin(controller)
    controller.pick("tea")
    controller.toggleHidden()

    # Search finds hidden items by name or barcode
    controller.openAdminSearch()
    type_name(controller, "tea")
    view = controller.view["admin"]
    assert view["search"] == "tea" and view["filtered"] is True
    assert [row["key"] for row in view["list"]] == ["tea"]
    assert view["pages"] == 1

    # Combining category filter with search narrows to matching items or shows empty state
    controller.openPicker("filter_category")
    controller.choose("Food")
    view = controller.view["admin"]
    assert view["categoryFilter"] == "Food"
    assert view["list"] == [] and view["page"] == 0 and view["pages"] == 1

    # Clearing filters restores the full product list
    controller.clearAdminFilters()
    view = controller.view["admin"]
    assert view["search"] == "" and view["categoryFilter"] == "" and not view["filtered"]
    assert len(view["list"]) == 7 and view["pages"] == 3

    # Category filter alone narrows list and includes hidden items in that category
    controller.openPicker("filter_category")
    controller.choose("Gifts")
    keys = [row["key"] for row in controller.view["admin"]["list"]]
    assert "tea" in keys and all(controller.products[k].category == "Gifts" for k in keys)


def test_admin_barcode_scan_selects_product_and_handles_unknown_codes(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    admin(controller)
    controller.pick("tea")
    controller.toggleHidden()
    controller.pick("bread")
    assert controller.view["admin"]["page"] == 0

    # Filter to Food, then scan a hidden Gifts item: clears filter, selects product, jumps to its page
    controller.openPicker("filter_category")
    controller.choose("Food")
    assert controller.view["admin"]["categoryFilter"] == "Food"
    controller._on_scan(controller.products["tea"].barcode)
    view = controller.view["admin"]
    assert view["key"] == "tea"
    assert view["categoryFilter"] == ""
    assert any(row["key"] == "tea" and row["on"] for row in view["list"])
    assert "Tea tin" in controller.view["adminNotice"]

    # Unknown barcode shows admin notice and keeps current selection
    controller._on_scan("999999999")
    assert controller.view["admin"]["key"] == "tea"
    assert "999999999" in controller.view["adminNotice"]

    # Scanning during barcode edit mode still fills the barcode prompt instead of jumping
    controller.editBarcode()
    controller._on_scan("888888888")
    assert controller.view["naming"]["text"] == "888888888"
    controller.nameCancel()


def test_admin_can_create_a_new_category_on_the_touch_keyboard(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    admin(controller)
    controller.pick("jam")

    # Empty / whitespace-only category is rejected
    controller.newCategory()
    controller.nameKey(" ")
    controller.nameKey(" ")
    controller.nameOk()
    assert controller.view["naming"]["message"] == "Type a category name."
    controller.nameBack()
    controller.nameBack()

    # Whitespace is normalized and new category persists and joins those offered
    type_name(controller, "bakery   treats  ")
    assert not controller.view["naming"]
    assert controller.products["jam"].category == "Bakery treats"
    assert controller.view["admin"]["category"] == "Bakery treats"

    # Moving away, the newly created category is still offered
    controller.openPicker("category")
    controller.choose("Food")
    assert controller.view["admin"]["category"] == "Food"
    controller.openPicker("category")
    assert "Bakery treats" in [c["label"] for c in controller.view["admin"]["picker"]["choices"]]
    controller.choose("Bakery treats")
    assert controller.products["jam"].category == "Bakery treats"


def test_pinned_favourites_order_and_fallback_on_sell_screen(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    # Before anything is pinned, Favourites shows all visible products.
    all_keys = [t["key"] for t in controller.view["tiles"]]
    assert len(all_keys) == 16

    admin(controller)
    controller.pick("coffee")
    assert not controller.view["admin"]["favourite"]
    assert not controller.view["admin"]["canMoveFavouriteUp"]
    assert not controller.view["admin"]["canMoveFavouriteDown"]
    controller.toggleFavourite()
    assert controller.view["admin"]["favourite"]
    assert not controller.view["admin"]["canMoveFavouriteUp"]
    assert not controller.view["admin"]["canMoveFavouriteDown"]

    controller.pick("jam")
    controller.toggleFavourite()
    assert controller.view["admin"]["favourite"]
    assert controller.view["admin"]["canMoveFavouriteUp"]
    assert not controller.view["admin"]["canMoveFavouriteDown"]

    controller.pick("bread")
    controller.toggleFavourite()
    # Current order: coffee, jam, bread. Move bread earlier twice -> bread, coffee, jam.
    controller.moveFavourite(-1)
    assert controller.view["admin"]["canMoveFavouriteUp"] and controller.view["admin"]["canMoveFavouriteDown"]
    controller.moveFavourite(-1)
    assert not controller.view["admin"]["canMoveFavouriteUp"] and controller.view["admin"]["canMoveFavouriteDown"]

    controller.go("sell")
    assert [t["key"] for t in controller.view["tiles"]] == ["bread", "coffee", "jam"]

    # Text search while on Favourites still finds unpinned visible products.
    controller.openSearch()
    type_name(controller, "soap")
    assert [t["key"] for t in controller.view["tiles"]] == ["soap"]
    controller.clearSearch()
    assert [t["key"] for t in controller.view["tiles"]] == ["bread", "coffee", "jam"]

    # Unpinning everything restores the fallback to all visible products.
    admin(controller)
    for key in ("bread", "coffee", "jam"):
        controller.pick(key)
        controller.toggleFavourite()
    controller.go("sell")
    assert [t["key"] for t in controller.view["tiles"]] == all_keys


def test_staff_discount_stacking_reapplication_and_admin_override(screen) -> None:
    controller, _, tap = screen
    controller.start("Alex")
    controller.tap("bread")
    controller.typeQuantity(0)
    controller.openLineDiscount()
    assert controller.view["discount"]["mode"] == "staff" and not controller.view["lock"]
    controller.key("6")
    controller.applyDiscount()
    assert controller.view["total"] == "$6.11"

    controller.openDiscount()
    controller.key("5")
    controller.applyDiscount()
    assert "Combined discounts" in controller.view["message"]
    assert controller.view["total"] == "$6.11"
    controller.key("back")
    controller.key("4")
    controller.applyDiscount()
    assert controller.view["total"] == "$5.87"
    controller.openDiscount()
    controller.key("4")
    controller.applyDiscount()
    assert controller.view["total"] == "$5.87"

    controller.openDiscount()
    controller.key("2")
    controller.key("5")
    assert not controller.view["discount"]["preview"]
    tap(360, 656)  # Ask admin
    assert controller.view["lock"]["title"] == "Admin passcode"
    enter(controller)
    controller.applyDiscount()
    assert controller.sale.discount == Discount("Admin", points=2500)
    controller.openDiscount()
    controller.key("1")
    controller.applyDiscount()
    assert controller.sale.discount == Discount("Admin", points=2500)


def test_staff_limit_setting_clears_an_unpaid_discount_and_zero_requires_admin(screen) -> None:
    controller, _, tap = screen
    controller.start("Alex")
    controller.tap("bread")
    controller.openDiscount()
    controller.key("8")
    controller.applyDiscount()
    assert controller.sale.discount is not None

    admin(controller, "staff")
    tap(654, 724)
    assert controller.view["editingStaffLimit"]
    controller.key("0")
    controller.saveStaffDiscountLimit()
    assert controller.till.staff_discount_limit == 0
    assert controller.sale.discount is None
    controller.go("sell")
    controller.openDiscount()
    assert controller.view["discount"]["mode"] == "code"
    controller.adminDiscount()
    assert controller.view["lock"]["title"] == "Admin passcode"


@pytest.mark.parametrize(
    ("kind", "price", "entry", "expected", "cleared"),
    [("override", 1000, "15", "$15.00", True), ("percent", 595, "10", "$5.35", False)],
)
def test_admin_line_preview_matches_apply_after_staff_discount(screen, kind, price, entry, expected, cleared) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.till.put_product(replace(controller.products["bread"], price=price, tax="none"))
    controller.tap("bread")
    if cleared:
        controller.openDiscount()
    else:
        controller.typeQuantity(0)
        controller.openLineDiscount()
    type_keys(controller, "10")
    controller.applyDiscount()

    controller.typeQuantity(0)
    controller.openLineDiscount()
    controller.adminDiscount()
    enter(controller)
    controller.discountKind(kind)
    type_keys(controller, entry)
    preview = controller.view["discount"]["preview"]
    if cleared:
        assert preview.splitlines()[-1] == f"Sale total $9.00 becomes {expected}"
    else:
        assert preview == f"$5.36 becomes {expected}"
    controller.applyDiscount()
    assert controller.view["total"] == expected
    assert controller.sale.lines[0].discount_label == "Admin"
    assert ("Staff discounts cleared" in controller.view["message"]) == cleared


def test_admin_sale_preview_matches_replacing_a_staff_percentage(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.till.put_product(replace(controller.products["bread"], price=595, tax="none"))
    controller.tap("bread")
    controller.openDiscount()
    type_keys(controller, "10")
    controller.applyDiscount()
    controller.openDiscount()
    type_keys(controller, "10")
    controller.adminDiscount()
    enter(controller)
    assert controller.view["discount"]["preview"] == "$5.36 becomes $5.35"
    controller.applyDiscount()
    assert controller.view["total"] == "$5.35"
    assert controller.sale.discount == Discount("Admin", points=1000)


def test_resuming_after_staff_limit_drops_explains_why_discount_was_cleared(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.tap("bread")
    original = controller.view["total"]
    controller.openDiscount()
    controller.key("9")
    controller.applyDiscount()
    assert controller.view["total"] != original
    controller.holdCart()
    controller.till.set_staff_discount_limit(500)
    controller.resumeParked(controller.till.parked[0].id)
    assert controller.view["total"] == original
    assert controller.view["notice"]["lines"] == ["Staff discounts cleared because they exceed the limit."]


def test_staff_discount_shows_current_inline_and_dynamic_errors_and_reasons(screen) -> None:
    controller, view, _ = screen
    controller.start("Alex")
    controller.tap("bread")
    controller.typeQuantity(0)
    controller.openLineDiscount()
    controller.key("5")
    controller.applyDiscount()

    controller.typeQuantity(0)
    controller.openLineDiscount()
    QTest.qWait(30)
    shown = visible_texts(view)
    assert "Now 5% off \u00b7 Staff limit: 10% per item." in shown
    assert controller.view["discount"]["error"] == ""
    assert controller.view["discount"]["reason"] == ""
    assert "Enter a value" in shown
    assert "Remove the discount" in shown

    controller.key("0")
    QTest.qWait(30)
    assert controller.view["discount"]["error"] == ""
    assert controller.view["discount"]["reason"] == ""
    assert "Enter a value" in visible_texts(view)

    controller.key("back")
    type_keys(controller, "15")
    QTest.qWait(30)
    d = controller.view["discount"]
    assert "10%" in d["error"]
    assert d["reason"] == "Over limit"
    assert not d["preview"]
    shown = visible_texts(view)
    assert d["error"] in shown
    assert "Over limit" in shown
    assert "Enter a value" not in shown

    # Verify the inline error renders in bold red beside the keypad.
    items, error_item = [view.rootObject()], None
    while items:
        item = items.pop()
        if item.isVisible():
            items += item.childItems()
            if item.property("text") == d["error"]:
                error_item = item
                break
    assert error_item is not None
    assert error_item.property("color").name().lower() == "#a3261b"
    assert error_item.property("font").bold()

    # Combined line (5%) + sale (6%) exceeds the 10% staff limit.
    controller.closeDiscount()
    controller.openDiscount()
    controller.key("6")
    QTest.qWait(30)
    d = controller.view["discount"]
    assert "Combined discounts" in d["error"]
    assert d["reason"] == "Combined limit"
    shown = visible_texts(view)
    assert d["error"] in shown
    assert "Combined limit" in shown
    assert "Enter a value" not in shown

    # Admin-locked sale discount shows current, bold red error, Admin required reason, and hides Remove.
    controller.adminDiscount()
    enter(controller)
    controller.key("back")
    type_keys(controller, "20")
    controller.applyDiscount()
    controller.openDiscount()
    QTest.qWait(30)
    d = controller.view["discount"]
    assert d["error"] == "Ask the admin to change this discount."
    assert d["reason"] == "Admin required"
    assert not d["removable"]
    shown = visible_texts(view)
    assert f"Now {d['current']} \u00b7 Staff limit: 10% per item." in shown
    assert d["current"] == "$1.24 off"
    assert d["error"] in shown
    assert "Admin required" in shown
    assert "Remove the discount" not in shown


def test_staff_and_code_discount_mode_two_way_toggle(screen) -> None:
    controller, view, tap = screen
    controller.start("Alex")
    controller.tap("bread")
    controller.typeQuantity(0)
    controller.openLineDiscount()
    QTest.qWait(30)
    assert controller.view["discount"]["mode"] == "staff"
    assert controller.view["discount"]["line"]
    assert controller.view["discount"]["canUseStaff"]
    assert "Use code" in visible_texts(view)
    assert "Staff discount" not in visible_texts(view)

    controller.key("5")
    tap(528, 660)  # Use code
    assert controller.view["discount"]["mode"] == "code"
    assert controller.view["discount"]["line"]
    assert controller.view["discount"]["canUseStaff"]
    assert controller.view["entry"] == ""
    assert "Staff discount" in visible_texts(view)
    assert "Use code" not in visible_texts(view)

    type_keys(controller, "999")
    tap(528, 660)  # Staff discount
    assert controller.view["discount"]["mode"] == "staff"
    assert controller.view["discount"]["line"]
    assert controller.view["entry"] == ""
    assert "Use code" in visible_texts(view)
    assert "Staff discount" not in visible_texts(view)

    # Also works on sale discounts.
    controller.closeDiscount()
    controller.openDiscount()
    QTest.qWait(30)
    tap(528, 660)  # Use code
    assert controller.view["discount"]["mode"] == "code" and not controller.view["discount"]["line"]
    tap(528, 660)  # Staff discount
    assert controller.view["discount"]["mode"] == "staff" and not controller.view["discount"]["line"]

    # When staff limit is 0, code mode does not show Staff discount and discountStaff() is a no-op.
    controller.closeDiscount()
    controller.till.set_staff_discount_limit(0)
    controller.openDiscount()
    QTest.qWait(30)
    assert controller.view["discount"]["mode"] == "code"
    assert not controller.view["discount"]["canUseStaff"]
    assert "Staff discount" not in visible_texts(view)
    controller.discountStaff()
    assert controller.view["discount"]["mode"] == "code"


def test_staff_line_discount_preview_matches_admin_line_preview(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    admin(controller, "settings")
    controller.toggleTax()  # 10% tax added
    controller.go("sell")
    controller.tap("bread")  # $6.50 + $0.65 tax = $7.15
    controller.typeQuantity(0)
    controller.openLineDiscount()
    type_keys(controller, "10")
    staff_preview = controller.view["discount"]["preview"]
    assert "$6.50 becomes $5.85" in staff_preview
    assert "+ $0.59 tax ($6.44)" in staff_preview
    controller.adminDiscount()
    enter(controller)
    assert controller.view["discount"]["preview"] == staff_preview
    controller.closeDiscount()

    # With a sale discount active, staff line preview also includes the updated sale total and tax.
    controller.openDiscount()
    controller.key("4")
    controller.applyDiscount()
    controller.typeQuantity(0)
    controller.openLineDiscount()
    controller.key("5")
    combined_preview = controller.view["discount"]["preview"]
    assert "$6.50 becomes $6.18" in combined_preview
    assert "Sale total $6.86 becomes $6.53" in combined_preview
    assert "$0.59 tax in total" in combined_preview
    controller.applyDiscount()
    assert controller.view["total"] == "$6.53"


def test_hidden_product_cannot_be_added_from_a_stale_tile(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.till.put_product(replace(controller.products["bread"], hidden=True))
    assert "bread" not in {tile["key"] for tile in controller.view["tiles"]}
    controller.tap("bread")
    assert not controller.sale.lines and "not on sale" in controller.view["message"]


def test_picture_picker_paging_change_and_removal_on_a_new_product(screen, tmp_path, monkeypatch) -> None:
    controller, _, tap = screen
    monkeypatch.setattr("napos.ui.controller.picture_roots", lambda: [tmp_path])
    controller.start("Alex")
    admin(controller)
    controller.newProduct()
    for letter in "paper cup":
        controller.nameKey(letter)
    controller.nameOk()
    controller.key("2")
    controller.savePrice()
    key = controller.view["admin"]["key"]
    assert controller.products[key].name.casefold() == "paper cup"
    tap(712, 156)  # Add picture, on the same screen
    wait_idle(controller)
    assert controller.view["admin"]["pictures"]["choices"] == []

    image = QImage(800, 400, QImage.Format.Format_RGB32)
    image.fill(Qt.GlobalColor.red)
    for number in range(13):
        path = tmp_path / f"cup-{number:02}.png"
        assert image.save(str(path))
        os.utime(path, ns=(number * 10**9, number * 10**9))
    (tmp_path / "broken.png").write_bytes(b"broken fixture")
    tap(910, 704)  # Look again
    wait_idle(controller)
    picker = controller.view["admin"]["pictures"]
    assert picker["pages"] == 2 and picker["choices"][0]["name"] == "cup-12.png"
    tap(517, 706)  # Next page
    assert controller.view["admin"]["pictures"]["choices"][0]["name"] == "cup-00.png"
    tap(100, 195)  # tap the thumbnail to save
    saved = controller.products[key].picture
    resized = QImage.fromData(saved)
    assert (resized.width(), resized.height()) == (320, 160)
    assert not controller.view["admin"]["pictures"]["open"]

    image.fill(Qt.GlobalColor.blue)
    assert image.save(str(tmp_path / "newest.png"))
    os.utime(tmp_path / "newest.png", ns=(100 * 10**9, 100 * 10**9))  # newer than every cup, by the same clock
    tap(712, 156)  # Change picture
    wait_idle(controller)
    assert controller.view["admin"]["pictures"]["choices"][0]["name"] == "newest.png"
    QTest.qWait(100)  # a slow machine needs a moment to draw the thumbnails before one can be tapped
    tap(100, 195)
    assert controller.products[key].picture != saved

    controller.go("sell")
    controller._search_for("paper cup")
    controller.changed.emit()
    tiles = controller.view["tiles"]
    assert len(tiles) == 1 and tiles[0]["picture"].startswith("image://pictures/")
    assert tiles[0]["price"] == "$2.00"
    admin(controller)
    controller.pick(key)
    saved = controller.products[key].picture
    for _ in range(2):
        tap(930, 668)  # Remove picture, then Keep picture in the same place
    assert controller.products[key].picture == saved
    tap(930, 668)
    assert controller.products[key].picture == saved  # it asks first
    tap(648, 668)  # Remove the picture
    assert controller.products[key].picture == b""


def test_catalogue_picture_files_round_trip_and_stay_inside_the_csv_folder(screen, tmp_path) -> None:
    controller, _, _ = screen
    source = tmp_path / "source"
    source.mkdir()
    image = QImage(640, 480, QImage.Format.Format_RGB32)
    image.fill(Qt.GlobalColor.green)
    assert image.save(str(source / "cup.png"))
    assert image.save(str(tmp_path / "outside.png"))

    admin(controller, "import")
    path = source / "catalogue.csv"
    bad = "key,name,price,picture\ncup,Paper cup,2.00,../outside.png\n"
    assert preview_file(controller, path, bad)["errorCount"] == 1
    assert "cup" not in controller.products
    good = "key,name,price,picture\ncup,Paper cup,2.00,cup.png\n"
    assert preview_file(controller, path, good)["canCommit"]
    controller.importCommit()
    wait_idle(controller)
    assert controller.products["cup"].picture

    from napos.domain.catalog_csv import auto_map_headers, parse_csv_bytes, validate_import
    from napos.ui.importing import write_catalog_file
    from napos.ui.pictures import read_csv_picture

    exported = write_catalog_file(tmp_path, [controller.products["cup"]], {})
    parsed = parse_csv_bytes(exported.read_bytes())
    _, mapping = auto_map_headers(parsed.headers)
    reference = parsed.rows[0]["picture"]
    assert not Path(reference).is_absolute() and (exported.parent / reference).is_file()
    assert "cup.png" not in exported.read_text(encoding="utf-8")
    copied = validate_import(
        parsed, mapping, {}, (), picture_loader=lambda value: read_csv_picture(exported.parent, value)
    )
    assert copied.can_commit and QImage.fromData(copied.new_products[0].picture).width() == 320


@pytest.mark.parametrize(
    ("limit", "value", "message", "decoded"),
    [
        ("MAX_IMPORT_PICTURES", 2, "at most 2 different pictures", ["one.jpg", "two.jpg"]),
        ("MAX_IMPORT_PICTURE_BYTES", 14, "Pictures exceed", ["one.jpg", "two.jpg", "three.jpg", "four.jpg"]),  # per row
    ],
)
def test_import_preview_reuses_picture_loads_and_bounds_new_ones(
    screen, tmp_path, monkeypatch, limit, value, message, decoded
) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    admin(controller, "import")
    calls = []

    def read_picture(folder: Path, name: str) -> bytes:
        assert folder == tmp_path.resolve()
        calls.append(name)
        if name == "two.jpg":
            raise ValueError("Invalid test picture.")
        return b"test"

    monkeypatch.setattr(f"napos.ui.controller.{limit}", value)
    monkeypatch.setattr("napos.ui.controller.read_csv_picture", read_picture)
    names = ["one.jpg", "one.jpg", "two.jpg", "two.jpg", "three.jpg", "four.jpg", "one.jpg"]
    csv = "key,name,price,picture\n" + "".join(f"cup-{n},Cup {n},2.00,{name}\n" for n, name in enumerate(names))
    result = preview_file(controller, tmp_path / "catalogue.csv", csv)
    assert calls == decoded
    assert result["errorCount"] == 4
    assert result["newCount"] == 3
    errors = controller._importer.dry_run.errors
    assert [error.message for error in errors[:2]] == ["Invalid test picture."] * 2
    assert all(message in error.message and "Split the import" in error.message for error in errors[2:])


def test_encrypted_backup_contains_the_catalogue_picture(screen, tmp_path) -> None:
    from napos.data.database import backup, connect
    from napos.data.keys import create_key
    from napos.data.store import Store
    from napos.ui.pictures import read_picture

    image = QImage(500, 250, QImage.Format.Format_RGB32)
    image.fill(Qt.GlobalColor.yellow)
    source = tmp_path / "fixture.png"
    assert image.save(str(source))
    picture = read_picture(source)
    key = create_key(tmp_path / "till.key")
    store = Store(connect(tmp_path / "till.db", key))
    store.put_product(replace(screen[0].products["bread"], picture=picture))
    destination = tmp_path / "snapshot.db"
    backup(store.db, destination, key)
    store.db.close()

    assert picture not in destination.read_bytes()
    restored = Store(connect(destination, key))
    assert restored.products()[0].picture == picture
    restored.db.close()


def test_catalogue_picture_symlink_cannot_escape_the_csv_folder(screen, tmp_path) -> None:
    from napos.ui.pictures import read_csv_picture

    image = QImage(20, 20, QImage.Format.Format_RGB32)
    image.fill(Qt.GlobalColor.red)
    outside = tmp_path / "outside.png"
    assert image.save(str(outside))
    folder = tmp_path / "catalogue"
    folder.mkdir()
    try:
        (folder / "inside.png").symlink_to(outside)
    except OSError:
        pytest.skip("This account cannot create symlinks.")
    with pytest.raises(ValueError, match="outside the CSV folder"):
        read_csv_picture(folder, "inside.png")


def test_catalogue_picture_normalizes_windows_relative_paths(app, tmp_path) -> None:
    from napos.ui.pictures import read_csv_picture

    photos = tmp_path / "photos"
    photos.mkdir()
    image = QImage(20, 20, QImage.Format.Format_RGB32)
    image.fill(Qt.GlobalColor.blue)
    assert image.save(str(photos / "bread.jpg"))

    picture = read_csv_picture(tmp_path, r"photos\bread.jpg")
    assert picture
    assert QImage.fromData(picture).width() == 20


@pytest.mark.parametrize(
    "raw",
    [
        r"C:\photos\bread.jpg",
        r"C:photos\bread.jpg",
        r"\\server\share\bread.jpg",
        "/etc/passwd",
        r"..\outside.jpg",
        r"photos\..\outside.jpg",
    ],
)
def test_catalogue_picture_rejects_anchored_and_traversal_paths(app, tmp_path, raw: str) -> None:
    from napos.ui.pictures import read_csv_picture

    with pytest.raises(ValueError, match=r"^Use a relative picture file inside the CSV folder\.$"):
        read_csv_picture(tmp_path, raw)


def test_closing_the_view_stops_timers_and_unloads_qml(app) -> None:
    controller = Controller()
    view = make_view(controller)
    view.show()
    QTest.qWait(50)
    admin(controller)
    assert controller._idle.isActive()
    assert not view.source().isEmpty()
    view.close()
    assert not controller._idle.isActive()
    assert not controller._poll.isActive()
    assert view.source().isEmpty()


def test_codes_are_hidden_outside_elevated_settings(screen) -> None:
    controller, _, _ = screen
    assert controller.view["codes"] == []
    controller.start("Alex")
    assert controller.view["codes"] == []
    admin(controller, "admin")
    assert controller.view["codes"] == []
    controller.go("settings")
    assert controller.view["codes"] == [{"code": "555", "off": "10%"}]
    controller.go("sell")
    assert controller.view["codes"] == []


def test_discount_code_entry_is_masked_with_dots_on_sell_screen(screen) -> None:
    controller, view, _ = screen
    controller.start("Alex")
    controller.tap("bread")
    controller.openDiscount()
    controller.discountCode()
    QTest.qWait(50)
    assert controller.view["entry"] == ""
    assert controller.view["discount"]["dots"] == ""
    assert shown(view, "Apply") and not any(item.isEnabled() for item in shown(view, "Apply"))

    controller.key("5")
    controller.key("5")
    QTest.qWait(50)
    assert controller.view["entry"] == ""
    assert controller.view["discount"]["dots"] == "\u25cf \u25cf "
    assert shown(view, "Apply") and all(item.isEnabled() for item in shown(view, "Apply"))
    assert shown(view, "\u25cf \u25cf ")
    assert all(item.property("text") != "55" for item in shown(view, "55"))

    controller.key("5")
    controller.applyCode()
    assert controller.view["total"] == "$5.85"

    # Per-line code entry is also masked, while admin discount entry keeps view["entry"]
    controller.typeQuantity(0)
    controller.openLineDiscount()
    controller.key("5")
    assert controller.view["entry"] == "5"
    controller.discountCode()
    controller.key("5")
    controller.key("5")
    assert controller.view["entry"] == ""
    assert controller.view["discount"]["dots"] == "\u25cf \u25cf "
    controller.adminDiscount()
    enter(controller)
    controller.key("1")
    controller.key("0")
    assert controller.view["entry"] == "10"
    assert controller.view["discount"]["dots"] == ""


def _item_named(view, name: str):
    items = [view.rootObject()]
    while items:
        item = items.pop()
        if item.objectName() == name:
            return item
        items += item.childItems()
    return None


def test_admin_defaults_to_page_one_first_product_and_handles_empty_catalogue(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    admin(controller)
    view = controller.view["admin"]
    assert view["page"] == 0
    assert view["key"] == view["list"][0]["key"] == "bread"
    assert view["list"][0]["on"]

    from napos import demo
    from napos.services.till import open_demo

    controller.till.close()
    empty_till = open_demo([], demo.TAX, demo.METHODS, demo.people())
    try:
        empty_controller = Controller(empty_till)
        assert empty_controller.view["admin"] == {}
        empty_controller.start("Alex")
        admin(empty_controller)
        assert empty_controller.view["admin"]["list"] == []
        assert empty_controller.view["admin"]["key"] == ""
    finally:
        empty_till.close()


def test_admin_screen_layout_bounds_and_aligned_rows(screen) -> None:
    controller, view, _ = screen
    controller.start("Alex")
    admin(controller)
    controller.till.store.db.execute(
        "CREATE TRIGGER fail BEFORE UPDATE ON product BEGIN SELECT RAISE(ABORT, 'disk full'); END"
    )
    controller.toggleCounted()
    check_nothing_covered(view)

    product_list = _item_named(view, "adminProductList")
    error_banner = _item_named(view, "adminErrorBanner")
    pager = _item_named(view, "adminPager")
    assert product_list is not None and error_banner is not None and pager is not None

    list_top = product_list.mapToScene(QPoint(0, 0)).y()
    list_bottom = list_top + product_list.height()
    banner_top = error_banner.mapToScene(QPoint(0, 0)).y()
    banner_bottom = banner_top + error_banner.height()
    pager_top = pager.mapToScene(QPoint(0, 0)).y()
    pager_bottom = pager_top + pager.height()

    assert error_banner.isVisible()
    assert "The disk is full." in error_banner.property("text")
    assert list_bottom <= banner_top - 8
    assert banner_bottom <= pager_top - 8
    assert pager_bottom <= 760

    rows = [child for child in product_list.childItems() if child.height() > 0]
    assert len(rows) == ADMIN_ROWS
    assert all(row.height() == 54 for row in rows)

    pie_row = rows[1]
    labels = {child.objectName(): child for child in pie_row.childItems()}
    name_label = labels.get("btnLabel")
    price_label = labels.get("btnRightLabel")
    assert name_label is not None and price_label is not None
    assert name_label.property("text") == "Deep dish apple and blackcurrant family pie"
    assert price_label.property("text") == "$16.50"
    assert price_label.isVisible()
    assert name_label.x() + name_label.width() <= price_label.x()


def test_pay_screen_wraps_warning_and_hides_subviews_when_unsaved(screen) -> None:
    controller, view, _ = screen
    controller.start("Alex")
    controller.tap("coffee")
    controller.till.store.db.execute(
        "CREATE TRIGGER fail BEFORE INSERT ON sale BEGIN SELECT RAISE(ABORT, 'disk full'); END"
    )
    controller.go("pay")
    controller.quickCash(2000)
    controller.acceptCash()
    check_nothing_covered(view)

    banner = _item_named(view, "payMessageBanner")
    retry_btn = _item_named(view, "payRetryButton")
    cash_view = _item_named(view, "payCashView")
    others_view = _item_named(view, "payOthersView")
    card_view = _item_named(view, "payCardView")
    methods_view = _item_named(view, "payMethodsView")
    assert all(item is not None for item in (banner, retry_btn, cash_view, others_view, card_view, methods_view))

    assert banner.property("maximumLineCount") == 2
    assert banner.height() == 44
    assert banner.mapToScene(QPoint(0, 0)).y() + banner.height() <= cash_view.mapToScene(QPoint(0, 0)).y()
    assert retry_btn.isVisible()
    assert not cash_view.isVisible()
    assert not others_view.isVisible()
    assert not card_view.isVisible()
    assert not methods_view.isVisible()
    assert retry_btn.mapToScene(QPoint(0, 0)).y() + retry_btn.height() <= 760


def test_disabled_buttons_show_inline_reasons_without_overlap(screen) -> None:
    controller, view, _ = screen

    def visible_texts() -> set[str]:
        QTest.qWait(40)
        items = labels(view.rootObject())
        for i, (text, left, top, right, bottom) in enumerate(items):
            assert right <= 1024.5 and bottom <= 768.5, text
            for other, l2, t2, r2, b2 in items[i + 1 :]:
                assert min(right, r2) - max(left, l2) <= 1 or min(bottom, b2) - max(top, t2) <= 6, (text, other)
        return {text for text, *_ in items}

    controller.start("Alex")
    assert "Basket is empty" in visible_texts()

    controller.tap("cheese")
    assert "Finish entry first" in visible_texts()
    controller.cancelEntry()

    controller.tap("bread")
    assert "Basket is empty" not in visible_texts()
    controller.go("pay")
    assert "Enter cash amount" in visible_texts()

    admin(controller, "admin")
    texts = visible_texts()
    assert "Turn on in Settings" in texts

    controller.go("tax")
    controller.toggleTax()
    while len(controller.view["taxSettings"]["rates"]) < 5:
        controller.addRate()
        controller.key("5")
        controller.saveRate()
    assert "Limit of 5 rates" in visible_texts()

    controller.go("close")
    texts = visible_texts()
    assert "Type counted cash" in texts
    assert "Save a count first" in texts


def test_zero_price_disables_save_and_shows_inline_error(screen) -> None:
    controller, view, _ = screen
    controller.start("Alex")
    admin(controller, "admin")
    controller.pick("coffee")
    controller.editPrice()
    assert not controller.view["admin"]["canSavePrice"]
    assert controller.view["admin"]["priceHint"] == ""

    for bad in ("0", "0.00"):
        for ch in bad:
            controller.key(ch)
        assert not controller.view["admin"]["canSavePrice"]
        assert "more than $0.00" in controller.view["admin"]["priceHint"]
        QTest.qWait(30)
        assert shown(view, "Price must be more than $0.00.")
        controller.savePrice()
        assert "more than $0.00" in controller.view["message"]
        assert controller.products["coffee"].price == 275
        for _ in bad:
            controller.key("back")

    for ch in "3.50":
        controller.key(ch)
    assert controller.view["admin"]["canSavePrice"]
    assert controller.view["admin"]["priceHint"] == ""
    controller.savePrice()
    assert controller.products["coffee"].price == 350


def test_over_100_tax_rate_disables_save_and_shows_inline_error(screen) -> None:
    controller, view, _ = screen
    controller.start("Alex")
    admin(controller, "tax")
    controller.toggleTax()
    controller.editRate("standard")
    assert not controller.view["taxSettings"]["canSaveRate"]
    assert controller.view["taxSettings"]["rateHint"] == ""

    for ch in "150":
        controller.key(ch)
    assert not controller.view["taxSettings"]["canSaveRate"]
    assert "0 to 100" in controller.view["taxSettings"]["rateHint"]
    QTest.qWait(30)
    assert shown(view, "0 to 100")
    controller.saveRate()
    assert "0 to 100" in controller.view["message"]
    assert controller.view["taxSettings"]["editing"] == "Standard"

    for _ in range(3):
        controller.key("back")
    for ch in "7.25":
        controller.key(ch)
    assert controller.view["taxSettings"]["canSaveRate"]
    assert controller.view["taxSettings"]["rateHint"] == ""
    controller.saveRate()
    assert controller.view["taxSettings"]["rates"][0]["percent"] == "7.25%"


def test_voucher_count_is_readonly_without_press_highlight(screen) -> None:
    controller, view, _ = screen
    controller.start("Alex")
    controller.tap("bread")
    controller.go("pay")
    controller.paying.payOther("")
    controller.paying.voucherStep(1)
    assert controller.view["pay"]["other"]["count"] == 2
    QTest.qWait(40)

    # The count box, not the keypad's "2" key: same 104x72 size, but the
    # count box sits in the left column, left of the keypad.
    box = next(
        item
        for item in shown(view, "2")
        if item.property("text") == "2"
        and item.width() == 104
        and item.height() == 72
        and item.mapToScene(item.boundingRect().topLeft()).x() < 272
    )
    assert not any(child.metaObject().className() == "QQuickMouseArea" for child in box.childItems())
    before = box.property("color").name()
    center = box.mapToScene(box.boundingRect().center()).toPoint()
    QTest.mousePress(view, Qt.MouseButton.LeftButton, pos=center)
    QTest.qWait(20)
    during = box.property("color").name()
    QTest.mouseRelease(view, Qt.MouseButton.LeftButton, pos=center)
    assert before == during


def test_cart_tax_breakdown_shows_subtotal_and_accurate_tax_modes(screen) -> None:
    controller, view, _ = screen
    controller.start("Alex")
    admin(controller, "settings")
    controller.toggleTax()  # Standard 10%, tax added
    controller.go("sell")

    # Tax-added basket: $6.50 + $2.75 + $13.99 = $23.24 subtotal, +$2.33 tax -> $25.57 total
    for key in ("bread", "coffee", "candle"):
        controller.tap(key)
    v = controller.view
    assert v["subtotal"] == "$23.24"
    assert v["taxAdded"] == "$2.33"
    assert v["taxIncluded"] == "$0.00"
    assert v["taxText"] == "+$2.33 tax added"
    assert v["total"] == "$25.57"
    QTest.qWait(50)
    assert shown(view, "Subtotal") and shown(view, "+$2.33 tax added")

    # Switch to tax-included mode and add another item -> mixed basket
    admin(controller, "settings")
    controller.toggleTaxIncluded()
    controller.go("sell")
    controller.tap("tea")  # $9.99 with 10% included ($0.91 tax)
    v = controller.view
    assert v["subtotal"] == "$33.23"
    assert v["taxAdded"] == "$2.33"
    assert v["taxIncluded"] == "$0.91"
    assert v["taxText"] == "+$2.33 added \u00b7 $0.91 included"
    assert v["total"] == "$35.56"

    # Tax-included-only basket
    controller.clear()
    controller.clear()
    controller.tap("tea")
    v = controller.view
    assert v["subtotal"] == "$9.99"
    assert v["taxAdded"] == "$0.00"
    assert v["taxIncluded"] == "$0.91"
    assert v["taxText"] == "Includes $0.91 tax"
    assert v["total"] == "$9.99"


def test_clear_requires_two_taps_and_disarms_on_other_actions(screen) -> None:
    controller, view, _ = screen
    controller.start("Alex")
    controller.tap("bread")
    controller.tap("coffee")
    assert not controller.view["confirmClear"]

    # First tap arms Clear without emptying the basket
    controller.clear()
    assert controller.view["confirmClear"] and controller.view["count"] == 2
    QTest.qWait(50)
    assert shown(view, "Tap again to clear")

    # Tapping a product tile cancels armed state without clearing
    controller.tap("tea")
    assert not controller.view["confirmClear"] and controller.view["count"] == 3

    # Editing a line via step cancels armed state
    controller.clear()
    assert controller.view["confirmClear"]
    controller.step(0, 1)
    assert not controller.view["confirmClear"] and controller.view["count"] == 3

    # Opening quantity entry cancels armed state
    controller.clear()
    assert controller.view["confirmClear"]
    controller.typeQuantity(0)
    assert not controller.view["confirmClear"]
    controller.cancelEntry()

    # Removing a line cancels armed state and enables Undo
    controller.clear()
    assert controller.view["confirmClear"]
    controller.remove(2)
    assert not controller.view["confirmClear"] and controller.view["count"] == 2 and controller.view["canUndo"]

    # Tapping Undo cancels armed state and restores the removed line
    controller.clear()
    assert controller.view["confirmClear"]
    controller.undo()
    assert not controller.view["confirmClear"] and controller.view["count"] == 3

    # Tapping Pay cancels armed state and keeps the basket intact
    controller.clear()
    assert controller.view["confirmClear"]
    controller.go("pay")
    assert not controller.view["confirmClear"] and controller.view["screen"] == "pay" and controller.view["count"] == 3
    controller.go("sell")

    # Two consecutive taps on Clear empties the basket and enables Undo
    controller.clear()
    assert controller.view["confirmClear"] and controller.view["count"] == 3
    controller.clear()
    assert not controller.view["confirmClear"] and controller.view["count"] == 0 and controller.view["canUndo"]
    controller.undo()
    assert not controller.view["confirmClear"] and controller.view["count"] == 3


def test_agent_access_turns_off_and_the_till_closes_while_the_exchange_is_busy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    till = demo_till()
    till.agent_dir = tmp_path / "exchange"
    controller = Controller(till)
    closed: list[bool] = []
    try:
        controller.start("Alex")
        admin(controller, "agent")
        controller.toggleAgent()
        assert controller.view["agent"]["enabled"]
        monkeypatch.setattr(controller, "_close_devices", lambda: closed.append(True))
        monkeypatch.setattr(agent_service, "LOCK_WAIT", 0.2)
        taken, release = Event(), Event()

        def hold() -> None:
            with Exchange(till.agent_dir).locked():
                taken.set()
                release.wait(5)

        holder = Thread(target=hold)
        holder.start()
        try:
            assert taken.wait(10)
            controller.toggleAgent()
            assert not controller.view["agent"]["enabled"]
            assert controller.view["message"] == "Agent access is off. Cleanup is pending."
            assert controller.view["messageGood"] and not controller.view["agentError"]
            controller.toggleAgent()  # the button still answers
            assert controller.view["message"] == "Could not change agent access: The exchange is busy. Try again."
            controller.pollAgent()
            assert not controller.view["agentError"]
            controller.close()
            assert closed == [True]
            assert (till.agent_dir / CATALOG).exists()  # it gave up, rather than waiting for the holder
        finally:
            release.set()
            holder.join()
        controller.pollAgent()
        assert not (till.agent_dir / CATALOG).exists()
    finally:
        controller.close()
        till.close()


def test_a_refund_is_saved_as_reviewed_or_not_at_all(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    sell(controller, "bread", "bread")
    controller.newSale()
    admin(controller, "refund")
    controller.refundOpen(1)
    controller.refundStep(0, 1)
    controller.refundReason("Changed their mind")
    controller.refundReview()
    reviewed = controller.view["refund"]["gives"]
    controller.refundReason("Something else")  # not while it is being reviewed
    assert controller.view["refund"]["reason"] == "Changed their mind"

    # Both loaves come back some other way while this one is being looked at.
    store = controller.till.store
    store.save_refund("elsewhere", 1, "Sam", "returned", store.quotes(1, [2000])[0])
    controller.refundConfirm()
    assert store.db.execute("SELECT count(*) FROM refund").fetchone()[0] == 1
    assert "look at the refund again" in controller.view["message"] and reviewed
    assert controller.view["refund"]["mode"] == "sale" and controller.view["refund"]["rows"][0]["back"] == "0"

    controller.refundBack()
    controller.go("sell")
    controller.start("Alex")
    sell(controller, "bread")
    controller.newSale()
    admin(controller, "refund")
    controller.refundOpen(2)
    controller.refundStep(0, 1)
    controller.refundReason("Changed their mind")
    controller.refundReview()
    controller.refundConfirm()
    assert controller.view["refund"]["mode"] == "done"
    controller.refundReason("Something else")  # nor once it is saved
    assert controller._desk.reason == "Changed their mind"


@pytest.mark.parametrize(
    ("kind", "typed", "one", "two"), [("percent", "50", "$3.25", "$6.50"), ("amount", "8", "$0.00", "$5.00")]
)
def test_more_with_an_admin_line_discount_needs_the_admin_again(screen, kind, typed, one, two) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.tap("bread")
    line_discount(controller, 0, kind, typed)
    assert controller.view["total"] == one
    controller.step(0, 1)
    assert controller.view["lock"]["title"] == "Admin passcode"
    controller.lockCancel()
    controller.typeQuantity(0)
    controller.key("2")
    controller.acceptEntry()
    assert controller.view["lock"] and controller.view["total"] == one
    enter(controller)
    assert controller.view["total"] == two and controller.sale.lines[0].discount_label == "Admin"
    controller.step(0, -1)  # fewer needs nobody
    assert not controller.view["lock"] and controller.view["total"] == one


@pytest.mark.parametrize("by", ["removed", "replaced by the admin"])
@pytest.mark.parametrize("kind", ["percent", "amount"])
def test_undo_does_not_bring_back_an_admin_line_discount(screen, kind, by) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.tap("bread")
    line_discount(controller, 0, kind, "5")
    controller.typeQuantity(0)
    controller.openLineDiscount()
    if by == "removed":
        controller.adminDiscount()
        enter(controller)
        controller.removeDiscount()
    else:
        controller.adminDiscount()
        enter(controller)
        type_keys(controller, "1")
        controller.applyDiscount()
    after = controller.view["total"]
    assert not controller.view["canUndo"]
    controller.undo()
    assert controller.view["total"] == after


def test_a_piece_is_sold_and_refunded_in_whole_numbers(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.tap("bread")
    controller.typeQuantity(0)
    type_keys(controller, "1.5")
    assert controller.view["entry"] == "15"
    # Defensive guardrail if a fractional entry is ever evaluated directly.
    controller._entry = "1.5"
    assert not controller.view["weigh"]["valid"] and "whole" in controller.view["weigh"]["blocked"]
    controller.acceptEntry()
    assert controller.sale.lines[0].quantity == 1000
    controller.cancelEntry()
    with pytest.raises(ValueError, match="whole"):
        controller.sale.set_quantity(0, 1500)
    with pytest.raises(ValueError, match="whole"):
        controller.sale.add(controller.products["bread"], 500)
    sell(controller, "bread")
    controller.newSale()
    admin(controller, "refund")
    controller.refundOpen(1)
    controller.refundType(0)
    type_keys(controller, "0.5")
    assert controller.view["entry"] == "05"
    # Defensive guardrail in RefundDesk.typed() if fractional entry is ever submitted directly.
    controller._entry = "0.5"
    controller.refundTyped()
    assert "whole number" in controller.view["message"]
    assert controller.view["refund"]["rows"][0]["back"] == "0"
    store = controller.till.store
    with pytest.raises(ValueError, match="whole"):
        store.save_refund("part", 1, "Alex", "returned", store.quotes(1, [500])[0])


def test_a_part_piece_sold_before_can_still_all_come_back(screen) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.tap("bread")
    controller.sale.lines[0].quantity = 1500  # as the till once allowed
    controller.sale.lines[0].recompute_discount()
    controller.go("pay")
    controller.quickCash(0)
    controller.acceptCash()
    controller.newSale()
    admin(controller, "refund")
    controller.refundOpen(1)
    controller.refundAll(True)
    controller.refundStep(0, -1)
    assert controller.view["refund"]["rows"][0]["back"] == "1"
    controller.refundType(0)
    type_keys(controller, "1.5")
    controller.refundTyped()
    controller.refundReason("Changed their mind")
    controller.refundReview()
    controller.refundConfirm()
    assert controller.view["refund"]["mode"] == "done"


@pytest.mark.parametrize(("held", "less", "more"), [(1500, 1000, 2000), (2500, 2000, 3000)])
def test_stepping_a_part_piece_goes_to_whole_pieces(screen, held, less, more) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    for by, expected in ((-1, less), (1, more)):
        controller.tap("bread") if not controller.sale.lines else None
        controller.sale.lines[0].quantity = held  # as the till once allowed
        controller.sale.lines[0].recompute_discount()
        controller.step(0, by)
        assert controller.sale.lines[0].quantity == expected


def part_piece_under_review(controller: Controller) -> None:
    """One and a half loaves were sold; all of it is being reviewed when one loaf comes back some other way."""
    controller.start("Alex")
    controller.tap("bread")
    controller.sale.lines[0].quantity = 1500  # as the till once allowed
    controller.sale.lines[0].recompute_discount()
    controller.go("pay")
    controller.quickCash(0)
    controller.acceptCash()
    controller.newSale()
    admin(controller, "refund")
    controller.refundOpen(1)
    controller.refundAll(True)
    controller.refundReason("Changed their mind")


def test_a_part_piece_changed_after_review_is_shown_again(screen) -> None:
    controller, _, _ = screen
    part_piece_under_review(controller)
    controller.refundReview()
    store = controller.till.store
    store.save_refund("elsewhere", 1, "Sam", "returned", store.quotes(1, [1000])[0])
    controller.refundConfirm()
    assert "look at the refund again" in controller.view["message"]
    assert controller.view["refund"]["mode"] == "sale"
    assert controller.view["refund"]["rows"][0]["back"] == "0.5"
    controller.refundReview()
    controller.refundConfirm()
    assert controller.view["refund"]["mode"] == "done"


@pytest.mark.parametrize("by", ["review", "cash instead", "choice"])
def test_a_sale_that_changed_is_read_again_when_the_review_is_drawn(screen, by) -> None:
    controller, _, _ = screen
    part_piece_under_review(controller)
    if by != "review":
        controller.refundReview()
    store = controller.till.store
    store.save_refund("elsewhere", 1, "Sam", "returned", store.quotes(1, [1000])[0])
    {"review": controller.refundReview, "cash instead": controller.refundCashInstead,
     "choice": lambda: controller.refundChoose(0)}[by]()  # fmt: skip
    assert "look at the refund again" in controller.view["message"]
    assert controller.view["refund"]["mode"] == "sale"
    assert "1 already back" in controller.view["refund"]["rows"][0]["sold"]
    assert controller.view["refund"]["rows"][0]["back"] == "0.5"


def _invented_discount_controller(staff_limit: int = 1000) -> Controller:
    """Build a controller with invented catalog and credentials for discount guard tests."""
    people = [
        Person("Morgan", admin=False),
        Person("Jordan", admin=True, passcode=hash_passcode("4829")),
    ]
    products = [Product("mug", "Ceramic Mug", 2000, "Home", tax="none")]
    till = open_demo(products, TaxSettings(), [], people)
    till.set_staff_discount_limit(staff_limit)
    till.put_code("808", Discount(CODE + "808", points=1500))
    return Controller(till)


@pytest.mark.parametrize("target", ["basket", "line_percent", "line_override"])
@pytest.mark.parametrize("zero_limit", [False, True])
def test_clerk_cannot_remove_admin_discount_in_code_mode(app, target: str, zero_limit: bool) -> None:
    controller = _invented_discount_controller(staff_limit=0 if zero_limit else 1000)
    try:
        controller.start("Morgan")
        controller.tap("mug")

        if target == "basket":
            controller.openDiscount()
            controller.adminDiscount()
            enter(controller, "4829")
            type_keys(controller, "50")
            controller.applyDiscount()
        else:
            controller.typeQuantity(0)
            controller.openLineDiscount()
            controller.adminDiscount()
            enter(controller, "4829")
            controller.discountKind("percent" if target == "line_percent" else "override")
            type_keys(controller, "25" if target == "line_percent" else "12")
            controller.applyDiscount()

        expected_discount = controller.sale.discount
        expected_line = replace(controller.sale.lines[0])
        expected_total = controller.view["total"]

        if target == "basket":
            controller.openDiscount()
        else:
            controller.typeQuantity(0)
            controller.openLineDiscount()

        if not zero_limit:
            assert controller.view["discount"]["mode"] == "staff"
            assert controller.view["discount"]["removable"] is False
            controller.removeDiscount()
            assert controller.view["message"] == "Ask the admin to change this discount."
            assert controller.sale.discount == expected_discount
            assert controller.sale.lines[0] == expected_line
            assert controller.view["total"] == expected_total
            controller.discountCode()

        assert controller.view["discount"]["mode"] == "code"
        assert controller.view["discount"]["removable"] is False
        controller.removeDiscount()
        assert controller.view["message"] == "Ask the admin to change this discount."
        assert controller.sale.discount == expected_discount
        assert controller.sale.lines[0] == expected_line
        assert controller.view["total"] == expected_total

        controller.adminDiscount()
        enter(controller, "4829")
        assert controller.view["discount"]["mode"] == "admin"
        assert controller.view["discount"]["removable"] is True
        controller.removeDiscount()
        assert controller.sale.discount is None
        assert controller.sale.lines[0].discount_kind == ""
        assert controller.view["total"] == "$20.00"
    finally:
        controller.close()


@pytest.mark.parametrize("source", ["staff", "code"])
@pytest.mark.parametrize("target", ["basket", "line"])
@pytest.mark.parametrize("remove_mode", ["staff", "code"])
def test_clerk_can_remove_staff_and_code_discounts_in_staff_and_code_modes(
    app, source: str, target: str, remove_mode: str
) -> None:
    controller = _invented_discount_controller(staff_limit=1000)
    try:
        controller.start("Morgan")
        controller.tap("mug")

        if target == "basket":
            controller.openDiscount()
        else:
            controller.typeQuantity(0)
            controller.openLineDiscount()

        if source == "staff":
            type_keys(controller, "10")
            controller.applyDiscount()
        else:
            give_code(controller, "808")

        assert controller.view["total"] != "$20.00"

        if target == "basket":
            controller.openDiscount()
        else:
            controller.typeQuantity(0)
            controller.openLineDiscount()

        if remove_mode == "code":
            controller.discountCode()

        assert controller.view["discount"]["mode"] == remove_mode
        assert controller.view["discount"]["removable"] is True
        controller.removeDiscount()
        assert controller.sale.discount is None
        assert controller.sale.lines[0].discount_kind == ""
        assert controller.view["total"] == "$20.00"
    finally:
        controller.close()


@pytest.mark.parametrize("place", ["sale", "line"])
@pytest.mark.parametrize("kind", ["percent", "amount"])
def test_a_code_does_not_replace_what_the_admin_allowed(screen, kind, place) -> None:
    controller, _, _ = screen
    controller.start("Alex")
    controller.tap("bread")

    def open_panel() -> None:
        if place == "sale":
            controller.openDiscount()
        else:
            controller.typeQuantity(0)
            controller.openLineDiscount()

    open_panel()
    controller.adminDiscount()
    enter(controller)
    if place == "sale":
        controller.discountByAmount(kind == "amount")
    else:
        controller.discountKind(kind)
    type_keys(controller, "5")
    controller.applyDiscount()
    total = controller.view["total"]

    open_panel()
    give_code(controller, "555")

    assert controller.view["message"] == "Ask the admin to change this discount."
    assert controller.view["total"] == total
    assert controller.view["discount"]["removable"] is False


def test_refund_from_start_screen_records_approver_as_clerk(app) -> None:
    till = open_demo(
        demo.PRODUCTS,
        demo.TAX,
        demo.METHODS,
        [Person("Morgan"), Person("Jordan", admin=True, passcode=hash_passcode("1234"))],
    )
    try:
        controller = Controller(till)
        controller.start("Morgan")
        sell(controller, "bread", new_sale=True)
        controller.go("start")
        admin(controller, "refund")
        controller.refundOpen(1)
        controller.refundAll(True)
        controller.refundReason("Changed their mind")
        controller.refundReview()
        controller.refundConfirm()
        assert controller.view["refund"]["mode"] == "done"
        assert till.store.db.execute("SELECT clerk, money_paid FROM refund").fetchall() == [("Jordan", 650)]
        returned_entries = [entry for entry in ReportStore(till.store).entries(Reach()) if entry.quantity < 0]
        assert [(entry.clerk, -entry.total) for entry in returned_entries] == [("Jordan", 650)]
    finally:
        till.store.db.close()


def test_refund_from_sell_screen_records_signed_in_clerk(app) -> None:
    till = open_demo(
        demo.PRODUCTS,
        demo.TAX,
        demo.METHODS,
        [Person("Morgan"), Person("Jordan", admin=True, passcode=hash_passcode("1234"))],
    )
    try:
        controller = Controller(till)
        controller.start("Morgan")
        sell(controller, "bread", new_sale=True)
        admin(controller, "refund")
        controller.refundOpen(1)
        controller.refundAll(True)
        controller.refundReason("Changed their mind")
        controller.refundReview()
        controller.refundConfirm()
        assert controller.view["refund"]["mode"] == "done"
        assert till.store.db.execute("SELECT clerk, money_paid FROM refund").fetchall() == [("Morgan", 650)]
        returned_entries = [entry for entry in ReportStore(till.store).entries(Reach()) if entry.quantity < 0]
        assert [(entry.clerk, -entry.total) for entry in returned_entries] == [("Morgan", 650)]
    finally:
        till.store.db.close()


@pytest.mark.parametrize(("price", "rounding", "cash"), [(2003, "$0.02", "$20.05"), (2002, "-$0.02", "$20.00")])
def test_a_refund_receipt_shows_what_the_coins_added_or_took_off(app, price: int, rounding: str, cash: str) -> None:
    people = [Person("Alex"), Person("Jordan", admin=True, passcode=hash_passcode("1234"))]
    till = open_demo([Product("mug", "Ceramic Mug", price, "Home", tax="none")], TaxSettings(), [], people)
    till.set_shop_profile(replace(till.shop_profile, cash_step=5))
    controller = Controller(till)
    try:
        controller.start("Alex")
        sell(controller, "mug", new_sale=True)
        admin(controller, "refund")
        controller.refundOpen(1)
        controller.refundAll(True)
        controller.refundReason("Changed their mind")
        controller.refundReview()
        controller.refundConfirm()
        receipt = controller._refund_receipt_for_saved(till.refund_receipt(1))
        assert f"Cash rounding  {rounding}" in receipt
        assert f"Cash  {cash}" in receipt
    finally:
        controller.close()


def test_a_refund_receipt_counts_a_voucher_for_what_it_settled(app) -> None:
    people = [Person("Alex"), Person("Jordan", admin=True, passcode=hash_passcode("1234"))]
    mug = Product("mug", "Ceramic Mug", 700, "Home", tax="none")
    till = open_demo([mug], TaxSettings(), list(demo.METHODS), people)
    till.set_eligible(["mug"], "Voucher", True)
    till.set_shop_profile(replace(till.shop_profile, cash_step=1))
    controller = Controller(till)
    try:
        controller.start("Alex")
        controller.newSale()
        controller.tap("mug")
        controller.go("pay")
        controller.sale.pay_cash(203)
        controller.sale.pay_other("Voucher", 500, admin=True)
        controller._finish_or_stay(0)
        admin(controller, "refund")
        controller.refundOpen(1)
        controller.refundAll(True)
        controller.refundReason("Changed their mind")
        controller.refundReview()
        controller.refundConfirm()
        receipt = controller._refund_receipt_for_saved(till.refund_receipt(1))
        assert not any(line.startswith("Cash rounding") for line in receipt)
        assert "Cash  $2.03" in receipt
        assert "Face value $5.00" in receipt
        assert any(line.endswith("$4.97") for line in receipt)
    finally:
        controller.close()


def test_import_refresh_reloads_usb_roots_and_missing_file_shows_friendly_error(
    screen, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from napos.ui import importing as ui_importing

    controller, _, _ = screen
    home = tmp_path / "home"
    usb = tmp_path / "usb"
    home.mkdir()
    mounted: list[tuple[str, Path]] = []
    monkeypatch.setattr(ui_importing, "_usb_roots", lambda: list(mounted))

    controller.set_import_folder(home)
    admin(controller, "import")
    assert [r["label"] for r in controller.view["importing"]["roots"]] == ["Home"]

    # Plug in a USB stick and add a CSV file, then tap Refresh.
    usb.mkdir()
    mounted.append(("USB: STICK", usb))
    added_csv = home / "fresh.csv"
    added_csv.write_text("name,price\nTea,3.00\n", encoding="utf-8")

    controller.importRefresh()
    imp = controller.view["importing"]
    assert [r["label"] for r in imp["roots"]] == ["Home", "USB: STICK"]
    assert any(entry["name"] == "fresh.csv" for entry in imp["entries"])

    # Selecting a deleted CSV file must report a friendly message without raw OS text.
    added_csv.unlink()
    controller.importSelectFile(str(added_csv))
    wait_idle(controller)
    imp = controller.view["importing"]
    assert imp["step"] == "files"
    assert "fresh.csv" in imp["error"]
    assert "Errno" not in imp["error"]
    assert "No such file or directory" not in imp["error"]


def test_import_step2_gates_preview_until_required_fields_mapped(screen, tmp_path: Path) -> None:
    controller, _, _ = screen
    csv_path = tmp_path / "unmapped.csv"
    csv_path.write_text("item_name,mystery_col\nCoffee,3.50\n", encoding="utf-8")
    controller.set_import_folder(tmp_path)
    admin(controller, "import")

    controller.importSelectFile(str(csv_path))
    wait_idle(controller)
    imp = controller.view["importing"]
    assert imp["step"] == "mapping"
    assert imp["canPreview"] is False
    assert "Price (required)" in imp["missingRequiredText"]

    controller.importRunPreview()
    wait_idle(controller)
    assert controller.view["importing"]["step"] == "mapping"

    # Map name and price via cycling until canPreview becomes True.
    for field, target in (("name", "item_name"), ("price", "mystery_col")):
        while next(r["column"] for r in controller.view["importing"]["mapRows"] if r["field"] == field) != target:
            controller.importCycleColumn(field)
    assert controller.view["importing"]["canPreview"] is True

    controller.importRunPreview()
    wait_idle(controller)
    assert controller.view["importing"]["step"] == "preview"


def test_import_step3_empty_filter_state_export_folder_and_mapping_safe_reload(
    screen, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from napos.ui import importing as ui_importing

    monkeypatch.setattr(ui_importing, "_usb_roots", list)
    controller, view, _ = screen
    csv_path = tmp_path / "supplier.csv"
    csv_path.write_text("prod_title,prod_price\nMatcha,-2.00\n", encoding="utf-8")
    controller.set_import_folder(tmp_path)
    admin(controller, "import")

    controller.importSelectFile(str(csv_path))
    wait_idle(controller)
    for field, target in (("name", "prod_title"), ("price", "prod_price")):
        while next(r["column"] for r in controller.view["importing"]["mapRows"] if r["field"] == field) != target:
            controller.importCycleColumn(field)

    controller.importRunPreview()
    wait_idle(controller)
    imp = controller.view["importing"]
    assert imp["step"] == "preview"
    assert imp["errorCount"] == 1

    # Export errors and verify notice includes both filename and destination folder label.
    controller.importExportErrors()
    wait_idle(controller)
    imp = controller.view["importing"]
    assert "napos-import-errors.csv" in imp["notice"]
    assert "Home" in imp["notice"]

    # Fix the CSV externally and tap Reload CSV; custom mappings must survive.
    csv_path.write_text("prod_title,prod_price\nMatcha,4.50\n", encoding="utf-8")
    controller.importReloadFile()
    wait_idle(controller)
    imp = controller.view["importing"]
    assert imp["step"] == "preview"
    assert imp["errorCount"] == 0
    assert imp["newCount"] == 1
    assert imp["canCommit"] is True
    assert controller._importer.mapping["name"] == "prod_title"
    assert controller._importer.mapping["price"] == "prod_price"

    # Switch to Errors (0) filter and verify empty-state message renders visibly.
    controller.importSetFilter("errors")
    QTest.qWait(30)
    assert controller.view["importing"]["previewRows"] == []

    def has_visible_text(item, needle: str) -> bool:
        text = item.property("text")
        if item.isVisible() and isinstance(text, str) and needle in text:
            return True
        return any(has_visible_text(child, needle) for child in item.childItems())

    assert has_visible_text(view.rootObject(), "No errors found in this CSV.")


def test_reload_does_not_commit_old_preview_or_silently_drop_keys(screen, tmp_path: Path) -> None:
    controller, _, _ = screen
    path = tmp_path / "reload.csv"
    path.write_text("key,name,price\nnew-item,Example,2.00\n")
    controller.set_import_folder(tmp_path)
    admin(controller, "import")
    controller.importSelectFile(str(path))
    wait_idle(controller)
    controller.importRunPreview()
    wait_idle(controller)
    assert controller.view["importing"]["canCommit"]
    path.unlink()
    controller.importReloadFile()
    wait_idle(controller)
    controller.importCommit()
    assert "new-item" not in controller.till.products
    assert not controller.view["importing"]["canCommit"]
    path.write_text("other,name,price\nnew-item,Example,2.00\n")
    controller.importReloadFile()
    wait_idle(controller)
    assert controller.view["importing"]["step"] == "mapping"
    assert not controller.view["importing"]["canCommit"]


def test_receipt_font_fits_both_paper_previews(screen) -> None:
    from PySide6.QtQuick import QQuickItem

    controller, view, _ = screen

    def check_paper(name: str) -> None:
        QTest.qWait(50)
        paper = view.rootObject().findChild(QQuickItem, name)
        assert paper is not None and paper.isVisible()
        font = paper.property("font")
        # The Windows font database may not mark Consolas as fixed pitch.
        # Exercise the actual resolved glyphs, including any Qt substitution.
        metrics = QFontMetrics(font)
        widths = {metrics.horizontalAdvance(char * 48) for char in "iW1.0 $"}
        assert len(widths) == 1 and 0 < max(widths) <= paper.width()

    controller.start("Alex")
    controller.tap("bread")
    controller.go("pay")
    controller.quickCash(0)
    controller.acceptCash()
    receipt = int(controller.view["saved"]["receipt"])
    controller.newSale()
    admin(controller, "refund")
    controller.refundOpen(receipt)
    controller.refundViewReceipt()
    check_paper("modalReceiptPaper")
    controller.closeReceiptPreview()
    admin(controller, "shop")
    check_paper("shopReceiptPaper")
