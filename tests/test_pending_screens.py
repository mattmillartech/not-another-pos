"""The till stops while a sale is being paid: what the clerk finds when it starts again."""

import os
from dataclasses import replace
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_BACKEND", "software")

from PySide6.QtCore import QPoint, Qt, qInstallMessageHandler
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest

from napos import demo
from napos.services.access import hash_passcode
from napos.services.till import Till, open_trial
from napos.ui.controller import Controller
from napos.ui.window import make_view

MESSAGES: list[str] = []


def fail(till: Till, table: str, event: str = "INSERT") -> None:
    till.store.db.execute(
        f"CREATE TRIGGER fail_{table} BEFORE {event} ON {table} BEGIN SELECT RAISE(ABORT, 'disk full'); END"
    )


def mend(till: Till, table: str) -> None:
    till.store.db.execute(f"DROP TRIGGER fail_{table}")


class Shop:
    """A trial till that can stop at any moment. Alex's passcode is 2468 and the admin's 1234."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.open()
        people = self.till.people
        self.till.keep(
            [
                replace(people["Alex"], passcode=hash_passcode("2468")),
                replace(people[demo.ADMIN], passcode=hash_passcode("1234")),
            ]
        )

    def open(self) -> Controller:
        self.till = open_trial(self.folder, demo.PRODUCTS, demo.TAX, demo.METHODS, lambda _: None, demo.people())
        self.controller = Controller(self.till)
        return self.controller

    def crash(self) -> Controller:
        self.till.store.db.close()
        return self.open()

    def enter(self, code: str) -> None:
        for digit in code:
            self.controller.lockKey(digit)
        self.controller.lockOk()

    def alex(self) -> Controller:
        self.controller.start("Alex")
        self.enter("2468")
        return self.controller

    def count(self, table: str) -> int:
        return int(self.till.store.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0])


@pytest.fixture
def shop(tmp_path: Path):
    shop = Shop(tmp_path)
    yield shop
    shop.till.store.db.close()


def cash(controller: Controller, cents: int) -> None:
    controller.quickCash(cents)
    controller.acceptCash()


def test_a_part_payment_comes_back_for_its_clerk_alone(shop: Shop) -> None:
    controller = shop.alex()
    controller.tap("bread")
    controller.go("pay")
    cash(controller, 500)

    controller = shop.crash()
    view = controller.view
    assert view["screen"] == "start" and view["unfinished"]["clerk"] == "Alex"
    assert view["unfinished"]["text"] == "$5.00 taken of $6.50" and view["count"] == 0
    controller.start("Sam")
    assert controller.view["screen"] == "start" and "unfinished" in controller.view["message"]
    controller.start("Alex")
    assert controller.view["lock"]["title"] == "Alex's passcode"
    shop.enter("9999")
    assert controller.view["screen"] == "start" and controller.view["count"] == 0
    controller.lockCancel()
    shop.alex()
    pay = controller.view["pay"]
    assert (controller.view["screen"], pay["paidTotal"], pay["remainingDue"]) == ("pay", "$5.00", "$1.50")
    assert "till stopped" in pay["lockReason"]
    cash(controller, 200)
    assert controller.view["saved"]["change"] == "$0.50"
    assert shop.till.products["bread"].stock == 7000
    controller = shop.crash()
    assert controller.view["unfinished"] == {} and shop.till.store.sale_count() == 1


def test_the_admin_can_clear_an_abandoned_part_payment(shop: Shop) -> None:
    controller = shop.alex()
    controller.tap("bread")
    controller.go("pay")
    cash(controller, 500)
    controller = shop.crash()

    controller.go("admin")  # never locked out
    shop.enter("1234")
    assert controller.view["screen"] == "admin"
    controller.go("sell")
    assert controller.view["screen"] == "start"

    controller.settleUnfinished()
    assert controller.view["lock"]["title"] == "Admin passcode"
    shop.enter("0000")
    assert controller.view["screen"] == "start"
    shop.enter("1234")
    assert controller.view["screen"] == "pay" and controller._clerk == ""
    assert controller.view["pay"]["canAdmin"]
    controller.go("admin")
    shop.enter("1234")
    assert controller.view["screen"] == "admin"
    controller.go("sell")
    assert controller.view["screen"] == "pay"

    controller.startReverse()
    controller.confirmReverse()
    shop.enter("1234")
    assert controller.view["screen"] == "start" and not controller.sale.frozen
    row = shop.till.store.db.execute("SELECT clerk, amount, authorised_by FROM payment_reversal").fetchall()
    assert row == [("Admin", 500, "Admin")] and shop.count("pending_checkout") == 0
    controller.start("Sam")
    assert controller.view["screen"] == "sell" and controller.view["count"] == 1
    controller.clear()
    assert shop.crash().view["unfinished"] == {}


def test_a_paid_cash_sale_that_did_not_save_is_saved_once_after_a_restart(shop: Shop) -> None:
    controller = shop.alex()
    controller.tap("bread")
    fail(shop.till, "sale")
    controller.go("pay")
    cash(controller, 1000)
    assert controller.view["pay"]["unsaved"] and "Do not close" not in controller.view["pay"]["lockReason"]

    controller = shop.crash()
    shop.alex()
    pay = controller.view["pay"]
    assert pay["unsaved"] and pay["change"] == "$3.50" and "change was given" in pay["lockReason"]
    assert not pay["canReverse"]
    cash(controller, 1000)  # nothing more can be taken
    controller.newSale()
    controller.saveAgain()
    assert controller.view["pay"]["unsaved"] and shop.count("payment") == 0
    mend(shop.till, "sale")
    controller.saveAgain()
    controller.saveAgain()
    assert controller.view["saved"]["change"] == "$3.50"
    assert (shop.count("sale"), shop.count("payment"), shop.count("pending_checkout")) == (1, 1, 0)
    assert shop.till.products["bread"].stock == 7000
    controller.newSale()
    assert controller.view["screen"] == "sell" and controller._unsaved is None


def test_the_clerk_is_told_when_a_paid_sale_could_not_even_be_kept(shop: Shop) -> None:
    controller = shop.alex()
    controller.tap("bread")
    fail(shop.till, "sale")
    fail(shop.till, "pending_checkout")
    controller.go("pay")
    cash(controller, 0)
    assert "Do not close the till" in controller.view["pay"]["lockReason"]
    mend(shop.till, "pending_checkout")
    controller.saveAgain()
    assert "Do not close" not in controller.view["pay"]["lockReason"] and shop.count("pending_checkout") == 1


def test_a_pending_card_is_settled_after_a_restart_and_never_lost(shop: Shop) -> None:
    controller = shop.alex()
    controller.tap("bread")
    controller.go("pay")
    cash(controller, 150)
    controller.payMode("card")
    controller = shop.crash()
    assert "$5.00 Debit not settled" in controller.view["unfinished"]["text"]
    controller.go("admin")
    shop.enter("1234")
    assert controller.view["screen"] == "admin"
    controller.go("start")
    shop.alex()
    assert controller.view["pay"]["mode"] == "card" and controller.view["pay"]["pending"] == "$5.00"
    controller.cardResult("unsure")
    controller.go("sell")
    assert controller.view["screen"] == "pay"

    # Approved, but nothing can be written: it is on screen, and still pending in the database.
    fail(shop.till, "sale")
    fail(shop.till, "pending_checkout")
    controller.cardResult("approved")
    assert controller.view["pay"]["unsaved"] and shop.count("pending_checkout") == 1
    mend(shop.till, "pending_checkout")
    controller = shop.crash()
    shop.alex()
    controller.cardResult("approved")  # the sale fails, and this time the approval is kept
    controller = shop.crash()
    mend(shop.till, "sale")
    shop.alex()
    assert controller.view["pay"]["unsaved"] and not controller.view["pay"]["hasPending"]
    controller.cardResult("declined")  # there is no card question left to answer
    controller.saveAgain()
    rows = shop.till.store.db.execute("SELECT method, applied FROM payment ORDER BY position").fetchall()
    assert rows == [("Cash", 150), ("Debit", 500)] and shop.count("sale") == 1


def test_an_approved_part_payment_by_card_needs_a_reversal(shop: Shop) -> None:
    controller = shop.alex()
    controller.tap("bread")
    controller.go("pay")
    controller.payMode("others")
    controller.key("2")
    controller.stageCard("Debit")
    controller.startCard()
    controller.cardResult("approved")
    controller = shop.crash()
    shop.alex()
    assert controller.view["pay"]["paidTotal"] == "$2.00" and not controller.view["pay"]["hasPending"]
    controller.startReverse()
    controller.confirmReverse()
    assert not controller.view["lock"]  # not voided on the terminal yet
    controller.toggleVoided(0)
    controller.confirmReverse()
    shop.enter("1234")
    assert controller.view["screen"] == "sell" and shop.count("payment_reversal") == 1
    assert shop.count("pending_checkout") == 0


def test_a_payment_that_cannot_be_kept_is_not_taken(shop: Shop) -> None:
    controller = shop.alex()
    controller.tap("bread")
    controller.go("pay")
    fail(shop.till, "pending_checkout")
    controller.payMode("card")
    assert controller.sale.pending is None and "not started" in controller.view["message"]
    cash(controller, 100)
    assert controller.sale.payments == [] and "Hand it back" in controller.view["message"]
    controller.payMode("voucher")
    controller.acceptVouchers()
    assert controller.sale.payments == [] and "Hand them back" in controller.view["message"]
    mend(shop.till, "pending_checkout")
    controller.payMode("card")
    fail(shop.till, "pending_checkout", "DELETE")
    controller.cardResult("declined")
    assert controller.sale.pending and "stays pending" in controller.view["message"]
    mend(shop.till, "pending_checkout")
    controller.cardResult("declined")
    assert not controller.sale.frozen and shop.count("pending_checkout") == 0
    controller.go("sell")
    controller.tap("coffee")  # the basket can change again
    controller.go("pay")
    cash(controller, 0)
    assert controller.view["screen"] == "saved"


def test_a_declined_card_after_a_restart_unlocks_the_basket(shop: Shop) -> None:
    controller = shop.alex()
    controller.tap("bread")
    controller.go("pay")
    controller.payMode("card")
    controller = shop.crash()
    shop.alex()
    controller.cardResult("declined")
    controller.go("sell")
    controller.tap("coffee")
    controller.go("pay")
    cash(controller, 0)
    assert controller.view["saved"]["total"] == "$9.25"


def test_a_total_that_changed_is_said_and_only_a_reversal_goes_on(shop: Shop) -> None:
    controller = shop.alex()
    controller.tap("bread")
    controller.go("pay")
    controller.payMode("card")
    shop.till.store.db.execute("UPDATE pending_checkout SET total = 700")
    controller = shop.crash()
    shop.alex()
    reason = controller.view["pay"]["lockReason"]
    assert "adds up to $6.50 now, but it was $7.00" in reason
    controller.cardResult("approved")
    pay = controller.view["pay"]
    assert controller.view["screen"] == "pay" and not pay["unsaved"] and shop.count("sale") == 0
    controller.saveAgain()
    cash(controller, 0)
    assert shop.count("sale") == 0 and controller.sale.paid == 650
    controller = shop.crash()
    shop.alex()
    assert "$7.00" in controller.view["pay"]["lockReason"] and controller.view["pay"]["canReverse"]
    controller.startReverse()
    controller.toggleVoided(0)
    controller.confirmReverse()
    shop.enter("1234")
    assert controller.view["screen"] == "sell" and shop.count("pending_checkout") == 0
    controller.go("pay")
    cash(controller, 0)
    assert controller.view["saved"]["total"] == "$6.50"


def test_vouchers_that_now_cover_too_much_say_so_with_the_same_total(shop: Shop) -> None:
    controller = shop.alex()
    controller.tap("bread")
    controller.tap("coffee")
    controller.go("pay")
    controller.payMode("voucher")
    controller.acceptVouchers()
    assert controller.sale.paid == 500
    shop.till.store.db.execute("UPDATE pending_payment SET applied = applied + 151")
    controller = shop.crash()
    shop.alex()
    reason = controller.view["pay"]["lockReason"]
    assert "Town voucher payment covers more" in reason and "Reverse payment" in reason and "adds up" not in reason
    cash(controller, 0)
    assert shop.count("sale") == 0 and controller.view["pay"]["canReverse"]


def test_a_resumed_basket_being_paid_comes_back_once(shop: Shop) -> None:
    controller = shop.alex()
    controller.tap("bread")
    controller.holdCart()
    controller.tap("coffee")
    controller.holdCart()
    controller.resumeParked(1)
    controller.go("pay")
    cash(controller, 100)
    controller = shop.crash()
    assert [cart.id for cart in shop.till.parked] == [2]  # the other is in the unfinished checkout
    shop.alex()
    cash(controller, 0)
    controller.newSale()
    assert shop.count("parked_cart") == 1 and shop.count("sale") == 1
    assert shop.crash() and [(cart.id, cart.resumed) for cart in shop.till.parked] == [(2, False)]


def test_a_resumed_basket_whose_payments_are_reversed_can_be_held_again(shop: Shop) -> None:
    controller = shop.alex()
    controller.tap("bread")
    controller.holdCart()
    controller.resumeParked(1)
    controller.go("pay")
    cash(controller, 100)
    controller = shop.crash()
    shop.alex()
    controller.startReverse()
    controller.confirmReverse()
    shop.enter("1234")
    controller.holdCart()
    assert [(cart.id, cart.resumed) for cart in shop.till.parked] == [(1, False)] and shop.count("parked_cart") == 1


def test_a_custom_amount_and_the_last_of_the_stock_come_back(shop: Shop) -> None:
    shop.till.set_custom_passcode(False)
    controller = shop.alex()
    controller.tap("bread")
    controller.typeQuantity(0)
    controller.key("9")
    controller.acceptEntry()
    controller.answer(True)  # one more than there is
    controller.openCustomAmount()
    controller.key("4")
    controller.acceptCustomAmount()
    controller.go("pay")
    cash(controller, 500)
    controller = shop.crash()
    shop.alex()
    assert controller.view["total"] == "$62.50" and shop.till.products["bread"].stock == 8000
    cash(controller, 0)
    lines = shop.till.store.db.execute("SELECT product_key, name FROM sale_line ORDER BY position").fetchall()
    assert lines == [("bread", "Bread loaf"), ("", "Custom amount")]
    assert shop.till.products["bread"].stock == -1000


def test_cancelling_a_locked_admin_screen_goes_back_to_the_payment(shop: Shop) -> None:
    controller = shop.alex()
    controller.tap("bread")
    controller.go("pay")
    cash(controller, 100)
    controller.go("admin")
    shop.enter("1234")
    controller.idle()
    controller.lockCancel()
    assert controller.view["screen"] == "pay"


# ----- on the real screens -----


def labels(item, found=None) -> list:
    """Every visible text on screen, as (text, left, top, right, bottom) of its painted part."""
    found = [] if found is None else found
    if not item.isVisible():
        return found
    text = item.property("text")
    if item.property("contentWidth") is not None and text and item.property("truncated") is not None:
        painted = item.mapRectToScene(item.boundingRect())
        found.append(
            (text, painted.left(), painted.top(), painted.right(), painted.bottom(), item.property("truncated"))
        )
    for child in item.childItems():
        labels(child, found)
    return found


def check(view) -> str:
    QTest.qWait(60)
    shown = labels(view.rootObject())
    for i, (text, left, top, right, bottom, cut) in enumerate(shown):
        assert right <= 1024.5 and bottom <= 768.5 and not cut, text
        for other, l2, t2, r2, b2, _ in shown[i + 1 :]:
            assert min(right, r2) - max(left, l2) <= 1 or min(bottom, b2) - max(top, t2) <= 6, (text, other)
    return "\n".join(row[0] for row in shown)


def test_the_unfinished_checkout_by_touch(shop: Shop) -> None:
    MESSAGES.clear()
    qInstallMessageHandler(lambda kind, context, text: MESSAGES.append(text))
    app = QGuiApplication.instance() or QGuiApplication([])
    controller = shop.alex()
    controller.tap("juice")
    controller.tap("pie")
    controller.go("pay")
    controller.payMode("voucher")
    controller.acceptVouchers()
    for _ in range(5):
        cash(controller, 100)
    controller.payMode("others")
    controller.key("1")
    controller.stageCard("Debit")
    controller.startCard()
    shop.till.store.db.execute("UPDATE pending_checkout SET total = total + 100000")
    controller = shop.crash()
    view = make_view(controller)
    view.show()

    def tap(x: int, y: int) -> None:
        QTest.mouseClick(view, Qt.MouseButton.LeftButton, pos=QPoint(x, y))
        QTest.qWait(30)

    assert "Unfinished checkout by Alex" in check(view)
    tap(512, 374)  # the second clerk, who is off
    assert controller.view["screen"] == "start" and not controller.view["lock"]
    tap(792, 108)  # Admin settles it
    shop.enter("1234")
    assert "It cannot be finished." in check(view)
    tap(104, 434)  # Approved
    assert controller.sale.pending is None and controller.sale.payments[-1].method == "Debit"
    assert "Reverse payment" in check(view)
    tap(956, 28)  # Admin
    assert controller.view["lock"]["title"] == "Admin passcode"
    controller.lockCancel()
    view.close()
    assert app and not [m for m in MESSAGES if ".qml" in m]
