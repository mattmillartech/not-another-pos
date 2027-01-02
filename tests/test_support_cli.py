"""Tests for read-only --doctor and redacted --support-bundle CLI commands."""

from __future__ import annotations

import os
import sqlite3
import stat
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
from trial import open_past_setup

from napos import __main__ as start
from napos import support
from napos.data.keys import recovery_text
from napos.data.lock import FolderLock


def _snapshot_tree(root: Path) -> dict[str, tuple[str, int, int]]:
    """Capture relative path -> (kind, size, mtime_ns) without mutating root."""
    snapshot: dict[str, tuple[str, int, int]] = {}
    root_stat = os.lstat(root)
    snapshot["."] = ("dir", root_stat.st_size, root_stat.st_mtime_ns)
    for current, dirs, files in os.walk(root, followlinks=False):
        current_path = Path(current)
        for name in sorted(dirs) + sorted(files):
            entry = current_path / name
            rel = entry.relative_to(root).as_posix()
            st = os.lstat(entry)
            if stat.S_ISLNK(st.st_mode):
                kind = "symlink"
            elif stat.S_ISDIR(st.st_mode):
                kind = "dir"
            else:
                kind = "file"
            snapshot[rel] = (kind, st.st_size, st.st_mtime_ns)
    return snapshot


def test_parse_args_doctor_and_support_bundle(tmp_path: Path) -> None:
    doctor_opts = start.parse_args(["--doctor", str(tmp_path)])
    assert doctor_opts == start.LaunchOptions(mode="doctor", doctor=tmp_path)

    out_zip = tmp_path / "bundle.zip"
    bundle_opts = start.parse_args(["--support-bundle", str(tmp_path), "--output", str(out_zip)])
    assert bundle_opts == start.LaunchOptions(mode="support-bundle", support_bundle=tmp_path, output=out_zip)


