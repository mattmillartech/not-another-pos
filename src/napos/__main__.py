"""`napos --demo`: the screens with made-up data. Nothing is saved."""

from __future__ import annotations

import sys

from PySide6.QtGui import QGuiApplication

from .ui.controller import Controller
from .ui.window import make_view


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    if arguments != ["--demo"]:
        print("Only the demo exists so far. Run: napos --demo", file=sys.stderr)
        return 2
    app = QGuiApplication(sys.argv[:1])
    controller = Controller()
    view = make_view(controller)
    view.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
