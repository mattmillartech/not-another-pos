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

from .data.permissions import restrict_dir, restrict_file, try_to_restrict

LOG_DIR_NAME = "logs"
APP_LOG_NAME = "napos.log"
CRASH_LOG_NAME = "crash.log"
MAX_LOG_BYTES = 1_048_576  # 1 MiB per file
BACKUP_COUNT = 5
DEFERRED_LOG_CAPACITY = 256
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"

# Patterns redacted to enforce docs/RUNBOOK.md logging privacy rules.
_RECOVERY_KEY_RE = re.compile(r"(?<![0-9A-Fa-f])(?:[0-9A-Fa-f][\s-]*+){63,}[0-9A-Fa-f](?![0-9A-Fa-f])")
_PRAGMA_KEY_RE = re.compile(r"(?i)(PRAGMA\s+(?:re)?key\s*=\s*)(?:\"[^\"]*\"|'[^']*'|[^\s;]+)")
_ARGON2_HASH_RE = re.compile(r"\$argon2(?:id|i|d)\$[^\s'\"`]+")
_SECRET_KV_RE = re.compile(
    r"(?i)\b(passcode|password|recovery[_\s-]?key|secret|token|api[_\s-]?key|authorization)\b"
    r"([\'\"]?\s*[:=]\s*)"
    r"(?:\"[^\"]*\"|'[^']*'|[^\s,;'\"]\S*)"
)
_AUTH_HEADER_RE = re.compile(r"(?i)(\bauthorization[\'\"]?\s*[:=]\s*)[^\r\n]+")
_EMAIL_RE = re.compile(r"(?i)\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b")


def sanitize_text(text: str) -> str:
    """Redact secrets, recovery keys, hashes, and contact addresses while preserving error codes."""
    result = _PRAGMA_KEY_RE.sub(r"\1[REDACTED]", text)
    result = _ARGON2_HASH_RE.sub("[REDACTED_HASH]", result)
    result = _RECOVERY_KEY_RE.sub("[REDACTED_KEY]", result)
    result = _SECRET_KV_RE.sub(r"\1\2[REDACTED]", result)
    result = _AUTH_HEADER_RE.sub(r"\1[REDACTED]", result)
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


def _safe_restrict_file(path: Path) -> None:
    """Apply owner-only file permissions without raising or re-entering logging."""
    with suppress(OSError):
        if not path.is_symlink():
            restrict_file(path)


def _safe_restrict_dir(path: Path) -> None:
    """Apply owner-only directory permissions without raising."""
    with suppress(OSError):
        if not path.is_symlink() and not path.is_junction():
            restrict_dir(path)


class _BoundedMemoryHandler(logging.handlers.MemoryHandler):
    """MemoryHandler that stays bounded while buffering before a target handler is attached."""

    def __init__(self, capacity: int) -> None:
        super().__init__(capacity=capacity, flushLevel=logging.CRITICAL + 1, target=None, flushOnClose=False)

    def emit(self, record: logging.LogRecord) -> None:
        self.acquire()
        try:
            if self.target is None and len(self.buffer) >= self.capacity:
                del self.buffer[0]
            super().emit(record)
        finally:
            self.release()


class _RestrictedRotatingFileHandler(logging.handlers.RotatingFileHandler):
    """RotatingFileHandler that keeps active and rotated log files restricted to the till user."""

    def _open(self) -> TextIOWrapper:
        path = Path(self.baseFilename)
        if path.is_symlink():
            raise OSError("Linked log file")
        if os.name != "nt":
            flags = (
                os.O_WRONLY
                | os.O_CREAT
                | getattr(os, "O_NOFOLLOW", 0)
                | (os.O_APPEND if "a" in self.mode else os.O_TRUNC)
            )
            fd = os.open(path, flags, 0o600)
            stream = cast(
                TextIOWrapper,
                open(fd, self.mode, encoding=self.encoding or "utf-8", errors=self.errors),  # noqa: SIM115
            )
        else:
            stream = super()._open()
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
                was_missing = not trial_dir.exists()
                trial_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
                if was_missing or not any(trial_dir.iterdir()):
                    try_to_restrict(trial_dir)
            else:
                log_dir.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                _safe_restrict_dir(log_dir.parent)
            log_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            if log_dir.is_symlink() or log_dir.is_junction():
                continue
            _safe_restrict_dir(log_dir)
            return log_dir
        except OSError:
            continue
    return None


