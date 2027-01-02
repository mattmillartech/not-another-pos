"""Credit, invoices and the owner's own ways of paying, worked through the real screens, off screen."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from PySide6.QtCore import QObject
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest
from trial import wait_for_background
from ui_helpers import ScreenHarness

from napos import demo
from napos.devices import CashDrawerSimulator, ReceiptPrinterSimulator
from napos.domain.methods import OtherMethod
from napos.domain.sale import Product
from napos.services.till import open_trial
from napos.ui.controller import Controller, demo_till

OTHERS, DEBIT, VOUCHERS, CREDIT, INVOICE = (120, 724), (72, 390), (208, 390), (72, 506), (208, 506)
START, TAKE_ONCE, APPROVED, RECORD = (330, 724), (300, 580), (100, 440), (400, 724)


class Shop(ScreenHarness):
    """The till's window, worked by touch and, for typing, by the slots that the keys call."""

    def __init__(self, controller: Controller, *, messages: list[str]) -> None:
        super().__init__(controller, messages=messages, wait_ms=50)

    def tap(self, at: tuple[int, int]) -> None:  # type: ignore[override]
        self.tap_at(at[0], at[1], before_ms=30)  # let what was just changed be laid out

    def twice(self, at: tuple[int, int]) -> None:
        self.tap(at)
        self.tap(at)

    def admin(self, screen: str = "admin", *, wait_ms: int = 30) -> dict:
        return super().admin(screen, wait_ms=wait_ms)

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


@pytest.fixture
def shop(app: QGuiApplication, qt_messages: list[str]) -> Iterator[Shop]:
    drawer = CashDrawerSimulator()
    shop = Shop(Controller(demo_till(drawer), printer=ReceiptPrinterSimulator()), messages=qt_messages)
    shop.drawer = drawer  # type: ignore[attr-defined]
    shop.app.start("Alex")
    yield shop
    shop.close()


@pytest.fixture
def trial(app: QGuiApplication, qt_messages: list[str], tmp_path: Path) -> Iterator[Callable[[], Shop]]:
    """A trial as its owner gets it, opened again after each stop."""
    opened: list[Shop] = []

    def open_it() -> Shop:
        if opened:
            opened[-1].close()
            opened[-1].app.till.close()
        till = open_trial(tmp_path, demo.PRODUCTS, demo.TAX, demo.people())
        if till.needs_setup:
            till.complete_setup("1234")
        opened.append(Shop(Controller(till), messages=qt_messages))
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
    shop.app.paying.takeException()  # nothing is being asked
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
    app.paying.invoiceTypeNote()
    shop.write("po 7")
    shop.twice(RECORD)
    pay = shop.see()
    assert (pay["mode"], pay["hasInvoice"], pay["remainingDue"]) == ("cash", True, "$6.49")
    app.paying.payInvoice()
    assert "an invoice already" in app.view["message"]
    app.quickCash(0)
    app.acceptCash()
    QTest.qWait(30)
    assert app.view["saved"]["invoice"] == "$20.00 on an invoice to Maple hall, not paid yet"
    assert "Invoice to Maple hall, not paid yet  $20.00" in app._last_receipt
    app.newSale()

    invoices = shop.admin("invoices")
    assert (invoices["tabs"], invoices["totalOwed"]) == (["Unpaid (1)", "Overdue (0)", "Paid (0)"], "$20.00")
    shop.press("1")
    close = shop.admin("close")
    shop.press("1")
    app.saveCount()
    before = close["expected"]
    app.go("invoices")
    shop.tap((300, 206))
    shop.twice((820, 648))  # Mark as paid
    assert app.view["invoices"]["mode"] == "pay" and not app.view["invoices"]["ready"]
    shop.tap((396, 724))
    assert not app.view["lock"]
    shop.tap((720, 160))  # Cash
    wait_for_background(app)
    pulses = shop.drawer.pulses  # type: ignore[attr-defined]
    shop.tap((396, 724))
    assert app.view["lock"]["message"] == "$20.00 paid by Maple hall"
    shop.enter()
    wait_for_background(app)
    assert "Put $20.00 in the drawer" in app.view["invoices"]["done"]["do"]
    assert shop.drawer.pulses == pulses + 1  # type: ignore[attr-defined]
    ScreenHarness.tap(shop, "Done")
    assert app.view["invoices"]["mode"] == "list"
    assert app.view["invoices"]["tabs"] == ["Unpaid (0)", "Overdue (0)", "Paid (1)"]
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
    app.invoicesTab("paid")
    app.invoiceLook(1)
    ScreenHarness.tap(shop, "Undo")  # Undo the recorded payment on its own row.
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
    shop.app.paying.invoiceTypeCustomer()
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
    shop.tap((135, 164))  # Other payment methods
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
    shop.tap((832, 500))  # Save the value
    shop.tap((770, 226))  # only for marked products
    app.methods.methodToggle("change")
    assert "Change would be cash" in app.view["message"]
    app.methods.methodToggle("active")  # blocked until at least one product is marked
    assert "Mark products" in app.view["message"] and app.view["methods"]["one"]["active"] is False
    app.methods.methodOpenMarking()
    app.methods.methodToggleProduct("jam")
    app.methods.methodCloseMarking()
    app.methods.methodToggle("active")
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
    app.methods.methodPick(method.key)
    app.methods.methodRename()
    for _ in range(40):
        app.nameBack()
    shop.write("pier token")
    app.methods.methodToggle("active")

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
    app.paying.payOther("gift")
    other = shop.see()["other"]
    assert (other["typed"], other["change"], other["remaining"]) == ("$20.00", "$3.50", "$0.00")
    shop.tap(START)
    wait_for_background(app)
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
    app.paying.payOther("link")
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
    app.methods.methodPick("Voucher")
    app.methods.methodToggle("restricted")
    app.methods.methodTypeFace()
    shop.press("3")
    app.methods.methodSaveFace()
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
        app.paying.payOther(f"m{number}")
        shop.press("1")
        app.paying.acceptOther()
    app.payMode("others")
    app.paying.payInvoice()
    app.paying.invoiceTypeCustomer()
    shop.write("ash")
    app.paying.acceptInvoice()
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
    app.methods.methodAdd()
    shop.write("ninth")
    app.methods.methodToggle("active")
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
    app.methods.methodAdd()
    app.methods.methodToggle("active")
    app.invoicePay()
    app.openMarks()
    assert not app.view["naming"] and app.till.others["Voucher"].active
    shop.admin("methods")
    app.methods.methodAdd()
    app.idle()
    assert not app.view["naming"] and app.view["lock"]


