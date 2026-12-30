"""Unit tests for FolderLock symlink and non-regular file guards."""

from __future__ import annotations

import errno
import os
import stat
from pathlib import Path
from typing import Any

import pytest

from napos.data import lock as lock_module
from napos.data.lock import LOCK, FolderLock, TillInUse


@pytest.mark.skipif(os.name == "nt", reason="links need extra rights on Windows")
def test_folder_lock_rejects_symlinks_without_leaking_descriptors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "target.txt"
    target.write_text("original", encoding="utf-8")
    lock_path = tmp_path / LOCK
    lock_path.symlink_to(target)

    opened: list[int] = []
    real_open = os.open

    def spy_open(path: Any, flags: int, mode: int = 0o777) -> int:
        fd = real_open(path, flags, mode)
        opened.append(fd)
        return fd

    monkeypatch.setattr(os, "open", spy_open)

    with pytest.raises(OSError, match="link") as failed:
        FolderLock(tmp_path)
    assert failed.value.errno == errno.ELOOP
    assert opened == []
    assert target.read_text(encoding="utf-8") == "original"

    # Dangling symlink must also be rejected without creating its target.
    missing = tmp_path / "missing-target"
    lock_path.unlink()
    lock_path.symlink_to(missing)
    with pytest.raises(OSError, match="link") as failed:
        FolderLock(tmp_path)
    assert failed.value.errno == errno.ELOOP
    assert opened == []
    assert not missing.exists()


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

    def spy_open(path: Any, flags: int, mode: int = 0o777) -> int:
        fd = real_open(path, flags, mode)
        if Path(path) == lock_path:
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
    with pytest.raises(OSError) as bad_fd:
        os.fstat(opened[0])
    assert bad_fd.value.errno == errno.EBADF


def test_folder_lock_rejects_non_regular_mode_and_closes_descriptor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock_path = tmp_path / LOCK
    opened: list[int] = []
    closed: list[int] = []
    real_open = os.open
    real_close = os.close
    real_isreg = stat.S_ISREG

    def spy_open(path: Any, flags: int, mode: int = 0o777) -> int:
        fd = real_open(path, flags, mode)
        if Path(path) == lock_path:
            opened.append(fd)
        return fd

    def spy_close(fd: int) -> None:
        closed.append(fd)
        real_close(fd)

    monkeypatch.setattr(os, "open", spy_open)
    monkeypatch.setattr(os, "close", spy_close)
    monkeypatch.setattr(stat, "S_ISREG", lambda mode: False if opened else real_isreg(mode))

    with pytest.raises(OSError, match="not a regular file"):
        FolderLock(tmp_path)

    assert len(opened) == 1
    assert opened[0] in closed


def test_folder_lock_preserves_till_in_use_and_release_behavior(tmp_path: Path) -> None:
    first = FolderLock(tmp_path)
    try:
        with pytest.raises(TillInUse):
            FolderLock(tmp_path)
    finally:
        first.release()

    second = FolderLock(tmp_path)
    second.release()
