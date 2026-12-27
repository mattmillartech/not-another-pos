"""Run the till screens.

`napos --demo`       made-up products, nothing saved.
`napos --trial DIR`  made-up products, sales saved in an encrypted database in DIR.

Neither is for real selling yet.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import TextIO

from PySide6.QtCore import QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication, QMessageBox

from . import demo
from .devices import BarcodeScannerSimulator, CashDrawerSimulator, DrawerDevice, ReceiptPrinterSimulator
from .services.till import Till, open_trial
from .ui.controller import Controller, demo_till
from .ui.window import make_view


def till_for(arguments: list[str], drawer: DrawerDevice | None = None) -> Till | None:
    parser = argparse.ArgumentParser(prog="napos", description="Not Another POS")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--demo", action="store_true", help="made-up products, nothing saved")
    mode.add_argument("--trial", type=Path, metavar="DIR", help="save sales in an encrypted database in DIR")
    chosen = parser.parse_args(arguments)
    if chosen.demo:
        return None
    return open_trial(chosen.trial, demo.PRODUCTS, demo.TAX, demo.METHODS, show_recovery, demo.people(), drawer=drawer)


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


def main(argv: list[str] | None = None) -> int:
    printer = ReceiptPrinterSimulator()
    drawer = CashDrawerSimulator()
    scanner = BarcodeScannerSimulator()
    try:
        till = till_for(sys.argv[1:] if argv is None else argv, drawer=drawer)
    except Exception as error:
        if not in_terminal(sys.stderr):
            show_problem(str(error))
        raise
    if till is None:
        till = demo_till(drawer=drawer)
    app = QGuiApplication(sys.argv[:1])
    controller = Controller(till, printer=printer, drawer=drawer, scanner=scanner)
    view = make_view(controller)
    view.show()
    code = app.exec()
    view.setSource(QUrl())  # take the screens down while what they read still exists
    return code


if __name__ == "__main__":
    raise SystemExit(main())
