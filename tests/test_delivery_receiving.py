"""Multi-item supplier delivery receiving with atomic unit-cost updates and payout handoff."""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import replace
from datetime import date

import pytest
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest
from sqlcipher3 import dbapi2 as sqlcipher
from ui_helpers import ScreenHarness

from napos.data.payouts import PayoutStore
from napos.domain.money import ONE, money
from napos.domain.payouts import Payee, PayeeKind
from napos.domain.sale import DeliveryLine, Product, Sale
from napos.services.payouts import STOCK_ROWS, PayoutDesk, PayoutService
from napos.services.till import SaveFailed, Till
from napos.ui.controller import demo_till


def _setup_catalog(till: Till) -> None:
    """Seed counted products across piece, decimal, and weighed rules for two suppliers."""
    products = [
        Product(
            "apples",
            "Organic Honeycrisp Apples",
            450,
            "Produce",
            weighed=True,
            unit="kg",
            stock=3 * ONE,
            supplier="Orchard Valley Farms",
            low_stock_threshold=5 * ONE,
            cost=280,
        ),
        Product(
            "loaf",
            "Sourdough Country Loaf",
            600,
            "Bakery",
            stock=0,
            supplier="Orchard Valley Farms",
            low_stock_threshold=4 * ONE,
            cost=340,
        ),
        Product(
            "butter",
            "Salted Farm Butter 250g",
            650,
            "Dairy",
            stock=2 * ONE,
            supplier="Orchard Valley Farms",
            low_stock_threshold=5 * ONE,
            cost=415,
        ),
        Product(
            "ribbon",
            "Linen Ribbon (m)",
            250,
            "Crafts",
            stock=4 * ONE,
            supplier="Orchard Valley Farms",
            low_stock_threshold=5 * ONE,
            cost=120,
            decimals=True,
        ),
        Product(
            "eggs",
            "Free-Range Brown Eggs (12pk)",
            750,
            "Dairy",
            stock=18 * ONE,
            supplier="Orchard Valley Farms",
            low_stock_threshold=6 * ONE,
            cost=460,
        ),
        Product(
            "coffee_beans",
            "Roastery Beans 500g",
            1400,
            "Pantry",
            stock=10 * ONE,
            supplier="Hilltop Roasters",
            low_stock_threshold=3 * ONE,
            cost=850,
        ),
        Product(
            "uncounted_bag",
            "Paper Bag",
            10,
            "Supplies",
            stock=None,
            supplier="Orchard Valley Farms",
            cost=5,
        ),
    ]
    for product in products:
        till.put_product(product)


@pytest.fixture
def shop(qt_app: QGuiApplication, qt_messages: list[str]) -> Iterator[ScreenHarness]:
    assert qt_app
    harness = ScreenHarness(messages=qt_messages, start_clerk="Alex")
    _setup_catalog(harness.app.till)
    yield harness
    harness.close()
    assert not [message for message in qt_messages if ".qml" in message]


# ----- Backend atomicity, unit-cost updates, historical cost preservation, and payout receipts -----


def test_receive_batch_commits_movements_and_cost_updates_atomically() -> None:
    till = demo_till()
    _setup_catalog(till)

    # Record a historical sale BEFORE the delivery changes product.cost
    sale = Sale(tax=till.tax)
    sale.add(till.products["apples"], 2 * ONE)
    sale.pay_cash(sale.total)
    saved_number = till.store.save_sale("hist-1", "Alex", sale)
    old_sale_cost = till.store.db.execute(
        "SELECT cost FROM sale_line WHERE sale_id = ? AND product_key = ?",
        (saved_number, "apples"),
    ).fetchone()[0]
    assert old_sale_cost == 280

    # Receive a multi-item batch updating two unit costs (including $0.00 cost) and leaving one unchanged
    movement_ids = till.receive_batch(
        [
            DeliveryLine("apples", 15 * ONE, cost=295),
            DeliveryLine("loaf", 12 * ONE, cost=None),
            DeliveryLine("butter", 18 * ONE, cost=425),
            DeliveryLine("ribbon", 2500, cost=0),  # 2.50 decimal pieces, $0.00 unit cost
        ],
        supplier="Orchard Valley Farms",
    )

    assert len(movement_ids) == 4
    assert till.products["apples"].stock == (3 - 2 + 15) * ONE
    assert till.products["apples"].cost == 295
    assert till.products["loaf"].stock == 12 * ONE
    assert till.products["loaf"].cost == 340
    assert till.products["butter"].stock == 20 * ONE
    assert till.products["butter"].cost == 425
    assert till.products["ribbon"].stock == 6500
    assert till.products["ribbon"].cost == 0

    # Historical sale line unit cost must be completely unchanged
    after_sale_cost = till.store.db.execute(
        "SELECT cost FROM sale_line WHERE sale_id = ? AND product_key = ?",
        (saved_number, "apples"),
    ).fetchone()[0]
    assert after_sale_cost == 280

    # Every movement appears immediately in PayoutStore.unpaid_receipts with supplier note
    payout_store = PayoutStore(till.store)
    unpaid = payout_store.unpaid_receipts()
    unpaid_by_id = {r.id: r for r in unpaid}
    for mid in movement_ids:
        assert mid in unpaid_by_id
        assert unpaid_by_id[mid].note == "Orchard Valley Farms"


