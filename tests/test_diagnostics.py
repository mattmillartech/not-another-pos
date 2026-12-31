"""Tests for stdlib runtime logging, privacy redaction, crash hooks, and Qt message routing."""

from __future__ import annotations

import faulthandler
import io
import logging
import logging.handlers
import os
import re
import stat
import sys
import threading
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from PySide6.QtCore import Qt, qCritical, qWarning
from trial import open_past_setup

from napos import __main__ as start
from napos import diagnostics
from napos.data.keys import recovery_text


@pytest.fixture(autouse=True)
def isolated_crash_handler() -> Iterator[None]:
    enabled = faulthandler.is_enabled()
    faulthandler.disable()
    try:
        yield
    finally:
        faulthandler.disable()
        if enabled:
            faulthandler.enable(file=sys.__stderr__)


_UTC_ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z ")


def test_bootstrap_trial_creates_restricted_logs_and_writes_without_stderr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "stderr", None)
    trial_dir = tmp_path / "trial"
    session = diagnostics.bootstrap_diagnostics(trial_dir=trial_dir)
    try:
        assert session.log_dir == trial_dir / "logs"
        assert session.log_file == trial_dir / "logs" / "napos.log"
        assert session.crash_file_path == trial_dir / "logs" / "crash.log"
        assert faulthandler.is_enabled()

        logging.getLogger("napos.devices.serial_scale").warning("the scale port failed: %s", "SerialException")
        logging.getLogger("napos.services.backups").warning("the backup failed: %s", "disk full")
        session.flush()

        if os.name != "nt":
            assert stat.S_IMODE(trial_dir.stat().st_mode) == 0o700
            assert stat.S_IMODE(session.log_dir.stat().st_mode) == 0o700
            assert stat.S_IMODE(session.log_file.stat().st_mode) == 0o600
            assert stat.S_IMODE(session.crash_file_path.stat().st_mode) == 0o600
    finally:
        session.close()

    assert not faulthandler.is_enabled()
    lines = (trial_dir / "logs" / "napos.log").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert _UTC_ISO_RE.match(lines[0])
    assert "WARNING napos.devices.serial_scale the scale port failed: SerialException" in lines[0]
    assert "WARNING napos.services.backups the backup failed: disk full" in lines[1]


def test_bootstrap_demo_uses_user_private_state_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    if os.name == "nt":
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "localappdata"))
        expected = tmp_path / "localappdata" / "napos" / "logs"
    else:
        monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
        expected = tmp_path / "state" / "napos" / "logs"

    assert diagnostics.fallback_log_dir() == expected

    session = diagnostics.bootstrap_diagnostics(trial_dir=None)
    try:
        assert session.log_dir == expected
        logging.getLogger("napos.ui.controller").warning("the receipt did not print: %s", "printer_offline")
        session.flush()
    finally:
        session.close()

    content = (expected / "napos.log").read_text(encoding="utf-8")
    assert "WARNING napos.ui.controller the receipt did not print: printer_offline" in content


def test_rotated_log_files_are_restricted_via_permissions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    restricted: list[Path] = []
    real_restrict_file = diagnostics.restrict_file

    def track_restrict(path: Path) -> None:
        restricted.append(path)
        real_restrict_file(path)

    monkeypatch.setattr(diagnostics, "restrict_file", track_restrict)
    monkeypatch.setattr(sys, "stderr", None)

    trial_dir = tmp_path / "rotate-trial"
    session = diagnostics.bootstrap_diagnostics(trial_dir=trial_dir, max_bytes=200, backup_count=2)
    try:
        log = logging.getLogger("napos.ui.controller")
        for index in range(12):
            log.warning("the receipt did not print: timeout-%02d %s", index, "x" * 60)
        session.flush()
    finally:
        session.close()

    log_dir = trial_dir / "logs"
    rotated_1 = log_dir / "napos.log.1"
    rotated_2 = log_dir / "napos.log.2"
    assert rotated_1.is_file()
    assert rotated_2.is_file()
    assert not (log_dir / "napos.log.3").exists()
    assert rotated_1 in restricted
    assert rotated_2 in restricted
    if os.name != "nt":
        assert stat.S_IMODE((log_dir / "napos.log").stat().st_mode) == 0o600
        assert stat.S_IMODE(rotated_1.stat().st_mode) == 0o600
        assert stat.S_IMODE(rotated_2.stat().st_mode) == 0o600


