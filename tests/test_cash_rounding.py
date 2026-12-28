"""Cash rounding step persistence, trial/demo defaults, Settings control, and workflow propagation."""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlcipher3 import dbapi2 as sqlcipher  # type: ignore[import-untyped]
from trial import wait_for_passcode

from napos import demo
from napos.data.database import connect
from napos.data.store import Store
from napos.domain.methods import OtherMethod
from napos.domain.payouts import CASH as PAYOUT_CASH
from napos.domain.payouts import Order, Payee, PayeeKind
from napos.domain.refunds import CASH
from napos.services.till import SaveFailed, Till, open_demo, open_trial
from napos.ui.controller import Controller
from napos.ui.paying_out import demo_payees


def _unlock_admin(app: Controller, code: str = "1234") -> None:
    app.go("settings")
    if app.view["lock"]:
        for digit in code:
            app.lockKey(digit)
        app.lockOk()
        wait_for_passcode(app)
    assert app.view["screen"] == "settings" and not app.view["lock"]


def _trial_controller(folder: Path, code: str = "1234") -> Controller:
    till = open_trial(folder, demo.PRODUCTS, demo.TAX, demo.people())
    if till.needs_setup:
        till.complete_setup(code)
    app = Controller(till)
    app.start("Alex")
    return app


def test_store_cash_step_default_persistence_and_validation() -> None:
    store = Store(connect(Path(":memory:"), b"\x01" * 32))
    store.initialise(demo.PRODUCTS, demo.TAX)

    assert store.cash_step() == 1
    assert store.db.execute("SELECT value FROM setting WHERE name = 'cash.step'").fetchone() is None

    for step in (1, 5, 10):
        store.put_cash_step(step)
        assert store.cash_step() == step
        assert store.db.execute("SELECT value FROM setting WHERE name = 'cash.step'").fetchone() == (str(step),)

    for bad in (0, -5, 2, 3, 25, 100, True, False):
        with pytest.raises(ValueError):
            store.put_cash_step(bad)
    assert store.cash_step() == 10


def test_till_cash_step_loads_saves_through_writing_and_demo_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    demo_till = open_demo(demo.PRODUCTS, demo.TAX, demo.METHODS, demo.people())
    assert demo_till.cash_step == demo.CASH_STEP == 5
    assert demo_till.store.cash_step() == 5

    demo_till.set_cash_step(10)
    assert demo_till.cash_step == 10
    assert demo_till.store.cash_step() == 10

    def broken(_step: int) -> None:
        raise sqlcipher.OperationalError("disk full")

    monkeypatch.setattr(demo_till.store, "put_cash_step", broken)
    with pytest.raises(SaveFailed):
        demo_till.set_cash_step(1)
    assert demo_till.cash_step == 10


def test_demo_payees_uses_till_cash_step() -> None:
    store = Store(connect(Path(":memory:"), b"\x02" * 32))
    store.initialise(demo.PRODUCTS, demo.TAX)
    store.put_people(demo.people())
    store.put_cash_step(10)
    till = Till(store, saves=False)
    demo_payees(till)
    assert till.cash_step == 10


def test_new_trial_defaults_to_exact_cents_across_sale_refund_invoice_and_payout(tmp_path: Path) -> None:
    app = _trial_controller(tmp_path)
    try:
        assert app.till.cash_step == 1
        assert app.view["cashStep"] == 1
        assert app.sale.cash_step == 1
        assert app._invoice_service.cash_step == 1
        assert app._payout_service.cash_step == 1

        # 102-cent custom item charges exact $1.02 in cash with zero rounding
        app.sale.add_custom(102, "Custom item", "")
        assert app.sale.total == 102
        assert app.sale.cash_due == 102
        app.go("pay")
        assert app.view["pay"]["cashRounded"] is False
        assert app.view["pay"]["due"] == "$1.02"
        app.quickCash(0)
        app.acceptCash()
        assert app.view["screen"] == "saved"
        receipt = app.view["saved"]["receipt"]
        assert app.till.store.db.execute("SELECT total, rounding FROM sale WHERE id = ?", (receipt,)).fetchone() == (
            102,
            0,
        )

        # Refund of that 102-cent cash sale returns exact $1.02
        app.newSale()
        _unlock_admin(app)
        app.go("refund")
        assert app._desk.open(receipt) == ""
        app._desk.everything(True)
        quotes, err = app._desk._quotes()
        assert err == "" and quotes[0].handover.cash == 102

        # Invoice cash payment for 102 cents takes exact $1.02
        app.go("sell")
        app.sale.add_custom(102, "Invoice item", "")
        app.go("pay")
        app.sale.pay_invoice(102, "Customer A")
        app._finish_or_stay(0)
        inv_receipt = app.view["saved"]["receipt"]
        invoice = app._invoice_service.book.invoice(inv_receipt)
        assert app._invoice_service.to_take(invoice, CASH) == 102

        # Cash payout for 102 cents pays exact $1.02
        kind = app._payout_service.put_kind(PayeeKind(0, "Workers", False))
        payee = app._payout_service.put_payee(Payee(0, kind, "Sam"))
        order = Order(payee_id=payee, amount=102, source=PAYOUT_CASH)
        paid, _attempt, err = app._payout_service.pay("p-exact", order, "Alex", "1234", 0.0)
        assert paid is not None and err == "" and paid.paid == 102
    finally:
        app.till.close()


