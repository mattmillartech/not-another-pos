"""Per-line and whole-sale notes across domain, migrations, persistence, receipts, refunds, and touch UI."""

from __future__ import annotations

import secrets
from pathlib import Path

import pytest
from PySide6.QtGui import QGuiApplication
from ui_helpers import ScreenHarness

from napos import demo
from napos.data import database
from napos.data.database import MIGRATIONS, connect
from napos.data.store import Store
from napos.devices import escpos
from napos.domain.access import Person
from napos.domain.money import ONE
from napos.domain.receipt import ReceiptLine, format_receipt, format_receipt_lines
from napos.domain.sale import MAX_NOTE, Product, Sale
from napos.domain.shop import ShopProfile
from napos.services.access import hash_passcode
from napos.services.refunds import RefundDesk
from napos.services.till import Till
from napos.ui.controller import Controller, demo_till


def _open_store(tmp_path: Path) -> tuple[Path, bytes, Store]:
    path, key = tmp_path / "till.db", secrets.token_bytes(32)
    store = Store(connect(path, key))
    for product in demo.PRODUCTS:
        store.put_product(product)
    store.put_people([Person("Admin", admin=True, passcode=hash_passcode("1234")), Person("Alex")])
    return path, key, store


def test_migration_38_adds_note_columns_to_existing_database(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path, key = tmp_path / "till.db", secrets.token_bytes(32)
    prior = len(MIGRATIONS) - 1
    with monkeypatch.context() as old:
        old.setattr(database, "MIGRATIONS", MIGRATIONS[:prior])
        db = connect(path, key)
        db.execute(
            "INSERT INTO sale (id, checkout, at, clerk, total, rounding, discount, discount_label, cash_step)"
            " VALUES (1, 'chk-1', '2026-12-27T10:00:00+00:00', 'Alex', 650, 0, 0, '', 1)"
        )
        db.execute(
            "INSERT INTO sale_line (sale_id, position, product_key, name, price, unit, quantity, net,"
            " typed_weight, eligible, tax_points, tax, tax_included, discount, discount_kind,"
            " discount_value, discount_cents, discount_label, gross_weight, tare_weight, tare_source,"
            " category, supplier)"
            " VALUES (1, 0, 'bread', 'Bread loaf', 650, '', 1000, 650, 0, '', 0, 0, 0, 0, '', 0, 0, '',"
            " 0, 0, '', 'Bakery', '')"
        )
        db.execute(
            "INSERT INTO payment (sale_id, position, method, applied, received, vouchers, denomination,"
            " restricted, same_form, gives_change) VALUES (1, 0, 'Cash', 650, 650, 0, 0, 0, 0, 1)"
        )
        db.execute(
            "INSERT INTO parked_cart (id, checkout, at, clerk, note, resumed, discount_label,"
            " discount_points, discount_amount)"
            " VALUES (1, 'chk-parked-1', '2026-12-27T10:05:00+00:00', 'Alex', 'Blue jacket, forgot wallet',"
            " 0, '', 0, 0)"
        )
        db.execute(
            "INSERT INTO parked_line (parked_id, position, product_key, name, price, category, weighed,"
            " unit, eligible, tax, custom, quantity, typed_weight, tax_points, tax_included, discount_kind,"
            " discount_value, discount_label, tare_weight, tare_source, barcode, code, group_name, size_label,"
            " supplier)"
            " VALUES (1, 0, 'bread', 'Bread loaf', 650, 'Bakery', 0, '', '', '', 0, 1000, 0, 0, 0, '',"
            " 0, '', 0, '', '', '', '', '', '')"
        )
        db.close()

    upgraded = connect(path, key)
    try:
        assert upgraded.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)
        assert (tmp_path / f"till.db.before-{len(MIGRATIONS)}-from-{prior}").exists()
        for table in ("sale", "sale_line", "parked_line", "pending_checkout", "pending_line"):
            cols = {row[1] for row in upgraded.execute(f"PRAGMA table_info({table})").fetchall()}
            assert "note" in cols, f"missing note column on {table}"
        parked_cols = {row[1] for row in upgraded.execute("PRAGMA table_info(parked_cart)").fetchall()}
        assert "sale_note" in parked_cols, "missing sale_note column on parked_cart"
        store = Store(upgraded)
        saved = store.sale_receipt(1)
        assert saved.note == ""
        assert saved.lines[0].note == ""
        past = store.past_sale(1)
        assert past.note == ""
        assert past.notes == [""]
        # Pre-upgrade parked carts keep their private hold label in `note` and have an empty `sale_note`.
        parked = store.parked_carts()[0]
        assert parked.note == "Blue jacket, forgot wallet"
        assert parked.sale_note == ""
        assert parked.sale.note == ""
    finally:
        upgraded.close()


