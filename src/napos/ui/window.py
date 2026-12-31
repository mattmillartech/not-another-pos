"""Load the QML screens into a window."""

from __future__ import annotations

import os
from contextlib import suppress
from pathlib import Path
from time import monotonic
from typing import Literal, Protocol

from PySide6.QtCore import QEvent, QRect, Qt, QUrl
from PySide6.QtGui import (
    QCloseEvent,
    QCursor,
    QFont,
    QFontDatabase,
    QGuiApplication,
    QInputDevice,
    QKeyEvent,
    QMouseEvent,
    QScreen,
)
from PySide6.QtQuick import QQuickItem, QQuickView

from ..devices import KeyboardScanner
from .controller import Controller
from .pictures import PICTURE_PROVIDER, PictureProvider
from .state import InputMode

RunMode = Literal["demo", "trial"]

QML = Path(__file__).parent / "qml" / "Main.qml"
CUSTOMER_QML = QML.with_name("CustomerScreen.qml")
FONTS = Path(__file__).parent / "fonts"


def use_bundled_font() -> str:
    """Draw every screen in the font that ships with the app.

    Each system has its own default font, and a wider one pushes text into the
    buttons. The screens are fixed at 1024x768, so they need one set of widths.
    """
    # The offscreen Windows platform plugin may not enumerate system fonts.
    # Register the installed files in-process, without copying or redistributing them.
    windows = os.environ.get("SYSTEMROOT")
    if os.name == "nt" and windows and Path(windows).is_absolute():
        for filename, family in (("consola.ttf", "Consolas"), ("cour.ttf", "Courier New")):
            if family in QFontDatabase.families():
                break
            path = Path(windows) / "Fonts" / filename
            if path.is_file() and QFontDatabase.addApplicationFont(str(path)) >= 0:
                break
    families: list[str] = []
    for name in ("Inter-Regular.otf", "Inter-Bold.otf"):
        number = QFontDatabase.addApplicationFont(str(FONTS / name))
        if number < 0:
            raise RuntimeError(f"the font {name} could not be loaded")
        families += QFontDatabase.applicationFontFamilies(number)
    QGuiApplication.setFont(QFont(families[0]))
    return families[0]


