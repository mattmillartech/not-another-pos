"""Run the till screens.

`napos --demo`                    made-up products, nothing saved.
`napos --trial DIR`               made-up products, sales saved in an encrypted database in DIR.
`napos --trial DIR --fullscreen`  open fullscreen for kiosk displays.
`napos --restore BACKUP --trial DIR`  put a backup back into DIR, which no till may have open.
`napos --doctor DIR`              inspect DIR and runtime versions read-only, without changing DIR.
`napos --support-bundle DIR --output ZIP`  export a redacted ZIP of doctor output and allowlisted logs.

Neither is for real selling yet.
"""

from __future__ import annotations

import argparse
import getpass
import json
import logging
import os
import signal
import socket
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, TextIO

if TYPE_CHECKING:
    from types import FrameType

    from PySide6.QtGui import QGuiApplication as QGuiApplicationType
    from PySide6.QtQuick import QQuickView

    from .devices.hardware import Hardware
    from .services.till import Till
    from .ui.controller import Controller
    from .web.server import Portal

from .data.lock import TillInUse
from .diagnostics import bootstrap_diagnostics, fallback_log_dir, sanitize_text
from .support import create_support_bundle, format_doctor_report, run_doctor

# Lazily populated on non-diagnostic code paths so --doctor and --support-bundle
# can still report missing or broken PySide6 / SQLCipher runtimes.
QGuiApplication: Any = None
QApplication: Any = None
QMessageBox: Any = None
use_bundled_font: Any = None
make_view: Any = None
make_customer_view: Any = None

RunMode = Literal["demo", "trial"]
CommandMode = Literal["demo", "trial", "verify", "rotate", "health", "resume", "doctor", "support-bundle"]


COULD_NOT_START = 3  # the till said why and gave up; the kiosk supervisor does not start it again
_TERMINATION_SIGNALS = ("SIGINT", "SIGTERM", "SIGBREAK")


def _ignore_signal(_signum: int, _frame: FrameType | None) -> None:
    """Keep termination signals from killing the process or raising before Qt wakes."""


def _format_signal_names(raw: bytes) -> str:
    names: list[str] = []
    for signum in raw:
        try:
            name = signal.Signals(signum).name
        except ValueError:
            name = f"signal {signum}"
        if name not in names:
            names.append(name)
    return ", ".join(names) if names else "termination signal"


@contextmanager
def _qt_signal_shutdown(app: QGuiApplicationType, log: logging.Logger) -> Iterator[None]:
    """Bridge OS termination signals into the Qt event loop via a wakeup socket."""
    from PySide6.QtCore import QCoreApplication, QSocketNotifier

    if not isinstance(app, QCoreApplication) or threading.current_thread() is not threading.main_thread():
        yield
        return

    reader, writer = socket.socketpair()
    reader.setblocking(False)
    writer.setblocking(False)
    previous_wakeup_fd: int | None = None
    previous_handlers: list[tuple[int, Any]] = []
    installed_signals: set[int] = set()
    notifier: QSocketNotifier | None = None
    shutting_down = False

    def _on_signal(*_args: object) -> None:
        nonlocal shutting_down
        received = bytearray()
        while True:
            try:
                chunk = reader.recv(64)
            except (BlockingIOError, OSError):
                break
            if not chunk:
                break
            received.extend(chunk)
        if shutting_down:
            return
        termination = bytes(signum for signum in received if signum in installed_signals)
        if not termination:
            return
        shutting_down = True
        if notifier is not None:
            notifier.setEnabled(False)
        log.info("received %s; shutting down cleanly", _format_signal_names(termination))
        app.quit()

    try:
        previous_wakeup_fd = signal.set_wakeup_fd(writer.fileno(), warn_on_full_buffer=False)
        for name in _TERMINATION_SIGNALS:
            signum = getattr(signal, name, None)
            if not isinstance(signum, int):
                continue
            with suppress(OSError, ValueError):
                previous_handlers.append((signum, signal.signal(signum, _ignore_signal)))
                installed_signals.add(signum)
        notifier = QSocketNotifier(reader.fileno(), QSocketNotifier.Type.Read, app)
        notifier.activated.connect(_on_signal)
        yield
    finally:
        if notifier is not None:
            notifier.setEnabled(False)
            notifier.setParent(None)
        if previous_wakeup_fd is not None:
            with suppress(OSError, ValueError):
                signal.set_wakeup_fd(previous_wakeup_fd)
        for signum, handler in reversed(previous_handlers):
            with suppress(OSError, ValueError):
                signal.signal(signum, handler)
        with suppress(OSError):
            writer.close()
        with suppress(OSError):
            reader.close()


