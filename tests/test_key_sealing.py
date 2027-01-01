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
    KeyReplaceSyncError,
    KeySealingUnavailableError,
    KeyUnsealError,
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
from napos.services.restore import Finished, RestoreError, Unfinished, rotate_key, seal_till_key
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
    supports_user: bool = True,
    unprivileged: bool = True,
    help_error: Exception | int | None = None,
    tpm2_error: Exception | int | None = None,
    decrypt_fail_code: int = 0,
    decrypt_fail_user_only: bool = False,
    decrypt_corrupt: bool = False,
    encrypt_fail_code: int = 0,
    encrypt_fail_stderr: bytes = b"",
    encrypt_fail_modes: dict[str, tuple[int, bytes]] | None = None,
    encrypt_timeout: bool = False,
    recorded_commands: list[list[str]] | None = None,
) -> None:
    """Mock Linux systemd-creds encrypt/decrypt over stdin/stdout pipes."""
    monkeypatch.setattr(keys.sys, "platform", "linux")
    monkeypatch.setattr(keys, "_is_linux", lambda: True)
    monkeypatch.setattr(keys, "_is_unprivileged_posix", lambda: unprivileged)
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
        if command[1] == "--help":
            if isinstance(help_error, Exception):
                raise help_error
            if isinstance(help_error, int):
                return subprocess.CompletedProcess(command, help_error, b"", b"probe failed")
            help_text = b"  --user  Use user credential scope\n" if supports_user else b"  --system  System scope\n"
            return subprocess.CompletedProcess(command, 0, help_text, b"")
        use_user = command[1] == "--user"
        verb = command[2] if use_user else command[1]
        if verb == "has-tpm2":
            if isinstance(tpm2_error, Exception):
                raise tpm2_error
            if isinstance(tpm2_error, int):
                return subprocess.CompletedProcess(command, tpm2_error, b"", b"")
            return subprocess.CompletedProcess(command, 0 if has_tpm2 else 1, b"", b"")
        if verb == "encrypt":
            assert command[-2:] == ["-", "-"]
            if encrypt_timeout:
                raise subprocess.TimeoutExpired(command, 15)
            mode = next((arg.split("=", 1)[1] for arg in command if arg.startswith("--with-key=")), "")
            if use_user and mode == "tpm2":
                # Mirror real systemd-creds rejecting --user combined with --with-key=tpm2.
                return subprocess.CompletedProcess(command, 1, b"", b"Refusing to combine --user with --with-key=tpm2.")
            if encrypt_fail_modes and mode in encrypt_fail_modes:
                code, stderr = encrypt_fail_modes[mode]
                return subprocess.CompletedProcess(command, code, b"", stderr)
            if encrypt_fail_code:
                return subprocess.CompletedProcess(command, encrypt_fail_code, b"", encrypt_fail_stderr)
            assert input_bytes is not None
            return subprocess.CompletedProcess(command, 0, b"SDCREDS:" + bytes(b ^ 0xA5 for b in input_bytes), b"")
        if verb == "decrypt":
            assert command[-2:] == ["-", "-"]
            if decrypt_fail_user_only and use_user:
                return subprocess.CompletedProcess(command, 1, b"", b"no user host key")
            if decrypt_fail_code:
                return subprocess.CompletedProcess(command, decrypt_fail_code, b"", b"decryption failed")
            assert input_bytes is not None and input_bytes.startswith(b"SDCREDS:")
            plain = bytes(b ^ 0xA5 for b in input_bytes[8:])
            if decrypt_corrupt:
                plain = bytes(b ^ 0xFF for b in plain)
            return subprocess.CompletedProcess(command, 0, plain, b"")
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