def test_bulk_marking_syncs_open_cart_and_voucher_can_less_guard(shop: Shop) -> None:
    app = shop.app
    # Add an unmarked Gifts item to an open unpaid sale cart.
    app.tap("soap")
    shop.admin("methods")
    app.methods.methodPick("Voucher")
    app.methods.methodOpenMarking()
    assert app.view["methods"]["marking"] is True
    app.methods.methodToggleCategory("Gifts")
    app.methods.methodCloseMarking()
    assert "Voucher" in app.products["soap"].eligible
    assert "Voucher" in app.sale.lines[0].product.eligible  # synced immediately into open sale

    # Checkout reflects the newly marked product right away, and voucher decrement is guarded at count 1.
    app.go("pay")
    app.paying.payOther("Voucher")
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


def test_voucher_count_can_be_typed_instead_of_tapping_plus(shop: Shop) -> None:
    app = shop.app
    app.till.put_method(OtherMethod("harvest", "Harvest Bucks", 100))
    app.sale.methods = app.till.methods
    app.sale.add(Product("basket", "Basket", 2000, "Food"))
    app.go("pay")
    app.paying.payOther("harvest")
    other = shop.see()["other"]
    assert (other["count"], other["most"], other["applied"]) == (1, 20, "$1.00")
    shop.read("Type how many, up to 20")
    shop.clear()

    shop.tap((332, 488))  # keypad 1 replaces the count
    shop.tap((444, 488))  # keypad 2 makes it 12, with no tapping + eleven times
    other = shop.see()["other"]
    assert (other["count"], other["applied"], other["ready"]) == (12, "$12.00", True)

    shop.press("9")  # 129 is more than can pay for this sale, so the count stands
    assert shop.see()["other"]["count"] == 12
    app.key("back")
    assert shop.see()["other"]["count"] == 1
    shop.press("0")
    assert shop.see()["other"]["count"] == 10

    app.paying.voucherStep(1)
    assert shop.see()["other"]["count"] == 11
    shop.press("3")  # after stepping, the next digit typed replaces the count again
    assert shop.see()["other"]["count"] == 3
    shop.press(".")
    assert shop.see()["other"]["count"] == 3

    app.key("back")
    app.key("back")
    other = shop.see()["other"]
    assert (other["count"], other["ready"], other["problem"]) == (0, False, "Type how many vouchers to take.")
    shop.press("12")
    other = shop.see()["other"]
    assert (other["count"], other["applied"], other["ready"]) == (12, "$12.00", True)
    app.paying.acceptOther()
    assert app.sale.due == 800
    assert [(payment.method, payment.applied, payment.received) for payment in app.sale.payments] == [
        ("harvest", 1200, 1200)
    ]


