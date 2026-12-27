"""Run the till screens.

`napos --demo`       made-up products, nothing saved.
`napos --trial DIR`  made-up products, sales saved in an encrypted database in DIR.

Neither is for real selling yet.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable
from pathlib import Path
from typing import TextIO

from PySide6.QtCore import QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication, QMessageBox

from . import demo
from .devices import CashDrawerSimulator, KeyboardScanner, ReceiptPrinterSimulator
from .services.till import Till, open_trial
from .ui.controller import Controller, demo_till
from .ui.window import make_view


def _till_opener(arguments: list[str]) -> Callable[[], Till] | None:
    parser = argparse.ArgumentParser(prog="napos", description="Not Another POS")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--demo", action="store_true", help="made-up products, nothing saved")
    mode.add_argument("--trial", type=Path, metavar="DIR", help="save sales in an encrypted database in DIR")
    chosen = parser.parse_args(arguments)
    if chosen.demo:
        return None
    folder = chosen.trial
    return lambda: open_trial(folder, demo.PRODUCTS, demo.TAX, demo.METHODS, show_recovery, demo.people())


def till_for(arguments: list[str]) -> Till | None:
    open_till = _till_opener(arguments)
    return None if open_till is None else open_till()


class NeedsTerminal(RuntimeError):
    pass


def in_terminal(stream: TextIO | None) -> bool:
    """Whether someone can read what is written to this stream."""
    if stream is None or not stream.isatty():
        return False
    if sys.platform == "win32":
        # Windows also calls NUL a terminal, and a key written there is seen by nobody.
        import ctypes
        import msvcrt

        try:
            handle = msvcrt.get_osfhandle(stream.fileno())
        except OSError:  # not a real file
            return True
        return bool(ctypes.windll.kernel32.GetConsoleMode(ctypes.c_void_p(handle), ctypes.byref(ctypes.c_ulong())))
    return True


def show_recovery(recovery: str) -> None:
    if not in_terminal(sys.stderr):
        raise NeedsTerminal(
            "Cannot display the recovery key without an interactive terminal; run first-time setup in a terminal."
            " Nothing is lost: start the till once from a terminal, and it shows the key and finishes setting up."
        )
    print("Write this recovery key down and keep it away from this computer:", file=sys.stderr)
    print(f"  {recovery}", file=sys.stderr, flush=True)


def show_problem(message: str) -> None:
    """Say in a window why the till did not start: started from an icon, it has no terminal to say it in."""
    print(message, file=sys.stderr, flush=True)
    app = QApplication(sys.argv[:1])
    QMessageBox.critical(None, "Not Another POS", message)
    del app


def controller_for(till: Till | Callable[[], Till] | None) -> Controller:
    """The screens with their devices. Only the demo has simulated ones.

    A trial must never say that it printed or opened something when nothing did, so
    until there are drivers it has no printer and no drawer. The scanner is real in both.
    """
    if till is None:
        return Controller(
            demo_till(CashDrawerSimulator()), printer=ReceiptPrinterSimulator(), scanner=KeyboardScanner()
        )
    return Controller(till, scanner=KeyboardScanner())


def main(argv: list[str] | None = None) -> int:
    open_till = _till_opener(sys.argv[1:] if argv is None else argv)
    owned_app = QGuiApplication.instance() is None
    app = QGuiApplication(sys.argv[:1]) if owned_app else QGuiApplication.instance()
    assert isinstance(app, QGuiApplication)
    try:
        controller = controller_for(open_till)
    except Exception as error:
        if owned_app:
            app.shutdown()
        if not in_terminal(sys.stderr):
            show_problem(str(error))
        raise
    app.aboutToQuit.connect(controller.close)
    view = make_view(controller)
    view.show()
    code = app.exec()
    view.setSource(QUrl())  # take the screens down while what they read still exists
    controller.close()
    return code


if __name__ == "__main__":
    raise SystemExit(main())
