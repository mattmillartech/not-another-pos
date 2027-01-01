"""The ways stored value could be made from nothing, or shown wrongly."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import pytest
from PySide6.QtQuick import QQuickItem
from test_stored_value import _open_store, _open_till
from ui_helpers import ScreenHarness, assert_no_text_overlap, enter, sell

from napos.data.invoices import InvoiceStore
from napos.data.reports import Close, Reach, ReportStore
from napos.data.store import Store
from napos.devices import BarcodeScannerSimulator
from napos.domain.money import ONE
from napos.domain.refunds import CASH, GIFT_CARD, INVOICE
from napos.domain.reports import reconcile
from napos.domain.sale import Product, Sale
from napos.domain.stored_value import validate_code
from napos.services.day_close import DayCloseService
from napos.ui.controller import Controller

CODE = "GC-4829-1037"
MUG = Product("mug", "Ceramic Mug", 2374, "Goods")


def _issue(store: Store, amount: int = 5000, code: str = CODE, checkout: str = "issue") -> int:
    sale = Sale()
    sale.add_gift_card(amount, code)
    sale.pay_cash(amount)
    return store.save_sale(checkout, "Owner", sale)


def _paying(*amounts: int, price: int = 2374) -> Sale:
    sale = Sale()
    sale.add(Product("mug", "Ceramic Mug", price, "Goods"))
    for amount in amounts:
        sale.pay_gift_card(CODE, amount, 5000)
    return sale


def test_paying_again_after_a_reversal_takes_the_card_again(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    _issue(store)
    for turn in (1, 2):
        sale = _paying(2374, price=3000)  # part paid, so it can be reversed
        store.save_pending("chk", "Owner", sale)
        assert store.stored_value.balance(CODE) == 2626
        store.save_reversal(f"rev-{turn}", "chk", "Owner", "Owner", sale)
        assert store.stored_value.balance(CODE) == 5000
    store.save_sale("chk", "Owner", _paying(2374))
    assert store.stored_value.balance(CODE) == 2626


def test_one_card_used_twice_in_a_checkout_is_taken_once_each(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    _issue(store)
    sale = _paying(1000, 1374)
    store.save_pending("chk", "Owner", sale)
    store.save_pending("chk", "Owner", sale)
    store.save_sale("chk", "Owner", sale)
    assert store.stored_value.balance(CODE) == 2626


def test_refunding_an_unused_card_leaves_nothing_on_it(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    number = _issue(store)
    quote = store.quotes(number, [ONE])[0]
    store.save_refund("back", number, "Owner", "Returned", quote)
    assert store.stored_value.balance(CODE) == 0
    reports = ReportStore(store)
    check = reconcile(reports.entries(Reach()), reports.payments(Reach()))
    assert (check.missing, check.gift_cards_sold, check.goods) == (0, 0, 0)


def test_a_part_used_card_cannot_be_refunded(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    number = _issue(store)
    store.save_sale("spend", "Owner", _paying(2374))
    with pytest.raises(ValueError, match="has been used"):
        store.quotes(number, [ONE])
    assert store.stored_value.balance(CODE) == 2626


@pytest.mark.parametrize("reload", [False, True])
def test_two_held_baskets_cannot_use_one_code(tmp_path: Path, reload: bool) -> None:
    store = _open_store(tmp_path)
    if reload:
        _issue(store)
    first, second = Sale(), Sale()
    first.add_gift_card(1000, CODE, reload=reload)
    second.add_gift_card(2000, CODE, reload=reload)
    held = store.park_cart("Owner", first, "one")
    with pytest.raises(ValueError, match="held basket"):
        store.park_cart("Owner", second, "two")
    with pytest.raises(ValueError, match="held basket"):
        store.save_pending("two", "Owner", second)
    store.park_cart("Owner", first, "one", held.id)  # its own code is no clash


def test_the_sell_screen_refuses_a_code_a_held_basket_has(tmp_path: Path, qt_app: object) -> None:
    till = _open_till(tmp_path)
    ctrl = Controller(till)
    try:
        ctrl.start("Alex")

        def add() -> None:
            ctrl.openGiftCardSell()
            ctrl.giftCardSellEnterCode()
            ctrl.nameClear()
            for ch in CODE:
                ctrl.nameKey(ch)
            ctrl.nameOk()
            ctrl.giftCardSellQuick(5000)
            ctrl.acceptGiftCardSell()

        add()
        ctrl.holdCart()
        add()
        view = cast(dict[str, Any], ctrl.view)
        assert view["cart"] == []
        assert "held basket" in view["message"]
    finally:
        till.close()


def test_a_gift_card_cannot_go_on_an_invoice() -> None:
    sale = Sale()
    sale.add_gift_card(5000, CODE)
    with pytest.raises(ValueError, match="gift card"):
        sale.pay_invoice(sale.due, "Pat")


def test_card_money_as_cash_leaves_the_gift_card_part_on_the_card(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    _issue(store)
    sale = _paying(1000, price=3000)
    sale.payments.append(sale._exact("Debit", 2000))
    number = store.save_sale("mixed", "Owner", sale)
    quote = store.quotes(number, [ONE], cash_instead_of_card=True)[0]
    done = store.save_refund("back", number, "Owner", "Returned", quote, cash_instead_of_card=True)
    assert done.cash == 2000
    assert [(back.method, back.amount) for back in done.other] == [(GIFT_CARD, 1000)]


def test_refund_split_cash_and_gift_card_at_nonzero_position(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    card = "GC-TEST1111"
    _issue(store, amount=1000, code=card, checkout="issue-1")
    sale = Sale()
    sale.add(Product("mug", "Ceramic Mug", 1000, "Goods"))
    sale.pay_cash(400)
    sale.pay_gift_card(card, 600, 1000)
    number = store.save_sale("split-cash-gc", "Owner", sale)
    assert store.stored_value.balance(card) == 400

    quote = store.quotes(number, [ONE])[0]
    assert quote.handover.cash == 400
    assert [(back.method, back.amount, back.payment, back.gift_card_code) for back in quote.handover.other] == [
        (GIFT_CARD, 600, 1, card)
    ]

    done = store.save_refund("refund-split-cash-gc", number, "Owner", "Returned", quote)
    assert done.cash == 400
    assert [(back.method, back.amount, back.payment, back.gift_card_code) for back in done.other] == [
        (GIFT_CARD, 600, 1, card)
    ]
    assert store.stored_value.balance(card) == 1000


def test_refund_sale_paid_with_two_gift_cards_credits_each_card(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    card_one, card_two = "GC-TEST2222", "GC-TEST3333"
    _issue(store, amount=1000, code=card_one, checkout="issue-2")
    _issue(store, amount=1000, code=card_two, checkout="issue-3")
    sale = Sale()
    sale.add(Product("mug", "Ceramic Mug", 1000, "Goods"))
    sale.pay_gift_card(card_one, 400, 1000)
    sale.pay_gift_card(card_two, 600, 1000)
    number = store.save_sale("two-gcs", "Owner", sale)
    assert store.stored_value.balance(card_one) == 600
    assert store.stored_value.balance(card_two) == 400

    quote = store.quotes(number, [ONE])[0]
    assert quote.handover.cash == 0
    assert [(back.method, back.amount, back.payment, back.gift_card_code) for back in quote.handover.other] == [
        (GIFT_CARD, 400, 0, card_one),
        (GIFT_CARD, 600, 1, card_two),
    ]

    done = store.save_refund("refund-two-gcs", number, "Owner", "Returned", quote)
    assert done.cash == 0
    assert [(back.method, back.amount, back.payment, back.gift_card_code) for back in done.other] == [
        (GIFT_CARD, 400, 0, card_one),
        (GIFT_CARD, 600, 1, card_two),
    ]
    assert store.stored_value.balance(card_one) == 1000
    assert store.stored_value.balance(card_two) == 1000


def test_store_credit_on_a_part_paid_invoice_then_the_rest(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    sale = Sale()
    for _ in range(3):
        sale.add(Product("beans", "Beans", 4000, "Goods"))
    sale.pay_invoice(sale.due, "Pat")
    number = store.save_sale("inv", "Owner", sale)
    invoices = InvoiceStore(store)
    invoices.mark_paid("p1", number, CASH, 12000, 5000, "", "Owner", "Owner", amount=5000)
    invoices.mark_paid("p2", number, "Debit", 7000, 3000, "", "Owner", "Owner", amount=3000)  # $40.00 still owed

    quote = store.quotes(number, [2000], to_store_credit=True, store_credit_code="SC-1111-2222")[0]
    done = store.save_refund(
        "one", number, "Owner", "Returned", quote, to_store_credit=True, store_credit_code="SC-1111-2222"
    )
    assert done.cash == 0
    assert {back.method: back.amount for back in done.other} == {INVOICE: 4000, GIFT_CARD: 4000}
    quote = store.quotes(number, [1000])[0]
    rest = store.save_refund("two", number, "Owner", "Returned", quote)
    assert rest.cash + sum(back.amount for back in rest.other) == 4000
    assert store.stored_value.balance("SC-1111-2222") == 4000


def test_total_sales_counts_a_card_once(tmp_path: Path) -> None:
    till = _open_till(tmp_path)
    try:
        _issue(till.store)
        till.complete("spend", "Owner", _paying(2374))
        summary = DayCloseService(till).summary()
        assert summary.total_sales == 2374
    finally:
        till.close()


def test_a_reprint_shows_the_figures_of_its_own_time(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    number = _issue(store)
    day = store.day_totals()
    first = ReportStore(store).payments(Reach(upto=None)).stored_value.outstanding
    assert first == day.stored_value.outstanding == 5000
    upto = Close(at="2030-01-01T00:00:00+00:00", sale=number, stored_value_entry=1)
    store.save_sale("spend", "Owner", _paying(2374))
    assert ReportStore(store).payments(Reach(upto=upto)).stored_value.outstanding == 5000
    receipt = store.sale_receipt(number)
    assert receipt is not None
    assert "Balance $50.00" in receipt.lines[0].detail


def test_receipts_mask_the_card_code(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    number = _issue(store)
    spent = store.save_sale("spend", "Owner", _paying(2374))
    for each in (number, spent):
        receipt = store.sale_receipt(each)
        assert receipt is not None
        text = " ".join(
            [f"{line.name} {line.detail}" for line in receipt.lines] + [payment.note for payment in receipt.payments]
        )
        assert CODE not in text
        assert "1037" in text


def test_short_codes_are_refused() -> None:
    with pytest.raises(ValueError):
        validate_code("GC12")


def test_unknown_codes_cannot_be_tried_without_end(tmp_path: Path, qt_app: object) -> None:
    till = _open_till(tmp_path)
    ctrl = Controller(till)
    try:
        _issue(till.store)
        ctrl.start("Alex")
        ctrl.tap("mug")
        ctrl.go("pay")
        ctrl.paying.payGiftCard()
        for n in range(5):
            ctrl.paying.giftCardPayLookup(f"GC-0000-000{n}")
        ctrl.paying.giftCardPayLookup(CODE)
        view = cast(dict[str, Any], ctrl.view)
        assert "Too many" in view["message"]
        assert view["pay"]["giftCard"]["code"] != CODE
    finally:
        till.close()


def test_a_held_gift_card_line_is_an_ordinary_line(tmp_path: Path, qt_app: object) -> None:
    till = _open_till(tmp_path)
    ctrl = Controller(till)
    try:
        ctrl.start("Alex")
        ctrl.openGiftCardSell()
        ctrl.giftCardSellQuick(5000)
        ctrl.acceptGiftCardSell()
        ctrl.holdCart()
        ctrl.toggleParked()
        assert "Removed from catalogue" not in str(cast(dict[str, Any], ctrl.view)["parked"])
        ctrl.resumeParked(till.parked[0].id)
        if cast(dict[str, Any], ctrl.view)["lock"]:
            enter(ctrl, "1234")
        ctrl.step(0, 1)
        view = cast(dict[str, Any], ctrl.view)
        assert "Removed from catalogue" not in str(view["cart"])
        assert view["total"] == "$50.00"
    finally:
        till.close()


def test_the_gift_card_list_stays_above_its_pager(tmp_path: Path, qt_app: object) -> None:
    till = _open_till(tmp_path)
    ctrl = Controller(till)
    for n in range(8):
        sale = Sale()
        sale.add_gift_card(1000, f"GC-0000-100{n}")
        sale.pay_cash(1000)
        till.complete(f"card-{n}", "Alex", sale)
    shop = ScreenHarness(ctrl)
    try:
        ctrl.start("Alex")
        shop.admin("gift_cards")
        assert_no_text_overlap(shop.view)
        rows: list[float] = []
        stack = [cast(QQuickItem, shop.view.rootObject())]
        while stack:
            item = stack.pop()
            if item.isVisible():
                if item.metaObject().className().startswith("ListRow") and item.width() == 420:
                    rows.append(item.mapRectToScene(item.boundingRect()).bottom())
                stack.extend(item.childItems())
        pager = shop.button("Next")
        assert len(rows) == 7
        assert max(rows) <= pager.mapRectToScene(pager.boundingRect()).top()
    finally:
        shop.close()
        till.close()


def test_the_day_closed_screen_has_no_text_on_text(tmp_path: Path, qt_app: object) -> None:
    till = _open_till(tmp_path)
    ctrl = Controller(till)
    _issue(till.store)
    shop = ScreenHarness(ctrl)
    try:
        ctrl.start("Alex")
        sell(ctrl, "mug")
        ctrl.go("pay")
        ctrl.quickCash(0)
        ctrl.acceptCash()
        ctrl.newSale()
        sale = Sale()
        sale.add_gift_card(1000, "GC-0000-2000")
        sale.pay_cash(1000)
        till.complete("card", "Alex", sale)
        shop.admin("close")
        for ch in "1.00":
            ctrl.key(ch)
        ctrl.saveCount()
        shop.tap("Finish day")
        shop.tap("Confirm close")
        assert cast(dict[str, Any], ctrl.view)["closeDone"]["storedValue"]
        assert_no_text_overlap(shop.view)
    finally:
        shop.close()
        till.close()


def test_split_gift_cards_return_to_their_original_balances(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    second = "GC-3174-2856"
    _issue(store)
    _issue(store, code=second, checkout="second")
    sale = _paying(1000, price=3000)
    sale.pay_gift_card(second, 2000, 5000)
    number = store.save_sale("mixed", "Owner", sale)
    store.save_refund("back", number, "Owner", "Returned", store.quotes(number, [ONE])[0])
    assert store.stored_value.balance(CODE) == store.stored_value.balance(second) == 5000


def test_split_store_credit_preserves_each_original_tender(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    sale = _paying(price=3000)
    sale.payments.append(sale._exact("Debit", 1000))
    sale.pay_cash(2000)
    number = store.save_sale("mixed", "Owner", sale)
    code = "SC-1111-2222"
    quote = store.quotes(number, [ONE], to_store_credit=True, store_credit_code=code)[0]
    store.save_refund("back", number, "Owner", "Returned", quote, to_store_credit=True, store_credit_code=code)
    rows = store.db.execute("SELECT method, amount FROM refund_method")
    assert dict(rows) == {"Debit": 1000, CASH: 2000}
    assert store.stored_value.balance(code) == 3000


def test_legacy_pooled_gift_return_leaves_cash_and_only_unspent_card_value() -> None:
    from napos.domain.refunds import Method, MethodReturn, Refunded, SoldLine, Tender, plan_refund

    for first in (0, 200):
        tenders = [Tender(Method("cash"), 400, payment=0), Tender(Method(GIFT_CARD), 600, payment=1)]
        if first:
            tenders[0] = Tender(Method(GIFT_CARD), first, payment=0)
        lines = [SoldLine(600, 1000, returned=1000, returned_amount=600), SoldLine(first or 400, 1000)]
        past = [Refunded((MethodReturn(GIFT_CARD, 600, payment=0),))]
        choice = plan_refund(lines, tenders, [0, 1000], past).choices[0]
        expected = (GIFT_CARD, 200, 1) if first else ("cash", 400, 0)
        assert [(p.key, p.amount, p.payment) for p in choice.money_parts] == [expected]


def _enter_gc_sell_code(ctrl: Controller, code: str) -> None:
    ctrl.giftCardSellEnterCode()
    ctrl.nameClear()
    for ch in code:
        ctrl.nameKey(ch)
    ctrl.nameOk()


def test_issue_mode_enforces_active_lockout_without_blocking_generated_codes(tmp_path: Path, qt_app: object) -> None:
    till = _open_till(tmp_path)
    ctrl = Controller(till)
    try:
        _issue(till.store, amount=12550)
        ctrl.start("Alex")
        ctrl.openGiftCardSell()
        ctrl.giftCardSellMode("reload")
        for n in range(5):
            _enter_gc_sell_code(ctrl, f"GC-0000-000{n}")

        # Switch back to issue mode while the lockout is active.
        ctrl.giftCardSellMode("issue")
        generated_before = cast(dict[str, Any], ctrl.view)["giftCardSell"]["code"]
        _enter_gc_sell_code(ctrl, CODE)
        view = cast(dict[str, Any], ctrl.view)
        assert view["naming"]["message"] == "Too many unknown card codes. Wait a minute."
        assert view["giftCardSell"]["code"] == generated_before
        ctrl.nameCancel()

        # Auto-generating a fresh code via New code still works during lockout.
        ctrl.giftCardSellNewCode()
        assert cast(dict[str, Any], ctrl.view)["giftCardSell"]["code"] != CODE
    finally:
        till.close()


def test_issue_mode_activates_lockout_and_uses_monotonic_clock(tmp_path: Path, qt_app: object) -> None:
    till = _open_till(tmp_path)
    ctrl = Controller(till)
    try:
        _issue(till.store, amount=12550)
        wall = 1_700_000_000.0
        mono = 100.0
        ctrl.now = lambda: wall
        ctrl.monotonic = lambda: mono

        ctrl.start("Alex")
        ctrl.openGiftCardSell()
        for n in range(5):
            _enter_gc_sell_code(ctrl, f"GC-0000-000{n}")

        # 6th manual entry in issue mode is rejected by the lockout.
        _enter_gc_sell_code(ctrl, CODE)
        view = cast(dict[str, Any], ctrl.view)
        assert view["naming"]["message"] == "Too many unknown card codes. Wait a minute."
        assert view["giftCardSell"]["code"] != CODE
        ctrl.nameCancel()

        # Advancing wall-clock time does not clear the monotonic lockout.
        wall += 120.0
        _enter_gc_sell_code(ctrl, CODE)
        assert cast(dict[str, Any], ctrl.view)["naming"]["message"] == "Too many unknown card codes. Wait a minute."
        ctrl.nameCancel()

        # Just before 60s on the monotonic clock, lockout is still active.
        mono += 59.0
        _enter_gc_sell_code(ctrl, CODE)
        assert cast(dict[str, Any], ctrl.view)["naming"]["message"] == "Too many unknown card codes. Wait a minute."
        ctrl.nameCancel()

        # Once 60s elapse on the monotonic clock, manual code entry succeeds again.
        mono += 1.0
        _enter_gc_sell_code(ctrl, CODE)
        view = cast(dict[str, Any], ctrl.view)
        assert not view["naming"]
        assert view["giftCardSell"]["code"] == CODE
    finally:
        till.close()


def test_issue_mode_hides_existing_balance_while_reload_mode_shows_it(tmp_path: Path, qt_app: object) -> None:
    till = _open_till(tmp_path)
    ctrl = Controller(till)
    _issue(till.store, amount=12550)
    shop = ScreenHarness(ctrl)
    try:
        ctrl.start("Alex")
        ctrl.openGiftCardSell()
        _enter_gc_sell_code(ctrl, CODE)
        ctrl.giftCardSellQuick(2500)

        view = cast(dict[str, Any], ctrl.view)
        card = view["giftCardSell"]
        assert card["action"] == "issue"
        assert card["existing"] is True
        assert card["existingBalance"] == ""
        assert card["newBalance"] == "$25.00"
        assert card["ready"] is False
        assert f"Card {CODE} already exists. Switch to Reload." == card["problem"]

        issue_texts = [word.text for word in shop.words()]
        assert "Tax-exempt at purchase" in issue_texts
        assert all("$125.50" not in text and "Current:" not in text for text in issue_texts)

        # Switching to reload reveals the current and projected balances.
        ctrl.giftCardSellMode("reload")
        reload_card = cast(dict[str, Any], ctrl.view)["giftCardSell"]
        assert reload_card["action"] == "reload"
        assert reload_card["existing"] is True
        assert reload_card["existingBalance"] == "$125.50"
        assert reload_card["newBalance"] == "$150.50"
        assert reload_card["ready"] is True
        assert reload_card["problem"] == ""

        reload_texts = [word.text for word in shop.words()]
        assert "Current: $125.50 \u2192 $150.50" in reload_texts
        assert_no_text_overlap(shop.view)
    finally:
        shop.close()
        till.close()


def test_scanner_and_manual_entry_share_lockout_across_switching_while_retaining_generated_and_reload(
    tmp_path: Path, qt_app: object
) -> None:
    till = _open_till(tmp_path)
    scanner = BarcodeScannerSimulator()
    ctrl = Controller(till, scanner=scanner)
    try:
        _issue(till.store, amount=12550)
        mono = 200.0
        ctrl.monotonic = lambda: mono

        ctrl.start("Alex")
        ctrl.openGiftCardSell()

        # Mix scanner and manual unknown codes in issue mode to reach the 5-attempt limit.
        for n in range(3):
            scanner.scan(f"GC-1000-000{n}")
        for n in range(3, 5):
            _enter_gc_sell_code(ctrl, f"GC-1000-000{n}")

        # During timeout, scanner input is rejected in both issue and reload modes.
        locked_code = cast(dict[str, Any], ctrl.view)["giftCardSell"]["code"]
        scanner.scan(CODE)
        view = cast(dict[str, Any], ctrl.view)
        assert view["message"] == "Too many unknown card codes. Wait a minute."
        assert view["giftCardSell"]["code"] == locked_code

        # Generated codes via New code still work during the active lockout.
        ctrl.giftCardSellNewCode()
        generated_code = cast(dict[str, Any], ctrl.view)["giftCardSell"]["code"]
        assert generated_code != locked_code
        assert generated_code != CODE

        # Switching to reload mode during timeout still rejects both scanner and manual entry.
        ctrl.giftCardSellMode("reload")
        scanner.scan(CODE)
        view = cast(dict[str, Any], ctrl.view)
        assert view["message"] == "Too many unknown card codes. Wait a minute."
        assert view["giftCardSell"]["code"] == ""

        _enter_gc_sell_code(ctrl, CODE)
        view = cast(dict[str, Any], ctrl.view)
        assert view["naming"]["message"] == "Too many unknown card codes. Wait a minute."
        assert view["giftCardSell"]["code"] == ""
        ctrl.nameCancel()

        # Once the monotonic timeout expires, scanner input triggers a new lockout if 5 unknown scans happen.
        mono += 60.0
        for n in range(5):
            scanner.scan(f"GC-2000-000{n}")

        # Switching from scanner to manual entry during the scanner-triggered timeout is blocked.
        _enter_gc_sell_code(ctrl, CODE)
        view = cast(dict[str, Any], ctrl.view)
        assert view["naming"]["message"] == "Too many unknown card codes. Wait a minute."
        assert view["giftCardSell"]["code"] != CODE
        ctrl.nameCancel()

        # Switching back to issue mode and scanning is also blocked during the timeout.
        ctrl.giftCardSellMode("issue")
        issue_generated = cast(dict[str, Any], ctrl.view)["giftCardSell"]["code"]
        scanner.scan(CODE)
        view = cast(dict[str, Any], ctrl.view)
        assert view["message"] == "Too many unknown card codes. Wait a minute."
        assert view["giftCardSell"]["code"] == issue_generated

        # After the timeout expires, scanning an existing card in issue mode hides balance,
        # and authorized reload still works via scanner and adds the reload to the basket.
        mono += 60.0
        scanner.scan(CODE)
        ctrl.giftCardSellQuick(2500)
        issue_card = cast(dict[str, Any], ctrl.view)["giftCardSell"]
        assert issue_card["action"] == "issue"
        assert issue_card["code"] == CODE
        assert issue_card["existing"] is True
        assert issue_card["existingBalance"] == ""
        assert issue_card["newBalance"] == "$25.00"
        assert issue_card["ready"] is False

        ctrl.giftCardSellMode("reload")
        scanner.scan(CODE)
        reload_card = cast(dict[str, Any], ctrl.view)["giftCardSell"]
        assert reload_card["action"] == "reload"
        assert reload_card["code"] == CODE
        assert reload_card["existing"] is True
        assert reload_card["existingBalance"] == "$125.50"
        assert reload_card["newBalance"] == "$150.50"
        assert reload_card["ready"] is True
        assert reload_card["problem"] == ""

        ctrl.acceptGiftCardSell()
        assert len(ctrl.sale.lines) == 1
        assert ctrl.sale.lines[0].gift_card_code == CODE
        assert ctrl.sale.lines[0].gift_card_action == "reload"
        assert ctrl.sale.lines[0].product.price == 2500
    finally:
        till.close()