class TillView(QQuickView):
    """The window. Routes physical keys by active input mode, and listens for the scanner in every one."""

    def __init__(self, controller: Controller) -> None:
        super().__init__()
        self.controller = controller  # must outlive the screens
        self._before_burst = controller.field_snapshot()
        self._before_lone: tuple[object, ...] | None = None
        self._scan_ended: int | None = None  # when the Enter or Tab that ended the last scan came
        self._touch_cursor_hidden = False

    def event(self, event: QEvent) -> bool:
        """Keep the clerk's pointer out of the way during direct touch.

        Do not consume events: Qt Quick still gets the original touch and mouse
        input. A touch-generated mouse event must never switch back to mouse mode.
        Set the window cursor after Qt Quick has processed the input, since its
        hover handling can also choose a cursor.
        """
        kind = event.type()
        touch = kind in (
            QEvent.Type.TouchBegin,
            QEvent.Type.TouchUpdate,
            QEvent.Type.TouchEnd,
            QEvent.Type.TouchCancel,
        )
        if touch:
            self._touch_cursor_hidden = True
        elif isinstance(event, QMouseEvent):
            device_type = event.pointingDevice().type()
            if device_type == QInputDevice.DeviceType.TouchScreen:
                self._touch_cursor_hidden = True
            elif (
                kind in (QEvent.Type.MouseMove, QEvent.Type.MouseButtonPress)
                and event.source() == Qt.MouseEventSource.MouseEventNotSynthesized
                and device_type in (QInputDevice.DeviceType.Mouse, QInputDevice.DeviceType.TouchPad)
                and getattr(self, "_touch_cursor_hidden", False)
            ):
                self._touch_cursor_hidden = False
                self.unsetCursor()
        handled = super().event(event)
        if (
            (touch or isinstance(event, QMouseEvent))
            and getattr(self, "_touch_cursor_hidden", False)
            and self.cursor().shape() != Qt.CursorShape.BlankCursor
        ):
            self.setCursor(QCursor(Qt.CursorShape.BlankCursor))
        return handled

    def _teardown(self) -> None:
        self.controller.stop_timers()
        if not self.source().isEmpty():
            self.setSource(QUrl())

    def closeEvent(self, event: QCloseEvent) -> None:
        self._teardown()
        super().closeEvent(event)

    def close(self) -> bool:
        self._teardown()
        return super().close()

    def _focused_modal_control(self, mode: InputMode) -> QQuickItem | None:
        item = self.activeFocusItem()
        if item is None or not item.isVisible() or not item.isEnabled():
            return None
        if not bool(item.property("activeFocusOnTab")):
            return None
        root = self.rootObject()
        if root is None:
            return None
        scope_name = "screenFocusScope" if mode == InputMode.SETUP else "modalFocusScope"
        scope = root.findChild(QQuickItem, scope_name)
        if not isinstance(scope, QQuickItem) or not scope.isVisible():
            return None
        cur: QQuickItem | None = item
        while cur is not None:
            if cur is scope:
                return item
            cur = cur.parentItem()
        return None

    def keyPressEvent(self, event: QKeyEvent) -> None:
        controller = self.controller
        scanner = controller.scanner
        kb_scanner = scanner if isinstance(scanner, KeyboardScanner) else None
        mode = controller.input_mode
        key = event.key()
        text = event.text()
        mods = event.modifiers()
        ctrl = bool(mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.MetaModifier))
        repeated = event.isAutoRepeat()
        is_enter = key in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
        is_clear = key == Qt.Key.Key_Delete or (ctrl and key in (Qt.Key.Key_Backspace, Qt.Key.Key_U, Qt.Key.Key_K))
        focused_modal_control = self._focused_modal_control(mode) if mode in _MODAL_ENTRY_MODES else None

        if kb_scanner is not None:
            # The time of the press, not of its arrival: a busy till hands over many at once.
            at = event.timestamp() or int(monotonic() * 1000)
            editing = key in (Qt.Key.Key_Escape, Qt.Key.Key_Backspace) or is_clear
            if is_enter or key == Qt.Key.Key_Tab or text in ("\t", "\n", "\r"):
                # A scanner types wherever the keyboard does. Its code is taken back out of the field
                # before the scan is delivered, and its Enter confirms nothing: a field
                # that wants scans is given the code instead. Nor does the second of
                # the two ends that some send.
                if self._scan_ended is not None and 0 <= at - self._scan_ended <= kb_scanner.GAP:
                    self._scan_ended = at
                    event.accept()
                    return
                burst = kb_scanner.ends_burst(at)
                if burst:
                    controller.field_restore(self._before_lone or self._before_burst)
                if burst and controller.field_takes_scan:
                    controller.scan_field(kb_scanner.take())
                elif not kb_scanner.key(text or "\r", at, repeated) and burst:
                    controller.scan_not_read()
                if burst:
                    self._scan_ended = at
                    event.accept()
                    return
            elif (editing and mode not in (InputMode.SCAN, InputMode.NONE)) or (
                key == Qt.Key.Key_Space
                and (mode not in _MODAL_ENTRY_MODES or focused_modal_control is not None)
                and kb_scanner.starts_burst(at)
            ):
                kb_scanner.reset()
            elif text:
                if kb_scanner.starts_burst(at):
                    self._before_lone = self._before_burst if kb_scanner.follows_lone_key(at) else None
                    self._before_burst = controller.field_snapshot()
                kb_scanner.key(text, at, repeated)

        if mode not in _MODAL_ENTRY_MODES and not ctrl and key in _QML_FOCUS_KEYS:
            super().keyPressEvent(event)
            return

        if focused_modal_control is not None and not ctrl and key in _MODAL_ACTIVATION_KEYS:
            super().keyPressEvent(event)
            return

        handler = _KEY_HANDLERS.get(mode)
        if handler is not None and handler(
            controller, key, text, ctrl=ctrl, repeated=repeated, is_enter=is_enter, is_clear=is_clear
        ):
            if focused_modal_control is not None and controller.input_mode == mode:
                focused_modal_control.setFocus(False)
            event.accept()
            return
        super().keyPressEvent(event)


class _KeyHandler(Protocol):
    def __call__(
        self,
        controller: Controller,
        key: int,
        text: str,
        *,
        ctrl: bool,
        repeated: bool,
        is_enter: bool,
        is_clear: bool,
    ) -> bool: ...


