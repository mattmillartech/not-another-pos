"""Restrict sensitive files and folders so only the till's account can access them."""

from __future__ import annotations

import getpass
import os
import subprocess
from pathlib import Path


def _windows_account() -> str:
    user = os.environ.get("USERNAME") or getpass.getuser()
    if not user:
        raise OSError("could not determine the current user for file permissions")
    domain = os.environ.get("USERDOMAIN", "")
    return f"{domain}\\{user}" if domain else user


def _apply_windows_acl(path: Path, grant: str) -> None:
    account = _windows_account()
    command = ["icacls", str(path), "/inheritance:r", "/grant:r", f"{account}:{grant}"]
    try:
        subprocess.run(
            command,
            check=True,
            capture_output=True,
            text=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.CalledProcessError as error:
        detail = (error.stderr or error.stdout or str(error)).strip()
        raise OSError(f"could not restrict permissions on {path}: {detail}") from error


def restrict_file(path: Path) -> None:
    """Make a file readable and writable only by the current user."""
    if os.name == "nt":
        _apply_windows_acl(path, "(F)")
    else:
        os.chmod(path, 0o600)


def restrict_dir(path: Path) -> None:
    """Make a directory accessible only by the current user."""
    if os.name == "nt":
        _apply_windows_acl(path, "(OI)(CI)(F)")
    else:
        os.chmod(path, 0o700)
