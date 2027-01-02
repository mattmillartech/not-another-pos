"""The database key: 32 random bytes stored in a versioned private `till.key` envelope.

On Windows, the key is sealed to the till's account with DPAPI (`dpapi`). On Linux
hosts with `systemd-creds`, the key is sealed to the host and TPM 2.0 when available
(`systemd-creds`). Where no native sealer is available (for example, minimal containers
or CI environments), the key is stored in a versioned unsealed `raw` envelope in an
account-only file and a warning is logged. Existing legacy 32-byte raw `till.key` files
continue to open and can be upgraded offline with `napos --seal-key DIR`.
"""

from __future__ import annotations

import ctypes
import errno
import logging
import os
import secrets
import stat
import struct
import subprocess
import sys
from ctypes import wintypes
from pathlib import Path
from typing import Literal

from .permissions import restrict_file

LENGTH = 32
ENVELOPE_MAGIC = b"NAPOSKEY"
ENVELOPE_VERSION = 1
MAX_KEY_FILE_BYTES = 64 * 1024

KeyBackend = Literal["dpapi", "systemd-creds", "raw"]
KeyProtection = Literal["dpapi", "systemd-creds", "raw", "legacy-raw"]

_VALID_BACKENDS: tuple[KeyBackend, ...] = ("dpapi", "systemd-creds", "raw")
_SYSTEMD_CREDS_PATHS = ("/usr/bin/systemd-creds", "/bin/systemd-creds")
_SYSTEMD_CREDENTIAL_NAME = "napos-till-key"
_SYSTEMD_CREDS_UNAVAILABLE_PATTERNS = (
    b"permission denied",
    b"temporary file system",
    b"no encryption key available",
    b"operation not supported",
    b"not supported",
    b"no such file or directory",
    b"failed to create tpm2 context",
    b"tpm2 not available",
    b"unrecognized option",
    b"read-only file system",
)
_CRYPTPROTECT_UI_FORBIDDEN = 0x1
_RECOVERY_HINT = "recreate till.key from the written 64-hex recovery key"


class KeySealingUnavailableError(OSError):
    """Raised when no native OS key sealer is available on this host or account."""


class KeyUnsealError(OSError):
    """Raised when a sealed `till.key` cannot be unsealed on this host or account."""


class KeyReplaceSyncError(OSError):
    """Raised when a sealed key replacement committed on disk, but syncing the folder failed."""

    def __init__(self, backend: KeyBackend, message: str) -> None:
        super().__init__(message)
        self.backend: KeyBackend = backend


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.c_void_p)]


def _win32_last_error() -> int:
    get_last_error = getattr(ctypes, "get_last_error", None)
    return int(get_last_error()) if callable(get_last_error) else 0


def validate_key(key: bytes) -> bytes:
    """Ensure a database key is an exact 32-byte bytes object."""
    if not isinstance(key, bytes) or len(key) != LENGTH:
        raise ValueError(f"database key must be {LENGTH} bytes")
    return key


def sync_folder(folder: Path) -> None:
    """Flush directory entries to disk on POSIX so new or renamed files survive power loss."""
    if os.name == "nt":  # Windows cannot open a folder to sync it
        return
    handle = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(handle)
    except OSError as error:
        # Some network folders cannot do this. The file is written; do not call it failed.
        if error.errno not in (errno.EINVAL, errno.ENOTSUP):
            raise
    finally:
        os.close(handle)


def pack_envelope(backend: KeyBackend, payload: bytes) -> bytes:
    """Serialize a versioned `till.key` binary envelope."""
    if backend not in _VALID_BACKENDS:
        raise ValueError(f"unknown key sealing backend: {backend}")
    if backend == "raw":
        validate_key(payload)
    elif not isinstance(payload, bytes):
        raise ValueError("key envelope payload must be bytes")
    elif not payload:
        raise ValueError("key envelope payload must not be empty")
    backend_bytes = backend.encode("ascii")
    envelope = (
        ENVELOPE_MAGIC
        + struct.pack(">BB", ENVELOPE_VERSION, len(backend_bytes))
        + backend_bytes
        + struct.pack(">I", len(payload))
        + payload
    )
    if len(envelope) > MAX_KEY_FILE_BYTES:
        raise ValueError("sealed key envelope exceeds the maximum allowed size")
    return envelope