def _handle_text_input(
    controller: Controller,
    key: int,
    text: str,
    *,
    ctrl: bool,
    repeated: bool,
    is_enter: bool,
    is_clear: bool,
) -> bool:
    if key == Qt.Key.Key_Escape:
        if not repeated:
            controller.nameCancel()
        return True
    if is_clear:
        controller.nameClear()
        return True
    if key == Qt.Key.Key_Backspace:
        controller.nameBack()
        return True
    if key in (Qt.Key.Key_Left, Qt.Key.Key_Right):
        controller.nameStep(-1 if key == Qt.Key.Key_Left else 1)
        return True
    if key in (Qt.Key.Key_Home, Qt.Key.Key_End):
        controller.nameCursor(0 if key == Qt.Key.Key_Home else 1 << 30)
        return True
    if is_enter:
        if not repeated:
            controller.nameOk()
        return True
    if not ctrl and len(text) == 1 and text.isprintable():
        controller.nameKey(text)
        return True
    return False


def _handle_lock_input(
    controller: Controller,
    key: int,
    text: str,
    *,
    ctrl: bool,
    repeated: bool,
    is_enter: bool,
    is_clear: bool,
) -> bool:
    if key == Qt.Key.Key_Escape:
        if not repeated:
            controller.lockCancel()
        return True
    if is_enter:
        if not repeated:
            controller.lockOk()
        return True
    if key == Qt.Key.Key_Backspace:
        controller.lockBack()
        return True
    if not ctrl and len(text) == 1 and text in "0123456789":
        controller.lockKey(text)
        return True
    return False


def _handle_setup_input(
    controller: Controller,
    key: int,
    text: str,
    *,
    ctrl: bool,
    repeated: bool,
    is_enter: bool,
    is_clear: bool,
) -> bool:
    if is_enter:
        if not repeated:
            controller._setup_ctrl.setupOk()
        return True
    if key == Qt.Key.Key_Backspace:
        controller._setup_ctrl.setupBack()
        return True
    if not ctrl and len(text) == 1 and text in "0123456789":
        controller._setup_ctrl.setupKey(text)
        return True
    return False


def _handle_keypad_input(
    controller: Controller,
    key: int,
    text: str,
    *,
    ctrl: bool,
    repeated: bool,
    is_enter: bool,
    is_clear: bool,
) -> bool:
    if key == Qt.Key.Key_Backspace:
        controller.key("back")
        return True
    if not ctrl and len(text) == 1 and text in "0123456789.:":
        controller.key(text)
        return True
    return False


_MODAL_ENTRY_MODES: frozenset[InputMode] = frozenset(
    {
        InputMode.BARCODE,
        InputMode.NAME,
        InputMode.LOCK,
        InputMode.SETUP,
    }
)

_QML_FOCUS_KEYS: frozenset[int] = frozenset(
    {
        Qt.Key.Key_Tab,
        Qt.Key.Key_Backtab,
        Qt.Key.Key_Left,
        Qt.Key.Key_Right,
        Qt.Key.Key_Up,
        Qt.Key.Key_Down,
        Qt.Key.Key_Return,
        Qt.Key.Key_Enter,
        Qt.Key.Key_Space,
    }
)

_MODAL_ACTIVATION_KEYS: frozenset[int] = frozenset(
    {
        Qt.Key.Key_Return,
        Qt.Key.Key_Enter,
        Qt.Key.Key_Space,
    }
)

_KEY_HANDLERS: dict[InputMode, _KeyHandler] = {
    InputMode.BARCODE: _handle_text_input,
    InputMode.NAME: _handle_text_input,
    InputMode.LOCK: _handle_lock_input,
    InputMode.SETUP: _handle_setup_input,
    InputMode.KEYPAD: _handle_keypad_input,
}


def clerk_fullscreen_flags(platform: str, flags: Qt.WindowType, *, fullscreen: bool) -> Qt.WindowType:
    """Stay above an X11 panel only while the clerk window is fullscreen.

    Wayland does not get this hint: a stays-on-top clerk window there can cover
    the customer display. The desktop panel process and its settings are never changed.
    """
    stays = Qt.WindowType.WindowStaysOnTopHint
    if fullscreen and platform == "xcb":
        return flags | stays
    return flags & ~stays


