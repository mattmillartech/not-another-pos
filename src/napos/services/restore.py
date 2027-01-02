"""Put a backup back where a till keeps its database, having checked it first.

A restore only ever goes forward. Everything it will put in place is first made in till.restoring.part
beside the database, on the same disk, and checked there: a failure up to here leaves the till's own
files as they were. Renaming that folder to till.restoring commits to it. From then on a till refuses
to start, and `_finish` moves each old file into one folder of its own and renames the new one into its
place, the key first and the database last. It can be stopped anywhere and run again, and nothing is
put back or deleted. till.restoring is removed last.
"""

from __future__ import annotations

import os
import re
import secrets
import shutil
import stat
from collections.abc import Callable
from contextlib import closing, suppress
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from sqlcipher3 import dbapi2 as sqlcipher  # type: ignore[import-untyped]

from ..data.database import MIGRATIONS, WrongKey, _statements, check_copy, open_encrypted, transaction
from ..data.keys import (
    KeyBackend,
    KeyReplaceSyncError,
    _reject_multiply_linked_key,
    create_key,
    inspect_key_protection,
    key_from_recovery,
    read_key,
    recovery_text,
    replace_key_sealed,
    restore_key,
    sync_folder,
)
from ..data.lock import FolderLock
from ..data.permissions import owned_by_another_windows_user, try_to_restrict, windows_is_admin
from ..data.store import CHANGE
from ..domain.refunds import CASH as CASH_KEY
from .till import DATABASE, KEY, RESTORING

PREPARING = f"{RESTORING}.part"  # in the till's folder: nothing has been committed to while this is its name
_NOTE = "replaced"  # in there: the name of the folder that the old files are moved into
_LOGS = ("-wal", "-shm", "-journal")
_DISK_TROUBLE = (10, 13)  # SQLITE_IOERR and SQLITE_FULL, without the detail in the higher bits


class RestoreError(Exception):
    """Nothing was changed. The message says why."""


class Unfinished(Exception):
    """Committed to and not done: a till will not start until the restore is run again."""


class Finished(Exception):
    """The restore is done, and was stopped or failed before it could say what it put in place."""


@dataclass(frozen=True)
class Restored:
    sales: int
    total: int  # cents
    last_sale: str  # when, or empty without any
    tenders: tuple[tuple[str, int], ...]  # cents kept from sales by each way of paying, change taken off cash
    refunds: tuple[tuple[str, int], ...]  # cents given back by each way, as the day's totals count them
    invoices: tuple[tuple[str, int], ...]  # cents paid on invoices by each way, less payments undone
    kept: Path | None  # where the files that were there are now
    rotated: bool | None = False
    resumed: bool = False  # this finished an earlier restore, and read no other backup


Amounts = tuple[tuple[str, int], ...]
Figures = tuple[int, int, str, Amounts, Amounts, Amounts]


def check_backup_times(db: sqlcipher.Connection) -> None:
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='setting'").fetchone():
        return
    for (value,) in db.execute("SELECT value FROM setting WHERE name IN ('backup.last_good', 'backup.chosen_at')"):
        try:
            if value:
                datetime.fromtimestamp(float(value))
        except (ValueError, TypeError, OverflowError, OSError) as error:
            raise RestoreError("Invalid backup timestamp.") from error


