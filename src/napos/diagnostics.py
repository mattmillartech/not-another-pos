"""Runtime logging, privacy redaction, and crash diagnostics bootstrap.

Uses only Python's standard library for file rotation, exception hooks, and
native fault dumps, plus PySide6.QtCore.qInstallMessageHandler (imported lazily)
to capture Qt and QML warnings.
"""

from __future__ import annotations

import faulthandler
import logging
import logging.handlers
import os
import re
import stat
import sys
import threading
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from io import TextIOWrapper
from pathlib import Path
from types import TracebackType
from typing import IO, TextIO, cast

from .data.permissions import is_link, restrict_dir, restrict_file, try_to_restrict

LOG_DIR_NAME = "logs"
APP_LOG_NAME = "napos.log"
CRASH_LOG_NAME = "crash.log"
MAX_LOG_BYTES = 1_048_576  # 1 MiB per file
BACKUP_COUNT = 5
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"

# Patterns redacted to enforce docs/RUNBOOK.md logging privacy rules.
_SPACED_RECOVERY_KEY_RE = re.compile(r"(?<![0-9A-Fa-f])(?:[0-9A-Fa-f]{4}[\s-]){15}[0-9A-Fa-f]{4}(?![0-9A-Fa-f])")
_CONTINUOUS_RECOVERY_KEY_RE = re.compile(r"(?<![0-9A-Fa-f])[0-9A-Fa-f]{64,}(?![0-9A-Fa-f])")
_PRAGMA_KEY_RE = re.compile(r"(?i)(PRAGMA\s+key\s*=\s*)(?:\"[^\"]*\"|'[^']*'|[^\s;]+)")
_ARGON2_HASH_RE = re.compile(r"\$argon2(?:id|i|d)\$[^\s'\"`]+")
_SECRET_KV_RE = re.compile(
    r"(?i)\b(passcode|password|recovery[_\s-]?key|secret|token|api[_\s-]?key|authorization)\b"
    r"(\s*[:=]\s*)"
    r"(?:\"[^\"]*\"|'[^']*'|[^\s,;'\"]\S*)"
)
_EMAIL_RE = re.compile(r"(?i)\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b")


def sanitize_text(text: str) -> str:
    """Redact secrets, recovery keys, hashes, and contact addresses while preserving error codes."""
    result = _PRAGMA_KEY_RE.sub(r"\1[REDACTED]", text)
    result = _ARGON2_HASH_RE.sub("[REDACTED_HASH]", result)
    result = _SPACED_RECOVERY_KEY_RE.sub("[REDACTED_KEY]", result)
    result = _CONTINUOUS_RECOVERY_KEY_RE.sub("[REDACTED_KEY]", result)
    result = _SECRET_KV_RE.sub(r"\1\2[REDACTED]", result)
    result = _EMAIL_RE.sub("[REDACTED_EMAIL]", result)
    return result


