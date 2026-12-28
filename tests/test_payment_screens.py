"""Credit, invoices and the owner's own ways of paying, worked through the real screens, off screen."""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_BACKEND", "software")

from PySide6.QtCore import QPoint, Qt, qInstallMessageHandler
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest
from trial import wait_for_passcode

from napos import demo
from napos.devices import CashDrawerSimulator, ReceiptPrinterSimulator
from napos.domain.methods import OtherMethod
from napos.domain.sale import Product
from napos.services.till import open_trial
from napos.ui.controller import Controller, demo_till
from napos.ui.window import make_view

MESSAGES: list[str] = []
OTHERS, DEBIT, VOUCHERS, CREDIT, INVOICE = (120, 724), (72, 390), (208, 390), (72, 506), (208, 506)
START, TAKE_ONCE, APPROVED, RECORD = (330, 724), (300, 580), (100, 440), (400, 724)


@pytest.fixture(scope="module")
def app() -> QGuiApplication:
    qInstallMessageHandler(lambda kind, context, text: MESSAGES.append(text))
    return QGuiApplication.instance() or QGuiApplication([])


class Shop:
    """The till's window, worked by touch and, for typing, by the slots that the keys call."""

    def __init__(self, controller: Controller) -> None:
        MESSAGES.clear()
        self.app = controller
        self.view = make_view(controller)
        self.view.show()
        QTest.qWait(50)

    def tap(self, at: tuple[int, int]) -> None:
        QTest.qWait(30)  # let what was just changed be laid out
        QTest.mouseClick(self.view, Qt.MouseButton.LeftButton, pos=QPoint(*at))
        QTest.qWait(30)

    def twice(self, at: tuple[int, int]) -> None:
        self.tap(at)
        self.tap(at)

    def write(self, text: str) -> None:
        for letter in text:
            self.app.nameKey(letter)
        self.app.nameOk()

    def press(self, text: str) -> None:
        for pressed in text:
            self.app.key(pressed)

    def enter(self, code: str = "1234") -> None:
        for digit in code:
            self.app.lockKey(digit)
        self.app.lockOk()
        wait_for_passcode(self.app)

    def admin(self, screen: str) -> dict:
        self.app.go(screen)
        if self.app.view["lock"]:
            self.enter()
        QTest.qWait(30)
        return self.app.view.get(screen, {})

    def pay(self, *keys: str) -> dict:
        for key in keys:
            self.app.tap(key)
        self.app.go("pay")
        self.tap(OTHERS)
        return self.see()

    def see(self) -> dict:
        QTest.qWait(30)
        return self.app.view["pay"]

    def rows(self, sql: str) -> list[tuple]:
        return self.app.till.store.db.execute(sql).fetchall()

    def close(self) -> None:
        self.view.close()
        errors = [m for m in MESSAGES if ".qml" in m]
        assert not errors, errors


@pytest.fixture
def shop(app: QGuiApplication) -> Iterator[Shop]:
    drawer = CashDrawerSimulator()
    shop = Shop(Controller(demo_till(drawer), printer=ReceiptPrinterSimulator()))
    shop.drawer = drawer  # type: ignore[attr-defined]
    shop.app.start("Alex")
    yield shop
    shop.close()


@pytest.fixture
def trial(app: QGuiApplication, tmp_path: Path) -> Iterator[Callable[[], Shop]]:
    """A trial as its owner gets it, opened again after each stop."""
    opened: list[Shop] = []

    def open_it() -> Shop:
        if opened:
            opened[-1].close()
            opened[-1].app.till.close()
        till = open_trial(tmp_path, demo.PRODUCTS, demo.TAX, demo.people())
        if till.needs_setup:
            till.complete_setup("1234")
        opened.append(Shop(Controller(till)))
        opened[-1].app.start("Alex")
        return opened[-1]

    yield open_it
    opened[-1].close()
    opened[-1].app.till.close()


# ----- credit -----


