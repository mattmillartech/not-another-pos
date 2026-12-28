"""Tests for integer keypad mode, Controller.key() enforcement, RefundDesk metadata, and SellScreen piece validation."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_BACKEND", "software")

import pytest
from PySide6.QtCore import QPoint, QRectF, QUrl, qInstallMessageHandler
from PySide6.QtGui import QGuiApplication
from PySide6.QtQml import QQmlExpression, qmlContext
from PySide6.QtQuick import QQuickItem, QQuickView
from PySide6.QtTest import QTest
from ui_helpers import admin, enter, sell, type_keys

from napos.__main__ import till_for
from napos.ui.controller import Controller
from napos.ui.window import make_view

MESSAGES: list[str] = []


@pytest.fixture(scope="module")
def app() -> QGuiApplication:
    qInstallMessageHandler(lambda kind, context, text: MESSAGES.append(text))
    return QGuiApplication.instance() or QGuiApplication([])  # type: ignore[return-value]


@pytest.fixture
def mounted(app: QGuiApplication) -> Iterator[tuple[Controller, QQuickView]]:
    MESSAGES.clear()
    controller = Controller()
    view = make_view(controller)
    view.show()
    QTest.qWait(40)
    try:
        yield controller, view
    finally:
        view.setSource(QUrl())
        view.close()
        QTest.qWait(20)
        assert not [m for m in MESSAGES if ".qml" in m]


def _walk(item: QQuickItem) -> list[QQuickItem]:
    items = [item]
    for child in item.childItems():
        items.extend(_walk(child))
    return items


def _find_visible_btns(view: QQuickView, text: str) -> list[QQuickItem]:
    return [
        item
        for item in _walk(view.rootObject())
        if item.isVisible() and item.metaObject().className().startswith("Btn_") and item.property("text") == text
    ]


def _find_visible_btn(view: QQuickView, text: str) -> QQuickItem:
    matches = _find_visible_btns(view, text)
    assert matches, f"Visible Btn with text {text!r} not found"
    return matches[0]


def _find_visible_text(view: QQuickView, text: str) -> QQuickItem | None:
    for item in _walk(view.rootObject()):
        if (
            item.isVisible()
            and item.metaObject().className().startswith(("QQuickText", "Label_"))
            and item.property("text") == text
        ):
            return item
    return None


def _assert_no_text_overlap(view: QQuickView) -> None:
    QTest.qWait(40)
    boxes: list[tuple[str, QRectF]] = []
    for item in _walk(view.rootObject()):
        if not item.isVisible():
            continue
        if item.metaObject().className().startswith(("QQuickText", "Label_")) and item.property("text"):
            wide, high = item.property("contentWidth"), item.property("contentHeight")
            across, down = (
                QQmlExpression(qmlContext(item), item, name).evaluate()[0]
                for name in ("effectiveHorizontalAlignment", "verticalAlignment")
            )
            left = {2: 1.0, 4: 0.5}.get(across, 0.0) * (item.width() - wide)
            top = {64: 1.0, 128: 0.5}.get(down, 0.0) * (item.height() - high)
            at = item.mapRectToScene(QRectF(left, top, wide, high))
            assert QRectF(0, 0, 1024, 768).contains(at), (item.property("text"), at)
            boxes.append((item.property("text"), at))
    for i, (text_a, rect_a) in enumerate(boxes):
        for text_b, rect_b in boxes[i + 1 :]:
            shared = rect_a.intersected(rect_b)
            assert shared.width() <= 1 or shared.height() <= 4, (text_a, rect_a, text_b, rect_b)


def test_sell_piece_replacement_hides_decimal_enforces_integer_and_shows_validation(
    mounted: tuple[Controller, QQuickView],
) -> None:
    controller, view = mounted
    controller.start("Alex")
    controller.tap("bread")
    controller.typeQuantity(0)
    QTest.qWait(40)

    # No visible decimal key, and 3x4 grid alignment keeps "0" in column 2 (under "2")
    assert not _find_visible_btns(view, ".")
    btn_2 = _find_visible_btn(view, "2")
    btn_0 = _find_visible_btn(view, "0")
    btn_back = _find_visible_btn(view, "\u232b")
    pos_2 = btn_2.mapToScene(QPoint(0, 0))
    pos_0 = btn_0.mapToScene(QPoint(0, 0))
    pos_back = btn_back.mapToScene(QPoint(0, 0))
    assert abs(pos_0.x() - pos_2.x()) < 1.0
    assert pos_back.x() > pos_0.x()

    # Empty state: Replace is disabled, and nothing is warned about before anything is typed
    replace_btn = _find_visible_btn(view, controller.view["weigh"]["action"])
    assert not replace_btn.isEnabled()
    assert replace_btn.property("reason") == "Enter a quantity"
    assert _find_visible_text(view, "Type a whole number above zero.") is None
    _assert_no_text_overlap(view)

    # Decimal key rejected by Controller.key()
    controller.key(".")
    assert controller.view["entry"] == ""

    # Typing "0" keeps Replace disabled with "Whole number required" reason and w.blocked visible
    controller.key("0")
    QTest.qWait(30)
    assert controller.view["entry"] == "0"
    assert not replace_btn.isEnabled()
    assert replace_btn.property("reason") == "Whole number required"
    assert _find_visible_text(view, "Type a whole number above zero.") is not None
    _assert_no_text_overlap(view)

    # Typing valid whole number enables Replace and clears w.blocked
    controller.key("back")
    type_keys(controller, "2.5")
    QTest.qWait(30)
    assert controller.view["entry"] == "25"
    assert replace_btn.isEnabled()
    assert _find_visible_text(view, "Type a whole number above zero.") is None


def test_sell_weighed_and_tare_and_custom_keep_decimal_key(mounted: tuple[Controller, QQuickView]) -> None:
    controller, view = mounted
    controller.start("Alex")

    # Weighed item manual weight entry keeps decimal key active
    controller.tap("cheese")
    QTest.qWait(40)
    assert _find_visible_btns(view, ".")
    type_keys(controller, "0.35")
    assert controller.view["entry"] == "0.35"

    # Manual tare entry keeps decimal key active
    controller.startTypeTare()
    QTest.qWait(40)
    assert _find_visible_btns(view, ".")
    type_keys(controller, "0.05")
    assert controller.view["entry"] == "0.05"
    controller.cancelTare()
    controller.cancelEntry()

    # Custom amount keeps decimal key active
    controller.openCustomAmount()
    if controller.view["lock"]:
        enter(controller)
    QTest.qWait(40)
    assert _find_visible_btns(view, ".")
    type_keys(controller, "4.50")
    assert controller.view["entry"] == "4.50"
    controller.cancelCustomAmount()


def test_refund_receipt_lookup_and_return_quantity_decimal_modes(mounted: tuple[Controller, QQuickView]) -> None:
    controller, view = mounted
    controller.start("Alex")

    # Sale 1: piece item ("bread") + weighed item ("cheese")
    controller.tap("bread")
    controller.tap("bread")
    controller.tap("cheese")
    type_keys(controller, "0.4")
    controller.acceptEntry()
    sell(controller, new_sale=True)

    # Sale 2: legacy fractional piece remainder (1.5 bread)
    controller.tap("bread")
    controller.sale.lines[0].quantity = 1500
    controller.sale.lines[0].recompute_discount()
    sell(controller, new_sale=True)

    # Refund list mode: receipt lookup hides decimal and rejects "."
    admin(controller, "refund")
    QTest.qWait(40)
    assert controller.view["refund"]["mode"] == "list"
    assert not _find_visible_btns(view, ".")
    type_keys(controller, "1.2")
    assert controller.view["entry"] == "12"
    controller.key("back")
    controller.key("back")

    # Open sale 1: whole-piece line hides decimal and rejects "."
    controller.refundOpen(1)
    controller.refundType(0)
    QTest.qWait(40)
    assert controller.view["refund"]["typing"]["allowDecimal"] is False
    assert not _find_visible_btns(view, ".")
    type_keys(controller, "1.5")
    assert controller.view["entry"] == "15"
    controller.refundTypeCancel()

    # Open sale 1: weighed line shows decimal and accepts "."
    controller.refundType(1)
    QTest.qWait(40)
    assert controller.view["refund"]["typing"]["allowDecimal"] is True
    assert _find_visible_btns(view, ".")
    type_keys(controller, "0.25")
    assert controller.view["entry"] == "0.25"
    controller.refundTypeCancel()

    # Open sale 2: legacy fractional piece remainder shows decimal and accepts "."
    controller.refundBack()
    controller.refundOpen(2)
    controller.refundType(0)
    QTest.qWait(40)
    assert controller.view["refund"]["typing"]["allowDecimal"] is True
    assert _find_visible_btns(view, ".")
    type_keys(controller, "1.5")
    assert controller.view["entry"] == "1.5"
    controller.refundTyped()
    assert controller.view["refund"]["rows"][0]["back"] == "1.5"


def test_discount_entry_hides_decimal_for_code_and_restores_for_value(mounted: tuple[Controller, QQuickView]) -> None:
    controller, view = mounted
    controller.start("Alex")
    controller.tap("bread")

    # SellScreen staff discount value mode shows decimal and accepts "."
    controller.openDiscount()
    QTest.qWait(40)
    if controller.view["discount"]["mode"] == "staff":
        assert _find_visible_btns(view, ".")
        type_keys(controller, "5.5")
        assert controller.view["entry"] == "5.5"
        controller.discountCode()
        QTest.qWait(40)

    # SellScreen discount code mode hides decimal and rejects "."
    assert controller.view["discount"]["mode"] == "code"
    assert not _find_visible_btns(view, ".")
    type_keys(controller, "5.5")
    assert controller.view["discount"]["dots"].count("\u25cf") == 2

    # Switching to admin value entry shows decimal and accepts "."
    controller.adminDiscount()
    while controller.view["lock"]:
        enter(controller)
    QTest.qWait(40)
    assert controller.view["discount"]["mode"] == "admin"
    assert _find_visible_btns(view, ".")
    type_keys(controller, "12.5")
    assert controller.view["entry"] == "12.5"
    controller.closeDiscount()

    # SettingsScreen new discount code hides decimal, then Next restores decimal for value
    admin(controller, "settings")
    controller.startCode()
    QTest.qWait(40)
    assert not _find_visible_btns(view, ".")
    type_keys(controller, "7.77")
    assert controller.view["entry"] == "777"
    controller.saveCode()
    QTest.qWait(40)
    assert controller.view["newCode"]["code"] == "777"
    assert _find_visible_btns(view, ".")
    type_keys(controller, "10.5")
    assert controller.view["entry"] == "10.5"
    controller.cancelCode()


def test_lock_and_setup_screens_keep_bottom_left_back_and_ok_overrides(app: QGuiApplication, tmp_path: Path) -> None:
    # SetupScreen keeps "back" (bottom-left) and "OK" (bottom-right)
    till = till_for(["--trial", str(tmp_path)])
    controller = Controller(till)
    MESSAGES.clear()
    view = make_view(controller)
    view.show()
    QTest.qWait(40)
    try:
        assert controller.view["screen"] == "setup"
        assert _find_visible_btns(view, "\u232b")
        assert _find_visible_btns(view, "OK")
        assert not _find_visible_btns(view, ".")
    finally:
        view.setSource(QUrl())
        view.close()
        till.close()
    assert not [m for m in MESSAGES if ".qml" in m]

    # LockScreen keeps "back" (bottom-left) and "OK" (bottom-right)
    controller2 = Controller()
    controller2.start("Alex")
    MESSAGES.clear()
    view2 = make_view(controller2)
    view2.show()
    QTest.qWait(40)
    try:
        controller2.go("admin")
        QTest.qWait(40)
        assert controller2.view["lock"]
        assert _find_visible_btns(view2, "\u232b")
        assert _find_visible_btns(view2, "OK")
        assert not _find_visible_btns(view2, ".")
    finally:
        view2.setSource(QUrl())
        view2.close()
    assert not [m for m in MESSAGES if ".qml" in m]
