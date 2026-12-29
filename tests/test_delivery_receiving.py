"""Multi-item supplier delivery receiving with atomic unit-cost updates and payout handoff."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace

import pytest
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest
from ui_helpers import ScreenHarness

from napos.data.payouts import PayoutStore
from napos.domain.money import ONE, money
from napos.domain.payouts import Payee, PayeeKind
from napos.domain.sale import DeliveryLine, Product, Sale
from napos.services.payouts import PayoutService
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

    with pytest.raises(SaveFailed):
        till.receive_batch(
            [
                DeliveryLine("apples", 10 * ONE, cost=310),  # valid first line
                bad_line,  # invalid second line
            ],
            supplier="Orchard Valley Farms",
        )

    # Zero movements and zero cost changes committed
    after_count = till.store.db.execute("SELECT count(*) FROM stock_movement").fetchone()[0]
    assert after_count == before_count
    reloaded = {p.key: p for p in till.store.products()}
    assert reloaded["apples"].stock == before_stock
    assert reloaded["apples"].cost == before_cost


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
    app._start_paying_out(app.till.cash_step)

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

    # A physical decimal must not silently turn a fractional quantity into 125 items.
    app.editDeliveryQty("loaf")
    shop.press("12.5")
    app.saveDeliveryEntry()
    assert "whole items" in app.view["message"]
    assert app.view["entry"] == "12.5"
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


def test_delivery_with_missing_cost_keeps_supplier_and_requires_amount(shop: ScreenHarness) -> None:
    app = shop.app
    app.till.put_product(replace(app.products["loaf"], cost=None))
    shop.admin("admin")
    shop.tap("Receive delivery")
    app.openPicker("delivery_supplier")
    app.choose("Orchard Valley Farms")
    for key in ("loaf", "butter"):
        app.editDeliveryQty(key)
        app.openPicker("delivery_supplier")
        app.choose("Another supplier")
        assert app.admin["delivery"]["supplier"] == "Orchard Valley Farms"
        shop.press("2")
        shop.tap("Add to batch")
    app.clearDeliveryFilters()
    app.openPicker("delivery_supplier")
    app.choose("Another farm")
    assert app.admin["delivery"]["supplier"] == "Orchard Valley Farms"
    assert app.admin["delivery"]["total"] == "Cost missing"
    app.receiveDeliveryBatch(False)
    assert app._delivery_done["totalCents"] == 0
