"""One till to a folder: a second copy on the same database would miscount the cash."""

from __future__ import annotations

import errno
import os
import sys
from pathlib import Path

LOCK = "till.lock"


class TillInUse(Exception):
    """Another copy of the till has this folder open."""


class FolderLock:
    """Holds a folder until it is released, or until this program ends in any way, a crash included.

    The system keeps the lock, not the file, so the file stays there and an old one means nothing.
    """

    def __init__(self, folder: Path) -> None:
        handle = os.open(folder / LOCK, os.O_RDWR | os.O_CREAT, 0o600)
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

    def release(self) -> None:
        self._file.close()


if sys.platform == "win32":
    import msvcrt

    def _lock(handle: int) -> None:
        msvcrt.locking(handle, msvcrt.LK_NBLCK, 1)

else:
    import fcntl

    def _lock(handle: int) -> None:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