def _figures(path: Path, key: bytes) -> Figures:
    """What the checked copy holds, to set beside what the shop knows it took."""
    db = open_encrypted(path, key, mode="ro")
    try:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name = 'sale'").fetchone():
            raise RestoreError("That is not a till database.")
        check_backup_times(db)
        sales, total, last = db.execute("SELECT count(*), coalesce(sum(total), 0), max(at) FROM sale").fetchone()
        # Change given for a voucher or certificate left the drawer: its method paid for that much more, and cash
        # kept that much less. A backup from before there was such a method has no column to say so.
        columns = {row[1] for row in db.execute("PRAGMA table_info(payment)")}
        change = CHANGE if "gives_change" in columns else "0"
        paid = (
            f"SELECT p.method, p.applied + {change} AS amount, 0 AS corrected FROM payment p"
            f" UNION ALL SELECT '{CASH_KEY}', -({change}), 0 FROM payment p WHERE {change} <> 0"
        )
        # A backup from before payments could be corrected has no table of corrections.
        if db.execute("SELECT 1 FROM sqlite_master WHERE name = 'payment_correction'").fetchone():
            paid += (
                " UNION ALL SELECT old_method, -old_amount, 1 FROM payment_correction"
                " UNION ALL SELECT new_method, new_amount, 1 FROM payment_correction"
            )
        # A way that corrections took everything from is left out; one nothing was corrected on stays at zero.
        tenders = db.execute(
            f"SELECT method, sum(amount) FROM ({paid}) GROUP BY method"
            " HAVING sum(amount) <> 0 OR max(corrected) = 0 ORDER BY method"
        ).fetchall()
        # Cash is what was handed over, after rounding, so its unrounded parts are left out of the rest.
        cash = db.execute("SELECT coalesce(sum(money_paid), 0) FROM refund").fetchone()[0]
        others = db.execute(
            "SELECT CASE WHEN held THEN method ELSE given_by END AS way, sum(amount) FROM refund_method"
            " WHERE held OR given_by <> ? GROUP BY way HAVING sum(amount) > 0 ORDER BY way",
            (CASH_KEY,),
        ).fetchall()
        refunds = ([(CASH_KEY, cash)] if cash else []) + others
        names = {}
        if db.execute("SELECT 1 FROM sqlite_master WHERE name = 'payment_method'").fetchone():
            names = dict(db.execute("SELECT key, name FROM payment_method").fetchall())

        def named(amounts: list[tuple[str, int]]) -> Amounts:
            return tuple((str(names.get(way, way)), int(amount)) for way, amount in amounts)

        invoices = []  # a till from before invoices could be paid later has no table of them
        if db.execute("SELECT 1 FROM sqlite_master WHERE name = 'invoice_payment'").fetchone():
            invoices = db.execute(
                "SELECT way, sum(paid) FROM invoice_payment GROUP BY way HAVING sum(paid) <> 0 ORDER BY way"
            ).fetchall()
        return (
            sales,
            total,
            last or "",
            named(tenders),
            named(refunds),
            named(invoices),
        )
    finally:
        db.close()


