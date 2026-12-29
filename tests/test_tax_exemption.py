"""Checkout tax-exemption override: domain math, persistence, reports, receipts, and UI."""

from __future__ import annotations

import csv
import io
from datetime import datetime
from pathlib import Path
from typing import Any, cast

import pytest
from PySide6.QtGui import QGuiApplication
from ui_helpers import ScreenHarness, enter

from napos.data import database
from napos.data.database import MIGRATIONS, connect
from napos.data.reports import Reach, ReportStore
from napos.data.store import Store
from napos.domain.discount import Discount
from napos.domain.money import ONE
from napos.domain.receipt import ReceiptLine, format_receipt, format_receipt_line
from napos.domain.reports import COLUMNS, export_csv, sales_table
from napos.domain.sale import Product, Sale
from napos.domain.shop import ShopProfile
from napos.domain.tax import NO_TAX, TaxRate, TaxSettings
from napos.services.reports import ReportDesk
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

    sale.set_line_tax_exempt(0, True, "Reseller", "RES-7", "Owner")
    assert sale.tax_added == 100
    assert sale.total == 2498
    assert sale.lines[0].tax_points == 1000
    assert sale.lines[0].tax_exempt_reason == "Reseller"
    assert sale.lines[0].tax_exempt_ref == "RES-7"
    assert sale.lines[0].tax_exempt_by == "Owner"

    # Adding the same product again creates a separate non-exempt line instead of merging.
    sale.add(_candle())
    assert len(sale.lines) == 3
    assert sale.lines[0].tax_exempt is True
    assert sale.lines[2].tax_exempt is False
    assert sale.tax_added == 240

    # Clearing line exemption restores original tax and clears metadata.
    sale.set_line_tax_exempt(0, False)
    assert sale.tax_added == 380
    assert sale.lines[0].tax_exempt_reason == ""
    assert sale.lines[0].tax_exempt_ref == ""
    assert sale.lines[0].tax_exempt_by == ""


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
        line_row = upgraded.execute(
            "SELECT tax_exempt, tax_exempt_reason, tax_exempt_ref, tax_exempt_by FROM sale_line WHERE sale_id = 1"
        ).fetchone()
        assert line_row == (0, "", "", "")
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

        # 2. Pending checkout round-trip (crash recovery) with per-line exemption metadata
        pending_sale = Sale(tax=_tax_added())
        pending_sale.add(_candle())
        pending_sale.add(_tea())
        pending_sale.set_line_tax_exempt(0, True, "Agricultural", "AG-5", "Owner")
        pending_sale.set_tax_exempt(True, "Reseller", "RES-77", "Owner")
        pending_sale.pay_cash(1000)
        store.save_pending("chk-pend", "Alex", pending_sale)

        recovered = store.pending_checkouts()
        assert len(recovered) == 1
        rec_sale = recovered[0].sale
        assert rec_sale.tax_exempt is True
        assert rec_sale.tax_exempt_reason == "Reseller"
        assert rec_sale.tax_exempt_ref == "RES-77"
        assert rec_sale.tax_exempt_by == "Owner"
        assert rec_sale.lines[0].tax_exempt is True
        assert rec_sale.lines[0].tax_exempt_reason == "Agricultural"
        assert rec_sale.lines[0].tax_exempt_ref == "AG-5"
        assert rec_sale.lines[0].tax_exempt_by == "Owner"
        assert rec_sale.lines[1].tax_exempt is False
        assert rec_sale.mismatch is False
        assert rec_sale.total == 2398

        # 3. Completed sale (single-line exemption) + SavedReceipt + ReportStore.entries + sales_table
        single_line_sale = Sale(tax=_tax_included())
        single_line_sale.add(mug)  # $11.00 tax-included -> $10.00 when exempt
        single_line_sale.add(_untaxed())  # $5.00 naturally non-taxable
        single_line_sale.set_line_tax_exempt(0, True, "School / government", "SCH-12", "Owner")
        single_line_sale.pay_cash(single_line_sale.cash_due)
        number = store.save_sale("chk-sale", "Alex", single_line_sale)

        saved = store.sale_receipt(number)
        assert saved.tax_exempt is False
        assert saved.tax_total == 0
        assert saved.total == 1500
        assert saved.lines[0].tax_exempt is True
        assert saved.lines[0].tax_exempt_reason == "School / government"
        assert saved.lines[0].tax_exempt_ref == "SCH-12"
        assert saved.lines[1].tax_exempt is False

        # Also save a non-exempt sale with an untaxed item so reports distinguish them.
        normal = Sale(tax=_tax_included())
        normal.add(_untaxed())
        normal.pay_cash(normal.cash_due)
        store.save_sale("chk-normal", "Alex", normal)

        entries = reports.entries(Reach())
        paid = reports.payments(Reach())
        assert len(entries) == 3
        assert entries[0].name == "Mug"
        assert entries[0].tax_exempt is True
        assert entries[0].gross == 1000
        assert entries[0].discounts == 0
        assert entries[0].tax == 0
        assert entries[0].total == 1000
        assert entries[1].name == "Bread"
        assert entries[1].tax_exempt is False
        assert entries[2].name == "Bread"
        assert entries[2].tax_exempt is False

        # Reports distinguish tax-exempt sales from naturally non-taxable items.
        table = sales_table("product", tuple(COLUMNS), entries, paid)
        assert dict(table.lines)["Tax-exempt sales"] == 1000
        titles = [col.title for col in table.columns]
        assert "Tax-exempt" in titles
        exempt_col = titles.index("Tax-exempt")
        by_name = {row[0]: row for row in table.rows}
        assert by_name["Mug"][exempt_col] == 1000
        assert by_name["Bread"][exempt_col] is None
        assert table.total[exempt_col] == 1000

        # Way of paying grouping also includes Tax-exempt sales summary line.
        method_table = sales_table("method", tuple(COLUMNS), entries, paid)
        assert dict(method_table.lines)["Tax-exempt sales"] == 1000

        # CSV export includes the Tax-exempt column and summary line.
        rows_csv = list(csv.reader(io.StringIO(export_csv(table))))
        assert "Tax-exempt" in rows_csv[0]
        csv_idx = rows_csv[0].index("Tax-exempt")
        mug_csv = next(r for r in rows_csv if r and r[0] == "Mug")
        bread_csv = next(r for r in rows_csv if r and r[0] == "Bread")
        assert mug_csv[csv_idx] == "10.00"
        assert bread_csv[csv_idx] == ""
        assert ["Tax-exempt sales", "10.00"] in rows_csv

        # On-screen ReportDesk view shows "Tax-exempt $10.00" under Mug and nothing under Bread.
        from napos.services.till import Till

        desk = ReportDesk(Till(store), now=lambda: datetime(2026, 12, 28, 10, 0))
        view = desk._table_view(table)
        view_by_name = {r["name"]: r for r in view["rows"]}
        assert "Tax-exempt $10.00" in view_by_name["Mug"]["below"]
        assert view_by_name["Bread"]["below"] == ""
        assert "Tax-exempt $10.00" in view["total"]["below"]

        # When no entries are tax-exempt, Tax-exempt column and line are omitted.
        plain_table = sales_table("product", tuple(COLUMNS), [entries[2]], paid)
        assert "Tax-exempt" not in [col.title for col in plain_table.columns]
        assert "Tax-exempt sales" not in dict(plain_table.lines)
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

    # Single-line exemption marks the line and includes a per-line summary.
    exempt_line = ReceiptLine("Candle", "", ONE, 0, 0, "", False, 1399, True, "Reseller", "RES-7")
    taxed_line = ReceiptLine("Tea tin", "", ONE, 0, 0, "", False, 1099)
    per_line = format_receipt(
        shop,
        number=4,
        clerk="Alex",
        when="2026-12-28 10:00",
        lines=(format_receipt_line(exempt_line), format_receipt_line(taxed_line)),
        total=2498,
        tax_total=100,
        payments=(("Cash", 2500, ""),),
        exempt_lines=(("Candle", "Reseller", "RES-7"),),
    )
    assert "Candle  × 1 · Tax-exempt  $13.99" in per_line
    assert "Tea tin  × 1  $10.99" in per_line
    assert "Tax-exempt (Candle)  Reseller (RES-7)" in per_line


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

        # Opening tax exemption requires the admin passcode.
        controller.openTaxExempt()
        v = cast(dict[str, Any], controller.view)
        assert v["taxExemptOpen"] is False
        assert v["lock"]["title"] == "Admin passcode"

        # Wrong passcode keeps it locked.
        enter(controller, "9999")
        assert cast(dict[str, Any], controller.view)["taxExemptOpen"] is False
        assert cast(dict[str, Any], controller.view)["lock"]["title"] == "Admin passcode"

        # Correct admin passcode unlocks the tax-exemption panel.
        enter(controller)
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
        assert controller.sale.tax_exempt_by == controller.till.admins()[0].name
        assert "Exempt" in v["taxText"]
        assert "$0.00" in v["taxText"]
        assert controller.sale.total < before_total

        # Another clerk taking over a tax-exempt basket requires admin re-approval.
        assert controller.till.admin_reason("Alex", "Sam", controller.sale) == "a tax exemption"

        # Park and resume preserves tax exemption.
        controller.holdCart()
        assert controller.sale.tax_exempt is False
        parked_id = controller.till.parked[0].id
        controller.toggleParked()
        controller.resumeParked(parked_id)
        assert controller.sale.tax_exempt is True
        assert controller.sale.tax_exempt_reason == "Reseller"
        assert controller.sale.tax_exempt_ref == "RES-101"

        # Restore tax (via admin passcode). Undo never brings back what an admin has taken off.
        controller.openTaxExempt()
        enter(controller)
        controller.clearTaxExempt()
        assert controller.sale.tax_exempt is False
        assert controller.sale.total == before_total
        controller.undo()
        assert controller.sale.tax_exempt is False
        controller.openTaxExempt()
        enter(controller)
        controller.selectTaxExemptReason("Reseller")
        controller.editTaxExemptRef()
        controller.nameClear()
        for letter in "RES-101":
            controller.nameKey(letter)
        controller.nameOk()
        controller.applyTaxExempt()

        # Idle timeout closes an open tax-exemption panel.
        controller.openTaxExempt()
        enter(controller)
        assert cast(dict[str, Any], controller.view)["taxExemptOpen"] is True
        controller.idle()
        assert cast(dict[str, Any], controller.view)["taxExemptOpen"] is False

        # Complete sale and verify receipt and reprinted receipt include Tax-exempt summary.
        controller.go("pay")
        controller.quickCash(0)
        controller.acceptCash()
        assert any("Tax-exempt  Reseller (RES-101)" in line for line in controller._last_receipt)
        reprinted = controller._receipt_for_saved(controller.till.store.sale_receipt(1))
        assert any("Tax-exempt  Reseller (RES-101)" in line for line in reprinted)
    finally:
        controller.close()


