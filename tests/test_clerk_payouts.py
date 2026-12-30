"""Clerks pay out up to the owner's limit, with their own passcode."""

from __future__ import annotations

import os
from datetime import date
from pathlib import Path

import pytest
from PySide6.QtTest import QTest
from ui_helpers import admin, enter, visible_labels

from napos import demo
from napos.domain.payouts import CASH, OTHER, Order, Payee, PayeeKind
from napos.services.access import Attempt
from napos.services.payouts import PayoutDesk, PayoutService
from napos.services.till import SaveFailed, open_trial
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
        till.rename_clerk(clerk.name, "Renamed")
        assert service.paid_today("Renamed") == 1000
        assert service.paid_today(clerk.name) == 0
        assert service.refusal("Renamed", 5)
        till.rename_clerk("Renamed", "Second")
        assert service.paid_today("Second") == 1000
        till.rename_clerk("Second", clerk.name)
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


def test_payout_panel_shows_save_errors_and_good_messages_and_editor_shows_current_limit(
    app, qt_messages: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    controller = Controller()
    view = make_view(controller)
    view.show()
    QTest.qWait(50)
    try:
        admin(controller, "staff")
        controller.openClerkPayouts()
        for which, typed in (("per", "50"), ("day", "200")):
            controller.editClerkPayoutLimit(which)
            for digit in typed:
                controller.key(digit)
            controller.saveClerkPayoutLimit()
        controller.staff.pick("Sam")
        for which, typed in (("own_per", "15"), ("own_day", "60")):
            controller.editClerkPayoutLimit(which)
            for digit in typed:
                controller.key(digit)
            controller.saveClerkPayoutLimit()

        root = view.rootObject()
        assert root is not None

        # Each payout limit editor displays the currently saved limit without clipping or overflow.
        for which, expected in (
            ("per", "Current limit: $50.00"),
            ("day", "Current limit: $200.00"),
            ("own_per", "Current limit: $15.00"),
            ("own_day", "Current limit: $60.00"),
        ):
            controller.editClerkPayoutLimit(which)
            QTest.qWait(50)
            shown = visible_labels(root)
            assert any(text == expected and not cut for text, _, cut in shown), (which, shown)
            for text, rect, cut in shown:
                assert not cut, (which, text)
                assert rect.left() >= 0 and rect.right() <= 1024, (which, text, rect)
                assert rect.top() >= 0 and rect.bottom() <= 768, (which, text, rect)
            controller.cancelStaffDiscountLimit()

        # SaveFailed from shareClerkLimits stays visible while payoutPanel remains open.
        def fail_reset(_name: str, _limits: tuple[int, int] | None) -> None:
            raise SaveFailed("disk full")

        with monkeypatch.context() as patched:
            patched.setattr(controller.till, "set_own_clerk_limits", fail_reset)
            controller.shareClerkLimits()
        QTest.qWait(50)
        assert controller.view["payoutPanel"] is True
        assert controller.view["message"] == "Not saved: disk full"
        assert controller.view["messageGood"] is False
        assert any(text == "Not saved: disk full" and not cut for text, _, cut in visible_labels(root))

        # Successful shareClerkLimits emits a visible Good confirmation inside payoutPanel.
        controller.shareClerkLimits()
        QTest.qWait(50)
        assert controller.view["payoutPanel"] is True
        assert controller.view["message"] == "Sam now uses everyone's payout limits."
        assert controller.view["messageGood"] is True
        assert any(
            text == "Sam now uses everyone's payout limits." and not cut for text, _, cut in visible_labels(root)
        )
    finally:
        view.close()
    assert not [message for message in qt_messages if ".qml" in message]


def shot(view, name: str) -> None:
    QTest.qWait(100)
    if folder := os.environ.get("NAPOS_SHOTS"):
        assert view.grabWindow().save(f"{folder}/clerk-{name}.png"), "picture not saved"


def test_cash_limits_use_the_rounded_drawer_amount(tmp_path: Path) -> None:
    till = open_trial(tmp_path, demo.PRODUCTS, demo.TAX, demo.people())
    try:
        service = PayoutService(till, 5)
        payee = service.put_payee(Payee(0, service.put_kind(PayeeKind(0, "Staff")), "Ash"))
        clerk = till.people[demo.CLERKS[0]]
        verified = (Attempt(person=clerk), "")
        order = Order(payee, 103, CASH, "")
        till.set_clerk_payout_limit(104)
        with pytest.raises(ValueError, match="admin"):
            service.pay("over", order, clerk.name, "", 0.0, verified=verified)
        till.set_clerk_payout_limit(105)
        till.set_clerk_daily_limit(209)
        service.pay("allowed", order, clerk.name, "", 0.0, verified=verified)
        assert service.paid_today(clerk.name) == 105
        with pytest.raises(ValueError, match="admin"):
            service.pay("daily", order, clerk.name, "", 0.0, verified=verified)
    finally:
        till.close()


def _setup_clerk_payout_controller(clerk_name: str = "Alex", clerk_code: str = "2468") -> Controller:
    controller = Controller()
    controller.start(clerk_name)
    controller.till.set_clerk_payout_limit(5000)
    controller.till.set_clerk_daily_limit(20000)
    admin(controller, "staff")
    controller.choosePasscode(clerk_name)
    enter(controller, clerk_code)
    enter(controller, clerk_code)
    controller.go("sell")
    return controller


def _start_within_limit_payout(controller: Controller, dollars: str = "12") -> None:
    controller.go("payouts")
    payee = next(p for p in controller._payout_service.payees.values() if p.name == "Ash")
    controller.payoutKind(payee.kind_id)
    controller.payoutPayee(payee.id)
    controller.payoutRate(0)
    for digit in dollars:
        controller.key(digit)
    controller.payoutReview()
    controller.payoutConfirm()


def _db_lockout_state(controller: Controller, name: str) -> tuple[int, float]:
    row = controller.till.store.db.execute(
        "SELECT failures, locked_until FROM person WHERE name = ?", (name,)
    ).fetchone()
    assert row is not None
    return int(row[0]), float(row[1])


def test_clerk_self_approved_payout_does_not_reset_admin_failures_in_sqlite(app) -> None:
    controller = _setup_clerk_payout_controller()
    try:
        admin_name = controller.till.admins()[0].name
        controller.go("admin")
        for _ in range(4):
            enter(controller, "9999")
        assert _db_lockout_state(controller, admin_name)[0] == 4
        controller.lockCancel()

        _start_within_limit_payout(controller, "12")
        assert controller.view["lock"]["title"] == "Alex's passcode"
        enter(controller, "2468")
        assert controller.view["payouts"]["mode"] == "done", controller.view["message"]

        admin_failures, admin_locked = _db_lockout_state(controller, admin_name)
        assert admin_failures == 4 and admin_locked == 0.0

        controller.go("sell")
        controller.go("admin")
        enter(controller, "9999")
        admin_failures, admin_locked = _db_lockout_state(controller, admin_name)
        assert admin_failures == 5 and admin_locked > 0.0
        assert "Wait" in controller.view["lock"]["message"]
    finally:
        controller.till.close()


def test_five_wrong_clerk_payout_guesses_lock_only_clerk_and_leave_admins_unlocked(app) -> None:
    controller = _setup_clerk_payout_controller()
    try:
        admin_names = [person.name for person in controller.till.admins()]
        _start_within_limit_payout(controller, "12")
        assert controller.view["lock"]["title"] == "Alex's passcode"

        for _ in range(5):
            enter(controller, "9999")

        clerk_failures, clerk_locked = _db_lockout_state(controller, "Alex")
        assert clerk_failures == 5 and clerk_locked > 0.0
        assert "Wait" in controller.view["lock"]["message"]

        for name in admin_names:
            assert _db_lockout_state(controller, name) == (0, 0.0)

        controller.lockCancel()
        controller.go("sell")
        admin(controller, "admin")
        assert controller.view["screen"] == "admin"
    finally:
        controller.till.close()


def test_locked_admin_does_not_block_clerk_self_approved_payout(app) -> None:
    controller = _setup_clerk_payout_controller()
    try:
        admin_name = controller.till.admins()[0].name
        controller.go("admin")
        for _ in range(5):
            enter(controller, "9999")
        admin_failures, admin_locked = _db_lockout_state(controller, admin_name)
        assert admin_failures == 5 and admin_locked > 0.0
        controller.lockCancel()

        _start_within_limit_payout(controller, "12")
        assert controller.view["lock"]["title"] == "Alex's passcode"
        enter(controller, "2468")
        assert controller.view["payouts"]["mode"] == "done", controller.view["message"]

        assert _db_lockout_state(controller, admin_name) == (admin_failures, admin_locked)
        assert _db_lockout_state(controller, "Alex") == (0, 0.0)
    finally:
        controller.till.close()


def test_within_limit_clerk_payout_supports_explicit_admin_escalation_in_separate_context(app) -> None:
    controller = _setup_clerk_payout_controller()
    try:
        admin_name = controller.till.admins()[0].name
        _start_within_limit_payout(controller, "12")
        assert controller.view["lock"]["title"] == "Alex's passcode"
        assert controller.view["lock"]["escalate"] == "Admin passcode"
        assert controller.view["lock"]["canEscalate"] is True

        # Clerk gets locked out after 5 wrong guesses; admin remains untouched.
        for _ in range(5):
            enter(controller, "9999")
        clerk_failures, clerk_locked = _db_lockout_state(controller, "Alex")
        assert clerk_failures == 5 and clerk_locked > 0.0
        assert _db_lockout_state(controller, admin_name) == (0, 0.0)

        # Escalate to a separate admin-scoped approval context.
        controller.lockEscalate()
        assert controller.view["lock"]["title"] == "Admin passcode"
        assert controller.view["lock"]["escalate"] == ""
        assert controller.view["lock"]["canEscalate"] is False

        # Wrong attempt on the admin context increments only admin failures, not the clerk's.
        enter(controller, "9999")
        assert _db_lockout_state(controller, admin_name) == (1, 0.0)
        assert _db_lockout_state(controller, "Alex") == (clerk_failures, clerk_locked)

        # Valid admin passcode approves the payout and leaves the clerk's lockout intact.
        enter(controller, demo.ADMIN_PASSCODE)
        assert controller.view["payouts"]["mode"] == "done", controller.view["message"]
        assert controller.till.store.db.execute(
            "SELECT clerk, authorised_by FROM payout ORDER BY id DESC"
        ).fetchone() == ("Alex", admin_name)
        assert _db_lockout_state(controller, admin_name) == (0, 0.0)
        assert _db_lockout_state(controller, "Alex") == (clerk_failures, clerk_locked)
    finally:
        controller.till.close()


def test_clerk_payout_lock_screen_escalation_button_fits_without_clipping(app, qt_messages: list[str]) -> None:
    controller = _setup_clerk_payout_controller()
    view = make_view(controller)
    view.show()
    QTest.qWait(50)
    try:
        _start_within_limit_payout(controller, "12")
        QTest.qWait(50)
        root = view.rootObject()
        assert root is not None
        shown = visible_labels(root)
        assert any(text == "Admin passcode" and not cut for text, _, cut in shown), shown
        assert any(text == "Cancel" and not cut for text, _, cut in shown), shown
        for text, rect, cut in shown:
            assert not cut, text
            assert rect.left() >= 0 and rect.right() <= 1024, (text, rect)
            assert rect.top() >= 0 and rect.bottom() <= 768, (text, rect)
        shot(view, "payout-lock-escalate")
    finally:
        view.close()
        controller.till.close()
    assert not [message for message in qt_messages if ".qml" in message]
