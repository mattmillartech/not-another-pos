"""Automatic backups and Admin > Backups, mixed into the controller. The rules are in services/backups.py.

Copies are made on a thread of their own. What it found is saved and shown back on the screen
thread. Nothing that happens by itself goes through `_emit`, which would wipe the message on
screen and put off the admin lock.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from PySide6.QtCore import QCoreApplication, QObject, QTimer, Slot

from ..services import backups
from ..services.till import SaveFailed, Till, writing
from .importing import CatalogImportDesk, FolderPicker
from .state import Good

# How often the till looks whether a backup is due or overdue: milliseconds. Looking costs nothing,
# and ten seconds late is nothing beside the minute between retries.
CHECK_EVERY = 10_000
# How long closing the till waits for its last copy, in seconds. A shop's ledger takes a few to
# write to a stick; much longer and whoever is closing up pulls the plug instead.
CLOSE_WAIT = 15.0


class BackingUp:
    """The part of the controller behind BackupScreen.qml and the warning in the header."""

    if TYPE_CHECKING:  # what the controller has
        till: Till
        now: Callable[[], float]
        changed: Any
        _screen: str
        _elevated: bool
        _importer: CatalogImportDesk

        def _emit(self, message: str = "") -> None: ...
        def _run_action(
            self,
            screen: str,
            act: Callable[[], str | None],
            *,
            allow: bool = True,
            save_prefix: str = "Not saved: ",
            before: Callable[[], None] | None = None,
            after: Callable[[], None] | None = None,
        ) -> None: ...
        def _run_off_thread(
            self, work: Callable[[], Any], on_done: Callable[[Any, Exception | None], None]
        ) -> None: ...

    def _new_backups(self) -> None:
        self._copying: set[Path] = set()  # one to each folder, so a drive that hangs holds up only itself
        self._choice = 0  # counts the folders chosen: an earlier one still being prepared is dropped
        self._backup_picker: FolderPicker | None = None
        self._last_copied = False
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
        if not self.backup_running and kept.due(self.now()):
            self._back_up()
        self._tell_backups()

    def _backup_state(self) -> tuple[str, dict[str, Any]]:
        return self._backup_warning(), self._backups_view() if self._screen == "backups" else {}

    def _note_told(self) -> None:
        """Remember what a redraw shows. Only `changed` makes every binding read again; a read alone does not."""
        self._told = self._backup_state()

    def _backup_view(self) -> dict[str, Any]:
        warning, shown = self._backup_state()
        return {"backupWarning": warning, "canBackUp": self.till.backups is not None, "backups": shown}

    def _tell_backups(self) -> None:
        if self._backup_state() != self._told:
            self.changed.emit()  # not _emit: see above

    def _take_last_copy(self) -> None:
        """One more copy as the till closes, so the last sales are on the drive.

        It is made on a daemon thread and waited for only so long: a drive that has stopped
        answering must not keep the till from closing.
        """
        kept = self.till.backups
        if kept is None or kept.folder is None or self.till.needs_setup or self._last_copied:
            return
        self._last_copied = True
        started = self.now()
        job = kept.job(started)  # waits its turn behind one already being made
        results: list[Exception | None] = []

        def work() -> None:
            try:
                job()
            except Exception as error:  # noqa: BLE001 - finished() logs it
                results.append(error)
            else:
                results.append(None)

        thread = threading.Thread(target=work, name="backup", daemon=True)
        thread.start()
        thread.join(CLOSE_WAIT)
        if results:
            kept.finished(started, results[0], self.now())
        else:
            logging.getLogger(__name__).warning("the till closed without waiting any longer for its last backup")

    def _off_thread(self, work: Callable[[], Any], done: Callable[[Any, Exception | None], None]) -> None:
        def named() -> Any:
            if threading.current_thread() is not threading.main_thread():
                threading.current_thread().name = "backup"
            return work()

        self._run_off_thread(named, done)

    def _back_up(self) -> None:
        kept = self.till.backups
        assert kept is not None
        started, folder = self.now(), kept.folder
        job = kept.job(started)
        assert folder is not None
        self._copying.add(folder)

        def done(result: Any, error: Exception | None) -> None:
            self._copying.discard(folder)
            if kept.folder == folder:  # not if the admin has chosen another since
                kept.finished(started, error, self.now())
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
            "files": self._backup_picker.folder_view() if self._backup_picker else {},
            "minutes": backups.SNAPSHOT_EVERY // 60,
            "newest": backups.KEEP_SNAPSHOTS,
            "days": backups.KEEP_DAYS,
        }

    def _backup_does(self, act: Callable[[], str | None]) -> None:
        picker = self._backup_picker
        waiting = picker is not None and picker.busy
        self._run_action("backups", act, allow=self.till.backups is not None and not waiting)

    def _picking(self, act: Callable[[FolderPicker], None]) -> None:
        picker = self._backup_picker
        if picker is not None:
            self._backup_does(lambda: act(picker))

    @Slot()
    def backupChoose(self) -> None:
        def ask() -> None:
            self._backup_picker = FolderPicker(self._importer.default_folder)
            self._backup_picker.browse(self._importer.folder)

        self._backup_does(ask)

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

        self._backup_does(cancel)

    @Slot()
    def backupUseHere(self) -> None:
        def use(picker: FolderPicker) -> None:
            kept = self.till.backups
            assert kept is not None
            with writing():
                till_id = kept.till_id()
            chosen = picker.folder
            picker.busy, picker.error = True, ""
            self._choice += 1
            choice = self._choice

            def done(folder: Any, error: Exception | None) -> None:
                picker.busy = False
                if choice != self._choice:
                    return  # the admin has chosen again since
                problem = str(error) if error else ""
                if not problem:
                    try:
                        with writing():
                            kept.chosen(folder)
                    except SaveFailed as failed:
                        problem = f"Not saved: {failed}"
                here = self._screen == "backups" and self._elevated  # the admin may have left, or the screen locked
                if problem:
                    picker.error = problem
                    if here:
                        self._emit(problem)
                    else:  # the picker goes when the admin comes back, so keep it where the screen looks
                        kept.error = f"That folder was not chosen: {problem}"
                    return
                if self._backup_picker is picker:
                    self._backup_picker = None
                if here:
                    self._emit(Good("Backup folder chosen."))
                self.tickBackups()

            self._off_thread(lambda: backups.prepare(chosen, kept.till_folder, till_id), done)

        self._picking(use)

    @Slot()
    def backupNow(self) -> None:
        def now() -> None:
            kept = self.till.backups
            assert kept is not None
            if kept.folder is not None and kept.folder not in self._copying:
                self._back_up()

        self._backup_does(now)