def unpack_envelope(data: bytes, path: Path | None = None) -> tuple[KeyBackend, bytes]:
    """Parse and validate a versioned `till.key` binary envelope."""
    label = f"{path} is not a database key" if path is not None else "data is not a database key"
    header_prefix = len(ENVELOPE_MAGIC) + 2
    if len(data) < header_prefix or not data.startswith(ENVELOPE_MAGIC):
        raise ValueError(label)
    version, backend_len = struct.unpack_from(">BB", data, len(ENVELOPE_MAGIC))
    if version != ENVELOPE_VERSION or backend_len == 0:
        raise ValueError(label)
    backend_end = header_prefix + backend_len
    if len(data) < backend_end + 4:
        raise ValueError(label)
    try:
        backend_raw = data[header_prefix:backend_end].decode("ascii")
    except UnicodeDecodeError as error:
        raise ValueError(label) from error
    if backend_raw == "dpapi":
        backend: KeyBackend = "dpapi"
    elif backend_raw == "systemd-creds":
        backend = "systemd-creds"
    elif backend_raw == "raw":
        backend = "raw"
    else:
        raise ValueError(label)
    (payload_len,) = struct.unpack_from(">I", data, backend_end)
    payload_start = backend_end + 4
    if payload_len == 0 or len(data) != payload_start + payload_len:
        raise ValueError(label)
    payload = data[payload_start:]
    if backend == "raw" and len(payload) != LENGTH:
        raise ValueError(label)
    return backend, payload


def _dpapi_protect(crypt32: ctypes.CDLL, kernel32: ctypes.CDLL, data: bytes) -> bytes:
    """Seal bytes to the current Windows user with DPAPI (`CryptProtectData`)."""
    protect = crypt32.CryptProtectData
    protect.argtypes = (
        ctypes.POINTER(_DataBlob),
        wintypes.LPCWSTR,
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DataBlob),
    )
    protect.restype = wintypes.BOOL
    local_free = kernel32.LocalFree
    local_free.argtypes = (ctypes.c_void_p,)
    local_free.restype = ctypes.c_void_p

    source = ctypes.create_string_buffer(data, len(data))
    in_blob = _DataBlob(len(data), ctypes.addressof(source))
    out_blob = _DataBlob()
    try:
        if not protect(
            ctypes.byref(in_blob),
            None,
            None,
            None,
            None,
            _CRYPTPROTECT_UI_FORBIDDEN,
            ctypes.byref(out_blob),
        ):
            error_code = _win32_last_error()
            raise OSError(f"could not seal database key with Windows DPAPI (error {error_code})")
        if not out_blob.pbData or out_blob.cbData == 0:
            raise OSError("Windows DPAPI returned an empty sealed payload")
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        ctypes.memset(ctypes.addressof(source), 0, len(data))
        if out_blob.pbData:
            local_free(out_blob.pbData)


