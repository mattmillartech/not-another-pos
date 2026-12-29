"""Load the QML screens into a window."""

from __future__ import annotations

from pathlib import Path
from time import monotonic
from typing import Literal, Protocol

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QCloseEvent, QFont, QFontDatabase, QGuiApplication, QKeyEvent, QScreen
from PySide6.QtQuick import QQuickView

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

        if kb_scanner is not None:
            # The time of the press, not of its arrival: a busy till hands over many at once.
            at = event.timestamp() or int(monotonic() * 1000)
            editing = key in (Qt.Key.Key_Escape, Qt.Key.Key_Backspace) or is_clear
            if is_enter or text in ("\t", "\n", "\r"):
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
            elif editing and mode not in (InputMode.SCAN, InputMode.NONE):
                kb_scanner.reset()
            elif text:
                if kb_scanner.starts_burst(at):
                    self._before_lone = self._before_burst if kb_scanner.follows_lone_key(at) else None
                    self._before_burst = controller.field_snapshot()
                kb_scanner.key(text, at, repeated)

        handler = _KEY_HANDLERS.get(mode)
        if handler is not None and handler(
            controller, key, text, ctrl=ctrl, repeated=repeated, is_enter=is_enter, is_clear=is_clear
        ):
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
    absorb_tab: bool = False,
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
    if absorb_tab and text == "\t":
        return True
    if not ctrl and len(text) == 1 and text.isprintable():
        controller.nameKey(text)
        return True
    return False


def _handle_barcode_input(
    controller: Controller,
    key: int,
    text: str,
    *,
    ctrl: bool,
    repeated: bool,
    is_enter: bool,
    is_clear: bool,
) -> bool:
    return _handle_text_input(
        controller, key, text, ctrl=ctrl, repeated=repeated, is_enter=is_enter, is_clear=is_clear, absorb_tab=True
    )


def _handle_name_input(
    controller: Controller,
    key: int,
    text: str,
    *,
    ctrl: bool,
    repeated: bool,
    is_enter: bool,
    is_clear: bool,
) -> bool:
    return _handle_text_input(
        controller, key, text, ctrl=ctrl, repeated=repeated, is_enter=is_enter, is_clear=is_clear, absorb_tab=False
    )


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
            controller.setupOk()
        return True
    if key == Qt.Key.Key_Backspace:
        controller.setupBack()
        return True
    if not ctrl and len(text) == 1 and text in "0123456789":
        controller.setupKey(text)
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


_KEY_HANDLERS: dict[InputMode, _KeyHandler] = {
    InputMode.BARCODE: _handle_barcode_input,
    InputMode.NAME: _handle_name_input,
    InputMode.LOCK: _handle_lock_input,
    InputMode.SETUP: _handle_setup_input,
    InputMode.KEYPAD: _handle_keypad_input,
}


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


def other_screen(screens: list[QScreen], mine: QScreen) -> QScreen | None:
    """A screen showing something other than the clerk's, or None: a duplicated display is not one."""
    for screen in screens:
        if screen is not mine and not screen.geometry().intersects(mine.geometry()):
            return screen
    return None


class CustomerView(QQuickView):
    """The second window. It takes no typing and no taps, and never the focus from the till."""

    def __init__(self, controller: Controller, screen: QScreen) -> None:
        super().__init__()
        self.controller = controller  # must outlive the screens
        self.setTitle("Not Another POS (customer)")
        self.setFlags(
            Qt.WindowType.Window
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.WindowTransparentForInput
        )
        self.setResizeMode(QQuickView.ResizeMode.SizeRootObjectToView)
        self.setInitialProperties({"app": controller})
        self.setSource(QUrl.fromLocalFile(str(CUSTOMER_QML)))
        if self.status() != QQuickView.Status.Ready:
            raise RuntimeError("; ".join(error.toString() for error in self.errors()))
        self.setScreen(screen)
        self.setGeometry(screen.geometry())


def make_customer_view(controller: Controller, till_view: QQuickView) -> CustomerView | None:
    """The customer's window on the other screen, when this computer has one."""
    screens = QGuiApplication.screens()
    screen = other_screen(screens, till_view.screen()) if len(screens) > 1 else None
    return None if screen is None else CustomerView(controller, screen)