def test_shop_cash_step_requires_admin_propagates_and_persists_across_restart(tmp_path: Path) -> None:
    app = _trial_controller(tmp_path)
    try:
        assert not hasattr(app, "cycleCashStep")

        # Non-elevated call is ignored
        app.setCashStep(5)
        assert app.till.cash_step == 1

        # Add an unfrozen 102-cent item before opening Shop & receipts
        app.sale.add_custom(102, "Unfrozen item", "")
        assert app.sale.cash_due == 102

        # Add a voucher method that gives change in cash so we can verify voucher change rounding too
        voucher = OtherMethod("gift", "Gift voucher", face=500, change=True)
        app.till.put_method(voucher)
        app.sale.methods = app.till.methods

        _unlock_admin(app)
        # Wrong admin screen is ignored
        app.setCashStep(5)
        assert app.till.cash_step == 1

        app.go("shop")
        # 1 -> 5
        app.setCashStep(5)
        assert app.till.cash_step == 5
        assert app.view["cashStep"] == 5
        assert app.view["shopSettings"]["cashStep"] == 5
        assert app.sale.cash_step == 5
        assert app.sale.cash_due == 100
        assert app._payout_service.cash_step == 5
        assert app._invoice_service.cash_step == 5
        # Voucher of $5.00 paying $1.02 -> $3.98 change rounds to $4.00 at 5-cent step
        assert app.sale.offer("gift", 500).change == 400

        # 5 -> 10
        app.setCashStep(10)
        assert app.till.cash_step == 10
        assert app.sale.cash_step == 10
        assert app.sale.cash_due == 100
        assert app._payout_service.cash_step == 10
        assert app._invoice_service.cash_step == 10
        # 106-cent invoice rounds to 110 at 10-cent step
        app.go("sell")
        app.clear()
        app.clear()
        app.sale.add_custom(106, "Invoice 106", "")
        app.go("pay")
        app.sale.pay_invoice(106, "Customer B")
        app._finish_or_stay(0)
        invoice = app._invoice_service.book.invoice(app.view["saved"]["receipt"])
        assert app._invoice_service.to_take(invoice, CASH) == 110

        # Cash payout of 106 cents rounds to 110 at 10-cent step
        kind = app._payout_service.put_kind(PayeeKind(0, "Workers", False))
        payee = app._payout_service.put_payee(Payee(0, kind, "Riley"))
        paid, _attempt, err = app._payout_service.pay(
            "p-10", Order(payee_id=payee, amount=106, source=PAYOUT_CASH), "Alex", "1234", 0.0
        )
        assert paid is not None and err == "" and paid.paid == 110
    finally:
        app.till.close()

    # Restart trial till and verify 10-cent step persisted
    restarted = _trial_controller(tmp_path)
    try:
        assert restarted.till.cash_step == 10
        assert restarted.view["cashStep"] == 10
        assert restarted.sale.cash_step == 10
        assert restarted._payout_service.cash_step == 10
        assert restarted._invoice_service.cash_step == 10

        # 10 -> 1 turns rounding off via ShopScreen
        _unlock_admin(restarted)
        restarted.go("shop")
        restarted.setCashStep(1)
        assert restarted.till.cash_step == 1
        assert restarted.sale.cash_step == 1
    finally:
        restarted.till.close()


def test_changing_cash_step_does_not_alter_frozen_or_restored_checkout(tmp_path: Path) -> None:
    app = _trial_controller(tmp_path)
    try:
        # Start with 5-cent rounding and partially pay a 202-cent sale
        _unlock_admin(app)
        app.go("shop")
        app.setCashStep(5)
        assert app.till.cash_step == 5

        app.go("sell")
        app.sale.add_custom(202, "Part-paid item", "")
        app.go("pay")
        app.quickCash(100)
        app.acceptCash()
        assert app.sale.frozen is True
        assert app.sale.cash_step == 5
        assert app.sale.due == 102
        assert app.sale.cash_due == 100
        assert app.till.store.db.execute("SELECT cash_step FROM pending_checkout").fetchone() == (5,)

        # Admin changes cash rounding to 10 cents while checkout is frozen
        _unlock_admin(app)
        app.go("shop")
        app.setCashStep(10)
        assert app.till.cash_step == 10
        # Admin desks update immediately, but frozen checkout keeps cash_step == 5
        assert app._payout_service.cash_step == 10
        assert app._invoice_service.cash_step == 10
        assert app.sale.cash_step == 5
        assert app.sale.cash_due == 100
        assert app.till.store.db.execute("SELECT cash_step FROM pending_checkout").fetchone() == (5,)
    finally:
        app.till.close()

    # After restart, till uses 10 cents, while the restored pending checkout still keeps 5 cents
    restarted_till = open_trial(tmp_path, demo.PRODUCTS, demo.TAX, demo.people())
    restarted = Controller(restarted_till)
    try:
        assert restarted.till.cash_step == 10
        assert restarted.till.pending is not None
        assert restarted.till.pending.sale.cash_step == 5

        # Resume unfinished checkout as Alex and finish it
        restarted.start("Alex")
        assert restarted.sale.frozen is True
        assert restarted.sale.cash_step == 5
        assert restarted.sale.cash_due == 100

        # Even if admin changes cash step again while restored checkout is active, restored sale keeps step 5
        _unlock_admin(restarted)
        restarted.go("shop")
        restarted.setCashStep(1)
        assert restarted.till.cash_step == 1
        assert restarted.sale.cash_step == 5
        assert restarted.sale.cash_due == 100
        restarted.setCashStep(10)
        restarted.go("pay")

        # Finish the frozen checkout at its original step (5 cents), then verify the next new sale uses 10 cents
        restarted.quickCash(0)
        restarted.acceptCash()
        assert restarted.view["screen"] == "saved"
        restarted.newSale()
        assert restarted.sale.cash_step == 10
    finally:
        restarted.till.close()