def _dpapi_unprotect(crypt32: ctypes.CDLL, kernel32: ctypes.CDLL, data: bytes) -> bytes:
    """Unseal bytes for the current Windows user with DPAPI (`CryptUnprotectData`)."""
    unprotect = crypt32.CryptUnprotectData
    unprotect.argtypes = (
        ctypes.POINTER(_DataBlob),
        ctypes.POINTER(wintypes.LPWSTR),
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DataBlob),
    )
    unprotect.restype = wintypes.BOOL
    local_free = kernel32.LocalFree
    local_free.argtypes = (ctypes.c_void_p,)
    local_free.restype = ctypes.c_void_p

    source = ctypes.create_string_buffer(data, len(data))
    in_blob = _DataBlob(len(data), ctypes.addressof(source))
    out_blob = _DataBlob()
    try:
        if not unprotect(
            ctypes.byref(in_blob),
            None,
            None,
            None,
            None,
            _CRYPTPROTECT_UI_FORBIDDEN,
            ctypes.byref(out_blob),
        ):
            error_code = _win32_last_error()
            raise KeyUnsealError(
                f"could not unseal database key with Windows DPAPI (error {error_code}); {_RECOVERY_HINT}"
            )
        if not out_blob.pbData or out_blob.cbData == 0:
            raise KeyUnsealError(f"Windows DPAPI returned an empty database key; {_RECOVERY_HINT}")
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        if out_blob.pbData:
            if out_blob.cbData:
                ctypes.memset(out_blob.pbData, 0, out_blob.cbData)
            local_free(out_blob.pbData)


def _windows_dpapi_dlls() -> tuple[ctypes.CDLL, ctypes.CDLL]:
    win_dll = getattr(ctypes, "WinDLL", None)
    if sys.platform != "win32" or not callable(win_dll):
        raise KeySealingUnavailableError(f"Windows DPAPI is unavailable on this platform; {_RECOVERY_HINT}")
    return (
        win_dll("crypt32", use_last_error=True),
        win_dll("kernel32", use_last_error=True),
    )


def _find_systemd_creds() -> str | None:
    """Return an absolute trusted path to `systemd-creds`, or None if unavailable."""
    for candidate in _SYSTEMD_CREDS_PATHS:
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def _is_unprivileged_posix() -> bool:
    """Return True when running as a non-root POSIX account."""
    geteuid = getattr(os, "geteuid", None)
    return callable(geteuid) and int(geteuid()) != 0


def _systemd_creds_supports_user(executable: str) -> bool:
    """Return True when `systemd-creds` supports the `--user` scope (systemd 256+)."""
    try:
        done = subprocess.run(
            [executable, "--help"],
            check=False,
            capture_output=True,
            timeout=10,
        )
    except subprocess.TimeoutExpired as error:
        raise OSError("systemd-creds timed out while probing --user support") from error
    except (OSError, subprocess.SubprocessError) as error:
        raise OSError("could not execute systemd-creds to probe --user support") from error
    if done.returncode != 0:
        raise OSError(f"systemd-creds capability probe failed (exit {done.returncode})")
    return b"--user" in done.stdout


def _systemd_creds_has_tpm2(executable: str) -> bool:
    """Check whether `systemd-creds` reports a usable TPM 2.0 device."""
    try:
        done = subprocess.run(
            [executable, "has-tpm2", "-q"],
            check=False,
            capture_output=True,
            timeout=10,
        )
    except subprocess.TimeoutExpired as error:
        raise OSError("systemd-creds timed out while probing TPM 2.0 availability") from error
    except (OSError, subprocess.SubprocessError) as error:
        raise OSError("could not execute systemd-creds to probe TPM 2.0 availability") from error
    if done.returncode == 0:
        return True
    # `systemd-creds has-tpm2` returns a 1..31 bitmask of missing TPM 2.0 components when unavailable/partial.
    if 1 <= done.returncode <= 31:
        return False
    raise OSError(f"systemd-creds TPM 2.0 probe failed (exit {done.returncode})")


def _is_systemd_creds_unavailable_stderr(stderr: bytes) -> bool:
    """Return True when `systemd-creds` stderr indicates host/backend unavailability rather than an operational error."""
    lower = stderr.lower()
    return any(pattern in lower for pattern in _SYSTEMD_CREDS_UNAVAILABLE_PATTERNS)


