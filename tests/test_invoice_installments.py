"""Tests for append-only invoice installments, payment terms, due-date overdue aging, and partial refunds."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest
from sqlcipher3 import dbapi2 as sqlcipher

from napos.data.database import MIGRATIONS, connect
from napos.data.invoices import InvoiceStore
from napos.data.reports import Reach, ReportStore
from napos.data.store import Store
from napos.devices.drawer import CashDrawerSimulator
from napos.domain.access import Person
from napos.domain.invoices import due_date_for
from napos.domain.refunds import CASH, INVOICE
from napos.domain.sale import Product, Sale
from napos.domain.tax import TaxSettings
from napos.services.access import hash_passcode
from napos.services.day_close import DayCloseService
from napos.services.invoices import InvoiceDesk, InvoiceService
from napos.services.till import SaveFailed, Till, open_demo
from napos.ui.controller import Controller


def _make_till(tmp_path: Path, cash_step: int = 5) -> tuple[Till, CashDrawerSimulator]:
    drawer = CashDrawerSimulator()
    products = (
        Product("beans", "Roast beans", 4000, "Coffee"),
        Product("tea", "Loose tea", 3000, "Tea"),
        Product("pie", "Apple pie", 2000, "Bakery"),
        Product("bun", "Sweet bun", 1000, "Bakery"),
        Product("jam", "Berry jam", 202, "Pantry"),
    )
    people = (
        Person("Alex", admin=False),
        Person("Admin", admin=True, passcode=hash_passcode("1234")),
    )
    till = open_demo(products, TaxSettings(), (), people, drawer=drawer, cash_step=cash_step)
    return till, drawer


def _invoiced_sale(
    till: Till,
    *keys: str,
    customer: str = "Harbour Cafe",
    note: str = "",
    due_at: str = "",
    checkout: str | None = None,
) -> int:
    sale = Sale(cash_step=till.shop_profile.cash_step)
    for key in keys:
        sale.add(till.products[key])
    sale.pay_invoice(sale.due, customer, note, due_at)
    return till.complete(checkout or f"inv-{customer}-{due_at}-{till.store.clock()}-{sale.due}", "Alex", sale)


def test_migration_33_on_existing_encrypted_db_and_overpayment_guard(tmp_path: Path) -> None:
    """Migration 33 upgrades a v32 encrypted DB cleanly, preserves empty due_at, and enforces overpayment protection."""
    db_path = tmp_path / "shop.db"
    key = b"k" * 32

    # Build an encrypted database at migration 32 (before migration 33).
    raw = sqlcipher.connect(str(db_path), isolation_level=None)
    raw.execute(f"PRAGMA key = \"x'{key.hex()}'\"")
    raw.execute("PRAGMA foreign_keys = ON")
    for version, sql in enumerate(MIGRATIONS[:32], start=1):
        raw.executescript(sql)
        raw.execute(f"PRAGMA user_version = {version}")
    raw.execute(
        "INSERT INTO sale (checkout, at, clerk, total, rounding, discount, discount_label, cash_step)"
        " VALUES ('c1', '2026-10-01T10:00:00+00:00', 'Alex', 10000, 0, 0, '', 1)"
    )
    raw.execute("INSERT INTO invoice (sale_id, customer, note, amount) VALUES (1, 'Legacy Cafe', 'Old bill', 10000)")
    raw.close()

    # Connect via app connect() -> applies Migration 33.
    conn = connect(db_path, key)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)
        store = Store(conn, clock=lambda: "2026-12-28T10:00:00+00:00")
        book = InvoiceStore(store)

        # Pre-migration invoice has empty due_at, is readable, and never appears overdue.
        inv = book.invoice(1)
        assert inv.due_at == ""
        assert inv.overdue_days(date(2026, 12, 28)) == 0
        assert not inv.is_overdue(date(2026, 12, 28))
        assert book.invoices("overdue", 10, today=date(2026, 12, 28)) == []

        # Multiple partial payments succeed now that invoice_paid_once is dropped.
        assert book.mark_paid("p1", 1, CASH, 10000, 4000, "part 1", "Alex", "Admin", amount=4000)
        assert book.mark_paid("p2", 1, "Bank transfer", 6000, 6000, "part 2", "Alex", "Admin", amount=6000)
        assert book.invoice(1).owed == 0
        assert book.invoice(1).state == "Paid"

        # Direct SQL overpayment is blocked by invoice_no_overpayment trigger.
        with pytest.raises(sqlcipher.DatabaseError, match="exceeds what is owed"):
            conn.execute(
                "INSERT INTO invoice_payment"
                " (request, at, invoice_id, way, amount, paid, note, clerk, authorised_by, reverses)"
                " VALUES ('over', '2026-12-28T10:05:00+00:00', 1, 'Cash', 100, 100, '', 'Alex', 'Admin', NULL)"
            )

        # Mismatched reversal is still blocked by invoice_undone_exactly trigger.
        first_id = book.invoice(1).payments[0].id
        with pytest.raises(sqlcipher.DatabaseError, match="undo one whole payment"):
            conn.execute(
                "INSERT INTO invoice_payment"
                " (request, at, invoice_id, way, amount, paid, note, clerk, authorised_by, reverses)"
                " VALUES ('bad-undo', '2026-12-28T10:06:00+00:00', 1, 'Cash', -100, -100, 'err', 'Alex', 'Admin', ?)",
                (first_id,),
            )
    finally:
        conn.close()


def test_partial_payments_across_tender_ways_and_single_installment_reversal(tmp_path: Path) -> None:
    """Two partial payments transition Unpaid -> Partial -> Paid, and reversing one keeps earlier installments."""
    till, drawer = _make_till(tmp_path, cash_step=5)
    # $120.00 = 3 x $40.00 beans
    number = _invoiced_sale(till, "beans", "beans", "beans", customer="Harbour Cafe", due_at="2026-12-14")
    service = InvoiceService(till, cash_step=5)
    before_expected = DayCloseService(till).summary().expected

    inv0 = service.book.invoice(number)
    assert (inv0.amount, inv0.owed, inv0.state) == (12000, 12000, "Unpaid")

    # 1st installment: $50.00 Cash -> opens drawer, invoice stays Partial with $70.00 owed.
    ok, _, _ = service.mark_paid("p1", inv0, CASH, "first cash", "Alex", "1234", 0.0, amount=5000)
    assert ok and drawer.pulses == 1
    inv1 = service.book.invoice(number)
    assert (inv1.owed, inv1.paid_amount, inv1.state) == (7000, 5000, "Partial")
    assert len(inv1.payments) == 1

    # 2nd installment: $30.00 Bank transfer -> does NOT open drawer, still Partial with $40.00 owed.
    ok, _, _ = service.mark_paid("p2", inv1, "Bank transfer", "ref 99", "Alex", "1234", 0.0, amount=3000)
    assert ok and drawer.pulses == 1
    inv2 = service.book.invoice(number)
    assert (inv2.owed, inv2.paid_amount, inv2.state) == (4000, 8000, "Partial")
    assert len(inv2.payments) == 2

    # Undo ONLY the 2nd installment ($30.00 Bank transfer) -> drawer stays closed, $50.00 Cash remains intact.
    second_id = inv2.payments[1].id
    ok, _, _ = service.undo_paid("u2", inv2, "Wrong invoice", "Alex", "1234", 0.0, payment_id=second_id)
    assert ok and drawer.pulses == 1
    inv3 = service.book.invoice(number)
    assert (inv3.owed, inv3.paid_amount, inv3.state) == (7000, 5000, "Partial")
    assert len(inv3.payments) == 1 and inv3.payments[0].way == CASH

    # Day close and payment reports reconcile accurately: $50.00 Cash, $0 Bank transfer.
    day = till.day_totals()
    assert dict(day.invoices_by_way) == {CASH: 5000}
    assert DayCloseService(till).summary().expected == before_expected + 5000
    report = ReportStore(till.store).payments(Reach())
    assert dict(report.invoices) == {CASH: 5000}

    # Final installment: $70.00 Bank transfer -> Paid in full, drawer still 1.
    ok, _, _ = service.mark_paid("p3", inv3, "Bank transfer", "final", "Alex", "1234", 0.0, amount=7000)
    assert ok and drawer.pulses == 1
    inv4 = service.book.invoice(number)
    assert (inv4.owed, inv4.paid_amount, inv4.state) == (0, 12000, "Paid")
    assert len(inv4.payments) == 2

    # Both day close and payment reports include Cash ($50) and Bank transfer ($70).
    assert dict(till.day_totals().invoices_by_way) == {CASH: 5000, "Bank transfer": 7000}
    assert dict(ReportStore(till.store).payments(Reach()).invoices) == {CASH: 5000, "Bank transfer": 7000}

    # Overpayment is rejected.
    with pytest.raises(SaveFailed, match="already paid"):
        service.mark_paid("p4", inv3, CASH, "", "Alex", "1234", 0.0, amount=100)


def test_cash_rounding_applies_only_to_cash_installments(tmp_path: Path) -> None:
    """Cash rounding applies to Cash installments while Bank transfer / Debit stay exact."""
    till, _ = _make_till(tmp_path, cash_step=5)
    # $12.02 = $10.00 bun + $2.02 jam
    number = _invoiced_sale(till, "bun", "jam", customer="Corner Shop")
    service = InvoiceService(till, cash_step=5)

    # Cash installment of $2.02 -> rounded to $2.00 taken, $2.02 principal credited.
    inv = service.book.invoice(number)
    assert service.mark_paid("c1", inv, CASH, "", "Alex", "1234", 0.0, amount=202)[0]
    inv = service.book.invoice(number)
    assert inv.payments[0].amount == 202 and inv.payments[0].paid == 200
    assert inv.owed == 1000 and inv.state == "Partial"

    # Non-cash installment of $5.02 -> exact $5.02 taken (no rounding).
    assert service.mark_paid("b1", inv, "Bank transfer", "", "Alex", "1234", 0.0, amount=502)[0]
    inv = service.book.invoice(number)
    assert inv.payments[1].amount == 502 and inv.payments[1].paid == 502
    assert inv.owed == 498


def test_refunds_on_partially_paid_and_multi_installment_invoices(tmp_path: Path) -> None:
    """Refunding goods on partially paid and multi-installment invoices calculates owed and cash back accurately."""
    till, _ = _make_till(tmp_path, cash_step=1)
    # $120.00 = beans ($40) + beans ($40) + tea ($30) + bun ($10)
    number = _invoiced_sale(till, "beans", "beans", "tea", "bun", customer="Harbour Cafe")
    service = InvoiceService(till, cash_step=1)

    # Record $50.00 Cash installment -> $70.00 still owed.
    assert service.mark_paid("p1", service.book.invoice(number), CASH, "", "Alex", "1234", 0.0, amount=5000)[0]

    # Refund $30.00 (tea) <= $70.00 owed -> reduces invoice owed to $40.00, no cash handed back.
    # Sale lines are: [beans (qty 2), tea (qty 1), bun (qty 1)]
    q1 = till.quotes(number, [0, 1000, 0], False)[0]
    h1 = till.refund("r1", number, "Alex", "Damaged", q1, frozenset(), False)
    assert h1.cash == 0
    assert [(b.method, b.amount) for b in h1.other] == [(INVOICE, 3000)]
    inv = service.book.invoice(number)
    assert (inv.returned, inv.owed, inv.state, inv.refunded) == (3000, 4000, "Partial", False)

    # Refund $80.00 (2 x beans) > $40.00 owed -> $40.00 reduces owed to $0, $40.00 cash returned!
    q2 = till.quotes(number, [2000, 0, 0], False)[0]
    h2 = till.refund("r2", number, "Alex", "Returned", q2, frozenset(), False)
    assert h2.cash == 4000
    assert [(b.method, b.amount) for b in h2.other] == [(INVOICE, 4000)]
    inv = service.book.invoice(number)
    assert (inv.returned, inv.owed, inv.state, inv.refunded) == (7000, 0, "Paid", True)

    # Multi-installment fully paid invoice ($30.00 = $10 Cash + $20 Cash): full refund returns $30.00!
    num2 = _invoiced_sale(till, "tea", customer="Oak Deli", checkout="multi-paid")
    assert service.mark_paid("m1", service.book.invoice(num2), CASH, "", "Alex", "1234", 0.0, amount=1000)[0]
    assert service.mark_paid("m2", service.book.invoice(num2), CASH, "", "Alex", "1234", 0.0, amount=2000)[0]
    q3 = till.quotes(num2, [1000], False)[0]
    h3 = till.refund("r3", num2, "Alex", "Full return", q3, frozenset(), False)
    assert h3.cash == 3000


def test_overdue_tab_sorting_aging_and_totals(tmp_path: Path) -> None:
    """Overdue tab lists only unpaid/partial invoices with due_at < today, sorted oldest-due-first."""
    till, _ = _make_till(tmp_path, cash_step=1)
    today = date(2026, 12, 28)
    service = InvoiceService(till, cash_step=1)

    # 14 days overdue (Partial: $40 original, $10 paid -> $30 owed)
    n_14d = _invoiced_sale(till, "beans", customer="Harbour Cafe", due_at="2026-12-14", checkout="c-14d")
    assert service.mark_paid("p-14d", service.book.invoice(n_14d), CASH, "", "Alex", "1234", 0.0, amount=1000)[0]
    # 21 days overdue (Unpaid: $30)
    n_21d = _invoiced_sale(till, "tea", customer="Bakers Lane", due_at="2026-12-07", checkout="c-21d")
    # 5 days overdue (Unpaid: $20)
    n_5d = _invoiced_sale(till, "pie", customer="Oak Deli", due_at="2026-12-23", checkout="c-5d")
    # Due today (NOT overdue: $10)
    _invoiced_sale(till, "bun", customer="Due Today Co", due_at="2026-12-28", checkout="c-0d")
    # Future due date (NOT overdue: $20)
    _invoiced_sale(till, "pie", customer="Future Co", due_at="2027-01-10", checkout="c-fut")
    # Empty due_at (pre-migration, NOT overdue: $10)
    _invoiced_sale(till, "bun", customer="Legacy Co", due_at="", checkout="c-old")
    # Past due date but PAID (NOT overdue)
    n_paid = _invoiced_sale(till, "bun", customer="Settled Co", due_at="2026-12-01", checkout="c-paid")
    assert service.mark_paid("p-paid", service.book.invoice(n_paid), "Debit", "", "Alex", "1234", 0.0)[0]

    desk = InvoiceDesk(service, today=lambda: today)
    unpaid_view = desk.view()
    assert unpaid_view["tabs"] == ["Unpaid (6)", "Overdue (3)", "Paid (1)"]
    assert unpaid_view["totalOwed"] == "$120.00"  # 30 + 30 + 20 + 10 + 20 + 10
    assert unpaid_view["totalOverdue"] == "$80.00"  # 30 + 30 + 20
    assert unpaid_view["hasOverdue"] is True

    desk.show("overdue")
    overdue_view = desk.view()
    # Ordered oldest-due-first: Bakers Lane (21d), Harbour Cafe (14d), Oak Deli (5d)
    assert [r["id"] for r in overdue_view["rows"]] == [n_21d, n_14d, n_5d]
    assert "21 days overdue" in overdue_view["rows"][0]["dueText"]
    assert "14 days overdue" in overdue_view["rows"][1]["dueText"]
    assert overdue_view["rows"][1]["state"] == "Partial ($10.00 paid)"
    assert "5 days overdue" in overdue_view["rows"][2]["dueText"]


def test_checkout_terms_and_invoice_screen_installment_ui_flow() -> None:
    """End-to-end controller test for checkout payment terms, partial payment UI, and per-payment undo."""
    qt = QGuiApplication.instance() or QGuiApplication([])
    assert qt
    base = datetime(2026, 12, 1, 10, 0).astimezone()
    clock = [base]
    app = Controller()
    app.now = lambda: clock[0].timestamp()
    app.till.store.clock = lambda: clock[0].isoformat(timespec="seconds")
    app.till.store.put_invoice_default_terms("net_7")
    app.start("Alex")

    # Create an invoice at checkout using Net 15 (overriding shop default Net 7).
    app.tap("pie")  # $16.50
    app.tap("pie")  # $33.00
    app.go("pay")
    app.payMode("others")
    app.payInvoice()
    inv_panel: dict[str, Any] = app.view["pay"]["invoice"]
    assert inv_panel["term"] == "net_7"
    app.invoiceTerm("net_15")
    assert app.view["pay"]["invoice"]["term"] == "net_15"
    app.invoiceTypeCustomer()
    for ch in "harbour cafe":
        app.nameKey(ch)
    app.nameOk()
    app.acceptInvoice()
    QTest.qWait(20)
    app.newSale()

    # Check stored due_at is Dec 1 + 15 days = 2026-12-16.
    stored = InvoiceStore(app.till.store).invoice(1)
    assert stored.due_at == due_date_for(base.date(), "net_15")
    assert stored.terms == "Net 15"

    # Advance clock to Dec 28 -> 12 days overdue!
    clock[0] = base + timedelta(days=27)
    app.go("invoices")
    for d in "1234":
        app.lockKey(d)
    app.lockOk()
    deadline = datetime.now().timestamp() + 2.0
    while app.view["screen"] != "invoices" and datetime.now().timestamp() < deadline:
        QTest.qWait(10)
    assert app.view["screen"] == "invoices"

    # Overdue tab shows the invoice.
    app.invoicesTab("overdue")
    assert app.view["invoices"]["tabs"] == ["Unpaid (1)", "Overdue (1)", "Paid (0)"]
    assert len(app.view["invoices"]["rows"]) == 1
    assert "12 days overdue" in app.view["invoices"]["rows"][0]["dueText"]

    # Open invoice, enter pay mode, enter custom $10.00 Cash installment.
    app.invoiceLook(1)
    app.invoicePay()
    app.invoiceWay(CASH)
    app.invoiceAmountPreset("custom")
    for k in ("1", "0"):
        app.invoiceAmountKey(k)
    assert app.view["invoices"]["amount"] == "$10"
    assert app.view["invoices"]["ready"] is True
    app.invoiceConfirm()
    for d in "1234":
        app.lockKey(d)
    app.lockOk()
    deadline = datetime.now().timestamp() + 2.0
    while app.view["invoices"]["mode"] != "done" and datetime.now().timestamp() < deadline:
        QTest.qWait(10)
    assert "Payment recorded on invoice 1" in app.view["invoices"]["done"]["title"]
    app.invoiceDone()

    # Invoice detail shows 1 payment received and remaining balance.
    one = app.view["invoices"]["one"]
    assert one["paymentCount"] == 1
    assert one["canPay"] is True
    assert one["amount"] == "$23.00"
    payment_id = one["payments"][0]["id"]

    # Undo that specific payment via invoiceUndoPayment.
    app.invoiceUndoPayment(payment_id)
    app.invoiceReason("Wrong invoice")
    app.invoiceConfirm()
    for d in "1234":
        app.lockKey(d)
    app.lockOk()
    deadline = datetime.now().timestamp() + 2.0
    while app.view["invoices"]["mode"] != "done" and datetime.now().timestamp() < deadline:
        QTest.qWait(10)
    app.invoiceDone()
    assert app.view["invoices"]["one"]["paymentCount"] == 0
    assert app.view["invoices"]["one"]["amount"] == "$33.00"


def test_full_refund_of_multi_method_invoice_splits_across_methods_capped_per_method(tmp_path: Path) -> None:
    """Issue 1: full and partial refunds of multi-method invoices split across payments, capped per method."""
    from napos.services.refunds import RefundDesk

    till, _ = _make_till(tmp_path, cash_step=1)
    service = InvoiceService(till, cash_step=1)
    book = InvoiceStore(till.store)

    # Case 1: $100 invoice paid $50 Cash then $50 Debit -> full refund must be $50 Debit + $50 Cash (not $100 Debit).
    sale_id = _invoiced_sale(till, "beans", "beans", "pie", customer="Split Refund Co", checkout="split-1")
    inv = book.invoice(sale_id)
    assert inv.owed == 10000
    assert service.mark_paid("sp-cash", inv, CASH, "", "Alex", "1234", 1.0, amount=5000)[0]
    inv = book.invoice(sale_id)
    assert service.mark_paid("sp-debit", inv, "Debit", "", "Alex", "1234", 2.0, amount=5000)[0]

    quotes = till.quotes(sale_id, [2000, 1000], False)
    handover = till.refund("ref-split-1", sale_id, "Alex", "Damaged", quotes[0], frozenset(), False)
    assert handover.cash == 5000
    assert len(handover.other) == 1
    assert handover.other[0].method == "Debit"
    assert handover.other[0].amount == 5000
    assert handover.other[0].originally == 5000

    # Case 2: sequential partial refunds across $50 Debit + $50 Cash (with Cash recorded last).
    sale2 = _invoiced_sale(till, "tea", "tea", "beans", customer="Seq Refund Co", checkout="split-2")
    inv2 = book.invoice(sale2)
    assert service.mark_paid("s2-debit", inv2, "Debit", "", "Alex", "1234", 3.0, amount=5000)[0]
    inv2 = book.invoice(sale2)
    assert service.mark_paid("s2-cash", inv2, CASH, "", "Alex", "1234", 4.0, amount=5000)[0]

    # RefundDesk must offer "Invoice money as cash" even though Cash was the last payment.
    desk = RefundDesk(till)
    assert desk.open(sale2) == ""
    view = desk.view()
    assert view["cardPaid"] is True
    assert view["cashInsteadText"].startswith("Invoice money as cash")

    # First partial refund of $30 goes to Debit (non-cash before cash).
    q1 = till.quotes(sale2, [1000, 0], False)[0]
    h1 = till.refund("ref-s2-1", sale2, "Alex", "Part 1", q1, frozenset(), False)
    assert h1.cash == 0
    assert [(b.method, b.amount, b.originally) for b in h1.other] == [("Debit", 3000, 5000)]

    # Second refund of remaining $70 caps Debit at remaining $20 and gives $50 in Cash.
    q2 = till.quotes(sale2, [1000, 1000], False)[0]
    h2 = till.refund("ref-s2-2", sale2, "Alex", "Part 2", q2, frozenset(), False)
    assert h2.cash == 5000
    assert [(b.method, b.amount, b.originally) for b in h2.other] == [("Debit", 2000, 5000)]

    # Case 3: two non-cash methods ($40 Debit + $60 Bank transfer) split cleanly without double-counting.
    sale3 = _invoiced_sale(till, "beans", "beans", "pie", customer="Two NonCash Co", checkout="split-3")
    inv3 = book.invoice(sale3)
    assert service.mark_paid("s3-debit", inv3, "Debit", "", "Alex", "1234", 5.0, amount=4000)[0]
    inv3 = book.invoice(sale3)
    assert service.mark_paid("s3-bank", inv3, "Bank transfer", "", "Alex", "1234", 6.0, amount=6000)[0]

    q3 = till.quotes(sale3, [2000, 1000], False)[0]
    h3 = till.refund("ref-s3", sale3, "Alex", "Full return", q3, frozenset(), False)
    assert h3.cash == 0
    assert [(b.method, b.amount, b.originally) for b in h3.other] == [
        ("Debit", 4000, 4000),
        ("Bank transfer", 6000, 6000),
    ]

    # Case 4: partially paid invoice ($150 total: $50 Cash, $50 Debit, $50 unpaid) full refund.
    sale4 = _invoiced_sale(till, "beans", "beans", "beans", "tea", customer="Part Paid Co", checkout="split-4")
    inv4 = book.invoice(sale4)
    assert inv4.owed == 15000
    assert service.mark_paid("s4-cash", inv4, CASH, "", "Alex", "1234", 7.0, amount=5000)[0]
    inv4 = book.invoice(sale4)
    assert service.mark_paid("s4-debit", inv4, "Debit", "", "Alex", "1234", 8.0, amount=5000)[0]

    q4 = till.quotes(sale4, [3000, 1000], False)[0]
    h4 = till.refund("ref-s4", sale4, "Alex", "Full return", q4, frozenset(), False)
    assert h4.cash == 5000
    assert [(b.method, b.amount) for b in h4.other] == [(INVOICE, 5000), ("Debit", 5000)]


def test_full_refund_of_five_rounded_cash_parts_returns_all_cash_taken(tmp_path: Path) -> None:
    """Issue 2: with 5-cent rounding, a full refund of 5 cash parts returns all cash taken ($10.20, not $10.10)."""
    till, _ = _make_till(tmp_path, cash_step=5)
    service = InvoiceService(till, cash_step=5)
    book = InvoiceStore(till.store)

    # 5 x $2.02 jam = $10.10 invoice.
    sale_id = _invoiced_sale(till, "jam", "jam", "jam", "jam", "jam", customer="Rounding Cafe", checkout="round-5")
    inv = book.invoice(sale_id)
    assert inv.owed == 1010

    # Pay in 5 cash parts that each round up by 2 cents (total principal $10.10, total cash taken $10.20):
    # 5 parts: 203 (+2), 203 (+2), 203 (+2), 203 (+2), 198 (+2) -> paid = 205*4 + 200 = 1020.
    for idx, part in enumerate((203, 203, 203, 203, 198)):
        inv = book.invoice(sale_id)
        assert service.mark_paid(f"rc-{idx}", inv, CASH, "", "Alex", "1234", float(idx + 1), amount=part)[0]

    paid_inv = book.invoice(sale_id)
    assert paid_inv.owed == 0
    assert paid_inv.paid_amount == 1010
    assert paid_inv.paid_received == 1020

    # Full refund must return all $10.20 cash taken (not $10.10).
    quote = till.quotes(sale_id, [5000], False)[0]
    handover = till.refund("ref-round-5", sale_id, "Alex", "Full return", quote, frozenset(), False)
    assert handover.cash == 1020


def test_small_cash_parts_that_round_to_zero_are_rejected(tmp_path: Path) -> None:
    """Issue 4: with 5-cent rounding, cash part payments of 1 or 2 cents cannot clear debt while taking nothing."""
    till, _ = _make_till(tmp_path, cash_step=5)
    service = InvoiceService(till, cash_step=5)
    book = InvoiceStore(till.store)

    sale_id = _invoiced_sale(till, "bun", customer="Penny Cafe", checkout="penny-1")
    inv = book.invoice(sale_id)
    assert inv.owed == 1000

    # InvoiceService rejects 1c and 2c partial cash payments.
    for cents in (1, 2):
        with pytest.raises(ValueError, match="rounding"):
            service.mark_paid(f"tiny-{cents}", inv, CASH, "", "Alex", "1234", 1.0, amount=cents)
        with pytest.raises(ValueError, match=r"\$0\.00"):
            book.mark_paid(f"tiny-store-{cents}", sale_id, CASH, inv.owed, 0, "", "Alex", "Admin", amount=cents)

    # InvoiceDesk shows an amount problem and disables confirmation for 1c/2c Cash parts.
    desk = InvoiceDesk(service)
    desk.look_at(sale_id)
    desk.start_paying()
    desk.choose_way(CASH)
    desk.choose_amount_preset("custom")
    for key in ("0", ".", "0", "2"):
        desk.type_amount_key(key)
    view = desk.view()
    assert view["ready"] is False
    assert "rounding" in view["amountProblem"].lower()
    assert view["take"] == ""

    # Switching to Debit allows the exact 2c part payment.
    desk.choose_way("Debit")
    assert desk.view()["ready"] is True
    assert desk.view()["amountProblem"] == ""

    # Full settlement of a 2c remaining balance in cash (rounding to $0.00) is still allowed.
    assert service.mark_paid("most-debit", inv, "Debit", "", "Alex", "1234", 2.0, amount=998)[0]
    inv = book.invoice(sale_id)
    assert inv.owed == 2
    assert service.mark_paid("final-2c-cash", inv, CASH, "", "Alex", "1234", 3.0, amount=2)[0]
    assert book.invoice(sale_id).owed == 0


def test_default_invoice_terms_configurable_from_settings_screen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Issue 5: default invoice terms can be changed on the Settings screen and apply to new checkout invoices."""
    QGuiApplication.instance() or QGuiApplication([])
    monkeypatch.setenv("NAPOS_DATA_DIR", str(tmp_path))

    app = Controller()
    app.start("Alex")
    app.go("settings")
    for d in "1234":
        app.lockKey(d)
    app.lockOk()
    deadline = datetime.now().timestamp() + 2.0
    while app.view["screen"] != "settings" and datetime.now().timestamp() < deadline:
        QTest.qWait(10)
    assert app.view["screen"] == "settings"
    assert app.view["invoiceDefaultTerm"] == "net_30"
    assert [t["key"] for t in app.view["invoiceTerms"]] == ["due_today", "net_7", "net_15", "net_30"]

    # Change default invoice terms to Net 7 via SettingsScreen slot.
    app.setInvoiceDefaultTerm("net_7")
    assert app.view["invoiceDefaultTerm"] == "net_7"
    assert app.till.invoice_default_terms() == "net_7"

    # Exit admin and verify checkout payInvoice pre-selects Net 7.
    app.go("sell")
    app.tap("pie")
    app.go("pay")
    app.payMode("others")
    app.payInvoice()
    assert app.view["pay"]["invoice"]["term"] == "net_7"


