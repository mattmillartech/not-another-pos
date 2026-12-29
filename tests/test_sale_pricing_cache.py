"""Tests for Sale pricing snapshot caching, invalidation, and shares() fast-paths."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from napos.domain.discount import Discount, shares
from napos.domain.money import ONE
from napos.domain.refunds import CARDS, Method
from napos.domain.sale import Line, Product, Sale
from napos.domain.tax import TaxRate, TaxSettings
from napos.ui.controller import Controller

TAX = TaxSettings(
    enabled=True,
    included=False,
    rates=(TaxRate("standard", "Standard", 1000),),
    default="standard",
)
TAX_INCLUDED = TaxSettings(
    enabled=True,
    included=True,
    rates=(TaxRate("standard", "Standard", 1000),),
    default="standard",
)
BREAD = Product("bread", "Bread", 650, "Food", tax="standard", eligible=frozenset({"Voucher"}))
TEA = Product("tea", "Tea", 333, "Food", tax="standard")
CHEESE = Product("cheese", "Cheese", 1200, "Food", weighed=True, unit="kg", tax="standard")


def _uncached_pricing(sale: Sale) -> tuple[list[Line], int, int, int, int, int]:
    """Recompute pricing from scratch on a fresh Sale copy for exact cent-level comparison."""
    fresh = Sale(
        cash_step=sale.cash_step,
        tax=sale.tax,
        lines=[replace(line) for line in sale.lines],
        payments=list(sale.payments),
        rounding=sale.rounding,
        pending=sale.pending,
        methods=dict(sale.methods),
        discount=sale.discount,
        expected=sale.expected,
        note=sale.note,
        customer_id=sale.customer_id,
        customer_name=sale.customer_name,
        tax_exempt=sale.tax_exempt,
        tax_exempt_reason=sale.tax_exempt_reason,
        tax_exempt_ref=sale.tax_exempt_ref,
        tax_exempt_by=sale.tax_exempt_by,
    )
    return (
        fresh.priced(),
        fresh.total,
        fresh.tax_total,
        fresh.tax_added,
        fresh.tax_included,
        fresh.discount_total,
    )


def _assert_matches_uncached(sale: Sale) -> None:
    expected = _uncached_pricing(sale)
    actual = (
        sale.priced(),
        sale.total,
        sale.tax_total,
        sale.tax_added,
        sale.tax_included,
        sale.discount_total,
    )
    assert actual == expected


def test_shares_fast_paths_skip_sorting_when_off_or_spare_is_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    sort_calls = 0
    real_sorted = sorted

    def counting_sorted(*args: Any, **kwargs: Any) -> list[Any]:
        nonlocal sort_calls
        sort_calls += 1
        return real_sorted(*args, **kwargs)

    monkeypatch.setattr("builtins.sorted", counting_sorted)

    assert shares(0, [100, 200, 300]) == [0, 0, 0]
    assert shares(0, []) == []
    assert shares(50, [0, 0, 0]) == [0, 0, 0]
    # Exact division: spare == 0, so sorted() is skipped.
    assert shares(60, [100, 200, 300]) == [10, 20, 30]
    assert sort_calls == 0

    # Non-zero remainder: spare > 0, so sorted() runs once.
    assert shares(1, [49, 1, 50]) == [0, 0, 1]
    assert sort_calls == 1


def test_pricing_cache_hits_on_repeated_reads_and_derived_properties(monkeypatch: pytest.MonkeyPatch) -> None:
    sale = Sale(tax=TAX, methods={"Voucher": Method("Voucher", 500, restricted=True, same_form=True)})
    sale.add(BREAD)
    sale.add(TEA)
    sale.set_discount(Discount("Admin", points=1000))

    computes = 0
    orig = Sale._compute_pricing

    def counting_compute(self: Sale):  # type: ignore[no-untyped-def]
        nonlocal computes
        computes += 1
        return orig(self)

    monkeypatch.setattr(Sale, "_compute_pricing", counting_compute)

    _ = sale.priced()
    _ = sale.total
    _ = sale.tax_total
    _ = sale.tax_added
    _ = sale.tax_included
    _ = sale.discount_total
    _ = sale.due
    _ = sale.cash_due
    _ = sale.complete
    _ = sale.mismatch
    _ = sale.overpaid_by
    _ = sale.reversible
    _ = sale.due_for("Voucher")

    assert computes == 1
    _assert_matches_uncached(sale)


def test_priced_returns_fresh_list_copy() -> None:
    sale = Sale(tax=TAX)
    sale.add(BREAD)
    first = sale.priced()
    original_total = sale.total
    first.clear()

    second = sale.priced()
    assert len(second) == 1
    assert sale.total == original_total


def test_fast_path_clears_stale_line_off_when_undiscounted() -> None:
    stale_line = Line(BREAD, ONE, tax_points=1000, off=50)
    sale = Sale(tax=TAX, lines=[stale_line])
    priced = sale.priced()
    assert priced[0].off == 0
    _assert_matches_uncached(sale)


def test_dataclass_invariants_and_list_type() -> None:
    a = Sale(tax=TAX)
    b = Sale(tax=TAX)
    a.add(BREAD)
    b.add(BREAD)
    assert isinstance(a.lines, list)
    # Populate cache on `a` only.
    _ = a.total
    assert a == b
    assert "_pricing_cache" not in repr(a)

    copied = replace(a)
    assert copied == a
    assert isinstance(copied.lines, list)
    assert copied._pricing_cache is None


def test_every_sale_mutation_method_invalidates_cache() -> None:
    sale = Sale(tax=TAX)
    sale.add(BREAD)
    _ = sale.total
    _assert_matches_uncached(sale)

    # add (in-place quantity merge)
    sale.add(BREAD)
    assert sale._pricing_cache is None
    _assert_matches_uncached(sale)

    # add (new line)
    sale.add(TEA)
    assert sale._pricing_cache is None
    _assert_matches_uncached(sale)

    # add_custom
    sale.add_custom(500, "Delivery", tax="standard")
    assert sale._pricing_cache is None
    _assert_matches_uncached(sale)

    # add_gift_card
    sale.add_gift_card(2500, "GC-1000-2000")
    assert sale._pricing_cache is None
    _assert_matches_uncached(sale)

    # add_weighed
    sale.add_weighed(CHEESE, 500, tare_weight=50, tare_source="manual")
    assert sale._pricing_cache is None
    _assert_matches_uncached(sale)

    # set_discount
    sale.set_discount(Discount("Admin", points=1000))
    assert sale._pricing_cache is None
    _assert_matches_uncached(sale)

    # set_line_note
    sale.set_line_note(0, "Sliced")
    assert sale._pricing_cache is None
    assert sale.priced()[0].note == "Sliced"
    _assert_matches_uncached(sale)

    # set_tax_exempt
    sale.set_tax_exempt(True, reason="Charity", ref="CERT-1", by="Alex")
    assert sale._pricing_cache is None
    assert sale.tax_total == 0
    _assert_matches_uncached(sale)

    # set_tax_exempt (False)
    sale.set_tax_exempt(False)
    assert sale._pricing_cache is None
    assert sale.tax_total > 0
    _assert_matches_uncached(sale)

    # set_line_tax_exempt
    sale.set_line_tax_exempt(0, True, reason="Resale", ref="R-1", by="Alex")
    assert sale._pricing_cache is None
    _assert_matches_uncached(sale)

    # set_line_discount
    sale.set_line_discount(1, "percent", 2000, "Admin")
    assert sale._pricing_cache is None
    _assert_matches_uncached(sale)

    # allow_again
    sale.set_tax_exempt(True, reason="Charity", ref="CERT-1", by="Alex")
    _ = sale.total
    sale.allow_again("Sam")
    assert sale._pricing_cache is None
    assert sale.priced()[0].tax_exempt_by == "Sam"
    _assert_matches_uncached(sale)
    sale.set_tax_exempt(False)
    _ = sale.total

    # set_quantity (piece)
    sale.set_quantity(0, 3 * ONE)
    assert sale._pricing_cache is None
    _assert_matches_uncached(sale)

    # set_quantity (weighed)
    weighed_idx = next(i for i, line in enumerate(sale.lines) if line.product.weighed)
    sale.set_quantity(weighed_idx, 750)
    assert sale._pricing_cache is None
    _assert_matches_uncached(sale)

    # remove
    sale.remove(1)
    assert sale._pricing_cache is None
    _assert_matches_uncached(sale)


def test_direct_field_assignments_invalidate_cache() -> None:
    sale = Sale(tax=TAX)
    sale.add(BREAD)
    _ = sale.total

    sale.discount = Discount("Admin", amount=100)
    assert sale._pricing_cache is None
    _assert_matches_uncached(sale)

    sale.tax_exempt = True
    assert sale._pricing_cache is None
    _assert_matches_uncached(sale)

    sale.tax_exempt_reason = "Resale"
    assert sale._pricing_cache is None
    assert sale.priced()[0].tax_exempt_reason == "Resale"

    sale.tax_exempt_ref = "REF-99"
    assert sale._pricing_cache is None
    assert sale.priced()[0].tax_exempt_ref == "REF-99"

    sale.tax_exempt_by = "Jordan"
    assert sale._pricing_cache is None
    assert sale.priced()[0].tax_exempt_by == "Jordan"

    # Re-assigning sale.lines from another Sale rebinds tracking to `sale`.
    other = Sale(tax=TAX)
    other.add(TEA)
    _ = other.total
    sale.lines = other.lines
    assert sale._pricing_cache is None
    assert isinstance(sale.lines, list)
    _assert_matches_uncached(sale)

    # Mutating sale.lines after re-assignment invalidates `sale`, not `other`.
    _ = sale.total
    sale.lines.append(Line(BREAD, ONE, tax_points=1000))
    assert sale._pricing_cache is None
    assert other._pricing_cache is not None
    _assert_matches_uncached(sale)


def test_in_place_lines_mutations_invalidate_cache() -> None:
    sale = Sale(tax=TAX_INCLUDED)
    line_a = Line(BREAD, ONE, tax_points=1000, tax_included=True)
    line_b = Line(TEA, ONE, tax_points=1000, tax_included=True)

    _ = sale.total
    sale.lines.append(line_a)
    assert sale._pricing_cache is None
    _assert_matches_uncached(sale)

    sale.lines.extend([line_b])
    assert sale._pricing_cache is None
    _assert_matches_uncached(sale)

    sale.lines.insert(0, replace(line_b))
    assert sale._pricing_cache is None
    _assert_matches_uncached(sale)

    sale.lines[0] = replace(line_a)
    assert sale._pricing_cache is None
    _assert_matches_uncached(sale)

    sale.lines[0:1] = [replace(line_b)]
    assert sale._pricing_cache is None
    _assert_matches_uncached(sale)

    sale.lines.reverse()
    assert sale._pricing_cache is None
    _assert_matches_uncached(sale)

    sale.lines.sort(key=lambda line: line.product.price)
    assert sale._pricing_cache is None
    _assert_matches_uncached(sale)

    sale.lines.pop()
    assert sale._pricing_cache is None
    _assert_matches_uncached(sale)

    sale.lines.remove(sale.lines[0])
    assert sale._pricing_cache is None
    _assert_matches_uncached(sale)

    sale.lines += [replace(line_a), replace(line_b)]
    assert sale._pricing_cache is None
    _assert_matches_uncached(sale)

    del sale.lines[0]
    assert sale._pricing_cache is None
    _assert_matches_uncached(sale)

    sale.lines.clear()
    assert sale._pricing_cache is None
    assert sale.total == 0
    _assert_matches_uncached(sale)


def test_direct_in_place_line_mutation_invalidates_pricing_cache() -> None:
    sale = Sale(tax=TAX)
    sale.add(BREAD)
    initial_total = sale.total
    sale.lines[0].quantity = 1500
    sale.lines[0].recompute_discount()
    assert sale.total != initial_total
    _assert_matches_uncached(sale)


def test_payment_only_mutations_do_not_invalidate_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    sale = Sale(
        tax=TAX,
        methods={"Voucher": Method("Voucher", 500, restricted=True, same_form=True)},
    )
    sale.add(BREAD, 2 * ONE)
    sale.add(TEA, 2 * ONE)
    sale.set_discount(Discount("Admin", points=1000))
    # Populate cache before taking any payments.
    expected_total = sale.total
    snapshot = sale._pricing_cache
    assert snapshot is not None

    computes = 0
    orig = Sale._compute_pricing

    def counting_compute(self: Sale):  # type: ignore[no-untyped-def]
        nonlocal computes
        computes += 1
        return orig(self)

    monkeypatch.setattr(Sale, "_compute_pricing", counting_compute)

    sale.pay_cash(100)
    sale.pay_exact(CARDS[0], 100)
    sale.start_card(CARDS[0], 100)
    sale.settle_card(False)
    sale.start_card(CARDS[0], 100)
    sale.settle_card(True)
    sale.pay_other("Voucher", 500)
    sale.pay_gift_card("GC-1000-2000", 100, balance=1000)
    sale.pay_invoice(100, "Acme Co")
    assert sale.reversible
    sale.reverse_payments()
    assert sale.total == expected_total
    assert sale._pricing_cache is snapshot
    assert computes == 0


@pytest.mark.parametrize("with_discount", [False, True])
@pytest.mark.parametrize("screen", ["sell", "pay"])
def test_controller_render_pass_computes_pricing_at_most_once(
    app: Any,
    monkeypatch: pytest.MonkeyPatch,
    with_discount: bool,
    screen: str,
) -> None:
    controller = Controller()
    controller.start("Alex")
    for i in range(50):
        controller.sale.add(
            Product(
                key=f"p-{i}",
                name=f"Product {i}",
                price=199 + (i * 29) % 500,
                category="Food",
                tax="standard" if i % 2 else "none",
            )
        )
    if with_discount:
        controller.sale.set_discount(Discount("Admin", points=1000))
    if screen == "pay":
        controller.go("pay")

    computes = 0
    orig = Sale._compute_pricing

    def counting_compute(self: Sale):  # type: ignore[no-untyped-def]
        nonlocal computes
        computes += 1
        return orig(self)

    monkeypatch.setattr(Sale, "_compute_pricing", counting_compute)

    # First render pass after basket change: at most 1 pricing computation.
    controller.sale._invalidate_pricing()
    _ = controller.view
    _ = controller.cart
    _ = controller.customer
    assert computes == 1

    # Repeated render pass without edits: 0 pricing computations.
    computes = 0
    _ = controller.view
    _ = controller.cart
    _ = controller.customer
    assert computes == 0

    if screen == "pay":
        # Payment update on Pay screen does not recompute pricing.
        controller.sale.pay_cash(100)
        _ = controller.view
        _ = controller.cart
        _ = controller.customer
        assert computes == 0


def test_returned_lines_are_independent_of_the_basket_and_cache() -> None:
    sale = Sale(tax=TAX)
    sale.add(BREAD)
    before = sale.total
    sale.priced()[0].quantity *= 2
    assert sale.lines[0].quantity == ONE
    assert sale.priced()[0].quantity == ONE
    assert sale.total == before
    other = sale.lines
    other *= 2
    assert sale.total == before * 2