def _systemd_creds_encrypt(executable: str, data: bytes) -> bytes:
    """Seal key bytes with `systemd-creds` strictly over stdin/stdout pipes."""
    unprivileged = _is_unprivileged_posix()
    use_user = unprivileged and _systemd_creds_supports_user(executable)
    has_tpm2 = _systemd_creds_has_tpm2(executable)
    if unprivileged and not use_user:
        if not has_tpm2:
            raise KeySealingUnavailableError(
                "systemd-creds requires --user (systemd 256+) or TPM 2.0 access for unprivileged accounts"
            )
        key_modes: tuple[str, ...] = ("tpm2",)
    elif use_user:
        key_modes = ("host+tpm2", "host") if has_tpm2 else ("host",)
    elif has_tpm2:
        key_modes = ("host+tpm2", "tpm2", "host")
    else:
        key_modes = ("host",)

    scope_args = ["--user"] if use_user else []
    last_code: int | None = None
    for mode in key_modes:
        try:
            done = subprocess.run(
                [
                    executable,
                    *scope_args,
                    "encrypt",
                    f"--name={_SYSTEMD_CREDENTIAL_NAME}",
                    f"--with-key={mode}",
                    "-",
                    "-",
                ],
                input=data,
                check=False,
                capture_output=True,
                timeout=15,
            )
        except subprocess.TimeoutExpired as error:
            raise OSError("systemd-creds timed out while sealing the database key") from error
        except OSError as error:
            raise OSError("could not execute systemd-creds to seal the database key") from error
        if done.returncode == 0:
            if not done.stdout:
                raise OSError("systemd-creds returned an empty sealed payload")
            return done.stdout
        last_code = done.returncode
        if not _is_systemd_creds_unavailable_stderr(done.stderr):
            raise OSError(f"systemd-creds failed to seal the database key (exit {done.returncode})")
    raise KeySealingUnavailableError(f"systemd-creds sealing is unavailable on this host (exit {last_code})")


def _systemd_creds_decrypt(executable: str, payload: bytes) -> bytes:
    """Unseal key bytes with `systemd-creds` strictly over stdin/stdout pipes."""
    commands: list[list[str]] = []
    if _is_unprivileged_posix():
        try:
            supports_user = _systemd_creds_supports_user(executable)
        except OSError as error:
            raise KeyUnsealError(f"{error}; {_RECOVERY_HINT}") from error
        if supports_user:
            commands.append([executable, "--user", "decrypt", f"--name={_SYSTEMD_CREDENTIAL_NAME}", "-", "-"])
    commands.append([executable, "decrypt", f"--name={_SYSTEMD_CREDENTIAL_NAME}", "-", "-"])

    last_code: int | None = None
    for command in commands:
        try:
            done = subprocess.run(
                command,
                input=payload,
                check=False,
                capture_output=True,
                timeout=15,
            )
        except subprocess.TimeoutExpired as error:
            raise KeyUnsealError(
                f"systemd-creds timed out while unsealing the database key; {_RECOVERY_HINT}"
            ) from error
        except OSError as error:
            raise KeyUnsealError(
                f"could not execute systemd-creds to unseal the database key; {_RECOVERY_HINT}"
            ) from error
        if done.returncode == 0 and done.stdout:
            return done.stdout
        last_code = done.returncode
    raise KeyUnsealError(f"could not unseal database key with systemd-creds (exit {last_code}); {_RECOVERY_HINT}")


def _is_linux() -> bool:
    """Return True when running on Linux (not simulated Windows)."""
    return sys.platform.startswith("linux") and os.name != "nt"


def _seal_native(key: bytes) -> tuple[KeyBackend, bytes]:
    """Seal `key` with the host's native OS sealer, or raise OSError if none is available."""
    if sys.platform == "win32":
        crypt32, kernel32 = _windows_dpapi_dlls()
        return "dpapi", pack_envelope("dpapi", _dpapi_protect(crypt32, kernel32, key))
    if _is_linux():
        executable = _find_systemd_creds()
        if executable is None:
            raise KeySealingUnavailableError("systemd-creds is not installed on this host")
        return "systemd-creds", pack_envelope("systemd-creds", _systemd_creds_encrypt(executable, key))
    raise KeySealingUnavailableError(f"no native OS key sealer is available on platform {sys.platform}")


