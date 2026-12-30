"""One till to a folder: a second copy on the same database would miscount the cash."""

from __future__ import annotations

import errno
import os
import stat
import sys
import time
from pathlib import Path

from .permissions import is_link

LOCK = "till.lock"
OPEN = "till.open"  # held by a running till, once it has checked the log beside its database
CHECKING = "till.checking"  # held by a backup while it checks the log of a closed till


class TillInUse(Exception):
    """Another copy of the till has this folder open."""


class FolderLock:
    """Holds a folder until it is released, or until this program ends in any way, a crash included.

    The system keeps the lock, not the file, so the file stays there and an old one means nothing.
    """

    def __init__(self, folder: Path, name: str = LOCK) -> None:
        self._folder = folder
        self._marks: list[FolderLock] = []
        path = folder / name
        no_follow = getattr(os, "O_NOFOLLOW", 0)
        if not no_follow and is_link(path):
            raise OSError(f"{folder} cannot be locked: {path} is a link")
        flags = os.O_RDWR | os.O_CREAT | no_follow | getattr(os, "O_NONBLOCK", 0)
        try:
            handle = os.open(path, flags, 0o600)
        except OSError as error:
            if error.errno == errno.ELOOP:
                raise OSError(errno.ELOOP, f"{folder} cannot be locked: {path} is a link") from error
            raise
        try:
            if not stat.S_ISREG(os.fstat(handle).st_mode):
                raise OSError(f"{folder} cannot be locked: {path} is not a regular file")
        except BaseException:
            os.close(handle)
            raise
        self._file = os.fdopen(handle, "r+b")
        try:
            _lock(self._file.fileno())
        except OSError as error:
            self._file.close()
            if error.errno in (errno.EAGAIN, errno.EACCES):
                raise TillInUse(
                    f"The till in {folder} is already open. Use the window that is open, or close it first."
                ) from error
            raise OSError(f"{folder} cannot be locked, so it cannot hold a till: {error}") from error

    def mark(self, name: str) -> None:
        """Say what the holder of the folder is doing, for as long as it holds it."""
        self._marks.append(_wait_for(self._folder, name))

    def release(self) -> None:
        for mark in self._marks:  # before the folder, so no mark outlives its holder's turn
            mark.release()
        self._file.close()


def _wait_for(folder: Path, name: str) -> FolderLock:
    """Take a lock that is only ever held for a moment by someone else asking about it."""
    until = time.monotonic() + 2
    while True:
        try:
            return FolderLock(folder, name)
        except TillInUse:
            if time.monotonic() > until:
                raise
            time.sleep(0.01)


def marked(folder: Path, name: str) -> bool:
    """Whether the holder of the folder has set this mark."""
    turn = _wait_for(folder, f"{name}.ask")  # one asks at a time, so none takes another for the holder
    try:
        try:
            FolderLock(folder, name).release()
        except TillInUse:
            return True
        return False
    finally:
        turn.release()


if sys.platform == "win32":
    import msvcrt

    def _lock(handle: int) -> None:
        msvcrt.locking(handle, msvcrt.LK_NBLCK, 1)

else:
    import fcntl

    def _lock(handle: int) -> None:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