def _source_info(source: Path) -> os.stat_result:
    """Compare like-for-like metadata, including Windows volume and file identifiers."""
    info = source.lstat()
    if not stat.S_ISREG(info.st_mode) or source.is_junction():
        raise RestoreError("Source changed during verification. Try again.")
    if os.name == "nt":
        # Path and descriptor metadata may use different Windows APIs.
        # Always sample the identity and timestamps from an open handle.
        with source.open("rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or source.is_symlink() or source.is_junction():
                raise RestoreError("Source changed during verification. Try again.")
    return info


def _require_unchanged(source: Path, opened: os.stat_result) -> None:
    current = _source_info(source)
    if (
        not os.path.samestat(opened, current)
        or opened.st_size != current.st_size
        or opened.st_mtime_ns != current.st_mtime_ns
        or opened.st_ctime_ns != current.st_ctime_ns
    ):
        raise RestoreError("Source changed during verification. Try again.")


def _copy_private(source: Path, destination: Path) -> os.stat_result:
    """Copy into a new file of this account's own, and have it on the disk."""
    os.close(os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    try:
        try_to_restrict(destination)
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(os.open(source, flags), "rb") as incoming, destination.open("r+b") as copy:
            opened = os.fstat(incoming.fileno())
            if not stat.S_ISREG(opened.st_mode):
                raise RestoreError("Select a regular database file.")
            shutil.copyfileobj(incoming, copy)
            copy.flush()
            os.fsync(copy.fileno())
            _require_unchanged(source, opened)
            return opened
    except BaseException:
        destination.unlink(missing_ok=True)  # half a database is nothing to keep
        raise


def _account() -> int | None:
    """Whom this runs as, where files are owned by an account's number. None on Windows."""
    geteuid = getattr(os, "geteuid", None)
    return None if geteuid is None else int(geteuid())


def _owner(path: Path) -> int:
    return path.stat().st_uid


def _refuse_another_account(folder: Path) -> None:
    """Stop before making files the till could not open, as when the administrator runs the restore."""
    account = _account()
    there = next((path for path in (folder, *folder.parents) if path.exists()), None)
    if there is None:
        raise RestoreError(f"There is no drive for {folder}. Connect it, or choose another folder.")
    if account is None:  # Windows
        another = owned_by_another_windows_user(there) and (there == folder or windows_is_admin())
    else:
        another = _owner(there) != account and (there == folder or account == 0)
    if another:
        raise RestoreError(
            f"{there} belongs to another account. Run the restore as the account that runs the till,"
            " or the till could not open what it writes."
        )


def resume_pending(folder: Path) -> Restored:
    """Complete only an already committed switch, never start another."""
    _reject_working_path(folder / DATABASE)
    _refuse_another_account(folder)
    if not _pending_switch(folder):
        raise RestoreError("No pending operation. Check the till before making changes.")
    return _with_restore_lock(folder, None)


def _with_restore_lock(folder: Path, start: Callable[[], Restored] | None) -> Restored:
    lock = FolderLock(folder)
    try:
        if _pending_switch(folder):
            result = _resume(folder)
        elif start is not None:
            result = start()
        else:
            raise RestoreError("No pending operation. Check the till before making changes.")
    except BaseException as error:
        try:
            lock.release()
        except (OSError, RuntimeError, KeyboardInterrupt) as cleanup:
            error.add_note(f"Could not release the till lock: {cleanup}")
        raise
    try:
        lock.release()
    except BaseException as error:
        if result.rotated is not False:
            raise Finished(
                "Pending maintenance completed. Keep both recovery keys and check the till before trading. "
                "Close the maintenance tool before reopening the till."
            ) from error
        raise _finished(folder, result.kept, error) from error
    return result


def restore(source: Path, folder: Path, recovery: Callable[[], str]) -> Restored:
    """Restore `source` into the till folder `folder`, which no till may have open.

    `recovery` asks for the recovery key, and is called only when the key file in `folder` is
    missing or does not open the backup. What was there is kept. Where an earlier restore had not
    finished, that one is finished and `source` is not read. Raises TillInUse, RestoreError or OSError
    with the till's files as they were, Unfinished, or Finished.
    """
    _reject_working_path(folder / DATABASE)
    _refuse_another_account(folder)
    if not (folder / RESTORING).is_dir():
        _refuse_unfinished_backup(source)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not any(folder.iterdir()):
        try_to_restrict(folder)

    def start() -> Restored:
        _refuse_unfinished_backup(source)
        return _restore_locked(source, folder, recovery)

    return _with_restore_lock(folder, start)


def _refuse_unfinished_backup(source: Path) -> None:
    if not source.is_file():
        raise RestoreError(f"{source} is not a file.")
    log = source.with_name(f"{source.name}-wal")
    if log.is_file() and log.stat().st_size:
        raise RestoreError(f"{source} has a log beside it, so it is not a finished backup. Choose a finished backup.")


def _checked(source: Path, staged: Path, key: bytes) -> Figures:
    version, _ = check_copy(staged, key)
    if not 1 <= version <= len(MIGRATIONS):
        newer = "was made by a newer version of the till" if version else "is empty"
        raise RestoreError(f"{source} {newer}.")
    return _figures(staged, key)


def _from_recovery(text: str) -> bytes:
    try:
        return key_from_recovery(text)
    except ValueError as error:
        raise RestoreError(f"That is not a recovery key: {error}") from error


def has_till_schema(staged: Path, key: bytes, version: int) -> bool:
    """Compare the declared version to the original migrations without upgrading the backup."""
    if not 1 <= version <= len(MIGRATIONS):
        return False
    schema = """SELECT type, name, sql FROM sqlite_master
                WHERE type IN ('table','trigger','index','view') AND name NOT GLOB 'sqlite_*'"""
    with closing(open_encrypted(":memory:", key)) as reference:
        for script in MIGRATIONS[:version]:
            with transaction(reference):
                for statement in _statements(script):
                    reference.execute(statement)
        required = set(reference.execute(schema))
    with closing(open_encrypted(staged, key, mode="ro")) as candidate:
        return required == set(candidate.execute(schema))


def _reject_working_path(source: Path) -> None:
    working_dirs = {PREPARING.casefold(), RESTORING.casefold()}
    if any(parent.name.casefold() in working_dirs for parent in source.resolve().parents):
        raise RestoreError("Choose a finished backup outside the restore working directories.")


def _require_standalone(source: Path, *, rotating: bool = False) -> None:
    _reject_working_path(source)
    if (
        not rotating
        and source.name.casefold() == DATABASE.casefold()
        and any((source.parent / marker).exists() for marker in (KEY, "till.lock"))
    ):
        raise RestoreError("Choose an independent backup outside the working till.")
    if re.search(r"\.partial-[0-9a-f]{8}(?:-journal|-wal|-shm)?$", source.name, re.IGNORECASE):
        raise RestoreError("Choose a finished backup, not a temporary copy.")
    _refuse_unfinished_backup(source)
    if source.is_symlink() or source.with_name(source.name + "-journal").exists():
        raise RestoreError("Select a standalone backup file.")


def verify_backup(source: Path, recovery: Callable[[], str]) -> int:
    """Check the supplied recovery key against an isolated copy. Return the sale count."""
    _require_standalone(source)
    key = _from_recovery(recovery())
    _require_standalone(source)
    with TemporaryDirectory() as work:
        staged = Path(work) / DATABASE
        opened = _copy_private(source, staged)
        _require_standalone(source)
        try:
            version, sales = check_copy(staged, key)
            if not has_till_schema(staged, key, version):
                raise RestoreError("Incomplete or unsupported till schema.")
            _figures(staged, key)
            _require_standalone(source)
            _require_unchanged(source, opened)
            return sales
        except (WrongKey, RuntimeError, sqlcipher.DatabaseError) as error:
            raise RestoreError("Check the recovery key and backup integrity.") from error


def _restore_locked(source: Path, folder: Path, recovery: Callable[[], str]) -> Restored:
    database, part = folder / DATABASE, folder / PREPARING
    if database.exists() and source.samefile(database):
        raise RestoreError(f"{source} is the till's own database, not a backup of it.")
    if source.resolve().parent == part.resolve():
        raise RestoreError(f"{source} is one of a restore's own working files, not a backup.")
    if part.exists():  # an earlier one stopped before it committed to anything
        shutil.rmtree(part)
    try:
        figures = _prepare(source, folder, recovery)
        part.rename(folder / RESTORING)
    except BaseException as error:
        if (folder / RESTORING).is_dir():
            raise _unfinished(folder, error) from error
        shutil.rmtree(part, ignore_errors=True)  # the next restore removes what will not go now
        raise
    return Restored(*figures, _go_forward(folder))


def _prepare(source: Path, folder: Path, recovery: Callable[[], str]) -> Figures:
    """Make and check everything the restore will put in place, changing nothing else."""
    part, key_file = folder / PREPARING, folder / KEY
    staged = part / DATABASE
    part.mkdir(mode=0o700)
    try_to_restrict(part)
    key: bytes | None = None
    if key_file.exists():
        with suppress(OSError, ValueError):  # unreadable, bad link, or cut short: the recovery key can still do it
            key = read_key(key_file)
    _copy_private(source, staged)
    text = ""  # set only when the key has to come from it
    try:
        figures = None
        if key is not None:
            with suppress(WrongKey):  # as on a new computer, which made a key of its own
                figures = _checked(source, staged, key)
        if figures is None:
            text = recovery()
            figures = _checked(source, staged, _from_recovery(text))
    except (WrongKey, RuntimeError, sqlcipher.DatabaseError) as error:
        if getattr(error, "sqlite_errorcode", 0) & 0xFF in _DISK_TROUBLE:
            raise RestoreError(
                f"{source} could not be checked: {error}. Nothing says the backup is bad. Check the disk and"
                " its free space, then try again."
            ) from error
        raise RestoreError(
            f"{source} cannot be restored: it is damaged, or {'that key' if text else 'the key file'}"
            f" does not open it. ({error})"
        ) from error
    for suffix in _LOGS:  # whatever the check left: only the database and the key are to be put in place
        (part / f"{DATABASE}{suffix}").unlink(missing_ok=True)
    if text:
        restore_key(part / KEY, text)
    _seal(part)
    return figures


def _seal(part: Path, *, rotation: bool = False) -> None:
    with (part / _NOTE).open("x", encoding="ascii") as note:
        prefix = "replaced-rotation" if rotation else "replaced"
        note.write(f"{prefix}-{datetime.now():%Y%m%d-%H%M%S}-{secrets.token_hex(2)}")
        note.flush()
        os.fsync(note.fileno())
    sync_folder(part)


def _pending_switch(folder: Path) -> bool:
    """Inspect the marker only while holding the till lock."""
    marker = folder / RESTORING
    if marker.is_symlink() or marker.is_junction() or (marker.exists() and not marker.is_dir()):
        raise RestoreError("Invalid pending switch marker. Keep the till closed and investigate before restoring.")
    return marker.is_dir()


def rotate_key(folder: Path, confirm: Callable[[str], str]) -> Path | None:
    """Rotate a closed till by re-encrypting only a verified private copy."""
    _reject_working_path(folder / DATABASE)
    _refuse_another_account(folder)
    if not folder.is_dir() or folder.is_symlink() or folder.is_junction():
        raise RestoreError("Choose the existing till folder.")

    files = (folder / DATABASE, folder / KEY)
    if not (folder / RESTORING).exists() and not all(path.is_file() for path in files):
        raise RestoreError("Choose an existing till with a database and key.")
    committed = False
    kept: Path | None = None
    lock = FolderLock(folder)
    try:
        if _pending_switch(folder):
            raise Unfinished("Run napos --resume DIR. Keep all staged files in place.")
        if any(path.is_symlink() or not path.is_file() for path in files):
            raise RestoreError("Choose an existing till with a database and key.")
        source = folder / DATABASE
        _refuse_unfinished_backup(source)
        if source.is_symlink() or source.with_name(source.name + "-journal").exists():
            raise RestoreError("Close the till cleanly first.")
        old_protection = inspect_key_protection(folder / KEY)
        old = read_key(folder / KEY, repair_permissions=False)
        part = folder / PREPARING
        if part.is_symlink() or part.is_junction():
            raise RestoreError("The staging directory must be local.")
        if part.exists():
            # Only reclaim a previous staging area once we know this is a real till.
            with TemporaryDirectory() as work:
                candidate = Path(work) / DATABASE
                _copy_private(source, candidate)
                version, _ = check_copy(candidate, old)
                if not has_till_schema(candidate, old, version):
                    raise RestoreError("Incomplete or inconsistent till schema.")
            allowed = {DATABASE, KEY, _NOTE, DATABASE + "-wal", DATABASE + "-shm", DATABASE + "-journal"}
            entries = list(part.iterdir())
            if any(
                entry.name not in allowed or entry.is_symlink() or entry.is_junction() or not entry.is_file()
                for entry in entries
            ):
                raise RestoreError("Unexpected files in the staging directory.")
            for entry in entries:
                entry.unlink()
            part.rmdir()
        part.mkdir(mode=0o700)
        try:
            try_to_restrict(part)
            staged = part / DATABASE
            opened = _copy_private(source, staged)
            version, _ = check_copy(staged, old)
            if version != len(MIGRATIONS):
                raise RestoreError("Upgrade the till schema before rotating its recovery key.")
            if not has_till_schema(staged, old, version):
                raise RestoreError("Incomplete or inconsistent till schema.")
            expected = _figures(staged, old)
            new = create_key(part / KEY, require_sealed=old_protection in ("dpapi", "systemd-creds"))
            before_confirm = _source_info(staged)
            if not secrets.compare_digest(_from_recovery(confirm(recovery_text(new))), new):
                raise RestoreError("The new recovery key was not confirmed.")
            _require_unchanged(staged, before_confirm)
            _refuse_unfinished_backup(staged)
            journal = staged.with_name(staged.name + "-journal")
            if journal.exists() or journal.is_symlink() or journal.is_junction():
                raise RestoreError("A rollback journal appeared during confirmation.")
            db = open_encrypted(staged, old, mode="rw")
            try:
                if db.execute("PRAGMA journal_mode = DELETE").fetchone()[0] != "delete":
                    raise RestoreError("Could not prepare the staged database.")
                with transaction(db):
                    db.execute(
                        "UPDATE setting SET value = '' WHERE name IN ("
                        "'backup.last_good', 'backup.folder', 'backup.chosen_at', 'backup.till')"
                    )
                db.execute(f"""PRAGMA rekey = "x'{new.hex()}'" """)
            finally:
                db.close()
            if _checked(source, staged, new) != expected:
                raise RestoreError("The verified totals changed.")
            with suppress(WrongKey):
                check_copy(staged, old)
                raise RestoreError("The old key still opens the copy.")
            with staged.open("r+b") as handle:
                os.fsync(handle.fileno())
            entries = list(part.iterdir())
            if {entry.name for entry in entries} != {DATABASE, KEY} or any(
                not stat.S_ISREG(entry.lstat().st_mode) or entry.is_junction() for entry in entries
            ):
                raise RestoreError("Unexpected files in the staging directory.")
            if not secrets.compare_digest(read_key(part / KEY, repair_permissions=False), new):
                raise RestoreError("The staged recovery key changed.")
            _seal(part, rotation=True)
            _require_standalone(source, rotating=True)
            if not secrets.compare_digest(read_key(folder / KEY, repair_permissions=False), old):
                raise RestoreError("The till key changed during verification.")
            _require_unchanged(source, opened)
            part.rename(folder / RESTORING)
            try:
                kept = _go_forward(folder, rotation=True)
            except Finished:
                committed = True
                raise
            committed = True
            return kept
        except (Unfinished, Finished):
            raise
        except BaseException as error:
            if (folder / RESTORING).is_dir():
                raise _unfinished(folder, error) from error
            raise
        finally:
            if not committed and part.is_dir() and not part.is_symlink() and not part.is_junction():
                with suppress(OSError):
                    for name in (KEY, DATABASE, _NOTE, *(DATABASE + suffix for suffix in _LOGS), DATABASE + "-journal"):
                        path = part / name
                        if path.is_file() and not path.is_symlink():
                            path.unlink()
                    part.rmdir()  # leave any unexpected entries intact
    finally:
        try:
            lock.release()
        except BaseException as error:
            if committed:
                raise Finished(
                    f"Key changed. Keep the new recovery key and secure the previous files in {kept or folder}. "
                    "Close the maintenance tool before reopening the till."
                ) from error
            if (folder / RESTORING).is_dir():
                raise _unfinished(folder, error) from error
            raise


def _previous_folder(folder: Path) -> Path | None:
    staged = folder / RESTORING
    note = staged / _NOTE
    if note.is_symlink() or (note.exists() and not note.is_file()):
        raise OSError("Invalid maintenance note.")
    try:
        name = note.read_text(encoding="ascii")
    except FileNotFoundError:
        if any(staged.iterdir()):
            raise OSError("Missing maintenance note.") from None
        return None
    if not re.fullmatch(r"replaced-(?:rotation-)?[0-9]{8}-[0-9]{6}-[a-f0-9]{4}", name):
        raise OSError("Invalid maintenance note.")
    previous = folder / name
    if previous.is_symlink() or previous.is_junction() or (previous.exists() and not previous.is_dir()):
        raise OSError("Unexpected previous folder.")
    return previous


def _finish(folder: Path) -> Path | None:
    """Put in place what till.restoring holds, from wherever an earlier try stopped.

    While a new file is still in there, the one of that name in the till's folder is the old one.
    Returns where the old files are, or None if there were none or an earlier try got past saying.
    """
    staged, note = folder / RESTORING, folder / RESTORING / _NOTE
    kept = _previous_folder(folder)
    for name, old in ((KEY, (KEY,)), (DATABASE, (DATABASE, *(f"{DATABASE}{suffix}" for suffix in _LOGS)))):
        if not (staged / name).exists():
            continue
        if kept is None:
            raise OSError(f"{note} is missing")
        for each in old:
            path = folder / each
            if not (path.exists() or path.is_symlink()):
                continue
            kept.mkdir(mode=0o700, exist_ok=True)
            path.rename(kept / each)
        if kept.is_dir():
            sync_folder(kept)
        sync_folder(folder)  # the old ones are gone from here before the new one arrives
        (staged / name).rename(folder / name)
        sync_folder(folder)
    note.unlink(missing_ok=True)
    staged.rmdir()  # last, and not synced: should it come back after a power cut, it is only removed again
    return kept if kept is not None and kept.is_dir() else None


def _go_forward(folder: Path, *, rotation: bool | None = False) -> Path | None:
    """Finish a restore that is committed to. Whatever stops it, say which side of the end that was."""
    try:
        sync_folder(folder)  # the commit is on the disk before anything moves
        return _finish(folder)
    except BaseException as error:
        if (folder / RESTORING).is_dir():
            raise _unfinished(folder, error) from error
        if rotation is not False:
            status = "Key changed. Keep the new recovery key." if rotation else "Keep both recovery keys."
            raise Finished(
                f"Maintenance completed. {status} Secure previous files in the replaced- folder in {folder}."
            ) from error
        raise _finished(folder, None, error) from error


def _unfinished(folder: Path, error: BaseException) -> Unfinished:
    return Unfinished(
        f"The restore is not finished: {str(error) or 'it was stopped'}. Run napos --resume DIR."
        f" Do not move or delete any files in {folder}."
    )


def _finished(folder: Path, kept: Path | None, error: BaseException) -> Finished:
    return Finished(
        f"The restore is finished, but it could not report what it put in place: {str(error) or 'it was stopped'}."
        f" Any files that were there are in {kept or f'a replaced- folder in {folder}'}. Keep them."
    )


def _resume(folder: Path) -> Restored:
    try:
        previous = _previous_folder(folder)
    except (OSError, UnicodeError) as error:
        raise _unfinished(folder, error) from error
    rotated = previous.name.startswith("replaced-rotation-") if previous else None
    if rotated and previous is not None:
        staged = folder / RESTORING
        try:
            for entry in staged.iterdir():
                if entry.name not in {KEY, DATABASE, _NOTE} or not stat.S_ISREG(entry.lstat().st_mode):
                    raise RestoreError("Unexpected files in the pending rotation.")
            key_path = staged / KEY
            db_path = staged / DATABASE
            if key_path.is_symlink() or db_path.is_symlink():
                raise RestoreError("Unexpected rotation link.")
            if not key_path.exists():
                if not (previous / KEY).is_file() or (previous / KEY).is_symlink():
                    raise RestoreError("Cannot confirm the new key was installed.")
                key_path = folder / KEY
            if not db_path.exists():
                if key_path.parent == staged:
                    raise RestoreError("Missing staged database.")
                db_path = folder / DATABASE
            if key_path.is_symlink() or db_path.is_symlink():
                raise RestoreError("Unexpected installed link.")
            for suffix in ("-wal", "-shm", "-journal"):
                sidecar = db_path.with_name(db_path.name + suffix)
                if sidecar.exists() or sidecar.is_symlink():
                    raise RestoreError("Unexpected pending rotation journal.")
            candidate = read_key(key_path, repair_permissions=False)
            version, _ = check_copy(db_path, candidate)
            if not has_till_schema(db_path, candidate, version):
                raise RestoreError("Incomplete or inconsistent pending rotation schema.")
            _figures(db_path, candidate)
        except BaseException as error:
            raise _unfinished(folder, error) from error
    kept = _go_forward(folder, rotation=rotated)
    database = folder / DATABASE
    try:
        figures = _checked(database, database, read_key(folder / KEY))
    except BaseException as error:
        if rotated is not False:
            status = "Key changed. Keep the new recovery key." if rotated else "Keep both recovery keys."
            raise Finished(
                f"Maintenance completed but verification failed. {status} "
                f"Secure previous files in {kept or folder} and check the till before trading."
            ) from error
        raise _finished(folder, kept, error) from error
    return Restored(*figures, kept, resumed=True, rotated=rotated)


def seal_till_key(folder: Path) -> KeyBackend:
    """Upgrade a closed till's `till.key` to the host's native sealed envelope atomically."""
    _reject_working_path(folder / DATABASE)
    _refuse_another_account(folder)
    if not folder.is_dir() or folder.is_symlink() or folder.is_junction():
        raise RestoreError("Choose the existing till folder.")
    files = (folder / DATABASE, folder / KEY)
    if not (folder / RESTORING).exists() and not all(path.is_file() for path in files):
        raise RestoreError("Choose an existing till with a database and key.")
    committed_backend: KeyBackend | None = None
    sync_error: KeyReplaceSyncError | None = None
    result: KeyBackend | None = None
    lock = FolderLock(folder)
    try:
        if _pending_switch(folder):
            raise Unfinished("Run napos --resume DIR. Keep all staged files in place.")
        if any(path.is_symlink() or not path.is_file() for path in files):
            raise RestoreError("Choose an existing till with a database and key.")
        source = folder / DATABASE
        _refuse_unfinished_backup(source)
        for suffix in ("-wal", "-journal"):
            sidecar = folder / (DATABASE + suffix)
            if sidecar.is_symlink() or (sidecar.exists() and sidecar.stat().st_size):
                raise RestoreError("Close the till cleanly first.")
        key_file = folder / KEY
        _reject_multiply_linked_key(key_file)
        protection = inspect_key_protection(key_file)
        key = read_key(key_file, repair_permissions=False)
        with TemporaryDirectory() as work:
            staged = Path(work) / DATABASE
            _copy_private(source, staged)
            try:
                version, _ = check_copy(staged, key)
            except (WrongKey, RuntimeError, sqlcipher.DatabaseError) as error:
                raise RestoreError("The current till.key does not open till.db.") from error
            if not has_till_schema(staged, key, version):
                raise RestoreError("Incomplete or inconsistent till schema.")
        if protection in ("dpapi", "systemd-creds"):
            result = protection
        else:
            try:
                committed_backend = replace_key_sealed(key_file, key)
                result = committed_backend
            except KeyReplaceSyncError as error:
                committed_backend = error.backend
                sync_error = error
    except BaseException as error:
        try:
            lock.release()
        except (OSError, RuntimeError, KeyboardInterrupt) as cleanup:
            error.add_note(f"Could not release the till lock: {cleanup}")
        raise
    try:
        lock.release()
    except BaseException as error:
        if committed_backend is not None:
            if sync_error is not None:
                raise Finished(
                    f"Key sealed with {committed_backend}, but syncing the till folder and releasing the till lock "
                    "failed. Check the disk, close the maintenance tool, and run napos --health DIR before reopening "
                    "the till."
                ) from error
            raise Finished(
                f"Key sealed with {committed_backend}, but releasing the till lock failed. "
                "Close the maintenance tool and run napos --health DIR before reopening the till."
            ) from error
        raise
    if sync_error is not None:
        raise Finished(
            f"Key sealed with {committed_backend}, but syncing the till folder failed. "
            "Check the disk and run napos --health DIR before reopening the till."
        ) from sync_error
    assert result is not None
    return result
