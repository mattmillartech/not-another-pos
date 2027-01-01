"""Automatic backups: when one is due, what the copies are called and which are kept.

A copy is the encrypted database alone, made and checked by data.database.backup. The key file is
never copied. `job` returns the work that runs away from the screen thread; the rest belongs to it.
"""

from __future__ import annotations

import errno
import functools
import logging
import re
import secrets
import shutil
import stat
import threading
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from ..data.database import backup, clear_partials, is_full, open_encrypted, recover_rollbacks
from ..data.permissions import active_pinned_directory, is_link, pin_directory, try_to_restrict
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


def overdue(since: float | None, now: float) -> bool:
    """`since` is the last good copy, or with none yet when the folder was chosen. None without a folder."""
    return since is None or not 0 <= now - since < OVERDUE_AFTER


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
    if is_link(folder):
        raise ValueError(f"The backup folder cannot be a link: {folder}")
    folder.mkdir(exist_ok=True)
    if is_link(folder):
        raise ValueError(f"The backup folder cannot be a link: {folder}")
    resolved = folder.resolve()
    if resolved == own or own in resolved.parents:
        raise ValueError("Choose a folder other than the till's own, best on a USB stick.")
    try_to_restrict(folder)
    return folder


def _removable(folder: Path, made: str) -> list[Path]:
    """This till's copies that may go to make room, oldest first.

    The newest stays, and so does the newest not dated after the one being made: whichever way a
    clock has been wrong, the last good copy is one of the two.
    """
    pinned = active_pinned_directory(folder)
    names = pinned.listdir() if pinned is not None else [path.name for path in folder.iterdir()]
    ours = sorted(name for name in names if _day(name))
    kept = {*ours[-1:], *[name for name in ours if name <= made][-1:]}
    return [folder / name for name in ours if name not in kept]


def _make_room(made: Path, size: int) -> bool:
    """Give up this till's oldest copies for a new one of `size`, where that can make room for it."""
    log = logging.getLogger(__name__)
    pinned = active_pinned_directory(made.parent)
    old: list[tuple[Path, int]] = []
    for path in _removable(made.parent, made.name):
        try:
            entry_stat = pinned.lstat(path.name) if pinned is not None else path.lstat()
        except OSError as error:
            log.warning("an old backup could not be measured: %s", error)
            continue
        if not stat.S_ISREG(entry_stat.st_mode) or entry_stat.st_nlink > 1:
            # A symlink/non-regular file or a hard-linked copy (e.g. sharing an inode with a preserved
            # rollback entry) frees no space when unlinked alone, so neither count nor evict it.
            continue
        old.append((path, entry_stat.st_size))
    reclaimable = sum(bytes_ for _, bytes_ in old)
    removed = False
    # A drive may be slow to report what was freed, so what has been removed counts as room too.
    at_first, freed = shutil.disk_usage(made.parent).free, 0
    for path, bytes_ in old:
        free = shutil.disk_usage(made.parent).free
        # Less free than at first means something else is writing: then only what the drive says counts.
        room = free if free < at_first else max(free, at_first + freed)
        if removed and room >= size:
            return True
        # Where something else has filled the drive, or what is left will not go, giving up the history
        # would gain nothing. Asked again before each one, without those that could not be removed.
        if room + reclaimable < size:
            break
        reclaimable -= bytes_
        try:
            current_stat = pinned.lstat(path.name) if pinned is not None else path.lstat()
        except OSError as error:
            log.warning("an old backup could not be measured: %s", error)
            continue
        if not stat.S_ISREG(current_stat.st_mode) or current_stat.st_nlink > 1:
            continue
        try:
            if pinned is not None:
                pinned.unlink(path.name)
            else:
                path.unlink()
        except OSError as error:
            log.warning("an old backup could not be removed: %s", error)
        else:
            removed, freed = True, freed + bytes_
    return removed


def snapshot(database: Path, key: bytes, folder: Path, when: float) -> None:
    """Write one checked copy of the open till's database, then remove the copies no longer kept."""
    try:
        cm = pin_directory(folder)
        pinned = cm.__enter__()
    except (FileNotFoundError, NotADirectoryError) as error:
        raise NotConnected(errno.ENOENT, f"The backup drive is not connected: {folder} is not there.") from error
    try:
        recover_rollbacks(folder, _NAME.pattern, key)
        clear_partials(folder, _NAME.pattern)  # one that a power cut stopped had another name
        made = folder / name_for(when)
        backup(database, made, key, replace=True, make_room=functools.partial(_make_room, made))
        # The new copy is safe whatever happens here; old ones only cost space.
        pinned.verify()
        try:
            gone = doomed(pinned.listdir(), made.name)
        except OSError as error:
            logging.getLogger(__name__).warning("old backups could not be looked for: %s", error)
            return
        for name in gone:
            try:
                pinned.unlink(name)
            except OSError as error:  # one that will not go does not keep the others
                logging.getLogger(__name__).warning("an old backup could not be removed: %s", error)
    finally:
        cm.__exit__(None, None, None)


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
        chosen_at = store.setting("backup.chosen_at")
        self.chosen_at = float(chosen_at) if chosen_at else None
        self.failed_at: float | None = None
        self.error = ""

    def till_id(self) -> str:
        """A few characters that tell this till's copies from another's on the same stick."""
        found = self.store.setting("backup.till")
        if not found:
            found = secrets.token_hex(3)
            self.store.put_setting("backup.till", found)
        return found

    def chosen(self, folder: Path, when: float) -> None:
        """Back up to `folder` from now on, starting at once."""
        # The last good copy is in another place; this one has none yet.
        self.store.put_settings({"backup.folder": str(folder), "backup.last_good": "", "backup.chosen_at": repr(when)})
        self.folder, self.last_good, self.failed_at, self.error = folder, None, None, ""
        self.chosen_at = when

    def due(self, now: float) -> bool:
        return self.folder is not None and due(self.last_good, self.failed_at, now)

    def overdue(self, now: float) -> bool:
        since = self.chosen_at if self.last_good is None else self.last_good
        return overdue(None if self.folder is None else since, now)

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

    @contextmanager
    def open_readonly_store(self) -> Iterator[Store]:
        """Open a short-lived read-only Store on this till's database for off-thread readers."""
        connection = open_encrypted(self.database, self._key, mode="ro")
        try:
            yield Store(connection)
        finally:
            connection.close()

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