@pytest.mark.parametrize(
    "bad_line",
    [
        DeliveryLine("loaf", 0, cost=350),  # zero quantity
        DeliveryLine("loaf", -ONE, cost=350),  # negative quantity
        DeliveryLine("uncounted_bag", 5 * ONE, cost=10),  # uncounted product
        DeliveryLine("missing_key", 5 * ONE, cost=100),  # unknown product
        DeliveryLine("loaf", 1500, cost=350),  # fractional piece on whole-number product
        DeliveryLine("ribbon", 1235, cost=125),  # 3 decimals on 2-decimal piece product
        DeliveryLine("loaf", 5 * ONE, cost=-1),  # negative cost
    ],
)
def test_receive_batch_rolls_back_all_writes_on_any_invalid_line(bad_line: DeliveryLine) -> None:
    till = demo_till()
    _setup_catalog(till)
    before_stock = till.products["apples"].stock
    before_cost = till.products["apples"].cost
    before_count = till.store.db.execute("SELECT count(*) FROM stock_movement").fetchone()[0]
    before_audit = till.store.db.execute("SELECT count(*) FROM catalog_audit").fetchone()[0]

    with pytest.raises(SaveFailed):
        till.receive_batch(
            [
                DeliveryLine("apples", 10 * ONE, cost=310),  # valid first line
                bad_line,  # invalid second line
            ],
            supplier="Orchard Valley Farms",
            actor="Alex",
        )

    # Zero movements, zero cost changes, and zero audit rows committed
    after_count = till.store.db.execute("SELECT count(*) FROM stock_movement").fetchone()[0]
    after_audit = till.store.db.execute("SELECT count(*) FROM catalog_audit").fetchone()[0]
    assert after_count == before_count
    assert after_audit == before_audit
    reloaded = {p.key: p for p in till.store.products()}
    assert reloaded["apples"].stock == before_stock
    assert reloaded["apples"].cost == before_cost


def test_receive_batch_records_catalog_audit_only_when_cost_changes() -> None:
    till = demo_till()
    _setup_catalog(till)

    # Receive batch with an actor: two cost changes (including to $0.00), one None, one unchanged cost
    till.receive_batch(
        [
            DeliveryLine("apples", 5 * ONE, cost=295),  # 280 -> 295 (audited)
            DeliveryLine("loaf", 4 * ONE, cost=None),  # unchanged (not audited)
            DeliveryLine("butter", 3 * ONE, cost=415),  # same as existing 415 (not audited)
            DeliveryLine("ribbon", 2 * ONE, cost=0),  # 120 -> 0 (audited)
        ],
        supplier="Orchard Valley Farms",
        actor="Alex",
    )

    rows = till.store.db.execute(
        "SELECT actor, product_key, kind, decision, before, after FROM catalog_audit ORDER BY id"
    ).fetchall()
    assert len(rows) == 2

    actor_0, key_0, kind_0, decision_0, before_0, after_0 = rows[0]
    assert (actor_0, key_0, kind_0, decision_0) == ("Alex", "apples", "manual price", "approved")
    assert json.loads(before_0)["cost_cents"] == 280
    assert json.loads(after_0)["cost_cents"] == 295

    actor_1, key_1, kind_1, decision_1, before_1, after_1 = rows[1]
    assert (actor_1, key_1, kind_1, decision_1) == ("Alex", "ribbon", "manual price", "approved")
    assert json.loads(before_1)["cost_cents"] == 120
    assert json.loads(after_1)["cost_cents"] == 0

    # Without an actor, no audit row is written even when cost changes
    till.receive_batch([DeliveryLine("loaf", 2 * ONE, cost=360)], supplier="Orchard Valley Farms")
    assert till.store.db.execute("SELECT count(*) FROM catalog_audit").fetchone()[0] == 2


def test_receive_batch_rejects_empty_batch() -> None:
    till = demo_till()
    _setup_catalog(till)
    with pytest.raises(ValueError, match="no items"):
        till.receive_batch([], supplier="Orchard Valley Farms")


# ----- End-to-end QML UI flow: Receive delivery, filters, keypad, confirmation, payout handoff -----


