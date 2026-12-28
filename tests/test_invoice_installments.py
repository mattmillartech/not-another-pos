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


def test_migration_32_on_existing_encrypted_db_and_overpayment_guard(tmp_path: Path) -> None:
    """Migration 32 upgrades a v31 encrypted DB cleanly, preserves empty due_at, and enforces overpayment protection."""
    db_path = tmp_path / "shop.db"
    key = b"k" * 32

    # Build an encrypted database at migration 31 (before migration 32).
    raw = sqlcipher.connect(str(db_path), isolation_level=None)
    raw.execute(f"PRAGMA key = \"x'{key.hex()}'\"")
    raw.execute("PRAGMA foreign_keys = ON")
    for version, sql in enumerate(MIGRATIONS[:31], start=1):
        raw.executescript(sql)
        raw.execute(f"PRAGMA user_version = {version}")
    raw.execute(
        "INSERT INTO sale (checkout, at, clerk, total, rounding, discount, discount_label, cash_step)"
        " VALUES ('c1', '2026-10-01T10:00:00+00:00', 'Alex', 10000, 0, 0, '', 1)"
    )
    raw.execute("INSERT INTO invoice (sale_id, customer, note, amount) VALUES (1, 'Legacy Cafe', 'Old bill', 10000)")
    raw.close()

    # Connect via app connect() -> applies Migration 32.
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
