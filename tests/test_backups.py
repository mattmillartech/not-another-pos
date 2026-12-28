"""Automatic backups: when one is taken, what is kept, and what the till says when it cannot."""

from __future__ import annotations

import os
import shutil
import threading
import time
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication
from PySide6.QtGui import QGuiApplication
from sqlcipher3 import dbapi2 as sqlcipher  # type: ignore[import-untyped]
from trial import open_past_setup
from ui_helpers import admin

from napos.data.database import check_copy
from napos.data.keys import read_key
from napos.domain.sale import Sale
from napos.services import backups
from napos.services.till import Till
from napos.ui.controller import Controller, demo_till

START = datetime(2026, 3, 14, 10, 0).timestamp()
# rule20-cite: the pause trial.wait_for_passcode already takes between two rounds of Qt events
PUMP = 0.005


def sell(till: Till, number: int, product: str = "bread") -> None:
    sale = Sale(cash_step=till.cash_step, tax=till.tax, methods=till.methods)
    sale.add(till.products[product])
    sale.pay_exact("Cash", sale.due)
    till.complete(f"checkout-{number}", "Alex", sale)


def copies(folder: Path) -> list[Path]:
    return sorted(folder.glob("napos-*.db"))


def working() -> bool:
    """Whether a backup thread is alive: named "backup", or started and not yet renamed."""
    return any(thread.name == "backup" or "(runner)" in thread.name for thread in threading.enumerate())


@pytest.fixture
def till(tmp_path: Path) -> Iterator[Till]:
    opened, _ = open_past_setup(tmp_path / "till")
    yield opened
    opened.close()


# ----- the rules -----


def test_a_snapshot_is_due_after_the_interval_and_retried_sooner_after_a_failure() -> None:
    assert backups.due(None, None, START)
    assert not backups.due(START, None, START + backups.SNAPSHOT_EVERY - 1)
    assert backups.due(START, None, START + backups.SNAPSHOT_EVERY)
    assert not backups.due(None, START, START + backups.RETRY_EVERY - 1)
    assert backups.due(START, START, START + backups.RETRY_EVERY)
    assert backups.due(START, None, START - 60)  # the clock was put back


def test_overdue_without_a_folder_or_a_recent_good_backup() -> None:
    assert backups.overdue(False, START, START)
    assert backups.overdue(True, None, START)
    assert not backups.overdue(True, START, START + backups.OVERDUE_AFTER - 1)
    assert backups.overdue(True, START, START + backups.OVERDUE_AFTER)
    assert backups.overdue(True, START, START - 3600)


def test_rotation_keeps_the_newest_and_the_last_of_each_day() -> None:
    first = datetime(2026, 1, 1, 9, 0)
    per_day = backups.KEEP_SNAPSHOTS // 2 + 1
    names = [
        backups.name_for((first + timedelta(days=day, minutes=10 * copy)).timestamp())
        for day in range(backups.KEEP_DAYS + 5)
        for copy in range(per_day)
    ]
    doomed = set(backups.doomed([*names, "napos-notes.db", "till.db", "sales.csv"], names[-1]))
    kept = [name for name in names if name not in doomed]
    assert not doomed - set(names)  # nothing the till did not name
    assert kept[-backups.KEEP_SNAPSHOTS :] == names[-backups.KEEP_SNAPSHOTS :]
    closing = names[per_day - 1 :: per_day]
    assert [name for name in closing if name in doomed] == closing[: -backups.KEEP_DAYS]
    older = [name for name in kept if name < names[-backups.KEEP_SNAPSHOTS]]
    assert set(older) <= set(closing)


def test_rotation_never_removes_the_copy_just_made_when_the_clock_is_behind() -> None:
    newer = [backups.name_for(START + 86400 * 40 + 60 * copy) for copy in range(backups.KEEP_SNAPSHOTS)]
    made = backups.name_for(START)
    days = [backups.name_for(START + 86400 * day) for day in range(1, backups.KEEP_DAYS + 1)]
    assert made not in backups.doomed([*newer, *days, made], made)


# ----- the copies -----