def test_receive_delivery_multi_item_batch_and_payout_handoff(shop: ScreenHarness) -> None:
    app = shop.app
    # Add a supplier payee matching "Orchard Valley Farms" so payout handoff preselects it
    service = PayoutService(app.till, app.till.cash_step)
    supplier_kind_id = service.put_kind(PayeeKind(0, "Suppliers", brings_stock=True))
    supplier_payee_id = service.put_payee(Payee(0, supplier_kind_id, "Orchard Valley Farms"))
    app._payouts_ctrl.start(app.till.cash_step)

    shop.admin("admin")
    app.pick("apples")
    # Single-product Receive stock remains available
    shop.read("Receive stock")
    shop.read("Receive delivery")

    # Open Receive delivery mode
    shop.tap("Receive delivery")
    assert app.admin["delivery"]["open"] is True
    shop.read("All suppliers")
    shop.read("Delivery batch")

    # Pick supplier using existing ChoicePicker
    shop.tap("All suppliers")
    assert app.admin["activePanel"] == "picker"
    shop.tap("Orchard Valley Farms")
    assert app.admin["delivery"]["supplier"] == "Orchard Valley Farms"
    # Hilltop Roasters product is filtered out; uncounted_bag is excluded
    listed_keys = {p["key"] for p in app.admin["delivery"]["products"]}
    assert "coffee_beans" not in listed_keys
    assert "uncounted_bag" not in listed_keys
    assert {"apples", "loaf", "butter", "ribbon", "eggs"} == listed_keys

    # Toggle Low stock filter: only 4 low-stock items for Orchard Valley Farms remain
    shop.tap("Low stock (4)")
    assert app.admin["delivery"]["lowStock"] is True
    low_keys = {p["key"] for p in app.admin["delivery"]["products"]}
    assert low_keys == {"apples", "loaf", "butter", "ribbon"}

    # Add apples: 15 kg, update unit cost to $2.95
    app.editDeliveryQty("apples")
    shop.press("15")
    shop.tap("Add to batch")
    app.editDeliveryCost("apples")
    shop.press("2.95")
    shop.tap("Save cost")

    # Add loaf: 12 pieces (whole numbers only; decimal key ignored), keep cost $3.40
    app.editDeliveryQty("loaf")
    shop.press("12.5")  # '.' ignored for whole-number product -> "125", let's clear and enter 12
    app.cancelDeliveryEntry()
    app.editDeliveryQty("loaf")
    assert app.admin["delivery"]["editing"]["allowDecimal"] is False
    shop.press("12")
    shop.tap("Add to batch")

    # Add butter: 18 pieces, update unit cost to $4.25
    app.editDeliveryQty("butter")
    shop.press("18")
    shop.tap("Add to batch")
    app.editDeliveryCost("butter")
    shop.press("4.25")
    shop.tap("Save cost")

    # Add ribbon: 2.5 decimal pieces (4th item -> exercises batch paging across 2 pages!)
    app.editDeliveryQty("ribbon")
    assert app.admin["delivery"]["editing"]["allowDecimal"] is True
    shop.press("2.5")
    shop.tap("Add to batch")

    d = app.admin["delivery"]
    assert d["lineCount"] == 4
    assert d["costUpdates"] == 2
    assert d["batchPages"] == 2
    assert d["batchPage"] == 1  # jumped to page showing newly added 4th item
    # Total = 15*295 + 12*340 + 18*425 + 2.5*120 = 4425 + 4080 + 7650 + 300 = 16455 ($164.55)
    assert d["total"] == money(16455)

    # Page back to page 0 of batch and verify layout fits cleanly
    app.turnDeliveryBatch(-1)
    assert app.admin["delivery"]["batchPage"] == 0
    QTest.qWait(40)
    shop.clear()

    # Confirm Receive batch -> shows confirmation screen
    shop.tap("Receive batch (4 items)")
    done = app.admin["delivery"]["done"]
    assert done is not None
    assert done["lineCount"] == 4
    assert done["costUpdates"] == 2
    assert done["total"] == "$164.55"
    assert len(done["movementIds"]) == 4
    shop.read("Delivery received")
    shop.read("Record payout")
    shop.read("Done")
    shop.clear()

    # Verify DB stock & unit costs updated atomically
    assert app.products["apples"].stock == 18 * ONE
    assert app.products["apples"].cost == 295
    assert app.products["loaf"].stock == 12 * ONE
    assert app.products["loaf"].cost == 340
    assert app.products["butter"].stock == 20 * ONE
    assert app.products["butter"].cost == 425
    assert app.products["ribbon"].stock == 6500
    assert app.products["ribbon"].cost == 120

    # Verify catalog_audit recorded the admin actor and before/after cost_cents for changed items only
    audit_rows = app.till.store.db.execute(
        "SELECT actor, product_key, before, after FROM catalog_audit ORDER BY id"
    ).fetchall()
    assert [(r[0], r[1]) for r in audit_rows] == [(app._admin_actor, "apples"), (app._admin_actor, "butter")]
    assert app._admin_actor != ""
    assert json.loads(audit_rows[0][2])["cost_cents"] == 280
    assert json.loads(audit_rows[0][3])["cost_cents"] == 295
    assert json.loads(audit_rows[1][2])["cost_cents"] == 415
    assert json.loads(audit_rows[1][3])["cost_cents"] == 425

    # Jump to PayoutEntry.qml via Record payout
    expected_ids = set(done["movementIds"])
    shop.tap("Record payout")
    assert app.view["screen"] == "payouts"
    payouts_view = app.view["payouts"]
    assert payouts_view["mode"] == "stock"
    assert payouts_view["payee"] == "Orchard Valley Farms"
    assert payouts_view["stock"]["now"] is False  # Link receipt (already received)
    assert app._payouts.payee == supplier_payee_id
    assert app._payouts.receipts == expected_ids
    assert payouts_view["paid"] == "$164.55"
    assert payouts_view["ready"] is True


