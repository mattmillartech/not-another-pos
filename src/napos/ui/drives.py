"""Cross-platform removable drive discovery using only the Python standard library."""

from __future__ import annotations

import ctypes
import os
import re
import sys
from collections.abc import Iterable
from ctypes import wintypes
from pathlib import Path, PureWindowsPath
from struct import Struct

DRIVE_REMOVABLE = 2  # Win32 GetDriveTypeW return values
DRIVE_FIXED = 3
FILE_SHARE_READ_WRITE = 0x0003  # Win32 FILE_SHARE_READ | FILE_SHARE_WRITE
OPEN_EXISTING = 3  # Win32 CreateFileW disposition for a volume
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
IOCTL_STORAGE_QUERY_PROPERTY = 0x002D1400  # winioctl.h
STORAGE_DEVICE_QUERY = bytes(12)  # aligned STORAGE_PROPERTY_QUERY, DeviceProperty and PropertyStandardQuery are zero
DEVICE_BUS_TYPE = Struct("<28xI")  # BusType follows the first 28 bytes of STORAGE_DEVICE_DESCRIPTOR
BUS_TYPE_USB = 7  # winioctl.h STORAGE_BUS_TYPE
MAX_STORAGE_DESCRIPTOR_BYTES = 4096  # fixed buffer for one local volume query, including optional properties
WINDOWS_MAX_PATH = 260  # Win32 MAX_PATH, enough for the system Windows directory

_MOUNTINFO = Path("/proc/self/mountinfo")
_MEDIA_ROOTS = (Path("/media"), Path("/run/media"))
_MNT_ROOTS = (Path("/mnt"),)


def _windows_usb_volume(kernel: ctypes.CDLL, drive: str) -> bool:
    open_volume = kernel.CreateFileW
    open_volume.argtypes = (
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    )
    open_volume.restype = wintypes.HANDLE
    query = kernel.DeviceIoControl
    query.argtypes = (
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.c_void_p,
    )
    close = kernel.CloseHandle
    close.argtypes = (wintypes.HANDLE,)
    handle = open_volume(f"\\\\.\\{drive}", 0, FILE_SHARE_READ_WRITE, None, OPEN_EXISTING, 0, None)
    if handle is None or handle == INVALID_HANDLE_VALUE:
        return False
    try:
        descriptor = ctypes.create_string_buffer(MAX_STORAGE_DESCRIPTOR_BYTES)
        returned = wintypes.DWORD()
        ok = query(
            handle,
            IOCTL_STORAGE_QUERY_PROPERTY,
            STORAGE_DEVICE_QUERY,
            len(STORAGE_DEVICE_QUERY),
            descriptor,
            len(descriptor),
            ctypes.byref(returned),
            None,
        )
        if not ok or returned.value < DEVICE_BUS_TYPE.size:
            return False
        return bool(DEVICE_BUS_TYPE.unpack_from(descriptor.raw)[0] == BUS_TYPE_USB)
    finally:
        close(handle)


def windows_removable_roots(kernel: ctypes.CDLL, drives: Iterable[str]) -> Iterable[Path]:
    directory = ctypes.create_unicode_buffer(WINDOWS_MAX_PATH)
    written = kernel.GetSystemWindowsDirectoryW(directory, len(directory))
    if not 0 < written < len(directory):
        return
    system_drive = PureWindowsPath(directory.value).drive.casefold()
    if not system_drive:
        return
    for root in drives:  # os.listdrives lists at most the Windows drive letters
        drive = PureWindowsPath(root).drive
        if not drive or drive.casefold() == system_drive:
            continue
        drive_type = kernel.GetDriveTypeW(root)
        if drive_type == DRIVE_REMOVABLE or (drive_type == DRIVE_FIXED and _windows_usb_volume(kernel, drive)):
            yield Path(root)


def removable_roots() -> Iterable[Path]:
    if sys.platform == "win32":
        from ctypes import windll

        yield from windows_removable_roots(windll.kernel32, os.listdrives())
        return

    mounted: list[Path] = []  # fixed disks under /mnt, held back so that they do not take a stick's button
    # Linux desktop automounters use /media or /run/media. Consult the mount list
    # rather than walking those directories or probing every device.
    try:
        with _MOUNTINFO.open(encoding="utf-8", errors="surrogateescape") as mounts:
            for line in mounts:
                if " - " not in line:
                    continue
                mount_info, filesystem = line.split(" - ", 1)
                fs_parts = filesystem.split()
                mount_parts = mount_info.split()
                if len(fs_parts) < 2 or len(mount_parts) < 5 or not fs_parts[1].startswith("/dev/"):
                    continue
                mount = mount_parts[4]
                target = Path(re.sub(r"\\([0-7]{3})", lambda match: chr(int(match[1], 8)), mount))
                automounted = any(target != base and target.is_relative_to(base) for base in _MEDIA_ROOTS)
                if automounted:
                    yield target
                elif target.parent in _MNT_ROOTS:
                    mounted.append(target)
    except OSError:
        return
    yield from mounted
