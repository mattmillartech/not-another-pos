"""Load the QML screens into a window."""

from __future__ import annotations

from pathlib import Path
from time import monotonic
from typing import Literal

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QCloseEvent, QFont, QFontDatabase, QGuiApplication, QKeyEvent
from PySide6.QtQuick import QQuickView

from ..devices import KeyboardScanner
from .controller import Controller

RunMode = Literal["demo", "trial"]

QML = Path(__file__).parent / "qml" / "Main.qml"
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
    """The window. Routes physical keys by active input mode and gates KeyboardScanner."""

    def __init__(self, controller: Controller) -> None:
        super().__init__()
        self.controller = controller  # must outlive the screens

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

        if mode == "scan":
            if kb_scanner is not None:
                # The time of the press, not of its arrival: a busy till hands over many at once.
                kb_scanner.key(text, event.timestamp() or int(monotonic() * 1000), repeated)
            super().keyPressEvent(event)
            return

        if mode == "barcode":
            if key == Qt.Key.Key_Escape:
                if kb_scanner is not None:
                    kb_scanner.reset()
                if not repeated:
                    controller.nameCancel()
                event.accept()
                return
            if is_clear:
                if kb_scanner is not None:
                    kb_scanner.reset()
                controller.nameClear()
                event.accept()
                return
            if key == Qt.Key.Key_Backspace:
                if kb_scanner is not None:
                    kb_scanner.reset()
                controller.nameBack()
                event.accept()
                return
            if is_enter:
                at = event.timestamp() or int(monotonic() * 1000)
                scanned_code = kb_scanner is not None and kb_scanner.key(text or "\r", at, repeated)
                if not scanned_code and not repeated:
                    controller.nameOk()
                event.accept()
                return
            if text == "\t":
                if kb_scanner is not None:
                    kb_scanner.key(text, event.timestamp() or int(monotonic() * 1000), repeated)
                event.accept()
                return
            if not ctrl and len(text) == 1 and text.isprintable():
                if kb_scanner is not None:
                    kb_scanner.key(text, event.timestamp() or int(monotonic() * 1000), repeated)
                controller.nameKey(text)
                event.accept()
                return
            super().keyPressEvent(event)
            return

        if kb_scanner is not None:
            kb_scanner.reset()

        if mode == "name":
            if key == Qt.Key.Key_Escape:
                if not repeated:
                    controller.nameCancel()
                event.accept()
                return
            if is_enter:
                if not repeated:
                    controller.nameOk()
                event.accept()
                return
            if is_clear:
                controller.nameClear()
                event.accept()
                return
            if key == Qt.Key.Key_Backspace:
                controller.nameBack()
                event.accept()
                return
            if not ctrl and len(text) == 1 and text.isprintable():
                controller.nameKey(text)
                event.accept()
                return
            super().keyPressEvent(event)
            return

        if mode == "lock":
            if key == Qt.Key.Key_Escape:
                if not repeated:
                    controller.lockCancel()
                event.accept()
                return
            if is_enter:
                if not repeated:
                    controller.lockOk()
                event.accept()
                return
            if key == Qt.Key.Key_Backspace:
                controller.lockBack()
                event.accept()
                return
            if not ctrl and len(text) == 1 and text in "0123456789":
                controller.lockKey(text)
                event.accept()
                return
            super().keyPressEvent(event)
            return

        if mode == "setup":
            if is_enter:
                if not repeated:
                    controller.setupOk()
                event.accept()
                return
            if key == Qt.Key.Key_Backspace:
                controller.setupBack()
                event.accept()
                return
            if not ctrl and len(text) == 1 and text in "0123456789":
                controller.setupKey(text)
                event.accept()
                return
            super().keyPressEvent(event)
            return

        if mode == "keypad":
            if key == Qt.Key.Key_Backspace:
                controller.key("back")
                event.accept()
                return
            if not ctrl and len(text) == 1 and text in "0123456789.":
                controller.key(text)
                event.accept()
                return
            super().keyPressEvent(event)
            return

        super().keyPressEvent(event)


def make_view(controller: Controller, mode: RunMode | None = None) -> QQuickView:
    use_bundled_font()
    resolved_mode: RunMode = mode if mode is not None else ("trial" if controller.till.saves else "demo")
    view = TillView(controller)
    view.setTitle(f"Not Another POS ({resolved_mode})")
    view.setResizeMode(QQuickView.ResizeMode.SizeRootObjectToView)
    view.rootContext().setContextProperty("app", controller)
    view.setSource(QUrl.fromLocalFile(str(QML)))
    if view.status() != QQuickView.Status.Ready:
        raise RuntimeError("; ".join(error.toString() for error in view.errors()))
    view.resize(1024, 768)
    return view