def test_receive_and_record_payout_shortcut_commits_and_opens_payouts(shop: ScreenHarness) -> None:
    app = shop.app
    # Ensure a product without a matching supplier payee still works cleanly
    app.till.put_product(replace(app.products["coffee_beans"], supplier="Hilltop Roasters"))
    shop.admin("admin")
    shop.tap("Receive delivery")

    app.editDeliveryQty("coffee_beans")
    shop.press("5")
    shop.tap("Add to batch")

    shop.tap("Receive & record payout")
    assert app.view["screen"] == "payouts"
    assert app.products["coffee_beans"].stock == 15 * ONE
    # Pending receipt movement ID is staged for when the admin picks a supplier payee
    assert len(app._payouts._pending_receipts) == 1


def test_admin_scanner_is_disabled_while_delivery_receive_view_is_open(shop: ScreenHarness) -> None:
    app = shop.app
    app.till.put_product(replace(app.products["butter"], barcode="4006381333931"))

    shop.admin("admin")
    app.pick("apples")
    assert app._admin_scan_active() is True
    assert app._admin == "apples"
    assert app._admin_notice == ""

    shop.tap("Receive delivery")
    assert app.admin["delivery"]["open"] is True
    assert app._admin_scan_active() is False

    # Known barcode, unknown barcode, and unreadable scan must not mutate background Admin Products state
    app._on_scan("4006381333931")
    assert app._admin == "apples"
    assert app._admin_notice == ""

    app._on_scan("9999999999999")
    assert app._admin == "apples"
    assert app._admin_notice == ""

    app.scan_not_read()
    assert app._admin == "apples"
    assert app._admin_notice == ""

    # Closing Receive delivery re-enables Admin Products scanning
    app.closeDelivery()
    assert app.admin["delivery"]["open"] is False
    assert app._admin_scan_active() is True


def test_receive_delivery_batch_ignores_product_that_became_uncounted(shop: ScreenHarness) -> None:
    app = shop.app
    shop.admin("admin")
    shop.tap("Receive delivery")

    app.editDeliveryQty("apples")
    shop.press("5")
    shop.tap("Add to batch")
    app.editDeliveryQty("loaf")
    shop.press("3")
    shop.tap("Add to batch")

    # Simulate loaf becoming uncounted before the batch is submitted
    app.till.put_product(replace(app.products["loaf"], stock=None))
    assert app.admin["delivery"]["lineCount"] == 1

    app.receiveDeliveryBatch(False)
    done = app.admin["delivery"]["done"]
    assert done is not None
    assert done["lineCount"] == 1
    assert app.products["apples"].stock == 8 * ONE
    assert app.products["loaf"].stock is None


def test_mixed_known_and_unknown_cost_batch_marks_incomplete_and_does_not_prefill_payout(shop: ScreenHarness) -> None:
    app = shop.app
    app.till.put_product(replace(app.products["loaf"], cost=None))
    service = PayoutService(app.till, app.till.cash_step)
    supplier_kind_id = service.put_kind(PayeeKind(0, "Suppliers", brings_stock=True))
    supplier_payee_id = service.put_payee(Payee(0, supplier_kind_id, "Orchard Valley Farms"))
    app._payouts_ctrl.start(app.till.cash_step)

    shop.admin("admin")
    shop.tap("Receive delivery")
    shop.tap("All suppliers")
    shop.tap("Orchard Valley Farms")

    # Add one item with known cost ($2.80) and one item with unknown cost (None)
    app.editDeliveryQty("apples")
    shop.press("5")
    shop.tap("Add to batch")
    app.editDeliveryQty("loaf")
    shop.press("4")
    shop.tap("Add to batch")

    d = app.admin["delivery"]
    assert d["valuationComplete"] is False
    assert d["unknownCostCount"] == 1
    assert d["total"] == "Incomplete"
    assert d["totalCents"] is None
    assert "no unit cost" in d["summaryNote"]

    # Confirm Receive batch -> confirmation screen distinguishes incomplete valuation
    shop.tap("Receive batch (2 items)")
    done = app.admin["delivery"]["done"]
    assert done is not None
    assert done["valuationComplete"] is False
    assert done["unknownCostCount"] == 1
    assert done["total"] == "Incomplete"
    assert done["totalCents"] is None
    expected_ids = set(done["movementIds"])
    assert len(expected_ids) == 2
    shop.clear()

    # Record payout links all receipts and preselects supplier, but does NOT prefill a partial amount
    shop.tap("Record payout")
    assert app.view["screen"] == "payouts"
    payouts_view = app.view["payouts"]
    assert payouts_view["mode"] == "stock"
    assert app._payouts.payee == supplier_payee_id
    assert app._payouts.receipts == expected_ids
    assert app._payouts.amount_text == ""
    assert payouts_view["paid"] == "$0.00"
    assert payouts_view["ready"] is False

    # Same safeguard applies to the direct "Receive & record payout" shortcut
    shop.admin("admin")
    shop.tap("Receive delivery")
    shop.tap("All suppliers")
    shop.tap("Orchard Valley Farms")
    app.editDeliveryQty("apples")
    shop.press("2")
    shop.tap("Add to batch")
    app.editDeliveryQty("loaf")
    shop.press("3")
    shop.tap("Add to batch")
    shop.tap("Receive & record payout")
    assert app.view["screen"] == "payouts"
    assert len(app._payouts.receipts) == 2
    assert app._payouts.amount_text == ""
    assert app.view["payouts"]["ready"] is False