def test_sale_notes_validation_frozen_guard_and_non_merging_add() -> None:
    bread = Product("bread", "Bread loaf", 650, "Bakery")
    sale = Sale()
    sale.add(bread)
    sale.set_line_note(0, "  Slice   thick \n please ")
    assert sale.lines[0].note == "Slice thick please"

    # Scanning a second plain item does not inherit the existing line note.
    sale.add(bread)
    assert len(sale.lines) == 2
    assert sale.lines[0].quantity == ONE and sale.lines[0].note == "Slice thick please"
    assert sale.lines[1].quantity == ONE and sale.lines[1].note == ""

    # Scanning a third plain item merges with the plain line, leaving the noted line untouched.
    sale.add(bread)
    assert len(sale.lines) == 2
    assert sale.lines[0].quantity == ONE
    assert sale.lines[1].quantity == 2 * ONE

    # Whole-sale note normalization and 240-char cap.
    sale.set_note("  Gift   wrap, no price  ")
    assert sale.note == "Gift wrap, no price"
    sale.set_note("x" * MAX_NOTE)
    assert len(sale.note) == MAX_NOTE
    with pytest.raises(ValueError, match=str(MAX_NOTE)):
        sale.set_note("x" * (MAX_NOTE + 1))
    with pytest.raises(ValueError, match=str(MAX_NOTE)):
        sale.set_line_note(0, "y" * (MAX_NOTE + 1))

    # Clearing notes works.
    sale.set_line_note(0, "   ")
    sale.set_note("")
    assert sale.lines[0].note == ""
    assert sale.note == ""

    # Editing notes is rejected once payment has started (frozen).
    sale.pay_cash(500)
    assert sale.frozen
    with pytest.raises(ValueError, match="frozen"):
        sale.set_note("Too late")
    with pytest.raises(ValueError, match="frozen"):
        sale.set_line_note(0, "Too late")


def test_hold_resume_and_parked_note_handoff_survive_sale_completion(tmp_path: Path) -> None:
    _, _, store = _open_store(tmp_path)
    try:
        till = Till(store, saves=True)
        controller = Controller(till=till)
        controller.start("Alex")
        controller.tap("bread")
        controller.tap("cheese")
        for ch in "0.5":
            controller.key(ch)
        controller.acceptEntry()

        # Add line note on cheese and sale note, then hold.
        controller.editLineNote(1)
        for ch in "Slice thick":
            controller.nameKey(ch)
        controller.nameOk()
        controller.editSaleNote()
        for ch in "Gift wrap, no price":
            controller.nameKey(ch)
        controller.nameOk()

        controller.holdCart()
        assert len(till.parked) == 1
        parked = till.parked[0]
        assert parked.note == ""  # private hold label stays separate from the printed sale note
        assert parked.sale_note == "Gift wrap, no price"
        assert parked.lines[1].note == "Slice thick"

        # Edit the parked basket's private hold label on the Parked screen, then resume.
        controller.toggleParked()
        controller.editParkedNote(parked.id)
        controller.nameClear()
        for ch in "Blue jacket, returns at 3pm":
            controller.nameKey(ch)
        controller.nameOk()
        assert till.parked[0].note == "Blue jacket, returns at 3pm"
        assert till.parked[0].sale_note == "Gift wrap, no price"

        controller.resumeParked(parked.id)
        assert controller.sale.note == "Gift wrap, no price"
        assert controller.sale.lines[1].note == "Slice thick"
        assert controller.view["saleNote"] == "Gift wrap, no price"

        # Re-holding keeps the private hold label intact and persists any updated sale note separately.
        controller.holdCart()
        assert till.parked[0].note == "Blue jacket, returns at 3pm"
        assert till.parked[0].sale_note == "Gift wrap, no price"
        controller.resumeParked(parked.id)
        assert controller.sale.note == "Gift wrap, no price"

        # Complete the sale and verify saved sale, receipt reprint, and RefundDesk never leak the hold label.
        controller.go("pay")
        controller.quickCash(0)
        controller.acceptCash()
        assert controller.view["screen"] == "saved"
        receipt_num = int(controller.view["saved"]["receipt"])

        saved_receipt = till.sale_receipt(receipt_num)
        assert saved_receipt.note == "Gift wrap, no price"
        assert saved_receipt.lines[0].note == ""
        assert saved_receipt.lines[1].note == "Slice thick"

        reprint = controller._receipt_for_saved(saved_receipt)
        assert " Note: Slice thick" in reprint
        assert "Note: Gift wrap, no price" in reprint
        assert all("Blue jacket" not in line for line in reprint)
        assert reprint.index("Note: Gift wrap, no price") < next(
            i for i, line in enumerate(reprint) if line.startswith("Total  ")
        )

        desk = RefundDesk(till)
        desk.open(receipt_num)
        refund_view = desk.view()
        assert refund_view["saleNote"] == "Gift wrap, no price"
        assert refund_view["rows"][0]["note"] == ""
        assert refund_view["rows"][1]["note"] == "Slice thick"
    finally:
        store.db.close()


