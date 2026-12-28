"""Tests for atomic item exchanges, idempotency, concurrency, receipts, and day-close reconciliation."""

from __future__ import annotations

import secrets
from pathlib import Path

import pytest
from sqlcipher3 import dbapi2 as sqlcipher  # type: ignore[import-untyped]

from napos.data.database import connect
from napos.data.reports import ReportStore
from napos.data.store import RefundChanged, Store
from napos.devices.base import DeviceStatus
from napos.devices.drawer import CashDrawer
from napos.domain.methods import OtherMethod
from napos.domain.money import ONE
from napos.domain.receipt import format_exchange_receipt, format_receipt_line
from napos.domain.refunds import CASH, EXCHANGE_CREDIT
from napos.domain.reports import reconcile
from napos.domain.sale import Product, Sale
from napos.domain.shop import ShopProfile
from napos.domain.tax import TaxRate, TaxSettings
from napos.services.day_close import DayCloseService
from napos.services.refunds import RefundDesk
from napos.services.till import Till


class FakeDrawer(CashDrawer):
    def __init__(self) -> None:
        self.opens = 0

    def status(self) -> DeviceStatus:
        return DeviceStatus(name="Fake drawer", connected=True, simulated=False)

    def open(self) -> None:
        self.opens += 1


def _make_till(
    *,
    tax: TaxSettings | None = None,
    cash_step: int = 1,
    drawer: CashDrawer | None = None,
    others: tuple[OtherMethod, ...] = (),
) -> Till:
    products = [
        Product(
            "sweater_m", "Merino Wool Crewneck (M)", 4800, "Apparel", stock=10 * ONE, barcode="100000000001", code="SWM"
        ),
        Product(
            "sweater_l", "Merino Wool Crewneck (L)", 6000, "Apparel", stock=8 * ONE, barcode="100000000002", code="SWL"
        ),
        Product(
            "sweater_s", "Merino Wool Crewneck (S)", 4800, "Apparel", stock=5 * ONE, barcode="100000000003", code="SWS"
        ),
        Product("beanie", "Merino Beanie", 3000, "Apparel", stock=12 * ONE, barcode="100000000004", code="BN1"),
        Product("socks", "Wool Socks", 1203, "Apparel", stock=20 * ONE, barcode="100000000005", code="SCK"),
    ]
    store = Store(connect(Path(":memory:"), secrets.token_bytes(32)))
    store.initialise(
        products, tax or TaxSettings(enabled=True, rates=(TaxRate("std", "HST", 1300),), default="std", included=True)
    )
    store.put_shop_profile(ShopProfile(name="North Trail Goods", cash_step=cash_step))
    for method in others:
        store.put_method(method)
    return Till(store, saves=True, drawer=drawer)


def _sell(till: Till, keys: list[str], method: str = "Debit", checkout: str = "sale-1") -> int:
    sale = Sale(cash_step=till.cash_step, tax=till.tax, methods=till.methods)
    for key in keys:
        sale.add(till.products[key], ONE)
    if method == CASH:
        sale.pay_cash(sale.cash_due)
    else:
        sale.pay_exact(method, sale.due)
    return till.complete(checkout, "Alex", sale)