def test_supplier_is_bound_while_delivery_batch_is_nonempty(shop: ScreenHarness) -> None:
    app = shop.app
    shop.admin("admin")
    shop.tap("Receive delivery")
    shop.tap("All suppliers")
    shop.tap("Orchard Valley Farms")
    assert app.admin["delivery"]["supplierLocked"] is False

    # Starting first-line quantity entry locks supplier changes before the line is added
    app.editDeliveryQty("apples")
    assert app.admin["delivery"]["lineCount"] == 0
    assert app.admin["delivery"]["supplierLocked"] is True
    app.picker.openPicker("delivery_supplier")
    assert app.admin["activePanel"] != "picker"
    assert "Clear the batch" in app.status["message"]
    assert app._delivery_ctrl.set_supplier("Hilltop Roasters") is False
    assert app.admin["delivery"]["supplier"] == "Orchard Valley Farms"
    # Clearing filters during active entry also preserves the bound supplier
    app.clearDeliveryFilters()
    assert app.admin["delivery"]["supplier"] == "Orchard Valley Farms"

    # Canceling the in-progress first-line entry unlocks supplier selection again
    app.cancelDeliveryEntry()
    assert app.admin["delivery"]["supplierLocked"] is False

    # Adding a line binds the batch supplier
    app.editDeliveryQty("apples")
    shop.press("4")
    shop.tap("Add to batch")
    assert app.admin["delivery"]["supplierLocked"] is True

    # Programmatic picker open and direct supplier change are blocked while batch is non-empty
    app.picker.openPicker("delivery_supplier")
    assert app.admin["activePanel"] != "picker"
    assert "Clear the batch" in app.status["message"]
    assert app._delivery_ctrl.set_supplier("Hilltop Roasters") is False
    assert app.admin["delivery"]["supplier"] == "Orchard Valley Farms"

    # Clearing filters resets search/low-stock without relabeling the locked batch supplier
    shop.tap("Low stock (4)")
    assert app.admin["delivery"]["lowStock"] is True
    assert app.admin["delivery"]["filtered"] is True
    shop.tap("Clear")
    assert app.admin["delivery"]["lowStock"] is False
    assert app.admin["delivery"]["supplier"] == "Orchard Valley Farms"
    assert app.admin["delivery"]["filtered"] is False

    # Clearing the batch unlocks the supplier picker again
    shop.tap("Clear batch")
    assert app.admin["delivery"]["supplierLocked"] is False
    shop.tap("Supplier: Orchard Valley Farms")
    assert app.admin["activePanel"] == "picker"
    shop.tap("Hilltop Roasters")
    assert app.admin["delivery"]["supplier"] == "Hilltop Roasters"


def test_untouched_draft_does_not_overwrite_newer_catalog_cost_change(shop: ScreenHarness) -> None:
    app = shop.app
    shop.admin("admin")
    shop.tap("Receive delivery")

    # Add apples (untouched cost, initially 280) and butter (explicitly edited to 430)
    app.editDeliveryQty("apples")
    shop.press("5")
    shop.tap("Add to batch")
    app.editDeliveryQty("butter")
    shop.press("6")
    shop.tap("Add to batch")
    app.editDeliveryCost("butter")
    shop.press("4.30")
    shop.tap("Save cost")

    # Simulate a newer catalog cost update to apples (280 -> 305) while draft is open
    app.till.put_product(replace(app.products["apples"], cost=305))

    lines_by_key = {line["key"]: line for line in app.admin["delivery"]["lines"]}
    assert lines_by_key["apples"]["costText"] == "$3.05"
    assert lines_by_key["apples"]["costUpdated"] is False
    assert lines_by_key["butter"]["costText"] == "$4.30"
    assert lines_by_key["butter"]["costUpdated"] is True
    assert app.admin["delivery"]["costUpdates"] == 1

    # Submitting must keep apples at 305 (no audit row) and update butter to 430 (audited)
    app.receiveDeliveryBatch(False)
    assert app.products["apples"].cost == 305
    assert app.products["butter"].cost == 430
    audit_rows = app.till.store.db.execute(
        "SELECT product_key, before, after FROM catalog_audit ORDER BY id"
    ).fetchall()
    assert len(audit_rows) == 1
    assert audit_rows[0][0] == "butter"
    assert json.loads(audit_rows[0][1])["cost_cents"] == 415
    assert json.loads(audit_rows[0][2])["cost_cents"] == 430


