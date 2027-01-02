"""Verify standardized danger/armed states and two-tap pack removal across admin screens."""

from __future__ import annotations

import base64
from dataclasses import replace

from PySide6.QtCore import QObject
from PySide6.QtGui import QColor, QGuiApplication
from PySide6.QtQml import QQmlExpression, qmlContext
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest
from ui_helpers import ScreenHarness

from napos.domain.sale import Product
from napos.ui.controller import demo_till

# 1x1 PNG pixel for picture removal tests.
PIXEL = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)

DANGER = "#a3261b"
DANGER_EDGE = "#6f1912"
PRIMARY = "#14633f"
SURFACE = "#ffffff"
TEXT_ON_DARK = "#ffffff"


def _eval(item: QObject, expr: str) -> object:
    ctx = qmlContext(item)
    assert ctx is not None
    value, is_undefined = QQmlExpression(ctx, item, expr).evaluate()
    assert not is_undefined, f"{expr!r} evaluated to undefined"
    return value


def _hex(value: object) -> str:
    return QColor(value).name().lower()  # type: ignore[arg-type]


def _assert_resting_danger(btn: QQuickItem) -> None:
    assert btn.property("danger") is True
    assert btn.property("selected") is False
    assert btn.property("armed") is False
    assert _hex(btn.property("color")) == SURFACE
    assert _hex(_eval(btn, "border.color")) == DANGER
    assert float(_eval(btn, "border.width")) == 2.0
    label = btn.findChild(QObject, "btnLabel")
    assert label is not None
    assert _hex(label.property("color")) == DANGER
    assert bool(_eval(label, "font.bold")) is False


def _assert_armed_danger(btn: QQuickItem) -> None:
    assert btn.property("danger") is True
    assert btn.property("selected") is True
    assert btn.property("armed") is True
    assert _hex(btn.property("color")) == DANGER
    assert _hex(_eval(btn, "border.color")) == DANGER_EDGE
    assert float(_eval(btn, "border.width")) == 2.0
    label = btn.findChild(QObject, "btnLabel")
    assert label is not None
    assert _hex(label.property("color")) == TEXT_ON_DARK
    assert bool(_eval(label, "font.bold")) is True


def test_payout_lists_delete_danger_states_and_inactive_toggle_primary(
    app: QGuiApplication, qt_messages: list[str]
) -> None:
    ui = ScreenHarness(till=demo_till(), messages=qt_messages)
    try:
        ui.admin("payouts")
        ui.app.payoutTab("payees")
        QTest.qWait(30)

        # Pick an existing payee and verify resting danger Delete + active toggle.
        rows = ui.app.view["payouts"]["rows"]
        first_id = rows[0]["id"]
        second_id = rows[1]["id"]
        ui.app.payoutPick(first_id)
        QTest.qWait(30)

        delete_btn = ui.button("Delete")
        _assert_resting_danger(delete_btn)
        assert delete_btn.height() >= 48

        toggle_btn = ui.button("In use. Tap to switch it off")
        assert toggle_btn.property("primary") is False
        assert toggle_btn.property("selected") is False

        # Toggling inactive highlights in Theme.primary green (matching MethodScreen.qml), not Theme.selected blue.
        ui.tap("In use. Tap to switch it off")
        inactive_btn = ui.button("Off: not offered when paying")
        assert inactive_btn.property("primary") is True
        assert inactive_btn.property("selected") is False
        assert _hex(inactive_btn.property("color")) == PRIMARY
        assert inactive_btn.height() >= 64

        # First tap on Delete arms it in filled danger red without deleting.
        ui.tap("Delete")
        assert ui.app.view["payouts"]["picked"]["deleting"] is True
        armed_btn = ui.button("Tap again to delete")
        _assert_armed_danger(armed_btn)

        # Switching to another payee resets armed state without deleting.
        ui.app.payoutPick(second_id)
        QTest.qWait(30)
        assert not ui.app.view["payouts"]["picked"].get("deleting")
        _assert_resting_danger(ui.button("Delete"))

        # Add a fresh unused payee, arm Delete, then confirm deletion on second tap.
        ui.app.payoutAdd()
        ui.write("Temp Worker")
        QTest.qWait(30)
        temp_id = next(p.id for p in ui.app._payout_service.payees.values() if p.name == "Temp Worker")
        _assert_resting_danger(ui.button("Delete"))
        ui.tap("Delete")
        _assert_armed_danger(ui.button("Tap again to delete"))
        assert temp_id in ui.app._payout_service.payees
        ui.tap("Tap again to delete")
        assert temp_id not in ui.app._payout_service.payees
    finally:
        ui.close(clear_source=True)


