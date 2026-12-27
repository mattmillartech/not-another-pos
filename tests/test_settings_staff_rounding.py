"""Settings: shop name, staff roster, and cash rounding in trial and demo mode."""

from __future__ import annotations

from pathlib import Path

from napos import demo
from napos.__main__ import till_for
from napos.devices import ReceiptPrinterSimulator
from napos.domain.payouts import Payee, PayeeKind
from napos.services.till import Till
from napos.ui.controller import Controller, demo_till


def _enter_setup(controller: Controller, code: str) -> None:
    for digit in code:
        controller.setupKey(digit)
    controller.setupOk()


def _enter_lock(controller: Controller, code: str) -> None:
    for digit in code:
        controller.lockKey(digit)
    controller.lockOk()


def _type_name(controller: Controller, text: str) -> None:
    for ch in text:
        controller.nameKey(ch)
    controller.nameOk()


def _clear_and_type(controller: Controller, text: str) -> None:
    while controller.view["naming"]["text"]:
        controller.nameBack()
    _type_name(controller, text)


def _complete_trial_setup(controller: Controller, code: str = "1234") -> None:
    controller.setupToggleConfirm()
    _enter_setup(controller, code)
    _enter_setup(controller, code)


def _open_admin(controller: Controller, screen: str, code: str = "1234") -> None:
    controller.go(screen)
    if controller.view["lock"]:
        _enter_lock(controller, code)
    assert controller.view["screen"] == screen


def test_fresh_trial_seeds_only_admin_and_defaults_to_no_rounding(tmp_path: Path) -> None:
    till = till_for(["--trial", str(tmp_path)])
    assert isinstance(till, Till)
    try:
        assert till.clerks() == []
        assert [p.name for p in till.admins()] == ["Admin"]
        assert till.cash_step == 1
        assert till.shop_name != demo.SHOP

        controller = Controller(till)
        assert controller.view["screen"] == "setup"
        _complete_trial_setup(controller)
        assert controller.view["screen"] == "start"
        assert controller.view["clerks"] == []
        assert controller.view["cashStep"] == 1
        assert "No active clerks" in controller.view["staffSummary"]
    finally:
        till.close()


def test_shop_name_updates_headers_receipts_and_persists_across_restarts(tmp_path: Path) -> None:
    till = till_for(["--trial", str(tmp_path)])
    assert isinstance(till, Till)
    printer = ReceiptPrinterSimulator()
    controller = Controller(till, printer=printer)
    _complete_trial_setup(controller)

    _open_admin(controller, "settings")
    controller.renameShop()
    assert controller.view["naming"]["title"] == "Shop name"
    _clear_and_type(controller, "green valley farmstand")
    assert controller.view["shop"] == "Green valley farmstand"

    # Add a clerk and ring up a sale to verify Sell, Saved, and printed receipt
    controller.go("staff")
    controller.staffAdd()
    _type_name(controller, "jordan")
    controller.go("start")
    assert controller.view["shop"] == "Green valley farmstand"
    controller.start("Jordan")
    assert controller.view["screen"] == "sell"
    assert controller.view["shop"] == "Green valley farmstand"

    controller.tap("soap")  # $5.99
    controller.go("pay")
    controller.quickCash(0)
    controller.acceptCash()
    assert controller.view["screen"] == "saved"
    assert controller.view["shop"] == "Green valley farmstand"
    assert controller._last_receipt[0] == "Green valley farmstand"
    assert not any("Cash rounding" in line for line in controller._last_receipt)
    till.close()

    # Reopen trial database and confirm persistence
    again = till_for(["--trial", str(tmp_path)])
    assert isinstance(again, Till)
    try:
        assert again.shop_name == "Green valley farmstand"
        assert again.clerks() == ["Jordan"]
        reopened = Controller(again)
        assert reopened.view["shop"] == "Green valley farmstand"
    finally:
        again.close()