def test_credit_is_an_exception_that_is_asked_about_every_time(shop: Shop) -> None:
    shop.pay("bread", "coffee")
    shop.tap(CREDIT)
    assert shop.see()["stagedCard"] == "Credit" and not shop.app.sale.frozen
    shop.twice(START)  # the second tap falls on No, another way
    assert shop.see()["mode"] == "others" and not shop.app.sale.frozen
    shop.app.takeException()  # nothing is being asked
    assert not shop.app.sale.frozen
    shop.press("5")
    shop.tap(CREDIT)
    shop.tap(START)
    assert shop.see()["mode"] == "exception"
    shop.twice(TAKE_ONCE)
    pay = shop.see()
    assert (pay["mode"], pay["pendingMethod"], pay["pending"]) == ("card", "Credit", "$5.00")
    shop.tap(APPROVED)
    assert shop.see()["payments"] == [{"method": "Credit", "amount": "$5.00"}]

    shop.app.startReverse()  # voided on the terminal first, as a debit charge is
    assert "Void $5.00" in shop.see()["reversal"]["rows"][0]["todo"] and not shop.see()["reversal"]["ready"]
    shop.app.toggleVoided(0)
    shop.app.confirmReverse()
    shop.enter()
    assert shop.rows("SELECT method, amount FROM payment_reversal") == [("Credit", 500)]

    shop.pay()
    shop.tap(CREDIT)
    shop.tap(START)
    shop.tap(TAKE_ONCE)
    shop.app.cardResult("declined")
    assert not shop.app.sale.frozen
    shop.pay()
    shop.tap(DEBIT)
    shop.tap(START)
    assert shop.see()["pendingMethod"] == "Debit"  # which is never asked about
    shop.tap(APPROVED)
    assert shop.app.view["screen"] == "saved"


# ----- invoices -----


def test_a_part_goes_on_an_invoice_and_it_is_paid_in_cash_later(shop: Shop) -> None:
    app = shop.app
    shop.pay("pie", "tea")  # $26.49
    shop.press("20")
    shop.twice(INVOICE)
    pay = shop.see()
    assert pay["mode"] == "invoice" and pay["invoice"]["amount"] == "$20.00" and pay["invoice"]["remaining"] == "$6.49"
    shop.tap(RECORD)
    assert not app.sale.frozen  # there is no customer yet
    shop.tap((200, 344))
    assert app.view["naming"]["title"] == "Who is the invoice for?" and not app.view["naming"]["admin"]
    app.nameOk()
    assert app.view["naming"]["message"] == "Type a name."
    shop.write("maple hall")
    app.invoiceTypeNote()
    shop.write("po 7")
    shop.twice(RECORD)
    pay = shop.see()
    assert (pay["mode"], pay["hasInvoice"], pay["remainingDue"]) == ("cash", True, "$6.49")
    app.payInvoice()
    assert "an invoice already" in app.view["message"]
    app.quickCash(0)
    app.acceptCash()
    QTest.qWait(30)
    assert app.view["saved"]["invoice"] == "$20.00 on an invoice to Maple hall, not paid yet"
    assert "Invoice to Maple hall, not paid yet  $20.00" in app._last_receipt
    app.newSale()

    invoices = shop.admin("invoices")
    assert (invoices["tabs"], invoices["totalOwed"]) == (["Unpaid (1)", "Paid (0)"], "$20.00")
    shop.press("1")
    close = shop.admin("close")
    shop.press("1")
    app.saveCount()
    before = close["expected"]
    app.go("invoices")
    shop.tap((300, 206))
    shop.twice((820, 648))  # Mark as paid
    assert app.view["invoices"]["mode"] == "pay" and not app.view["invoices"]["ready"]
    shop.tap((220, 724))
    assert not app.view["lock"]
    shop.tap((720, 160))  # Cash
    pulses = shop.drawer.pulses  # type: ignore[attr-defined]
    shop.tap((220, 724))
    assert app.view["lock"]["message"] == "$20.00 paid by Maple hall"
    shop.enter()
    assert "Put $20.00 in the drawer" in app.view["invoices"]["done"]["do"]
    assert shop.drawer.pulses == pulses + 1  # type: ignore[attr-defined]
    shop.tap((512, 596))
    assert app.view["invoices"]["tabs"] == ["Unpaid (0)", "Paid (1)"]
    close = shop.admin("close")
    cents = [round(float(text.replace("$", "").replace(",", "")) * 100) for text in (before, close["expected"])]
    assert cents[1] - cents[0] == 2000 and close["stale"] and close["invoiceCash"] == "$20.00"
    app.go("reports")
    app.reportGroup("method")
    app.reportShow()
    QTest.qWait(30)
    lines = {line["label"]: line["amount"] for line in app.view["reports"]["lines"]}
    assert lines["Invoice money, cash"] == "$20.00" and not app.view["reports"]["problem"]

    app.go("invoices")
    app.invoicesShow(False)
    app.invoiceLook(1)
    shop.tap((820, 648))  # This was not paid
    app.invoiceReason("Wrong invoice")
    QTest.qWait(30)
    app.invoiceConfirm()
    shop.enter("9999")
    assert app.view["lock"]["message"] == "Wrong passcode."
    shop.enter()
    assert "Take $20.00 out of the drawer" in app.view["invoices"]["done"]["do"]