def test_report_setup_delete_layout_danger_states_and_repeat_tap_safety(
    app: QGuiApplication, qt_messages: list[str]
) -> None:
    ui = ScreenHarness(till=demo_till(), messages=qt_messages)
    try:
        ui.admin("reports")
        ui.app.reportSaveAs()
        ui.write("Weekly sales")
        QTest.qWait(30)

        # Resting Delete this layout uses resting danger styling at y=696; Save as sits at y=624.
        save_as_btn = ui.button("Save as a new layout")
        assert int(save_as_btn.y()) == 624
        delete_btn = ui.button("Delete this layout")
        _assert_resting_danger(delete_btn)
        assert int(delete_btn.y()) == 696
        assert int(delete_btn.height()) == 64

        # First tap shows solid armed Delete <layout> at y=552 (over Save changes, not Save as at y=624)
        # while Keep it occupies the Delete this layout slot at y=696.
        ui.tap("Delete this layout")
        confirm_btn = ui.button("Delete Weekly sales")
        keep_btn = ui.button("Keep it")
        _assert_armed_danger(confirm_btn)
        assert int(confirm_btn.y()) == 552
        assert int(confirm_btn.height()) == 64
        assert int(keep_btn.y()) == 696
        assert int(keep_btn.height()) == 64
        assert keep_btn.property("danger") is False
        assert keep_btn.property("selected") is False

        # Tapping Keep it cancels without deleting the layout.
        ui.tap("Keep it")
        assert ui.app.view["reports"]["removing"] is False
        assert len(ui.app._reports.layouts) == 1
        _assert_resting_danger(ui.button("Delete this layout"))

        # Confirming deletion removes the layout, and a repeated tap at the exact same
        # confirmation coordinates lands on disabled Save changes rather than opening Save as.
        ui.tap("Delete this layout")
        confirm_center = ui.read("Delete Weekly sales").at.center().toPoint()
        ui.tap_at(confirm_center.x(), confirm_center.y())
        assert len(ui.app._reports.layouts) == 0
        assert ui.app.view["reports"]["removing"] is False
        assert not ui.app.view["naming"]

        ui.tap_at(confirm_center.x(), confirm_center.y())
        assert not ui.app.view["naming"]
        assert ui.button("Save changes").isEnabled() is False
        assert int(ui.button("Save as a new layout").y()) == 624
    finally:
        ui.close(clear_source=True)


def test_admin_remove_picture_resting_danger_and_keep_picture_slot(
    app: QGuiApplication, qt_messages: list[str]
) -> None:
    ui = ScreenHarness(till=demo_till(), messages=qt_messages)
    try:
        ui.app.till.put_product(replace(ui.app.products["honey"], picture=PIXEL))
        ui.admin("admin")
        ui.app.pick("honey")
        QTest.qWait(30)

        remove_btn = ui.button("Remove picture")
        _assert_resting_danger(remove_btn)
        assert int(remove_btn.x()) == 316
        assert int(remove_btn.height()) >= 48

        ui.tap("Remove picture")
        confirm_btn = ui.button("Remove the picture")
        keep_btn = ui.button("Keep picture")
        _assert_armed_danger(confirm_btn)
        assert int(keep_btn.x()) == 316
        assert keep_btn.property("danger") is False

        # Cancel keeps the picture and restores resting danger Remove picture.
        ui.tap("Keep picture")
        assert ui.app.products["honey"].picture
        _assert_resting_danger(ui.button("Remove picture"))
    finally:
        ui.close(clear_source=True)


