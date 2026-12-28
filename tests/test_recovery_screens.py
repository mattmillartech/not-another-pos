"""Backup, restore, overdue warnings, recovery key check, and startup recovery wizard."""

from __future__ import annotations

import os
import sqlite3
import stat
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from PySide6.QtCore import QCoreApplication, QThread, QUrl
from PySide6.QtGui import QGuiApplication
from trial import open_past_setup, wait_for_passcode

from napos import __main__ as start
from napos import demo
from napos.data.database import WrongKey, verify_backup
from napos.data.keys import create_key, read_key, recovery_text
from napos.services.access import hash_passcode
from napos.services.till import RecoveryNeeded, SaveFailed, Till, open_trial
from napos.ui.controller import Controller
from napos.ui.window import make_view


def _open_trial(folder: Path, passcode: str = "1234") -> Till:
    till, _ = open_past_setup(folder)
    admin = till.admins()[0]
    till.keep([replace(admin, passcode=hash_passcode(passcode))])
    return till


def _wait(done: object, limit: int = 300) -> None:
    assert callable(done)
    for _ in range(limit):
        for _ in range(5):
            QCoreApplication.processEvents()
        if done():
            return
        QThread.msleep(10)
    raise AssertionError("background task did not finish")


def _enter_lock(controller: Controller, code: str = "1234") -> None:
    for digit in code:
        controller.lockKey(digit)
    controller.lockOk()
    wait_for_passcode(controller)


def _admin(controller: Controller, screen: str = "backup", code: str = "1234") -> None:
    controller.go(screen)
    while controller.view["lock"]:
        _enter_lock(controller, code)


def _sell(controller: Controller, *keys: str) -> None:
    for key in keys:
        controller.tap(key)
    controller.go("pay")
    controller.quickCash(0)
    controller.acceptCash()
    controller.newSale()


def test_backup_runs_off_thread_records_timestamp_clears_warning_and_never_copies_key(tmp_path: Path) -> None:
    app = QGuiApplication.instance() or QGuiApplication([])
    assert app
    data = tmp_path / "till"
    dest = tmp_path / "usb"
    dest.mkdir()
    till = _open_trial(data)
    try:
        controller = Controller(till)
        now = datetime(2026, 6, 15, 14, 0, tzinfo=UTC)
        controller.now = now.timestamp
        till.store.clock = lambda: now.isoformat(timespec="seconds")
        controller.start("Alex")
        _sell(controller, "bread", "coffee")

        # Trial mode with no backup yet shows overdue warning in Sell header
        assert controller.view["backupOverdue"] is True
        assert "Backup overdue" in controller.view["banner"]

        # Navigate Settings -> Backup & restore, pick folder, run backup
        _admin(controller, "settings")
        controller.go("backup")
        assert controller.view["screen"] == "backup"
        controller.backupOpenFolder()
        controller.backupFolderRoot(str(dest))
        controller.backupChooseFolder()
        assert controller.view["backup"]["folder"] == str(dest)

        controller.backupRunNow()
        _wait(lambda: not controller.view["backup"]["busy"])

        b = controller.view["backup"]
        assert b["error"] == ""
        assert b["lastBackupGood"] is True
        assert "Verified encrypted backup saved" in b["notice"]
        assert till.last_backup_at == now.isoformat(timespec="seconds")
        assert till.store.last_backup_at() == now.isoformat(timespec="seconds")

        # Overdue warning clears immediately
        assert controller.view["backupOverdue"] is False
        assert controller.view["banner"] == "TRIAL: saved on this computer"

        # Backup file exists, is verified, and till.key was NEVER copied
        files = list(dest.iterdir())
        assert len(files) == 1
        assert files[0].suffix == ".db"
        assert not (dest / "till.key").exists()
        info = verify_backup(files[0], read_key(data / "till.key"))
        assert info.sales == 1

        # Advancing clock past interval triggers overdue warning with hours
        later = now + timedelta(hours=36)
        controller.now = later.timestamp
        controller.changed.emit()
        assert controller.view["backupOverdue"] is True
        assert controller.view["banner"] == "TRIAL  \u00b7  Backup overdue (36h)"
    finally:
        till.close()


def test_demo_mode_disables_backup_restore_and_suppresses_warning() -> None:
    controller = Controller()
    controller.start("Alex")
    assert controller.view["backupOverdue"] is False
    assert controller.view["banner"] == "DEMO: nothing is saved"

    _admin(controller, "backup")
    b = controller.view["backup"]
    assert b["saves"] is False
    assert b["canBackup"] is False
    assert b["canRestore"] is False
    assert b["canVerify"] is False


