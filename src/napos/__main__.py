"""Run the till screens.

`napos --demo`                    made-up products, nothing saved.
`napos --trial DIR`               made-up products, sales saved in an encrypted database in DIR.
`napos --trial DIR --fullscreen`  open fullscreen for kiosk displays.
`napos --restore BACKUP --trial DIR`  put a backup back into DIR, which no till may have open.
`napos --verify-backup BACKUP [--key KEY]`  verify a backup read-only and print reconciliation figures.
`napos --rekey DIR`               rotate the database encryption key in DIR while the till is closed.

Neither is for real selling yet.
"""

from __future__ import annotations

import argparse
import getpass
import logging
import sys
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal, TextIO

from PySide6.QtCore import QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication, QMessageBox

if TYPE_CHECKING:
    from PySide6.QtQuick import QQuickView

from . import demo
from .data.lock import TillInUse
from .devices import CashDrawerSimulator, KeyboardScanner, ReceiptPrinterSimulator
from .devices.hardware import Hardware
from .diagnostics import bootstrap_diagnostics
from .domain.money import money
from .domain.scale import ScaleSimulator
from .services.restore import Amounts, Finished, RestoreError, Unfinished, rekey, restore, verify_backup
from .services.till import Till, open_trial
from .ui.controller import Controller, demo_till
from .ui.paying_out import add_sample_payouts, demo_payouts
from .ui.window import make_customer_view, make_view, use_bundled_font

RunMode = Literal["demo", "trial"]


COULD_NOT_START = 3  # the till said why and gave up; the kiosk supervisor does not start it again


@dataclass(frozen=True)
class LaunchOptions:
    """Parsed command-line options for starting the till."""

    mode: RunMode
    trial_dir: Path | None = None
    fullscreen: bool = False
    agent_dir: Path | None = None
    restore: Path | None = None  # a backup to put back into trial_dir, instead of starting the till
    web_admin: Path | None = None
    sample_payouts: bool = False  # add invented payees and payouts to trial_dir, instead of starting the till
    verify_backup: Path | None = None  # a backup to check read-only, instead of starting the till
    key_file: Path | None = None  # optional key file for --verify-backup
    rekey: Path | None = None  # a till folder whose encryption key to rotate offline, instead of starting the till


def parse_args(arguments: list[str]) -> LaunchOptions:
    parser = argparse.ArgumentParser(prog="napos", description="Not Another POS")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--demo", action="store_true", help="made-up products, nothing saved")
    mode.add_argument("--trial", type=Path, metavar="DIR", help="save sales in an encrypted database in DIR")
    mode.add_argument(
        "--verify-backup",
        type=Path,
        metavar="BACKUP",
        help="verify a backup read-only and print reconciliation figures, then stop",
    )
    mode.add_argument(
        "--rekey",
        type=Path,
        metavar="DIR",
        help="rotate the database encryption key in DIR while the till is closed, then stop",
    )
    parser.add_argument(
        "--fullscreen",
        action="store_true",
        help="open the till window fullscreen for kiosk displays",
    )
    parser.add_argument("--agent-dir", type=Path, metavar="DIR", help="use this exchange folder for agent access")
    parser.add_argument(
        "--restore", type=Path, metavar="BACKUP", help="put this backup into the --trial folder, then stop"
    )
    parser.add_argument(
        "--key",
        type=Path,
        metavar="KEY",
        help="path to a key file for --verify-backup (omit to enter the recovery key interactively or via stdin)",
    )
    parser.add_argument(
        "--sample-payouts",
        action="store_true",
        help="add invented payees and payouts to a --trial folder that has none, then stop",
    )
    parser.add_argument("--web-admin", type=Path, metavar="CONFIG", help="enable the local client-certificate portal")
    chosen = parser.parse_args(arguments)
    if chosen.verify_backup is not None:
        if (
            chosen.fullscreen
            or chosen.agent_dir is not None
            or chosen.restore is not None
            or chosen.sample_payouts
            or chosen.web_admin is not None
        ):
            parser.error("--verify-backup takes optional --key KEY and nothing else")
        return LaunchOptions(mode="trial", verify_backup=chosen.verify_backup, key_file=chosen.key)
    if chosen.rekey is not None:
        if (
            chosen.fullscreen
            or chosen.agent_dir is not None
            or chosen.restore is not None
            or chosen.sample_payouts
            or chosen.key is not None
            or chosen.web_admin is not None
        ):
            parser.error("--rekey takes DIR and nothing else")
        return LaunchOptions(mode="trial", rekey=chosen.rekey)
    if chosen.key is not None:
        parser.error("--key requires --verify-backup")
    if chosen.web_admin is not None and (chosen.trial is None or chosen.restore or chosen.sample_payouts):
        parser.error("--web-admin requires a running trial")
    if chosen.sample_payouts:
        if chosen.trial is None or chosen.fullscreen or chosen.agent_dir is not None or chosen.restore is not None:
            parser.error("--sample-payouts takes --trial DIR and nothing else")
        return LaunchOptions(mode="trial", trial_dir=chosen.trial, sample_payouts=True)
    if chosen.restore is not None:
        if chosen.trial is None or chosen.fullscreen or chosen.agent_dir is not None:
            parser.error("--restore takes --trial DIR and nothing else")
        return LaunchOptions(mode="trial", trial_dir=chosen.trial, restore=chosen.restore)
    if chosen.demo:
        if chosen.agent_dir is not None:
            parser.error("--agent-dir requires --trial")
        return LaunchOptions(mode="demo", fullscreen=chosen.fullscreen)
    return LaunchOptions(
        mode="trial",
        trial_dir=chosen.trial,
        fullscreen=chosen.fullscreen,
        agent_dir=chosen.agent_dir,
        web_admin=chosen.web_admin,
    )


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
    with suppress(RuntimeError):
        use_bundled_font()
    QMessageBox.critical(None, "Not Another POS", message)
    del app


