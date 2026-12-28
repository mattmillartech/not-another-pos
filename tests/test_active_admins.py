"""Regression tests for active-only administrator filtering across till, store, services, and UI."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from PySide6.QtGui import QGuiApplication
from trial import wait_for_passcode

from napos import demo
from napos.data.database import connect
from napos.data.keys import create_key
from napos.data.store import Store
from napos.devices import CashDrawerSimulator
from napos.domain.access import Person
from napos.domain.payouts import CASH as PAYOUT_CASH
from napos.domain.payouts import Order, Payee, PayeeKind
from napos.domain.refunds import CASH
from napos.domain.sale import Sale
from napos.services.access import Attempt, hash_passcode
from napos.services.corrections import CorrectionDesk
from napos.services.invoices import InvoiceService
from napos.services.payouts import PayoutService
from napos.services.till import Till, open_demo
from napos.ui.controller import Controller, DrawerAction

FORMER_CODE = "4321"
ACTIVE_CODE = "9876"


def _people_with_former_and_active_admin(*, include_active_admin: bool = True) -> list[Person]:
    people = [
        Person("FormerAdmin", admin=True, passcode=hash_passcode(FORMER_CODE), active=False),
        Person("CashierOne", admin=False, active=True),
        Person("CashierTwo", admin=False, active=False),
    ]
    if include_active_admin:
        people.append(Person("ActiveAdmin", admin=True, passcode=hash_passcode(ACTIVE_CODE), active=True))
    return people


def _demo_till(*, include_active_admin: bool = True) -> Till:
    return open_demo(
        demo.PRODUCTS,
        demo.TAX,
        demo.METHODS,
        _people_with_former_and_active_admin(include_active_admin=include_active_admin),
        drawer=CashDrawerSimulator(),
    )


def test_till_admins_returns_only_active_admins() -> None:
    till = _demo_till()
    try:
        assert [person.name for person in till.admins()] == ["ActiveAdmin"]
        assert [person.name for person in till.staff()] == ["CashierOne", "CashierTwo"]
        assert "FormerAdmin" in till.people
        assert not till.people["FormerAdmin"].active
    finally:
        till.close()


def test_store_recovery_confirmed_requires_active_admin(tmp_path: Path) -> None:
    key = create_key(tmp_path / "till.key")
    store = Store(connect(tmp_path / "till.db", key))
    try:
        store.db.execute("INSERT INTO setting VALUES ('setup.recovery_confirmed', '1')")
        former = Person("FormerAdmin", admin=True, passcode=hash_passcode(FORMER_CODE), active=False)
        store.put_people([former])
        assert not store.recovery_confirmed()

        active_no_code = Person("ActiveAdmin", admin=True, passcode="", active=True)
        store.put_people([active_no_code])
        assert not store.recovery_confirmed()

        active_with_code = replace(active_no_code, passcode=hash_passcode(ACTIVE_CODE))
        store.put_people([active_with_code])
        assert store.recovery_confirmed()
    finally:
        store.db.close()


def test_controller_try_passcode_rejects_deactivated_admin_and_accepts_active_admin(qt_app: QGuiApplication) -> None:
    till = _demo_till()
    controller = Controller(till)
    try:
        controller.start("CashierOne")
        controller.go("admin")
        assert controller._lock is not None

        for digit in FORMER_CODE:
            controller.lockKey(digit)
        controller.lockOk()
        wait_for_passcode(controller)
        assert not controller._elevated
        assert controller.view["screen"] != "admin"
        assert controller._lock is not None

        for digit in ACTIVE_CODE:
            controller.lockKey(digit)
        controller.lockOk()
        wait_for_passcode(controller)
        assert controller._elevated
        assert controller.view["screen"] == "admin"
        assert controller._lock is None
    finally:
        till.close()


def test_controller_ask_admin_with_zero_active_admins_emits_message_without_crashing(qt_app: QGuiApplication) -> None:
    till = _demo_till(include_active_admin=False)
    controller = Controller(till)
    try:
        controller._ask_admin("admin")
        assert controller._lock is None
        assert controller._message == "No active account can authorize this action."
    finally:
        till.close()


def test_service_approvals_reject_deactivated_admin_and_accept_active_admin() -> None:
    till = _demo_till()
    try:
        # 1. Till.set_drawer_passcode
        attempt, _ = till.set_drawer_passcode(False, FORMER_CODE, 10.0)
        assert attempt.person is None
        assert till.drawer_passcode is True

        attempt, _ = till.set_drawer_passcode(False, ACTIVE_CODE, 10.0)
        assert attempt.person is not None and attempt.person.name == "ActiveAdmin"
        assert till.drawer_passcode is False

        # Re-enable drawer passcode for drawer event test
        attempt, _ = till.set_drawer_passcode(True, ACTIVE_CODE, 11.0)
        assert attempt.person is not None and till.drawer_passcode is True

        # 2. Till.record_drawer_event
        event, attempt, _ = till.record_drawer_event("drw-1", "no_sale", 0, "CashierOne", "Change", FORMER_CODE, 12.0)
        assert event is None and attempt.person is None

        event, attempt, _ = till.record_drawer_event("drw-2", "no_sale", 0, "CashierOne", "Change", ACTIVE_CODE, 12.0)
        assert event is not None and attempt.person is not None and attempt.person.name == "ActiveAdmin"

        # 3. Till.reverse_payments
        sale = Sale(cash_step=demo.CASH_STEP, tax=till.tax, methods=till.methods)
        sale.add(till.products["pie"])
        sale.pay_cash(100)
        attempt, _ = till.reverse_payments("rev-1", "chk-rev", "CashierOne", sale, set(), FORMER_CODE, 13.0)
        assert attempt.person is None and sale.payments

        attempt, _ = till.reverse_payments("rev-2", "chk-rev", "CashierOne", sale, set(), ACTIVE_CODE, 13.0)
        assert attempt.person is not None and attempt.person.name == "ActiveAdmin"
        assert not sale.payments

        # 4. CorrectionDesk.confirm
        sale_for_corr = Sale(cash_step=demo.CASH_STEP, tax=till.tax, methods=till.methods)
        sale_for_corr.add(till.products["pie"])
        sale_for_corr.pay_cash(sale_for_corr.cash_due)
        sale_num = till.complete("chk-corr", "CashierOne", sale_for_corr)
        desk = CorrectionDesk(till)
        desk.open(sale_num)
        desk.choose_method("Debit")
        desk.set_reason("Wrong button")

        attempt, _ = desk.confirm("CashierOne", FORMER_CODE, 14.0)
        assert attempt.person is None and not desk.done

        attempt, _ = desk.confirm("CashierOne", ACTIVE_CODE, 14.0)
        assert attempt.person is not None and attempt.person.name == "ActiveAdmin"
        assert desk.done

        # 5. InvoiceService.mark_paid
        inv_sale = Sale(cash_step=demo.CASH_STEP, tax=till.tax, methods=till.methods)
        inv_sale.add(till.products["pie"])
        inv_sale.pay_invoice(inv_sale.due, "Oak Bakery")
        inv_num = till.complete("chk-inv", "CashierOne", inv_sale)
        invoices = InvoiceService(till, demo.CASH_STEP)
        invoice = invoices.book.invoice(inv_num)
        assert invoice is not None

        ok, attempt, _ = invoices.mark_paid("inv-pay-1", invoice, CASH, "Paid", "CashierOne", FORMER_CODE, 15.0)
        assert not ok and attempt.person is None

        ok, attempt, _ = invoices.mark_paid("inv-pay-2", invoice, CASH, "Paid", "CashierOne", ACTIVE_CODE, 15.0)
        assert ok and attempt.person is not None and attempt.person.name == "ActiveAdmin"

        # 6. PayoutService.pay
        payouts = PayoutService(till, demo.CASH_STEP)
        kind_id = payouts.put_kind(PayeeKind(0, "Suppliers"))
        payee_id = payouts.put_payee(Payee(0, kind_id, "Valley Dairy"))
        order = Order(payee_id, 1500, PAYOUT_CASH)

        paid, attempt, _ = payouts.pay("pay-1", order, "CashierOne", FORMER_CODE, 16.0)
        assert paid is None and attempt.person is None

        paid, attempt, _ = payouts.pay("pay-2", order, "CashierOne", ACTIVE_CODE, 16.0)
        assert paid is not None and attempt.person is not None and attempt.person.name == "ActiveAdmin"
    finally:
        till.close()


def test_fallback_actor_attribution_never_selects_deactivated_admin(qt_app: QGuiApplication) -> None:
    till = _demo_till()
    controller = Controller(till)
    try:
        active_admin = till.people["ActiveAdmin"]
        verified = (Attempt(person=active_admin), "")
        controller._elevated = True
        controller._clerk = ""

        # 1. Drawer fallback actor (_record_drawer)
        controller._drawer_action = DrawerAction("no_sale", reason="Make change")
        attempt, _ = controller._record_drawer("", verified=verified)
        assert attempt.person is active_admin
        drawer_clerks = [row[0] for row in till.store.db.execute("SELECT clerk FROM cash_drawer_event").fetchall()]
        assert drawer_clerks == ["ActiveAdmin"]

        # 2. Invoice fallback actor (_record_invoice)
        inv_sale = Sale(cash_step=demo.CASH_STEP, tax=till.tax, methods=till.methods)
        inv_sale.add(till.products["pie"])
        inv_sale.pay_invoice(inv_sale.due, "Pine Roasters")
        inv_num = till.complete("chk-inv-fallback", "CashierOne", inv_sale)
        controller._screen = "invoices"
        controller._invoices.look_at(inv_num)
        controller._invoices.start_paying()
        controller._invoices.choose_way(CASH)
        attempt, _ = controller._record_invoice(verified)
        assert attempt.person is active_admin
        inv_clerks = [row[0] for row in till.store.db.execute("SELECT clerk FROM invoice_payment").fetchall()]
        assert inv_clerks == ["ActiveAdmin"]

        # 3. Payout fallback actor (_record_payout)
        kind_id = controller._payout_service.put_kind(PayeeKind(0, "Suppliers"))
        payee_id = controller._payout_service.put_payee(Payee(0, kind_id, "Cedar Mill"))
        controller._screen = "payouts"
        controller._payouts.choose_payee(payee_id)
        controller._payouts.typed = "20.00"
        controller._payouts.pay_from(PAYOUT_CASH)
        controller._payouts.review()
        attempt, _ = controller._record_payout(verified)
        assert attempt.person is active_admin
        assert controller._payouts.done is not None
        assert controller._payouts.done.clerk == "ActiveAdmin"
    finally:
        till.close()