@pytest.mark.parametrize(
    "arguments",
    [
        ["--doctor", "/tmp/d", "--demo"],
        ["--doctor", "/tmp/d", "--trial", "/tmp/d"],
        ["--doctor", "/tmp/d", "--fullscreen"],
        ["--doctor", "/tmp/d", "--restore", "/tmp/b.db"],
        ["--doctor", "/tmp/d", "--agent-dir", "/tmp/a"],
        ["--doctor", "/tmp/d", "--sample-payouts"],
        ["--doctor", "/tmp/d", "--web-admin", "/tmp/web"],
        ["--doctor", "/tmp/d", "--output", "/tmp/out.zip"],
        ["--support-bundle", "/tmp/d"],
        ["--support-bundle", "/tmp/d", "--output", "/tmp/out.zip", "--demo"],
        ["--support-bundle", "/tmp/d", "--output", "/tmp/out.zip", "--trial", "/tmp/d"],
        ["--support-bundle", "/tmp/d", "--output", "/tmp/out.zip", "--fullscreen"],
        ["--support-bundle", "/tmp/d", "--output", "/tmp/out.zip", "--restore", "/tmp/b.db"],
        ["--support-bundle", "/tmp/d", "--output", "/tmp/out.zip", "--agent-dir", "/tmp/a"],
        ["--support-bundle", "/tmp/d", "--output", "/tmp/out.zip", "--sample-payouts"],
        ["--support-bundle", "/tmp/d", "--output", "/tmp/out.zip", "--web-admin", "/tmp/web"],
        ["--doctor", "/tmp/d", "--support-bundle", "/tmp/d", "--output", "/tmp/out.zip"],
        ["--demo", "--output", "/tmp/out.zip"],
        ["--trial", "/tmp/d", "--output", "/tmp/out.zip"],
    ],
)
def test_parse_args_rejects_invalid_doctor_and_support_bundle_combinations(arguments: list[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        start.parse_args(arguments)
    assert exc.value.code == 2


def test_doctor_healthy_trial_dir_is_readonly_and_skips_bootstrap(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    trial_dir = tmp_path / "trial"
    till, _ = open_past_setup(trial_dir)
    till.close()
    # Remove till.lock so we also verify missing lock file is never recreated.
    (trial_dir / "till.lock").unlink(missing_ok=True)
    assert not (trial_dir / "logs").exists()

    def _forbid(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("bootstrap_diagnostics and QGuiApplication must not run for --doctor")

    monkeypatch.setattr(start, "bootstrap_diagnostics", _forbid)
    monkeypatch.setattr(start, "QGuiApplication", _forbid)

    before = _snapshot_tree(trial_dir)
    code = start.main(["--doctor", str(trial_dir)])
    after = _snapshot_tree(trial_dir)

    assert code == 0
    assert after == before
    assert not (trial_dir / "logs").exists()
    assert not (trial_dir / "till.lock").exists()

    out = capsys.readouterr().out
    assert "[OK  ] python:" in out
    assert "[OK  ] platform:" in out
    assert "[OK  ] qt: PySide6" in out
    assert "[OK  ] sqlcipher:" in out
    assert "[OK  ] disk_space:" in out
    assert "[OK  ] lock: unlocked (till.lock not present)" in out
    assert "[OK  ] database.header: non-plaintext 16-byte header (not decrypted or verified" in out
    assert "[OK  ] files.till.key: present (32 B)" in out
    assert "[OK  ] files.till.restoring: absent" in out
    assert "Summary: HEALTHY" in out


def test_doctor_missing_dir_returns_nonzero_and_does_not_create_dir(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    missing = tmp_path / "does-not-exist"
    code = start.main(["--doctor", str(missing)])
    assert code == 1
    assert not missing.exists()
    out = capsys.readouterr().out
    assert "[FAIL] trial_dir:" in out
    assert "does not exist" in out
    assert "Summary: UNHEALTHY" in out


def test_doctor_detects_plain_sqlite_missing_key_and_unfinished_restore(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    trial_dir = tmp_path / "broken"
    trial_dir.mkdir()
    plain_db = trial_dir / "till.db"
    conn = sqlite3.connect(plain_db)
    conn.execute("CREATE TABLE t (id INTEGER)")
    conn.commit()
    conn.close()
    (trial_dir / "till.restoring").mkdir()

    before = _snapshot_tree(trial_dir)
    code = start.main(["--doctor", str(trial_dir)])
    after = _snapshot_tree(trial_dir)

    assert code == 1
    assert after == before
    out = capsys.readouterr().out
    assert "[FAIL] database.header: plain SQLite header detected (unencrypted)" in out
    assert "[FAIL] files.till.key: missing beside till.db" in out
    assert "[FAIL] files.till.restoring: present" in out
    assert "Summary: UNHEALTHY" in out


def test_doctor_reports_held_lock_without_failing_or_creating_ask_files(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    trial_dir = tmp_path / "running"
    till, _ = open_past_setup(trial_dir)
    till.close()

    lock = FolderLock(trial_dir)
    try:
        before = _snapshot_tree(trial_dir)
        code = start.main(["--doctor", str(trial_dir)])
        after = _snapshot_tree(trial_dir)
    finally:
        lock.release()

    assert code == 0
    assert after == before
    assert not list(trial_dir.glob("*.ask"))
    out = capsys.readouterr().out
    assert "[WARN] lock: held" in out
    assert "Summary: HEALTHY" in out


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="POSIX non-root read-only directory test")
def test_doctor_succeeds_on_readonly_folder(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    trial_dir = tmp_path / "ro-trial"
    till, _ = open_past_setup(trial_dir)
    till.close()

    trial_dir.chmod(0o500)
    try:
        before = _snapshot_tree(trial_dir)
        code = start.main(["--doctor", str(trial_dir)])
        after = _snapshot_tree(trial_dir)
    finally:
        trial_dir.chmod(0o700)

    assert code == 0
    assert after == before
    out = capsys.readouterr().out
    assert "writable=no" in out
    assert "Summary: HEALTHY" in out


def test_support_bundle_enforces_allowlist_redacts_logs_skips_symlinks_and_restricts_zip(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    trial_dir = tmp_path / "trial"
    till, _ = open_past_setup(trial_dir)
    till.close()

    # Plant sensitive and arbitrary files in DIR and DIR/logs
    (trial_dir / "till.db-wal").write_bytes(b"fake-wal-bytes")
    (trial_dir / "till.db-shm").write_bytes(b"fake-shm-bytes")
    (trial_dir / "secret-backup.db").write_bytes(b"backup-data")
    replaced = trial_dir / "replaced-20260101-000000-abcd"
    replaced.mkdir()
    (replaced / "till.key").write_bytes(b"x" * 32)

    logs_dir = trial_dir / "logs"
    logs_dir.mkdir()

    raw_key = bytes(range(32))
    continuous_key = raw_key.hex()
    spaced_key = recovery_text(raw_key)
    argon_hash = "$argon2id$v=19$m=65536,t=3,p=4$c29tZXNhbHQ$RdescudvJCsgt3ub+b+dWRWJTmaaJObG"

    (logs_dir / "napos.log").write_text("2026-01-01T00:00:00.000Z INFO napos ok ERR_TEST_1\n", encoding="utf-8")
    (logs_dir / "napos.log.1").write_text("2026-01-01T00:00:00.000Z WARNING napos rotated\n", encoding="utf-8")
    (logs_dir / "crash.log").write_text(
        f"Fatal Python error: ERR_NATIVE_CRASH\n"
        f"PRAGMA key = \"x'{continuous_key}'\"\n"
        f"recovery_key={spaced_key}\n"
        f"hash={argon_hash}\n"
        f"passcode=9876 email=owner@shop.example.com\n",
        encoding="utf-8",
    )
    (logs_dir / "supervisor.log").write_text(
        f"2026-01-01T00:00:00.000Z exit_code=1 token=supersecret123 contact=ops@shop.example.com key={continuous_key}\n",
        encoding="utf-8",
    )
    (logs_dir / "supervisor.log.2").write_text("2026-01-01T00:00:00.000Z exit_code=1 rotated\n", encoding="utf-8")

    # Non-allowlisted files inside logs/
    (logs_dir / "till.key").write_bytes(b"planted-key")
    (logs_dir / "napos.log.bak").write_text("should not be exported\n", encoding="utf-8")
    (logs_dir / "crash.log.1").write_text("should not be exported\n", encoding="utf-8")
    (logs_dir / "notes.txt").write_text("should not be exported\n", encoding="utf-8")
    (logs_dir / "subdir").mkdir()
    (logs_dir / "subdir" / "napos.log").write_text("nested should not be exported\n", encoding="utf-8")

    # Symlink inside logs/ with an allowlisted name pointing at till.key
    symlink_created = False
    try:
        (logs_dir / "napos.log.3").symlink_to(trial_dir / "till.key")
        symlink_created = True
    except OSError:
        # Windows without symlink privileges
        pass

    restricted_calls: list[tuple[Path, int]] = []
    real_restrict_file = support.restrict_file

    def _track_restrict(path: Path) -> None:
        restricted_calls.append((path, path.stat().st_size))
        real_restrict_file(path)

    monkeypatch.setattr(support, "restrict_file", _track_restrict)

    def _forbid(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("bootstrap_diagnostics and QGuiApplication must not run for --support-bundle")

    monkeypatch.setattr(start, "bootstrap_diagnostics", _forbid)
    monkeypatch.setattr(start, "QGuiApplication", _forbid)

    output_zip = tmp_path / "out" / "support.zip"
    before = _snapshot_tree(trial_dir)
    code = start.main(["--support-bundle", str(trial_dir), "--output", str(output_zip)])
    after = _snapshot_tree(trial_dir)

    assert code == 0
    assert after == before
    assert output_zip.is_file()
    assert len(restricted_calls) >= 2
    # First restriction happens on the empty staged temp file before any diagnostic data is written.
    staged_restricted_path, staged_size_at_restrict = restricted_calls[0]
    assert staged_restricted_path.name.endswith(".tmp")
    assert staged_size_at_restrict == 0
    assert output_zip.resolve(strict=False) in [path for path, _ in restricted_calls]
    if os.name != "nt":
        assert stat.S_IMODE(output_zip.stat().st_mode) == 0o600

    with zipfile.ZipFile(output_zip, "r") as archive:
        names = sorted(archive.namelist())
        expected = [
            "doctor.txt",
            "logs/crash.log",
            "logs/napos.log",
            "logs/napos.log.1",
            "logs/supervisor.log",
            "logs/supervisor.log.2",
        ]
        assert names == expected
        if symlink_created:
            assert "logs/napos.log.3" not in names

        doctor_txt = archive.read("doctor.txt").decode("utf-8")
        assert "napos doctor:" in doctor_txt
        assert "[OK  ] database.header: non-plaintext 16-byte header (not decrypted or verified" in doctor_txt

        crash_txt = archive.read("logs/crash.log").decode("utf-8")
        assert "ERR_NATIVE_CRASH" in crash_txt
        assert continuous_key not in crash_txt
        assert spaced_key not in crash_txt
        assert argon_hash not in crash_txt
        assert "9876" not in crash_txt
        assert "owner@shop.example.com" not in crash_txt
        assert "[REDACTED]" in crash_txt
        assert "[REDACTED_HASH]" in crash_txt
        assert "[REDACTED_EMAIL]" in crash_txt

        supervisor_txt = archive.read("logs/supervisor.log").decode("utf-8")
        assert "exit_code=1" in supervisor_txt
        assert "supersecret123" not in supervisor_txt
        assert "ops@shop.example.com" not in supervisor_txt
        assert continuous_key not in supervisor_txt
        assert "[REDACTED]" in supervisor_txt
        assert "[REDACTED_EMAIL]" in supervisor_txt
        assert "[REDACTED_KEY]" in supervisor_txt

        # Verify actual till.key bytes never appear anywhere in the archive
        actual_key_bytes = (trial_dir / "till.key").read_bytes()
        for member in names:
            data = archive.read(member)
            assert actual_key_bytes not in data

    out = capsys.readouterr().out
    assert str(output_zip) in out


def test_support_bundle_rejects_output_inside_trial_dir(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    trial_dir = tmp_path / "trial"
    trial_dir.mkdir()
    before = _snapshot_tree(trial_dir)

    for bad_output in (trial_dir / "support.zip", trial_dir / "nested" / "support.zip"):
        code = start.main(["--support-bundle", str(trial_dir), "--output", str(bad_output)])
        assert code == 1
        assert not bad_output.exists()
        err = capsys.readouterr().err
        assert "inside the trial directory" in err

    assert _snapshot_tree(trial_dir) == before


def test_doctor_and_support_bundle_run_headlessly_in_subprocess(tmp_path: Path) -> None:
    trial_dir = tmp_path / "headless-trial"
    till, _ = open_past_setup(trial_dir)
    till.close()
    logs_dir = trial_dir / "logs"
    logs_dir.mkdir(exist_ok=True)
    (logs_dir / "napos.log").write_text("2026-01-01T00:00:00.000Z INFO napos headless\n", encoding="utf-8")

    env = os.environ.copy()
    for var in ("DISPLAY", "WAYLAND_DISPLAY", "QT_QPA_PLATFORM"):
        env.pop(var, None)

    doctor_proc = subprocess.run(
        [sys.executable, "-m", "napos", "--doctor", str(trial_dir)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert doctor_proc.returncode == 0, doctor_proc.stderr
    assert "Summary: HEALTHY" in doctor_proc.stdout

    bundle_path = tmp_path / "headless-support.zip"
    bundle_proc = subprocess.run(
        [sys.executable, "-m", "napos", "--support-bundle", str(trial_dir), "--output", str(bundle_path)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert bundle_proc.returncode == 0, bundle_proc.stderr
    assert bundle_path.is_file()
    with zipfile.ZipFile(bundle_path, "r") as archive:
        assert sorted(archive.namelist()) == ["doctor.txt", "logs/napos.log"]


def test_support_constants_match_till_service() -> None:
    from napos.services import till as till_service

    assert support.DATABASE == till_service.DATABASE
    assert support.KEY == till_service.KEY
    assert support.RESTORING == till_service.RESTORING


def test_doctor_flags_missing_db_with_valid_key_or_nonempty_wal_and_empty_db_with_wal(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Missing till.db with valid-sized 32-byte till.key
    key_only = tmp_path / "key-only"
    key_only.mkdir()
    (key_only / "till.key").write_bytes(os.urandom(32))
    before = _snapshot_tree(key_only)
    code = start.main(["--doctor", str(key_only)])
    assert code == 1
    assert _snapshot_tree(key_only) == before
    out = capsys.readouterr().out
    assert "[FAIL] database.consistency: till.db is missing beside till.key" in out
    assert "Restore till.db from a backup, or remove till.key" in out
    assert "Summary: UNHEALTHY" in out

    # Missing till.db with non-empty till.db-wal
    wal_only = tmp_path / "wal-only"
    wal_only.mkdir()
    (wal_only / "till.db-wal").write_bytes(b"\x01\x02\x03\x04")
    before = _snapshot_tree(wal_only)
    code = start.main(["--doctor", str(wal_only)])
    assert code == 1
    assert _snapshot_tree(wal_only) == before
    out = capsys.readouterr().out
    assert "[FAIL] database.consistency: till.db is missing while till.db-wal is non-empty" in out
    assert "first move till.db-wal and till.db-shm to another folder" in out
    assert "Summary: UNHEALTHY" in out

    # Empty 0-byte till.db with till.db-wal present
    empty_db_wal = tmp_path / "empty-db-wal"
    empty_db_wal.mkdir()
    (empty_db_wal / "till.db").write_bytes(b"")
    (empty_db_wal / "till.db-wal").write_bytes(b"")
    before = _snapshot_tree(empty_db_wal)
    code = start.main(["--doctor", str(empty_db_wal)])
    assert code == 1
    assert _snapshot_tree(empty_db_wal) == before
    out = capsys.readouterr().out
    assert "[FAIL] database.consistency: till.db is empty (0 bytes) while till.db-wal is present" in out
    assert "first move till.db-wal and till.db-shm to another folder" in out
    assert "Summary: UNHEALTHY" in out


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="POSIX non-root inaccessible directory test")
@pytest.mark.parametrize("mode", [0o000, 0o400])
def test_doctor_handles_inaccessible_directory_without_permission_error(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    mode: int,
) -> None:
    trial_dir = tmp_path / f"locked-{mode:04o}"
    till, _ = open_past_setup(trial_dir)
    till.close()

    trial_dir.chmod(mode)
    try:
        code = start.main(["--doctor", str(trial_dir)])
    finally:
        trial_dir.chmod(0o700)

    assert code == 1
    out = capsys.readouterr().out
    assert "[FAIL] permissions.trial_dir:" in out
    assert "(not accessible)" in out
    assert "Summary: UNHEALTHY" in out


@pytest.mark.parametrize(
    ("payload", "expected_fragment"),
    [
        (b"\x00" * 4096, "all-zero 16-byte header"),
        (b"\xff" * 4096, "repeated-byte 16-byte header"),
        ((b"not a database!!\n" * 256)[:4096], "printable-text 16-byte header"),
        (bytes(range(256)) + b"\x80\x90" * 10, "too small"),
        (bytes(range(256)) * 3 + b"\x80\x90", "not a multiple of 512-byte page size"),
    ],
)
def test_doctor_flags_invalid_db_headers_and_sizes(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    payload: bytes,
    expected_fragment: str,
) -> None:
    trial_dir = tmp_path / "invalid-header"
    trial_dir.mkdir()
    (trial_dir / "till.key").write_bytes(os.urandom(32))
    (trial_dir / "till.db").write_bytes(payload)

    code = start.main(["--doctor", str(trial_dir)])
    assert code == 1
    out = capsys.readouterr().out
    assert "[FAIL] database.header:" in out
    assert expected_fragment in out
    assert "Summary: UNHEALTHY" in out


def test_doctor_and_support_bundle_survive_missing_pyside6_and_sqlcipher(tmp_path: Path) -> None:
    trial_dir = tmp_path / "dep-failure-trial"
    till, _ = open_past_setup(trial_dir)
    till.close()
    logs_dir = trial_dir / "logs"
    logs_dir.mkdir(exist_ok=True)
    (logs_dir / "napos.log").write_text("2026-01-01T00:00:00.000Z INFO napos ok\n", encoding="utf-8")

    bundle_path = tmp_path / "dep-failure-bundle.zip"
    blocker_script = (
        "import sys\n"
        "class _Blocker:\n"
        "    def find_spec(self, fullname, path=None, target=None):\n"
        "        root = fullname.split('.', 1)[0]\n"
        "        if root in ('PySide6', 'sqlcipher3'):\n"
        "            raise ImportError(f'blocked {fullname}')\n"
        "        return None\n"
        "sys.meta_path.insert(0, _Blocker())\n"
        "from napos.__main__ import main\n"
        "raise SystemExit(main(sys.argv[1:]))\n"
    )

    doctor_proc = subprocess.run(
        [sys.executable, "-c", blocker_script, "--doctor", str(trial_dir)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert doctor_proc.returncode == 1, doctor_proc.stderr
    assert doctor_proc.stderr == ""
    assert "[FAIL] qt: PySide6/Qt unavailable" in doctor_proc.stdout
    assert "[FAIL] sqlcipher: SQLCipher unavailable" in doctor_proc.stdout
    assert "[OK  ] database.header: non-plaintext 16-byte header" in doctor_proc.stdout
    assert "Summary: UNHEALTHY" in doctor_proc.stdout

    bundle_proc = subprocess.run(
        [sys.executable, "-c", blocker_script, "--support-bundle", str(trial_dir), "--output", str(bundle_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert bundle_proc.returncode == 0, bundle_proc.stderr
    assert bundle_path.is_file()
    with zipfile.ZipFile(bundle_path, "r") as archive:
        assert sorted(archive.namelist()) == ["doctor.txt", "logs/napos.log"]
        doctor_txt = archive.read("doctor.txt").decode("utf-8")
        assert "[FAIL] qt: PySide6/Qt unavailable" in doctor_txt
        assert "[FAIL] sqlcipher: SQLCipher unavailable" in doctor_txt


def test_support_bundle_rejects_hardlinked_log_files(tmp_path: Path) -> None:
    trial_dir = tmp_path / "hardlink-logs-trial"
    till, _ = open_past_setup(trial_dir)
    till.close()
    logs_dir = trial_dir / "logs"
    logs_dir.mkdir(exist_ok=True)
    (logs_dir / "napos.log").write_text("2026-01-01T00:00:00.000Z INFO napos ok\n", encoding="utf-8")

    try:
        os.link(trial_dir / "till.key", logs_dir / "napos.log.4")
        os.link(trial_dir / "till.db", logs_dir / "supervisor.log.4")
    except OSError:
        pytest.skip("hard links not supported in this environment")

    output_zip = tmp_path / "hardlink-logs-bundle.zip"
    before = _snapshot_tree(trial_dir)
    result = support.create_support_bundle(trial_dir, output_zip)
    assert _snapshot_tree(trial_dir) == before

    assert result.entries == ("doctor.txt", "logs/napos.log")
    assert any("logs/napos.log.4 (hard-linked file)" in item for item in result.skipped)
    assert any("logs/supervisor.log.4 (hard-linked file)" in item for item in result.skipped)

    actual_key = (trial_dir / "till.key").read_bytes()
    with zipfile.ZipFile(output_zip, "r") as archive:
        assert sorted(archive.namelist()) == ["doctor.txt", "logs/napos.log"]
        for member in archive.namelist():
            assert actual_key not in archive.read(member)


def test_support_bundle_staged_publication_protects_hardlinked_output(tmp_path: Path) -> None:
    trial_dir = tmp_path / "hardlink-out-trial"
    till, _ = open_past_setup(trial_dir)
    till.close()

    original_db = (trial_dir / "till.db").read_bytes()
    original_key = (trial_dir / "till.key").read_bytes()

    out_dir = tmp_path / "external-out"
    out_dir.mkdir()
    db_link = out_dir / "support-db-link.zip"
    key_link = out_dir / "support-key-link.zip"
    try:
        os.link(trial_dir / "till.db", db_link)
        os.link(trial_dir / "till.key", key_link)
    except OSError:
        pytest.skip("hard links not supported in this environment")

    before = _snapshot_tree(trial_dir)
    assert start.main(["--support-bundle", str(trial_dir), "--output", str(db_link)]) == 0
    assert start.main(["--support-bundle", str(trial_dir), "--output", str(key_link)]) == 0
    assert _snapshot_tree(trial_dir) == before

    assert (trial_dir / "till.db").read_bytes() == original_db
    assert (trial_dir / "till.key").read_bytes() == original_key
    for archive_path in (db_link, key_link):
        with zipfile.ZipFile(archive_path, "r") as archive:
            assert "doctor.txt" in archive.namelist()
    assert not list(out_dir.glob(".*.tmp"))


def test_doctor_gives_unfinished_restore_precedence_over_repair_advice(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Unfinished restore with missing till.db, existing till.key, and non-empty till.db-wal
    mid_restore = tmp_path / "mid-restore"
    mid_restore.mkdir()
    (mid_restore / "till.restoring").mkdir()
    (mid_restore / "till.key").write_bytes(os.urandom(32))
    (mid_restore / "till.db-wal").write_bytes(b"\x01\x02\x03\x04")

    code = start.main(["--doctor", str(mid_restore)])
    assert code == 1
    out = capsys.readouterr().out
    assert "[FAIL] files.till.restoring: present" in out
    assert "napos --resume DIR" in out
    assert out.index("files.till.restoring:") < out.index("database.header:")
    assert out.index("files.till.restoring:") < out.index("files.till.key:")
    assert out.index("files.till.restoring:") < out.index("database.consistency:")
    assert "remove till.key" not in out
    assert "first move till.db-wal" not in out
    assert "Restore till.db from a backup" not in out

    # Unfinished restore with till.db present and till.key missing
    mid_restore_missing_key = tmp_path / "mid-restore-missing-key"
    mid_restore_missing_key.mkdir()
    (mid_restore_missing_key / "till.restoring").mkdir()
    (mid_restore_missing_key / "till.db").write_bytes(os.urandom(4096))

    code = start.main(["--doctor", str(mid_restore_missing_key)])
    assert code == 1
    out = capsys.readouterr().out
    assert out.index("files.till.restoring:") < out.index("files.till.key:")
    assert "restore till.key from recovery key" not in out
    assert "napos --resume DIR" in out


def test_support_bundle_hides_non_allowlisted_log_filenames_in_doctor_txt(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    trial_dir = tmp_path / "private-names-trial"
    till, _ = open_past_setup(trial_dir)
    till.close()
    logs_dir = trial_dir / "logs"
    logs_dir.mkdir(exist_ok=True)
    (logs_dir / "napos.log").write_text("2026-01-01T00:00:00.000Z INFO napos ok\n", encoding="utf-8")
    (logs_dir / "private-customer-notes.txt").write_text("private\n", encoding="utf-8")
    (logs_dir / "secret-export.csv").write_text("private\n", encoding="utf-8")
    (logs_dir / "napos.log.bak").write_text("private\n", encoding="utf-8")

    output_zip = tmp_path / "private-names-bundle.zip"
    assert start.main(["--support-bundle", str(trial_dir), "--output", str(output_zip)]) == 0
    capsys.readouterr()

    with zipfile.ZipFile(output_zip, "r") as archive:
        doctor_txt = archive.read("doctor.txt").decode("utf-8")
        assert "napos.log" in doctor_txt
        assert "3 non-allowlisted entries omitted" in doctor_txt
        assert "private-customer-notes.txt" not in doctor_txt
        assert "secret-export.csv" not in doctor_txt
        assert "napos.log.bak" not in doctor_txt

    # Local --doctor still reports the full local logs directory inventory.
    assert start.main(["--doctor", str(trial_dir)]) == 0
    local_out = capsys.readouterr().out
    assert "private-customer-notes.txt" in local_out


def test_support_bundle_bounds_per_file_and_aggregate_log_sizes(tmp_path: Path) -> None:
    trial_dir = tmp_path / "bounded-trial"
    till, _ = open_past_setup(trial_dir)
    till.close()
    logs_dir = trial_dir / "logs"
    logs_dir.mkdir(exist_ok=True)

    (logs_dir / "napos.log").write_text(
        "2026-01-01T00:00:00.000Z INFO token=secret123 email=owner@shop.example.com\n" + ("A" * 500 + "\n"),
        encoding="utf-8",
    )
    (logs_dir / "napos.log.1").write_text("B" * 500 + "\n", encoding="utf-8")
    (logs_dir / "supervisor.log").write_text("C" * 500 + "\n", encoding="utf-8")

    output_zip = tmp_path / "bounded-bundle.zip"
    result = support.create_support_bundle(trial_dir, output_zip, max_file_bytes=256, max_total_bytes=400)

    assert result.entries == ("doctor.txt", "logs/napos.log", "logs/napos.log.1")
    assert any("logs/supervisor.log (aggregate size limit reached)" in item for item in result.skipped)

    with zipfile.ZipFile(output_zip, "r") as archive:
        assert sorted(archive.namelist()) == ["doctor.txt", "logs/napos.log", "logs/napos.log.1"]
        log0 = archive.read("logs/napos.log").decode("utf-8")
        assert "secret123" not in log0
        assert "owner@shop.example.com" not in log0
        assert "[REDACTED]" in log0
        assert "[REDACTED_EMAIL]" in log0
        assert "[TRUNCATED: support bundle size limit reached]" in log0

        log1 = archive.read("logs/napos.log.1").decode("utf-8")
        assert "[TRUNCATED: support bundle size limit reached]" in log1
        assert len(log1.encode("utf-8")) < 256


def test_doctor_distinguishes_recoverable_interrupted_first_start(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Empty till.db, no WAL, missing till.key -> recoverable interrupted first start
    missing_key_dir = tmp_path / "interrupted-missing-key"
    missing_key_dir.mkdir()
    (missing_key_dir / "till.db").write_bytes(b"")

    before = _snapshot_tree(missing_key_dir)
    code = start.main(["--doctor", str(missing_key_dir)])
    assert code == 0
    assert _snapshot_tree(missing_key_dir) == before
    out = capsys.readouterr().out
    assert "[WARN] database.header: till.db is empty (0 bytes)" in out
    assert "interrupted first start" in out
    assert "[WARN] files.till.key: missing beside empty till.db with no WAL" in out
    assert "restore till.key from recovery key" not in out
    assert "Summary: HEALTHY" in out

    # Empty till.db, no WAL, empty 0-byte till.key -> recoverable interrupted first start
    empty_key_dir = tmp_path / "interrupted-empty-key"
    empty_key_dir.mkdir()
    (empty_key_dir / "till.db").write_bytes(b"")
    (empty_key_dir / "till.key").write_bytes(b"")

    before = _snapshot_tree(empty_key_dir)
    code = start.main(["--doctor", str(empty_key_dir)])
    assert code == 0
    assert _snapshot_tree(empty_key_dir) == before
    out = capsys.readouterr().out
    assert "[WARN] database.header: till.db is empty (0 bytes)" in out
    assert "[WARN] files.till.key: empty (0 bytes) beside empty till.db with no WAL" in out
    assert "Summary: HEALTHY" in out

    # Empty till.db, no WAL, existing 32-byte till.key -> still FAIL (not interrupted first start)
    written_key_dir = tmp_path / "empty-db-written-key"
    written_key_dir.mkdir()
    (written_key_dir / "till.db").write_bytes(b"")
    (written_key_dir / "till.key").write_bytes(os.urandom(32))

    code = start.main(["--doctor", str(written_key_dir)])
    assert code == 1
    out = capsys.readouterr().out
    assert "[FAIL] database.header: till.db is empty (0 bytes)" in out
    assert "Summary: UNHEALTHY" in out

    # Empty till.db WITH till.db-wal and missing key -> unsafe WAL case still FAIL
    unsafe_wal_dir = tmp_path / "empty-db-with-wal-missing-key"
    unsafe_wal_dir.mkdir()
    (unsafe_wal_dir / "till.db").write_bytes(b"")
    (unsafe_wal_dir / "till.db-wal").write_bytes(b"")

    code = start.main(["--doctor", str(unsafe_wal_dir)])
    assert code == 1
    out = capsys.readouterr().out
    assert "[FAIL] database.consistency: till.db is empty (0 bytes) while till.db-wal is present" in out
    assert "first move till.db-wal and till.db-shm to another folder" in out
    assert "Summary: UNHEALTHY" in out


def test_support_bundle_handles_chunk_and_truncation_boundary_secret_splits(tmp_path: Path) -> None:
    trial_dir = tmp_path / "boundary-secrets-trial"
    till, _ = open_past_setup(trial_dir)
    till.close()
    logs_dir = trial_dir / "logs"
    logs_dir.mkdir(exist_ok=True)

    chunk_size = support._STREAM_CHUNK_BYTES
    raw_key = bytes(range(32))
    continuous_key = raw_key.hex()
    key_first_half = continuous_key[:32]
    key_second_half = continuous_key[32:]

    # 1. Normal-length line whose recovery key straddles the 64 KiB read chunk boundary.
    line_template = "2026-01-01T00:00:00.000Z INFO ok padding\n"
    repeat_count = (chunk_size // len(line_template)) - 1
    prefix = line_template * repeat_count
    # Position the secret line so the 64-hex key splits right across chunk_size.
    pad_len = max(0, chunk_size - len(prefix) - len("key=") - 32)
    straddling_line = f"{'x' * pad_len}key={continuous_key} email=owner@shop.example.com\n"
    (logs_dir / "napos.log").write_text(prefix + straddling_line + "after-straddle\n", encoding="utf-8")

    # 2. Overlong single line (>64 KiB) with a secret split across the chunk boundary.
    overlong_line = ("A" * (chunk_size - 20)) + f"token=splitsecret999 {continuous_key} " + ("B" * 200) + "\n"
    (logs_dir / "supervisor.log").write_text(
        overlong_line + "2026-01-01T00:00:00.000Z INFO after-overlong\n",
        encoding="utf-8",
    )

    # 3. Secrets cut right at the max_file_bytes truncation boundary.
    truncated_header = "2026-01-01T00:00:00.000Z INFO kept-line\n"
    truncated_secret_line = (
        f'recovery_key={continuous_key} password="supersecretquotedvalue" email=owner@shop.example.com\n'
    )
    (logs_dir / "crash.log").write_text(truncated_header + truncated_secret_line, encoding="utf-8")

    # Full-size bundle checks (1) normal straddling line and (2) overlong line omission.
    full_zip = tmp_path / "full-boundary.zip"
    support.create_support_bundle(trial_dir, full_zip)
    with zipfile.ZipFile(full_zip, "r") as archive:
        napos_txt = archive.read("logs/napos.log").decode("utf-8")
        assert key_first_half not in napos_txt
        assert key_second_half not in napos_txt
        assert "owner@shop.example.com" not in napos_txt
        assert "[REDACTED_KEY]" in napos_txt
        assert "[REDACTED_EMAIL]" in napos_txt
        assert "after-straddle" in napos_txt

        supervisor_txt = archive.read("logs/supervisor.log").decode("utf-8")
        assert "splitsecret999" not in supervisor_txt
        assert key_first_half not in supervisor_txt
        assert key_second_half not in supervisor_txt
        assert "[OMITTED: log line exceeded maximum length]" in supervisor_txt
        assert "after-overlong" in supervisor_txt

    # Bounded bundle cuts crash.log mid-secret (50 chars into the 64-hex recovery key).
    cutoff = len(truncated_header.encode("utf-8")) + len("recovery_key=") + 50
    trunc_zip = tmp_path / "trunc-boundary.zip"
    support.create_support_bundle(trial_dir, trunc_zip, max_file_bytes=cutoff, max_total_bytes=cutoff * 4)
    with zipfile.ZipFile(trunc_zip, "r") as archive:
        crash_txt = archive.read("logs/crash.log").decode("utf-8")
        assert "kept-line" in crash_txt
        assert key_first_half not in crash_txt
        assert "supersecretquotedvalue" not in crash_txt
        assert "owner@shop.example.com" not in crash_txt
        assert "[TRUNCATED: support bundle size limit reached]" in crash_txt


def test_support_bundle_fails_without_writing_when_staged_protection_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    trial_dir = tmp_path / "acl-fail-trial"
    till, _ = open_past_setup(trial_dir)
    till.close()
    logs_dir = trial_dir / "logs"
    logs_dir.mkdir(exist_ok=True)
    (logs_dir / "napos.log").write_text("2026-01-01T00:00:00.000Z INFO ok\n", encoding="utf-8")

    out_dir = tmp_path / "out"
    output_zip = out_dir / "support.zip"
    observed_sizes: list[int] = []

    def _fail_restrict(path: Path) -> None:
        observed_sizes.append(path.stat().st_size)
        raise OSError("ACL restriction denied")

    monkeypatch.setattr(support, "restrict_file", _fail_restrict)
    with pytest.raises(OSError, match="ACL restriction denied"):
        support.create_support_bundle(trial_dir, output_zip)

    assert observed_sizes == [0]
    assert not output_zip.exists()
    assert not list(out_dir.glob(".*.tmp"))

    # On POSIX, also verify that failing the post-restrict mode check aborts before writing data.
    if os.name != "nt":
        real_fstat = os.fstat

        def _fake_wide_mode(fd: int) -> os.stat_result:
            st = real_fstat(fd)
            return os.stat_result(
                (
                    stat.S_IFREG | 0o644,
                    st.st_ino,
                    st.st_dev,
                    st.st_nlink,
                    st.st_uid,
                    st.st_gid,
                    st.st_size,
                    st.st_atime,
                    st.st_mtime,
                    st.st_ctime,
                )
            )

        monkeypatch.setattr(support, "restrict_file", lambda _p: None)
        monkeypatch.setattr(support.os, "fstat", _fake_wide_mode)
        with pytest.raises(PermissionError, match="expected 0600"):
            support.create_support_bundle(trial_dir, output_zip)

        assert not output_zip.exists()
        assert not list(out_dir.glob(".*.tmp"))

    # Verify Windows security-descriptor verification rejects volumes without ACLs before writing.
    monkeypatch.undo()
    monkeypatch.setattr(support, "restrict_file", lambda _p: None)
    monkeypatch.setattr(support, "is_link", lambda _p: False)
    monkeypatch.setattr(support, "windows_owner_sid", lambda _p: None)
    monkeypatch.setattr(support.os, "name", "nt")
    with pytest.raises(PermissionError, match="security descriptors"):
        support._ensure_private_staged_file(tmp_path / "dummy.tmp", -1)


def test_support_bundle_separates_source_read_errors_from_archive_write_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    trial_dir = tmp_path / "io-errors-trial"
    till, _ = open_past_setup(trial_dir)
    till.close()
    logs_dir = trial_dir / "logs"
    logs_dir.mkdir(exist_ok=True)
    # napos.log is larger than one read chunk so a failure on the 2nd read tests mid-stream abort.
    (logs_dir / "napos.log").write_text(
        "line1\n" + ("A" * (support._STREAM_CHUNK_BYTES + 100)) + "\n", encoding="utf-8"
    )
    (logs_dir / "supervisor.log").write_text("2026-01-01T00:00:00.000Z INFO supervisor ok\n", encoding="utf-8")

    # 1. Source read error mid-stream: napos.log is skipped, not left partial in ZIP, and doesn't consume total limit.
    real_read = os.read
    log_read_calls = 0

    def _fail_second_log_read(fd: int, size: int) -> bytes:
        nonlocal log_read_calls
        if size > 16:
            log_read_calls += 1
            if log_read_calls == 2:
                raise OSError("simulated disk read error")
        return real_read(fd, size)

    monkeypatch.setattr(support.os, "read", _fail_second_log_read)
    out_zip = tmp_path / "read-error-bundle.zip"
    result = support.create_support_bundle(
        trial_dir,
        out_zip,
        max_file_bytes=support._STREAM_CHUNK_BYTES * 2,
        max_total_bytes=support._STREAM_CHUNK_BYTES + 500,
    )
    monkeypatch.undo()

    assert log_read_calls >= 3
    assert result.entries == ("doctor.txt", "logs/supervisor.log")
    assert any("logs/napos.log (unreadable: simulated disk read error)" in item for item in result.skipped)
    with zipfile.ZipFile(out_zip, "r") as archive:
        assert sorted(archive.namelist()) == ["doctor.txt", "logs/supervisor.log"]
        assert "supervisor ok" in archive.read("logs/supervisor.log").decode("utf-8")

    # 2. Destination archive write error: must propagate and clean up staged file (not report log unreadable).
    real_writestr = zipfile.ZipFile.writestr

    def _fail_log_write(
        self: zipfile.ZipFile, zinfo_or_arcname: object, data: object, *args: object, **kwargs: object
    ) -> None:
        if zinfo_or_arcname == "logs/napos.log":
            raise OSError("No space left on device")
        real_writestr(self, zinfo_or_arcname, data, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(zipfile.ZipFile, "writestr", _fail_log_write)
    dest_dir = tmp_path / "dest-fail"
    dest_zip = dest_dir / "support.zip"
    with pytest.raises(OSError, match="No space left on device"):
        support.create_support_bundle(trial_dir, dest_zip)

    assert not dest_zip.exists()
    assert not list(dest_dir.glob(".*.tmp"))


def test_support_bundle_normalizes_parent_traversal_without_mutating_trial_dir(tmp_path: Path) -> None:
    trial_dir = tmp_path / "traversal-trial"
    till, _ = open_past_setup(trial_dir)
    till.close()

    before = _snapshot_tree(trial_dir)
    tricky_output = trial_dir / "nonexistent-inside" / ".." / ".." / "outside-bundle.zip"
    tricky_nested = trial_dir / "another-inside" / ".." / ".." / "nested-out" / "outside-bundle.zip"

    for candidate, expected_file in (
        (tricky_output, tmp_path / "outside-bundle.zip"),
        (tricky_nested, tmp_path / "nested-out" / "outside-bundle.zip"),
    ):
        assert start.main(["--support-bundle", str(trial_dir), "--output", str(candidate)]) == 0
        assert expected_file.is_file()
        assert not (trial_dir / "nonexistent-inside").exists()
        assert not (trial_dir / "another-inside").exists()

    assert _snapshot_tree(trial_dir) == before
