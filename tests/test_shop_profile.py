"""Shop profile, receipt header/footer, cash rounding, ShopScreen, and first-run setup tests."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from pathlib import Path

import pytest
from trial import wait_for_passcode

from napos import demo
from napos.__main__ import till_for
from napos.devices import DeviceError
from napos.devices.base import DeviceStatus
from napos.domain.payouts import CASH as PAYOUT_CASH
from napos.domain.payouts import Order, Payee, PayeeKind
from napos.domain.receipt import (
    ReceiptLine,
    format_gift_receipt,
    format_gift_receipt_line,
    format_gift_receipt_lines,
    format_receipt,
    format_receipt_line,
    format_receipt_lines,
    sample_receipt,
)
from napos.domain.sale import Sale
from napos.domain.shop import ShopProfile
from napos.services.till import Till
from napos.ui.controller import ADMIN_SCREENS, Controller


class FakePrinter:
    def __init__(self) -> None:
        self.printed: list[tuple[str, ...]] = []

    def status(self) -> DeviceStatus:
        return DeviceStatus(name="Fake", connected=True, simulated=True)

    def print_receipt(self, lines: tuple[str, ...], *, reprint: bool = False) -> None:
        self.printed.append(lines)

    def close(self) -> None:
        pass


def _type_setup_code(controller: Controller, code: str) -> None:
    for digit in code:
        controller.setupKey(digit)
    controller.setupOk()
    wait_for_passcode(controller)


def _type_lock(controller: Controller, code: str) -> None:
    for digit in code:
        controller.lockKey(digit)
    controller.lockOk()
    wait_for_passcode(controller)


def _type_name(controller: Controller, text: str) -> None:
    while controller.view["naming"]["text"]:
        controller.nameBack()
    for ch in text:
        if ch.isupper():
            controller.nameShift()
            controller.nameKey(ch.lower())
        else:
            controller.nameKey(ch)
    controller.nameOk()


# ----- Domain: ShopProfile & format_receipt -----


def test_shop_profile_validation_and_normalization() -> None:
    profile = ShopProfile(
        name="  Maple   Street Bakery ",
        receipt_header="  142 Maple St \n\n  (555) 014-2890  ",
        receipt_footer="  Returns within 14 days  ",
        cash_step=1,
    )
    profile.check()
    clean = profile.normalized()
    assert clean.name == "Maple Street Bakery"
    assert clean.header_lines == ("142 Maple St", "(555) 014-2890")
    assert clean.receipt_header == "142 Maple St\n(555) 014-2890"
    assert clean.receipt_footer == "Returns within 14 days"
    assert clean.cash_step == 1

    with pytest.raises(ValueError, match="cash rounding step"):
        ShopProfile(cash_step=2).check()

    with pytest.raises(ValueError, match="at most 2"):
        ShopProfile(receipt_header="Line 1\nLine 2\nLine 3").check()

    with pytest.raises(ValueError, match="single line"):
        ShopProfile(name="Line 1\nLine 2").check()

    with pytest.raises(ValueError, match="single line"):
        ShopProfile(receipt_footer="Line 1\nLine 2").check()


def test_format_receipt_includes_and_omits_optional_lines() -> None:
    full = ShopProfile(
        name="Maple Street Bakery",
        receipt_header="142 Maple St\n(555) 014-2890",
        receipt_footer="Returns within 14 days with receipt",
        cash_step=1,
    )
    item = format_receipt_line(ReceiptLine("Coffee", "", 1000, 0, 0, "", False, 275))
    lines = format_receipt(
        full,
        number=42,
        clerk="Alex",
        when="2026-12-27 14:20",
        lines=[item],
        total=275,
        tax_total=25,
        discounts=50,
        rounding=0,
        payments=(("Cash", 300, ""),),
        change=25,
    )
    assert lines[0] == "Maple Street Bakery"
    assert lines[1] == "142 Maple St"
    assert lines[2] == "(555) 014-2890"
    assert lines[3] == "Receipt #42  \u00b7  Alex"
    assert "Discounts, taken off above  $0.50" in lines
    assert "Tax, included above  $0.25" in lines
    assert lines[-1] == "Returns within 14 days with receipt"

    minimal = ShopProfile(name="Corner Shop", receipt_header="", receipt_footer="", cash_step=1)
    min_lines = format_receipt(
        minimal,
        number=1,
        clerk="Sam",
        when="2026-12-27 14:20",
        lines=[item],
        total=275,
        payments=(("Cash", 275, ""),),
    )
    assert min_lines[0] == "Corner Shop"
    assert min_lines[1] == "Receipt #1  \u00b7  Sam"
    assert min_lines[-1] == "Cash  $2.75"
    assert "" not in min_lines

    preview_1 = sample_receipt(ShopProfile(name="Bakery", cash_step=1))
    assert not any(line.startswith("Cash rounding") for line in preview_1)
    preview_10 = sample_receipt(ShopProfile(name="Bakery", cash_step=10))
    assert "Cash rounding  $0.05" in preview_10
    assert "Change  $0.70" in preview_10


def test_format_gift_receipt_omits_prices_balances_tax_and_tenders() -> None:
    profile = ShopProfile(
        name="Maple Street Bakery",
        receipt_header="42 High Street\n(555) 014-2890",
        receipt_footer="Thank you for shopping local.",
        cash_step=5,
    )
    piece = ReceiptLine("Sourdough loaf", "", 1000, 0, 0, "", False, 850, tax_exempt=True)
    packed = ReceiptLine(
        "House roast coffee",
        "",
        12000,
        0,
        0,
        "",
        False,
        3200,
        note="Agreed $19.50 price match for Morgan Ellis 555-0199",
        pack_name="box",
        pack_size=6,
    )
    weighed = ReceiptLine(
        "Honeycrisp apples",
        "kg",
        1500,
        1600,
        100,
        "preset",
        True,
        750,
        note="Hold at counter",
        tax_exempt=True,
    )
    gift_card = ReceiptLine(
        "Gift card",
        "",
        1000,
        0,
        0,
        "",
        False,
        5000,
        detail="Card ****1234  \u00b7  Balance $50.00",
    )

    assert format_gift_receipt_line(piece) == "Sourdough loaf  \u00d7 1"
    packed_line = format_gift_receipt_line(packed)
    assert packed_line == "House roast coffee  \u00d7 12 (2 box)"
    assert "$" not in packed_line
    weighed_line = format_gift_receipt_line(weighed)
    assert "Honeycrisp apples" in weighed_line
    assert "Net 1.5 kg" in weighed_line
    assert "Gross 1.6 kg" in weighed_line
    assert "Tare 0.1 kg" in weighed_line
    assert "Typed" in weighed_line
    assert "Tax-exempt" not in weighed_line
    assert "$" not in weighed_line
    assert format_gift_receipt_line(gift_card) == "Gift card  \u00d7 1"

    # Normal receipt lines keep per-line notes intact; gift receipt lines omit all ordinary line notes.
    standard_lines = format_receipt_lines((piece, packed, weighed, gift_card))
    assert " Note: Agreed $19.50 price match for Morgan Ellis 555-0199" in standard_lines
    assert " Note: Hold at counter" in standard_lines

    formatted_lines = format_gift_receipt_lines((piece, packed, weighed, gift_card))
    assert len(formatted_lines) == 4
    assert all("Note:" not in line for line in formatted_lines)

    receipt = format_gift_receipt(
        profile,
        number=104,
        clerk="Alex",
        when="2026-12-27 14:20",
        lines=formatted_lines,
        prefix=("TRIAL: not a real sale",),
    )
    assert receipt[0] == "TRIAL: not a real sale"
    assert receipt[1] == "Maple Street Bakery"
    assert receipt[2] == "42 High Street"
    assert receipt[3] == "(555) 014-2890"
    assert receipt[4] == "GIFT RECEIPT"
    assert receipt[5] == "Receipt #104  \u00b7  Alex"
    assert receipt[6] == "2026-12-27 14:20"
    assert receipt[-1] == "Thank you for shopping local."

    joined = "\n".join(receipt)
    for forbidden in (
        "$",
        "Total",
        "Discount",
        "Tax",
        "Cash",
        "Change",
        "Customer",
        "Balance",
        "****1234",
        "Note:",
        "Agreed",
        "19.50",
        "Morgan Ellis",
        "555-0199",
        "Hold at counter",
    ):
        assert forbidden not in joined, f"Unexpected {forbidden!r} in gift receipt:\n{joined}"


# ----- Demo vs Trial defaults and first-run setup -----


def test_demo_seeds_demo_stall_and_five_cent_step() -> None:
    controller = Controller()
    assert controller.till.shop_profile == ShopProfile(name=demo.SHOP, cash_step=demo.CASH_STEP)
    assert controller.view["shop"] == "Demo Stall"
    assert controller.sale.cash_step == 5
    assert "shop" in ADMIN_SCREENS


def test_trial_first_run_setup_captures_shop_name_and_rounding_and_persists(tmp_path: Path) -> None:
    till = till_for(["--trial", str(tmp_path)])
    assert isinstance(till, Till)
    assert till.shop_profile == ShopProfile(name="", receipt_header="", receipt_footer="", cash_step=1)

    controller = Controller(till)
    assert controller.view["screen"] == "setup"
    assert controller.view["setup"]["shopName"] == ""
    assert controller.view["setup"]["cashStep"] == 1
    assert controller.view["shop"] != "Demo Stall"

    # Set shop name via touch keyboard overlay
    controller.setupEditShopName()
    assert controller.view["naming"]["title"] == "Shop name"
    assert not controller.view["naming"]["admin"]
    _type_name(controller, "Maple Street Bakery")
    assert controller.view["setup"]["shopName"] == "Maple Street Bakery"

    # Toggle rounding to 5c and back to 1c
    controller.setupCashStep(5)
    assert controller.view["setup"]["cashStep"] == 5
    controller.setupCashStep(1)
    assert controller.view["setup"]["cashStep"] == 1

    # Complete setup
    controller.setupToggleConfirm()
    _type_setup_code(controller, "4821")
    _type_setup_code(controller, "4821")
    assert controller.view["screen"] == "start"
    assert controller.view["shop"] == "Maple Street Bakery"
    assert controller.till.shop_profile == ShopProfile(name="Maple Street Bakery", cash_step=1)
    assert controller.sale.cash_step == 1
    till.close()

    # Restart reloads persisted shop profile from encrypted setting table
    reopened = till_for(["--trial", str(tmp_path)])
    assert isinstance(reopened, Till)
    assert reopened.shop_profile == ShopProfile(name="Maple Street Bakery", cash_step=1)
    controller2 = Controller(reopened)
    assert controller2.view["screen"] == "start"
    assert controller2.view["shop"] == "Maple Street Bakery"
    assert controller2.sale.cash_step == 1
    reopened.close()


# ----- ShopScreen editing, live preview, test print, and printed sale receipts -----


def test_shop_screen_edits_preview_and_printed_receipts(tmp_path: Path) -> None:
    till = till_for(["--trial", str(tmp_path)])
    assert isinstance(till, Till)
    till.complete_setup("1234", shop=ShopProfile(name="Initial Shop", cash_step=1))
    printer = FakePrinter()
    controller = Controller(till, printer=printer)
    controller.now = lambda: datetime(2026, 12, 27, 14, 20).timestamp()
    controller.start("Alex")

    # Open Shop & receipts via admin passcode
    controller.go("shop")
    assert controller.view["lock"]["title"] == "Admin passcode"
    _type_lock(controller, "1234")
    assert controller.view["screen"] == "shop"

    # Edit shop name, 2 header lines, and footer
    controller.editShopName()
    _type_name(controller, "Maple Street Bakery")
    controller.editReceiptHeader(0)
    _type_name(controller, "142 Maple St")
    controller.editReceiptHeader(1)
    _type_name(controller, "(555) 014-2890")
    controller.editReceiptFooter()
    _type_name(controller, "Returns within 14 days")

    shop_view = controller.view["shopSettings"]
    assert shop_view["name"] == "Maple Street Bakery"
    assert shop_view["headerLine1"] == "142 Maple St"
    assert shop_view["headerLine2"] == "(555) 014-2890"
    assert shop_view["footer"] == "Returns within 14 days"
    assert "Maple Street Bakery\n142 Maple St\n(555) 014-2890\n" in shop_view["preview"]
    assert shop_view["preview"].endswith("Returns within 14 days")
    assert controller.view["shop"] == "Maple Street Bakery"

    # Clearing line 1 promotes line 2 without leaving a blank line
    controller.editReceiptHeader(0)
    _type_name(controller, "")
    assert controller.till.shop_profile.header_lines == ("(555) 014-2890",)
    assert controller.view["shopSettings"]["headerLine1"] == "(555) 014-2890"
    assert controller.view["shopSettings"]["headerLine2"] == ""

    # Blank shop name is rejected and leaves the modal open and name unchanged
    controller.editShopName()
    _type_name(controller, "")
    assert controller.view["naming"]["title"] == "Shop name"
    assert controller.view["naming"]["message"] == "Type a shop name."
    assert controller.till.shop_profile.name == "Maple Street Bakery"
    assert controller.view["shopSettings"]["name"] == "Maple Street Bakery"
    _type_name(controller, "   ")
    assert controller.view["naming"]["message"] == "Type a shop name."
    assert controller.till.shop_profile.name == "Maple Street Bakery"
    controller.nameCancel()
    assert controller.view["naming"] == {}

    # Complete a real sale and inspect printed receipt
    controller.go("sell")
    controller.tap("coffee")
    controller.go("pay")
    controller.key("2")
    controller.key(".")
    controller.key("7")
    controller.key("5")
    controller.acceptCash()
    assert controller.view["screen"] == "saved"
    assert controller._last_receipt[0] == "Maple Street Bakery"
    assert controller._last_receipt[1] == "(555) 014-2890"
    assert controller._last_receipt[-1] == "Returns within 14 days"
    assert "Demo Stall" not in "\n".join(controller._last_receipt)
    till.close()


# ----- 1-cent exact cash across sales, refunds, invoices, payouts & mid-day step change -----


def test_one_cent_rounding_allows_exact_cent_cash_across_workflows(tmp_path: Path) -> None:
    till = till_for(["--trial", str(tmp_path)])
    assert isinstance(till, Till)
    till.complete_setup("1234", shop=ShopProfile(name="Penny Mart", cash_step=1))
    controller = Controller(till)
    controller.start("Alex")

    # 1. Sale with 1-cent exact cash ($5.99 Soap bar)
    controller.tap("soap")
    controller.go("pay")
    for ch in "5.99":
        controller.key(ch)
    assert controller.view["pay"]["hint"] == ""
    assert controller.view["pay"]["canAccept"]
    controller.acceptCash()
    assert controller.view["screen"] == "saved"
    assert controller.view["saved"]["receipt"] == "1"

    # 2. Refund with 1-cent cash step
    controller.go("refund")
    _type_lock(controller, "1234")
    quotes = till.quotes(1, [1000], False)
    assert quotes[0].handover.cash == 599

    # 3. Invoice cash payment with 1-cent step (no rounding)
    controller.go("sell")
    controller.newSale()
    controller.tap("soap")
    controller.go("pay")
    controller.payMode("others")
    controller.paying.payInvoice()
    controller.paying.invoiceTypeCustomer()
    _type_name(controller, "Pat")
    controller.paying.acceptInvoice()
    if controller.view["lock"]:
        _type_lock(controller, "1234")
    assert controller.view["screen"] == "saved"
    invoices = controller._invoice_service.book.invoices(owed=True, limit=10)
    assert len(invoices) == 1
    assert controller._invoice_service.to_take(invoices[0], "cash") == 599

    # 4. Payout with 1-cent step (no rounding)
    kind = controller._payout_service.put_kind(PayeeKind(0, "Staff", False))
    payee = controller._payout_service.put_payee(Payee(0, kind, "Alex"))
    payout, _attempt, problem = controller._payout_service.pay(
        "p1",
        Order(payee_id=payee, amount=599, source=PAYOUT_CASH, note="exact"),
        "Alex",
        "1234",
        1000.0,
    )
    assert not problem and payout is not None
    assert payout.paid == 599
    till.close()


def test_changing_cash_step_mid_day_preserves_active_checkout_and_updates_services(tmp_path: Path) -> None:
    till = till_for(["--trial", str(tmp_path)])
    assert isinstance(till, Till)
    till.complete_setup("1234", shop=ShopProfile(name="Midday Shop", cash_step=5))
    controller = Controller(till)
    controller.start("Alex")

    # Start an active sale under 5c rounding
    controller.tap("soap")  # $5.99
    assert controller.sale.cash_step == 5
    assert controller.sale.cash_due == 600

    # Change rounding to 1c mid-day via ShopScreen
    controller.go("shop")
    _type_lock(controller, "1234")
    controller.setCashStep(1)
    assert controller.till.shop_profile.cash_step == 1

    # Nothing is paid on the basket yet, so it takes the new rounding
    assert controller.sale.cash_step == 1
    assert controller.sale.cash_due == 599

    # Refund, payout, and invoice services immediately use the new 1c step
    assert controller._payout_service.cash_step == 1
    assert controller._invoice_service.cash_step == 1

    # Completing the active sale creates a new empty sale with the updated 1c step
    controller.go("sell")
    controller.go("pay")
    controller.quickCash(0)
    controller.acceptCash()
    assert controller.view["screen"] == "saved"
    controller.newSale()
    assert isinstance(controller.sale, Sale)
    assert controller.sale.cash_step == 1

    # A sale with money on it keeps the rounding it was started with
    controller.tap("soap")
    controller.sale.start_card("Debit", 100)
    controller.till.set_shop_profile(replace(controller.till.shop_profile, cash_step=10))
    controller._apply_cash_step()
    assert controller.sale.cash_step == 1
    till.close()


# ----- ShopScreen test receipt printing -----


def _open_shop_controller(tmp_path: Path, *, printer: FakePrinter | None = None) -> tuple[Till, Controller]:
    till = till_for(["--trial", str(tmp_path)])
    assert isinstance(till, Till)
    till.complete_setup(
        "1234",
        shop=ShopProfile(
            name="Maple Street Bakery",
            receipt_header="142 Maple St",
            receipt_footer="Thank you!",
            cash_step=1,
        ),
    )
    controller = Controller(till, printer=printer)
    controller.now = lambda: datetime(2026, 12, 27, 14, 20).timestamp()
    controller.start("Alex")
    return till, controller


def test_print_test_receipt_success_errors_and_duplicate_tap_suppression(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    printer = FakePrinter()
    till, controller = _open_shop_controller(tmp_path, printer=printer)
    try:
        controller.go("shop")
        _type_lock(controller, "1234")
        assert controller.view["screen"] == "shop"
        assert controller.view["shopSettings"]["printing"] is False

        dispatched = []
        preview_calls = 0
        original_preview = controller.shop._shop_preview_lines

        def spy_preview() -> tuple[str, ...]:
            nonlocal preview_calls
            preview_calls += 1
            return original_preview()

        monkeypatch.setattr(controller.shop, "_shop_preview_lines", spy_preview)
        monkeypatch.setattr(controller, "_run_off_thread", lambda work, done: dispatched.append((work, done)))

        # First tap dispatches work, sets printing=True, and suppresses duplicate taps.
        expected_lines = original_preview()
        preview_calls = 0
        controller.printTestReceipt()
        assert controller.view["shopSettings"]["printing"] is True
        assert len(dispatched) == 1
        calls_after_first_tap = preview_calls
        assert calls_after_first_tap >= 1

        # Repeated tap while printing is ignored without regenerating preview lines.
        controller.printTestReceipt()
        assert len(dispatched) == 1
        assert preview_calls == calls_after_first_tap

        # Running the dispatched work sends the preview lines to the printer.
        work, done = dispatched[0]
        work()
        assert printer.printed == [expected_lines]

        # Completing without error clears printing state and emits Good status.
        done(None, None)
        assert controller.view["shopSettings"]["printing"] is False
        assert controller.view["message"] == "Test receipt sent to printer."
        assert controller.view["messageGood"] is True

        # DeviceError surfaces the device error message directly.
        controller.printTestReceipt()
        assert len(dispatched) == 2
        dispatched[1][1](None, DeviceError("Out of paper."))
        assert controller.view["shopSettings"]["printing"] is False
        assert controller.view["message"] == "Out of paper."
        assert controller.view["messageGood"] is False

        # Generic exceptions fall back to the test receipt failure message.
        controller.printTestReceipt()
        assert len(dispatched) == 3
        dispatched[2][1](None, RuntimeError("unexpected"))
        assert controller.view["shopSettings"]["printing"] is False
        assert controller.view["message"] == "The test receipt did not print."
        assert controller.view["messageGood"] is False
    finally:
        till.close()
        controller.close()


@pytest.mark.parametrize("return_to_shop", [False, True])
def test_print_test_receipt_ignores_stale_callback_after_navigation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, return_to_shop: bool
) -> None:
    printer = FakePrinter()
    till, controller = _open_shop_controller(tmp_path, printer=printer)
    try:
        controller.go("shop")
        _type_lock(controller, "1234")

        callbacks = []
        with monkeypatch.context() as patch:
            patch.setattr(controller, "_run_off_thread", lambda work, done: callbacks.append(done))
            controller.printTestReceipt()
        assert controller.view["shopSettings"]["printing"] is True
        assert len(callbacks) == 1

        controller.go("sell")
        if return_to_shop:
            controller.go("shop")
            _type_lock(controller, "1234")
            assert controller.view["shopSettings"]["printing"] is False

        controller._emit("A newer message")
        callbacks[0](None, None)
        assert controller.view["message"] == "A newer message"
    finally:
        till.close()
        controller.close()


def test_print_test_receipt_guards_reject_without_generating_preview_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Rejected when on another screen (unauthenticated) or elevated on another screen.
    printer = FakePrinter()
    till, controller = _open_shop_controller(tmp_path, printer=printer)
    try:
        dispatched = []
        preview_calls = 0
        original_preview = controller.shop._shop_preview_lines

        def spy_preview() -> tuple[str, ...]:
            nonlocal preview_calls
            preview_calls += 1
            return original_preview()

        monkeypatch.setattr(controller.shop, "_shop_preview_lines", spy_preview)

        def call_print_captured() -> None:
            with monkeypatch.context() as patch:
                patch.setattr(controller, "_run_off_thread", lambda work, done: dispatched.append((work, done)))
                controller.printTestReceipt()

        # Unauthenticated on sell screen.
        assert controller.view["screen"] == "sell"
        call_print_captured()
        assert dispatched == []
        assert preview_calls == 0

        # Unauthenticated while lock prompt for shop is shown.
        controller.go("shop")
        assert controller.view["lock"]["title"] == "Admin passcode"
        call_print_captured()
        assert dispatched == []
        assert preview_calls == 0

        # Elevated on another admin screen ("refund").
        _type_lock(controller, "1234")
        controller.go("refund")
        assert controller.view["screen"] == "refund"
        preview_calls = 0
        call_print_captured()
        assert dispatched == []
        assert preview_calls == 0

        # On shop screen but de-elevated.
        controller.go("shop")
        controller._elevated = False
        preview_calls = 0
        call_print_captured()
        assert dispatched == []
        assert preview_calls == 0
    finally:
        till.close()
        controller.close()

    # 2. Rejected on shop screen when no printer is configured.
    till_no_printer, controller_no_printer = _open_shop_controller(tmp_path / "no_printer", printer=None)
    try:
        controller_no_printer.go("shop")
        _type_lock(controller_no_printer, "1234")
        assert controller_no_printer.view["screen"] == "shop"
        assert controller_no_printer.view["shopSettings"]["hasPrinter"] is False

        dispatched_no_printer = []
        preview_calls_no_printer = 0
        original_preview_np = controller_no_printer.shop._shop_preview_lines

        def spy_preview_np() -> tuple[str, ...]:
            nonlocal preview_calls_no_printer
            preview_calls_no_printer += 1
            return original_preview_np()

        monkeypatch.setattr(controller_no_printer.shop, "_shop_preview_lines", spy_preview_np)
        with monkeypatch.context() as patch:
            patch.setattr(
                controller_no_printer,
                "_run_off_thread",
                lambda work, done: dispatched_no_printer.append((work, done)),
            )
            controller_no_printer.printTestReceipt()
        assert dispatched_no_printer == []
        assert preview_calls_no_printer == 0
    finally:
        till_no_printer.close()
        controller_no_printer.close()
