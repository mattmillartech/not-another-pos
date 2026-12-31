"""UI background pool bounds, cancellation tokens, timer cleanup, and unified shutdown."""

from __future__ import annotations

import ast
import gc
import os
import subprocess
import sys
import textwrap
import threading
import time
import weakref
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import QCoreApplication, Qt, QUrl
from PySide6.QtGui import QGuiApplication
from trial import open_past_setup, wait_for_passcode

from napos import __main__ as start
from napos import demo
from napos.domain.scale import ScaleSimulator
from napos.services import backups
from napos.services.till import open_trial
from napos.ui import backing_up
from napos.ui import controller as controller_mod
from napos.ui.controller import BG_WORKERS, Controller, demo_till
from napos.ui.window import make_view
from napos.ui.workers import DaemonPool

UI_DIR = Path(__file__).resolve().parents[1] / "src" / "napos" / "ui"


def _pump_until(condition: Any, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "timed out waiting for UI condition"
        QCoreApplication.processEvents()
        time.sleep(0.005)


def test_no_raw_threading_thread_or_thread_pool_executor_in_ui_package() -> None:
    raw_thread_offenders: list[str] = []
    pool_offenders: list[str] = []
    for path in sorted(UI_DIR.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else ""
            if name == "Thread" and path.name != "workers.py":
                raw_thread_offenders.append(f"{path.name}:{node.lineno}")
            if name == "ThreadPoolExecutor":
                pool_offenders.append(f"{path.name}:{node.lineno}")
    assert raw_thread_offenders == [], (
        f"Raw threading.Thread usage found outside workers.py in src/napos/ui/: {raw_thread_offenders}"
    )
    assert pool_offenders == [], f"ThreadPoolExecutor usage found in src/napos/ui/: {pool_offenders}"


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
        controller.backups._backup_timer.start()
        assert controller._idle.isActive()
        assert controller._poll.isActive()
        assert controller._agent_poll.isActive()
        assert controller.backups._backup_timer.isActive()

        controller._bg_callbacks[999] = lambda _r, _e: None

        view = make_view(controller, mode="trial")
        view._teardown()
        assert not controller._idle.isActive()
        assert not controller._poll.isActive()
        assert not controller._agent_poll.isActive()
        assert not controller.backups._backup_timer.isActive()

        # Restart timers to verify close() itself stops all four even if _teardown wasn't called.
        controller._idle.start()
        controller._poll.start()
        controller._agent_poll.start()
        controller.backups._backup_timer.start()

        controller.close()
        assert controller._closed is True
        assert not controller._idle.isActive()
        assert not controller._poll.isActive()
        assert not controller._agent_poll.isActive()
        assert not controller.backups._backup_timer.isActive()
        assert controller._bg_callbacks == {}
        assert controller._bg_jobs == {}

        # All managed executors have been shut down.
        for executor in (
            controller._bg_executor,
            controller._passcode_executor,
            controller._backup_executor,
            controller._drawer_executor,
        ):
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

        def flags(self) -> Qt.WindowType:
            return Qt.WindowType.Window

        def setFlags(self, _flags: Qt.WindowType) -> None:
            pass

        def setSource(self, url: QUrl) -> None:
            order.append(f"setSource:{url.toString()}")

    real_open_till = start.open_till
    real_controller_for = start.controller_for

    def wrapped_open_till(options: start.LaunchOptions) -> Any:
        till = real_open_till(options)
        assert till is not None
        real_close = till.close

        def traced_till_close(*, before_unlock=None) -> None:
            order.append("till.close")
            real_close(before_unlock=before_unlock)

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


def test_passcode_sign_in_does_not_stall_when_bg_pool_is_saturated_and_close_is_bounded(
    qt_app: QGuiApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert qt_app
    monkeypatch.setattr(controller_mod, "BG_CLOSE_WAIT", 0.05)
    controller = Controller(demo_till())
    release = threading.Event()
    started_lock = threading.Lock()
    started_count = 0
    all_stuck = threading.Event()

    def stuck_work() -> None:
        nonlocal started_count
        with started_lock:
            started_count += 1
            if started_count >= BG_WORKERS:
                all_stuck.set()
        release.wait(10.0)

    try:
        for _ in range(BG_WORKERS):
            controller._run_off_thread(stuck_work, lambda _r, _e: None)
        assert all_stuck.wait(5.0)

        # Even with all BG_WORKERS slots occupied by stuck jobs, passcode sign-in completes promptly.
        controller.start("Alex")
        controller.go("admin")
        for digit in demo.ADMIN_PASSCODE:
            controller.lockKey(digit)
        controller.lockOk()
        wait_for_passcode(controller)
        assert controller._elevated is True
        assert controller.view["screen"] == "admin"

        # Closing while all BG_WORKERS jobs remain stuck is bounded by BG_CLOSE_WAIT.
        before = time.monotonic()
        controller.close()
        elapsed = time.monotonic() - before
        assert elapsed < 2.0
    finally:
        release.set()
        controller.close()


COLD_START_TIMEOUT = 90.0  # allows cold PySide6 startup on busy CI runners
EXIT_TIMEOUT = 10.0
START_POLL_INTERVAL = 0.05


@pytest.mark.parametrize("kind", ["bg", "backup"])
def test_subprocess_exits_in_time_with_hung_job_that_never_returns(tmp_path: Path, kind: str) -> None:
    if kind == "bg":
        script = textwrap.dedent(
            """
            import sys
            import threading
            from pathlib import Path
            from PySide6.QtGui import QGuiApplication
            from napos.ui import controller as controller_mod
            from napos.ui.controller import Controller, demo_till

            app = QGuiApplication(["napos-test"])
            controller_mod.BG_CLOSE_WAIT = 0.05
            controller = Controller(demo_till())
            started = threading.Event()
            never = threading.Event()

            def stuck() -> None:
                started.set()
                never.wait()

            controller._run_off_thread(stuck, lambda _r, _e: None)
            assert started.wait(5.0)
            Path(sys.argv[1]).touch()
            controller.close()
            """
        )
    else:
        till_dir = tmp_path / "till"
        usb_dir = tmp_path / "usb"
        usb_dir.mkdir(parents=True, exist_ok=True)
        till = open_trial(till_dir, demo.PRODUCTS, demo.TAX, demo.people())
        try:
            till.complete_setup("1234")
            assert till.backups is not None
            folder = backups.prepare(usb_dir, till.backups.till_folder, till.backups.till_id())
            till.backups.chosen(folder, 1_000.0)
        finally:
            till.close()

        script = textwrap.dedent(
            f"""
            import sys
            import threading
            from pathlib import Path
            from PySide6.QtGui import QGuiApplication
            from napos import demo
            from napos.services import backups
            from napos.services.till import open_trial
            from napos.ui import backing_up
            from napos.ui import controller as controller_mod
            from napos.ui.controller import Controller

            app = QGuiApplication(["napos-test"])
            till_dir = Path({str(till_dir)!r})
            till = open_trial(till_dir, demo.PRODUCTS, demo.TAX, demo.people())
            assert till.backups is not None

            started = threading.Event()
            never = threading.Event()

            def hung_snapshot(database: Path, key: bytes, target: Path, when: float) -> None:
                started.set()
                never.wait()

            backups.snapshot = hung_snapshot  # type: ignore[assignment]
            backing_up.CLOSE_WAIT = 0.05
            controller_mod.BG_CLOSE_WAIT = 0.05

            controller = Controller(till)
            controller.now = lambda: 2_000.0
            assert started.wait(5.0)
            controller.now = lambda: 2_060.0
            Path(sys.argv[1]).touch()
            controller.close()
            assert controller._backup_timed_out is True
            till.close()
            """
        )

    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen"}
    ready = tmp_path / "closing"
    log = tmp_path / "child.log"
    with (
        log.open("wb") as output,
        subprocess.Popen(
            [sys.executable, "-c", script, str(ready)], env=env, stdout=output, stderr=subprocess.STDOUT
        ) as child,
    ):
        try:
            deadline = time.monotonic() + COLD_START_TIMEOUT
            while not ready.exists() and child.poll() is None:
                if time.monotonic() >= deadline:
                    pytest.fail("Child did not reach shutdown during cold startup")
                time.sleep(START_POLL_INTERVAL)
            child.wait(timeout=EXIT_TIMEOUT)
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()
    assert child.returncode == 0, log.read_text(encoding="utf-8", errors="replace")
    assert ready.exists(), "Child never exercised shutdown"

    if kind == "backup":
        # FolderLock was released cleanly even though the hung backup thread never returned.
        reopened = start.open_till(start.LaunchOptions(mode="trial", trial_dir=tmp_path / "till"))
        assert reopened is not None
        reopened.close()


def test_daemon_pool_idle_worker_releases_call_and_result_references() -> None:
    class _Marker:
        pass

    pool = DaemonPool(max_workers=1, thread_name_prefix="ref-test")
    try:
        captured = _Marker()
        captured_ref = weakref.ref(captured)
        result_ref_holder: list[weakref.ref[_Marker]] = []

        def run_job() -> None:
            nonlocal captured

            def job(arg: _Marker = captured) -> _Marker:
                assert arg is not None
                out = _Marker()
                result_ref_holder.append(weakref.ref(out))
                return out

            future = pool.submit(job)
            _ = future.result(timeout=5.0)

        run_job()
        del captured

        assert len(result_ref_holder) == 1
        result_ref = result_ref_holder[0]

        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            gc.collect()
            if captured_ref() is None and result_ref() is None:
                break
            time.sleep(0.01)

        assert captured_ref() is None
        assert result_ref() is None
    finally:
        pool.shutdown(wait=True, timeout=2.0)


def test_close_shares_single_deadline_across_stuck_pools(
    qt_app: QGuiApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert qt_app
    monkeypatch.setattr(controller_mod, "BG_CLOSE_WAIT", 0.2)
    controller = Controller(demo_till())
    release = threading.Event()
    started = [threading.Event(), threading.Event(), threading.Event()]

    def stuck(flag: threading.Event) -> None:
        flag.set()
        release.wait(10.0)

    wait_calls: list[tuple[str, float | None, float]] = []

    def spy_shutdown(pool: object, name: str) -> None:
        original = pool.shutdown  # type: ignore[attr-defined]

        def wrapped(
            wait: bool = True,
            *,
            cancel_futures: bool = False,
            timeout: float | None = None,
        ) -> None:
            started_at = time.monotonic()
            try:
                original(wait=wait, cancel_futures=cancel_futures, timeout=timeout)
            finally:
                if wait:
                    wait_calls.append((name, timeout, time.monotonic() - started_at))

        monkeypatch.setattr(pool, "shutdown", wrapped)

    try:
        spy_shutdown(controller._drawer_executor, "drawer")
        spy_shutdown(controller._passcode_executor, "passcode")
        spy_shutdown(controller._bg_executor, "bg")

        controller._drawer_executor.submit(stuck, started[0])
        controller._passcode_executor.submit(stuck, started[1])
        controller._bg_executor.submit(stuck, started[2])
        for flag in started:
            assert flag.wait(5.0)

        controller.close()

        # Three stuck pools share one BG_CLOSE_WAIT deadline rather than each receiving a fresh full timeout.
        assert not release.is_set()
        assert wait_calls
        first_pool, first_timeout, first_elapsed = wait_calls[0]
        assert first_pool == "drawer"
        assert first_timeout is not None
        assert 0 < first_timeout <= controller_mod.BG_CLOSE_WAIT
        for _pool, timeout, _elapsed in wait_calls[1:]:
            assert timeout is not None
            assert 0 < timeout < controller_mod.BG_CLOSE_WAIT
            assert timeout <= max(0.0, first_timeout - first_elapsed) + 1e-6
    finally:
        release.set()
        controller.close()