@dataclass(frozen=True)
class LaunchOptions:
    """Parsed command-line options for starting the till."""

    mode: CommandMode
    trial_dir: Path | None = None
    fullscreen: bool = False
    agent_dir: Path | None = None
    restore: Path | None = None  # a backup to put back into trial_dir, instead of starting the till
    web_admin: Path | None = None
    verify: Path | None = None
    sample_payouts: bool = False  # add invented payees and payouts to trial_dir, instead of starting the till
    doctor: Path | None = None  # inspect a trial folder read-only, instead of starting the till
    support_bundle: Path | None = None  # export redacted logs and doctor report from a trial folder
    output: Path | None = None  # destination ZIP path for --support-bundle


def parse_args(arguments: list[str]) -> LaunchOptions:
    parser = argparse.ArgumentParser(prog="napos", description="Not Another POS")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--health", type=Path, metavar="DIR", help="inspect a closed till and print safe JSON diagnostics"
    )
    mode.add_argument("--resume", type=Path, metavar="DIR", help="finish only a pending restore or key change")
    mode.add_argument("--rotate-key", type=Path, metavar="DIR", help="change a closed till's database key")
    mode.add_argument("--verify-backup", type=Path, metavar="FILE", help="check a backup with its recovery key")
    mode.add_argument("--demo", action="store_true", help="made-up products, nothing saved")
    mode.add_argument("--trial", type=Path, metavar="DIR", help="save sales in an encrypted database in DIR")
    mode.add_argument(
        "--doctor",
        type=Path,
        metavar="DIR",
        help="inspect runtime versions and DIR health read-only, then stop",
    )
    mode.add_argument(
        "--support-bundle",
        type=Path,
        metavar="DIR",
        help="export doctor output and redacted logs from DIR into --output ZIP, then stop",
    )
    parser.add_argument(
        "--output",
        type=Path,
        metavar="ZIP",
        help="destination ZIP archive for --support-bundle (must be outside DIR)",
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
        "--sample-payouts",
        action="store_true",
        help="add invented payees and payouts to a --trial folder that has none, then stop",
    )
    parser.add_argument(
        "--web-admin", type=Path, metavar="CONFIG", help="enable the client-certificate web administration portal"
    )
    chosen = parser.parse_args(arguments)
    if chosen.doctor is not None:
        if (
            chosen.fullscreen
            or chosen.agent_dir is not None
            or chosen.restore is not None
            or chosen.sample_payouts
            or chosen.web_admin is not None
            or chosen.output is not None
        ):
            parser.error("--doctor takes DIR and nothing else")
        return LaunchOptions(mode="doctor", doctor=chosen.doctor)
    if chosen.support_bundle is not None:
        if chosen.output is None:
            parser.error("--support-bundle requires --output ZIP")
        if (
            chosen.fullscreen
            or chosen.agent_dir is not None
            or chosen.restore is not None
            or chosen.sample_payouts
            or chosen.web_admin is not None
        ):
            parser.error("--support-bundle takes DIR and --output ZIP and nothing else")
        return LaunchOptions(mode="support-bundle", support_bundle=chosen.support_bundle, output=chosen.output)
    if chosen.output is not None:
        parser.error("--output requires --support-bundle")
    if chosen.web_admin is not None and (chosen.trial is None or chosen.restore or chosen.sample_payouts):
        parser.error("--web-admin requires a running trial")
    if chosen.resume is not None:
        if chosen.fullscreen or chosen.agent_dir is not None or chosen.restore is not None or chosen.sample_payouts:
            parser.error("--resume takes only the till directory")
        return LaunchOptions(mode="resume", trial_dir=chosen.resume)
    if chosen.health is not None:
        if chosen.fullscreen or chosen.agent_dir is not None or chosen.restore is not None or chosen.sample_payouts:
            parser.error("--health takes only the till directory")
        return LaunchOptions(mode="health", trial_dir=chosen.health)
    if chosen.rotate_key is not None:
        if chosen.fullscreen or chosen.agent_dir is not None or chosen.restore is not None or chosen.sample_payouts:
            parser.error("--rotate-key takes only the till directory")
        return LaunchOptions(mode="rotate", trial_dir=chosen.rotate_key)
    if chosen.verify_backup is not None:
        if chosen.fullscreen or chosen.agent_dir is not None or chosen.restore is not None or chosen.sample_payouts:
            parser.error("--verify-backup takes only a backup file")
        return LaunchOptions(mode="verify", verify=chosen.verify_backup)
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
    if options.mode not in ("trial", "demo"):
        raise ValueError("Maintenance cannot open a selling till.")
    if options.trial_dir is None:
        return None
    from . import demo
    from .services.till import open_trial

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
    app_cls = QApplication
    if app_cls is None:
        from PySide6.QtWidgets import QApplication as _QApplication

        app_cls = _QApplication
    msg_box = QMessageBox
    if msg_box is None:
        from PySide6.QtWidgets import QMessageBox as _QMessageBox

        msg_box = _QMessageBox
    font_fn = use_bundled_font
    if font_fn is None:
        from .ui.window import use_bundled_font as _use_bundled_font

        font_fn = _use_bundled_font
    app = app_cls(sys.argv[:1])
    with suppress(RuntimeError):
        font_fn()
    msg_box.critical(None, "Not Another POS", message)
    del app


