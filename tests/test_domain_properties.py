"""Hypothesis property tests for pure-Python financial domain invariants.

Covers money, tax, discount, refunds, sale pricing, and report aggregation/reconciliation.
"""

from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_UP, Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from napos.domain.discount import PERCENT_POINTS, STAFF, Discount, shares
from napos.domain.money import CASH_STEPS, ONE, line_total, money, parse_decimal, quantity_text, round_cash
from napos.domain.refunds import CASH, Method, SoldLine, Tender, line_refund, plan_refund
from napos.domain.reports import (
    DEFAULT_COLUMNS,
    GROUPS,
    SALES,
    Payments,
    Way,
    reconcile,
    returned,
    sales_table,
    sold,
    step_month,
)
from napos.domain.sale import Product, Sale
from napos.domain.tax import NO_TAX, TaxRate, TaxSettings, tax_on

# ----- money.py -----


@given(
    price=st.integers(min_value=0, max_value=10_000_000),
    quantity=st.integers(min_value=0, max_value=1_000_000),
)
def test_line_total_matches_decimal_half_up_and_bounds(price: int, quantity: int) -> None:
    result = line_total(price, quantity)
    expected = int((Decimal(price) * Decimal(quantity) / Decimal(ONE)).quantize(Decimal(1), rounding=ROUND_HALF_UP))
    assert result == expected
    assert result >= 0


@given(
    price=st.integers(min_value=0, max_value=1_000_000),
    q1=st.integers(min_value=0, max_value=500_000),
    q2=st.integers(min_value=0, max_value=500_000),
)
def test_line_total_is_monotonic_in_quantity_and_exact_for_whole_units(price: int, q1: int, q2: int) -> None:
    lo, hi = sorted((q1, q2))
    assert line_total(price, lo) <= line_total(price, hi)
    units = lo // ONE
    assert line_total(price, units * ONE) == price * units


@given(
    cents=st.integers(min_value=0, max_value=10_000_000),
    step=st.sampled_from(CASH_STEPS),
)
def test_round_cash_invariants(cents: int, step: int) -> None:
    rounded = round_cash(cents, step)
    assert rounded % step == 0
    assert abs(rounded - cents) <= step // 2
    assert round_cash(rounded, step) == rounded
    if step == 1:
        assert rounded == cents


@given(
    c1=st.integers(min_value=0, max_value=1_000_000),
    c2=st.integers(min_value=0, max_value=1_000_000),
    step=st.sampled_from(CASH_STEPS),
)
def test_round_cash_is_monotonic(c1: int, c2: int, step: int) -> None:
    lo, hi = sorted((c1, c2))
    assert round_cash(lo, step) <= round_cash(hi, step)


@given(quantity=st.integers(min_value=0, max_value=10_000_000))
def test_quantity_text_round_trips_through_parse_decimal(quantity: int) -> None:
    text = quantity_text(quantity)
    assert parse_decimal(text, 3) == quantity
    assert not text.startswith("-")


@given(cents=st.integers(min_value=-10_000_000, max_value=10_000_000))
def test_money_formatting_preserves_sign_and_cents(cents: int) -> None:
    formatted = money(cents)
    assert formatted.startswith("-$") if cents < 0 else formatted.startswith("$")
    digits = formatted.lstrip("-$").replace(",", "")
    assert parse_decimal(digits, 2) == abs(cents)


# ----- tax.py -----


@given(
    amount=st.integers(min_value=0, max_value=10_000_000),
    points=st.integers(min_value=0, max_value=50_000),
    included=st.booleans(),
)
def test_tax_on_matches_decimal_half_up_and_bounds(amount: int, points: int, included: bool) -> None:
    result = tax_on(amount, points, included)
    assert result >= 0
    if amount == 0 or points == 0:
        assert result == 0
    if included:
        assert result <= amount
        net = int(
            (Decimal(amount) * Decimal(10000) / Decimal(10000 + points)).quantize(Decimal(1), rounding=ROUND_HALF_UP)
        )
        assert result == amount - net
    else:
        expected = int(
            (Decimal(amount) * Decimal(points) / Decimal(10000)).quantize(Decimal(1), rounding=ROUND_HALF_UP)
        )
        assert result == expected


