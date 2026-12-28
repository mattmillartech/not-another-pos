"""Run the till screens.

`napos --demo`                    made-up products, nothing saved.
`napos --trial DIR`               made-up products, sales saved in an encrypted database in DIR.
`napos --trial DIR --fullscreen`  open fullscreen for kiosk displays.

Neither is for real selling yet.
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, TextIO

from PySide6.QtCore import QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication, QMessageBox

from . import demo
from .data.lock import TillInUse
from .devices import CashDrawerSimulator, KeyboardScanner, ReceiptPrinterSimulator
from .devices.hardware import Hardware
from .domain.scale import ScaleSimulator
from .services.till import RecoveryNeeded, Till, open_trial
from .ui.controller import Controller, demo_till
from .ui.window import make_view

RunMode = Literal["demo", "trial"]


@dataclass(frozen=True)
class LaunchOptions:
    """Parsed command-line options for starting the till."""

    mode: RunMode
    trial_dir: Path | None = None
    fullscreen: bool = False
    agent_dir: Path | None = None


def parse_args(arguments: list[str]) -> LaunchOptions:
    parser = argparse.ArgumentParser(prog="napos", description="Not Another POS")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--demo", action="store_true", help="made-up products, nothing saved")
    mode.add_argument("--trial", type=Path, metavar="DIR", help="save sales in an encrypted database in DIR")
    parser.add_argument(
        "--fullscreen",
        action="store_true",
        help="open the till window fullscreen for kiosk displays",
    )
    parser.add_argument("--agent-dir", type=Path, metavar="DIR", help="use this exchange folder for agent access")
    chosen = parser.parse_args(arguments)
    if chosen.demo:
        if chosen.agent_dir is not None:
            parser.error("--agent-dir requires --trial")
        return LaunchOptions(mode="demo", fullscreen=chosen.fullscreen)
    return LaunchOptions(mode="trial", trial_dir=chosen.trial, fullscreen=chosen.fullscreen, agent_dir=chosen.agent_dir)


def open_till(options: LaunchOptions) -> Till | None:
    if options.trial_dir is None:
        return None
    return open_trial(options.trial_dir, demo.PRODUCTS, demo.TAX, demo.people(), agent_dir=options.agent_dir)


def till_for(arguments: list[str]) -> Till | None:
    return open_till(parse_args(arguments))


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
    if sys.stderr is not None:
        print(message, file=sys.stderr, flush=True)
    app = QApplication(sys.argv[:1])
    QMessageBox.critical(None, "Not Another POS", message)
    del app


def controller_for(
    till: Till | None, hardware: Hardware | None = None, recovery: RecoveryNeeded | None = None
) -> Controller:
    """The screens with their devices. Only the demo has simulated ones.

    A trial uses this computer's printer, drawer and scale, as set up under Admin >
    Settings, and none until then. The scanner is real in both.
    """
    if recovery is not None:
        return Controller(scanner=KeyboardScanner(), hardware=hardware or Hardware(), recovery=recovery)
    if till is None:
        scale = ScaleSimulator(live=True)
        scale.set_reading(350, unit="kg", stable=True)
        return Controller(
            demo_till(CashDrawerSimulator()),
            printer=ReceiptPrinterSimulator(),
            scanner=KeyboardScanner(),
            scale=scale,
        )
    return Controller(till, scanner=KeyboardScanner(), hardware=hardware or Hardware())


def main(argv: list[str] | None = None) -> int:
    options = parse_args(sys.argv[1:] if argv is None else argv)
    recovery: RecoveryNeeded | None = None
    till: Till | None = None
    try:
        till = open_till(options)
    except RecoveryNeeded as error:
        recovery = error
    except TillInUse as error:  # nothing is wrong, so no trace of the program either
        if in_terminal(sys.stderr):
            print(error, file=sys.stderr)
        else:
            show_problem(str(error))
        return 1
    except Exception as error:
        if not in_terminal(sys.stderr):
            show_problem(str(error))
        raise
    existing = QGuiApplication.instance() if hasattr(QGuiApplication, "instance") else None
    app = existing or QGuiApplication(sys.argv[:1])
    controller = controller_for(till, recovery=recovery)
    app.aboutToQuit.connect(controller.close)
    view = make_view(controller, mode=options.mode)
    if options.fullscreen:
        view.showFullScreen()
    else:
        view.showMaximized()  # a till's own screen is no bigger than 1024x768, and the pictures scale to fit
    code = app.exec()
    view.setSource(QUrl())  # take the screens down while what they read still exists
    return code


if __name__ == "__main__":
    raise SystemExit(main())
