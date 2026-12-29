"""Layout, scrolling, elision, and two-tap discount code removal on Settings and Sales tax screens."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace

import pytest
from PySide6.QtCore import QRectF
from PySide6.QtGui import QGuiApplication
from PySide6.QtQml import QQmlExpression, qmlContext
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest
from ui_helpers import ScreenHarness

from napos.domain.access import Person
from napos.domain.sale import Discount
from napos.domain.tax import TaxRate


def _qml_eval(item: QQuickItem, expression: str) -> object:
    ctx = qmlContext(item)
    assert ctx is not None
    expr = QQmlExpression(ctx, item, expression)
    value, is_undefined = expr.evaluate()
    assert not expr.hasError(), expr.error().toString()
    assert not is_undefined, expression
    return value


@pytest.fixture
def shop(qt_app: QGuiApplication, qt_messages: list[str]) -> Iterator[ScreenHarness]:
    assert qt_app
    harness = ScreenHarness(messages=qt_messages, start_clerk="Alex")
    yield harness
    harness.close()
    assert not [message for message in qt_messages if ".qml" in message]


def _item(shop: ScreenHarness, name: str, *, visible_only: bool = True) -> QQuickItem:
    QTest.qWait(50)
    root = shop.view.rootObject()
    assert root is not None

    def look(node: QQuickItem) -> QQuickItem | None:
        if node.objectName() == name and (not visible_only or node.isVisible()):
            return node
        return next((found for child in node.childItems() if (found := look(child))), None)

    found = look(root)
    assert found is not None, name
    return found


def _buttons(shop: ScreenHarness, text: str) -> list[QQuickItem]:
    QTest.qWait(50)
    found: list[QQuickItem] = []

    def look(node: QQuickItem) -> None:
        if not node.isVisible():
            return
        if node.metaObject().className().startswith("Btn_") and node.property("text") == text:
            found.append(node)
        for child in node.childItems():
            look(child)

    root = shop.view.rootObject()
    assert root is not None
    look(root)
    return found


def _box(node: QQuickItem) -> QRectF:
    return node.mapRectToScene(node.boundingRect())


def _add_code(shop: ScreenHarness, code: str, percent: str = "10") -> None:
    shop.app.startCode()
    shop.press(code)
    shop.app.saveCode()
    shop.press(percent)
    shop.app.saveCode()


def test_settings_right_column_scrolls_with_eight_admins_and_discount_codes(shop: ScreenHarness) -> None:
    app = shop.app
    extra_admins = [Person(f"Admin {idx}", admin=True, passcode="") for idx in range(2, 9)]
    app.till.keep(extra_admins)
    shop.admin("settings")
    assert sum(1 for person in app.view["people"] if person["admin"]) == 8

    # Add 2 more codes (3 total, so Add a code stays visible alongside 8 admins).
    _add_code(shop, "1010", "10")
    _add_code(shop, "2025", "15")
    assert len(app.view["codes"]) == 3

    flickable = _item(shop, "settingsRightFlickable")
    scrollbar = _item(shop, "settingsRightScrollBar")
    assert flickable.clip() is True
    assert _qml_eval(flickable, "boundsBehavior === Flickable.StopAtBounds") is True
    assert float(flickable.property("contentHeight")) > flickable.height()
    assert _box(flickable) == QRectF(524, 72, 484, 680)
    assert scrollbar.isVisible()

    # Scroll to the bottom so discount codes and Add a code sit cleanly inside the viewport.
    max_y = float(flickable.property("contentHeight")) - flickable.height()
    flickable.setProperty("contentY", max_y)
    QTest.qWait(50)

    add_btn = shop.button("Add a code")
    add_rect = _box(add_btn)
    assert add_rect.top() >= 72
    assert add_rect.bottom() <= 752
    assert add_rect.right() <= 1008

    # Tapping Add a code after scrolling opens the discount entry flow.
    center = add_rect.center().toPoint()
    shop.tap_at(center.x(), center.y())
    assert app.view["newCode"]
    app.cancelCode()

    # With 4 discount codes (the cap), all 4 rows remain reachable by scrolling without clipping.
    _add_code(shop, "3030", "20")
    assert len(app.view["codes"]) == 4
    QTest.qWait(50)
    max_y = float(flickable.property("contentHeight")) - flickable.height()
    flickable.setProperty("contentY", max_y)
    QTest.qWait(50)

    remove_buttons = _buttons(shop, "Remove")
    assert len(remove_buttons) == 4
    last_remove_rect = _box(remove_buttons[-1])
    assert last_remove_rect.top() >= 72
    assert last_remove_rect.bottom() <= 752


def test_settings_and_tax_gutters_and_top_baselines_align(shop: ScreenHarness) -> None:
    app = shop.app
    shop.admin("settings")
    shop.clear()

    sales_tax_btn = _box(shop.button("Sales tax: off"))
    staff_btn = _box(shop.button("Staff"))
    right_list = _box(_item(shop, "settingsRightFlickable"))
    assert sales_tax_btn.left() == 16
    assert sales_tax_btn.top() == 72
    assert staff_btn.top() == 72
    assert staff_btn.right() == 500
    assert right_list.left() == 524
    assert right_list.top() == 72
    assert right_list.left() - staff_btn.right() == 24
    assert right_list.right() == 1008

    settings_error = _item(shop, "settingsErrorLabel", visible_only=False)
    assert _qml_eval(settings_error, "wrapMode === Text.WordWrap") is True

    # Discount entry right pane also aligns at y: 72 with 24px gutter.
    app.startCode()
    shop.clear()
    entry_pane = _box(_item(shop, "settingsDiscountEntry"))
    assert entry_pane.left() == 524
    assert entry_pane.top() == 72
    assert entry_pane.right() == 1008
    app.cancelCode()

    # Tax screen: left and right panes align at y: 72 with 24px gutter.
    app.go("tax")
    app.toggleTax()
    shop.clear()
    tax_toggle = _box(shop.button("Charge sales tax: yes"))
    tax_included = _box(shop.button("Tax is added to shelf prices"))
    assert tax_toggle.left() == 16
    assert tax_toggle.top() == 72
    assert tax_included.top() == 72
    assert tax_included.right() == 500

    tax_error = _item(shop, "taxErrorLabel", visible_only=False)
    assert _qml_eval(tax_error, "wrapMode === Text.WordWrap") is True

    first_key = app.view["taxSettings"]["rates"][0]["key"]
    app.editRate(first_key)
    shop.clear()
    rate_editor = _box(_item(shop, "taxRateEditor"))
    assert rate_editor.left() == 524
    assert rate_editor.top() == 72
    assert rate_editor.left() - tax_included.right() == 24
    assert rate_editor.right() == 1008


def test_tax_rate_editor_heading_elides_long_rate_name(shop: ScreenHarness) -> None:
    app = shop.app
    long_name = "Municipal Hospitality and Tourism Surcharge Special Assessment Rate"
    long_rate = TaxRate("long_rate", long_name, 1250)
    app.till.set_tax(replace(app.tax, enabled=True, rates=(*app.tax.rates, long_rate)))
    app.changed.emit()

    shop.admin("tax")
    app.editRate("long_rate")
    QTest.qWait(50)

    heading = _item(shop, "taxRateEditorHeading")
    heading_rect = _box(heading)
    assert heading.width() == 484
    assert heading_rect.left() == 524
    assert heading_rect.right() <= 1008
    assert bool(heading.property("truncated")) is True
    shop.clear()


def test_discount_code_remove_requires_two_taps_and_clears_armed_state(
    shop: ScreenHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = shop.app
    shop.admin("settings")
    _add_code(shop, "2025", "10")
    codes_before = [c["code"] for c in app.view["codes"]]
    assert "555" in codes_before and "2025" in codes_before

    remove_calls: list[str] = []
    original_put_code = app.till.put_code

    def spy_put_code(code: str, discount: Discount | None) -> None:
        if discount is None:
            remove_calls.append(code)
        original_put_code(code, discount)

    monkeypatch.setattr(app.till, "put_code", spy_put_code)

    remove_buttons = sorted(_buttons(shop, "Remove"), key=lambda b: _box(b).top())
    assert len(remove_buttons) == 2
    first_remove = remove_buttons[0]
    assert bool(first_remove.property("danger")) is True
    assert bool(first_remove.property("selected")) is False
    assert first_remove.height() >= 56
    remove_rect = _box(first_remove)

    # First tap arms inline confirmation without removing the code.
    center = remove_rect.center().toPoint()
    shop.tap_at(center.x(), center.y())
    assert remove_calls == []
    assert len(app.view["codes"]) == 2
    shop.clear()

    keep_btn = shop.button("Keep")
    confirm_btn = shop.button("Confirm")
    assert _box(keep_btn) == remove_rect
    assert bool(confirm_btn.property("danger")) is True
    assert bool(confirm_btn.property("selected")) is True
    assert _box(confirm_btn).right() < _box(keep_btn).left()

    # Tapping the same spot again (stray double tap) hits Keep and disarms safely.
    shop.tap_at(center.x(), center.y())
    assert remove_calls == []
    assert _buttons(shop, "Confirm") == []
    assert _buttons(shop, "Keep") == []
    assert len(_buttons(shop, "Remove")) == 2

    # Arm again, then open Add a code and cancel: armed state clears.
    shop.tap_at(center.x(), center.y())
    assert len(_buttons(shop, "Confirm")) == 1
    app.startCode()
    QTest.qWait(30)
    app.cancelCode()
    QTest.qWait(30)
    assert _buttons(shop, "Confirm") == []

    # Arm again, then leave the screen and return: armed state clears.
    shop.tap_at(center.x(), center.y())
    assert len(_buttons(shop, "Confirm")) == 1
    app.go("tax")
    QTest.qWait(30)
    app.go("settings")
    QTest.qWait(30)
    assert _buttons(shop, "Confirm") == []

    # Arm again, then mutate the code list: armed state clears.
    shop.tap_at(center.x(), center.y())
    assert len(_buttons(shop, "Confirm")) == 1
    _add_code(shop, "777", "5")
    QTest.qWait(30)
    assert _buttons(shop, "Confirm") == []

    # Arm and tap Confirm: calls removeCode once and removes the code.
    first_remove = min(_buttons(shop, "Remove"), key=lambda b: _box(b).top())
    first_center = _box(first_remove).center().toPoint()
    shop.tap_at(first_center.x(), first_center.y())
    confirm_center = _box(shop.button("Confirm")).center().toPoint()
    shop.tap_at(confirm_center.x(), confirm_center.y())
    assert len(remove_calls) == 1
    assert remove_calls[0] not in [c["code"] for c in app.view["codes"]]
    assert _buttons(shop, "Confirm") == []
