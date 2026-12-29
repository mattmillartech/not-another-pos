"""Automatic backups and Admin > Backups as a composed QObject sub-controller. The rules are in services/backups.py.

Copies are made on a thread of their own. What it found is saved and shown back on the screen
thread. Nothing that happens by itself goes through `emit`, which would wipe the message on
screen and put off the admin lock.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import QCoreApplication, QObject, QTimer, Slot
from PySide6.QtQml import QmlElement, QmlUncreatable

from ..services import backups
from ..services.till import SaveFailed, Till, writing
from .importing import FolderPicker
from .state import Good
from .workers import DaemonPool

# How often the till looks whether a backup is due or overdue: milliseconds. Looking costs nothing,
# and ten seconds late is nothing beside the minute between retries.
CHECK_EVERY = 10_000
# How long closing the till waits for its last copy, in seconds. A shop's ledger takes a few to
# write to a stick; much longer and whoever is closing up pulls the plug instead.
CLOSE_WAIT = 15.0


QML_IMPORT_NAME = "Napos"
QML_IMPORT_MAJOR_VERSION = 1


@QmlElement
@QmlUncreatable("Use the controller supplied by the till")  # type: ignore[operator]  # PySide omits the decorator call in its stubs.
class BackupController(QObject):
    """Composed QObject behind BackupScreen.qml and the warning in the header."""

    def __init__(
        self,
        *,
        till: Till,
        now: Callable[[], float],
        screen: Callable[[], str],
        elevated: Callable[[], bool],
        clear_good_message: Callable[[], None],
        default_folder: Callable[[], Path],
        emit: Callable[[str], None],
        notify_changed: Callable[[], None],
        run_action: Callable[..., None],
        run_off_thread: Callable[..., object],
        backup_executor: Callable[[], DaemonPool],
        bg_executor: Callable[[], DaemonPool],
        rotate_backup_executor: Callable[[], None],
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._till = till
        self._now = now
        self._screen = screen
        self._elevated = elevated
        self._clear_good_message = clear_good_message
        self._default_folder = default_folder
        self._emit = emit
        self._notify_changed = notify_changed
        self._run_action = run_action
        self._run_off_thread = run_off_thread
        # Asked for each time: choosing another folder replaces the backup pool.
        self._backup_executor = backup_executor
        self._bg_executor = bg_executor
        self._rotate_backup_executor = rotate_backup_executor
        # Folders currently being copied to: one each, so a drive that hangs holds up itself only.
        self._copying: set[Path] = set()
        self._backup_picker: FolderPicker | None = None
        self._picker_files: dict[str, Any] = {}  # read when the chooser is used: listing drives can be slow
        self._last_copied = False
        self._backup_timed_out = False
        self._told: tuple[str, dict[str, Any]] = ("", {})  # as the screens were last told
        self._backup_timer = QTimer(self)
        self._backup_timer.setInterval(CHECK_EVERY)
        self._backup_timer.timeout.connect(self.tick)

    def start(self) -> None:
        if self._till.backups is None:
            return
        if QCoreApplication.instance() is not None:
            self._backup_timer.start()
        self.tick()

    def stop_timer(self) -> None:
        self._backup_timer.stop()

    @property
    def timed_out(self) -> bool:
        """Whether closing gave up on the last copy, so its worker is not to be waited for."""
        return self._backup_timed_out

    def release(self) -> None:
        """Forget copies in progress and any open folder chooser, as the till closes."""
        self._copying.clear()
        self._backup_picker = None

    @property
    def running(self) -> bool:
        kept, picker = self._till.backups, self._backup_picker
        return (kept is not None and kept.folder in self._copying) or (picker is not None and picker.busy)

    def warning(self) -> str:
        kept = self._till.backups
        if kept is None or self._till.needs_setup or not kept.overdue(self._now()):
            return ""
        return "NO BACKUP SET UP" if kept.folder is None else "BACKUP OVERDUE"

    @Slot()
    def tick(self) -> None:
        kept = self._till.backups
        if kept is None or self._till.needs_setup:
            return
        if kept.folder not in self._copying and kept.due(self._now()):  # choosing another holds up nothing
            self._back_up()
        self._tell_backups()

    def _backup_state(self) -> tuple[str, dict[str, Any]]:
        return self.warning(), self._backups_view() if self._screen() == "backups" else {}

    def note_told(self) -> None:
        """Remember what a redraw shows. Only `changed` makes every binding read again; a read alone does not.

        Every change of screen comes through here. A folder picker lasts only while its screen is
        open and unlocked, and with it any choice still being made.
        """
        if self._screen() != "backups" or not self._elevated():
            self._backup_picker = None
        self._told = self._backup_state()

    def view(self) -> dict[str, Any]:
        warning, shown = self._backup_state()
        return {"backupWarning": warning, "canBackUp": self._till.backups is not None, "backups": shown}

    def _tell_backups(self) -> None:
        if self._backup_state() != self._told:
            self._notify_changed()  # not _emit: see module docstring

    def take_last_copy(self) -> None:
        """One more copy as the till closes, so the last sales are on the drive.

        It runs on the managed backup executor with cooperative cancellation and a bounded wait:
        a drive that has stopped answering must not keep the till from closing.
        """
        kept = self._till.backups
        if kept is None or kept.folder is None or self._till.needs_setup or self._last_copied:
            return
        self._last_copied = True
        started = self._now()
        job = kept.job(started)  # waits its turn behind one already being made
        cancelled = threading.Event()

        def work() -> Exception | None:
            if cancelled.is_set():
                return None
            thread = threading.current_thread()
            previous = thread.name
            if thread is not threading.main_thread():
                thread.name = "backup"
            try:
                if cancelled.is_set():
                    return None
                job()
            except Exception as error:  # noqa: BLE001 - finished() logs it
                return error
            else:
                return None
            finally:
                if thread is not threading.main_thread():
                    thread.name = previous

        try:
            future = self._backup_executor().submit(work)
        except RuntimeError:
            return
        try:
            error = future.result(timeout=CLOSE_WAIT)
        except TimeoutError:
            cancelled.set()
            future.cancel()
            self._backup_timed_out = True
            logging.getLogger(__name__).warning("the till closed without waiting any longer for its last backup")
        else:
            kept.finished(started, error, self._now())

    def _off_thread(
        self,
        work: Callable[[], Any],
        done: Callable[[Any, Exception | None], None],
        *,
        executor: DaemonPool | None = None,
    ) -> None:
        def named() -> Any:
            thread = threading.current_thread()
            if thread is threading.main_thread():
                return work()
            previous = thread.name
            thread.name = "backup"
            try:
                return work()
            finally:
                thread.name = previous

        self._run_off_thread(named, done, executor=self._backup_executor() if executor is None else executor)

    def _back_up(self, *, manual: bool = False) -> None:
        kept = self._till.backups
        assert kept is not None
        started, folder = self._now(), kept.folder
        job = kept.job(started)
        assert folder is not None
        self._copying.add(folder)

        def done(result: Any, error: Exception | None) -> None:
            self._copying.discard(folder)
            same_folder = kept.folder == folder
            if same_folder:  # not if the admin has chosen another since
                kept.finished(started, error, self._now())
                if error is not None and self._screen() == "backups":
                    self._clear_good_message()
            if manual and error is None and same_folder and self._screen() == "backups" and self._elevated():
                self._emit(Good("Backup saved."))
            else:
                self._tell_backups()

        self._off_thread(job, done)
        self._tell_backups()

    # ----- Admin > Backups -----

    def _backups_view(self) -> dict[str, Any]:
        kept = self._till.backups
        if kept is None or not self._elevated():
            return {}
        last = "Never"
        if kept.last_good is not None:
            made = datetime.fromtimestamp(kept.last_good)
            last = f"{made.day} {made:%b %Y, %H:%M}"
        return {
            "folder": str(kept.folder or ""),
            "lastGood": last,
            "error": kept.error,
            "busy": self.running,
            "choosing": self._backup_picker is not None,
            "files": self._chooser_view(),
            "minutes": backups.SNAPSHOT_EVERY // 60,
            "newest": backups.KEEP_SNAPSHOTS,
            "days": backups.KEEP_DAYS,
        }

    def _chooser_view(self) -> dict[str, Any]:
        picker = self._backup_picker
        return {} if picker is None else {**self._picker_files, "busy": picker.busy, "error": picker.error}

    def _backup_does(self, act: Callable[[], str | None]) -> None:
        picker = self._backup_picker
        waiting = picker is not None and picker.busy
        self._run_action("backups", act, allow=self._till.backups is not None and not waiting)

    def _picking(self, act: Callable[[FolderPicker], None]) -> None:
        picker = self._backup_picker

        def do() -> None:
            assert picker is not None
            act(picker)
            self._picker_files = picker.folder_view()

        if picker is not None:
            self._backup_does(do)

    @Slot()
    def choose(self) -> None:
        def ask() -> None:
            kept = self._till.backups
            start = kept.folder.parent if kept is not None and kept.folder is not None else None
            self._backup_picker = FolderPicker(self._default_folder())
            if start is not None and start.is_dir():
                self._backup_picker.browse(start)
            self._picker_files = self._backup_picker.folder_view()

        self._backup_does(ask)

    @Slot()
    def refreshChooser(self) -> None:
        def refresh(picker: FolderPicker) -> None:
            picker.error = ""
            picker.refresh_entries()

        self._picking(refresh)

    @Slot(str)
    def browse(self, folder: str) -> None:
        self._picking(lambda picker: picker.browse(Path(folder)))

    @Slot()
    def up(self) -> None:
        self._picking(lambda picker: picker.go_up())

    @Slot(int)
    def folderTurn(self, by: int) -> None:
        self._picking(lambda picker: picker.turn(by))

    @Slot()
    def cancelChoose(self) -> None:
        def cancel() -> None:
            self._backup_picker = None

        self._run_action("backups", cancel, allow=self._till.backups is not None)

    @Slot()
    def useHere(self) -> None:
        def use(picker: FolderPicker) -> None:
            kept = self._till.backups
            assert kept is not None
            try:
                with writing():
                    till_id = kept.till_id()
            except SaveFailed as failed:
                picker.error = f"Not saved: {failed}"  # the message line is hidden while choosing
                return
            chosen = picker.folder
            picker.busy, picker.error = True, ""

            def done(folder: Any, error: Exception | None) -> None:
                if self._backup_picker is not picker:
                    return  # given up: the admin left, or the screen locked, before it answered
                picker.busy = False
                problem = str(error) if error else ""
                if not problem:
                    try:
                        with writing():
                            kept.chosen(folder, self._now())
                    except SaveFailed as failed:
                        problem = f"Not saved: {failed}"
                if problem:
                    picker.error = problem
                    self._emit(problem)
                    return
                if self._copying:
                    self._rotate_backup_executor()
                self._backup_picker = None
                self._emit(Good("Backup folder chosen."))
                self.tick()

            self._off_thread(
                lambda: backups.prepare(chosen, kept.till_folder, till_id),
                done,
                executor=self._bg_executor(),
            )

        self._picking(use)

    @Slot()
    def backupNow(self) -> None:
        def now() -> None:
            kept = self._till.backups
            assert kept is not None
            if kept.folder is not None and kept.folder not in self._copying:
                self._back_up(manual=True)

        self._backup_does(now)