def controller_for(till: Till | None, hardware: Hardware | None = None) -> Controller:
    """The screens with their devices. Only the demo has simulated ones.

    A trial uses this computer's printer, drawer and scale, as set up under Admin >
    Settings, and none until then. The scanner is real in both.
    """
    if till is None:
        scale = ScaleSimulator(live=True)
        scale.set_reading(350, unit="kg", stable=True)
        demo_shop = demo_till(CashDrawerSimulator())
        demo_payouts(demo_shop)
        return Controller(
            demo_shop,
            printer=ReceiptPrinterSimulator(),
            scanner=KeyboardScanner(),
            scale=scale,
        )
    return Controller(till, scanner=KeyboardScanner(), hardware=hardware or Hardware())


def ask_recovery_key() -> str:
    """Read the recovery key from the keyboard without showing it, or from a pipe. Never from the arguments."""
    prompt = "Recovery key of the till that made the backup: "
    if in_terminal(sys.stdin):
        try:
            return getpass.getpass(prompt)
        except (EOFError, KeyboardInterrupt):  # nothing has been changed by now
            raise RestoreError("No recovery key was given.") from None
    return sys.stdin.readline()


def _print_figures(last_sale: str, tenders: Amounts, refunds: Amounts, invoices: Amounts) -> None:
    if last_sale:
        print(f"The last of them was saved at {last_sale} (UTC).")
    for method, amount in tenders:
        print(f"  {method}: {money(amount)}")
    for way, amount in refunds:
        print(f"  Refunded by {way}: {money(amount)}")
    for way, amount in invoices:
        print(f"  Invoices paid by {way}: {money(amount)}")


