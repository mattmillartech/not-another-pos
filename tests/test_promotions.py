"""Automatic promotion rules engine: persistence, evaluation, schedules, freezing, refunds, receipts, reports."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest
from trial import open_past_setup

from napos.data.reports import Reach, ReportStore
from napos.domain.discount import AUTO, Discount
from napos.domain.money import ONE
from napos.domain.promotions import Promotion, evaluate_promotions
from napos.domain.receipt import format_receipt, format_receipt_lines
from napos.domain.refunds import CARDS
from napos.domain.reports import sales_table
from napos.domain.sale import Line, Product, Sale
from napos.domain.shop import ShopProfile
from napos.domain.tax import TaxRate, TaxSettings
from napos.services.refunds import RefundDesk
from napos.ui.devices import build_saved_receipt


def _product(
    key: str,
    name: str,
    price: int,
    *,
    category: str = "Bakery",
    tax: str = "",
) -> Product:
    return Product(key=key, name=name, price=price, category=category, tax=tax)


def test_store_crud_and_persistence_beyond_four_rules(tmp_path: Path) -> None:
    till, _ = open_past_setup(tmp_path)
    saved_ids: list[int] = []
    for i in range(6):
        promo = till.save_promotion(
            Promotion(
                id=0,
                name=f"Promo {i + 1}",
                active=(i % 2 == 0),
                rule_type="percent",
                discount_points=(i + 1) * 500,
                target_kind="all",
                days=(0, 1, 2, 3, 4),
                start_date="2026-01-01",
                end_date="2026-12-31",
                start_time="08:00",
                end_time="18:00",
            )
        )
        saved_ids.append(promo.id)
    assert len(till.promotions) == 6

    # Update one rule
    updated = till.save_promotion(
        Promotion(
            id=saved_ids[0],
            name="Morning Special",
            active=True,
            rule_type="amount",
            discount_amount=250,
            target_kind="category",
            target_value="Bakery",
        )
    )
    assert updated.id == saved_ids[0]
    assert updated.name == "Morning Special"
    assert updated.discount_amount == 250

    # Delete one rule
    till.delete_promotion(saved_ids[-1])
    till.close()

    # Reopen from disk and verify persistence
    reopened, _ = open_past_setup(tmp_path)
    loaded = reopened.promotions
    assert len(loaded) == 5
    assert loaded[0].name == "Morning Special"
    assert loaded[0].target_kind == "category"
    assert loaded[0].target_value == "Bakery"
    reopened.close()


def test_rule_types_percent_amount_threshold_and_bxgy() -> None:
    bread = _product("bread", "Sourdough", 600, category="Bakery")
    muffin = _product("muffin", "Muffin", 400, category="Bakery")
    coffee = _product("coffee", "Coffee", 500, category="Drinks")
    when = datetime(2026, 6, 10, 10, 0)  # Wednesday

    # 1. Percent off category
    sale = Sale(
        promotions=(
            Promotion(
                id=1,
                name="Bakery 20%",
                active=True,
                rule_type="percent",
                discount_points=2000,
                target_kind="category",
                target_value="Bakery",
            ),
        ),
        promo_clock=lambda: when,
    )
    sale.add(bread)
    sale.add(coffee)
    assert sale.applied_promotion is not None
    assert sale.applied_promotion.label == f"{AUTO}Bakery 20%"
    assert sale.discount_total == 120  # 20% of 600 only (coffee untouched)
    assert sale.total == 980

    # 2. Fixed amount off (capped at eligible subtotal)
    sale_amt = Sale(
        promotions=(
            Promotion(
                id=2,
                name="$5 off Bakery",
                active=True,
                rule_type="amount",
                discount_amount=500,
                target_kind="category",
                target_value="Bakery",
            ),
        ),
        promo_clock=lambda: when,
    )
    sale_amt.add(muffin)  # 400 cents < 500 cap
    sale_amt.add(coffee)  # 500 cents, not Bakery
    assert sale_amt.discount_total == 400
    assert sale_amt.total == 500

    # 3. Threshold (min spend + min qty)
    sale_thr = Sale(
        promotions=(
            Promotion(
                id=3,
                name="Spend $10 Buy 2 Get $3 Off",
                active=True,
                rule_type="threshold",
                discount_amount=300,
                min_spend=1000,
                min_qty=2 * ONE,
                target_kind="all",
            ),
        ),
        promo_clock=lambda: when,
    )
    sale_thr.add(bread)  # 600, qty 1 -> not enough
    assert sale_thr.applied_promotion is None
    assert sale_thr.discount_total == 0
    sale_thr.add(coffee)  # 1100, qty 2 -> qualifies
    assert sale_thr.applied_promotion is not None
    assert sale_thr.discount_total == 300
    assert sale_thr.total == 800

    # 4. BXGY: Buy 2 Bakery, Get 1 Bakery 100% off -> discounts lowest-priced item (muffin $4.00)
    sale_bxgy = Sale(
        promotions=(
            Promotion(
                id=4,
                name="Bakery B2G1",
                active=True,
                rule_type="bxgy",
                buy_qty=2,
                get_qty=1,
                discount_points=10000,
                target_kind="category",
                target_value="Bakery",
                reward_kind="category",
                reward_value="Bakery",
            ),
        ),
        promo_clock=lambda: when,
    )
    sale_bxgy.add(bread)  # 600
    sale_bxgy.add(bread)  # 600
    sale_bxgy.add(muffin)  # 400
    assert sale_bxgy.applied_promotion is not None
    assert sale_bxgy.discount_total == 400  # lowest-priced Bakery item free
    assert sale_bxgy.total == 1200

    # 5. Cross-category BXGY: Buy 1 Coffee, Get 1 Bakery 50% off
    sale_cross = Sale(
        promotions=(
            Promotion(
                id=5,
                name="Coffee + Half-off Pastry",
                active=True,
                rule_type="bxgy",
                buy_qty=1,
                get_qty=1,
                discount_points=5000,
                target_kind="category",
                target_value="Drinks",
                reward_kind="category",
                reward_value="Bakery",
            ),
        ),
        promo_clock=lambda: when,
    )
    sale_cross.add(coffee)
    sale_cross.add(bread)  # 600
    sale_cross.add(muffin)  # 400 -> lowest-priced reward gets 50% off = 200
    assert sale_cross.discount_total == 200
    assert sale_cross.total == 1300


def test_schedule_windows_date_days_and_time() -> None:
    promo = Promotion(
        id=1,
        name="Weekday Happy Hour",
        active=True,
        rule_type="percent",
        discount_points=2500,
        start_date="2026-06-01",
        end_date="2026-06-30",
        days=(0, 1, 2, 3, 4),  # Mon-Fri
        start_time="14:00",
        end_time="17:00",
    )
    # Inside window: Wed 2026-06-10 15:30
    assert promo.is_scheduled_at(datetime(2026, 6, 10, 15, 30))
    # Before start date
    assert not promo.is_scheduled_at(datetime(2026, 5, 31, 15, 30))
    # After end date
    assert not promo.is_scheduled_at(datetime(2026, 7, 1, 15, 30))
    # Weekend (Saturday 2026-06-13)
    assert not promo.is_scheduled_at(datetime(2026, 6, 13, 15, 30))
    # Before start time
    assert not promo.is_scheduled_at(datetime(2026, 6, 10, 13, 59))
    # Past end time
    assert not promo.is_scheduled_at(datetime(2026, 6, 10, 17, 1))
    # Paused rule never matches
    paused = Promotion(id=2, name="Paused", active=False, rule_type="percent", discount_points=1000)
    assert not paused.is_scheduled_at(datetime(2026, 6, 10, 15, 30))


def test_best_deal_precedence_and_creation_order_tie_break() -> None:
    bread = _product("bread", "Sourdough", 1000)
    lines = [Line(product=bread, quantity=ONE)]
    when = datetime(2026, 6, 10, 12, 0)

    # Higher savings wins regardless of id order
    p_small = Promotion(id=1, name="10% Off", active=True, rule_type="percent", discount_points=1000)
    p_big = Promotion(id=2, name="$3 Off", active=True, rule_type="amount", discount_amount=300)
    applied = evaluate_promotions(lines, (p_small, p_big), when)
    assert applied is not None
    assert applied.promotion_id == 2
    assert applied.discount_cents == 300

    # Exact tie broken by lowest id (creation order)
    p_tie_first = Promotion(id=3, name="First $2", active=True, rule_type="amount", discount_amount=200)
    p_tie_second = Promotion(id=7, name="Second 20%", active=True, rule_type="percent", discount_points=2000)
    tied = evaluate_promotions(lines, (p_tie_second, p_tie_first), when)
    assert tied is not None
    assert tied.promotion_id == 3
    assert tied.name == "First $2"
    assert tied.discount_cents == 200


def test_exclusions_gift_cards_admin_overrides_and_manual_discount_priority() -> None:
    bread = _product("bread", "Sourdough", 1000)
    muffin = _product("muffin", "Muffin", 500)
    promo = Promotion(id=1, name="20% Off All", active=True, rule_type="percent", discount_points=2000)
    sale = Sale(promotions=(promo,), promo_clock=lambda: datetime(2026, 6, 10, 12, 0))

    # Gift card line is excluded
    sale.add_gift_card(2500, "GC-1001001")
    assert sale.applied_promotion is None
    assert sale.discount_total == 0

    # Add normal item -> promo applies only to bread (20% of 1000 = 200)
    sale.add(bread)
    assert sale.discount_total == 200
    assert sale.applied_promotion is not None

    # Add muffin with admin price override -> excluded from promo
    sale.add(muffin)
    sale.set_line_discount(2, "override", 400, "Admin: Boss")
    assert sale.discount_total == 200  # still only bread's 200

    # Manual whole-sale discount takes higher priority than automatic promo
    sale.discount = Discount("Admin: Boss", points=1000)
    assert sale.applied_promotion is None
    assert sale.auto_promo_label == ""
    # Clearing manual discount restores automatic promotion
    sale.discount = None
    assert sale.applied_promotion is not None
    assert sale.applied_promotion.name == "20% Off All"
    assert sale.discount_total == 200


def test_tax_added_and_tax_included_exact_cent_math() -> None:
    promo = Promotion(id=1, name="10% Off", active=True, rule_type="percent", discount_points=1000)
    bread = _product("bread", "Sourdough", 1000, tax="std")

    # Tax-added: 10% tax on 900 net = 90 cents tax -> total 990
    tax_added = TaxSettings(enabled=True, included=False, rates=(TaxRate("std", "GST", 1000),))
    s_add = Sale(tax=tax_added, promotions=(promo,), promo_clock=lambda: datetime(2026, 6, 10, 12, 0))
    s_add.add(bread)
    assert s_add.discount_total == 100
    assert s_add.tax_added == 90
    assert s_add.total == 990

    # Tax-included: 10% included tax on 900 net -> total 900, included tax = 82 (900 * 1000 / 11000 = 81.81 -> 82)
    tax_inc = TaxSettings(enabled=True, included=True, rates=(TaxRate("std", "GST", 1000),))
    s_inc = Sale(tax=tax_inc, promotions=(promo,), promo_clock=lambda: datetime(2026, 6, 10, 12, 0))
    s_inc.add(bread)
    assert s_inc.discount_total == 100
    assert s_inc.tax_added == 0
    assert s_inc.tax_included == 82
    assert s_inc.total == 900


def test_payment_freezes_promotion_across_pending_restart_and_unfreezes_on_reversal(tmp_path: Path) -> None:
    now_box = [datetime(2026, 6, 10, 15, 0)]  # inside 14:00-17:00 window
    till, _ = open_past_setup(tmp_path)
    saved_promo = till.save_promotion(
        Promotion(
            id=0,
            name="Happy Hour 50%",
            active=True,
            rule_type="percent",
            discount_points=5000,
            start_time="14:00",
            end_time="17:00",
        )
    )
    bread = _product("bread", "Sourdough", 1000)

    sale = Sale(promotions=(saved_promo,), promo_clock=lambda: now_box[0])
    sale.add(bread)
    assert sale.total == 500
    assert sale.applied_promotion is not None

    # Take partial cash payment -> freezes promotion
    sale.pay_cash(200)
    assert sale.frozen
    assert sale.due == 300

    # Advance clock past promo window -> frozen sale keeps the discount!
    now_box[0] = datetime(2026, 6, 10, 18, 0)
    assert sale.total == 500
    assert sale.discount_total == 500
    assert sale.due == 300

    # Save pending checkout and restore from a fresh Till (simulating restart)
    till.save_pending("chk-1", "Alex", sale)
    till.close()

    reopened, _ = open_past_setup(tmp_path)
    pending = reopened.restore_pending()
    restored = pending.sale
    restored.promo_clock = lambda: now_box[0]
    assert restored.frozen
    assert restored.total == 500
    assert restored.discount_total == 500
    assert restored.auto_promo_label == f"{AUTO}Happy Hour 50%"
    assert restored.due == 300

    # Reverse payments -> unfreezes and re-evaluates at 18:00 (promo expired!)
    restored.reverse_payments()
    assert not restored.frozen
    assert restored.applied_promotion is None
    assert restored.discount_total == 0
    assert restored.total == 1000
    reopened.close()


def test_partial_refund_on_bxgy_bundle_returns_net_paid_share(tmp_path: Path) -> None:
    till, _ = open_past_setup(tmp_path)
    bread = _product("bread", "Sourdough", 600, category="Bakery")
    muffin = _product("muffin", "Muffin", 400, category="Bakery")
    till.put_product(bread)
    till.put_product(muffin)
    promo = till.save_promotion(
        Promotion(
            id=0,
            name="Bakery B2G1",
            active=True,
            rule_type="bxgy",
            buy_qty=2,
            get_qty=1,
            discount_points=10000,
            target_kind="category",
            target_value="Bakery",
            reward_kind="category",
            reward_value="Bakery",
        )
    )

    sale = Sale(promotions=(promo,), promo_clock=lambda: datetime(2026, 6, 10, 12, 0))
    sale.add(bread)
    sale.add(bread)
    sale.add(muffin)  # free reward (400 off)
    assert sale.total == 1200
    sale.pay_cash(1200)
    saved_num = till.complete("chk-bxgy-refund", "Alex", sale)

    # Partial refund of the discounted muffin line returns $0.00 (net paid share is 0),
    # and refunding 1 of the 2 breads returns $6.00 (net paid share is 600).
    desk = RefundDesk(till, lambda: datetime.now().date())
    desk.open(saved_num)
    assert desk.past is not None
    # Bread line (index 0, qty 2, net 1200) -> step 1 returns 600
    desk.step(0, 1)
    quote, _ = desk._quote()
    assert quote is not None
    assert quote.handover.cash == 600
    # Muffin line (index 1, qty 1, net 0) -> cannot refund more than net paid share
    muffin_line = desk.past.lines[1]
    assert muffin_line.net == 0
    desk.step(1, 1)
    quote_with_muffin, _ = desk._quote()
    assert quote_with_muffin is not None
    assert quote_with_muffin.handover.cash == 600
    till.close()


def test_receipt_and_sales_report_display_automatic_promotions(tmp_path: Path) -> None:
    till, _ = open_past_setup(tmp_path)
    bread = _product("bread", "Sourdough", 1000, category="Bakery")
    till.put_product(bread)
    promo = till.save_promotion(
        Promotion(
            id=0,
            name="Afternoon 20%",
            active=True,
            rule_type="percent",
            discount_points=2000,
            target_kind="all",
        )
    )
    sale = Sale(promotions=(promo,), promo_clock=lambda: datetime(2026, 6, 10, 15, 0))
    sale.add(bread)
    sale.pay_cash(800)
    num = till.complete("chk-receipt-report", "Alex", sale)

    # Receipt from saved sale includes promotion name and savings
    saved_receipt = till.sale_receipt(num)
    assert saved_receipt is not None
    assert saved_receipt.discount_label == f"{AUTO}Afternoon 20%"
    today = datetime.fromisoformat(saved_receipt.at).astimezone().strftime("%Y-%m-%d")
    lines = format_receipt(
        ShopProfile(name="Corner Bakery"),
        number=saved_receipt.number,
        clerk=saved_receipt.clerk,
        when=f"{today} 15:00",
        lines=format_receipt_lines(saved_receipt.lines),
        total=saved_receipt.total,
        payments=[("Cash", 800, "")],
        discounts=saved_receipt.discount,
        discount_label=saved_receipt.discount_label,
    )
    joined = "\n".join(lines)
    assert "Auto: Afternoon 20%" in joined
    assert "-$2.00" in joined

    # Sales report includes automatic promotion breakdown
    reports = ReportStore(till.store)
    reach = Reach()
    paid = reports.payments(reach)
    assert paid.promotions == ((f"{AUTO}Afternoon 20%", 1, 200),)
    table = sales_table(
        "category",
        ("sold", "net"),
        reports.entries(reach),
        paid,
        str,
    )
    summary_labels = [label for label, _ in table.lines]
    assert any("Auto: Afternoon 20% (1 sale)" in lbl for lbl in summary_labels)
    till.close()


def _sequence_clock(*instants: datetime):
    """Deterministic clock that advances one instant per call and holds the final instant."""
    index = 0

    def _now() -> datetime:
        nonlocal index
        current = instants[index]
        if index < len(instants) - 1:
            index += 1
        return current

    return _now


def test_pricing_snapshot_uses_one_coherent_instant_across_start_and_end_boundaries() -> None:
    bread = _product("bread", "Sourdough", 1000)
    promo = Promotion(
        id=1,
        name="Happy Hour 50%",
        active=True,
        rule_type="percent",
        discount_points=5000,
        start_time="14:00",
        end_time="17:00",
    )

    # End crossing: evaluated at 16:59:59.999999 must NOT be cached under 17:00:00.
    end_sale = Sale(
        promotions=(promo,),
        promo_clock=_sequence_clock(
            datetime(2026, 6, 10, 16, 59, 59, 999999),
            datetime(2026, 6, 10, 17, 0, 0),
        ),
    )
    end_sale.add(bread)
    assert end_sale.total == 500
    assert end_sale.total == 1000
    assert end_sale.applied_promotion is None

    # Start crossing: evaluated at 13:59:59.999999 must NOT be cached under 14:00:00.
    start_sale = Sale(
        promotions=(promo,),
        promo_clock=_sequence_clock(
            datetime(2026, 6, 10, 13, 59, 59, 999999),
            datetime(2026, 6, 10, 14, 0, 0),
        ),
    )
    start_sale.add(bread)
    assert start_sale.total == 1000
    assert start_sale.total == 500
    assert start_sale.applied_promotion is not None
    assert start_sale.applied_promotion.discount_cents == 500

    # Direct _compute_pricing() call also uses one captured instant for both evaluation and cache key.
    direct_sale = Sale(
        promotions=(promo,),
        promo_clock=_sequence_clock(
            datetime(2026, 6, 10, 16, 59, 59, 999999),
            datetime(2026, 6, 10, 17, 0, 0),
        ),
    )
    direct_sale.add(bread)
    direct_snapshot = direct_sale._compute_pricing()
    assert direct_snapshot.total == 500
    assert direct_snapshot.applied_promo is not None
    direct_sale._snapshot = direct_snapshot
    # Next read at 17:00:00 must miss the 16:59 snapshot and recompute without the expired promo.
    assert direct_sale.total == 1000
    assert direct_sale.applied_promotion is None


@pytest.mark.parametrize("tender", ["cash", "exact", "pending_card"])
@pytest.mark.parametrize(
    ("first_instant", "next_instant", "expected_total", "expected_discount", "expect_promo"),
    [
        # End crossing during first tender: captured before 17:00 -> promo stays frozen.
        (datetime(2026, 6, 10, 16, 59, 59, 999999), datetime(2026, 6, 10, 17, 0, 0), 500, 500, True),
        # Start crossing during first tender: captured before 14:00 -> no promo frozen, never overpaid.
        (datetime(2026, 6, 10, 13, 59, 59, 999999), datetime(2026, 6, 10, 14, 0, 0), 1000, 0, False),
    ],
)
def test_first_tender_calculation_and_freeze_are_coherent_across_clock_boundaries(
    tender: str,
    first_instant: datetime,
    next_instant: datetime,
    expected_total: int,
    expected_discount: int,
    expect_promo: bool,
) -> None:
    bread = _product("bread", "Sourdough", 1000)
    promo = Promotion(
        id=1,
        name="Happy Hour 50%",
        active=True,
        rule_type="percent",
        discount_points=5000,
        start_time="14:00",
        end_time="17:00",
    )
    sale = Sale(
        promotions=(promo,),
        promo_clock=_sequence_clock(first_instant, next_instant),
    )
    sale.add(bread)

    if tender == "cash":
        payment = sale.pay_cash(expected_total)
        assert payment.applied == expected_total
        assert sale.rounding == 0
    elif tender == "exact":
        payment = sale.pay_exact(CARDS[0], expected_total)
        assert payment.applied == expected_total
    else:
        sale.start_card(CARDS[0], expected_total)
        assert sale.pending is not None
        assert sale.pending.applied == expected_total
        # Subsequent read while pending must remain coherent with the frozen promotion.
        assert sale.total == expected_total
        assert sale.discount_total == expected_discount
        assert (sale.applied_promotion is not None) is expect_promo
        sale.settle_card(True)

    # Subsequent reads after freeze must match the exact tender amount and frozen promotion.
    assert sale.frozen
    assert sale.total == expected_total
    assert sale.discount_total == expected_discount
    assert sale.due == 0
    assert sale.complete
    assert (sale.applied_promotion is not None) is expect_promo


def test_declined_pending_card_unfreezes_and_re_evaluates_after_boundary() -> None:
    bread = _product("bread", "Sourdough", 1000)
    promo = Promotion(
        id=1,
        name="Happy Hour 50%",
        active=True,
        rule_type="percent",
        discount_points=5000,
        start_time="14:00",
        end_time="17:00",
    )
    sale = Sale(
        promotions=(promo,),
        promo_clock=_sequence_clock(
            datetime(2026, 6, 10, 16, 59, 59, 999999),
            datetime(2026, 6, 10, 17, 0, 0),
        ),
    )
    sale.add(bread)
    sale.start_card(CARDS[0], 500)
    assert sale.total == 500
    assert sale.applied_promotion is not None

    sale.settle_card(False)
    assert not sale.frozen
    assert sale.total == 1000
    assert sale.discount_total == 0
    assert sale.applied_promotion is None


def test_schedule_equal_bounds_and_overnight_start_day_anchoring() -> None:
    # Equal start_time == end_time is rejected explicitly.
    with pytest.raises(ValueError, match="cannot be the same"):
        Promotion(
            id=1, name="Zero-width", rule_type="percent", discount_points=1000, start_time="14:00", end_time="14:00"
        )

    # Same-day window with equal start_date == end_date and half-open [start_time, end_time).
    same_day = Promotion(
        id=2,
        name="Single Day Afternoon",
        rule_type="percent",
        discount_points=1000,
        start_date="2026-06-10",
        end_date="2026-06-10",
        start_time="14:00",
        end_time="17:00",
    )
    assert not same_day.is_scheduled_at(datetime(2026, 6, 9, 15, 0))
    assert not same_day.is_scheduled_at(datetime(2026, 6, 10, 13, 59))
    assert same_day.is_scheduled_at(datetime(2026, 6, 10, 14, 0))  # equal start bound included
    assert same_day.is_scheduled_at(datetime(2026, 6, 10, 16, 59))
    assert not same_day.is_scheduled_at(datetime(2026, 6, 10, 17, 0))  # equal end bound excluded
    assert not same_day.is_scheduled_at(datetime(2026, 6, 11, 15, 0))

    # Thursday-only overnight window (22:00-02:00) anchored to Thursday (weekday 3; 2026-06-11 is Thu).
    thu_night = Promotion(
        id=3,
        name="Thursday Late Night",
        rule_type="percent",
        discount_points=1500,
        days=(3,),
        start_time="22:00",
        end_time="02:00",
    )
    assert not thu_night.is_scheduled_at(datetime(2026, 6, 10, 22, 0))  # Wed 22:00
    assert not thu_night.is_scheduled_at(datetime(2026, 6, 11, 0, 0))  # Thu 00:00 -> anchored to Wed
    assert not thu_night.is_scheduled_at(datetime(2026, 6, 11, 1, 59))  # Thu 01:59 -> anchored to Wed
    assert not thu_night.is_scheduled_at(datetime(2026, 6, 11, 2, 0))  # Thu 02:00
    assert not thu_night.is_scheduled_at(datetime(2026, 6, 11, 21, 59))  # Thu 21:59
    assert thu_night.is_scheduled_at(datetime(2026, 6, 11, 22, 0))  # Thu 22:00 equal start bound
    assert thu_night.is_scheduled_at(datetime(2026, 6, 11, 23, 59))  # Thu 23:59
    assert thu_night.is_scheduled_at(datetime(2026, 6, 12, 0, 0))  # Fri 00:00 -> anchored to Thu
    assert thu_night.is_scheduled_at(datetime(2026, 6, 12, 1, 59))  # Fri 01:59 -> anchored to Thu
    assert not thu_night.is_scheduled_at(datetime(2026, 6, 12, 2, 0))  # Fri 02:00 equal end bound
    assert not thu_night.is_scheduled_at(datetime(2026, 6, 12, 22, 0))  # Fri 22:00

    # Sunday-only overnight window wraps across week boundary into early Monday (2026-06-14 is Sun).
    sun_night = Promotion(
        id=4,
        name="Sunday Late Night",
        rule_type="percent",
        discount_points=1500,
        days=(6,),
        start_time="22:00",
        end_time="02:00",
    )
    assert not sun_night.is_scheduled_at(datetime(2026, 6, 14, 1, 0))  # Sun 01:00 -> anchored to Sat
    assert sun_night.is_scheduled_at(datetime(2026, 6, 14, 22, 0))  # Sun 22:00
    assert sun_night.is_scheduled_at(datetime(2026, 6, 15, 1, 59))  # Mon 01:59 -> anchored to Sun
    assert not sun_night.is_scheduled_at(datetime(2026, 6, 15, 2, 0))  # Mon 02:00

    # Overnight window with equal start_date == end_date is anchored to start_date.
    dated_night = Promotion(
        id=5,
        name="Single Night Promo",
        rule_type="percent",
        discount_points=1500,
        start_date="2026-06-11",
        end_date="2026-06-11",
        start_time="22:00",
        end_time="02:00",
    )
    assert not dated_night.is_scheduled_at(datetime(2026, 6, 11, 0, 0))  # anchored to 2026-06-10 (< start_date)
    assert not dated_night.is_scheduled_at(datetime(2026, 6, 11, 1, 59))  # anchored to 2026-06-10 (< start_date)
    assert dated_night.is_scheduled_at(datetime(2026, 6, 11, 22, 0))  # anchored to 2026-06-11
    assert dated_night.is_scheduled_at(datetime(2026, 6, 12, 0, 0))  # anchored to 2026-06-11 (<= end_date)
    assert dated_night.is_scheduled_at(datetime(2026, 6, 12, 1, 59))  # anchored to 2026-06-11 (<= end_date)
    assert not dated_night.is_scheduled_at(datetime(2026, 6, 12, 2, 0))  # equal end bound excluded
    assert not dated_night.is_scheduled_at(datetime(2026, 6, 12, 22, 0))  # anchored to 2026-06-12 (> end_date)


def test_zero_due_scheduled_auto_promo_save_sale_is_coherent_across_end_time_boundary(tmp_path: Path) -> None:
    till, _ = open_past_setup(tmp_path)
    try:
        coffee = _product("coffee", "Coffee", 500, category="Drinks")
        till.put_product(coffee)
        free_hour = till.save_promotion(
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

        # Case 1: save_sale starts at 14:59:59.999999 and the clock ticks to 15:00:00 on the next read.
        # Because save_sale pins one pricing instant, sale.complete and all persisted rows share 14:59.
        sale = Sale(
            promotions=(free_hour,),
            promo_clock=_sequence_clock(
                datetime(2026, 6, 10, 14, 59, 59, 999999),
                datetime(2026, 6, 10, 15, 0, 0),
            ),
        )
        sale.add(coffee)
        assert not sale.frozen
        assert sale.payments == []

        number = till.store.save_sale("chk-zero-coherent", "Alex", sale)
        row = till.store.db.execute(
            "SELECT total, discount, discount_label FROM sale WHERE id = ?",
            (number,),
        ).fetchone()
        assert row == (0, 500, f"{AUTO}Free Hour")
        line_net = till.store.db.execute(
            "SELECT SUM(net) FROM sale_line WHERE sale_id = ?",
            (number,),
        ).fetchone()[0]
        assert line_net == 0
        pay_count = till.store.db.execute(
            "SELECT COUNT(*) FROM standing_payment WHERE sale_id = ?",
            (number,),
        ).fetchone()[0]
        assert pay_count == 0

        # Case 2: sale.complete was checked at 14:59:59.999999, then clock crosses to 15:00:00 before save_sale.
        # save_sale must reject the now-non-zero unpaid sale rather than persisting total=500 with 0 payments.
        expired_sale = Sale(
            promotions=(free_hour,),
            promo_clock=_sequence_clock(
                datetime(2026, 6, 10, 14, 59, 59, 999999),
                datetime(2026, 6, 10, 15, 0, 0),
            ),
        )
        expired_sale.add(coffee)
        assert expired_sale.complete
        with pytest.raises(ValueError, match="not paid"):
            till.store.save_sale("chk-zero-expired", "Alex", expired_sale)
        assert (
            till.store.db.execute(
                "SELECT COUNT(*) FROM sale WHERE checkout = ?",
                ("chk-zero-expired",),
            ).fetchone()[0]
            == 0
        )
    finally:
        till.close()


def test_receipt_separates_auto_promo_discount_from_per_line_discount(tmp_path: Path) -> None:
    till, _ = open_past_setup(tmp_path)
    try:
        coffee = _product("coffee", "Coffee", 500, category="Drinks")
        muffin = _product("muffin", "Muffin", 500, category="Bakery")
        till.put_product(coffee)
        till.put_product(muffin)
        bakery_20 = till.save_promotion(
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

        sale = Sale(promotions=(bakery_20,), promo_clock=lambda: datetime(2026, 6, 10, 15, 0))
        sale.add(coffee)
        sale.add(muffin)
        # Apply a $1.00 per-line discount on Coffee; Muffin receives $1.00 from Auto: Bakery 20%.
        sale.set_line_discount(0, "amount", 100, "Coffee $1 off")
        assert sale.shelf_total == 1000
        assert sale.subtotal == 900
        assert sale.discount_total == 100
        assert sale.total == 800
        assert sale.auto_promo_label == f"{AUTO}Bakery 20%"

        sale.pay_cash(800)
        number = till.complete("chk-mixed-disc", "Alex", sale)

        # SavedReceipt tracks both combined discount ($2.00) and whole-sale/auto discount ($1.00).
        saved = till.sale_receipt(number)
        assert saved.discount == 200
        assert saved.sale_discount == 100
        assert saved.discount_label == f"{AUTO}Bakery 20%"

        # Reprinted receipt prints -$1.00 under Auto: Bakery 20% and $2.00 under Discounts, taken off above.
        reprinted = "\n".join(
            build_saved_receipt(till.shop_profile, saved, method_name=str, trial=False),
        )
        assert f"{AUTO}Bakery 20%  -$1.00" in reprinted
        assert f"{AUTO}Bakery 20%  -$2.00" not in reprinted
        assert "Discounts, taken off above  $2.00" in reprinted

        # Direct format_receipt with auto_discount agrees with the sales report ($1.00).
        reports = ReportStore(till.store)
        paid = reports.payments(Reach())
        assert paid.promotions == ((f"{AUTO}Bakery 20%", 1, 100),)
    finally:
        till.close()


def test_bxgy_reserves_trigger_capacity_for_overlapping_pools() -> None:
    coffee = _product("coffee", "Coffee", 400, category="Drinks")
    pastry = _product("pastry", "Pastry", 500, category="Bakery")
    when = datetime(2026, 6, 10, 10, 0)

    # Buy 1 coffee, get 1 any item free: with 2 coffees ($4) and 2 pastries ($5),
    # both coffees must be reserved as triggers so both pastries qualify as rewards ($10 off).
    promo = Promotion(
        id=1,
        name="Coffee + Any Free",
        active=True,
        rule_type="bxgy",
        discount_points=10_000,
        target_kind="product",
        target_value="coffee",
        buy_qty=1,
        get_qty=1,
        reward_kind="all",
    )
    sale = Sale(promotions=(promo,), promo_clock=lambda: when)
    sale.add(coffee, 2 * ONE)
    sale.add(pastry, 2 * ONE)
    assert sale.discount_total == 1000
    assert sale.applied_promotion is not None
    assert sale.applied_promotion.line_offs == (0, 1000)
    assert sale.total == 800

    # With 3 coffees ($4) and 1 pastry ($5): 2 bundles still qualify, 2 coffees are reserved as triggers,
    # and the lowest-priced eligible rewards are 1 remaining coffee ($4) + 1 pastry ($5) = $9 off.
    sale2 = Sale(promotions=(promo,), promo_clock=lambda: when)
    sale2.add(coffee, 3 * ONE)
    sale2.add(pastry, 1 * ONE)
    assert sale2.discount_total == 900
    assert sale2.applied_promotion is not None
    assert sale2.applied_promotion.line_offs == (400, 500)
    assert sale2.total == 800

    # With 2 coffees ($4) and 1 pastry ($5): only 1 bundle fits; 1 coffee is reserved as trigger,
    # so the cheaper second coffee ($4) is chosen over the pastry ($5) as the single reward.
    sale3 = Sale(promotions=(promo,), promo_clock=lambda: when)
    sale3.add(coffee, 2 * ONE)
    sale3.add(pastry, 1 * ONE)
    assert sale3.discount_total == 400
    assert sale3.applied_promotion is not None
    assert sale3.applied_promotion.line_offs == (400, 0)
    assert sale3.total == 900


def test_bxgy_large_quantities_run_bounded_and_exact() -> None:
    import time

    coffee = _product("coffee", "Coffee", 400, category="Drinks")
    pastry = _product("pastry", "Pastry", 500, category="Bakery")
    when = datetime(2026, 6, 10, 10, 0)

    promo = Promotion(
        id=1,
        name="Bulk Coffee + Any 50%",
        active=True,
        rule_type="bxgy",
        discount_points=5000,
        target_kind="product",
        target_value="coffee",
        buy_qty=2,
        get_qty=1,
        reward_kind="all",
    )
    # 200,000 coffees and 100,000 pastries -> 100,000 bundles, all 200,000 coffees reserved as triggers,
    # all 100,000 pastries discounted 50% ($2.50 each -> $250,000.00 = 25,000,000 cents).
    lines = [Line(coffee, 200_000 * ONE), Line(pastry, 100_000 * ONE)]

    t0 = time.perf_counter()
    applied = evaluate_promotions(lines, (promo,), when)
    elapsed = time.perf_counter() - t0

    assert applied is not None
    assert applied.discount_cents == 25_000_000
    assert applied.line_offs == (0, 25_000_000)
    assert elapsed < 0.25

    # Remainder-split line subtotal: 3 units totaling 1000 cents -> two units at 333c and one unit at 334c.
    # Buy 1 Get 1 100% off -> 1 bundle, lowest-priced unit (333c) is discounted.
    pack_item = Product(
        key="pack",
        name="Pack Item",
        price=350,
        category="Bakery",
        pack_name="3-pack",
        pack_size=3,
        pack_price=1000,
    )
    bogo = Promotion(
        id=2,
        name="BOGO Bakery",
        active=True,
        rule_type="bxgy",
        discount_points=10_000,
        target_kind="category",
        target_value="Bakery",
        buy_qty=1,
        get_qty=1,
    )
    applied_rem = evaluate_promotions([Line(pack_item, 3 * ONE)], (bogo,), when)
    assert applied_rem is not None
    assert applied_rem.discount_cents == 333
    assert applied_rem.line_offs == (333,)


def test_parked_cart_preserves_auto_promo_total_and_tax(tmp_path: Path) -> None:
    till, _ = open_past_setup(tmp_path)
    try:
        till.set_tax(TaxSettings(enabled=True, rates=(TaxRate("GST", "GST", 1000),), included=False))
        bread = _product("bread", "Sourdough", 600, category="Bakery", tax="GST")
        till.put_product(bread)
        promo = till.save_promotion(
            Promotion(
                id=0,
                name="Afternoon Special",
                active=True,
                rule_type="amount",
                discount_amount=200,
                target_kind="all",
            )
        )
        sale = Sale(
            tax=till.tax,
            promotions=(promo,),
            promo_clock=lambda: datetime(2026, 6, 10, 15, 0),
        )
        sale.add(bread)  # $6.00 - $2.00 = $4.00 net + $0.40 tax = $4.40
        assert sale.discount_total == 200
        assert sale.tax_total == 40
        assert sale.total == 440

        held = till.park("Alex", sale, "chk-parked-promo")
        assert held.auto_promo_label == f"{AUTO}Afternoon Special"
        assert held.auto_promo_cents == 200
        assert held.auto_promo_offs == (200,)
        assert held.total == 440
        assert held.sale.total == 440
        assert held.sale.tax_total == 40
        assert held.sale.discount_total == 200
    finally:
        till.close()

    reopened, _ = open_past_setup(tmp_path)
    try:
        loaded = reopened.parked[0]
        assert loaded.auto_promo_offs == (200,)
        assert loaded.total == 440
        assert loaded.sale.total == 440
        assert loaded.sale.tax_total == 40
    finally:
        reopened.close()


def test_fractional_percentage_formatting_has_single_percent_sign(tmp_path: Path) -> None:
    from napos.services.promotions import PromotionDesk, _percent_display

    for points, expected in (
        (2000, "20%"),
        (1250, "12.5%"),
        (1225, "12.25%"),
        (5, "0.05%"),
    ):
        promo = Promotion(
            id=1,
            name="Fractional Deal",
            active=True,
            rule_type="percent",
            discount_points=points,
            target_kind="all",
        )
        assert promo.discount_text() == f"{expected} off"
        assert promo.preview_label() == f"Checkout label: {AUTO}Fractional Deal (-{expected})"
        assert "%%" not in promo.discount_text()
        assert "%%" not in promo.preview_label()
        assert _percent_display(points) == expected
        assert "%%" not in _percent_display(points)

    till, _ = open_past_setup(tmp_path)
    try:
        till.save_promotion(
            Promotion(
                id=0,
                name="Fractional Deal",
                active=True,
                rule_type="percent",
                discount_points=1250,
                target_kind="all",
            )
        )
        desk = PromotionDesk(till)
        view = desk.view()
        assert view["discountDisplay"] == "12.5%"
        assert "%%" not in view["previewLabel"]
    finally:
        till.close()


def test_promotion_summary_displays_both_min_spend_and_min_qty() -> None:
    pct = Promotion(
        id=1,
        name="Big Basket %",
        active=True,
        rule_type="percent",
        discount_points=1500,
        target_kind="all",
        min_spend=2500,
        min_qty=3 * ONE,
    )
    assert "$25.00+ & 3+ items" in pct.summary_text()

    amt = Promotion(
        id=2,
        name="Big Basket $",
        active=True,
        rule_type="amount",
        discount_amount=500,
        target_kind="category",
        target_value="Bakery",
        min_spend=1500,
        min_qty=2 * ONE,
    )
    assert "$15.00+ & 2+ items" in amt.summary_text()

    spend_only = Promotion(
        id=3,
        name="Spend Only",
        active=True,
        rule_type="percent",
        discount_points=1000,
        target_kind="all",
        min_spend=2000,
    )
    assert "($20.00+)" in spend_only.summary_text()
    assert "+ items" not in spend_only.summary_text()

    qty_only = Promotion(
        id=4,
        name="Qty Only",
        active=True,
        rule_type="amount",
        discount_amount=300,
        target_kind="all",
        min_qty=4 * ONE,
    )
    assert "(4+ items)" in qty_only.summary_text()


def test_next_schedule_boundary_computes_exact_transition_times() -> None:
    from napos.domain.promotions import next_schedule_boundary

    now = datetime(2026, 6, 10, 14, 59, 30)
    always_on = Promotion(id=1, name="Always", active=True, rule_type="percent", discount_points=1000)
    paused = Promotion(
        id=2,
        name="Paused",
        active=False,
        rule_type="percent",
        discount_points=1000,
        start_time="15:00",
        end_time="16:00",
    )
    assert next_schedule_boundary((always_on, paused), now) is None

    happy = Promotion(
        id=3,
        name="Happy Hour",
        active=True,
        rule_type="percent",
        discount_points=2000,
        start_time="15:00",
        end_time="16:00",
    )
    assert next_schedule_boundary((happy,), now) == datetime(2026, 6, 10, 15, 0, 0)
    assert next_schedule_boundary((happy,), datetime(2026, 6, 10, 15, 0, 0)) == datetime(2026, 6, 10, 16, 0, 0)
    assert next_schedule_boundary((happy,), datetime(2026, 6, 10, 16, 0, 0)) == datetime(2026, 6, 11, 15, 0, 0)

    day_only = Promotion(
        id=4,
        name="Thursday Deal",
        active=True,
        rule_type="percent",
        discount_points=1000,
        days=(3,),
    )
    assert next_schedule_boundary((day_only,), now) == datetime(2026, 6, 11, 0, 0, 0)
