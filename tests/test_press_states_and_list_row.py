"""Tests for Btn press states and the shared ListRow component across admin list screens."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_BACKEND", "software")

from PySide6.QtCore import QPoint, QRectF, Qt, QUrl, Slot, qInstallMessageHandler
from PySide6.QtGui import QColor, QGuiApplication
from PySide6.QtQml import QQmlExpression, qmlContext
from PySide6.QtQuick import QQuickItem, QQuickView
from PySide6.QtTest import QTest
from ui_helpers import admin, enter, sell, type_keys, wait_out_shield

from napos.ui.controller import Controller
from napos.ui.window import make_view

QML_DIR = Path(__file__).resolve().parent.parent / "src" / "napos" / "ui" / "qml"
MESSAGES: list[str] = []


@pytest.fixture(scope="module")
def app() -> QGuiApplication:
    qInstallMessageHandler(lambda kind, context, text: MESSAGES.append(text))
    return QGuiApplication.instance() or QGuiApplication([])


def _walk(item: QQuickItem) -> list[QQuickItem]:
    items = [item]
    for child in item.childItems():
        items.extend(_walk(child))
    return items


def _find_visible_rows(view: QQuickView) -> list[QQuickItem]:
    QTest.qWait(50)
    return [
        item
        for item in _walk(view.rootObject())
        if item.isVisible() and item.metaObject().className().startswith("ListRow_")
    ]


def _find_visible_labels(item: QQuickItem) -> list[QQuickItem]:
    return [
        child
        for child in _walk(item)
        if child.isVisible()
        and child.metaObject().className().startswith(("QQuickText", "Label_"))
        and child.property("text")
    ]


def _center_in_scene(item: QQuickItem, *, x_frac: float = 0.5, y_frac: float = 0.5) -> QPoint:
    return item.mapToScene(QPoint(int(item.width() * x_frac), int(item.height() * y_frac))).toPoint()


def _color_hex(item: QQuickItem, prop: str = "color") -> str:
    value = item.property(prop)
    if isinstance(value, QColor):
        return value.name().lower()
    return QColor(value).name().lower()


def _border_color_hex(item: QQuickItem) -> str:
    value = QQmlExpression(qmlContext(item), item, "border.color").evaluate()[0]
    if isinstance(value, QColor):
        return value.name().lower()
    return QColor(value).name().lower()


def _assert_no_text_overlap(view: QQuickView) -> None:
    QTest.qWait(50)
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


def test_btn_press_states_for_primary_selected_disabled_default_and_danger_selected(
    app: QGuiApplication, tmp_path: Path
) -> None:
    harness = tmp_path / "BtnPressHarness.qml"
    harness.write_text(
        f"""
import QtQuick
import "{QML_DIR.as_uri()}"