def test_restore_requires_passcode_verifies_backup_and_reloads_store(tmp_path: Path) -> None:
    app = QGuiApplication.instance() or QGuiApplication([])
    assert app
    data = tmp_path / "till"
    usb = tmp_path / "usb"
    usb.mkdir()
    till = _open_trial(data)
    try:
        controller = Controller(till)
        controller.start("Alex")
        _sell(controller, "coffee")
        assert till.sale_count() == 1

        # Create a verified backup at 1 sale
        backup_file = till.backup_to(usb)
        # Make a second sale after the backup
        _sell(controller, "bread")
        assert till.sale_count() == 2

        _admin(controller, "backup")
        controller.backupOpenRestore()
        controller.backupRestoreRoot(str(usb))
        controller.backupRestorePick(str(backup_file))
        _wait(lambda: not controller.view["backup"]["busy"])
        assert "1 sale" in controller.view["backup"]["restoreInfo"]
        assert controller.view["backup"]["canConfirmRestore"] is True

        # Confirming asks for admin passcode
        controller.backupConfirmRestore()
        assert controller.view["lock"]

        # Wrong passcode leaves live DB untouched
        _enter_lock(controller, "9999")
        assert controller.view["lock"]["message"] == "Wrong passcode."
        assert till.sale_count() == 2

        # Correct passcode restores cleanly and saves a safety copy
        _enter_lock(controller, "1234")
        assert not controller.view["lock"]
        assert till.sale_count() == 1
        assert "Restored database" in controller.view["backup"]["notice"]
        assert any(p.name.startswith("till.db.before-restore-") for p in data.iterdir())
    finally:
        till.close()


def test_restore_rejects_corrupt_unencrypted_and_wrong_key_backups_safely(tmp_path: Path) -> None:
    app = QGuiApplication.instance() or QGuiApplication([])
    assert app
    data = tmp_path / "till"
    other = tmp_path / "other"
    usb = tmp_path / "usb"
    usb.mkdir()
    till = _open_trial(data)
    other_till = _open_trial(other)
    try:
        controller = Controller(till)
        controller.start("Alex")
        _sell(controller, "coffee")
        assert till.sale_count() == 1

        # 1. Corrupt file
        corrupt = usb / "corrupt.db"
        corrupt.write_bytes(b"not a database at all" * 64)

        # 2. Unencrypted plain SQLite file
        plain = usb / "plain.db"
        conn = sqlite3.connect(str(plain))
        conn.execute("CREATE TABLE sale (id INTEGER PRIMARY KEY)")
        conn.commit()
        conn.close()

        # 3. Encrypted with a different key
        wrong_key_backup = other_till.backup_to(usb)

        _admin(controller, "backup")
        controller.backupOpenRestore()
        controller.backupRestoreRoot(str(usb))

        for bad_file, expected in (
            (corrupt, "wrong key or corrupt"),
            (plain, "not encrypted"),
            (wrong_key_backup, "wrong key or corrupt"),
        ):
            controller.backupRestorePick(str(bad_file))
            _wait(lambda: not controller.view["backup"]["busy"])
            b = controller.view["backup"]
            assert b["canConfirmRestore"] is False
            assert expected in b["error"].lower()
            # Live DB untouched
            assert till.sale_count() == 1
    finally:
        till.close()
        other_till.close()


def test_restore_is_blocked_while_checkout_holds_pending_payments(tmp_path: Path) -> None:
    data = tmp_path / "till"
    usb = tmp_path / "usb"
    usb.mkdir()
    till = _open_trial(data)
    try:
        backup_file = till.backup_to(usb)
        controller = Controller(till)
        controller.start("Alex")
        controller.tap("bread")
        controller.tap("pie")
        controller.go("pay")
        controller.quickCash(500)
        controller.acceptCash()  # part-paid checkout -> saved in pending_checkout and sale.frozen

        assert till.has_pending_checkouts() is True
        with pytest.raises(SaveFailed, match="unfinished checkout"):
            till.restore_from(backup_file, "1234", 0.0)

        _admin(controller, "backup")
        assert controller.view["backup"]["canRestore"] is False
        assert controller.view["backup"]["restoreBlocked"] != ""
    finally:
        till.close()


