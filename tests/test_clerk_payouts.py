"""Clerks pay out up to the owner's limit, with their own passcode."""

from __future__ import annotations

import os
from datetime import date
from pathlib import Path

import pytest
from PySide6.QtTest import QTest
from ui_helpers import admin, enter

from napos import demo
from napos.domain.payouts import CASH, OTHER, Order, Payee, PayeeKind
from napos.services.access import Attempt
from napos.services.payouts import PayoutDesk, PayoutService
from napos.services.till import open_trial
from napos.ui.controller import Controller
from napos.ui.window import make_view


def test_a_clerk_pays_only_up_to_the_limit_and_only_as_themselves(tmp_path: Path) -> None:
    till = open_trial(tmp_path, demo.PRODUCTS, demo.TAX, demo.people())
    try:
        assert till.clerk_payout_limit == 0
        service = PayoutService(till, till.cash_step)
        payee = service.put_payee(Payee(0, service.put_kind(PayeeKind(0, "Staff")), "Ash"))
        clerk = till.people[demo.CLERKS[0]]
        verified = (Attempt(person=clerk), "")

        def pay(request: str, cents: int, seller: str = clerk.name):
            return service.pay(request, Order(payee, cents, OTHER, ""), seller, "", 0.0, verified=verified)

        with pytest.raises(ValueError, match="admin"):
            pay("off", 500)
        till.set_clerk_payout_limit(2000)
        with pytest.raises(ValueError, match="admin"):
            pay("over", 2001)
        with pytest.raises(ValueError, match="admin"):
            pay("as-someone-else", 500, demo.CLERKS[1])
        payout, _, _ = pay("within", 2000)
        assert payout is not None and payout.authorised_by == clerk.name

        till.set_clerk_daily_limit(3000)
        assert service.refusal(clerk.name, 1000) == ""
        with pytest.raises(ValueError, match="admin"):
            pay("over-the-day", 1001)
        again_paid, _, _ = pay("within", 2000)  # a repeat of the same request is not counted twice
        assert again_paid is not None and again_paid.id == payout.id
        till.set_own_clerk_limits(clerk.name, (500, 0))
        with pytest.raises(ValueError, match="admin"):
            pay("own", 501)
        assert pay("own-ok", 500)[0] is not None  # their own limits have no daily cap
        till.rename_clerk(clerk.name, "Renamed")
        assert till.own_clerk_limits("Renamed") == (500, 0) and till.own_clerk_limits(clerk.name) is None
        till.rename_clerk("Renamed", clerk.name)
    finally:
        till.close()

    again = open_trial(tmp_path, demo.PRODUCTS, demo.TAX, demo.people())
    try:
        assert again.clerk_payout_limit == 2000
    finally:
        again.close()


def test_clerk_per_payout_limit_uses_rounded_cash_amount(tmp_path: Path) -> None:
    till = open_trial(tmp_path, demo.PRODUCTS, demo.TAX, demo.people())
    try:
        service = PayoutService(till, cash_step=5)
        payee = service.put_payee(Payee(0, service.put_kind(PayeeKind(0, "Staff")), "Ash"))
        clerk = till.people[demo.CLERKS[0]]
        verified = (Attempt(person=clerk), "")

        till.set_clerk_payout_limit(500)
        payout, _, _ = service.pay("round-up-ok", Order(payee, 498, CASH, ""), clerk.name, "", 0.0, verified=verified)
        assert payout is not None and payout.paid == 500

        down, _, _ = service.pay("round-down-ok", Order(payee, 502, CASH, ""), clerk.name, "", 0.0, verified=verified)
        assert down is not None and down.paid == 500

        till.set_clerk_payout_limit(499)
        with pytest.raises(ValueError, match="admin"):
            service.pay("round-up-over", Order(payee, 499, CASH, ""), clerk.name, "", 0.0, verified=verified)

        non_cash, _, _ = service.pay("other-ok", Order(payee, 499, OTHER, ""), clerk.name, "", 0.0, verified=verified)
        assert non_cash is not None and non_cash.paid == 499
    finally:
        till.close()