def test_stderr_receives_formatted_warnings_when_attached(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_stderr = io.StringIO()
    monkeypatch.setattr(sys, "stderr", fake_stderr)

    session = diagnostics.bootstrap_diagnostics(trial_dir=tmp_path / "trial")
    try:
        log = logging.getLogger("napos.services.till")
        log.info("info only for file")
        log.warning("drawer pulse error: %s", "timeout")
        session.flush()
    finally:
        session.close()

    stderr_text = fake_stderr.getvalue()
    assert "info only for file" not in stderr_text
    assert "WARNING napos.services.till drawer pulse error: timeout" in stderr_text

    file_text = (tmp_path / "trial" / "logs" / "napos.log").read_text(encoding="utf-8")
    assert "INFO napos.services.till info only for file" in file_text
    assert "WARNING napos.services.till drawer pulse error: timeout" in file_text


def test_sys_and_threading_excepthooks_log_tracebacks_without_raw_delegation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "stderr", None)
    sys_delegated: list[str] = []
    thread_delegated: list[str] = []

    monkeypatch.setattr(sys, "excepthook", lambda exc_type, _val, _tb: sys_delegated.append(exc_type.__name__))
    monkeypatch.setattr(
        threading,
        "excepthook",
        lambda args: thread_delegated.append(args.exc_type.__name__ if args.exc_type else "None"),
    )

    session = diagnostics.bootstrap_diagnostics(trial_dir=tmp_path / "crash-trial")
    try:
        try:
            raise RuntimeError("main thread boom")
        except RuntimeError:
            exc_type, exc_value, exc_tb = sys.exc_info()
            assert exc_type is not None and exc_value is not None
            sys.excepthook(exc_type, exc_value, exc_tb)

        def _worker() -> None:
            raise ValueError("worker thread boom")

        worker = threading.Thread(target=_worker, name="backup-worker")
        worker.start()
        worker.join(timeout=5)
        assert not worker.is_alive()
    finally:
        session.close()

    assert not sys_delegated
    assert not thread_delegated

    content = (tmp_path / "crash-trial" / "logs" / "napos.log").read_text(encoding="utf-8")
    assert "CRITICAL napos.crash Unhandled exception" in content
    assert "RuntimeError: main thread boom" in content
    assert "CRITICAL napos.crash Unhandled exception in thread backup-worker" in content
    assert "ValueError: worker thread boom" in content


def test_qt_message_handler_routes_warnings_to_napos_qt_logger(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "stderr", None)
    session = diagnostics.bootstrap_diagnostics(trial_dir=tmp_path / "qt-trial", install_qt=True)
    try:
        qWarning("QML binding loop detected")
        qCritical("QML component failed to load")
        session.flush()
    finally:
        session.close()

    content = (tmp_path / "qt-trial" / "logs" / "napos.log").read_text(encoding="utf-8")
    assert "WARNING napos.qt" in content
    assert "QML binding loop detected" in content
    assert "ERROR napos.qt" in content
    assert "QML component failed to load" in content


def test_privacy_filter_redacts_secrets_and_preserves_error_codes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "stderr", None)
    raw_key_bytes = bytes(range(32))
    continuous_key = raw_key_bytes.hex()
    spaced_key = recovery_text(raw_key_bytes)
    argon_hash = "$argon2id$v=19$m=65536,t=3,p=4$c29tZXNhbHQ$RdescudvJCsgt3ub+b+dWRWJTmaaJObG"

    safe_message = "the receipt did not print: printer_offline (Errno 28)"
    assert diagnostics.sanitize_text(safe_message) == safe_message

    session = diagnostics.bootstrap_diagnostics(trial_dir=tmp_path / "privacy-trial")
    try:
        log = logging.getLogger("napos.services.till")
        log.warning("recovery failure key=%s spaced=%s", continuous_key, spaced_key)
        log.warning(
            "PRAGMA key = \"x'%s'\" passcode=1234 customer=alice@example.com hash=%s", continuous_key, argon_hash
        )
        log.warning("%s", safe_message)
        try:
            raise ValueError(f"bad recovery key {spaced_key}")
        except ValueError:
            log.exception("restore failed: ERR_KEY_INVALID")
        session.flush()
    finally:
        session.close()

    content = (tmp_path / "privacy-trial" / "logs" / "napos.log").read_text(encoding="utf-8")
    assert continuous_key not in content
    assert spaced_key not in content
    assert argon_hash not in content
    assert "1234" not in content
    assert "alice@example.com" not in content
    assert "[REDACTED_KEY]" in content
    assert "[REDACTED_HASH]" in content
    assert "[REDACTED_EMAIL]" in content
    assert safe_message in content
    assert "ERR_KEY_INVALID" in content