def test_even_exchange_writes_linked_rows_with_zero_tender_movement_and_balances_reports() -> None:
    drawer = FakeDrawer()
    till = _make_till(drawer=drawer)
    orig_id = _sell(till, ["sweater_m"], method="Debit", checkout="orig-even")
    assert till.store.stock("sweater_m") == 9 * ONE
    assert till.store.stock("sweater_s") == 5 * ONE

    desk = RefundDesk(till)
    assert desk.open(orig_id) == ""
    desk.set_flow("exchange")
    desk.all(0)
    desk.toggle_restock(0)
    assert desk.add_replacement("sweater_s") == ""
    desk.set_reason("Changed their mind")

    view = desk.view()
    assert view["returnCredit"] == "-$48.00"
    assert view["replacementTotal"] == "$48.00"
    assert view["netBalance"] == 0
    assert view["netLabel"] == "Even exchange"
    assert view["ready"] is True

    assert desk.review() == ""
    assert desk.confirm("Alex") == ""
    assert drawer.opens == 0  # even exchange never opens the drawer

    res = desk.exchange_done
    assert res is not None
    assert res.net_balance == 0
    assert res.exchange_credit == 4800
    assert not res.cash_moved
    assert res.original_sale_id == orig_id
    assert res.replacement_sale_id > orig_id

    # Linked rows exist in append-only tables.
    row = till.store.db.execute(
        "SELECT original_sale_id, refund_id, replacement_sale_id, exchange_credit, net_balance FROM exchange WHERE id = ?",
        (res.exchange_id,),
    ).fetchone()
    assert row == (orig_id, res.refund_id, res.replacement_sale_id, 4800, 0)

    # Original sale row was not mutated; replacement stock decreased and restocked item increased.
    assert till.products["sweater_m"].stock == 10 * ONE
    assert till.products["sweater_s"].stock == 4 * ONE

    # Day close & sales reports reconcile with zero discrepancy and zero cash/card inflation.
    summary = DayCloseService(till).summary()
    assert summary.cash_sales == 0
    assert summary.totals.cash_refunds == 0
    assert summary.expected == 0
    by_method = dict(summary.sales_by_method)
    assert by_method["Debit"] == 4800
    assert by_method[EXCHANGE_CREDIT] == 4800

    reports = ReportStore(till.store)
    reach = reports.between_closes(0)
    check = reconcile(reports.entries(reach), reports.payments(reach))
    assert check.missing == 0
    assert check.kept == 4800


def test_positive_net_exchange_collects_only_difference_for_card_and_cash() -> None:
    drawer = FakeDrawer()
    till = _make_till(drawer=drawer, cash_step=5)
    orig_id = _sell(till, ["sweater_m"], method="Debit", checkout="orig-pos")

    # 1. Higher-priced replacement paid by Card ($60 - $48 = +$12 Debit)
    desk = RefundDesk(till)
    desk.open(orig_id)
    desk.set_flow("exchange")
    desk.all(0)
    desk.toggle_restock(0)
    desk.add_replacement("sweater_l")
    desk.set_pay_method("Debit")
    desk.set_reason("Changed their mind")
    assert desk.review() == ""
    assert desk.confirm("Alex") == ""
    assert drawer.opens == 0

    res = desk.exchange_done
    assert res is not None
    assert res.net_balance == 1200
    assert res.payment_method == "Debit"
    assert not res.cash_moved

    # Verify replacement sale payments: Exchange $48.00 + Debit $12.00
    payments = till.store.db.execute(
        "SELECT method, applied FROM payment WHERE sale_id = ? ORDER BY position",
        (res.replacement_sale_id,),
    ).fetchall()
    assert payments == [(EXCHANGE_CREDIT, 4800), ("Debit", 1200)]

    # 2. Positive net balance paid by Cash with 5c rounding ($12.03 -> $12.05)
    orig_cash = _sell(till, ["beanie"], method="Cash", checkout="orig-pos-cash")
    # Exchange beanie ($30.00) for beanie ($30.00) + socks ($12.03) => net +$12.03 => rounded +$12.05 cash
    desk2 = RefundDesk(till)
    desk2.open(orig_cash)
    desk2.set_flow("exchange")
    desk2.all(0)
    desk2.add_replacement("beanie")
    desk2.add_replacement("socks")
    desk2.set_pay_method("Cash")
    desk2.set_reason("Something else")
    assert desk2.review() == ""
    assert desk2.confirm("Alex") == ""
    assert drawer.opens == 1  # opened once for cash collection

    res2 = desk2.exchange_done
    assert res2 is not None
    assert res2.net_balance == 1203
    assert res2.rounding == 2
    assert res2.cash_collected == 1205

    reports = ReportStore(till.store)
    reach = reports.between_closes(0)
    paid = reports.payments(reach)
    check = reconcile(reports.entries(reach), paid)
    assert check.missing == 0
    assert check.rounding == 2
    # Cash taken: $30.00 (orig_cash) + $12.05 (net cash collected) = $42.05
    ways = {w.method: w for w in paid.ways}
    assert ways["Cash"].taken == 4205
    assert ways["Cash"].back == 0
    # Debit taken: $48.00 (orig_id) + $12.00 (net debit collected) = $60.00
    assert ways["Debit"].taken == 6000
    assert ways["Debit"].back == 0