def test_verify_recovery_key_checks_match_without_exposing_key(tmp_path: Path) -> None:
    data = tmp_path / "till"
    till = _open_trial(data)
    try:
        actual_hex = read_key(data / "till.key").hex().upper()
        wrong_hex = ("0" if actual_hex[0] != "0" else "F") + actual_hex[1:]

        controller = Controller(till)
        controller.start("Alex")
        _admin(controller, "backup")
        controller.backupOpenVerify()
        assert actual_hex not in str(controller.view["backup"])

        for ch in wrong_hex:
            controller.backupVerifyKey(ch)
        controller.backupVerifyCheck()
        assert controller.view["backup"]["verifyMatch"] is False
        assert "does not match" in controller.view["backup"]["verifyResult"]

        controller.backupVerifyClear()
        for ch in actual_hex:
            controller.backupVerifyKey(ch)
        controller.backupVerifyCheck()
        assert controller.view["backup"]["verifyMatch"] is True
        assert "matches" in controller.view["backup"]["verifyResult"]
    finally:
        till.close()


def test_startup_recovery_wizard_recreates_missing_key_and_opens_till(tmp_path: Path) -> None:
    app = QGuiApplication.instance() or QGuiApplication([])
    assert app
    data = tmp_path / "till"
    till = _open_trial(data)
    key_bytes = read_key(data / "till.key")
    recovery_hex = key_bytes.hex().upper()
    controller = Controller(till)
    controller.start("Alex")
    _sell(controller, "coffee")
    till.close()

    # Delete till.key and attempt to open
    (data / "till.key").unlink()
    with pytest.raises(RecoveryNeeded) as exc_info:
        open_trial(data, demo.PRODUCTS, demo.TAX, demo.people())
    err = exc_info.value
    assert err.kind == "missing_key"

    # Launch Controller in recovery mode and load real RecoveryScreen.qml
    rec = Controller(recovery=err)
    view = make_view(rec)
    try:
        assert rec.view["screen"] == "recovery"
        assert rec.view["recovery"]["mode"] == "key"

        # Wrong key fails safely and does not create till.key
        wrong_hex = ("0" if recovery_hex[0] != "0" else "F") + recovery_hex[1:]
        for ch in wrong_hex:
            rec.recoveryKey(ch)
        rec.recoverySubmitKey()
        _wait(lambda: not rec.view["recovery"]["busy"])
        assert not (data / "till.key").exists()
        assert "does not open" in rec.view["recovery"]["error"]

        # Valid 64-hex key recreates till.key with 0o600 and opens the till
        rec.recoveryClear()
        for ch in recovery_hex:
            rec.recoveryKey(ch)
        rec.recoverySubmitKey()
        _wait(lambda: rec.view["screen"] != "recovery")

        assert rec.view["screen"] == "start"
        assert (data / "till.key").exists()
        assert read_key(data / "till.key") == key_bytes
        if os.name != "nt":
            assert stat.S_IMODE((data / "till.key").stat().st_mode) == 0o600
        assert rec.till.sale_count() == 1
    finally:
        view.setSource(QUrl())
        view.close()
        rec.close()


def test_startup_recovery_wizard_restores_missing_db_and_opens_till(tmp_path: Path) -> None:
    app = QGuiApplication.instance() or QGuiApplication([])
    assert app
    data = tmp_path / "till"
    usb = tmp_path / "usb"
    usb.mkdir()
    till = _open_trial(data)
    controller = Controller(till)
    controller.start("Alex")
    _sell(controller, "bread")
    backup_file = till.backup_to(usb)
    till.close()

    # Remove till.db while keeping till.key
    (data / "till.db").unlink()
    with pytest.raises(RecoveryNeeded) as exc_info:
        open_trial(data, demo.PRODUCTS, demo.TAX, demo.people())
    err = exc_info.value
    assert err.kind == "missing_db"

    rec = Controller(recovery=err)
    view = make_view(rec)
    try:
        assert rec.view["screen"] == "recovery"
        assert rec.view["recovery"]["mode"] == "db"
        rec.recoveryRoot(str(usb))
        rec.recoveryPick(str(backup_file))
        rec.recoverySubmitDb()
        _wait(lambda: rec.view["screen"] != "recovery")

        assert rec.view["screen"] == "start"
        assert (data / "till.db").exists()
        assert rec.till.sale_count() == 1
    finally:
        view.setSource(QUrl())
        view.close()
        rec.close()