def put_back(source: Path, folder: Path) -> int:
    """Restore a backup, and say what is in it so that it can be set beside what was taken."""
    try:
        done = restore(source, folder, ask_recovery_key)
    except (Unfinished, Finished) as error:  # something was changed, and it says what
        print(error, file=sys.stderr)
        return 1
    except (TillInUse, RestoreError, OSError) as error:
        print(f"Nothing was restored. {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:  # before anything was committed to
        print("Nothing was restored. It was stopped.", file=sys.stderr)
        return 1
    if done.resumed:
        print(
            "An earlier restore had not finished, and is finished now. The backup named this time was not read:"
            " if it is a different one, run the restore again."
        )
    print(f"Restored {done.sales} sales, {money(done.total)} in all, into {folder}.")
    _print_figures(done.last_sale, done.tenders, done.refunds, done.invoices)
    if done.kept is not None:
        print(f"What was there is in {done.kept}. Keep it: it may hold later sales.")
    elif done.resumed:  # the earlier try got past saying which
        print(f"Any files that were there are in a replaced- folder in {folder}. Keep them: they may hold later sales.")
    return 0


def check_backup(source: Path, key_file: Path | None) -> int:
    """Verify a backup strictly read-only and print its reconciliation figures."""
    try:
        done = verify_backup(source, key_file=key_file, recovery=ask_recovery_key)
    except (RestoreError, OSError) as error:
        print(f"Backup verification failed. {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Backup verification was stopped.", file=sys.stderr)
        return 1
    print(f"Verified {done.sales} sales, {money(done.total)} in all, in {source}.")
    _print_figures(done.last_sale, done.tenders, done.refunds, done.invoices)
    return 0


def rotate_key(folder: Path) -> int:
    """Rotate the database encryption key in `folder` while the till is closed."""
    try:
        done = rekey(folder)
    except (Unfinished, Finished) as error:
        print(error, file=sys.stderr)
        return 1
    except (TillInUse, RestoreError, OSError) as error:
        print(f"Nothing was changed. {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Nothing was changed. It was stopped.", file=sys.stderr)
        return 1
    if done.resumed:
        print("An earlier key rotation had not finished, and is finished now.")
    print(f"Rotated key for {done.sales} sales, {money(done.total)} in all, in {folder}.")
    _print_figures(done.last_sale, done.tenders, done.refunds, done.invoices)
    print(f"New recovery key: {done.recovery_key}")
    print("Write down the new recovery key and store it safely away from the till.")
    print("Older backups made before this rotation still need the old key to open.")
    if done.kept is not None:
        print(
            f"The old key and database are in {done.kept}. Handle or remove that folder securely"
            " once you have verified the till and taken a new backup."
        )
    elif done.resumed:
        print(
            f"The old key and database are in a replaced- folder in {folder}. Handle or remove that folder securely"
            " once you have verified the till and taken a new backup."
        )
    return 0


def main(argv: list[str] | None = None) -> int:
    options = parse_args(sys.argv[1:] if argv is None else argv)
    if options.restore is not None and options.trial_dir is not None:
        return put_back(options.restore, options.trial_dir)
    if options.verify_backup is not None:
        return check_backup(options.verify_backup, options.key_file)
    if options.rekey is not None:
        return rotate_key(options.rekey)
    diagnostics = bootstrap_diagnostics(trial_dir=options.trial_dir)
    log = logging.getLogger(__name__)
    try:
        try:
            till = open_till(options)
        except TillInUse as error:  # nothing is wrong, so no trace of the program either
            log.warning("could not start till: %s", error)
            if in_terminal(sys.stderr):
                print(error, file=sys.stderr)
            else:
                show_problem(str(error))
            return COULD_NOT_START
        except Exception as error:
            log.exception("could not start till")
            if in_terminal(sys.stderr):
                raise
            show_problem(str(error))
            return COULD_NOT_START
        if options.sample_payouts and till is not None:
            try:
                print(add_sample_payouts(till))
            finally:
                till.close()
            return 0
        diagnostics.install_qt_handler()
        controller: Controller | None = None
        view: QQuickView | None = None
        customer: QQuickView | None = None
        try:
            app = QGuiApplication(sys.argv[:1])
            controller = controller_for(till)
            if options.web_admin is not None:
                try:
                    from .web.server import Portal

                    administrator = (options.web_admin / "administrator.txt").read_text(encoding="utf-8").strip()
                    portal = Portal(controller, administrator)
                    portal.start(options.web_admin)
                    app.aboutToQuit.connect(portal.stop)
                except (ImportError, OSError, ValueError):
                    log.error("Web administration unavailable. Check port 8443, the web extra and certificates.")
            app.aboutToQuit.connect(controller.close)
            view = make_view(controller, mode=options.mode)
            if options.fullscreen:
                view.showFullScreen()
            else:
                view.showMaximized()  # a till's own screen is no bigger than 1024x768, and the pictures scale to fit
            try:  # the till sells with or without it
                customer = make_customer_view(controller, view)
            except RuntimeError:
                log.exception("the customer screen could not be opened")
            if customer is not None:
                customer.showFullScreen()
                view.requestActivate()
                view.visibleChanged.connect(lambda shown: None if shown else app.quit())  # it must not outlive the till
            return app.exec()
        except Exception:
            log.exception("till failed during startup or execution")
            raise
        finally:
            if customer is not None:
                customer.close()
                customer.setSource(QUrl())
            if view is not None:
                view.setSource(QUrl())  # take the screens down while what they read still exists
            if controller is not None:
                controller.close()
            if till is not None:
                till.close()
    finally:
        diagnostics.close()


if __name__ == "__main__":
    raise SystemExit(main())
