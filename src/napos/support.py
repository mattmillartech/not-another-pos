"""Read-only trial folder health checks (--doctor) and redacted log export (--support-bundle).

Uses only Python's standard library alongside existing project dependencies so operators
can inspect a till folder or collect support archives over SSH or on read-only volumes
without mutating the folder or leaking secrets.
"""

from __future__ import annotations

import codecs
import errno
import os
import platform
import re
import shutil
import stat
import sys
import zipfile
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from .data.lock import LOCK
from .data.permissions import is_link, owned_by_another_windows_user, restrict_file, windows_owner_sid
from .diagnostics import LOG_DIR_NAME, sanitize_text

DATABASE = "till.db"
KEY = "till.key"
RESTORING = "till.restoring"

SQLITE_PLAINTEXT_HEADER = b"SQLite format 3\x00"
MIN_SQLITE_PAGE_BYTES = 512
EXPECTED_KEY_BYTES = 32
LOW_DISK_BYTES = 50 * 1024 * 1024  # 50 MiB
MAX_BUNDLE_FILE_BYTES = 5 * 1024 * 1024  # 5 MiB per log file
MAX_BUNDLE_TOTAL_BYTES = 20 * 1024 * 1024  # 20 MiB aggregate log bytes
_STREAM_CHUNK_BYTES = 64 * 1024  # 64 KiB streaming read chunk
_MAX_LOG_LINE_CHARS = _STREAM_CHUNK_BYTES
_OVERLONG_LINE_NOTICE = "[OMITTED: log line exceeded maximum length]\n"
_TRUNCATION_NOTICE = "\n[TRUNCATED: support bundle size limit reached]\n"
RESTORING_PART = f"{RESTORING}.part"
ALLOWED_LOG_NAME_RE = re.compile(r"^(?:(?:napos|supervisor)\.log(?:\.[1-9][0-9]*)?|crash\.log)$")

CheckStatus = Literal["OK", "WARN", "FAIL", "INFO"]


@dataclass(frozen=True)
class DoctorCheck:
    """One diagnostic check line in a doctor report."""

    name: str
    status: CheckStatus
    detail: str


@dataclass(frozen=True)
class DoctorReport:
    """Aggregated read-only health report for a trial directory."""

    trial_dir: Path
    checks: tuple[DoctorCheck, ...]

    @property
    def healthy(self) -> bool:
        """True when no check failed."""
        return all(check.status != "FAIL" for check in self.checks)


@dataclass(frozen=True)
class SupportBundleResult:
    """Summary of a created support bundle archive."""

    output_path: Path
    entries: tuple[str, ...]
    skipped: tuple[str, ...]


def _format_bytes(size: int) -> str:
    """Format a byte count in a compact, human-readable form alongside exact bytes."""
    units = ("B", "KiB", "MiB", "GiB", "TiB")
    value = float(size)
    for unit in units:
        if value < 1024.0 or unit == units[-1]:
            if unit == "B":
                return f"{size} B"
            return f"{value:.1f} {unit} ({size} bytes)"
        value /= 1024.0
    return f"{size} B"


def _runtime_checks() -> list[DoctorCheck]:
    """Collect Python, OS, PySide6/Qt, and SQLCipher runtime version checks."""
    checks: list[DoctorCheck] = [
        DoctorCheck("python", "OK", f"{platform.python_version()} ({sys.implementation.name})"),
        DoctorCheck("platform", "OK", f"{platform.platform()} ({sys.platform})"),
    ]

    try:
        import PySide6
        from PySide6.QtCore import qVersion

        pyside_version = getattr(PySide6, "__version__", "unknown")
        qt_version = qVersion()
        checks.append(DoctorCheck("qt", "OK", f"PySide6 {pyside_version} / Qt {qt_version}"))
    except (ImportError, OSError, RuntimeError) as error:
        checks.append(DoctorCheck("qt", "FAIL", f"PySide6/Qt unavailable: {error}"))

    try:
        from sqlcipher3 import dbapi2 as sqlcipher  # type: ignore[import-untyped]

        from .data.database import open_encrypted
    except (ImportError, OSError, RuntimeError) as error:
        checks.append(DoctorCheck("sqlcipher", "FAIL", f"SQLCipher unavailable: {error}"))
    else:
        try:
            connection = open_encrypted(":memory:", b"\x00" * EXPECTED_KEY_BYTES)
            try:
                row = connection.execute("PRAGMA cipher_version").fetchone()
            finally:
                connection.close()
            cipher_version = str(row[0]).strip() if row and row[0] else ""
            if cipher_version:
                checks.append(DoctorCheck("sqlcipher", "OK", cipher_version))
            else:
                checks.append(DoctorCheck("sqlcipher", "FAIL", "PRAGMA cipher_version returned empty"))
        except (sqlcipher.Error, OSError, RuntimeError) as error:
            checks.append(DoctorCheck("sqlcipher", "FAIL", f"SQLCipher check failed: {error}"))

    return checks


