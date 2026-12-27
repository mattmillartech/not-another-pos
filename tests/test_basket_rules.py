"""Who a basket belongs to, what a resumed one may do, and how its goods are counted and refunded."""

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest
from trial import wait_for_passcode

from napos import demo
from napos.data.database import connect
from napos.data.keys import create_key
from napos.data.store import Store
from napos.domain.discount import Discount
from napos.domain.sale import Product, Sale
from napos.ui.controller import Controller


def enter(controller: Controller, code: str = "1234") -> None:
    for digit in code:
        controller.lockKey(digit)
    controller.lockOk()
    wait_for_passcode(controller)


def price_by_admin(controller: Controller, key: str = "bread") -> None:
    """Put an item in the basket at $5.00, a price that the admin sets."""
    controller.tap(key)
    controller.typeQuantity(len(controller.sale.lines) - 1)
    controller.openLineDiscount()
    controller.adminDiscount()
    enter(controller)
    controller.discountKind("override")
    controller.key("5")
    controller.applyDiscount()


def switch(controller: Controller, clerk: str) -> None:
    controller.go("start")
    controller.start(clerk)


def change(controller: Controller, key: str, **changes: object) -> None:
    controller.till.put_product(replace(controller.products[key], **changes))  # type: ignore[arg-type]


@pytest.fixture
def till() -> Controller:
    controller = Controller()
    controller.start("Alex")
    return controller


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return Store(connect(tmp_path / "till.db", create_key(tmp_path / "till.key")))


# ----- one clerk's basket and another clerk -----


def test_another_clerk_needs_the_admin_to_take_over_an_admin_price(till: Controller) -> None:
    price_by_admin(till)
    switch(till, "Sam")
    assert till.view["screen"] == "start" and "Alex" in till.view["lock"]["message"]
    enter(till, "9999")
    assert till.view["screen"] == "start" and till._clerk == ""
    enter(till)
    assert (till.view["screen"], till.view["clerk"], till.view["total"]) == ("sell", "Sam", "$5.00")
    switch(till, "Sam")
    assert not till.view["lock"]


def test_without_the_admin_the_basket_is_held_and_the_new_clerk_starts_empty(till: Controller) -> None:
    price_by_admin(till)
    switch(till, "Sam")
    till.lockCancel()
    assert (till.view["screen"], till.view["clerk"], till.view["count"]) == ("sell", "Sam", 0)
    assert "Hold #1" in till.view["message"] and till.till.parked[0].clerk == "Alex"
    till.resumeParked(1)
    assert till.view["lock"]


def test_a_basket_that_cannot_be_held_lets_nobody_else_in(till: Controller) -> None:
    price_by_admin(till)
    switch(till, "Sam")
    db = till.till.store.db
    db.execute("CREATE TRIGGER fail BEFORE INSERT ON parked_cart BEGIN SELECT RAISE(ABORT, 'disk full'); END")
    till.lockCancel()
    assert till.view["screen"] == "start" and "The disk is full." in till.view["message"]
    assert till.view["total"] == "$5.00"
    till.start("Alex")
    assert till.view["screen"] == "sell" and not till.view["lock"]


def test_a_clerk_takes_back_their_own_basket_and_an_ordinary_one_passes_on(till: Controller) -> None:
    price_by_admin(till)
    switch(till, "Alex")
    assert till.view["screen"] == "sell" and till.view["total"] == "$5.00"
    till.clear()
    till.clear()
    till.tap("coffee")
    switch(till, "Sam")
    assert not till.view["lock"] and till.view["count"] == 1


def test_a_passcode_of_the_clerks_own_does_not_skip_the_admin(till: Controller) -> None:
    from napos.services.access import hash_passcode

    till.till.keep([replace(till.till.people["Sam"], passcode=hash_passcode("2468"))])
    price_by_admin(till)
    switch(till, "Sam")
    enter(till, "2468")
    assert till.view["lock"]["title"] == "Admin passcode" and till._clerk == ""
    enter(till)
    assert till.view["clerk"] == "Sam" and till.view["screen"] == "sell"


def test_undo_does_not_pass_to_another_clerk(till: Controller) -> None:
    price_by_admin(till)
    till.clear()
    till.clear()
    switch(till, "Sam")
    till.undo()
    assert till.view["count"] == 0 and not till.view["canUndo"]


def test_a_reversed_checkout_still_belongs_to_its_clerk(till: Controller) -> None:
    price_by_admin(till)
    till.go("pay")
    till.quickCash(100)
    till.acceptCash()
    again = Controller(till.till)
    again.till.pending = again.till.store.pending_checkouts()[0]
    again.settleUnfinished()
    enter(again)
    again.startReverse()
    again.confirmReverse()
    enter(again)
    assert again.view["screen"] == "start" and again.view["count"] == 1
    again.start("Sam")
    assert again.view["lock"] and again.view["screen"] == "start"
    again.lockCancel()
    again.go("start")
    assert again.till.parked[0].clerk == "Alex"


@pytest.mark.parametrize("held", [True, False])
def test_a_custom_amount_needs_the_admin_again_while_the_passcode_is_on(till: Controller, held: bool) -> None:
    till.openCustomAmount()
    enter(till)
    till.key("9")
    till.acceptCustomAmount()

    def pass_on(clerk: str) -> None:
        if held:
            till.holdCart()
        switch(till, clerk)
        if held:
            till.resumeParked(till.till.parked[0].id)

    pass_on("Sam")
    assert "custom amount" in till.view["lock"]["message"]
    enter(till)
    assert till.view["clerk"] == "Sam" and till.view["count"] == 1
    till.till.set_custom_passcode(False)
    pass_on("Riley")
    assert not till.view["lock"] and till.view["count"] == 1


