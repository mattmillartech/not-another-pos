"""Automatic backups and Admin > Backups, mixed into the controller. The rules are in services/backups.py.

Copies are made on a thread of their own. What it found is saved and shown back on the screen
thread. Nothing that happens by itself goes through `_emit`, which would wipe the message on
screen and put off the admin lock.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any, cast

from PySide6.QtCore import QCoreApplication, QObject, QTimer, Slot

from ..services import backups
from ..services.till import SaveFailed, writing
from .importing import FolderPicker
from .state import ControllerHost, Good

# How often the till looks whether a backup is due or overdue: milliseconds. Looking costs nothing,
# and ten seconds late is nothing beside the minute between retries.
CHECK_EVERY = 10_000
# How long closing the till waits for its last copy, in seconds. A shop's ledger takes a few to
# write to a stick; much longer and whoever is closing up pulls the plug instead.
CLOSE_WAIT = 15.0


class BackingUp(ControllerHost):
    """The part of the controller behind BackupScreen.qml and the warning in the header."""

    def _new_backups(self) -> None:
        # When the copy now being made to each folder began: one each, so a drive that hangs holds up itself only.
        self._copying: set[Path] = set()
        self._backup_picker: FolderPicker | None = None
        self._picker_files: dict[str, Any] = {}  # read when the chooser is used: listing drives can be slow
        self._last_copied = False
        self._backup_timed_out = False
        self._told: tuple[str, dict[str, Any]] = ("", {})  # as the screens were last told
        self.changed.connect(self._note_told)
        self._backup_timer = QTimer(cast(QObject, self))
        self._backup_timer.setInterval(CHECK_EVERY)
        self._backup_timer.timeout.connect(self.tickBackups)

    def _start_backups(self) -> None:
        if self.till.backups is None:
            return
        if QCoreApplication.instance() is not None:
            self._backup_timer.start()
        self.tickBackups()

    @property
    def backup_running(self) -> bool:
        kept, picker = self.till.backups, self._backup_picker
        return (kept is not None and kept.folder in self._copying) or (picker is not None and picker.busy)

    def _backup_warning(self) -> str:
        kept = self.till.backups
        if kept is None or self.till.needs_setup or not kept.overdue(self.now()):
            return ""
        return "NO BACKUP SET UP" if kept.folder is None else "BACKUP OVERDUE"

    @Slot()
    def tickBackups(self) -> None:
        kept = self.till.backups
        if kept is None or self.till.needs_setup:
            return
        if kept.folder not in self._copying and kept.due(self.now()):  # choosing another holds up nothing
            self._back_up()
        self._tell_backups()

    def _backup_state(self) -> tuple[str, dict[str, Any]]:
        return self._backup_warning(), self._backups_view() if self._screen == "backups" else {}

    def _note_told(self) -> None:
        """Remember what a redraw shows. Only `changed` makes every binding read again; a read alone does not.

        Every change of screen comes through here. A folder picker lasts only while its screen is
        open and unlocked, and with it any choice still being made.
        """
        if self._screen != "backups" or not self._elevated:
            self._backup_picker = None
        self._told = self._backup_state()

    def _backup_view(self) -> dict[str, Any]:
        warning, shown = self._backup_state()
        return {"backupWarning": warning, "canBackUp": self.till.backups is not None, "backups": shown}

    def _tell_backups(self) -> None:
        if self._backup_state() != self._told:
            self.changed.emit()  # not _emit: see above

    def _take_last_copy(self) -> None:
        """One more copy as the till closes, so the last sales are on the drive.

        It runs on the managed backup executor with cooperative cancellation and a bounded wait:
        a drive that has stopped answering must not keep the till from closing.
        """
        kept = self.till.backups
        if kept is None or kept.folder is None or self.till.needs_setup or self._last_copied:
            return
        self._last_copied = True
        started = self.now()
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
            future = self._backup_executor.submit(work)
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
            kept.finished(started, error, self.now())

    def _off_thread(
        self,
        work: Callable[[], Any],
        done: Callable[[Any, Exception | None], None],
        *,
        executor: ThreadPoolExecutor | None = None,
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

        self._run_off_thread(named, done, executor=self._backup_executor if executor is None else executor)

    def _back_up(self, *, manual: bool = False) -> None:
        kept = self.till.backups
        assert kept is not None
        started, folder = self.now(), kept.folder
        job = kept.job(started)
        assert folder is not None
        self._copying.add(folder)

        def done(result: Any, error: Exception | None) -> None:
            self._copying.discard(folder)
            same_folder = kept.folder == folder
            if same_folder:  # not if the admin has chosen another since
                kept.finished(started, error, self.now())
                if error is not None and self._screen == "backups" and isinstance(self._message, Good):
                    self._message = ""
            if manual and error is None and same_folder and self._screen == "backups" and self._elevated:
                self._emit(Good("Backup saved."))
            else:
                self._tell_backups()

        self._off_thread(job, done)
        self._tell_backups()

    # ----- Admin > Backups -----

    def _backups_view(self) -> dict[str, Any]:
        kept = self.till.backups
        if kept is None or not self._elevated:
            return {}
        last = "Never"
        if kept.last_good is not None:
            made = datetime.fromtimestamp(kept.last_good)
            last = f"{made.day} {made:%b %Y, %H:%M}"
        return {
            "folder": str(kept.folder or ""),
            "lastGood": last,
            "error": kept.error,
            "busy": self.backup_running,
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
        self._run_action("backups", act, allow=self.till.backups is not None and not waiting)

    def _picking(self, act: Callable[[FolderPicker], None]) -> None:
        picker = self._backup_picker

        def do() -> None:
            assert picker is not None
            act(picker)
            self._picker_files = picker.folder_view()

        if picker is not None:
            self._backup_does(do)

    @Slot()
    def backupChoose(self) -> None:
        def ask() -> None:
            kept = self.till.backups
            start = kept.folder.parent if kept is not None and kept.folder is not None else None
            self._backup_picker = FolderPicker(self._importer.default_folder)
            if start is not None and start.is_dir():
                self._backup_picker.browse(start)
            self._picker_files = self._backup_picker.folder_view()

        self._backup_does(ask)

    @Slot()
    def backupRefreshChooser(self) -> None:
        def refresh(picker: FolderPicker) -> None:
            picker.error = ""
            picker.refresh_entries()

        self._picking(refresh)

    @Slot(str)
    def backupBrowse(self, folder: str) -> None:
        self._picking(lambda picker: picker.browse(Path(folder)))

    @Slot()
    def backupUp(self) -> None:
        self._picking(lambda picker: picker.go_up())

    @Slot(int)
    def backupFolderTurn(self, by: int) -> None:
        self._picking(lambda picker: picker.turn(by))

    @Slot()
    def backupCancelChoose(self) -> None:
        def cancel() -> None:
            self._backup_picker = None

        self._run_action("backups", cancel, allow=self.till.backups is not None)

    @Slot()
    def backupUseHere(self) -> None:
        def use(picker: FolderPicker) -> None:
            kept = self.till.backups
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
                            kept.chosen(folder, self.now())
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
                self.tickBackups()

            self._off_thread(
                lambda: backups.prepare(chosen, kept.till_folder, till_id),
                done,
                executor=self._bg_executor,
            )

        self._picking(use)

    @Slot()
    def backupNow(self) -> None:
        def now() -> None:
            kept = self.till.backups
            assert kept is not None
            if kept.folder is not None and kept.folder not in self._copying:
                self._back_up(manual=True)

        self._backup_does(now)