@dataclass(frozen=True)
class _PathProbe:
    """Result of probing a path without following symlinks or raising OSError."""

    exists: bool
    is_link: bool
    stat_result: os.stat_result | None
    error: OSError | None

    @property
    def is_dir(self) -> bool:
        return self.stat_result is not None and stat.S_ISDIR(self.stat_result.st_mode)

    @property
    def is_file(self) -> bool:
        return self.stat_result is not None and stat.S_ISREG(self.stat_result.st_mode)


def _probe_path(path: Path) -> _PathProbe:
    """Safely inspect path metadata without following symlinks or raising OSError."""
    try:
        link = is_link(path)
    except OSError as error:
        if error.errno in (errno.ENOENT, errno.ENOTDIR):
            return _PathProbe(exists=False, is_link=False, stat_result=None, error=None)
        return _PathProbe(exists=False, is_link=False, stat_result=None, error=error)
    try:
        st = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return _PathProbe(exists=False, is_link=link, stat_result=None, error=None)
    except OSError as error:
        return _PathProbe(exists=False, is_link=link, stat_result=None, error=error)
    return _PathProbe(exists=True, is_link=link, stat_result=st, error=None)


def _inspect_permissions(
    label: str,
    path: Path,
    *,
    is_dir: bool,
    private_file: bool = False,
) -> DoctorCheck:
    """Inspect permissions and ownership of a path without modifying it."""
    probe = _probe_path(path)
    if probe.error is not None:
        return DoctorCheck(f"permissions.{label}", "FAIL", f"inaccessible: {probe.error}")
    if probe.is_link:
        return DoctorCheck(f"permissions.{label}", "FAIL", "symlink or junction (refused)")
    if not probe.exists or probe.stat_result is None:
        return DoctorCheck(f"permissions.{label}", "INFO", "missing")

    st = probe.stat_result

    readable = os.access(path, os.R_OK)
    writable = os.access(path, os.W_OK)
    access_parts = [f"readable={'yes' if readable else 'no'}", f"writable={'yes' if writable else 'no'}"]
    if is_dir:
        searchable = os.access(path, os.X_OK)
        access_parts.append(f"searchable={'yes' if searchable else 'no'}")

    if sys.platform == "win32":
        try:
            owner_sid = windows_owner_sid(path)
        except OSError as error:
            owner_sid = f"error ({error})"
        other_user = owned_by_another_windows_user(path)
        detail = f"owner={owner_sid or 'unavailable'} {' '.join(access_parts)}"
        if other_user:
            return DoctorCheck(f"permissions.{label}", "WARN", f"{detail} (owned by another user)")
        if not readable:
            return DoctorCheck(f"permissions.{label}", "FAIL", f"{detail} (not readable)")
        return DoctorCheck(f"permissions.{label}", "OK", detail)

    mode = stat.S_IMODE(st.st_mode)
    euid = os.geteuid()
    detail = f"mode={mode:04o} uid={st.st_uid} gid={st.st_gid} {' '.join(access_parts)}"
    warnings: list[str] = []
    if st.st_uid != euid:
        warnings.append(f"owned by uid {st.st_uid}, current euid {euid}")
    if private_file and (mode & 0o077):
        warnings.append("accessible to group/others; expected 0600")
    if not readable or (is_dir and not os.access(path, os.X_OK)):
        return DoctorCheck(f"permissions.{label}", "FAIL", f"{detail} (not accessible)")
    if warnings:
        return DoctorCheck(f"permissions.{label}", "WARN", f"{detail} ({'; '.join(warnings)})")
    return DoctorCheck(f"permissions.{label}", "OK", detail)


