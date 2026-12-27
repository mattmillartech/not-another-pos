"""Unit tests for USB root discovery in importing._usb_roots."""

from __future__ import annotations

import os
from pathlib import Path, PureWindowsPath

import pytest

from napos.ui import importing


def _patch_posix_roots(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[Path, Path, Path]:
    media = tmp_path / "media"
    run_media = tmp_path / "run_media"
    mnt = tmp_path / "mnt"
    monkeypatch.setattr(importing.sys, "platform", "linux")
    monkeypatch.setattr(importing, "_MEDIA_ROOTS", (media, run_media))
    monkeypatch.setattr(importing, "_MNT_ROOTS", (mnt,))
    return media, run_media, mnt


def test_empty_user_mount_parent_is_not_listed_as_usb_drive(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    media, run_media, _ = _patch_posix_roots(monkeypatch, tmp_path)
    (media / "till").mkdir(parents=True)
    (run_media / "till").mkdir(parents=True)
    monkeypatch.setenv("USER", "till")

    assert importing._usb_roots() == []


def test_real_drives_alongside_user_parent_skip_user_dir_and_keep_cap(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    media, run_media, mnt = _patch_posix_roots(monkeypatch, tmp_path)
    shop_usb = media / "till" / "SHOP_USB"
    shop_usb.mkdir(parents=True)
    (media / "till" / ".hidden").mkdir(parents=True)
    (run_media / "till").mkdir(parents=True)
    backup_usb = mnt / "BACKUP_USB_LONG_NAME"
    backup_usb.mkdir(parents=True)
    (mnt / "THIRD_USB").mkdir(parents=True)
    monkeypatch.setenv("USER", "till")

    assert importing._usb_roots() == [
        ("USB: SHOP_USB", shop_usb),
        ("USB: BACKUP_USB_L", backup_usb),
    ]


def test_unset_user_falls_back_to_getpass_getuser(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    media, _, _ = _patch_posix_roots(monkeypatch, tmp_path)
    shop_usb = media / "till" / "SHOP_USB"
    shop_usb.mkdir(parents=True)
    monkeypatch.delenv("USER", raising=False)
    monkeypatch.setattr(importing.getpass, "getuser", lambda: "till")

    assert importing._usb_roots() == [("USB: SHOP_USB", shop_usb)]


@pytest.mark.parametrize("exc_type", [OSError, KeyError])
def test_unset_user_handles_getpass_errors_and_still_scans_standard_bases(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, exc_type: type[Exception]
) -> None:
    _, _, mnt = _patch_posix_roots(monkeypatch, tmp_path)
    backup_usb = mnt / "BACKUP_USB"
    backup_usb.mkdir(parents=True)
    monkeypatch.delenv("USER", raising=False)

    def _fail() -> str:
        raise exc_type("no user")

    monkeypatch.setattr(importing.getpass, "getuser", _fail)

    assert importing._usb_roots() == [("USB: BACKUP_USB", backup_usb)]


def test_symlink_to_same_drive_is_deduplicated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    media, _, mnt = _patch_posix_roots(monkeypatch, tmp_path)
    real_drive = mnt / "REAL_USB"
    real_drive.mkdir(parents=True)
    (media / "till").mkdir(parents=True)
    link = media / "till" / "LINK_USB"
    try:
        link.symlink_to(real_drive, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks unavailable in this environment")
    monkeypatch.setenv("USER", "till")

    assert importing._usb_roots() == [("USB: LINK_USB", link)]


def test_win32_filters_home_drive_case_insensitively_and_returns_early(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    (media / "POSIX_DRIVE").mkdir(parents=True)
    monkeypatch.setattr(importing, "_MEDIA_ROOTS", (media,))
    monkeypatch.setattr(importing, "_MNT_ROOTS", ())
    monkeypatch.setattr(importing.sys, "platform", "win32")
    monkeypatch.setattr(importing.os, "listdrives", lambda: ["C:\\", "D:\\"], raising=False)
    monkeypatch.setattr(importing.Path, "home", classmethod(lambda cls: PureWindowsPath("c:\\Users\\till")))
    real_isdir = os.path.isdir
    fake_drives = {"C:\\": True, "D:\\": True}
    monkeypatch.setattr(importing.os.path, "isdir", lambda p: fake_drives.get(str(p), real_isdir(p)))

    assert importing._usb_roots() == [("Drive D:", Path("D:\\"))]