@pytest.mark.parametrize(
    "legacy_key",
    [
        ENVELOPE_MAGIC + bytes(range(LENGTH - len(ENVELOPE_MAGIC))),
        ENVELOPE_MAGIC + b"\x01\x05dpapi" + b"\x00\x00\x00\x0d" + b"a" * 13,
    ],
)
def test_legacy_32_byte_key_starting_with_envelope_magic_works_and_seals(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    legacy_key: bytes,
) -> None:
    assert len(legacy_key) == LENGTH
    assert legacy_key.startswith(ENVELOPE_MAGIC)

    key_only = tmp_path / "standalone.key"
    key_only.write_bytes(legacy_key)
    if os.name != "nt":
        os.chmod(key_only, 0o600)
    assert inspect_key_protection(key_only) == "legacy-raw"
    assert read_key(key_only) == legacy_key

    # Create a real closed till whose database is encrypted with this exact legacy key.
    folder = tmp_path / "till"
    monkeypatch.setattr(keys.sys, "platform", "linux")
    monkeypatch.setattr(keys, "_is_linux", lambda: True)
    monkeypatch.setattr(keys, "_find_systemd_creds", lambda: None)
    real_token_bytes = keys.secrets.token_bytes
    monkeypatch.setattr(
        keys.secrets, "token_bytes", lambda n=LENGTH: legacy_key if n == LENGTH else real_token_bytes(n)
    )
    till = make_trial(folder)
    till.close()
    monkeypatch.setattr(keys.secrets, "token_bytes", real_token_bytes)
    key_path = folder / "till.key"
    key_path.write_bytes(legacy_key)
    if os.name != "nt":
        os.chmod(key_path, 0o600)

    assert inspect_key_protection(key_path) == "legacy-raw"
    assert read_key(key_path) == legacy_key
    health = check_health(folder)
    assert health.status == "ok"
    assert health.key_protection == "legacy-raw"

    _patch_systemd_creds_roundtrip(monkeypatch, has_tpm2=True)
    assert main(["--seal-key", str(folder)]) == 0
    assert "Key sealed with systemd-creds." in capsys.readouterr().out
    assert inspect_key_protection(key_path) == "systemd-creds"
    assert read_key(key_path) == legacy_key
    assert check_health(folder).status == "ok"


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits are not enforced on Windows")
def test_inspect_key_protection_is_strictly_read_only_on_unsafe_permissions(tmp_path: Path) -> None:
    path = tmp_path / "till.key"
    path.write_bytes(secrets.token_bytes(LENGTH))
    os.chmod(path, 0o644)
    with pytest.raises(PermissionError, match="Unsafe key permissions"):
        inspect_key_protection(path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o644


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits are not enforced on Windows")
@pytest.mark.parametrize(
    "malformed",
    [
        b"not a database key",
        ENVELOPE_MAGIC + b"\x01\x05dpapi" + b"\x00\x00",
        b"x" * 128,
    ],
)
def test_read_key_does_not_mutate_permissions_on_malformed_files_or_hard_links(
    tmp_path: Path, malformed: bytes
) -> None:
    path = tmp_path / "till.key"
    path.write_bytes(malformed)
    extra_link = tmp_path / "other-link.txt"
    os.link(path, extra_link)
    os.chmod(path, 0o644)

    with pytest.raises(ValueError, match="not a database key"):
        read_key(path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o644
    assert stat.S_IMODE(extra_link.stat().st_mode) == 0o644

    extra_link.unlink()
    with pytest.raises(ValueError, match="not a database key"):
        read_key(path)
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
    # write_key round-trips the native DPAPI envelope before accepting it.
    assert crypt32.unprotect_flags == [keys._CRYPTPROTECT_UI_FORBIDDEN]
    assert len(crypt32.allocated) == 0
    assert len(crypt32.freed) == 2
    assert crypt32.freed_contents[crypt32.freed[1]] == b"\x00" * LENGTH

    assert read_key(key_path) == raw_key
    assert crypt32.unprotect_flags == [keys._CRYPTPROTECT_UI_FORBIDDEN, keys._CRYPTPROTECT_UI_FORBIDDEN]
    assert len(crypt32.allocated) == 0
    assert len(crypt32.freed) == 3
    # Both unsealed plaintext buffers must have been zeroed before LocalFree.
    unsealed_addr = crypt32.freed[2]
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
    _patch_systemd_creds_roundtrip(
        monkeypatch, has_tpm2=has_tpm2, supports_user=True, unprivileged=True, recorded_commands=commands
    )

    key_path = tmp_path / "till.key"
    key = create_key(key_path)

    assert inspect_key_protection(key_path) == "systemd-creds"
    assert key not in key_path.read_bytes()
    assert read_key(key_path) == key

    encrypt_cmd = next(cmd for cmd in commands if "encrypt" in cmd)
    decrypt_cmd = next(cmd for cmd in commands if "decrypt" in cmd)
    assert "--user" in encrypt_cmd
    assert "--user" in decrypt_cmd
    assert expected_mode in encrypt_cmd
    assert encrypt_cmd[-2:] == ["-", "-"]
    assert decrypt_cmd[-2:] == ["-", "-"]
    # Key material must never appear in command-line arguments.
    key_hex = key.hex()
    assert all(key_hex not in arg for cmd in commands for arg in cmd)


def test_systemd_creds_unprivileged_without_user_flag_uses_tpm2_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commands: list[list[str]] = []
    _patch_systemd_creds_roundtrip(
        monkeypatch, has_tpm2=True, supports_user=False, unprivileged=True, recorded_commands=commands
    )

    key_path = tmp_path / "till.key"
    key = create_key(key_path)

    assert inspect_key_protection(key_path) == "systemd-creds"
    assert read_key(key_path) == key

    encrypt_cmd = next(cmd for cmd in commands if "encrypt" in cmd)
    decrypt_cmd = next(cmd for cmd in commands if "decrypt" in cmd)
    assert "--user" not in encrypt_cmd
    assert "--with-key=tpm2" in encrypt_cmd
    assert "--with-key=host" not in encrypt_cmd
    assert "--with-key=host+tpm2" not in encrypt_cmd
    assert "--user" not in decrypt_cmd


def test_systemd_creds_unprivileged_without_user_flag_and_no_tpm2_falls_back_to_raw(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    commands: list[list[str]] = []
    _patch_systemd_creds_roundtrip(
        monkeypatch, has_tpm2=False, supports_user=False, unprivileged=True, recorded_commands=commands
    )

    key_path = tmp_path / "till.key"
    with caplog.at_level(logging.WARNING, logger="napos.data.keys"):
        key = create_key(key_path)

    assert inspect_key_protection(key_path) == "raw"
    assert read_key(key_path) == key
    assert not any("encrypt" in cmd for cmd in commands)
    assert any("unsealed raw envelope" in record.message for record in caplog.records)


@pytest.mark.parametrize(("has_tpm2", "expected_mode"), [(True, "--with-key=host+tpm2"), (False, "--with-key=host")])
def test_systemd_creds_root_uses_system_scope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, has_tpm2: bool, expected_mode: str
) -> None:
    commands: list[list[str]] = []
    _patch_systemd_creds_roundtrip(
        monkeypatch, has_tpm2=has_tpm2, supports_user=True, unprivileged=False, recorded_commands=commands
    )

    key_path = tmp_path / "till.key"
    key = create_key(key_path)

    assert inspect_key_protection(key_path) == "systemd-creds"
    assert read_key(key_path) == key
    encrypt_cmd = next(cmd for cmd in commands if "encrypt" in cmd)
    decrypt_cmd = next(cmd for cmd in commands if "decrypt" in cmd)
    assert "--user" not in encrypt_cmd
    assert "--user" not in decrypt_cmd
    assert expected_mode in encrypt_cmd


def test_systemd_creds_user_scope_falls_back_from_host_tpm2_to_host_without_trying_tpm2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commands: list[list[str]] = []
    _patch_systemd_creds_roundtrip(
        monkeypatch,
        has_tpm2=True,
        supports_user=True,
        unprivileged=True,
        encrypt_fail_modes={"host+tpm2": (1, b"Failed to create TPM2 context")},
        recorded_commands=commands,
    )

    key_path = tmp_path / "till.key"
    key = create_key(key_path)

    assert inspect_key_protection(key_path) == "systemd-creds"
    assert read_key(key_path) == key
    encrypt_cmds = [cmd for cmd in commands if "encrypt" in cmd]
    assert len(encrypt_cmds) == 2
    assert "--user" in encrypt_cmds[0] and "--with-key=host+tpm2" in encrypt_cmds[0]
    assert "--user" in encrypt_cmds[1] and "--with-key=host" in encrypt_cmds[1]
    assert not any("--with-key=tpm2" in cmd for cmd in encrypt_cmds)


def test_systemd_creds_root_scope_falls_back_from_host_tpm2_to_tpm2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commands: list[list[str]] = []
    _patch_systemd_creds_roundtrip(
        monkeypatch,
        has_tpm2=True,
        supports_user=True,
        unprivileged=False,
        encrypt_fail_modes={"host+tpm2": (1, b"Host key located on temporary file system")},
        recorded_commands=commands,
    )

    key_path = tmp_path / "till.key"
    key = create_key(key_path)

    assert inspect_key_protection(key_path) == "systemd-creds"
    assert read_key(key_path) == key
    encrypt_cmds = [cmd for cmd in commands if "encrypt" in cmd]
    assert len(encrypt_cmds) == 2
    assert "--user" not in encrypt_cmds[0] and "--with-key=host+tpm2" in encrypt_cmds[0]
    assert "--user" not in encrypt_cmds[1] and "--with-key=tpm2" in encrypt_cmds[1]


def test_systemd_creds_unprivileged_decrypt_falls_back_from_user_to_system_scope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commands: list[list[str]] = []
    _patch_systemd_creds_roundtrip(
        monkeypatch, has_tpm2=True, supports_user=False, unprivileged=True, recorded_commands=commands
    )
    key_path = tmp_path / "till.key"
    key = create_key(key_path)

    commands.clear()
    _patch_systemd_creds_roundtrip(
        monkeypatch,
        has_tpm2=True,
        supports_user=True,
        unprivileged=True,
        decrypt_fail_user_only=True,
        recorded_commands=commands,
    )
    assert read_key(key_path) == key
    decrypt_cmds = [cmd for cmd in commands if "decrypt" in cmd]
    assert len(decrypt_cmds) == 2
    assert "--user" in decrypt_cmds[0]
    assert "--user" not in decrypt_cmds[1]


@pytest.mark.skipif(
    not sys.platform.startswith("linux")
    or not hasattr(os, "geteuid")
    or os.geteuid() == 0
    or keys._find_systemd_creds() is None,
    reason="Requires an unprivileged Linux host with systemd-creds installed",
)
def test_systemd_creds_real_unprivileged_host_path(tmp_path: Path) -> None:
    """Exercise the real host systemd-creds binary as the actual unprivileged account."""
    raw_key = secrets.token_bytes(LENGTH)
    key_path = tmp_path / "till.key"
    try:
        backend, envelope = keys._seal_native(raw_key)
    except KeySealingUnavailableError:
        # On hosts without --user (e.g. systemd 255 without TPM2) or on tmpfs, create_key falls back to raw.
        created = create_key(key_path)
        assert inspect_key_protection(key_path) == "raw"
        assert read_key(key_path) == created
        return
    assert backend == "systemd-creds"
    key_path.write_bytes(envelope)
    os.chmod(key_path, 0o600)
    assert inspect_key_protection(key_path) == "systemd-creds"
    assert raw_key not in envelope
    assert read_key(key_path) == raw_key


def test_create_key_does_not_fallback_to_raw_on_timeout_or_operational_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_systemd_creds_roundtrip(monkeypatch, has_tpm2=False, encrypt_timeout=True)
    timeout_path = tmp_path / "timeout.key"
    with pytest.raises(OSError, match="timed out") as timeout_exc:
        create_key(timeout_path)
    assert not isinstance(timeout_exc.value, KeySealingUnavailableError)
    assert not timeout_path.exists()

    _patch_systemd_creds_roundtrip(
        monkeypatch, has_tpm2=False, encrypt_fail_code=1, encrypt_fail_stderr=b"internal crypto error"
    )
    op_path = tmp_path / "operational.key"
    with pytest.raises(OSError, match="failed to seal") as op_exc:
        create_key(op_path)
    assert not isinstance(op_exc.value, KeySealingUnavailableError)
    assert not op_path.exists()


@pytest.mark.parametrize(
    ("probe", "probe_error"),
    [
        ("help", subprocess.TimeoutExpired(["/usr/bin/systemd-creds", "--help"], 10)),
        ("help", OSError("exec failed")),
        ("help", 127),
        ("tpm2", subprocess.TimeoutExpired(["/usr/bin/systemd-creds", "has-tpm2", "-q"], 10)),
        ("tpm2", OSError("exec failed")),
        ("tpm2", 127),
        ("tpm2", -9),
    ],
)
def test_capability_probe_operational_failures_never_fallback_or_drop_tpm2(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    probe: str,
    probe_error: Exception | int,
) -> None:
    commands: list[list[str]] = []
    _patch_systemd_creds_roundtrip(
        monkeypatch,
        has_tpm2=True,
        supports_user=True,
        unprivileged=True,
        help_error=probe_error if probe == "help" else None,
        tpm2_error=probe_error if probe == "tpm2" else None,
        recorded_commands=commands,
    )
    key_path = tmp_path / "till.key"
    with pytest.raises(OSError) as exc_info:
        create_key(key_path)
    assert not isinstance(exc_info.value, KeySealingUnavailableError)
    assert not key_path.exists()
    # Must never proceed to encrypt without TPM2 binding or silently fall back to raw.
    assert not any("encrypt" in cmd for cmd in commands)


def test_has_tpm2_bitmask_exit_code_is_genuine_absence_and_decrypt_probe_failure_is_unseal_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commands: list[list[str]] = []
    # Real systemd-creds has-tpm2 -q returns bitmask 27 when TPM2 is partial/absent.
    _patch_systemd_creds_roundtrip(
        monkeypatch,
        supports_user=True,
        unprivileged=True,
        tpm2_error=27,
        recorded_commands=commands,
    )
    key_path = tmp_path / "till.key"
    key = create_key(key_path)
    assert inspect_key_protection(key_path) == "systemd-creds"
    encrypt_cmd = next(cmd for cmd in commands if "encrypt" in cmd)
    assert "--with-key=host" in encrypt_cmd
    assert read_key(key_path) == key

    # If the --help capability probe times out during decrypt, report KeyUnsealError with recovery hint.
    _patch_systemd_creds_roundtrip(
        monkeypatch,
        help_error=subprocess.TimeoutExpired(["/usr/bin/systemd-creds", "--help"], 10),
    )
    with pytest.raises(KeyUnsealError, match="64-hex recovery key"):
        read_key(key_path)


def test_rotate_key_preserves_protection_on_capability_probe_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_systemd_creds_roundtrip(monkeypatch, has_tpm2=True)
    folder = tmp_path / "till"
    till = make_trial(folder)
    till.close()

    key_path = folder / "till.key"
    before_bytes = key_path.read_bytes()
    before_key = read_key(key_path)

    _patch_systemd_creds_roundtrip(
        monkeypatch,
        tpm2_error=subprocess.TimeoutExpired(["/usr/bin/systemd-creds", "has-tpm2", "-q"], 10),
    )
    with pytest.raises(OSError, match="timed out"):
        rotate_key(folder, lambda phrase: phrase)

    assert key_path.read_bytes() == before_bytes
    assert inspect_key_protection(key_path) == "systemd-creds"
    _patch_systemd_creds_roundtrip(monkeypatch, has_tpm2=True)
    assert read_key(key_path) == before_key


def test_write_key_roundtrip_verifies_systemd_creds_and_cleans_up_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw_key = secrets.token_bytes(LENGTH)

    # Unseal error during write_key / restore_key must fail and remove the key file.
    _patch_systemd_creds_roundtrip(monkeypatch, has_tpm2=False, decrypt_fail_code=1)
    unseal_fail_path = tmp_path / "unseal-fail.key"
    with pytest.raises(KeyUnsealError, match="64-hex recovery key"):
        write_key(unseal_fail_path, raw_key)
    assert not unseal_fail_path.exists()

    restore_fail_path = tmp_path / "restore-fail.key"
    with pytest.raises(KeyUnsealError, match="64-hex recovery key"):
        restore_key(restore_fail_path, recovery_text(raw_key))
    assert not restore_fail_path.exists()

    # Corrupted round-trip output (wrong key bytes) must fail and remove the key file.
    _patch_systemd_creds_roundtrip(monkeypatch, has_tpm2=False, decrypt_corrupt=True)
    mismatch_path = tmp_path / "mismatch.key"
    with pytest.raises(OSError, match="round-trip verification"):
        write_key(mismatch_path, raw_key)
    assert not mismatch_path.exists()


def test_write_key_roundtrip_verifies_dpapi_and_cleans_up_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    crypt32 = _FakeCrypt32(fail_unprotect=0x8009000B)
    kernel32 = _FakeKernel32(crypt32)
    monkeypatch.setattr(keys.sys, "platform", "win32")
    monkeypatch.setattr(keys, "_windows_dpapi_dlls", lambda: (crypt32, kernel32))

    raw_key = secrets.token_bytes(LENGTH)
    key_path = tmp_path / "dpapi-fail.key"
    with pytest.raises(KeyUnsealError, match="64-hex recovery key"):
        write_key(key_path, raw_key)
    assert not key_path.exists()
    assert len(crypt32.allocated) == 0


def test_create_key_falls_back_to_raw_on_genuine_systemd_creds_unavailability(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _patch_systemd_creds_roundtrip(
        monkeypatch,
        has_tpm2=False,
        encrypt_fail_code=1,
        encrypt_fail_stderr=b"Host key located on temporary file system, no encryption key available.",
    )
    key_path = tmp_path / "till.key"
    with caplog.at_level(logging.WARNING, logger="napos.data.keys"):
        key = create_key(key_path)
    assert inspect_key_protection(key_path) == "raw"
    assert read_key(key_path) == key
    assert any("unsealed raw envelope" in record.message for record in caplog.records)


@pytest.mark.parametrize("failure_kind", ["timeout", "operational", "unavailable"])
def test_rotate_key_preserves_sealed_protection_on_sealer_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure_kind: str
) -> None:
    _patch_systemd_creds_roundtrip(monkeypatch, has_tpm2=False)
    folder = tmp_path / "till"
    till = make_trial(folder)
    till.close()

    key_path = folder / "till.key"
    before_bytes = key_path.read_bytes()
    before_key = read_key(key_path)
    assert inspect_key_protection(key_path) == "systemd-creds"

    if failure_kind == "timeout":
        _patch_systemd_creds_roundtrip(monkeypatch, has_tpm2=False, encrypt_timeout=True)
    elif failure_kind == "operational":
        _patch_systemd_creds_roundtrip(
            monkeypatch, has_tpm2=False, encrypt_fail_code=1, encrypt_fail_stderr=b"device busy"
        )
    else:
        _patch_systemd_creds_roundtrip(
            monkeypatch,
            has_tpm2=False,
            encrypt_fail_code=1,
            encrypt_fail_stderr=b"Host key located on temporary file system",
        )

    with pytest.raises(OSError):
        rotate_key(folder, lambda phrase: phrase)

    # Original sealed key and protection must remain completely intact (never downgraded to raw).
    assert key_path.read_bytes() == before_bytes
    assert inspect_key_protection(key_path) == "systemd-creds"
    _patch_systemd_creds_roundtrip(monkeypatch, has_tpm2=False)
    assert read_key(key_path) == before_key


def test_systemd_creds_decrypt_failure_gives_actionable_recovery_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_systemd_creds_roundtrip(monkeypatch, has_tpm2=False)
    key_path = tmp_path / "till.key"
    key = create_key(key_path)

    _patch_systemd_creds_roundtrip(monkeypatch, has_tpm2=False, decrypt_fail_code=1)
    with pytest.raises(KeyUnsealError, match="64-hex recovery key") as exc_info:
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


@pytest.mark.parametrize("starting_mode", ["legacy-raw", "raw"])
def test_seal_key_rejects_multiply_linked_source_key(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    starting_mode: str,
) -> None:
    folder = tmp_path / "till"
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
    before_bytes = key_path.read_bytes()

    extra_link = folder / "extra-plaintext-link.key"
    os.link(key_path, extra_link)

    _patch_systemd_creds_roundtrip(monkeypatch, has_tpm2=True)
    with pytest.raises(OSError, match="multiple hard links"):
        replace_key_sealed(key_path, raw_key)
    assert key_path.read_bytes() == before_bytes
    assert not list(folder.glob("till.key.*"))

    with pytest.raises(OSError, match="multiple hard links"):
        seal_till_key(folder)
    assert key_path.read_bytes() == before_bytes
    assert inspect_key_protection(key_path) == starting_mode

    assert main(["--seal-key", str(folder)]) == 1
    assert "multiple hard links" in capsys.readouterr().err
    assert key_path.read_bytes() == before_bytes
    assert not list(folder.glob("till.key.*"))

    # Once the extra plaintext hard link is removed, sealing succeeds cleanly.
    extra_link.unlink()
    assert main(["--seal-key", str(folder)]) == 0
    assert inspect_key_protection(key_path) == "systemd-creds"
    assert read_key(key_path) == raw_key


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits are not enforced on Windows")
@pytest.mark.parametrize("starting_mode", ["legacy-raw", "raw"])
def test_seal_key_does_not_mutate_permissions_on_unsafe_multiply_linked_key(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    starting_mode: str,
) -> None:
    folder = tmp_path / "till"
    monkeypatch.setattr(keys.sys, "platform", "linux")
    monkeypatch.setattr(keys, "_is_linux", lambda: True)
    monkeypatch.setattr(keys, "_find_systemd_creds", lambda: None)
    till = make_trial(folder)
    till.close()

    key_path = folder / "till.key"
    raw_key = read_key(key_path)
    if starting_mode == "legacy-raw":
        key_path.write_bytes(raw_key)
    extra_link = folder / "extra-unsafe-link.key"
    os.link(key_path, extra_link)
    os.chmod(key_path, 0o644)
    before_bytes = key_path.read_bytes()

    _patch_systemd_creds_roundtrip(monkeypatch, has_tpm2=True)
    with pytest.raises(OSError, match="multiple hard links"):
        seal_till_key(folder)
    # Permissions must remain untouched across all links when sealing is rejected.
    assert stat.S_IMODE(key_path.stat().st_mode) == 0o644
    assert stat.S_IMODE(extra_link.stat().st_mode) == 0o644
    assert key_path.read_bytes() == before_bytes
    assert not list(folder.glob("till.key.*"))

    # Even for a single-linked unsafe-mode key, seal_till_key must not mutate permissions before failing.
    extra_link.unlink()
    with pytest.raises(PermissionError, match="Unsafe key permissions"):
        seal_till_key(folder)
    assert stat.S_IMODE(key_path.stat().st_mode) == 0o644
    assert key_path.read_bytes() == before_bytes


def test_seal_key_distinguishes_post_commit_sync_failure_from_pre_commit_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def make_raw_till(name: str) -> tuple[Path, bytes]:
        folder = tmp_path / name
        monkeypatch.setattr(keys.sys, "platform", "linux")
        monkeypatch.setattr(keys, "_is_linux", lambda: True)
        monkeypatch.setattr(keys, "_find_systemd_creds", lambda: None)
        till = make_trial(folder)
        till.close()
        raw_key = read_key(folder / "till.key")
        assert inspect_key_protection(folder / "till.key") == "raw"
        return folder, raw_key

    # Create all three raw tills before monkeypatching sync_folder.
    direct_folder, direct_key = make_raw_till("direct")
    svc_folder, svc_key = make_raw_till("service")
    cli_folder, cli_key = make_raw_till("cli")

    def fail_sync(_folder: Path) -> None:
        raise OSError("disk sync failed")

    # 1. Direct replace_key_sealed raises KeyReplaceSyncError carrying the committed backend.
    _patch_systemd_creds_roundtrip(monkeypatch, has_tpm2=False)
    monkeypatch.setattr(keys, "sync_folder", fail_sync)
    with pytest.raises(KeyReplaceSyncError, match="key was replaced with systemd-creds") as sync_exc:
        replace_key_sealed(direct_folder / "till.key", direct_key)
    assert sync_exc.value.backend == "systemd-creds"
    assert inspect_key_protection(direct_folder / "till.key") == "systemd-creds"
    assert read_key(direct_folder / "till.key") == direct_key

    # 2. seal_till_key raises Finished with a durability warning and still releases the lock.
    with pytest.raises(Finished, match="Key sealed with systemd-creds, but syncing the till folder failed"):
        seal_till_key(svc_folder)
    assert inspect_key_protection(svc_folder / "till.key") == "systemd-creds"
    assert read_key(svc_folder / "till.key") == svc_key
    # Lock was released cleanly.
    lock = FolderLock(svc_folder)
    lock.release()

    # 3. CLI --seal-key prints a Warning (not "Key sealing failed.") for post-commit sync failure.
    assert main(["--seal-key", str(cli_folder)]) == 1
    stderr = capsys.readouterr().err
    assert stderr.startswith("Warning: Key sealed with systemd-creds, but syncing the till folder failed.")
    assert "Key sealing failed." not in stderr
    assert inspect_key_protection(cli_folder / "till.key") == "systemd-creds"
    assert read_key(cli_folder / "till.key") == cli_key


def test_seal_key_distinguishes_post_commit_lock_release_and_combined_failures(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def make_raw_till(name: str) -> tuple[Path, bytes]:
        folder = tmp_path / name
        monkeypatch.setattr(keys.sys, "platform", "linux")
        monkeypatch.setattr(keys, "_is_linux", lambda: True)
        monkeypatch.setattr(keys, "_find_systemd_creds", lambda: None)
        till = make_trial(folder)
        till.close()
        return folder, read_key(folder / "till.key")

    real_release = FolderLock.release
    lock_folder, lock_key = make_raw_till("lock-only")
    both_folder, both_key = make_raw_till("sync-and-lock")
    pre_folder, pre_key = make_raw_till("pre-commit")

    # 1. Post-commit lock release failure raises Finished and CLI emits Warning.
    _patch_systemd_creds_roundtrip(monkeypatch, has_tpm2=False)

    def fail_release(self: FolderLock) -> None:
        real_release(self)
        raise OSError("lock release failed")

    monkeypatch.setattr(FolderLock, "release", fail_release)
    assert main(["--seal-key", str(lock_folder)]) == 1
    stderr = capsys.readouterr().err
    assert stderr.startswith("Warning: Key sealed with systemd-creds, but releasing the till lock failed.")
    assert "Key sealing failed." not in stderr
    assert inspect_key_protection(lock_folder / "till.key") == "systemd-creds"
    assert read_key(lock_folder / "till.key") == lock_key

    # 2. Combined post-commit sync + lock release failure mentions both in Finished.
    monkeypatch.setattr(keys, "sync_folder", lambda _folder: (_ for _ in ()).throw(OSError("sync failed")))
    with pytest.raises(
        Finished,
        match="Key sealed with systemd-creds, but syncing the till folder and releasing the till lock failed",
    ):
        seal_till_key(both_folder)
    assert inspect_key_protection(both_folder / "till.key") == "systemd-creds"
    assert read_key(both_folder / "till.key") == both_key

    # 3. Pre-commit failure (os.replace fails) still reports ordinary "Key sealing failed." and leaves key untouched.
    monkeypatch.setattr(FolderLock, "release", real_release)
    before_bytes = (pre_folder / "till.key").read_bytes()
    monkeypatch.setattr(keys.os, "replace", lambda _src, _dst: (_ for _ in ()).throw(OSError("replace failed")))
    assert main(["--seal-key", str(pre_folder)]) == 1
    pre_err = capsys.readouterr().err
    assert pre_err.startswith("Key sealing failed.")
    assert (pre_folder / "till.key").read_bytes() == before_bytes
    assert read_key(pre_folder / "till.key") == pre_key
    assert not list(pre_folder.glob("till.key.*"))


def test_health_reports_failure_when_sealed_key_cannot_unseal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "till"
    _patch_systemd_creds_roundtrip(monkeypatch, has_tpm2=False)
    till = make_trial(folder)
    till.close()

    _patch_systemd_creds_roundtrip(monkeypatch, has_tpm2=False, decrypt_fail_code=1)
    report = check_health(folder)
    expected_status = "sealed key cannot unseal; recreate till.key from recovery key"
    assert report.status == expected_status
    assert report.log_counts is None
    assert report.key_protection == "systemd-creds"

    assert main(["--health", str(folder)]) == 1
    out = capsys.readouterr().out.strip()
    assert "decryption failed" not in out
    payload = json.loads(out)
    assert payload == {
        "status": expected_status,
        "log_counts": None,
        "key_protection": "systemd-creds",
    }


def test_health_reports_distinct_unseal_status_for_dpapi_and_generic_status_for_db_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    crypt32 = _FakeCrypt32()
    kernel32 = _FakeKernel32(crypt32)
    monkeypatch.setattr(keys.sys, "platform", "win32")
    monkeypatch.setattr(keys, "_windows_dpapi_dlls", lambda: (crypt32, kernel32))

    folder = tmp_path / "till"
    till = make_trial(folder)
    till.close()

    # DPAPI unseal failure -> distinct sanitized recovery status.
    crypt32.fail_unprotect = 0x8009000B
    unseal_report = check_health(folder)
    assert unseal_report == (
        "sealed key cannot unseal; recreate till.key from recovery key",
        None,
        "dpapi",
    )

    # Restore DPAPI unsealing, corrupt till.db -> generic database or key check failed.
    crypt32.fail_unprotect = 0
    (folder / "till.db").write_bytes(b"not a database")
    db_report = check_health(folder)
    assert db_report == ("database or key check failed", None, "dpapi")


@pytest.mark.parametrize("suffix", ["-wal", "-journal"])
def test_health_inspects_and_unseals_key_when_wal_or_journal_requires_recovery(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    suffix: str,
) -> None:
    folder = tmp_path / "till"
    _patch_systemd_creds_roundtrip(monkeypatch, has_tpm2=False)
    till = make_trial(folder)
    till.close()

    sidecar = folder / f"till.db{suffix}"
    sidecar.write_bytes(b"nonempty-journal-frame")

    # When the key unseals cleanly, recovery required still reports key_protection.
    report = check_health(folder)
    assert report == ("recovery required", None, "systemd-creds")
    assert main(["--health", str(folder)]) == 1
    payload = json.loads(capsys.readouterr().out.strip())
    assert payload == {
        "status": "recovery required",
        "log_counts": None,
        "key_protection": "systemd-creds",
    }

    # When the sealed key cannot unseal, the unseal failure is surfaced rather than masked by recovery required.
    _patch_systemd_creds_roundtrip(monkeypatch, has_tpm2=False, decrypt_fail_code=1)
    unseal_report = check_health(folder)
    assert unseal_report == (
        "sealed key cannot unseal; recreate till.key from recovery key",
        None,
        "systemd-creds",
    )
    assert main(["--health", str(folder)]) == 1
    unseal_payload = json.loads(capsys.readouterr().out.strip())
    assert unseal_payload == {
        "status": "sealed key cannot unseal; recreate till.key from recovery key",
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