def present_clerk_window(view: QQuickView, *, fullscreen: bool) -> None:
    """Show the clerk window over its whole output, or maximized when not fullscreen.

    Fullscreen uses ``screen.geometry()``, the full output, not the area left
    after a desktop panel. ``showFullScreen()`` alone leaves an XFCE panel that
    stacks above fullscreen windows still visible.
    """
    # platformName() is "xcb" until a QGuiApplication exists, which would raise
    # the clerk window on Wayland. Trust the platform only after the app starts.
    # instance() is typed as QCoreApplication, which has no platformName.
    # Call the static method only after an application exists. Before that it
    # reports "xcb" even on Wayland.
    platform = QGuiApplication.platformName() if QGuiApplication.instance() is not None else ""
    flags = clerk_fullscreen_flags(platform, view.flags(), fullscreen=fullscreen)
    if flags != view.flags():
        view.setFlags(flags)
    if fullscreen:
        screen = view.screen()
        if screen is not None:
            view.setGeometry(screen.geometry())
        view.showFullScreen()
    else:
        view.showMaximized()


def make_view(controller: Controller, mode: RunMode | None = None) -> QQuickView:
    use_bundled_font()
    resolved_mode: RunMode = mode if mode is not None else ("trial" if controller.till.saves else "demo")
    view = TillView(controller)
    view.setTitle(f"Not Another POS ({resolved_mode})")
    view.setResizeMode(QQuickView.ResizeMode.SizeRootObjectToView)
    view.engine().addImageProvider(PICTURE_PROVIDER, PictureProvider(controller.picture_bytes))
    view.setInitialProperties({"app": controller})
    view.setSource(QUrl.fromLocalFile(str(QML)))
    if view.status() != QQuickView.Status.Ready:
        raise RuntimeError("; ".join(error.toString() for error in view.errors()))
    view.resize(1024, 768)
    return view


def _screens_separate(first: QScreen | None, second: QScreen | None) -> bool:
    """Whether two screens are distinct and do not share any display area."""
    if first is None or second is None or first == second:
        return False
    try:
        return not first.geometry().intersects(second.geometry())
    except RuntimeError:
        return False


def other_screen(screens: list[QScreen], mine: QScreen) -> QScreen | None:
    """A screen showing something other than the clerk's, or None: a duplicated display is not one."""
    for screen in screens:
        if _screens_separate(screen, mine):
            return screen
    return None