def test_admin_remove_pack_two_tap_confirmation_and_reset_paths(app: QGuiApplication, qt_messages: list[str]) -> None:
    till = demo_till()
    till.put_product(Product("bun", "Bun", 50, "Food", pack_name="box", pack_size=6, pack_price=250))
    till.put_product(Product("jam", "Jam", 400, "Food"))
    ui = ScreenHarness(till=till, messages=qt_messages)
    try:
        ui.admin("admin")
        ui.app.pick("bun")
        ui.app.editSelling()
        QTest.qWait(30)

        # Resting Remove pack uses danger styling.
        remove_btn = ui.button("Remove pack")
        _assert_resting_danger(remove_btn)
        assert remove_btn.height() >= 48

        # 1. First tap arms without modifying the product.
        ui.tap("Remove pack")
        assert till.products["bun"].pack_size == 6
        assert ui.app.view["admin"]["confirmRemovePack"] is True
        _assert_armed_danger(ui.button("Tap again to remove"))

        # 2. Reset on picking another pack field.
        ui.app.pickPackField("price")
        QTest.qWait(30)
        assert ui.app.view["admin"]["confirmRemovePack"] is False
        _assert_resting_danger(ui.button("Remove pack"))

        # 3. Reset on keypad edit (backspace changes "2.50" to "2.5").
        ui.tap("Remove pack")
        assert ui.app.view["admin"]["confirmRemovePack"] is True
        ui.app.key("back")
        QTest.qWait(30)
        assert ui.app.view["admin"]["confirmRemovePack"] is False
        _assert_resting_danger(ui.button("Remove pack"))

        # 4. Reset on editPackName (even if cancelled).
        ui.tap("Remove pack")
        assert ui.app.view["admin"]["confirmRemovePack"] is True
        ui.app.editPackName()
        QTest.qWait(30)
        assert ui.app.view["admin"]["confirmRemovePack"] is False
        ui.app.nameCancel()
        QTest.qWait(30)
        assert ui.app.view["admin"]["confirmRemovePack"] is False

        # 5. Reset on savePack.
        ui.tap("Remove pack")
        assert ui.app.view["admin"]["confirmRemovePack"] is True
        ui.app.savePack()
        QTest.qWait(30)
        assert ui.app.view["admin"]["confirmRemovePack"] is False
        assert till.products["bun"].pack_size == 6

        # 6. Reset on leaving selling panel via Done (closeSelling).
        ui.tap("Remove pack")
        assert ui.app.view["admin"]["confirmRemovePack"] is True
        ui.tap("Done")
        assert ui.app.view["admin"]["editingSelling"] is False
        assert ui.app.view["admin"]["confirmRemovePack"] is False

        # 7. Reset on switching products (pick).
        ui.app.editSelling()
        QTest.qWait(30)
        ui.tap("Remove pack")
        assert ui.app.view["admin"]["confirmRemovePack"] is True
        ui.app.pick("jam")
        QTest.qWait(30)
        assert ui.app.view["admin"]["key"] == "jam"
        assert ui.app.view["admin"]["confirmRemovePack"] is False

        # 8. Two consecutive taps actually remove the pack.
        ui.app.pick("bun")
        ui.app.editSelling()
        QTest.qWait(30)
        ui.tap("Remove pack")
        assert till.products["bun"].pack_size == 6
        assert ui.app.view["admin"]["confirmRemovePack"] is True
        ui.tap("Tap again to remove")
        assert till.products["bun"].pack_size == 0
        assert ui.app.view["admin"]["hasPack"] is False
        assert ui.app.view["admin"]["confirmRemovePack"] is False
        assert ui.app.view["admin"]["packNotice"] == "Saved: Pack removed"
    finally:
        ui.close(clear_source=True)
        till.close()