def test_controller_line_tax_exempt_piece_and_weighed_with_metadata_and_receipt(qt_app: QGuiApplication) -> None:
    assert qt_app
    controller = Controller()
    try:
        controller.start("Alex")
        controller.till.set_tax(_tax_added())
        controller.sale.tax = controller.till.tax

        # Piece item
        controller.tap("coffee")
        controller.tap("pie")
        assert controller.sale.tax_added > 0
        controller.typeQuantity(0)
        w = cast(dict[str, Any], controller.weighing)
        assert w["canToggleTax"] is True
        assert w["taxExempt"] is False

        # Single-line exemption requires admin passcode and opens the tax-exemption panel.
        controller.toggleLineTaxExempt()
        assert cast(dict[str, Any], controller.view)["lock"]["title"] == "Admin passcode"
        enter(controller)
        v = cast(dict[str, Any], controller.view)
        assert v["taxExemptOpen"] is True
        assert "Coffee" in v["taxExemptPanel"]["subtitle"]

        controller.selectTaxExemptReason("Reseller")
        controller.editTaxExemptRef()
        for ch in "LINE-9":
            controller.nameKey(ch)
        controller.nameOk()
        controller.applyTaxExempt()

        line0 = controller.sale.lines[0]
        assert line0.tax_exempt is True
        assert line0.tax_exempt_reason == "Reseller"
        assert line0.tax_exempt_ref == "LINE-9"
        assert line0.tax_exempt_by == controller.till.admins()[0].name
        assert "Tax exempt (Reseller)" in cast(dict[str, Any], controller.view)["cart"][0]["detail"]

        # Weighed item
        controller.sale.add(_apples(), ONE)
        weighed_idx = len(controller.sale.lines) - 1
        assert controller.sale.lines[weighed_idx].tax_points == 1000
        controller.typeQuantity(weighed_idx)
        controller.toggleLineTaxExempt()
        enter(controller)
        controller.selectTaxExemptReason("Agricultural")
        controller.applyTaxExempt()
        assert controller.sale.lines[weighed_idx].tax_exempt is True
        assert controller.sale.lines[weighed_idx].tax_exempt_reason == "Agricultural"
        assert controller.sale.lines[weighed_idx].tax_exempt_by == controller.till.admins()[0].name

        # Complete sale and verify live and reprinted receipts mark single-line exemptions.
        controller.go("pay")
        controller.quickCash(0)
        controller.acceptCash()
        for receipt in (
            controller._last_receipt,
            controller._receipt_for_saved(controller.till.store.sale_receipt(1)),
        ):
            assert any("Coffee" in line and "Tax-exempt" in line for line in receipt)
            assert any("Apples" in line and "Tax-exempt" in line for line in receipt)
            assert not any("Pie" in line and "Tax-exempt" in line for line in receipt)
            assert any("Tax-exempt (Coffee)  Reseller (LINE-9)" in line for line in receipt)
            assert any("Tax-exempt (Apples)  Agricultural" in line for line in receipt)
    finally:
        controller.close()


