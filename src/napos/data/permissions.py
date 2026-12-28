"""Restrict sensitive files and folders so only the till's account can access them.

On Windows the system and the computer's administrators keep access, as root does
on Linux, so that backups run and an administrator can help a locked-out owner.
"""

from __future__ import annotations

import ctypes
import logging
import os
import re
import subprocess
import sys
from ctypes import wintypes
from functools import lru_cache
from pathlib import Path

SYSTEM = "S-1-5-18"
ADMINISTRATORS = "S-1-5-32-544"
EVERYBODY = ("S-1-1-0", "S-1-5-11", "S-1-5-32-545")  # Everyone, Authenticated Users, Users
# How the identifiers of people's accounts begin: of a computer or a domain, and of Entra ID.
_PEOPLE = ("S-1-5-21-", "S-1-12-1-")
_DOMAIN_ADMINS = "-512"  # a group, though numbered like an account
_SE_FILE_OBJECT = 1
_OWNER_SECURITY_INFORMATION = 0x00000001
_NO_SECURITY_DESCRIPTOR = (1, 50)  # ERROR_INVALID_FUNCTION, ERROR_NOT_SUPPORTED (e.g. FAT32, exFAT)


def _run(tool: str, *arguments: str) -> str:
    """Run a Windows tool by its full path, so one planted beside the till is not run instead."""
    program = os.path.join(os.environ.get("SYSTEMROOT", r"C:\Windows"), "System32", tool)
    try:
        done = subprocess.run(
            [program, *arguments],
            check=True,
            capture_output=True,
            timeout=30,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.CalledProcessError as error:
        detail = (error.stderr or error.stdout or b"").decode(errors="replace").strip()
        raise OSError(f"{tool} failed: {detail or error}") from error
    except subprocess.TimeoutExpired as error:
        raise OSError(f"{tool} did not answer") from error
    # The console's own code page, not UTF-8: a name with an accent must not be an error.
    return (done.stdout or b"").decode(errors="replace")


@lru_cache(maxsize=1)
def _windows_account() -> str:
    """The security identifier of this account. Its name may be ambiguous or not resolve."""
    found = re.search(r'"(S-1-[0-9-]+)"', _run("whoami.exe", "/user", "/fo", "csv", "/nh"))
    if not found:
        raise OSError("could not determine the current user for file permissions")
    return found[1]


def _windows_owner_sid(advapi32: ctypes.CDLL, kernel32: ctypes.CDLL, path: Path) -> str | None:
    """Read `path`'s NTFS owner SID through Win32, or None when the volume has no security descriptors."""
    get_info = advapi32.GetNamedSecurityInfoW
    get_info.argtypes = (
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
    )
    get_info.restype = wintypes.DWORD
    to_string = advapi32.ConvertSidToStringSidW
    to_string.argtypes = (ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))
    to_string.restype = wintypes.BOOL
    local_free = kernel32.LocalFree
    local_free.argtypes = (ctypes.c_void_p,)
    local_free.restype = ctypes.c_void_p

    owner_sid = ctypes.c_void_p()
    descriptor = ctypes.c_void_p()
    sid_text = ctypes.c_void_p()
    try:
        status = int(
            get_info(
                str(path),
                _SE_FILE_OBJECT,
                _OWNER_SECURITY_INFORMATION,
                ctypes.byref(owner_sid),
                None,
                None,
                None,
                ctypes.byref(descriptor),
            )
        )
        if status in _NO_SECURITY_DESCRIPTOR:
            return None
        if status != 0:
            raise OSError(f"could not read owner of {path}: error {status}")
        if not owner_sid.value:
            return None
        if not to_string(owner_sid, ctypes.byref(sid_text)):
            raise OSError(f"could not convert owner SID for {path}")
        if not sid_text.value:
            return None
        return ctypes.wstring_at(sid_text.value)
    finally:
        if sid_text.value:
            local_free(sid_text)
        if descriptor.value:
            local_free(descriptor)


def windows_owner_sid(path: Path) -> str | None:
    """The security identifier of `path`'s owner on Windows, or None when the volume has none."""
    if sys.platform != "win32":
        return None
    return _windows_owner_sid(
        ctypes.WinDLL("advapi32", use_last_error=True),
        ctypes.WinDLL("kernel32", use_last_error=True),
        path,
    )


def windows_is_admin() -> bool:
    """Whether this Windows process runs as an elevated administrator."""
    if sys.platform != "win32":
        return False
    is_admin = ctypes.WinDLL("shell32", use_last_error=True).IsUserAnAdmin
    is_admin.argtypes = ()
    is_admin.restype = wintypes.BOOL
    return bool(is_admin())


def owned_by_another_windows_user(path: Path) -> bool:
    """Whether `path` plainly belongs to someone other than the account this runs as.

    What an elevated program makes is often owned by the Administrators group, whoever ran it, so
    only another person's account counts. Where the owner cannot be read, nothing is known against it.
    """
    try:
        owner = windows_owner_sid(path)
        if owner is None or not owner.startswith(_PEOPLE) or owner.endswith(_DOMAIN_ADMINS):
            return False
        return owner != _windows_account()
    except OSError as error:
        logging.getLogger(__name__).warning("%s", error)
        return False


def _apply_windows_acl(path: Path, grant: str) -> None:
    who = dict.fromkeys((_windows_account(), SYSTEM, ADMINISTRATORS))
    _run("icacls.exe", str(path), "/inheritance:r", "/grant:r", *(f"*{account}:{grant}" for account in who))
    # That leaves what was granted to others outright. Taken away only after the grant, never by resetting
    # the list first, so that no failure leaves the file open wider than before or shut to the till.
    try:
        _run("icacls.exe", str(path), "/remove:g", *(f"*{group}" for group in EVERYBODY))
    except OSError as error:
        logging.getLogger(__name__).warning("others may still have access to %s: %s", path, error)


def is_link(path: Path) -> bool:
    """Whether `path` is a symlink or a Windows NTFS directory junction."""
    return path.is_symlink() or bool(getattr(path, "is_junction", lambda: False)())


def restrict_file(path: Path) -> None:
    """Make a file readable and writable only by the current user."""
    if is_link(path):
        raise OSError(f"{path} is a link; its target is left alone")
    try:
        if os.name == "nt":
            _apply_windows_acl(path, "(F)")
        else:
            os.chmod(path, 0o600)
    except OSError as error:
        raise OSError(f"could not restrict permissions on {path}: {error}") from error


def restrict_dir(path: Path) -> None:
    """Make a directory accessible only by the current user.

    Only for a folder the till made or found empty: anyone else using it is shut out.
    """
    if is_link(path):
        raise OSError(f"{path} is a link; its target is left alone")
    try:
        if os.name == "nt":
            _apply_windows_acl(path, "(OI)(CI)(F)")
        else:
            os.chmod(path, 0o700)
    except OSError as error:
        raise OSError(f"could not restrict permissions on {path}: {error}") from error


def try_to_restrict(path: Path) -> None:
    """The same for a folder or an encrypted file, where failing would do more harm than wider access.

    USB sticks and some shared folders cannot hold permissions at all.
    """
    try:
        if is_link(path):
            raise OSError(f"{path} is a link; its target is left alone")
        if path.is_dir():
            restrict_dir(path)
        else:
            restrict_file(path)
    except OSError as error:
        logging.getLogger(__name__).warning("%s", error)
