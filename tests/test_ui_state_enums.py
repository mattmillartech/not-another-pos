"""Tests for SellPanel, AdminPanel, and InputMode state enums, transitions, gating, and key dispatch."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, Qt, QUrl
from PySide6.QtGui import QGuiApplication, QKeyEvent
from PySide6.QtQuick import QQuickView
from PySide6.QtTest import QTest
from trial import wait_for_passcode

from napos import demo
from napos.devices import KeyboardScanner
from napos.domain.sale import Product
from napos.ui.controller import ADMIN_KEYPAD_PANELS, SELL_KEYPAD_PANELS, Controller
from napos.ui.state import AdminPanel, InputMode, SellPanel
from napos.ui.window import _KEY_HANDLERS, make_view

QML_DIR = Path(__file__).resolve().parents[1] / "src" / "napos" / "ui" / "qml"

_CLOCK = [5000]


def _send_key(
    view: QQuickView,
    key: Qt.Key,
    text: str = "",
    *,
    gap: int = 120,
) -> QKeyEvent:
    _CLOCK[0] += gap
    event = QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier, text)
    event.setTimestamp(_CLOCK[0])
    QCoreApplication.sendEvent(view, event)
    return event


def _unlock(controller: Controller) -> None:
    for digit in demo.ADMIN_PASSCODE:
        controller.lockKey(digit)
    controller.lockOk()
    wait_for_passcode(controller)


@pytest.fixture
def mounted(app: QGuiApplication) -> Iterator[tuple[Controller, QQuickView]]:
    controller = Controller(scanner=KeyboardScanner())
    view = make_view(controller)
    view.show()
    QTest.qWait(40)
    try:
        yield controller, view
    finally:
        view.setSource(QUrl())
        view.close()
        QTest.qWait(20)


def _open_sell_panel(controller: Controller, panel: SellPanel) -> None:
    """Open the requested Sell left-hand panel through the public controller slot."""
    if panel == SellPanel.GRID:
        controller._set_sell_panel(SellPanel.GRID)
        controller._emit()
        return
    if panel == SellPanel.WEIGH:
        # Ensure at least one bread line is in the basket so typeQuantity opens WEIGH
        if not controller.sale.lines:
            controller.tap("bread")
        controller.typeQuantity(0)
    elif panel == SellPanel.SIZES:
        # Ensure a size-grouped product exists
        if "coffee_sm" not in controller.products:
            controller.till.put_product(
                Product("coffee_sm", "Coffee", 350, "Drinks", group_name="Coffee", size_label="Small")
            )
            controller.till.put_product(
                Product("coffee_lg", "Coffee", 450, "Drinks", group_name="Coffee", size_label="Large")
            )
        controller._open_sizes("Coffee")
    elif panel == SellPanel.DISCOUNT:
        controller.openDiscount()
    elif panel == SellPanel.CUSTOM:
        controller.openCustomAmount()
        if controller._lock is not None:
            _unlock(controller)
    elif panel == SellPanel.PARKED:
        if controller._sell_panel != SellPanel.PARKED:
            controller.toggleParked()
    elif panel == SellPanel.CUSTOMER:
        controller.openSellCustomer()
    elif panel == SellPanel.TAX_EXEMPT:
        if not controller.till.tax.enabled:
            controller.till.set_tax(replace(controller.till.tax, enabled=True))
            controller.sale.tax = controller.till.tax
        if not controller.sale.lines:
            controller.tap("bread")
        controller.openTaxExempt()
        if controller._lock is not None:
            _unlock(controller)
    elif panel == SellPanel.GIFT_CARD_SELL:
        controller.openGiftCardSell()
    else:
        raise AssertionError(f"Unhandled SellPanel: {panel}")


def _sell_panel_open_flags(controller: Controller) -> dict[SellPanel, bool]:
    """Return the backward-compatible boolean open flag for each non-grid Sell panel."""
    sell_view = controller.sell
    return {
        SellPanel.WEIGH: bool(controller.weighing.get("name")),
        SellPanel.SIZES: bool(sell_view["sizes"].get("open")),
        SellPanel.DISCOUNT: bool(sell_view["discount"].get("mode")),
        SellPanel.CUSTOM: bool(sell_view["custom"].get("open")),
        SellPanel.PARKED: bool(sell_view["parkedOpen"]),
        SellPanel.CUSTOMER: bool(sell_view["sellCustomer"].get("open")),
        SellPanel.TAX_EXEMPT: bool(sell_view["taxExemptPanel"].get("open")),
        SellPanel.GIFT_CARD_SELL: bool(sell_view["giftCardSell"].get("open")),
    }


def _open_admin_panel(controller: Controller, panel: AdminPanel) -> None:
    """Open the requested Admin sub-panel on a suitable product."""
    controller._set_admin_panel(AdminPanel.DETAIL)
    # Pick a counted, non-weighed product for stock/selling panels, or a counted weighed product for TARE.
    if panel == AdminPanel.TARE:
        weighed_key = next(k for k, p in controller.products.items() if p.weighed)
        controller.pick(weighed_key)
        if controller.products[weighed_key].stock is None:
            controller.toggleCounted()
    else:
        counted_key = next(k for k, p in controller.products.items() if not p.weighed)
        controller.pick(counted_key)
        if controller.products[counted_key].stock is None:
            controller.toggleCounted()

    if panel == AdminPanel.DETAIL:
        return
    if panel == AdminPanel.PRICING:
        controller.editPrice()
    elif panel == AdminPanel.COST:
        controller.editCost()
    elif panel == AdminPanel.RECEIVING:
        controller.startReceive()
    elif panel == AdminPanel.CORRECTING:
        controller.startCorrection()
    elif panel == AdminPanel.TARE:
        controller.editTare()
    elif panel == AdminPanel.THRESHOLD:
        controller.editThreshold()
    elif panel == AdminPanel.SELLING:
        controller.editSelling()
    elif panel == AdminPanel.HISTORY:
        controller.openStockHistory()
    elif panel == AdminPanel.ATTACHING:
        controller._set_admin_panel(AdminPanel.ATTACHING)
        controller._attaching = "99999999"
        controller._attach_picked = False
        controller._emit()
    elif panel == AdminPanel.MARKING:
        controller._set_admin_panel(AdminPanel.MARKING)
        controller._emit()
    elif panel == AdminPanel.PICKER:
        controller.openPicker("category")
    elif panel == AdminPanel.PICTURES:
        controller.openPictures()
    else:
        raise AssertionError(f"Unhandled AdminPanel: {panel}")


# ----- Sell panel pairwise transitions & exclusivity -----


def test_sell_panel_pairwise_transitions_and_gift_card_exclusivity(app: QGuiApplication) -> None:
    """Opening any Sell panel closes the previous one, clears its payload, and exposes activePanel."""
    controller = Controller(scanner=KeyboardScanner())
    controller.start("Alex")
    non_grid = [p for p in SellPanel if p != SellPanel.GRID]

    for source in non_grid:
        for target in non_grid:
            if source == target:
                continue
            _open_sell_panel(controller, source)
            assert controller._sell_panel == source
            assert controller.sell["activePanel"] == source.value

            # Switch directly to target without manually closing source
            _open_sell_panel(controller, target)
            assert controller._sell_panel == target
            sell_view = controller.sell
            assert sell_view["activePanel"] == target.value

            # Exactly one non-grid panel flag is open
            flags = _sell_panel_open_flags(controller)
            assert [p for p, is_open in flags.items() if is_open] == [target], (
                f"Expected only {target} open after {source} -> {target}, got {flags}"
            )

    # Returning to GRID leaves zero panels open
    controller._set_sell_panel(SellPanel.GRID)
    controller._emit()
    assert controller.sell["activePanel"] == SellPanel.GRID.value
    assert not any(_sell_panel_open_flags(controller).values())


def test_open_gift_card_sell_closes_every_other_sell_panel(app: QGuiApplication) -> None:
    """GiftCards.openGiftCardSell() closes any open Sell panel (regression for missing _close_sell_panels)."""
    controller = Controller(scanner=KeyboardScanner())
    controller.start("Alex")

    for source in SellPanel:
        if source in (SellPanel.GRID, SellPanel.GIFT_CARD_SELL):
            continue
        _open_sell_panel(controller, source)
        assert controller._sell_panel == source
        controller.openGiftCardSell()
        assert controller._sell_panel == SellPanel.GIFT_CARD_SELL
        sell_view = controller.sell
        assert sell_view["activePanel"] == SellPanel.GIFT_CARD_SELL.value
        flags = _sell_panel_open_flags(controller)
        assert [p for p, is_open in flags.items() if is_open] == [SellPanel.GIFT_CARD_SELL]
        controller.cancelGiftCardSell()
        assert controller._sell_panel == SellPanel.GRID


# ----- Admin panel pairwise transitions & special pick() rules -----


def test_admin_panel_pairwise_transitions(app: QGuiApplication) -> None:
    """Switching between Admin sub-panels always leaves exactly one activePanel."""
    controller = Controller(scanner=KeyboardScanner())
    controller.start("Alex")
    controller.go("admin")
    _unlock(controller)
    assert controller._admin_panel == AdminPanel.DETAIL
    assert controller.admin["activePanel"] == AdminPanel.DETAIL.value

    sub_panels = [p for p in AdminPanel if p != AdminPanel.DETAIL]
    for source in sub_panels:
        for target in sub_panels:
            if source == target:
                continue
            _open_admin_panel(controller, source)
            assert controller._admin_panel == source
            assert controller.admin["activePanel"] == source.value

            # Transition directly via _set_admin_panel / slot (note: _open_admin_panel calls pick(),
            # so test direct panel-to-panel transition via _set_admin_panel as well).
            controller._set_admin_panel(target)
            if target == AdminPanel.ATTACHING:
                controller._attaching = "12345678"
            elif target == AdminPanel.PICKER:
                controller.openPicker("category")
            elif target == AdminPanel.PICTURES:
                controller._picture_for = controller._admin
            controller._emit()
            assert controller._admin_panel == target
            assert controller.admin["activePanel"] == target.value


def test_admin_pick_preserves_attaching_and_marking_but_exits_other_panels(app: QGuiApplication) -> None:
    """Picking a product stays in ATTACHING/MARKING, and returns all other sub-panels to DETAIL."""
    controller = Controller(scanner=KeyboardScanner())
    controller.start("Alex")
    controller.go("admin")
    _unlock(controller)
    keys = list(controller.products.keys())
    other_key = keys[1]

    # ATTACHING stays in ATTACHING and sets _attach_picked
    _open_admin_panel(controller, AdminPanel.ATTACHING)
    controller.pick(other_key)
    assert controller._admin_panel == AdminPanel.ATTACHING
    assert controller._attach_picked is True

    # MARKING stays in MARKING
    _open_admin_panel(controller, AdminPanel.MARKING)
    controller.pick(other_key)
    assert controller._admin_panel == AdminPanel.MARKING

    # All other sub-panels return to DETAIL on pick()
    for panel in AdminPanel:
        if panel in (AdminPanel.DETAIL, AdminPanel.ATTACHING, AdminPanel.MARKING):
            continue
        _open_admin_panel(controller, panel)
        assert controller._admin_panel == panel
        controller.pick(other_key)
        assert controller._admin_panel == AdminPanel.DETAIL
        assert controller.admin["activePanel"] == AdminPanel.DETAIL.value


def test_add_unknown_product_preserves_barcode_into_pricing(app: QGuiApplication) -> None:
    """addUnknownProduct -> nameOk preserves _new_barcode into PRICING and clears it on exit."""
    controller = Controller(scanner=KeyboardScanner())
    controller.start("Alex")
    controller._on_scan("009988776655")
    assert controller._unknown_code == "009988776655"

    controller.addUnknownProduct()
    _unlock(controller)
    assert controller._screen == "admin"
    assert controller._admin_panel == AdminPanel.DETAIL
    assert controller._new_barcode == "009988776655"
    assert controller._naming is not None

    for ch in "Mystery Jam":
        controller.nameKey(ch)
    controller.nameOk()
    assert controller._admin_panel == AdminPanel.PRICING
    assert controller._new_name == "Mystery Jam"
    assert controller._new_barcode == "009988776655"

    # Exiting PRICING to COST clears _new_name and _new_barcode
    controller.editCost()
    assert controller._admin_panel == AdminPanel.COST
    assert controller._new_name == ""
    assert controller._new_barcode == ""


# ----- Scanner & keypad gating per SellPanel / AdminPanel -----


def test_sell_scan_and_keypad_gating_per_panel(app: QGuiApplication) -> None:
    """_scan_active() is True in GRID and SIZES; _keypad_active() matches SELL_KEYPAD_PANELS."""
    controller = Controller(scanner=KeyboardScanner())
    controller.start("Alex")
    controller.tap("bread")
    bread_barcode = controller.products["bread"].barcode or "0011223344"
    if not controller.products["bread"].barcode:
        controller.till.put_product(Product("bread", "Bread", 350, "Bakery", barcode=bread_barcode))

    # In GRID: scan is active, keypad is not
    assert controller._sell_panel == SellPanel.GRID
    assert controller._scan_active() is True
    assert controller._keypad_active() is False
    assert controller.input_mode is InputMode.SCAN

    for panel in SellPanel:
        if panel == SellPanel.GRID:
            continue
        _open_sell_panel(controller, panel)
        assert controller._sell_panel == panel
        assert controller._scan_active() is (panel == SellPanel.SIZES)
        expected_keypad = panel in SELL_KEYPAD_PANELS
        assert controller._keypad_active() is expected_keypad, f"_keypad_active() mismatch for {panel}"

        # Size selection allows exact scans. Other panels must not leak scans into the basket.
        lines_before = [(line.product.key, line.quantity) for line in controller.sale.lines]
        controller._on_scan(bread_barcode)
        lines_after = [(line.product.key, line.quantity) for line in controller.sale.lines]
        if panel == SellPanel.SIZES:
            assert lines_after != lines_before
            assert controller._sell_panel == SellPanel.GRID
        else:
            assert lines_after == lines_before, f"Scan leaked into basket while in {panel}"


def test_on_scan_routes_gift_card_code_in_gift_card_sell_panel(app: QGuiApplication) -> None:
    """Scanning a valid gift card code in SellPanel.GIFT_CARD_SELL populates _gc_sell_code."""
    controller = Controller(scanner=KeyboardScanner())
    controller.start("Alex")
    controller.openGiftCardSell()
    assert controller._sell_panel == SellPanel.GIFT_CARD_SELL
    assert controller._scan_active() is False
    assert controller._keypad_active() is True
    assert controller.input_mode is InputMode.KEYPAD

    controller._on_scan("GC-SCAN-9999")
    assert controller._gc_sell_code == "GC-SCAN-9999"
    assert controller.sale.lines == []


def test_admin_scan_and_keypad_gating_per_panel(app: QGuiApplication) -> None:
    """_admin_scan_active() is True only in DETAIL; _keypad_active() matches ADMIN_KEYPAD_PANELS."""
    controller = Controller(scanner=KeyboardScanner())
    controller.start("Alex")
    controller.go("admin")
    _unlock(controller)

    for panel in AdminPanel:
        _open_admin_panel(controller, panel)
        assert controller._admin_panel == panel
        assert controller._admin_scan_active() is (panel == AdminPanel.DETAIL), (
            f"_admin_scan_active() mismatch for {panel}"
        )
        assert controller._keypad_active() is (panel in ADMIN_KEYPAD_PANELS), f"_keypad_active() mismatch for {panel}"


# ----- InputMode dispatch table & TillView.keyPressEvent() -----


def test_till_view_key_handlers_cover_every_input_mode() -> None:
    """_KEY_HANDLERS explicitly covers all interactive InputMode members."""
    assert set(_KEY_HANDLERS.keys()) == {
        InputMode.BARCODE,
        InputMode.NAME,
        InputMode.LOCK,
        InputMode.SETUP,
        InputMode.KEYPAD,
    }


def test_key_dispatch_across_input_modes(mounted: tuple[Controller, QQuickView]) -> None:
    """Verify TillView.keyPressEvent() dispatches cleanly across InputMode members, including BARCODE tab absorption."""
    controller, view = mounted

    # NONE on Start screen
    assert controller.input_mode is InputMode.NONE
    _send_key(view, Qt.Key.Key_1, "1")
    assert controller.view["entry"] == ""

    # SCAN on Sell GRID
    controller.start("Alex")
    assert controller.input_mode is InputMode.SCAN

    # KEYPAD on Gift Card Sell panel
    controller.openGiftCardSell()
    assert controller.input_mode is InputMode.KEYPAD
    _send_key(view, Qt.Key.Key_2, "2")
    _send_key(view, Qt.Key.Key_5, "5")
    assert controller.view["entry"] == "25"
    controller.cancelGiftCardSell()

    # LOCK on Admin passcode prompt
    controller.go("admin")
    assert controller.input_mode is InputMode.LOCK
    for digit in demo.ADMIN_PASSCODE:
        _send_key(view, Qt.Key(ord(digit)), digit)
    _send_key(view, Qt.Key.Key_Return, "\r")
    wait_for_passcode(controller)
    assert controller._elevated is True
    assert controller._screen == "admin"

    # NAME mode: typing works, Tab is NOT absorbed by the handler
    controller.renameProduct()
    assert controller.input_mode is InputMode.NAME
    before_text = controller._naming.text if controller._naming else ""
    _send_key(view, Qt.Key.Key_X, "x")
    assert controller._naming is not None
    assert controller._naming.text == before_text + "x"
    controller.nameCancel()

    # BARCODE mode: typing works AND Tab is absorbed so scanner Tab terminators don't move QML focus
    controller.editBarcode()
    assert controller.input_mode is InputMode.BARCODE
    controller.nameClear()
    _send_key(view, Qt.Key.Key_7, "7")
    assert controller._naming is not None
    assert controller._naming.text == "7"
    tab_event = _send_key(view, Qt.Key.Key_Tab, "\t")
    assert tab_event.isAccepted() is True
    assert controller._naming.text == "7"
    controller.nameCancel()


# ----- QML visibility invariant -----


def test_qml_panel_visibility_uses_active_panel_without_negated_conjunctions() -> None:
    """SellScreen.qml and AdminScreen.qml bind panel visibility to activePanel with zero multi-flag conjunctions."""
    sell_qml = (QML_DIR / "SellScreen.qml").read_text(encoding="utf-8")
    admin_qml = (QML_DIR / "AdminScreen.qml").read_text(encoding="utf-8")

    # Every SellPanel value must be bound in SellScreen.qml via activePanel
    for panel in SellPanel:
        assert f'v.activePanel === "{panel.value}"' in sell_qml, (
            f"Missing activePanel binding for {panel} in SellScreen.qml"
        )

    # Zero multi-flag negated panel-visibility conjunctions in SellScreen.qml or AdminScreen.qml
    negated_conjunction = re.compile(r"visible:\s*![va]\.[a-zA-Z0-9_.]+\s*&&\s*![va]\.[a-zA-Z0-9_.]+")
    assert not negated_conjunction.search(sell_qml), "Found multi-flag negated visibility conjunction in SellScreen.qml"
    assert not negated_conjunction.search(admin_qml), (
        "Found multi-flag negated visibility conjunction in AdminScreen.qml"
    )

    # AdminScreen.qml must use a.activePanel for detail.busy and sub-panel visibility
    assert 'a.activePanel !== "detail"' in admin_qml
    for panel in (
        AdminPanel.ATTACHING,
        AdminPanel.MARKING,
        AdminPanel.SELLING,
        AdminPanel.HISTORY,
        AdminPanel.CORRECTING,
        AdminPanel.PICTURES,
        AdminPanel.PICKER,
    ):
        assert f'a.activePanel === "{panel.value}"' in admin_qml, (
            f"Missing activePanel binding for {panel} in AdminScreen.qml"
        )


def test_closing_discount_keeps_active_line_note_target(app: QGuiApplication) -> None:
    controller = Controller(scanner=KeyboardScanner())
    controller.start("Alex")
    controller.tap("bread")
    controller.openDiscount()
    controller.editLineNote(0)
    controller.nameKey("A")
    controller.idle()
    controller.nameOk()
    assert controller.sale.lines[0].note == "A"


@pytest.mark.parametrize("kind", ["cash_drop", "float_top_up"])
def test_drawer_never_inherits_closing_count(app: QGuiApplication, kind: str) -> None:
    controller = Controller(scanner=KeyboardScanner())
    controller.start("Alex")
    controller.go("close")
    _unlock(controller)
    assert controller.view["screen"] == "close"
    controller._entry = "123"
    controller.openDrawer(kind)
    assert controller._drawer_action is not None
    assert controller._entry == ""


def test_reopening_custom_amount_resets_keypad(app: QGuiApplication) -> None:
    controller = Controller(scanner=KeyboardScanner())
    controller.start("Alex")
    _open_sell_panel(controller, SellPanel.CUSTOM)
    controller._entry = "123"
    _open_sell_panel(controller, SellPanel.CUSTOM)
    assert controller._entry == ""