def test_delivery_payout_handoff_requires_unique_eligible_stock_payee() -> None:
    till = demo_till()
    _setup_catalog(till)
    movement_ids = till.receive_batch([DeliveryLine("apples", 5 * ONE)], supplier="Orchard Valley Farms")

    service = PayoutService(till, till.cash_step)
    suppliers_kind = service.put_kind(PayeeKind(0, "Suppliers", brings_stock=True))
    farms_kind = service.put_kind(PayeeKind(0, "Local Farms", brings_stock=True))
    workers_kind = service.put_kind(PayeeKind(0, "Workers", brings_stock=False))

    # Ambiguous: two active stock-bringing payees share the name "Orchard Valley Farms"
    payee_a = service.put_payee(Payee(0, suppliers_kind, "Orchard Valley Farms"))
    service.put_payee(Payee(0, farms_kind, "Orchard Valley Farms"))

    # Unique eligible: one active stock-bringing payee + one non-stock payee share "Hilltop Roasters"
    hilltop_stock = service.put_payee(Payee(0, suppliers_kind, "Hilltop Roasters"))
    service.put_payee(Payee(0, workers_kind, "Hilltop Roasters"))

    desk = PayoutDesk(service, lambda: date(2027, 1, 1))
    desk.prepare_delivery_payout("Orchard Valley Farms", movement_ids, 1400)
    assert desk.payee == 0
    assert desk.stage == "payee"
    assert desk._pending_receipts == set(movement_ids)
    assert desk._pending_amount_cents == 1400

    # Picking one of the matching stock payees manually attaches the staged receipts and amount
    desk.choose_payee(payee_a)
    assert desk.payee == payee_a
    assert desk.stage == "stock"
    assert desk.receipts == set(movement_ids)
    assert desk.amount_text == "14.00"

    # Unique eligible match auto-selects even when a non-stock payee shares the name
    desk.prepare_delivery_payout("Hilltop Roasters", movement_ids, 1400)
    assert desk.payee == hilltop_stock
    assert desk.stage == "stock"
    assert desk.receipts == set(movement_ids)
    assert desk.amount_text == "14.00"


def test_preselected_batch_exceeding_100_receipts_remains_visible_in_review_and_deselection() -> None:
    till = demo_till()
    _setup_catalog(till)
    # Receive 105 lines in one batch (> default 100-receipt query limit)
    movement_ids = till.receive_batch(
        [DeliveryLine("apples", ONE) for _ in range(105)],
        supplier="Orchard Valley Farms",
    )
    assert len(movement_ids) == 105

    service = PayoutService(till, till.cash_step)
    supplier_kind = service.put_kind(PayeeKind(0, "Suppliers", brings_stock=True))
    supplier_payee_id = service.put_payee(Payee(0, supplier_kind, "Orchard Valley Farms"))

    desk = PayoutDesk(service, lambda: date(2027, 1, 1))
    desk.prepare_delivery_payout("Orchard Valley Farms", movement_ids, 10500)
    assert desk.receipts == set(movement_ids)

    # Default unpaid_receipts() still caps at 100, while include= returns all 105
    assert len(service.book.unpaid_receipts()) == 100
    assert len(service.book.unpaid_receipts(include=desk.receipts)) == 105

    # Every selected receipt (including the oldest 5 past the 100-row limit) is visible across pages
    stock_view = desk.view()["stock"]
    expected_pages = (105 - 1) // STOCK_ROWS + 1
    assert stock_view["pages"] == expected_pages
    seen_ids: set[int] = set()
    for page_idx in range(expected_pages):
        desk.pages["stock"] = page_idx
        for row in desk.view()["stock"]["rows"]:
            seen_ids.add(int(row["id"]))
            assert row["on"] is True
    assert seen_ids == set(movement_ids)

    # Deselecting the oldest receipt (beyond top 100) invalidates the whole-batch prefilled
    # amount, removes it from selection, and retains it in the selectable list for reselection
    oldest_id = min(movement_ids)
    desk.toggle_receipt(oldest_id)
    assert oldest_id not in desk.receipts
    assert len(desk.receipts) == 104
    assert desk.amount_text == ""
    assert desk.view()["ready"] is False
    assert desk.review() == "Type an amount above zero."

    deselected_rows: dict[int, bool] = {}
    for page_idx in range(expected_pages):
        desk.pages["stock"] = page_idx
        for row in desk.view()["stock"]["rows"]:
            deselected_rows[int(row["id"])] = bool(row["on"])
    assert set(deselected_rows) == set(movement_ids)
    assert deselected_rows[oldest_id] is False

    # Entering an updated deliberate amount allows review of the remaining 104 receipts
    desk.close_stock()
    desk.typed = "104.00"
    assert desk.review() == ""
    review_view = desk.view()
    assert review_view["mode"] == "review"
    assert review_view["paid"] == "$104.00"
    assert len(review_view["lines"]) == 104

    # Operator can go back and reselect the previously deselected older receipt
    desk.change()
    desk.open_stock()
    desk.toggle_receipt(oldest_id)
    assert oldest_id in desk.receipts
    assert len(desk.receipts) == 105
    # Manually entered amount is preserved after toggling receipts
    assert desk.amount_text == "104.00"
    assert desk.review() == ""
    assert len(desk.view()["lines"]) == 105

    # Staged pending-receipt handoff (manual payee selection) also invalidates prefilled amount
    # and retains delivery IDs for reselection
    desk_pending = PayoutDesk(service, lambda: date(2027, 1, 1))
    desk_pending.prepare_delivery_payout("Unmatched Supplier", movement_ids, 10500)
    desk_pending.choose_payee(supplier_payee_id)
    assert desk_pending.receipts == set(movement_ids)
    assert desk_pending.amount_text == "105.00"
    desk_pending.toggle_receipt(oldest_id)
    assert oldest_id not in desk_pending.receipts
    assert desk_pending.amount_text == ""
    assert desk_pending.view()["ready"] is False
    pending_visible: dict[int, bool] = {}
    for page_idx in range(expected_pages):
        desk_pending.pages["stock"] = page_idx
        for row in desk_pending.view()["stock"]["rows"]:
            pending_visible[int(row["id"])] = bool(row["on"])
    assert set(pending_visible) == set(movement_ids)
    assert pending_visible[oldest_id] is False
    desk_pending.toggle_receipt(oldest_id)
    assert oldest_id in desk_pending.receipts


