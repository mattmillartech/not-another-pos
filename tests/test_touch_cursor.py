"""Mixed touchscreen and physical mouse events on the clerk window."""

from PySide6.QtCore import QCoreApplication, QEvent, QPointF, Qt
from PySide6.QtGui import QGuiApplication, QMouseEvent, QPointingDevice
from PySide6.QtQuick import QQuickView
from PySide6.QtTest import QTest

from napos.ui.controller import Controller
from napos.ui.window import make_view


def _mouse_move(view: QQuickView, source: Qt.MouseEventSource, device: QPointingDevice | None = None) -> None:
    position = QPointF(30, 30)
    event = QMouseEvent(
        QEvent.Type.MouseMove,
        position,
        position,
        position,
        Qt.MouseButton.NoButton,
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        source,
        device or QPointingDevice.primaryPointingDevice(),
    )
    QCoreApplication.sendEvent(view, event)


def test_touch_hides_until_real_mouse_movement(qt_app: QGuiApplication) -> None:
    controller = Controller()
    view = make_view(controller)
    view.show()
    assert QTest.qWaitForWindowExposed(view)
    touch = QTest.createTouchDevice()
    blank = Qt.CursorShape.BlankCursor
    try:
        assert view.cursor().shape() != blank
        QTest.touchEvent(view, touch).press(0, QPointF(50, 100).toPoint(), view).commit()
        QCoreApplication.processEvents()
        assert view.cursor().shape() == blank
        for source in (
            Qt.MouseEventSource.MouseEventSynthesizedByQt,
            Qt.MouseEventSource.MouseEventSynthesizedBySystem,
            Qt.MouseEventSource.MouseEventSynthesizedByApplication,
        ):
            _mouse_move(view, source)
            assert view.cursor().shape() == blank
        QTest.touchEvent(view, touch).release(0, QPointF(50, 100).toPoint(), view).commit()
        QCoreApplication.processEvents()
        assert view.cursor().shape() == blank
        _mouse_move(view, Qt.MouseEventSource.MouseEventNotSynthesized)
        assert view.cursor().shape() != blank
        # A touchscreen may still produce a mouse event with a non-synthesized
        # source flag; its device identity must take precedence.
        _mouse_move(view, Qt.MouseEventSource.MouseEventNotSynthesized, device=touch)
        assert view.cursor().shape() == blank
        _mouse_move(view, Qt.MouseEventSource.MouseEventNotSynthesized)
        assert view.cursor().shape() != blank
        QTest.touchEvent(view, touch).press(0, QPointF(100, 100).toPoint(), view).commit()
        QCoreApplication.processEvents()
        QTest.touchEvent(view, touch).move(0, QPointF(120, 100).toPoint(), view).commit()
        QCoreApplication.processEvents()
        QTest.touchEvent(view, touch).release(0, QPointF(120, 100).toPoint(), view).commit()
        QCoreApplication.processEvents()
        assert view.cursor().shape() == blank
    finally:
        view.close()
