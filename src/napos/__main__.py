"""Run the till screens.

`napos --demo`       made-up products, nothing saved.
`napos --trial DIR`  made-up products, sales saved in an encrypted database in DIR.

Neither is for real selling yet.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from PySide6.QtCore import QUrl
from PySide6.QtGui import QGuiApplication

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


def show_recovery(recovery: str) -> None:
    print("Write this recovery key down and keep it away from this computer:", file=sys.stderr)
    print(f"  {recovery}", file=sys.stderr, flush=True)


def main(argv: list[str] | None = None) -> int:
    printer = ReceiptPrinterSimulator()
    drawer = CashDrawerSimulator()
    scanner = BarcodeScannerSimulator()
    till = till_for(sys.argv[1:] if argv is None else argv, drawer=drawer)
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