def test_a_copy_reads_back_with_the_key_and_the_key_is_never_copied(till: Till, tmp_path: Path) -> None:
    assert till.backups is not None
    sell(till, 1)
    folder = backups.prepare(tmp_path, till.backups.till_folder, "abc123")
    assert folder == tmp_path / "napos-backups-abc123"
    till.backups.chosen(folder)
    till.backups.job(START)()
    (copy,) = folder.iterdir()
    assert copy.name == backups.name_for(START)
    assert check_copy(copy, read_key(tmp_path / "till" / "till.key"))[0] > 0
    assert (tmp_path / "till" / "till.key").read_bytes() not in copy.read_bytes()


def test_a_copy_taken_while_selling_is_one_moment_of_the_ledger(till: Till, tmp_path: Path) -> None:
    assert till.backups is not None
    for number in range(150):
        sell(till, number)
    till.backups.chosen(backups.prepare(tmp_path, till.backups.till_folder, "abc123"))
    jobs = [till.backups.job(START + turn) for turn in range(5)]
    failures: list[BaseException] = []

    def copy_often() -> None:
        try:
            for job in jobs:
                job()
        except BaseException as error:  # noqa: BLE001
            failures.append(error)

    worker = threading.Thread(target=copy_often, daemon=True)
    worker.start()
    number = 1000
    while worker.is_alive() and number < 3000:  # the till goes on selling for as long as the copies take
        sell(till, number)
        number += 1
    worker.join()  # rule20-signal: the thread exits when its five copies are done; its errors are collected
    assert not failures and number > 1000
    key = read_key(tmp_path / "till" / "till.key")
    assert till.backups.folder is not None
    for copy in copies(till.backups.folder):
        db = sqlcipher.connect(str(copy))
        db.execute(f"PRAGMA key = \"x'{key.hex()}'\"")
        unmatched = db.execute(
            "SELECT count(*) FROM sale WHERE total <>"
            " (SELECT coalesce(sum(applied), 0) FROM payment WHERE sale_id = sale.id)"
            " OR id NOT IN (SELECT sale_id FROM sale_line)"
        ).fetchone()[0]
        db.close()
        assert unmatched == 0


def test_a_drive_that_is_not_there_is_an_error_and_is_not_made_again(till: Till, tmp_path: Path) -> None:
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, "abc123")
    till.backups.chosen(folder)
    shutil.rmtree(folder)
    with pytest.raises(backups.NotConnected, match="not connected"):
        till.backups.job(START)()
    assert not folder.exists()


def test_the_tills_own_folder_is_refused(till: Till, tmp_path: Path) -> None:
    assert till.backups is not None
    for folder in (tmp_path / "till", tmp_path / "till" / "agent"):
        folder.mkdir(exist_ok=True)
        with pytest.raises(ValueError, match="other than the till's own"):
            backups.prepare(folder, till.backups.till_folder, "abc123")


def test_a_half_copy_left_by_a_power_cut_is_removed(till: Till, tmp_path: Path) -> None:
    assert till.backups is not None
    folder = backups.prepare(tmp_path, till.backups.till_folder, "abc123")
    till.backups.chosen(folder)
    left = folder / f"{backups.name_for(START - 7200)}.partial-0123abcd"
    left.write_bytes(b"half")
    till.backups.job(START)()
    assert not left.exists() and len(copies(folder)) == 1


# ----- the screens -----


class Screens:
    def __init__(self, till: Till) -> None:
        self.clock = START
        self.app = Controller(till)
        self.app.now = lambda: self.clock

    @property
    def view(self) -> dict[str, Any]:
        return cast(dict[str, Any], self.app.view)

    def settle(self) -> None:
        # rule20-signal: ends when the result is in; fails if the worker thread has exited without delivering one
        while self.app.backup_running:
            jobs, alive = self.app._bg_seq, working()
            QCoreApplication.processEvents()
            # With no worker alive, its result was already queued and has just been delivered. That ends
            # the backup, or its callback started the next job, as choosing a folder does for the first copy.
            delivered = not self.app.backup_running or self.app._bg_seq != jobs
            assert alive or delivered, "the backup thread ended with no result"
            time.sleep(PUMP)

    def tick(self, after: float = 0) -> None:
        self.clock += after
        self.app.tickBackups()
        self.settle()

    def choose(self, folder: Path) -> None:
        admin(self.app, "backups")
        self.app.backupChoose()
        self.app.backupBrowse(str(folder))
        self.app.backupUseHere()
        self.settle()