def test_deselecting_delivery_receipt_invalidates_prefilled_amount_until_reentered() -> None:
    till = demo_till()
    _setup_catalog(till)
    movement_ids = till.receive_batch(
        [DeliveryLine("apples", 5 * ONE), DeliveryLine("loaf", 4 * ONE)],
        supplier="Orchard Valley Farms",
    )
    service = PayoutService(till, till.cash_step)
    supplier_kind = service.put_kind(PayeeKind(0, "Suppliers", brings_stock=True))
    service.put_payee(Payee(0, supplier_kind, "Orchard Valley Farms"))

    desk = PayoutDesk(service, lambda: date(2027, 1, 1))
    desk.prepare_delivery_payout("Orchard Valley Farms", movement_ids, 2760)
    assert desk.amount_text == "27.60"
    assert desk.view()["ready"] is True

    # Visiting the amount stage without editing keeps the prefill marked as auto-prefilled
    desk.close_stock()
    assert desk.typed == "27.60"
    desk.open_stock()
    desk.toggle_receipt(movement_ids[0])
    assert desk.receipts == {movement_ids[1]}
    assert desk.amount_text == ""
    assert desk.view()["paid"] == "$0.00"
    assert desk.view()["ready"] is False
    assert desk.review() == "Type an amount above zero."

    # Once the operator enters a deliberate amount, toggling receipts keeps their manual amount
    desk.close_stock()
    desk.typed = "13.60"
    desk.open_stock()
    desk.toggle_receipt(movement_ids[0])
    assert desk.amount_text == "13.60"
    assert desk.view()["ready"] is True
    assert desk.review() == ""
    assert desk.view()["paid"] == "$13.60"


def test_changing_to_another_stock_kind_retains_delivery_receipts_beyond_100() -> None:
    till = demo_till()
    _setup_catalog(till)
    movement_ids = till.receive_batch(
        [DeliveryLine("apples", ONE) for _ in range(105)],
        supplier="Orchard Valley Farms",
    )
    oldest_id = min(movement_ids)

    service = PayoutService(till, till.cash_step)
    suppliers_kind = service.put_kind(PayeeKind(0, "Suppliers", brings_stock=True))
    farms_kind = service.put_kind(PayeeKind(0, "Local Farms", brings_stock=True))
    workers_kind = service.put_kind(PayeeKind(0, "Workers", brings_stock=False))
    wrong_payee = service.put_payee(Payee(0, suppliers_kind, "Wrong Supplier"))
    correct_payee = service.put_payee(Payee(0, farms_kind, "Right Farm"))
    worker_payee = service.put_payee(Payee(0, workers_kind, "Alex"))

    # Staged handoff consumed by a payee in one stock-bringing kind, then corrected to another
    desk = PayoutDesk(service, lambda: date(2027, 1, 1))
    desk.prepare_delivery_payout("Unmatched Supplier", movement_ids, 10500)
    desk.choose_payee(wrong_payee)
    assert desk.receipts == set(movement_ids)
    assert desk._pending_receipts == set()

    # Correcting to a payee in another stock-bringing kind clears selected receipts/amount
    # but retains the delivery receipt IDs so older receipts (>100) can still be reselected
    desk.change_payee()
    desk.choose_payee(correct_payee)
    assert desk.payee == correct_payee
    assert desk.receipts == set()
    assert desk.amount_text == ""
    desk.open_stock()
    desk.stock_by("before")
    expected_pages = (105 - 1) // STOCK_ROWS + 1
    visible_ids: set[int] = set()
    for page_idx in range(expected_pages):
        desk.pages["stock"] = page_idx
        for row in desk.view()["stock"]["rows"]:
            visible_ids.add(int(row["id"]))
            assert row["on"] is False
    assert visible_ids == set(movement_ids)
    desk.toggle_receipt(oldest_id)
    assert desk.receipts == {oldest_id}

    # Passing through a non-stock kind and back to a stock-bringing kind also preserves visibility
    # while never leaving receipts attached to the non-stock payee
    desk.change_payee()
    desk.choose_payee(worker_payee)
    assert desk.receipts == set()
    assert desk.view()["bringsStock"] is False
    desk.change_payee()
    desk.choose_payee(correct_payee)
    desk.open_stock()
    desk.stock_by("before")
    rechecked_ids: set[int] = set()
    for page_idx in range(expected_pages):
        desk.pages["stock"] = page_idx
        for row in desk.view()["stock"]["rows"]:
            rechecked_ids.add(int(row["id"]))
    assert rechecked_ids == set(movement_ids)
    desk.toggle_receipt(oldest_id)
    assert desk.receipts == {oldest_id}