def test_cash_rounding_switches_across_sales_refunds_payouts_and_invoices(tmp_path: Path) -> None:
    till = till_for(["--trial", str(tmp_path)])
    assert isinstance(till, Till)
    printer = ReceiptPrinterSimulator()
    controller = Controller(till, printer=printer)
    _complete_trial_setup(controller)
    till.add_clerk("Jordan")
    controller.start("Jordan")

    # Default step=1: $5.99 soap -> exact $5.99, no rounding line
    controller.tap("soap")
    controller.go("pay")
    assert controller.view["pay"]["cashDue"] == "$5.99"
    controller.quickCash(0)
    controller.acceptCash()
    assert not any("Cash rounding" in line for line in controller._last_receipt)
    controller.newSale()

    # Switch to 10-cent rounding in Settings -> refreshes active services
    _open_admin(controller, "settings")
    controller.setCashStep(10)
    assert controller.view["cashStep"] == 10
    assert controller.sale.cash_step == 10
    assert controller._desk.cash_step == 10
    assert controller._payout_service.cash_step == 10
    assert controller._invoice_service.cash_step == 10

    # Sale with 10-cent rounding: $5.99 rounds to $6.00 (+$0.01 rounding)
    controller.go("sell")
    controller.tap("soap")
    controller.go("pay")
    assert controller.view["pay"]["cashDue"] == "$6.00"
    controller.quickCash(0)
    controller.acceptCash()
    assert any("Cash rounding" in line for line in controller._last_receipt)
    sale_number = controller.view["saved"]["receipt"]
    controller.newSale()

    # Refund uses 10-cent rounding
    _open_admin(controller, "refund")
    controller.refundOpen(sale_number)
    controller.refundAll(True)
    assert {"label": "Cash", "amount": "$6.00"} in controller.view["refund"]["gives"]

    # Switch to 5-cent rounding -> invoice & payout use 5-cent rounding
    controller.go("settings")
    controller.setCashStep(5)
    assert controller._invoice_service.cash_step == 5
    assert controller._payout_service.cash_step == 5

    # Payout cash rounding check ($1.03 -> $1.05 at step=5)
    kind_id = controller._payout_service.put_kind(PayeeKind(0, "Staff"))
    payee_id = controller._payout_service.put_payee(Payee(0, kind_id, "Jordan"))
    controller.go("payouts")
    controller.payoutKind(kind_id)
    controller.payoutPayee(payee_id)
    controller.payoutRate(0)
    for digit in "1.03":
        controller.key(digit)
    assert controller.view["payouts"]["paid"] == "$1.05"

    # Invoice cash rounding check ($5.99 -> $6.00 at step=5, $5.99 at step=1)
    controller.go("sell")
    controller.tap("soap")  # $5.99
    controller.go("pay")
    controller.sale.pay_invoice(controller.sale.due, "Pat")
    controller._finish_or_stay(0)
    inv_number = controller.view["saved"]["receipt"]
    controller.newSale()
    _open_admin(controller, "invoices")
    controller.invoiceLook(inv_number)
    controller.invoicePay()
    controller.invoiceWay("Cash")
    assert "$6.00" in controller.view["invoices"]["take"]

    controller.go("settings")
    controller.setCashStep(1)
    controller.go("invoices")
    controller.invoiceLook(inv_number)
    controller.invoicePay()
    controller.invoiceWay("Cash")
    assert "$5.99" in controller.view["invoices"]["take"]
    till.close()

    # Persists across restart
    again = till_for(["--trial", str(tmp_path)])
    assert isinstance(again, Till)
    try:
        assert again.cash_step == 1
    finally:
        again.close()


def test_unfinished_checkout_retains_recorded_cash_step_when_setting_changes(tmp_path: Path) -> None:
    till = till_for(["--trial", str(tmp_path)])
    assert isinstance(till, Till)
    controller = Controller(till)
    _complete_trial_setup(controller)
    till.add_clerk("Jordan")

    # Set rounding to 5 cents and start a part-paid checkout
    _open_admin(controller, "settings")
    controller.setCashStep(5)
    controller.go("start")
    controller.start("Jordan")
    controller.tap("soap")  # $5.99
    controller.go("pay")
    controller.payMode("others")
    for digit in "1.00":
        controller.key(digit)
    controller.stageCard("Debit")
    controller.startCard()
    controller.cardResult("approved")
    assert controller.sale.frozen and controller.sale.cash_step == 5

    # Change rounding to 1 cent in Settings while checkout is frozen on screen
    _open_admin(controller, "settings")
    controller.setCashStep(1)
    assert till.cash_step == 1
    assert controller.sale.cash_step == 5  # unfinished checkout keeps its recorded step
    till.close()

    # Reopen after simulated restart: pending_checkout still retains cash_step=5 even though till.cash_step=1
    again = till_for(["--trial", str(tmp_path)])
    assert isinstance(again, Till)
    try:
        assert again.cash_step == 1
        assert again.pending is not None and again.pending.sale.cash_step == 5
        reopened = Controller(again)
        reopened.start("Jordan")
        assert reopened.view["screen"] == "pay"
        assert reopened.sale.cash_step == 5
        assert reopened.view["pay"]["cashDue"] == "$5.00"  # $4.99 remaining rounded to 5 cents
    finally:
        again.close()