def _inspect_db_header(db_path: Path) -> DoctorCheck:
    """Inspect the first 16 bytes of till.db read-only without opening SQLite or reading till.key."""
    probe = _probe_path(db_path)
    if probe.error is not None:
        return DoctorCheck("database.header", "FAIL", f"could not stat {DATABASE}: {probe.error}")
    if probe.is_link:
        return DoctorCheck("database.header", "FAIL", f"{DATABASE} is a symlink or junction (not read)")
    if not probe.exists or probe.stat_result is None:
        return DoctorCheck("database.header", "INFO", f"{DATABASE} not present")
    if not probe.is_file:
        return DoctorCheck("database.header", "FAIL", f"{DATABASE} is not a regular file")
    size = probe.stat_result.st_size
    if size == 0:
        return DoctorCheck("database.header", "FAIL", f"{DATABASE} is empty (0 bytes)")

    try:
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(db_path, flags)
        try:
            header = os.read(fd, 16)
        finally:
            os.close(fd)
    except OSError as error:
        return DoctorCheck("database.header", "FAIL", f"could not read {DATABASE} header: {error}")

    if len(header) < 16:
        return DoctorCheck("database.header", "FAIL", f"{DATABASE} truncated ({len(header)} bytes)")
    if header == SQLITE_PLAINTEXT_HEADER:
        return DoctorCheck("database.header", "FAIL", "plain SQLite header detected (unencrypted)")
    if header == b"\x00" * 16:
        return DoctorCheck("database.header", "FAIL", "all-zero 16-byte header (corrupt or zero-filled file)")
    if len(set(header)) == 1:
        return DoctorCheck(
            "database.header",
            "FAIL",
            f"repeated-byte 16-byte header (0x{header[0]:02x} * 16; not a valid SQLCipher salt)",
        )
    if all(32 <= byte <= 126 or byte in (9, 10, 13) for byte in header):
        return DoctorCheck("database.header", "FAIL", "printable-text 16-byte header (not a SQLCipher database)")
    if size < MIN_SQLITE_PAGE_BYTES:
        return DoctorCheck(
            "database.header",
            "FAIL",
            f"{DATABASE} too small ({size} bytes; minimum SQLite/SQLCipher page size is {MIN_SQLITE_PAGE_BYTES} bytes)",
        )
    if size % MIN_SQLITE_PAGE_BYTES != 0:
        return DoctorCheck(
            "database.header",
            "FAIL",
            f"{DATABASE} size ({size} bytes) is not a multiple of {MIN_SQLITE_PAGE_BYTES}-byte page size "
            "(truncated or non-database file)",
        )
    return DoctorCheck(
        "database.header",
        "OK",
        "non-plaintext 16-byte header (not decrypted or verified; run napos --health DIR for full verification)",
    )


def _probe_lock_readonly(trial_dir: Path) -> DoctorCheck:
    """Probe till.lock read-only if it already exists, never creating files or .ask markers."""
    lock_path = trial_dir / LOCK
    probe = _probe_path(lock_path)
    if probe.error is not None:
        return DoctorCheck("lock", "WARN", f"could not inspect {LOCK}: {probe.error}")
    if probe.is_link:
        return DoctorCheck("lock", "FAIL", f"{LOCK} is a symlink or junction (not probed)")
    if not probe.exists:
        return DoctorCheck("lock", "OK", f"unlocked ({LOCK} not present)")
    if not probe.is_file:
        return DoctorCheck("lock", "FAIL", f"{LOCK} is not a regular file")

    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(lock_path, flags)
    except OSError as error:
        return DoctorCheck("lock", "WARN", f"could not open {LOCK} read-only: {error}")

    try:
        if sys.platform == "win32":
            return _probe_lock_windows(fd)
        return _probe_lock_posix(fd)
    finally:
        os.close(fd)


if sys.platform == "win32":
    import ctypes
    import msvcrt
    from ctypes import wintypes

    _LOCKFILE_FAIL_IMMEDIATELY = 0x00000001
    _ERROR_LOCK_VIOLATION = 33

    class _Overlapped(ctypes.Structure):
        _fields_ = [
            ("Internal", ctypes.c_void_p),
            ("InternalHigh", ctypes.c_void_p),
            ("Offset", wintypes.DWORD),
            ("OffsetHigh", wintypes.DWORD),
            ("hEvent", wintypes.HANDLE),
        ]

    def _probe_lock_windows(fd: int) -> DoctorCheck:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        lock_file_ex = kernel32.LockFileEx
        lock_file_ex.argtypes = (
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.POINTER(_Overlapped),
        )
        lock_file_ex.restype = wintypes.BOOL
        unlock_file_ex = kernel32.UnlockFileEx
        unlock_file_ex.argtypes = (
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.POINTER(_Overlapped),
        )
        unlock_file_ex.restype = wintypes.BOOL

        handle = wintypes.HANDLE(msvcrt.get_osfhandle(fd))
        overlapped = _Overlapped()
        if lock_file_ex(handle, _LOCKFILE_FAIL_IMMEDIATELY, 0, 1, 0, ctypes.byref(overlapped)):
            unlock_file_ex(handle, 0, 1, 0, ctypes.byref(overlapped))
            return DoctorCheck("lock", "OK", f"unlocked ({LOCK} present, not held)")
        last_error = ctypes.get_last_error()
        if last_error == _ERROR_LOCK_VIOLATION:
            return DoctorCheck("lock", "WARN", f"held ({LOCK} is locked by a running till)")
        return DoctorCheck("lock", "WARN", f"probe returned Win32 error {last_error}")

    def _probe_lock_posix(fd: int) -> DoctorCheck:  # pragma: no cover - Windows only
        raise AssertionError("POSIX lock probe called on Windows")

