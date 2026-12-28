"""Checkout tax-exemption override: domain math, persistence, reports, receipts, and UI."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import pytest
from PySide6.QtGui import QGuiApplication
from ui_helpers import ScreenHarness

from napos.data import database
from napos.data.database import MIGRATIONS, connect
from napos.data.reports import Reach, ReportStore
from napos.data.store import Store
from napos.domain.discount import Discount
from napos.domain.money import ONE
from napos.domain.receipt import format_receipt
from napos.domain.sale import Product, Sale
from napos.domain.shop import ShopProfile
from napos.domain.tax import NO_TAX, TaxRate, TaxSettings
from napos.ui.controller import TAX_EXEMPT_REASONS, Controller


def _tax_added() -> TaxSettings:
    return TaxSettings(enabled=True, included=False, rates=(TaxRate("std", "Sales tax", 1000),), default="std")


def _tax_included() -> TaxSettings:
    return TaxSettings(enabled=True, included=True, rates=(TaxRate("gst", "GST", 1000),), default="gst")


def _candle() -> Product:
    return Product("candle", "Candle", 1399, "Gifts")


def _tea() -> Product:
    return Product("tea", "Tea tin", 999, "Gifts")


def _soap() -> Product:
    return Product("soap", "Soap bar", 599, "Gifts")


def _apples() -> Product:
    return Product("apples", "Apples", 400, "Produce", weighed=True, unit="kg")


def _untaxed() -> Product:
    return Product("bread", "Bread", 500, "Bakery", tax=NO_TAX)


# ----- Domain tests -----


def test_cart_tax_exempt_recalculates_tax_added_and_restores_exact_rates() -> None:
    sale = Sale(tax=_tax_added())
    sale.add(_candle())
    sale.add(_tea())
    sale.add(_soap())
    assert sale.subtotal == 2997
    assert sale.tax_added == 300
    assert sale.total == 3297

    sale.set_tax_exempt(True, "Charity / non-profit", "501(c)(3) #84-2190", "Alex")
    assert sale.tax_exempt is True
    assert sale.tax_exempt_reason == "Charity / non-profit"
    assert sale.tax_exempt_ref == "501(c)(3) #84-2190"
    assert sale.tax_exempt_by == "Alex"
    assert sale.tax_total == 0
    assert sale.tax_added == 0
    assert sale.total == 2997
    # Original tax rates remain on each line so clearing restores exact values.
    assert all(line.tax_points == 1000 and not line.tax_included for line in sale.lines)

    sale.set_tax_exempt(False)
    assert sale.tax_exempt is False
    assert sale.tax_exempt_reason == ""
    assert sale.tax_exempt_ref == ""
    assert sale.tax_exempt_by == ""
    assert sale.tax_added == 300
    assert sale.total == 3297


def test_cart_tax_exempt_strips_tax_included_and_preserves_discount_sharing() -> None:
    sale = Sale(tax=_tax_included())
    item = Product("mug", "Mug", 1100, "Gifts")
    sale.add(item)
    assert sale.tax_included == 100
    assert sale.total == 1100

    sale.set_tax_exempt(True, "School / government", "GOV-42", "Alex")
    assert sale.tax_total == 0
    assert sale.tax_included == 0
    assert sale.total == 1000

    # With a 10% whole-sale discount on $11.00 -> $9.90 tax-included -> strip 10% included ($0.90) -> $9.00
    sale.set_discount(Discount("Admin", points=1000))
    assert sale.tax_total == 0
    assert sale.total == 900

    sale.set_tax_exempt(False)
    assert sale.tax_included == 90
    assert sale.total == 990


def test_per_line_tax_exempt_and_merge_separation() -> None:
    sale = Sale(tax=_tax_added())
    sale.add(_candle())
    sale.add(_tea())
    assert sale.tax_added == 240  # 140 + 100
    assert sale.total == 2638

    sale.set_line_tax_exempt(0, True)
    assert sale.tax_added == 100
    assert sale.total == 2498
    assert sale.lines[0].tax_points == 1000

    # Adding the same product again creates a separate non-exempt line instead of merging.
    sale.add(_candle())
    assert len(sale.lines) == 3
    assert sale.lines[0].tax_exempt is True
    assert sale.lines[2].tax_exempt is False
    assert sale.tax_added == 240

    # Clearing line exemption restores original tax.
    sale.set_line_tax_exempt(0, False)
    assert sale.tax_added == 380


def test_tax_exempt_rejected_when_sale_frozen() -> None:
    sale = Sale(tax=_tax_added())
    sale.add(_candle())
    sale.pay_cash(500)
    assert sale.frozen is True

    with pytest.raises(ValueError, match="frozen"):
        sale.set_tax_exempt(True, "Reseller")
    with pytest.raises(ValueError, match="frozen"):
        sale.set_line_tax_exempt(0, True)


# ----- Database migration, persistence, and reports -----


def test_migration_33_to_34_adds_tax_exempt_columns(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_path = tmp_path / "till.db"
    key = b"\x07" * 32
    with monkeypatch.context() as old:
        old.setattr(database, "MIGRATIONS", MIGRATIONS[:33])
        db = connect(db_path, key)
        db.execute(
            "INSERT INTO sale (id, checkout, at, clerk, total, rounding) VALUES (1, 'c1', '2026-01-01T10:00:00+00:00', 'Alex', 1000, 0)"
        )
        db.execute(
            "INSERT INTO sale_line (sale_id, position, product_key, name, price, unit, quantity, net,"
            " typed_weight, eligible, tax_points, tax, tax_included)"
            " VALUES (1, 0, 'p1', 'Item', 1000, '', 1000, 1000, 0, '', 0, 0, 0)"
        )
        db.commit()
        db.close()

    upgraded = connect(db_path, key)
    try:
        assert upgraded.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)
        sale_row = upgraded.execute(
            "SELECT tax_exempt, tax_exempt_reason, tax_exempt_ref, tax_exempt_by FROM sale WHERE id = 1"
        ).fetchone()
        assert sale_row == (0, "", "", "")
        line_row = upgraded.execute("SELECT tax_exempt FROM sale_line WHERE sale_id = 1").fetchone()
        assert line_row == (0,)
    finally:
        upgraded.close()


def test_store_round_trips_tax_exempt_for_sales_parked_pending_and_reports(tmp_path: Path) -> None:
    db = connect(tmp_path / "till.db", b"\x09" * 32)
    try:
        store = Store(db, clock=lambda: "2026-12-28T10:00:00+00:00")
        reports = ReportStore(store)

        # 1. Parked cart round-trip (cart-level + per-line)
        parked_sale = Sale(tax=_tax_included())
        mug = Product("mug", "Mug", 1100, "Gifts")
        parked_sale.add(mug)
        parked_sale.set_tax_exempt(True, "Charity / non-profit", "CERT-9", "Alex")
        held = store.park_cart("Alex", parked_sale, "chk-park")
        assert held.tax_exempt is True
        assert held.tax_exempt_reason == "Charity / non-profit"
        assert held.tax_exempt_ref == "CERT-9"
        assert held.tax_exempt_by == "Alex"
        assert held.total == 1000

        resumed, _ = store.resume_cart(held.id)
        assert resumed.tax_exempt is True
        assert resumed.tax_exempt_reason == "Charity / non-profit"
        assert resumed.tax_exempt_ref == "CERT-9"
        assert resumed.total == 1000

        # 2. Pending checkout round-trip (crash recovery)
        pending_sale = Sale(tax=_tax_added())
        pending_sale.add(_candle())
        pending_sale.add(_tea())
        pending_sale.set_line_tax_exempt(0, True)
        pending_sale.set_tax_exempt(True, "Reseller", "RES-77", "Alex")
        pending_sale.pay_cash(1000)
        store.save_pending("chk-pend", "Alex", pending_sale)

        recovered = store.pending_checkouts()
        assert len(recovered) == 1
        rec_sale = recovered[0].sale
        assert rec_sale.tax_exempt is True
        assert rec_sale.tax_exempt_reason == "Reseller"
        assert rec_sale.tax_exempt_ref == "RES-77"
        assert rec_sale.tax_exempt_by == "Alex"
        assert rec_sale.lines[0].tax_exempt is True
        assert rec_sale.lines[1].tax_exempt is False
        assert rec_sale.mismatch is False
        assert rec_sale.total == 2398

        # 3. Completed sale + SavedReceipt + ReportStore.entries
        sale = Sale(tax=_tax_included())
        sale.add(mug)  # $11.00 tax-included -> $10.00 when exempt
        sale.add(_untaxed())  # $5.00 naturally non-taxable
        sale.set_line_tax_exempt(0, True)
        sale.set_tax_exempt(True, "School / government", "SCH-12", "Alex")
        sale.pay_cash(sale.cash_due)
        number = store.save_sale("chk-sale", "Alex", sale)

        saved = store.sale_receipt(number)
        assert saved.tax_exempt is True
        assert saved.tax_exempt_reason == "School / government"
        assert saved.tax_exempt_ref == "SCH-12"
        assert saved.tax_exempt_by == "Alex"
        assert saved.tax_total == 0
        assert saved.total == 1500

        # Also save a non-exempt sale with an untaxed item so reports distinguish them.
        normal = Sale(tax=_tax_included())
        normal.add(_untaxed())
        normal.pay_cash(normal.cash_due)
        store.save_sale("chk-normal", "Alex", normal)

        entries = reports.entries(Reach())
        assert len(entries) == 3
        assert entries[0].name == "Mug"
        assert entries[0].tax_exempt is True
        assert entries[0].gross == 1000
        assert entries[0].discounts == 0
        assert entries[0].tax == 0
        assert entries[0].total == 1000
        assert entries[1].tax_exempt is True  # whole-sale exempt propagated
        assert entries[2].name == "Bread"
        assert entries[2].tax_exempt is False  # naturally non-taxable, not an override
    finally:
        db.close()


# ----- Receipt formatting -----


def test_format_receipt_tax_exempt_variants() -> None:
    shop = ShopProfile(name="Demo Stall")
    base = format_receipt(
        shop,
        number=1,
        clerk="Alex",
        when="2026-12-28 10:00",
        lines=("Candle  × 1  $13.99",),
        total=1399,
        payments=(("Cash", 1400, ""),),
    )
    assert not any("Tax-exempt" in line for line in base)

    with_both = format_receipt(
        shop,
        number=2,
        clerk="Alex",
        when="2026-12-28 10:00",
        lines=("Candle  × 1  $13.99",),
        total=1399,
        payments=(("Cash", 1400, ""),),
        tax_exempt=True,
        tax_exempt_reason="Charity / non-profit",
        tax_exempt_ref="501(c)(3) #84-2190",
    )
    assert "Tax-exempt  Charity / non-profit (501(c)(3) #84-2190)" in with_both

    reason_only = format_receipt(
        shop,
        number=3,
        clerk="Alex",
        when="2026-12-28 10:00",
        lines=("Candle  × 1  $13.99",),
        total=1399,
        payments=(("Cash", 1400, ""),),
        tax_exempt=True,
        tax_exempt_reason="Reseller",
    )
    assert "Tax-exempt  Reseller" in reason_only


# ----- Controller & QML UI tests -----


def test_controller_tax_exempt_flow_and_receipt_and_parked_resume(qt_app: QGuiApplication) -> None:
    assert qt_app
    controller = Controller()
    try:
        controller.start("Alex")
        controller.till.set_tax(_tax_added())
        controller.sale.tax = controller.till.tax

        controller.tap("coffee")
        before_total = controller.sale.total
        assert controller.sale.tax_added > 0

        controller.openTaxExempt()
        v = cast(dict[str, Any], controller.view)
        assert v["taxExemptOpen"] is True
        assert v["taxExemptPanel"]["open"] is True
        assert v["taxExemptPanel"]["reason"] == TAX_EXEMPT_REASONS[0]
        assert v["taxExemptPanel"]["hasRemoved"] is True

        controller.selectTaxExemptReason("Reseller")
        controller.editTaxExemptRef()
        assert cast(dict[str, Any], controller.view)["naming"]["title"] == "Certificate / ID"
        for ch in "RES-101":
            controller.nameKey(ch)
        controller.nameOk()
        assert cast(dict[str, Any], controller.view)["taxExemptPanel"]["ref"] == "RES-101"

        controller.applyTaxExempt()
        v = cast(dict[str, Any], controller.view)
        assert v["taxExemptOpen"] is False
        assert v["taxExempt"] is True
        assert "Exempt" in v["taxText"]
        assert "$0.00" in v["taxText"]
        assert controller.sale.total < before_total

        # Park and resume preserves tax exemption.
        controller.holdCart()
        assert controller.sale.tax_exempt is False
        parked_id = controller.till.parked[0].id
        controller.toggleParked()
        controller.resumeParked(parked_id)
        assert controller.sale.tax_exempt is True
        assert controller.sale.tax_exempt_reason == "Reseller"
        assert controller.sale.tax_exempt_ref == "RES-101"

        # Restore tax and undo restores exemption.
        controller.openTaxExempt()
        controller.clearTaxExempt()
        assert controller.sale.tax_exempt is False
        assert controller.sale.total == before_total
        controller.undo()
        assert controller.sale.tax_exempt is True
        assert controller.sale.tax_exempt_reason == "Reseller"

        # Complete sale and verify receipt and reprinted receipt include Tax-exempt summary.
        controller.go("pay")
        controller.quickCash(0)
        controller.acceptCash()
        assert any("Tax-exempt  Reseller (RES-101)" in line for line in controller._last_receipt)
        reprinted = controller._receipt_for_saved(controller.till.store.sale_receipt(1))
        assert any("Tax-exempt  Reseller (RES-101)" in line for line in reprinted)
    finally:
        controller.close()


def test_controller_line_tax_exempt_piece_and_weighed(qt_app: QGuiApplication) -> None:
    assert qt_app
    controller = Controller()
    try:
        controller.start("Alex")
        controller.till.set_tax(_tax_added())
        controller.sale.tax = controller.till.tax

        # Piece item
        controller.tap("coffee")
        tax_before = controller.sale.tax_added
        assert tax_before > 0
        controller.typeQuantity(0)
        w = cast(dict[str, Any], controller.weighing)
        assert w["canToggleTax"] is True
        assert w["taxExempt"] is False

        controller.toggleLineTaxExempt()
        assert controller.sale.lines[0].tax_exempt is True
        assert controller.sale.tax_added == 0
        assert cast(dict[str, Any], controller.weighing)["taxExempt"] is True
        assert "Tax exempt" in cast(dict[str, Any], controller.view)["cart"][0]["detail"]
        controller.cancelEntry()

        # Weighed item
        controller.sale.add(_apples(), ONE)
        weighed_idx = len(controller.sale.lines) - 1
        assert controller.sale.lines[weighed_idx].tax_points == 1000
        assert controller.sale.tax_added == 40
        controller.typeQuantity(weighed_idx)
        controller.toggleLineTaxExempt()
        assert controller.sale.lines[weighed_idx].tax_exempt is True
        assert controller.sale.tax_added == 0
        controller.cancelEntry()
    finally:
        controller.close()


def test_qml_tax_exemption_panel_renders_without_overlap_or_clipping(
    qt_app: QGuiApplication, qt_messages: list[str]
) -> None:
    assert qt_app
    shop = ScreenHarness(messages=qt_messages, start_clerk="Alex")
    try:
        shop.app.till.set_tax(_tax_added())
        shop.app.sale.tax = shop.app.till.tax
        shop.app.tap("coffee")
        shop.app.tap("pie")
        tax_btn = max((w for w in shop.words() if w.text == "Tax"), key=lambda w: w.at.y())
        from ui_helpers import tap as tap_point

        tap_point(shop.view, int(tax_btn.at.center().x()), int(tax_btn.at.center().y()))
        assert cast(dict[str, Any], shop.app.view)["taxExemptOpen"] is True

        # Select a reason and apply via QML buttons.
        shop.tap("Reseller")
        assert cast(dict[str, Any], shop.app.view)["taxExemptPanel"]["reason"] == "Reseller"
        words = shop.words()
        assert any(w.text == "Tax exemption" and not w.cut for w in words)
        assert any(w.text == "Apply tax-exempt" and not w.cut for w in words)
        assert any(w.text == "Restore tax" and not w.cut for w in words)

        shop.tap("Apply tax-exempt")
        assert shop.app.sale.tax_exempt is True
        assert shop.app.sale.tax_exempt_reason == "Reseller"
        assert not qt_messages
    finally:
        shop.close()