@given(
    a1=st.integers(min_value=0, max_value=1_000_000),
    a2=st.integers(min_value=0, max_value=1_000_000),
    points=st.integers(min_value=0, max_value=25_000),
    included=st.booleans(),
)
def test_tax_on_is_monotonic_in_amount(a1: int, a2: int, points: int, included: bool) -> None:
    lo, hi = sorted((a1, a2))
    assert tax_on(lo, points, included) <= tax_on(hi, points, included)


@given(
    enabled=st.booleans(),
    included=st.booleans(),
    points=st.integers(min_value=0, max_value=25_000),
)
def test_tax_settings_rate_for_respects_enabled_and_no_tax(enabled: bool, included: bool, points: int) -> None:
    rate = TaxRate("std", "Standard", points)
    settings = TaxSettings(enabled=enabled, included=included, rates=(rate,), default="std")
    assert settings.rate_for(NO_TAX) is None
    if enabled:
        assert settings.rate_for("") == rate
        assert settings.rate_for("std") == rate
    else:
        assert settings.rate_for("") is None
        assert settings.rate_for("std") is None


# ----- discount.py -----


@given(
    points=st.integers(min_value=1, max_value=PERCENT_POINTS),
    total=st.integers(min_value=0, max_value=10_000_000),
)
def test_percentage_discount_off_bounds_and_full_percent(points: int, total: int) -> None:
    discount = Discount("Promo", points=points)
    off = discount.off(total)
    assert 0 <= off <= total
    if points == PERCENT_POINTS:
        assert off == total


@given(
    amount=st.integers(min_value=1, max_value=10_000_000),
    total=st.integers(min_value=0, max_value=10_000_000),
)
def test_fixed_discount_off_never_exceeds_total(amount: int, total: int) -> None:
    discount = Discount("Promo", amount=amount)
    off = discount.off(total)
    assert off == min(amount, total)
    assert 0 <= off <= total


@given(
    totals=st.lists(st.integers(min_value=0, max_value=100_000), min_size=1, max_size=20),
    ratio=st.floats(min_value=0.0, max_value=1.0, allow_nan=False, allow_infinity=False),
)
def test_shares_conserves_discount_and_never_exceeds_line_total(totals: list[int], ratio: float) -> None:
    whole = sum(totals)
    off = round(whole * ratio)
    result = shares(off, totals)
    assert len(result) == len(totals)
    assert all(part >= 0 for part in result)
    if whole == 0:
        assert result == [0] * len(totals)
    else:
        assert sum(result) == off
        assert all(part <= total for part, total in zip(result, totals, strict=True))


# ----- refunds.py -----


@given(
    net=st.integers(min_value=0, max_value=1_000_000),
    pieces=st.integers(min_value=1, max_value=20),
    data=st.data(),
)
def test_line_refund_cumulative_partial_returns_equal_exact_net(net: int, pieces: int, data: st.DataObject) -> None:
    line = SoldLine(net=net, quantity=pieces * ONE)
    total_back = 0
    while line.returned < line.quantity:
        remaining = (line.quantity - line.returned) // ONE
        step = data.draw(st.integers(min_value=1, max_value=remaining)) * ONE
        back = line_refund(line, step)
        assert 0 <= back <= net - total_back
        total_back += back
        line = SoldLine(
            net=line.net,
            quantity=line.quantity,
            returned=line.returned + step,
            returned_amount=line.returned_amount + back,
        )
    assert total_back == net


