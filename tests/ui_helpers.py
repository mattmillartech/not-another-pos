"""Shared UI controller and offscreen QQuickView helpers for screen and trial tests."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, cast

from PySide6.QtCore import QObject, QPoint, QRectF, Qt, QUrl
from PySide6.QtQml import QQmlExpression, qmlContext
from PySide6.QtQuick import QQuickItem, QQuickView
from PySide6.QtTest import QTest
from trial import wait_for_passcode

from napos.services.till import Till
from napos.ui.controller import Controller
from napos.ui.window import make_view


def enter(controller: Controller, code: str = "1234") -> None:
    """Type a passcode on the lock keypad and confirm it."""
    for digit in code:
        controller.lockKey(digit)
    controller.lockOk()
    wait_for_passcode(controller)


def admin(controller: Controller, screen: str = "admin") -> None:
    """Open an admin screen, giving the passcode (or choosing it) when asked."""
    controller.go(screen)
    while cast(dict[str, Any], controller.view)["lock"]:
        enter(controller)


def type_keys(controller: Controller, text: str) -> None:
    """Send each character of ``text`` through ``controller.key``."""
    for pressed in text:
        controller.key(pressed)


def sell(controller: Controller, *keys: str, new_sale: bool = False) -> None:
    """Tap products, pay exact cash, and optionally start a new sale."""
    for key in keys:
        controller.tap(key)
    controller.go("pay")
    controller.quickCash(0)
    controller.acceptCash()
    if new_sale:
        controller.newSale()


def shield_up(view: QQuickView) -> bool:
    """Whether touches are being swallowed because an admin screen has just changed."""
    root = view.rootObject()
    shield = root.findChild(QObject, "inputShield") if root is not None else None
    return shield is not None and bool(shield.property("enabled"))


def wait_out_shield(view: QQuickView) -> None:
    """Wait until a touch reaches the screen again, as a person's next one would."""
    while shield_up(view):
        QTest.qWait(20)


def tap(view: QQuickView, x: int, y: int, *, before_ms: int = 0, after_ms: int = 30) -> None:
    """Click ``(x, y)`` on ``view`` with optional pre-click and post-click Qt event waits."""
    if before_ms > 0:
        QTest.qWait(before_ms)
    wait_out_shield(view)
    QTest.mouseClick(view, Qt.MouseButton.LeftButton, pos=QPoint(x, y))
    if after_ms > 0:
        QTest.qWait(after_ms)


def visible_labels(item: QQuickItem) -> list[tuple[str, QRectF, bool]]:
    """Every visible QML text item under ``item`` as ``(text, scene_rect, truncated)``."""
    found: list[tuple[str, QRectF, bool]] = []

    def walk(node: QQuickItem) -> None:
        if not node.isVisible():
            return
        text = node.property("text")
        if node.property("contentWidth") is not None and text and node.property("truncated") is not None:
            painted = node.mapRectToScene(node.boundingRect())
            found.append((str(text), painted, bool(node.property("truncated"))))
        for child in node.childItems():
            walk(child)

    walk(item)
    return found


def labels(item: QQuickItem) -> list[tuple[str, float, float, float, float]]:
    """Every visible text on screen, as ``(text, left, top, right, bottom)`` of its painted part."""
    return [(text, rect.left(), rect.top(), rect.right(), rect.bottom()) for text, rect, _ in visible_labels(item)]


@dataclass(frozen=True)
class Words:
    text: str
    at: QRectF  # what is drawn, not the space kept for it
    cut: bool
    size: int  # as drawn, after any shrinking


def visible_words(view: QQuickView) -> list[Words]:
    """Wait 50ms and collect every visible QML text item with its aligned painted rect and pixel size."""
    QTest.qWait(50)
    found: list[Words] = []

    def look(item: QQuickItem) -> None:
        if not item.isVisible():
            return
        if item.metaObject().className().startswith(("QQuickText", "Label_")) and item.property("text"):
            wide = float(item.property("contentWidth"))
            high = float(item.property("contentHeight"))
            ctx = qmlContext(item)
            assert ctx is not None
            across, down, size = (
                QQmlExpression(ctx, item, name).evaluate()[0]
                for name in ("effectiveHorizontalAlignment", "verticalAlignment", "fontInfo.pixelSize")
            )
            left = {2: 1.0, 4: 0.5}.get(across, 0.0) * (item.width() - wide)  # right, or in the middle
            top = {64: 1.0, 128: 0.5}.get(down, 0.0) * (item.height() - high)  # bottom, or in the middle
            at = item.mapRectToScene(QRectF(left, top, wide, high))
            found.append(Words(str(item.property("text")), at, bool(item.property("truncated")), int(size)))
        for child in item.childItems():
            look(child)

    root = view.rootObject()
    assert root is not None
    look(root)
    return found


