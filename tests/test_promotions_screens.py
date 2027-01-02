"""UI and QML screen tests for Settings > Promotions, automatic cart discounts, and held basket resume notices."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest
from PySide6.QtCore import QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest
from trial import open_past_setup
from ui_helpers import admin
from ui_helpers import tap as click_view

from napos.domain.discount import AUTO
from napos.domain.promotions import Promotion
from napos.domain.sale import Product
from napos.ui.controller import Controller
from napos.ui.window import make_view


@pytest.fixture
def promo_screen(app: QGuiApplication, qt_messages: list[str], tmp_path: Path):
    qt_messages.clear()
    till, _ = open_past_setup(tmp_path)
    till.put_product(Product(key="sourdough", name="Sourdough", price=600, category="Bakery"))
    till.put_product(Product(key="muffin", name="Muffin", price=400, category="Bakery"))
    till.put_product(Product(key="coffee", name="Coffee", price=500, category="Drinks"))
    controller = Controller(till=till)
    controller.now = lambda: datetime(2026, 6, 10, 15, 0).timestamp()
    view = make_view(controller)
    view.show()
    QTest.qWait(50)

    def tap(x: int, y: int) -> None:
        click_view(view, x, y)

    yield controller, view, tap
    view.setSource(QUrl())
    view.close()
    till.close()
    errors = [m for m in qt_messages if ".qml" in m]
    assert not errors, errors


def test_admin_can_create_more_than_four_rules_page_edit_toggle_and_delete(promo_screen) -> None:
    controller, _, _ = promo_screen
    admin(controller, "settings")
    QTest.qWait(30)
    assert controller.view["screen"] == "settings"

    # Navigate to Promotions screen
    controller.go("promotions")
    QTest.qWait(30)
    assert controller.view["screen"] == "promotions"
    assert controller.view["promotions"]["count"] == 0

    # Create 5 promotions (no 4-rule cap)
    for i in range(5):
        controller.promoNew()
        controller._promotions.set_name(f"Deal {i + 1}")
        controller.promoRuleType("percent")
        controller.promoOpenKeypad("discount")
        controller.key("1")
        controller.key("0")
        controller.promoApplyKeypad()
        controller.promoSave()
        QTest.qWait(15)

    p = controller.view["promotions"]
    assert p["count"] == 5
    assert p["pages"] == 2
    assert p["page"] == 1  # saving 5th rule lands on its page
    assert len(p["rows"]) == 1
    fifth_id = p["rows"][0]["id"]

    # Page back to page 1 (4 rows)
    controller.promoTurn(-1)
    QTest.qWait(15)
    p1 = controller.view["promotions"]
    assert p1["page"] == 0
    assert len(p1["rows"]) == 4

    # Edit and pause the 5th rule
    controller.promoTurn(1)
    controller.promoPick(fifth_id)
    controller.promoToggleActive()
    controller.promoSave()
    QTest.qWait(15)
    assert not controller.till.promotions[-1].active

    # Delete the 5th rule
    controller.promoPick(fifth_id)
    controller.promoDelete()
    QTest.qWait(15)
    assert controller.view["promotions"]["count"] == 4


def test_automatic_promotion_applies_on_sell_screen_with_zero_manual_taps(promo_screen) -> None:
    controller, _, _ = promo_screen
    controller.till.save_promotion(
        Promotion(
            id=0,
            name="Bakery Happy Hour",
            active=True,
            rule_type="percent",
            discount_points=2500,
            target_kind="category",
            target_value="Bakery",
            start_time="14:00",
            end_time="17:00",
        )
    )
    controller.start("Alex")
    QTest.qWait(30)

    # Tap Sourdough ($6.00) -> 25% off ($1.50) applies automatically with zero manual discount taps
    controller.tap("sourdough")
    QTest.qWait(20)
    cart = controller.cart
    assert cart["total"] == "$4.50"
    assert "Auto: Bakery Happy Hour" in cart["discountText"]
    assert "-$1.50" in cart["discountText"]


def test_held_basket_resumed_after_promotion_ends_shows_notice(promo_screen) -> None:
    controller, _, _ = promo_screen
    clock = [datetime(2026, 6, 10, 15, 0)]
    controller.now = lambda: clock[0].timestamp()
    controller.till.save_promotion(
        Promotion(
            id=0,
            name="Afternoon Special",
            active=True,
            rule_type="amount",
            discount_amount=200,
            target_kind="all",
            start_time="14:00",
            end_time="17:00",
        )
    )
    controller.start("Alex")
    controller.tap("sourdough")  # $6.00 - $2.00 = $4.00
    assert controller.cart["total"] == "$4.00"
    assert "Auto: Afternoon Special" in controller.cart["discountText"]

    # Hold basket
    controller.holdCart()
    QTest.qWait(20)
    assert len(controller.till.parked) == 1
    parked_id = controller.till.parked[0].id
    assert controller.till.parked[0].auto_promo_label == "Auto: Afternoon Special"
    assert controller.till.parked[0].auto_promo_cents == 200

    # Advance till clock past promotion end (18:00)
    clock[0] = datetime(2026, 6, 10, 18, 0)

    # Resume basket -> expired promotion is dropped and notice is shown
    controller.resumeParked(parked_id)
    QTest.qWait(20)
    assert controller.cart["total"] == "$6.00"
    assert controller.cart["discountText"] == ""
    notice = controller.view["notice"]
    assert any("Promotion ended and was removed: Auto: Afternoon Special." in line for line in notice["lines"])


def test_zero_due_auto_promo_completion_is_coherent_across_end_time_boundary(promo_screen) -> None:
    controller, _, _ = promo_screen
    instants = [
        datetime(2026, 6, 10, 14, 59, 59, 999999),
        datetime(2026, 6, 10, 15, 0, 0),
    ]
    index = [0]

    def advancing_now() -> float:
        current = instants[index[0]]
        if index[0] < len(instants) - 1:
            index[0] += 1
        return current.timestamp()

    controller.till.save_promotion(
        Promotion(
            id=0,
            name="Free Hour",
            active=True,
            rule_type="percent",
            discount_points=10000,
            start_time="14:00",
            end_time="15:00",
        )
    )
    controller.now = lambda: instants[0].timestamp()
    controller.start("Alex")
    controller.tap("coffee")  # $5.00 -> $0.00 during 14:00-15:00
    assert controller.cart["total"] == "$0.00"
    controller.go("pay")
    QTest.qWait(20)

    # Now switch clock so the first read inside acceptCash sees 14:59:59.999999 and any later read sees 15:00:00.
    controller.now = advancing_now
    controller.acceptCash()
    QTest.qWait(30)

    assert controller.view["screen"] == "saved"
    assert controller._saved["total"] == "$0.00"
    live_receipt = "\n".join(controller._last_receipt)
    assert f"{AUTO}Free Hour  -$5.00" in live_receipt
    assert "Total  $0.00" in live_receipt

    receipt_no = int(controller._saved["receipt"])
    row = controller.till.store.db.execute(
        "SELECT total, discount, discount_label FROM sale WHERE id = ?",
        (receipt_no,),
    ).fetchone()
    assert row == (0, 500, f"{AUTO}Free Hour")
    line_net = controller.till.store.db.execute(
        "SELECT SUM(net) FROM sale_line WHERE sale_id = ?",
        (receipt_no,),
    ).fetchone()[0]
    assert line_net == 0
    pay_count = controller.till.store.db.execute(
        "SELECT COUNT(*) FROM standing_payment WHERE sale_id = ?",
        (receipt_no,),
    ).fetchone()[0]
    assert pay_count == 0


def test_live_and_reprinted_receipts_separate_auto_promo_from_per_line_discount(promo_screen) -> None:
    controller, _, _ = promo_screen
    controller.till.put_product(Product(key="muffin", name="Muffin", price=500, category="Bakery"))
    controller.till.save_promotion(
        Promotion(
            id=0,
            name="Bakery 20%",
            active=True,
            rule_type="percent",
            discount_points=2000,
            target_kind="category",
            target_value="Bakery",
        )
    )
    controller.start("Alex")
    controller.tap("coffee")  # $5.00 Drinks
    controller.tap("muffin")  # $5.00 Bakery -> -$1.00 Auto: Bakery 20%
    controller.sale.set_line_discount(0, "amount", 100, "Coffee $1 off")
    controller._emit()
    QTest.qWait(20)

    assert controller.cart["total"] == "$8.00"
    controller.go("pay")
    controller.quickCash(800)
    controller.acceptCash()
    QTest.qWait(30)

    assert controller.view["screen"] == "saved"
    live_receipt = "\n".join(controller._last_receipt)
    assert f"{AUTO}Bakery 20%  -$1.00" in live_receipt
    assert f"{AUTO}Bakery 20%  -$2.00" not in live_receipt
    assert "Discounts, taken off above  $2.00" in live_receipt

    receipt_no = int(controller._saved["receipt"])
    saved = controller.till.sale_receipt(receipt_no)
    reprinted = "\n".join(controller._receipt_for_saved(saved))
    assert f"{AUTO}Bakery 20%  -$1.00" in reprinted
    assert f"{AUTO}Bakery 20%  -$2.00" not in reprinted
    assert "Discounts, taken off above  $2.00" in reprinted


def test_first_card_decline_persistence_failure_restores_frozen_promotion(
    promo_screen,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from napos.services.till import SaveFailed

    controller, _, _ = promo_screen
    clock = [datetime(2026, 6, 10, 15, 0)]
    controller.now = lambda: clock[0].timestamp()
    controller.till.save_promotion(
        Promotion(
            id=0,
            name="Bakery Happy Hour",
            active=True,
            rule_type="percent",
            discount_points=2500,
            target_kind="category",
            target_value="Bakery",
            start_time="14:00",
            end_time="17:00",
        )
    )
    controller.start("Alex")
    controller.tap("sourdough")  # $6.00 - $1.50 = $4.50
    assert controller.cart["total"] == "$4.50"

    # Start first card payment -> freezes the automatic promotion and saves pending checkout.
    controller.go("pay")
    controller.payMode("card")
    QTest.qWait(20)
    assert controller.sale.pending is not None
    assert controller.sale.frozen
    assert controller.sale.frozen_promotion is not None
    assert controller.sale.total == 450

    # Advance past promotion end so losing the frozen snapshot would reprice the basket to $6.00.
    clock[0] = datetime(2026, 6, 10, 18, 0)

    # Simulate pending-checkout persistence failure during first-card decline.
    real_save_pending = controller.till.save_pending

    def fail_save_pending(*args, **kwargs):
        raise SaveFailed("disk full")

    monkeypatch.setattr(controller.till, "save_pending", fail_save_pending)
    controller.cardResult("declined")
    QTest.qWait(20)

    # Both pending payment AND frozen promotion snapshot must be restored together.
    assert controller.sale.pending is not None
    assert controller.sale.frozen
    assert controller.sale.frozen_promotion is not None
    assert controller.sale.frozen_promotion.label == f"{AUTO}Bakery Happy Hour"
    assert controller.sale.applied_promotion is not None
    assert controller.sale.discount_total == 150
    assert controller.sale.total == 450
    assert "Not recorded, so the payment stays pending" in controller.view["message"]

    # Once persistence recovers, declining again clears both pending payment and frozen promotion.
    monkeypatch.setattr(controller.till, "save_pending", real_save_pending)
    controller.cardResult("declined")
    QTest.qWait(20)
    assert controller.sale.pending is None
    assert not controller.sale.frozen
    assert controller.sale.frozen_promotion is None
    assert controller.sale.applied_promotion is None
    assert controller.sale.total == 600


def test_held_basket_display_total_and_same_name_savings_change_notice(promo_screen) -> None:
    from napos.domain.tax import TaxRate, TaxSettings

    controller, _, _ = promo_screen
    controller.till.set_tax(TaxSettings(enabled=True, rates=(TaxRate("GST", "GST", 1000),), included=False))
    controller.sale.tax = controller.till.tax
    controller.till.put_product(Product(key="sourdough", name="Sourdough", price=600, category="Bakery", tax="GST"))
    promo = controller.till.save_promotion(
        Promotion(
            id=0,
            name="Afternoon Special",
            active=True,
            rule_type="amount",
            discount_amount=200,
            target_kind="all",
        )
    )
    controller.start("Alex")
    controller.tap("sourdough")  # $6.00 - $2.00 = $4.00 + $0.40 tax = $4.40
    assert controller.cart["total"] == "$4.40"

    # Hold basket and verify held-basket display shows consistent discounted total ($4.40) and savings (-$2.00).
    controller.holdCart()
    QTest.qWait(20)
    parked_rows = controller._parked_view()
    assert len(parked_rows) == 1
    assert parked_rows[0]["total"] == "$4.40"
    assert f"{AUTO}Afternoon Special (-$2.00)" in parked_rows[0]["discounts"]

    # Change the promotion's savings while keeping the exact same name.
    controller.till.save_promotion(
        Promotion(
            id=promo.id,
            name="Afternoon Special",
            active=True,
            rule_type="amount",
            discount_amount=100,
            target_kind="all",
        )
    )

    # Resume the held basket -> reprices to $5.50 ($6.00 - $1.00 = $5.00 + $0.50 tax) and shows notice.
    controller.resumeParked(parked_rows[0]["id"])
    QTest.qWait(20)
    assert controller.cart["total"] == "$5.50"
    notice = controller.view["notice"]
    assert any(
        f"Promotion savings changed for {AUTO}Afternoon Special: was -$2.00, now -$1.00." in line
        for line in notice["lines"]
    )


def test_declined_first_card_repriced_free_persists_pending_removal(app: QGuiApplication, tmp_path: Path) -> None:
    """Declining a first card after a 100%-off promo starts must still delete pending_checkout from disk."""
    till, _ = open_past_setup(tmp_path)
    till.put_product(Product(key="sourdough", name="Sourdough", price=600, category="Bakery"))
    till.save_promotion(
        Promotion(
            id=0,
            name="Free Hour",
            active=True,
            rule_type="percent",
            discount_points=10_000,
            target_kind="all",
            start_time="15:00",
            end_time="16:00",
        )
    )
    clock = [datetime(2026, 6, 10, 14, 59).timestamp()]
    controller = Controller(till=till)
    try:
        controller.now = lambda: clock[0]
        controller.start("Alex")
        controller.tap("sourdough")
        controller.go("pay")
        controller.payMode("card")
        assert controller.sale.pending is not None
        assert len(till.store.pending_checkouts()) == 1

        # 100%-off promotion starts while the card is pending; card is then declined.
        clock[0] = datetime(2026, 6, 10, 15, 0).timestamp()
        controller.cardResult("declined")

        assert controller.sale.pending is None
        assert not controller.sale.frozen
        assert controller.sale.total == 0
        assert controller.sale.complete is True
        assert till.store.pending_checkouts() == []
    finally:
        controller.close()
        till.close()

    reopened, _ = open_past_setup(tmp_path)
    try:
        assert reopened.pending is None
    finally:
        reopened.close()


def test_invoice_amount_revalidated_after_promotion_change_during_details_entry(
    app: QGuiApplication, tmp_path: Path
) -> None:
    """Staged invoice amount must revalidate without raising if a promotion starts during details entry."""
    till, _ = open_past_setup(tmp_path)
    till.put_product(Product(key="sourdough", name="Sourdough", price=600, category="Bakery"))
    promo_20 = till.save_promotion(
        Promotion(
            id=0,
            name="Happy Hour 20%",
            active=True,
            rule_type="percent",
            discount_points=2000,
            target_kind="all",
            start_time="15:00",
            end_time="16:00",
        )
    )
    clock = [datetime(2026, 6, 10, 14, 59).timestamp()]
    controller = Controller(till=till)
    try:
        controller.now = lambda: clock[0]
        controller.start("Alex")
        controller.tap("sourdough")
        controller.go("pay")
        controller.payMode("others")
        controller.paying.payInvoice()
        assert controller.pay["invoice"]["amount"] == "$6.00"

        # Enter customer name while promo has not started yet.
        controller.paying.invoiceTypeCustomer()
        for ch in "Acme Co":
            controller.nameKey(ch)
        controller.nameOk()
        assert controller.pay["invoice"]["customer"] == "Acme Co"

        # Promotion starts before cashier taps Record invoice -> due drops from $6.00 to $4.80.
        clock[0] = datetime(2026, 6, 10, 15, 0).timestamp()
        controller.paying.acceptInvoice()
        assert controller.sale.invoice is None  # not recorded yet; cashier must confirm updated amount
        assert controller.pay["invoice"]["amount"] == "$4.80"
        assert "$6.00" in controller.status["message"] and "$4.80" in controller.status["message"]

        # Cashier confirms the updated $4.80 invoice amount.
        controller.paying.acceptInvoice()
        assert controller.view["screen"] == "saved"
        assert till.store.sale_count() == 1

        # Case B: 100%-off promotion starts during details entry -> exits invoice mode cleanly.
        till.save_promotion(
            Promotion(
                id=promo_20.id,
                name="Free Hour",
                active=True,
                rule_type="percent",
                discount_points=10_000,
                target_kind="all",
                start_time="15:00",
                end_time="16:00",
            )
        )
        clock[0] = datetime(2026, 6, 10, 14, 59).timestamp()
        controller.newSale()
        controller.tap("sourdough")
        controller.go("pay")
        controller.payMode("others")
        controller.paying.payInvoice()
        controller.paying.invoiceTypeCustomer()
        for ch in "Acme Co":
            controller.nameKey(ch)
        controller.nameOk()

        clock[0] = datetime(2026, 6, 10, 15, 0).timestamp()
        controller.paying.acceptInvoice()
        assert controller.sale.invoice is None
        assert controller.pay["mode"] == "cash"
        assert "$0.00" in controller.status["message"]
    finally:
        controller.close()
        till.close()


def test_scheduled_promotion_boundary_refreshes_views_and_guards_stale_card_tender(
    app: QGuiApplication, tmp_path: Path
) -> None:
    """Crossing a promotion boundary refreshes unfrozen checkout views and guards stale card tender amounts."""
    till, _ = open_past_setup(tmp_path)
    till.put_product(Product(key="sourdough", name="Sourdough", price=600, category="Bakery"))
    till.save_promotion(
        Promotion(
            id=0,
            name="Happy Hour 20%",
            active=True,
            rule_type="percent",
            discount_points=2000,
            target_kind="all",
            start_time="15:00",
            end_time="16:00",
        )
    )
    clock = [datetime(2026, 6, 10, 14, 59, 59).timestamp()]
    controller = Controller(till=till)
    try:
        controller.now = lambda: clock[0]
        cart_signals: list[str] = []
        customer_signals: list[str] = []
        pay_signals: list[str] = []
        controller.cartChanged.connect(lambda: cart_signals.append(controller.cart["total"]))
        controller.customerChanged.connect(lambda: customer_signals.append(controller.customer["total"]))
        controller.payChanged.connect(lambda: pay_signals.append(controller.pay.get("due", "")))

        controller.start("Alex")
        controller.tap("sourdough")
        assert controller.cart["total"] == "$6.00"
        assert controller._promotions_ctrl._boundary_timer.isActive()
        cart_signals.clear()
        customer_signals.clear()

        # Boundary fires at 15:00 -> Sell cart and customer display are notified immediately.
        clock[0] = datetime(2026, 6, 10, 15, 0, 0).timestamp()
        controller._promotions_ctrl.refresh_boundary()
        assert "$4.80" in cart_signals
        assert "$4.80" in customer_signals
        assert controller.cart["total"] == "$4.80"
        assert f"{AUTO}Happy Hour 20%" in controller.cart["discountText"]

        # Stale card tender guard: enter Pay at 14:59 ($6.00 presented), then clock crosses 15:00 before refresh.
        clock[0] = datetime(2026, 6, 10, 14, 59, 59).timestamp()
        controller.newSale()
        controller.tap("sourdough")
        controller.go("pay")
        assert controller.pay["due"] == "$6.00"
        pay_signals.clear()

        clock[0] = datetime(2026, 6, 10, 15, 0, 0).timestamp()
        controller.paying.startCard()
        assert controller.sale.pending is None  # did not silently charge a mismatched amount
        assert "$6.00" in controller.status["message"] and "$4.80" in controller.status["message"]
        assert "$4.80" in pay_signals

        # Second tap after reviewing the updated $4.80 total starts card for the exact presented amount.
        controller.paying.startCard()
        assert controller.sale.pending is not None
        assert controller.sale.pending.applied == 480

        # Frozen sale must not reprice or stop being frozen across the 16:00 end boundary.
        clock[0] = datetime(2026, 6, 10, 16, 0, 0).timestamp()
        controller._promotions_ctrl.refresh_boundary()
        assert controller.sale.total == 480
        assert controller.sale.pending.applied == 480
    finally:
        controller.close()
        till.close()


def test_cart_discount_text_pins_clock_across_promotion_expiry(app: QGuiApplication, tmp_path: Path) -> None:
    """_discount_text() must pin one pricing instant and never crash if a promo expires mid-call."""
    till, _ = open_past_setup(tmp_path)
    till.put_product(Product(key="sourdough", name="Sourdough", price=600, category="Bakery"))
    till.save_promotion(
        Promotion(
            id=0,
            name="Flash 20%",
            active=True,
            rule_type="percent",
            discount_points=2000,
            target_kind="all",
            start_time="15:00",
            end_time="16:00",
        )
    )
    controller = Controller(till=till)
    try:
        controller.now = lambda: datetime(2026, 6, 10, 15, 59).timestamp()
        controller.start("Alex")
        controller.tap("sourdough")

        # Inject a clock that crosses 16:00 expiry after the first read inside _discount_text().
        ticks = iter(
            [
                datetime(2026, 6, 10, 15, 59),
                datetime(2026, 6, 10, 16, 0),
                datetime(2026, 6, 10, 16, 0),
                datetime(2026, 6, 10, 16, 0),
            ]
        )
        controller.sale.promo_clock = lambda: next(ticks, datetime(2026, 6, 10, 16, 0))
        controller.sale._invalidate_pricing()

        text = controller._discount_text()
        assert text == f"{AUTO}Flash 20% (-$1.20)"
    finally:
        controller.close()
        till.close()
