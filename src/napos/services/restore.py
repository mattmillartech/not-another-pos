"""Put a backup back where a till keeps its database, having checked it first.

The order matters. The backup is copied beside the till and that copy is checked, so what is put in
place is what was read. Then the old database and its logs are moved aside together, the database
first: from then on a till that starts finds no database and refuses, so no stop part way can pair
a database with another one's log, or open one that lacks the sales still in its own.

A key is never taken away, only put in place from a staged file, and a folder never has neither a
key nor a database, which would start a new ledger. So where a folder has a database and no key,
the database stays, copied aside, until the backup takes its name in one rename, and the key is
put there after that. A database without its key does not open, so a stop between the two is safe.
Its logs are moved before the rename, so a marker is there meanwhile, which a till refuses to start on.
"""

from __future__ import annotations

import filecmp
import logging
import os
import re
import secrets
import shutil
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from sqlcipher3 import dbapi2 as sqlcipher  # type: ignore[import-untyped]

from ..data.database import MIGRATIONS, WrongKey, check_copy
from ..data.keys import key_from_recovery, read_key, restore_key, sync_folder, write_key
from ..data.lock import FolderLock
from ..data.permissions import try_to_restrict
from ..domain.refunds import CASH as CASH_KEY
from .till import DATABASE, KEY, RESTORING

# The database first; see above.
_SET = ("", "-wal", "-shm", "-journal")
_DISK_TROUBLE = (10, 13)  # SQLITE_IOERR and SQLITE_FULL, without the detail in the higher bits
# The names a restore gives its own files, with eight random hex digits. No other file is its to remove.
_STAGED = re.compile(rf"({re.escape(DATABASE)}|{re.escape(KEY)})\.restore-[0-9a-f]{{8}}({'|'.join(_SET)})")


class RestoreError(Exception):
    """Nothing was changed. The message says why."""


class PutBackFailed(RestoreError):
    """It failed part way, and earlier files are still where they were moved to."""


@dataclass(frozen=True)
class Restored:
    sales: int
    total: int  # cents
    last_sale: str  # when, or empty without any
    tenders: tuple[tuple[str, int], ...]  # cents applied to sales by each way of paying
    refunds: tuple[tuple[str, int], ...]  # cents given back by each way, as the day's totals count them
    invoices: tuple[tuple[str, int], ...]  # cents paid on invoices by each way, less payments undone
    kept: Path | None  # where the files that were there are now
    unconfirmed: str = ""  # why the disk did not confirm the backup is in place, if it did not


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
        tenders = db.execute("SELECT method, sum(applied) FROM payment GROUP BY method ORDER BY method").fetchall()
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


def _mark(folder: Path) -> Path | None:
    """Have the marker on the disk. Returns it, or None where an earlier restore left one."""
    marker = folder / RESTORING
    if marker.exists():
        return None
    marker.touch(mode=0o600)
    try:
        sync_folder(folder)
    except BaseException:
        marker.unlink()
        raise
    return marker


def _move_aside(
    folder: Path, old_key: bytes | None, keep_database: bool, marker: Path | None
) -> tuple[Path | None, list[Path]]:
    """Move the database and its logs into a folder of their own, all or none.

    A key that is about to be replaced is copied there too, and with `keep_database` the database is
    copied and stays where it is. Returns that folder, or None if there was nothing to keep, and
    where the files that moved were.
    """
    present = [path for suffix in _SET if (path := folder / f"{DATABASE}{suffix}").exists()]
    if not present and old_key is None:
        return None, []
    kept = folder / f"replaced-{datetime.now():%Y%m%d-%H%M%S}-{secrets.token_hex(2)}"
    try:
        kept.mkdir(mode=0o700)
    except OSError:
        if marker is not None:
            marker.unlink()  # nothing has moved
        raise
    moved: list[Path] = []
    try:
        for path in present:
            if keep_database and path.name == DATABASE:
                _copy_private(path, kept / path.name)
            else:
                path.rename(kept / path.name)
                moved.append(path)
        if old_key is not None:
            write_key(kept / KEY, old_key)
        sync_folder(kept)
        sync_folder(folder)
    except BaseException:
        _put_back(folder, kept, moved, marker)
        raise
    return kept, moved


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


