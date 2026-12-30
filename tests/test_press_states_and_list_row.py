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


def _corner_exterior_offsets(width: int, height: int, radius: int) -> list[tuple[int, int]]:
    """Pixel offsets inside a button's bounding box that lie strictly outside its rounded bottom corners."""
    if radius < 4:
        return []
    offsets = [
        (0, height - 1),
        (width - 1, height - 1),
    ]
    if radius >= 8:
        offsets.extend(
            [
                (1, height - 1),
                (0, height - 2),
                (width - 2, height - 1),
                (width - 1, height - 2),
            ]
        )
    return offsets


def test_btn_bottom_accent_stays_within_rounded_corners_across_variants_and_states(
    app: QGuiApplication, tmp_path: Path
) -> None:
    harness = tmp_path / "BtnBottomAccentHarness.qml"
    harness.write_text(
        f"""
import QtQuick
import "{QML_DIR.as_uri()}"

Rectangle {{
    width: 620
    height: 320
    color: Theme.canvasBg
    Grid {{
        x: 20
        y: 20
        columns: 4
        spacing: 16
        Btn {{ objectName: "normalBtn"; width: 128; height: 48; text: "Normal" }}
        Btn {{ objectName: "primaryBtn"; width: 128; height: 48; primary: true; text: "Primary" }}
        Btn {{ objectName: "selectedBtn"; width: 128; height: 48; selected: true; text: "Selected" }}
        Btn {{ objectName: "dangerBtn"; width: 128; height: 48; danger: true; text: "Clear" }}
        Btn {{ objectName: "armedBtn"; width: 128; height: 48; danger: true; selected: true; text: "Tap again" }}
        Btn {{ objectName: "warningBtn"; width: 128; height: 48; warning: true; selected: true; text: "Warning" }}
        Btn {{ objectName: "disabledBtn"; width: 128; height: 48; danger: true; enabled: false; text: "Disabled" }}
        Btn {{ objectName: "radiusLgBtn"; width: 128; height: 48; radius: Theme.radiusLg; danger: true; text: "Large" }}
        Btn {{ objectName: "radiusSmBtn"; width: 128; height: 48; radius: Theme.radiusSm; danger: true; text: "Small" }}
        Btn {{ objectName: "radiusZeroBtn"; width: 128; height: 48; radius: 0; danger: true; text: "Square" }}
    }}
}}
""".strip(),
        encoding="utf-8",
    )

    MESSAGES.clear()
    view = QQuickView()
    view.setResizeMode(QQuickView.ResizeMode.SizeRootObjectToView)
    view.setSource(QUrl.fromLocalFile(str(harness)))
    assert view.status() == QQuickView.Status.Ready, view.errors()
    view.resize(620, 320)
    view.show()
    QTest.qWait(50)
    try:
        bg_hex = "#eef1f4"
        cases = [
            ("normalBtn", True, "#6b7580", 8),
            ("primaryBtn", True, "#0b3d27", 8),
            ("selectedBtn", True, "#12273b", 8),
            ("dangerBtn", True, "#a3261b", 8),
            ("armedBtn", True, "#6f1912", 8),
            ("warningBtn", True, "#b35900", 8),
            ("disabledBtn", False, "#8b949e", 8),
            ("radiusLgBtn", True, "#a3261b", 12),
            ("radiusSmBtn", True, "#a3261b", 4),
            ("radiusZeroBtn", True, "#a3261b", 0),
        ]

        resting_img = view.grabWindow()
        for obj_name, enabled, edge_hex, expected_radius in cases:
            btn = view.rootObject().findChild(QQuickItem, obj_name)
            assert btn is not None, obj_name
            edge = btn.findChild(QQuickItem, "btnEdge")
            edge_fill = btn.findChild(QQuickItem, "btnEdgeFill")
            assert edge is not None and edge_fill is not None, obj_name
            assert edge.clip() is True, obj_name
            assert edge.isVisible() is enabled, obj_name
            assert int(btn.property("radius")) == expected_radius, obj_name
            assert edge.height() == 3, obj_name
            assert edge.width() == btn.width(), obj_name
            assert edge_fill.height() == btn.height(), obj_name
            assert edge_fill.width() == btn.width(), obj_name
            assert int(edge_fill.property("radius")) == expected_radius, obj_name

            origin = btn.mapToScene(QPoint(0, 0)).toPoint()
            bx, by, bw, bh = origin.x(), origin.y(), int(btn.width()), int(btn.height())

            for ox, oy in _corner_exterior_offsets(bw, bh, expected_radius):
                actual = resting_img.pixelColor(bx + ox, by + oy).name().lower()
                assert actual == bg_hex, f"{obj_name} resting pixel ({ox}, {oy}) protruded: {actual} != {bg_hex}"

            if enabled:
                for dy in (1, 2, 3):
                    actual = resting_img.pixelColor(bx + bw // 2, by + bh - dy).name().lower()
                    assert actual == edge_hex, f"{obj_name} resting bottom accent dy={dy}: {actual} != {edge_hex}"

        # Verify pressed state on representative variants (including danger/Clear, primary, normal, armed)
        for obj_name, edge_hex, expected_radius in [
            ("normalBtn", "#6b7580", 8),
            ("primaryBtn", "#0b3d27", 8),
            ("dangerBtn", "#a3261b", 8),
            ("armedBtn", "#6f1912", 8),
            ("warningBtn", "#b35900", 8),
        ]:
            btn = view.rootObject().findChild(QQuickItem, obj_name)
            assert btn is not None
            edge = btn.findChild(QQuickItem, "btnEdge")
            assert edge is not None
            pos = _center_in_scene(btn)
            QTest.mousePress(view, Qt.MouseButton.LeftButton, pos=pos)
            QTest.qWait(30)
            try:
                assert edge.height() == 1, obj_name
                pressed_img = view.grabWindow()
                origin = btn.mapToScene(QPoint(0, 0)).toPoint()
                bx, by, bw, bh = origin.x(), origin.y(), int(btn.width()), int(btn.height())
                for ox, oy in _corner_exterior_offsets(bw, bh, expected_radius):
                    actual = pressed_img.pixelColor(bx + ox, by + oy).name().lower()
                    assert actual == bg_hex, f"{obj_name} pressed pixel ({ox}, {oy}) protruded: {actual} != {bg_hex}"
                actual_edge = pressed_img.pixelColor(bx + bw // 2, by + bh - 1).name().lower()
                assert actual_edge == edge_hex, f"{obj_name} pressed bottom accent: {actual_edge} != {edge_hex}"
            finally:
                QTest.mouseRelease(view, Qt.MouseButton.LeftButton, pos=pos)
                QTest.qWait(30)
    finally:
        view.close()
    assert not [m for m in MESSAGES if ".qml" in m]


def test_sell_screen_clear_button_bottom_accent_has_no_corner_protrusion(app: QGuiApplication) -> None:
    controller = Controller()
    controller.start("Alex")
    controller.tap("bread")
    controller.tap("coffee")

    MESSAGES.clear()
    view = make_view(controller)
    view.show()
    QTest.qWait(50)
    try:
        for expected_text, expected_edge_hex in [("Clear", "#a3261b"), ("Tap again to clear", "#6f1912")]:
            clear_btn = next(
                (
                    item
                    for item in _walk(view.rootObject())
                    if item.isVisible()
                    and item.metaObject().className().startswith("Btn_")
                    and item.property("text") == expected_text
                ),
                None,
            )
            assert clear_btn is not None, expected_text
            assert (int(clear_btn.width()), int(clear_btn.height())) == (128, 48)
            assert int(clear_btn.property("radius")) == 8

            img = view.grabWindow()
            origin = clear_btn.mapToScene(QPoint(0, 0)).toPoint()
            bx, by, bw, bh = origin.x(), origin.y(), int(clear_btn.width()), int(clear_btn.height())
            surrounding_bg = img.pixelColor(bx - 2, by + bh - 1).name().lower()
            assert surrounding_bg != expected_edge_hex

            for ox, oy in _corner_exterior_offsets(bw, bh, 8):
                actual = img.pixelColor(bx + ox, by + oy).name().lower()
                assert actual == surrounding_bg, (
                    f"{expected_text} pixel ({ox}, {oy}) protruded: {actual} != {surrounding_bg}"
                )
            for dy in (1, 2, 3):
                actual = img.pixelColor(bx + bw // 2, by + bh - dy).name().lower()
                assert actual == expected_edge_hex, (
                    f"{expected_text} bottom accent dy={dy}: {actual} != {expected_edge_hex}"
                )

            if expected_text == "Clear":
                controller.clear()
                QTest.qWait(50)
    finally:
        view.setSource(QUrl())
        view.close()
        controller.close()
        controller.till.close()
    assert not [m for m in MESSAGES if ".qml" in m]
