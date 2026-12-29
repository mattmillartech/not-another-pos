"""Customer directory: migration, persistence, Sell picker, invoices, Admin Customers, and Sales search."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from PySide6.QtCore import QRectF
from PySide6.QtGui import QGuiApplication
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest
from sqlcipher3 import dbapi2 as sqlcipher
from trial import open_past_setup
from ui_helpers import ScreenHarness, admin, assert_no_text_overlap, wait_out_shield

from napos.data.customers import CustomerStore
from napos.data.database import MIGRATIONS, connect
from napos.data.invoices import InvoiceStore
from napos.services.customers import CustomerService
from napos.ui.controller import Controller, demo_till
from napos.ui.state import Good


def _type_in_naming(app: Controller, text: str) -> None:
    app.nameClear()
    for ch in text:
        app.nameKey(ch)
    app.nameOk()


@pytest.fixture
def shop(app: QGuiApplication, qt_messages: list[str]) -> Iterator[ScreenHarness]:
    harness = ScreenHarness(Controller(demo_till()), messages=qt_messages)
    yield harness
    harness.close()


# ----- Migration #39 & invoice immutability -----


def test_migration_39_backfills_invoice_customers_and_keeps_invoice_triggers(tmp_path: Path) -> None:
    """Upgrading from schema v33 backfills customer directory and sale links without touching immutable invoices."""
    db_path = tmp_path / "upgrade.db"
    key = bytes(range(32))
    conn = sqlcipher.connect(str(db_path))
    conn.execute(f"PRAGMA key = \"x'{key.hex()}'\"")
    conn.execute("PRAGMA foreign_keys = ON")
    # Apply migrations 1..33 manually
    for version, sql in enumerate(MIGRATIONS[:33], start=1):
        conn.executescript(sql)
        conn.execute(f"PRAGMA user_version = {version}")
    # Insert two historical sales with invoices (differing only in case for the same customer)
    conn.execute(
        "INSERT INTO sale (id, checkout, at, clerk, total, rounding)"
        " VALUES (1, 'chk-1', '2026-01-01T10:00:00Z', 'Alex', 1000, 0)"
    )
    conn.execute("INSERT INTO invoice (sale_id, customer, note, amount) VALUES (1, 'Hannah Brooks', 'Order 1', 1000)")
    conn.execute(
        "INSERT INTO sale (id, checkout, at, clerk, total, rounding)"
        " VALUES (2, 'chk-2', '2026-01-02T10:00:00Z', 'Alex', 2000, 0)"
    )
    conn.execute("INSERT INTO invoice (sale_id, customer, note, amount) VALUES (2, 'hannah brooks', 'Order 2', 2000)")
    conn.commit()
    conn.close()

    # Open through connect() to run migration #39 on the encrypted SQLCipher DB
    upgraded = connect(db_path, key)
    try:
        assert upgraded.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)
        customers = upgraded.execute("SELECT id, name, active FROM customer").fetchall()
        assert len(customers) == 1
        cid, cname, active = customers[0]
        assert cname == "Hannah Brooks"
        assert active == 1

        sales = upgraded.execute("SELECT id, customer_id, customer_name FROM sale ORDER BY id").fetchall()
        assert sales == [(1, cid, "Hannah Brooks"), (2, cid, "hannah brooks")]

        # Historical invoice rows are untouched and immutability triggers still block UPDATE/DELETE/REPLACE
        invoices = upgraded.execute("SELECT sale_id, customer, customer_id FROM invoice ORDER BY sale_id").fetchall()
        assert invoices == [(1, "Hannah Brooks", None), (2, "hannah brooks", None)]

        with pytest.raises(sqlcipher.DatabaseError, match="never changed"):
            upgraded.execute("UPDATE invoice SET note = 'tampered' WHERE sale_id = 1")
        with pytest.raises(sqlcipher.DatabaseError, match="never deleted"):
            upgraded.execute("DELETE FROM invoice WHERE sale_id = 1")
    finally:
        upgraded.close()


# ----- Directory CRUD & validation -----


def test_customer_store_crud_search_and_uniqueness() -> None:
    cs = CustomerStore(demo_till().store)

    hannah = cs.create("Hannah Brooks", "0412 555 019", "hannah@example.com", "Prefers sourdough unsliced")
    marcus = cs.create("Marcus Chen", "0408 555 142", "marcus@example.com")

    # Case-insensitive uniqueness
    with pytest.raises(ValueError, match="already a customer"):
        cs.create("hannah brooks")

    # Search by name, phone, and email
    assert [c.id for c in cs.list_customers("hannah")] == [hannah.id]
    assert [c.id for c in cs.list_customers("555 142")] == [marcus.id]
    assert [c.id for c in cs.list_customers("hannah@example")] == [hannah.id]

    # Update fields and clear optional fields
    updated = cs.update(hannah.id, phone="", note="Call ahead")
    assert updated.phone == ""
    assert updated.note == "Call ahead"

    # Deactivate hides from active_only, still visible when active_only=False
    deactivated = cs.update(marcus.id, active=False)
    assert not deactivated.active
    assert [c.id for c in cs.list_customers("", active_only=True)] == [hannah.id]
    assert {c.id for c in cs.list_customers("", active_only=False)} == {hannah.id, marcus.id}

    # Reactivate
    reactivated = cs.update(marcus.id, active=True)
    assert reactivated.active
    assert len(cs.list_customers("", active_only=True)) == 2


# ----- Sell inline customer picker, quick-create, hold/resume -----


def test_sell_customer_picker_attach_change_clear_and_quick_create() -> None:
    app = Controller(demo_till())
    cs = CustomerService(app.till)
    hannah = cs.create("Hannah Brooks", "0412 555 019", "hannah@example.com")
    marcus = cs.create("Marcus Chen", "0408 555 142")
    inactive = cs.create("Old Account")
    cs.set_active(inactive.id, False)

    app.start("Alex")
    app.tap("coffee")

    # Open inline picker (tap 1) -> only active customers listed, names only (no phone/email exposed at till)
    app.openSellCustomer()
    sc = app.view["sellCustomer"]
    assert sc["open"]
    assert [r["name"] for r in sc["rows"]] == ["Hannah Brooks", "Marcus Chen"]
    for row in sc["rows"]:
        assert "detail" not in row
        assert "0412 555 019" not in str(row)
        assert "hannah@example.com" not in str(row)
        assert "0408 555 142" not in str(row)

    # Pick customer (tap 2) -> attached and picker closes
    app.sellCustomerPick(hannah.id)
    assert not app.view["sellCustomer"]["open"]
    assert app.view["customerId"] == hannah.id
    assert app.view["customerName"] == "Hannah Brooks"
    assert app.view["count"] == 1  # basket preserved

    # Search by phone in Sell picker
    app.openSellCustomer()
    app.sellCustomerSearch()
    _type_in_naming(app, "555 142")
    assert [r["name"] for r in app.view["sellCustomer"]["rows"]] == ["Marcus Chen"]
    app.sellCustomerPick(marcus.id)
    assert app.view["customerName"] == "Marcus Chen"

    # Clear customer
    app.openSellCustomer()
    app.sellCustomerClear()
    assert app.view["customerId"] == 0
    assert app.view["customerName"] == ""

    # Quick-create without leaving checkout
    app.openSellCustomer()
    app.sellCustomerStartNew()
    assert app.view["sellCustomer"]["creating"]
    app.sellCustomerNewField("name")
    _type_in_naming(app, "Priya Nair")
    app.sellCustomerNewField("phone")
    _type_in_naming(app, "0421 555 883")
    app.sellCustomerNewField("email")
    _type_in_naming(app, "priya@example.com")
    app.sellCustomerNewField("note")
    _type_in_naming(app, "Regular")
    app.sellCustomerSaveNew()

    assert not app.view["sellCustomer"]["open"]
    assert app.view["customerName"] == "Priya Nair"
    assert app.view["count"] == 1  # basket untouched
    saved_priya = cs.get(app.view["customerId"])
    assert saved_priya is not None
    assert saved_priya.phone == "0421 555 883"
    assert saved_priya.email.lower() == "priya@example.com"
    assert saved_priya.note == "Regular"


def test_customer_preserved_across_hold_and_resume() -> None:
    app = Controller(demo_till())
    hannah = CustomerService(app.till).create("Hannah Brooks", "0412 555 019")

    app.start("Alex")
    app.tap("coffee")
    app.openSellCustomer()
    app.sellCustomerPick(hannah.id)
    assert app.view["customerName"] == "Hannah Brooks"

    # Hold basket -> new empty basket has no customer
    app.holdCart()
    assert app.view["customerName"] == ""
    assert app.view["customerId"] == 0

    # Parked list shows customer name in metadata
    app.toggleParked()
    parked = app.view["parked"]
    assert len(parked) == 1
    assert "Hannah Brooks" in parked[0]["meta"]

    # Resume -> customer restored
    app.resumeParked(parked[0]["id"])
    assert app.view["customerId"] == hannah.id
    assert app.view["customerName"] == "Hannah Brooks"


def test_customer_preserved_across_unfinished_checkout_restart(tmp_path: Path) -> None:
    till1, _ = open_past_setup(tmp_path / "till")
    hannah = CustomerService(till1).create("Hannah Brooks", "0412 555 019")
    app1 = Controller(till1)
    app1.start("Alex")
    app1.tap("coffee")
    app1.tap("coffee")
    app1.openSellCustomer()
    app1.sellCustomerPick(hannah.id)
    app1.go("pay")
    assert app1.view["pay"]["customerName"] == "Hannah Brooks"
    # Take a partial cash payment ($1.00) so the checkout is persisted as pending
    app1.key("1")
    app1.acceptCash()
    assert app1.sale.frozen
    assert not app1.sale.complete
    app1.close()
    till1.close()

    # Restart till from same directory
    till2, _ = open_past_setup(tmp_path / "till")
    try:
        assert till2.pending is not None
        assert till2.pending.sale.customer_id == hannah.id
        assert till2.pending.sale.customer_name == "Hannah Brooks"
        assert not till2.pending.sale.mismatch

        app2 = Controller(till2)
        app2.start("Alex")
        assert app2.view["screen"] == "pay"
        assert app2.sale.customer_id == hannah.id
        assert app2.sale.customer_name == "Hannah Brooks"
        assert not app2.sale.mismatch

        # Finish remaining payment
        app2.quickCash(0)
        app2.acceptCash()
        assert app2.view["screen"] == "saved"
        assert app2.view["saved"]["customer"] == "Hannah Brooks"
        receipt_num = int(app2.view["saved"]["receipt"])
        saved_receipt = till2.sale_receipt(receipt_num)
        assert saved_receipt.customer_name == "Hannah Brooks"
        app2.close()
    finally:
        till2.close()


# ----- Invoice flow integration -----


def test_invoice_prefills_attached_customer_and_lists_directory_customers() -> None:
    app = Controller(demo_till())
    cs = CustomerService(app.till)
    hannah = cs.create("Hannah Brooks", "0412 555 019")
    cs.create("Marcus Chen", "0408 555 142")
    inactive = cs.create("Inactive Corp")
    cs.set_active(inactive.id, False)

    app.start("Alex")
    app.tap("coffee")
    app.openSellCustomer()
    app.sellCustomerPick(hannah.id)
    app.go("pay")
    app.payInvoice()

    inv = app.view["pay"]["invoice"]
    # Attached customer pre-filled automatically
    assert inv["customer"] == "Hannah Brooks"
    # Active directory customers listed even though none have prior invoices
    names = [row["name"] for row in inv["saved"]]
    assert "Hannah Brooks" in names
    assert "Marcus Chen" in names
    assert "Inactive Corp" not in names

    # Accept invoice -> linked to canonical customer
    app.acceptInvoice()
    assert app.view["screen"] == "saved"
    receipt_num = int(app.view["saved"]["receipt"])
    history = cs.history(hannah.id, limit=10)
    assert len(history) == 1
    assert history[0].sale_id == receipt_num
    assert history[0].invoice_state == "Unpaid"


def test_typing_new_invoice_customer_adds_to_directory() -> None:
    app = Controller(demo_till())
    app.start("Alex")
    app.tap("coffee")
    app.go("pay")
    app.payInvoice()
    app.invoiceTypeCustomer()
    _type_in_naming(app, "Cafe Local")
    app.acceptInvoice()
    assert app.view["screen"] == "saved"

    found = CustomerStore(app.till.store).find_by_name("Cafe Local")
    assert found is not None
    assert found.name == "Cafe Local"
    assert "Cafe Local" in InvoiceStore(app.till.store).customers()


# ----- Admin Customers screen, history jump to RefundScreen, and Sales search -----


def test_admin_customers_screen_ui_and_jump_to_refund_receipt(shop: ScreenHarness) -> None:
    app = shop.app
    cs = CustomerService(app.till)
    hannah = cs.create("Hannah Brooks", "0412 555 019", "hannah@example.com", "Prefers sourdough")

    # Complete a sale for Hannah
    app.start("Alex")
    app.tap("coffee")
    app.openSellCustomer()
    app.sellCustomerPick(hannah.id)
    app.go("pay")
    app.quickCash(0)
    app.acceptCash()
    sale_number = int(app.view["saved"]["receipt"])
    app.newSale()

    # Open Admin -> Customers
    admin(app, "customers")
    wait_out_shield(shop.view)
    assert app.view["screen"] == "customers"
    cview = app.view["customers"]
    assert len(cview["rows"]) == 1
    assert cview["one"]["name"] == "Hannah Brooks"
    assert cview["one"]["phone"] == "0412 555 019"
    assert cview["one"]["email"] == "hannah@example.com"
    assert cview["one"]["note"] == "Prefers sourdough"
    assert "1 sale" in cview["one"]["summary"]
    assert len(cview["one"]["history"]) == 1
    assert cview["one"]["history"][0]["saleId"] == sale_number

    # Jump from purchase history directly to receipt in RefundScreen
    app.customerOpenSale(sale_number)
    assert app.view["screen"] == "refund"
    assert app.view["refund"]["mode"] == "sale"
    assert app.view["refund"]["sale"] == sale_number
    assert app.view["refund"]["fromCustomers"] is True

    # Back from RefundScreen returns to Customers
    app.refundBack()
    assert app.view["screen"] == "customers"


def test_sales_search_by_customer_and_historical_name_snapshot() -> None:
    app = Controller(demo_till())
    cs = CustomerService(app.till)
    hannah = cs.create("Hannah Brooks", "0412 555 019", "hannah@example.com")

    # Complete a sale for Hannah
    app.start("Alex")
    app.tap("coffee")
    app.openSellCustomer()
    app.sellCustomerPick(hannah.id)
    app.go("pay")
    app.quickCash(0)
    app.acceptCash()
    sale_number = int(app.view["saved"]["receipt"])
    app.newSale()

    # Rename and deactivate Hannah
    cs.rename(hannah.id, "Hannah Mercer")
    cs.set_active(hannah.id, False)

    # Saved receipt preserves historical snapshot name
    saved = app.till.sale_receipt(sale_number)
    assert saved.customer_name == "Hannah Brooks"
    reprint_lines = app._receipt_for_saved(saved)
    assert any("Customer: Hannah Brooks" in line for line in reprint_lines)

    # Admin Sales search matches old snapshot, new name, phone, and email
    admin(app, "refund")
    for term in ("Hannah Brooks", "Hannah Mercer", "0412 555 019", "hannah@example.com"):
        app._desk.set_query(term)
        sales = app.view["refund"]["sales"]
        assert [s["number"] for s in sales] == [sale_number], f"Expected sale {sale_number} for query {term!r}"


def test_customer_summary_counts_invoices_and_refunds() -> None:
    app = Controller(demo_till())
    cs = CustomerService(app.till)
    hannah = cs.create("Hannah Brooks")

    # Sale 1: cash sale, then refunded
    app.start("Alex")
    app.tap("coffee")
    app.openSellCustomer()
    app.sellCustomerPick(hannah.id)
    app.go("pay")
    app.quickCash(0)
    app.acceptCash()
    sale1 = int(app.view["saved"]["receipt"])
    app.newSale()

    # Sale 2: unpaid invoice
    app.tap("coffee")
    app.openSellCustomer()
    app.sellCustomerPick(hannah.id)
    app.go("pay")
    app.payInvoice()
    app.acceptInvoice()
    app.newSale()

    # Record a refund on sale 1 via Admin Sales & refunds
    sale1_total = app.till.sale_receipt(sale1).total
    admin(app, "refund")
    app.refundOpen(sale1)
    app.refundAll(True)
    app.refundReason("Damaged")
    app.refundReview()
    app.refundConfirm()

    summary = cs.summary(hannah.id)
    assert summary.sale_count == 2
    assert summary.unpaid_invoices == 1
    assert summary.refund_count == 1
    assert summary.lifetime_spend == sale1_total  # sale 1 refunded, sale 2 remains


# ----- Follow-up review regressions -----


def test_attached_customer_reset_by_clear_and_removing_last_line() -> None:
    app = Controller(demo_till())
    hannah = CustomerService(app.till).create("Hannah Brooks")

    app.start("Alex")
    app.tap("coffee")
    app.openSellCustomer()
    app.sellCustomerPick(hannah.id)
    assert app.view["customerName"] == "Hannah Brooks"

    # Removing the last line clears the attached customer
    app.remove(0)
    assert app.view["count"] == 0
    assert app.view["customerId"] == 0
    assert app.view["customerName"] == ""

    # Undo restores the line and its attached customer
    app.undo()
    assert app.view["count"] == 1
    assert app.view["customerId"] == hannah.id
    assert app.view["customerName"] == "Hannah Brooks"

    # Clearing the basket (two taps: confirm then clear) clears the attached customer
    app.clear()
    app.clear()
    assert app.view["count"] == 0
    assert app.view["customerId"] == 0
    assert app.view["customerName"] == ""

    # Next sale does not carry over Hannah's name
    app.tap("coffee")
    app.go("pay")
    app.quickCash(0)
    app.acceptCash()
    receipt_num = int(app.view["saved"]["receipt"])
    assert app.view["saved"]["customer"] == ""
    assert app.till.sale_receipt(receipt_num).customer_name == ""


def test_accept_invoice_catches_sqlcipher_error(monkeypatch: pytest.MonkeyPatch) -> None:
    app = Controller(demo_till())
    app.start("Alex")
    app.tap("coffee")
    app.go("pay")
    app.payInvoice()
    app.invoiceTypeCustomer()
    _type_in_naming(app, "Cafe Local")

    def boom(self: CustomerStore, name: str) -> object:
        raise sqlcipher.OperationalError("database is locked")

    monkeypatch.setattr(CustomerStore, "ensure", boom)
    app.acceptInvoice()
    assert app.view["screen"] == "pay"
    assert "Invoice not recorded" in app.view["message"]


def test_duplicate_customer_name_not_logged_with_pii(caplog: pytest.LogCaptureFixture) -> None:
    cs = CustomerService(demo_till())
    cs.create("Secret Person")
    other = cs.create("Another Person")

    with caplog.at_level("WARNING"):
        with pytest.raises(ValueError, match="already a customer"):
            cs.create("secret person")
        with pytest.raises(ValueError, match="already a customer"):
            cs.rename(other.id, "SECRET PERSON")

    assert "Secret Person" not in caplog.text
    assert "secret person" not in caplog.text.lower()


def test_sell_customer_panel_closes_other_sell_panels_and_vice_versa() -> None:
    app = Controller(demo_till())
    app.start("Alex")
    app.tap("coffee")

    # Opening Sell customer closes discount, custom amount, parked, and size picker
    app.openDiscount()
    assert app.view["discount"]["mode"]
    app.openSellCustomer()
    assert app.view["sellCustomer"]["open"]
    assert not app.view["discount"].get("mode")

    # Opening discount closes Sell customer
    app.openDiscount()
    assert app.view["discount"]["mode"]
    assert not app.view["sellCustomer"]["open"]

    # Opening custom amount closes Sell customer
    app.till.set_custom_passcode(False)
    app.openSellCustomer()
    assert app.view["sellCustomer"]["open"]
    app.openCustomAmount()
    assert app.view["custom"]["open"]
    assert not app.view["sellCustomer"]["open"]

    # Opening parked closes Sell customer
    app.openSellCustomer()
    assert app.view["sellCustomer"]["open"]
    app.toggleParked()
    assert app.view["parkedOpen"]
    assert not app.view["sellCustomer"]["open"]


def test_a_part_paid_invoice_is_one_purchase_and_still_owed() -> None:
    till = demo_till()
    app = Controller(till)
    service = CustomerService(till)
    hannah = service.create("Hannah Brooks")
    app.start("Alex")
    app.tap("coffee")
    app.openSellCustomer()
    app.sellCustomerPick(hannah.id)
    app.go("pay")
    app.payInvoice()
    app.acceptInvoice()
    number = int(app.view["saved"]["receipt"])
    book = InvoiceStore(till.store)
    for request in ("first", "second"):
        owed = book.invoice(number).owed
        assert book.mark_paid(request, number, "Debit", owed, 100, "", "Alex", "Admin", amount=100)

    store = CustomerStore(till.store)
    assert [(p.sale_id, p.invoice_state) for p in store.history(hannah.id, 10)] == [(number, "Part paid")]
    assert store.summary(hannah.id).unpaid_invoices == 1
    owed = book.invoice(number).owed
    assert book.mark_paid("rest", number, "Debit", owed, owed, "", "Alex", "Admin")
    assert [p.invoice_state for p in store.history(hannah.id, 10)] == ["Paid"]
    assert store.summary(hannah.id).unpaid_invoices == 0


def test_customers_screen_status_pill_empty_state_footer_and_multiline_message(shop: ScreenHarness) -> None:
    app = shop.app
    root = shop.view.rootObject()
    assert root is not None

    # Open Admin -> Customers with no customers yet -> empty state shown, New customer anchored at (520, 704)
    admin(app, "customers")
    wait_out_shield(shop.view)
    QTest.qWait(50)

    empty_state = root.findChild(QQuickItem, "customerEmptyState")
    new_btn = root.findChild(QQuickItem, "customerNewBtn")
    toggle_btn = root.findChild(QQuickItem, "customerToggleActiveBtn")
    pager = root.findChild(QQuickItem, "customersPager")
    assert empty_state is not None
    assert new_btn is not None
    assert toggle_btn is not None
    assert pager is not None

    assert root.findChild(QQuickItem, "customerActiveStatusBtn") is None
    assert empty_state.isVisible()
    assert not toggle_btn.isVisible()
    shop.read("Select a customer")

    new_rect_empty = new_btn.mapRectToScene(QRectF(0, 0, new_btn.width(), new_btn.height()))
    pager_rect = pager.mapRectToScene(QRectF(0, 0, pager.width(), pager.height()))
    assert new_rect_empty.x() == 520
    assert new_rect_empty.y() == 704
    assert new_rect_empty.height() == 56
    assert pager_rect.y() == 704
    assert pager_rect.height() == 56
    assert_no_text_overlap(shop.view)

    # Create a customer with 5 sales so purchase history paginates (historyPages > 1)
    cs = CustomerService(app.till)
    hannah = cs.create("Hannah Brooks", "0412 555 019", "hannah@example.com", "Prefers sourdough unsliced")
    app.go("sell")
    app.start("Alex")
    for _ in range(5):
        app.tap("coffee")
        app.openSellCustomer()
        app.sellCustomerPick(hannah.id)
        app.go("pay")
        app.quickCash(0)
        app.acceptCash()
        app.newSale()

    admin(app, "customers")
    wait_out_shield(shop.view)
    QTest.qWait(50)

    # Refresh references after screen reload
    empty_state = root.findChild(QQuickItem, "customerEmptyState")
    pill = root.findChild(QQuickItem, "customerStatusPill")
    pill_label = root.findChild(QQuickItem, "customerStatusLabel")
    new_btn = root.findChild(QQuickItem, "customerNewBtn")
    toggle_btn = root.findChild(QQuickItem, "customerToggleActiveBtn")
    pager = root.findChild(QQuickItem, "customersPager")
    history_pager = root.findChild(QQuickItem, "customerHistoryPager")
    message = root.findChild(QQuickItem, "customersMessage")
    assert empty_state is not None
    assert pill is not None
    assert pill_label is not None
    assert new_btn is not None
    assert toggle_btn is not None
    assert pager is not None
    assert history_pager is not None
    assert message is not None

    assert not empty_state.isVisible()
    assert pill.isVisible()
    assert pill_label.property("text") == "Active"
    assert toggle_btn.isVisible()
    assert toggle_btn.property("text") == "Deactivate"

    # Status pill is read-only: tapping it does not toggle active state
    pill_center = pill.mapRectToScene(QRectF(0, 0, pill.width(), pill.height())).center().toPoint()
    shop.tap_at(pill_center.x(), pill_center.y())
    assert app.view["customers"]["one"]["active"] is True
    assert pill_label.property("text") == "Active"

    # Footer controls align flush with left Pager at y: 704, height: 56, width: 244 each with 8px gap
    new_rect = new_btn.mapRectToScene(QRectF(0, 0, new_btn.width(), new_btn.height()))
    toggle_rect = toggle_btn.mapRectToScene(QRectF(0, 0, toggle_btn.width(), toggle_btn.height()))
    pager_rect = pager.mapRectToScene(QRectF(0, 0, pager.width(), pager.height()))
    assert new_rect.x() == 520
    assert new_rect.y() == 704
    assert new_rect.width() == 244
    assert new_rect.height() == 56
    assert toggle_rect.x() == 772
    assert toggle_rect.y() == 704
    assert toggle_rect.width() == 244
    assert toggle_rect.height() == 56
    assert pager_rect.y() == 704
    assert pager_rect.height() == 56

    # Multi-line Message wraps cleanly above footer without overlapping history Pager
    assert history_pager.isVisible()
    assert int(message.property("maximumLineCount")) > 1
    app._emit(Good("Customer profile updated. Future receipts and invoices will use the new contact details."))
    QTest.qWait(50)
    assert int(message.property("lineCount")) >= 2
    history_pager_rect = history_pager.mapRectToScene(QRectF(0, 0, history_pager.width(), history_pager.height()))
    message_rect = message.mapRectToScene(QRectF(0, 0, message.width(), message.height()))
    assert history_pager_rect.bottom() <= message_rect.top()
    assert message_rect.bottom() <= new_rect.top()
    assert_no_text_overlap(shop.view)

    # Toggling via customerToggleActiveBtn switches status pill to Inactive and back to Active
    toggle_center = toggle_rect.center().toPoint()
    shop.tap_at(toggle_center.x(), toggle_center.y())
    QTest.qWait(50)
    assert app.view["customers"]["one"]["active"] is False
    assert pill_label.property("text") == "Inactive"
    assert toggle_btn.property("text") == "Reactivate"

    shop.tap_at(toggle_center.x(), toggle_center.y())
    QTest.qWait(50)
    assert app.view["customers"]["one"]["active"] is True
    assert pill_label.property("text") == "Active"
    assert toggle_btn.property("text") == "Deactivate"