else:
    import fcntl

    def _probe_lock_posix(fd: int) -> DoctorCheck:
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except OSError as error:
            if error.errno in (errno.EAGAIN, errno.EACCES):
                return DoctorCheck("lock", "WARN", f"held ({LOCK} is locked by a running till)")
            return DoctorCheck("lock", "WARN", f"probe failed: {error}")
        with suppress(OSError):
            fcntl.flock(fd, fcntl.LOCK_UN)
        return DoctorCheck("lock", "OK", f"unlocked ({LOCK} present, not held)")

    def _probe_lock_windows(fd: int) -> DoctorCheck:  # pragma: no cover - POSIX only
        raise AssertionError("Windows lock probe called on POSIX")


def _describe_probe(probe: _PathProbe) -> str:
    """Return a read-only presence and size summary for a probed path."""
    if probe.error is not None:
        return f"inaccessible ({probe.error})"
    if probe.is_link:
        return "symlink/junction"
    if not probe.exists or probe.stat_result is None:
        return "missing"
    if probe.is_dir:
        return "directory"
    return f"present ({_format_bytes(probe.stat_result.st_size)})"


def _describe_file(path: Path) -> str:
    """Return a read-only presence and size summary for a file or directory."""
    return _describe_probe(_probe_path(path))


def _file_inventory_check(name: str, probe: _PathProbe) -> DoctorCheck:
    """Report a file's presence/size while flagging symlinks or inaccessible paths."""
    if probe.error is not None:
        return DoctorCheck(name, "FAIL", f"inaccessible: {probe.error}")
    if probe.is_link:
        return DoctorCheck(name, "FAIL", "symlink/junction (refused)")
    return DoctorCheck(name, "INFO", _describe_probe(probe))