def test_negative_net_exchange_refunds_only_net_difference_with_tender_back_rules() -> None:
    drawer = FakeDrawer()
    till = _make_till(drawer=drawer)
    orig_id = _sell(till, ["sweater_m"], method="Debit", checkout="orig-neg")

    # Return $48.00 sweater (paid Debit), take $30.00 beanie -> give back $18.00 on Debit
    desk = RefundDesk(till)
    desk.open(orig_id)
    desk.set_flow("exchange")
    desk.all(0)
    desk.toggle_restock(0)
    desk.add_replacement("beanie")
    desk.set_reason("Changed their mind")

    view = desk.view()
    assert view["netBalance"] == -1800
    assert view["netLabel"] == "Net balance to give back"
    assert view["gives"] == [{"label": "Back on Debit (it paid $48.00)", "amount": "$18.00"}]

    assert desk.review() == ""
    assert desk.confirm("Alex") == ""
    assert drawer.opens == 0  # card refund does not open cash drawer

    res = desk.exchange_done
    assert res is not None
    assert res.net_balance == -1800
    assert res.handover.cash == 0
    assert len(res.handover.other) == 1
    assert res.handover.other[0].method == "Debit"
    assert res.handover.other[0].amount == 1800

    reports = ReportStore(till.store)
    reach = reports.between_closes(0)
    paid = reports.payments(reach)
    check = reconcile(reports.entries(reach), paid)
    assert check.missing == 0
    ways = {w.method: w for w in paid.ways}
    assert ways["Debit"].taken == 4800
    assert ways["Debit"].back == 1800
    assert ways["Debit"].kept == 3000


def test_negative_net_exchange_cash_instead_of_card_opens_drawer() -> None:
    drawer = FakeDrawer()
    till = _make_till(drawer=drawer)
    orig_id = _sell(till, ["sweater_m"], method="Debit", checkout="orig-neg-cash")

    desk = RefundDesk(till)
    desk.open(orig_id)
    desk.set_flow("exchange")
    desk.all(0)
    desk.add_replacement("beanie")
    desk.toggle_cash()
    desk.set_reason("Changed their mind")
    assert desk.review() == ""
    assert desk.confirm("Alex") == ""
    assert drawer.opens == 1

    res = desk.exchange_done
    assert res is not None
    assert res.handover.cash == 1800
    assert res.cash_moved

    reports = ReportStore(till.store)
    reach = reports.between_closes(0)
    check = reconcile(reports.entries(reach), reports.payments(reach))
    assert check.missing == 0


def test_exchange_idempotency_returns_saved_result_without_duplicating_rows() -> None:
    till = _make_till()
    orig_id = _sell(till, ["sweater_m"], method="Cash", checkout="orig-idem")
    replacement_sale = Sale(cash_step=till.cash_step, tax=till.tax, methods=till.methods)
    replacement_sale.add(till.products["sweater_s"], ONE)

    quote = till.quote_exchange(orig_id, [ONE], replacement_sale)
    first = till.exchange(
        "req-idem-1", orig_id, "Alex", "Changed their mind", quote, replacement_sale, frozenset({0}), False
    )
    second = till.exchange(
        "req-idem-1", orig_id, "Alex", "Changed their mind", quote, replacement_sale, frozenset({0}), False
    )

    assert first == second
    assert till.store.db.execute("SELECT count(*) FROM exchange").fetchone()[0] == 1
    assert till.store.db.execute("SELECT count(*) FROM refund").fetchone()[0] == 1
    assert till.store.db.execute("SELECT count(*) FROM sale").fetchone()[0] == 2
    assert till.products["sweater_m"].stock == 10 * ONE
    assert till.products["sweater_s"].stock == 4 * ONE


