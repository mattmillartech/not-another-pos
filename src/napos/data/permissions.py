"""Restrict sensitive files and folders so only the till's account can access them.

On Windows the system and the computer's administrators keep access, as root does
on Linux, so that backups run and an administrator can help a locked-out owner.
"""

from __future__ import annotations

import contextvars
import ctypes
import errno
import hashlib
import logging
import ntpath
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from ctypes import wintypes
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Self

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


# Windows CreateFileW / GetFileInformationByHandle constants for non-following handle checks.
_GENERIC_READ = 0x80000000
_GENERIC_WRITE = 0x40000000
_FILE_LIST_DIRECTORY = 0x00000001
_FILE_READ_ATTRIBUTES = 0x00000080
_DELETE = 0x00010000
_FILE_SHARE_READ = 0x00000001
_FILE_SHARE_WRITE = 0x00000002
_CREATE_NEW = 1
_OPEN_EXISTING = 3
_OPEN_ALWAYS = 4
_FILE_ATTRIBUTE_DIRECTORY = 0x00000010
_FILE_ATTRIBUTE_NORMAL = 0x00000080
_FILE_ATTRIBUTE_REPARSE_POINT = 0x00000400
_FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
_FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
_FILE_TYPE_DISK = 1
_FILE_DISPOSITION_INFO = 4
_WINDOWS_EPOCH_DIFF_100NS = 116_444_736_000_000_000
_VOLUME_NAME_DOS = 0x0
_ERROR_FILE_NOT_FOUND = 2
_ERROR_PATH_NOT_FOUND = 3
_ERROR_FILE_EXISTS = 80
_ERROR_ALREADY_EXISTS = 183
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


class _FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]


class _BY_HANDLE_FILE_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("dwFileAttributes", wintypes.DWORD),
        ("ftCreationTime", _FILETIME),
        ("ftLastAccessTime", _FILETIME),
        ("ftLastWriteTime", _FILETIME),
        ("dwVolumeSerialNumber", wintypes.DWORD),
        ("nFileSizeHigh", wintypes.DWORD),
        ("nFileSizeLow", wintypes.DWORD),
        ("nNumberOfLinks", wintypes.DWORD),
        ("nFileIndexHigh", wintypes.DWORD),
        ("nFileIndexLow", wintypes.DWORD),
    ]


def _last_win_error() -> int:
    get_last_error = getattr(ctypes, "get_last_error", None)
    return int(get_last_error()) if callable(get_last_error) else 0


def _win_error(code: int, message: str) -> OSError:
    """Build an OSError from a Win32 error code (portable across platforms for testing)."""
    if code in (_ERROR_FILE_NOT_FOUND, _ERROR_PATH_NOT_FOUND):
        return FileNotFoundError(errno.ENOENT, message)
    if code in (_ERROR_FILE_EXISTS, _ERROR_ALREADY_EXISTS):
        return FileExistsError(errno.EEXIST, message)
    winerror = getattr(ctypes, "WinError", None)
    if callable(winerror):
        return winerror(code)  # type: ignore[no-any-return]
    return OSError(f"{message}: winerror {code}")


def _windows_final_path(kernel32: Any, handle: int) -> str:
    """Return the canonical path for an open Windows handle via GetFinalPathNameByHandleW."""
    get_final = kernel32.GetFinalPathNameByHandleW
    get_final.argtypes = (wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD)
    get_final.restype = wintypes.DWORD
    size = 260
    while True:
        buf = ctypes.create_unicode_buffer(size)
        written = int(get_final(handle, buf, size, _VOLUME_NAME_DOS))
        if written == 0:
            raise _win_error(_last_win_error(), "could not resolve final handle path")
        if written < size:
            return buf.value
        size = written + 1


class _FILE_DISPOSITION_INFO_STRUCT(ctypes.Structure):
    _fields_ = [("DeleteFile", ctypes.c_ubyte)]


def _windows_handle_details(
    kernel32: Any,
    handle: int,
) -> tuple[int, tuple[int, int, int], int, int | None]:
    """Return `(dwFileAttributes, (vol_serial, idx_hi, idx_lo), size, mtime_ns)` for an open Windows handle."""
    get_info = kernel32.GetFileInformationByHandle
    get_info.argtypes = (wintypes.HANDLE, ctypes.POINTER(_BY_HANDLE_FILE_INFORMATION))
    get_info.restype = wintypes.BOOL
    info = _BY_HANDLE_FILE_INFORMATION()
    if not get_info(handle, ctypes.byref(info)):
        raise _win_error(_last_win_error(), "could not inspect open handle")
    size = (int(info.nFileSizeHigh) << 32) | int(info.nFileSizeLow)
    ft_write = (int(info.ftLastWriteTime.dwHighDateTime) << 32) | int(info.ftLastWriteTime.dwLowDateTime)
    mtime_ns = (ft_write - _WINDOWS_EPOCH_DIFF_100NS) * 100 if ft_write >= _WINDOWS_EPOCH_DIFF_100NS else None
    return (
        int(info.dwFileAttributes),
        (
            int(info.dwVolumeSerialNumber),
            int(info.nFileIndexHigh),
            int(info.nFileIndexLow),
        ),
        size,
        mtime_ns,
    )


def _windows_handle_info(kernel32: Any, handle: int) -> tuple[int, tuple[int, int, int]]:
    """Return `(dwFileAttributes, (volume_serial, index_high, index_low))` for an open Windows handle."""
    attrs, identity, _, _ = _windows_handle_details(kernel32, handle)
    return attrs, identity


def _windows_close_handle(kernel32: Any, handle: int) -> None:
    close = kernel32.CloseHandle
    close.argtypes = (wintypes.HANDLE,)
    close.restype = wintypes.BOOL
    close(handle)


def _windows_create_file(
    kernel32: Any,
    path: Path,
    access: int,
    share: int,
    disposition: int,
    flags: int,
) -> int:
    create = kernel32.CreateFileW
    create.argtypes = (
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    )
    create.restype = wintypes.HANDLE
    handle = create(str(path), access, share, None, disposition, flags, None)
    if handle is None or handle == _INVALID_HANDLE_VALUE:
        raise _win_error(_last_win_error(), f"could not open {path}")
    return int(handle)


def _windows_open_dir_handle(kernel32: Any, folder: Path) -> tuple[int, tuple[int, int, int], str]:
    """Open `folder` on Windows without following symlinks or NTFS junctions.

    Requests `FILE_LIST_DIRECTORY | FILE_READ_ATTRIBUTES` (rather than metadata-only access 0)
    so the handle participates in Windows share-mode enforcement and omitting `FILE_SHARE_DELETE`
    blocks concurrent directory moves, renames, and deletions while pinned.
    """
    handle = _windows_create_file(
        kernel32,
        folder,
        _FILE_LIST_DIRECTORY | _FILE_READ_ATTRIBUTES,
        _FILE_SHARE_READ | _FILE_SHARE_WRITE,
        _OPEN_EXISTING,
        _FILE_FLAG_BACKUP_SEMANTICS | _FILE_FLAG_OPEN_REPARSE_POINT,
    )
    try:
        attrs, identity = _windows_handle_info(kernel32, handle)
        if attrs & _FILE_ATTRIBUTE_REPARSE_POINT:
            raise OSError(errno.ELOOP, f"{folder} is a link")
        if not (attrs & _FILE_ATTRIBUTE_DIRECTORY):
            raise NotADirectoryError(errno.ENOTDIR, f"{folder} is not a directory")
        final_path = _windows_final_path(kernel32, handle)
    except BaseException:
        _windows_close_handle(kernel32, handle)
        raise
    return handle, identity, final_path


def _norm_win_dir(path: str) -> str:
    stripped = path.rstrip("\\/")
    return os.path.normcase(stripped or path)


_WINDOWS_OPEN_OSFHANDLE: Callable[[int, int], int] | None
if sys.platform == "win32":
    import msvcrt

    _WINDOWS_OPEN_OSFHANDLE = msvcrt.open_osfhandle
else:
    _WINDOWS_OPEN_OSFHANDLE = None


def _open_regular_file_windows_with_identity(
    folder: Path,
    name: str,
    *,
    create_new: bool = False,
    kernel32: Any | None = None,
    open_osfhandle: Callable[[int, int], int] | None = None,
) -> tuple[int, tuple[int, int, int]]:
    """Open or create a regular file inside `folder` on Windows and return `(fd, (vol_serial, idx_hi, idx_lo))`."""
    if kernel32 is None:
        if sys.platform != "win32":
            raise RuntimeError("open_regular_file_windows requires Windows or an injected kernel32")
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    if open_osfhandle is None:
        if _WINDOWS_OPEN_OSFHANDLE is None:
            raise RuntimeError("open_regular_file_windows requires Windows or an injected open_osfhandle")
        open_osfhandle = _WINDOWS_OPEN_OSFHANDLE

    path = folder / name
    dir_handle, _, dir_final = _windows_open_dir_handle(kernel32, folder)
    try:
        disposition = _CREATE_NEW if create_new else _OPEN_ALWAYS
        # Newly created backup partials disallow concurrent writers and renames/deletes while open;
        # lock files allow shared read/write so competing processes can open and arbitrate via locking.
        share = _FILE_SHARE_READ if create_new else (_FILE_SHARE_READ | _FILE_SHARE_WRITE)
        file_handle = _windows_create_file(
            kernel32,
            path,
            _GENERIC_READ | _GENERIC_WRITE,
            share,
            disposition,
            _FILE_ATTRIBUTE_NORMAL | _FILE_FLAG_OPEN_REPARSE_POINT,
        )
        try:
            get_type = kernel32.GetFileType
            get_type.argtypes = (wintypes.HANDLE,)
            get_type.restype = wintypes.DWORD
            if int(get_type(file_handle)) != _FILE_TYPE_DISK:
                raise OSError(f"{path} is not a regular file")
            attrs, identity = _windows_handle_info(kernel32, file_handle)
            if attrs & _FILE_ATTRIBUTE_REPARSE_POINT:
                raise OSError(errno.ELOOP, f"{path} is a link")
            if attrs & _FILE_ATTRIBUTE_DIRECTORY:
                raise OSError(f"{path} is not a regular file")
            file_final = _windows_final_path(kernel32, file_handle)
            if _norm_win_dir(ntpath.dirname(file_final)) != _norm_win_dir(dir_final):
                raise OSError(f"{folder} changed while opening")
            return int(open_osfhandle(file_handle, os.O_RDWR)), identity
        except BaseException:
            _windows_close_handle(kernel32, file_handle)
            raise
    finally:
        _windows_close_handle(kernel32, dir_handle)


