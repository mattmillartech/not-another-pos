"""Read-only trial folder health checks (--doctor) and redacted log export (--support-bundle).

Uses only Python's standard library alongside existing project dependencies so operators
can inspect a till folder or collect support archives over SSH or on read-only volumes
without mutating the folder or leaking secrets.
"""

from __future__ import annotations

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
from .data.permissions import is_link, owned_by_another_windows_user, try_to_restrict, windows_owner_sid
from .diagnostics import LOG_DIR_NAME, sanitize_text
from .services.till import DATABASE, KEY, RESTORING

SQLITE_PLAINTEXT_HEADER = b"SQLite format 3\x00"
EXPECTED_KEY_BYTES = 32
LOW_DISK_BYTES = 50 * 1024 * 1024  # 50 MiB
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


def _inspect_permissions(
    label: str,
    path: Path,
    *,
    is_dir: bool,
    private_file: bool = False,
) -> DoctorCheck:
    """Inspect permissions and ownership of a path without modifying it."""
    if is_link(path):
        return DoctorCheck(f"permissions.{label}", "FAIL", "symlink or junction (refused)")
    if not path.exists():
        return DoctorCheck(f"permissions.{label}", "INFO", "missing")

    try:
        st = os.lstat(path)
    except OSError as error:
        return DoctorCheck(f"permissions.{label}", "FAIL", f"stat failed: {error}")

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
    if is_link(db_path):
        return DoctorCheck("database.header", "FAIL", "till.db is a symlink or junction (not read)")
    if not db_path.exists():
        return DoctorCheck("database.header", "INFO", "till.db not present")
    if not db_path.is_file():
        return DoctorCheck("database.header", "FAIL", "till.db is not a regular file")
    try:
        size = db_path.stat().st_size
    except OSError as error:
        return DoctorCheck("database.header", "FAIL", f"could not stat till.db: {error}")
    if size == 0:
        return DoctorCheck("database.header", "FAIL", "till.db is empty (0 bytes)")

    try:
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(db_path, flags)
        try:
            header = os.read(fd, 16)
        finally:
            os.close(fd)
    except OSError as error:
        return DoctorCheck("database.header", "FAIL", f"could not read till.db header: {error}")

    if len(header) < 16:
        return DoctorCheck("database.header", "FAIL", f"till.db truncated ({len(header)} bytes)")
    if header == SQLITE_PLAINTEXT_HEADER:
        return DoctorCheck("database.header", "FAIL", "plain SQLite header detected (unencrypted)")
    return DoctorCheck("database.header", "OK", "encrypted (non-plaintext 16-byte header)")


def _probe_lock_readonly(trial_dir: Path) -> DoctorCheck:
    """Probe till.lock read-only if it already exists, never creating files or .ask markers."""
    lock_path = trial_dir / LOCK
    if is_link(lock_path):
        return DoctorCheck("lock", "FAIL", f"{LOCK} is a symlink or junction (not probed)")
    if not lock_path.exists():
        return DoctorCheck("lock", "OK", f"unlocked ({LOCK} not present)")
    if not lock_path.is_file():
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


def _describe_file(path: Path) -> str:
    """Return a read-only presence and size summary for a file or directory."""
    if is_link(path):
        return "symlink/junction"
    if not path.exists():
        return "missing"
    try:
        st = os.lstat(path)
    except OSError as error:
        return f"unreadable ({error})"
    if stat.S_ISDIR(st.st_mode):
        return "directory"
    return f"present ({_format_bytes(st.st_size)})"