def run_doctor(trial_dir: Path, *, allowlisted_logs_only: bool = False) -> DoctorReport:
    """Run read-only runtime and trial folder health checks without mutating trial_dir."""
    checks: list[DoctorCheck] = _runtime_checks()

    try:
        if is_link(trial_dir):
            checks.append(DoctorCheck("trial_dir", "WARN", f"{trial_dir} is a symlink or junction"))
        dir_exists = trial_dir.exists()
        dir_is_dir = trial_dir.is_dir() if dir_exists else False
    except OSError as error:
        checks.append(DoctorCheck("trial_dir", "FAIL", f"{trial_dir} is inaccessible: {error}"))
        return DoctorReport(trial_dir=trial_dir, checks=tuple(checks))

    if not dir_exists:
        checks.append(DoctorCheck("trial_dir", "FAIL", f"{trial_dir} does not exist"))
        return DoctorReport(trial_dir=trial_dir, checks=tuple(checks))
    if not dir_is_dir:
        checks.append(DoctorCheck("trial_dir", "FAIL", f"{trial_dir} is not a directory"))
        return DoctorReport(trial_dir=trial_dir, checks=tuple(checks))

    checks.append(DoctorCheck("trial_dir", "OK", f"{trial_dir} exists (directory)"))

    # Disk space check
    try:
        usage = shutil.disk_usage(trial_dir)
        disk_status: CheckStatus = "WARN" if usage.free < LOW_DISK_BYTES else "OK"
        disk_note = " (low free space)" if disk_status == "WARN" else ""
        checks.append(
            DoctorCheck(
                "disk_space",
                disk_status,
                f"free={_format_bytes(usage.free)} used={_format_bytes(usage.used)} "
                f"total={_format_bytes(usage.total)}{disk_note}",
            )
        )
    except OSError as error:
        checks.append(DoctorCheck("disk_space", "WARN", f"unavailable: {error}"))

    # Permissions and ownership
    db_path = trial_dir / DATABASE
    wal_path = trial_dir / f"{DATABASE}-wal"
    shm_path = trial_dir / f"{DATABASE}-shm"
    key_path = trial_dir / KEY
    restoring_path = trial_dir / RESTORING
    restoring_part_path = trial_dir / RESTORING_PART
    logs_dir = trial_dir / LOG_DIR_NAME

    checks.append(_inspect_permissions("trial_dir", trial_dir, is_dir=True))
    checks.append(_inspect_permissions("till.key", key_path, is_dir=False, private_file=True))
    checks.append(_inspect_permissions("till.db", db_path, is_dir=False))
    checks.append(_inspect_permissions("logs", logs_dir, is_dir=True))

    # Lock status (read-only)
    checks.append(_probe_lock_readonly(trial_dir))

    # Probe trial folder files before emitting repair advice so active restore markers take precedence.
    db_probe = _probe_path(db_path)
    wal_probe = _probe_path(wal_path)
    shm_probe = _probe_path(shm_path)
    key_probe = _probe_path(key_path)
    restoring_probe = _probe_path(restoring_path)
    restoring_part_probe = _probe_path(restoring_part_path)
    logs_probe = _probe_path(logs_dir)

    restore_active = restoring_probe.exists or restoring_probe.is_link
    if restoring_probe.error is not None:
        checks.append(DoctorCheck("files.till.restoring", "FAIL", f"inaccessible: {restoring_probe.error}"))
    elif restore_active:
        checks.append(
            DoctorCheck(
                "files.till.restoring",
                "FAIL",
                f"present ({_describe_probe(restoring_probe)}); unfinished restore blocks startup — "
                "run napos --resume DIR and keep all files in place (do not move, remove, or replace files)",
            )
        )
    else:
        checks.append(DoctorCheck("files.till.restoring", "OK", "absent"))

    if restoring_part_probe.error is not None:
        checks.append(DoctorCheck("files.till.restoring.part", "WARN", f"inaccessible: {restoring_part_probe.error}"))
    elif restoring_part_probe.exists or restoring_part_probe.is_link:
        checks.append(
            DoctorCheck(
                "files.till.restoring.part",
                "WARN",
                f"present ({_describe_probe(restoring_part_probe)}); interrupted restore staging folder",
            )
        )

    db_present = db_probe.exists and not db_probe.is_link and db_probe.error is None
    db_missing = not db_probe.exists and not db_probe.is_link and db_probe.error is None
    db_size = db_probe.stat_result.st_size if db_probe.stat_result is not None else 0
    wal_present = wal_probe.exists and not wal_probe.is_link and wal_probe.error is None
    wal_size = wal_probe.stat_result.st_size if wal_probe.stat_result is not None else 0
    key_present = key_probe.exists and not key_probe.is_link and key_probe.error is None
    key_missing = not key_probe.exists and not key_probe.is_link and key_probe.error is None
    key_size = key_probe.stat_result.st_size if key_probe.stat_result is not None else 0

    # Matches services/till.py:_open_locked: empty till.db with no WAL and a missing or 0-byte key
    # is an interrupted first start before anything was encrypted, which startup recovers automatically.
    interrupted_first_start = (
        not restore_active
        and db_present
        and db_probe.is_file
        and db_size == 0
        and not wal_present
        and wal_probe.error is None
        and not wal_probe.is_link
        and (key_missing or (key_present and key_probe.is_file and key_size == 0))
    )

    # Database header and key/DB/WAL startup consistency (never reading till.key bytes)
    if interrupted_first_start:
        key_state = f"empty {KEY}" if key_present else f"no {KEY}"
        checks.append(
            DoctorCheck(
                "database.header",
                "WARN",
                f"{DATABASE} is empty (0 bytes) with no {DATABASE}-wal and {key_state} "
                "(recoverable interrupted first start; napos --trial DIR will initialize a fresh till)",
            )
        )
    else:
        checks.append(_inspect_db_header(db_path))

    if key_probe.error is not None:
        checks.append(DoctorCheck("files.till.key", "FAIL", f"inaccessible: {key_probe.error}"))
    elif key_probe.is_link:
        checks.append(DoctorCheck("files.till.key", "FAIL", "symlink/junction (refused)"))
    elif interrupted_first_start:
        if key_present:
            checks.append(
                DoctorCheck(
                    "files.till.key",
                    "WARN",
                    f"empty (0 bytes) beside empty {DATABASE} with no WAL "
                    "(recoverable interrupted first start; napos --trial DIR will replace it)",
                )
            )
        else:
            checks.append(
                DoctorCheck(
                    "files.till.key",
                    "WARN",
                    f"missing beside empty {DATABASE} with no WAL "
                    "(recoverable interrupted first start; napos --trial DIR will create a new key)",
                )
            )
    elif key_present and key_probe.stat_result is not None:
        if key_size != EXPECTED_KEY_BYTES:
            restore_note = (
                "; unfinished restore in progress — run napos --resume DIR without moving files"
                if restore_active
                else ""
            )
            checks.append(
                DoctorCheck(
                    "files.till.key",
                    "FAIL",
                    f"unexpected size ({key_size} bytes; expected {EXPECTED_KEY_BYTES} bytes){restore_note}",
                )
            )
        else:
            checks.append(DoctorCheck("files.till.key", "OK", f"present ({_format_bytes(key_size)})"))
    elif db_present:
        if restore_active:
            checks.append(
                DoctorCheck(
                    "files.till.key",
                    "FAIL",
                    f"missing beside {DATABASE} (unfinished restore in progress; "
                    "run napos --resume DIR without moving files)",
                )
            )
        else:
            checks.append(
                DoctorCheck(
                    "files.till.key",
                    "FAIL",
                    f"missing beside {DATABASE} (restore {KEY} from recovery key)",
                )
            )
    elif restore_active:
        checks.append(
            DoctorCheck(
                "files.till.key",
                "INFO",
                "missing (unfinished restore in progress; run napos --resume DIR without moving files)",
            )
        )
    else:
        checks.append(DoctorCheck("files.till.key", "INFO", "missing (uninitialized folder)"))

    if restore_active:
        checks.append(
            DoctorCheck(
                "database.consistency",
                "INFO",
                f"deferred while {RESTORING} is present (run napos --resume DIR without moving or removing files)",
            )
        )
    elif interrupted_first_start:
        checks.append(
            DoctorCheck(
                "database.consistency",
                "WARN",
                f"recoverable interrupted first start (empty {DATABASE}, no {DATABASE}-wal, and no written {KEY}); "
                "safe to start with napos --trial DIR",
            )
        )
    else:
        wal_aside = (
            f"first move {DATABASE}-wal and {DATABASE}-shm to another folder, and keep them: they may hold sales"
        )
        if db_present and db_probe.is_file and db_size == 0 and wal_present:
            checks.append(
                DoctorCheck(
                    "database.consistency",
                    "FAIL",
                    f"{DATABASE} is empty (0 bytes) while {DATABASE}-wal is present; startup refuses to open to protect "
                    f"sales. Restore {DATABASE} from a backup, but {wal_aside}.",
                )
            )
        if db_missing and wal_present and wal_size > 0:
            checks.append(
                DoctorCheck(
                    "database.consistency",
                    "FAIL",
                    f"{DATABASE} is missing while {DATABASE}-wal is non-empty ({_format_bytes(wal_size)}); startup "
                    f"refuses to open to protect sales. Restore {DATABASE} from a backup, but {wal_aside}.",
                )
            )
        if db_missing and key_present:
            checks.append(
                DoctorCheck(
                    "database.consistency",
                    "FAIL",
                    f"{DATABASE} is missing beside {KEY}; startup refuses to start a new ledger beside an existing key. "
                    f"Restore {DATABASE} from a backup, or remove {KEY} only to start a new trial.",
                )
            )

    checks.append(_file_inventory_check("files.till.db", db_probe))
    checks.append(_file_inventory_check("files.till.db-wal", wal_probe))
    checks.append(_file_inventory_check("files.till.db-shm", shm_probe))

    # Logs directory inventory (read-only)
    if logs_probe.error is not None:
        checks.append(DoctorCheck("files.logs", "FAIL", f"inaccessible: {logs_probe.error}"))
    elif logs_probe.is_link:
        checks.append(DoctorCheck("files.logs", "FAIL", "logs/ is a symlink or junction (skipped)"))
    elif not logs_probe.exists:
        checks.append(DoctorCheck("files.logs", "INFO", "missing"))
    elif not logs_probe.is_dir:
        checks.append(DoctorCheck("files.logs", "FAIL", "logs is not a directory"))
    else:
        try:
            entries = sorted(logs_dir.iterdir(), key=lambda p: p.name)
            if not entries:
                checks.append(DoctorCheck("files.logs", "INFO", "empty directory"))
            elif allowlisted_logs_only:
                allowed_summaries = [
                    f"{entry.name} ({_describe_file(entry)})"
                    for entry in entries
                    if ALLOWED_LOG_NAME_RE.match(entry.name)
                ]
                omitted_count = len(entries) - len(allowed_summaries)
                if omitted_count:
                    noun = "entry" if omitted_count == 1 else "entries"
                    omitted_note = f"{omitted_count} non-allowlisted {noun} omitted"
                    summary = (
                        f"{', '.join(allowed_summaries)}; {omitted_note}"
                        if allowed_summaries
                        else f"no allowlisted log files ({omitted_note})"
                    )
                else:
                    summary = ", ".join(allowed_summaries)
                checks.append(DoctorCheck("files.logs", "OK", summary))
            else:
                summary = ", ".join(f"{entry.name} ({_describe_file(entry)})" for entry in entries)
                checks.append(DoctorCheck("files.logs", "OK", summary))
        except OSError as error:
            checks.append(DoctorCheck("files.logs", "WARN", f"could not list logs/: {error}"))

    return DoctorReport(trial_dir=trial_dir, checks=tuple(checks))


