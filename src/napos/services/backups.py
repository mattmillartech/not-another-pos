"""Automatic backups: when one is due, what the copies are called and which are kept.

A copy is the encrypted database alone, made and checked by data.database.backup. The key file is
never copied. `job` returns the work that runs away from the screen thread; the rest belongs to it.
"""

from __future__ import annotations

import errno
import logging
import re
import secrets
import shutil
import threading
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from pathlib import Path

from sqlcipher3 import dbapi2 as sqlcipher  # type: ignore[import-untyped]

from ..data.database import backup, clear_partials
from ..data.permissions import try_to_restrict
from ..data.store import Store

# Every half hour while the till is on, so a dead computer costs at most half an hour of sales,
# and so the night has its copies too without a schedule of its own.
SNAPSHOT_EVERY = 30 * 60
# After a failure, often: a stick that has been put back is used within a minute.
RETRY_EVERY = 60
# Four snapshots in a row have been missed: worth telling the clerk, and no single slow one does it.
OVERDUE_AFTER = 4 * SNAPSHOT_EVERY
# A day of copies from a till that stays on, to go back to just before a mistake.
KEEP_SNAPSHOTS = 48
# And the last copy of each of a month of days, for a mistake that is found late.
KEEP_DAYS = 30

# In UTC, so that names sort by time through a change of clocks, and with nothing that FAT refuses.
_STAMP = "%Y%m%d-%H%M%S"
_NAME = re.compile(r"napos-(\d{8}-\d{6})Z\.db")
_SUBFOLDER = "napos-backups"


class NotConnected(OSError):
    """The folder that was chosen is not there, as when its stick has been pulled out."""


def name_for(when: float) -> str:
    return f"napos-{datetime.fromtimestamp(when, UTC).strftime(_STAMP)}Z.db"


def _day(name: str) -> str | None:
    """The local day a copy was made on, or None for a file that is not one of these."""
    found = _NAME.fullmatch(name)
    if not found:
        return None
    try:
        made = datetime.strptime(found[1], _STAMP).replace(tzinfo=UTC)
    except ValueError:
        return None
    return made.astimezone().date().isoformat()


def doomed(names: Iterable[str], just_made: str) -> list[str]:
    """The copies to remove once `just_made` is safely written. Other files are never among them.

    Copies dated after it were made while the clock was ahead, or it is behind now. Each side is
    rotated by itself, so neither takes the other's places.
    """
    ours = sorted((name, day) for name in names if (day := _day(name)))
    gone: list[str] = []
    for side in ([o for o in ours if o[0] <= just_made], [o for o in ours if o[0] > just_made]):
        last_of_day = {day: name for name, day in side}
        kept = {just_made, *(name for name, _ in side[-KEEP_SNAPSHOTS:])}
        kept.update(last_of_day[day] for day in sorted(last_of_day)[-KEEP_DAYS:])
        gone.extend(name for name, _ in side if name not in kept)
    return gone


def due(last_good: float | None, failed_at: float | None, now: float) -> bool:
    """Whether to try now. A clock that was put back makes it due rather than waiting out the difference."""
    if failed_at is not None:
        return not 0 <= now - failed_at < RETRY_EVERY
    return last_good is None or not 0 <= now - last_good < SNAPSHOT_EVERY


def overdue(configured: bool, last_good: float | None, now: float) -> bool:
    return not configured or last_good is None or not 0 <= now - last_good < OVERDUE_AFTER


def prepare(chosen: Path, till_folder: Path, till_id: str) -> Path:
    """Make this till's own folder inside the one chosen, and return it.

    It is made only here. A missing one later means the drive is not connected, even where an
    empty mount point is left behind that would take the copies onto the till's own disk. Each
    till has its own, so two that share a stick do not rotate each other's copies away.
    """
    real, own = chosen.resolve(), till_folder.resolve()
    if real == own or own in real.parents:
        raise ValueError("Choose a folder other than the till's own, best on a USB stick.")
    name = f"{_SUBFOLDER}-{till_id}"
    folder = real if real.name == name else real / name
    folder.mkdir(exist_ok=True)
    try_to_restrict(folder)
    return folder


def is_full(error: BaseException) -> bool:
    """Whether a write failed for want of room, as the system or as the database says it."""
    if isinstance(error, OSError):
        return error.errno == errno.ENOSPC
    return isinstance(error, sqlcipher.OperationalError) and "database or disk is full" in str(error)