def run_doctor(trial_dir: Path) -> DoctorReport:
    """Run read-only runtime and trial folder health checks without mutating trial_dir."""
    checks: list[DoctorCheck] = _runtime_checks()

    if is_link(trial_dir):
        checks.append(DoctorCheck("trial_dir", "WARN", f"{trial_dir} is a symlink or junction"))

    if not trial_dir.exists():
        checks.append(DoctorCheck("trial_dir", "FAIL", f"{trial_dir} does not exist"))
        return DoctorReport(trial_dir=trial_dir, checks=tuple(checks))
    if not trial_dir.is_dir():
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

    # Database header and key/DB consistency (never reading till.key bytes)
    checks.append(_inspect_db_header(db_path))

    db_present = not is_link(db_path) and db_path.exists()
    key_is_link = is_link(key_path)
    key_present = not key_is_link and key_path.exists()
    if key_is_link:
        checks.append(DoctorCheck("files.till.key", "FAIL", "symlink/junction (refused)"))
    elif key_present:
        try:
            key_size = os.lstat(key_path).st_size
            if key_size != EXPECTED_KEY_BYTES:
                checks.append(
                    DoctorCheck(
                        "files.till.key",
                        "FAIL",
                        f"unexpected size ({key_size} bytes; expected {EXPECTED_KEY_BYTES} bytes)",
                    )
                )
            else:
                checks.append(DoctorCheck("files.till.key", "OK", f"present ({_format_bytes(key_size)})"))
        except OSError as error:
            checks.append(DoctorCheck("files.till.key", "FAIL", f"stat failed: {error}"))
    elif db_present:
        checks.append(
            DoctorCheck(
                "files.till.key",
                "FAIL",
                "missing beside till.db (restore till.key from recovery key)",
            )
        )
    else:
        checks.append(DoctorCheck("files.till.key", "INFO", "missing (uninitialized folder)"))

    checks.append(DoctorCheck("files.till.db", "INFO", _describe_file(db_path)))
    checks.append(DoctorCheck("files.till.db-wal", "INFO", _describe_file(wal_path)))
    checks.append(DoctorCheck("files.till.db-shm", "INFO", _describe_file(shm_path)))

    if restoring_path.exists() or is_link(restoring_path):
        checks.append(
            DoctorCheck(
                "files.till.restoring",
                "FAIL",
                f"present ({_describe_file(restoring_path)}); unfinished restore blocks startup",
            )
        )
    else:
        checks.append(DoctorCheck("files.till.restoring", "OK", "absent"))

    if restoring_part_path.exists() or is_link(restoring_part_path):
        checks.append(
            DoctorCheck(
                "files.till.restoring.part",
                "WARN",
                f"present ({_describe_file(restoring_part_path)}); interrupted restore staging folder",
            )
        )

    # Logs directory inventory (read-only)
    if is_link(logs_dir):
        checks.append(DoctorCheck("files.logs", "FAIL", "logs/ is a symlink or junction (skipped)"))
    elif not logs_dir.exists():
        checks.append(DoctorCheck("files.logs", "INFO", "missing"))
    elif not logs_dir.is_dir():
        checks.append(DoctorCheck("files.logs", "FAIL", "logs is not a directory"))
    else:
        try:
            entries = sorted(logs_dir.iterdir(), key=lambda p: p.name)
            if not entries:
                checks.append(DoctorCheck("files.logs", "INFO", "empty directory"))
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


def _read_regular_file_utf8(path: Path) -> str:
    """Read a regular file without following symlinks and decode as UTF-8."""
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        chunks: list[bytes] = []
        while True:
            chunk = os.read(fd, 65_536)
            if not chunk:
                break
            chunks.append(chunk)
    finally:
        os.close(fd)
    return b"".join(chunks).decode("utf-8", errors="replace")


def create_support_bundle(trial_dir: Path, output_path: Path) -> SupportBundleResult:
    """Create a redacted ZIP archive containing doctor.txt and allowlisted logs from trial_dir/logs."""
    if not trial_dir.exists() or not trial_dir.is_dir():
        raise ValueError(f"Trial directory does not exist or is not a directory: {trial_dir}")

    if is_link(output_path):
        raise ValueError(f"Refusing to write support bundle to a symlink or junction: {output_path}")
    if output_path.exists() and output_path.is_dir():
        raise ValueError(f"Output path is a directory, not a file: {output_path}")
    if _is_inside_directory(output_path, trial_dir):
        raise ValueError(f"Refusing to write support bundle inside the trial directory: {output_path}")

    report = run_doctor(trial_dir)
    doctor_text = sanitize_text(format_doctor_report(report))

    logs_dir = trial_dir / LOG_DIR_NAME
    log_payloads: list[tuple[str, str]] = []
    skipped: list[str] = []

    if is_link(logs_dir):
        skipped.append(f"{LOG_DIR_NAME} (symlink/junction)")
    elif logs_dir.is_dir():
        for entry in sorted(logs_dir.iterdir(), key=lambda p: p.name):
            if is_link(entry):
                skipped.append(f"{LOG_DIR_NAME}/{entry.name} (symlink/junction)")
                continue
            if not ALLOWED_LOG_NAME_RE.match(entry.name):
                skipped.append(f"{LOG_DIR_NAME}/{entry.name} (not allowlisted)")
                continue
            if not entry.is_file():
                skipped.append(f"{LOG_DIR_NAME}/{entry.name} (not a regular file)")
                continue
            try:
                raw_text = _read_regular_file_utf8(entry)
            except OSError as error:
                skipped.append(f"{LOG_DIR_NAME}/{entry.name} (unreadable: {error})")
                continue
            log_payloads.append((f"{LOG_DIR_NAME}/{entry.name}", sanitize_text(raw_text)))

    output_path.parent.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        fd = os.open(output_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
        with (
            os.fdopen(fd, "wb") as raw_file,
            zipfile.ZipFile(raw_file, mode="w", compression=zipfile.ZIP_DEFLATED) as archive,
        ):
            archive.writestr("doctor.txt", doctor_text.encode("utf-8"))
            for arcname, sanitized_content in log_payloads:
                archive.writestr(arcname, sanitized_content.encode("utf-8"))
    else:
        with zipfile.ZipFile(output_path, mode="w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("doctor.txt", doctor_text.encode("utf-8"))
            for arcname, sanitized_content in log_payloads:
                archive.writestr(arcname, sanitized_content.encode("utf-8"))

    try_to_restrict(output_path)

    included = ("doctor.txt", *(arcname for arcname, _ in log_payloads))
    return SupportBundleResult(output_path=output_path, entries=included, skipped=tuple(skipped))