def format_doctor_report(report: DoctorReport) -> str:
    """Format a DoctorReport as readable plain text."""
    lines = [f"napos doctor: {report.trial_dir}"]
    for check in report.checks:
        lines.append(f"[{check.status:4}] {check.name}: {check.detail}")
    overall = "HEALTHY" if report.healthy else "UNHEALTHY"
    lines.append(f"Summary: {overall}")
    return "\n".join(lines) + "\n"


def _is_inside_directory(candidate: Path, directory: Path) -> bool:
    """Return True if candidate resolves to directory or anywhere inside directory."""
    resolved_dir = directory.resolve(strict=False)
    resolved_candidate = candidate.resolve(strict=False)
    return resolved_candidate == resolved_dir or resolved_candidate.is_relative_to(resolved_dir)


def _resolve_bundle_output_path(trial_dir: Path, output_path: Path) -> Path:
    """Validate and resolve output_path so parent creation never traverses inside trial_dir."""
    if is_link(output_path):
        raise ValueError(f"Refusing to write support bundle to a symlink or junction: {output_path}")
    normalized_output = Path(os.path.normpath(os.path.abspath(output_path)))
    if is_link(normalized_output):
        raise ValueError(f"Refusing to write support bundle to a symlink or junction: {output_path}")
    if output_path.exists() and output_path.is_dir():
        raise ValueError(f"Output path is a directory, not a file: {output_path}")
    resolved_output = output_path.resolve(strict=False)
    if is_link(resolved_output):
        raise ValueError(f"Refusing to write support bundle to a symlink or junction: {output_path}")
    if resolved_output.exists() and resolved_output.is_dir():
        raise ValueError(f"Output path is a directory, not a file: {output_path}")
    if _is_inside_directory(resolved_output, trial_dir):
        raise ValueError(f"Refusing to write support bundle inside the trial directory: {output_path}")
    return resolved_output


