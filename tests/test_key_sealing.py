"""Tests for versioned till.key envelopes, DPAPI, systemd-creds, --seal-key, and --health."""

from __future__ import annotations

import ctypes
import json
import logging
import os
import secrets
import stat
import struct
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from trial import open_past_setup

from napos.__main__ import main, parse_args
from napos.data import keys
from napos.data.database import backup, connect, open_encrypted
from napos.data.keys import (
    ENVELOPE_MAGIC,
    ENVELOPE_VERSION,
    LENGTH,
    MAX_KEY_FILE_BYTES,
    create_key,
    inspect_key_protection,
    key_from_recovery,
    pack_envelope,
    read_key,
    recovery_text,
    replace_key_sealed,
    restore_key,
    unpack_envelope,
    write_key,
)
from napos.data.lock import FolderLock
from napos.services import restore
from napos.services.health import check_health
from napos.services.restore import RestoreError, Unfinished, rotate_key, seal_till_key
from napos.services.till import Till


def make_trial(folder: Path) -> Till:
    till, _ = open_past_setup(folder)
    return till


class _FakeDllFunc:
    def __init__(self, func: Any) -> None:
        self._func = func
        self.argtypes: Any = None
        self.restype: Any = None

    def __call__(self, *args: Any) -> Any:
        return self._func(*args)


class _FakeCrypt32:
    """In-memory stand-in for crypt32.dll to test DPAPI ctypes marshalling on all platforms."""

    def __init__(self, *, xor_mask: int = 0x5A, fail_protect: int = 0, fail_unprotect: int = 0) -> None:
        self.xor_mask = xor_mask
        self.fail_protect = fail_protect
        self.fail_unprotect = fail_unprotect
        self.last_error = 0
        self.protect_flags: list[int] = []
        self.unprotect_flags: list[int] = []
        self.allocated: dict[int, ctypes.Array[ctypes.c_char]] = {}
        self.freed: list[int] = []
        self.freed_contents: dict[int, bytes] = {}
        self.CryptProtectData = _FakeDllFunc(self._protect)
        self.CryptUnprotectData = _FakeDllFunc(self._unprotect)

    def _alloc(self, data: bytes) -> tuple[int, int]:
        buf = ctypes.create_string_buffer(data, len(data))
        address = ctypes.addressof(buf)
        self.allocated[address] = buf
        return address, len(data)

    def _protect(
        self,
        in_blob_ref: Any,
        _description: Any,
        _entropy: Any,
        _reserved: Any,
        _prompt: Any,
        flags: int,
        out_blob_ref: Any,
    ) -> int:
        self.protect_flags.append(flags)
        if self.fail_protect:
            self.last_error = self.fail_protect
            return 0
        in_blob = in_blob_ref._obj
        raw = ctypes.string_at(in_blob.pbData, in_blob.cbData)
        sealed = b"DPAPI!" + bytes(byte ^ self.xor_mask for byte in raw)
        address, size = self._alloc(sealed)
        out_blob = out_blob_ref._obj
        out_blob.cbData = size
        out_blob.pbData = address
        return 1

    def _unprotect(
        self,
        in_blob_ref: Any,
        _description: Any,
        _entropy: Any,
        _reserved: Any,
        _prompt: Any,
        flags: int,
        out_blob_ref: Any,
    ) -> int:
        self.unprotect_flags.append(flags)
        if self.fail_unprotect:
            self.last_error = self.fail_unprotect
            return 0
        in_blob = in_blob_ref._obj
        sealed = ctypes.string_at(in_blob.pbData, in_blob.cbData)
        if not sealed.startswith(b"DPAPI!"):
            self.last_error = 13
            return 0
        raw = bytes(byte ^ self.xor_mask for byte in sealed[6:])
        address, size = self._alloc(raw)
        out_blob = out_blob_ref._obj
        out_blob.cbData = size
        out_blob.pbData = address
        return 1


