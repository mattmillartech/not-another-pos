"""Ways of paying the owner sets up, and invoices: their rules, what is kept of them, and what refunds give back."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from random import Random

import pytest
from sqlcipher3 import dbapi2 as sqlcipher
from trial import add_demo_voucher

from napos import demo
from napos.data import database
from napos.data.invoices import InvoiceStore
from napos.data.keys import create_key
from napos.data.reports import Reach, ReportStore
from napos.data.store import Quote, Store
from napos.devices import CashDrawerSimulator
from napos.domain.catalog_csv import auto_map_headers, export_catalog_csv, parse_csv_bytes, validate_import
from napos.domain.invoices import WAYS
from napos.domain.methods import FREE_CHANGE, MAX_ACTIVE, MAX_CHANGE, OtherMethod
from napos.domain.refunds import CASH, INVOICE, Method, RefundBlocked, clash
from napos.domain.reports import voucher_table
from napos.domain.sale import Product, Sale
from napos.services.access import hash_passcode
from napos.services.day_close import DayCloseService
from napos.services.invoices import InvoiceDesk, InvoiceService
from napos.services.methods import MethodDesk
from napos.services.refunds import RefundDesk
from napos.services.till import SaveFailed, Till, open_demo, open_trial

GIFT = OtherMethod("gift", "Gift certificate", same_form=True, change=True)
COUPON = OtherMethod("coupon", "Paper coupon", face=200, change=True)
TOKENS = OtherMethod("tokens", "Market token", face=100, restricted=True, same_form=True)
STAMPS = OtherMethod("stamps", "Stamp card", face=300, same_form=True)
MEAL = OtherMethod("meal", "Meal card", restricted=True, same_form=True)
LINK = OtherMethod("link", "Pay link")
COPY = (
    "INSERT INTO invoice_payment SELECT 9, 'x', at, invoice_id, way, {}, note, clerk, authorised_by, {}"
    " FROM invoice_payment WHERE id = {}"
)
EVERY = (demo.VOUCHER, GIFT, COUPON, TOKENS, STAMPS, MEAL, LINK)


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


def give_back(till: Till, number: int, quantities: list[int], request: str, instead: bool = False) -> Quote:
    quote = till.quotes(number, quantities, instead)[0]
    till.refund(request, number, "Alex", "Changed their mind", quote, frozenset(), instead)
    return quote


def invoiced(till: Till, *keys: str, customer: str = "Maple Hall", note: str = "") -> int:
    sale = basket(till, *keys)
    sale.pay_invoice(sale.due, customer, note)
    return till.complete(f"{customer}{till.sale_count()}", "Alex", sale)


# ----- the rules of a method -----


def test_a_method_cannot_have_rules_that_no_refund_could_follow() -> None:
    for good in EVERY:
        good.check()
    for bad in (
        replace(LINK, name=""),
        replace(LINK, name="n" * 25),
        replace(LINK, name="debit"),
        replace(LINK, name="cheque"),
        replace(LINK, face=-1),
        replace(MEAL, same_form=False),
        replace(MEAL, change=True),
        replace(STAMPS, change=True),
    ):
        with pytest.raises(ValueError):
            bad.check()


def test_two_programmes_never_pay_for_one_sale(till: Till) -> None:
    assert clash([TOKENS.rules, MEAL.rules]) and clash([STAMPS.rules, demo.VOUCHER.rules])
    assert not clash([STAMPS.rules, MEAL.rules, GIFT.rules, COUPON.rules, STAMPS.rules])
    till.put_product(replace(till.products["pie"], eligible=frozenset({"tokens", "Voucher"})))
    sale = basket(till, "pie")
    sale.pay_other("Voucher", 500)
    with pytest.raises(ValueError, match="Only one voucher programme"):
        sale.pay_other("tokens", 100)
    sale.pay_other("Voucher", 500)  # more of the same is fine
    assert sale.due == 650


def test_each_method_pays_only_for_the_goods_marked_for_it(till: Till) -> None:
    till.put_product(replace(till.products["pie"], eligible=frozenset({"tokens"})))
    sale = basket(till, "bread", "pie", "soap")
    assert (sale.due_for("Voucher"), sale.due_for("tokens"), sale.due_for("meal")) == (650, 1650, 0)
    assert sale.due_for("gift") == sale.due == 650 + 1650 + 599
    with pytest.raises(ValueError):
        sale.pay_other("meal", 100)


def test_change_comes_out_of_the_drawer_and_is_rounded_to_a_coin(till: Till) -> None:
    sale = basket(till, "coffee", "soap")  # $8.74
    paid = sale.pay_other("gift", 2000)
    assert (paid.change, paid.applied, paid.unused, sale.rounding, sale.cash_taken) == (1125, 875, 0, 1, -1125)
    assert sale.complete
    short = basket(till, "soap")
    short.pay_other("coupon", 400)
    assert (short.due, short.payments[0].change) == (199, 0)
    short.pay_other("coupon", 200)
    assert short.complete and short.cash_taken == 0 and short.rounding == 1  # a cent is no coin
    exact = basket(till, "soap")
    with pytest.raises(ValueError, match="gives no change"):
        exact.pay_other("link", 600)


def test_no_more_vouchers_are_taken_than_it_takes(till: Till) -> None:
    sale = basket(till, "juice", "soap")  # $4.50 of it is marked
    with pytest.raises(ValueError, match="more vouchers than it takes"):
        sale.pay_other("Voucher", 1500)
    assert not sale.payments and sale.vouchers_for("Voucher") == 1
    assert (sale.pay_other("Voucher", 500).unused, sale.vouchers_for("Voucher")) == (50, 0)
    gives_change = basket(till, "soap")  # $5.99
    with pytest.raises(ValueError, match="more vouchers than it takes"):
        gives_change.pay_other("coupon", 800)
    assert gives_change.pay_other("coupon", 600).change == 0
    whole = basket(till, "pie", "pie")
    whole.pay_other("coupon", 3400)
    assert whole.complete and whole.payments[0].change == 100


def test_a_lot_of_change_needs_the_admin_and_is_never_more_than_a_payout(till: Till) -> None:
    def pay(received: int, admin: bool = False) -> int:
        return basket(till, "coffee").pay_other("gift", received, admin).change

    assert pay(275 + FREE_CHANGE) == FREE_CHANGE
    with pytest.raises(ValueError, match=r"change above \$100.00 needs the admin"):
        pay(280 + FREE_CHANGE)
    assert pay(280 + FREE_CHANGE, admin=True) == FREE_CHANGE + 5
    assert pay(275 + MAX_CHANGE, admin=True) == MAX_CHANGE
    with pytest.raises(ValueError, match=r"more than \$10,000.00 in change"):
        pay(99_999_900, admin=True)
    cash = basket(till, "coffee")
    assert cash.pay_cash(100_275).change == 100_000  # as ever: it is change for cash that came in


@pytest.mark.parametrize("step", [1, 5, 10])
def test_change_always_settles_the_sale_and_is_never_more_than_was_handed_over(step: int) -> None:
    for due in range(1, 60):
        for received in range(due + 1, due + 60):
            sale = Sale(cash_step=step, methods={"gift": GIFT.rules})
            sale.add(Product("x", "X", due, ""))
            paid = sale.pay_other("gift", received)
            assert sale.complete and paid.change % step == 0 and 0 <= paid.change <= received
            assert abs(sale.rounding) < step


@pytest.mark.parametrize(
    ("denomination", "received"),
    [(0, 500), (0, 300), (100, 100)],
    ids=["above-due", "between-eligible-and-due", "voucher"],
)
def test_sale_refuses_restricted_method_that_gives_change(denomination: int, received: int) -> None:
    bad = Method("bad", denomination=denomination, restricted=True, same_form=True, change=True)
    sale = Sale(cash_step=5, methods={"bad": bad, "gift": GIFT.rules, "coupon": COUPON.rules})
    sale.add(Product("marked", "Marked", 3, "", eligible=frozenset({"bad"})))
    sale.add(Product("plain", "Plain", 490, ""))
    assert sale.due == 493 and sale.due_for("bad") == 3

    assert sale.refuses("bad") == "Change would be cash for something other than marked products."
    with pytest.raises(ValueError, match="Change would be cash for something other than marked products"):
        sale.offer("bad", received)
    with pytest.raises(ValueError, match="Change would be cash for something other than marked products"):
        sale.pay_other("bad", received)
    if not denomination:
        with pytest.raises(ValueError, match="Change would be cash for something other than marked products"):
            sale.pay_exact("bad", 3)
    assert sale.payments == [] and sale.rounding == 0 and sale.due == 493

    gift_sale = Sale(cash_step=5, methods={"gift": GIFT.rules})
    gift_sale.add(Product("item", "Item", 493, ""))
    gift_paid = gift_sale.pay_other("gift", 500)
    assert (gift_paid.change, gift_paid.applied, gift_sale.rounding, gift_sale.due) == (5, 495, 2, 0)

    coupon_sale = Sale(cash_step=5, methods={"coupon": COUPON.rules})
    coupon_sale.add(Product("item", "Item", 493, ""))
    coupon_paid = coupon_sale.pay_other("coupon", 600)
    assert (coupon_paid.change, coupon_paid.applied, coupon_sale.rounding, coupon_sale.due) == (105, 495, 2, 0)


def test_a_sale_keeps_the_rules_of_what_has_paid_for_part_of_it(till: Till) -> None:
    sale = basket(till, "bread", "jam")
    sale.pay_other("Voucher", 500)
    till.put_method(replace(demo.VOUCHER, face=1000, active=False))
    sale.methods = till.methods
    sale.pay_other("Voucher", 500)  # still $5 each on this sale
    assert basket(till, "bread").methods.get("Voucher") is None
    with pytest.raises(ValueError, match="not set up"):
        basket(till, "bread").pay_other("Voucher", 1000)


# ----- a trial starts with none, and renaming or switching off loses nothing -----


def test_a_new_trial_has_no_other_method_and_marks_no_product(tmp_path: Path) -> None:
    till = open_trial(tmp_path, demo.PRODUCTS, demo.TAX, demo.people())
    assert not till.others and not till.methods and not any(p.eligible for p in till.products.values())
    till.close()


def test_old_sales_keep_their_rules_and_reports_the_new_name(till: Till) -> None:
    sale = basket(till, "bread", "coffee")
    sale.pay_other("Voucher", 1000)
    sale.pay_cash(275)
    number = till.complete("old", "Alex", sale)
    till.put_method(replace(demo.VOUCHER, name="County voucher", face=2000, active=False))
    till.put_product(replace(till.products["bread"], eligible=frozenset()))
    desk = RefundDesk(till)
    desk.open(number)
    assert desk.view()["paid"] == "Paid with County voucher $6.50, Cash $2.75"
    desk.everything(True)
    assert desk.view()["gives"] == [
        {"label": "Cash", "amount": "$2.75"},
        {"label": "2 \u00d7 County voucher", "amount": "$10.00"},
    ]
    entries = ReportStore(till.store).vouchers(Reach())
    table = voucher_table(entries, till.method_name)
    assert table.total[2:7] == (2, None, 1000, 650, 350) and table.lines == (("County voucher, 2 \u00d7 $5.00", 1000),)


def test_vouchers_that_gave_change_are_claimed_whole(till: Till, drawer: CashDrawerSimulator) -> None:
    sale = basket(till, "lemonade")
    sale.pay_other("coupon", 400)
    number = till.complete("c", "Alex", sale)
    assert till.open_for_sale(number) == "" and drawer.pulses == 1  # 50 cents change came out of it
    assert dict(till.day_totals().sales_by_method) == {"coupon": 400, "Cash": -50}
    (entry,) = ReportStore(till.store).vouchers(Reach())
    assert (entry.face, entry.used, entry.unused) == (400, 400, 0)


def test_names_are_told_apart_and_only_so_many_are_in_use(till: Till) -> None:
    with pytest.raises(ValueError, match="already a method"):
        till.put_method(OtherMethod("new", "gift CERTIFICATE"))
    till.put_method(OtherMethod("eighth", "Eighth"))
    assert len(till.methods) == MAX_ACTIVE
    with pytest.raises(ValueError, match="At most"):
        till.put_method(OtherMethod("ninth", "Ninth"))
    till.put_method(OtherMethod("ninth", "Ninth", active=False))
    assert Store(till.store.db).methods() == list(till.others.values())


def test_the_owner_sets_the_rules_one_by_one(till: Till) -> None:
    desk = MethodDesk(till)
    desk.add("  Harbour   token ")
    one = desk.one
    assert one and (one.name, one.active, one.rules) == ("Harbour token", False, Method(one.key))
    desk.toggle("change")
    desk.type_face()
    for typed in ("", "0", "2000", "1.234"):
        with pytest.raises(ValueError, match="worth"):
            desk.set_face(typed)
    desk.set_face("2.50")
    assert desk.one and desk.one.change and desk.one.face == 250
    desk.toggle("restricted")  # which cannot give change, and is refunded as itself
    assert desk.one and (desk.one.same_form, desk.one.change) == (True, False)
    for barred in ("same_form", "change"):
        with pytest.raises(ValueError):
            desk.toggle(barred)
    assert desk.view()["one"]["marked"].startswith("0 products are marked")
    with pytest.raises(ValueError, match="Mark products"):
        desk.toggle("active")
    assert desk.one and not desk.one.active
    desk.open_marking()
    desk.toggle_product("bread")
    desk.close_marking()
    desk.toggle("active")
    assert till.methods[one.key] == Method(one.key, 250, True, True)
    assert desk.view()["one"]["marked"].startswith("1 product is marked")


def test_bulk_category_marking_and_restricted_guard(till: Till) -> None:
    desk = MethodDesk(till)
    desk.add("Food pass")
    key = desk.picked
    desk.toggle("active")  # unrestricted can be activated right away
    assert desk.one and desk.one.active
    desk.toggle("restricted")  # switching restricted ON with 0 marked products switches it off
    assert desk.one and desk.one.restricted and not desk.one.active

    desk.open_marking()
    view = desk.view()
    assert view["marking"] and view["markPages"] > 1
    food_keys = [p.key for p in till.products.values() if p.category == "Food"]
    assert food_keys

    # Partial mark first, then category toggle marks all remaining products in the category.
    desk.toggle_product(food_keys[0])
    assert key in till.products[food_keys[0]].eligible
    desk.toggle_category("Food")
    assert all(key in till.products[k].eligible for k in food_keys)
    food_row = next(c for c in desk.view()["markCategories"] if c["name"] == "Food")
    assert food_row["all"] and food_row["marked"] == len(food_keys)

    # Tapping the fully marked category clears all products in it.
    desk.toggle_category("Food")
    assert all(key not in till.products[k].eligible for k in food_keys)
    with pytest.raises(ValueError, match="Mark products"):
        desk.toggle("active")

    # Mark across pages individually, then activate.
    desk.turn_products(1)
    assert desk.view()["markPage"] == 1
    page_two_key = desk.view()["markProducts"][0]["key"]
    desk.toggle_product(page_two_key)
    assert key in till.products[page_two_key].eligible
    desk.close_marking()
    desk.toggle("active")
    assert desk.one and desk.one.active


# ----- marks in product files -----


def test_marks_go_out_and_come_back_by_name() -> None:
    names = {"Voucher": "Town voucher", "tokens": "Market token"}
    both = Product("bread", "Bread", 650, "Food", eligible=frozenset({"Voucher", "tokens", "gone"}))
    plain = Product("soap", "Soap", 599, "Gifts")
    text = export_catalog_csv([both, plain], names)
    assert "Town voucher; Market token" in text
    parsed = parse_csv_bytes(text.encode())
    mapping = auto_map_headers(parsed.headers)[1]
    again = validate_import(parsed, mapping, {"bread": both, "soap": plain}, (), methods=names)
    assert not again.errors and again.unchanged_count == 2

    def marks(cell: str, methods: dict[str, str] = names):
        parsed = parse_csv_bytes(f"key,name,price,voucher_ok\nsoap,Soap,5.99,{cell}\n".encode())
        return validate_import(parsed, auto_map_headers(parsed.headers)[1], {"soap": plain}, (), methods=methods)

    (soap,) = marks("market TOKEN").updated_products
    assert soap.eligible == {"tokens"}
    assert marks("yes").updated_products[0].eligible == set(names)
    assert marks("").unchanged_count == marks("no").unchanged_count == marks("no", {}).unchanged_count == 1
    assert "Farm coupon" in marks("Farm coupon").errors[0].message
    assert "no payment method" in marks("yes", {}).errors[0].message


# ----- invoices -----


def test_an_invoice_needs_a_customer_and_is_kept_with_its_sale(till: Till) -> None:
    sale = basket(till, "pie", "pie")
    for bad in (lambda: sale.pay_invoice(1000, "  "), lambda: sale.pay_exact(INVOICE, 1000)):
        with pytest.raises(ValueError, match="customer"):
            bad()
    sale.pay_invoice(3000, " Maple   Hall", "PO 7")
    with pytest.raises(ValueError, match="invoice already"):
        sale.pay_invoice(300, "Maple Hall")
    till.save_pending("one", "Alex", sale)  # and a restart brings it back
    kept = till.store.pending_checkouts()[0].sale.payments
    assert kept == sale.payments
    sale.pay_cash(300)
    number = till.complete("one", "Alex", sale)
    book = InvoiceStore(till.store)
    invoice = book.invoice(number)
    assert (invoice.customer, invoice.note, invoice.amount, invoice.owed) == ("Maple Hall", "PO 7", 3000, 3000)
    invoiced(till, "tea", customer="Ash")
    invoiced(till, "tea", customer="MAPLE hall")
    assert book.customers() == ["Maple Hall", "Ash"]  # canonical customer directory name, most recent first
    assert [i.number for i in book.invoices(True, 2)] == [3, 2] and book.counts() == (3, 3000 + 2 * 999, 0)


def test_paid_in_cash_is_rounded_opens_the_drawer_and_is_in_the_close(till: Till, drawer: CashDrawerSimulator) -> None:
    number = invoiced(till, "soap", "bread")  # $12.49
    service = InvoiceService(till, 5)
    before = DayCloseService(till).summary().expected
    wrong = service.mark_paid("a", service.book.invoice(number), CASH, "", "Alex", "9999", 0.0)
    assert not wrong[0] and drawer.pulses == 0
    shown = service.book.invoice(number)
    for _ in range(2):  # the same request again writes and opens nothing
        assert service.mark_paid("a", shown, CASH, " by  hand ", "Alex", "1234", 0.0)[0]
    assert drawer.pulses == 1
    paid = service.book.invoice(number)
    assert paid.payment and (paid.payment.amount, paid.payment.paid, paid.payment.note) == (1249, 1250, "by hand")
    assert (paid.payment.authorised_by, paid.owed, paid.state) == ("Admin", 0, "Paid")
    day = till.day_totals()
    assert (day.invoice_cash, day.cash_sales, dict(day.sales_by_method)) == (1250, 0, {INVOICE: 1249})
    assert DayCloseService(till).summary().expected == before + 1250
    with pytest.raises(ValueError):
        service.mark_paid("b", paid, CASH, "", "Alex", "1234", 0.0)
    with pytest.raises(SaveFailed, match="already paid"):
        service.mark_paid("b", shown, "Debit", "", "Alex", "1234", 0.0)
    till.close_day("Admin", till.day_totals(), 0, 0)
    assert till.day_totals().invoices_by_way == ()


def test_only_cash_touches_the_drawer(till: Till, drawer: CashDrawerSimulator) -> None:
    service = InvoiceService(till, 5)
    before = DayCloseService(till).summary().expected
    for at, way in enumerate(WAYS[1:]):
        invoice = service.book.invoice(invoiced(till, "tea"))
        assert service.mark_paid(f"r{at}", invoice, way, "", "Alex", "1234", 0.0)[0]
    assert drawer.pulses == 0 and DayCloseService(till).summary().expected == before
    assert till.day_totals().invoices_by_way == tuple((way, 999) for way in WAYS[1:])


def test_a_payment_is_undone_by_an_entry_and_nothing_is_ever_changed(till: Till, drawer: CashDrawerSimulator) -> None:
    number = invoiced(till, "tea")
    desk = InvoiceDesk(InvoiceService(till, 5))
    desk.look_at(number)
    desk.start_paying()
    assert not desk.question() and desk.view()["ready"] is False
    desk.choose_way(CASH)
    assert desk.question() == "$10.00 paid by Maple Hall" and "$9.99 before rounding" in desk.view()["take"]
    desk.confirm("Alex", "1234", 0.0)
    assert desk.moved_cash and "simulated" in desk.done["drawer"]
    desk.finish()
    desk.start_undoing()
    desk.set_reason("Paid another way")
    desk.confirm("Alex", "1234", 0.0)
    assert desk.done["title"] == f"Invoice {number} is owed again" and drawer.pulses == 2
    desk.finish()
    assert desk.one and desk.one.owed == 999 and till.day_totals().invoices_by_way == ()
    desk.start_paying()
    desk.choose_way("Cheque")
    desk.set_note("104")
    desk.confirm("Alex", "1234", 0.0)
    desk.finish()
    desk.show(False)
    assert [row["amount"] for row in desk.view()["rows"]] == ["$9.99"]
    db = till.store.db
    for sql in (
        "UPDATE invoice SET amount = 1",
        "DELETE FROM invoice",
        "INSERT OR REPLACE INTO invoice VALUES (1, 'Ash', '', 1)",
        "UPDATE invoice_payment SET way = 'Debit'",
        "DELETE FROM invoice_payment",
        "INSERT OR REPLACE INTO invoice_payment SELECT * FROM invoice_payment WHERE id = 1",
        COPY.format("amount, paid", "NULL", 1),  # paid twice
        COPY.format("-1, -1", "3", 3),  # undone in part
    ):
        with pytest.raises(sqlcipher.DatabaseError):
            db.execute(sql)


def test_a_refund_takes_off_an_unpaid_invoice_and_gives_money_back_on_a_paid_one(till: Till) -> None:
    service = InvoiceService(till, 5)
    number = invoiced(till, "tea", "honey", "bread")  # $28.49
    shown = service.book.invoice(number)
    assert give_back(till, number, [1000, 0, 0], "a").handover.other[0].method == INVOICE
    now = service.book.invoice(number)
    assert (now.returned, now.owed) == (999, 1850)
    with pytest.raises(SaveFailed, match="has changed"):  # the admin was still looking at the old amount
        service.mark_paid("p", shown, "Cheque", "", "Alex", "1234", 0.0)
    quote = till.quotes(number, [0, 1000, 0], False)[0]
    service.mark_paid("p", now, "Cheque", "", "Alex", "1234", 0.0)
    with pytest.raises(SaveFailed, match="have changed"):  # and so is the clerk's refund
        till.refund("b", number, "Alex", "Damaged", quote, frozenset(), False)
    back = give_back(till, number, [0, 1000, 0], "b").handover
    assert (back.cash, [(b.method, b.amount) for b in back.other]) == (0, [("Cheque", 1200)])
    assert give_back(till, number, [0, 0, 1000], "c", instead=True).handover.cash == 650
    paid = service.book.invoice(number)
    assert paid.refunded and paid.returned == 999
    with pytest.raises(SaveFailed, match="stands"):
        service.undo_paid("u", paid, "Mistake", "Alex", "1234", 0.0)
    assert dict(till.day_totals().refunds_by_method) == {INVOICE: 999, "Cheque": 1200, CASH: 650}


def test_an_invoice_returned_whole_is_not_owed(till: Till) -> None:
    number = invoiced(till, "tea")
    give_back(till, number, [1000], "a")
    service = InvoiceService(till, 5)
    invoice = service.book.invoice(number)
    assert (invoice.owed, invoice.state) == (0, "Returned") and service.book.counts() == (0, 0, 1)
    with pytest.raises(ValueError, match="nothing is owed"):
        service.mark_paid("p", invoice, CASH, "", "Alex", "1234", 0.0)


def test_an_invoice_and_a_card_on_one_sale_are_each_given_back_their_own(till: Till) -> None:
    sale = basket(till, "pie", "tea")  # $26.49
    sale.pay_exact("Debit", 1000)
    sale.pay_invoice(1649, "Ash")
    number = till.complete("x", "Alex", sale)
    service = InvoiceService(till, 5)
    service.mark_paid("p", service.book.invoice(number), "Debit", "", "Alex", "1234", 0.0)
    back = give_back(till, number, [1000, 1000], "a").handover.other
    assert [(b.method, b.amount, b.originally) for b in back] == [("Debit", 1649, 1649), ("Debit", 1000, 1000)]


def test_invoice_queries_drive_from_invoice_table_and_use_composite_index(till: Till) -> None:
    number = invoiced(till, "tea")
    book = InvoiceStore(till.store)
    db = till.store.db

    def plan_for(action: object) -> list[str]:
        seen: list[str] = []
        db.set_trace_callback(seen.append)
        try:
            assert callable(action)
            action()
        finally:
            db.set_trace_callback(None)
        assert len(seen) == 1
        return [str(row[3]) for row in db.execute(f"EXPLAIN QUERY PLAN {seen[0]}")]

    counts_plan = plan_for(book.counts)
    assert "MATERIALIZE summary" in counts_plan
    assert "SCAN v" in counts_plan
    assert not any(
        step == "SCAN s" or step.startswith(("SCAN s ", "SEARCH s ")) or "sale" in step.split() for step in counts_plan
    )
    assert any("invoice_payment_by_invoice_reverses" in step for step in counts_plan)
    assert sum("SEARCH r USING COVERING INDEX refund_by_sale" in step for step in counts_plan) == 1

    for owed in (True, False):
        list_plan = plan_for(lambda owed=owed: book.invoices(owed, 8))
        assert "MATERIALIZE page" in list_plan
        assert "CO-ROUTINE base" in list_plan
        assert "SCAN v" in list_plan
        assert not any(step == "SCAN s" or step.startswith("SCAN s ") for step in list_plan)
        assert any("SEARCH s USING INTEGER PRIMARY KEY" in step for step in list_plan)
        assert any("invoice_payment_by_invoice_reverses" in step for step in list_plan)
        # Returned amounts are computed during page selection. Refunded status is computed only for the page.
        assert sum("SEARCH r USING COVERING INDEX refund_by_sale" in step for step in list_plan) == 2

    one_plan = plan_for(lambda: book.invoice(number))
    assert any("SEARCH v USING INTEGER PRIMARY KEY" in step for step in one_plan)
    assert any("invoice_payment_by_invoice_reverses" in step for step in one_plan)
    assert not any(step == "SCAN s" or step.startswith("SCAN s ") for step in one_plan)

    page_plan = plan_for(lambda: book.customer_page("", limit=4, offset=0))
    assert any("customer_by_active_recency" in step for step in page_plan)
    assert not any("TEMP B-TREE" in step for step in page_plan)
    assert not any("CORRELATED SCALAR SUBQUERY" in step for step in page_plan)
    assert not any("LEFT-JOIN" in step for step in page_plan)

    canonical_plan = plan_for(lambda: book.canonical_customer("Maple Hall"))
    assert any("SEARCH customer USING INDEX customer_by_name" in step for step in canonical_plan)


def test_invoice_customer_page_and_canonical_customer(till: Till) -> None:
    from napos.data.customers import CustomerStore

    cstore = CustomerStore(till.store)
    book = InvoiceStore(till.store)

    invoiced(till, "tea", customer="Maple Hall")
    invoiced(till, "tea", customer="Café Crème")
    invoiced(till, "tea", customer="Ash")
    invoiced(till, "tea", customer="Birch")
    invoiced(till, "tea", customer="Cedar")
    cstore.create("Dormant Co", phone="0400 111 222", email="dormant@example.com")
    dormant = cstore.find_by_name("Dormant Co")
    assert dormant is not None
    cstore.update(dormant.id, active=False)
    cstore.create("Elm Studio", phone="0400 999 888", email="hello@elm.test")

    # Recently used first, then unused active customers alphabetically; inactive excluded.
    assert book.customers() == ["Cedar", "Birch", "Ash", "Café Crème", "Maple Hall", "Elm Studio"]
    assert book.customer_page("", limit=4, offset=0) == (["Cedar", "Birch", "Ash", "Café Crème"], 6)
    assert book.customer_page("", limit=4, offset=4) == (["Maple Hall", "Elm Studio"], 6)
    # Out-of-range offset clamps to the last page.
    assert book.customer_page("", limit=4, offset=20) == (["Maple Hall", "Elm Studio"], 6)
    # ASCII filter matches name, phone, and email.
    assert book.customer_page("999", limit=4, offset=0) == (["Elm Studio"], 1)
    assert book.customer_page("elm.test", limit=4, offset=0) == (["Elm Studio"], 1)
    # Non-ASCII filter preserves Unicode casefold() matching.
    assert book.customer_page("CAFÉ", limit=4, offset=0) == (["Café Crème"], 1)
    assert book.customers("CAFÉ") == ["Café Crème"]
    assert book.customer_page("no-such-customer", limit=4, offset=8) == ([], 0)

    # Canonical active customer resolution for ASCII and non-ASCII names.
    assert book.canonical_customer("  maple   hall ") == "Maple Hall"
    assert book.canonical_customer("CAFÉ CRÈME") == "Café Crème"
    assert book.canonical_customer("Dormant Co") is None
    assert book.canonical_customer("Unknown") is None


def test_customer_recency_migration_backfill_and_trigger(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from napos.data.customers import CustomerStore

    path = tmp_path / "upgrade_customer_recency.db"
    key = b"k" * 32
    prior_version = next(i for i, sql in enumerate(database.MIGRATIONS) if "customer_by_active_recency" in sql)

    with monkeypatch.context() as old:
        old.setattr(database, "MIGRATIONS", database.MIGRATIONS[:prior_version])
        prior_db = database.connect(path, key)
        try:
            assert prior_db.execute("PRAGMA user_version").fetchone()[0] == prior_version
            prior_db.execute("BEGIN")
            prior_db.executemany(
                "INSERT INTO customer (id, name, phone, email, note, active, created_at)"
                " VALUES (?, ?, '', '', '', ?, '2026-01-01T00:00:00+00:00')",
                [
                    (1, "Alpha", 1),
                    (2, "Bravo", 1),
                    (3, "Charlie", 1),
                    (4, "Dormant", 0),
                    (5, "Aardvark", 1),
                ],
            )
            prior_db.executemany(
                "INSERT INTO sale (id, checkout, at, clerk, total, rounding, customer_id, customer_name)"
                " VALUES (?, ?, '2026-01-02T00:00:00+00:00', 'Alex', 500, 0, ?, ?)",
                [
                    (10, "chk-10", 1, "Alpha"),
                    (20, "chk-20", 2, "Bravo"),
                    (30, "chk-30", 1, "Alpha"),
                    (40, "chk-40", 4, "Dormant"),
                    (50, "chk-50", None, ""),
                ],
            )
            prior_db.execute("COMMIT")
        finally:
            prior_db.close()

    upgraded = database.connect(path, key)
    try:
        assert upgraded.execute("PRAGMA user_version").fetchone()[0] == len(database.MIGRATIONS)
        backfilled = dict(upgraded.execute("SELECT name, last_sale_id FROM customer ORDER BY id").fetchall())
        assert backfilled == {
            "Alpha": 30,
            "Bravo": 20,
            "Charlie": 0,
            "Dormant": 40,
            "Aardvark": 0,
        }

        store = Store(upgraded)
        book = InvoiceStore(store)
        cstore = CustomerStore(store)

        # Active customers ordered by last_sale_id DESC, name COLLATE NOCASE ASC; inactive excluded.
        assert book.customers() == ["Alpha", "Bravo", "Aardvark", "Charlie"]
        assert book.customer_page("", limit=2, offset=0) == (["Alpha", "Bravo"], 4)
        assert book.customer_page("", limit=2, offset=2) == (["Aardvark", "Charlie"], 4)
        assert book.customer_page("", limit=2, offset=10) == (["Aardvark", "Charlie"], 4)

        # Trigger updates last_sale_id when a new sale is inserted for a customer.
        upgraded.execute(
            "INSERT INTO sale (id, checkout, at, clerk, total, rounding, customer_id, customer_name)"
            " VALUES (60, 'chk-60', '2026-01-03T00:00:00+00:00', 'Alex', 500, 0, 3, 'Charlie')"
        )
        assert upgraded.execute("SELECT last_sale_id FROM customer WHERE id = 3").fetchone() == (60,)
        assert book.customers() == ["Charlie", "Alpha", "Bravo", "Aardvark"]

        # Walk-in sales (customer_id IS NULL) do not disturb any customer's last_sale_id.
        upgraded.execute(
            "INSERT INTO sale (id, checkout, at, clerk, total, rounding, customer_id, customer_name)"
            " VALUES (70, 'chk-70', '2026-01-03T00:05:00+00:00', 'Alex', 500, 0, NULL, '')"
        )
        assert dict(upgraded.execute("SELECT id, last_sale_id FROM customer").fetchall()) == {
            1: 30,
            2: 20,
            3: 60,
            4: 40,
            5: 0,
        }

        # Updating name and toggling active preserves last_sale_id and updates index visibility.
        cstore.update(2, name="Bravo Renamed")
        cstore.update(1, active=False)
        assert upgraded.execute("SELECT last_sale_id FROM customer WHERE id = 2").fetchone() == (20,)
        assert upgraded.execute("SELECT last_sale_id FROM customer WHERE id = 1").fetchone() == (30,)
        assert book.customers() == ["Charlie", "Bravo Renamed", "Aardvark"]
        cstore.update(4, active=True)
        assert book.customers() == ["Charlie", "Dormant", "Bravo Renamed", "Aardvark"]
    finally:
        upgraded.close()


def test_invoice_desk_view_runs_counts_only_once(till: Till) -> None:
    service = InvoiceService(till, 5)
    unpaid = invoiced(till, "tea", customer="Ash")
    paid = invoiced(till, "pie", customer="Birch")
    returned = invoiced(till, "tea", customer="Cedar")
    service.mark_paid("p1", service.book.invoice(paid), "Debit", "", "Alex", "1234", 0.0)
    give_back(till, returned, [1000], "r1")

    desk = InvoiceDesk(service)
    queries: list[str] = []
    till.store.db.set_trace_callback(queries.append)
    try:
        view = desk.view()
    finally:
        till.store.db.set_trace_callback(None)

    assert len(queries) == 2
    assert view["tabs"] == ["Unpaid (1)", "Overdue (0)", "Paid (2)"]
    assert view["pages"] == 1
    assert [row["id"] for row in view["rows"]] == [unpaid]

    desk.show(False)
    paid_view = desk.view()
    assert paid_view["pages"] == 1
    assert [row["id"] for row in paid_view["rows"]] == [returned, paid]


# ----- upgrading -----


def old_till(path: Path, monkeypatch: pytest.MonkeyPatch, used: bool, products: dict[str, bool]) -> Till:
    """A till from before the owner set up methods, with these products marked or not for the demo's voucher."""
    key = create_key(path / "till.key")
    with monkeypatch.context() as old:
        old.setattr(database, "MIGRATIONS", database.MIGRATIONS[:16])
        db = database.connect(path / "till.db", key)
        db.execute("INSERT INTO setting VALUES ('setup.done', '1')")
        db.executemany(
            "INSERT INTO product (key, name, price, category, voucher_ok) VALUES (?, ?, 800, 'Food', ?)",
            [(key, key.title(), marked) for key, marked in products.items()],
        )
        db.execute(
            "INSERT INTO sale (id, checkout, at, clerk, total, rounding) VALUES (1, 'a', '2026-01-02', 'Alex', 800, 0)"
        )
        db.execute(
            "INSERT INTO sale_line (sale_id, position, product_key, name, price, unit, quantity, net, typed_weight,"
            " voucher_ok, tax_points, tax, tax_included) VALUES (1, 0, 'ham', 'Ham', 800, '', 1000, 800, 0, 1, 0, 0, 0)"
        )
        voucher = ("Voucher", 500, 500, 1, 500, 1, 1) if used else ("Debit", 500, 500, 0, 0, 0, 0)
        db.execute("INSERT INTO payment VALUES (1, 0, ?, ?, ?, ?, ?, ?, ?)", voucher)
        db.execute("INSERT INTO payment VALUES (1, 1, 'Invoice', 300, 300, 0, 0, 0, 0)")
        # and another checkout, stopped while the rest of it was still to pay
        db.execute(
            "INSERT INTO pending_checkout (checkout, at, clerk, total, rounding, cash_step, discount_label,"
            " discount_points, discount_amount) VALUES ('b', '2026-01-02', 'Alex', 800, 0, 5, '', 0, 0)"
        )
        db.execute(
            "INSERT INTO pending_line (checkout, position, product_key, name, price, category, weighed, unit, voucher_ok,"
            " tax, custom, quantity, typed_weight, tax_points, tax_included, discount_kind, discount_value,"
            " discount_label, tare_weight, tare_source, barcode, code)"
            " VALUES ('b', 0, 'ham', 'Ham', 800, 'Food', 0, '', 1, '', 0, 1000, 0, 0, 0, '', 0, '', 0, '', '', '')"
        )
        db.execute("INSERT INTO pending_payment VALUES ('b', 0, 'Invoice', 300, 300, 0, 0, 0, 1)")
        db.close()
    return open_trial(path, demo.PRODUCTS, demo.TAX, demo.people())


