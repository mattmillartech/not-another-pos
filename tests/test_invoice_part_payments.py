"""Tests for append-only invoice part payments, payment terms, due-date overdue aging, and partial refunds."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import QRectF
from PySide6.QtGui import QGuiApplication
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest
from sqlcipher3 import dbapi2 as sqlcipher
from ui_helpers import ScreenHarness

from napos.data.database import MIGRATIONS, connect
from napos.data.invoices import InvoiceStore
from napos.data.reports import Reach, ReportStore
from napos.data.store import Store
from napos.devices.drawer import CashDrawerSimulator
from napos.domain.access import Person
from napos.domain.invoices import WAYS, due_date_for
from napos.domain.refunds import CASH, GIFT_CARD, INVOICE
from napos.domain.reports import reconcile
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
    # Another invoice paid, one paid and then undone, and a checkout that has taken money.
    for number in (2, 3):
        raw.execute(
            "INSERT INTO sale (checkout, at, clerk, total, rounding, discount, discount_label, cash_step)"
            " VALUES (?, '2026-10-02T10:00:00+00:00', 'Alex', 500, 0, 0, '', 1)",
            (f"c{number}",),
        )
        raw.execute(
            "INSERT INTO invoice (sale_id, customer, note, amount) VALUES (?, 'Corner Shop', '', 500)", (number,)
        )
    for request, invoice, sign, reverses in (("a", 2, 1, None), ("b", 3, 1, None), ("c", 3, -1, 2)):
        raw.execute(
            "INSERT INTO invoice_payment (request, at, invoice_id, way, amount, paid, note, clerk, authorised_by,"
            " reverses) VALUES (?, '2026-10-03T10:00:00+00:00', ?, 'Debit', ?, ?, '', 'Alex', 'Admin', ?)",
            (request, invoice, 500 * sign, 500 * sign, reverses),
        )
    raw.execute(
        "INSERT INTO pending_checkout (checkout, at, clerk, total, rounding, cash_step, discount_label,"
        " discount_points, discount_amount) VALUES ('p', '2026-10-04T10:00:00+00:00', 'Alex', 500, 0, 1, '', 0, 0)"
    )
    raw.execute(
        "INSERT INTO pending_payment (checkout, position, method, applied, received, denomination, restricted,"
        " same_form, settled) VALUES ('p', 0, 'Cash', 200, 200, 0, 0, 0, 1)"
    )
    tables = ("sale", "invoice", "invoice_payment", "pending_checkout", "pending_payment")
    before = {table: raw.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall() for table in tables}
    raw.close()

    # Connect via app connect() -> applies Migration 33.
    conn = connect(db_path, key)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)
        store = Store(conn, clock=lambda: "2026-12-28T10:00:00+00:00")
        book = InvoiceStore(store)
        for table, rows in before.items():  # every row is as it was, with any new column empty
            kept = conn.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
            assert [row[: len(rows[0])] for row in kept] == rows, table
            names = [column[1] for column in conn.execute(f"PRAGMA table_info({table})")]
            added = [
                value
                for row in kept
                for name, value in zip(names[len(rows[0]) :], row[len(rows[0]) :], strict=True)
                if not name.startswith("customer_")  # filled from the invoice's own customer
            ]
            assert all(value in (None, "", 0) for value in added), table
        assert book.invoice(2).state == "Paid" and book.invoice(3).state == "Unpaid"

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


def test_partial_payments_across_tender_ways_and_single_payment_reversal(tmp_path: Path) -> None:
    """Two partial payments transition Unpaid -> Partial -> Paid, and reversing one keeps earlier part payments."""
    till, drawer = _make_till(tmp_path, cash_step=5)
    # $120.00 = 3 x $40.00 beans
    number = _invoiced_sale(till, "beans", "beans", "beans", customer="Harbour Cafe", due_at="2026-12-14")
    service = InvoiceService(till, cash_step=5)
    before_expected = DayCloseService(till).summary().expected

    inv0 = service.book.invoice(number)
    assert (inv0.amount, inv0.owed, inv0.state) == (12000, 12000, "Unpaid")

    # 1st payment: $50.00 Cash -> opens drawer, invoice stays Partial with $70.00 owed.
    ok, _, _ = service.mark_paid("p1", inv0, CASH, "first cash", "Alex", "1234", 0.0, amount=5000)
    assert ok and drawer.pulses == 1
    inv1 = service.book.invoice(number)
    assert (inv1.owed, inv1.paid_amount, inv1.state) == (7000, 5000, "Partial")
    assert len(inv1.payments) == 1

    # 2nd payment: $30.00 Bank transfer -> does NOT open drawer, still Partial with $40.00 owed.
    ok, _, _ = service.mark_paid("p2", inv1, "Bank transfer", "ref 99", "Alex", "1234", 0.0, amount=3000)
    assert ok and drawer.pulses == 1
    inv2 = service.book.invoice(number)
    assert (inv2.owed, inv2.paid_amount, inv2.state) == (4000, 8000, "Partial")
    assert len(inv2.payments) == 2

    # Undo ONLY the 2nd payment ($30.00 Bank transfer) -> drawer stays closed, $50.00 Cash remains intact.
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

    # Final payment: $70.00 Bank transfer -> Paid in full, drawer still 1.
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


def test_cash_rounding_applies_only_to_cash_part_payments(tmp_path: Path) -> None:
    """Cash rounding applies to Cash part payments while Bank transfer / Debit stay exact."""
    till, _ = _make_till(tmp_path, cash_step=5)
    # $12.02 = $10.00 bun + $2.02 jam
    number = _invoiced_sale(till, "bun", "jam", customer="Corner Shop")
    service = InvoiceService(till, cash_step=5)

    # Cash payment of $2.02 -> rounded to $2.00 taken, $2.02 principal credited.
    inv = service.book.invoice(number)
    assert service.mark_paid("c1", inv, CASH, "", "Alex", "1234", 0.0, amount=202)[0]
    inv = service.book.invoice(number)
    assert inv.payments[0].amount == 202 and inv.payments[0].paid == 200
    assert inv.owed == 1000 and inv.state == "Partial"

    # Non-cash payment of $5.02 -> exact $5.02 taken (no rounding).
    assert service.mark_paid("b1", inv, "Bank transfer", "", "Alex", "1234", 0.0, amount=502)[0]
    inv = service.book.invoice(number)
    assert inv.payments[1].amount == 502 and inv.payments[1].paid == 502
    assert inv.owed == 498


def test_refunds_on_partially_paid_and_multi_payment_invoices(tmp_path: Path) -> None:
    """Refunding goods on partially paid and multi-payment invoices calculates owed and cash back accurately."""
    till, _ = _make_till(tmp_path, cash_step=1)
    # $120.00 = beans ($40) + beans ($40) + tea ($30) + bun ($10)
    number = _invoiced_sale(till, "beans", "beans", "tea", "bun", customer="Harbour Cafe")
    service = InvoiceService(till, cash_step=1)

    # Record $50.00 Cash payment -> $70.00 still owed.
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

    # Multi-payment fully paid invoice ($30.00 = $10 Cash + $20 Cash): full refund returns $30.00!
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


def test_checkout_terms_and_invoice_screen_part_payment_ui_flow() -> None:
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
    app.paying.payInvoice()
    inv_panel: dict[str, Any] = app.view["pay"]["invoice"]
    assert inv_panel["term"] == "net_7"
    app.paying.invoiceTerm("net_15")
    assert app.view["pay"]["invoice"]["term"] == "net_15"
    app.paying.invoiceTypeCustomer()
    for ch in "harbour cafe":
        app.nameKey(ch)
    app.nameOk()
    app.paying.acceptInvoice()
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

    # Open invoice, enter pay mode, enter custom $10.00 Cash payment.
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


LONG_CUSTOMER = "WWWW WOODWORKERS WWWWWWWWWWW WORKSHOPS"  # the widest letters, on two lines
LONG_NOTE = "Deliver to the side door and ask for whoever is minding the counter that morning"


def _crowded_invoice(tmp_path: Path) -> ScreenHarness:
    """An overdue invoice with a two-line name, a long note, goods returned and five payments."""
    till, _ = _make_till(tmp_path, cash_step=1)
    number = _invoiced_sale(till, "beans", "tea", customer=LONG_CUSTOMER, note=LONG_NOTE, due_at="2026-01-05")
    till.refund("r1", number, "Alex", "Damaged", till.quotes(number, [0, 1000], False)[0], frozenset(), False)
    service = InvoiceService(till, cash_step=1)
    for n in range(5):
        one = service.book.invoice(number)
        paid = service.mark_paid(f"p{n}", one, "Bank transfer", LONG_NOTE, "Alex", "1234", 0.0, amount=100 + n)
        assert paid[0]
    shop = ScreenHarness(till=till, start_clerk="Alex")
    shop.admin("invoices")
    shop.app.invoiceLook(number)
    return shop


def _drawn_buttons(shop: ScreenHarness) -> list[tuple[str, QRectF]]:
    QTest.qWait(50)
    found: list[tuple[str, QRectF]] = []

    def look(item: QQuickItem) -> None:
        if not item.isVisible():
            return
        if item.metaObject().className().startswith("Btn_"):
            found.append((item.property("text"), item.mapRectToScene(QRectF(0, 0, item.width(), item.height()))))
        for child in item.childItems():
            look(child)

    root = shop.view.rootObject()
    assert root is not None
    look(root)
    return found


def test_every_payment_of_a_crowded_invoice_can_be_undone(tmp_path: Path) -> None:
    assert QGuiApplication.instance() or QGuiApplication([])
    shop = _crowded_invoice(tmp_path)
    try:
        seen: list[str] = []
        for _ in range(6):
            buttons = _drawn_buttons(shop)
            below = [at for text, at in buttons if text in ("View receipt", "Record payment")]
            assert len(below) == 2
            top = min(one.top() for one in below)
            undos = [at for text, at in buttons if text == "Undo"]
            assert undos
            for at in undos:
                assert at.bottom() < top, ("under the receipt buttons", at, below)
            assert all(at.height() >= 48 and at.width() >= 48 for at in undos), undos
            shop.clear()
            seen += [word.text.split(" ")[0] for word in shop.words() if word.text.startswith("$1.0")]
            following = [at for text, at in buttons if text == "Next" and at.left() >= 600]
            assert all(at.bottom() < top for at in following)
            if len(set(seen)) == 5 or not following:
                break
            shop.tap_at(int(following[0].center().x()), int(following[0].center().y()))
        assert sorted(set(seen)) == ["$1.00", "$1.01", "$1.02", "$1.03", "$1.04"]
        shop.tap("Details")
        shop.read("Goods returned")
        shop.clear()
    finally:
        shop.close()


def test_custom_amount_keys_leave_goods_returned_in_sight(tmp_path: Path) -> None:
    assert QGuiApplication.instance() or QGuiApplication([])
    shop = _crowded_invoice(tmp_path)
    try:
        shop.app.invoicePay()
        shop.app.invoiceAmountPreset("custom")
        returned = shop.read("Goods returned")
        digits = [*"0123456789.", "\u232b"]
        keys = [at for text, at in _drawn_buttons(shop) if text in digits]
        assert len(keys) == 12
        for key in keys:
            assert key.height() >= 48 and key.top() > returned.at.bottom(), (key, returned)
            assert key.bottom() <= 624
        shop.clear()
    finally:
        shop.close()


def _pay_parts(till: Till, service: InvoiceService, number: int, *parts: tuple[str, int]) -> None:
    for index, (way, amount) in enumerate(parts):
        paid = service.mark_paid(
            f"{number}-{index}", service.book.invoice(number), way, "", "Alex", "1234", 0.0, amount=amount
        )
        assert paid[0]


def _given_back(till: Till, number: int, quantities: list[int], cash: bool = False) -> tuple[int, dict[str, int]]:
    """Refund these, and say what cash and what each other way got back."""
    quote = till.quotes(number, quantities, cash)[0]
    done = till.refund(f"back-{number}-{quantities}", number, "Alex", "Returned", quote, frozenset(), cash)
    other = {back.method: back.amount for back in done.other}
    assert len(other) == len(done.other)
    return done.cash, other


@pytest.mark.parametrize(
    "parts",
    [
        ((CASH, 4000), ("Debit", 3000)),
        (("Debit", 3000), (CASH, 4000)),
        (("Debit", 4000), ("Credit", 3000)),
        (("Credit", 3000), ("Debit", 4000)),
        (("Bank transfer", 4000), ("Debit", 3000)),
    ],
    ids=["cash-debit", "debit-cash", "debit-credit", "credit-debit", "transfer-debit"],
)
def test_a_full_refund_goes_back_the_way_each_payment_came(tmp_path: Path, parts: tuple) -> None:
    till, _ = _make_till(tmp_path, cash_step=1)
    number = _invoiced_sale(till, "beans", "tea")
    _pay_parts(till, InvoiceService(till, cash_step=1), number, *parts)

    cash, other = _given_back(till, number, [1000, 1000])

    wanted = dict(parts)
    assert cash == wanted.pop(CASH, 0)
    assert other == wanted
    saved = till.store.db.execute("SELECT given_by, sum(amount) FROM refund_method GROUP BY given_by").fetchall()
    assert dict(saved) == dict(parts)
    assert dict(till.day_totals().refunds_by_method) == dict(parts)


@pytest.mark.parametrize("first", [CASH, "Debit"], ids=["cash-first", "debit-first"])
def test_refunds_in_turns_give_no_way_more_than_it_paid(tmp_path: Path, first: str) -> None:
    till, _ = _make_till(tmp_path, cash_step=1)
    number = _invoiced_sale(till, "beans", "tea", "pie")  # $90.00
    parts = [(CASH, 3500), ("Debit", 2500)]
    if first == "Debit":
        parts.reverse()
    _pay_parts(till, InvoiceService(till, cash_step=1), number, *parts)

    assert _given_back(till, number, [1000, 0, 0]) == (0, {INVOICE: 3000, "Debit": 1000})  # $30.00 was still owed
    assert _given_back(till, number, [0, 1000, 0]) == (1500, {"Debit": 1500})
    assert _given_back(till, number, [0, 0, 1000]) == (2000, {})


def test_invoice_money_asked_for_as_cash_is_all_cash(tmp_path: Path) -> None:
    till, _ = _make_till(tmp_path, cash_step=1)
    number = _invoiced_sale(till, "beans", "tea")
    _pay_parts(till, InvoiceService(till, cash_step=1), number, (CASH, 1000), ("Debit", 6000))

    assert _given_back(till, number, [1000, 0], cash=True) == (4000, {})
    assert _given_back(till, number, [0, 1000]) == (0, {"Debit": 3000})


@pytest.mark.parametrize(
    "parts",
    [
        [(CASH, 203)] * 4 + [(CASH, 198)],  # taken $10.20 for $10.10
        [(CASH, 202)] * 5,  # taken $10.00 for $10.10
        [(CASH, 203), ("Debit", 401), (CASH, 203), (CASH, 203)],
        [("Debit", 401), (CASH, 203), (CASH, 203), (CASH, 203)],
    ],
    ids=["rounded-up", "rounded-down", "cash-first", "debit-first"],
)
@pytest.mark.parametrize("turns", [[[5000]], [[2000], [3000]], [[1000]] * 5], ids=["at-once", "two", "five"])
def test_a_full_refund_returns_exactly_what_was_taken(tmp_path: Path, parts: list, turns: list) -> None:
    till, _ = _make_till(tmp_path, cash_step=5)
    sale = Sale(cash_step=5)
    for _ in range(5):
        sale.add(till.products["jam"])
    sale.pay_invoice(sale.due, "Harbour Cafe")
    number = till.complete("jams", "Alex", sale)
    service = InvoiceService(till, cash_step=5)
    _pay_parts(till, service, number, *parts)
    took = {way: 0 for way, _ in parts}
    for payment in service.book.invoice(number).payments:
        took[payment.way] += payment.paid

    cash, card = 0, 0
    for turn, quantities in enumerate(turns):
        quote = till.quotes(number, quantities, False)[0]
        done = till.refund(f"back{turn}", number, "Alex", "Returned", quote, frozenset(), False)
        cash += done.cash
        card += sum(back.amount for back in done.other)

    assert (cash, card) == (took[CASH], took.get("Debit", 0))


def test_full_store_credit_refund_of_cash_rounded_invoice_emits_no_cash(tmp_path: Path) -> None:
    till, _ = _make_till(tmp_path, cash_step=5)
    till.put_product(Product("honey", "Jar of honey", 1003, "Pantry"))
    number = _invoiced_sale(till, "honey")
    service = InvoiceService(till, cash_step=5)
    _pay_parts(till, service, number, (CASH, 1003))  # rounds to $10.05 cash taken

    code = "SC-1003-0001"
    quote = till.quotes(number, [1000], False, to_store_credit=True, store_credit_code=code)[0]
    done = till.refund(
        "sc-full",
        number,
        "Alex",
        "Returned",
        quote,
        frozenset(),
        False,
        to_store_credit=True,
        store_credit_code=code,
    )

    assert done.cash == 0
    assert done.cash % 5 == 0
    assert {back.method: back.amount for back in done.other} == {GIFT_CARD: 1005}
    reports = ReportStore(till.store)
    paid = reports.payments(Reach())
    check = reconcile(reports.entries(Reach()), paid)
    assert check.missing == 0
    # Invoice settlement is reported separately from the original sale.
    assert check.rounding == -2
    assert all(way.back == 0 for way in paid.ways if way.method == CASH)


def test_cash_instead_of_card_full_refund_of_mixed_invoice_stays_on_cash_step(tmp_path: Path) -> None:
    till, _ = _make_till(tmp_path, cash_step=5)
    till.put_product(Product("coffee", "Coffee bag", 1006, "Coffee"))
    number = _invoiced_sale(till, "coffee")
    service = InvoiceService(till, cash_step=5)
    # $6.03 cash rounds to $6.05 + $4.03 debit = $10.08 taken in all.
    _pay_parts(till, service, number, (CASH, 603), ("Debit", 403))

    quote = till.quotes(number, [1000], True)[0]
    done = till.refund("mixed-cash", number, "Alex", "Returned", quote, frozenset(), True)

    assert done.cash == 1005
    assert done.cash % 5 == 0
    assert done.other == ()
    reports = ReportStore(till.store)
    paid = reports.payments(Reach())
    check = reconcile(reports.entries(Reach()), paid)
    assert check.missing == 0


def test_multiturn_invoice_refund_after_store_credit_emits_no_phantom_cash(tmp_path: Path) -> None:
    till, _ = _make_till(tmp_path, cash_step=5)
    till.put_product(Product("a", "Item A", 609, "Pantry"))
    till.put_product(Product("b", "Item B", 400, "Pantry"))
    # Sale split between Debit ($4.00) and Invoice ($6.09), with the invoice paid by 3 rounded cash parts ($6.15).
    sale = Sale(cash_step=5)
    sale.add(till.products["a"])
    sale.add(till.products["b"])
    sale.pay_exact("Debit", 400)
    sale.pay_invoice(609, "Harbour Cafe")
    number = till.complete("split-inv-sc", "Alex", sale)
    service = InvoiceService(till, cash_step=5)
    _pay_parts(till, service, number, (CASH, 203), (CASH, 203), (CASH, 203))

    # Turn 1: refund the invoice-funded portion to store credit (cash_before stays 0).
    code = "SC-6090-0001"
    quote1 = next(
        q
        for q in till.quotes(number, [1000, 0], False, to_store_credit=True, store_credit_code=code)
        if any(part.key == INVOICE for part in q.choice.money_parts)
    )
    done1 = till.refund(
        "turn1-sc",
        number,
        "Alex",
        "Returned",
        quote1,
        frozenset(),
        False,
        to_store_credit=True,
        store_credit_code=code,
    )
    assert done1.cash == 0
    assert {back.method: back.amount for back in done1.other} == {GIFT_CARD: 609}

    # Turn 2: refund the remaining Debit item normally (to_store_credit=False, cash_now=0, cash_before=0).
    # Even though invoice cash rounding left $0.06 in `_taken - on_cards`, no phantom cash may be emitted.
    quote2 = till.quotes(number, [0, 1000], False)[0]
    done2 = till.refund("turn2-debit", number, "Alex", "Returned", quote2, frozenset(), False)
    assert done2.cash == 0
    assert {back.method: back.amount for back in done2.other} == {"Debit": 400}
    reports = ReportStore(till.store)
    paid = reports.payments(Reach())
    check = reconcile(reports.entries(Reach()), paid)
    assert check.missing == 0
    assert all(way.back == 0 for way in paid.ways if way.method == CASH)


def test_multiturn_invoice_refund_reconciles_rounding_on_final_debit_turn(tmp_path: Path) -> None:
    till, _ = _make_till(tmp_path, cash_step=5)
    till.put_product(Product("a", "Item A", 609, "Pantry"))
    till.put_product(Product("b", "Item B", 400, "Pantry"))
    sale = Sale(cash_step=5)
    sale.add(till.products["a"])
    sale.add(till.products["b"])
    sale.pay_exact("Debit", 400)
    sale.pay_invoice(609, "Harbour Cafe")
    number = till.complete("split-inv-cash", "Alex", sale)
    service = InvoiceService(till, cash_step=5)
    _pay_parts(till, service, number, (CASH, 203), (CASH, 203), (CASH, 203))  # $6.15 cash taken

    # Turn 1: refund the invoice-funded portion in cash ($6.10 handed over, $0.05 rounding still held).
    quote1 = next(
        q for q in till.quotes(number, [1000, 0], False) if any(part.key == INVOICE for part in q.choice.money_parts)
    )
    done1 = till.refund("turn1-cash", number, "Alex", "Returned", quote1, frozenset(), False)
    assert done1.cash == 610

    # Turn 2: final turn returns only Debit (cash_now == 0, cash_before > 0); remaining $0.05 cash rounding reconciles.
    quote2 = till.quotes(number, [0, 1000], False)[0]
    done2 = till.refund("turn2-debit", number, "Alex", "Returned", quote2, frozenset(), False)
    assert done2.cash == 5
    assert done2.cash % 5 == 0
    assert {back.method: back.amount for back in done2.other} == {"Debit": 400}
    assert done1.cash + done2.cash == 615


@pytest.mark.parametrize("step, amount", [(5, 1), (5, 2), (10, 4)])
def test_cash_that_rounds_to_nothing_clears_no_debt(tmp_path: Path, step: int, amount: int) -> None:
    till, drawer = _make_till(tmp_path, cash_step=step)
    number = _invoiced_sale(till, "bun")
    service = InvoiceService(till, cash_step=step)
    with pytest.raises(ValueError, match="rounds that to nothing"):
        service.mark_paid("zero", service.book.invoice(number), CASH, "", "Alex", "1234", 0.0, amount=amount)

    desk = InvoiceDesk(service)
    desk.look_at(number)
    desk.start_paying()
    desk.choose_way(CASH)
    for pressed in f"0.{amount:02d}":
        desk.type_amount_key(pressed)
    view = desk.view()
    assert view["ready"] is False and "to $0.00" in view["amountProblem"]
    desk.choose_way("Debit")  # a card takes it exactly
    assert desk.view()["ready"] is True
    assert service.book.invoice(number).owed == 1000 and drawer.pulses == 0


def test_the_default_terms_are_set_under_shop_and_receipts() -> None:
    assert QGuiApplication.instance() or QGuiApplication([])
    shop = ScreenHarness(start_clerk="Alex")
    try:
        shop.admin("settings")
        shop.tap("Net 7")
        shop.clear()
        assert shop.app.till.store.invoice_default_terms() == "net_7"
        shop.app.go("sell")
        shop.app.tap("pie")
        shop.app.go("pay")
        shop.app.payMode("others")
        shop.app.paying.payInvoice()
        assert shop.app.view["pay"]["invoice"]["term"] == "net_7"
    finally:
        shop.close()


def test_a_refund_of_an_invoice_paid_every_way_is_all_read_before_and_after(tmp_path: Path) -> None:
    assert QGuiApplication.instance() or QGuiApplication([])
    till, _ = _make_till(tmp_path, cash_step=1)
    number = _invoiced_sale(till, "beans", "tea", customer=LONG_CUSTOMER)
    _pay_parts(till, InvoiceService(till, cash_step=1), number, *((way, 500) for way in WAYS))
    shop = ScreenHarness(till=till, start_clerk="Alex")
    try:
        shop.admin("refund")
        shop.app.refundOpen(number)
        shop.app.refundAll(True)
        shop.app.refundReason("Damaged")
        given = {
            "Take off the invoice": "$40.00",
            "Back on Debit (it paid $5.00)": "$5.00",
            "Back on Credit (it paid $5.00)": "$5.00",
            "Back by cheque": "$5.00",
            "Back by bank transfer": "$5.00",
            "Back another way": "$5.00",
            "Cash": "$5.00",
        }

        def read_it_all() -> None:
            words = shop.words()
            said = [word.text for word in words]
            assert all(label in said for label in given), said
            assert said.count("$5.00") >= 6 and "$40.00" in said, said
            assert not [word for word in words if word.text in given and word.cut]
            shop.clear()

        read_it_all()  # while choosing what came back
        shop.app.refundReview()
        read_it_all()
        confirm = shop.button("Confirm refund")
        where = confirm.mapRectToScene(QRectF(0, 0, confirm.width(), confirm.height()))
        assert all(word.at.bottom() <= where.top() for word in shop.words() if word.text in given)
        shop.view.grabWindow().save(str(tmp_path / "review.png"))
        shop.app.refundConfirm()
        shop.read("Refund saved. Give back:")
        read_it_all()
        done = shop.button("Done")
        assert done.mapRectToScene(QRectF(0, 0, done.width(), done.height())).bottom() <= 768
        shop.view.grabWindow().save(str(tmp_path / "done.png"))
    finally:
        shop.close()


def test_returned_goods_of_a_part_paid_invoice_split_the_money_and_take_their_cost_back(tmp_path: Path) -> None:
    till, _ = _make_till(tmp_path, cash_step=1)
    till.put_product(replace(till.products["beans"], cost=1500, stock=10_000))
    number = _invoiced_sale(till, "beans", "beans", "beans")  # $120.00, three that cost $15.00 each
    _pay_parts(till, InvoiceService(till, cash_step=1), number, (CASH, 5000), ("Debit", 3000))  # $40.00 still owed
    stock = till.products["beans"].stock
    assert stock is not None

    quote = till.quotes(number, [2000], False)[0]
    done = till.refund("part-paid", number, "Alex", "Returned", quote, frozenset({0}), False)

    assert done.cash == 1000  # beyond what was owed: the card first, then cash
    assert {back.method: back.amount for back in done.other} == {INVOICE: 4000, "Debit": 3000}
    assert till.products["beans"].stock == stock + 2000
    saved = till.store.db.execute("SELECT quantity, restocked, cost_back FROM refund_line").fetchall()
    assert saved == [(2000, 1, 3000)]
    assert [e.cogs for e in ReportStore(till.store).entries(Reach())] == [4500, -3000]
    invoice = InvoiceStore(till.store).invoice(number)
    assert (invoice.returned, invoice.owed) == (4000, 0)  # only what came off the debt


def test_invoice_desk_finish_syncs_tab_and_page_across_pay_and_undo(tmp_path: Path) -> None:
    """InvoiceDesk.finish syncs tab to paid/unpaid and selects the page showing the updated invoice."""
    till, _ = _make_till(tmp_path, cash_step=1)
    today = date(2026, 12, 28)
    service = InvoiceService(till, cash_step=1)

    # Create 7 invoices: #1 is overdue, #2-#7 are paid so Paid has 2 pages when #1 is paid.
    n_overdue = _invoiced_sale(till, "beans", customer="Overdue Cafe", due_at="2026-12-10", checkout="c-od")
    for idx in range(6):
        num = _invoiced_sale(till, "bun", customer=f"Settled {idx}", checkout=f"c-set-{idx}")
        assert service.mark_paid(f"p-set-{idx}", service.book.invoice(num), "Debit", "", "Alex", "1234", 0.0)[0]

    desk = InvoiceDesk(service, today=lambda: today)
    desk.show("overdue")
    desk.look_at(n_overdue)

    # Partial payment from Overdue keeps Overdue tab active.
    desk.start_paying()
    desk.choose_way("Debit")
    desk.choose_amount_preset("half")
    desk.confirm("Alex", "1234", 0.0)
    desk.finish()
    assert desk.tab == "overdue"
    assert desk.one is not None and desk.one.number == n_overdue and desk.one.owed == 2000
    assert any(row["id"] == n_overdue for row in desk.view()["rows"])

    # Paying the remaining balance switches to Paid tab and lands on page 1 where #1 sits.
    desk.start_paying()
    desk.choose_way("Debit")
    desk.confirm("Alex", "1234", 0.0)
    desk.finish()
    assert desk.tab == "paid"
    assert desk.page == 1
    assert any(row["id"] == n_overdue and row["on"] for row in desk.view()["rows"])

    # Undoing one payment on the paid invoice switches back to Unpaid tab with #1 listed.
    assert desk.one is not None and len(desk.one.payments) == 2
    desk.start_undoing(desk.one.payments[0].id)
    desk.set_reason("Wrong invoice")
    desk.confirm("Alex", "1234", 0.0)
    desk.finish()
    assert desk.tab == "unpaid"
    assert desk.page == 0
    assert any(row["id"] == n_overdue and row["on"] for row in desk.view()["rows"])


def test_done_screen_receipt_actions_and_paid_invoice_per_row_undo_only(tmp_path: Path) -> None:
    """Done mode offers View/Reprint receipt; Paid multi-payment detail shows 14px per-row Undo without bottom Undo."""
    from napos.devices.printer import ReceiptPrinterSimulator

    assert QGuiApplication.instance() or QGuiApplication([])
    till, _ = _make_till(tmp_path, cash_step=1)
    printer = ReceiptPrinterSimulator()
    number = _invoiced_sale(till, "beans", "tea", customer="Harbour Cafe")
    service = InvoiceService(till, cash_step=1)
    assert service.mark_paid("p1", service.book.invoice(number), CASH, "", "Alex", "1234", 0.0, amount=3000)[0]

    controller = Controller(till, printer=printer)
    shop = ScreenHarness(controller=controller, start_clerk="Alex")
    try:
        shop.admin("invoices")
        shop.app.invoiceLook(number)
        shop.app.invoicePay()
        shop.app.invoiceWay("Debit")
        shop.app.invoiceConfirm()
        for digit in "1234":
            shop.app.lockKey(digit)
        shop.app.lockOk()
        deadline = datetime.now().timestamp() + 2.0
        while shop.app.view["invoices"]["mode"] != "done" and datetime.now().timestamp() < deadline:
            QTest.qWait(10)
        assert shop.app.view["invoices"]["mode"] == "done"

        # Done screen renders View receipt, Reprint receipt, and Done buttons.
        done_buttons = dict(_drawn_buttons(shop))
        assert {"View receipt", "Reprint receipt", "Done"} <= set(done_buttons)
        assert all(done_buttons[name].height() >= 48 for name in ("View receipt", "Reprint receipt", "Done"))
        shop.clear()

        # View receipt opens the receipt preview modal in done mode.
        shop.tap("View receipt")
        assert shop.app.view["receiptPreview"]["open"] is True
        shop.app.closeReceiptPreview()
        assert shop.app.view["receiptPreview"]["open"] is False

        # Reprint receipt prints and displays status message in done mode.
        printed_before = len(printer.printed)
        shop.tap("Reprint receipt")
        deadline = datetime.now().timestamp() + 2.0
        while len(printer.printed) == printed_before and datetime.now().timestamp() < deadline:
            QTest.qWait(10)
        assert len(printer.printed) == printed_before + 1
        deadline = datetime.now().timestamp() + 2.0
        while shop.app.view["invoices"]["printing"] and datetime.now().timestamp() < deadline:
            QTest.qWait(10)
        assert shop.app.view["invoices"]["reprintStatus"] == "Receipt reprinted."
        shop.read("Receipt reprinted.")
        shop.clear()

        # Tapping Done syncs to Paid tab, keeps invoice selected, and hides any bottom Undo payment button.
        shop.tap("Done")
        assert shop.app.view["invoices"]["mode"] == "list"
        assert shop.app.view["invoices"]["tab"] == "paid"
        assert any(row["id"] == number and row["on"] for row in shop.app.view["invoices"]["rows"])
        list_buttons = _drawn_buttons(shop)
        assert not any(text == "Undo payment" for text, _ in list_buttons), list_buttons
        undo_buttons = [rect for text, rect in list_buttons if text == "Undo"]
        assert len(undo_buttons) == 2
        assert all(rect.height() >= 48 for rect in undo_buttons)

        # Payment history rows render at 14px (Theme.fontSm) without clipping.
        payment_words = [w for w in shop.words() if "Allowed by Admin" in w.text]
        assert len(payment_words) == 2
        assert all(w.size == 14 and not w.cut for w in payment_words), payment_words
        shop.clear()
    finally:
        shop.close()


def test_detail_heavy_custom_amount_scrolls_and_clears_message(tmp_path: Path) -> None:
    """On a detail-heavy invoice in custom-amount pay mode, detail scrolls in a clipped Flickable above the keypad."""
    assert QGuiApplication.instance() or QGuiApplication([])
    till, _ = _make_till(tmp_path, cash_step=1)
    number = _invoiced_sale(till, "beans", "tea", customer=LONG_CUSTOMER, note=LONG_NOTE, due_at="2026-01-05")
    till.refund("r1", number, "Alex", "Damaged", till.quotes(number, [0, 1000], False)[0], frozenset(), False)
    service = InvoiceService(till, cash_step=1)
    assert service.mark_paid("p1", service.book.invoice(number), CASH, "", "Alex", "1234", 0.0, amount=500)[0]

    shop = ScreenHarness(till=till, start_clerk="Alex")
    try:
        shop.admin("invoices")
        shop.app.invoiceLook(number)
        shop.app.invoicePay()
        shop.app.invoiceAmountPreset("custom")
        shop.app._emit("Could not save payment right now.")
        QTest.qWait(50)

        # Locate the clipped Flickable detail container.
        flickables: list[QQuickItem] = []

        def walk(item: QQuickItem) -> None:
            if item.objectName() == "invoiceDetailFlickable":
                flickables.append(item)
            for child in item.childItems():
                walk(child)

        root = shop.view.rootObject()
        assert root is not None
        walk(root)
        assert len(flickables) == 1
        flickable = flickables[0]
        assert flickable.clip() is True

        # Keypad keys are >= 48px tall and stay strictly above v.message at y: 624.
        digits = [*"0123456789.", "\u232b"]
        keys = [at for text, at in _drawn_buttons(shop) if text in digits]
        assert len(keys) == 12
        msg = shop.read("Could not save payment right now.")
        assert msg.at.top() >= 624
        flick_rect = flickable.mapRectToScene(QRectF(0, 0, flickable.width(), flickable.height()))
        for key in keys:
            assert key.height() >= 48, key
            assert key.top() >= flick_rect.bottom(), (key, flick_rect)
            assert key.bottom() < msg.at.top(), (key, msg)
    finally:
        shop.close()


def test_full_credit_includes_invoice_cash_rounding_without_opening_drawer(tmp_path: Path) -> None:
    till, _ = _make_till(tmp_path)
    number = _invoiced_sale(till, "jam", "jam")
    _pay_parts(till, InvoiceService(till, cash_step=5), number, (CASH, 404))
    code = till.store.stored_value.generate_unique_code("SC")
    before = dict(till.day_totals().refunds_by_method).get(CASH, 0)
    quote = till.store.quotes(number, [2000], to_store_credit=True, store_credit_code=code)[0]
    hand = till.store.save_refund(
        "credit", number, "Alex", "Return", quote, to_store_credit=True, store_credit_code=code
    )
    assert hand.cash == 0
    assert hand.other[0].amount == 405
    assert dict(till.day_totals().refunds_by_method).get(CASH, 0) == before


def test_mixed_invoice_cash_refund_never_requires_unavailable_coins(tmp_path: Path) -> None:
    till, _ = _make_till(tmp_path)
    number = _invoiced_sale(till, "jam", "jam")
    _pay_parts(till, InvoiceService(till, cash_step=5), number, (CASH, 203), ("Debit", 201))
    assert _given_back(till, number, [2000], cash=True) == (405, {})


def test_final_credit_reconciles_previous_rounded_cash_refund(tmp_path: Path) -> None:
    till, _ = _make_till(tmp_path)
    number = _invoiced_sale(till, "jam", "jam")
    _pay_parts(till, InvoiceService(till, cash_step=5), number, (CASH, 404))
    assert _given_back(till, number, [1000]) == (200, {})
    code = till.store.stored_value.generate_unique_code("SC")
    quote = till.store.quotes(number, [1000], to_store_credit=True, store_credit_code=code)[0]
    hand = till.store.save_refund(
        "credit", number, "Alex", "Return", quote, to_store_credit=True, store_credit_code=code
    )
    assert hand.cash == 0
    assert hand.other[0].amount == 205


def test_converting_debit_preserves_cash_collected_after_coin_change(tmp_path: Path) -> None:
    till, _ = _make_till(tmp_path)
    number = _invoiced_sale(till, "jam", "jam")
    _pay_parts(till, InvoiceService(till, cash_step=1), number, (CASH, 204), ("Debit", 200))
    assert _given_back(till, number, [2000], cash=True) == (404, {})


@pytest.mark.parametrize("initial_cash", [100, 300])
def test_split_cash_conversions_include_previous_rounding(tmp_path: Path, initial_cash: int) -> None:
    till, _ = _make_till(tmp_path)
    number = _invoiced_sale(till, *["jam"] * 5)
    _pay_parts(till, InvoiceService(till, cash_step=5), number, (CASH, initial_cash), ("Debit", 1010 - initial_cash))
    assert _given_back(till, number, [1000], cash=True) == (200, {})
    assert _given_back(till, number, [4000], cash=True) == (810, {})