def test_exchange_aborts_atomically_if_original_sale_changed_before_confirm() -> None:
    till = _make_till()
    orig_id = _sell(till, ["sweater_m"], method="Cash", checkout="orig-race")
    replacement_sale = Sale(cash_step=till.cash_step, tax=till.tax, methods=till.methods)
    replacement_sale.add(till.products["sweater_s"], ONE)

    quote = till.quote_exchange(orig_id, [ONE], replacement_sale)

    # Another clerk refunds the original sale before this exchange is confirmed.
    refund_quote = till.quotes(orig_id, [ONE], False)[0]
    till.refund("other-refund", orig_id, "Sam", "Changed their mind", refund_quote, frozenset(), False)

    with pytest.raises(RefundChanged):
        till.store.save_exchange(
            "req-race-1", orig_id, "Alex", "Changed their mind", quote, replacement_sale, frozenset({0}), False
        )

    assert till.store.db.execute("SELECT count(*) FROM exchange").fetchone()[0] == 0
    assert till.store.db.execute("SELECT count(*) FROM sale").fetchone()[0] == 1
    assert till.store.stock("sweater_s") == 5 * ONE


def test_exchange_table_is_append_only() -> None:
    till = _make_till()
    orig_id = _sell(till, ["sweater_m"], method="Cash", checkout="orig-append")
    replacement_sale = Sale(cash_step=till.cash_step, tax=till.tax, methods=till.methods)
    replacement_sale.add(till.products["sweater_s"], ONE)
    quote = till.quote_exchange(orig_id, [ONE], replacement_sale)
    res = till.exchange(
        "req-append", orig_id, "Alex", "Changed their mind", quote, replacement_sale, frozenset(), False
    )

    with pytest.raises(sqlcipher.IntegrityError, match="never changed"):
        till.store.db.execute("UPDATE exchange SET net_balance = 999 WHERE id = ?", (res.exchange_id,))
    with pytest.raises(sqlcipher.IntegrityError, match="never deleted"):
        till.store.db.execute("DELETE FROM exchange WHERE id = ?", (res.exchange_id,))


def test_cross_day_exchange_reconciles_tax_and_payments() -> None:
    till = _make_till()
    orig_id = _sell(till, ["sweater_m"], method="Debit", checkout="day1-sale")

    # Close day 1
    close_svc = DayCloseService(till)
    close_svc.save_count(0, 0)
    close_svc.finish("Alex", 0, False)

    # Day 2: positive exchange ($48 -> $60, +$12 Debit)
    desk = RefundDesk(till)
    desk.open(orig_id)
    desk.set_flow("exchange")
    desk.all(0)
    desk.add_replacement("sweater_l")
    desk.set_pay_method("Debit")
    desk.set_reason("Changed their mind")
    assert desk.review() == ""
    assert desk.confirm("Alex") == ""

    reports = ReportStore(till.store)
    day2 = reports.between_closes(0)
    entries = reports.entries(day2)
    paid = reports.payments(day2)
    check = reconcile(entries, paid)
    assert check.missing == 0
    assert check.kept == 1200
    # Net tax on day 2 is replacement tax (13% included on $60) minus returned tax (13% included on $48).
    net_tax = sum(entry.tax for entry in entries)
    assert net_tax == round(6000 * 13 / 113) - round(4800 * 13 / 113)