def test_payment_action_bars_amber_pending_and_rounded_totals(shop: Shop) -> None:
    from PySide6.QtCore import QRectF
    from PySide6.QtGui import QColor
    from PySide6.QtQuick import QQuickItem

    app = shop.app

    def named(obj_name: str) -> QQuickItem:
        QTest.qWait(40)
        found = shop.view.rootObject().findChild(QQuickItem, obj_name)
        assert found is not None, obj_name
        return found

    def visible_bottom_buttons() -> list[tuple[str, QRectF]]:
        QTest.qWait(40)
        found: list[tuple[str, QRectF]] = []

        def walk(item: QQuickItem) -> None:
            if not item.isVisible():
                return
            if item.metaObject().className().startswith("Btn_"):
                rect = item.mapRectToScene(QRectF(0, 0, item.width(), item.height()))
                if rect.top() >= 680:
                    found.append((str(item.property("text")), rect))
            for child in item.childItems():
                walk(child)

        walk(shop.view.rootObject())
        return found

    # Ring up $5.99 (rounds to $6.00 in cash) + $1.00 = $6.99? Use soap ($5.99) -> rounds to $6.00.
    app.tap("soap")
    app.go("pay")

    # 1. Cash mode: shared y=692 (local y=628), height=64, Accept cash flush at x=600 (scene 608).
    cash_buttons = dict(visible_bottom_buttons())
    assert set(cash_buttons) == {"Other payment methods", "Accept cash", "Back to the sale"}
    for label, rect in cash_buttons.items():
        assert (rect.top(), rect.height()) == (692.0, 64.0), (label, rect)
    assert cash_buttons["Accept cash"].right() == 608.0

    # Cash mode rounded totals: headline and primary summary both highlight Cash due (rounded).
    assert app.view["pay"]["headline"] == "Cash due (rounded)"
    assert named("summaryPrimaryDueLabel").property("text") == "Cash due (rounded)"
    assert named("summaryPrimaryDueAmount").property("text") == "$6.00"
    assert named("summarySecondaryDueLabel").property("text") == "Balance due: $5.99"

    # 2. Split-card mode (unstaged -> staged): Back to cash is replaced by Cancel (only one exit control).
    app.payMode("others")
    unstaged_buttons = dict(visible_bottom_buttons())
    assert set(unstaged_buttons) == {"Back to cash", "Back to the sale"}
    for label, rect in unstaged_buttons.items():
        assert (rect.top(), rect.height()) == (692.0, 64.0), (label, rect)
    # Non-cash mode summary prioritizes Balance due, with Cash due (rounded) muted below.
    assert named("summaryPrimaryDueLabel").property("text") == "Balance due"
    assert named("summaryPrimaryDueAmount").property("text") == "$5.99"
    assert named("summarySecondaryDueLabel").property("text") == "Cash due (rounded): $6.00"

    shop.press("3")
    app.paying.stageCard("Debit")
    staged_buttons = dict(visible_bottom_buttons())
    assert set(staged_buttons) == {"Cancel", "Start Debit $3.00", "Back to the sale"}
    assert "Back to cash" not in staged_buttons
    for label, rect in staged_buttons.items():
        assert (rect.top(), rect.height()) == (692.0, 64.0), (label, rect)
    assert staged_buttons["Start Debit $3.00"].right() == 608.0

    # Exception mode bottom bar aligns at y=692, height=64.
    app.paying.stageCard("Credit")
    app.paying.startCard()
    exc_buttons = dict(visible_bottom_buttons())
    assert set(exc_buttons) == {"No, another way", "Back to the sale"}
    for label, rect in exc_buttons.items():
        assert (rect.top(), rect.height()) == (692.0, 64.0), (label, rect)
    app.paying.cancelCard()

    # Voucher and invoice subviews align at y=692, height=64.
    app.paying.payOther("Voucher")
    voucher_buttons = dict(visible_bottom_buttons())
    assert "Back" in voucher_buttons and "Back to the sale" in voucher_buttons
    for label, rect in voucher_buttons.items():
        assert (rect.top(), rect.height()) == (692.0, 64.0), (label, rect)
    app.payMode("others")

    app.paying.payInvoice()
    invoice_buttons = dict(visible_bottom_buttons())
    assert "Back" in invoice_buttons and "Back to the sale" in invoice_buttons
    for label, rect in invoice_buttons.items():
        assert (rect.top(), rect.height()) == (692.0, 64.0), (label, rect)
    app.payMode("others")

    # 3. Card-pending mode: amber pill (#fff8eb bg, #8a4b08 text) while lock warning stays #a3261b.
    shop.press("3")
    app.paying.stageCard("Debit")
    app.paying.startCard()
    pending_row = named("pendingPaymentRow")
    pending_label = named("pendingPaymentLabel")
    pending_amount = named("pendingPaymentAmount")
    assert pending_row.isVisible()
    assert QColor(pending_row.property("color")) == QColor("#fff8eb")
    assert QColor(pending_label.property("color")) == QColor("#8a4b08")
    assert QColor(pending_amount.property("color")) == QColor("#8a4b08")
    assert pending_label.property("text") == "Debit (pending)"
    assert pending_amount.property("text") == "$3.00"
    pending_buttons = dict(visible_bottom_buttons())
    assert set(pending_buttons) == {"Back to the sale"}
    assert (pending_buttons["Back to the sale"].top(), pending_buttons["Back to the sale"].height()) == (692.0, 64.0)

    # 4. Reversal mode: Confirm reversal aligns with Back to the sale at y=692, height=64.
    app.cardResult("approved")
    app.startReverse()
    rev_buttons = dict(visible_bottom_buttons())
    assert set(rev_buttons) == {"Confirm reversal", "Back to the sale"}
    for label, rect in rev_buttons.items():
        assert (rect.top(), rect.height()) == (692.0, 64.0), (label, rect)