def test_admin_remove_pack_resets_on_search_filters_and_modals(app: QGuiApplication, qt_messages: list[str]) -> None:
    till = demo_till()
    till.put_product(Product("bun", "Bun", 50, "Food", pack_name="box", pack_size=6, pack_price=250))
    ui = ScreenHarness(till=till, messages=qt_messages)
    try:
        ui.admin("admin")
        ui.app.pick("bun")
        ui.app.editSelling()
        QTest.qWait(30)

        # 1. Opening Search and cancelling clears armed state; next tap re-arms without deleting.
        ui.tap("Remove pack")
        assert ui.app.view["admin"]["confirmRemovePack"] is True
        ui.app.openAdminSearch()
        QTest.qWait(30)
        assert ui.app.view["admin"]["confirmRemovePack"] is False
        ui.app.nameCancel()
        QTest.qWait(30)
        assert ui.app.view["admin"]["editingSelling"] is True
        assert ui.app.view["admin"]["confirmRemovePack"] is False
        _assert_resting_danger(ui.button("Remove pack"))
        ui.tap("Remove pack")
        assert till.products["bun"].pack_size == 6
        assert ui.app.view["admin"]["confirmRemovePack"] is True

        # 2. Opening Search and submitting clears armed state; next tap re-arms without deleting.
        ui.app.openAdminSearch()
        ui.write("Bun")
        QTest.qWait(30)
        assert ui.app.view["admin"]["editingSelling"] is True
        assert ui.app.view["admin"]["confirmRemovePack"] is False
        _assert_resting_danger(ui.button("Remove pack"))
        ui.tap("Remove pack")
        assert till.products["bun"].pack_size == 6
        assert ui.app.view["admin"]["confirmRemovePack"] is True

        # 3. Clearing admin filters clears armed state.
        ui.app.clearAdminFilters()
        QTest.qWait(30)
        assert ui.app.view["admin"]["confirmRemovePack"] is False
        _assert_resting_danger(ui.button("Remove pack"))

        # 4. Opening category filter picker (cancel and choose) clears armed state.
        ui.tap("Remove pack")
        assert ui.app.view["admin"]["confirmRemovePack"] is True
        ui.app.picker.openPicker("filter_category")
        QTest.qWait(30)
        assert ui.app.view["admin"]["confirmRemovePack"] is False
        ui.app.picker.closePicker()
        QTest.qWait(30)
        assert ui.app.view["admin"]["editingSelling"] is True
        assert ui.app.view["admin"]["confirmRemovePack"] is False
        _assert_resting_danger(ui.button("Remove pack"))

        ui.tap("Remove pack")
        assert ui.app.view["admin"]["confirmRemovePack"] is True
        ui.app.picker.openPicker("filter_category")
        QTest.qWait(30)
        ui.app.picker.choose("Food")
        QTest.qWait(30)
        assert ui.app.view["admin"]["editingSelling"] is True
        assert ui.app.view["admin"]["confirmRemovePack"] is False
        _assert_resting_danger(ui.button("Remove pack"))

        # 5. Toggling low-stock filter and paging the product list clear armed state.
        ui.tap("Remove pack")
        assert ui.app.view["admin"]["confirmRemovePack"] is True
        ui.app.toggleAdminLowStock()
        QTest.qWait(30)
        assert ui.app.view["admin"]["confirmRemovePack"] is False
        _assert_resting_danger(ui.button("Remove pack"))

        ui.app.clearAdminFilters()
        QTest.qWait(30)
        ui.tap("Remove pack")
        assert ui.app.view["admin"]["confirmRemovePack"] is True
        ui.app.turnAdmin(1)
        QTest.qWait(30)
        assert ui.app.view["admin"]["confirmRemovePack"] is False
        _assert_resting_danger(ui.button("Remove pack"))
        assert till.products["bun"].pack_size == 6
    finally:
        ui.close(clear_source=True)
        till.close()


