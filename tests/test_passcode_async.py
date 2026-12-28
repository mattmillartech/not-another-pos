"""Off-UI-thread Argon2id hashing and verification: latency, busy guards, cancellation, and no redundant checks."""

from __future__ import annotations

import os
import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QGuiApplication
from trial import open_past_setup, wait_for_passcode

from napos import demo
from napos.domain.access import Person
from napos.domain.shop import ShopProfile
from napos.services import access
from napos.services.till import open_trial
from napos.ui import controller as controller_mod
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


def test_setup_ok_and_lock_ok_return_quickly_and_run_argon2_off_main_thread(
    qt_app: QGuiApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    main_tid = threading.get_ident()
    hash_threads: list[int] = []
    check_threads: list[int] = []
    db_threads: list[int] = []
    worker_started = threading.Event()
    worker_release = threading.Event()

    real_hash = access.hash_passcode
    real_check = access.check

    def traced_hash(code: str) -> str:
        thread = threading.get_ident()
        assert thread != main_tid
        hash_threads.append(thread)
        worker_started.set()
        assert worker_release.wait(5)
        return real_hash(code)

    def traced_check(people: list[Person], code: str, now: float) -> access.Attempt:
        thread = threading.get_ident()
        assert thread != main_tid
        check_threads.append(thread)
        worker_started.set()
        assert worker_release.wait(5)
        return real_check(people, code, now)

    monkeypatch.setattr(controller_mod, "hash_passcode", traced_hash)
    monkeypatch.setattr(controller_mod, "check", traced_check)

    till = open_trial(tmp_path / "till", demo.PRODUCTS, demo.TAX, demo.people())
    real_put_people = till.store.put_people
    real_finish_setup = till.store.finish_setup

    def traced_put_people(people: object) -> None:
        db_threads.append(threading.get_ident())
        real_put_people(people)  # type: ignore[arg-type]

    def traced_finish_setup(admin: Person, shop: ShopProfile | None = None) -> None:
        db_threads.append(threading.get_ident())
        real_finish_setup(admin, shop)

    monkeypatch.setattr(till.store, "put_people", traced_put_people)
    monkeypatch.setattr(till.store, "finish_setup", traced_finish_setup)

    controller = Controller(till)
    try:
        # 1. First-run setupOk returns immediately while hash_passcode runs on worker thread.
        controller.setupToggleConfirm()
        for digit in "4821":
            controller.setupKey(digit)
        controller.setupOk()
        for digit in "4821":
            controller.setupKey(digit)

        worker_started.clear()
        worker_release.clear()
        controller.setupOk()
        assert worker_started.wait(5)
        assert controller._setup_busy
        assert controller.view["setup"]["dots"] == ""

        worker_release.set()
        wait_for_passcode(controller)
        assert not till.needs_setup
        assert controller.view["screen"] == "start"
        assert len(hash_threads) == 1 and hash_threads[0] != main_tid
        assert db_threads == [main_tid]

        # 2. lockOk returns immediately while check runs on worker thread (even across multiple admins).
        extra_admins = [Person(f"Manager {i}", admin=True, passcode=real_hash(f"900{i}")) for i in range(1, 5)]
        till.keep(extra_admins)
        db_threads.clear()

        controller.start("Alex")
        controller.go("admin")
        for digit in "4821":
            controller.lockKey(digit)

        worker_started.clear()
        worker_release.clear()
        controller.lockOk()
        assert worker_started.wait(5)
        assert controller._lock is not None and controller._lock.busy
        assert controller.view["lock"]["dots"] == ""

        worker_release.set()
        wait_for_passcode(controller)
        assert controller.view["screen"] == "admin"
        assert len(check_threads) == 1 and check_threads[0] != main_tid
        assert db_threads == [main_tid]
    finally:
        worker_release.set()
        _drain_bg(controller)
        till.close()


def test_worker_receives_shallow_copies_and_does_not_mutate_live_people(
    qt_app: QGuiApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = threading.Event()
    release = threading.Event()
    real_check = access.check

    def gated_check(people: list[Person], code: str, now: float) -> access.Attempt:
        result = real_check(people, code, now)
        started.set()
        release.wait(timeout=5.0)
        return result

    monkeypatch.setattr(controller_mod, "check", gated_check)

    controller = Controller()
    controller.start("Alex")
    controller.go("admin")
    live_admin = controller.till.admins()[0]
    assert live_admin.failures == 0

    for digit in "9999":
        controller.lockKey(digit)
    controller.lockOk()

    assert started.wait(timeout=5.0)
    # Worker already ran check() and incremented failures on its copy,
    # but live Till.people must remain untouched until the main-thread callback runs.
    assert live_admin.failures == 0

    release.set()
    wait_for_passcode(controller)
    assert controller.till.admins()[0].failures == 1


def test_rapid_repeated_taps_during_pending_check_run_once_and_increment_failures_once(
    qt_app: QGuiApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = threading.Event()
    release = threading.Event()
    calls = 0
    real_check = access.check

    def slow_check(people: list[Person], code: str, now: float) -> access.Attempt:
        nonlocal calls
        calls += 1
        started.set()
        release.wait(timeout=5.0)
        return real_check(people, code, now)

    monkeypatch.setattr(controller_mod, "check", slow_check)

    controller = Controller()
    controller.start("Alex")
    controller.go("admin")

    for digit in "9999":
        controller.lockKey(digit)
    controller.lockOk()
    assert started.wait(timeout=5.0)

    # Rapid overlapping taps while busy must all be ignored.
    controller.lockKey("1")
    controller.lockKey("2")
    controller.lockBack()
    controller.lockOk()
    controller.lockOk()
    assert controller._lock is not None and controller._lock.entry == ""

    release.set()
    wait_for_passcode(controller)

    assert calls == 1
    assert controller.till.admins()[0].failures == 1
    assert controller.view["lock"]["message"] == "Wrong passcode."


def test_setup_busy_rejects_overlapping_inputs(
    qt_app: QGuiApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = threading.Event()
    release = threading.Event()
    calls = 0
    real_hash = access.hash_passcode

    def slow_hash(code: str) -> str:
        nonlocal calls
        calls += 1
        started.set()
        release.wait(timeout=5.0)
        return real_hash(code)

    monkeypatch.setattr(controller_mod, "hash_passcode", slow_hash)

    till = open_trial(tmp_path / "till", demo.PRODUCTS, demo.TAX, demo.people())
    controller = Controller(till)
    try:
        controller.setupToggleConfirm()
        for _ in range(2):
            for digit in "4821":
                controller.setupKey(digit)
            controller.setupOk()

        assert started.wait(timeout=5.0)
        assert controller._setup_busy

        controller.setupToggleConfirm()
        controller.setupKey("5")
        controller.setupBack()
        controller.setupOk()
        assert controller._setup_confirmed is True
        assert controller._setup_entry == ""

        release.set()
        wait_for_passcode(controller)

        assert calls == 1
        assert not till.needs_setup
        assert controller.view["screen"] == "start"
    finally:
        till.close()


def test_lock_cancel_discards_late_callback_for_admin_unlock_and_gated_action(
    qt_app: QGuiApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = threading.Event()
    release = threading.Event()
    real_check = access.check

    def slow_check(people: list[Person], code: str, now: float) -> access.Attempt:
        result = real_check(people, code, now)
        started.set()
        release.wait(timeout=5.0)
        return result

    monkeypatch.setattr(controller_mod, "check", slow_check)

    # 1. Cancel while unlocking an admin screen.
    controller = Controller()
    controller.start("Alex")
    controller.go("admin")
    for digit in demo.ADMIN_PASSCODE:
        controller.lockKey(digit)
    controller.lockOk()
    assert started.wait(timeout=5.0)

    controller.lockCancel()
    assert controller._lock is None

    release.set()
    _drain_bg(controller)
    assert controller.view["screen"] == "sell"
    assert not controller._elevated

    # 2. Cancel while approving a gated drawer action.
    started.clear()
    release.clear()
    controller.openDrawer("no_sale")
    controller.drawerReason("Make change")
    controller.drawerConfirm()
    assert controller._lock is not None

    for digit in demo.ADMIN_PASSCODE:
        controller.lockKey(digit)
    controller.lockOk()
    assert started.wait(timeout=5.0)

    controller.lockCancel()
    assert controller._lock is None

    release.set()
    _drain_bg(controller)
    assert controller._drawer_action is not None and not controller._drawer_action.done
    assert controller.till.store.db.execute("SELECT count(*) FROM cash_drawer_event").fetchone()[0] == 0


@pytest.mark.parametrize("cancel", [True, False])
def test_pending_check_preserves_failures_and_rejects_changed_accounts(
    qt_app: QGuiApplication, monkeypatch: pytest.MonkeyPatch, cancel: bool
) -> None:
    started = threading.Event()
    release = threading.Event()
    real_check = access.check

    def delayed_check(people: list[Person], code: str, now: float) -> access.Attempt:
        result = real_check(people, code, now)
        started.set()
        release.wait(timeout=5)
        return result

    monkeypatch.setattr(controller_mod, "check", delayed_check)
    controller = Controller()
    try:
        controller.start("Alex")
        controller.go("admin")
        for digit in "0000" if cancel else demo.ADMIN_PASSCODE:
            controller.lockKey(digit)
        controller.lockOk()
        assert started.wait(timeout=5)
        if cancel:
            controller.lockCancel()
        else:
            owner = controller.till.admins()[0]
            controller.till.keep([replace(owner, passcode="")])
        release.set()
        _drain_bg(controller)
        assert not controller._elevated
        assert controller.till.admins()[0].failures == int(cancel)
        if not cancel:
            assert "Passcode settings changed" in controller.view["lock"]["message"]
    finally:
        release.set()
        _drain_bg(controller)
        controller.close()
        controller.till.close()


def test_set_passcode_during_gated_action_hashes_once_and_runs_zero_checks(
    qt_app: QGuiApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hash_calls = 0
    check_calls = 0
    real_hash = access.hash_passcode
    real_check = access.check

    def counted_hash(code: str) -> str:
        nonlocal hash_calls
        hash_calls += 1
        return real_hash(code)

    def counted_check(people: list[Person], code: str, now: float) -> access.Attempt:
        nonlocal check_calls
        check_calls += 1
        return real_check(people, code, now)

    monkeypatch.setattr(controller_mod, "hash_passcode", counted_hash)
    monkeypatch.setattr(controller_mod, "check", counted_check)
    monkeypatch.setattr(access, "check", counted_check)

    # open_past_setup leaves the admin with no passcode so _ask_admin opens Lock("set", ...).
    till, _ = open_past_setup(tmp_path / "till")
    controller = Controller(till)
    try:
        controller.start("Alex")
        controller.openDrawer("no_sale")
        controller.drawerReason("Make change")
        controller.drawerConfirm()
        assert controller._lock is not None and controller._lock.kind == "set"

        for _ in range(2):
            for digit in "5678":
                controller.lockKey(digit)
            controller.lockOk()
        wait_for_passcode(controller)

        assert hash_calls == 1
        assert check_calls == 0
        assert till.admins()[0].passcode
        assert controller._drawer_action is not None and "recorded" in controller._drawer_action.done
        row = till.store.db.execute("SELECT authorised_by FROM cash_drawer_event").fetchone()
        assert row == (till.admins()[0].name,)
    finally:
        till.close()


def test_lock_cancel_during_set_passcode_discards_late_hash(
    qt_app: QGuiApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = threading.Event()
    release = threading.Event()
    real_hash = access.hash_passcode

    def slow_hash(code: str) -> str:
        hashed = real_hash(code)
        started.set()
        release.wait(timeout=5.0)
        return hashed

    monkeypatch.setattr(controller_mod, "hash_passcode", slow_hash)

    till, _ = open_past_setup(tmp_path / "till")
    controller = Controller(till)
    try:
        controller.start("Alex")
        controller.go("admin")
        assert controller._lock is not None and controller._lock.kind == "set"

        for _ in range(2):
            for digit in "5678":
                controller.lockKey(digit)
            controller.lockOk()

        assert started.wait(timeout=5.0)
        controller.lockCancel()
        assert controller._lock is None

        release.set()
        _drain_bg(controller)
        assert not till.admins()[0].passcode
        assert controller.view["screen"] == "sell"
        assert not controller._elevated
    finally:
        till.close()