def test_unified_exchange_receipt_contains_returned_replacement_and_settlement() -> None:
    till = _make_till()
    orig_id = _sell(till, ["sweater_m"], method="Debit", checkout="orig-receipt")
    replacement_sale = Sale(cash_step=till.cash_step, tax=till.tax, methods=till.methods)
    replacement_sale.add(till.products["sweater_l"], ONE)
    quote = till.quote_exchange(orig_id, [ONE], replacement_sale, payment_method="Debit")
    res = till.exchange(
        "req-receipt", orig_id, "Alex", "Changed their mind", quote, replacement_sale, frozenset({0}), False
    )

    saved = till.exchange_receipt(res.exchange_id)
    assert till.exchange_for_sale(res.replacement_sale_id) == saved
    lines = format_exchange_receipt(
        till.shop_profile,
        original_number=saved.original_sale_id,
        replacement_number=saved.replacement_sale_id,
        clerk=saved.clerk,
        when="2026-12-27 14:30",
        returned_lines=saved.returned_lines,
        replacement_lines=[format_receipt_line(line) for line in saved.replacement_receipt.lines],
        return_credit=saved.return_credit,
        replacement_total=saved.replacement_total,
        net_balance=saved.net_balance,
        settlement_lines=(("Debit", 1200, ""),),
        reason=saved.reason,
        tax_total=saved.replacement_receipt.tax_total,
    )
    text = "\n".join(lines)
    assert f"Sale #{orig_id} \u2192 #{res.replacement_sale_id}" in text
    assert "Returned items" in text
    assert "Merino Wool Crewneck (M)" in text
    assert "Replacement items" in text
    assert "Merino Wool Crewneck (L)" in text
    assert "Return credit  -$48.00" in text
    assert "Replacement total  $60.00" in text
    assert "Net balance collected  $12.00" in text
    assert "Debit  $12.00" in text
    assert "Reason: Changed their mind" in text


def test_configured_payment_method_settles_positive_exchange_balance() -> None:
    gift = OtherMethod("GiftCard", "Store gift card", face=0, restricted=False, same_form=True, active=True)
    till = _make_till(others=(gift,))
    orig_id = _sell(till, ["sweater_m"], method="Debit", checkout="orig-other")

    desk = RefundDesk(till)
    desk.open(orig_id)
    desk.set_flow("exchange")
    desk.all(0)
    desk.add_replacement("sweater_l")
    desk.set_pay_method("GiftCard")
    desk.set_reason("Changed their mind")
    assert desk.review() == ""
    assert desk.confirm("Alex") == ""

    res = desk.exchange_done
    assert res is not None
    assert res.payment_method == "GiftCard"
    reports = ReportStore(till.store)
    reach = reports.between_closes(0)
    assert reconcile(reports.entries(reach), reports.payments(reach)).missing == 0


def test_returning_replacement_from_cash_exchange_refunds_cash_and_opens_drawer() -> None:
    drawer = FakeDrawer()
    till = _make_till(drawer=drawer)
    orig_id = _sell(till, ["sweater_m"], method="Cash", checkout="orig-ret-cash")

    # Day 1 -> close -> Day 2 even exchange -> close -> Day 3 return replacement
    close_svc = DayCloseService(till)
    close_svc.save_count(4800, 0)
    close_svc.finish("Alex", 0, False)

    desk = RefundDesk(till)
    desk.open(orig_id)
    desk.set_flow("exchange")
    desk.all(0)
    desk.toggle_restock(0)
    desk.add_replacement("sweater_s")
    desk.set_reason("Changed their mind")
    assert desk.review() == ""
    assert desk.confirm("Alex") == ""
    assert drawer.opens == 0
    res = desk.exchange_done
    assert res is not None

    close_svc2 = DayCloseService(till)
    close_svc2.save_count(4800, 0)
    close_svc2.finish("Alex", 0, False)

    # Now return the replacement item on Day 3
    ret = RefundDesk(till)
    assert ret.open(res.replacement_sale_id) == ""
    view = ret.view()
    assert EXCHANGE_CREDIT not in view["paid"]
    assert "Cash" in view["paid"]
    ret.all(0)
    ret.set_reason("Changed their mind")
    view = ret.view()
    assert view["gives"] == [{"label": "Cash", "amount": "$48.00"}]
    assert ret.review() == ""
    assert ret.confirm("Alex") == ""
    assert drawer.opens == 1
    assert ret.done is not None
    assert ret.done.cash == 4800
    assert ret.done.other == ()

    # Day 3 report shows $48.00 Cash refunded, zero Exchange, and reconciles cleanly
    reports = ReportStore(till.store)
    day3 = reports.between_closes(0)
    paid3 = reports.payments(day3)
    assert reconcile(reports.entries(day3), paid3).missing == 0
    ways3 = {w.method: w for w in paid3.ways}
    assert ways3[CASH].back == 4800
    assert EXCHANGE_CREDIT not in ways3