def open_regular_file_windows(
    folder: Path,
    name: str,
    *,
    create_new: bool = False,
    kernel32: Any | None = None,
    open_osfhandle: Callable[[int, int], int] | None = None,
) -> int:
    """Open or create a regular file inside `folder` on Windows without following links or reparse points."""
    fd, _ = _open_regular_file_windows_with_identity(
        folder,
        name,
        create_new=create_new,
        kernel32=kernel32,
        open_osfhandle=open_osfhandle,
    )
    return fd


def _windows_open_readonly_regular_file(
    kernel32: Any,
    folder: Path,
    name: str,
    expected_dir_final: str | None,
) -> tuple[int, tuple[int, int, int]]:
    """Open `folder / name` read-only without following reparse points or allowing write/delete sharing."""
    path = folder / name
    file_handle = _windows_create_file(
        kernel32,
        path,
        _GENERIC_READ,
        _FILE_SHARE_READ,
        _OPEN_EXISTING,
        _FILE_FLAG_OPEN_REPARSE_POINT,
    )
    try:
        get_type = kernel32.GetFileType
        get_type.argtypes = (wintypes.HANDLE,)
        get_type.restype = wintypes.DWORD
        if int(get_type(file_handle)) != _FILE_TYPE_DISK:
            raise OSError(f"{path} is not a regular file")
        attrs, identity = _windows_handle_info(kernel32, file_handle)
        if attrs & _FILE_ATTRIBUTE_REPARSE_POINT:
            raise OSError(errno.ELOOP, f"{path} is a link")
        if attrs & _FILE_ATTRIBUTE_DIRECTORY:
            raise OSError(f"{path} is not a regular file")
        if identity[1] == 0 and identity[2] == 0:
            raise OSError(f"{path} has no verifiable file identity")
        if expected_dir_final is not None:
            file_final = _windows_final_path(kernel32, file_handle)
            if _norm_win_dir(ntpath.dirname(file_final)) != _norm_win_dir(expected_dir_final):
                raise OSError(f"{path} changed while writing")
        return file_handle, identity
    except BaseException:
        _windows_close_handle(kernel32, file_handle)
        raise


def _windows_probe_regular_file(
    kernel32: Any,
    folder: Path,
    name: str,
    expected_dir_final: str | None,
) -> tuple[int, int, int]:
    """Open `folder / name` without following reparse points and return its `(vol_serial, idx_hi, idx_lo)`."""
    path = folder / name
    file_handle = _windows_create_file(
        kernel32,
        path,
        0,
        _FILE_SHARE_READ | _FILE_SHARE_WRITE,
        _OPEN_EXISTING,
        _FILE_FLAG_OPEN_REPARSE_POINT,
    )
    try:
        get_type = kernel32.GetFileType
        get_type.argtypes = (wintypes.HANDLE,)
        get_type.restype = wintypes.DWORD
        if int(get_type(file_handle)) != _FILE_TYPE_DISK:
            raise FileIdentityMismatchError(f"{path} is not a regular file")
        attrs, identity = _windows_handle_info(kernel32, file_handle)
        if attrs & _FILE_ATTRIBUTE_REPARSE_POINT:
            raise FileIdentityMismatchError(errno.ELOOP, f"{path} is a link")
        if attrs & _FILE_ATTRIBUTE_DIRECTORY:
            raise FileIdentityMismatchError(f"{path} is not a regular file")
        if expected_dir_final is not None:
            file_final = _windows_final_path(kernel32, file_handle)
            if _norm_win_dir(ntpath.dirname(file_final)) != _norm_win_dir(expected_dir_final):
                raise FileIdentityMismatchError(f"{path} changed while writing")
        return identity
    finally:
        _windows_close_handle(kernel32, file_handle)


class FileIdentityMismatchError(OSError):
    """Raised when a probed file is confirmed not to match the expected regular file identity."""


class LocalReadbackSpaceError(OSError):
    """Raised when local temporary storage runs out of space while creating a bound readback snapshot."""


@dataclass(frozen=True)
class FileIdentity:
    """Platform-native stable identity for an opened regular file."""

    posix: tuple[int, int] | None = None
    windows: tuple[int, int, int] | None = None


@dataclass(frozen=True)
class FileMetadata:
    """Stable file metadata used to detect in-place truncation or rewrites across verification and publication."""

    size: int
    mtime_ns: int
    ctime_ns: int | None = None


_HAS_DIR_FD = (
    os.name != "nt"
    and os.open in os.supports_dir_fd
    and os.stat in os.supports_dir_fd
    and os.unlink in os.supports_dir_fd
    and os.rename in os.supports_dir_fd
)
_HARDLINK_UNSUPPORTED_ERRNOS = (
    errno.EPERM,
    errno.ENOTSUP,
    getattr(errno, "EOPNOTSUPP", errno.ENOTSUP),
    errno.EXDEV,
    errno.EMLINK,
    errno.ENOSYS,
    errno.EINVAL,
    errno.EACCES,
)
_HARDLINK_UNSUPPORTED_WINERRORS = (1, 50, 1142)
_RENAME_NOREPLACE = 1
_RENAME_EXCHANGE = 2
_MAX_ROLLBACK_NAME_ATTEMPTS = 16
_QUARANTINE_SUFFIX = re.compile(r"\.napos-rm-[0-9a-f]{8}$")


def _quarantine_name(name: str) -> str:
    """Return a provenance-preserving quarantine sibling name without nesting `.napos-rm-*` suffixes."""
    base = _QUARANTINE_SUFFIX.sub("", name)
    return f"{base}.napos-rm-{secrets.token_hex(4)}"


@lru_cache(maxsize=1)
def _linux_renameat2() -> Any | None:
    if not sys.platform.startswith("linux"):
        return None
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        fn = libc.renameat2
    except (OSError, AttributeError):
        return None
    fn.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    fn.restype = ctypes.c_int
    return fn


def _supports_posix_dir_fd() -> bool:
    return _HAS_DIR_FD and bool(getattr(os, "O_NOFOLLOW", 0))


class _HashingWriter:
    """Thin write wrapper that hashes and counts bytes copied into a staged rollback file."""

    def __init__(self, target: Any) -> None:
        self._target = target
        self.digest = hashlib.sha256()
        self.bytes_written = 0

    def write(self, data: bytes | bytearray | memoryview) -> int:
        self.digest.update(data)
        written = int(self._target.write(data))
        self.bytes_written += written
        return written


def _validate_entry_name(name: str) -> None:
    if not name or name in (".", "..") or Path(name).name != name or "/" in name or "\\" in name:
        raise ValueError(f"invalid entry name: {name!r}")