def test_rounded_voucher_settlement_previews_zero_remaining(shop: Shop) -> None:
    app = shop.app
    app.till.put_method(OtherMethod("market", "Market voucher", 500, change=True))
    app.till.put_method(OtherMethod("gift", "Gift certificate", change=True))
    app.sale.methods = app.till.methods
    assert app.sale.cash_step == 5

    # $3.02 sale with 5-cent cash rounding and a $5.00 change-giving voucher or amount
    app.sale.add(Product("bun", "Cinnamon bun", 302, "Food"))
    app.go("pay")
    app.paying.payOther("market")
    other = shop.see()["other"]
    assert (other["applied"], other["change"], other["remaining"], other["ready"]) == ("$3.00", "$2.00", "$0.00", True)

    app.paying.payOther("gift")
    shop.press("5")
    other = shop.see()["other"]
    assert (other["applied"], other["change"], other["remaining"], other["ready"]) == ("$3.00", "$2.00", "$0.00", True)

    app.paying.payOther("market")
    app.paying.acceptOther()
    assert app.view["screen"] == "saved"
    assert app.view["saved"]["change"] == "$2.00"
    assert app.sale.due == 0
    assert app.sale.rounding == -2

    # Positive cash rounding ($3.03 sale -> $1.95 change, $3.05 applied) also previews $0.00 remaining
    app.newSale()
    app.sale.add(Product("scone", "Cheese scone", 303, "Food"))
    app.go("pay")
    app.paying.payOther("market")
    other = shop.see()["other"]
    assert (other["applied"], other["change"], other["remaining"], other["ready"]) == ("$3.05", "$1.95", "$0.00", True)
    app.paying.acceptOther()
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
    app.paying.payOther("small")
    other = shop.see()["other"]
    assert (other["applied"], other["change"], other["remaining"], other["ready"]) == ("$2.00", "$0.00", "$1.02", True)

    # Partial payment with change-giving amount method
    app.paying.payOther("gift")
    shop.press("1.50")
    other = shop.see()["other"]
    assert (other["applied"], other["change"], other["remaining"], other["ready"]) == ("$1.50", "$0.00", "$1.52", True)

    # Partial payment with no-change voucher
    app.paying.payOther("nochange")
    other = shop.see()["other"]
    assert (other["applied"], other["change"], other["remaining"], other["ready"]) == ("$2.00", "$0.00", "$1.02", True)

    # Admin-gated change (> FREE_CHANGE) still settles the sale and previews $0.00 remaining
    app.paying.payOther("gift")
    shop.press("150")
    other = shop.see()["other"]
    assert (other["ready"], other["remaining"]) == (True, "$0.00")
    assert "admin passcode" in other["problem"]

    # Invalid offer (change exceeds MAX_CHANGE): remaining stays full unpaid balance
    app.paying.payOther("gift")
    shop.press("10005")
    other = shop.see()["other"]
    assert (other["ready"], other["remaining"]) == (False, "$3.02")
    assert "in change at most" in other["problem"]

    # Invalid offer (no-change amount exceeds due): remaining stays full unpaid balance
    app.paying.payOther("link")
    shop.press("5")
    other = shop.see()["other"]
    assert (other["ready"], other["remaining"]) == (False, "$3.02")