def test_returning_replacement_from_debit_exchange_refunds_debit_or_cash_never_exchange() -> None:
    drawer = FakeDrawer()
    till = _make_till(drawer=drawer)
    orig_id = _sell(till, ["sweater_m"], method="Debit", checkout="orig-ret-debit")

    desk = RefundDesk(till)
    desk.open(orig_id)
    desk.set_flow("exchange")
    desk.all(0)
    desk.add_replacement("sweater_s")
    desk.set_reason("Changed their mind")
    assert desk.review() == ""
    assert desk.confirm("Alex") == ""
    res = desk.exchange_done
    assert res is not None

    # Default refund of replacement goes back on Debit (never Exchange)
    ret = RefundDesk(till)
    ret.open(res.replacement_sale_id)
    ret.all(0)
    ret.set_reason("Changed their mind")
    view = ret.view()
    assert view["gives"] == [{"label": "Back on Debit (it paid $48.00)", "amount": "$48.00"}]

    # Clerk can also toggle "Card money as cash" to hand back Cash
    ret.toggle_cash()
    assert ret.view()["gives"] == [{"label": "Cash", "amount": "$48.00"}]
    ret.toggle_cash()  # switch back to Debit
    assert ret.review() == ""
    assert ret.confirm("Alex") == ""
    assert drawer.opens == 0
    assert ret.done is not None
    assert ret.done.cash == 0
    assert len(ret.done.other) == 1
    assert ret.done.other[0].method == "Debit"
    assert ret.done.other[0].amount == 4800

    reports = ReportStore(till.store)
    reach = reports.between_closes(0)
    paid = reports.payments(reach)
    assert reconcile(reports.entries(reach), paid).missing == 0
    ways = {w.method: w for w in paid.ways}
    assert ways["Debit"].taken == 4800
    assert ways["Debit"].back == 4800
    assert ways["Debit"].kept == 0
    assert ways[EXCHANGE_CREDIT].kept == 0


def test_returning_replacement_from_positive_exchange_with_rounding_refunds_exact_tenders() -> None:
    drawer = FakeDrawer()
    till = _make_till(drawer=drawer, cash_step=5)
    orig_id = _sell(till, ["beanie"], method="Cash", checkout="orig-pos-ret")

    # Exchange $30.00 beanie (Cash) for beanie ($30.00) + socks ($12.03) = +$12.03 -> $12.05 Cash
    desk = RefundDesk(till)
    desk.open(orig_id)
    desk.set_flow("exchange")
    desk.all(0)
    desk.add_replacement("beanie")
    desk.add_replacement("socks")
    desk.set_pay_method("Cash")
    desk.set_reason("Changed their mind")
    assert desk.review() == ""
    assert desk.confirm("Alex") == ""
    assert drawer.opens == 1
    res = desk.exchange_done
    assert res is not None
    assert res.cash_collected == 1205

    # Later return both replacement items -> should refund exact $42.05 Cash
    ret = RefundDesk(till)
    ret.open(res.replacement_sale_id)
    ret.everything(True)
    ret.set_reason("Changed their mind")
    assert ret.review() == ""
    assert ret.confirm("Alex") == ""
    assert drawer.opens == 2
    assert ret.done is not None
    assert ret.done.cash == 4205
    assert ret.done.other == ()

    reports = ReportStore(till.store)
    reach = reports.between_closes(0)
    assert reconcile(reports.entries(reach), reports.payments(reach)).missing == 0