def test_an_invoice_for_a_saved_customer_survives_a_restart(trial: Callable[[], Shop]) -> None:
    shop = trial()
    shop.pay("tea")
    shop.tap(INVOICE)
    shop.app.invoiceTypeCustomer()
    shop.write("ash")
    shop.tap(RECORD)
    shop.app.newSale()
    shop.pay("pie")
    shop.press("5")
    shop.tap(INVOICE)
    shop.tap((150, 448))  # the first saved customer
    assert shop.see()["invoice"]["customer"] == "Ash"
    shop.tap(RECORD)

    shop = trial()
    assert shop.app.view["pay"]["payments"] == [{"method": "Invoice", "amount": "$5.00"}]
    shop.app.startReverse()
    assert "no invoice to Ash" in shop.see()["reversal"]["rows"][0]["todo"]
    shop.app.cancelReverse()
    shop.app.quickCash(0)
    shop.app.acceptCash()
    assert shop.rows("SELECT sale_id, customer, amount FROM invoice") == [(1, "Ash", 999), (2, "Ash", 500)]


# ----- the owner's own -----


def test_the_owner_adds_a_voucher_marks_goods_and_takes_and_refunds_it(trial: Callable[[], Shop]) -> None:
    shop = trial()
    app = shop.app
    pay = shop.pay("bread")
    assert pay["othersText"] == "None set up"
    shop.tap(VOUCHERS)
    assert shop.see()["mode"] == "others"
    app.payMode("cash")
    app.go("sell")
    shop.admin("settings")
    shop.tap((740, 28))  # Other payment methods
    assert app.view["screen"] == "methods" and app.view["methods"]["rows"] == []
    shop.tap((770, 728))  # New way of paying
    app.nameOk()
    assert app.view["naming"]["message"]
    shop.write("cheque")
    assert "the till uses itself" in app.view["naming"]["message"]
    for _ in "cheque":
        app.nameBack()
    shop.write("harbour token")
    assert app.view["methods"]["one"]["active"] is False
    shop.tap((650, 158))  # Vouchers of one value
    shop.press("2")
    shop.tap((690, 500))
    shop.tap((770, 226))  # only for marked products
    app.methodToggle("change")
    assert "Change would be cash" in app.view["message"]
    app.methodToggle("active")  # blocked until at least one product is marked
    assert "Mark products" in app.view["message"] and app.view["methods"]["one"]["active"] is False
    app.methodOpenMarking()
    app.methodToggleProduct("jam")
    app.methodCloseMarking()
    app.methodToggle("active")
    method = next(iter(app.till.others.values()))
    assert (method.face, method.restricted, method.same_form, method.change, method.active) == (
        200,
        True,
        True,
        False,
        True,
    )

    app.go("admin")
    app.pick("bread")
    QTest.qWait(30)
    assert app.view["admin"]["marksText"] == "Harbour token: no"
    shop.tap((648, 343))  # and the button itself changes it
    assert app.products["bread"].eligible == {method.key}

    app.go("sell")
    shop.pay("soap")
    shop.tap(VOUCHERS)
    other = shop.see()["other"]
    assert (other["eligible"], other["applied"], other["ready"]) == ("$6.50", "$2.00", True)
    for _ in range(3):
        shop.tap((250, 328))  # +
    other = shop.see()["other"]
    assert (other["count"], other["applied"], other["unused"], other["remaining"]) == (4, "$6.50", "$1.50", "$5.99")
    shop.twice(START)
    assert app.sale.due == 599
    shop.admin("methods")  # changed while a sale is part paid
    app.methodPick(method.key)
    app.methodRename()
    for _ in range(40):
        app.nameBack()
    shop.write("pier token")
    app.methodToggle("active")

    shop = trial()  # and the till stops
    app = shop.app
    pay = shop.see()
    assert pay["payments"] == [{"method": "Pier token", "amount": "$6.50"}] and pay["othersText"] == "None set up"
    app.quickCash(0)
    app.acceptCash()
    app.newSale()
    shop.admin("refund")
    app.refundOpen(1)
    app.refundAll(True)
    gives = app.view["refund"]["gives"]
    assert gives[-1] == {"label": "4 \u00d7 Pier token", "amount": "$8.00"}
    app.refundReason("Changed their mind")
    app.refundReview()
    app.refundConfirm()
    shop.admin("reports")
    app.reportTab("vouchers")
    app.reportShow()
    QTest.qWait(30)
    assert app.view["reports"]["total"]["cells"][1] == "0"