def test_invoice_screen_layout_no_overlap_with_two_line_customer_returns_and_custom_keypad(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Issue 3: View receipt never covers payments/Undo, and custom keypad never clips Goods returned."""
    from PySide6.QtCore import QPointF, QRectF, QUrl
    from PySide6.QtQuick import QQuickItem, QQuickView

    from napos.ui.window import QML

    QGuiApplication.instance() or QGuiApplication([])
    monkeypatch.setenv("NAPOS_DATA_DIR", str(tmp_path))

    app = Controller()
    app.start("Alex")
    # Create an invoice with a long two-line customer name, a note, 3 items, a partial return, and 2 payments.
    sale = Sale(cash_step=app.till.shop_profile.cash_step)
    sale.add(app.till.products["pie"])
    sale.add(app.till.products["pie"])
    sale.add(app.till.products["pie"])
    sale.pay_invoice(
        sale.due,
        "North Harbour Artisanal Bakery & Roasters",
        "Deliver before 9am at the back loading dock",
        due_date_for(date.today() - timedelta(days=5), "due_today"),
    )
    sale_id = app.till.complete("layout-test-sale", "Alex", sale)
    # Return one item so "Goods returned" row appears.
    q = app.till.quotes(sale_id, [1000], False)[0]
    app.till.refund("layout-test-refund", sale_id, "Alex", "Damaged", q, frozenset(), False)
    # Record 2 partial payments so multiple payment rows with Undo buttons appear.
    inv = InvoiceStore(app.till.store).invoice(sale_id)
    assert app._invoice_service.mark_paid("lp-1", inv, CASH, "", "Alex", "1234", 1.0, amount=1000)[0]
    inv = InvoiceStore(app.till.store).invoice(sale_id)
    assert app._invoice_service.mark_paid("lp-2", inv, "Debit", "", "Alex", "1234", 2.0, amount=1000)[0]

    # Open Invoices screen and select the invoice.
    app.go("invoices")
    for d in "1234":
        app.lockKey(d)
    app.lockOk()
    deadline = datetime.now().timestamp() + 2.0
    while app.view["screen"] != "invoices" and datetime.now().timestamp() < deadline:
        QTest.qWait(10)
    app.invoiceLook(sale_id)

    view = QQuickView()
    try:
        view.setResizeMode(QQuickView.ResizeMode.SizeRootObjectToView)
        view.setInitialProperties({"app": app})
        view.setSource(QUrl.fromLocalFile(str(QML)))
        view.resize(1024, 768)
        view.show()
        QTest.qWait(50)

        root = view.rootObject()
        assert root is not None

        def scene_rect(item: QQuickItem) -> QRectF:
            tl = item.mapToScene(QPointF(0, 0))
            return QRectF(tl.x(), tl.y(), item.width(), item.height())

        def find_items(item: QQuickItem, pred: Any) -> list[QQuickItem]:
            found: list[QQuickItem] = []
            if not item.isVisible():
                return found
            if pred(item):
                found.append(item)
            for child in item.childItems():
                found.extend(find_items(child, pred))
            return found

        # In list mode: payments Flickable must stay above "View receipt" button.
        view_receipt_btns = find_items(
            root, lambda it: it.property("text") == "View receipt" and it.objectName() != "btnLabel"
        )
        assert len(view_receipt_btns) == 1
        vr_rect = scene_rect(view_receipt_btns[0])

        flickables = find_items(root, lambda it: it.metaObject().className().startswith("QQuickFlickable"))
        assert flickables
        flick_rect = scene_rect(flickables[0])
        assert flick_rect.bottom() <= vr_rect.top(), (
            f"Payments Flickable bottom {flick_rect.bottom()} overlaps View receipt top {vr_rect.top()}"
        )

        # Enter pay mode with Custom amount -> Keypad must not clip "Goods returned".
        app.invoicePay()
        app.invoiceAmountPreset("custom")
        QTest.qWait(50)

        goods_labels = find_items(root, lambda it: it.property("text") == "Goods returned")
        assert len(goods_labels) == 1
        goods_rect = scene_rect(goods_labels[0])

        keypad_keys = find_items(
            root, lambda it: it.property("text") == "1" and it.width() == 120 and it.objectName() != "btnLabel"
        )
        assert len(keypad_keys) == 1
        key1_rect = scene_rect(keypad_keys[0])
        assert key1_rect.top() >= goods_rect.bottom(), (
            f"Custom keypad top {key1_rect.top()} clips Goods returned bottom {goods_rect.bottom()}"
        )
    finally:
        app._idle.stop()
        app._poll.stop()
        view.setSource(QUrl())
        view.close()
        app.close()