def test_staff_management_guardrails_history_and_paging(tmp_path: Path) -> None:
    till = till_for(["--trial", str(tmp_path)])
    assert isinstance(till, Till)
    controller = Controller(till)
    _complete_trial_setup(controller)

    # Add clerk, set/change/remove passcode, rename, and sell
    _open_admin(controller, "staff")
    controller.staffPick("Admin")
    assert controller.view["staff"]["one"]["toggleBlocked"] == "The last admin account cannot be switched off."
    controller.staffToggleActive()
    assert till.people["Admin"].active

    controller.staffAdd()
    _type_name(controller, "casey")
    assert till.clerks() == ["Casey"]
    controller.choosePasscode("Casey")
    _enter_lock(controller, "4321")
    _enter_lock(controller, "4321")
    assert till.people["Casey"].passcode != ""
    controller.removePasscode("Casey")
    assert till.people["Casey"].passcode == ""

    # Ring up a sale as Casey
    controller.go("start")
    controller.start("Casey")
    controller.tap("coffee")
    controller.go("pay")
    controller.quickCash(0)
    controller.acceptCash()
    controller.newSale()

    # Start an unpaid basket as Casey -> deactivation must be blocked
    controller.tap("tea")
    _open_admin(controller, "staff")
    controller.staffPick("Casey")
    assert "unpaid basket" in controller.view["staff"]["one"]["toggleBlocked"]
    controller.staffToggleActive()
    assert till.people["Casey"].active

    # Renaming Casey updates active session & Start screen, preserves historical sale clerk name
    controller.staffRename()
    _clear_and_type(controller, "morgan")
    assert controller.view["clerk"] == "Morgan"
    assert till.clerks() == ["Morgan"]
    assert till.recent_sales(5, 0)[0][2] == "Casey"  # past sale keeps original name

    # Clear basket -> deactivation is now allowed and clears signed-in clerk
    controller.go("sell")
    controller.clear()
    _open_admin(controller, "staff")
    controller.staffPick("Morgan")
    assert controller.view["staff"]["one"]["toggleBlocked"] == ""
    controller.staffToggleActive()
    assert not till.people["Morgan"].active
    assert till.clerks() == []
    controller.go("sell")
    assert controller.view["screen"] == "start"  # deactivated clerk cannot return to Sell

    # Add 9 clerks -> verify paging on StartScreen (4/page) and StaffScreen (8/page)
    for number in range(1, 10):
        till.add_clerk(f"Clerk {number:02d}")
    controller.go("start")
    assert controller.view["clerkPages"] == 3
    assert len(controller.view["startClerks"]) == 4
    controller.turnClerks(1)
    assert controller.view["clerkPage"] == 1
    assert controller.view["startClerks"][0] == "Clerk 05"

    _open_admin(controller, "staff")
    assert controller.view["staff"]["pages"] == 2
    assert len(controller.view["staff"]["rows"]) == 8
    controller.staffTurn(1)
    assert controller.view["staff"]["page"] == 1
    till.close()


def test_demo_mode_keeps_demo_stall_demo_clerks_and_5_cent_rounding() -> None:
    till = demo_till()
    controller = Controller(till)
    assert not till.saves
    assert controller.view["shop"] == demo.SHOP == "Demo Stall"
    assert controller.view["clerks"] == demo.CLERKS
    assert controller.view["cashStep"] == demo.CASH_STEP == 5
    assert controller.sale.cash_step == 5
