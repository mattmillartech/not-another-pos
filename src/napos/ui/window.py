"""Load the QML screens into a window."""

from __future__ import annotations

from pathlib import Path
from time import monotonic
from typing import Literal

from PySide6.QtCore import QUrl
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
    """The window. No screen takes typed text, so all that keys can do is scan."""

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
        scanner = self.controller.scanner
        if isinstance(scanner, KeyboardScanner):
            # The time of the press, not of its arrival: a busy till hands over many at once.
            scanner.key(event.text(), event.timestamp() or int(monotonic() * 1000), event.isAutoRepeat())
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