class PinnedDirectory:
    """An opened, identity-verified directory handle that rejects symlink/junction swaps."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self._fd: int | None = None
        self._win_handle: int | None = None
        self._kernel32: Any | None = None
        self._posix_id: tuple[int, int] | None = None
        self._win_id: tuple[int, int, int] | None = None
        self._win_final: str | None = None
        self._hardlinks_unsupported = False
        self._last_staged_hardlink_ctime_ns: int | None = None
        self._last_staged_rollback_metadata: FileMetadata | None = None
        self._last_staged_rollback_is_hardlink = False
        self._last_readback_metadata: FileMetadata | None = None

        if is_link(folder):
            raise ValueError(f"The backup folder cannot be a link: {folder}")

        if _supports_posix_dir_fd():
            flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
            flags |= getattr(os, "O_CLOEXEC", 0)
            try:
                fd = os.open(folder, flags)
            except OSError as error:
                if error.errno == errno.ELOOP or (error.errno == errno.ENOTDIR and is_link(folder)):
                    raise ValueError(f"The backup folder cannot be a link: {folder}") from error
                raise
            try:
                info = os.fstat(fd)
                if not stat.S_ISDIR(info.st_mode):
                    raise NotADirectoryError(errno.ENOTDIR, f"{folder} is not a directory")
                if is_link(folder):
                    raise ValueError(f"The backup folder cannot be a link: {folder}")
                self._fd = fd
                self._posix_id = (info.st_dev, info.st_ino)
            except BaseException:
                os.close(fd)
                raise
        elif sys.platform == "win32":
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            try:
                handle, identity, final_path = _windows_open_dir_handle(kernel32, folder)
            except OSError as error:
                if error.errno == errno.ELOOP:
                    raise ValueError(f"The backup folder cannot be a link: {folder}") from error
                raise
            self._kernel32 = kernel32
            self._win_handle = handle
            self._win_id = identity
            self._win_final = final_path
        else:
            info = os.lstat(folder)
            if stat.S_ISLNK(info.st_mode):
                raise ValueError(f"The backup folder cannot be a link: {folder}")
            if not stat.S_ISDIR(info.st_mode):
                raise NotADirectoryError(errno.ENOTDIR, f"{folder} is not a directory")
            self._posix_id = (info.st_dev, info.st_ino)

    def close(self) -> None:
        if self._fd is not None:
            fd, self._fd = self._fd, None
            os.close(fd)
        if self._win_handle is not None and self._kernel32 is not None:
            handle, self._win_handle = self._win_handle, None
            _windows_close_handle(self._kernel32, handle)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def verify(self) -> None:
        """Confirm `self.folder` has not been replaced by a link or a different directory."""
        if is_link(self.folder):
            raise ValueError(f"The backup folder cannot be a link: {self.folder}")
        if self._win_handle is not None and self._kernel32 is not None:
            try:
                probe, identity, final_path = _windows_open_dir_handle(self._kernel32, self.folder)
            except OSError as error:
                if error.errno == errno.ELOOP:
                    raise ValueError(f"The backup folder cannot be a link: {self.folder}") from error
                raise
            _windows_close_handle(self._kernel32, probe)
            if identity != self._win_id or (
                self._win_final is not None and _norm_win_dir(final_path) != _norm_win_dir(self._win_final)
            ):
                raise ValueError(f"The backup folder changed while writing: {self.folder}")
            return
        info = os.lstat(self.folder)
        if stat.S_ISLNK(info.st_mode):
            raise ValueError(f"The backup folder cannot be a link: {self.folder}")
        if not stat.S_ISDIR(info.st_mode):
            raise NotADirectoryError(errno.ENOTDIR, f"{self.folder} is not a directory")
        if self._posix_id is not None and (info.st_dev, info.st_ino) != self._posix_id:
            raise ValueError(f"The backup folder changed while writing: {self.folder}")

    def listdir(self) -> list[str]:
        """List entry names from the pinned directory."""
        self.verify()
        if self._fd is not None:
            flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0)
            fresh = os.open(".", flags, dir_fd=self._fd)
            try:
                return os.listdir(fresh)
            finally:
                os.close(fresh)
        return [entry.name for entry in self.folder.iterdir()]

    def lstat(self, name: str) -> os.stat_result:
        """Stat an entry inside the pinned directory without following symlinks."""
        _validate_entry_name(name)
        self.verify()
        if self._fd is not None:
            return os.stat(name, dir_fd=self._fd, follow_symlinks=False)
        return os.lstat(self.folder / name)

    @property
    def keeps_open_across_replace(self) -> bool:
        """Whether a file opened inside this directory can stay open across `replace`."""
        return self._fd is not None

    @property
    def supports_transactional_publish(self) -> bool:
        """Whether this platform provides pinned-directory guarantees required for transactional publication."""
        return self._fd is not None or (self._win_handle is not None and self._kernel32 is not None)

    @property
    def last_readback_metadata(self) -> FileMetadata | None:
        """Source `FileMetadata` captured for the active bound readback snapshot, if any."""
        return self._last_readback_metadata

    def open_new_file(self, name: str) -> tuple[int, FileIdentity]:
        """Create and open a brand-new private regular file inside the pinned directory."""
        _validate_entry_name(name)
        self.verify()
        if self._fd is not None:
            flags = os.O_RDWR | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
            fd = os.open(name, flags, 0o600, dir_fd=self._fd)
            try:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode):
                    raise OSError(f"{self.folder / name} is not a regular file")
                if info.st_ino == 0:
                    raise OSError(f"{self.folder / name} has no verifiable file identity")
                fchmod = getattr(os, "fchmod", None)
                if callable(fchmod):
                    try:
                        fchmod(fd, 0o600)
                    except OSError as error:
                        logging.getLogger(__name__).warning("%s", error)
                return fd, FileIdentity(posix=(info.st_dev, info.st_ino))
            except BaseException:
                os.close(fd)
                self.unlink(name, missing_ok=True, verify=False)
                raise
        if self._win_handle is not None and self._kernel32 is not None:
            fd, win_identity = _open_regular_file_windows_with_identity(
                self.folder, name, create_new=True, kernel32=self._kernel32
            )
            try:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode):
                    raise OSError(f"{self.folder / name} is not a regular file")
                if win_identity[1] == 0 and win_identity[2] == 0:
                    raise OSError(f"{self.folder / name} has no verifiable file identity")
                try_to_restrict(self.folder / name)
                return fd, FileIdentity(windows=win_identity)
            except BaseException:
                os.close(fd)
                self.unlink(name, missing_ok=True, verify=False)
                raise
        target = self.folder / name
        flags = os.O_RDWR | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        fd = os.open(target, flags, 0o600)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise OSError(f"{target} is not a regular file")
            if info.st_ino == 0:
                raise OSError(f"{target} has no verifiable file identity")
            self.verify()
            try_to_restrict(target)
            return fd, FileIdentity(posix=(info.st_dev, info.st_ino))
        except BaseException:
            os.close(fd)
            self.unlink(name, missing_ok=True, verify=False)
            raise

    @contextmanager
    def bound_readback(self, fd: int, name: str, expected: FileIdentity) -> Iterator[Path]:
        """Yield a readback path bound to the already-opened `fd` without pathname re-resolution.

        SQLCipher resolves `/proc/self/fd/<fd>` back to its ordinary pathname via `readlink`/`realpath`,
        which would allow pathname substitution between resolution and `open()`. On POSIX `dir_fd`,
        copy the bytes directly from `fd` into a private local temporary file so `check_copy()` reads
        exclusively from the pinned open file descriptor.
        """
        self.verify_file(name, expected)
        prev_metadata = self._last_readback_metadata
        self._last_readback_metadata = None
        try:
            if self._fd is not None and expected.posix is not None:
                pre_stat = os.fstat(fd)
                if not stat.S_ISREG(pre_stat.st_mode) or (pre_stat.st_dev, pre_stat.st_ino) != expected.posix:
                    raise FileIdentityMismatchError(f"{self.folder / name} changed while writing")
                try:
                    tmpdir_cm = tempfile.TemporaryDirectory(prefix="napos-readback-")
                    tmpdir = tmpdir_cm.__enter__()
                except OSError as error:
                    if error.errno == errno.ENOSPC:
                        raise LocalReadbackSpaceError(
                            errno.ENOSPC,
                            f"no room in local temporary storage to verify {self.folder / name}",
                        ) from error
                    raise
                try:
                    snapshot = Path(tmpdir) / name
                    try:
                        out_fd = os.open(
                            snapshot,
                            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_CLOEXEC", 0),
                            0o600,
                        )
                        try:
                            out_file = os.fdopen(out_fd, "wb")
                        except BaseException:
                            os.close(out_fd)
                            raise
                        bytes_copied = 0
                        pread = getattr(os, "pread", None)
                        with out_file:
                            if callable(pread):
                                offset = 0
                                while True:
                                    chunk = pread(fd, 1024 * 1024, offset)
                                    if not chunk:
                                        break
                                    out_file.write(chunk)
                                    bytes_copied += len(chunk)
                                    offset += len(chunk)
                            else:
                                os.lseek(fd, 0, os.SEEK_SET)
                                while True:
                                    chunk = os.read(fd, 1024 * 1024)
                                    if not chunk:
                                        break
                                    out_file.write(chunk)
                                    bytes_copied += len(chunk)
                            out_file.flush()
                    except OSError as error:
                        if error.errno == errno.ENOSPC:
                            raise LocalReadbackSpaceError(
                                errno.ENOSPC,
                                f"no room in local temporary storage to verify {self.folder / name}",
                            ) from error
                        raise
                    post_stat = os.fstat(fd)
                    if (
                        not stat.S_ISREG(post_stat.st_mode)
                        or (post_stat.st_dev, post_stat.st_ino) != expected.posix
                        or (post_stat.st_size, post_stat.st_mtime_ns, post_stat.st_ctime_ns)
                        != (pre_stat.st_size, pre_stat.st_mtime_ns, pre_stat.st_ctime_ns)
                        or bytes_copied != post_stat.st_size
                    ):
                        raise OSError(f"{self.folder / name} changed during readback")
                    self._last_readback_metadata = FileMetadata(
                        size=post_stat.st_size,
                        mtime_ns=post_stat.st_mtime_ns,
                        ctime_ns=post_stat.st_ctime_ns,
                    )
                    yield snapshot
                finally:
                    tmpdir_cm.__exit__(None, None, None)
                return
            yield self.folder / name
        finally:
            self._last_readback_metadata = prev_metadata

    def verify_fd_digest(
        self,
        fd: int,
        name: str,
        expected: FileIdentity,
        *,
        expected_digest: bytes,
        expected_size: int,
    ) -> FileMetadata:
        """Read back `fd` directly in streaming chunks and verify its SHA-256 digest without temp disk copies."""
        self.verify_file(name, expected)
        if self._fd is None or expected.posix is None:
            raise OSError(f"cannot verify descriptor digest for {self.folder / name} without a pinned POSIX directory")
        pre_stat = os.fstat(fd)
        if not stat.S_ISREG(pre_stat.st_mode) or (pre_stat.st_dev, pre_stat.st_ino) != expected.posix:
            raise FileIdentityMismatchError(f"{self.folder / name} changed while writing")
        digest = hashlib.sha256()
        bytes_read = 0
        pread = getattr(os, "pread", None)
        if callable(pread):
            offset = 0
            while True:
                chunk = pread(fd, 1024 * 1024, offset)
                if not chunk:
                    break
                digest.update(chunk)
                bytes_read += len(chunk)
                offset += len(chunk)
        else:
            os.lseek(fd, 0, os.SEEK_SET)
            while True:
                chunk = os.read(fd, 1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
                bytes_read += len(chunk)
        post_stat = os.fstat(fd)
        if (
            not stat.S_ISREG(post_stat.st_mode)
            or (post_stat.st_dev, post_stat.st_ino) != expected.posix
            or (post_stat.st_size, post_stat.st_mtime_ns, post_stat.st_ctime_ns)
            != (pre_stat.st_size, pre_stat.st_mtime_ns, pre_stat.st_ctime_ns)
            or bytes_read != post_stat.st_size
        ):
            raise OSError(f"{self.folder / name} changed during readback")
        if bytes_read != expected_size or digest.digest() != expected_digest:
            raise RuntimeError("the backup does not read back")
        return FileMetadata(
            size=post_stat.st_size,
            mtime_ns=post_stat.st_mtime_ns,
            ctime_ns=post_stat.st_ctime_ns,
        )

    def verify_file(self, name: str, expected: FileIdentity) -> None:
        """Confirm `name` in the pinned directory is still the exact regular file `expected`, failing closed."""
        _validate_entry_name(name)
        self.verify()
        if self._win_handle is not None and self._kernel32 is not None:
            if expected.windows is None or (expected.windows[1] == 0 and expected.windows[2] == 0):
                raise OSError(f"{self.folder / name} has no verifiable file identity")
            identity = _windows_probe_regular_file(self._kernel32, self.folder, name, self._win_final)
            if (identity[1] == 0 and identity[2] == 0) or identity != expected.windows:
                raise FileIdentityMismatchError(f"{self.folder / name} changed while writing")
            return
        if expected.posix is None or expected.posix[1] == 0:
            raise OSError(f"{self.folder / name} has no verifiable file identity")
        entry = self.lstat(name)
        if not stat.S_ISREG(entry.st_mode):
            raise FileIdentityMismatchError(f"{self.folder / name} is not a regular file")
        if entry.st_ino == 0 or (entry.st_dev, entry.st_ino) != expected.posix:
            raise FileIdentityMismatchError(f"{self.folder / name} changed while writing")

    def _probe_existing_regular_file(self, name: str) -> FileIdentity | None:
        """Return `FileIdentity` for existing regular file `name`, `None` if absent, or raise if link/non-regular."""
        _validate_entry_name(name)
        self.verify()
        if self._win_handle is not None and self._kernel32 is not None:
            try:
                identity = _windows_probe_regular_file(self._kernel32, self.folder, name, self._win_final)
            except FileNotFoundError:
                return None
            if identity[1] == 0 and identity[2] == 0:
                raise OSError(f"{self.folder / name} has no verifiable file identity")
            return FileIdentity(windows=identity)
        if self._fd is not None:
            try:
                entry = os.stat(name, dir_fd=self._fd, follow_symlinks=False)
            except FileNotFoundError:
                return None
            if not stat.S_ISREG(entry.st_mode):
                raise OSError(f"{self.folder / name} is not a regular file")
            if entry.st_ino == 0:
                raise OSError(f"{self.folder / name} has no verifiable file identity")
            return FileIdentity(posix=(entry.st_dev, entry.st_ino))
        raise OSError(f"cannot verify {self.folder / name} without a pinned directory handle")

    def _try_hardlink(self, src_name: str, dst_name: str) -> bool:
        """Create a hard link `dst_name` -> `src_name` in the pinned directory, returning False if unsupported."""
        if self._hardlinks_unsupported:
            return False
        try:
            if self._fd is not None and os.link in os.supports_dir_fd:
                os.link(src_name, dst_name, src_dir_fd=self._fd, dst_dir_fd=self._fd, follow_symlinks=False)
                return True
            if self._win_handle is not None and self._kernel32 is not None:
                self.verify()
                os.link(self.folder / src_name, self.folder / dst_name)
                return True
            return False
        except OSError as error:
            if (
                error.errno in _HARDLINK_UNSUPPORTED_ERRNOS
                or getattr(error, "winerror", None) in _HARDLINK_UNSUPPORTED_WINERRORS
            ):
                self._hardlinks_unsupported = True
                return False
            raise

    @contextmanager
    def verified_readback(self, name: str) -> Iterator[tuple[Path, FileIdentity]]:
        """Open/probe existing regular file `name` without following links and yield `(readback_path, identity)`."""
        _validate_entry_name(name)
        self.verify()
        if self._fd is not None:
            flags = (
                os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NONBLOCK", 0)
            )
            fd = os.open(name, flags, dir_fd=self._fd)
            try:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode):
                    raise OSError(f"{self.folder / name} is not a regular file")
                if info.st_ino == 0:
                    raise OSError(f"{self.folder / name} has no verifiable file identity")
                file_id = FileIdentity(posix=(info.st_dev, info.st_ino))
                with self.bound_readback(fd, name, file_id) as snapshot:
                    yield snapshot, file_id
            finally:
                os.close(fd)
            return
        if self._win_handle is not None and self._kernel32 is not None:
            file_handle, win_id = _windows_open_readonly_regular_file(
                self._kernel32, self.folder, name, self._win_final
            )
            try:
                yield self.folder / name, FileIdentity(windows=win_id)
            finally:
                _windows_close_handle(self._kernel32, file_handle)
            return
        probed_id = self._probe_existing_regular_file(name)
        if probed_id is None:
            raise FileNotFoundError(errno.ENOENT, f"{self.folder / name} does not exist")
        yield self.folder / name, probed_id

    def rollback_extra_bytes(self, dst_name: str) -> int:
        """Return extra bytes needed to stage a rollback copy of `dst_name` when hard links are unavailable."""
        _validate_entry_name(dst_name)
        self.verify()
        try:
            entry = self.lstat(dst_name)
        except FileNotFoundError:
            return 0
        if not stat.S_ISREG(entry.st_mode) or entry.st_size <= 0:
            return 0
        if self._hardlinks_unsupported:
            return entry.st_size
        probe_name = f"{dst_name}.partial-{secrets.token_hex(4)}"
        linked = False
        try:
            linked = self._try_hardlink(dst_name, probe_name)
        except OSError:
            return 0
        finally:
            if linked:
                self.unlink(probe_name, missing_ok=True, verify=False)
        return 0 if linked else entry.st_size

    def _destination_intact(
        self,
        dst_name: str,
        expected_id: FileIdentity | None,
        expected_metadata: FileMetadata | None,
        *,
        check_ctime: bool = True,
    ) -> bool:
        """Return True only when `dst_name` is confirmed intact with `expected_id` and `expected_metadata`."""
        if expected_id is None:
            return False
        try:
            self._verify_file_metadata(dst_name, expected_id, expected_metadata, check_ctime=check_ctime)
        except (OSError, ValueError):
            return False
        return True

    def _promote_exclusive(self, src_name: str, dst_name: str) -> None:
        """Atomically rename `src_name` to `dst_name` inside the pinned directory without overwriting an existing entry."""
        _validate_entry_name(src_name)
        _validate_entry_name(dst_name)
        self.verify()
        if self._fd is not None:
            renameat2 = _linux_renameat2()
            if renameat2 is not None:
                rc = int(renameat2(self._fd, os.fsencode(src_name), self._fd, os.fsencode(dst_name), _RENAME_NOREPLACE))
                if rc == 0:
                    return
                err = ctypes.get_errno()
                if err == errno.EEXIST:
                    raise FileExistsError(err, os.strerror(err), str(self.folder / dst_name))
                if err not in (
                    errno.ENOSYS,
                    errno.EINVAL,
                    errno.ENOTSUP,
                    getattr(errno, "EOPNOTSUPP", errno.ENOTSUP),
                ):
                    raise OSError(err, os.strerror(err), str(self.folder / dst_name))
            # Atomic POSIX fallback when renameat2(RENAME_NOREPLACE) is unavailable:
            # linkat fails atomically with EEXIST if dst_name already exists.
            if self._try_hardlink(src_name, dst_name):
                self.unlink(src_name, missing_ok=True, verify=False)
                return
            raise OSError(
                errno.ENOTSUP,
                f"atomic no-replace promotion is not supported in {self.folder}",
            )
        if os.name == "nt":
            # On Windows, os.rename uses MoveFileW without MOVEFILE_REPLACE_EXISTING and fails with FileExistsError.
            os.rename(self.folder / src_name, self.folder / dst_name)
            return
        raise OSError(
            errno.ENOTSUP,
            f"atomic no-replace promotion is not supported in {self.folder}",
        )

    def _replace_verified_corrupt_target(
        self,
        src_name: str,
        dst_name: str,
        expected_dst_id: FileIdentity,
        expected_dst_metadata: FileMetadata | None,
        expected_src_id: FileIdentity,
    ) -> None:
        """Replace `dst_name` with `src_name` only if `dst_name` still matches `expected_dst_id` (and optional metadata).

        On Linux, uses atomic `renameat2(..., RENAME_EXCHANGE)` so a competing publication arriving
        before the swap is never unlinked and is swapped back to `dst_name`.
        On Windows, opens `dst_name` without write/delete sharing, verifies its identity and optional
        metadata on the open handle, marks that exact handle for deletion via `FileDispositionInfo`,
        and promotes `src_name` with atomic no-replace (`_promote_exclusive`).
        Fails closed with `ENOTSUP` when no atomic verified replacement primitive is available.
        """
        _validate_entry_name(src_name)
        _validate_entry_name(dst_name)
        self.verify()
        if self._fd is not None:
            renameat2 = _linux_renameat2()
            if renameat2 is None:
                raise OSError(
                    errno.ENOTSUP,
                    f"atomic verified replacement is not supported in {self.folder}",
                )
            rc = int(renameat2(self._fd, os.fsencode(src_name), self._fd, os.fsencode(dst_name), _RENAME_EXCHANGE))
            if rc != 0:
                err = ctypes.get_errno()
                if err in (
                    errno.ENOSYS,
                    errno.EINVAL,
                    errno.ENOTSUP,
                    getattr(errno, "EOPNOTSUPP", errno.ENOTSUP),
                ):
                    raise OSError(
                        errno.ENOTSUP,
                        f"atomic verified replacement is not supported in {self.folder}",
                    )
                raise OSError(err, os.strerror(err), str(self.folder / dst_name))
            # `dst_name` now holds `src_name` (the rollback) and `src_name` holds whatever was at `dst_name`.
            try:
                self._verify_file_metadata(src_name, expected_dst_id, expected_dst_metadata, check_ctime=False)
            except (OSError, ValueError) as mismatch_error:
                # A competing publication replaced `dst_name` right before the exchange; swap it back if
                # `dst_name` still holds our rollback so the competing publication is never lost.
                try:
                    self.verify_file(dst_name, expected_src_id)
                except (OSError, ValueError):
                    logging.getLogger(__name__).warning(
                        "competing destination displaced into %s could not be swapped back because %s changed again; preserving both",
                        self.folder / src_name,
                        self.folder / dst_name,
                    )
                else:
                    revert_rc = int(
                        renameat2(self._fd, os.fsencode(src_name), self._fd, os.fsencode(dst_name), _RENAME_EXCHANGE)
                    )
                    if revert_rc == 0:
                        with suppress(OSError):
                            self.sync()
                    else:
                        logging.getLogger(__name__).warning(
                            "could not swap competing destination back from %s to %s (errno %s); preserving both",
                            self.folder / src_name,
                            self.folder / dst_name,
                            ctypes.get_errno(),
                        )
                raise FileExistsError(
                    errno.EEXIST,
                    f"{self.folder / dst_name} changed concurrently before rollback restore",
                ) from mismatch_error
            try:
                self.unlink_verified(
                    src_name,
                    expected_dst_id,
                    expected_metadata=expected_dst_metadata,
                    check_ctime=False,
                    missing_ok=True,
                )
            except (OSError, ValueError) as cleanup_error:
                logging.getLogger(__name__).warning(
                    "could not remove displaced corrupt target %s after rollback exchange: %s",
                    self.folder / src_name,
                    cleanup_error,
                )
            return

        if self._win_handle is not None and self._kernel32 is not None:
            if expected_dst_id.windows is None or (expected_dst_id.windows[1] == 0 and expected_dst_id.windows[2] == 0):
                raise OSError(f"{self.folder / dst_name} has no verifiable file identity")
            dst_path = self.folder / dst_name
            handle = _windows_create_file(
                self._kernel32,
                dst_path,
                _DELETE | _FILE_READ_ATTRIBUTES,
                _FILE_SHARE_READ,
                _OPEN_EXISTING,
                _FILE_FLAG_OPEN_REPARSE_POINT,
            )
            try:
                get_type = self._kernel32.GetFileType
                get_type.argtypes = (wintypes.HANDLE,)
                get_type.restype = wintypes.DWORD
                if int(get_type(handle)) != _FILE_TYPE_DISK:
                    raise FileExistsError(errno.EEXIST, f"{dst_path} changed concurrently before rollback restore")
                attrs, identity, size, mtime_ns = _windows_handle_details(self._kernel32, handle)
                if (
                    (attrs & _FILE_ATTRIBUTE_REPARSE_POINT)
                    or (attrs & _FILE_ATTRIBUTE_DIRECTORY)
                    or identity != expected_dst_id.windows
                    or (
                        expected_dst_metadata is not None
                        and (
                            size != expected_dst_metadata.size
                            or (mtime_ns is not None and (mtime_ns // 100) != (expected_dst_metadata.mtime_ns // 100))
                        )
                    )
                ):
                    raise FileExistsError(errno.EEXIST, f"{dst_path} changed concurrently before rollback restore")
                if self._win_final is not None:
                    file_final = _windows_final_path(self._kernel32, handle)
                    if _norm_win_dir(ntpath.dirname(file_final)) != _norm_win_dir(self._win_final):
                        raise FileExistsError(errno.EEXIST, f"{dst_path} changed concurrently before rollback restore")
                set_info = self._kernel32.SetFileInformationByHandle
                set_info.argtypes = (wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD)
                set_info.restype = wintypes.BOOL
                disp = _FILE_DISPOSITION_INFO_STRUCT(DeleteFile=1)
                if not set_info(handle, _FILE_DISPOSITION_INFO, ctypes.byref(disp), ctypes.sizeof(disp)):
                    raise _win_error(_last_win_error(), f"could not mark corrupt target {dst_path} for deletion")
            finally:
                _windows_close_handle(self._kernel32, handle)
            self._promote_exclusive(src_name, dst_name)
            return

        raise OSError(
            errno.ENOTSUP,
            f"atomic verified replacement is not supported in {self.folder}",
        )

    def _promote_staging_to_rollback(self, staging_name: str, dst_name: str) -> str:
        """Promote `staging_name` to a fresh unused `.rollback-*` name without overwriting existing rollbacks."""
        for _ in range(_MAX_ROLLBACK_NAME_ATTEMPTS):
            candidate = f"{dst_name}.rollback-{secrets.token_hex(4)}"
            try:
                self._promote_exclusive(staging_name, candidate)
            except FileExistsError:
                continue
            return candidate
        raise FileExistsError(errno.EEXIST, f"could not allocate unique rollback name for {self.folder / dst_name}")

    def _stage_rollback_copy(self, dst_name: str, dst_id: FileIdentity) -> tuple[str, FileIdentity]:
        """Preserve existing regular file `dst_name` into a sibling rollback entry before replacement."""
        self._last_staged_hardlink_ctime_ns = None
        self._last_staged_rollback_metadata = None
        self._last_staged_rollback_is_hardlink = False
        rollback_name: str | None = None
        linked = False
        for _ in range(_MAX_ROLLBACK_NAME_ATTEMPTS):
            candidate = f"{dst_name}.rollback-{secrets.token_hex(4)}"
            try:
                linked = self._try_hardlink(dst_name, candidate)
            except FileExistsError:
                continue
            if linked:
                rollback_name = candidate
            break
        else:
            raise FileExistsError(errno.EEXIST, f"could not allocate unique rollback name for {self.folder / dst_name}")

        if linked and rollback_name is not None:
            dst_check_metadata: FileMetadata | None = None
            dst_check_ctime = False
            try:
                self.verify_file(rollback_name, dst_id)
                post_link_info = self._verify_file_metadata(dst_name, dst_id, None, check_ctime=False)
                post_link_metadata = FileMetadata(
                    size=post_link_info.st_size,
                    mtime_ns=post_link_info.st_mtime_ns,
                    ctime_ns=post_link_info.st_ctime_ns,
                )
                dst_check_metadata = post_link_metadata
                dst_check_ctime = True
                self.sync()
                rb_info = self._verify_file_metadata(rollback_name, dst_id, post_link_metadata, check_ctime=True)
                self._verify_file_metadata(dst_name, dst_id, post_link_metadata, check_ctime=True)
                self._last_staged_hardlink_ctime_ns = post_link_info.st_ctime_ns
                self._last_staged_rollback_metadata = FileMetadata(
                    size=rb_info.st_size,
                    mtime_ns=rb_info.st_mtime_ns,
                    ctime_ns=rb_info.st_ctime_ns,
                )
                self._last_staged_rollback_is_hardlink = True
                return rollback_name, dst_id
            except BaseException:
                self._last_staged_hardlink_ctime_ns = None
                self._last_staged_rollback_metadata = None
                self._last_staged_rollback_is_hardlink = False
                if self._destination_intact(dst_name, dst_id, dst_check_metadata, check_ctime=dst_check_ctime):
                    with suppress(ValueError):
                        if self._cleanup_staged_rollback(rollback_name, dst_id):
                            with suppress(OSError):
                                self.sync()
                else:
                    logging.getLogger(__name__).warning(
                        "original destination %s is not confirmed intact during rollback staging; preserving %s",
                        self.folder / dst_name,
                        self.folder / rollback_name,
                    )
                raise

        if self._fd is not None and _linux_renameat2() is None:
            raise OSError(
                errno.ENOTSUP,
                f"atomic no-replace promotion is not supported in {self.folder}",
            )

        staging_name = f"{dst_name}.partial-{secrets.token_hex(4)}"
        rb_fd, rb_id = self.open_new_file(staging_name)
        promoted = False
        try:
            try:
                rb_file = os.fdopen(rb_fd, "r+b")
            except BaseException:
                os.close(rb_fd)
                raise
            src_times_ns: tuple[int, int] | None = None
            hashing_writer = _HashingWriter(rb_file)
            staged_metadata: FileMetadata | None = None
            promoted_metadata: FileMetadata | None = None
            with rb_file:
                if self._fd is not None:
                    flags = (
                        os.O_RDONLY
                        | getattr(os, "O_NOFOLLOW", 0)
                        | getattr(os, "O_CLOEXEC", 0)
                        | getattr(os, "O_NONBLOCK", 0)
                    )
                    src_fd = os.open(dst_name, flags, dir_fd=self._fd)
                    try:
                        src_info = os.fstat(src_fd)
                        if not stat.S_ISREG(src_info.st_mode) or (src_info.st_dev, src_info.st_ino) != dst_id.posix:
                            raise OSError(f"{self.folder / dst_name} changed while staging rollback")
                        src_times_ns = (src_info.st_atime_ns, src_info.st_mtime_ns)
                        src_file = os.fdopen(src_fd, "rb")
                    except BaseException:
                        os.close(src_fd)
                        raise
                    with src_file:
                        shutil.copyfileobj(src_file, hashing_writer)
                        src_post_info = os.fstat(src_file.fileno())
                        if (
                            not stat.S_ISREG(src_post_info.st_mode)
                            or (src_post_info.st_dev, src_post_info.st_ino) != dst_id.posix
                            or (src_post_info.st_size, src_post_info.st_mtime_ns, src_post_info.st_ctime_ns)
                            != (src_info.st_size, src_info.st_mtime_ns, src_info.st_ctime_ns)
                            or hashing_writer.bytes_written != src_post_info.st_size
                        ):
                            raise OSError(f"{self.folder / dst_name} changed while staging rollback")
                elif self._win_handle is not None and self._kernel32 is not None:
                    file_handle, win_id = _windows_open_readonly_regular_file(
                        self._kernel32, self.folder, dst_name, self._win_final
                    )
                    try:
                        if dst_id.windows is None or win_id != dst_id.windows:
                            raise FileIdentityMismatchError(f"{self.folder / dst_name} changed while staging rollback")
                        if _WINDOWS_OPEN_OSFHANDLE is not None:
                            src_fd = int(_WINDOWS_OPEN_OSFHANDLE(file_handle, os.O_RDONLY | getattr(os, "O_BINARY", 0)))
                            file_handle = -1
                            try:
                                src_info = os.fstat(src_fd)
                                if not stat.S_ISREG(src_info.st_mode):
                                    raise OSError(f"{self.folder / dst_name} changed while staging rollback")
                                src_times_ns = (src_info.st_atime_ns, src_info.st_mtime_ns)
                                src_file = os.fdopen(src_fd, "rb")
                            except BaseException:
                                os.close(src_fd)
                                raise
                            with src_file:
                                shutil.copyfileobj(src_file, hashing_writer)
                                src_post_info = os.fstat(src_file.fileno())
                                self.verify_file(dst_name, dst_id)
                                if (
                                    not stat.S_ISREG(src_post_info.st_mode)
                                    or (src_post_info.st_size, src_post_info.st_mtime_ns, src_post_info.st_ctime_ns)
                                    != (src_info.st_size, src_info.st_mtime_ns, src_info.st_ctime_ns)
                                    or hashing_writer.bytes_written != src_post_info.st_size
                                ):
                                    raise OSError(f"{self.folder / dst_name} changed while staging rollback")
                        else:
                            # Test-only fallback on non-Windows hosts with mocked kernel32:
                            # keep the verified read-only handle open (FILE_SHARE_READ only) across read.
                            src_info = self.lstat(dst_name)
                            if not stat.S_ISREG(src_info.st_mode):
                                raise OSError(f"{self.folder / dst_name} changed while staging rollback")
                            src_times_ns = (src_info.st_atime_ns, src_info.st_mtime_ns)
                            with (self.folder / dst_name).open("rb") as src_file:
                                shutil.copyfileobj(src_file, hashing_writer)
                            self.verify_file(dst_name, dst_id)
                            src_post_info = self.lstat(dst_name)
                            if (
                                not stat.S_ISREG(src_post_info.st_mode)
                                or (src_post_info.st_size, src_post_info.st_mtime_ns, src_post_info.st_ctime_ns)
                                != (src_info.st_size, src_info.st_mtime_ns, src_info.st_ctime_ns)
                                or hashing_writer.bytes_written != src_post_info.st_size
                            ):
                                raise OSError(f"{self.folder / dst_name} changed while staging rollback")
                    finally:
                        if file_handle != -1:
                            _windows_close_handle(self._kernel32, file_handle)
                else:
                    raise OSError(f"cannot stage rollback copy in {self.folder} without a pinned directory handle")
                src_bytes = hashing_writer.bytes_written
                src_digest = hashing_writer.digest.digest()
                rb_file.flush()
                if self._fd is not None and src_times_ns is not None:
                    with suppress(OSError, NotImplementedError):
                        os.utime(rb_file.fileno(), ns=src_times_ns)
                os.fsync(rb_file.fileno())
                pre_hash_info = os.fstat(rb_file.fileno()) if self.keeps_open_across_replace else None
                if pre_hash_info is not None and (
                    not stat.S_ISREG(pre_hash_info.st_mode)
                    or (pre_hash_info.st_dev, pre_hash_info.st_ino) != rb_id.posix
                ):
                    raise OSError(f"rollback copy {self.folder / staging_name} changed during readback")
                rb_file.seek(0)
                rb_hash = hashlib.sha256()
                rb_bytes = 0
                while chunk := rb_file.read(1024 * 1024):
                    rb_hash.update(chunk)
                    rb_bytes += len(chunk)
                if rb_bytes != src_bytes or rb_hash.digest() != src_digest:
                    raise OSError(f"rollback copy {self.folder / staging_name} did not match {self.folder / dst_name}")
                if self.keeps_open_across_replace:
                    fd_info = os.fstat(rb_file.fileno())
                    assert pre_hash_info is not None
                    if (
                        not stat.S_ISREG(fd_info.st_mode)
                        or (fd_info.st_dev, fd_info.st_ino) != rb_id.posix
                        or (fd_info.st_size, fd_info.st_mtime_ns, fd_info.st_ctime_ns)
                        != (pre_hash_info.st_size, pre_hash_info.st_mtime_ns, pre_hash_info.st_ctime_ns)
                        or rb_bytes != fd_info.st_size
                    ):
                        raise OSError(f"rollback copy {self.folder / staging_name} changed during readback")
                    staged_metadata = FileMetadata(
                        size=fd_info.st_size,
                        mtime_ns=fd_info.st_mtime_ns,
                        ctime_ns=fd_info.st_ctime_ns,
                    )
                    self._verify_file_metadata(staging_name, rb_id, staged_metadata, check_ctime=True)
                    rollback_name = self._promote_staging_to_rollback(staging_name, dst_name)
                    promoted = True
                    post_promote_info = self._verify_file_metadata(
                        rollback_name, rb_id, staged_metadata, check_ctime=False
                    )
                    promoted_metadata = FileMetadata(
                        size=post_promote_info.st_size,
                        mtime_ns=post_promote_info.st_mtime_ns,
                        ctime_ns=post_promote_info.st_ctime_ns,
                    )
            if not self.keeps_open_across_replace:
                if src_times_ns is not None:
                    with suppress(OSError, NotImplementedError):
                        os.utime(self.folder / staging_name, ns=src_times_ns)
                # Reopen read-only (FILE_SHARE_READ only on Windows) after closing the writer handle
                # so any post-close LastWriteTime finalization has settled and bytes are rehashed
                # against the original digest under the exact metadata baseline before promotion.
                with self.verified_readback(staging_name) as (readback_path, readback_id):
                    if readback_id != rb_id:
                        raise FileIdentityMismatchError(f"{self.folder / staging_name} changed while writing")
                    pre_promote_info = self._verify_file_metadata(staging_name, rb_id, None, check_ctime=False)
                    staged_metadata = FileMetadata(
                        size=pre_promote_info.st_size,
                        mtime_ns=pre_promote_info.st_mtime_ns,
                        ctime_ns=pre_promote_info.st_ctime_ns,
                    )
                    rehash = hashlib.sha256()
                    rehash_bytes = 0
                    with readback_path.open("rb") as verify_handle:
                        while chunk := verify_handle.read(1024 * 1024):
                            rehash.update(chunk)
                            rehash_bytes += len(chunk)
                    if rehash_bytes != src_bytes or rehash.digest() != src_digest:
                        raise OSError(
                            f"rollback copy {self.folder / staging_name} did not match {self.folder / dst_name}"
                        )
                    self._verify_file_metadata(staging_name, rb_id, staged_metadata, check_ctime=True)
                rollback_name = self._promote_staging_to_rollback(staging_name, dst_name)
                promoted = True
                try:
                    post_promote_info = self._verify_file_metadata(
                        rollback_name, rb_id, staged_metadata, check_ctime=False
                    )
                except FileIdentityMismatchError:
                    if self._win_handle is None or self._kernel32 is None or rb_id.windows is None:
                        raise
                    rb_id, post_promote_info = self._verify_windows_fat_promoted_rollback(
                        rollback_name,
                        rb_id,
                        staged_metadata,
                        src_digest,
                        src_bytes,
                    )
                promoted_metadata = FileMetadata(
                    size=post_promote_info.st_size,
                    mtime_ns=post_promote_info.st_mtime_ns,
                    ctime_ns=post_promote_info.st_ctime_ns,
                )
            assert rollback_name is not None
            assert promoted_metadata is not None
            self.sync()
            rb_info = self._verify_file_metadata(rollback_name, rb_id, promoted_metadata, check_ctime=True)
            self._last_staged_rollback_metadata = FileMetadata(
                size=rb_info.st_size,
                mtime_ns=rb_info.st_mtime_ns,
                ctime_ns=rb_info.st_ctime_ns,
            )
            self._last_staged_rollback_is_hardlink = False
            return rollback_name, rb_id
        except BaseException:
            self._last_staged_rollback_metadata = None
            self._last_staged_rollback_is_hardlink = False
            with suppress(ValueError):
                if not promoted:
                    self._cleanup_staged_rollback(staging_name, rb_id)
                elif rollback_name is not None and self._destination_intact(dst_name, dst_id, None, check_ctime=False):
                    if self._cleanup_staged_rollback(rollback_name, rb_id):
                        with suppress(OSError):
                            self.sync()
                elif rollback_name is not None:
                    logging.getLogger(__name__).warning(
                        "original destination %s is not confirmed intact during rollback staging; preserving %s",
                        self.folder / dst_name,
                        self.folder / rollback_name,
                    )
            raise

    def _verify_windows_fat_promoted_rollback(
        self,
        rollback_name: str,
        previous_id: FileIdentity,
        expected_metadata: FileMetadata,
        expected_digest: bytes,
        expected_size: int,
    ) -> tuple[FileIdentity, os.stat_result]:
        """Rebind a Windows FAT rollback whose synthesized file index changed on rename, verifying content."""
        assert self._kernel32 is not None and previous_id.windows is not None
        try:
            file_handle, new_win_id = _windows_open_readonly_regular_file(
                self._kernel32, self.folder, rollback_name, self._win_final
            )
        except OSError as error:
            raise FileIdentityMismatchError(f"{self.folder / rollback_name} changed while writing") from error
        try:
            if new_win_id[0] != previous_id.windows[0]:
                raise FileIdentityMismatchError(f"{self.folder / rollback_name} changed volume during promotion")
            info = self.lstat(rollback_name)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_size != expected_metadata.size
                or info.st_size != expected_size
                or info.st_mtime_ns != expected_metadata.mtime_ns
            ):
                raise FileIdentityMismatchError(f"{self.folder / rollback_name} changed during promotion")
            rb_hash = hashlib.sha256()
            rb_bytes = 0
            with (self.folder / rollback_name).open("rb") as handle:
                while chunk := handle.read(1024 * 1024):
                    rb_hash.update(chunk)
                    rb_bytes += len(chunk)
            if rb_bytes != expected_size or rb_hash.digest() != expected_digest:
                raise FileIdentityMismatchError(f"{self.folder / rollback_name} did not match original after promotion")
            return FileIdentity(windows=new_win_id), info
        finally:
            _windows_close_handle(self._kernel32, file_handle)

    def _unlink_owned_destination(
        self,
        dst_name: str,
        expected_id: FileIdentity | None,
        cause: BaseException,
        label: str,
    ) -> None:
        """Remove `dst_name` only if its identity still belongs to `expected_id`, preserving foreign entries."""
        log = logging.getLogger(__name__)
        if expected_id is None:
            log.warning(
                "%s %s (%s) has no established ownership identity; preserving destination",
                label,
                self.folder / dst_name,
                cause,
            )
            return
        try:
            removed = self.unlink_verified(dst_name, expected_id, missing_ok=True)
        except FileIdentityMismatchError as identity_error:
            log.warning(
                "%s %s (%s) no longer belongs to this publication (%s); preserving destination",
                label,
                self.folder / dst_name,
                cause,
                identity_error,
            )
            return
        except (OSError, ValueError) as cleanup_error:
            log.warning(
                "%s %s (%s) could not confirm ownership before removal (%s); preserving destination",
                label,
                self.folder / dst_name,
                cause,
                cleanup_error,
            )
            return
        if removed:
            try:
                self.sync()
            except (OSError, ValueError) as sync_error:
                log.warning(
                    "could not sync directory after removing damaged entry %s: %s",
                    self.folder / dst_name,
                    sync_error,
                )

    def _rollback_failed_publish(
        self,
        dst_name: str,
        rollback_name: str | None,
        rollback_id: FileIdentity | None,
        cause: BaseException,
        *,
        expected_id: FileIdentity | None = None,
        rollback_metadata: FileMetadata | None = None,
        rollback_is_hardlink: bool = False,
    ) -> None:
        """Undo a failed publication only while `dst_name` still belongs to the publication being rolled back."""
        log = logging.getLogger(__name__)
        dst_missing = False
        if expected_id is not None:
            try:
                self.verify_file(dst_name, expected_id)
            except FileNotFoundError:
                dst_missing = True
            except FileIdentityMismatchError as identity_error:
                log.warning(
                    "failed publication %s (%s) no longer belongs to this writer (%s); preserving destination%s",
                    self.folder / dst_name,
                    cause,
                    identity_error,
                    f" and rollback {self.folder / rollback_name}" if rollback_name is not None else "",
                )
                return
            except (OSError, ValueError) as ownership_error:
                log.warning(
                    "failed publication %s (%s) could not confirm ownership (%s); preserving destination%s",
                    self.folder / dst_name,
                    cause,
                    ownership_error,
                    f" and rollback {self.folder / rollback_name}" if rollback_name is not None else "",
                )
                return

        if rollback_name is not None and rollback_id is not None:
            try:
                # Replacing dst_name unlinked the original hard link, updating the shared inode's
                # st_ctime_ns on POSIX; independent copy-fallback rollbacks keep stable st_ctime_ns.
                self._verify_file_metadata(
                    rollback_name,
                    rollback_id,
                    rollback_metadata,
                    check_ctime=not rollback_is_hardlink,
                )
            except (OSError, ValueError) as verify_error:
                log.warning(
                    "rollback copy %s failed pre-replace verification (%s): %s; removing owned damaged destination %s if still owned",
                    self.folder / rollback_name,
                    cause,
                    verify_error,
                    self.folder / dst_name,
                )
                if not dst_missing:
                    self._unlink_owned_destination(dst_name, expected_id, cause, "failed publication")
                return
            replaced = False
            verified = False
            try:
                if dst_missing:
                    self._promote_exclusive(rollback_name, dst_name)
                else:
                    if expected_id is None:
                        log.warning(
                            "failed publication %s (%s) has no established ownership identity; preserving destination and rollback %s",
                            self.folder / dst_name,
                            cause,
                            self.folder / rollback_name,
                        )
                        return
                    self._replace_verified_corrupt_target(
                        rollback_name,
                        dst_name,
                        expected_id,
                        None,
                        rollback_id,
                    )
                replaced = True
                # Renaming rollback_name to dst_name updates st_ctime_ns on POSIX; size and mtime_ns stay stable.
                self._verify_file_metadata(
                    dst_name,
                    rollback_id,
                    rollback_metadata,
                    check_ctime=False,
                )
                verified = True
            except FileExistsError:
                log.warning(
                    "destination %s appeared concurrently before rollback restore; preserving destination and rollback %s",
                    self.folder / dst_name,
                    self.folder / rollback_name,
                )
                return
            except FileIdentityMismatchError as rollback_error:
                if replaced and not verified:
                    self._unlink_owned_destination(dst_name, rollback_id, rollback_error, "restored rollback")
                else:
                    log.warning(
                        "failed publication %s (%s) no longer belongs to this writer (%s); preserving destination and rollback %s",
                        self.folder / dst_name,
                        cause,
                        rollback_error,
                        self.folder / rollback_name,
                    )
                return
            except (OSError, ValueError) as rollback_error:
                if replaced and not verified:
                    log.warning(
                        "rollback of %s had inconclusive post-replace verification (%s): %s; preserving restored entry",
                        self.folder / dst_name,
                        cause,
                        rollback_error,
                    )
                else:
                    log.warning(
                        "could not roll back failed publication of %s (%s): %s",
                        self.folder / dst_name,
                        cause,
                        rollback_error,
                    )
                return
            try:
                self.sync()
            except OSError as sync_error:
                log.warning(
                    "restored rollback %s could not be synced to disk: %s",
                    self.folder / dst_name,
                    sync_error,
                )
            return
        if not dst_missing:
            self._unlink_owned_destination(dst_name, expected_id, cause, "failed publication")

    def _cleanup_staged_rollback(
        self,
        name: str,
        expected: FileIdentity | None,
        *,
        expected_metadata: FileMetadata | None = None,
        check_ctime: bool = True,
    ) -> bool:
        """Unlink staged rollback `name` only if `expected` identity (and optional metadata) still match."""
        log = logging.getLogger(__name__)
        if expected is None:
            log.warning("staged rollback %s has no established identity; preserving it", self.folder / name)
            return False
        try:
            return self.unlink_verified(
                name,
                expected,
                expected_metadata=expected_metadata,
                check_ctime=check_ctime,
                missing_ok=True,
            )
        except OSError as error:
            log.warning("staged rollback %s could not be removed (%s); preserving it", self.folder / name, error)
            return False

    def _verify_file_metadata(
        self,
        name: str,
        expected: FileIdentity,
        expected_metadata: FileMetadata | None,
        *,
        check_ctime: bool,
    ) -> os.stat_result:
        """Verify `name` matches `expected` identity and optional stable `expected_metadata`."""
        self.verify_file(name, expected)
        info = self.lstat(name)
        if not stat.S_ISREG(info.st_mode):
            raise FileIdentityMismatchError(f"{self.folder / name} is not a regular file")
        if self._fd is not None and expected.posix is not None and (info.st_dev, info.st_ino) != expected.posix:
            raise FileIdentityMismatchError(f"{self.folder / name} changed while writing")
        if expected_metadata is not None:
            if info.st_size != expected_metadata.size or info.st_mtime_ns != expected_metadata.mtime_ns:
                raise FileIdentityMismatchError(f"{self.folder / name} changed while writing")
            if (
                check_ctime
                and expected_metadata.ctime_ns is not None
                and info.st_ctime_ns != expected_metadata.ctime_ns
            ):
                raise FileIdentityMismatchError(f"{self.folder / name} changed while writing")
        return info

    def publish_verified(
        self,
        src_name: str,
        dst_name: str,
        expected: FileIdentity,
        *,
        expected_metadata: FileMetadata | None = None,
    ) -> None:
        """Transactionally publish `src_name` (verified as `expected`) to `dst_name`.

        Takes ownership of `src_name` and unlinks it if publication fails before `replace`.
        Fails closed before publication if the platform lacks pinned-directory guarantees.
        If `dst_name` already exists as a regular file, preserves a rollback entry before
        replacing; if post-replace verification fails, restores the previous good file (or
        removes any unverified entry when no previous file existed) before raising.
        Syncs the verified replacement directory entry, revalidates the destination after
        sync (preserving the staged rollback on uncertainty or change), then removes the
        staged rollback (using identity-checked cleanup) and syncs cleanup.
        """
        _validate_entry_name(src_name)
        _validate_entry_name(dst_name)
        if not self.supports_transactional_publish:
            self.unlink(src_name, missing_ok=True, verify=False)
            raise OSError(f"cannot publish backup transactionally in {self.folder}")

        replaced = False
        prev_id: FileIdentity | None = None
        prev_metadata: FileMetadata | None = None
        rollback_name: str | None = None
        rollback_id: FileIdentity | None = None
        rollback_metadata: FileMetadata | None = None
        rollback_is_hardlink = False
        try:
            self._verify_file_metadata(src_name, expected, expected_metadata, check_ctime=True)
            prev_id = self._probe_existing_regular_file(dst_name)
            if prev_id is not None:
                prev_info = self._verify_file_metadata(dst_name, prev_id, None, check_ctime=False)
                prev_metadata = FileMetadata(
                    size=prev_info.st_size,
                    mtime_ns=prev_info.st_mtime_ns,
                    ctime_ns=prev_info.st_ctime_ns,
                )
                rollback_name, rollback_id = self._stage_rollback_copy(dst_name, prev_id)
                rollback_metadata = self._last_staged_rollback_metadata
                rollback_is_hardlink = self._last_staged_rollback_is_hardlink
                if self._last_staged_hardlink_ctime_ns is not None:
                    prev_metadata = FileMetadata(
                        size=prev_metadata.size,
                        mtime_ns=prev_metadata.mtime_ns,
                        ctime_ns=self._last_staged_hardlink_ctime_ns,
                    )
            self._verify_file_metadata(src_name, expected, expected_metadata, check_ctime=True)
            if prev_id is not None:
                self._verify_file_metadata(dst_name, prev_id, prev_metadata, check_ctime=True)
                self.replace(src_name, dst_name)
            else:
                self._promote_exclusive(src_name, dst_name)
            replaced = True
            try:
                published_info = self._verify_file_metadata(dst_name, expected, expected_metadata, check_ctime=False)
            except (FileIdentityMismatchError, FileNotFoundError) as verify_error:
                self._rollback_failed_publish(
                    dst_name,
                    rollback_name,
                    rollback_id,
                    verify_error,
                    expected_id=expected,
                    rollback_metadata=rollback_metadata,
                    rollback_is_hardlink=rollback_is_hardlink,
                )
                raise
            except (OSError, ValueError) as verify_error:
                if rollback_name is not None:
                    logging.getLogger(__name__).warning(
                        "published destination %s could not be verified after replace (%s); preserving destination and rollback %s",
                        self.folder / dst_name,
                        verify_error,
                        self.folder / rollback_name,
                    )
                else:
                    logging.getLogger(__name__).warning(
                        "published destination %s could not be verified after replace (%s); preserving destination",
                        self.folder / dst_name,
                        verify_error,
                    )
                raise
            published_metadata = FileMetadata(
                size=published_info.st_size,
                mtime_ns=published_info.st_mtime_ns,
                ctime_ns=published_info.st_ctime_ns,
            )
            # Sync the verified replacement directory entry while retaining any rollback entry
            # so a sync failure never leaves the directory without a recovery copy.
            self.sync()
            try:
                self._verify_file_metadata(dst_name, expected, published_metadata, check_ctime=True)
            except FileIdentityMismatchError as post_sync_error:
                self._rollback_failed_publish(
                    dst_name,
                    rollback_name,
                    rollback_id,
                    post_sync_error,
                    expected_id=expected,
                    rollback_metadata=rollback_metadata,
                    rollback_is_hardlink=rollback_is_hardlink,
                )
                raise
            except (OSError, ValueError) as post_sync_error:
                if rollback_name is not None:
                    logging.getLogger(__name__).warning(
                        "verified destination %s could not be reconfirmed after directory sync (%s); preserving rollback %s",
                        self.folder / dst_name,
                        post_sync_error,
                        self.folder / rollback_name,
                    )
                else:
                    logging.getLogger(__name__).warning(
                        "verified destination %s could not be reconfirmed after directory sync (%s)",
                        self.folder / dst_name,
                        post_sync_error,
                    )
                raise
            if rollback_name is not None and self._cleanup_staged_rollback(
                rollback_name,
                rollback_id,
                expected_metadata=rollback_metadata,
                check_ctime=not rollback_is_hardlink,
            ):
                self.sync()
        finally:
            if not replaced:
                self.unlink(src_name, missing_ok=True, verify=False)
                if rollback_name is not None:
                    if self._destination_intact(dst_name, prev_id, prev_metadata, check_ctime=True):
                        with suppress(ValueError):
                            if self._cleanup_staged_rollback(
                                rollback_name,
                                rollback_id,
                                expected_metadata=rollback_metadata,
                                check_ctime=True,
                            ):
                                with suppress(OSError):
                                    self.sync()
                    else:
                        logging.getLogger(__name__).warning(
                            "original destination %s is no longer confirmed intact before replacement; preserving staged rollback %s",
                            self.folder / dst_name,
                            self.folder / rollback_name,
                        )

    def replace(self, src_name: str, dst_name: str) -> None:
        """Atomically rename `src_name` over `dst_name` within the pinned directory."""
        _validate_entry_name(src_name)
        _validate_entry_name(dst_name)
        self.verify()
        if self._fd is not None:
            os.replace(src_name, dst_name, src_dir_fd=self._fd, dst_dir_fd=self._fd)
            return
        (self.folder / src_name).replace(self.folder / dst_name)

    def unlink_verified(
        self,
        name: str,
        expected: FileIdentity,
        *,
        expected_metadata: FileMetadata | None = None,
        check_ctime: bool = True,
        missing_ok: bool = False,
    ) -> bool:
        """Unlink `name` only while it still matches `expected` (and optional metadata) in the pinned directory.

        On Windows, opens `name` with `DELETE | FILE_READ_ATTRIBUTES` and `FILE_SHARE_READ` only,
        verifies identity and optional metadata on the open handle, and marks that exact handle for
        deletion via `SetFileInformationByHandle(FileDispositionInfo)` so a concurrent replacement
        cannot be deleted by name.
        On Linux (`dir_fd` + `renameat2`), atomically quarantines `name` to a provenance-preserving
        sibling (`{base}.napos-rm-<8hex>`) via `renameat2(..., RENAME_NOREPLACE)`, re-verifies the
        quarantined entry before unlinking, and restores it to `name` via `_promote_exclusive` if a
        replacement occurred between check and quarantine. Interrupted quarantines retain their
        origin name so later `recover_rollbacks()` runs can safely reconcile them.
        """
        _validate_entry_name(name)
        self.verify()
        if self._win_handle is not None and self._kernel32 is not None:
            if expected.windows is None or (expected.windows[1] == 0 and expected.windows[2] == 0):
                raise OSError(f"{self.folder / name} has no verifiable file identity")
            dst_path = self.folder / name
            try:
                handle = _windows_create_file(
                    self._kernel32,
                    dst_path,
                    _DELETE | _FILE_READ_ATTRIBUTES,
                    _FILE_SHARE_READ,
                    _OPEN_EXISTING,
                    _FILE_FLAG_OPEN_REPARSE_POINT,
                )
            except FileNotFoundError:
                if missing_ok:
                    return False
                raise
            try:
                get_type = self._kernel32.GetFileType
                get_type.argtypes = (wintypes.HANDLE,)
                get_type.restype = wintypes.DWORD
                if int(get_type(handle)) != _FILE_TYPE_DISK:
                    raise FileIdentityMismatchError(f"{dst_path} is not a regular file")
                attrs, identity, size, mtime_ns = _windows_handle_details(self._kernel32, handle)
                if attrs & _FILE_ATTRIBUTE_REPARSE_POINT:
                    raise OSError(errno.ELOOP, f"{dst_path} is a link")
                if attrs & _FILE_ATTRIBUTE_DIRECTORY:
                    raise FileIdentityMismatchError(f"{dst_path} is not a regular file")
                if (identity[1] == 0 and identity[2] == 0) or identity != expected.windows:
                    raise FileIdentityMismatchError(f"{dst_path} changed while writing")
                if self._win_final is not None:
                    file_final = _windows_final_path(self._kernel32, handle)
                    if _norm_win_dir(ntpath.dirname(file_final)) != _norm_win_dir(self._win_final):
                        raise FileIdentityMismatchError(f"{dst_path} changed while writing")
                if expected_metadata is not None:
                    if size != expected_metadata.size or (
                        mtime_ns is not None and (mtime_ns // 100) != (expected_metadata.mtime_ns // 100)
                    ):
                        raise FileIdentityMismatchError(f"{dst_path} changed while writing")
                    if check_ctime and expected_metadata.ctime_ns is not None:
                        info = self.lstat(name)
                        if info.st_ctime_ns != expected_metadata.ctime_ns:
                            raise FileIdentityMismatchError(f"{dst_path} changed while writing")
                set_info = self._kernel32.SetFileInformationByHandle
                set_info.argtypes = (wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD)
                set_info.restype = wintypes.BOOL
                disp = _FILE_DISPOSITION_INFO_STRUCT(DeleteFile=1)
                if not set_info(handle, _FILE_DISPOSITION_INFO, ctypes.byref(disp), ctypes.sizeof(disp)):
                    raise _win_error(_last_win_error(), f"could not mark {dst_path} for deletion")
                return True
            finally:
                _windows_close_handle(self._kernel32, handle)

        try:
            if expected_metadata is not None:
                self._verify_file_metadata(name, expected, expected_metadata, check_ctime=check_ctime)
            else:
                self.verify_file(name, expected)
        except FileNotFoundError:
            if missing_ok:
                return False
            raise

        if self._fd is not None:
            renameat2 = _linux_renameat2()
            if renameat2 is None:
                raise OSError(
                    errno.ENOTSUP,
                    f"verified unlink is not supported in {self.folder}",
                )
            quarantine: str | None = None
            for _ in range(_MAX_ROLLBACK_NAME_ATTEMPTS):
                candidate = _quarantine_name(name)
                rc = int(
                    renameat2(
                        self._fd,
                        os.fsencode(name),
                        self._fd,
                        os.fsencode(candidate),
                        _RENAME_NOREPLACE,
                    )
                )
                if rc == 0:
                    quarantine = candidate
                    break
                err = ctypes.get_errno()
                if err == errno.EEXIST:
                    continue
                if err == errno.ENOENT:
                    if missing_ok:
                        return False
                    raise FileNotFoundError(err, os.strerror(err), str(self.folder / name))
                if err in (
                    errno.ENOSYS,
                    errno.EINVAL,
                    errno.ENOTSUP,
                    getattr(errno, "EOPNOTSUPP", errno.ENOTSUP),
                ):
                    raise OSError(
                        errno.ENOTSUP,
                        f"verified unlink is not supported in {self.folder}",
                    )
                raise OSError(err, os.strerror(err), str(self.folder / name))
            else:
                raise FileExistsError(
                    errno.EEXIST, f"could not allocate unique quarantine name for {self.folder / name}"
                )
            assert quarantine is not None
            try:
                if expected_metadata is not None:
                    self._verify_file_metadata(quarantine, expected, expected_metadata, check_ctime=False)
                else:
                    self.verify_file(quarantine, expected)
            except (OSError, ValueError) as mismatch_error:
                try:
                    self._promote_exclusive(quarantine, name)
                except (OSError, ValueError) as restore_error:
                    logging.getLogger(__name__).warning(
                        "entry displaced into %s during verified unlink did not match expected identity and could not be restored to %s (%s); preserving %s",
                        self.folder / quarantine,
                        self.folder / name,
                        restore_error,
                        self.folder / quarantine,
                    )
                if isinstance(mismatch_error, FileIdentityMismatchError):
                    raise
                raise FileIdentityMismatchError(f"{self.folder / name} changed before unlink") from mismatch_error
            self.unlink(quarantine, missing_ok=True)
            return True

        raise OSError(
            errno.ENOTSUP,
            f"verified unlink is not supported in {self.folder}",
        )

    def unlink(self, name: str, *, missing_ok: bool = False, verify: bool = True) -> None:
        """Remove `name` inside the pinned directory without following links."""
        _validate_entry_name(name)
        if verify:
            self.verify()
        if self._fd is not None:
            try:
                os.unlink(name, dir_fd=self._fd)
            except FileNotFoundError:
                if not missing_ok:
                    raise
            return
        if not verify:
            # Without a POSIX dir_fd, never unlink by path if the folder was swapped.
            try:
                self.verify()
            except (OSError, ValueError):
                return
        (self.folder / name).unlink(missing_ok=missing_ok)

    def sync(self) -> None:
        """Flush the pinned directory to disk on POSIX."""
        if self._fd is not None:
            try:
                os.fsync(self._fd)
            except OSError as error:
                if error.errno not in (errno.EINVAL, errno.ENOTSUP):
                    raise


_active_pinned: contextvars.ContextVar[PinnedDirectory | None] = contextvars.ContextVar(
    "napos_active_pinned_dir", default=None
)


def active_pinned_directory(folder: Path) -> PinnedDirectory | None:
    """Return the active PinnedDirectory if it matches `folder`."""
    pinned = _active_pinned.get()
    if pinned is not None and pinned.folder == folder:
        return pinned
    return None


@contextmanager
def pin_directory(folder: Path) -> Iterator[PinnedDirectory]:
    """Open and pin `folder` for the current context, reusing an active pin for the same folder."""
    existing = active_pinned_directory(folder)
    if existing is not None:
        existing.verify()
        yield existing
        return
    with PinnedDirectory(folder) as pinned:
        token = _active_pinned.set(pinned)
        try:
            yield pinned
        finally:
            _active_pinned.reset(token)