def test_change_for_a_certificate_opens_the_drawer_and_is_in_the_count(shop: Shop) -> None:
    app = shop.app
    app.till.put_method(OtherMethod("gift", "Gift certificate", same_form=True, change=True))
    app.sale.methods = app.till.methods
    expected = shop.admin("close")["expected"]
    app.go("sell")
    pay = shop.pay("pie")
    assert pay["othersText"] == "2 more ways"
    shop.press("20")  # typed before the method was picked
    shop.twice(VOUCHERS)  # opens the list; the second tap falls on Gift certificate or beside it
    app.payOther("gift")
    other = shop.see()["other"]
    assert (other["typed"], other["change"], other["remaining"]) == ("$20.00", "$3.50", "$0.00")
    shop.tap(START)
    assert app.view["saved"]["change"] == "$3.50" and shop.drawer.pulses == 1  # type: ignore[attr-defined]
    app.newSale()
    close = shop.admin("close")
    assert float(expected[1:]) - float(close["expected"][1:]) == pytest.approx(3.5)
    assert {"method": "Gift certificate", "sales": "$20.00", "refunds": "$0.00"} in close["byMethod"]


def test_a_method_with_no_change_takes_no_more_than_is_due(shop: Shop) -> None:
    app = shop.app
    app.till.put_method(OtherMethod("link", "Pay link"))
    app.sale.methods = app.till.methods
    shop.pay("coffee")
    app.payOther("link")
    assert shop.see()["other"]["applied"] == "$2.75"  # all that is due, with nothing typed
    shop.press("3")
    other = shop.see()["other"]
    assert not other["ready"] and other["problem"] == "It gives no change, so take $2.75 at most."
    shop.tap(START)
    assert not app.sale.frozen
    app.key("back")
    shop.press("1")
    shop.tap(START)
    assert app.sale.due == 175 and shop.see()["mode"] == "cash"


def test_a_held_basket_goes_by_the_methods_of_now(shop: Shop) -> None:
    app = shop.app
    app.tap("bread")
    app.holdCart()
    shop.admin("methods")
    app.methodPick("Voucher")
    app.methodToggle("restricted")
    app.methodTypeFace()
    shop.press("3")
    app.methodSaveFace()
    app.go("sell")
    app.resumeParked(1)
    if app.view["notice"]:
        app.answerNotice(True)
    shop.pay("soap")
    shop.tap(VOUCHERS)
    other = shop.see()["other"]
    assert (other["value"], other["eligible"], other["restricted"]) == ("$3.00", "$12.49", False)