def test_over_balance_split_shows_raw_entry_disables_actions_and_clears_on_backspace(shop: Shop) -> None:
    app = shop.app
    app.sale.add_custom(2374, "Basket", "")
    app.go("pay")
    app.payMode("others")
    shop.press("150")
    pay = shop.see()
    assert pay["splitAmount"] == "$150.00"
    assert pay["splitValid"] is False
    assert "$23.74" in pay["splitError"]

    root = shop.view.rootObject()
    assert root is not None
    split_label = root.findChild(QObject, "paySplitAmountLabel")
    banner = root.findChild(QObject, "payMessageBanner")
    guidance = root.findChild(QObject, "paySplitGuidance")
    debit_btn = root.findChild(QObject, "payDebitBtn")
    credit_btn = root.findChild(QObject, "payCreditBtn")
    invoice_btn = root.findChild(QObject, "payInvoiceBtn")
    start_btn = root.findChild(QObject, "payStartCardBtn")
    assert all(
        obj is not None for obj in (split_label, banner, guidance, debit_btn, credit_btn, invoice_btn, start_btn)
    )
    assert split_label.property("text") == "$150.00"  # type: ignore[union-attr]
    assert "$23.74" in str(banner.property("text"))  # type: ignore[union-attr]
    assert "$23.74" in str(guidance.property("text"))  # type: ignore[union-attr]
    assert not bool(debit_btn.property("enabled"))  # type: ignore[union-attr]
    assert not bool(credit_btn.property("enabled"))  # type: ignore[union-attr]
    assert not bool(invoice_btn.property("enabled"))  # type: ignore[union-attr]

    # Direct slot calls cannot stage cards, start cards, or open invoices while over-balance.
    app.paying.stageCard("Debit")
    assert shop.see()["stagedCard"] == ""
    app.paying.startCard()
    assert shop.see()["mode"] == "others" and app.sale.pending is None
    app.paying.payInvoice()
    assert shop.see()["mode"] == "others"

    # Backspace immediately drops $150.00 -> $15.00 and clears the error.
    app.key("back")
    pay = shop.see()
    assert (pay["splitAmount"], pay["splitValid"], pay["splitError"]) == ("$15.00", True, "")
    assert split_label.property("text") == "$15.00"  # type: ignore[union-attr]
    assert bool(debit_btn.property("enabled"))  # type: ignore[union-attr]
    assert bool(credit_btn.property("enabled"))  # type: ignore[union-attr]
    assert bool(invoice_btn.property("enabled"))  # type: ignore[union-attr]

    # Staging a card then typing over balance disables Start <card> and blocks startCard().
    app.paying.stageCard("Debit")
    shop.press("0")
    pay = shop.see()
    assert (pay["stagedCard"], pay["splitAmount"], pay["splitValid"]) == ("Debit", "$150.00", False)
    assert bool(start_btn.property("visible")) and not bool(start_btn.property("enabled"))  # type: ignore[union-attr]
    app.paying.startCard()
    assert shop.see()["mode"] == "others" and app.sale.pending is None

    # Backspace restores valid split and allows starting Debit for $15.00.
    app.key("back")
    pay = shop.see()
    assert (pay["splitAmount"], pay["splitValid"]) == ("$15.00", True)
    assert bool(start_btn.property("enabled"))  # type: ignore[union-attr]
    app.paying.startCard()
    pay = shop.see()
    assert (pay["mode"], pay["pendingMethod"], pay["pending"]) == ("card", "Debit", "$15.00")