def assert_no_text_overlap(
    view: QQuickView, *, check_truncated: bool = False, width: int = 1024, height: int = 768
) -> list[Words]:
    """Assert that no visible words extend past the viewport or overlap other words."""
    every = visible_words(view)
    bounds = QRectF(0, 0, width, height)
    for number, one in enumerate(every):
        if check_truncated:
            assert not one.cut, one.text
        assert bounds.contains(one.at), one
        for other in every[number + 1 :]:
            shared = one.at.intersected(other.at)
            assert shared.width() <= 1 or shared.height() <= 4, (one, other)
    return every


class ScreenHarness:
    """Shared offscreen ``QQuickView`` lifecycle and interaction harness for screen tests."""

    def __init__(
        self,
        controller: Controller | None = None,
        *,
        till: Till | None = None,
        messages: list[str] | None = None,
        start_clerk: str | None = None,
        wait_ms: int = 0,
    ) -> None:
        self.messages = messages
        if self.messages is not None:
            self.messages.clear()
        self.app = controller if controller is not None else Controller(till)
        self.view = make_view(self.app)
        self.view.show()
        if wait_ms > 0:
            QTest.qWait(wait_ms)
        if start_clerk is not None:
            self.app.start(start_clerk)

    def button(self, text: str) -> QQuickItem:
        """The one visible ``Btn`` with this label."""
        QTest.qWait(50)
        found: list[QQuickItem] = []

        def look(item: QQuickItem) -> None:
            if not item.isVisible():
                return
            if item.metaObject().className().startswith("Btn_") and item.property("text") == text:
                found.append(item)
            for child in item.childItems():
                look(child)

        root = self.view.rootObject()
        assert root is not None
        look(root)
        assert len(found) == 1, (text, len(found))
        return found[0]

    def words(self) -> list[Words]:
        return visible_words(self.view)

    def read(self, text: str) -> Words:
        """The one place that says ``text``, whole."""
        found = [word for word in self.words() if word.text == text]
        assert len(found) == 1, (text, [word.text for word in self.words()])
        assert not found[0].cut, text
        return found[0]

    def visible_texts(self) -> list[tuple[str, QRectF, bool]]:
        root = self.view.rootObject()
        assert root is not None
        return visible_labels(root)

    def tap(self, text: str) -> None:
        center = self.read(text).at.center().toPoint()
        self.tap_at(center.x(), center.y())

    def tap_at(self, x: int, y: int, *, before_ms: int = 0, after_ms: int = 30) -> None:
        tap(self.view, x, y, before_ms=before_ms, after_ms=after_ms)

    def clear(self) -> None:
        """No words are off the screen or over others."""
        assert_no_text_overlap(self.view)

    def write(self, text: str) -> None:
        for letter in text:
            self.app.nameKey(letter)
        self.app.nameOk()

    def press(self, text: str) -> None:
        type_keys(self.app, text)

    def enter(self, code: str = "1234") -> None:
        enter(self.app, code)

    def admin(self, screen: str = "admin", *, wait_ms: int = 0) -> dict[str, Any]:
        self.app.go(screen)
        if cast(dict[str, Any], self.app.view)["lock"]:
            self.enter()
        if wait_ms > 0:
            QTest.qWait(wait_ms)
        return cast(dict[str, Any], cast(dict[str, Any], self.app.view).get(screen, {}))

    def close(self, *, clear_source: bool = False) -> None:
        if clear_source:
            self.view.setSource(QUrl())
        self.view.close()
        if self.messages is not None:
            errors = [m for m in self.messages if ".qml" in m]
            assert not errors, errors


def header_buttons(view: QQuickView) -> dict[str, tuple[QRectF, bool]]:
    """What can be tapped in the header: where, and whether it is enabled."""
    QTest.qWait(50)
    found: dict[str, tuple[QRectF, bool]] = {}

    def walk(item: QQuickItem) -> None:
        if not item.isVisible():
            return
        if item.metaObject().className().startswith("Btn_"):
            rect = item.mapRectToScene(QRectF(0, 0, item.width(), item.height()))
            if rect.bottom() <= 56:
                found[item.property("text")] = (rect, item.isEnabled())
        for child in item.childItems():
            walk(child)

    root = view.rootObject()
    assert root is not None
    walk(root)
    return found
