"""Tests for stdlib runtime logging, privacy redaction, crash hooks, and Qt message routing."""

from __future__ import annotations

import faulthandler
import io
import logging
import os
import re
import stat
import sys
import threading
from pathlib import Path

import pytest
from PySide6.QtCore import qCritical, qWarning
from trial import open_past_setup

from napos import __main__ as start
from napos import diagnostics
from napos.data.keys import recovery_text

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

    assert diagnostics.resolve_log_dir(None) == expected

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


def test_sys_and_threading_excepthooks_log_tracebacks_and_delegate(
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

    assert sys_delegated == ["RuntimeError"]
    assert thread_delegated == ["ValueError"]

    content = (tmp_path / "crash-trial" / "logs" / "napos.log").read_text(encoding="utf-8")
    assert "CRITICAL napos.crash Unhandled exception" in content
    assert "RuntimeError: main thread boom" in content
    assert "CRITICAL napos.crash Unhandled exception in thread backup-worker" in content
    assert "ValueError: worker thread boom" in content


def test_default_excepthooks_redact_secrets_on_stderr_and_preserve_keyboard_interrupt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_stderr = io.StringIO()
    monkeypatch.setattr(sys, "stderr", fake_stderr)
    monkeypatch.setattr(sys, "excepthook", sys.__excepthook__)
    monkeypatch.setattr(threading, "excepthook", threading.__excepthook__)

    raw_key_bytes = bytes(range(32))
    spaced_key = recovery_text(raw_key_bytes)
    bearer_token = "eyJhbGciOiJIUzI1NiJ9.supersecret.signature"

    session = diagnostics.bootstrap_diagnostics(trial_dir=tmp_path / "default-hook-trial")
    try:
        try:
            raise RuntimeError(
                f"ERR_SYNC_500 key={spaced_key} passcode=9876 "
                f"customer=bob@example.com Authorization: Bearer {bearer_token}"
            )
        except RuntimeError:
            exc_type, exc_value, exc_tb = sys.exc_info()
            assert exc_type is not None and exc_value is not None
            sys.excepthook(exc_type, exc_value, exc_tb)

        def _worker() -> None:
            raise ValueError("ERR_WORKER_502 Authorization: Basic dXNlcjpzZWNyZXQ= email=carol@example.com")

        worker = threading.Thread(target=_worker, name="sync-worker")
        worker.start()
        worker.join(timeout=5)
        assert not worker.is_alive()

        sys.excepthook(KeyboardInterrupt, KeyboardInterrupt("operator-stop"), None)
    finally:
        session.close()

    stderr_text = fake_stderr.getvalue()
    log_text = (tmp_path / "default-hook-trial" / "logs" / "napos.log").read_text(encoding="utf-8")

    for output in (stderr_text, log_text):
        assert spaced_key not in output
        assert "9876" not in output
        assert "bob@example.com" not in output
        assert bearer_token not in output
        assert "dXNlcjpzZWNyZXQ=" not in output
        assert "carol@example.com" not in output
        assert "ERR_SYNC_500" in output
        assert "ERR_WORKER_502" in output
        assert "[REDACTED_KEY]" in output
        assert "[REDACTED_EMAIL]" in output
        assert "Authorization: [REDACTED]" in output
        assert "CRITICAL napos.crash Unhandled exception" in output
        assert "CRITICAL napos.crash Unhandled exception in thread sync-worker" in output

    assert stderr_text.count("Traceback (most recent call last):") == 2
    assert "Exception in thread sync-worker:" not in stderr_text
    assert "KeyboardInterrupt: operator-stop" in stderr_text
    assert "KeyboardInterrupt" not in log_text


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

    assert (
        diagnostics.sanitize_text("Authorization: Bearer eyJ.secret.jwt ERR_HTTP_401")
        == "Authorization: [REDACTED] ERR_HTTP_401"
    )
    assert (
        diagnostics.sanitize_text("Authorization: Basic dXNlcjpwYXNz, ERR_HTTP_401")
        == "Authorization: [REDACTED], ERR_HTTP_401"
    )
    assert (
        diagnostics.sanitize_text("Authorization: Token tok_live_abc123; ERR_TOKEN_REVOKED")
        == "Authorization: [REDACTED]; ERR_TOKEN_REVOKED"
    )
    assert (
        diagnostics.sanitize_text("Authorization: Digest opaque9876 'ERR_DIGEST_401'")
        == "Authorization: [REDACTED] 'ERR_DIGEST_401'"
    )
    assert (
        diagnostics.sanitize_text("Authorization=Bearer tok_eq_456\nERR_NEXT_LINE")
        == "Authorization=[REDACTED]\nERR_NEXT_LINE"
    )
    assert diagnostics.sanitize_text("Authorization:\nERR_NEXT_LINE") == "Authorization:\nERR_NEXT_LINE"

    session = diagnostics.bootstrap_diagnostics(trial_dir=tmp_path / "privacy-trial")
    try:
        log = logging.getLogger("napos.services.till")
        log.warning("recovery failure key=%s spaced=%s", continuous_key, spaced_key)
        log.warning(
            "PRAGMA key = \"x'%s'\" passcode=1234 customer=alice@example.com hash=%s", continuous_key, argon_hash
        )
        log.warning(
            "upstream rejected Authorization: Bearer bearer_secret_123 "
            "Authorization: Basic basic_secret_456 Authorization: Token token_secret_789 ERR_UPSTREAM_401"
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
    assert "bearer_secret_123" not in content
    assert "basic_secret_456" not in content
    assert "token_secret_789" not in content
    assert "[REDACTED_KEY]" in content
    assert "[REDACTED_HASH]" in content
    assert "[REDACTED_EMAIL]" in content
    assert "Authorization: [REDACTED]" in content
    assert safe_message in content
    assert "ERR_KEY_INVALID" in content
    assert "ERR_UPSTREAM_401" in content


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


def test_main_logs_startup_exception_and_closes_handlers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    till, _ = open_past_setup(tmp_path)
    till.close()
    (tmp_path / "till.key").unlink()

    shown: list[str] = []
    monkeypatch.setattr(start, "show_problem", shown.append)
    monkeypatch.setattr(sys, "stderr", None)

    root_handlers_before = list(logging.getLogger().handlers)
    code = start.main(["--trial", str(tmp_path)])
    assert code == start.COULD_NOT_START
    assert len(shown) == 1 and "Restore till.key" in shown[0]
    assert list(logging.getLogger().handlers) == root_handlers_before

    content = (tmp_path / "logs" / "napos.log").read_text(encoding="utf-8")
    assert "ERROR napos.__main__ could not start till" in content
    assert "FileNotFoundError" in content