def test_bootstrap_degrades_gracefully_when_disk_or_permissions_fail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "stderr", None)
    monkeypatch.setattr(diagnostics, "restrict_dir", lambda _path: (_ for _ in ()).throw(PermissionError("denied")))
    monkeypatch.setattr(diagnostics, "restrict_file", lambda _path: (_ for _ in ()).throw(PermissionError("denied")))

    # Case 1: permission errors are non-fatal and logging still works.
    session = diagnostics.bootstrap_diagnostics(trial_dir=tmp_path / "perm-fail")
    try:
        logging.getLogger("napos.data.permissions").warning("still logging despite chmod error")
        session.flush()
    finally:
        session.close()
    assert "still logging despite chmod error" in (tmp_path / "perm-fail" / "logs" / "napos.log").read_text(
        encoding="utf-8"
    )

    # Case 2: completely unwritable log directories degrade without raising.
    blocked_file = tmp_path / "not-a-dir"
    blocked_file.write_text("file", encoding="utf-8")
    monkeypatch.setattr(diagnostics, "fallback_log_dir", lambda: blocked_file / "logs")
    session2 = diagnostics.bootstrap_diagnostics(trial_dir=blocked_file)
    try:
        assert session2.log_dir is None
        assert session2.log_file is None
        logging.getLogger("napos.services.till").warning("non-fatal when no disk log available")
    finally:
        session2.close()


def _isolate_fallback_log_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    if os.name == "nt":
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "fallback_localappdata"))
    else:
        monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "fallback_state"))
    return diagnostics.fallback_log_dir()


def test_bootstrap_deferred_buffers_until_attach_and_respects_faulthandler_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_stderr = io.StringIO()
    monkeypatch.setattr(sys, "stderr", fake_stderr)
    monkeypatch.setattr(diagnostics, "DEFERRED_LOG_CAPACITY", 3)

    trial_dir = tmp_path / "deferred-trial"
    root_logger = logging.getLogger()
    session = diagnostics.bootstrap_diagnostics(defer_file_logging=True)
    try:
        assert session.log_dir is None
        assert session.log_file is None
        assert session.crash_file_path is None
        assert not faulthandler.is_enabled()
        assert not trial_dir.exists()

        log = logging.getLogger("napos.startup")
        log.info("oldest-dropped-record")
        log.info("pre-lock info")
        log.warning("pre-lock secret passcode=9876")
        log.warning("pre-lock warning 2")

        assert not trial_dir.exists()
        assert "pre-lock secret passcode=[REDACTED]" in fake_stderr.getvalue()
        assert "9876" not in fake_stderr.getvalue()

        session.attach_file_logging(trial_dir=trial_dir, enable_faulthandler=True)

        assert session.log_dir == trial_dir / "logs"
        assert session.log_file == trial_dir / "logs" / "napos.log"
        assert session.crash_file_path == trial_dir / "logs" / "crash.log"
        assert faulthandler.is_enabled()
        assert not any(isinstance(h, logging.handlers.MemoryHandler) for h in root_logger.handlers)

        log.info("post-lock info")
        session.flush()
    finally:
        session.close()

    assert not faulthandler.is_enabled()
    content = (trial_dir / "logs" / "napos.log").read_text(encoding="utf-8")
    assert "oldest-dropped-record" not in content
    assert content.count("pre-lock info") == 1
    assert content.count("pre-lock secret passcode=[REDACTED]") == 1
    assert "9876" not in content
    assert content.count("pre-lock warning 2") == 1
    assert content.count("post-lock info") == 1

    # Attaching with enable_faulthandler=False writes napos.log without creating crash.log or enabling faulthandler.
    fallback_dir = _isolate_fallback_log_dir(tmp_path, monkeypatch)
    monkeypatch.setattr(sys, "stderr", None)
    session2 = diagnostics.bootstrap_diagnostics(defer_file_logging=True)
    try:
        logging.getLogger("napos.startup").warning("fallback-only failure")
        session2.attach_file_logging(trial_dir=None, enable_faulthandler=False)
        assert session2.log_dir == fallback_dir
        assert session2.log_file == fallback_dir / "napos.log"
        assert session2.crash_file_path is None
        assert not faulthandler.is_enabled()
        assert not (fallback_dir / "crash.log").exists()
    finally:
        session2.close()

    assert "fallback-only failure" in (fallback_dir / "napos.log").read_text(encoding="utf-8")


