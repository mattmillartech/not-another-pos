"""Offline, read-only checks with a fixed vocabulary for support output."""

import os
import re
import stat
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from sqlcipher3 import dbapi2 as sqlcipher  # type: ignore[import-untyped]

from ..data.database import MIGRATIONS, WrongKey, check_copy, open_encrypted
from ..data.keys import read_key
from ..data.lock import LOCK, FolderLock, TillInUse
from ..data.permissions import is_link
from ..diagnostics import APP_LOG_NAME, LOG_DIR_NAME, MAX_LOG_BYTES
from .restore import RestoreError, _copy_private, check_backup_times, has_till_schema
from .till import DATABASE, KEY, RESTORING


def log_counts(folder: Path) -> dict[str, int] | None:
    """Export only severity counts. Raw messages and native crash files stay local."""
    counts = dict.fromkeys(("WARNING", "ERROR", "CRITICAL"), 0)
    directory = folder / LOG_DIR_NAME
    path = directory / APP_LOG_NAME
    if is_link(folder) or is_link(directory) or is_link(path) or not path.is_file():
        return None
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            return None
        data = stream.read(MAX_LOG_BYTES + 1)
        if len(data) > MAX_LOG_BYTES:
            raise OSError("Log exceeds the diagnostic size limit")
        for line in data.splitlines():
            record = re.match(rb"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z (WARNING|ERROR|CRITICAL) \S+ ", line)
            if record:
                counts[record[1].decode("ascii")] += 1
    return counts


def check_health(folder: Path) -> tuple[str, dict[str, int] | None]:
    """Do not start the application, create a till, repair permissions or migrate data."""
    try:
        if is_link(folder) or not folder.is_dir():
            return "folder unavailable", None
        if is_link(folder / RESTORING) or (folder / RESTORING).exists():
            return "restore incomplete", None
        for name in (LOCK, DATABASE, KEY):
            path = folder / name
            if is_link(path) or not path.is_file():
                return "missing or linked till file", None
        lock = FolderLock(folder)
        try:
            if is_link(folder / RESTORING) or (folder / RESTORING).exists():
                return "restore incomplete", None
            source = folder / DATABASE
            for suffix in ("-wal", "-journal"):
                sidecar = folder / (DATABASE + suffix)
                if is_link(sidecar) or (sidecar.exists() and sidecar.stat().st_size):
                    return "recovery required", None
            key = read_key(folder / KEY, repair_permissions=False)
            with TemporaryDirectory() as work:
                staged = Path(work) / DATABASE
                _copy_private(source, staged)
                version, _ = check_copy(staged, key)
                if version != len(MIGRATIONS):
                    return "schema version differs", None
                if not has_till_schema(staged, key, version):
                    return "incomplete till schema", None
                with closing(open_encrypted(staged, key, mode="ro")) as db:
                    check_backup_times(db)
            try:
                return "ok", log_counts(folder)
            except OSError:
                return "ok", None
        finally:
            lock.release()
    except TillInUse:
        return "till in use", None
    except (RestoreError, WrongKey, ValueError, OSError, RuntimeError, sqlcipher.DatabaseError):
        return "database or key check failed", None