class _FakeKernel32:
    def __init__(self, crypt32: _FakeCrypt32) -> None:
        self._crypt32 = crypt32
        self.LocalFree = _FakeDllFunc(self._local_free)

    def _local_free(self, address: int) -> None:
        buf = self._crypt32.allocated.pop(address)
        self._crypt32.freed.append(address)
        self._crypt32.freed_contents[address] = bytes(buf)


def _patch_systemd_creds_roundtrip(
    monkeypatch: pytest.MonkeyPatch,
    *,
    has_tpm2: bool = True,
    decrypt_fail_code: int = 0,
    recorded_commands: list[list[str]] | None = None,
) -> None:
    """Mock Linux systemd-creds encrypt/decrypt over stdin/stdout pipes."""
    monkeypatch.setattr(keys.sys, "platform", "linux")
    monkeypatch.setattr(keys, "_is_linux", lambda: True)
    monkeypatch.setattr(keys, "_find_systemd_creds", lambda: "/usr/bin/systemd-creds")
    real_run = subprocess.run

    def fake_run(
        command: list[str],
        *args: Any,
        **kwargs: Any,
    ) -> subprocess.CompletedProcess[bytes]:
        if not command or command[0] != "/usr/bin/systemd-creds":
            return real_run(command, *args, **kwargs)
        assert kwargs.get("check") is False and kwargs.get("capture_output") is True and kwargs.get("timeout")
        input_bytes: bytes | None = kwargs.get("input")
        if recorded_commands is not None:
            recorded_commands.append(list(command))
        verb = command[1]
        if verb == "has-tpm2":
            return subprocess.CompletedProcess(command, 0 if has_tpm2 else 1, b"", b"")
        if verb == "encrypt":
            assert command[-2:] == ["-", "-"]
            assert input_bytes is not None
            return subprocess.CompletedProcess(command, 0, b"SDCREDS:" + bytes(b ^ 0xA5 for b in input_bytes), b"")
        if verb == "decrypt":
            assert command[-2:] == ["-", "-"]
            if decrypt_fail_code:
                return subprocess.CompletedProcess(command, decrypt_fail_code, b"", b"decryption failed")
            assert input_bytes is not None and input_bytes.startswith(b"SDCREDS:")
            return subprocess.CompletedProcess(command, 0, bytes(b ^ 0xA5 for b in input_bytes[8:]), b"")
        raise AssertionError(f"Unexpected systemd-creds verb: {verb}")

    monkeypatch.setattr(keys.subprocess, "run", fake_run)


# --- Envelope format and legacy compatibility ---


def test_pack_and_unpack_envelope_roundtrip() -> None:
    raw_key = secrets.token_bytes(LENGTH)
    for backend, payload in (("raw", raw_key), ("dpapi", b"cipher-dpapi"), ("systemd-creds", b"cipher-sd")):
        envelope = pack_envelope(backend, payload)
        assert envelope.startswith(ENVELOPE_MAGIC)
        assert unpack_envelope(envelope) == (backend, payload)


@pytest.mark.parametrize(
    "bad_envelope",
    [
        b"WRONGMAG" + b"\x01\x03raw" + struct.pack(">I", 32) + b"x" * 32,
        ENVELOPE_MAGIC,  # truncated before version
        ENVELOPE_MAGIC + struct.pack(">BB", ENVELOPE_VERSION + 1, 3) + b"raw" + struct.pack(">I", 32) + b"x" * 32,
        ENVELOPE_MAGIC + struct.pack(">BB", ENVELOPE_VERSION, 0) + struct.pack(">I", 32) + b"x" * 32,
        ENVELOPE_MAGIC + struct.pack(">BB", ENVELOPE_VERSION, 7) + b"unknown" + struct.pack(">I", 4) + b"abcd",
        ENVELOPE_MAGIC + struct.pack(">BB", ENVELOPE_VERSION, 3) + b"raw" + struct.pack(">I", 32) + b"x" * 31,
        ENVELOPE_MAGIC + struct.pack(">BB", ENVELOPE_VERSION, 3) + b"raw" + struct.pack(">I", 32) + b"x" * 33,
        ENVELOPE_MAGIC + struct.pack(">BB", ENVELOPE_VERSION, 3) + b"raw" + struct.pack(">I", 16) + b"x" * 16,
        ENVELOPE_MAGIC + struct.pack(">BB", ENVELOPE_VERSION, 5) + b"dpapi" + struct.pack(">I", 0),
        ENVELOPE_MAGIC + b"\x01\x05dpapi" + b"\x00\x00",  # truncated payload length
    ],
)
def test_read_key_rejects_malformed_and_truncated_envelopes(tmp_path: Path, bad_envelope: bytes) -> None:
    path = tmp_path / "till.key"
    path.write_bytes(bad_envelope)
    if os.name != "nt":
        os.chmod(path, 0o600)
    with pytest.raises(ValueError, match="not a database key"):
        read_key(path)
    with pytest.raises(ValueError, match="not a database key"):
        inspect_key_protection(path)