def test_negative_split_tender_exchange_then_return_replacement_preserves_exact_split() -> None:
    till = _make_till()
    # Original sale: $48.00 sweater paid $20.00 Debit + $28.00 Cash
    sale = Sale(cash_step=till.cash_step, tax=till.tax, methods=till.methods)
    sale.add(till.products["sweater_m"], ONE)
    sale.pay_exact("Debit", 2000)
    sale.pay_cash(2800)
    orig_id = till.complete("orig-split-neg", "Alex", sale)

    # Exchange $48.00 sweater for $30.00 beanie -> net -$18.00 back on Debit; $2 Debit + $28 Cash funds replacement
    desk = RefundDesk(till)
    desk.open(orig_id)
    desk.set_flow("exchange")
    desk.all(0)
    desk.add_replacement("beanie")
    desk.set_reason("Changed their mind")
    assert desk.review() == ""
    assert desk.confirm("Alex") == ""
    res = desk.exchange_done
    assert res is not None
    assert res.handover.cash == 0
    assert [(b.method, b.amount) for b in res.handover.other] == [("Debit", 1800)]

    # Later return $30.00 beanie -> refunds remaining $2.00 Debit + $28.00 Cash
    ret = RefundDesk(till)
    ret.open(res.replacement_sale_id)
    ret.all(0)
    ret.set_reason("Changed their mind")
    assert ret.review() == ""
    assert ret.confirm("Alex") == ""
    assert ret.done is not None
    assert ret.done.cash == 2800
    assert [(b.method, b.amount) for b in ret.done.other] == [("Debit", 200)]

    reports = ReportStore(till.store)
    reach = reports.between_closes(0)
    paid = reports.payments(reach)
    assert reconcile(reports.entries(reach), paid).missing == 0
    ways = {w.method: w for w in paid.ways}
    assert ways["Debit"].kept == 0
    assert ways["Cash"].kept == 0
    assert ways[EXCHANGE_CREDIT].kept == 0


def test_chained_exchanges_then_return_refunds_real_tenders() -> None:
    till = _make_till()
    orig_id = _sell(till, ["sweater_m"], method="Debit", checkout="orig-chain")

    # Exchange 1: Sweater M ($48 Debit) -> Sweater S ($48)
    d1 = RefundDesk(till)
    d1.open(orig_id)
    d1.set_flow("exchange")
    d1.all(0)
    d1.add_replacement("sweater_s")
    d1.set_reason("Changed their mind")
    assert d1.review() == ""
    assert d1.confirm("Alex") == ""
    res1 = d1.exchange_done
    assert res1 is not None

    # Exchange 2: Sweater S ($48) -> Sweater L ($60), +$12 Cash
    d2 = RefundDesk(till)
    d2.open(res1.replacement_sale_id)
    d2.set_flow("exchange")
    d2.all(0)
    d2.add_replacement("sweater_l")
    d2.set_pay_method("Cash")
    d2.set_reason("Changed their mind")
    assert d2.review() == ""
    assert d2.confirm("Alex") == ""
    res2 = d2.exchange_done
    assert res2 is not None

    # Return Sweater L ($60) -> refunds $48 Debit + $12 Cash
    ret = RefundDesk(till)
    ret.open(res2.replacement_sale_id)
    ret.all(0)
    ret.set_reason("Changed their mind")
    assert ret.review() == ""
    assert ret.confirm("Alex") == ""
    assert ret.done is not None
    assert ret.done.cash == 1200
    assert [(b.method, b.amount) for b in ret.done.other] == [("Debit", 4800)]

    reports = ReportStore(till.store)
    reach = reports.between_closes(0)
    paid = reports.payments(reach)
    assert reconcile(reports.entries(reach), paid).missing == 0
    ways = {w.method: w for w in paid.ways}
    assert ways["Debit"].kept == 0
    assert ways["Cash"].kept == 0