SAMPLES = {"bread": True, "juice": True, "cheese": True, "jam": True, "ham": False}  # as a trial came


def test_an_upgraded_till_keeps_a_voucher_it_took(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for used in (True, False):
        folder = tmp_path / str(used)
        folder.mkdir()
        till = old_till(folder, monkeypatch, used, SAMPLES)
        assert [m.key for m in till.others.values()] == (["Voucher"] if used else [])
        assert till.products["jam"].eligible == (demo.VOUCHERS if used else frozenset())
        assert till.products["ham"].eligible == frozenset()
        assert InvoiceStore(till.store).invoice(1).owed == 300
        if used:
            assert till.others["Voucher"].rules == demo.VOUCHER.rules
            quote = give_back(till, 1, [1000], "r")
            assert quote.handover.vouchers == 1 and quote.handover.other[0].amount == 300
        till.close()


@pytest.mark.parametrize(
    "marks", [{**SAMPLES, "ham": True}, {**SAMPLES, "bread": False}, {"ham": True}], ids=["added", "removed", "own"]
)
def test_marks_the_owner_set_are_kept_for_a_method_that_is_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, marks: dict[str, bool]
) -> None:
    till = old_till(tmp_path, monkeypatch, False, marks)
    assert till.others == {"Voucher": replace(demo.VOUCHER, active=False)} and not till.methods
    assert {key for key, product in till.products.items() if product.eligible} == {k for k, on in marks.items() if on}
    till.close()