def test_read_key_rejects_oversized_envelope(tmp_path: Path) -> None:
    path = tmp_path / "till.key"
    oversized = ENVELOPE_MAGIC + b"\x01\x05dpapi" + struct.pack(">I", MAX_KEY_FILE_BYTES) + b"a" * MAX_KEY_FILE_BYTES
    path.write_bytes(oversized)
    if os.name != "nt":
        os.chmod(path, 0o600)
    with pytest.raises(ValueError, match="not a database key"):
        read_key(path)
    with pytest.raises(ValueError, match="not a database key"):
        inspect_key_protection(path)


def test_legacy_32_byte_key_is_readable_and_inspected_as_legacy_raw(tmp_path: Path) -> None:
    raw_key = secrets.token_bytes(LENGTH)
    path = tmp_path / "till.key"
    path.write_bytes(raw_key)
    if os.name != "nt":
        os.chmod(path, 0o600)
    assert inspect_key_protection(path) == "legacy-raw"
    assert read_key(path) == raw_key
    assert key_from_recovery(recovery_text(raw_key)) == raw_key


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits are not enforced on Windows")
def test_inspect_key_protection_is_strictly_read_only_on_unsafe_permissions(tmp_path: Path) -> None:
    path = tmp_path / "till.key"
    path.write_bytes(secrets.token_bytes(LENGTH))
    os.chmod(path, 0o644)
    with pytest.raises(PermissionError, match="Unsafe key permissions"):
        inspect_key_protection(path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o644


# --- Windows DPAPI backend ---


def test_dpapi_mocked_roundtrip_and_localfree_cleanup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    crypt32 = _FakeCrypt32()
    kernel32 = _FakeKernel32(crypt32)
    monkeypatch.setattr(keys.sys, "platform", "win32")
    monkeypatch.setattr(keys, "_windows_dpapi_dlls", lambda: (crypt32, kernel32))

    raw_key = secrets.token_bytes(LENGTH)
    key_path = tmp_path / "till.key"
    assert write_key(key_path, raw_key) == raw_key

    assert inspect_key_protection(key_path) == "dpapi"
    assert raw_key not in key_path.read_bytes()
    assert crypt32.protect_flags == [keys._CRYPTPROTECT_UI_FORBIDDEN]
    assert len(crypt32.allocated) == 0
    assert len(crypt32.freed) == 1

    assert read_key(key_path) == raw_key
    assert crypt32.unprotect_flags == [keys._CRYPTPROTECT_UI_FORBIDDEN]
    assert len(crypt32.allocated) == 0
    assert len(crypt32.freed) == 2
    # The unsealed plaintext buffer must have been zeroed before LocalFree.
    unsealed_addr = crypt32.freed[1]
    assert crypt32.freed_contents[unsealed_addr] == b"\x00" * LENGTH


def test_dpapi_unseal_failure_gives_actionable_recovery_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    crypt32 = _FakeCrypt32()
    kernel32 = _FakeKernel32(crypt32)
    monkeypatch.setattr(keys.sys, "platform", "win32")
    monkeypatch.setattr(keys, "_windows_dpapi_dlls", lambda: (crypt32, kernel32))

    raw_key = secrets.token_bytes(LENGTH)
    key_path = tmp_path / "till.key"
    write_key(key_path, raw_key)

    # Simulate another user or machine (NTE_BAD_KEY_STATE = 0x8009000B)
    crypt32.fail_unprotect = 0x8009000B
    with pytest.raises(OSError, match="64-hex recovery key") as exc_info:
        read_key(key_path)
    assert raw_key.hex() not in str(exc_info.value)
    assert len(crypt32.allocated) == 0


@pytest.mark.skipif(sys.platform != "win32", reason="Real Windows DPAPI requires Windows")
def test_dpapi_real_windows_roundtrip(tmp_path: Path) -> None:
    key_path = tmp_path / "till.key"
    key = create_key(key_path)
    assert inspect_key_protection(key_path) == "dpapi"
    assert key not in key_path.read_bytes()
    assert read_key(key_path) == key


# --- Linux systemd-creds backend and raw fallback ---


@pytest.mark.parametrize(("has_tpm2", "expected_mode"), [(True, "--with-key=host+tpm2"), (False, "--with-key=host")])
def test_systemd_creds_roundtrip_uses_pipes_and_tpm2_binding(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    has_tpm2: bool,
    expected_mode: str,
) -> None:
    commands: list[list[str]] = []
    _patch_systemd_creds_roundtrip(monkeypatch, has_tpm2=has_tpm2, recorded_commands=commands)

    key_path = tmp_path / "till.key"
    key = create_key(key_path)

    assert inspect_key_protection(key_path) == "systemd-creds"
    assert key not in key_path.read_bytes()
    assert read_key(key_path) == key

    encrypt_cmd = next(cmd for cmd in commands if cmd[1] == "encrypt")
    decrypt_cmd = next(cmd for cmd in commands if cmd[1] == "decrypt")
    assert expected_mode in encrypt_cmd
    assert encrypt_cmd[-2:] == ["-", "-"]
    assert decrypt_cmd[-2:] == ["-", "-"]
    # Key material must never appear in command-line arguments.
    key_hex = key.hex()
    assert all(key_hex not in arg for cmd in commands for arg in cmd)


def test_systemd_creds_decrypt_failure_gives_actionable_recovery_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_systemd_creds_roundtrip(monkeypatch, has_tpm2=False)
    key_path = tmp_path / "till.key"
    key = create_key(key_path)

    _patch_systemd_creds_roundtrip(monkeypatch, has_tpm2=False, decrypt_fail_code=1)
    with pytest.raises(OSError, match="64-hex recovery key") as exc_info:
        read_key(key_path)
    assert key.hex() not in str(exc_info.value)


def test_systemd_creds_mock_works_when_os_name_is_nt_and_delegates_other_subprocesses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key_path = tmp_path / "till.key"
    monkeypatch.setattr(keys, "restrict_file", lambda _path: None)
    monkeypatch.setattr(keys.os, "name", "nt")
    _patch_systemd_creds_roundtrip(monkeypatch, has_tpm2=False)

    key = create_key(key_path)
    assert inspect_key_protection(key_path) == "systemd-creds"
    assert read_key(key_path) == key

    # Non-systemd-creds subprocess calls (such as Windows icacls.exe/whoami.exe) must pass through.
    done = subprocess.run([sys.executable, "-c", "print('ok')"], check=True, capture_output=True, timeout=10)
    assert done.stdout.strip() == b"ok"

    monkeypatch.setattr(keys, "_is_linux", lambda: False)
    with pytest.raises(OSError, match="cannot be unsealed here"):
        read_key(key_path)


def test_fallback_to_raw_envelope_logs_warning_without_leaking_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(keys.sys, "platform", "linux")
    monkeypatch.setattr(keys, "_is_linux", lambda: True)
    monkeypatch.setattr(keys, "_find_systemd_creds", lambda: None)

    key_path = tmp_path / "till.key"
    with caplog.at_level(logging.WARNING, logger="napos.data.keys"):
        key = create_key(key_path)

    assert inspect_key_protection(key_path) == "raw"
    assert read_key(key_path) == key
    assert any("unsealed raw envelope" in record.message for record in caplog.records)
    full_log = "\n".join(record.getMessage() for record in caplog.records)
    assert key.hex() not in full_log
    assert recovery_text(key) not in full_log


# --- CLI --seal-key, --health, --rotate-key, --restore, and check_installed.py ---


def test_parse_args_seal_key_validation(tmp_path: Path) -> None:
    opts = parse_args(["--seal-key", str(tmp_path)])
    assert opts.mode == "seal" and opts.trial_dir == tmp_path
    with pytest.raises(SystemExit):
        parse_args(["--seal-key", str(tmp_path), "--fullscreen"])
    with pytest.raises(SystemExit):
        parse_args(["--seal-key", str(tmp_path), "--trial", str(tmp_path)])


@pytest.mark.parametrize("starting_mode", ["legacy-raw", "raw"])
def test_seal_key_cli_upgrades_closed_till_atomically_with_no_plaintext_left(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    starting_mode: str,
) -> None:
    folder = tmp_path / "till"
    # Create till under raw fallback first.
    monkeypatch.setattr(keys.sys, "platform", "linux")
    monkeypatch.setattr(keys, "_is_linux", lambda: True)
    monkeypatch.setattr(keys, "_find_systemd_creds", lambda: None)
    till = make_trial(folder)
    till.close()

    key_path = folder / "till.key"
    raw_key = read_key(key_path)
    if starting_mode == "legacy-raw":
        key_path.write_bytes(raw_key)
        if os.name != "nt":
            os.chmod(key_path, 0o600)
    assert inspect_key_protection(key_path) == starting_mode

    # Enable mocked systemd-creds and run --seal-key DIR.
    _patch_systemd_creds_roundtrip(monkeypatch, has_tpm2=True)
    assert main(["--seal-key", str(folder)]) == 0
    assert "Key sealed with systemd-creds." in capsys.readouterr().out

    assert inspect_key_protection(key_path) == "systemd-creds"
    assert read_key(key_path) == raw_key
    assert raw_key not in key_path.read_bytes()
    # No stray temp or spare plaintext key files left behind.
    assert not list(folder.glob("till.key.*"))

    # Running --seal-key again is idempotent.
    assert main(["--seal-key", str(folder)]) == 0

    # --health reports ok and key_protection == "systemd-creds".
    assert main(["--health", str(folder)]) == 0
    health_payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert health_payload["status"] == "ok"
    assert health_payload["key_protection"] == "systemd-creds"


def test_seal_key_fails_cleanly_when_no_native_sealer_available(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    folder = tmp_path / "till"
    monkeypatch.setattr(keys.sys, "platform", "linux")
    monkeypatch.setattr(keys, "_is_linux", lambda: True)
    monkeypatch.setattr(keys, "_find_systemd_creds", lambda: None)
    till = make_trial(folder)
    till.close()

    before = (folder / "till.key").read_bytes()
    assert main(["--seal-key", str(folder)]) == 1
    assert "Key sealing failed." in capsys.readouterr().err
    assert (folder / "till.key").read_bytes() == before


def test_seal_key_refuses_running_till_and_pending_restore(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / "till"
    _patch_systemd_creds_roundtrip(monkeypatch, has_tpm2=False)
    till = make_trial(folder)
    till.close()

    lock = FolderLock(folder)
    try:
        assert main(["--seal-key", str(folder)]) == 1
    finally:
        lock.release()

    (folder / restore.RESTORING).mkdir()
    with pytest.raises(Unfinished, match="napos --resume"):
        seal_till_key(folder)
    (folder / restore.RESTORING).rmdir()

    # Wrong key does not open till.db -> refused without replacing till.key.
    wrong_key = secrets.token_bytes(LENGTH)
    (folder / "till.key").write_bytes(wrong_key)
    if os.name != "nt":
        os.chmod(folder / "till.key", 0o600)
    with pytest.raises(RestoreError, match=r"does not open till\.db"):
        seal_till_key(folder)


def test_health_reports_failure_when_sealed_key_cannot_unseal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "till"
    _patch_systemd_creds_roundtrip(monkeypatch, has_tpm2=False)
    till = make_trial(folder)
    till.close()

    _patch_systemd_creds_roundtrip(monkeypatch, has_tpm2=False, decrypt_fail_code=1)
    report = check_health(folder)
    assert report.status == "database or key check failed"
    assert report.log_counts is None
    assert report.key_protection == "systemd-creds"

    assert main(["--health", str(folder)]) == 1
    payload = json.loads(capsys.readouterr().out.strip())
    assert payload == {
        "status": "database or key check failed",
        "log_counts": None,
        "key_protection": "systemd-creds",
    }


def test_rotate_restore_and_check_installed_with_sealed_keys(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_systemd_creds_roundtrip(monkeypatch, has_tpm2=True)
    folder = tmp_path / "till"
    till = make_trial(folder)
    till.close()

    original_key = read_key(folder / "till.key")
    assert inspect_key_protection(folder / "till.key") == "systemd-creds"

    # Backup and restore into a new folder using the 64-hex recovery key -> reseals to host.
    backup_file = tmp_path / "snapshot.db"
    db = open_encrypted(folder / "till.db", original_key, mode="ro")
    try:
        backup(db, backup_file, original_key)
    finally:
        db.close()

    restored_dir = tmp_path / "replacement"
    restore.restore(backup_file, restored_dir, lambda: recovery_text(original_key))
    assert inspect_key_protection(restored_dir / "till.key") == "systemd-creds"
    assert read_key(restored_dir / "till.key") == original_key

    # Rotate key on the restored till -> new key is also sealed.
    kept = rotate_key(restored_dir, lambda phrase: phrase)
    assert kept is not None
    rotated_key = read_key(restored_dir / "till.key")
    assert rotated_key != original_key
    assert inspect_key_protection(restored_dir / "till.key") == "systemd-creds"

    # packaging/ci/check_installed.py can verify the database using read_key on the sealed envelope.
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "check_installed", Path(__file__).resolve().parents[1] / "packaging" / "ci" / "check_installed.py"
    )
    assert spec is not None and spec.loader is not None
    check_installed = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(check_installed)
    check_installed.check_database(restored_dir / "till.db", read_key(restored_dir / "till.key"))

    # Also verify restore_key standalone seals the recreated key.
    recreated = tmp_path / "recreated.key"
    assert restore_key(recreated, recovery_text(rotated_key)) == rotated_key
    assert inspect_key_protection(recreated) == "systemd-creds"
    conn = connect(restored_dir / "till.db", read_key(recreated))
    conn.close()


_INVALID_KEYS: list[Any] = [
    b"",
    b"short",
    b"x" * (LENGTH - 1),
    b"x" * (LENGTH + 1),
    bytearray(b"x" * LENGTH),
    "x" * LENGTH,
    None,
]


@pytest.mark.parametrize("bad_key", _INVALID_KEYS)
def test_replace_key_sealed_rejects_invalid_keys(tmp_path: Path, bad_key: Any) -> None:
    path = tmp_path / "till.key"
    with pytest.raises(ValueError, match="32 bytes"):
        replace_key_sealed(path, bad_key)
    assert not path.exists()


@pytest.mark.parametrize("bad_key", _INVALID_KEYS)
def test_recovery_text_rejects_invalid_keys(bad_key: Any) -> None:
    with pytest.raises(ValueError, match="32 bytes"):
        recovery_text(bad_key)


@pytest.mark.parametrize("bad_key", _INVALID_KEYS)
def test_pack_envelope_raw_rejects_invalid_keys(bad_key: Any) -> None:
    with pytest.raises(ValueError, match="32 bytes"):
        pack_envelope("raw", bad_key)


@pytest.mark.parametrize("bad_payload", [bytearray(b"cipher"), "cipher", None])
def test_pack_envelope_sealed_rejects_non_bytes_payload(bad_payload: Any) -> None:
    with pytest.raises(ValueError, match="must be bytes"):
        pack_envelope("dpapi", bad_payload)
    with pytest.raises(ValueError, match="must be bytes"):
        pack_envelope("systemd-creds", bad_payload)