def test_tapping_already_selected_manual_amount_preserves_prefill_invalidation() -> None:
    till = demo_till()
    _setup_catalog(till)
    movement_ids = till.receive_batch(
        [DeliveryLine("apples", 5 * ONE), DeliveryLine("loaf", 4 * ONE)],
        supplier="Orchard Valley Farms",
    )
    service = PayoutService(till, till.cash_step)
    supplier_kind = service.put_kind(PayeeKind(0, "Suppliers", brings_stock=True))
    service.put_payee(Payee(0, supplier_kind, "Orchard Valley Farms"))

    desk = PayoutDesk(service, lambda: date(2027, 1, 1))
    desk.prepare_delivery_payout("Orchard Valley Farms", movement_ids, 2760)
    assert desk.amount_text == "27.60"
    assert desk.by_hand is True
    assert desk.rate is None

    # Visiting the amount stage and tapping the already-selected manual amount option (0)
    # is a no-op and must not clear the automatic-prefill marker.
    desk.close_stock()
    desk.choose_rate(0)
    assert desk.typed == "27.60"

    # Deselecting a receipt afterward must still invalidate the full-batch prefilled amount.
    desk.open_stock()
    desk.toggle_receipt(movement_ids[0])
    assert desk.receipts == {movement_ids[1]}
    assert desk.amount_text == ""
    assert desk.view()["paid"] == "$0.00"
    assert desk.view()["ready"] is False
    assert desk.review() == "Type an amount above zero."


def test_adding_receive_now_stock_invalidates_delivery_prefill_but_preserves_manual_amount() -> None:
    till = demo_till()
    _setup_catalog(till)
    movement_ids = till.receive_batch(
        [DeliveryLine("apples", 5 * ONE), DeliveryLine("loaf", 4 * ONE)],
        supplier="Orchard Valley Farms",
    )
    service = PayoutService(till, till.cash_step)
    supplier_kind = service.put_kind(PayeeKind(0, "Suppliers", brings_stock=True))
    service.put_payee(Payee(0, supplier_kind, "Orchard Valley Farms"))

    desk = PayoutDesk(service, lambda: date(2027, 1, 1))
    desk.prepare_delivery_payout("Orchard Valley Farms", movement_ids, 2760)
    assert desk.amount_text == "27.60"
    assert desk.view()["ready"] is True

    # Switching to Receive now and adding additional stock must invalidate the automatic prefill.
    desk.stock_by("now")
    desk.count_product("loaf")
    desk.typed = "2"
    assert desk.set_received() == ""
    assert desk.received == {"loaf": 2 * ONE}
    assert desk.amount_text == ""
    assert desk.view()["paid"] == "$0.00"
    assert desk.view()["ready"] is False
    assert desk.review() == "Type an amount above zero."

    # Once the operator explicitly enters an amount, adding more Receive now stock preserves it.
    desk.close_stock()
    desk.typed = "35.00"
    desk.open_stock()
    desk.stock_by("now")
    desk.count_product("apples")
    desk.typed = "1"
    assert desk.set_received() == ""
    assert desk.received == {"loaf": 2 * ONE, "apples": ONE}
    assert desk.amount_text == "35.00"
    assert desk.view()["ready"] is True
    assert desk.review() == ""
    assert desk.view()["paid"] == "$35.00"


def test_receive_batch_updates_cached_cost_and_stock_even_if_reload_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    till = demo_till()
    _setup_catalog(till)
    before_rev = till.catalog_revisions.get("apples")
    assert till.products["apples"].cost == 280
    assert till.products["apples"].stock == 3 * ONE

    def _failing_products(*_args: object, **_kwargs: object) -> list[Product]:
        raise sqlcipher.OperationalError("simulated reload failure")

    monkeypatch.setattr(till.store, "products", _failing_products)

    movement_ids = till.receive_batch(
        [DeliveryLine("apples", 5 * ONE, cost=345)],
        supplier="Orchard Valley Farms",
    )
    assert len(movement_ids) == 1
    assert till.catalog_revisions["apples"] != before_rev
    assert till.products["apples"].cost == 345
    assert till.products["apples"].stock == 8 * ONE

    # A subsequent sale recorded before any later reload must use the committed unit cost (345),
    # never the superseded cached cost (280).
    sale = Sale(tax=till.tax)
    sale.add(till.products["apples"], ONE)
    sale.pay_cash(sale.total)
    saved_number = till.store.save_sale("post-reload-fail-1", "Alex", sale)
    recorded_cost = till.store.db.execute(
        "SELECT cost FROM sale_line WHERE sale_id = ? AND product_key = ?",
        (saved_number, "apples"),
    ).fetchone()[0]
    assert recorded_cost == 345