def _seal_for_storage(key: bytes, *, allow_raw_fallback: bool = True) -> tuple[KeyBackend, bytes]:
    """Seal `key` with a native OS backend, falling back to `raw` only when no sealer is available."""
    if not allow_raw_fallback or (sys.platform == "win32" and callable(getattr(ctypes, "WinDLL", None))):
        return _seal_native(key)
    try:
        return _seal_native(key)
    except KeySealingUnavailableError as error:
        logging.getLogger(__name__).warning(
            "OS key sealing unavailable (%s); storing till.key in an unsealed raw envelope",
            error,
        )
        return "raw", pack_envelope("raw", key)


def _reject_multiply_linked_key(path: Path) -> None:
    """Reject symlinks, non-regular files, or multiply hard-linked key files before replacement."""
    if os.name == "nt" and (path.is_symlink() or path.is_junction()):
        raise OSError(f"{path} is a link; its target is left alone")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
    if os.name != "nt":
        flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        handle = os.open(path, flags)
    except FileNotFoundError:
        return
    try:
        info = os.fstat(handle)
    finally:
        os.close(handle)
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"{path} is not a regular file")
    if info.st_nlink > 1:
        raise OSError(f"{path} has multiple hard links ({info.st_nlink}); remove extra links before sealing")


def write_key(path: Path, key: bytes, *, require_sealed: bool = False) -> bytes:
    """Write a new private key envelope, whole and on the disk, or none at all."""
    validate_key(key)
    backend, envelope = _seal_for_storage(key, allow_raw_fallback=not require_sealed)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)  # Windows must not translate bytes
    handle = os.open(path, flags, 0o600)
    try:
        with os.fdopen(handle, "wb") as file:
            restrict_file(path)  # before the key is in it
            file.write(envelope)
            file.flush()
            os.fsync(file.fileno())
        if backend != "raw" and not secrets.compare_digest(read_key(path, repair_permissions=False), key):
            raise OSError("sealed key failed round-trip verification")
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    sync_folder(path.parent)
    return key


def replace_key_sealed(path: Path, key: bytes) -> KeyBackend:
    """Atomically replace `path` with a natively sealed envelope for `key`, leaving no plaintext copy."""
    validate_key(key)
    _reject_multiply_linked_key(path)
    backend, envelope = _seal_native(key)
    temp_path = path.with_name(f"{path.name}.sealing-{secrets.token_hex(4)}")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    handle = os.open(temp_path, flags, 0o600)
    try:
        with os.fdopen(handle, "wb") as file:
            restrict_file(temp_path)
            file.write(envelope)
            file.flush()
            os.fsync(file.fileno())
        if not secrets.compare_digest(read_key(temp_path, repair_permissions=False), key):
            raise OSError("sealed key failed round-trip verification")
        _reject_multiply_linked_key(path)
        os.replace(temp_path, path)
    except BaseException:
        temp_path.unlink(missing_ok=True)
        raise
    try:
        sync_folder(path.parent)
    except OSError as error:
        raise KeyReplaceSyncError(
            backend,
            f"key was replaced with {backend}, but syncing {path.parent} failed: {error}",
        ) from error
    return backend


def create_key(path: Path, *, require_sealed: bool = False) -> bytes:
    """Make a new key file. Fails if one is already there."""
    return write_key(path, secrets.token_bytes(LENGTH), require_sealed=require_sealed)


def restore_key(path: Path, text: str) -> bytes:
    """Recreate a missing key file from recovery text. Fails if one is already there."""
    return write_key(path, key_from_recovery(text))


