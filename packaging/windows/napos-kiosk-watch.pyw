"""Supervise the packaged Windows kiosk till and restart it after a crash."""

from __future__ import annotations

import ctypes
import os
import re
import stat
import subprocess
import sys
import time
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path

RESTART_DELAY_SECONDS = 3.0
# 0 is the till closed by hand. 3 is `napos` saying it could not start (its folder is already open or
# its key file is missing), after showing why in a window: starting it again would only show that
# window over and over. Every other code is a crash, 1 included, which Task Manager's End task gives.
FINAL_EXITS = (0, 3)
QUICK_RUN_SECONDS = 60.0  # a till that ends sooner than this after starting never got to trading
MAX_QUICK_RUNS = 5  # in a row; the default start limit burst of systemd
LOG_DIR_NAME = "logs"
SUPERVISOR_LOG_NAME = "supervisor.log"
MAX_LOG_BYTES = 262_144  # 256 KiB per file
BACKUP_COUNT = 2
_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")
_SYSTEM = "S-1-5-18"
_ADMINISTRATORS = "S-1-5-32-544"
_EVERYBODY = ("S-1-1-0", "S-1-5-11", "S-1-5-32-545")

_last_log_dir: Path | None = None


def _run_windows_tool(tool: str, *arguments: str) -> str:
    program = os.path.join(os.environ.get("SYSTEMROOT", r"C:\Windows"), "System32", tool)
    completed = subprocess.run(
        [program, *arguments],
        check=True,
        capture_output=True,
        timeout=30,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return (completed.stdout or b"").decode(errors="replace")


def _is_link(path: Path) -> bool:
    """Whether `path` is a symlink or a Windows NTFS directory junction."""
    return path.is_symlink() or bool(getattr(path, "is_junction", lambda: False)())


def _fallback_windows_acl(path: Path, grant: str) -> None:
    if _is_link(path):
        return
    found = re.search(r'"(S-1-[0-9-]+)"', _run_windows_tool("whoami.exe", "/user", "/fo", "csv", "/nh"))
    if not found:
        return
    who = dict.fromkeys((found[1], _SYSTEM, _ADMINISTRATORS))
    _run_windows_tool(
        "icacls.exe", str(path), "/inheritance:r", "/grant:r", *(f"*{account}:{grant}" for account in who)
    )
    with suppress(OSError, subprocess.SubprocessError):
        _run_windows_tool("icacls.exe", str(path), "/remove:g", *(f"*{group}" for group in _EVERYBODY))


def _restrict_path(path: Path, *, is_dir: bool) -> None:
    """Restrict a log directory or file to the till user; stays self-contained if napos cannot import."""
    if _is_link(path):
        return
    with suppress(ImportError, OSError):
        from napos.data.permissions import restrict_dir, restrict_file

        if is_dir:
            restrict_dir(path)
        else:
            restrict_file(path)
        return

    with suppress(OSError, subprocess.SubprocessError):
        if os.name == "nt":
            _fallback_windows_acl(path, "(OI)(CI)(F)" if is_dir else "(F)")
        elif not _is_link(path):
            os.chmod(path, 0o700 if is_dir else 0o600)


def _fallback_log_dir() -> Path:
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA")
        root = Path(base) if base else Path.home() / "AppData" / "Local"
        return root / "napos" / LOG_DIR_NAME
    xdg_state = os.environ.get("XDG_STATE_HOME", "").strip()
    if xdg_state:
        candidate = Path(xdg_state)
        if candidate.is_absolute():
            return candidate / "napos" / LOG_DIR_NAME
    return Path.home() / ".local" / "state" / "napos" / LOG_DIR_NAME


def _trial_dir_from_args(args: list[str]) -> Path | None:
    for index, arg in enumerate(args):
        if arg == "--trial" and index + 1 < len(args):
            raw = args[index + 1]
        elif arg.startswith("--trial="):
            raw = arg.split("=", 1)[1]
        else:
            continue
        if not raw:
            return None
        if os.name != "nt" and _WINDOWS_DRIVE_RE.match(raw):
            return None
        return Path(raw)
    return None


def resolve_log_dir(args: list[str]) -> Path:
    """Resolve the supervisor log folder from CLI arguments, falling back to a user-private folder."""
    trial_dir = _trial_dir_from_args(args)
    if trial_dir is not None:
        return trial_dir / LOG_DIR_NAME
    return _fallback_log_dir()


def _rotate_if_needed(log_file: Path, *, max_bytes: int, backup_count: int) -> None:
    if _is_link(log_file):
        raise OSError(f"{log_file} is a link; its target is left alone")
    try:
        info = log_file.lstat()
    except FileNotFoundError:
        return
    if not stat.S_ISREG(info.st_mode):
        raise OSError(f"{log_file} is not a regular file")
    if max_bytes <= 0 or info.st_size < max_bytes:
        return

    if backup_count <= 0:
        log_file.unlink(missing_ok=True)
        return

    for index in range(1, backup_count + 1):
        backup = log_file.with_name(f"{log_file.name}.{index}")
        if _is_link(backup):
            raise OSError(f"{backup} is a link")
        try:
            mode = backup.lstat().st_mode
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(mode):
            raise OSError(f"{backup} is not a regular file")

    oldest = log_file.with_name(f"{log_file.name}.{backup_count}")
    if _is_link(oldest):
        raise OSError(f"{oldest} is a link; its target is left alone")
    oldest.unlink(missing_ok=True)
    for step in range(backup_count - 1, 0, -1):
        source = log_file.with_name(f"{log_file.name}.{step}")
        target = log_file.with_name(f"{log_file.name}.{step + 1}")
        if _is_link(source) or _is_link(target):
            raise OSError(f"rotation path for {log_file} is a link; its target is left alone")
        if source.exists():
            os.replace(source, target)
            _restrict_path(target, is_dir=False)
    first_backup = log_file.with_name(f"{log_file.name}.1")
    if _is_link(first_backup):
        raise OSError(f"{first_backup} is a link; its target is left alone")
    os.replace(log_file, first_backup)
    _restrict_path(first_backup, is_dir=False)


def record_crash_exit(
    log_dir: Path,
    *,
    exit_code: int,
    run_seconds: float,
    quick_restarts: int,
    action: str,
    max_bytes: int = MAX_LOG_BYTES,
    backup_count: int = BACKUP_COUNT,
) -> Path | None:
    """Append one bounded crash-exit record to the restricted supervisor log file."""
    try:
        if _is_link(log_dir.parent) or _is_link(log_dir):
            return None
        log_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        if _is_link(log_dir.parent) or _is_link(log_dir):
            return None
        _restrict_path(log_dir, is_dir=True)
        log_file = log_dir / SUPERVISOR_LOG_NAME
        if _is_link(log_file):
            return None
        _rotate_if_needed(log_file, max_bytes=max_bytes, backup_count=backup_count)
        if _is_link(log_file):
            return None
        timestamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
        line = (
            f"{timestamp} exit_code={exit_code} run_seconds={run_seconds:.1f} "
            f"quick_restarts={quick_restarts}/{MAX_QUICK_RUNS} action={action}\n"
        )
        if os.name != "nt":
            flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
            fd = os.open(log_file, flags, 0o600)
            try:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    raise OSError(f"{log_file} is not a regular file")
                handle = os.fdopen(fd, "a", encoding="utf-8")
            except BaseException:
                os.close(fd)
                raise
            with handle:
                handle.write(line)
        else:
            with open(log_file, "a", encoding="utf-8") as handle:
                if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                    return None
                handle.write(line)
        _restrict_path(log_file, is_dir=False)
        return log_file
    except OSError:
        return None


def give_up_message(log_dir: Path | None = None) -> str:
    """Build the error dialog text shown after repeated quick startup failures."""
    folder = log_dir if log_dir is not None else _last_log_dir
    base = "The till keeps stopping as it starts. Restart the computer, or install it again."
    if folder is None:
        return base
    return f"{base}\n\nLogs folder: {folder}"


def give_up(log_dir: Path | None = None) -> None:
    if sys.platform == "win32":
        message = give_up_message(log_dir)
        ctypes.windll.user32.MessageBoxW(None, message, "Not Another POS", 0x10)  # MB_ICONERROR


def supervise(
    args: list[str],
    *,
    executable: str | None = None,
    delay: float = RESTART_DELAY_SECONDS,
    log_dir: Path | None = None,
) -> int:
    """Run `executable -I -m napos <args>`, again after each crash. Returns the last exit code."""
    global _last_log_dir
    resolved_log_dir = log_dir if log_dir is not None else resolve_log_dir(args)
    _last_log_dir = resolved_log_dir
    command = [sys.executable if executable is None else executable, "-I", "-m", "napos", *args]
    quick = 0
    while True:
        started = time.monotonic()
        completed = subprocess.run(command, check=False)
        elapsed = max(0.0, time.monotonic() - started)
        if completed.returncode in FINAL_EXITS:
            return completed.returncode
        quick = quick + 1 if elapsed < QUICK_RUN_SECONDS else 0
        action = "give_up" if quick >= MAX_QUICK_RUNS else "restart"
        record_crash_exit(
            resolved_log_dir,
            exit_code=completed.returncode,
            run_seconds=elapsed,
            quick_restarts=quick,
            action=action,
        )
        if quick >= MAX_QUICK_RUNS:
            give_up()
            return completed.returncode
        time.sleep(delay)


if __name__ == "__main__":
    raise SystemExit(supervise(sys.argv[1:]))