Item {{
    width: 600
    height: 400
    Btn {{ objectName: "primaryBtn"; x: 10; y: 10; primary: true; text: "Primary" }}
    Btn {{ objectName: "selectedBtn"; x: 150; y: 10; selected: true; text: "Selected" }}
    Btn {{ objectName: "disabledBtn"; x: 290; y: 10; primary: true; enabled: false; text: "Disabled" }}
    Btn {{ objectName: "defaultBtn"; x: 10; y: 90; text: "Default" }}
    Btn {{ objectName: "dangerSelectedBtn"; x: 150; y: 90; danger: true; selected: true; text: "Danger" }}
}}
""".strip(),
        encoding="utf-8",
    )

    MESSAGES.clear()
    view = QQuickView()
    view.setResizeMode(QQuickView.ResizeMode.SizeRootObjectToView)
    view.setSource(QUrl.fromLocalFile(str(harness)))
    assert view.status() == QQuickView.Status.Ready, view.errors()
    view.resize(600, 400)
    view.show()
    QTest.qWait(50)
    try:
        cases = [
            ("primaryBtn", "#14633f", "#0f4e32"),
            ("selectedBtn", "#1f3b57", "#162b40"),
            ("disabledBtn", "#dde1e5", "#dde1e5"),
            ("defaultBtn", "#ffffff", "#dbe2e9"),
            ("dangerSelectedBtn", "#a3261b", "#871f16"),
        ]
        for obj_name, resting_hex, pressed_hex in cases:
            btn = view.rootObject().findChild(QQuickItem, obj_name)
            assert btn is not None, obj_name
            assert _color_hex(btn) == resting_hex, obj_name

            pos = _center_in_scene(btn)
            QTest.mousePress(view, Qt.MouseButton.LeftButton, pos=pos)
            QTest.qWait(30)
            assert _color_hex(btn) == pressed_hex, obj_name

            QTest.mouseRelease(view, Qt.MouseButton.LeftButton, pos=pos)
            QTest.qWait(30)
            assert _color_hex(btn) == resting_hex, obj_name
    finally:
        view.close()
    assert not [m for m in MESSAGES if ".qml" in m]


def test_admin_list_screens_use_list_row_with_unified_selection_and_press_states(app: QGuiApplication) -> None:
    controller = Controller()
    controller.start("Alex")

    # Seed an invoice
    controller.tap("tea")
    controller.go("pay")
    controller.sale.pay_invoice(controller.sale.due, "Acme Co")
    controller._finish_or_stay(0)
    controller.newSale()

    # Seed a payout
    admin(controller, "payouts")
    kit = next(p.id for p in controller._payout_service.payees.values() if p.name == "Kit")
    controller.payoutPayee(kit)
    controller.payoutRate(0)
    type_keys(controller, "15")
    controller.payoutReview()
    controller.payoutConfirm()
    enter(controller)
    controller.payoutDone()

    MESSAGES.clear()
    view = make_view(controller)
    view.show()
    QTest.qWait(50)
    try:
        screens = [
            ("invoices", lambda: None),
            ("payouts", lambda: controller.payoutTab("history")),
            ("methods", lambda: None),
            ("staff", lambda: None),
        ]
        for screen_name, prepare in screens:
            admin(controller, screen_name)
            prepare()
            QTest.qWait(50)
            _assert_no_text_overlap(view)

            rows = _find_visible_rows(view)
            assert rows, f"No ListRow items found on {screen_name}"
            row_index = next((idx for idx, r in enumerate(rows) if not r.property("selected")), 0)
            row = rows[row_index]

            assert row.property("selected") is False, screen_name
            assert _color_hex(row) == "#ffffff", screen_name
            assert _border_color_hex(row) == "#6b7580", screen_name

            pos = _center_in_scene(row)
            wait_out_shield(view)
            QTest.mousePress(view, Qt.MouseButton.LeftButton, pos=pos)
            QTest.qWait(30)
            assert row.property("pressed") is True, screen_name
            assert _color_hex(row) == "#dbe2e9", screen_name

            QTest.mouseRelease(view, Qt.MouseButton.LeftButton, pos=pos)
            QTest.qWait(50)
            rows = _find_visible_rows(view)
            row = rows[row_index]
            assert row.property("selected") is True, screen_name
            assert _color_hex(row) == "#dce6ef", screen_name
            assert _border_color_hex(row) == "#1f3b57", screen_name

            label_colors = {_color_hex(lbl) for lbl in _find_visible_labels(row)}
            assert "#ffffff" not in label_colors, (screen_name, label_colors)
            assert "#cbd5e1" not in label_colors, (screen_name, label_colors)
            assert "#16202a" in label_colors, (screen_name, label_colors)
            assert "#4a545e" in label_colors, (screen_name, label_colors)

            # Pressing a selected row changes fill to #c9d8e6
            pos = _center_in_scene(row)
            wait_out_shield(view)
            QTest.mousePress(view, Qt.MouseButton.LeftButton, pos=pos)
            QTest.qWait(30)
            assert row.property("pressed") is True, screen_name
            assert _color_hex(row) == "#c9d8e6", screen_name
            QTest.mouseRelease(view, Qt.MouseButton.LeftButton, pos=pos)
            QTest.qWait(30)
            _assert_no_text_overlap(view)
    finally:
        view.close()
    assert not [m for m in MESSAGES if ".qml" in m]


class _SpyController(Controller):
    def __init__(self) -> None:
        super().__init__()
        self.opened_closes: list[int] = []

    @Slot(int)
    def reportOpenClose(self, close_id: int) -> None:
        self.opened_closes.append(close_id)
        super().reportOpenClose(close_id)


def test_report_closes_list_row_striping_press_and_single_invocation(app: QGuiApplication) -> None:
    controller = _SpyController()
    controller.start("Alex")

    # Record two historical day closes so both even (transparent) and odd (#e6eaee) rows render.
    for count_text in ("2.75", "3.00"):
        sell(controller, "coffee", new_sale=True)
        admin(controller, "close")
        type_keys(controller, count_text)
        controller.saveCount()
        controller.finishDay()
        controller.confirmClose()
        controller.closeDone()

    MESSAGES.clear()
    view = make_view(controller)
    view.show()
    QTest.qWait(50)
    try:
        admin(controller, "reports")
        controller.reportTab("closes")
        QTest.qWait(50)
        _assert_no_text_overlap(view)

        rows = _find_visible_rows(view)
        assert len(rows) == 2

        # Verify striping, borderless, and radius=0
        assert rows[0].property("bordered") is False
        assert rows[0].property("radius") == 0
        assert QColor(rows[0].property("baseColor")).alpha() == 0
        assert rows[1].property("bordered") is False
        assert rows[1].property("radius") == 0
        assert _color_hex(rows[1], "baseColor") == "#e6eaee"

        # 1. Tap row body -> highlights row on press and opens close exactly once
        controller.opened_closes.clear()
        body_pos = _center_in_scene(rows[1], x_frac=0.2, y_frac=0.5)
        wait_out_shield(view)
        QTest.mousePress(view, Qt.MouseButton.LeftButton, pos=body_pos)
        QTest.qWait(30)
        assert rows[1].property("pressed") is True
        assert _color_hex(rows[1]) == "#dbe2e9"
        QTest.mouseRelease(view, Qt.MouseButton.LeftButton, pos=body_pos)
        QTest.qWait(50)
        assert len(controller.opened_closes) == 1
        assert controller.view["screen"] == "close_done"

        # Return to Day closes tab
        controller.closeDone()
        QTest.qWait(50)
        assert controller.view["screen"] == "reports"
        assert controller.view["reports"]["mode"] == "closes"

        # 2. Tap nested "Z-report" Btn -> triggers only button press state and opens close exactly once
        rows = _find_visible_rows(view)
        row0 = rows[0]
        z_btns = [
            child
            for child in _walk(row0)
            if child.isVisible()
            and child.metaObject().className().startswith("Btn_")
            and child.property("text") == "Z-report"
        ]
        assert len(z_btns) == 1
        z_btn = z_btns[0]

        controller.opened_closes.clear()
        btn_pos = _center_in_scene(z_btn)
        wait_out_shield(view)
        QTest.mousePress(view, Qt.MouseButton.LeftButton, pos=btn_pos)
        QTest.qWait(30)
        assert row0.property("pressed") is False
        assert _color_hex(z_btn) == "#dbe2e9"
        QTest.mouseRelease(view, Qt.MouseButton.LeftButton, pos=btn_pos)
        QTest.qWait(50)
        assert len(controller.opened_closes) == 1
        assert controller.view["screen"] == "close_done"
    finally:
        view.close()
    assert not [m for m in MESSAGES if ".qml" in m]


def test_target_admin_screens_have_no_raw_row_mouse_areas() -> None:
    targets = [
        "InvoiceScreen.qml",
        "PayoutHistory.qml",
        "MethodScreen.qml",
        "StaffScreen.qml",
        "ReportCloses.qml",
    ]
    for name in targets:
        source = (QML_DIR / name).read_text(encoding="utf-8")
        assert "ListRow" in source, f"{name} should use ListRow"
        assert "MouseArea" not in source, f"{name} should not contain raw MouseArea blocks"