def test_partial_exchange_on_split_sale_deducts_consumed_tender_from_original_sale() -> None:
    till = _make_till()
    # Original sale: Sweater M ($48) + Beanie ($30) = $78, paid $48 Debit + $30 Cash
    sale = Sale(cash_step=till.cash_step, tax=till.tax, methods=till.methods)
    sale.add(till.products["sweater_m"], ONE)
    sale.add(till.products["beanie"], ONE)
    sale.pay_exact("Debit", 4800)
    sale.pay_cash(3000)
    orig_id = till.complete("orig-partial-split", "Alex", sale)

    # Exchange Line 0 (Sweater M, $48) for Sweater S ($48) -> consumes the $48 Debit tender
    desk = RefundDesk(till)
    desk.open(orig_id)
    desk.set_flow("exchange")
    desk.all(0)
    desk.add_replacement("sweater_s")
    desk.set_reason("Changed their mind")
    assert desk.review() == ""
    assert desk.confirm("Alex") == ""

    # Now refund Line 1 (Beanie, $30) on the ORIGINAL sale -> must refund $30 Cash (Debit already used)
    ret = RefundDesk(till)
    ret.open(orig_id)
    ret.all(1)
    ret.set_reason("Changed their mind")
    assert ret.review() == ""
    assert ret.confirm("Alex") == ""
    assert ret.done is not None
    assert ret.done.cash == 3000
    assert ret.done.other == ()

    reports = ReportStore(till.store)
    reach = reports.between_closes(0)
    assert reconcile(reports.entries(reach), reports.payments(reach)).missing == 0


def test_returning_replacement_funded_by_gift_card_refunds_gift_card_not_exchange_or_cash() -> None:
    gift = OtherMethod("GiftCard", "Store gift card", face=0, restricted=False, same_form=True, active=True)
    till = _make_till(others=(gift,))
    orig_id = _sell(till, ["sweater_m"], method="GiftCard", checkout="orig-gift-ret")

    desk = RefundDesk(till)
    desk.open(orig_id)
    desk.set_flow("exchange")
    desk.all(0)
    desk.add_replacement("sweater_s")
    desk.set_reason("Changed their mind")
    assert desk.review() == ""
    assert desk.confirm("Alex") == ""
    res = desk.exchange_done
    assert res is not None

    ret = RefundDesk(till)
    ret.open(res.replacement_sale_id)
    ret.all(0)
    ret.set_reason("Changed their mind")
    assert ret.review() == ""
    assert ret.confirm("Alex") == ""
    assert ret.done is not None
    assert ret.done.cash == 0
    assert [(b.method, b.amount) for b in ret.done.other] == [("GiftCard", 4800)]

    reports = ReportStore(till.store)
    reach = reports.between_closes(0)
    paid = reports.payments(reach)
    assert reconcile(reports.entries(reach), paid).missing == 0
    ways = {w.method: w for w in paid.ways}
    assert ways["GiftCard"].kept == 0
    assert ways[EXCHANGE_CREDIT].kept == 0


def test_unpaid_invoice_cannot_be_exchanged_and_exchange_tender_is_append_only() -> None:
    till = _make_till()
    # Unpaid invoice sale
    sale = Sale(cash_step=till.cash_step, tax=till.tax, methods=till.methods)
    sale.add(till.products["sweater_m"], ONE)
    sale.pay_invoice(sale.due, "Acme Co")
    inv_sale_id = till.complete("orig-unpaid-inv", "Alex", sale)

    replacement_sale = Sale(cash_step=till.cash_step, tax=till.tax, methods=till.methods)
    replacement_sale.add(till.products["sweater_s"], ONE)
    with pytest.raises(ValueError, match="unpaid invoice"):
        till.quote_exchange(inv_sale_id, [ONE], replacement_sale)

    # Verify append-only triggers on exchange_tender
    cash_sale_id = _sell(till, ["sweater_m"], method="Cash", checkout="orig-et-append")
    quote = till.quote_exchange(cash_sale_id, [ONE], replacement_sale)
    res = till.exchange(
        "req-et-append", cash_sale_id, "Alex", "Changed their mind", quote, replacement_sale, frozenset(), False
    )
    with pytest.raises(sqlcipher.IntegrityError, match="never changed"):
        till.store.db.execute("UPDATE exchange_tender SET applied = 1 WHERE exchange_id = ?", (res.exchange_id,))
    with pytest.raises(sqlcipher.IntegrityError, match="never deleted"):
        till.store.db.execute("DELETE FROM exchange_tender WHERE exchange_id = ?", (res.exchange_id,))