def test_main_launches_recovery_screen_instead_of_crashing_on_missing_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = QGuiApplication.instance() or QGuiApplication([])
    assert app
    data = tmp_path / "till"
    till = _open_trial(data)
    till.close()
    (data / "till.key").unlink()

    captured: list[Controller] = []

    class FakeView:
        def showMaximized(self) -> None:
            pass

        def setSource(self, _url: object) -> None:
            pass

    def fake_make_view(ctrl: Controller, *, mode: object = None) -> FakeView:
        assert mode == "trial"
        captured.append(ctrl)
        return FakeView()

    monkeypatch.setattr(start, "make_view", fake_make_view)
    monkeypatch.setattr(QGuiApplication, "exec", lambda _self=None: 0)
    code = start.main(["--trial", str(data)])
    assert code == 0
    assert len(captured) == 1
    assert captured[0].view["screen"] == "recovery"
    assert captured[0].view["recovery"]["kind"] == "missing_key"
    captured[0].close()


def test_verify_backup_rejects_wrong_key_directly(tmp_path: Path) -> None:
    data = tmp_path / "till"
    usb = tmp_path / "usb"
    usb.mkdir()
    till = _open_trial(data)
    try:
        backup_file = till.backup_to(usb)
    finally:
        till.close()
    other_key = create_key(tmp_path / "other.key")
    with pytest.raises(WrongKey):
        verify_backup(backup_file, other_key)
    assert recovery_text(other_key)


def test_restore_from_verifies_staged_copy_before_replacing_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from napos.services import till as till_service

    data = tmp_path / "till"
    usb = tmp_path / "usb"
    usb.mkdir()
    till = _open_trial(data)
    try:
        controller = Controller(till)
        controller.start("Alex")
        _sell(controller, "coffee")
        backup_file = till.backup_to(usb)
        _sell(controller, "bread")
        assert till.sale_count() == 2

        real_stage = till_service._stage_file
        staged_paths: list[Path] = []
        verified_paths: list[Path] = []
        real_verify = till_service.verify_backup

        def corrupting_stage(source: Path, folder: Path, name: str) -> Path:
            staged = real_stage(source, folder, name)
            staged_paths.append(staged)
            # Simulate corruption occurring during copy from removable media
            raw = bytearray(staged.read_bytes())
            raw[0] ^= 0xFF
            staged.write_bytes(bytes(raw))
            return staged

        def spy_verify(source: Path, key: bytes) -> object:
            verified_paths.append(source)
            return real_verify(source, key)

        monkeypatch.setattr(till_service, "_stage_file", corrupting_stage)
        monkeypatch.setattr(till_service, "verify_backup", spy_verify)

        with pytest.raises(SaveFailed):
            till.restore_from(backup_file, "1234", 0.0)

        # Must verify the staged copy, not the source file, and clean up the staged file
        assert len(staged_paths) == 1
        assert verified_paths == [staged_paths[0]]
        assert not staged_paths[0].exists()
        # Live database and its sales must remain completely untouched
        assert till.sale_count() == 2
        assert not any(p.name.startswith("till.db.before-restore-") for p in data.iterdir())
    finally:
        till.close()


def test_recover_database_file_verifies_staged_copy_before_replacing_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from napos.services import till as till_service

    data = tmp_path / "till"
    usb = tmp_path / "usb"
    usb.mkdir()
    till = _open_trial(data)
    controller = Controller(till)
    controller.start("Alex")
    _sell(controller, "bread")
    backup_file = till.backup_to(usb)
    till.close()
    (data / "till.db").unlink()

    real_stage = till_service._stage_file
    staged_paths: list[Path] = []
    verified_paths: list[Path] = []
    real_verify = till_service.verify_backup

    def corrupting_stage(source: Path, folder: Path, name: str) -> Path:
        staged = real_stage(source, folder, name)
        staged_paths.append(staged)
        raw = bytearray(staged.read_bytes())
        raw[0] ^= 0xFF
        staged.write_bytes(bytes(raw))
        return staged

    def spy_verify(source: Path, key: bytes) -> object:
        verified_paths.append(source)
        return real_verify(source, key)

    monkeypatch.setattr(till_service, "_stage_file", corrupting_stage)
    monkeypatch.setattr(till_service, "verify_backup", spy_verify)

    with pytest.raises(WrongKey):
        till_service.recover_database_file(data, backup_file)

    assert len(staged_paths) == 1
    assert verified_paths == [staged_paths[0]]
    assert not staged_paths[0].exists()
    assert not (data / "till.db").exists()
