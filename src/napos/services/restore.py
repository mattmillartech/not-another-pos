"""Put a backup back where a till keeps its database, having checked it first.

The order matters. The backup is copied beside the till and that copy is checked, so what is put in
place is what was read. Then the old database and its logs are moved aside together, the database
first: from then on a till that starts finds no database and refuses, so no stop part way can pair
a database with another one's log, or open one that lacks the sales still in its own. A key is
only ever replaced in place, never taken away: a folder with neither file starts a new ledger.
"""

from __future__ import annotations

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
from .till import DATABASE, KEY

# The database first; see above.
_SET = ("", "-wal", "-shm", "-journal")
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
        invoices = []  # a till from before invoices could be paid later has no table of them
        if db.execute("SELECT 1 FROM sqlite_master WHERE name = 'invoice_payment'").fetchone():
            invoices = db.execute(
                "SELECT way, sum(paid) FROM invoice_payment GROUP BY way HAVING sum(paid) <> 0 ORDER BY way"
            ).fetchall()
        return (
            sales,
            total,
            last or "",
            tuple((str(method), int(applied)) for method, applied in tenders),
            tuple((str(way), int(amount)) for way, amount in refunds),
            tuple((str(way), int(amount)) for way, amount in invoices),
        )
    finally:
        db.close()


def _move_aside(folder: Path, old_key: bytes | None) -> tuple[Path | None, list[Path]]:
    """Move the database and its logs into a folder of their own, all or none.

    A key that is about to be replaced is copied there too. Returns that folder, or None if there
    was nothing to keep, and where the files were.
    """
    present = [path for suffix in _SET if (path := folder / f"{DATABASE}{suffix}").exists()]
    if not present and old_key is None:
        return None, []
    kept = folder / f"replaced-{datetime.now():%Y%m%d-%H%M%S}-{secrets.token_hex(2)}"
    kept.mkdir(mode=0o700)
    moved: list[Path] = []
    try:
        for path in present:
            path.rename(kept / path.name)
            moved.append(path)
        if old_key is not None:
            write_key(kept / KEY, old_key)
        sync_folder(kept)
        sync_folder(folder)
    except BaseException:
        _put_back(folder, kept, moved)
        raise
    return kept, moved


def _put_back(folder: Path, kept: Path, moved: list[Path]) -> None:
    try:
        if (kept / KEY).exists():  # first, so the database never comes back without its key
            (kept / KEY).replace(folder / KEY)
        for path in reversed(moved):  # the database last
            (kept / path.name).rename(path)
        kept.rmdir()
    except OSError as error:
        raise PutBackFailed(
            f"The restore failed, and the earlier files could not be put back: {error}. They are in {kept}."
            f" Do not delete them. Run the restore again, or move them back into {folder} before opening the till."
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
        os.close(os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        try_to_restrict(staged)
        with source.open("rb") as incoming, staged.open("r+b") as copy:
            shutil.copyfileobj(incoming, copy)
            copy.flush()
            os.fsync(copy.fileno())
        text = ""  # set only when the key has to come from it
        try:
            figures = None
            if key is not None:
                with suppress(WrongKey):  # as on a new computer, which made a key of its own
                    figures = _checked(source, staged, key)
            if figures is None:
                text = recovery()
                figures = _checked(source, staged, _from_recovery(text))
        except sqlcipher.OperationalError as error:  # a full or failing disk, which says nothing of the backup
            raise RestoreError(
                f"{source} could not be checked: {error}. Nothing says the backup is bad. Check the disk and its"
                " free space, then try again."
            ) from error
        except (WrongKey, RuntimeError, sqlcipher.DatabaseError) as error:
            raise RestoreError(
                f"{source} cannot be restored: it is damaged, or {'that key' if text else 'the key file'}"
                f" does not open it. ({error})"
            ) from error
        old_key = key_file.read_bytes() if text and there else None
        written = bool(text) and not there
        try:
            if written:
                restore_key(key_file, text)  # before anything moves: a folder with neither starts a new ledger
            kept, moved = _move_aside(folder, old_key)
            try:
                if old_key is not None:
                    restore_key(new_key, text)
                    new_key.replace(key_file)
                staged.rename(database)
            except BaseException:
                if kept is not None:
                    _put_back(folder, kept, moved)
                raise
        except PutBackFailed:
            raise  # the database is still aside, so the key stays: without both, a till starts a new ledger
        except BaseException:
            if written:
                key_file.unlink(missing_ok=True)
            raise
        unconfirmed = ""
        try:
            sync_folder(folder)
        except OSError as error:  # it is in place all the same, and must be said to be
            unconfirmed = str(error)
    finally:
        for path in (*(staged.with_name(f"{staged.name}{suffix}") for suffix in _SET), new_key):
            try:
                path.unlink(missing_ok=True)
            except OSError as error:  # the next restore removes it
                logging.getLogger(__name__).warning("%s could not be removed: %s", path, error)
    return Restored(*figures, kept, unconfirmed)