def test_removing_last_line_clears_sale_note_and_undo_restores_it() -> None:
    controller = Controller(till=demo_till())
    controller.start("Alex")
    controller.tap("bread")
    controller.editSaleNote()
    for ch in "Gift wrap":
        controller.nameKey(ch)
    controller.nameOk()
    assert controller.sale.note == "Gift wrap"

    # Removing the last line clears the sale note so it does not leak onto the next customer's sale.
    controller.remove(0)
    assert controller.view["count"] == 0
    assert controller.sale.note == ""
    assert controller.view["saleNote"] == ""

    # Undo restores both the removed line and the sale note.
    controller.undo()
    assert controller.view["count"] == 1
    assert controller.sale.note == "Gift wrap"
    assert controller.view["saleNote"] == "Gift wrap"

    # Removing again and ringing up a new customer starts with an empty sale note.
    controller.remove(0)
    controller.tap("coffee")
    assert controller.sale.note == ""
    assert controller.view["saleNote"] == ""


def test_pending_checkout_recovery_preserves_line_and_sale_notes(tmp_path: Path) -> None:
    path, key, store = _open_store(tmp_path)
    try:
        bread = store.products(["bread"])[0]
        sale = Sale()
        sale.add(bread, 2 * ONE)
        sale.set_line_note(0, "No bag")
        sale.set_note("Hold for pickup")
        sale.pay_cash(500)  # partial payment -> frozen
        store.save_pending("chk-pending-1", "Alex", sale)
    finally:
        store.db.close()

    # Reopen database as after a crash/restart.
    reopened = Store(connect(path, key))
    try:
        pending = reopened.pending_checkouts()
        assert len(pending) == 1
        restored_sale = pending[0].sale
        assert restored_sale.note == "Hold for pickup"
        assert restored_sale.lines[0].note == "No bag"

        # Finish paying and save.
        restored_sale.pay_cash(restored_sale.due)
        number = reopened.save_sale(pending[0].checkout, pending[0].clerk, restored_sale)
        saved = reopened.sale_receipt(number)
        assert saved.note == "Hold for pickup"
        assert saved.lines[0].note == "No bag"
    finally:
        reopened.db.close()


