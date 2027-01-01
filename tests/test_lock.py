"""Unit tests for FolderLock symlink, TOCTOU barrier, and non-regular file guards."""

from __future__ import annotations

import ctypes
import errno
import os
import stat
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from napos.data import lock as lock_module
from napos.data import permissions
from napos.data.lock import LOCK, FolderLock, TillInUse


def _assert_fd_closed(fd: int) -> None:
    with pytest.raises(OSError) as bad_fd:
        os.fstat(fd)
    assert bad_fd.value.errno == errno.EBADF


@pytest.mark.skipif(os.name == "nt", reason="links need extra rights on Windows")
def test_folder_lock_rejects_symlinks_without_leaking_descriptors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "target.txt"
    target.write_text("original", encoding="utf-8")
    lock_path = tmp_path / LOCK
    lock_path.symlink_to(target)

    opened: list[int] = []
    closed: list[int] = []
    real_open = os.open
    real_close = os.close

    def spy_open(path: Any, flags: int, mode: int = 0o777, *, dir_fd: int | None = None) -> int:
        fd = real_open(path, flags, mode, dir_fd=dir_fd)
        opened.append(fd)
        return fd

    def spy_close(fd: int) -> None:
        closed.append(fd)
        real_close(fd)

    monkeypatch.setattr(os, "open", spy_open)
    monkeypatch.setattr(os, "close", spy_close)

    with pytest.raises(OSError, match="link") as failed:
        FolderLock(tmp_path)
    assert failed.value.errno == errno.ELOOP
    assert all(fd in closed for fd in opened)
    assert target.read_text(encoding="utf-8") == "original"

    # Dangling symlink must also be rejected without creating its target.
    opened.clear()
    closed.clear()
    missing = tmp_path / "missing-target"
    lock_path.unlink()
    lock_path.symlink_to(missing)
    with pytest.raises(OSError, match="link") as failed:
        FolderLock(tmp_path)
    assert failed.value.errno == errno.ELOOP
    assert all(fd in closed for fd in opened)
    assert not missing.exists()

    # Symlinked parent folder must also be rejected without touching the target directory.
    opened.clear()
    closed.clear()
    outside = tmp_path / "outside"
    outside.mkdir()
    linked_folder = tmp_path / "linked-till"
    linked_folder.symlink_to(outside, target_is_directory=True)
    with pytest.raises(OSError, match="link") as failed:
        FolderLock(linked_folder)
    assert failed.value.errno == errno.ELOOP
    assert opened == []
    assert not (outside / LOCK).exists()


def test_folder_lock_rejects_link_when_o_nofollow_is_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock_path = tmp_path / LOCK
    monkeypatch.delattr(os, "O_NOFOLLOW", raising=False)
    monkeypatch.setattr(lock_module, "is_link", lambda path: path == lock_path)

    def unexpected_open(*arguments: Any, **options: Any) -> int:
        raise AssertionError("os.open should not be called for a linked lock path")

    monkeypatch.setattr(os, "open", unexpected_open)

    with pytest.raises(OSError, match="link"):
        FolderLock(tmp_path)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="FIFOs require POSIX")
def test_folder_lock_rejects_fifo_without_leaking_descriptor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lock_path = tmp_path / LOCK
    os.mkfifo(lock_path)

    opened: list[int] = []
    closed: list[int] = []
    real_open = os.open
    real_close = os.close

    def spy_open(path: Any, flags: int, mode: int = 0o777, *, dir_fd: int | None = None) -> int:
        fd = real_open(path, flags, mode, dir_fd=dir_fd)
        if dir_fd is not None or Path(path) == lock_path:
            opened.append(fd)
        return fd

    def spy_close(fd: int) -> None:
        closed.append(fd)
        real_close(fd)

    monkeypatch.setattr(os, "open", spy_open)
    monkeypatch.setattr(os, "close", spy_close)

    with pytest.raises(OSError, match="not a regular file"):
        FolderLock(tmp_path)

    assert len(opened) == 1
    assert opened[0] in closed
    _assert_fd_closed(opened[0])


