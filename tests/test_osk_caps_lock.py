"""Regression tests for the on-screen keyboard Caps Lock toggle (issue #430)."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from PySide6.QtCore import QPoint, QRectF, Qt, QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtQml import QQmlExpression, qmlContext
from PySide6.QtQuick import QQuickItem, QQuickView
from PySide6.QtTest import QTest
from trial import wait_for_passcode
from ui_helpers import wait_out_shield

from napos import demo
from napos.devices import KeyboardScanner
from napos.ui.controller import Controller
from napos.ui.window import make_view


def _mount(controller: Controller) -> QQuickView:
    view = make_view(controller)
    view.show()
    QTest.qWait(40)
    return view


def _unmount(view: QQuickView) -> None:
    view.setSource(QUrl())
    view.close()
    QTest.qWait(20)


@pytest.fixture
def mounted(app: QGuiApplication) -> Iterator[tuple[Controller, QQuickView]]:
    controller = Controller(scanner=KeyboardScanner())
    view = _mount(controller)
    try:
        yield controller, view
    finally:
        _unmount(view)


def _unlock(controller: Controller) -> None:
    for digit in demo.ADMIN_PASSCODE:
        controller.lockKey(digit)
    controller.lockOk()
    wait_for_passcode(controller)


def _items(root: QQuickItem) -> list[QQuickItem]:
    found = [root]
    for child in root.childItems():
        found.extend(_items(child))
    return found


def _find_button(screen: QQuickItem, label: str) -> QQuickItem:
    for item in _items(screen):
        if item.isVisible() and item.property("text") == label and item.metaObject().className().startswith("Btn_"):
            return item
    raise AssertionError(f"button {label!r} not found")


def _tap_item(view: QQuickView, item: QQuickItem) -> None:
    center = item.mapToScene(QPoint(int(item.width() // 2), int(item.height() // 2)))
    wait_out_shield(view)
    QTest.mouseClick(view, Qt.MouseButton.LeftButton, pos=QPoint(int(center.x()), int(center.y())))
    QTest.qWait(20)


def _tap_button(view: QQuickView, screen: QQuickItem, label: str) -> None:
    _tap_item(view, _find_button(screen, label))


def _open_product_rename(controller: Controller) -> None:
    controller.start("Alex")
    controller.go("admin")
    _unlock(controller)
    controller.pick("coffee")
    controller.renameProduct()
    QTest.qWait(30)


def test_caps_lock_repeated_uppercase_toggle_off_and_visual_state(
    mounted: tuple[Controller, QQuickView],
) -> None:
    controller, view = mounted
    _open_product_rename(controller)
    screen = view.rootObject().findChild(QQuickItem, "nameScreen")
    assert screen is not None

    caps_btn = screen.findChild(QQuickItem, "capsLockBtn")
    shift_btn = screen.findChild(QQuickItem, "shiftBtn")
    assert caps_btn is not None and shift_btn is not None
    assert caps_btn.property("text") == "Caps Lock"
    assert caps_btn.property("note") == "OFF"
    assert not caps_btn.property("selected")
    assert not controller.view["naming"]["capsLock"]
    assert not controller.view["naming"]["shift"]

    # Clear pre-filled "Coffee" and type a lowercase search-like sequence by starting in search,
    # or type after a first letter where auto-cap is off.
    _tap_button(view, screen, "Clear")
    _tap_button(view, screen, "A")  # auto-cap at cursor 0
    assert controller.view["naming"]["text"] == "A"
    assert not controller.view["naming"]["upper"]

    # Turn Caps Lock ON: button shows ON/selected and letter keys switch to uppercase.
    _tap_item(view, caps_btn)
    assert controller.view["naming"]["capsLock"] is True
    assert controller.view["naming"]["upper"] is True
    assert caps_btn.property("selected") is True
    assert caps_btn.property("note") == "ON"
    assert _find_button(screen, "B") is not None

    # Repeated alphabetic keystrokes all stay uppercase without re-tapping Caps Lock.
    for letter in ("B", "C", "D"):
        _tap_button(view, screen, letter)
    assert controller.view["naming"]["text"] == "ABCD"
    assert controller.view["naming"]["capsLock"] is True
    assert caps_btn.property("selected") is True

    # Toggle Caps Lock OFF: returns to normal lowercase.
    _tap_item(view, caps_btn)
    assert controller.view["naming"]["capsLock"] is False
    assert controller.view["naming"]["upper"] is False
    assert caps_btn.property("selected") is False
    assert caps_btn.property("note") == "OFF"
    for letter in ("e", "f"):
        _tap_button(view, screen, letter)
    assert controller.view["naming"]["text"] == "ABCDef"


def test_shift_and_caps_lock_interaction_is_consistent(
    mounted: tuple[Controller, QQuickView],
) -> None:
    controller, view = mounted
    _open_product_rename(controller)
    screen = view.rootObject().findChild(QQuickItem, "nameScreen")
    assert screen is not None

    caps_btn = screen.findChild(QQuickItem, "capsLockBtn")
    shift_btn = screen.findChild(QQuickItem, "shiftBtn")
    assert caps_btn is not None and shift_btn is not None

    _tap_button(view, screen, "Clear")

    # 1. One-shot Shift still works independently when Caps Lock is OFF.
    _tap_button(view, screen, "A")  # auto-cap
    _tap_item(view, shift_btn)
    assert controller.view["naming"]["shift"] is True
    assert controller.view["naming"]["capsLock"] is False
    assert controller.view["naming"]["upper"] is True
    _tap_button(view, screen, "B")
    assert controller.view["naming"]["shift"] is False
    _tap_button(view, screen, "c")
    assert controller.view["naming"]["text"] == "ABc"

    # 2. With Caps Lock ON, Shift temporarily inverts one keystroke to lowercase without clearing Caps Lock.
    _tap_item(view, caps_btn)
    assert controller.view["naming"]["capsLock"] is True
    assert controller.view["naming"]["upper"] is True
    _tap_button(view, screen, "D")

    _tap_item(view, shift_btn)
    assert controller.view["naming"]["capsLock"] is True
    assert controller.view["naming"]["shift"] is True
    assert controller.view["naming"]["upper"] is False
    assert shift_btn.property("selected") is True
    assert caps_btn.property("selected") is True

    _tap_button(view, screen, "e")
    assert controller.view["naming"]["text"] == "ABcDe"
    assert controller.view["naming"]["shift"] is False
    assert controller.view["naming"]["capsLock"] is True
    assert controller.view["naming"]["upper"] is True

    _tap_button(view, screen, "F")
    assert controller.view["naming"]["text"] == "ABcDeF"

    # 3. Tapping Shift twice while Caps Lock is ON cancels Shift without affecting Caps Lock.
    _tap_item(view, shift_btn)
    assert controller.view["naming"]["upper"] is False
    _tap_item(view, shift_btn)
    assert controller.view["naming"]["shift"] is False
    assert controller.view["naming"]["capsLock"] is True
    assert controller.view["naming"]["upper"] is True

    # 4. Turning Caps Lock OFF while Shift is armed clears both cleanly.
    _tap_item(view, shift_btn)
    _tap_item(view, caps_btn)
    assert controller.view["naming"]["capsLock"] is False
    assert controller.view["naming"]["shift"] is False
    assert controller.view["naming"]["upper"] is False

    # 5. Tapping Caps Lock while Shift is armed locks uppercase cleanly without inverting.
    _tap_item(view, shift_btn)
    assert controller.view["naming"]["shift"] is True
    _tap_item(view, caps_btn)
    assert controller.view["naming"]["capsLock"] is True
    assert controller.view["naming"]["shift"] is False
    assert controller.view["naming"]["upper"] is True


def test_symbols_numbers_space_delete_clear_and_enter_unaffected_by_caps_lock(
    mounted: tuple[Controller, QQuickView],
) -> None:
    controller, view = mounted
    _open_product_rename(controller)
    screen = view.rootObject().findChild(QQuickItem, "nameScreen")
    assert screen is not None

    caps_btn = screen.findChild(QQuickItem, "capsLockBtn")
    assert caps_btn is not None

    _tap_button(view, screen, "Clear")
    _tap_item(view, caps_btn)
    assert controller.view["naming"]["capsLock"] is True

    for label in ("S", "K", "U", "Space", "#", "1", "2", "-", "A", "B"):
        _tap_button(view, screen, label)
    assert controller.view["naming"]["text"] == "SKU #12-AB"
    assert controller.view["naming"]["capsLock"] is True

    # Backspace deletes the last character and leaves Caps Lock ON.
    _tap_button(view, screen, "\u232b")
    assert controller.view["naming"]["text"] == "SKU #12-A"
    assert controller.view["naming"]["capsLock"] is True

    # Next letter is still uppercase.
    _tap_button(view, screen, "Z")
    assert controller.view["naming"]["text"] == "SKU #12-AZ"

    # OK commits the value and closes the keyboard.
    _tap_button(view, screen, "OK")
    assert not controller.view["naming"]
    assert controller.products["coffee"].name == "SKU #12-AZ"


def test_caps_lock_resets_on_close_reopen_and_field_switch() -> None:
    controller = Controller()
    controller.start("Alex")
    controller.go("admin")
    _unlock(controller)

    # Safe no-op when keyboard is closed.
    controller.nameCapsLock()
    assert not controller.view["naming"]

    # Turn Caps Lock ON in rename, then Cancel -> reopening must start with Caps Lock OFF.
    controller.pick("coffee")
    controller.renameProduct()
    controller.nameCapsLock()
    assert controller.view["naming"]["capsLock"] is True
    controller.nameCancel()
    assert not controller.view["naming"]

    controller.renameProduct()
    assert controller.view["naming"]["capsLock"] is False

    # Turn Caps Lock ON and commit with OK -> opening a different field must start with Caps Lock OFF.
    controller.nameClear()
    controller.nameCapsLock()
    for ch in "latte":
        controller.nameKey(ch)
    assert controller.view["naming"]["text"] == "LATTE"
    controller.nameOk()
    assert not controller.view["naming"]

    # Switch to a completely different field (search in sell screen, where auto-cap is also OFF).
    controller.go("sell")
    controller.openSearch()
    assert controller.view["naming"]["capsLock"] is False
    assert controller.view["naming"]["shift"] is False
    assert controller.view["naming"]["upper"] is False
    controller.nameKey("a")
    assert controller.view["naming"]["text"] == "a"


def test_field_snapshot_and_restore_preserves_caps_lock() -> None:
    controller = Controller()
    controller.start("Alex")
    controller.openSearch()
    controller.nameCapsLock()
    controller.nameKey("a")
    snap = controller.field_snapshot()

    controller.nameKey("b")
    controller.nameCapsLock()
    assert controller.view["naming"]["text"] == "AB"
    assert controller.view["naming"]["capsLock"] is False

    controller.field_restore(snap)
    assert controller.view["naming"]["text"] == "A"
    assert controller.view["naming"]["capsLock"] is True


def test_name_screen_layout_fits_1024x768_without_overlap_in_both_states(
    mounted: tuple[Controller, QQuickView],
) -> None:
    controller, view = mounted
    _open_product_rename(controller)
    screen = view.rootObject().findChild(QQuickItem, "nameScreen")
    assert screen is not None

    def check_fit() -> None:
        QTest.qWait(30)
        bounds = QRectF(0, 0, 1024, 768)
        labels: list[tuple[str, QRectF]] = []
        for item in _items(screen):
            if not item.isVisible():
                continue
            cls = item.metaObject().className()
            if cls.startswith("Btn_"):
                rect = item.mapRectToScene(QRectF(0, 0, item.width(), item.height()))
                assert bounds.contains(rect), (item.property("text"), rect)
                assert item.width() >= 48 and item.height() >= 48, (item.property("text"), rect)
                if item.property("primary"):
                    assert item.height() >= 64
            elif cls.startswith(("QQuickText", "Label_")) and item.property("text"):
                wide, high = item.property("contentWidth"), item.property("contentHeight")
                across, down = (
                    QQmlExpression(qmlContext(item), item, name).evaluate()[0]
                    for name in ("effectiveHorizontalAlignment", "verticalAlignment")
                )
                left = {2: 1.0, 4: 0.5}.get(across, 0.0) * (item.width() - wide)
                top = {64: 1.0, 128: 0.5}.get(down, 0.0) * (item.height() - high)
                rect = item.mapRectToScene(QRectF(left, top, wide, high))
                assert bounds.contains(rect), (item.property("text"), rect)
                labels.append((item.property("text"), rect))
        for i, (text_a, rect_a) in enumerate(labels):
            for text_b, rect_b in labels[i + 1 :]:
                shared = rect_a.intersected(rect_b)
                assert shared.width() <= 1 or shared.height() <= 4, (text_a, rect_a, text_b, rect_b)

    check_fit()
    controller.nameCapsLock()
    check_fit()
    controller.nameShift()
    check_fit()
