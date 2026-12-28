"""Put a backup back where a till keeps its database, having checked it first.

The order matters. The backup is copied beside the till and that copy is checked, so what is put in
place is what was read. Then the old database and its logs are moved aside together, the database
first: from then on a till that starts finds no database and refuses, so no stop part way can pair
a database with another one's log, or open one that lacks the sales still in its own.
"""

from __future__ import annotations

import os
import secrets
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from sqlcipher3 import dbapi2 as sqlcipher  # type: ignore[import-untyped]

from ..data.database import MIGRATIONS, WrongKey, check_copy
from ..data.keys import key_from_recovery, read_key, restore_key, sync_folder
from ..data.lock import FolderLock
from ..data.permissions import try_to_restrict
from .till import DATABASE, KEY

# The database first; see above.
_SET = ("", "-wal", "-shm", "-journal")


class RestoreError(Exception):
    """Nothing was changed. The message says why."""


@dataclass(frozen=True)
class Restored:
    sales: int
    total: int  # cents
    last_sale: str  # when, or empty without any
    tenders: tuple[tuple[str, int], ...]  # cents applied to sales by each way of paying
    kept: Path | None  # where the database that was there is now


def _figures(path: Path, key: bytes) -> tuple[int, int, str, tuple[tuple[str, int], ...]]:
    """What the checked copy holds, to set beside what the shop knows it took."""
    db = sqlcipher.connect(str(path), isolation_level=None)
    try:
        db.execute(f"PRAGMA key = \"x'{key.hex()}'\"")
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name = 'sale'").fetchone():
            raise RestoreError("That is not a till database.")
        sales, total, last = db.execute("SELECT count(*), coalesce(sum(total), 0), max(at) FROM sale").fetchone()
        tenders = db.execute("SELECT method, sum(applied) FROM payment GROUP BY method ORDER BY method").fetchall()
        return sales, total, last or "", tuple((str(method), int(applied)) for method, applied in tenders)
    finally:
        db.close()


def _move_aside(folder: Path) -> tuple[Path | None, list[Path]]:
    """Move the database and its logs into a folder of their own, all or none.

    Returns that folder, or None if there was nothing to move, and where the files were.
    """
    present = [path for suffix in _SET if (path := folder / f"{DATABASE}{suffix}").exists()]
    if not present:
        return None, []
    kept = folder / f"replaced-{datetime.now():%Y%m%d-%H%M%S}-{secrets.token_hex(2)}"
    kept.mkdir(mode=0o700)
    moved: list[Path] = []
    try:
        for path in present:
            path.rename(kept / path.name)
            moved.append(path)
        sync_folder(kept)
        sync_folder(folder)
    except BaseException:
        _put_back(kept, moved)
        raise
    return kept, moved


def _put_back(kept: Path, moved: list[Path]) -> None:
    for path in reversed(moved):  # the database last
        (kept / path.name).rename(path)
    kept.rmdir()


def restore(source: Path, folder: Path, recovery: Callable[[], str]) -> Restored:
    """Restore `source` into the till folder `folder`, which no till may have open.

    `recovery` asks for the recovery key, and is called only when `folder` has no key file.
    Raises TillInUse, RestoreError, or OSError. The database that was there is kept.
    """
    if not source.is_file():
        raise RestoreError(f"{source} is not a file.")
    log = source.with_name(f"{source.name}-wal")
    if log.is_file() and log.stat().st_size:
        raise RestoreError(f"{source} has a log beside it, so it is not a finished backup. Choose a finished backup.")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not any(folder.iterdir()):
        try_to_restrict(folder)
    lock = FolderLock(folder)
    try:
        return _restore_locked(source, folder, recovery)
    finally:
        lock.release()


def _restore_locked(source: Path, folder: Path, recovery: Callable[[], str]) -> Restored:
    database, key_file = folder / DATABASE, folder / KEY
    if database.exists() and source.samefile(database):
        raise RestoreError(f"{source} is the till's own database, not a backup of it.")
    text = ""
    try:
        if key_file.exists():
            key = read_key(key_file)
        else:
            text = recovery()
            key = key_from_recovery(text)
    except ValueError as error:
        raise RestoreError(f"That is not a key: {error}") from error

    staged = folder / f"{DATABASE}.restore-{secrets.token_hex(4)}"
    try:
        os.close(os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        try_to_restrict(staged)
        with source.open("rb") as incoming, staged.open("r+b") as copy:
            shutil.copyfileobj(incoming, copy)
            copy.flush()
            os.fsync(copy.fileno())
        try:
            version, _ = check_copy(staged, key)
            if not 1 <= version <= len(MIGRATIONS):
                newer = "was made by a newer version of the till" if version else "is empty"
                raise RestoreError(f"{source} {newer}.")
            sales, total, last_sale, tenders = _figures(staged, key)
        except (WrongKey, RuntimeError, sqlcipher.DatabaseError) as error:
            raise RestoreError(
                f"{source} cannot be restored: it is damaged, or {'the key file' if not text else 'that key'}"
                f" does not open it. ({error})"
            ) from error
        if text:
            restore_key(key_file, text)  # before anything moves: a folder with neither starts a new ledger
        kept, moved = _move_aside(folder)
        try:
            staged.rename(database)
        except BaseException:
            if kept is not None:
                _put_back(kept, moved)
            raise
        sync_folder(folder)
    finally:
        for suffix in _SET:
            staged.with_name(f"{staged.name}{suffix}").unlink(missing_ok=True)
    return Restored(sales, total, last_sale, tenders, kept)