def test_admin_remove_pack_resets_on_selling_panel_noop_actions(app: QGuiApplication, qt_messages: list[str]) -> None:
    till = demo_till()
    till.put_product(Product("bun", "Bun", 50, "Food", pack_name="box", pack_size=6, pack_price=250))
    ui = ScreenHarness(till=till, messages=qt_messages)
    try:
        ui.admin("admin")
        ui.app.pick("bun")
        ui.app.editSelling()
        QTest.qWait(30)

        # 1. Remove pack -> Whole numbers (already selected) -> Remove pack starts a fresh confirmation.
        ui.tap("Remove pack")
        assert ui.app.view["admin"]["confirmRemovePack"] is True
        ui.tap("Whole numbers")
        assert ui.app.view["admin"]["confirmRemovePack"] is False
        _assert_resting_danger(ui.button("Remove pack"))
        ui.tap("Remove pack")
        assert till.products["bun"].pack_size == 6
        assert ui.app.view["admin"]["confirmRemovePack"] is True
        _assert_armed_danger(ui.button("Tap again to remove"))

        # 2. Tapping the already-selected pack field ("Pieces: 6") disarms Remove pack.
        ui.tap("Pieces: 6")
        assert ui.app.view["admin"]["confirmRemovePack"] is False
        _assert_resting_danger(ui.button("Remove pack"))

        # 3. No-op keypad taps on Price ("2.50" + "5" or ".") disarm Remove pack.
        ui.tap("Price: $2.50")
        ui.tap("Remove pack")
        assert ui.app.view["admin"]["confirmRemovePack"] is True
        ui.tap("5")
        assert ui.app.view["admin"]["packPrice"] == "2.50"
        assert ui.app.view["admin"]["confirmRemovePack"] is False
        _assert_resting_danger(ui.button("Remove pack"))
        ui.tap("Remove pack")
        assert till.products["bun"].pack_size == 6
        assert ui.app.view["admin"]["confirmRemovePack"] is True

        ui.tap(".")
        assert ui.app.view["admin"]["packPrice"] == "2.50"
        assert ui.app.view["admin"]["confirmRemovePack"] is False
        _assert_resting_danger(ui.button("Remove pack"))

        # 4. No-op backspace on an empty pack field disarms Remove pack.
        ui.tap("Pieces: 6")
        ui.tap("\u232b")
        assert ui.app.view["admin"]["packSize"] == ""
        ui.tap("Remove pack")
        assert ui.app.view["admin"]["confirmRemovePack"] is True
        ui.tap("\u232b")
        assert ui.app.view["admin"]["packSize"] == ""
        assert ui.app.view["admin"]["confirmRemovePack"] is False
        _assert_resting_danger(ui.button("Remove pack"))

        # 5. No-op Save pack validation failure disarms Remove pack.
        ui.tap("Remove pack")
        assert ui.app.view["admin"]["confirmRemovePack"] is True
        ui.tap("Save pack")
        assert ui.app.view["admin"]["confirmRemovePack"] is False
        assert ui.app.view["message"] != ""
        _assert_resting_danger(ui.button("Remove pack"))

        # 6. No-op digit at max length (8 digits) on Pieces disarms Remove pack.
        for digit in "12345678":
            ui.tap(digit)
        assert ui.app.view["admin"]["packSize"] == "12345678"
        ui.tap("Remove pack")
        assert ui.app.view["admin"]["confirmRemovePack"] is True
        ui.tap("9")
        assert ui.app.view["admin"]["packSize"] == "12345678"
        assert ui.app.view["admin"]["confirmRemovePack"] is False
        _assert_resting_danger(ui.button("Remove pack"))

        # 7. Dirty Done (closeSelling discard prompt) disarms Remove pack.
        ui.tap("Remove pack")
        assert ui.app.view["admin"]["confirmRemovePack"] is True
        ui.tap("Done")
        assert ui.app.view["admin"]["confirmDiscardPack"] is True
        assert ui.app.view["admin"]["confirmRemovePack"] is False
        _assert_resting_danger(ui.button("Remove pack"))

        # Final Remove pack tap re-arms without deleting the pack.
        ui.tap("Remove pack")
        assert till.products["bun"].pack_size == 6
        assert ui.app.view["admin"]["confirmRemovePack"] is True
        assert ui.app.view["admin"]["confirmDiscardPack"] is False
    finally:
        ui.close(clear_source=True)
        till.close()
