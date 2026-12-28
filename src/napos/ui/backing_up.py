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
        def _scan_picker(
            self,
            picker: FolderPicker,
            folder: Path | None = None,
            *,
            probe_usb: bool = True,
            require_dir: bool = False,
            reset_page: bool = False,
            clear_messages: bool = False,
            busy_text: str = "Loading folder...",
            is_active: Callable[[], bool] | None = None,
        ) -> None: ...

    def _new_backups(self) -> None:
        # When the copy now being made to each folder began: one each, so a drive that hangs holds up itself only.
        self._copying: set[Path] = set()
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
        return (kept is not None and kept.folder in self._copying) or (picker is not None and picker.io_busy)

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
        if (self._screen != "backups" or not self._elevated) and self._backup_picker is not None:
            self._backup_picker.cancel_pending()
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
            "files": self._chooser_view(),
            "minutes": backups.SNAPSHOT_EVERY // 60,
            "newest": backups.KEEP_SNAPSHOTS,
            "days": backups.KEEP_DAYS,
        }

    def _chooser_view(self) -> dict[str, Any]:
        picker = self._backup_picker
        return {} if picker is None else picker.folder_view()

    def _backup_does(self, act: Callable[[], str | None]) -> None:
        picker = self._backup_picker
        waiting = picker is not None and picker.io_busy
        self._run_action("backups", act, allow=self.till.backups is not None and not waiting)

    def _picking(self, act: Callable[[FolderPicker], None]) -> None:
        picker = self._backup_picker
        if picker is not None:
            self._backup_does(lambda: act(picker))

    @Slot()
    def backupChoose(self) -> None:
        def ask() -> None:
            picker = FolderPicker(
                self._importer.folder,
                default_folder=self._importer.default_folder,
                scan=False,
            )
            self._backup_picker = picker
            self._scan_picker(
                picker,
                probe_usb=True,
                is_active=lambda: self._elevated and self._screen == "backups" and self._backup_picker is picker,
            )

        self._backup_does(ask)

    @Slot(str)
    def backupBrowse(self, folder: str) -> None:
        def browse(picker: FolderPicker) -> None:
            self._scan_picker(
                picker,
                Path(folder),
                probe_usb=True,
                require_dir=True,
                reset_page=True,
                clear_messages=True,
                is_active=lambda: self._elevated and self._screen == "backups" and self._backup_picker is picker,
            )

        self._picking(browse)

    @Slot()
    def backupUp(self) -> None:
        def up(picker: FolderPicker) -> None:
            parent = picker.folder.parent
            if parent != picker.folder:
                self._scan_picker(
                    picker,
                    parent,
                    probe_usb=True,
                    require_dir=True,
                    reset_page=True,
                    clear_messages=True,
                    is_active=lambda: self._elevated and self._screen == "backups" and self._backup_picker is picker,
                )

        self._picking(up)

    @Slot(int)
    def backupFolderTurn(self, by: int) -> None:
        def turn(picker: FolderPicker) -> None:
            if not picker.busy:
                picker.turn(by)

        self._picking(turn)

    @Slot()
    def backupCancelChoose(self) -> None:
        def cancel() -> None:
            if self._backup_picker is not None:
                self._backup_picker.cancel_pending()
                self._backup_picker = None

        self._backup_does(cancel)

    @Slot()
    def backupUseHere(self) -> None:
        def use(picker: FolderPicker) -> None:
            if picker.io_busy:
                return
            picker.cancel_pending()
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
                self._backup_picker = None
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
