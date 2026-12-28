"""Correcting the payment method on a saved sale: what is kept, what it changes, and what is refused."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from sqlcipher3 import dbapi2 as sqlcipher
from trial import open_past_setup

from napos import demo
from napos.__main__ import main
from napos.data import database
from napos.data.corrections import CorrectionStore
from napos.data.keys import create_key, read_key
from napos.data.reports import Reach, ReportStore
from napos.data.store import RefundChanged, Store
from napos.devices import CashDrawerSimulator
from napos.domain.corrections import corrected_amount
from napos.domain.methods import OtherMethod
from napos.domain.payouts import Order, Payee, PayeeKind
from napos.domain.refunds import CASH, INVOICE
from napos.domain.reports import BY_METHOD, COLUMNS, export_csv, sales_table
from napos.domain.sale import Sale
from napos.services import restore
from napos.services.access import hash_passcode
from napos.services.corrections import CorrectionDesk
from napos.services.day_close import DayCloseService, corrections_text
from napos.services.payouts import PayoutService
from napos.services.refunds import SALES, RefundDesk
from napos.services.till import SaveFailed, Till, open_demo, open_trial

LINK = OtherMethod("link", "Pay link")
STAMPS = OtherMethod("stamps", "Stamp card", face=300, same_form=True)
GIFT = OtherMethod("gift", "Gift certificate", same_form=True, change=True)
MEAL = OtherMethod("meal", "Meal card", restricted=True, same_form=True)
NOTE = OtherMethod("note", "Credit note", change=True)
EVERY = (demo.VOUCHER, LINK, STAMPS, GIFT, MEAL, NOTE)


@pytest.fixture
def drawer() -> CashDrawerSimulator:
    return CashDrawerSimulator()


@pytest.fixture
def till(drawer: CashDrawerSimulator) -> Iterator[Till]:
    people = demo.people()
    people[-1].passcode = hash_passcode("1234")
    till = open_demo(demo.PRODUCTS, demo.TAX, EVERY, people, drawer=drawer)
    yield till
    till.close()


def basket(till: Till, *keys: str, step: int = 5) -> Sale:
    sale = Sale(cash_step=step, tax=till.tax, methods=till.methods)
    for key in keys:
        sale.add(till.products[key])
    return sale


def sell(till: Till, *payments: tuple[str, int | None], keys: tuple[str, ...] = ("pie",), step: int = 5) -> int:
    """Ring up `keys` and pay as given. An amount of None is whatever is still due."""
    sale = basket(till, *keys, step=step)
    for method, amount in payments:
        if method == CASH:
            sale.pay_cash(sale.cash_due if amount is None else amount)
        elif method == INVOICE:
            sale.pay_invoice(sale.due if amount is None else amount, "Maple Hall")
        elif method in ("Debit", "Credit"):
            sale.pay_exact(method, sale.due if amount is None else amount)
        else:
            sale.pay_other(method, sale.due if amount is None else amount, admin=True)
    number = till.complete(f"checkout {till.sale_count()}", "Alex", sale)
    till.saved()
    return number


def correct(till: Till, number: int, method: str, position: int = 0, request: str = "") -> bool:
    book = CorrectionStore(till.store)
    standing = book.standing(number)[position]
    new = book.correct(
        request or f"{number} {position} {method} {standing.correction}",
        number,
        standing,
        method,
        "Wrong button",
        "Alex",
        "Admin",
    )
    till.saved()
    return new


def paid(till: Till, number: int) -> list[tuple[str, int]]:
    return [(payment.method, payment.amount) for payment in CorrectionStore(till.store).standing(number)]


def rows(till: Till, table: str) -> list[tuple[object, ...]]:
    return till.store.db.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()


def payments_of(till: Till) -> tuple[dict[str, int], int, int]:
    """What each way of paying kept in the open day, the rounding, and what does not add up."""
    book = ReportStore(till.store)
    reach = book.between_closes(0)
    money = book.payments(reach)
    check = sales_table("product", list(COLUMNS), book.entries(reach), money)
    assert check.problem == "", check.problem
    return {way.method: way.kept for way in money.ways if way.kept}, money.rounding, len(money.corrections)


def close(till: Till) -> None:
    day = DayCloseService(till)
    day.save_count(max(day.summary().expected, 0), 0)
    day.finish("Admin", 0, False)


# ----- what is kept -----


def test_a_correction_is_a_new_record_and_the_payment_is_left_alone(till: Till) -> None:
    number = sell(till, ("Debit", None))
    before = rows(till, "payment")
    assert correct(till, number, CASH)
    assert rows(till, "payment") == before
    total = till.past_sale(number).tenders[0].applied
    assert paid(till, number) == [(CASH, total)]
    (made,) = CorrectionStore(till.store).history(number)
    assert (made.old_method, made.new_method, made.reason) == ("Debit", CASH, "Wrong button")
    assert (made.clerk, made.authorised_by) == ("Alex", "Admin")
    assert made.at


def test_neither_payments_nor_corrections_can_be_changed_or_removed(till: Till) -> None:
    number = sell(till, ("Debit", None))
    correct(till, number, CASH)
    for statement in (
        "UPDATE payment SET method = 'Cash'",
        "DELETE FROM payment",
        "INSERT OR REPLACE INTO payment SELECT * FROM payment",
        "UPDATE payment_correction SET new_method = 'Credit'",
        "DELETE FROM payment_correction",
        "INSERT OR REPLACE INTO payment_correction SELECT * FROM payment_correction",
    ):
        with pytest.raises(sqlcipher.IntegrityError):
            till.store.db.execute(statement)


def test_a_correction_can_be_corrected_and_the_chain_is_kept(till: Till) -> None:
    number = sell(till, ("Debit", None))
    correct(till, number, CASH)
    correct(till, number, "Credit")
    assert [payment[0] for payment in paid(till, number)] == ["Credit"]
    first, second = CorrectionStore(till.store).history(number)
    assert (first.new_method, second.old_method, second.new_method) == (CASH, CASH, "Credit")


def test_a_retry_records_it_once_and_a_request_is_not_reused(till: Till) -> None:
    number = sell(till, ("Debit", None))
    book = CorrectionStore(till.store)
    standing = book.standing(number)[0]
    assert book.correct("one", number, standing, CASH, "Wrong button", "Alex", "Admin")
    assert not book.correct("one", number, standing, CASH, "Wrong button", "Alex", "Admin")
    assert len(rows(till, "payment_correction")) == 1
    with pytest.raises(ValueError, match="something else"):
        book.correct("one", number, standing, "Credit", "Wrong button", "Alex", "Admin")


def test_a_payment_that_changed_since_it_was_shown_is_not_corrected(till: Till) -> None:
    number = sell(till, ("Debit", None))
    book = CorrectionStore(till.store)
    shown = book.standing(number)[0]
    correct(till, number, CASH)
    with pytest.raises(ValueError, match="has changed"):
        book.correct("late", number, shown, "Credit", "Wrong button", "Alex", "Admin")


def test_a_correction_must_follow_on_from_how_the_payment_stands(till: Till) -> None:
    number = sell(till, ("Debit", 335), ("Credit", None))
    other = sell(till, ("Debit", None))
    correct(till, number, CASH)
    correct(till, other, CASH)
    correct(till, number, "Debit")
    first, second = CorrectionStore(till.store).history(number)
    (elsewhere,) = CorrectionStore(till.store).history(other)

    def insert(previous: int | None, old: str, amount: int, position: int = 0) -> None:
        till.store.db.execute(
            "INSERT INTO payment_correction (request, at, sale_id, position, previous, old_method, old_amount,"
            " new_method, new_amount, reason, clerk, authorised_by)"
            " VALUES ('raw', 'x', ?, ?, ?, ?, ?, 'link', ?, 'why', 'Alex', 'Admin')",
            (number, position, previous, old, amount, amount),
        )

    for previous, old, amount, position in (
        (second.id, "Debit", 336, 0),  # not what it stands at
        (second.id, "Credit", 335, 0),  # not the way it stands
        (elsewhere.id, "Debit", 335, 0),  # follows another payment's correction
        (first.id, "Debit", 335, 0),  # follows one already followed
        (None, "Debit", 335, 0),  # as if it had never been corrected
        (second.id, "Debit", 335, 1),  # another payment of the same sale
    ):
        with pytest.raises(sqlcipher.IntegrityError):
            insert(previous, old, amount, position)
    insert(second.id, "Debit", 335)


def test_a_correction_leaves_payouts_alone(till: Till) -> None:
    number = sell(till, ("Debit", None))
    service = PayoutService(till, 5)
    payee = service.put_payee(Payee(0, service.put_kind(PayeeKind(0, "Staff")), "Robin"))
    made, _, _ = service.pay("p", Order(payee, 500, "cash"), "Alex", "1234", 0.0)
    assert made
    till.saved()
    before = rows(till, "payout"), DayCloseService(till).summary()
    correct(till, number, CASH)
    after = DayCloseService(till).summary()
    cash = paid(till, number)[0][1]
    assert rows(till, "payout") == before[0] and after.payouts == before[1].payouts
    assert after.expected == before[1].expected + cash


# ----- money -----


@pytest.mark.parametrize("step", [1, 5, 10, 25])
@pytest.mark.parametrize("keys", [("pie",), ("pie", "bread"), ("juice",), ("cheese", "jam")])
def test_a_corrected_sale_stands_as_if_it_had_been_rung_up_right(till: Till, keys: tuple[str, ...], step: int) -> None:
    for wrong, right in (("Debit", CASH), (CASH, "Debit")):
        corrected = sell(till, (wrong, None), keys=keys, step=step)
        correct(till, corrected, right)
        twin = sell(till, (right, None), keys=keys, step=step)
        one, other = till.past_sale(corrected), till.past_sale(twin)
        assert paid(till, corrected) == paid(till, twin)
        assert (one.tenders, one.rounding) == (other.tenders, other.rounding)
        quantities = [line.quantity for line in one.lines]
        assert [q.handover for q in till.quotes(corrected, quantities, False)] == [
            q.handover for q in till.quotes(twin, quantities, False)
        ]


@pytest.mark.parametrize("step", [5, 25])
def test_a_split_sale_stands_as_if_it_had_been_rung_up_right(till: Till, step: int) -> None:
    for wrong, right in (("Debit", CASH), (CASH, "Debit")):
        corrected = sell(till, ("Credit", 500), (wrong, None), step=step)
        correct(till, corrected, right, position=1)
        twin = sell(till, ("Credit", 500), (right, None), step=step)
        assert paid(till, corrected) == paid(till, twin)
        assert till.past_sale(corrected).rounding == till.past_sale(twin).rounding


def test_the_screen_says_why_cash_is_not_offered(till: Till) -> None:
    number = sell(till, ("Debit", 333), ("Credit", None))
    desk = CorrectionDesk(till)
    desk.open(number)
    desk.choose_payment(0)
    assert "cannot be paid in coins" in desk.view()["cashNote"]
    desk.choose_payment(1)
    assert desk.view()["cashNote"] == ""


def test_only_the_last_payment_is_rounded(till: Till) -> None:
    number = sell(till, ("Debit", 325), ("Credit", None), step=25)
    correct(till, number, CASH, position=0)
    assert paid(till, number)[0] == (CASH, 325)
    assert till.past_sale(number).rounding == 0
    ways, rounding, _ = payments_of(till)
    assert ways[CASH] == 325 and rounding == 0
    # A non-last cash payment corrected away and back again is allowed too.
    correct(till, number, "Debit", position=0)
    correct(till, number, CASH, position=0)
    assert paid(till, number)[0] == (CASH, 325)


@pytest.mark.parametrize(("amount", "step"), [(502, 5), (333, 25)])
def test_a_non_last_payment_that_is_not_a_coin_multiple_cannot_be_corrected_to_cash(
    till: Till, amount: int, step: int
) -> None:
    number = sell(till, ("Debit", amount), ("Credit", None), keys=("pie", "bread"), step=step)
    refused(till, number, CASH, "coins", position=0)
    with pytest.raises(ValueError, match="coins"):
        corrected_amount(amount, CASH, False, 0, step)
    desk = CorrectionDesk(till)
    desk.open(number)
    desk.choose_payment(0)
    assert CASH not in [choice["key"] for choice in desk.view()["targets"]]
    desk.choose_method(CASH)
    assert desk.method == ""
    # The last payment can still become cash (and be rounded), and non-cash targets remain available.
    correct(till, number, "link", position=0)
    assert paid(till, number)[0] == ("link", amount)
    desk.choose_payment(1)
    assert CASH in [choice["key"] for choice in desk.view()["targets"]]
    correct(till, number, CASH, position=1)
    assert paid(till, number)[1][0] == CASH


def test_a_non_last_payment_can_become_cash_at_any_cent_amount_when_step_is_one(till: Till) -> None:
    number = sell(till, ("Debit", 502), ("Credit", None), keys=("pie", "bread"), step=1)
    desk = CorrectionDesk(till)
    desk.open(number)
    desk.choose_payment(0)
    assert CASH in [choice["key"] for choice in desk.view()["targets"]]
    correct(till, number, CASH, position=0)
    assert paid(till, number)[0] == (CASH, 502)


def test_the_day_counts_the_correction_and_expects_the_cash(till: Till) -> None:
    number = sell(till, ("Debit", None), step=25)
    exact = till.past_sale(number).tenders[0].applied
    day = DayCloseService(till)
    before = day.summary().expected
    day.save_count(before, 0)
    correct(till, number, CASH)
    assert day.is_stale(0)
    cash = paid(till, number)[0][1]
    summary = day.summary()
    assert summary.expected == before + cash
    assert dict(summary.totals.corrections) == {"Debit": -exact, CASH: cash}
    assert summary.totals.drawer_corrections == cash
    twin_day = payments_of(till)
    assert twin_day == ({CASH: cash}, cash - exact, 1)


def test_a_closed_day_stays_as_it_was_and_the_correction_shows_when_it_was_made(till: Till) -> None:
    number = sell(till, ("Debit", None))
    close(till)
    book = ReportStore(till.store)

    def closed() -> tuple[object, ...]:
        reach = book.between_closes(1)
        money = book.payments(reach)
        table = sales_table(BY_METHOD, list(COLUMNS), book.entries(reach), money)
        return rows(till, "day_close"), export_csv(table), money

    before = closed()
    opening = DayCloseService(till).summary().expected
    correct(till, number, CASH)
    assert closed() == before
    cash = paid(till, number)[0][1]
    summary = DayCloseService(till).summary()
    # The drawer was counted when that day was closed: whatever was in it is in the float already.
    assert summary.expected == opening and summary.totals.drawer_corrections == 0
    assert dict(summary.totals.corrections)[CASH] == cash
    ways, _, count = payments_of(till)
    assert ways == {"Debit": -(before[2].ways[0].taken), CASH: cash} and count == 1
    reach = book.between_closes(0)
    money = book.payments(reach)
    table = sales_table(BY_METHOD, list(COLUMNS), book.entries(reach), money)
    assert [column.title for column in table.columns][-2:] == ["Corrected", "Kept"]
    text = export_csv(table)
    assert "Wrong button" in text and "Alex" in text and "Admin" in text and f"{number}" in text
    close(till)
    assert book.close_history()[0].cash_corrections == 0


def test_a_closed_day_keeps_the_cash_correction_of_its_own_sales(till: Till) -> None:
    number = sell(till, ("Debit", None))
    before = DayCloseService(till).summary().expected
    correct(till, number, CASH)
    cash = paid(till, number)[0][1]
    close(till)
    record = ReportStore(till.store).close_history()[0]
    assert (record.cash_sales, record.cash_corrections, record.expected) == (0, cash, before + cash)


def test_the_close_says_what_is_for_closed_days_when_every_method_comes_to_nothing(till: Till) -> None:
    old = sell(till, (CASH, None))
    close(till)
    today = sell(till, ("Debit", None))
    correct(till, old, "Debit")
    correct(till, today, CASH)
    totals = DayCloseService(till).summary().totals
    assert totals.corrections == () and totals.drawer_corrections > 0
    text = corrections_text(totals.corrections, totals.drawer_corrections, till.method_name)
    assert text.startswith("Cash -$") and "for closed days" in text and "no change" in text
    assert corrections_text((), 0, till.method_name) == ""


def test_a_correction_shows_under_the_day_it_was_made_by_date_too(till: Till) -> None:
    number = sell(till, ("Debit", None))
    till.store.clock = lambda: "2030-01-02T12:00:00+00:00"
    correct(till, number, CASH)
    money = ReportStore(till.store).payments(Reach((1893456000, 1893628800)))
    assert len(money.corrections) == 1 and money.sales == 0


def test_a_refund_after_a_correction_goes_back_the_corrected_way(till: Till) -> None:
    number = sell(till, ("Debit", None), step=1)
    correct(till, number, CASH)
    quantities = [line.quantity for line in till.past_sale(number).lines]
    (quote,) = till.quotes(number, quantities, False)
    assert quote.handover.cash == paid(till, number)[0][1] and not quote.handover.other


def test_a_refund_reviewed_before_a_correction_is_looked_at_again(till: Till) -> None:
    number = sell(till, ("Debit", None))
    quantities = [line.quantity for line in till.past_sale(number).lines]
    (quote,) = till.quotes(number, quantities, False)
    correct(till, number, CASH)
    with pytest.raises(SaveFailed) as failed:
        till.refund("r", number, "Alex", "Changed their mind", quote, frozenset(), False)
    assert isinstance(failed.value.__cause__, RefundChanged)


def test_a_reprinted_receipt_and_a_search_show_the_corrected_method(till: Till) -> None:
    number = sell(till, ("Debit", None))
    correct(till, number, CASH)
    saved = till.sale_receipt(number)
    assert [(p.method, p.received - p.applied) for p in saved.payments] == [(CASH, 0)]
    assert saved.corrected
    assert saved.total + saved.rounding == saved.payments[0].applied
    assert till.sale_count(query="Debit") == 0
    assert till.sale_count(query="Cash", method_keys=(CASH,)) == 1


def test_goods_reports_by_supplier_and_clerk_are_unchanged(till: Till) -> None:
    number = sell(till, ("Debit", None), step=1)
    book = ReportStore(till.store)
    reach = book.between_closes(0)
    before = book.entries(reach)
    correct(till, number, "Credit")
    assert book.entries(reach) == before
    for group in ("supplier", "clerk"):
        table = sales_table(group, list(COLUMNS), before, book.payments(reach))
        assert dict(table.lines)["Of that, Credit"] == paid(till, number)[0][1]
        assert dict(table.lines)["Of that, Debit"] == 0


# ----- what is refused -----


def refused(till: Till, number: int, method: str, words: str, position: int = 0) -> None:
    with pytest.raises(ValueError, match=words):
        correct(till, number, method, position)
    assert rows(till, "payment_correction") == []


@pytest.mark.parametrize(("method", "amount"), [("Voucher", 500), ("stamps", 300), ("meal", 100), ("gift", 100)])
def test_vouchers_and_methods_with_their_own_rules_are_neither_corrected_nor_corrected_to(
    till: Till, method: str, amount: int
) -> None:
    if method in ("Voucher", "meal"):
        till.set_eligible(["pie"], method, True)
    number = sell(till, (method, amount), (CASH, None))
    refused(till, number, "Debit", "no rule")
    refused(till, number, method, "no rule", position=1)
    # The rest of that sale can still be put right.
    correct(till, number, "Debit", position=1)


def test_a_method_that_gives_change_is_not_corrected(till: Till) -> None:
    number = sell(till, ("note", None))
    refused(till, number, CASH, "no rule")


def test_an_invoice_is_not_corrected_here(till: Till) -> None:
    number = sell(till, (INVOICE, None))
    refused(till, number, CASH, "Invoices")
    other = sell(till, ("Debit", None))
    refused(till, other, INVOICE, "Invoices")


def test_a_sale_with_a_refund_is_not_corrected(till: Till) -> None:
    number = sell(till, ("Debit", None), keys=("pie", "bread"))
    quantities = [till.past_sale(number).lines[0].quantity, 0]
    (quote,) = till.quotes(number, quantities, False)
    till.refund("r", number, "Alex", "Changed their mind", quote, frozenset(), False)
    refused(till, number, CASH, "refund")


def test_the_same_method_one_switched_off_and_no_reason_are_refused(till: Till) -> None:
    number = sell(till, ("Debit", None))
    refused(till, number, "Debit", "already")
    refused(till, number, "nothing", "not in use")
    till.put_method(replace(till.others["link"], active=False))
    refused(till, number, "link", "not in use")
    book = CorrectionStore(till.store)
    standing = book.standing(number)[0]
    for reason, clerk, admin in (("  ", "Alex", "Admin"), ("why", "", "Admin"), ("why", "Alex", "")):
        with pytest.raises(ValueError):
            book.correct("x", number, standing, CASH, reason, clerk, admin)
    assert rows(till, "payment_correction") == []


def test_an_owners_plain_method_can_be_corrected_both_ways(till: Till) -> None:
    number = sell(till, ("link", None))
    correct(till, number, "Debit")
    correct(till, number, "link")
    assert paid(till, number)[0][0] == "link"


def test_a_method_the_sale_holds_under_other_rules_is_not_corrected_to(till: Till) -> None:
    till.put_method(replace(LINK, same_form=True))
    number = sell(till, ("link", 300), ("Debit", None))
    till.put_method(LINK)  # plain now, but not for what this sale already took
    refused(till, number, "link", "other rules", position=1)
    desk = CorrectionDesk(till)
    desk.open(number)
    desk.choose_payment(1)
    assert "link" not in [choice["key"] for choice in desk.view()["targets"]]
    other = sell(till, ("link", 300), ("Debit", None))
    correct(till, other, "link", position=1)  # held as it is set up now


def test_no_drawer_change_is_not_said_as_nothing_going_down(till: Till) -> None:
    number = sell(till, ("Debit", None))
    desk = CorrectionDesk(till)
    desk.open(number)
    assert (
        desk._cash_note("Debit", 2, CASH, 0) == "Expected cash in the drawer does not change. The drawer is not opened."
    )


def test_an_unfinished_checkout_is_not_a_sale_to_correct(till: Till) -> None:
    sale = basket(till, "pie")
    sale.pay_exact("Debit", 100)
    till.save_pending("unfinished", "Alex", sale)
    assert CorrectionStore(till.store).standing(1) == []
    with pytest.raises(ValueError, match="Reverse payment"):
        CorrectionStore(till.store).check(1)


# ----- backups and older tills -----


def figures(till: Till) -> dict[str, int]:
    return dict(till.store.db.execute("SELECT method, sum(applied) FROM standing_payment GROUP BY method").fetchall())


def trial_sale(till: Till, key: str, card: bool) -> int:
    sale = Sale(cash_step=5)
    sale.add(till.products[key])
    if card:
        sale.pay_exact("Debit", sale.due)
    else:
        sale.pay_cash(sale.cash_due)
    return till.complete(f"c{till.sale_count()}", "Alex", sale)


def test_the_restore_figures_are_as_corrected(tmp_path: Path) -> None:
    folder, saved = tmp_path / "till", tmp_path / "saved.db"
    till, _ = open_past_setup(folder)
    number = trial_sale(till, "pie", card=True)
    trial_sale(till, "jam", card=False)
    close(till)
    correct(till, number, CASH)  # in the day after its sale
    expected = sorted(figures(till).items())
    book = ReportStore(till.store)
    kept: dict[str, int] = {}
    for back in (0, 1):  # every closed day and the open one add up to the same
        for way in book.payments(book.between_closes(back)).ways:
            kept[way.method] = kept.get(way.method, 0) + way.kept
    assert sorted((method, amount) for method, amount in kept.items() if amount) == expected
    database.backup(till.store.db, saved, read_key(folder / "till.key"))
    till.close()
    done = restore.restore(saved, folder, lambda: pytest.fail("no key should be asked for"))
    assert [(method, amount) for method, amount in done.tenders] == expected
    assert [method for method, _ in done.tenders] == ["Cash"]
    till = open_trial(folder, demo.PRODUCTS, demo.TAX)
    try:
        assert [method for method, _ in paid(till, number)] == [CASH]
        assert [made.new_method for made in CorrectionStore(till.store).history(number)] == [CASH]
        with pytest.raises(sqlcipher.IntegrityError):
            till.store.db.execute("UPDATE payment_correction SET reason = 'other'")
        assert correct(till, number, "Credit")
        assert [method for method, _ in paid(till, number)] == ["Credit"]
    finally:
        till.close()


def test_the_restore_figures_take_off_change_given_as_the_day_does(tmp_path: Path) -> None:
    folder, saved = tmp_path / "till", tmp_path / "saved.db"
    till, _ = open_past_setup(folder)
    till.put_method(GIFT)
    sale = Sale(cash_step=5, methods=till.methods)
    sale.add(till.products["pie"])
    sale.pay_other("gift", sale.due + 200, admin=True)  # two dollars of cash go back
    number = till.complete("gift", "Alex", sale)
    trial_sale(till, "jam", card=True)
    day = dict(DayCloseService(till).summary().totals.sales_by_method)
    assert day[CASH] == -200
    database.backup(till.store.db, saved, read_key(folder / "till.key"))
    till.close()
    done = restore.restore(saved, folder, lambda: pytest.fail("no key should be asked for"))
    assert dict(done.tenders) == {{"gift": GIFT.name}.get(way, way): amount for way, amount in day.items()}
    assert number


def test_a_backup_from_before_corrections_restores_migrates_and_can_be_corrected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    folder, saved = tmp_path / "till", tmp_path / "saved.db"
    folder.mkdir()
    key = create_key(folder / "till.key")
    with monkeypatch.context() as old:
        old.setattr(database, "MIGRATIONS", database.MIGRATIONS[:30])
        db = database.connect(folder / "till.db", key)
        store = Store(db)
        store.initialise(demo.PRODUCTS, demo.TAX)
        pie = store.products(["pie"])[0]
        sale = Sale(cash_step=5)
        sale.add(pie)
        sale.pay_exact("Debit", sale.due)
        line = sale.priced()[0]
        with db:
            number = int(
                db.execute(
                    "INSERT INTO sale (checkout, at, clerk, total, rounding, discount, discount_label, cash_step)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    ("old", store.clock(), "Alex", sale.total, sale.rounding, 0, "", sale.cash_step),
                ).lastrowid
            )
            db.execute(
                "INSERT INTO sale_line (sale_id, position, product_key, name, price, unit, quantity, net,"
                " typed_weight, eligible, tax_points, tax, tax_included, discount, discount_kind, discount_value,"
                " discount_cents, discount_label, gross_weight, tare_weight, tare_source, category, supplier)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    number,
                    0,
                    pie.key,
                    pie.display_name,
                    pie.price,
                    pie.unit,
                    line.quantity,
                    line.gross,
                    line.typed_weight,
                    "",
                    line.tax_points,
                    line.tax,
                    line.tax_included,
                    line.off,
                    line.discount_kind,
                    line.discount_value,
                    line.discount_cents,
                    line.discount_label,
                    line.gross_weight,
                    line.tare_weight,
                    line.tare_source,
                    pie.category,
                    pie.supplier,
                ),
            )
            db.execute(
                "INSERT INTO payment (sale_id, position, method, applied, received, vouchers, denomination,"
                " restricted, same_form, gives_change) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (number, 0, "Debit", sale.due, sale.due, 0, 0, 0, 0, 0),
            )
        database.backup(db, saved, key)
        db.close()
    assert main(["--restore", str(saved), "--trial", str(folder)]) == 0
    assert "Debit: " in capsys.readouterr().out
    till = open_trial(folder, demo.PRODUCTS, demo.TAX)
    try:
        assert till.store.db.execute("PRAGMA user_version").fetchone()[0] == len(database.MIGRATIONS)
        correct(till, number, CASH)
        assert [method for method, _ in paid(till, number)] == [CASH]
    finally:
        till.close()


def test_blank_reason_is_rejected_and_previous_reason_kept(till: Till) -> None:
    number = sell(till, ("Debit", None))
    desk = CorrectionDesk(till)
    desk.open(number)
    desk.set_reason("Customer switched to debit card")
    for blank in ("", "   ", "\t\n"):
        with pytest.raises(ValueError, match=r"Type a reason\."):
            desk.set_reason(blank)
    assert desk.reason == "Customer switched to debit card"


def test_history_is_paged_newest_first_without_static_earlier_label(till: Till) -> None:
    number = sell(till, ("Debit", None))
    for method in (CASH, "Credit", "Debit", CASH):
        correct(till, number, method)
    desk = CorrectionDesk(till)
    desk.open(number)
    first = desk.view()
    assert first["historyPage"] == 0 and first["historyPages"] == 2
    assert len(first["history"]) == 3
    assert "earlier" not in first
    assert "Debit" in first["history"][0] and "Cash" in first["history"][0]
    desk.turn_history(1)
    second = desk.view()
    assert second["historyPage"] == 1 and second["historyPages"] == 2
    assert len(second["history"]) == 1
    assert "Debit" in second["history"][0] and "Cash" in second["history"][0]
    desk.turn_history(5)
    assert desk.view()["historyPage"] == 1
    desk.turn_history(-5)
    assert desk.view()["historyPage"] == 0


def test_recent_sales_marks_corrected_sales(till: Till) -> None:
    plain = sell(till, ("Debit", None))
    changed = sell(till, ("Debit", None))
    correct(till, changed, CASH)
    by_number = {row[0]: row[5] for row in till.recent_sales(10, 0)}
    assert by_number[changed] is True
    assert by_number[plain] is False


def test_turning_a_search_of_corrected_sales_counts_them_once(till: Till) -> None:
    numbers = [sell(till, ("Debit", None)) for _ in range(SALES + 1)]
    for number in numbers:
        correct(till, number, "Credit")
    desk = RefundDesk(till)
    desk.set_query("Credit")

    asked: list[str] = []
    till.store.db.set_trace_callback(asked.append)
    try:
        desk.turn(5)  # past the last page
        view = desk.view()
    finally:
        till.store.db.set_trace_callback(None)

    assert (view["page"], view["pages"]) == (1, 2)
    assert [sale["number"] for sale in view["sales"]] == numbers[:1]
    assert sum(statement.startswith("SELECT count(*) FROM sale s") for statement in asked) == 1
    desk.turn(-1)
    assert [sale["number"] for sale in desk.view()["sales"]] == numbers[:0:-1]
    desk.set_query("Debit")
    assert desk.view()["sales"] == []