def _tighten_key_permissions(path: Path, handle: int, info: os.stat_result) -> None:
    """Tighten a POSIX key file to 0600 on its open descriptor when this account owns it."""
    mode = stat.S_IMODE(info.st_mode)
    if not (mode & 0o077):
        return
    geteuid = getattr(os, "geteuid", None)
    fchmod = getattr(os, "fchmod", None)
    if callable(geteuid) and callable(fchmod) and info.st_uid == geteuid():
        try:
            fchmod(handle, 0o600)
            after = stat.S_IMODE(os.fstat(handle).st_mode)
        except OSError as error:
            raise PermissionError(
                f"{path} has unsafe permissions ({mode:04o}); restrict it to 0600 before continuing"
            ) from error
        if not (after & 0o077):
            return
        mode = after
    raise PermissionError(f"{path} has unsafe permissions ({mode:04o}); restrict it to 0600 before continuing")


def _parse_key_file_data(data: bytes, path: Path) -> tuple[KeyProtection, bytes]:
    """Parse bounded `till.key` file bytes into `(protection, payload)` without mutating or unsealing."""
    if len(data) == LENGTH:
        return "legacy-raw", data
    if data.startswith(ENVELOPE_MAGIC):
        backend, payload = unpack_envelope(data, path)
        return backend, payload
    raise ValueError(f"{path} is not a database key")


def _read_and_parse_key_file(path: Path, *, repair_permissions: bool) -> tuple[KeyProtection, bytes]:
    """Safely read and validate `path` before checking or repairing POSIX permissions."""
    if os.name == "nt" and path.is_symlink():
        raise OSError(f"{path} is a link; its target is left alone")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
    if os.name != "nt":
        flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    handle = os.open(path, flags)
    try:
        info = os.fstat(handle)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f"{path} is not a regular file")
        if info.st_size == 0 or info.st_size > MAX_KEY_FILE_BYTES:
            raise ValueError(f"{path} is not a database key")
    except BaseException:
        os.close(handle)
        raise
    with os.fdopen(handle, "rb") as file:
        data = file.read(MAX_KEY_FILE_BYTES + 1)
        if len(data) == 0 or len(data) > MAX_KEY_FILE_BYTES:
            raise ValueError(f"{path} is not a database key")
        protection, payload = _parse_key_file_data(data, path)
        if os.name != "nt":
            if not repair_permissions and info.st_mode & 0o077:
                raise PermissionError("Unsafe key permissions")
            _tighten_key_permissions(path, file.fileno(), info)
    return protection, payload


def inspect_key_protection(path: Path) -> KeyProtection:
    """Read-only inspection of `till.key` protection mode without unsealing or mutating permissions."""
    protection, _ = _read_and_parse_key_file(path, repair_permissions=False)
    return protection


def read_key(path: Path, *, repair_permissions: bool = True) -> bytes:
    """Read and unseal a private database key file without following links or reading unbounded data."""
    protection, payload = _read_and_parse_key_file(path, repair_permissions=repair_permissions)
    if protection in ("legacy-raw", "raw"):
        return payload
    if protection == "dpapi":
        try:
            crypt32, kernel32 = _windows_dpapi_dlls()
        except OSError as error:
            raise KeyUnsealError(str(error)) from error
        key = _dpapi_unprotect(crypt32, kernel32, payload)
    else:
        if not _is_linux():
            raise KeyUnsealError(f"{path} is sealed with systemd-creds and cannot be unsealed here; {_RECOVERY_HINT}")
        executable = _find_systemd_creds()
        if executable is None:
            raise KeyUnsealError(f"systemd-creds is not installed to unseal {path}; {_RECOVERY_HINT}")
        key = _systemd_creds_decrypt(executable, payload)
    if len(key) != LENGTH:
        raise ValueError(f"{path} is not a database key")
    return key


def recovery_text(key: bytes) -> str:
    """The key as groups a person can copy by hand."""
    validate_key(key)
    digits = key.hex().upper()
    return " ".join(digits[i : i + 4] for i in range(0, len(digits), 4))


def key_from_recovery(text: str) -> bytes:
    key = bytes.fromhex("".join(text.split()))
    if len(key) != LENGTH:
        raise ValueError("that is not a whole recovery key")
    return key
