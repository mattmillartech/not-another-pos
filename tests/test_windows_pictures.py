"""Exercise Windows picture discovery against fake volume calls."""

import ctypes
import struct
from ctypes import wintypes
from pathlib import Path
from unittest.mock import MagicMock, call

from napos.ui.pictures import _windows_removable_roots


def test_windows_picture_roots_include_usb_fixed_drives_but_skip_the_system_volume() -> None:
    kernel = MagicMock()

    def windows_directory(buffer, size):
        buffer.value = r"D:\Windows"
        return len(buffer.value)

    kernel.GetSystemWindowsDirectoryW.side_effect = windows_directory
    drives = ("d:\\", "E:\\", "F:\\", "G:\\", "H:\\", "I:\\", "J:\\", "Z:\\")
    kernel.GetDriveTypeW.side_effect = dict(zip(drives, (3, 2, 3, 3, 3, 3, 3, 4), strict=True)).__getitem__
    usb_handle = 0x100000001  # exercise a handle wider than a C int
    kernel.CreateFileW.side_effect = (usb_handle, 2, 3, 4, ctypes.c_void_p(-1).value)

    def query(handle, code, request, request_size, response, response_size, returned, overlapped):
        assert code == 0x002D1400 and request == bytes(12) and request_size == 12
        if handle == 4:
            return False
        struct.pack_into("<I", response, 28, 11 if handle == 2 else 7)  # SATA or USB
        ctypes.cast(returned, ctypes.POINTER(wintypes.DWORD)).contents.value = 28 if handle == 3 else 32
        return True

    kernel.DeviceIoControl.side_effect = query
    assert list(_windows_removable_roots(kernel, drives)) == [Path("E:\\"), Path("F:\\")]
    assert kernel.GetDriveTypeW.call_args_list == [call(drive) for drive in drives[1:]]
    assert [args[0] for args, _ in kernel.CreateFileW.call_args_list] == [
        r"\\.\F:",
        r"\\.\G:",
        r"\\.\H:",
        r"\\.\I:",
        r"\\.\J:",
    ]
    assert kernel.CreateFileW.restype is wintypes.HANDLE
    assert kernel.CloseHandle.call_args_list == [call(usb_handle), call(2), call(3), call(4)]


def test_windows_picture_search_skips_volumes_if_system_drive_is_unknown() -> None:
    kernel = MagicMock()
    kernel.GetSystemWindowsDirectoryW.return_value = 0
    assert list(_windows_removable_roots(kernel, ("E:\\",))) == []
    kernel.GetDriveTypeW.assert_not_called()