def test_main_logs_startup_exception_and_closes_handlers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    trial_dir = tmp_path / "trial"
    fallback_dir = _isolate_fallback_log_dir(tmp_path, monkeypatch)
    till, _ = open_past_setup(trial_dir)
    till.close()
    (trial_dir / "till.key").unlink()

    shown: list[str] = []
    monkeypatch.setattr(start, "show_problem", shown.append)
    monkeypatch.setattr(sys, "stderr", None)

    root_handlers_before = list(logging.getLogger().handlers)
    code = start.main(["--trial", str(trial_dir)])
    assert code == start.COULD_NOT_START
    assert len(shown) == 1 and "Restore till.key" in shown[0]
    assert list(logging.getLogger().handlers) == root_handlers_before
    assert not faulthandler.is_enabled()

    assert not (trial_dir / "logs").exists()
    assert not (fallback_dir / "crash.log").exists()
    content = (fallback_dir / "napos.log").read_text(encoding="utf-8")
    assert "ERROR napos.__main__ could not start till" in content
    assert "FileNotFoundError" in content


def test_main_unfinished_restore_preserves_oversized_crash_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    trial_dir = tmp_path / "restoring-trial"
    fallback_dir = _isolate_fallback_log_dir(tmp_path, monkeypatch)
    (trial_dir / "logs").mkdir(parents=True)
    (trial_dir / "till.restoring").write_text("in progress", encoding="utf-8")
    oversized_bytes = b"C" * 1_100_000
    crash_log = trial_dir / "logs" / "crash.log"
    crash_log.write_bytes(oversized_bytes)

    shown: list[str] = []
    monkeypatch.setattr(start, "show_problem", shown.append)
    monkeypatch.setattr(sys, "stderr", None)

    root_handlers_before = list(logging.getLogger().handlers)
    code = start.main(["--trial", str(trial_dir)])
    assert code == start.COULD_NOT_START
    assert len(shown) == 1 and "did not finish" in shown[0]
    assert list(logging.getLogger().handlers) == root_handlers_before
    assert not faulthandler.is_enabled()

    assert crash_log.stat().st_size == 1_100_000
    assert crash_log.read_bytes() == oversized_bytes
    assert not (trial_dir / "logs" / "napos.log").exists()
    assert not (fallback_dir / "crash.log").exists()
    content = (fallback_dir / "napos.log").read_text(encoding="utf-8")
    assert "ERROR napos.__main__ could not start till" in content
    assert "did not finish" in content


def test_main_locked_folder_preserves_active_trial_logs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    trial_dir = tmp_path / "locked-trial"
    fallback_dir = _isolate_fallback_log_dir(tmp_path, monkeypatch)
    till, _ = open_past_setup(trial_dir)
    try:
        logs_dir = trial_dir / "logs"
        logs_dir.mkdir(parents=True, exist_ok=True)
        existing_app_log = b"2026-01-01T00:00:00.000Z INFO napos.active running\n"
        existing_crash_log = b"X" * 1_100_000
        app_log = logs_dir / "napos.log"
        crash_log = logs_dir / "crash.log"
        app_log.write_bytes(existing_app_log)
        crash_log.write_bytes(existing_crash_log)

        shown: list[str] = []
        monkeypatch.setattr(start, "show_problem", shown.append)
        monkeypatch.setattr(sys, "stderr", None)

        root_handlers_before = list(logging.getLogger().handlers)
        code = start.main(["--trial", str(trial_dir)])
        assert code == start.COULD_NOT_START
        assert len(shown) == 1
        assert list(logging.getLogger().handlers) == root_handlers_before
        assert not faulthandler.is_enabled()

        assert app_log.read_bytes() == existing_app_log
        assert crash_log.stat().st_size == 1_100_000
        assert crash_log.read_bytes() == existing_crash_log
        assert not (fallback_dir / "crash.log").exists()
        assert not (fallback_dir / "napos.log").exists()
    finally:
        till.close()


