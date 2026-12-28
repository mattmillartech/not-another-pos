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
import secrets
import shutil
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import NoReturn

from sqlcipher3 import dbapi2 as sqlcipher  # type: ignore[import-untyped]

from ..data.database import MIGRATIONS, WrongKey, check_copy
from ..data.keys import key_from_recovery, read_key, restore_key, sync_folder
from ..data.lock import FolderLock
from ..data.permissions import (
    ADMINISTRATORS,
    _windows_account,
    try_to_restrict,
    windows_is_admin,
    windows_owner_sid,
)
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
    resumed: bool = False  # this finished an earlier restore, and read no other backup


Amounts = tuple[tuple[str, int], ...]
Figures = tuple[int, int, str, Amounts, Amounts, Amounts]


def _figures(path: Path, key: bytes) -> Figures:
    """What the checked copy holds, to set beside what the shop knows it took."""
    db = sqlcipher.connect(str(path), isolation_level=None)
    try:
        db.execute(f"PRAGMA key = \"x'{key.hex()}'\"")
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name = 'sale'").fetchone():
            raise RestoreError("That is not a till database.")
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


def _copy_private(source: Path, destination: Path) -> None:
    """Copy into a new file of this account's own, and have it on the disk."""
    os.close(os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    try:
        try_to_restrict(destination)
        with source.open("rb") as incoming, destination.open("r+b") as copy:
            shutil.copyfileobj(incoming, copy)
            copy.flush()
            os.fsync(copy.fileno())
    except BaseException:
        destination.unlink(missing_ok=True)  # half a database is nothing to keep
        raise


def _account() -> int | None:
    """Whom this runs as, where files are owned by an account's number. None on Windows."""
    geteuid = getattr(os, "geteuid", None)
    return None if geteuid is None else int(geteuid())


def _owner(path: Path) -> int:
    return path.stat().st_uid


def _refuse_owner(there: Path) -> NoReturn:
    raise RestoreError(
        f"{there} belongs to another account. Run the restore as the account that runs the till,"
        " or the till could not open what it writes."
    )


def _refuse_another_account(folder: Path) -> None:
    """Stop before making files the till could not open, as when the administrator runs the restore."""
    there = next(path for path in (folder, *folder.parents) if path.exists())
    account = _account()
    if account is not None:
        if _owner(there) != account and (there == folder or account == 0):
            _refuse_owner(there)
        return
    if os.name != "nt":
        return
    owner = windows_owner_sid(there)
    if owner is None:
        return
    current = _windows_account()
    is_admin = windows_is_admin()
    allowed = {current, ADMINISTRATORS} if is_admin else {current}
    if owner not in allowed and (there == folder or is_admin):
        _refuse_owner(there)


def restore(source: Path, folder: Path, recovery: Callable[[], str]) -> Restored:
    """Restore `source` into the till folder `folder`, which no till may have open.

    `recovery` asks for the recovery key, and is called only when the key file in `folder` is
    missing or does not open the backup. What was there is kept. Where an earlier restore had not
    finished, that one is finished and `source` is not read. Raises TillInUse, RestoreError or OSError
    with the till's files as they were, Unfinished, or Finished.
    """
    _refuse_another_account(folder)
    if not (folder / RESTORING).is_dir():
        _refuse_unfinished_backup(source)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not any(folder.iterdir()):
        try_to_restrict(folder)
    lock = FolderLock(folder)
    try:
        if (folder / RESTORING).is_dir():
            return _resume(folder)
        _refuse_unfinished_backup(source)
        return _restore_locked(source, folder, recovery)
    finally:
        lock.release()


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
        with suppress(ValueError):  # cut short or overwritten: the recovery key can still do it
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
    with (part / _NOTE).open("x", encoding="ascii") as note:
        note.write(f"replaced-{datetime.now():%Y%m%d-%H%M%S}-{secrets.token_hex(2)}")
        note.flush()
        os.fsync(note.fileno())
    sync_folder(part)
    return figures


def _finish(folder: Path) -> Path | None:
    """Put in place what till.restoring holds, from wherever an earlier try stopped.

    While a new file is still in there, the one of that name in the till's folder is the old one.
    Returns where the old files are, or None if there were none or an earlier try got past saying.
    """
    staged, note = folder / RESTORING, folder / RESTORING / _NOTE
    kept = folder / note.read_text(encoding="ascii") if note.exists() else None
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


def _go_forward(folder: Path) -> Path | None:
    """Finish a restore that is committed to. Whatever stops it, say which side of the end that was."""
    try:
        sync_folder(folder)  # the commit is on the disk before anything moves
        return _finish(folder)
    except BaseException as error:
        if (folder / RESTORING).is_dir():
            raise _unfinished(folder, error) from error
        raise _finished(folder, None, error) from error


def _unfinished(folder: Path, error: BaseException) -> Unfinished:
    return Unfinished(
        f"The restore is not finished: {str(error) or 'it was stopped'}. Run the restore again."
        f" Do not move or delete any files in {folder}."
    )


def _finished(folder: Path, kept: Path | None, error: BaseException) -> Finished:
    return Finished(
        f"The restore is finished, but it could not report what it put in place: {str(error) or 'it was stopped'}."
        f" Any files that were there are in {kept or f'a replaced- folder in {folder}'}. Keep them."
    )


def _resume(folder: Path) -> Restored:
    kept = _go_forward(folder)
    database = folder / DATABASE
    try:
        figures = _checked(database, database, read_key(folder / KEY))
    except BaseException as error:
        raise _finished(folder, kept, error) from error
    return Restored(*figures, kept, resumed=True)
