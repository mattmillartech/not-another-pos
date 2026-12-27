"""The database key: 32 random bytes in a file only the till's account can read.

Sealing the key to a TPM is not built yet. With only a key file, backups and a
removed copy of the database are protected; a stolen whole computer is not.
"""

from __future__ import annotations

import os
import secrets
from pathlib import Path

LENGTH = 32


def create_key(path: Path) -> bytes:
    """Make a new key file. Fails if one is already there."""
    key = secrets.token_bytes(LENGTH)
    handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(handle, "wb") as file:
        file.write(key)
        file.flush()
        os.fsync(file.fileno())
    folder = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)
    return key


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
