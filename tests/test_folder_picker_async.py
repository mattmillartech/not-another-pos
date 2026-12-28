"""Off-UI-thread folder scans and USB root probes: zero-IO views, <16ms UI latency, single open scan, cancellation."""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QGuiApplication
from trial import open_past_setup

from napos import demo
from napos.domain.catalog_csv import parse_csv_bytes
from napos.ui import importing
from napos.ui.controller import Controller


@pytest.fixture(scope="module")
def qt_app() -> QGuiApplication:
    return QGuiApplication.instance() or QGuiApplication([])


def _drain_bg(controller: Controller, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while controller._bg_callbacks:
        assert time.monotonic() < deadline, "background callback did not finish in time"
        QGuiApplication.processEvents()
        time.sleep(0.005)
    QGuiApplication.processEvents()


def _unlock_admin(controller: Controller) -> None:
    controller._elevated = True
    controller._admin_actor = "Admin"


def _make_paged_dir(root: Path, count: int = 8) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for i in range(count):
        (root / f"dir_{i:02d}").mkdir(exist_ok=True)
    return root


@contextmanager
def _build_controller(tmp_path: Path) -> Iterator[Controller]:
    till, _ = open_past_setup(tmp_path / "till")
    controller = Controller(till)
    controller.start("Alex")
    _unlock_admin(controller)
    try:
        yield controller
    finally:
        _drain_bg(controller)
        controller.close()
        till.close()


def test_startup_and_17_view_reads_run_zero_fs_calls_across_admin_screens(
    qt_app: QGuiApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    usb_calls = 0
    scandir_calls = 0
    real_usb_roots = importing._usb_roots
    real_scandir = importing.os.scandir

    def counted_usb_roots() -> list[tuple[str, Path]]:
        nonlocal usb_calls
        usb_calls += 1
        return []

    def counted_scandir(path: Any = ".") -> Any:
        nonlocal scandir_calls
        scandir_calls += 1
        return real_scandir(path)

    monkeypatch.setattr(importing, "_usb_roots", counted_usb_roots)
    monkeypatch.setattr(importing.os, "scandir", counted_scandir)

    till, _ = open_past_setup(tmp_path / "till")
    try:
        usb_calls = 0
        scandir_calls = 0
        controller = Controller(till)
        assert usb_calls == 0
        assert scandir_calls == 0

        folder = _make_paged_dir(tmp_path / "browse")
        controller.start("Alex")
        _unlock_admin(controller)
        controller.set_import_folder(folder)

        # 1. Import screen (files step)
        controller.go("import")
        _drain_bg(controller)
        usb_calls = 0
        scandir_calls = 0
        for _ in range(17):
            view = controller.view["importing"]
            assert view["step"] == "files"
        assert usb_calls == 0
        assert scandir_calls == 0

        # 2. Import screen (mapping step skips folder_view)
        parsed = parse_csv_bytes(b"key,name,price\ncup,Cup,2.00\n")
        controller._importer.set_parsed(folder / "items.csv", parsed)
        usb_calls = 0
        scandir_calls = 0
        for _ in range(17):
            view = controller.view["importing"]
            assert view["step"] == "mapping"
            assert view["entries"] == []
            assert view["roots"] == []
        assert usb_calls == 0
        assert scandir_calls == 0

        # 3. Reports screen (export chooser open)
        controller.go("reports")
        controller.reportShow()
        controller.reportExport()
        _drain_bg(controller)
        usb_calls = 0
        scandir_calls = 0
        for _ in range(17):
            assert controller.view["reports"]["mode"] == "files"
        assert usb_calls == 0
        assert scandir_calls == 0

        # 4. Payouts screen (export chooser open)
        controller.go("payouts")
        controller.payoutTab("history")
        controller.payoutExport()
        _drain_bg(controller)
        usb_calls = 0
        scandir_calls = 0
        for _ in range(17):
            assert controller.view["payouts"]["mode"] == "export"
        assert usb_calls == 0
        assert scandir_calls == 0

        # 5. Backups screen (chooser open + tickBackups)
        controller.go("backups")
        controller.backupChoose()
        _drain_bg(controller)
        usb_calls = 0
        scandir_calls = 0
        for _ in range(17):
            assert controller.view["backups"]["choosing"] is True
        controller.tickBackups()
        assert usb_calls == 0
        assert scandir_calls == 0

        controller.close()
    finally:
        monkeypatch.setattr(importing, "_usb_roots", real_usb_roots)
        till.close()


def test_single_scan_on_chooser_open_for_reports_payouts_and_backups(
    qt_app: QGuiApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _make_paged_dir(tmp_path / "home", count=2)
    sub = _make_paged_dir(home / "Exports", count=2)

    scan_paths: list[Path] = []
    real_scan_folder = importing.scan_folder

    def traced_scan(folder: Path, **kwargs: Any) -> importing.FolderScan:
        scan_paths.append(folder)
        return real_scan_folder(folder, **kwargs)

    monkeypatch.setattr(importing, "_usb_roots", list)
    monkeypatch.setattr(importing, "scan_folder", traced_scan)
    monkeypatch.setattr("napos.ui.controller.scan_folder", traced_scan)

    with _build_controller(tmp_path) as controller:
        controller._importer.default_folder = home.resolve()
        controller._importer.folder = sub.resolve()

        # Reports chooser open
        scan_paths.clear()
        controller.go("reports")
        controller.reportShow()
        controller.reportExport()
        _drain_bg(controller)
        assert len(scan_paths) == 1
        assert controller.view["reports"]["files"]["folder"] == str(sub.resolve())
        assert controller.view["reports"]["files"]["folderLabel"] == "Home / Exports"

        # Payouts chooser open
        scan_paths.clear()
        controller.go("payouts")
        controller.payoutTab("history")
        controller.payoutExport()
        _drain_bg(controller)
        assert len(scan_paths) == 1
        assert controller.view["payouts"]["files"]["folder"] == str(sub.resolve())
        assert controller.view["payouts"]["files"]["folderLabel"] == "Home / Exports"

        # Backups chooser open
        scan_paths.clear()
        controller.go("backups")
        controller.backupChoose()
        _drain_bg(controller)
        assert len(scan_paths) == 1
        assert controller.view["backups"]["files"]["folder"] == str(sub.resolve())
        assert controller.view["backups"]["files"]["folderLabel"] == "Home / Exports"


def test_taps_return_under_16ms_with_200ms_usb_delay_and_run_off_main_thread(
    qt_app: QGuiApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    main_tid = threading.get_ident()
    usb_threads: list[int] = []

    def slow_usb_roots() -> list[tuple[str, Path]]:
        usb_threads.append(threading.get_ident())
        time.sleep(0.20)
        return []

    monkeypatch.setattr(importing, "_usb_roots", slow_usb_roots)
    folder = _make_paged_dir(tmp_path / "paged", count=8)

    def measure_ms(fn: Any) -> float:
        start = time.perf_counter()
        fn()
        return (time.perf_counter() - start) * 1000.0

    with _build_controller(tmp_path) as controller:
        controller._importer.default_folder = folder.resolve()
        controller._importer.folder = folder.resolve()

        # Import open + pagination + mapping cycle
        assert measure_ms(lambda: controller.go("import")) < 16.0
        assert controller.view["importing"]["busy"] is True
        assert controller.view["importing"]["busyText"]
        _drain_bg(controller)
        assert controller.view["importing"]["busy"] is False

        before_usb = len(usb_threads)
        assert measure_ms(lambda: controller.importTurn(1)) < 16.0
        assert controller.view["importing"]["filePage"] == 1
        assert len(usb_threads) == before_usb

        parsed = parse_csv_bytes(b"key,name,price\ncup,Cup,2.00\n")
        controller._importer.set_parsed(folder / "items.csv", parsed)
        assert measure_ms(lambda: controller.importCycleColumn("name")) < 16.0
        assert len(usb_threads) == before_usb

        # Reports open + pagination
        controller.go("reports")
        controller.reportShow()
        assert measure_ms(controller.reportExport) < 16.0
        assert controller.view["reports"]["files"]["busy"] is True
        _drain_bg(controller)
        assert controller.view["reports"]["files"]["busy"] is False
        before_usb = len(usb_threads)
        assert measure_ms(lambda: controller.reportFolderTurn(1)) < 16.0
        assert controller.view["reports"]["files"]["filePage"] == 1
        assert len(usb_threads) == before_usb

        # Payouts open + pagination
        controller.go("payouts")
        controller.payoutTab("history")
        assert measure_ms(controller.payoutExport) < 16.0
        assert controller.view["payouts"]["files"]["busy"] is True
        _drain_bg(controller)
        assert controller.view["payouts"]["files"]["busy"] is False
        before_usb = len(usb_threads)
        assert measure_ms(lambda: controller.payoutFolderTurn(1)) < 16.0
        assert controller.view["payouts"]["files"]["filePage"] == 1
        assert len(usb_threads) == before_usb

        # Backups open + pagination
        controller.go("backups")
        assert measure_ms(controller.backupChoose) < 16.0
        assert controller.view["backups"]["files"]["busy"] is True
        _drain_bg(controller)
        assert controller.view["backups"]["files"]["busy"] is False
        before_usb = len(usb_threads)
        assert measure_ms(lambda: controller.backupFolderTurn(1)) < 16.0
        assert controller.view["backups"]["files"]["filePage"] == 1
        assert len(usb_threads) == before_usb

        assert usb_threads
        assert all(tid != main_tid for tid in usb_threads)


def test_rapid_browse_cancellation_and_idle_lock_ignore_stale_results(
    qt_app: QGuiApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder_a = _make_paged_dir(tmp_path / "folder_a", count=1)
    folder_b = _make_paged_dir(tmp_path / "folder_b", count=2)
    (folder_a / "only_in_a").mkdir()
    (folder_b / "only_in_b").mkdir()

    a_started = threading.Event()
    a_release = threading.Event()
    real_scan_folder = importing.scan_folder

    def gated_scan(folder: Path, **kwargs: Any) -> importing.FolderScan:
        if folder.resolve() == folder_a.resolve():
            a_started.set()
            a_release.wait(timeout=5.0)
        return real_scan_folder(folder, **kwargs)

    monkeypatch.setattr(importing, "_usb_roots", list)
    monkeypatch.setattr("napos.ui.controller.scan_folder", gated_scan)

    with _build_controller(tmp_path) as controller:
        # 1. Rapidly tapping two folders applies only the latest (folder_b)
        controller.go("reports")
        controller.reportShow()
        controller.reportExport()
        _drain_bg(controller)

        controller.reportBrowse(str(folder_a))
        assert a_started.wait(timeout=2.0)
        controller.reportBrowse(str(folder_b))

        # Wait for folder_b to finish while folder_a is still blocked
        deadline = time.monotonic() + 5.0
        while controller.view["reports"]["files"]["busy"]:
            assert time.monotonic() < deadline
            QGuiApplication.processEvents()
            time.sleep(0.005)
        assert controller.view["reports"]["files"]["folder"] == str(folder_b.resolve())
        names = [e["name"] for e in controller.view["reports"]["files"]["entries"]]
        assert "only_in_b/" in names

        # Release stale folder_a scan and confirm it does not overwrite folder_b
        a_release.set()
        _drain_bg(controller)
        assert controller.view["reports"]["files"]["folder"] == str(folder_b.resolve())
        assert controller.view["reports"]["files"]["busy"] is False
        names = [e["name"] for e in controller.view["reports"]["files"]["entries"]]
        assert "only_in_b/" in names
        assert "only_in_a/" not in names

        # 2. Cancelling a chooser during a delayed scan discards the late result
        a_started.clear()
        a_release.clear()
        controller.reportBrowse(str(folder_a))
        assert a_started.wait(timeout=2.0)
        assert controller.view["reports"]["files"]["busy"] is True
        controller.reportCancelExport()
        assert controller.view["reports"]["mode"] == "table"
        a_release.set()
        _drain_bg(controller)
        assert controller.view["reports"]["mode"] == "table"
        assert controller._saving_to is None

        # 3. Leaving Import or locking via idle() during a delayed scan never leaves busy stuck at True
        a_started.clear()
        a_release.clear()
        controller._importer.folder = folder_a.resolve()
        controller.go("import")
        assert a_started.wait(timeout=2.0)
        assert controller.view["importing"]["busy"] is True
        controller.idle()
        assert controller._importer.busy is False
        a_release.set()
        _drain_bg(controller)
        assert controller._importer.busy is False
        assert controller._lock is not None

        # Unlock and leave via go("admin") while a delayed scan is in flight
        for digit in demo.ADMIN_PASSCODE:
            controller.lockKey(digit)
        _unlock_admin(controller)
        controller._lock = None
        a_started.clear()
        a_release.clear()
        controller.importBrowse(str(folder_a))
        assert a_started.wait(timeout=2.0)
        controller.go("admin")
        assert controller.view["screen"] == "admin"
        assert controller._importer.busy is False
        a_release.set()
        _drain_bg(controller)
        assert controller.view["screen"] == "admin"
        assert controller._importer.busy is False
