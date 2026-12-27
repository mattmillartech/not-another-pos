"""Load the QML screens into a window."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QUrl
from PySide6.QtQuick import QQuickView

from .controller import Controller

QML = Path(__file__).parent / "qml" / "Main.qml"


def make_view(controller: Controller) -> QQuickView:
    view = QQuickView()
    view.controller = controller  # type: ignore[attr-defined]  # must outlive the screens
    view.setTitle("Not Another POS (demo)")
    view.setResizeMode(QQuickView.ResizeMode.SizeRootObjectToView)
    view.rootContext().setContextProperty("app", controller)
    view.setSource(QUrl.fromLocalFile(str(QML)))
    if view.status() != QQuickView.Status.Ready:
        raise RuntimeError("; ".join(error.toString() for error in view.errors()))
    view.resize(1024, 768)
    return view