@pytest.fixture
def screens(till: Till) -> Iterator[Screens]:
    assert QGuiApplication.instance() or QGuiApplication([])
    made = Screens(till)
    made.settle()
    yield made
    made.settle()
    made.app.close()


def test_the_demo_has_nothing_to_back_up_and_says_nothing() -> None:
    till = demo_till()
    app = Controller(till)
    assert till.backups is None and cast(dict[str, Any], app.view)["backupWarning"] == ""
    app.close()


def test_a_trial_warns_until_a_folder_is_chosen_and_a_copy_is_good(screens: Screens, tmp_path: Path) -> None:
    assert screens.view["backupWarning"] == "NO BACKUP SET UP"
    usb = tmp_path / "usb"
    usb.mkdir()
    screens.choose(usb)
    assert screens.view["backupWarning"] == ""
    shown = screens.view["backups"]
    assert shown["lastGood"] == "14 Mar 2026, 10:00" and not shown["error"]
    assert len(copies(Path(shown["folder"]))) == 1


def test_copies_follow_the_interval(screens: Screens, tmp_path: Path) -> None:
    screens.choose(tmp_path)
    folder = Path(screens.view["backups"]["folder"])
    screens.tick(after=backups.SNAPSHOT_EVERY - 1)
    assert len(copies(folder)) == 1
    screens.tick(after=1)
    assert len(copies(folder)) == 2


def test_the_copy_is_made_off_the_screen_thread_and_selling_goes_on(
    screens: Screens, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    screens.choose(tmp_path)
    real, released = backups.backup, threading.Event()
    threads: list[threading.Thread] = []

    def slow(*arguments: Any, **options: Any) -> None:
        threads.append(threading.current_thread())
        released.wait()  # rule20-signal: an event the test sets in its finally block; the thread is a daemon
        real(*arguments, **options)

    monkeypatch.setattr(backups, "backup", slow)
    screens.clock += backups.SNAPSHOT_EVERY
    try:
        screens.app.tickBackups()
        screens.app.tickBackups()  # one at a time
        sell(screens.app.till, 1)
        assert screens.app.backup_running
    finally:
        released.set()
    screens.settle()
    assert len(threads) == 1 and threads[0] is not threading.main_thread()


def test_a_disconnected_drive_shows_the_error_and_is_retried_when_it_is_back(screens: Screens, tmp_path: Path) -> None:
    usb = tmp_path / "usb"
    usb.mkdir()
    screens.choose(usb)
    folder = Path(screens.view["backups"]["folder"])
    away = tmp_path / "pulled-out"
    usb.rename(away)
    screens.tick(after=backups.SNAPSHOT_EVERY)
    assert "not connected" in screens.view["backups"]["error"]
    assert screens.view["backups"]["lastGood"] == "14 Mar 2026, 10:00"
    assert screens.view["backupWarning"] == ""  # the last good one is still recent
    screens.tick(after=backups.OVERDUE_AFTER)
    assert screens.view["backupWarning"] == "BACKUP OVERDUE"
    away.rename(usb)
    screens.tick(after=backups.RETRY_EVERY)
    assert screens.view["backupWarning"] == "" and not screens.view["backups"]["error"]
    assert len(copies(folder)) == 2


def test_the_folder_and_last_good_time_survive_a_restart(screens: Screens, tmp_path: Path) -> None:
    screens.choose(tmp_path)
    folder = screens.view["backups"]["folder"]
    screens.app.till.close()
    reopened, _ = open_past_setup(tmp_path / "till")
    assert reopened.backups is not None
    assert str(reopened.backups.folder) == folder and reopened.backups.last_good == START
    reopened.close()


def test_a_tick_leaves_the_message_alone(screens: Screens, tmp_path: Path) -> None:
    screens.choose(tmp_path)
    screens.app._emit("Something to read.")
    screens.tick(after=backups.SNAPSHOT_EVERY)
    assert screens.view["message"] == "Something to read."


def test_the_backup_screen_needs_the_admin_passcode(screens: Screens) -> None:
    screens.app.backupChoose()
    assert not screens.view["backups"]
    screens.app.go("backups")
    assert screens.view["lock"] and screens.view["screen"] != "backups"