def test_as_many_methods_as_there_can_be_fit_every_screen(shop: Shop) -> None:
    app = shop.app
    for number in range(7):
        rules = {"restricted": number % 2 == 0, "same_form": True}
        app.till.put_method(OtherMethod(f"m{number}", f"Market programme no. {number}", **rules))
    app.sale.methods = app.till.methods
    pay = shop.pay("pie")
    assert len(pay["others"]) == 8 and pay["othersText"] == "8 more ways"
    shop.tap(VOUCHERS)
    assert shop.see()["mode"] == "pick"
    shop.tap((460, 604))  # the last of them
    assert shop.app.view["pay"]["other"]["name"] == "Market programme no. 6"
    assert shop.see()["other"]["problem"] == "Nothing on this sale is marked for it."
    for number in range(1, 7, 2):
        app.payOther(f"m{number}")
        shop.press("1")
        app.acceptOther()
    app.payMode("others")
    app.payInvoice()
    app.invoiceTypeCustomer()
    shop.write("ash")
    app.acceptInvoice()
    app.newSale()
    shop.admin("admin")
    app.pick("pie")
    app.openMarks()
    QTest.qWait(30)
    marks = app.view["admin"]["marks"]
    assert app.view["admin"]["marking"] and len(marks) == 5
    app.markProduct("m0")
    app.pick("soap")  # goes on to the next product
    app.markProduct("m2")
    app.closeMarks()
    assert (app.products["pie"].eligible, app.products["soap"].eligible) == ({"m0"}, {"m2"})
    assert app.view["admin"]["marksText"] == "Vouchers: 1 of 5"
    app.go("methods")
    QTest.qWait(30)
    app.methodAdd()
    shop.write("ninth")
    app.methodToggle("active")
    assert "At most 8" in app.view["message"]
    app.go("close")
    QTest.qWait(30)
    assert len(app.view["close"]["byMethod"]) == 5
    app.go("reports")
    app.reportShow()
    QTest.qWait(30)


def test_these_screens_need_the_admin(shop: Shop) -> None:
    app = shop.app
    for screen in ("invoices", "methods"):
        app.go(screen)
        assert app.view["screen"] == "sell" and app.view["lock"]["title"] == "Admin passcode"
        app.lockCancel()
    app.methodAdd()
    app.methodToggle("active")
    app.invoicePay()
    app.openMarks()
    assert not app.view["naming"] and app.till.others["Voucher"].active
    shop.admin("methods")
    app.methodAdd()
    app.idle()
    assert not app.view["naming"] and app.view["lock"]


def test_bulk_marking_syncs_open_cart_and_voucher_can_less_guard(shop: Shop) -> None:
    app = shop.app
    # Add an unmarked Gifts item to an open unpaid sale cart.
    app.tap("soap")
    shop.admin("methods")
    app.methodPick("Voucher")
    app.methodOpenMarking()
    assert app.view["methods"]["marking"] is True
    app.methodToggleCategory("Gifts")
    app.methodCloseMarking()
    assert "Voucher" in app.products["soap"].eligible
    assert "Voucher" in app.sale.lines[0].product.eligible  # synced immediately into open sale

    # Checkout reflects the newly marked product right away, and voucher decrement is guarded at count 1.
    app.go("pay")
    app.payOther("Voucher")
    other = shop.see()["other"]
    assert (other["count"], other["canLess"], other["canMore"], other["eligible"]) == (1, False, True, "$5.99")
    shop.tap((64, 328))  # minus button is disabled at count 1
    assert shop.see()["other"]["count"] == 1 and shop.see()["other"]["canLess"] is False
    shop.tap((250, 328))  # + increments to 2
    other = shop.see()["other"]
    assert (other["count"], other["canLess"]) == (2, True)
    shop.tap((64, 328))  # minus is now enabled and decrements back to 1
    other = shop.see()["other"]
    assert (other["count"], other["canLess"]) == (1, False)


