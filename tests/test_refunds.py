import random
from dataclasses import replace

import pytest

from napos.domain.money import ONE
from napos.domain.refunds import GIFT_CARD, Method, Refunded, SoldLine, Tender, line_refund, plan_refund

CASH = Method("cash")
VOUCHER = Method("voucher", denomination=500, restricted=True, same_form=True)
GIFT = Method("gift", same_form=True)
ELIGIBLE = frozenset({"voucher"})


def test_full_return_of_a_line_is_exact() -> None:
    line = SoldLine(net=1000, quantity=3000)
    first = line_refund(line, 1000)
    rest = line_refund(SoldLine(1000, 3000, returned=1000, returned_amount=first), 2000)
    assert (first, rest) == (333, 667)


def test_money_first_and_one_voucher_fewer_only_when_it_gives_more_money() -> None:
    # 34.10 paid with two 5.00 vouchers and 24.10 cash; 30.10 comes back.
    lines = [SoldLine(3010, 1000, ELIGIBLE), SoldLine(400, 1000, ELIGIBLE)]
    plan = plan_refund(lines, [Tender(VOUCHER, 1000, 2), Tender(CASH, 2410)], [1000, 0])
    usual, other = plan.choices
    assert (usual.vouchers, usual.money, usual.forfeited) == (2, 2010, 0)
    assert (other.vouchers, other.money, other.forfeited) == (1, 2410, 100)


def test_vouchers_never_stay_on_goods_they_cannot_buy() -> None:
    lines = [SoldLine(3010, 1000, ELIGIBLE), SoldLine(400, 1000)]
    plan = plan_refund(lines, [Tender(VOUCHER, 1000, 2), Tender(CASH, 2410)], [1000, 0])
    assert [(c.vouchers, c.money) for c in plan.choices] == [(2, 2010)]


def test_cash_rounding_on_the_sale_is_not_taken_from_the_customer() -> None:
    plan = plan_refund([SoldLine(1197, 1000)], [Tender(CASH, 1195)], [1000], rounding=-2)
    assert plan.choices[0].money == 1197


def test_cannot_return_more_than_was_sold() -> None:
    with pytest.raises(ValueError):
        plan_refund([SoldLine(500, 1000)], [Tender(CASH, 500)], [2000])