def test_folder_lock_rejects_non_regular_mode_and_closes_descriptor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock_path = tmp_path / LOCK
    opened: list[int] = []
    closed: list[int] = []
    real_open = os.open
    real_win_open = lock_module.open_regular_file_windows
    real_close = os.close
    real_isreg = stat.S_ISREG

    def spy_open(path: Any, flags: int, mode: int = 0o777, *, dir_fd: int | None = None) -> int:
        fd = real_open(path, flags, mode, dir_fd=dir_fd)
        if dir_fd is not None or Path(path) == lock_path:
            opened.append(fd)
        return fd

    def spy_win_open(folder: Path, name: str, **kwargs: Any) -> int:
        fd = real_win_open(folder, name, **kwargs)
        opened.append(fd)
        return fd

    def spy_close(fd: int) -> None:
        closed.append(fd)
        real_close(fd)

    monkeypatch.setattr(os, "open", spy_open)
    monkeypatch.setattr(lock_module, "open_regular_file_windows", spy_win_open)
    monkeypatch.setattr(os, "close", spy_close)
    monkeypatch.setattr(stat, "S_ISREG", lambda mode: False if opened else real_isreg(mode))

    with pytest.raises(OSError, match="not a regular file"):
        FolderLock(tmp_path)

    assert len(opened) == 1
    assert opened[0] in closed