def test_rounded_voucher_settlement_previews_zero_remaining(shop: Shop) -> None:
    app = shop.app
    app.till.put_method(OtherMethod("market", "Market voucher", 500, change=True))
    app.till.put_method(OtherMethod("gift", "Gift certificate", change=True))
    app.sale.methods = app.till.methods
    assert app.sale.cash_step == 5

    # $3.02 sale with 5-cent cash rounding and a $5.00 change-giving voucher or amount
    app.sale.add(Product("bun", "Cinnamon bun", 302, "Food"))
    app.go("pay")
    app.payOther("market")
    other = shop.see()["other"]
    assert (other["applied"], other["change"], other["remaining"], other["ready"]) == ("$3.00", "$2.00", "$0.00", True)

    app.payOther("gift")
    shop.press("5")
    other = shop.see()["other"]
    assert (other["applied"], other["change"], other["remaining"], other["ready"]) == ("$3.00", "$2.00", "$0.00", True)

    app.payOther("market")
    app.acceptOther()
    assert app.view["screen"] == "saved"
    assert app.view["saved"]["change"] == "$2.00"
    assert app.sale.due == 0
    assert app.sale.rounding == -2

    # Positive cash rounding ($3.03 sale -> $1.95 change, $3.05 applied) also previews $0.00 remaining
    app.newSale()
    app.sale.add(Product("scone", "Cheese scone", 303, "Food"))
    app.go("pay")
    app.payOther("market")
    other = shop.see()["other"]
    assert (other["applied"], other["change"], other["remaining"], other["ready"]) == ("$3.05", "$1.95", "$0.00", True)
    app.acceptOther()
    assert app.view["screen"] == "saved"
    assert app.sale.due == 0
    assert app.sale.rounding == 2


def test_other_payment_remaining_preview_for_partial_no_change_and_invalid_offers(shop: Shop) -> None:
    app = shop.app
    app.till.put_method(OtherMethod("small", "Small voucher", 200, change=True))
    app.till.put_method(OtherMethod("nochange", "Fixed voucher", 200, change=False))
    app.till.put_method(OtherMethod("gift", "Gift certificate", change=True))
    app.till.put_method(OtherMethod("link", "Pay link", change=False))
    app.sale.methods = app.till.methods
    assert app.sale.cash_step == 5

    app.sale.add(Product("bun", "Cinnamon bun", 302, "Food"))
    app.go("pay")

    # Partial payment with change-giving voucher
    app.payOther("small")
    other = shop.see()["other"]
    assert (other["applied"], other["change"], other["remaining"], other["ready"]) == ("$2.00", "$0.00", "$1.02", True)

    # Partial payment with change-giving amount method
    app.payOther("gift")
    shop.press("1.50")
    other = shop.see()["other"]
    assert (other["applied"], other["change"], other["remaining"], other["ready"]) == ("$1.50", "$0.00", "$1.52", True)

    # Partial payment with no-change voucher
    app.payOther("nochange")
    other = shop.see()["other"]
    assert (other["applied"], other["change"], other["remaining"], other["ready"]) == ("$2.00", "$0.00", "$1.02", True)

    # Admin-gated change (> FREE_CHANGE) still settles the sale and previews $0.00 remaining
    app.payOther("gift")
    shop.press("150")
    other = shop.see()["other"]
    assert (other["ready"], other["remaining"]) == (True, "$0.00")
    assert "admin passcode" in other["problem"]

    # Invalid offer (change exceeds MAX_CHANGE): remaining stays full unpaid balance
    app.payOther("gift")
    shop.press("10005")
    other = shop.see()["other"]
    assert (other["ready"], other["remaining"]) == (False, "$3.02")
    assert "in change at most" in other["problem"]

    # Invalid offer (no-change amount exceeds due): remaining stays full unpaid balance
    app.payOther("link")
    shop.press("5")
    other = shop.see()["other"]
    assert (other["ready"], other["remaining"]) == (False, "$3.02")
