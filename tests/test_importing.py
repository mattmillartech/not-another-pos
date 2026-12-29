"""Unit tests for USB root discovery in importing._usb_roots and drives.removable_roots."""

from __future__ import annotations

import ctypes
import errno
import os
import struct
from collections.abc import Callable
from ctypes import wintypes
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from napos.domain.catalog_csv import DryRunResult, RowError, export_errors_csv, parse_csv_bytes, starter_template_csv
from napos.domain.sale import Product
from napos.ui import drives, importing


def _mountinfo_line(mount_point: Path | str, source: str = "/dev/sdb1", fstype: str = "vfat") -> str:
    raw = mount_point.as_posix() if isinstance(mount_point, Path) else mount_point
    escaped = raw.replace(" ", r"\040")
    return f"42 1 8:17 / {escaped} rw,nosuid,nodev - {fstype} {source} rw"


def _patch_linux_mountinfo(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    lines: list[str],
    *,
    use_tmp_roots: bool = True,
) -> tuple[Path, Path, Path]:
    mountinfo = tmp_path / "mountinfo"
    mountinfo.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    media = tmp_path / "media"
    run_media = tmp_path / "run_media"
    mnt = tmp_path / "mnt"
    monkeypatch.setattr(drives.sys, "platform", "linux")
    monkeypatch.setattr(drives, "_MOUNTINFO", mountinfo)
    if use_tmp_roots:
        monkeypatch.setattr(drives, "_MEDIA_ROOTS", (media, run_media))
        monkeypatch.setattr(drives, "_MNT_ROOTS", (mnt,))
    return media, run_media, mnt


def _fake_windows_kernel(
    *,
    system_dir: str = r"C:\Windows",
    drive_types: dict[str, int],
    bus_types: dict[str, int] | None = None,
) -> MagicMock:
    kernel = MagicMock()

    def windows_directory(buffer: ctypes.Array[ctypes.c_wchar], size: int) -> int:
        if not system_dir:
            return 0
        buffer.value = system_dir
        return len(buffer.value)

    kernel.GetSystemWindowsDirectoryW.side_effect = windows_directory
    kernel.GetDriveTypeW.side_effect = drive_types.__getitem__

    bus_map = bus_types or {}
    handles: dict[int, str] = {}
    next_handle = 10

    def create_file(path: str, *_args: object) -> int:
        nonlocal next_handle
        drive = path.removeprefix("\\\\.\\")
        if drive not in bus_map:
            return int(ctypes.c_void_p(-1).value or -1)
        handle = next_handle
        next_handle += 1
        handles[handle] = drive
        return handle

    def device_io_control(
        handle: int,
        code: int,
        request: bytes,
        request_size: int,
        response: ctypes.Array[ctypes.c_char],
        response_size: int,
        returned: object,
        overlapped: object,
    ) -> bool:
        assert code == drives.IOCTL_STORAGE_QUERY_PROPERTY
        assert request == bytes(12) and request_size == 12
        drive = handles.get(handle)
        if drive is None:
            return False
        struct.pack_into("<I", response, 28, bus_map[drive])
        ctypes.cast(returned, ctypes.POINTER(wintypes.DWORD)).contents.value = 32
        return True

    kernel.CreateFileW.side_effect = create_file
    kernel.DeviceIoControl.side_effect = device_io_control
    return kernel


def _patch_windows(
    monkeypatch: pytest.MonkeyPatch,
    kernel: MagicMock,
    drive_list: list[str],
    accessible: set[str],
) -> None:
    monkeypatch.setattr(drives.sys, "platform", "win32")
    monkeypatch.setattr(drives.os, "listdrives", lambda: drive_list, raising=False)
    monkeypatch.setattr(drives.ctypes, "windll", SimpleNamespace(kernel32=kernel), raising=False)
    monkeypatch.setattr(importing.Path, "home", lambda: SimpleNamespace(anchor="C:\\"))
    real_isdir = os.path.isdir
    monkeypatch.setattr(
        importing.os.path,
        "isdir",
        lambda p: str(p) in accessible if str(p) in set(drive_list) else real_isdir(p),
    )