class PrivacyFilter(logging.Filter):
    """Strip or mask sensitive patterns on log records before handlers write them."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
        except (TypeError, ValueError):
            rendered = str(record.msg)
        cleaned = sanitize_text(rendered)
        if cleaned != rendered or record.args:
            record.msg = cleaned
            record.args = ()
        if record.exc_text:
            record.exc_text = sanitize_text(record.exc_text)
        return True


class _UtcFormatter(logging.Formatter):
    """Format timestamps in UTC ISO-8601 and redact the rendered record (including tracebacks)."""

    def formatTime(self, record: logging.LogRecord, datefmt: str | None = None) -> str:
        when = datetime.fromtimestamp(record.created, tz=UTC)
        if datefmt:
            return when.strftime(datefmt)
        return f"{when.strftime('%Y-%m-%dT%H:%M:%S')}.{int(record.msecs):03d}Z"

    def format(self, record: logging.LogRecord) -> str:
        return sanitize_text(super().format(record))


def _reject_link(path: Path) -> None:
    """Raise OSError when `path` is a symlink or Windows directory junction."""
    if is_link(path):
        raise OSError(f"{path} is a link; its target is left alone")


def _safe_restrict_file(path: Path) -> None:
    """Apply owner-only file permissions without raising or re-entering logging."""
    with suppress(OSError):
        restrict_file(path)


def _safe_restrict_dir(path: Path) -> None:
    """Apply owner-only directory permissions without raising."""
    with suppress(OSError):
        restrict_dir(path)


class _RestrictedRotatingFileHandler(logging.handlers.RotatingFileHandler):
    """RotatingFileHandler that keeps active and rotated log files restricted to the till user."""

    def _open(self) -> TextIOWrapper:
        path = Path(self.baseFilename)
        _reject_link(path)
        if os.name != "nt":
            flags = os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
            if "a" in self.mode:
                flags |= os.O_APPEND
            fd = os.open(path, flags, 0o600)
            try:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    raise OSError(f"{path} is not a regular file")
                if "a" not in self.mode:
                    os.ftruncate(fd, 0)
                stream = cast(
                    TextIOWrapper,
                    open(fd, self.mode, encoding=self.encoding or "utf-8", errors=self.errors),  # noqa: SIM115
                )
            except BaseException:
                os.close(fd)
                raise
        else:
            stream = super()._open()
            try:
                if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                    raise OSError(f"{path} is not a regular file")
            except BaseException:
                stream.close()
                raise
        _safe_restrict_file(path)
        return stream

    def rotate(self, source: str, dest: str) -> None:
        super().rotate(source, dest)
        _safe_restrict_file(Path(dest))

    def doRollover(self) -> None:
        super().doRollover()
        for index in range(1, self.backupCount + 1):
            rotated = Path(self.rotation_filename(f"{self.baseFilename}.{index}"))
            if rotated.exists():
                _safe_restrict_file(rotated)


def fallback_log_dir() -> Path:
    """Return the user-private fallback log directory when no --trial folder is active."""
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


def resolve_log_dir(trial_dir: Path | None) -> Path:
    """Resolve the preferred log directory for the current launch mode."""
    if trial_dir is not None:
        return trial_dir / LOG_DIR_NAME
    return fallback_log_dir()


def _prepare_log_dir(trial_dir: Path | None) -> Path | None:
    """Create and restrict the log directory, falling back if the trial folder is not writable."""
    candidates: list[tuple[Path, bool]] = []
    if trial_dir is not None:
        candidates.append((trial_dir / LOG_DIR_NAME, True))
    candidates.append((fallback_log_dir(), False))

    for log_dir, is_trial in candidates:
        try:
            if is_trial and trial_dir is not None:
                # Match open_trial's rule: only restrict the trial folder itself when new or empty.
                _reject_link(trial_dir)
                was_missing = not trial_dir.exists()
                trial_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
                _reject_link(trial_dir)
                if was_missing or not any(trial_dir.iterdir()):
                    try_to_restrict(trial_dir)
            else:
                _reject_link(log_dir.parent)
                log_dir.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                _reject_link(log_dir.parent)
                _safe_restrict_dir(log_dir.parent)
            _reject_link(log_dir)
            log_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            _reject_link(log_dir)
            _safe_restrict_dir(log_dir)
            return log_dir
        except OSError:
            continue
    return None


def _open_crash_file(log_dir: Path, max_bytes: int) -> IO[str] | None:
    """Open and restrict the dedicated faulthandler crash dump file."""
    crash_path = log_dir / CRASH_LOG_NAME
    try:
        _reject_link(crash_path)
        if os.name != "nt":
            flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
            fd = os.open(crash_path, flags, 0o600)
            try:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode):
                    raise OSError(f"{crash_path} is not a regular file")
                if info.st_size >= max_bytes:
                    os.ftruncate(fd, 0)
                    os.lseek(fd, 0, os.SEEK_SET)
                handle: IO[str] = open(fd, "a", encoding="utf-8", errors="replace")  # noqa: SIM115
            except BaseException:
                os.close(fd)
                raise
        else:
            handle = open(crash_path, "a", encoding="utf-8", errors="replace")  # noqa: SIM115
            try:
                fd = handle.fileno()
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode):
                    raise OSError(f"{crash_path} is not a regular file")
                if info.st_size >= max_bytes:
                    os.ftruncate(fd, 0)
                    handle.seek(0)
            except BaseException:
                handle.close()
                raise
        _safe_restrict_file(crash_path)
        return handle
    except OSError:
        return None


def _writable_stderr() -> TextIO | None:
    """Return sys.stderr when it is attached and writable (including systemd pipes, excluding pythonw)."""
    stream = sys.stderr
    if stream is None:
        return None
    if not callable(getattr(stream, "write", None)):
        return None
    return stream


SysExceptHook = Callable[[type[BaseException], BaseException, TracebackType | None], object]
ThreadExceptHook = Callable[[threading.ExceptHookArgs], object]


@dataclass
class DiagnosticsSession:
    """Active diagnostics handlers and hooks that can be flushed and restored on exit."""

    log_dir: Path | None = None
    log_file: Path | None = None
    crash_file_path: Path | None = None
    _handlers: list[logging.Handler] = field(default_factory=list)
    _previous_napos_level: int = logging.NOTSET
    _crash_handle: IO[str] | None = None
    _faulthandler_enabled: bool = False
    _previous_sys_excepthook: SysExceptHook | None = None
    _installed_sys_excepthook: SysExceptHook | None = None
    _previous_threading_excepthook: ThreadExceptHook | None = None
    _installed_threading_excepthook: ThreadExceptHook | None = None
    _qt_installed: bool = False
    _previous_qt_handler: object = None
    _closed: bool = False

    def flush(self) -> None:
        """Flush all attached logging handlers and the crash file."""
        for handler in self._handlers:
            with suppress(OSError, ValueError):
                handler.flush()
        if self._crash_handle is not None:
            with suppress(OSError, ValueError):
                self._crash_handle.flush()

    def install_qt_handler(self) -> bool:
        """Route Qt and QML warnings, critical messages, and fatal messages to the napos.qt logger."""
        if self._closed or self._qt_installed:
            return self._qt_installed
        try:
            from PySide6.QtCore import QMessageLogContext, QtMsgType, qInstallMessageHandler
        except ImportError:
            return False

        qt_logger = logging.getLogger("napos.qt")
        level_map = {
            QtMsgType.QtDebugMsg: logging.DEBUG,
            QtMsgType.QtInfoMsg: logging.INFO,
            QtMsgType.QtWarningMsg: logging.WARNING,
            QtMsgType.QtCriticalMsg: logging.ERROR,
            QtMsgType.QtFatalMsg: logging.CRITICAL,
        }

        def _qt_message_handler(
            msg_type: QtMsgType,
            context: QMessageLogContext,
            message: str,
        ) -> None:
            level = level_map.get(msg_type, logging.WARNING)
            parts: list[str] = []
            category = getattr(context, "category", None)
            if category and category != "default":
                parts.append(f"[{category}]")
            source_file = getattr(context, "file", None)
            source_line = getattr(context, "line", 0)
            if source_file:
                location = f"{source_file}:{source_line}" if source_line else str(source_file)
                parts.append(location)
            parts.append(message)
            qt_logger.log(level, "%s", " ".join(parts))

        self._previous_qt_handler = qInstallMessageHandler(_qt_message_handler)
        self._qt_installed = True
        return True

    def close(self) -> None:
        """Flush and close handlers, disable faulthandler, and restore prior hooks."""
        if self._closed:
            return
        self._closed = True

        if self._qt_installed:
            with suppress(ImportError, RuntimeError):
                from PySide6.QtCore import qInstallMessageHandler

                qInstallMessageHandler(self._previous_qt_handler)  # type: ignore[arg-type]
            self._qt_installed = False

        if (
            self._installed_sys_excepthook is not None
            and sys.excepthook is self._installed_sys_excepthook
            and self._previous_sys_excepthook is not None
        ):
            sys.excepthook = self._previous_sys_excepthook
        if (
            self._installed_threading_excepthook is not None
            and threading.excepthook is self._installed_threading_excepthook
            and self._previous_threading_excepthook is not None
        ):
            threading.excepthook = self._previous_threading_excepthook

        if self._faulthandler_enabled:
            with suppress(OSError, RuntimeError, ValueError):
                faulthandler.disable()
            self._faulthandler_enabled = False
        if self._crash_handle is not None:
            with suppress(OSError, ValueError):
                self._crash_handle.flush()
                self._crash_handle.close()
            self._crash_handle = None

        root_logger = logging.getLogger()
        for handler in self._handlers:
            with suppress(OSError, ValueError):
                handler.flush()
            root_logger.removeHandler(handler)
            with suppress(OSError, ValueError):
                handler.close()
        self._handlers.clear()
        logging.getLogger("napos").setLevel(self._previous_napos_level)


def bootstrap_diagnostics(
    *,
    trial_dir: Path | None = None,
    max_bytes: int = MAX_LOG_BYTES,
    backup_count: int = BACKUP_COUNT,
    install_qt: bool = False,
) -> DiagnosticsSession:
    """Configure rotating file logging, privacy filtering, faulthandler, and exception hooks.

    Degrades gracefully on permission or disk errors so the till can always start and sell offline.
    """
    session = DiagnosticsSession()
    formatter = _UtcFormatter(LOG_FORMAT)
    privacy_filter = PrivacyFilter()

    napos_logger = logging.getLogger("napos")
    session._previous_napos_level = napos_logger.level
    napos_logger.setLevel(logging.INFO)

    root_logger = logging.getLogger()

    log_dir = _prepare_log_dir(trial_dir)
    session.log_dir = log_dir
    if log_dir is not None:
        log_file = log_dir / APP_LOG_NAME
        try:
            file_handler = _RestrictedRotatingFileHandler(
                log_file,
                maxBytes=max_bytes,
                backupCount=backup_count,
                encoding="utf-8",
                delay=False,
            )
            file_handler.setLevel(logging.INFO)
            file_handler.setFormatter(formatter)
            file_handler.addFilter(privacy_filter)
            root_logger.addHandler(file_handler)
            session._handlers.append(file_handler)
            session.log_file = log_file
        except OSError:
            pass

        crash_handle = _open_crash_file(log_dir, max_bytes=max_bytes)
        if crash_handle is not None:
            try:
                faulthandler.enable(file=crash_handle, all_threads=True)
                session._crash_handle = crash_handle
                session._faulthandler_enabled = True
                session.crash_file_path = log_dir / CRASH_LOG_NAME
            except (OSError, RuntimeError, ValueError):
                with suppress(OSError):
                    crash_handle.close()

    stderr = _writable_stderr()
    if stderr is not None:
        stream_handler = logging.StreamHandler(stderr)
        stream_handler.setLevel(logging.WARNING)
        stream_handler.setFormatter(formatter)
        stream_handler.addFilter(privacy_filter)
        root_logger.addHandler(stream_handler)
        session._handlers.append(stream_handler)

    crash_logger = logging.getLogger("napos.crash")

    previous_sys_hook = sys.excepthook

    def _sys_excepthook(
        exc_type: type[BaseException],
        exc_value: BaseException,
        exc_tb: TracebackType | None,
    ) -> None:
        if not issubclass(exc_type, KeyboardInterrupt):
            crash_logger.critical("Unhandled exception", exc_info=(exc_type, exc_value, exc_tb))
            session.flush()
        previous_sys_hook(exc_type, exc_value, exc_tb)

    session._previous_sys_excepthook = previous_sys_hook
    session._installed_sys_excepthook = _sys_excepthook
    sys.excepthook = _sys_excepthook

    previous_threading_hook = threading.excepthook

    def _threading_excepthook(args: threading.ExceptHookArgs) -> None:
        if args.exc_type is not None and not issubclass(args.exc_type, SystemExit):
            thread_name = args.thread.name if args.thread is not None else "unknown"
            if args.exc_value is not None:
                crash_logger.critical(
                    "Unhandled exception in thread %s",
                    thread_name,
                    exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
                )
            else:
                crash_logger.critical("Unhandled exception in thread %s: %s", thread_name, args.exc_type.__name__)
            session.flush()
        previous_threading_hook(args)

    session._previous_threading_excepthook = previous_threading_hook
    session._installed_threading_excepthook = _threading_excepthook
    threading.excepthook = _threading_excepthook

    if install_qt:
        session.install_qt_handler()

    return session
