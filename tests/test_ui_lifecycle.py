"""UI background pool bounds, cancellation tokens, timer cleanup, and unified shutdown."""

from __future__ import annotations

import ast
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import QCoreApplication, QUrl
from PySide6.QtGui import QGuiApplication
from trial import open_past_setup

from napos import __main__ as start
from napos.domain.scale import ScaleSimulator
from napos.services import backups
from napos.ui import backing_up
from napos.ui.controller import BG_WORKERS, Controller, demo_till
from napos.ui.window import make_view

UI_DIR = Path(__file__).resolve().parents[1] / "src" / "napos" / "ui"


def _pump_until(condition: Any, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "timed out waiting for UI condition"
        QCoreApplication.processEvents()
        time.sleep(0.005)


def test_no_raw_threading_thread_in_ui_package() -> None:
    offenders: list[str] = []
    for path in sorted(UI_DIR.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if (isinstance(func, ast.Attribute) and func.attr == "Thread") or (
                isinstance(func, ast.Name) and func.id == "Thread"
            ):
                offenders.append(f"{path.name}:{node.lineno}")
    assert offenders == [], f"Raw threading.Thread usage found in src/napos/ui/: {offenders}"


def test_bg_executor_bounds_concurrent_workers(qt_app: QGuiApplication) -> None:
    assert qt_app
    controller = Controller(demo_till())
    main_tid = threading.get_ident()
    lock = threading.Lock()
    active = 0
    max_active = 0
    threads_seen: set[int] = set()
    completed: list[int] = []
    release = threading.Event()
    workers_full = threading.Event()

    def make_work(index: int) -> Any:
        def work() -> int:
            nonlocal active, max_active
            with lock:
                active += 1
                max_active = max(max_active, active)
                threads_seen.add(threading.get_ident())
                if active >= BG_WORKERS:
                    workers_full.set()
            assert release.wait(5.0)
            with lock:
                active -= 1
            return index

        return work

    try:
        total = BG_WORKERS * 2
        for index in range(total):
            controller._run_off_thread(make_work(index), lambda result, _err: completed.append(result))
        assert workers_full.wait(5.0)
        # Give any extra thread a brief moment to prove concurrency stays capped.
        time.sleep(0.02)
        assert max_active == BG_WORKERS
        release.set()
        _pump_until(lambda: len(completed) == total)
        assert sorted(completed) == list(range(total))
        assert main_tid not in threads_seen
        assert len(threads_seen) <= BG_WORKERS
    finally:
        release.set()
        controller.close()


def test_sync_fallback_runs_when_no_qcoreapplication(monkeypatch: pytest.MonkeyPatch) -> None:
    controller = Controller(demo_till())
    monkeypatch.setattr(QCoreApplication, "instance", staticmethod(lambda: None))
    called: list[tuple[Any, Exception | None]] = []
    try:
        controller._run_off_thread(lambda: "sync-ok", lambda res, err: called.append((res, err)))
        assert called == [("sync-ok", None)]
        assert not controller._bg_callbacks
    finally:
        controller.close()


def test_cancelled_job_skips_execution_and_post_close_signal_is_ignored(qt_app: QGuiApplication) -> None:
    assert qt_app
    controller = Controller(demo_till())
    release = threading.Event()
    started = threading.Event()
    executed: list[str] = []
    callbacks: list[tuple[Any, Exception | None]] = []

    try:
        # Fill all BG_WORKERS slots so a queued job can be cancelled before it starts.
        for index in range(BG_WORKERS):
            controller._run_off_thread(
                lambda i=index: (started.set() if i == 0 else None, release.wait(5.0))[1],
                lambda _res, _err: None,
            )
        assert started.wait(5.0)

        cancel_token = threading.Event()
        controller._run_off_thread(
            lambda: executed.append("should-not-run"),
            lambda res, err: callbacks.append((res, err)),
            cancel=cancel_token,
        )
        cancel_token.set()

        # Register a pending callback and then close before emitting a late signal.
        late_job_id = controller._bg_seq + 1
        controller._bg_callbacks[late_job_id] = lambda res, err: callbacks.append((res, err))

        release.set()
        _pump_until(lambda: len(controller._bg_callbacks) == 1)  # only our synthetic late_job_id remains
        assert executed == []
        assert callbacks == []

        controller.close()
        assert controller._closed is True
        assert controller._bg_callbacks == {}
        assert controller._bg_jobs == {}

        # Late _bg.done emissions after close execute zero callbacks and raise zero exceptions.
        controller._bg.done.emit(late_job_id, "late-result", None)
        controller._on_bg_done(late_job_id, "late-result", None)
        QCoreApplication.processEvents()
        assert callbacks == []

        # Submitting new work after close is a safe no-op.
        assert controller._run_off_thread(lambda: executed.append("post-close"), lambda _r, _e: None) is None
        assert executed == []
    finally:
        release.set()
        controller.close()


def test_controller_close_stops_all_timers_shuts_down_executors_and_is_idempotent(
    qt_app: QGuiApplication, tmp_path: Path
) -> None:
    assert qt_app
    till, _ = open_past_setup(tmp_path / "till")
    scale = ScaleSimulator(live=True)
    controller = Controller(till, scale=scale)
    try:
        controller._idle.start()
        controller._poll.start()
        controller._agent_poll.start()
        controller._backup_timer.start()
        assert controller._idle.isActive()
        assert controller._poll.isActive()
        assert controller._agent_poll.isActive()
        assert controller._backup_timer.isActive()

        controller._bg_callbacks[999] = lambda _r, _e: None

        view = make_view(controller, mode="trial")
        view._teardown()
        assert not controller._idle.isActive()
        assert not controller._poll.isActive()
        assert not controller._agent_poll.isActive()
        assert not controller._backup_timer.isActive()

        # Restart timers to verify close() itself stops all four even if _teardown wasn't called.
        controller._idle.start()
        controller._poll.start()
        controller._agent_poll.start()
        controller._backup_timer.start()

        controller.close()
        assert controller._closed is True
        assert not controller._idle.isActive()
        assert not controller._poll.isActive()
        assert not controller._agent_poll.isActive()
        assert not controller._backup_timer.isActive()
        assert controller._bg_callbacks == {}
        assert controller._bg_jobs == {}

        # All managed executors have been shut down.
        for executor in (controller._bg_executor, controller._backup_executor, controller._drawer_executor):
            with pytest.raises(RuntimeError):
                executor.submit(lambda: None)

        # Calling close() a second time is a safe no-op.
        controller.close()
    finally:
        controller.close()
        till.close()


def test_backup_shutdown_cancels_queued_last_copy_on_timeout(
    qt_app: QGuiApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert qt_app
    till, _ = open_past_setup(tmp_path / "till")
    assert till.backups is not None
    usb = tmp_path / "usb"
    usb.mkdir()
    folder = backups.prepare(usb, till.backups.till_folder, till.backups.till_id())
    till.backups.chosen(folder, 1_000.0)

    first_started = threading.Event()
    release_first = threading.Event()
    snapshot_calls: list[float] = []
    real_snapshot = backups.snapshot

    def fake_snapshot(database: Path, key: bytes, target: Path, when: float) -> None:
        snapshot_calls.append(when)
        if len(snapshot_calls) == 1:
            first_started.set()
            release_first.wait(5.0)
            return
        real_snapshot(database, key, target, when)

    monkeypatch.setattr(backups, "snapshot", fake_snapshot)
    monkeypatch.setattr(backing_up, "CLOSE_WAIT", 0.02)

    controller = Controller(till)
    controller.now = lambda: 2_000.0

    try:
        # Controller.__init__ triggers the initial due backup on _backup_executor.
        assert first_started.wait(5.0)

        # Closing queues _take_last_copy behind the stuck backup; after CLOSE_WAIT it times out,
        # cooperatively cancels the queued final backup, and returns without hanging.
        controller.now = lambda: 2_060.0
        controller.close()
        assert controller._backup_timed_out is True
    finally:
        release_first.set()
        till.close()

    # Give the unblocked first worker a moment to exit and verify the cancelled last copy never ran.
    time.sleep(0.05)
    assert len(snapshot_calls) == 1


@pytest.mark.parametrize("fail_in_exec", [False, True])
def test_main_closes_controller_then_till_and_releases_folder_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fail_in_exec: bool
) -> None:
    order: list[str] = []

    class FakeSignal:
        def connect(self, callback: object) -> None:
            pass

    class FakeApp:
        def __init__(self, argv: list[str]) -> None:
            self.argv = argv
            self.aboutToQuit = FakeSignal()

        def exec(self) -> int:
            order.append("exec")
            if fail_in_exec:
                raise RuntimeError("simulated gui crash")
            return 0

    class FakeView:
        def showMaximized(self) -> None:
            order.append("showMaximized")

        def setSource(self, url: QUrl) -> None:
            order.append(f"setSource:{url.toString()}")

    real_open_till = start.open_till
    real_controller_for = start.controller_for

    def wrapped_open_till(options: start.LaunchOptions) -> Any:
        till = real_open_till(options)
        assert till is not None
        real_close = till.close

        def traced_till_close() -> None:
            order.append("till.close")
            real_close()

        monkeypatch.setattr(till, "close", traced_till_close)
        return till

    def wrapped_controller_for(till: Any, hardware: Any = None) -> Controller:
        controller = real_controller_for(till, hardware)
        real_close = controller.close

        def traced_controller_close() -> None:
            order.append("controller.close")
            real_close()

        monkeypatch.setattr(controller, "close", traced_controller_close)
        return controller

    monkeypatch.setattr(start, "QGuiApplication", FakeApp)
    monkeypatch.setattr(start, "open_till", wrapped_open_till)
    monkeypatch.setattr(start, "controller_for", wrapped_controller_for)
    monkeypatch.setattr(start, "make_view", lambda controller, mode=None: FakeView())

    trial_dir = tmp_path / "trial"
    if fail_in_exec:
        with pytest.raises(RuntimeError, match="simulated gui crash"):
            start.main(["--trial", str(trial_dir)])
    else:
        assert start.main(["--trial", str(trial_dir)]) == 0

    assert order == ["showMaximized", "exec", "setSource:", "controller.close", "till.close"]

    # FolderLock was released cleanly so the trial directory can be reopened immediately.
    reopened = real_open_till(start.LaunchOptions(mode="trial", trial_dir=trial_dir))
    assert reopened is not None
    reopened.close()