def test_an_upgraded_till_with_no_marks_left_gets_no_method(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    till = old_till(tmp_path, monkeypatch, False, dict.fromkeys(SAMPLES, False))
    assert not till.others
    till.close()


def test_a_checkout_with_an_invoice_from_before_the_upgrade_can_be_saved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    till = old_till(tmp_path, monkeypatch, False, SAMPLES)
    pending = till.restore_pending()
    pending.sale.pay_cash(500)
    number = till.complete(pending.checkout, pending.clerk, pending.sale)
    invoice = InvoiceStore(till.store).invoice(number)
    assert (invoice.customer, invoice.owed) == ("No name", 300)
    till.close()


# ----- sales nobody would think of, returned bit by bit -----


def pay_at_random(sale: Sale, chance: Random) -> None:
    for method in chance.sample(sorted(sale.methods), k=3):
        most = sale.due_for(method)
        if not most or sale.refuses(method):
            continue
        rules = sale.rules_for(method)
        if rules.denomination:
            sale.pay_other(method, rules.denomination * chance.randint(1, -(-most // rules.denomination)))
        else:
            sale.pay_other(method, chance.randint(1, most) if chance.random() < 0.6 else most + 777 * rules.change)
    for method in ("Debit", "Credit", "Debit"):
        if sale.due > 0 and chance.random() < 0.3:
            sale.pay_exact(method, chance.randint(1, sale.due))
    if sale.due > 0 and chance.random() < 0.4:
        sale.pay_invoice(chance.choice((sale.due, chance.randint(1, sale.due))), "Ash")
    if sale.due > 0:
        sale.pay_cash(sale.cash_due)


@pytest.mark.parametrize("seed", range(8))
def test_any_run_of_returns_keeps_every_method_to_its_rules(till: Till, seed: int) -> None:
    chance = Random(seed)
    for product in list(till.products.values()):
        marks = frozenset(key for key in ("Voucher", "tokens", "meal") if chance.random() < 0.6)
        till.put_product(replace(product, eligible=marks))
    service = InvoiceService(till, 5)
    blocked = 0
    for turn in range(40):
        sale = basket(
            till, *chance.choices([p.key for p in till.products.values() if not p.weighed], k=chance.randint(1, 5))
        )
        pay_at_random(sale, chance)
        number = till.complete(f"{turn}", "Alex", sale)
        rules = {p.method: p.rules for p in sale.payments if p.rules}
        vouchers = {
            p.method: p.received // p.rules.denomination for p in sale.payments if p.rules and p.rules.denomination
        }
        applied = {method: sum(p.applied for p in sale.payments if p.method == method) for method in rules}
        gave_cash = came_in = 0
        for step in range(100):
            past = till.past_sale(number)
            left = [line.quantity - line.returned for line in past.lines]
            if not any(left):
                break
            invoice = service.book.invoice(number) if sale.invoice else None
            if invoice and invoice.owed and chance.random() < 0.3:
                way = chance.choice(WAYS)
                came_in += service.to_take(invoice, way)
                assert service.mark_paid(f"i{turn}", invoice, way, "", "Alex", "1234", 0.0)[0]
            back = [chance.choice((0, some, some // 2 // 1000 * 1000)) for some in left]
            if not any(back):
                continue
            instead = chance.random() < 0.5
            try:
                quote = chance.choice(till.quotes(number, back, instead))
            except RefundBlocked:
                blocked += 1
                break
            till.refund(f"{turn}.{step}", number, "Alex", "Damaged", quote, frozenset(), instead)
            gave_cash += quote.handover.cash
            past = till.past_sale(number)
            held = [part for refund in past.refunds for part in refund.methods]
            for method, rule in rules.items():
                gone = sum(p.amount + p.forfeited for p in held if p.key == method)
                if rule.restricted:  # it never pays for more than the goods marked for it that were kept
                    kept = sum(s.net - s.returned_amount for s in past.lines if method in s.eligible)
                    assert applied[method] - gone <= kept, (seed, turn, method)
                if not rule.same_form:
                    assert not gone  # its worth goes back as money
                if rule.denomination:
                    assert sum(p.vouchers for p in held if p.key == method) <= vouchers[method]
        else:
            raise AssertionError("it never ended")
        if any(line.returned < line.quantity for line in till.past_sale(number).lines):
            continue
        # Everything is back: every held method in full and in its own form, and no more cash than came in.
        given = dict(
            till.store.db.execute(
                "SELECT given_by, sum(amount + forfeited) FROM refund_method m JOIN refund r ON r.id = m.refund_id"
                " WHERE r.sale_id = ? AND held GROUP BY given_by",
                (number,),
            ).fetchall()
        )
        for method, rule in rules.items():
            if rule.same_form:  # what it really paid, also when it gave change that was rounded
                assert given.get(method, 0) == applied[method], (seed, turn, method)
        money_taken = sum(p.applied for p in sale.payments if p.method != INVOICE and p.rules and not p.rules.held)
        assert gave_cash <= money_taken + came_in, (seed, turn)
    assert blocked == 0


def test_an_older_demo_voucher_can_be_added_by_the_owner(tmp_path: Path) -> None:
    till = open_trial(tmp_path, demo.PRODUCTS, demo.TAX, demo.people())
    add_demo_voucher(till)
    sale = basket(till, "bread")
    sale.pay_other("Voucher", 1000)
    assert sale.complete
    till.close()


def test_an_invoice_paid_after_the_review_does_not_turn_into_cash_unseen(
    till: Till, drawer: CashDrawerSimulator
) -> None:
    number = invoiced(till, "tea")
    desk = RefundDesk(till)
    desk.open(number)
    desk.everything(True)
    desk.set_reason("Changed their mind")
    desk.review()
    assert desk.view()["gives"] == [{"label": "Take off the invoice", "amount": "$9.99"}]
    service = InvoiceService(till, 5)
    assert service.mark_paid("a", service.book.invoice(number), CASH, "", "Alex", "1234", 0.0)[0]
    pulses = drawer.pulses

    assert desk.view()["gives"] == [{"label": "Take off the invoice", "amount": "$9.99"}]  # still what was reviewed
    assert "look at the refund again" in desk.confirm("Alex")
    assert desk.done is None and till.past_sale(number).refunds == [] and drawer.pulses == pulses
    assert desk.view()["mode"] == "sale" and desk.view()["gives"] == [{"label": "Cash", "amount": "$10.00"}]
    desk.review()
    assert not desk.confirm("Alex") and desk.done is not None and desk.done.cash == 1000


@pytest.mark.parametrize(("price", "paid"), [(1002, 1000), (1003, 1005)])  # rounded down, and up
@pytest.mark.parametrize("returns", [[[1000, 1000]], [[1000, 0], [0, 1000]]])
def test_a_gift_certificate_that_gave_change_gets_back_what_it_paid(
    till: Till, price: int, paid: int, returns: list[list[int]]
) -> None:
    for key, cents in (("soap", 501), ("tea", price - 501)):
        till.put_product(replace(till.products[key], price=cents, tax="none", eligible=frozenset()))
    sale = basket(till, "soap", "tea")
    payment = sale.pay_other(GIFT.key, 2000, admin=True)
    assert (payment.applied, sale.due, sale.rounding) == (paid, 0, paid - price)
    number = till.complete("g", "Alex", sale)
    backs = []
    for at, quantities in enumerate(returns):
        quote = give_back(till, number, quantities, f"r{at}")
        backs.append(sum(back.amount for back in quote.handover.other))
        assert quote.handover.cash == 0 and sum(backs) <= paid
    assert sum(backs) == paid
    day = till.day_totals()
    assert dict(day.refunds_by_method) == {GIFT.key: paid} and day.cash_refunds == 0
    money = ReportStore(till.store).payments(Reach())
    assert money.settled == money.refunds == price and money.rounding == 0
