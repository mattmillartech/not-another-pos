"""The database key: 32 random bytes in a file only the till's account can read.

Sealing the key to a TPM is not built yet. With only a key file, backups and a
removed copy of the database are protected; a stolen whole computer is not.
"""

from __future__ import annotations

import errno
import os
import secrets
import stat
from pathlib import Path

from .permissions import restrict_file

LENGTH = 32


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


def write_key(path: Path, key: bytes) -> bytes:
    """Write a new private file, whole and on the disk, or none at all."""
    validate_key(key)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)  # Windows must not translate bytes
    handle = os.open(path, flags, 0o600)
    try:
        with os.fdopen(handle, "wb") as file:
            restrict_file(path)  # before the key is in it
            file.write(key)
            file.flush()
            os.fsync(file.fileno())
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    sync_folder(path.parent)
    return key


def create_key(path: Path) -> bytes:
    """Make a new key file. Fails if one is already there."""
    return write_key(path, secrets.token_bytes(LENGTH))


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


def read_key(path: Path, *, repair_permissions: bool = True) -> bytes:
    """Read a private database key file without following links or reading unbounded data."""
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
        if info.st_size != LENGTH:
            raise ValueError(f"{path} is not a database key")
        if os.name != "nt":
            if not repair_permissions and info.st_mode & 0o077:
                raise PermissionError("Unsafe key permissions")
            _tighten_key_permissions(path, handle, info)
    except BaseException:
        os.close(handle)
        raise
    with os.fdopen(handle, "rb") as file:
        key = file.read(LENGTH + 1)
        if len(key) != LENGTH:
            raise ValueError(f"{path} is not a database key")
        return key


def recovery_text(key: bytes) -> str:
    """The key as groups a person can copy by hand."""
    digits = key.hex().upper()
    return " ".join(digits[i : i + 4] for i in range(0, len(digits), 4))


def key_from_recovery(text: str) -> bytes:
    key = bytes.fromhex("".join(text.split()))
    if len(key) != LENGTH:
        raise ValueError("that is not a whole recovery key")
    return key