def test_clerk_daily_limit_sums_rounded_cash_payouts(tmp_path: Path) -> None:
    till = open_trial(tmp_path, demo.PRODUCTS, demo.TAX, demo.people())
    try:
        service = PayoutService(till, cash_step=5)
        payee = service.put_payee(Payee(0, service.put_kind(PayeeKind(0, "Staff")), "Ash"))
        clerk = till.people[demo.CLERKS[0]]
        verified = (Attempt(person=clerk), "")

        till.set_clerk_payout_limit(500)
        till.set_clerk_daily_limit(1000)
        first = None
        for index in range(5):
            payout, _, _ = service.pay(
                f"cash-{index}", Order(payee, 198, CASH, ""), clerk.name, "", 0.0, verified=verified
            )
            assert payout is not None and payout.paid == 200
            if first is None:
                first = payout

        assert service.paid_today(clerk.name) == 1000
        with pytest.raises(ValueError, match="admin"):
            service.pay("over-daily", Order(payee, 5, CASH, ""), clerk.name, "", 0.0, verified=verified)

        repeated, _, _ = service.pay("cash-0", Order(payee, 198, CASH, ""), clerk.name, "", 0.0, verified=verified)
        assert repeated is not None and first is not None and repeated.id == first.id
    finally:
        till.close()


def test_payout_desk_amount_due_returns_rounded_cash_amount(tmp_path: Path) -> None:
    till = open_trial(tmp_path, demo.PRODUCTS, demo.TAX, demo.people())
    try:
        service = PayoutService(till, cash_step=5)
        payee = service.put_payee(Payee(0, service.put_kind(PayeeKind(0, "Staff")), "Ash"))
        desk = PayoutDesk(service, date.today)

        assert desk.amount_due() == 0
        desk.choose_payee(payee)
        desk.pay_from(CASH)
        desk.typed = "4.98"
        assert desk.amount_due() == 0
        assert desk.review() == ""
        assert desk.amount_due() == 500

        desk.change()
        desk.pay_from(OTHER)
        assert desk.review() == ""
        assert desk.amount_due() == 498
    finally:
        till.close()


def test_a_clerk_pays_out_from_the_sale_screen(app, qt_messages: list[str]) -> None:
    controller = Controller()
    view = make_view(controller)
    view.show()
    QTest.qWait(50)
    controller.start("Alex")
    admin(controller, "staff")
    controller.openClerkPayouts()
    for which, typed in (("per", "50"), ("day", "200")):
        controller.editClerkPayoutLimit(which)
        for digit in typed:
            controller.key(digit)
        controller.saveClerkPayoutLimit()
    controller.staff.pick("Sam")
    controller.editClerkPayoutLimit("own_per")
    for digit in "0":
        controller.key(digit)
    controller.saveClerkPayoutLimit()
    limits = controller.view["clerkLimits"]
    assert (limits["per"], limits["day"], limits["name"], limits["ownPer"]) == ("$50.00", "$200.00", "Sam", "Off")
    assert controller.till.clerk_limits("Sam") == (0, 20000)
    assert controller.till.clerk_limits("Alex") == (5000, 20000)
    shot(view, "staff")
    controller.shareClerkLimits()
    assert controller.till.clerk_limits("Sam") == (5000, 20000)
    controller.closeClerkPayouts()
    controller.choosePasscode("Alex")
    enter(controller, "2468")
    enter(controller, "2468")

    controller.go("sell")
    assert controller.view["offerPayouts"]
    shot(view, "sell")
    controller.go("payouts")
    assert controller.view["screen"] == "payouts" and not controller.view["lock"]
    assert controller.view["clerkPayouts"]
    controller.payoutTab("history")
    assert controller.view["payouts"]["tab"] == "pay"
    payee = next(p for p in controller._payout_service.payees.values() if p.name == "Ash")
    controller.payoutKind(payee.kind_id)
    controller.payoutPayee(payee.id)
    shot(view, "entry")
    controller.payoutRate(0)
    for digit in "12":
        controller.key(digit)
    controller.payoutReview()
    controller.payoutConfirm()
    assert controller.view["lock"]["title"] == "Alex's passcode"
    enter(controller, "2468")
    assert controller.view["payouts"]["mode"] == "done", controller.view["message"]
    shot(view, "done")
    assert controller.till.store.db.execute("SELECT clerk, authorised_by FROM payout ORDER BY id DESC").fetchone() == (
        "Alex",
        "Alex",
    )
    controller.go("sell")
    assert not controller.view["clerkPayouts"]
    view.close()
    assert not [message for message in qt_messages if ".qml" in message]


def shot(view, name: str) -> None:
    QTest.qWait(100)
    if folder := os.environ.get("NAPOS_SHOTS"):
        assert view.grabWindow().save(f"{folder}/clerk-{name}.png"), "picture not saved"