def controller_for(till: Till | None, hardware: Hardware | None = None) -> Controller:
    """The screens with their devices. Only the demo has simulated ones.

    A trial uses this computer's printer, drawer and scale, as set up under Admin >
    Settings, and none until then. The scanner is real in both.
    """
    from .devices import CashDrawerSimulator, KeyboardScanner, ReceiptPrinterSimulator
    from .devices.hardware import Hardware as HardwareImpl
    from .domain.scale import ScaleSimulator
    from .ui.controller import Controller as ControllerImpl
    from .ui.controller import demo_till
    from .ui.paying_out import demo_payouts

    if till is None:
        scale = ScaleSimulator(live=True)
        scale.set_reading(350, unit="kg", stable=True)
        demo_shop = demo_till(CashDrawerSimulator())
        demo_payouts(demo_shop)
        return ControllerImpl(
            demo_shop,
            printer=ReceiptPrinterSimulator(),
            scanner=KeyboardScanner(),
            scale=scale,
        )
    return ControllerImpl(till, scanner=KeyboardScanner(), hardware=hardware or HardwareImpl())


def ask_recovery_key() -> str:
    """Read the recovery key from the keyboard without showing it, or from a pipe. Never from the arguments."""
    from .services.restore import RestoreError

    prompt = "Recovery key of the till that made the backup: "
    if sys.stdin is None or sys.stdin.closed:
        raise RestoreError("No recovery key input available.")
    if in_terminal(sys.stdin):
        try:
            return getpass.getpass(prompt)
        except (EOFError, KeyboardInterrupt):  # nothing has been changed by now
            raise RestoreError("No recovery key was given.") from None
    return sys.stdin.readline()