def test_controller_tax_included_subtotal_matches_line_and_total(qt_app: QGuiApplication) -> None:
    assert qt_app
    controller = Controller()
    try:
        controller.start("Alex")
        controller.till.set_tax(_tax_included())
        controller.sale.tax = controller.till.tax
        controller.sale.add(Product("mug", "Mug", 1100, "Gifts"))
        controller._emit()

        v = cast(dict[str, Any], controller.view)
        assert v["cart"][0]["total"] == "$11.00"
        assert v["subtotal"] == "$11.00"
        assert v["total"] == "$11.00"

        # Exempt whole sale: line, subtotal, and total all strip included tax ($10.00).
        controller.openTaxExempt()
        enter(controller)
        controller.applyTaxExempt()
        v = cast(dict[str, Any], controller.view)
        assert v["cart"][0]["total"] == "$10.00"
        assert v["subtotal"] == "$10.00"
        assert v["total"] == "$10.00"

        # With a 10% whole-sale discount: subtotal $10.00, discount $1.00 off, total $9.00.
        controller.sale.set_discount(Discount("Owner", points=1000))
        controller._emit()
        v = cast(dict[str, Any], controller.view)
        assert v["subtotal"] == "$10.00"
        assert v["discountText"] == "$1.00 off"
        assert v["total"] == "$9.00"
    finally:
        controller.close()