def test_receipt_formatting_with_line_and_sale_notes_and_dollar_signs() -> None:
    shop = ShopProfile(name="Corner Shop")
    receipt_lines = [
        ReceiptLine("Bread loaf", "", ONE, 0, 0, "", False, 650, note="Slice thick"),
        ReceiptLine("Coffee", "", ONE, 0, 0, "", False, 275, note="$5 mug deposit"),
    ]
    formatted_lines = format_receipt_lines(receipt_lines)
    assert formatted_lines == [
        "Bread loaf  \u00d7 1  $6.50",
        " Note: Slice thick",
        "Coffee  \u00d7 1  $2.75",
        " Note: $5 mug deposit",
    ]
    receipt = format_receipt(
        shop,
        number=42,
        clerk="Alex",
        when="2026-12-28 09:00",
        lines=formatted_lines,
        total=925,
        payments=(("Cash", 1000, ""),),
        change=75,
        sale_note="Gift wrap, $0 price tag",
    )
    assert receipt.index(" Note: Slice thick") == receipt.index("Bread loaf  \u00d7 1  $6.50") + 1
    assert receipt.index("Note: Gift wrap, $0 price tag") == receipt.index("Total  $9.25") - 1

    # Notes containing '$' must wrap normally in escpos.lay_out rather than right-aligning.
    assert escpos.lay_out(" Note: $5 mug deposit", 32) == [" Note: $5 mug deposit"]
    assert escpos.lay_out("Note: Gift wrap, $0 price tag", 32) == ["Note: Gift wrap, $0 price tag"]


def test_ui_line_and_sale_notes_flow_frozen_guard_and_displays(qt_app: QGuiApplication, qt_messages: list[str]) -> None:
    assert qt_app
    till = demo_till()
    till.set_custom_passcode(False)
    harness = ScreenHarness(till=till, messages=qt_messages, start_clerk="Alex")
    try:
        app = harness.app
        # On an empty basket, every cart footer button's disabled reason must fit without clipping.
        empty_reasons = [w for w in harness.words() if w.text == "Basket is empty" and w.at.left() >= 616]
        assert len(empty_reasons) >= 4
        assert all(not w.cut for w in empty_reasons), empty_reasons

        # Add piece, weighed, and custom items.
        app.tap("bread")
        app.tap("cheese")
        harness.press("0.5")
        app.acceptEntry()
        app.openCustomAmount()
        harness.press("4.50")
        app.acceptCustomAmount()
        assert app.view["count"] == 3

        # Edit line note on cheese (index 1) via NameScreen.
        app.editLineNote(1)
        assert app.view["naming"]["title"] == "Note for Cheese"
        assert not app.view["naming"]["admin"]
        for ch in "  Slice   thick  ":
            app.nameKey(ch)
        app.nameOk()
        assert not app.view["naming"]
        assert app.view["cart"][1]["note"] == "Slice thick"
        assert "Note: Slice thick" in app.view["cart"][1]["detail"]

        # Reject > 240 chars in NameScreen.
        app.editSaleNote()
        assert app._naming is not None
        app._naming.text = "a" * (MAX_NOTE + 1)
        app.nameOk()
        assert app.view["naming"]["message"] == f"Use {MAX_NOTE} characters or fewer."
        app.nameClear()
        for ch in "Gift wrap, no price":
            app.nameKey(ch)
        app.nameOk()
        assert not app.view["naming"]
        assert app.view["saleNote"] == "Gift wrap, no price"

        # Undo reverts the last note change.
        assert app.view["canUndo"]
        app.undo()
        assert app.view["saleNote"] == ""

        # Re-apply sale note, then take a partial payment -> frozen disables note editing.
        app.editSaleNote()
        for ch in "Gift wrap, no price":
            app.nameKey(ch)
        app.nameOk()
        assert app.view["saleNote"] == "Gift wrap, no price"

        app.go("pay")
        harness.press("5")
        app.acceptCash()
        assert app.view["frozen"]
        app.editLineNote(0)
        app.editSaleNote()
        assert not app.view["naming"]

        # Finish payment -> SavedScreen shows item and sale notes.
        app.quickCash(0)
        app.acceptCash()
        assert app.view["screen"] == "saved"
        assert app.view["saved"]["saleNote"] == "Gift wrap, no price"
        assert app.view["saved"]["items"][1]["note"] == "Slice thick"
        assert " Note: Slice thick" in app._last_receipt
        assert "Note: Gift wrap, no price" in app._last_receipt

        # Open past sale in Admin > Sales & refunds and verify notes are visible.
        receipt_num = int(app.view["saved"]["receipt"])
        app.newSale()
        harness.admin("refund")
        app.refundOpen(receipt_num)
        assert app.view["refund"]["saleNote"] == "Gift wrap, no price"
        assert app.view["refund"]["rows"][1]["note"] == "Slice thick"
        assert not qt_messages
    finally:
        harness.close()