# ----- what vouchers may pay for -----


def test_vouchers_go_by_the_mark_a_product_has_now(till: Controller) -> None:
    till.tap("bread")
    till.tap("soap")
    till.holdCart()
    change(till, "bread", eligible=frozenset())
    change(till, "soap", eligible=frozenset({"Voucher"}))
    till.resumeParked(1)
    notes = " ".join(till.view["notice"]["lines"])
    assert "no longer pay for Bread loaf" in notes and "can now pay for Soap bar" in notes
    till.answerNotice(True)
    till.go("pay")
    assert not till.view["message"]
    till.payOther("")
    assert till.view["pay"]["other"]["eligible"] == "$5.99"


def test_a_mark_changed_with_the_basket_open_counts_before_any_payment(till: Controller) -> None:
    till.tap("bread")
    change(till, "bread", eligible=frozenset())
    till.go("pay")
    assert "Bread loaf" in till.view["message"]
    till.payOther("")
    panel = till.view["pay"]["other"]
    assert (panel["eligible"], panel["ready"], panel["problem"]) == (
        "$0.00",
        False,
        "Nothing on this sale is marked for it.",
    )


# ----- permission to sell past the count -----


@pytest.mark.parametrize("empty", [lambda c: (c.clear(), c.clear()), lambda c: c.remove(0)])
def test_sell_anyway_is_asked_again_for_the_next_customer(
    till: Controller, empty: Callable[[Controller], None]
) -> None:
    till.tap("cookie")
    till.answer(True)
    till.tap("cookie")
    assert not till.view["ask"]
    empty(till)
    till.tap("cookie")
    assert till.view["ask"] == "Cookie" and till.view["count"] == 0


# ----- goods whose way of selling has changed -----

RADISH = Product("radish", "Radishes", 300, "Food", unit="bunch", stock=10000)
HAM = Product("ham", "Ham", 2000, "Food", weighed=True, unit="kg", stock=5000)


def test_a_piece_with_a_unit_is_not_refunded_by_weight(till: Controller) -> None:
    till.till.put_product(RADISH)
    till.tap("radish")
    till.go("pay")
    till.quickCash(0)
    till.acceptCash()
    desk = till._desk
    assert desk.open(1) == ""
    assert desk.view()["rows"][0]["sold"] == "1 sold"
    desk.type_for(0)
    assert desk.view()["typing"]["ask"].startswith("How many")


def test_a_held_weight_does_not_move_a_count_of_pieces(till: Controller) -> None:
    till.till.put_product(HAM)
    till.tap("ham")
    for pressed in "0.5":
        till.key(pressed)
    till.acceptEntry()
    till.holdCart()
    change(till, "ham", weighed=False, unit="", stock=None)
    change(till, "ham", stock=0)
    till.resumeParked(1)
    notes = " ".join(till.view["notice"]["lines"])
    assert "sold by the piece now" in notes and "stock count" in notes and "Not enough" not in notes
    till.answerNotice(True)
    till.go("pay")
    till.quickCash(0)
    till.acceptCash()
    assert till.view["screen"] == "saved" and till.products["ham"].stock == 0
    desk = till._desk
    desk.open(1)
    desk.all(0)
    assert not desk.view()["rows"][0]["counted"]


def test_a_return_in_the_old_unit_does_not_move_the_new_count(store: Store) -> None:
    store.put_product(HAM)
    sale = Sale()
    sale.add(HAM, 500)
    sale.pay_cash(1000)
    store.save_sale("a", "Alex", sale)
    store.put_product(replace(HAM, weighed=False, unit="", stock=None))
    store.put_product(replace(HAM, weighed=False, unit="", stock=7000))
    quote = store.quotes(1, [500])[0]
    store.save_refund("r", 1, "Alex", "Damaged", quote, restock=frozenset({0}))
    assert store.stock("ham") == 7000


# ----- cash back -----


def sold(store: Store, total: int, debit: int) -> None:
    item = Product("item", "Item", total, "Food")
    store.put_product(item)
    sale = Sale(cash_step=5, methods={demo.VOUCHER.key: demo.VOUCHER.rules})
    sale.add(item, 2000)
    sale.set_discount(Discount("Admin", amount=total))
    sale.pay_exact("Debit", debit)
    if sale.due:
        sale.pay_cash(sale.cash_due)
    store.save_sale("a", "Alex", sale)


def give_back(store: Store, request: str, quantity: int, cash: bool) -> int:
    quote = store.quotes(1, [quantity], cash_step=5, cash_instead_of_card=cash)[0]
    back = store.save_refund(request, 1, "Alex", "Damaged", quote, cash_step=5, cash_instead_of_card=cash)
    return back.cash


def test_a_refund_in_cash_is_never_more_than_was_taken(store: Store) -> None:
    sold(store, 1303, 301)  # 3.01 on the card and 10.00 in cash for the last 10.02
    assert give_back(store, "r", 2000, cash=True) == 1300


def test_a_card_charge_given_back_in_cash_rounds_down(store: Store) -> None:
    sold(store, 1733, 1733)
    assert give_back(store, "a", 1000, cash=True) + give_back(store, "b", 1000, cash=True) == 1730


def test_money_already_back_on_the_card_is_not_paid_in_cash_too(store: Store) -> None:
    sold(store, 1303, 1303)
    assert give_back(store, "a", 1000, cash=False) == 0  # 6.52 on the card, 6.51 is left
    assert give_back(store, "b", 1000, cash=True) == 650
