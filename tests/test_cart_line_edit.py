"""Cart decrement guard, labeled Edit buttons, and grouped line-edit actions."""

from __future__ import annotations

from typing import Any, cast

from PySide6.QtCore import QRectF
from PySide6.QtGui import QGuiApplication
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest
from ui_helpers import ScreenHarness

from napos.domain.sale import ONE, Product
from napos.domain.tax import TaxRate, TaxSettings
from napos.services.till import Till
from napos.ui.controller import Controller, demo_till


def _view(controller: Controller) -> dict[str, Any]:
    return cast(dict[str, Any], controller.view)


def _find_visible_by_object_name(root: QQuickItem, object_name: str) -> list[QQuickItem]:
    found: list[QQuickItem] = []

    def walk(item: QQuickItem) -> None:
        if not item.isVisible():
            return
        if item.objectName() == object_name:
            found.append(item)
        for child in item.childItems():
            walk(child)

    walk(root)
    return found


def _find_visible_btns(root: QQuickItem, text: str) -> list[QQuickItem]:
    found: list[QQuickItem] = []

    def walk(item: QQuickItem) -> None:
        if not item.isVisible():
            return
        if item.metaObject().className().startswith("Btn_") and item.property("text") == text:
            found.append(item)
        for child in item.childItems():
            walk(child)

    walk(root)
    return found


def _make_till_with_pack_and_tax() -> Till:
    till = demo_till()
    till.put_product(Product("bun", "Sweet bun", 100, "Food", pack_size=12, pack_price=1000, pack_name="dozen"))
    till.put_product(Product("cord", "Twine", 200, "Crafts", decimals=True))
    till.put_product(Product("coffee", "Coffee", 275, "Drinks"))
    till.put_product(Product("cheese", "Cheese", 1899, "Food", weighed=True, unit="kg"))
    till.set_tax(TaxSettings(enabled=True, included=False, rates=(TaxRate("std", "Sales tax", 1000),), default="std"))
    till.set_custom_passcode(False)
    return till