@given(
    prices=st.lists(st.integers(min_value=1, max_value=50_000), min_size=1, max_size=6),
    quantities=st.lists(st.integers(min_value=1, max_value=5), min_size=1, max_size=6),
)
def test_plan_refund_full_cash_return_matches_total_paid(prices: list[int], quantities: list[int]) -> None:
    count = min(len(prices), len(quantities))
    lines = [SoldLine(net=prices[i] * quantities[i], quantity=quantities[i] * ONE) for i in range(count)]
    total = sum(line.net for line in lines)
    tenders = [Tender(Method(CASH), total)]
    plan = plan_refund(lines, tenders, [line.quantity for line in lines])
    assert plan.amount == total
    assert len(plan.choices) == 1
    assert plan.choices[0].money == total
    assert sum(part.amount for part in plan.choices[0].money_parts) == total


# ----- sale.py -----


@given(
    prices=st.lists(st.integers(min_value=0, max_value=50_000), min_size=1, max_size=8),
    quantities=st.lists(st.integers(min_value=1, max_value=5), min_size=1, max_size=8),
    tax_points=st.integers(min_value=0, max_value=2500),
    tax_included=st.booleans(),
    discount_points=st.integers(min_value=0, max_value=10_000),
    cash_step=st.sampled_from(CASH_STEPS),
    tax_exempt=st.booleans(),
)
def test_sale_pricing_and_tax_invariants(
    prices: list[int],
    quantities: list[int],
    tax_points: int,
    tax_included: bool,
    discount_points: int,
    cash_step: int,
    tax_exempt: bool,
) -> None:
    rate = TaxRate("std", "Standard", tax_points)
    tax_settings = TaxSettings(enabled=tax_points > 0, included=tax_included, rates=(rate,), default="std")
    sale = Sale(cash_step=cash_step, tax=tax_settings)
    count = min(len(prices), len(quantities))
    for idx in range(count):
        product = Product(f"p{idx}", f"Product {idx}", prices[idx], "Goods")
        sale.add(product, quantities[idx] * ONE)
    if discount_points > 0:
        sale.set_discount(Discount("Promo", points=discount_points))
    if tax_exempt:
        sale.set_tax_exempt(True, reason="Exempt")

    priced = sale.priced()
    assert sum(line.off for line in priced) == sale.discount_total
    assert sale.total == sum(line.gross for line in priced)
    assert sale.tax_total == sale.tax_added + sale.tax_included
    assert sale.total >= 0
    if tax_exempt:
        assert sale.tax_total == 0
    if not tax_included and not tax_exempt:
        assert sale.total == sale.subtotal - sale.discount_total + sale.tax_added
    assert sale.cash_due % cash_step == 0
    assert abs(sale.cash_due - sale.due) <= cash_step // 2


@given(
    prices=st.lists(st.integers(min_value=1, max_value=50_000), min_size=1, max_size=6),
    limit=st.integers(min_value=1, max_value=5000),
    whole_points=st.integers(min_value=1, max_value=5000),
)
def test_staff_discount_never_exceeds_allowance_on_any_line(prices: list[int], limit: int, whole_points: int) -> None:
    sale = Sale()
    for idx, price in enumerate(prices):
        sale.add(Product(f"p{idx}", f"Item {idx}", price, "Goods"), ONE)
    points = min(whole_points, limit)
    sale.set_discount(Discount(f"{STAFF}Alex", points=points))
    assert sale.staff_discounts_fit(limit)
    for line in sale.priced():
        assert line.off * PERCENT_POINTS <= line.shelf_total * limit


# ----- reports.py -----