class CustomerView(QQuickView):
    """The second window. It takes no typing and no taps, and never the focus from the till."""

    def __init__(self, controller: Controller, screen: QScreen) -> None:
        super().__init__()
        self.controller = controller  # must outlive the screens
        self._closed = False
        self._till_view: QQuickView | None = None
        self._customer_screen: QScreen | None = None
        self._till_screen: QScreen | None = None
        self._watched_app: QGuiApplication | None = None
        self._watching_screen_changes = False
        self.setTitle("Not Another POS (customer)")
        self.setFlags(
            Qt.WindowType.Window
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.WindowTransparentForInput
        )
        self.setResizeMode(QQuickView.ResizeMode.SizeRootObjectToView)
        self.engine().addImageProvider(PICTURE_PROVIDER, PictureProvider(controller.picture_bytes))
        self.setInitialProperties({"app": controller})
        self.setSource(QUrl.fromLocalFile(str(CUSTOMER_QML)))
        if self.status() != QQuickView.Status.Ready:
            raise RuntimeError("; ".join(error.toString() for error in self.errors()))
        self.setScreen(screen)
        self.setGeometry(screen.geometry())

    def watch_screen(self, till_view: QQuickView, screen: QScreen | None = None) -> None:
        """Close this window if its screen disconnects, matches the till's screen, or overlaps it."""
        if self._closed:
            return
        self._unwatch_screens()
        self._till_view = till_view
        customer_screen = self.screen()
        if screen is not None and customer_screen != screen:
            self._dismiss()
            return
        till_screen = till_view.screen()
        if not _screens_separate(customer_screen, till_screen):
            self._dismiss()
            return
        app = QGuiApplication.instance()
        if isinstance(app, QGuiApplication):
            app.screenRemoved.connect(self._on_screen_removed)
            self._watched_app = app
        self.screenChanged.connect(self._on_customer_screen_changed)
        self._watching_screen_changes = True
        till_view.screenChanged.connect(self._on_till_screen_changed)
        self._customer_screen = customer_screen
        self._till_screen = till_screen
        self._connect_customer_geometry()
        self._connect_till_geometry()

    def _connect_customer_geometry(self) -> None:
        if self._customer_screen is not None:
            self._customer_screen.geometryChanged.connect(self._on_customer_geometry_changed)

    def _disconnect_customer_geometry(self) -> None:
        if self._customer_screen is not None:
            with suppress(RuntimeError, TypeError):
                self._customer_screen.geometryChanged.disconnect(self._on_customer_geometry_changed)
            self._customer_screen = None

    def _connect_till_geometry(self) -> None:
        if self._till_screen is not None:
            self._till_screen.geometryChanged.connect(self._on_till_geometry_changed)

    def _disconnect_till_geometry(self) -> None:
        if self._till_screen is not None:
            with suppress(RuntimeError, TypeError):
                self._till_screen.geometryChanged.disconnect(self._on_till_geometry_changed)
            self._till_screen = None

    def _on_screen_removed(self, screen: QScreen) -> None:
        if self._closed:
            return
        if screen == self._customer_screen or screen == self.screen():
            self._dismiss()
            return
        if screen == self._till_screen:
            self._disconnect_till_geometry()
            new_till_screen = self._till_view.screen() if self._till_view is not None else None
            if new_till_screen == screen or not _screens_separate(self._customer_screen, new_till_screen):
                self._dismiss()
                return
            self._till_screen = new_till_screen
            self._connect_till_geometry()
            return
        if not _screens_separate(self._customer_screen, self._till_screen):
            self._dismiss()

    def _on_customer_screen_changed(self, screen: QScreen | None) -> None:
        if self._closed:
            return
        self._disconnect_customer_geometry()
        if not _screens_separate(screen, self._till_screen):
            self._dismiss()
            return
        self._customer_screen = screen
        self._connect_customer_geometry()

    def _on_till_screen_changed(self, screen: QScreen | None) -> None:
        if self._closed:
            return
        self._disconnect_till_geometry()
        if not _screens_separate(self._customer_screen, screen):
            self._dismiss()
            return
        self._till_screen = screen
        self._connect_till_geometry()

    def _on_customer_geometry_changed(self, geometry: QRect) -> None:
        if self._closed:
            return
        if self._customer_screen is None or self._till_screen is None or self._customer_screen == self._till_screen:
            self._dismiss()
            return
        try:
            overlaps = geometry.intersects(self._till_screen.geometry())
        except RuntimeError:
            overlaps = True
        if overlaps:
            self._dismiss()

    def _on_till_geometry_changed(self, geometry: QRect) -> None:
        if self._closed:
            return
        if self._customer_screen is None or self._till_screen is None or self._customer_screen == self._till_screen:
            self._dismiss()
            return
        try:
            overlaps = self._customer_screen.geometry().intersects(geometry)
        except RuntimeError:
            overlaps = True
        if overlaps:
            self._dismiss()

    def _unwatch_screens(self) -> None:
        self._disconnect_customer_geometry()
        self._disconnect_till_geometry()
        if self._watched_app is not None:
            with suppress(RuntimeError, TypeError):
                self._watched_app.screenRemoved.disconnect(self._on_screen_removed)
            self._watched_app = None
        if self._watching_screen_changes:
            with suppress(RuntimeError, TypeError):
                self.screenChanged.disconnect(self._on_customer_screen_changed)
            self._watching_screen_changes = False
            if self._till_view is not None:
                with suppress(RuntimeError, TypeError):
                    self._till_view.screenChanged.disconnect(self._on_till_screen_changed)
        self._till_view = None
        self._customer_screen = None
        self._till_screen = None

    def _teardown(self) -> None:
        self._closed = True
        self._unwatch_screens()
        if not self.source().isEmpty():
            self.setSource(QUrl())

    def _dismiss(self) -> None:
        if self._closed:
            return
        till_view = self._till_view
        self.close()
        if till_view is not None:
            with suppress(RuntimeError):
                till_view.requestActivate()

    def closeEvent(self, event: QCloseEvent) -> None:
        self._teardown()
        super().closeEvent(event)

    def close(self) -> bool:
        self._teardown()
        return super().close()


def make_customer_view(controller: Controller, till_view: QQuickView) -> CustomerView | None:
    """The customer's window on the other screen, when this computer has one."""
    screens = QGuiApplication.screens()
    screen = other_screen(screens, till_view.screen()) if len(screens) > 1 else None
    if screen is None:
        return None
    customer = CustomerView(controller, screen)
    customer.watch_screen(till_view, screen)
    return None if customer.source().isEmpty() else customer