def test_partial_cash_displays_received_and_remaining_due(shop: Shop) -> None:
    app = shop.app
    app.sale.add_custom(2374, "Basket", "")
    app.go("pay")
    shop.press("10")
    pay = shop.see()
    assert (pay["part"], pay["received"], pay["partRemaining"], pay["canAccept"]) == (True, "$10.00", "$13.74", True)

    root = shop.view.rootObject()
    assert root is not None
    right_title = root.findChild(QObject, "payCashRightTitle")
    right_value = root.findChild(QObject, "payCashRightValue")
    assert right_title is not None and right_value is not None
    assert right_title.property("text") == "Remaining due"
    assert right_value.property("text") == "$13.74"

    app.acceptCash()
    pay = shop.see()
    assert pay["remainingDue"] == "$13.74"
    assert app.sale.due == 1374


def test_zero_rounded_cash_due_enables_accept_without_typing_zero(shop: Shop) -> None:
    app = shop.app
    assert app.sale.cash_step == 5
    app.sale.add_custom(2, "Two cent item", "")
    assert app.sale.due == 2 and app.sale.cash_due == 0
    app.go("pay")
    pay = shop.see()
    assert (pay["nothingDue"], pay["zeroCashDue"], pay["canAccept"], pay["due"]) == (False, True, True, "$0.00")

    root = shop.view.rootObject()
    assert root is not None
    accept_btn = root.findChild(QObject, "payAcceptCashBtn")
    assert accept_btn is not None
    assert bool(accept_btn.property("enabled"))
    assert accept_btn.property("text") == "Finish: $0.00 cash due"

    # Typing an invalid coin multiple still disables acceptance until cleared.
    shop.press("0.03")
    pay = shop.see()
    assert (pay["zeroCashDue"], pay["canAccept"]) == (False, False)
    assert not bool(accept_btn.property("enabled"))
    for _ in range(4):
        app.key("back")
    pay = shop.see()
    assert (pay["zeroCashDue"], pay["canAccept"]) == (True, True)
    assert bool(accept_btn.property("enabled"))

    # Tapping/accepting settles the sale via sale.pay_cash(0) without typing 0.
    app.acceptCash()
    QTest.qWait(30)
    assert app.view["screen"] == "saved"
    assert app.sale.due == 0 and app.sale.rounding == -2


def test_pending_debit_blocks_rounded_zero_cash(shop: Shop) -> None:
    app = shop.app
    app.sale.add_custom(2, "Two cent item", "")
    app.go("pay")
    app.paying.stageCard("Debit")
    app.paying.startCard()
    pending = app.sale.pending
    assert pending is not None and app.sale.cash_due == 0
    assert not app.pay["canAccept"]
    app.acceptCash()
    assert app.sale.pending is pending and not app.sale.payments


def test_delayed_drawer_pulse_is_awaited_for_invoice_cash_payment_and_checkout(
    app: QGuiApplication, qt_messages: list[str]
) -> None:
    class DelayedCashDrawer(CashDrawerSimulator):
        def __init__(self, delay: float = 0.08) -> None:
            super().__init__()
            self._delay = delay

        def open(self) -> None:
            time.sleep(self._delay)
            super().open()

    drawer = DelayedCashDrawer()
    shop = Shop(Controller(demo_till(drawer), printer=ReceiptPrinterSimulator()), messages=qt_messages)
    try:
        ctrl = shop.app
        ctrl.start("Alex")

        # 1. Checkout drawer kick with a delayed CashDrawerSimulator pulses exactly once.
        shop.pay("pie", "tea")  # $26.49
        shop.press("20")
        shop.twice(INVOICE)
        ctrl.paying.invoiceTypeCustomer()
        shop.write("maple hall")
        ctrl.paying.acceptInvoice()
        pulses_before_checkout = drawer.pulses
        ctrl.quickCash(0)
        ctrl.acceptCash()
        wait_for_background(ctrl)
        assert drawer.pulses == pulses_before_checkout + 1
        ctrl.newSale()

        # 2. Invoice cash payment waits deterministically after passcode confirmation for exactly one pulse.
        shop.admin("invoices")
        ctrl.invoiceLook(1)
        ctrl.invoicePay()
        ctrl.invoiceWay("Cash")
        wait_for_background(ctrl)
        pulses = drawer.pulses
        ctrl.invoiceConfirm()
        shop.enter()
        wait_for_background(ctrl)
        assert "Put $20.00 in the drawer" in ctrl.view["invoices"]["done"]["do"]
        assert drawer.pulses == pulses + 1
    finally:
        shop.close()