def _put_back(folder: Path, kept: Path, moved: list[Path], marker: Path | None) -> None:
    try:
        if (kept / KEY).exists():  # first, so the database never comes back without its key
            (kept / KEY).replace(folder / KEY)
        for path in reversed(moved):  # the database last
            (kept / path.name).rename(path)
        copied, database = kept / DATABASE, folder / DATABASE
        if copied.exists() and database.exists() and filecmp.cmp(copied, database, shallow=False):
            copied.unlink()  # only a copy of what is still there
        if not any(kept.iterdir()):
            kept.rmdir()
        if marker is not None:
            marker.unlink()  # all is as it was
    except OSError as error:
        raise PutBackFailed(
            f"The restore failed, and the earlier files could not be put back: {error}. They are in {kept}."
            f" Do not delete them. Run the restore again, or move them back into {folder} before opening the till,"
            f" and then remove {RESTORING} there if it is."
        ) from error


def _remove_stale(folder: Path, source: Path) -> None:
    """Remove what a restore that was cut off left behind. Only under the folder lock."""
    for path in folder.iterdir():
        if _STAGED.fullmatch(path.name) and not path.samefile(source):
            path.unlink()


def _account() -> int | None:
    """Whom this runs as, where files are owned by an account's number. None on Windows."""
    geteuid = getattr(os, "geteuid", None)
    return None if geteuid is None else int(geteuid())


def _owner(path: Path) -> int:
    return path.stat().st_uid


def _refuse_another_account(folder: Path) -> None:
    """Stop before making files the till could not open, as when the administrator runs the restore."""
    account = _account()
    if account is None:
        return
    there = next(path for path in (folder, *folder.parents) if path.exists())
    if _owner(there) != account and (there == folder or account == 0):
        raise RestoreError(
            f"{there} belongs to another account. Run the restore as the account that runs the till,"
            " or the till could not open what it writes."
        )


def restore(source: Path, folder: Path, recovery: Callable[[], str]) -> Restored:
    """Restore `source` into the till folder `folder`, which no till may have open.

    `recovery` asks for the recovery key, and is called only when the key file in `folder` is
    missing or does not open the backup. Raises TillInUse, RestoreError, or OSError. What was
    there is kept.
    """
    if not source.is_file():
        raise RestoreError(f"{source} is not a file.")
    log = source.with_name(f"{source.name}-wal")
    if log.is_file() and log.stat().st_size:
        raise RestoreError(f"{source} has a log beside it, so it is not a finished backup. Choose a finished backup.")
    _refuse_another_account(folder)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not any(folder.iterdir()):
        try_to_restrict(folder)
    lock = FolderLock(folder)
    try:
        return _restore_locked(source, folder, recovery)
    finally:
        lock.release()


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
    database, key_file = folder / DATABASE, folder / KEY
    _remove_stale(folder, source)
    if database.exists() and source.samefile(database):
        raise RestoreError(f"{source} is the till's own database, not a backup of it.")
    there = key_file.exists()
    key: bytes | None = None
    if there:
        with suppress(ValueError):  # cut short or overwritten: the recovery key can still do it
            key = read_key(key_file)

    token = secrets.token_hex(4)
    staged, new_key = folder / f"{DATABASE}.restore-{token}", folder / f"{KEY}.restore-{token}"
    try:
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
        old_key = key_file.read_bytes() if text and there else None
        keyless = bool(text) and not there  # see above: the database stays until the backup replaces it
        if keyless and key_file.is_symlink():
            raise RestoreError(f"{key_file} is a link to a file that is not there. Remove it or restore the file.")
        if text:
            restore_key(new_key, text)
        marker = _mark(folder) if keyless and database.exists() else None
        kept, moved = _move_aside(folder, old_key, keyless, marker)
        try:
            if old_key is not None:
                new_key.replace(key_file)
            (staged.replace if keyless else staged.rename)(database)
        except BaseException:
            if kept is not None:
                _put_back(folder, kept, moved, marker)
            raise
        unconfirmed = ""
        try:  # it is in place all the same from here, and must be said to be
            sync_folder(folder)  # before the marker goes
            (folder / RESTORING).unlink(missing_ok=True)
            if keyless:
                try:
                    new_key.rename(key_file)
                except OSError as error:
                    raise OSError(f"{KEY} could not be written ({error}). Run the restore again") from error
            sync_folder(folder)
        except OSError as error:
            unconfirmed = str(error)
    finally:
        for path in (*(staged.with_name(f"{staged.name}{suffix}") for suffix in _SET), new_key):
            try:
                path.unlink(missing_ok=True)
            except OSError as error:  # the next restore removes it
                logging.getLogger(__name__).warning("%s could not be removed: %s", path, error)
    return Restored(*figures, kept, unconfirmed)
