"""Unit tests for USB root discovery and CSV export helpers in napos.ui.importing."""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path, PureWindowsPath

import pytest

from napos.domain.catalog_csv import DryRunResult, RowError, export_errors_csv, starter_template_csv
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


def _sample_dry_run() -> DryRunResult:
    return DryRunResult(
        new_products=(),
        updated_products=(),
        unchanged_count=0,
        errors=(
            RowError(
                row=2,
                column="price",
                message="Price cannot be negative",
                fix="Enter 0.00 or more",
            ),
        ),
        preview_rows=(),
    )


_EXPORT_CASES: list[tuple[str, str, Callable[[Path], Path], str]] = [
    (
        "napos-catalogue-template.csv",
        "napos-catalogue-template-2.csv",
        importing.write_template_file,
        starter_template_csv(),
    ),
    (
        "napos-import-errors.csv",
        "napos-import-errors-2.csv",
        lambda folder: importing.write_errors_file(folder, _sample_dry_run()),
        export_errors_csv(_sample_dry_run().errors),
    ),
]


@pytest.mark.parametrize(("default_name", "suffixed_name", "writer", "expected_text"), _EXPORT_CASES)
def test_csv_export_preserves_existing_regular_file(
    tmp_path: Path,
    default_name: str,
    suffixed_name: str,
    writer: Callable[[Path], Path],
    expected_text: str,
) -> None:
    existing = tmp_path / default_name
    existing.write_text("existing-content", encoding="utf-8")

    dest = writer(tmp_path)

    assert dest == tmp_path / suffixed_name
    assert existing.read_text(encoding="utf-8") == "existing-content"
    raw = dest.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    assert raw.decode("utf-8-sig") == expected_text


@pytest.mark.parametrize(("default_name", "suffixed_name", "writer", "expected_text"), _EXPORT_CASES)
def test_csv_export_does_not_overwrite_symlink_target(
    tmp_path: Path,
    default_name: str,
    suffixed_name: str,
    writer: Callable[[Path], Path],
    expected_text: str,
) -> None:
    export_dir = tmp_path / "export"
    export_dir.mkdir()
    sentinel = tmp_path / "sentinel.txt"
    sentinel.write_text("keep-me-intact", encoding="utf-8")
    link = export_dir / default_name
    try:
        link.symlink_to(sentinel)
    except OSError:
        pytest.skip("symlinks unavailable in this environment")

    dest = writer(export_dir)

    assert dest == export_dir / suffixed_name
    assert link.is_symlink()
    assert sentinel.read_text(encoding="utf-8") == "keep-me-intact"
    raw = dest.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    assert raw.decode("utf-8-sig") == expected_text


@pytest.mark.parametrize(("default_name", "suffixed_name", "writer", "expected_text"), _EXPORT_CASES)
def test_csv_export_handles_dangling_symlink(
    tmp_path: Path,
    default_name: str,
    suffixed_name: str,
    writer: Callable[[Path], Path],
    expected_text: str,
) -> None:
    export_dir = tmp_path / "export"
    export_dir.mkdir()
    missing_target = tmp_path / "does-not-exist.txt"
    link = export_dir / default_name
    try:
        link.symlink_to(missing_target)
    except OSError:
        pytest.skip("symlinks unavailable in this environment")

    dest = writer(export_dir)

    assert dest == export_dir / suffixed_name
    assert link.is_symlink()
    assert not missing_target.exists()
    raw = dest.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    assert raw.decode("utf-8-sig") == expected_text
