"""The database key: 32 random bytes in a file only the till's account can read.

Sealing the key to a TPM is not built yet. With only a key file, backups and a
removed copy of the database are protected; a stolen whole computer is not.
"""

from __future__ import annotations

import errno
import os
import secrets
from pathlib import Path

from .permissions import restrict_file

LENGTH = 32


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
    """Write a 32-byte key file with owner-only permissions. Fails if one is already there."""
    if len(key) != LENGTH:
        raise ValueError("a database key must be 32 bytes")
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


def read_key(path: Path) -> bytes:
    key = path.read_bytes()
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