def _open_crash_file(log_dir: Path, max_bytes: int) -> IO[str] | None:
    """Open and restrict the dedicated faulthandler crash dump file."""
    crash_path = log_dir / CRASH_LOG_NAME
    try:
        if crash_path.is_symlink():
            return None
        truncate = crash_path.exists() and crash_path.stat().st_size >= max_bytes
        mode = "w" if truncate else "a"
        if os.name != "nt":
            flags = os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | (os.O_TRUNC if truncate else os.O_APPEND)
            fd = os.open(crash_path, flags, 0o600)
            handle: IO[str] = open(fd, mode, encoding="utf-8", errors="replace")  # noqa: SIM115
        else:
            handle = open(crash_path, mode, encoding="utf-8", errors="replace")  # noqa: SIM115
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
    _max_bytes: int = MAX_LOG_BYTES
    _backup_count: int = BACKUP_COUNT
    _formatter: logging.Formatter = field(default_factory=lambda: _UtcFormatter(LOG_FORMAT))
    _privacy_filter: logging.Filter = field(default_factory=PrivacyFilter)
    _memory_handler: logging.handlers.MemoryHandler | None = None
    _file_attached: bool = False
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

    def attach_file_logging(
        self,
        trial_dir: Path | None,
        *,
        enable_faulthandler: bool = True,
    ) -> None:
        """Prepare the target log directory, attach rotating file logging, flush buffered records, and optionally enable faulthandler."""
        if self._closed or self._file_attached:
            return
        self._file_attached = True

        root_logger = logging.getLogger()
        memory_handler = self._memory_handler
        self._memory_handler = None
        if memory_handler is not None:
            root_logger.removeHandler(memory_handler)
            if memory_handler in self._handlers:
                self._handlers.remove(memory_handler)

        file_handler: logging.Handler | None = None
        log_dir = _prepare_log_dir(trial_dir)
        self.log_dir = log_dir
        if log_dir is not None:
            log_file = log_dir / APP_LOG_NAME
            try:
                file_handler = _RestrictedRotatingFileHandler(
                    log_file,
                    maxBytes=self._max_bytes,
                    backupCount=self._backup_count,
                    encoding="utf-8",
                    delay=False,
                )
                file_handler.setLevel(logging.INFO)
                file_handler.setFormatter(self._formatter)
                file_handler.addFilter(self._privacy_filter)
                self.log_file = log_file
            except OSError:
                file_handler = None

            if enable_faulthandler:
                crash_handle = _open_crash_file(log_dir, max_bytes=self._max_bytes)
                if crash_handle is not None:
                    try:
                        faulthandler.enable(file=crash_handle, all_threads=True)
                        self._crash_handle = crash_handle
                        self._faulthandler_enabled = True
                        self.crash_file_path = log_dir / CRASH_LOG_NAME
                    except (OSError, RuntimeError, ValueError):
                        with suppress(OSError):
                            crash_handle.close()

        if memory_handler is not None:
            if file_handler is not None:
                with suppress(OSError, ValueError):
                    memory_handler.setTarget(file_handler)
                    memory_handler.flush()
            with suppress(OSError, ValueError):
                memory_handler.close()

        if file_handler is not None:
            root_logger.addHandler(file_handler)
            self._handlers.append(file_handler)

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
        self._memory_handler = None
        logging.getLogger("napos").setLevel(self._previous_napos_level)


def bootstrap_diagnostics(
    *,
    trial_dir: Path | None = None,
    max_bytes: int = MAX_LOG_BYTES,
    backup_count: int = BACKUP_COUNT,
    install_qt: bool = False,
    defer_file_logging: bool = False,
) -> DiagnosticsSession:
    """Configure rotating file logging, privacy filtering, faulthandler, and exception hooks.

    Degrades gracefully on permission or disk errors so the till can always start and sell offline.
    """
    formatter = _UtcFormatter(LOG_FORMAT)
    privacy_filter = PrivacyFilter()
    session = DiagnosticsSession(
        _max_bytes=max_bytes,
        _backup_count=backup_count,
        _formatter=formatter,
        _privacy_filter=privacy_filter,
    )

    napos_logger = logging.getLogger("napos")
    session._previous_napos_level = napos_logger.level
    napos_logger.setLevel(logging.INFO)

    root_logger = logging.getLogger()

    if defer_file_logging:
        memory_handler = _BoundedMemoryHandler(DEFERRED_LOG_CAPACITY)
        memory_handler.setLevel(logging.INFO)
        memory_handler.addFilter(privacy_filter)
        root_logger.addHandler(memory_handler)
        session._handlers.append(memory_handler)
        session._memory_handler = memory_handler
    else:
        session.attach_file_logging(trial_dir, enable_faulthandler=True)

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

    session._previous_threading_excepthook = previous_threading_hook
    session._installed_threading_excepthook = _threading_excepthook
    threading.excepthook = _threading_excepthook

    if install_qt:
        session.install_qt_handler()

    return session
