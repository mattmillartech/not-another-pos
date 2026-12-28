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

from PySide6.QtCore import QCoreApplication, QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication, QMessageBox

from . import demo
from .data.lock import TillInUse
from .devices import CashDrawerSimulator, KeyboardScanner, ReceiptPrinterSimulator
from .devices.hardware import Hardware
from .services.till import Till, open_trial
from .ui.controller import Controller, demo_till
from .ui.window import make_view


def _till_opener(arguments: list[str]) -> Callable[[], Till] | None:
    parser = argparse.ArgumentParser(prog="napos", description="Not Another POS")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--demo", action="store_true", help="made-up products, nothing saved")
    mode.add_argument("--trial", type=Path, metavar="DIR", help="save sales in an encrypted database in DIR")
    parser.add_argument("--agent-dir", type=Path, metavar="DIR", help="use this exchange folder for agent access")
    chosen = parser.parse_args(arguments)
    if chosen.demo:
        if chosen.agent_dir is not None:
            parser.error("--agent-dir requires --trial")
        return None
    folder, agent_dir = chosen.trial, chosen.agent_dir
    return lambda: open_trial(folder, demo.PRODUCTS, demo.TAX, demo.people(), agent_dir=agent_dir)


def till_for(arguments: list[str]) -> Till | None:
    open_till = _till_opener(arguments)
    return None if open_till is None else open_till()


def in_terminal(stream: TextIO | None) -> bool:
    """Whether someone can read what is written to this stream."""
    if stream is None or not stream.isatty():
        return False
    if sys.platform == "win32":
        # Windows also calls NUL a terminal, and what is written there is seen by nobody.
        import ctypes
        import msvcrt

        try:
            handle = msvcrt.get_osfhandle(stream.fileno())
        except OSError:  # not a real file
            return True
        return bool(ctypes.windll.kernel32.GetConsoleMode(ctypes.c_void_p(handle), ctypes.byref(ctypes.c_ulong())))
    return True


def show_problem(message: str) -> None:
    """Say in a window why the till did not start: started from an icon, it has no terminal to say it in."""
    print(message, file=sys.stderr, flush=True)
    app = QApplication(sys.argv[:1])
    QMessageBox.critical(None, "Not Another POS", message)
    del app


def controller_for(till: Till | Callable[[], Till] | None, hardware: Hardware | None = None) -> Controller:
    """The screens with their devices. Only the demo has simulated ones.

    A trial uses this computer's printer, drawer and scale, as set up under Admin >
    Settings, and none until then. The scanner is real in both.
    """
    if till is None:
        return Controller(
            demo_till(CashDrawerSimulator()), printer=ReceiptPrinterSimulator(), scanner=KeyboardScanner()
        )
    return Controller(till, scanner=KeyboardScanner(), hardware=hardware or Hardware())


def main(argv: list[str] | None = None) -> int:
    open_till = _till_opener(sys.argv[1:] if argv is None else argv)
    existing = QCoreApplication.instance()
    owned_app = existing is None
    app: QCoreApplication = QGuiApplication(sys.argv[:1]) if existing is None else existing
    controller = controller_for(open_till)
    app.aboutToQuit.connect(controller.close)
    controller.openFailed.connect(app.quit)
    view = None
    try:
        view = make_view(controller)
        view.showMaximized()  # a till's own screen is no bigger than 1024x768, and the pictures scale to fit
        code = app.exec() if controller._open_error is None else 1
    finally:
        if view is not None:
            view.setSource(QUrl())  # take the screens down while what they read still exists
        open_error = controller._open_error
        controller.close()
    if open_error is not None:
        if owned_app:
            app.shutdown()
        if isinstance(open_error, TillInUse):  # nothing is wrong, so no trace of the program either
            if in_terminal(sys.stderr):
                print(open_error, file=sys.stderr)
            else:
                show_problem(str(open_error))
            return 1
        if not in_terminal(sys.stderr):
            show_problem(str(open_error))
        raise open_error
    return code


if __name__ == "__main__":
    raise SystemExit(main())