def test_main_valid_trial_attaches_logs_after_open_till_and_closes_before_releasing_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from PySide6.QtCore import QUrl

    trial_dir = tmp_path / "valid-trial"
    _isolate_fallback_log_dir(tmp_path, monkeypatch)
    monkeypatch.setattr(sys, "stderr", None)

    events: list[str] = []
    real_open_till = start.open_till
    real_bootstrap = start.bootstrap_diagnostics

    def wrapped_bootstrap(**kwargs: object) -> diagnostics.DiagnosticsSession:
        session = real_bootstrap(**kwargs)  # type: ignore[arg-type]
        real_close = session.close

        def tracked_close() -> None:
            if not session._closed:
                events.append("diagnostics.close")
            real_close()

        session.close = tracked_close  # type: ignore[method-assign]
        return session

    def wrapped_open_till(options: start.LaunchOptions) -> object:
        assert not (trial_dir / "logs").exists()
        assert not faulthandler.is_enabled()
        logging.getLogger("napos.startup").warning("pre-lock notice")
        till = real_open_till(options)
        assert till is not None
        real_till_close = till.close

        def tracked_till_close(*, before_unlock: Callable[[], None] | None = None) -> None:
            assert faulthandler.is_enabled()
            events.append("till.close")
            real_till_close(before_unlock=before_unlock)
            events.append("released")

        till.close = tracked_till_close  # type: ignore[method-assign]
        events.append("open_till.done")
        return till

    class FakeSignal:
        def connect(self, _callback: object) -> None:
            pass

    class FakeApp:
        def __init__(self, _argv: list[str]) -> None:
            self.aboutToQuit = FakeSignal()

        def exec(self) -> int:
            assert (trial_dir / "logs" / "napos.log").is_file()
            assert (trial_dir / "logs" / "crash.log").is_file()
            assert faulthandler.is_enabled()
            events.append("app.exec")
            return 0

    class FakeView:
        def showMaximized(self) -> None:
            pass

        def flags(self) -> Qt.WindowType:
            return Qt.WindowType.Window

        def setFlags(self, _flags: Qt.WindowType) -> None:
            pass

        def setSource(self, _url: QUrl) -> None:
            pass

    monkeypatch.setattr(start, "bootstrap_diagnostics", wrapped_bootstrap)
    monkeypatch.setattr(start, "open_till", wrapped_open_till)
    monkeypatch.setattr(start, "QGuiApplication", FakeApp)
    monkeypatch.setattr(start, "make_view", lambda _controller, mode=None: FakeView())
    monkeypatch.setattr(start, "make_customer_view", lambda _controller, _view: None)

    code = start.main(["--trial", str(trial_dir)])
    assert code == 0
    assert events == ["open_till.done", "app.exec", "till.close", "diagnostics.close", "released"]
    assert not faulthandler.is_enabled()

    content = (trial_dir / "logs" / "napos.log").read_text(encoding="utf-8")
    assert "WARNING napos.startup pre-lock notice" in content


def test_auth_header_redacts_entire_value() -> None:
    assert diagnostics.sanitize_text("Authorization: Bearer sample value\nOK") == "Authorization: [REDACTED]\nOK"


def test_linked_crash_file_is_skipped(tmp_path: Path) -> None:
    target = tmp_path / "sample"
    target.write_bytes(b"unchanged")
    try:
        (tmp_path / "crash.log").symlink_to(target)
    except OSError:
        pytest.skip("Cannot create symlinks")
    assert diagnostics._open_crash_file(tmp_path, 1) is None
    assert target.read_bytes() == b"unchanged"


def test_redaction_handles_quoted_fields_and_wrapped_recovery_keys() -> None:
    for text in ('{"token": "example value"}', "{'password': 'example value'}", '"Authorization": "Bearer example"'):
        assert "example" not in diagnostics.sanitize_text(text)
    for key in ("a" * 32 + "\n" + "b" * 32, "  ".join(["abcd"] * 16)):
        assert diagnostics.sanitize_text(key) == "[REDACTED_KEY]"


def test_quoted_multiline_header_is_private() -> None:
    assert diagnostics.sanitize_text('Authorization: "first\nsecond"\nOK') == "Authorization: [REDACTED]\nOK"