def _random_sale(rng: random.Random) -> tuple[list[SoldLine], list[Tender]]:
    lines = [
        SoldLine(
            rng.randrange(50, 2500), rng.choice((1000, 2000, 3000)), ELIGIBLE if rng.random() < 0.6 else frozenset()
        )
        for _ in range(rng.randrange(1, 5))
    ]
    total = sum(line.net for line in lines)
    eligible = sum(line.net for line in lines if line.eligible)
    tenders: list[Tender] = []
    count = rng.randrange(0, eligible // 500 + 2) if eligible else 0
    applied = min(count * 500, eligible)
    if applied:
        tenders.append(Tender(VOUCHER, applied, count))
    due = total - applied
    if due and rng.random() < 0.25:
        gift = rng.randrange(1, due + 1)
        tenders.append(Tender(GIFT, gift))
        due -= gift
    if due:
        tenders.append(Tender(CASH, due))
    return lines, tenders


@pytest.mark.parametrize("seed", range(20))
def test_any_run_of_returns_keeps_the_rules(seed: int) -> None:
    rng = random.Random(seed)
    for _ in range(200):
        lines, tenders = _random_sale(rng)
        cash = sum(t.applied for t in tenders if t.method == CASH)
        vouchers = sum(t.vouchers for t in tenders)
        applied = {m.key: sum(t.applied for t in tenders if t.method == m) for m in (VOUCHER, GIFT)}
        past: list[Refunded] = []
        while any(line.returned < line.quantity for line in lines):
            quantities = [rng.randrange(0, (line.quantity - line.returned) // 1000 + 1) * 1000 for line in lines]
            if not any(quantities):
                continue
            plan = plan_refund(lines, tenders, quantities, past)
            choice = rng.choice(plan.choices)
            past.append(Refunded(choice.money_parts, choice.methods))
            assert sum(p.amount for p in choice.money_parts) == choice.money
            lines = [
                SoldLine(s.net, s.quantity, s.eligible, s.returned + q, s.returned_amount + back)
                for s, q, back in zip(lines, quantities, plan.line_amounts, strict=True)
            ]
            # Everything coming back is accounted for.
            assert choice.money + sum(p.amount + p.forfeited for p in choice.methods) == plan.amount
            assert all(p.amount >= 0 and p.vouchers >= 0 and p.forfeited >= 0 for p in choice.methods)
            money_kept = cash - sum(r.money for r in past)
            assert money_kept >= 0
            back = [p for r in past for p in r.methods]
            left = {k: v - sum(p.amount + p.forfeited for p in back if p.key == k) for k, v in applied.items()}
            vouchers_left = vouchers - sum(p.vouchers for p in back)
            assert vouchers_left >= 0 and min(left.values()) >= 0
            kept = sum(s.net - s.returned_amount for s in lines)
            kept_eligible = sum(s.net - s.returned_amount for s in lines if s.eligible)
            assert left["voucher"] <= kept_eligible, f"{tenders=}\n{lines=}\n{past=}"
            assert vouchers_left * 500 + money_kept + left["gift"] >= kept, "goods kept are underpaid"
        assert money_kept == 0 and left["voucher"] == 0 and left["gift"] == 0


def test_an_invoice_is_reduced_before_any_cash_leaves() -> None:
    tenders = [Tender(Method("Cash"), 400), Tender(Method("Invoice"), 600)]
    lines = [SoldLine(500, 1000), SoldLine(500, 1000)]
    first = plan_refund(lines, tenders, [1000, 0]).choices[0]
    assert [(p.key, p.amount) for p in first.money_parts] == [("Invoice", 500)]
    lines[0] = SoldLine(500, 1000, returned=1000, returned_amount=500)
    then = plan_refund(lines, tenders, [0, 1000], [Refunded(first.money_parts)]).choices[0]
    assert [(p.key, p.amount) for p in then.money_parts] == [("Invoice", 100), ("Cash", 400)]


def test_two_cards_are_refunded_separately() -> None:
    tenders = [Tender(Method("Debit"), 500, payment=0), Tender(Method("Debit"), 500, payment=1)]
    choice = plan_refund([SoldLine(1000, 1000)], tenders, [1000]).choices[0]
    assert [(p.key, p.amount, p.payment) for p in choice.money_parts] == [("Debit", 500, 0), ("Debit", 500, 1)]


def test_two_gift_cards_are_refunded_separately() -> None:
    tenders = [Tender(Method(GIFT_CARD), 400, payment=0), Tender(Method(GIFT_CARD), 600, payment=1)]
    choice = plan_refund([SoldLine(1000, 1000)], tenders, [1000]).choices[0]
    assert [(p.key, p.amount, p.payment) for p in choice.money_parts] == [(GIFT_CARD, 400, 0), (GIFT_CARD, 600, 1)]


def test_sequential_partial_refunds_across_two_gift_cards() -> None:
    tenders = [Tender(Method(GIFT_CARD), 400, payment=0), Tender(Method(GIFT_CARD), 600, payment=1)]
    lines = [SoldLine(300, 1000), SoldLine(300, 1000), SoldLine(400, 1000)]

    first = plan_refund(lines, tenders, [1000, 0, 0]).choices[0]
    assert [(p.key, p.amount, p.payment) for p in first.money_parts] == [(GIFT_CARD, 300, 0)]

    lines[0] = replace(lines[0], returned=1000, returned_amount=300)
    second = plan_refund(lines, tenders, [0, 1000, 0], [Refunded(first.money_parts)]).choices[0]
    assert [(p.key, p.amount, p.payment) for p in second.money_parts] == [(GIFT_CARD, 100, 0), (GIFT_CARD, 200, 1)]

    lines[1] = replace(lines[1], returned=1000, returned_amount=300)
    third = plan_refund(
        lines,
        tenders,
        [0, 0, 1000],
        [Refunded(first.money_parts), Refunded(second.money_parts)],
    ).choices[0]
    assert [(p.key, p.amount, p.payment) for p in third.money_parts] == [(GIFT_CARD, 400, 1)]


def test_a_card_is_refunded_before_anything_handed_back_as_cash() -> None:
    tenders = [Tender(Method("Cheque"), 500, payment=0), Tender(Method("Debit"), 500, payment=1)]
    choice = plan_refund([SoldLine(1000, 2000)], tenders, [1000]).choices[0]
    assert [(p.key, p.amount) for p in choice.money_parts] == [("Debit", 500)]


def test_partial_and_full_returns_of_discounted_voucher_line() -> None:
    # Two loaves normally $6.50 each, discounted to $10.00 net; paid with one $5 voucher + $5 cash.
    lines = [SoldLine(net=1000, quantity=2000, eligible=ELIGIBLE)]
    tenders = [Tender(VOUCHER, 500, 1), Tender(CASH, 500)]
    first = plan_refund(lines, tenders, [1000])
    assert first.amount == 500
    assert (first.choices[0].money, first.choices[0].vouchers) == (500, 0)
    # Returning the second loaf must now return the $5 voucher.
    after = [SoldLine(net=1000, quantity=2000, eligible=ELIGIBLE, returned=1000, returned_amount=500)]
    second = plan_refund(after, tenders, [1000], [Refunded(first.choices[0].money_parts)])
    assert second.amount == 500
    assert (second.choices[0].money, second.choices[0].vouchers) == (0, 1)


@pytest.mark.parametrize("seed", range(20))
def test_a_held_method_that_gave_change_gets_back_what_it_paid(seed: int) -> None:
    rng = random.Random(seed)
    card = Method("gift", same_form=True, change=True)
    for _ in range(300):
        lines = [SoldLine(rng.choice((1, 2, rng.randint(1, 700))), ONE * rng.randint(1, 3)) for _ in range(3)]
        total = sum(line.net for line in lines)
        step = rng.choice((5, 10))
        rounding = rng.randint(-(step // 2), step // 2)
        first = rng.choice((0, rng.randint(0, total - 1)))
        paid = total - first + rounding
        if paid <= 0:
            continue
        tenders = [Tender(Method("Debit"), first)] * bool(first) + [Tender(card, paid, payment=1)]
        past: list[Refunded] = []
        gift = cash = 0
        while any(line.returned < line.quantity for line in lines):
            left = [(line.quantity - line.returned) // ONE for line in lines]
            back = [ONE * rng.randint(0, pieces) for pieces in left]
            if not any(back):
                continue
            plan = plan_refund(lines, tenders, back, past, rounding)
            choice = plan.choices[0]
            held = sum(part.amount for part in choice.methods)
            assert choice.money - choice.rounding + held == plan.amount  # what the reports add up
            gift, cash = gift + held, cash + choice.money
            assert 0 <= gift <= paid and cash <= first
            past.append(Refunded(choice.money_parts, choice.methods))
            lines = [
                replace(line, returned=line.returned + q, returned_amount=line.returned_amount + amount)
                for line, q, amount in zip(lines, back, plan.line_amounts, strict=True)
            ]
        assert (gift, cash) == (paid, first)


def test_format_refund_receipt_includes_all_fields() -> None:
    from napos.domain.receipt import ReceiptLine, format_receipt_line, format_refund_receipt
    from napos.domain.shop import ShopProfile

    shop = ShopProfile(
        name="Corner Bakery",
        receipt_header="12 High St",
        receipt_footer="Keep for your records",
    )
    lines = [
        format_receipt_line(ReceiptLine("Sourdough loaf", "", ONE, 0, 0, "", False, 650)),
        format_receipt_line(ReceiptLine("Apples", "lb", 1500, 1500, 0, "", False, 450)),
    ]
    receipt = format_refund_receipt(
        shop,
        refund_id=18,
        sale_number=104,
        clerk="Alex",
        when="2026-12-27 14:20",
        lines=lines,
        total=1100,
        tax_total=100,
        tenders=(("Back on Visa", 1000, ""), ("Cash", 100, "")),
        forfeited=50,
        reason="Damaged or spoiled",
    )
    text = "\n".join(receipt)
    assert receipt[0] == "Corner Bakery"
    assert "12 High St" in receipt
    assert "REFUND RECEIPT" in receipt
    assert "Refund #18  \u00b7  Alex" in receipt
    assert "Original sale #104" in receipt
    assert "2026-12-27 14:20" in receipt
    assert "Sourdough loaf  \u00d7 1  $6.50" in receipt
    assert "Apples  1.5 lb  $4.50" in receipt
    assert "Refund total  $11.00" in receipt
    assert "Tax returned, included above  $1.00" in receipt
    assert "Back on Visa  $10.00" in receipt
    assert "Cash  $1.00" in receipt
    assert "Forfeited  $0.50" in receipt
    assert "Reason: Damaged or spoiled" in receipt
    assert receipt[-1] == "Keep for your records"
    assert text


def _wait_until(predicate, timeout_ms: int = 3000) -> None:
    from PySide6.QtTest import QTest

    elapsed = 0
    while not predicate() and elapsed < timeout_ms:
        QTest.qWait(20)
        elapsed += 20
    assert predicate()


def _unlock_refund(app) -> None:
    from trial import wait_for_passcode

    app.go("refund")
    if app.view["lock"]:
        for digit in "1234":
            app.lockKey(digit)
        app.lockOk()
        wait_for_passcode(app)


def test_refund_confirm_auto_prints_after_drawer_and_reprints_without_drawer() -> None:
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    os.environ.setdefault("QT_QUICK_BACKEND", "software")

    from PySide6.QtGui import QGuiApplication

    from napos.devices import CashDrawerSimulator, ReceiptPrinterSimulator
    from napos.devices.printer import REPRINT_MARKER
    from napos.ui.controller import Controller

    qt = QGuiApplication.instance() or QGuiApplication([])
    assert qt
    events: list[str] = []

    class OrderedDrawer(CashDrawerSimulator):
        def open(self) -> None:
            events.append("drawer")
            super().open()

    class OrderedPrinter(ReceiptPrinterSimulator):
        def print_receipt(self, lines, *, reprint: bool = False) -> None:  # type: ignore[override]
            events.append("reprint" if reprint else "print")
            super().print_receipt(lines, reprint=reprint)

    printer = OrderedPrinter()
    drawer = OrderedDrawer()
    app = Controller(printer=printer)
    app.till.use_drawer(drawer)
    app.start("Alex")

    # Complete a cash sale.
    app.tap("bread")
    app.go("pay")
    app.quickCash(0)
    app.acceptCash()
    _wait_until(lambda: not app.view["saved"].get("printing"))
    sale_number = int(app.view["saved"]["receipt"])
    app.newSale()

    events.clear()
    printed_before = len(printer.printed)
    pulses_before = drawer.pulses

    # Refund the sale and verify drawer pulses before refund receipt prints.
    _unlock_refund(app)
    app.refundOpen(sale_number)
    app.refundAll(True)
    app.refundReason("Damaged or spoiled")
    app.refundReview()
    app.refundConfirm()
    _wait_until(lambda: len(printer.printed) == printed_before + 1 and not app.view["refund"]["printing"])

    assert events == ["drawer", "print"]
    assert drawer.pulses == pulses_before + 1
    refund_view = app.view["refund"]
    assert refund_view["mode"] == "done"
    refund_id = refund_view["refundId"]
    assert refund_id is not None
    assert refund_view["canReprint"] is True
    assert refund_view["printerAlert"] == ""
    assert (
        f"Refund receipt printed  \u00b7  Refund #{refund_id} for Sale #{sale_number}" == refund_view["reprintStatus"]
    )
    assert refund_view["doneLines"]
    assert "Reason: Damaged or spoiled" in refund_view["doneSummary"]

    slip = printer.printed[-1]
    assert slip.reprint is False
    assert "REFUND RECEIPT" in slip.lines
    assert f"Refund #{refund_id}  \u00b7  Alex" in slip.lines
    assert f"Original sale #{sale_number}" in slip.lines
    assert "Reason: Damaged or spoiled" in slip.lines

    # Reprinting from the done screen marks REPRINT and never pulses the drawer.
    app.refundReprintSlip(refund_id)
    _wait_until(lambda: len(printer.printed) == printed_before + 2 and not app.view["refund"]["printing"])
    assert drawer.pulses == pulses_before + 1
    reprint_slip = printer.printed[-1]
    assert reprint_slip.reprint is True
    assert reprint_slip.lines[0] == REPRINT_MARKER
    assert "REFUND RECEIPT" in reprint_slip.lines
    assert (
        f"Refund receipt reprinted  \u00b7  Refund #{refund_id} for Sale #{sale_number}"
        == app.view["refund"]["reprintStatus"]
    )

    # Reopening the past sale exposes the saved refund and allows historical refund reprinting.
    app.refundBack()
    app.refundOpen(sale_number)
    sale_view = app.view["refund"]
    assert sale_view["mode"] == "sale"
    assert len(sale_view["pastRefunds"]) == 1
    entry = sale_view["pastRefunds"][0]
    assert entry["id"] == refund_id
    assert entry["total"] == "$6.50"
    assert isinstance(entry["when"], str) and len(entry["when"]) > 0
    app.refundReprintSlip(refund_id)
    _wait_until(lambda: len(printer.printed) == printed_before + 3 and not app.view["refund"]["printing"])
    assert drawer.pulses == pulses_before + 1
    hist_slip = printer.printed[-1]
    assert hist_slip.reprint is True
    assert hist_slip.lines[0] == REPRINT_MARKER
    assert f"Refund #{refund_id}  \u00b7  Alex" in hist_slip.lines


def test_refund_receipt_printer_error_keeps_refund_and_allows_retry() -> None:
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    os.environ.setdefault("QT_QUICK_BACKEND", "software")

    from PySide6.QtGui import QGuiApplication

    from napos.devices import CashDrawerSimulator, ReceiptPrinterSimulator
    from napos.devices.printer import REPRINT_MARKER
    from napos.ui.controller import Controller

    qt = QGuiApplication.instance() or QGuiApplication([])
    assert qt
    printer = ReceiptPrinterSimulator()
    drawer = CashDrawerSimulator()
    app = Controller(printer=printer)
    app.till.use_drawer(drawer)
    app.start("Alex")

    app.tap("bread")
    app.go("pay")
    app.quickCash(0)
    app.acceptCash()
    _wait_until(lambda: not app.view["saved"].get("printing"))
    sale_number = int(app.view["saved"]["receipt"])
    app.newSale()

    # Disconnect printer before confirming refund.
    printer.set_connected(False)
    pulses_before = drawer.pulses
    _unlock_refund(app)
    app.refundOpen(sale_number)
    app.refundAll(True)
    app.refundReason("Rang up wrong")
    app.refundReview()
    app.refundConfirm()
    _wait_until(lambda: not app.view["refund"]["printing"] and bool(app.view["refund"]["printerAlert"]))

    assert app.view["refund"]["mode"] == "done"
    assert "unplugged" in app.view["refund"]["printerAlert"].lower()
    assert "refund is saved" in app.view["refund"]["printerAlert"].lower()
    assert app.view["refund"]["reprintStatus"] == ""
    assert drawer.pulses == pulses_before + 1
    assert app.till.sale_refund_ids(sale_number) == (app.view["refund"]["refundId"],)

    # Reconnect printer and retry without pulsing the drawer again.
    printer.set_connected(True)
    printed_before = len(printer.printed)
    app.refundReprintSlip(app.view["refund"]["refundId"])
    _wait_until(lambda: len(printer.printed) == printed_before + 1 and not app.view["refund"]["printing"])
    assert drawer.pulses == pulses_before + 1
    assert app.view["refund"]["printerAlert"] == ""
    assert "Refund receipt reprinted" in app.view["refund"]["reprintStatus"]
    assert printer.printed[-1].lines[0] == REPRINT_MARKER


def test_refund_receipt_no_printer_fallback() -> None:
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    os.environ.setdefault("QT_QUICK_BACKEND", "software")

    from PySide6.QtGui import QGuiApplication

    from napos.ui.controller import Controller

    qt = QGuiApplication.instance() or QGuiApplication([])
    assert qt
    app = Controller(printer=None)
    app.start("Alex")

    app.tap("bread")
    app.go("pay")
    app.quickCash(0)
    app.acceptCash()
    sale_number = int(app.view["saved"]["receipt"])
    app.newSale()

    _unlock_refund(app)
    app.refundOpen(sale_number)
    app.refundAll(True)
    app.refundReason("Changed their mind")
    app.refundReview()
    app.refundConfirm()

    refund_view = app.view["refund"]
    assert refund_view["mode"] == "done"
    assert refund_view["canReprint"] is False
    assert refund_view["printing"] is False
    assert refund_view["printerAlert"] == ""
    assert refund_view["reprintStatus"] == ""
    app.refundReprintSlip(refund_view["refundId"] or 0)  # no-op


def test_past_refunds_include_timestamp_and_total_newest_first() -> None:
    from napos.services.refunds import RefundDesk
    from napos.ui.controller import demo_till

    till = demo_till()
    store = till.store
    # Sell 3 breads ($6.50 each) and 1 coffee ($3.50) = $23.00
    items = [
        (till.products["bread"], 3000),
        (till.products["coffee"], 1000),
    ]
    from napos.domain.sale import Sale

    sale = Sale()
    for product, qty in items:
        for _ in range(qty // 1000):
            sale.add(product)
    sale.pay_cash(sale.due)
    sale_number = store.save_sale("sale-partial-test", "Alex", sale)

    # Save two partial refunds: first 1 bread ($6.50), then 1 coffee ($2.75)
    (q1,) = till.quotes(sale_number, [1000, 0], False)
    r1 = till.refund("req-partial-1", sale_number, "Alex", "Changed their mind", q1, frozenset(), False)
    assert r1 is not None
    (q2,) = till.quotes(sale_number, [0, 1000], False)
    r2 = till.refund("req-partial-2", sale_number, "Alex", "Damaged or spoiled", q2, frozenset(), False)
    assert r2 is not None

    r1_id = store.refund_id_for_request("req-partial-1")
    r2_id = store.refund_id_for_request("req-partial-2")
    assert r1_id is not None and r2_id is not None

    desk = RefundDesk(till)
    desk.open(sale_number)
    past = desk.view()["pastRefunds"]
    assert len(past) == 2
    assert past[0]["id"] == r2_id
    assert past[0]["total"] == "$2.75"
    assert isinstance(past[0]["when"], str) and "," in past[0]["when"]
    assert past[1]["id"] == r1_id
    assert past[1]["total"] == "$6.50"
    assert isinstance(past[1]["when"], str) and "," in past[1]["when"]


def test_refund_screen_list_rows_scrollable_summary_and_modal_slip_picker(qt_app) -> None:
    from PySide6.QtCore import QObject, QRectF
    from PySide6.QtQuick import QQuickItem
    from PySide6.QtTest import QTest
    from ui_helpers import ScreenHarness

    from napos.data.corrections import CorrectionStore
    from napos.devices import ReceiptPrinterSimulator

    assert qt_app
    shop = ScreenHarness(start_clerk="Alex")
    try:
        app = shop.app
        app.printer = ReceiptPrinterSimulator()

        # Create 2 sales: one with 6 partial refunds (to trigger ModalOverlay pagination)
        # and one corrected sale (to verify status markers in ListRow).
        for _ in range(6):
            app.tap("coffee")
        app.go("pay")
        app.quickCash(0)
        app.acceptCash()
        _wait_until(lambda: not app.view["saved"].get("printing"))
        multi_sale = int(app.view["saved"]["receipt"])
        app.newSale()

        app.tap("bread")
        app.go("pay")
        app.quickCash(0)
        app.acceptCash()
        _wait_until(lambda: not app.view["saved"].get("printing"))
        corrected_sale = int(app.view["saved"]["receipt"])
        app.newSale()

        # Perform 6 partial refunds of 1 coffee each on multi_sale.
        for idx in range(6):
            (quote,) = app.till.quotes(multi_sale, [1000], False)
            app.till.refund(f"multi-ref-{idx}", multi_sale, "Alex", "Changed their mind", quote, frozenset(), False)

        # Correct payment on corrected_sale.
        book = CorrectionStore(app.till.store)
        book.correct(
            "corr-1", corrected_sale, book.standing(corrected_sale)[0], "Debit", "Wrong button", "Alex", "Admin"
        )
        app.till.saved()

        # 1. Past-sales list uses ListRow with aligned totals and status markers without overlap.
        shop.admin("refund")
        QTest.qWait(50)
        shop.clear()
        root = shop.view.rootObject()
        assert root is not None

        list_rows: list[QQuickItem] = []

        def find_list_rows(node: QQuickItem) -> None:
            if not node.isVisible():
                return
            if node.metaObject().className().startswith("ListRow_"):
                list_rows.append(node)
            for child in node.childItems():
                find_list_rows(child)

        find_list_rows(root)
        assert len(list_rows) >= 2
        shop.read(f"Sale {multi_sale}")
        shop.read("(has a refund)")
        shop.read("(corrected)")

        # 2. Multi-refund ModalOverlay slip picker with Pager.
        app.refundOpen(multi_sale)
        QTest.qWait(50)
        assert len(app.view["refund"]["pastRefunds"]) == 6
        shop.tap("Reprint refund")
        QTest.qWait(50)

        modal = root.findChild(QObject, "refundSlipPickerModal")
        assert isinstance(modal, QQuickItem) and modal.isVisible()
        shop.read("Which refund slip?")
        shop.read("Page 1 of 2")
        past = app.view["refund"]["pastRefunds"]
        shop.read(f"Refund #{past[0]['id']}")
        shop.read(f"Refund #{past[4]['id']}")

        # Go to page 2 and verify the 6th refund appears.
        shop.tap("Next")
        QTest.qWait(50)
        shop.read("Page 2 of 2")
        shop.read(f"Refund #{past[5]['id']}")

        # Cancel closes the modal.
        shop.tap("Cancel")
        QTest.qWait(50)
        assert not modal.isVisible()

        # Re-open and tap a slip row to trigger reprint and close modal.
        printed_before = len(app.printer.printed)
        shop.tap("Reprint refund")
        QTest.qWait(50)
        assert modal.isVisible()
        shop.tap(f"Refund #{past[0]['id']}")
        QTest.qWait(50)
        assert not modal.isVisible()
        _wait_until(lambda: len(app.printer.printed) == printed_before + 1 and not app.view["refund"]["printing"])

        # 3. Dense sale-mode summary pane clips cleanly above reason grid and scrolls when overflowing.
        app.refundBack()
        app.go("sell")
        app.tap("bread")
        app.tap("pie")
        app.go("pay")
        app.payMode("others")
        shop.press("5")
        app.paying.stageCard("Debit")
        app.paying.startCard()
        app.paying.takeException()
        app.cardResult("approved")
        app.quickCash(0)
        app.acceptCash()
        _wait_until(lambda: not app.view["saved"].get("printing"))
        dense_sale = int(app.view["saved"]["receipt"])
        app.newSale()

        shop.admin("refund")
        app.refundOpen(dense_sale)
        app.refundAll(True)
        app.refundStoreCredit()
        QTest.qWait(50)

        # Inject all optional summary/warning fields simultaneously via a synthetic refund view snapshot.
        base_view = dict(app.view)
        dense_refund = dict(base_view["refund"])
        dense_refund.update(
            {
                "saleNote": "Gift wrap requested and call customer on arrival",
                "gives": [
                    {"amount": "$5.00", "label": "back to Debit"},
                    {"amount": "$10.00", "label": "in cash from the drawer"},
                ],
                "choices": ["Card first", "Cash first"],
                "choice": 0,
                "cardPaid": True,
                "cashInstead": False,
                "cashInsteadText": "Card money as cash: no",
                "storeCreditEligible": True,
                "storeCredit": True,
                "storeCreditCode": "SC-4821",
                "storeCreditNote": "Reloads existing card (balance $12.00)",
                "forfeited": "$1.25",
                "problem": "Check card terminal before confirming.",
            }
        )
        base_view["refund"] = dense_refund
        refund_screen = root.findChild(QObject, "refundSummaryFlickable")
        assert isinstance(refund_screen, QQuickItem)
        # Override r directly on the RefundScreen instance to test the full worst-case combination.
        screen_item = refund_screen.parentItem().parentItem()
        assert screen_item is not None
        screen_item.setProperty("r", dense_refund)
        QTest.qWait(60)

        flick_rect = refund_screen.mapRectToScene(QRectF(0, 0, refund_screen.width(), refund_screen.height()))
        assert flick_rect.top() >= 64.0
        assert flick_rect.bottom() <= 560.0
        assert bool(refund_screen.property("clip")) is True
        content_height = float(refund_screen.property("contentHeight"))
        assert content_height > flick_rect.height()
        assert bool(refund_screen.property("interactive")) is True

        # Verify zero overlap among buttons/labels inside the scrollable summary column.
        content_item = refund_screen.property("contentItem")
        assert isinstance(content_item, QQuickItem)
        summary_boxes: list[tuple[str, QRectF]] = []

        def collect_summary(node: QQuickItem) -> None:
            if not node.isVisible():
                return
            if node.metaObject().className().startswith("Btn_"):
                rect = node.mapRectToScene(QRectF(0, 0, node.width(), node.height()))
                assert rect.height() >= 48.0
                summary_boxes.append((str(node.property("text")), rect))
                return
            if node.metaObject().className().startswith(("QQuickText", "Label_")) and node.property("text"):
                rect = node.mapRectToScene(QRectF(0, 0, node.width(), node.height()))
                summary_boxes.append((str(node.property("text")), rect))
                return
            for child in node.childItems():
                collect_summary(child)

        collect_summary(content_item)
        assert len(summary_boxes) >= 8
        for i, (t1, b1) in enumerate(summary_boxes):
            for t2, b2 in summary_boxes[i + 1 :]:
                inter = b1.intersected(b2)
                assert inter.width() <= 1.0 or inter.height() <= 1.0, (t1, b1, t2, b2)

        # Scroll to the bottom of the Flickable and confirm the bottom label is within the visible viewport.
        max_y = content_height - flick_rect.height()
        refund_screen.setProperty("contentY", max_y)
        QTest.qWait(50)
        scrolled_boxes: list[tuple[str, QRectF]] = []

        def collect_scrolled(node: QQuickItem) -> None:
            if not node.isVisible():
                return
            if node.metaObject().className().startswith(("QQuickText", "Label_")) and node.property("text"):
                scrolled_boxes.append(
                    (str(node.property("text")), node.mapRectToScene(QRectF(0, 0, node.width(), node.height())))
                )
            for child in node.childItems():
                collect_scrolled(child)

        collect_scrolled(content_item)
        keeps_boxes = [rect for text, rect in scrolled_boxes if text.startswith("Customer keeps")]
        assert keeps_boxes
        assert keeps_boxes[0].bottom() <= flick_rect.bottom() + 1.0
    finally:
        shop.close()


@pytest.mark.parametrize("code", ["printer_status_unknown", "printer_cancel_unconfirmed"])
def test_refund_receipt_unconfirmed_code_shows_unconfirmed_banner_off_screen(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    code: str,
) -> None:
    import logging
    import os
    import threading

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    os.environ.setdefault("QT_QUICK_BACKEND", "software")

    from PySide6.QtGui import QGuiApplication

    from napos.devices import DeviceError, ReceiptPrinterSimulator
    from napos.ui.controller import Controller

    qt = QGuiApplication.instance() or QGuiApplication([])
    assert qt
    printer = ReceiptPrinterSimulator()
    app = Controller(printer=printer)
    started, release = threading.Event(), threading.Event()
    try:
        app.start("Alex")
        app.tap("bread")
        app.go("pay")
        app.quickCash(0)
        app.acceptCash()
        _wait_until(lambda: not app.view["saved"].get("printing"))
        sale_number = int(app.view["saved"]["receipt"])
        app.newSale()

        def fail_unconfirmed(lines: tuple[str, ...], *, reprint: bool = False) -> None:
            started.set()
            release.wait(2.0)
            raise DeviceError("Printer state uncertain.", code=code)

        monkeypatch.setattr(printer, "print_receipt", fail_unconfirmed)
        _unlock_refund(app)
        app.refundOpen(sale_number)
        app.refundAll(True)
        app.refundReason("Rang up wrong")
        app.refundReview()
        with caplog.at_level(logging.WARNING, logger="napos.ui.controller"):
            app.refundConfirm()
            assert started.wait(1.0)
            refund_id = app.view["refund"]["refundId"]
            app.go("sell")
            release.set()
            _wait_until(lambda: bool(app.view["message"]))

        assert app.view["message"] == f"Refund receipt #{refund_id} unconfirmed. Check the printer and its queue."
        assert any(
            record.name == "napos.ui.controller" and record.getMessage() == f"the refund receipt did not print: {code}"
            for record in caplog.records
        )
    finally:
        release.set()
        app.close()
        app.till.close()


def test_refund_print_entry_points_keep_printer_and_gate_paired_on_reentrant_device_change(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import os
    from dataclasses import replace

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    os.environ.setdefault("QT_QUICK_BACKEND", "software")

    from PySide6.QtGui import QGuiApplication

    from napos.devices import ReceiptPrinterSimulator
    from napos.ui.controller import Controller

    qt = QGuiApplication.instance() or QGuiApplication([])
    assert qt
    printer_a = ReceiptPrinterSimulator()
    printer_b = ReceiptPrinterSimulator()
    printer_c = ReceiptPrinterSimulator()
    app = Controller(printer=printer_a)
    try:
        app.till.set_devices(replace(app.till.devices, printer="Printer A"))
        app.start("Alex")
        app.tap("bread")
        app.go("pay")
        app.quickCash(0)
        app.acceptCash()
        _wait_until(lambda: not app.view["saved"].get("printing"))
        sale_number = int(app.view["saved"]["receipt"])
        app.newSale()

        dispatched: list[tuple[object, object]] = []
        original_send = app._send_receipt

        def record_send(printer, gate, lines, *, reprint=False, barcode="", currency=None):
            dispatched.append((printer, gate))
            return original_send(printer, gate, lines, reprint=reprint, barcode=barcode, currency=currency)

        monkeypatch.setattr(app, "_send_receipt", record_send)

        _unlock_refund(app)
        app.refundOpen(sale_number)
        app.refundAll(True)
        app.refundReason("Rang up wrong")
        app.refundReview()

        gate_a = app._printer_gate()
        switched_confirm = False

        def switch_on_confirm_emit() -> None:
            nonlocal switched_confirm
            if not switched_confirm and app._refund_print.get("printing"):
                switched_confirm = True
                app.till.set_devices(replace(app.till.devices, printer="Printer B"))
                app.printer = printer_b

        app.changed.connect(switch_on_confirm_emit)
        try:
            app.refundConfirm()
            _wait_until(lambda: not app._refund_print.get("printing"))
        finally:
            app.changed.disconnect(switch_on_confirm_emit)

        assert switched_confirm is True
        gate_b = app._printer_gate()
        assert gate_b is not gate_a
        assert dispatched == [(printer_a, gate_a)]

        dispatched.clear()
        switched_reprint = False

        def switch_on_reprint_emit() -> None:
            nonlocal switched_reprint
            if not switched_reprint and app._refund_print.get("printing"):
                switched_reprint = True
                app.till.set_devices(replace(app.till.devices, printer="Printer C"))
                app.printer = printer_c

        app.changed.connect(switch_on_reprint_emit)
        try:
            app.refundReprintSlip()
            _wait_until(lambda: not app._refund_print.get("printing"))
        finally:
            app.changed.disconnect(switch_on_reprint_emit)

        assert switched_reprint is True
        assert app._printer_gate() is not gate_b
        assert dispatched == [(printer_b, gate_b)]
    finally:
        app.close()
        app.till.close()