@given(
    shelf=st.integers(min_value=0, max_value=100_000),
    discount_pct=st.integers(min_value=0, max_value=10_000),
    points=st.integers(min_value=0, max_value=2500),
    included=st.booleans(),
    cost=st.one_of(st.none(), st.integers(min_value=0, max_value=50_000)),
)
def test_sold_entry_preserves_exact_paid_identity(
    shelf: int, discount_pct: int, points: int, included: bool, cost: int | None
) -> None:
    off = (shelf * discount_pct + 5000) // 10000
    after_discount = shelf - off
    tax = tax_on(after_discount, points, included)
    paid = after_discount if included else after_discount + tax
    entry = sold(
        day=date(2026, 3, 15),
        clerk="Alex",
        key="item",
        name="Item",
        category="Goods",
        unit="",
        typed=False,
        quantity=ONE,
        shelf=shelf,
        paid=paid,
        tax=tax,
        points=points,
        included=included,
        cost=cost,
    )
    assert entry.gross - entry.discounts + entry.tax == paid
    assert entry.net == entry.gross - entry.discounts
    assert entry.total == paid


@given(
    rows=st.lists(
        st.tuples(
            st.sampled_from(["p1", "p2", "p3"]),
            st.sampled_from(["Food", "Drinks", ""]),
            st.sampled_from(["Farm", "Bakery", ""]),
            st.sampled_from(["Alex", "Sam"]),
            st.integers(min_value=0, max_value=23),
            st.integers(min_value=100, max_value=10_000),
            st.integers(min_value=0, max_value=2000),
            st.booleans(),
        ),
        min_size=1,
        max_size=15,
    )
)
def test_sales_table_totals_are_invariant_across_all_groupings(
    rows: list[tuple[str, str, str, str, int, int, int, bool]],
) -> None:
    entries = []
    total_sales = 0
    total_refunds = 0
    for key, category, supplier, clerk, hour, price, points, is_refund in rows:
        tax = tax_on(price, points, False)
        paid = price + tax
        if is_refund:
            entries.append(
                returned(
                    day=date(2026, 3, 15),
                    clerk=clerk,
                    key=key,
                    name=f"Name {key}",
                    category=category,
                    unit="",
                    typed=False,
                    quantity=ONE,
                    amount=paid,
                    tax=tax,
                    supplier=supplier,
                    hour=hour,
                )
            )
            total_refunds += paid
        else:
            entries.append(
                sold(
                    day=date(2026, 3, 15),
                    clerk=clerk,
                    key=key,
                    name=f"Name {key}",
                    category=category,
                    unit="",
                    typed=False,
                    quantity=ONE,
                    shelf=price,
                    paid=paid,
                    tax=tax,
                    points=points,
                    included=False,
                    supplier=supplier,
                    hour=hour,
                )
            )
            total_sales += paid

    paid_summary = Payments(
        ways=(Way(CASH, len(rows), total_sales, total_refunds),),
        sales=total_sales,
        refunds=total_refunds,
        settled=total_refunds,
    )
    check = reconcile(entries, paid_summary)
    assert check.missing == 0
    assert check.goods + check.rounding + check.forfeited == check.kept

    baseline_totals: tuple[int, ...] | None = None
    for group in GROUPS[SALES]:
        if group == "method":
            continue
        table = sales_table(group, DEFAULT_COLUMNS, entries, paid_summary)
        assert not table.problem
        money_totals = tuple(table.total[2:8])
        assert all(table.total[col] == sum(row[col] for row in table.rows) for col in range(2, 8))
        if baseline_totals is None:
            baseline_totals = money_totals
        else:
            assert money_totals == baseline_totals


@given(
    day=st.dates(min_value=date(2000, 1, 1), max_value=date(2099, 12, 31)),
    delta=st.integers(min_value=-36, max_value=36),
)
def test_step_month_calendar_invariants(day: date, delta: int) -> None:
    moved = step_month(day, delta)
    assert moved.year * 12 + moved.month == day.year * 12 + day.month + delta
    assert moved.day <= day.day
    if day.day <= 28:
        assert moved.day == day.day
        assert step_month(moved, -delta) == day


@pytest.mark.parametrize("bad", ["", "-1", "1.234", "abc", "1..2", " 1"])
def test_parse_decimal_rejects_invalid_inputs(bad: str) -> None:
    with pytest.raises(ValueError):
        parse_decimal(bad, 2)