def put_back(source: Path | None, folder: Path) -> int:
    """Restore a backup, and say what is in it so that it can be set beside what was taken."""
    from .domain.money import money
    from .services.restore import Finished, RestoreError, Unfinished, restore, resume_pending

    try:
        done = resume_pending(folder) if source is None else restore(source, folder, ask_recovery_key)
    except (Unfinished, Finished) as error:  # something was changed, and it says what
        print(error, file=sys.stderr)
        return 1
    except (TillInUse, RestoreError, OSError) as error:
        print(f"Nothing was restored. {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:  # before anything was committed to
        print("Nothing was restored. It was stopped.", file=sys.stderr)
        return 1
    if done.rotated:
        print("Key change completed. Keep the new recovery key. The named backup was not read.")
        print("Make a fresh backup before trading. Secure the previous files and their recovery key.")
    elif done.rotated is None:
        print("An earlier operation had not finished. The named backup was not read.")
        print("If changing keys, keep the new recovery key. Check the till and make a fresh backup before trading.")
    elif done.resumed:
        print("An earlier restore had not finished and is now complete. The named backup was not read.")
    action = "Restored" if done.rotated is False else "Verified"
    print(f"{action} {done.sales} sales, {money(done.total)} in all, into {folder}.")
    if done.last_sale:
        print(f"The last of them was saved at {done.last_sale} (UTC).")
    for method, amount in done.tenders:
        print(f"  {method}: {money(amount)}")
    for way, amount in done.refunds:
        print(f"  Refunded by {way}: {money(amount)}")
    for way, amount in done.invoices:
        print(f"  Invoices paid by {way}: {money(amount)}")
    if done.kept is not None:
        print(f"What was there is in {done.kept}. Keep it: it may hold later sales.")
    elif done.resumed:  # the earlier try got past saying which
        print(f"Any files that were there are in a replaced- folder in {folder}. Keep them: they may hold later sales.")
    return 0


def _separate_logs(folder: Path) -> bool:
    try:
        return not fallback_log_dir().resolve().is_relative_to(folder.resolve())
    except (OSError, RuntimeError):
        return False


def main(argv: list[str] | None = None) -> int:
    options = parse_args(sys.argv[1:] if argv is None else argv)
    if options.doctor is not None:
        report = run_doctor(options.doctor)
        print(sanitize_text(format_doctor_report(report)), end="")
        return 0 if report.healthy else 1
    if options.support_bundle is not None and options.output is not None:
        try:
            bundle = create_support_bundle(options.support_bundle, options.output)
        except (ValueError, OSError) as error:
            print(f"Could not create support bundle: {error}", file=sys.stderr)
            return 1
        print(f"Support bundle written to {bundle.output_path} ({len(bundle.entries)} files).")
        return 0
    if options.mode == "resume":
        assert options.trial_dir is not None
        return put_back(None, options.trial_dir)
    if options.mode == "health":
        assert options.trial_dir is not None
        from .services.health import check_health

        status, counts = check_health(options.trial_dir)
        print(json.dumps({"status": status, "log_counts": counts}))
        return int(status != "ok")
    if options.mode == "rotate":
        assert options.trial_dir is not None
        if not in_terminal(sys.stdin) or not in_terminal(sys.stderr):
            print("Key rotation requires a private terminal.", file=sys.stderr)
            return 1

        if sys.platform.startswith("linux") and not (os.getenv("DISPLAY") or os.getenv("WAYLAND_DISPLAY")):
            print("Key rotation requires a private graphical desktop.", file=sys.stderr)
            return 1
        from PySide6.QtWidgets import QApplication as _QApplication
        from PySide6.QtWidgets import QInputDialog, QLineEdit

        from .services.restore import Finished, RestoreError, Unfinished, rotate_key

        app_cls = QApplication or _QApplication
        desktop = app_cls.instance() or app_cls(sys.argv[:1])
        if not isinstance(desktop, app_cls) or desktop.platformName() in ("offscreen", "minimal"):
            print("Key rotation requires a private graphical desktop.", file=sys.stderr)
            return 1

        def confirm(phrase: str) -> str:
            entered, accepted = QInputDialog.getText(
                None,
                "Change till recovery key",
                f"Record the new recovery key privately.\n{phrase}\nRetype it to confirm, or cancel to keep the old key.",
                QLineEdit.EchoMode.Password,
            )
            if not accepted:
                raise RestoreError("Key change cancelled.")
            return entered

        try:
            kept = rotate_key(options.trial_dir, confirm)
        except (Unfinished, Finished) as error:
            print(error, file=sys.stderr)
            return 1
        except (Exception, KeyboardInterrupt):  # noqa: BLE001 - never print driver errors containing key material
            print("Key change failed. Check the folder, free space and key confirmation.", file=sys.stderr)
            return 1
        print(f"Key changed. Secure the previous files in {kept}. Older backups still require the previous key.")
        return 0
    if options.mode == "verify":
        assert options.verify is not None
        from .services.restore import RestoreError, verify_backup

        try:
            sales = verify_backup(options.verify, ask_recovery_key)
        except (RestoreError, OSError, KeyboardInterrupt):
            print("Backup verification failed. Check the file and recovery key.", file=sys.stderr)
            return 1
        print(f"Backup verified. Sales recorded: {sales}.")
        return 0
    if options.restore is not None and options.trial_dir is not None:
        return put_back(options.restore, options.trial_dir)
    run_mode: RunMode = "demo" if options.mode == "demo" else "trial"
    diagnostics = bootstrap_diagnostics(defer_file_logging=True)
    log = logging.getLogger("napos.__main__")
    try:
        try:
            till = open_till(options)
        except TillInUse as error:  # nothing is wrong, so no trace of the program either
            log.warning("could not start till: %s", error)
            # The active process may own either the local or fallback logs.
            if in_terminal(sys.stderr):
                print(error, file=sys.stderr)
            else:
                show_problem(str(error))
            return COULD_NOT_START
        except Exception as error:
            log.exception("could not start till")
            if options.trial_dir is None or _separate_logs(options.trial_dir):
                diagnostics.attach_file_logging(trial_dir=None, enable_faulthandler=False)
            if in_terminal(sys.stderr):
                raise
            show_problem(str(error))
            return COULD_NOT_START
        controller: Controller | None = None
        portal: Portal | None = None
        view: QQuickView | None = None
        customer: QQuickView | None = None
        try:
            diagnostics.attach_file_logging(trial_dir=options.trial_dir, enable_faulthandler=True)
            if options.sample_payouts and till is not None:
                from .ui.paying_out import add_sample_payouts

                print(add_sample_payouts(till))
                return 0
            from PySide6.QtCore import QUrl

            from .ui.window import present_clerk_window

            gui_app_cls = QGuiApplication
            if gui_app_cls is None:
                from PySide6.QtGui import QGuiApplication as _QGuiApplication

                gui_app_cls = _QGuiApplication
            make_view_fn = make_view
            if make_view_fn is None:
                from .ui.window import make_view as _make_view

                make_view_fn = _make_view
            make_customer_view_fn = make_customer_view
            if make_customer_view_fn is None:
                from .ui.window import make_customer_view as _make_customer_view

                make_customer_view_fn = _make_customer_view

            diagnostics.install_qt_handler()
            app = gui_app_cls(sys.argv[:1])
            controller = controller_for(till)
            if options.web_admin is not None:
                try:
                    from .web.server import Portal

                    name_file = options.web_admin / "administrator.txt"
                    administrator = name_file.read_text(encoding="utf-8").strip() if name_file.exists() else ""
                    portal = Portal(controller, administrator)
                    portal.start(options.web_admin)
                    app.aboutToQuit.connect(portal.stop)
                except (ImportError, OSError, ValueError):
                    log.error("Web administration unavailable. Check port 8443, the web extra and certificates.")
            app.aboutToQuit.connect(controller.close)
            view = make_view_fn(controller, mode=run_mode)
            # Fullscreen covers the clerk output, including a panel stacked above ordinary
            # fullscreen windows. It does not stop or reconfigure that panel.
            present_clerk_window(view, fullscreen=options.fullscreen)
            try:  # the till sells with or without it
                customer = make_customer_view_fn(controller, view)
            except RuntimeError:
                log.exception("the customer screen could not be opened")
            if customer is not None:
                customer.showFullScreen()
                view.requestActivate()
                view.visibleChanged.connect(lambda shown: None if shown else app.quit())  # it must not outlive the till
            with _qt_signal_shutdown(app, log):
                return int(app.exec())
        except Exception:
            log.exception("till failed during startup or execution")
            raise
        finally:
            if portal is not None and not portal.stop():
                log.warning(
                    "Web administration server did not stop cleanly (state=%s); continuing shutdown.", portal.state
                )
            if customer is not None:
                customer.close()
                if not customer.source().isEmpty():
                    customer.setSource(QUrl())
            if view is not None:
                view.setSource(QUrl())  # take the screens down while what they read still exists
            if controller is not None:
                controller.close()
            if till is not None:
                till.close(before_unlock=diagnostics.close)
    finally:
        diagnostics.close()


if __name__ == "__main__":
    raise SystemExit(main())