def test_qml_tax_exemption_panel_renders_without_overlap_or_clipping(
    qt_app: QGuiApplication, qt_messages: list[str]
) -> None:
    assert qt_app
    from PySide6.QtCore import QRectF
    from PySide6.QtQuick import QQuickItem
    from ui_helpers import assert_no_text_overlap
    from ui_helpers import tap as tap_point

    def find_btn(root: QQuickItem, text: str) -> QQuickItem | None:
        stack = [root]
        while stack:
            item = stack.pop()
            if item.isVisible() and item.metaObject().className().startswith("Btn_") and item.property("text") == text:
                return item
            stack.extend(item.childItems())
        return None

    shop = ScreenHarness(messages=qt_messages, start_clerk="Alex")
    try:
        shop.app.till.set_tax(_tax_added())
        shop.app.sale.tax = shop.app.till.tax
        shop.app.tap("coffee")
        shop.app.tap("pie")
        tax_btn = max((w for w in shop.words() if w.text == "Tax"), key=lambda w: w.at.y())

        tap_point(shop.view, int(tax_btn.at.center().x()), int(tax_btn.at.center().y()))
        assert cast(dict[str, Any], shop.app.view)["lock"]["title"] == "Admin passcode"
        enter(shop.app)
        assert cast(dict[str, Any], shop.app.view)["taxExemptOpen"] is True

        root = cast(QQuickItem, shop.view.rootObject())
        assert root is not None

        # Tapping long reason tiles keeps them centered without rightText or clipping.
        for reason in ("Charity / non-profit", "School / government", "Reseller"):
            shop.tap(reason)
            assert cast(dict[str, Any], shop.app.view)["taxExemptPanel"]["reason"] == reason
            words = shop.words()
            assert not any(w.text == "Selected" for w in words)
            assert any(w.text == reason and not w.cut for w in words)
            tile = find_btn(root, reason)
            assert tile is not None
            assert tile.property("rightText") == ""
            assert tile.property("selected") is True

        # Verify all five preset reason buttons render without clipping, including the full-width fifth button.
        words = shop.words()
        for reason in TAX_EXEMPT_REASONS:
            assert any(w.text == reason and not w.cut for w in words), reason
        shop.tap("Other")
        assert cast(dict[str, Any], shop.app.view)["taxExemptPanel"]["reason"] == "Other"

        # Select a reason and apply via QML buttons.
        shop.tap("Reseller")
        assert cast(dict[str, Any], shop.app.view)["taxExemptPanel"]["reason"] == "Reseller"
        words = shop.words()
        assert any(w.text == "Tax exemption" and not w.cut for w in words)
        assert any(w.text == "Apply tax-exempt" and not w.cut for w in words)
        # Restore tax is hidden during initial setup (when exemption is not yet active).
        assert not any(w.text == "Restore tax" for w in words)
        assert find_btn(root, "Restore tax") is None

        # Cancel and Apply tax-exempt span the 600px left pane and sit < 48px below the summary card.
        cancel_btn = find_btn(root, "Cancel")
        apply_btn = find_btn(root, "Apply tax-exempt")
        assert cancel_btn is not None and apply_btn is not None
        cancel_rect = cancel_btn.mapRectToScene(QRectF(0, 0, cancel_btn.width(), cancel_btn.height()))
        apply_rect = apply_btn.mapRectToScene(QRectF(0, 0, apply_btn.width(), apply_btn.height()))
        assert round(cancel_rect.left()) == 8
        assert round(apply_rect.right()) == 608
        # Summary card sits at panel y=400..484 (scene y=464..548).
        summary_bottom_scene_y = 64 + 400 + 84
        gap = cancel_rect.top() - summary_bottom_scene_y
        assert 0 <= gap < 48, f"Expected gap < 48px, got {gap}px"
        assert_no_text_overlap(shop.view)

        shop.tap("Apply tax-exempt")
        assert shop.app.sale.tax_exempt is True
        assert shop.app.sale.tax_exempt_reason == "Reseller"

        # Reopening while exemption is active shows Restore tax cleanly.
        shop.app.openTaxExempt()
        if cast(dict[str, Any], shop.app.view)["lock"]:
            enter(shop.app)
        assert cast(dict[str, Any], shop.app.view)["taxExemptOpen"] is True
        assert cast(dict[str, Any], shop.app.view)["taxExemptPanel"]["active"] is True
        words = shop.words()
        assert any(w.text == "Restore tax" and not w.cut for w in words)
        restore_btn = find_btn(root, "Restore tax")
        assert restore_btn is not None
        restore_rect = restore_btn.mapRectToScene(QRectF(0, 0, restore_btn.width(), restore_btn.height()))
        assert round(restore_rect.right()) == 608
        assert_no_text_overlap(shop.view)
        assert not qt_messages
    finally:
        shop.close()


def test_qml_cart_footer_disabled_reasons_fit_without_clipping(qt_app: QGuiApplication, qt_messages: list[str]) -> None:
    assert qt_app
    shop = ScreenHarness(messages=qt_messages, start_clerk="Alex")
    try:

        def check_footer_words(expected_reasons: set[str], *, left: float = 616) -> None:
            footer = [w for w in shop.words() if left <= w.at.left() <= left + 400 and 585 <= w.at.top() <= 696]
            texts = {w.text for w in footer}
            for reason in expected_reasons:
                assert reason in texts, (reason, texts)
            for w in footer:
                assert not w.cut, w

        # 1. Empty basket
        check_footer_words({"Basket is empty"})

        # 2. Entering weight/quantity
        shop.app.tap("cheese")
        check_footer_words({"Finish entry first"})
        shop.app.cancelEntry()

        # 3. Item in cart with tax off
        shop.app.tap("coffee")
        check_footer_words({"Tax is off"})

        # 4. Armed Clear button ("Tap again to clear")
        shop.app.clear()
        check_footer_words({"Tap again to clear", "Tax is off"})
        assert not qt_messages
    finally:
        shop.close()
