"""Admin > Settings > Backup & restore and Startup Recovery wizard, mixed into the controller."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import Slot

from .. import demo
from ..data.database import BackupInfo, WrongKey
from ..domain.sale import Sale
from ..services.access import Attempt
from ..services.till import (
    RecoveryNeeded,
    SaveFailed,
    Till,
    open_trial,
    recover_database_file,
    recover_key_file,
)
from .importing import FolderPicker

if TYPE_CHECKING:
    from .controller import Lock

REMINDER_INTERVALS = (12, 24, 48, 72, 168)
HEX_DIGITS = frozenset("0123456789ABCDEF")
KEY_HEX_LEN = 64


def format_hex_groups(raw: str) -> str:
    """Format hex digits into 4-character groups across 4 rows, matching SetupScreen."""
    if not raw:
        return ""
    groups = [raw[i : i + 4] for i in range(0, len(raw), 4)]
    return "\n".join("   ".join(groups[at : at + 4]) for at in range(0, len(groups), 4))


def format_interval(hours: int) -> str:
    if hours >= 168 and hours % 24 == 0:
        days = hours // 24
        return f"Reminder: every {days} days"
    return f"Reminder: every {hours} hours"


def format_backup_time(iso: str, now: float) -> str:
    if not iso:
        return "Never"
    try:
        dt = datetime.fromisoformat(iso).astimezone()
    except ValueError:
        return iso
    current = datetime.fromtimestamp(now).astimezone().date()
    days = (current - dt.date()).days
    if days == 0:
        return f"Today, {dt.strftime('%H:%M')}"
    if days == 1:
        return f"Yesterday, {dt.strftime('%H:%M')}"
    return dt.strftime("%Y-%m-%d %H:%M")


def backup_overdue_hours(saves: bool, last_at: str, interval_hours: int, now: float) -> tuple[bool, int | None]:
    """Return (is_overdue, age_hours_or_None). Always (False, None) in demo mode."""
    if not saves:
        return False, None
    if not last_at:
        return True, None
    try:
        last_ts = datetime.fromisoformat(last_at).timestamp()
    except ValueError:
        return True, None
    age = max(0.0, now - last_ts)
    if age >= interval_hours * 3600:
        return True, int(age // 3600)
    return False, None


class BackingUp:
    """The part of the controller behind BackupScreen.qml and RecoveryScreen.qml."""

    if TYPE_CHECKING:
        till: Till
        sale: Sale
        now: Callable[[], float]
        _screen: str
        _elevated: bool
        _unsaved: int | None
        _lock: Lock | None

        def _emit(self, message: str = "") -> None: ...
        def _save(self, write: Callable[[], None]) -> bool: ...
        def _run_off_thread(
            self,
            work: Callable[[], Any],
            on_done: Callable[[Any, Exception | None], None],
        ) -> None: ...
        def _ask_admin(
            self,
            then: str,
            message: str = "",
            act: Callable[[str], None] | None = None,
            record: Callable[[tuple[Attempt, str]], tuple[Attempt, str]] | None = None,
        ) -> None: ...
        def _reload_after_restore(self) -> None: ...
        def _adopt_recovered_till(self, till: Till) -> None: ...

    def _new_backup(self) -> None:
        start = (
            Path(self.till.backup_folder)
            if self.till.backup_folder and Path(self.till.backup_folder).is_dir()
            else None
        )
        self._backup_mode = "main"  # "main" | "folder" | "restore" | "verify"
        self._backup_busy = False
        self._backup_busy_text = ""
        self._backup_notice = ""
        self._backup_error = ""
        self._backup_just_ran = False
        self._backup_folder_picker = FolderPicker(start, files=False)
        self._backup_restore_picker = FolderPicker(start, files=True, suffixes=(".db",))
        self._restore_candidate: Path | None = None
        self._restore_info: BackupInfo | None = None
        self._verify_entry = ""
        self._verify_result = ""
        self._verify_match = False

    def _new_recovery(self, recovery: RecoveryNeeded | None) -> None:
        self._recovery: RecoveryNeeded | None = recovery
        self._recovery_mode = "key" if recovery and recovery.kind == "missing_key" else "db"
        self._recovery_entry = ""
        self._recovery_busy = False
        self._recovery_busy_text = ""
        self._recovery_error = ""
        self._recovery_picker = FolderPicker(files=True, suffixes=(".db",))
        self._recovery_candidate: Path | None = None

    def _backup_banner(self) -> tuple[str, bool]:
        if self._recovery is not None:
            return "TRIAL  \u00b7  Recovery", True
        if not self.till.saves:
            return "DEMO: nothing is saved", False
        overdue, hours = backup_overdue_hours(
            True, self.till.last_backup_at, self.till.backup_interval_hours, self.now()
        )
        if overdue:
            if hours is not None:
                return f"TRIAL  \u00b7  Backup overdue ({hours}h)", True
            return "TRIAL  \u00b7  Backup overdue", True
        return "TRIAL: saved on this computer", False

    def _restore_blocked_reason(self) -> str:
        if not self.till.saves:
            return "Demo mode keeps all data in memory. Restore is disabled."
        if self._unsaved is not None or self.sale.frozen or self.sale.payments or self.sale.pending:
            return "Finish or reverse the current checkout before restoring."
        if self.till.has_pending_checkouts():
            return "Settle or reverse the unfinished checkout before restoring."
        return ""

    def _backup_view(self) -> dict[str, Any]:
        saves = self.till.saves
        overdue, _ = backup_overdue_hours(saves, self.till.last_backup_at, self.till.backup_interval_hours, self.now())
        folder = self.till.backup_folder or (str(self._backup_folder_picker.folder) if saves else "")
        restore_blocked = self._restore_blocked_reason()
        self._backup_folder_picker.busy = self._backup_busy
        self._backup_restore_picker.busy = self._backup_busy
        candidate_name = self._restore_candidate.name if self._restore_candidate else ""
        candidate_info = ""
        if self._restore_info is not None and candidate_name:
            count = self._restore_info.sales
            noun = "sale" if count == 1 else "sales"
            candidate_info = f"Verified: {candidate_name} ({count} {noun}, schema v{self._restore_info.version})"
        return {
            "mode": self._backup_mode,
            "saves": saves,
            "busy": self._backup_busy,
            "busyText": self._backup_busy_text,
            "notice": self._backup_notice,
            "error": self._backup_error,
            "lastBackup": format_backup_time(self.till.last_backup_at, self.now())
            if saves
            else "Disabled in demo mode",
            "lastBackupGood": saves and bool(self.till.last_backup_at) and (not overdue or self._backup_just_ran),
            "overdue": overdue,
            "folder": folder or "Not chosen",
            "canBackup": saves and bool(folder) and not self._backup_busy,
            "intervalText": format_interval(self.till.backup_interval_hours),
            "canRestore": not restore_blocked and not self._backup_busy,
            "restoreBlocked": restore_blocked,
            "canVerify": saves and not self._backup_busy,
            "folderPicker": self._backup_folder_picker.folder_view() if self._backup_mode == "folder" else {},
            "restorePicker": self._backup_restore_picker.folder_view() if self._backup_mode == "restore" else {},
            "restoreCandidate": candidate_name,
            "restoreInfo": candidate_info,
            "canConfirmRestore": self._restore_info is not None and not restore_blocked and not self._backup_busy,
            "verifyFormatted": format_hex_groups(self._verify_entry),
            "verifyLength": len(self._verify_entry),
            "verifyReady": len(self._verify_entry) == KEY_HEX_LEN,
            "verifyResult": self._verify_result,
            "verifyMatch": self._verify_match,
        }

    def _recovery_view(self) -> dict[str, Any]:
        if self._recovery is None:
            return {}
        self._recovery_picker.busy = self._recovery_busy
        return {
            "folder": str(self._recovery.folder),
            "kind": self._recovery.kind,
            "reason": str(self._recovery),
            "mode": self._recovery_mode,
            "busy": self._recovery_busy,
            "busyText": self._recovery_busy_text,
            "error": self._recovery_error,
            "formatted": format_hex_groups(self._recovery_entry),
            "length": len(self._recovery_entry),
            "keyReady": len(self._recovery_entry) == KEY_HEX_LEN and not self._recovery_busy,
            "picker": self._recovery_picker.folder_view() if self._recovery_mode == "db" else {},
            "candidate": self._recovery_candidate.name if self._recovery_candidate else "",
            "canRestoreDb": self._recovery_candidate is not None and not self._recovery_busy,
        }

    # ----- BackupScreen slots -----

    @Slot()
    def backupBack(self) -> None:
        if self._screen != "backup" or self._backup_busy:
            return
        self._backup_mode = "main"
        self._backup_error = ""
        self._restore_candidate = None
        self._restore_info = None
        self._verify_entry = ""
        self._verify_result = ""
        self._verify_match = False
        self._emit()

    @Slot()
    def backupOpenFolder(self) -> None:
        if not self._elevated or self._screen != "backup" or not self.till.saves or self._backup_busy:
            return
        if self.till.backup_folder and Path(self.till.backup_folder).is_dir():
            self._backup_folder_picker.browse(Path(self.till.backup_folder))
        else:
            self._backup_folder_picker.refresh_entries()
        self._backup_mode = "folder"
        self._backup_error = ""
        self._backup_notice = ""
        self._emit()

    @Slot()
    def backupFolderUp(self) -> None:
        if self._screen == "backup" and self._backup_mode == "folder" and not self._backup_busy:
            self._backup_folder_picker.go_up()
            self._emit()

    @Slot(str)
    def backupFolderRoot(self, path: str) -> None:
        if self._screen == "backup" and self._backup_mode == "folder" and not self._backup_busy:
            self._backup_folder_picker.browse(Path(path))
            self._emit()

    @Slot(str)
    def backupFolderPick(self, path: str) -> None:
        if self._screen == "backup" and self._backup_mode == "folder" and not self._backup_busy:
            target = Path(path)
            if target.is_dir():
                self._backup_folder_picker.browse(target)
                self._emit()

    @Slot(int)
    def backupFolderTurn(self, delta: int) -> None:
        if self._screen == "backup" and self._backup_mode == "folder" and not self._backup_busy:
            self._backup_folder_picker.turn(delta)
            self._emit()

    @Slot()
    def backupChooseFolder(self) -> None:
        if not self._elevated or self._screen != "backup" or self._backup_mode != "folder" or self._backup_busy:
            return
        chosen = str(self._backup_folder_picker.folder)
        if self._save(lambda: self.till.set_backup_folder(chosen)):
            self._backup_mode = "main"
            self._backup_notice = f"Backup folder set to {chosen}."
            self._backup_error = ""
            self._emit()

    @Slot()
    def backupCycleInterval(self) -> None:
        if not self._elevated or self._screen != "backup" or not self.till.saves or self._backup_busy:
            return
        current = self.till.backup_interval_hours
        idx = REMINDER_INTERVALS.index(current) if current in REMINDER_INTERVALS else 1
        next_hours = REMINDER_INTERVALS[(idx + 1) % len(REMINDER_INTERVALS)]
        if self._save(lambda: self.till.set_backup_interval_hours(next_hours)):
            self._backup_error = ""
            self._emit()

    @Slot()
    def backupRunNow(self) -> None:
        if not self._elevated or self._screen != "backup" or not self.till.saves or self._backup_busy:
            return
        target_str = self.till.backup_folder or str(self._backup_folder_picker.folder)
        if not target_str:
            self._backup_error = "Choose a destination folder first."
            self._emit()
            return
        target = Path(target_str)
        if not self.till.backup_folder:
            self._save(lambda: self.till.set_backup_folder(str(target)))
        self._backup_busy = True
        self._backup_busy_text = "Creating and verifying encrypted backup..."
        self._backup_error = ""
        self._backup_notice = ""
        self._emit()

        def work() -> Path:
            return self.till.export_backup(target)

        def on_done(result: Any, error: Exception | None) -> None:
            self._backup_busy = False
            self._backup_busy_text = ""
            if error is not None:
                self._backup_error = f"Backup failed: {error}"
                self._emit()
                return
            try:
                self.till.record_backup()
            except SaveFailed as save_err:
                self._backup_error = f"Backup file written, but status was not saved: {save_err}"
                self._emit()
                return
            dest = result if isinstance(result, Path) else Path(str(result))
            self._backup_just_ran = True
            self._backup_notice = f"Verified encrypted backup saved: {dest.name}"
            self._backup_error = ""
            self._emit()

        self._run_off_thread(work, on_done)

    # ----- Restore flow -----

    @Slot()
    def backupOpenRestore(self) -> None:
        if not self._elevated or self._screen != "backup" or self._backup_busy:
            return
        if reason := self._restore_blocked_reason():
            self._backup_error = reason
            self._emit()
            return
        if self.till.backup_folder and Path(self.till.backup_folder).is_dir():
            self._backup_restore_picker.browse(Path(self.till.backup_folder))
        else:
            self._backup_restore_picker.refresh_entries()
        self._backup_mode = "restore"
        self._restore_candidate = None
        self._restore_info = None
        self._backup_error = ""
        self._backup_notice = ""
        self._emit()

    @Slot()
    def backupRestoreUp(self) -> None:
        if self._screen == "backup" and self._backup_mode == "restore" and not self._backup_busy:
            self._backup_restore_picker.go_up()
            self._restore_candidate = None
            self._restore_info = None
            self._backup_error = ""
            self._emit()

    @Slot(str)
    def backupRestoreRoot(self, path: str) -> None:
        if self._screen == "backup" and self._backup_mode == "restore" and not self._backup_busy:
            self._backup_restore_picker.browse(Path(path))
            self._restore_candidate = None
            self._restore_info = None
            self._backup_error = ""
            self._emit()

    @Slot(int)
    def backupRestoreTurn(self, delta: int) -> None:
        if self._screen == "backup" and self._backup_mode == "restore" and not self._backup_busy:
            self._backup_restore_picker.turn(delta)
            self._emit()

    @Slot(str)
    def backupRestorePick(self, path: str) -> None:
        if self._screen != "backup" or self._backup_mode != "restore" or self._backup_busy:
            return
        target = Path(path)
        if target.is_dir():
            self._backup_restore_picker.browse(target)
            self._restore_candidate = None
            self._restore_info = None
            self._backup_error = ""
            self._emit()
            return
        self._restore_candidate = target
        self._restore_info = None
        self._backup_busy = True
        self._backup_busy_text = f"Verifying {target.name}..."
        self._backup_error = ""
        self._backup_notice = ""
        self._emit()

        def work() -> BackupInfo:
            return self.till.verify_backup_file(target)

        def on_done(result: Any, error: Exception | None) -> None:
            self._backup_busy = False
            self._backup_busy_text = ""
            if error is not None:
                self._restore_info = None
                self._backup_error = str(error)
                self._emit()
                return
            self._restore_info = result
            self._backup_error = ""
            self._emit()

        self._run_off_thread(work, on_done)

    @Slot()
    def backupConfirmRestore(self) -> None:
        if not self._elevated or self._screen != "backup" or self._backup_mode != "restore" or self._backup_busy:
            return
        if reason := self._restore_blocked_reason():
            self._backup_error = reason
            self._emit()
            return
        candidate = self._restore_candidate
        if candidate is None or self._restore_info is None:
            self._backup_error = "Select a verified backup file first."
            self._emit()
            return

        def do_restore(verified: tuple[Attempt, str]) -> tuple[Attempt, str]:
            try:
                attempt, problem = self.till.restore_from(candidate, "", self.now(), verified=verified)
            except SaveFailed as err:
                self._backup_error = str(err)
                raise
            if attempt.person is not None:
                self._reload_after_restore()
                self._backup_mode = "main"
                self._restore_candidate = None
                self._restore_info = None
                self._backup_notice = f"Restored database from {candidate.name}."
                self._backup_error = ""
            return attempt, problem

        self._ask_admin(
            "backup",
            message=f"Restore {candidate.name} and replace the current ledger?",
            record=do_restore,
        )

    # ----- Verify recovery key flow -----

    @Slot()
    def backupOpenVerify(self) -> None:
        if not self._elevated or self._screen != "backup" or not self.till.saves or self._backup_busy:
            return
        self._backup_mode = "verify"
        self._verify_entry = ""
        self._verify_result = ""
        self._verify_match = False
        self._backup_error = ""
        self._backup_notice = ""
        self._emit()

    @Slot(str)
    def backupVerifyKey(self, char: str) -> None:
        upper = char.upper()
        if (
            self._screen == "backup"
            and self._backup_mode == "verify"
            and len(upper) == 1
            and upper in HEX_DIGITS
            and len(self._verify_entry) < KEY_HEX_LEN
        ):
            self._verify_entry += upper
            self._verify_result = ""
            self._verify_match = False
            self._emit()

    @Slot()
    def backupVerifyBack(self) -> None:
        if self._screen == "backup" and self._backup_mode == "verify" and self._verify_entry:
            self._verify_entry = self._verify_entry[:-1]
            self._verify_result = ""
            self._verify_match = False
            self._emit()

    @Slot()
    def backupVerifyClear(self) -> None:
        if self._screen == "backup" and self._backup_mode == "verify":
            self._verify_entry = ""
            self._verify_result = ""
            self._verify_match = False
            self._emit()

    @Slot()
    def backupVerifyCheck(self) -> None:
        if not self._elevated or self._screen != "backup" or self._backup_mode != "verify":
            return
        try:
            matched = self.till.verify_recovery_key(self._verify_entry)
        except ValueError as err:
            self._verify_match = False
            self._verify_result = str(err)
            self._emit()
            return
        self._verify_match = matched
        self._verify_result = (
            "Recovery key matches this till's active key."
            if matched
            else "That recovery key does not match this till's key."
        )
        self._emit()

    # ----- Startup RecoveryScreen slots -----

    @Slot(str)
    def recoverySetMode(self, mode: str) -> None:
        if self._screen == "recovery" and mode in ("key", "db") and not self._recovery_busy:
            self._recovery_mode = mode
            self._recovery_error = ""
            if mode == "db":
                self._recovery_picker.refresh_entries()
            self._emit()

    @Slot(str)
    def recoveryKey(self, char: str) -> None:
        upper = char.upper()
        if (
            self._screen == "recovery"
            and self._recovery_mode == "key"
            and not self._recovery_busy
            and len(upper) == 1
            and upper in HEX_DIGITS
            and len(self._recovery_entry) < KEY_HEX_LEN
        ):
            self._recovery_entry += upper
            self._recovery_error = ""
            self._emit()

    @Slot()
    def recoveryBack(self) -> None:
        if self._screen == "recovery" and self._recovery_mode == "key" and not self._recovery_busy:
            self._recovery_entry = self._recovery_entry[:-1]
            self._recovery_error = ""
            self._emit()

    @Slot()
    def recoveryClear(self) -> None:
        if self._screen == "recovery" and self._recovery_mode == "key" and not self._recovery_busy:
            self._recovery_entry = ""
            self._recovery_error = ""
            self._emit()

    @Slot()
    def recoverySubmitKey(self) -> None:
        if self._screen != "recovery" or self._recovery is None or self._recovery_busy:
            return
        if len(self._recovery_entry) != KEY_HEX_LEN:
            self._recovery_error = "Enter all 64 characters of the recovery key."
            self._emit()
            return
        folder = self._recovery.folder
        entered = self._recovery_entry
        self._recovery_busy = True
        self._recovery_busy_text = "Verifying recovery key and recreating till.key..."
        self._recovery_error = ""
        self._emit()

        def work() -> None:
            recover_key_file(folder, entered)

        def on_done(_result: Any, error: Exception | None) -> None:
            self._recovery_busy = False
            self._recovery_busy_text = ""
            if error is not None:
                if isinstance(error, WrongKey):
                    self._recovery_error = "That recovery key does not open till.db. Check the 64 characters."
                else:
                    self._recovery_error = str(error)
                self._emit()
                return
            self._open_recovered(folder)

        self._run_off_thread(work, on_done)

    @Slot()
    def recoveryUp(self) -> None:
        if self._screen == "recovery" and self._recovery_mode == "db" and not self._recovery_busy:
            self._recovery_picker.go_up()
            self._recovery_candidate = None
            self._recovery_error = ""
            self._emit()

    @Slot(str)
    def recoveryRoot(self, path: str) -> None:
        if self._screen == "recovery" and self._recovery_mode == "db" and not self._recovery_busy:
            self._recovery_picker.browse(Path(path))
            self._recovery_candidate = None
            self._recovery_error = ""
            self._emit()

    @Slot(int)
    def recoveryTurn(self, delta: int) -> None:
        if self._screen == "recovery" and self._recovery_mode == "db" and not self._recovery_busy:
            self._recovery_picker.turn(delta)
            self._emit()

    @Slot(str)
    def recoveryPick(self, path: str) -> None:
        if self._screen != "recovery" or self._recovery_mode != "db" or self._recovery_busy:
            return
        target = Path(path)
        if target.is_dir():
            self._recovery_picker.browse(target)
            self._recovery_candidate = None
            self._recovery_error = ""
            self._emit()
            return
        self._recovery_candidate = target
        self._recovery_error = ""
        self._emit()

    @Slot()
    def recoverySubmitDb(self) -> None:
        if self._screen != "recovery" or self._recovery is None or self._recovery_busy:
            return
        candidate = self._recovery_candidate
        if candidate is None:
            self._recovery_error = "Select a backup file first."
            self._emit()
            return
        folder = self._recovery.folder
        self._recovery_busy = True
        self._recovery_busy_text = f"Verifying and restoring {candidate.name}..."
        self._recovery_error = ""
        self._emit()

        def work() -> BackupInfo:
            return recover_database_file(folder, candidate)

        def on_done(_result: Any, error: Exception | None) -> None:
            self._recovery_busy = False
            self._recovery_busy_text = ""
            if error is not None:
                self._recovery_error = str(error)
                self._emit()
                return
            self._open_recovered(folder)

        self._run_off_thread(work, on_done)

    def _open_recovered(self, folder: Path) -> None:
        try:
            opened = open_trial(folder, demo.PRODUCTS, demo.TAX, demo.people())
        except Exception as err:  # noqa: BLE001
            self._recovery_error = f"Recovered file, but opening failed: {err}"
            self._emit()
            return
        self._adopt_recovered_till(opened)