def test_linux_unmounted_local_directories_are_not_listed_as_usb_drives(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    media, run_media, mnt = _patch_linux_mountinfo(monkeypatch, tmp_path, [])
    (media / "till").mkdir(parents=True)
    (run_media / "till").mkdir(parents=True)
    (mnt / "disks").mkdir(parents=True)

    assert importing._usb_roots() == []


def test_linux_mountinfo_filters_dev_mounts_decodes_escapes_and_keeps_cap(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    run_media = tmp_path / "run_media"
    mnt = tmp_path / "mnt"
    shop_usb = media / "till" / "SHOP USB"
    backup_usb = mnt / "BACKUP_DISK"
    third_usb = run_media / "till" / "THIRD_USB_LONG_NAME"
    nested_mnt = mnt / "nested" / "DEEP_USB"
    tmpfs_usb = media / "till" / "RAM_DISK"
    unmounted = mnt / "disks"
    for folder in (shop_usb, backup_usb, third_usb, nested_mnt, tmpfs_usb, unmounted):
        folder.mkdir(parents=True)

    lines = [
        _mountinfo_line("/", source="/dev/nvme0n1p2", fstype="ext4"),
        _mountinfo_line(media, source="/dev/sda1", fstype="ext4"),
        _mountinfo_line(tmpfs_usb, source="tmpfs", fstype="tmpfs"),
        _mountinfo_line(nested_mnt, source="/dev/sdb9", fstype="vfat"),
        _mountinfo_line(shop_usb, source="/dev/sdb1", fstype="vfat"),
        _mountinfo_line(backup_usb, source="/dev/sdc1", fstype="exfat"),
        _mountinfo_line(third_usb, source="/dev/sdd1", fstype="vfat"),
    ]
    _patch_linux_mountinfo(monkeypatch, tmp_path, lines)

    assert importing._usb_roots() == [
        ("USB: SHOP USB", shop_usb),
        ("USB: THIRD_USB_LO", third_usb),  # automounted, so ahead of the disk under /mnt listed before it
    ]


def test_linux_default_mount_bases_match_media_run_media_and_mnt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    lines = [
        _mountinfo_line("/media/till/SHOP USB", source="/dev/sdb1"),
        _mountinfo_line("/run/media/till/BACKUP_USB", source="/dev/sdc1"),
        _mountinfo_line("/mnt/EXTRA", source="/dev/sdd1"),
    ]
    _patch_linux_mountinfo(monkeypatch, tmp_path, lines, use_tmp_roots=False)
    existing = {str(Path("/media/till/SHOP USB")), str(Path("/run/media/till/BACKUP_USB"))}
    monkeypatch.setattr(importing.os.path, "isdir", lambda p: str(p) in existing)

    assert importing._usb_roots() == [
        ("USB: SHOP USB", Path("/media/till/SHOP USB")),
        ("USB: BACKUP_USB", Path("/run/media/till/BACKUP_USB")),
    ]


def test_linux_usb_stick_comes_before_disks_mounted_earlier_under_mnt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    lines = [
        _mountinfo_line("/mnt/data", source="/dev/sda3"),
        _mountinfo_line("/mnt/windows", source="/dev/sda4"),
        _mountinfo_line("/media/till/STICK", source="/dev/sdb1"),
    ]
    _patch_linux_mountinfo(monkeypatch, tmp_path, lines, use_tmp_roots=False)
    monkeypatch.setattr(importing.os.path, "isdir", lambda p: True)

    assert importing._usb_roots() == [("USB: STICK", Path("/media/till/STICK")), ("USB: data", Path("/mnt/data"))]


def test_linux_deduplicates_duplicate_mounts_and_symlinks(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    media = tmp_path / "media"
    mnt = tmp_path / "mnt"
    real_drive = mnt / "REAL_USB"
    real_drive.mkdir(parents=True)
    (media / "till").mkdir(parents=True)
    link = media / "till" / "LINK_USB"
    try:
        link.symlink_to(real_drive, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks unavailable in this environment")

    lines = [
        _mountinfo_line(link, source="/dev/sdb1"),
        _mountinfo_line(link, source="/dev/sdb1"),
        _mountinfo_line(real_drive, source="/dev/sdb1"),
    ]
    _patch_linux_mountinfo(monkeypatch, tmp_path, lines)

    assert importing._usb_roots() == [("USB: LINK_USB", link)]


def test_linux_skips_inaccessible_mount_directories(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    mnt = tmp_path / "mnt"
    missing = mnt / "MISSING_USB"
    present = mnt / "PRESENT_USB"
    present.mkdir(parents=True)

    lines = [
        _mountinfo_line(missing, source="/dev/sdb1"),
        _mountinfo_line(present, source="/dev/sdc1"),
    ]
    _patch_linux_mountinfo(monkeypatch, tmp_path, lines)

    assert importing._usb_roots() == [("USB: PRESENT_USB", present)]


def test_linux_unreadable_mountinfo_returns_empty_list(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(drives.sys, "platform", "linux")
    monkeypatch.setattr(drives, "_MOUNTINFO", tmp_path / "does-not-exist")

    assert importing._usb_roots() == []


def test_win32_puts_a_removable_drive_before_internal_partitions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    drive_list = ["C:\\", "D:\\", "E:\\", "F:\\"]
    kernel = _fake_windows_kernel(
        system_dir=r"c:\Windows",
        drive_types={
            "C:\\": drives.DRIVE_FIXED,
            "D:\\": drives.DRIVE_FIXED,
            "E:\\": drives.DRIVE_FIXED,
            "F:\\": drives.DRIVE_REMOVABLE,
        },
        bus_types={"D:": 11, "E:": 11},  # SATA internal partitions
    )
    _patch_windows(monkeypatch, kernel, drive_list, set(drive_list))

    assert importing._usb_roots() == [("Drive F:", Path("F:\\")), ("Drive D:", Path("D:\\"))]


def test_win32_puts_a_usb_fixed_drive_before_internal_sata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    drive_list = ["C:\\", "D:\\", "E:\\", "F:\\"]
    kernel = _fake_windows_kernel(
        system_dir=r"C:\Windows",
        drive_types={
            "C:\\": drives.DRIVE_FIXED,
            "D:\\": drives.DRIVE_FIXED,
            "E:\\": drives.DRIVE_FIXED,
            "F:\\": drives.DRIVE_FIXED,
        },
        bus_types={"D:": 11, "E:": 11, "F:": drives.BUS_TYPE_USB},
    )
    _patch_windows(monkeypatch, kernel, drive_list, set(drive_list))

    assert importing._usb_roots() == [("Drive F:", Path("F:\\")), ("Drive D:", Path("D:\\"))]


def test_win32_skips_inaccessible_and_network_drives_deduplicates_and_caps_at_two(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    drive_list = ["C:\\", "E:\\", "F:\\", "F:\\", "G:\\", "H:\\", "Z:\\"]
    kernel = _fake_windows_kernel(
        system_dir=r"C:\Windows",
        drive_types={
            "C:\\": drives.DRIVE_FIXED,
            "E:\\": drives.DRIVE_REMOVABLE,
            "F:\\": drives.DRIVE_REMOVABLE,
            "G:\\": drives.DRIVE_REMOVABLE,
            "H:\\": drives.DRIVE_REMOVABLE,
            "Z:\\": 4,  # DRIVE_REMOTE
        },
    )
    # E:\ is inaccessible (e.g. empty card reader slot)
    _patch_windows(monkeypatch, kernel, drive_list, {"C:\\", "F:\\", "G:\\", "H:\\", "Z:\\"})

    assert importing._usb_roots() == [
        ("Drive F:", Path("F:\\")),
        ("Drive G:", Path("G:\\")),
    ]


def test_win32_still_offers_other_drives_when_system_directory_lookup_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    drive_list = ["C:\\", "F:\\"]
    kernel = _fake_windows_kernel(
        system_dir="",
        drive_types={"C:\\": drives.DRIVE_FIXED, "F:\\": drives.DRIVE_REMOVABLE},
    )
    _patch_windows(monkeypatch, kernel, drive_list, set(drive_list))

    assert importing._usb_roots() == [("Drive F:", Path("F:\\"))]


def test_win32_keeps_a_mapped_share_within_reach_without_a_usb_stick(monkeypatch: pytest.MonkeyPatch) -> None:
    drive_list = ["C:\\", "Z:\\"]
    kernel = _fake_windows_kernel(drive_types={"C:\\": drives.DRIVE_FIXED, "Z:\\": 4})  # DRIVE_REMOTE
    _patch_windows(monkeypatch, kernel, drive_list, set(drive_list))

    assert list(drives.removable_roots()) == []
    assert importing._usb_roots() == [("Drive Z:", Path("Z:\\"))]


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


def test_the_saved_template_reads_back_with_its_byte_order_mark(tmp_path: Path) -> None:
    written = importing.write_template_file(tmp_path).read_bytes()
    assert written.startswith(b"\xef\xbb\xbf")
    assert parse_csv_bytes(written) == parse_csv_bytes(starter_template_csv().encode())


def _pictured_products(count: int) -> list[Product]:
    return [
        Product(
            key=f"item-{index}",
            name=f"Item {index}",
            price=100 + index,
            category="Coffee",
            picture=b"\xff\xd8\xff\xe0" + f"img-{index}".encode() + b"\xff\xd9",
        )
        for index in range(1, count + 1)
    ]


@pytest.mark.parametrize("picture_count", [5, 20])
def test_write_catalog_file_syncs_picture_data_and_directory_entries(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    picture_count: int,
) -> None:
    real_fsync = os.fsync
    fsync_calls = 0

    def counting_fsync(fd: int) -> None:
        nonlocal fsync_calls
        fsync_calls += 1
        real_fsync(fd)

    monkeypatch.setattr(os, "fsync", counting_fsync)

    exported = importing.write_catalog_file(tmp_path, _pictured_products(picture_count), {})

    assert exported == tmp_path / "napos-catalogue-export.csv"
    assert fsync_calls == picture_count + (1 if os.name == "nt" else 3)


def test_write_catalog_file_writes_sidecars_and_csv_picture_paths(tmp_path: Path) -> None:
    pic_a = b"\xff\xd8\xff\xe0picture-a\xff\xd9"
    pic_b = b"\xff\xd8\xff\xe0picture-b\xff\xd9"
    products = [
        Product(key="espresso", name="Espresso", price=350, category="Coffee", picture=pic_a),
        Product(key="water", name="Still Water", price=200, category="Drinks"),
        Product(key="latte", name="Latte", price=450, category="Coffee", picture=pic_b),
    ]

    exported = importing.write_catalog_file(tmp_path, products, {})

    raw = exported.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    parsed = parse_csv_bytes(raw)
    rows_by_key = {row["key"]: row for row in parsed.rows}

    assert rows_by_key["water"]["picture"] == ""
    for key, expected_bytes in (("espresso", pic_a), ("latte", pic_b)):
        rel = rows_by_key[key]["picture"]
        assert rel.startswith("napos-pictures-")
        assert rel.endswith(".jpg")
        assert not Path(rel).is_absolute()
        sidecar = tmp_path / rel
        assert sidecar.is_file()
        assert sidecar.read_bytes() == expected_bytes


def test_write_catalog_file_rolls_back_sidecars_on_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def failing_report(*_args: object, **_kwargs: object) -> Path:
        raise OSError("disk full")

    monkeypatch.setattr(importing, "_write_report_file", failing_report)

    with pytest.raises(OSError, match="disk full"):
        importing.write_catalog_file(tmp_path, _pictured_products(3), {})

    assert list(tmp_path.iterdir()) == []


def test_write_catalog_file_keeps_export_if_post_commit_folder_sync_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_sync_folder = importing.sync_folder
    synced: list[Path] = []

    def fail_on_export_folder(folder: Path) -> None:
        synced.append(folder)
        if folder == tmp_path:
            raise OSError("post-commit sync failed")
        real_sync_folder(folder)

    monkeypatch.setattr(importing, "sync_folder", fail_on_export_folder)

    with pytest.raises(OSError, match="post-commit sync failed"):
        importing.write_catalog_file(tmp_path, _pictured_products(2), {})

    assert len(synced) == 2
    assert synced[0].parent == tmp_path
    assert synced[1] == tmp_path
    assert (tmp_path / "napos-catalogue-export.csv").is_file()
    assert sorted(p.name for p in synced[0].iterdir()) == ["1.jpg", "2.jpg"]


def test_write_catalog_file_zero_picture_fast_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_fsync = os.fsync
    fsync_calls = 0

    def counting_fsync(fd: int) -> None:
        nonlocal fsync_calls
        fsync_calls += 1
        real_fsync(fd)

    monkeypatch.setattr(os, "fsync", counting_fsync)
    products = [
        Product(key="tea", name="Tea", price=250, category="Drinks"),
        Product(key="cake", name="Cake", price=400, category="Bakery"),
    ]

    exported = importing.write_catalog_file(tmp_path, products, {})

    assert exported == tmp_path / "napos-catalogue-export.csv"
    assert fsync_calls == (1 if os.name == "nt" else 2)
    assert [p.name for p in tmp_path.iterdir()] == ["napos-catalogue-export.csv"]
    parsed = parse_csv_bytes(exported.read_bytes())
    assert [row["key"] for row in parsed.rows] == ["tea", "cake"]
    assert all(row["picture"] == "" for row in parsed.rows)


def test_write_report_file_syncs_destination_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    synced: list[Path] = []
    monkeypatch.setattr(importing, "sync_folder", synced.append)

    dest = importing.write_report_file(tmp_path, "report.csv", "a,b\n1,2\n")

    assert dest == tmp_path / "report.csv"
    assert synced == [tmp_path]


def test_write_report_file_preserves_original_error_when_unlink_raises_oserror(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    synced: list[Path] = []
    monkeypatch.setattr(importing, "sync_folder", synced.append)

    def fail_fsync(_fd: int) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    def fail_unlink(self: Path, missing_ok: bool = False) -> None:
        raise OSError(errno.EIO, "Input/output error")

    monkeypatch.setattr(importing.os, "fsync", fail_fsync)
    monkeypatch.setattr(Path, "unlink", fail_unlink)

    with pytest.raises(OSError) as exc_info:
        importing.write_report_file(tmp_path, "report.csv", "a,b\n1,2\n")

    assert exc_info.value.errno == errno.ENOSPC
    assert synced == []


def test_write_catalog_file_syncs_picture_and_export_folders(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    synced: list[Path] = []
    monkeypatch.setattr(importing, "sync_folder", synced.append)
    products = [
        Product(key="apple", name="Apple", price=150, category="Fruit", picture=b"\xff\xd8\xff\xd9"),
    ]

    dest = importing.write_catalog_file(tmp_path, products, {})

    assert dest == tmp_path / "napos-catalogue-export.csv"
    assert len(synced) == 2
    sidecars = synced[0]
    assert sidecars.parent == tmp_path
    assert sidecars.name.startswith("napos-pictures-")
    assert (sidecars / "1.jpg").read_bytes() == b"\xff\xd8\xff\xd9"
    assert synced[1] == tmp_path


def test_write_catalog_file_preserves_original_error_when_cleanup_raises_oserror(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    products = [
        Product(key="apple", name="Apple", price=150, category="Fruit", picture=b"\xff\xd8\xff\x01"),
        Product(key="pear", name="Pear", price=200, category="Fruit", picture=b"\xff\xd8\xff\x02"),
    ]

    def fail_report(_folder: Path, _name: str, _text: str) -> Path:
        raise OSError(errno.ENOSPC, "No space left on device")

    unlinked: list[str] = []
    real_unlink = Path.unlink

    def flaky_unlink(self: Path, missing_ok: bool = False) -> None:
        unlinked.append(self.name)
        if self.name == "1.jpg":
            raise OSError(errno.EIO, "Input/output error")
        real_unlink(self, missing_ok=missing_ok)

    rmdir_called = False

    def fail_rmdir(self: Path) -> None:
        nonlocal rmdir_called
        rmdir_called = True
        raise OSError(errno.EIO, "Input/output error")

    monkeypatch.setattr(importing, "_write_report_file", fail_report)
    monkeypatch.setattr(Path, "unlink", flaky_unlink)
    monkeypatch.setattr(Path, "rmdir", fail_rmdir)

    with pytest.raises(OSError) as exc_info:
        importing.write_catalog_file(tmp_path, products, {})

    assert exc_info.value.errno == errno.ENOSPC
    assert unlinked == ["1.jpg", "2.jpg"]
    assert rmdir_called


def test_folder_picker_browse_missing_path_clears_cache_sets_error_and_keeps_valid_view(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    home = tmp_path / "home"
    usb = tmp_path / "usb"
    home.mkdir()
    usb.mkdir()
    (home / "catalog.csv").write_text("name,price\nTea,3.00\n", encoding="utf-8")

    mounted: list[tuple[str, Path]] = [("USB: STICK", usb)]
    monkeypatch.setattr(importing, "_usb_roots", lambda: list(mounted))

    picker = importing.FolderPicker(home, files=True)
    initial_roots = [r["label"] for r in picker.folder_view()["roots"]]
    assert initial_roots == ["Home", "USB: STICK"]

    # Simulate unplugging the USB stick, then tapping its stale button.
    usb.rmdir()
    mounted.clear()
    picker.browse(usb)
    view = picker.folder_view()
    assert [r["label"] for r in view["roots"]] == ["Home"]
    assert view["folder"] == str(home.resolve())
    assert [e["name"] for e in view["entries"]] == ["catalog.csv"]
    assert "Refresh" in view["error"]

    # Also verify fallback to default_folder if current folder disappears.
    sub = home / "sub"
    sub.mkdir()
    picker.browse(sub)
    assert picker.folder == sub.resolve()
    sub.rmdir()
    picker.browse(sub / "gone")
    view = picker.folder_view()
    assert view["folder"] == str(home.resolve())
    assert "Refresh" in view["error"]


def test_catalog_import_desk_samples_first_non_empty_value_across_rows(tmp_path: Path) -> None:
    csv_path = tmp_path / "samples.csv"
    parsed = parse_csv_bytes(
        b"key,name,price,category,weighed,unit\n"
        b"coffee,Coffee,3.50,,,\n"
        b"tea,Tea,2.50,Drinks,no,\n"
        b"apples,Apples,4.00,Fruit,yes,kg\n"
    )
    desk = importing.CatalogImportDesk(tmp_path)
    desk.set_parsed(csv_path, parsed)
    rows = {row["field"]: row for row in desk.view()["mapRows"]}
    assert rows["key"]["sample"] == "coffee"
    assert rows["name"]["sample"] == "Coffee"
    assert rows["category"]["sample"] == "Drinks"
    assert rows["weighed"]["sample"] == "no"
    desk.turn(1)
    page2 = {row["field"]: row for row in desk.view()["mapRows"]}
    assert page2["unit"]["sample"] == "kg"


def test_catalog_import_desk_gates_preview_until_required_fields_mapped(tmp_path: Path) -> None:
    csv_path = tmp_path / "custom.csv"
    parsed = parse_csv_bytes(b"item_name,item_amount\nCoffee,3.50\n")
    desk = importing.CatalogImportDesk(tmp_path)
    desk.set_parsed(csv_path, parsed)

    # Clear auto-mapping for price and name to test both missing and single missing.
    desk.mapping["name"] = ""
    desk.mapping["price"] = ""
    view = desk.view()
    assert not view["canPreview"]
    assert view["missingRequired"] == ["Name (required)", "Price (required)"]
    assert "Name (required)" in view["missingRequiredText"]
    assert "Price (required)" in view["missingRequiredText"]

    desk.mapping["name"] = "item_name"
    view = desk.view()
    assert not view["canPreview"]
    assert view["missingRequired"] == ["Price (required)"]
    assert view["missingRequiredText"] == "Map required fields before previewing: Price (required)."

    desk.mapping["price"] = "item_amount"
    view = desk.view()
    assert view["canPreview"] is True
    assert view["missingRequired"] == []
    assert view["missingRequiredText"] == ""


def test_catalog_import_desk_set_parsed_preserve_mapping_keeps_custom_columns(tmp_path: Path) -> None:
    csv_path = tmp_path / "supplier.csv"
    first = parse_csv_bytes(b"title_col,amount_col,group_col\nCoffee,-1.00,Drinks\n")
    desk = importing.CatalogImportDesk(tmp_path)
    desk.set_parsed(csv_path, first)
    desk.mapping["name"] = "title_col"
    desk.mapping["price"] = "amount_col"
    desk.mapping["category"] = ""
    desk.preset = "custom"

    reloaded = parse_csv_bytes(b"title_col,amount_col,group_col\nCoffee,3.50,Drinks\n")
    desk.set_parsed(csv_path, reloaded, preserve_mapping=True)
    assert desk.mapping["name"] == "title_col"
    assert desk.mapping["price"] == "amount_col"
    assert desk.mapping["category"] == ""
    assert desk.preset == "custom"

    renamed = parse_csv_bytes(b"title_col,new_price_col\nCoffee,3.50\n")
    desk.set_parsed(csv_path, renamed, preserve_mapping=True)
    assert desk.mapping["name"] == "title_col"
    assert desk.mapping.get("price", "") == ""


def test_reload_redetects_the_source_when_headers_change(tmp_path: Path) -> None:
    desk = importing.CatalogImportDesk(tmp_path)
    path = tmp_path / "products.csv"
    desk.set_parsed(path, parse_csv_bytes(b"Handle,Title,Price\nloaf,Bread,1.00\n"))
    assert desk.source == "shopify"
    desk.set_parsed(path, parse_csv_bytes(b"Handle,Name,Price\nloaf,Bread,1.00\n"), preserve_mapping=True)
    assert desk.source == "native"
    desk.step = "preview"
    desk.parsed = None
    assert desk.back_step() and desk.step == "files"


def test_reload_preserves_an_explicit_source_for_identical_headers(tmp_path: Path) -> None:
    desk = importing.CatalogImportDesk(tmp_path)
    path = tmp_path / "supplier.csv"
    parsed = parse_csv_bytes(b"Handle,Name,Price\nloaf,Bread,1.00\n")
    desk.set_parsed(path, parsed)
    desk.set_preset("shopify")
    desk.set_parsed(path, parsed, preserve_mapping=True)
    assert desk.preset == desk.source == "shopify"