@pytest.mark.skipif(os.name == "nt", reason="POSIX dir_fd barrier tests require POSIX")
def test_folder_lock_barrier_swap_lock_file_to_symlink(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / "till"
    folder.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")

    opened: list[int] = []
    closed: list[int] = []
    real_open = os.open
    real_close = os.close
    swapped = False

    def barrier_open(path: Any, flags: int, mode: int = 0o777, *, dir_fd: int | None = None) -> int:
        nonlocal swapped
        if dir_fd is not None and not swapped:
            swapped = True
            (folder / LOCK).symlink_to(outside)
        fd = real_open(path, flags, mode, dir_fd=dir_fd)
        opened.append(fd)
        return fd

    def spy_close(fd: int) -> None:
        closed.append(fd)
        real_close(fd)

    monkeypatch.setattr(os, "open", barrier_open)
    monkeypatch.setattr(os, "close", spy_close)

    with pytest.raises(OSError, match="link") as failed:
        FolderLock(folder)
    assert failed.value.errno == errno.ELOOP
    assert swapped
    assert outside.read_text(encoding="utf-8") == "secret"
    assert all(fd in closed for fd in opened)


@pytest.mark.skipif(os.name == "nt", reason="POSIX dir_fd barrier tests require POSIX")
def test_folder_lock_barrier_swap_folder_to_symlink(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / "till"
    folder.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_lock = outside / LOCK
    outside_lock.write_text("keep", encoding="utf-8")

    opened: list[int] = []
    closed: list[int] = []
    real_open = os.open
    real_close = os.close
    swapped = False

    def barrier_open(path: Any, flags: int, mode: int = 0o777, *, dir_fd: int | None = None) -> int:
        nonlocal swapped
        if dir_fd is not None and not swapped:
            swapped = True
            folder.rename(tmp_path / "till-moved")
            folder.symlink_to(outside, target_is_directory=True)
        fd = real_open(path, flags, mode, dir_fd=dir_fd)
        opened.append(fd)
        return fd

    def spy_close(fd: int) -> None:
        closed.append(fd)
        real_close(fd)

    monkeypatch.setattr(os, "open", barrier_open)
    monkeypatch.setattr(os, "close", spy_close)

    with pytest.raises(OSError, match="changed while opening"):
        FolderLock(folder)
    assert swapped
    assert outside_lock.read_text(encoding="utf-8") == "keep"
    assert all(fd in closed for fd in opened)


@pytest.mark.skipif(os.name == "nt", reason="POSIX dir_fd barrier tests require POSIX")
def test_folder_lock_barrier_swap_lock_file_after_open(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / "till"
    folder.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")

    file_fds: list[int] = []
    closed: list[int] = []
    real_open = os.open
    real_close = os.close

    def barrier_open(path: Any, flags: int, mode: int = 0o777, *, dir_fd: int | None = None) -> int:
        fd = real_open(path, flags, mode, dir_fd=dir_fd)
        if dir_fd is not None:
            file_fds.append(fd)
            (folder / LOCK).unlink()
            (folder / LOCK).symlink_to(outside)
        return fd

    def spy_close(fd: int) -> None:
        closed.append(fd)
        real_close(fd)

    monkeypatch.setattr(os, "open", barrier_open)
    monkeypatch.setattr(os, "close", spy_close)

    with pytest.raises(OSError, match="changed while opening"):
        FolderLock(folder)
    assert len(file_fds) == 1
    assert file_fds[0] in closed
    _assert_fd_closed(file_fds[0])
    assert outside.read_text(encoding="utf-8") == "secret"


@pytest.mark.skipif(os.name == "nt", reason="symlink creation requires extra rights on Windows")
def test_folder_lock_fallback_barrier_swap_to_symlink(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / "till"
    folder.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    lock_path = folder / LOCK

    monkeypatch.delattr(os, "O_NOFOLLOW", raising=False)

    opened: list[int] = []
    closed: list[int] = []
    locked: list[int] = []
    real_open = os.open
    real_close = os.close

    def barrier_open(path: Any, flags: int, mode: int = 0o777) -> int:
        if Path(path) == lock_path and not lock_path.is_symlink():
            lock_path.symlink_to(outside)
        fd = real_open(path, flags, mode)
        opened.append(fd)
        return fd

    def spy_close(fd: int) -> None:
        closed.append(fd)
        real_close(fd)

    monkeypatch.setattr(os, "open", barrier_open)
    monkeypatch.setattr(os, "close", spy_close)
    monkeypatch.setattr(lock_module, "_lock", lambda fd: locked.append(fd))

    with pytest.raises(OSError, match="link"):
        FolderLock(folder)
    assert len(opened) == 1
    assert opened[0] in closed
    _assert_fd_closed(opened[0])
    assert locked == []
    assert outside.read_text(encoding="utf-8") == "secret"


class _FakeKernel32:
    def __init__(
        self,
        *,
        dir_attrs: int = permissions._FILE_ATTRIBUTE_DIRECTORY,
        file_attrs: int = permissions._FILE_ATTRIBUTE_NORMAL,
        file_type: int = permissions._FILE_TYPE_DISK,
        dir_final: str = r"\\?\C:\shop\till",
        file_final: str = r"\\?\C:\shop\till\till.lock",
    ) -> None:
        self.closed: list[int] = []
        self.accesses: list[int] = []
        self.shares: list[int] = []
        next_handle = 100

        def create_file(path: str, access: int, share: int, sec: Any, disp: int, flags: int, tmpl: Any) -> int:
            nonlocal next_handle
            assert flags & permissions._FILE_FLAG_OPEN_REPARSE_POINT
            self.accesses.append(access)
            self.shares.append(share)
            next_handle += 1
            return next_handle

        def get_file_type(handle: int) -> int:
            return file_type

        def get_file_info(handle: int, info_ptr: Any) -> int:
            info = ctypes.cast(info_ptr, ctypes.POINTER(permissions._BY_HANDLE_FILE_INFORMATION)).contents
            info.dwFileAttributes = dir_attrs if handle == 101 else file_attrs
            info.dwVolumeSerialNumber = 1
            info.nFileIndexHigh = 0
            info.nFileIndexLow = handle
            return 1

        def get_final_path(handle: int, buf: Any, size: int, flags: int) -> int:
            text = dir_final if handle == 101 else file_final
            buf.value = text
            return len(text)

        def close_handle(handle: int) -> int:
            self.closed.append(handle)
            return 1

        self.CreateFileW = create_file
        self.GetFileType = get_file_type
        self.GetFileInformationByHandle = get_file_info
        self.GetFinalPathNameByHandleW = get_final_path
        self.CloseHandle = close_handle


def test_open_regular_file_windows_rejects_reparse_points_non_disk_and_folder_swap(tmp_path: Path) -> None:
    folder = tmp_path / "till"

    # Folder is a reparse point (junction/symlink)
    k_dir_link = _FakeKernel32(
        dir_attrs=permissions._FILE_ATTRIBUTE_DIRECTORY | permissions._FILE_ATTRIBUTE_REPARSE_POINT
    )
    with pytest.raises(OSError, match="link") as failed:
        permissions.open_regular_file_windows(folder, LOCK, kernel32=k_dir_link, open_osfhandle=lambda h, f: 99)
    assert failed.value.errno == errno.ELOOP
    assert k_dir_link.closed == [101]

    # Lock file is a reparse point
    k_file_link = _FakeKernel32(file_attrs=permissions._FILE_ATTRIBUTE_REPARSE_POINT)
    with pytest.raises(OSError, match="link") as failed:
        permissions.open_regular_file_windows(folder, LOCK, kernel32=k_file_link, open_osfhandle=lambda h, f: 99)
    assert failed.value.errno == errno.ELOOP
    assert set(k_file_link.closed) == {101, 102}

    # Lock file is not a disk file (e.g. pipe or char device)
    k_pipe = _FakeKernel32(file_type=3)
    with pytest.raises(OSError, match="not a regular file"):
        permissions.open_regular_file_windows(folder, LOCK, kernel32=k_pipe, open_osfhandle=lambda h, f: 99)
    assert set(k_pipe.closed) == {101, 102}

    # Folder swapped between dir open and file open -> final path parent mismatch
    k_swap = _FakeKernel32(file_final=r"\\?\C:\outside\till.lock")
    with pytest.raises(OSError, match="changed while opening"):
        permissions.open_regular_file_windows(folder, LOCK, kernel32=k_swap, open_osfhandle=lambda h, f: 99)
    assert set(k_swap.closed) == {101, 102}

    # Happy path: converts file handle and closes dir handle
    k_ok = _FakeKernel32()
    fd = permissions.open_regular_file_windows(folder, LOCK, kernel32=k_ok, open_osfhandle=lambda h, f: h + 1000)
    assert fd == 1102
    assert k_ok.closed == [101]
    # Directory handle must request FILE_LIST_DIRECTORY (non-zero access) so omitting FILE_SHARE_DELETE
    # participates in Windows share-mode enforcement and blocks directory moves/renames.
    assert k_ok.accesses[0] == (permissions._FILE_LIST_DIRECTORY | permissions._FILE_READ_ATTRIBUTES)
    assert k_ok.shares[0] == (permissions._FILE_SHARE_READ | permissions._FILE_SHARE_WRITE)
    # Lock files allow shared read/write (without delete) so competing processes can arbitrate.
    assert k_ok.shares[1] == (permissions._FILE_SHARE_READ | permissions._FILE_SHARE_WRITE)

    # Exclusive new partial files disallow concurrent writers and deletes while open.
    k_new = _FakeKernel32(file_final=r"\\?\C:\shop\till\backup.db.partial-12345678")
    fd_new, identity = permissions._open_regular_file_windows_with_identity(
        folder,
        "backup.db.partial-12345678",
        create_new=True,
        kernel32=k_new,
        open_osfhandle=lambda h, f: h + 1000,
    )
    assert fd_new == 1102
    assert identity == (1, 0, 102)
    assert k_new.closed == [101]
    assert k_new.shares[1] == permissions._FILE_SHARE_READ


def test_windows_probe_and_verify_file_identity_invariants(tmp_path: Path) -> None:
    folder = tmp_path / "usb"
    folder.mkdir()

    def _make_win_pinned(kernel32: _FakeKernel32) -> permissions.PinnedDirectory:
        pinned = object.__new__(permissions.PinnedDirectory)
        pinned.folder = folder
        pinned._fd = None
        pinned._win_handle = 101
        pinned._kernel32 = kernel32
        pinned._posix_id = None
        pinned._win_id = (1, 0, 101)
        pinned._win_final = r"\\?\C:\shop\till"
        return pinned

    # Matching file index succeeds and closes both dir verify probe (101) and file probe (102).
    k_match = _FakeKernel32(file_final=r"\\?\C:\shop\till\backup.db")
    _make_win_pinned(k_match).verify_file("backup.db", permissions.FileIdentity(windows=(1, 0, 102)))
    assert k_match.accesses[0] == (permissions._FILE_LIST_DIRECTORY | permissions._FILE_READ_ATTRIBUTES)
    assert k_match.shares[0] == (permissions._FILE_SHARE_READ | permissions._FILE_SHARE_WRITE)
    assert set(k_match.closed) == {101, 102}

    # Mismatched file index fails closed and closes handles.
    k_mismatch = _FakeKernel32(file_final=r"\\?\C:\shop\till\backup.db")
    with pytest.raises(OSError, match="changed while writing"):
        _make_win_pinned(k_mismatch).verify_file("backup.db", permissions.FileIdentity(windows=(1, 0, 999)))
    assert set(k_mismatch.closed) == {101, 102}

    # Reparse point at destination fails closed with ELOOP.
    k_reparse = _FakeKernel32(
        file_attrs=permissions._FILE_ATTRIBUTE_REPARSE_POINT,
        file_final=r"\\?\C:\shop\till\backup.db",
    )
    with pytest.raises(OSError, match="link") as failed:
        _make_win_pinned(k_reparse).verify_file("backup.db", permissions.FileIdentity(windows=(1, 0, 102)))
    assert failed.value.errno == errno.ELOOP
    assert set(k_reparse.closed) == {101, 102}

    # Parent final-path mismatch fails closed.
    k_parent = _FakeKernel32(file_final=r"\\?\C:\outside\backup.db")
    with pytest.raises(OSError, match="changed while writing"):
        _make_win_pinned(k_parent).verify_file("backup.db", permissions.FileIdentity(windows=(1, 0, 102)))
    assert set(k_parent.closed) == {101, 102}

    # Zero file index fails closed without probing.
    k_zero = _FakeKernel32(file_final=r"\\?\C:\shop\till\backup.db")
    with pytest.raises(OSError, match="no verifiable file identity"):
        _make_win_pinned(k_zero).verify_file("backup.db", permissions.FileIdentity(windows=(1, 0, 0)))
    assert k_zero.closed == [101]

    # verified_readback on Windows opens with FILE_SHARE_READ only and closes handle on exit.
    k_readback = _FakeKernel32(file_final=r"\\?\C:\shop\till\backup.db")
    with _make_win_pinned(k_readback).verified_readback("backup.db") as (path, file_id):
        assert path == folder / "backup.db"
        assert file_id == permissions.FileIdentity(windows=(1, 0, 102))
        assert k_readback.shares[1] == permissions._FILE_SHARE_READ
        assert 102 not in k_readback.closed
    assert set(k_readback.closed) == {101, 102}

    # unlink_verified refuses to unlink when identity mismatches.
    target = folder / "backup.db"
    target.write_bytes(b"keep")
    k_unlink_mismatch = _FakeKernel32(file_final=r"\\?\C:\shop\till\backup.db")
    with pytest.raises(OSError, match="changed while writing"):
        _make_win_pinned(k_unlink_mismatch).unlink_verified("backup.db", permissions.FileIdentity(windows=(1, 0, 999)))
    assert target.exists()
    assert set(k_unlink_mismatch.closed) == {101, 102}


def test_open_regular_file_windows_ignores_partial_msvcrt_stub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "msvcrt", SimpleNamespace(get_osfhandle=lambda _fd: 42))

    lock = FolderLock(tmp_path)
    lock.release()

    if sys.platform == "win32":
        assert permissions._WINDOWS_OPEN_OSFHANDLE is not None
    monkeypatch.setattr(permissions, "_WINDOWS_OPEN_OSFHANDLE", lambda handle, flags: handle + 1000)
    k_ok = _FakeKernel32()
    fd = permissions.open_regular_file_windows(tmp_path, LOCK, kernel32=k_ok)
    assert fd == 1102
    assert k_ok.closed == [101]


def test_folder_lock_preserves_till_in_use_and_release_behavior(tmp_path: Path) -> None:
    first = FolderLock(tmp_path)
    try:
        with pytest.raises(TillInUse):
            FolderLock(tmp_path)
    finally:
        first.release()

    second = FolderLock(tmp_path)
    second.release()