def _removable(folder: Path, made: str) -> list[Path]:
    """This till's copies that may go to make room, oldest first.

    The newest stays, and so does the newest not dated after the one being made: whichever way a
    clock has been wrong, the last good copy is one of the two.
    """
    ours = sorted(path.name for path in folder.iterdir() if _day(path.name))
    kept = {*ours[-1:], *[name for name in ours if name <= made][-1:]}
    return [folder / name for name in ours if name not in kept]


def _write(database: Path, made: Path, key: bytes) -> None:
    """Make the copy, giving up this till's oldest ones for as long as the drive is too full for it."""
    while True:
        try:
            backup(database, made, key, replace=True)
            return
        except Exception as error:
            if not is_full(error):
                raise
            old = _removable(made.parent, made.name)
            freed = sum(path.stat().st_size for path in old)
            # Where something else has filled the drive, giving up the history would gain nothing.
            log = database.with_name(f"{database.name}-wal")
            needed = database.stat().st_size + (log.stat().st_size if log.exists() else 0)
            if not old or shutil.disk_usage(made.parent).free + freed < needed:
                raise
            old[0].unlink()


def snapshot(database: Path, key: bytes, folder: Path, when: float) -> None:
    """Write one checked copy of the open till's database, then remove the copies no longer kept."""
    if not folder.is_dir():
        raise NotConnected(errno.ENOENT, f"The backup drive is not connected: {folder} is not there.")
    clear_partials(folder, _NAME.pattern)  # one that a power cut stopped had another name
    made = folder / name_for(when)
    _write(database, made, key)
    try:
        for name in doomed((path.name for path in folder.iterdir()), made.name):
            (folder / name).unlink()
    except OSError as error:  # the new copy is safe; old ones only cost space
        logging.getLogger(__name__).warning("an old backup could not be removed: %s", error)


def problem(error: BaseException) -> str:
    """Why a backup failed, for Admin."""
    if isinstance(error, NotConnected):
        return str(error.strerror)
    if is_full(error):
        return "The backup drive is full."
    return f"{error}" or type(error).__name__


class Backups:
    """Where a till's backups go and how the last one went. Kept in the till's settings."""

    def __init__(self, store: Store, database: Path, key: bytes) -> None:
        self.store = store
        self.database = database
        self.till_folder = database.parent
        self._key = key
        # One copy at a time to a folder, as each clears the others' half copies there.
        self._writing: dict[Path, threading.Lock] = {}
        folder = store.setting("backup.folder")
        last_good = store.setting("backup.last_good")
        self.folder = Path(folder) if folder else None
        self.last_good = float(last_good) if last_good else None
        self.failed_at: float | None = None
        self.error = ""

    def till_id(self) -> str:
        """A few characters that tell this till's copies from another's on the same stick."""
        found = self.store.setting("backup.till")
        if not found:
            found = secrets.token_hex(3)
            self.store.put_setting("backup.till", found)
        return found

    def chosen(self, folder: Path) -> None:
        """Back up to `folder` from now on, starting at once."""
        # The last good copy is in another place; this one has none yet.
        self.store.put_settings({"backup.folder": str(folder), "backup.last_good": ""})
        self.folder, self.last_good, self.failed_at, self.error = folder, None, None, ""

    def due(self, now: float) -> bool:
        return self.folder is not None and due(self.last_good, self.failed_at, now)

    def overdue(self, now: float) -> bool:
        return overdue(self.folder is not None, self.last_good, now)

    def job(self, now: float) -> Callable[[], None]:
        """The work of one backup, which touches nothing that the screen thread does."""
        folder = self.folder
        if folder is None:
            raise ValueError("no backup folder is chosen")
        database, key = self.database, self._key

        writing = self._writing.setdefault(folder, threading.Lock())

        def write() -> None:
            with writing:
                snapshot(database, key, folder, now)

        return write

    def finished(self, started: float, error: BaseException | None, ended: float) -> None:
        if error is not None:
            logging.getLogger(__name__).warning("the backup failed: %s", error)
            # From when it ended: one slow to fail would otherwise be tried again at once.
            self.failed_at, self.error = ended, problem(error)
            return
        self.failed_at, self.error, self.last_good = None, "", started
        try:
            self.store.put_setting("backup.last_good", repr(started))
        except Exception:  # the copy is good; only a restart would not know of it
            logging.getLogger(__name__).exception("the backup time could not be saved")