def _open_staged_zip(target_path: Path) -> tuple[Path, int]:
    """Exclusively create a private temporary file beside target_path for staged publication."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    for _ in range(32):
        candidate = target_path.parent / f".{target_path.name}.{os.urandom(8).hex()}.tmp"
        try:
            fd = os.open(candidate, flags, 0o600)
        except FileExistsError:
            continue
        return candidate, fd
    raise OSError(f"Could not create temporary support bundle beside {target_path}")


def _ensure_private_staged_file(staged_path: Path, fd: int) -> None:
    """Establish and verify owner-only permissions on staged_path before writing diagnostic data."""
    restrict_file(staged_path)
    if os.name == "nt":
        if is_link(staged_path):
            raise OSError(f"{staged_path} is a link; refusing to write support bundle")
        owner = windows_owner_sid(staged_path)
        if owner is None:
            raise PermissionError(
                f"Could not verify owner-only ACL on {staged_path}: volume does not support security descriptors"
            )
        if owned_by_another_windows_user(staged_path):
            raise PermissionError(f"Refusing to write support bundle to file owned by another user: {staged_path}")
        return

    mode = stat.S_IMODE(os.fstat(fd).st_mode)
    if mode & 0o077:
        raise PermissionError(
            f"Could not verify owner-only permissions on {staged_path} (mode {mode:04o}; expected 0600)"
        )


def _read_sanitized_log(
    fd: int,
    *,
    max_bytes: int,
) -> tuple[bytes, int, bool]:
    """Read up to max_bytes from fd and return (sanitized_utf8_bytes, bytes_read, truncated).

    Incomplete lines exceeding _MAX_LOG_LINE_CHARS or cut off at the max_bytes truncation
    boundary are omitted conservatively so secrets split across chunk or truncation
    boundaries cannot bypass complete-pattern redaction.
    """
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    output = bytearray()
    bytes_read = 0
    truncated = False
    pending = ""
    skipping_overlong = False

    while True:
        remaining = max_bytes - bytes_read
        read_size = min(_STREAM_CHUNK_BYTES, remaining + 1)
        raw_chunk = os.read(fd, read_size)
        if not raw_chunk:
            break
        if len(raw_chunk) > remaining:
            raw_chunk = raw_chunk[:remaining]
            truncated = True
        bytes_read += len(raw_chunk)
        if raw_chunk:
            text = decoder.decode(raw_chunk, final=False)
            if skipping_overlong:
                newline_pos = text.find("\n")
                if newline_pos == -1:
                    text = ""
                else:
                    text = text[newline_pos + 1 :]
                    skipping_overlong = False
            if text:
                pending += text
                while True:
                    newline_pos = pending.find("\n")
                    if newline_pos == -1:
                        if len(pending) > _MAX_LOG_LINE_CHARS:
                            output.extend(_OVERLONG_LINE_NOTICE.encode("utf-8"))
                            pending = ""
                            skipping_overlong = True
                        break
                    line = pending[: newline_pos + 1]
                    pending = pending[newline_pos + 1 :]
                    if len(line) > _MAX_LOG_LINE_CHARS:
                        output.extend(_OVERLONG_LINE_NOTICE.encode("utf-8"))
                    else:
                        output.extend(sanitize_text(line).encode("utf-8"))
        if truncated:
            break

    if not truncated:
        trailing = decoder.decode(b"", final=True)
        if not skipping_overlong:
            pending += trailing
            if pending:
                if len(pending) > _MAX_LOG_LINE_CHARS:
                    output.extend(_OVERLONG_LINE_NOTICE.encode("utf-8"))
                else:
                    output.extend(sanitize_text(pending).encode("utf-8"))
    else:
        notice = _TRUNCATION_NOTICE.lstrip("\n") if not output else _TRUNCATION_NOTICE
        output.extend(notice.encode("utf-8"))

    return bytes(output), bytes_read, truncated


def create_support_bundle(
    trial_dir: Path,
    output_path: Path,
    *,
    max_file_bytes: int = MAX_BUNDLE_FILE_BYTES,
    max_total_bytes: int = MAX_BUNDLE_TOTAL_BYTES,
) -> SupportBundleResult:
    """Create a redacted ZIP archive containing doctor.txt and allowlisted logs from trial_dir/logs."""
    if not trial_dir.exists() or not trial_dir.is_dir():
        raise ValueError(f"Trial directory does not exist or is not a directory: {trial_dir}")

    target_path = _resolve_bundle_output_path(trial_dir, output_path)

    report = run_doctor(trial_dir, allowlisted_logs_only=True)
    doctor_text = sanitize_text(format_doctor_report(report))

    logs_dir = trial_dir / LOG_DIR_NAME
    included: list[str] = ["doctor.txt"]
    skipped: list[str] = []
    log_entries: list[Path] = []

    logs_probe = _probe_path(logs_dir)
    if logs_probe.error is not None:
        skipped.append(f"{LOG_DIR_NAME} (inaccessible: {logs_probe.error})")
    elif logs_probe.is_link:
        skipped.append(f"{LOG_DIR_NAME} (symlink/junction)")
    elif logs_probe.is_dir:
        try:
            log_entries = sorted(logs_dir.iterdir(), key=lambda p: p.name)
        except OSError as error:
            skipped.append(f"{LOG_DIR_NAME} (unreadable: {error})")

    staged_path, staged_fd = _open_staged_zip(target_path)
    total_log_bytes = 0
    read_flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        with os.fdopen(staged_fd, "wb") as raw_file:
            _ensure_private_staged_file(staged_path, raw_file.fileno())
            with zipfile.ZipFile(raw_file, mode="w", compression=zipfile.ZIP_DEFLATED) as archive:
                archive.writestr("doctor.txt", doctor_text.encode("utf-8"))
                for entry in log_entries:
                    entry_probe = _probe_path(entry)
                    if entry_probe.error is not None:
                        skipped.append(f"{LOG_DIR_NAME}/{entry.name} (inaccessible: {entry_probe.error})")
                        continue
                    if entry_probe.is_link:
                        skipped.append(f"{LOG_DIR_NAME}/{entry.name} (symlink/junction)")
                        continue
                    if not ALLOWED_LOG_NAME_RE.match(entry.name):
                        skipped.append(f"{LOG_DIR_NAME}/{entry.name} (not allowlisted)")
                        continue
                    if not entry_probe.is_file:
                        skipped.append(f"{LOG_DIR_NAME}/{entry.name} (not a regular file)")
                        continue
                    remaining_total = max_total_bytes - total_log_bytes
                    if remaining_total <= 0:
                        skipped.append(f"{LOG_DIR_NAME}/{entry.name} (aggregate size limit reached)")
                        continue
                    try:
                        entry_fd = os.open(entry, read_flags)
                    except OSError as error:
                        skipped.append(f"{LOG_DIR_NAME}/{entry.name} (unreadable: {error})")
                        continue
                    try:
                        entry_stat = os.fstat(entry_fd)
                        if not stat.S_ISREG(entry_stat.st_mode):
                            skipped.append(f"{LOG_DIR_NAME}/{entry.name} (not a regular file)")
                            continue
                        if entry_stat.st_nlink != 1:
                            skipped.append(f"{LOG_DIR_NAME}/{entry.name} (hard-linked file)")
                            continue
                        sanitized_bytes, bytes_read, _truncated = _read_sanitized_log(
                            entry_fd,
                            max_bytes=min(max_file_bytes, remaining_total),
                        )
                    except OSError as error:
                        skipped.append(f"{LOG_DIR_NAME}/{entry.name} (unreadable: {error})")
                        continue
                    finally:
                        os.close(entry_fd)

                    arcname = f"{LOG_DIR_NAME}/{entry.name}"
                    archive.writestr(arcname, sanitized_bytes)
                    total_log_bytes += bytes_read
                    included.append(arcname)

        if is_link(target_path):
            raise ValueError(f"Refusing to write support bundle to a symlink or junction: {output_path}")
        if target_path.exists() and target_path.is_dir():
            raise ValueError(f"Output path is a directory, not a file: {output_path}")
        os.replace(staged_path, target_path)
    except BaseException:
        with suppress(OSError):
            staged_path.unlink(missing_ok=True)
        raise

    restrict_file(target_path)

    return SupportBundleResult(output_path=output_path, entries=tuple(included), skipped=tuple(skipped))