def test_can_step_down_tracks_positive_remaining_quantity(qt_app: QGuiApplication) -> None:
    assert qt_app
    till = _make_till_with_pack_and_tax()
    controller = Controller(till)
    try:
        controller.start("Alex")

        # Standard piece item starts at qty 1 -> cannot step down
        controller.tap("coffee")
        assert _view(controller)["cart"][0]["canStepDown"] is False

        # Step up to 2 -> canStepDown becomes True
        controller.step(0, 1)
        assert _view(controller)["cart"][0]["quantity"] == "2"
        assert _view(controller)["cart"][0]["canStepDown"] is True

        # Step back down to 1 -> canStepDown returns to False
        controller.step(0, -1)
        assert _view(controller)["cart"][0]["quantity"] == "1"
        assert _view(controller)["cart"][0]["canStepDown"] is False

        # Packed item at qty 1 -> cannot step down; at qty 2 -> can step down
        controller.tap("bun")
        assert _view(controller)["cart"][1]["canStepDown"] is False
        controller.step(1, 1)
        assert _view(controller)["cart"][1]["canStepDown"] is True
        controller.step(1, -1)
        assert _view(controller)["cart"][1]["canStepDown"] is False

        # Decimal piece item: 0.5 cannot step down by 1; 1.25 can step down by 1
        controller.tap("cord")
        controller.typeQuantity(2)
        for ch in "0.5":
            controller.key(ch)
        controller.acceptEntry()
        assert _view(controller)["cart"][2]["canStepDown"] is False
        controller.step(2, 1)
        assert _view(controller)["cart"][2]["quantity"] == "1.5"
        assert _view(controller)["cart"][2]["canStepDown"] is True

        # Weighed and custom lines never expose piece step-down
        controller.sale.add(till.products["cheese"], ONE // 2)
        controller._emit()
        assert _view(controller)["cart"][3]["canStepDown"] is False
    finally:
        controller.close()


def test_disabled_decrement_button_and_labeled_edit_on_all_editable_rows(
    qt_app: QGuiApplication, qt_messages: list[str]
) -> None:
    assert qt_app
    till = _make_till_with_pack_and_tax()
    ui = ScreenHarness(till=till, messages=qt_messages, start_clerk="Alex")
    try:
        # Add standard, weighed, packed, and custom lines (4 rows on page 1)
        ui.app.tap("coffee")
        ui.app.tap("cheese")
        ui.press("0.35")
        ui.app.acceptEntry()
        ui.app.tap("bun")
        ui.app.openCustomAmount()
        ui.press("5.00")
        ui.app.acceptCustomAmount()
        QTest.qWait(50)

        root = ui.view.rootObject()
        assert root is not None

        # Zero text overlap or clipping across all 4 row types (including packed row)
        ui.clear()

        # Standard and packed rows have disabled decrement buttons at qty 1
        step_down_btns = _find_visible_by_object_name(root, "stepDownBtn")
        assert len(step_down_btns) == 2
        for btn in step_down_btns:
            assert btn.isEnabled() is False
            assert btn.property("color").name() == "#dde1e5"  # Theme.surfaceDisabled
            assert btn.height() >= 48

        # Tapping disabled decrement button does nothing
        first_minus_center = (
            step_down_btns[0]
            .mapRectToScene(QRectF(0, 0, step_down_btns[0].width(), step_down_btns[0].height()))
            .center()
            .toPoint()
        )
        ui.tap_at(first_minus_center.x(), first_minus_center.y())
        assert _view(ui.app)["cart"][0]["quantity"] == "1"

        # Increasing to qty 2 enables decrement, returning to 1 disables it again
        ui.app.step(0, 1)
        QTest.qWait(40)
        step_down_btns = _find_visible_by_object_name(root, "stepDownBtn")
        assert step_down_btns[0].isEnabled() is True
        ui.app.step(0, -1)
        QTest.qWait(40)
        step_down_btns = _find_visible_by_object_name(root, "stepDownBtn")
        assert step_down_btns[0].isEnabled() is False

        # Standard, weighed, and packed rows each show a labeled Edit button (>= 48 px tall)
        edit_btns = _find_visible_by_object_name(root, "editLineBtn")
        assert len(edit_btns) == 3
        for btn in edit_btns:
            assert btn.property("text") == "Edit"
            assert btn.height() >= 48
            rect = btn.mapRectToScene(QRectF(0, 0, btn.width(), btn.height()))
            assert rect.right() <= 1024

        # Custom row still exposes Discount item and Note directly on the row
        assert len(_find_visible_btns(root, "Discount item")) == 1
        assert len(_find_visible_btns(root, "Note")) == 1

        # Tapping Edit on packed row opens piece line-edit panel with grouped actions
        packed_edit = edit_btns[2]
        packed_center = (
            packed_edit.mapRectToScene(QRectF(0, 0, packed_edit.width(), packed_edit.height())).center().toPoint()
        )
        ui.tap_at(packed_center.x(), packed_center.y())
        QTest.qWait(40)
        assert _view(ui.app)["cart"][2]["editing"] is True
        assert _find_visible_by_object_name(root, "editLineBtn")[2].property("selected") is True

        piece_actions = _find_visible_by_object_name(root, "pieceLineActions")
        assert len(piece_actions) == 1
        note_btn = _find_visible_by_object_name(root, "entryNoteBtn")[0]
        assert note_btn.property("selected") is False
        assert len(_find_visible_btns(root, "Tax exempt")) == 1
        assert len(_find_visible_btns(root, "Discount item")) == 2  # custom row + line-edit panel
        ui.clear()

        # Adding a note activates selected styling on the Note button
        note_center = note_btn.mapRectToScene(QRectF(0, 0, note_btn.width(), note_btn.height())).center().toPoint()
        ui.tap_at(note_center.x(), note_center.y())
        ui.write("Boxed")
        QTest.qWait(40)
        assert _view(ui.app)["weigh"]["hasNote"] is True
        assert _find_visible_by_object_name(root, "entryNoteBtn")[0].property("selected") is True
        ui.clear()
        ui.app.cancelEntry()

        # Tapping Edit on weighed row opens weighed line-edit panel with grouped Discount item, Tax exempt, Note
        QTest.qWait(40)
        weighed_edit = _find_visible_by_object_name(root, "editLineBtn")[1]
        weighed_center = (
            weighed_edit.mapRectToScene(QRectF(0, 0, weighed_edit.width(), weighed_edit.height())).center().toPoint()
        )
        ui.tap_at(weighed_center.x(), weighed_center.y())
        QTest.qWait(40)
        assert _view(ui.app)["cart"][1]["editing"] is True
        weighed_actions = _find_visible_by_object_name(root, "weighedLineActions")
        assert len(weighed_actions) == 1
        weighed_note = _find_visible_by_object_name(root, "weighedNoteBtn")[0]
        assert weighed_note.property("selected") is False
        assert weighed_note.height() >= 48
        assert len(_find_visible_btns(root, "Tax exempt")) == 1
        ui.clear()

        # Add a note on the weighed line via the weighed panel's Note button
        weighed_note_center = (
            weighed_note.mapRectToScene(QRectF(0, 0, weighed_note.width(), weighed_note.height())).center().toPoint()
        )
        ui.tap_at(weighed_note_center.x(), weighed_note_center.y())
        ui.write("Slice thin")
        QTest.qWait(40)
        assert _view(ui.app)["cart"][1]["note"] == "Slice thin"
        assert _view(ui.app)["weigh"]["hasNote"] is True
        assert _find_visible_by_object_name(root, "weighedNoteBtn")[0].property("selected") is True
        ui.clear()

        # Exempt weighed line from tax -> Tax exempt button shows active state
        ui.app.toggleLineTaxExempt()
        ui.enter()
        ui.app.selectTaxExemptReason("Reseller")
        ui.app.applyTaxExempt()
        ui.app.typeQuantity(1)
        QTest.qWait(40)
        tax_btn = _find_visible_btns(root, "Tax exempt: on")[0]
        assert tax_btn.property("selected") is True
        ui.clear()
    finally:
        ui.close(clear_source=True)
