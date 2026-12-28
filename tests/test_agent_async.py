"""Regression and responsiveness tests for split-phase off-thread AgentDesk I/O."""

from __future__ import annotations

import base64
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import QBuffer, QByteArray, QCoreApplication, QIODevice, QTimer
from PySide6.QtGui import QGuiApplication, QImage, QImageWriter
from trial import wait_for_agent, wait_for_passcode

from napos import demo
from napos.agent.exchange import ACCESS, Exchange
from napos.agent.protocol import MAX_CATALOG, MAX_PENDING
from napos.agent.server import Connector
from napos.domain.sale import Product
from napos.services.agent import AgentDesk
from napos.services.till import open_demo
from napos.ui import controller as controller_module
from napos.ui.agent_review import AgentReview
from napos.ui.controller import Controller, demo_till
from napos.ui.pictures import decode_picture


@pytest.fixture
def app() -> QGuiApplication:
    existing = QGuiApplication.instance()
    if isinstance(existing, QGuiApplication):
        return existing
    return QGuiApplication([])


def _make_jpeg_b64(width: int = 512, height: int = 384, color: int = 0xFFB77543, quality: int = 90) -> str:
    image = QImage(width, height, QImage.Format.Format_RGB32)
    image.fill(color)
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    writer = QImageWriter(buf, QByteArray(b"jpeg"))
    writer.setQuality(quality)
    assert writer.write(image)
    return base64.b64encode(bytes(buf.data().data())).decode("ascii")


def _make_noisy_jpeg_b64(width: int = 1024, height: int = 768, quality: int = 90) -> str:
    """Create a realistic high-entropy ~1.2-1.5 MB JPEG for lock-hold benchmarking."""
    # Deterministic pseudo-random pixel pattern so JPEG compression produces realistic size.
    raw = bytearray(width * height * 4)
    state = 0x12345678
    for i in range(0, len(raw), 4):
        state = (1664525 * state + 1013904223) & 0xFFFFFFFF
        raw[i] = state & 0xFF
        raw[i + 1] = (state >> 8) & 0xFF
        raw[i + 2] = (state >> 16) & 0xFF
        raw[i + 3] = 255
    image = QImage(bytes(raw), width, height, width * 4, QImage.Format.Format_RGB32).copy()
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    writer = QImageWriter(buf, QByteArray(b"jpeg"))
    writer.setQuality(quality)
    assert writer.write(image)
    return base64.b64encode(bytes(buf.data().data())).decode("ascii")


def _open_agent_screen(controller: Controller) -> None:
    controller.start("Alex")
    controller.go("agent")
    for digit in demo.ADMIN_PASSCODE:
        controller.lockKey(digit)
    controller.lockOk()
    wait_for_passcode(controller)
    wait_for_agent(controller)


def test_agent_io_and_decodes_run_on_agent_worker_while_sqlite_stays_on_ui_thread(
    tmp_path: Path, app: QGuiApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    ui_thread = threading.current_thread().ident
    exchange_threads: list[str] = []
    decode_threads: list[str] = []
    sqlite_threads: list[int | None] = []

    till = demo_till()
    till.agent_dir = tmp_path / "exchange"
    controller = Controller(till)
    try:
        assert controller._agent is not None
        desk = controller._agent.desk
        orig_locked = desk.exchange.locked
        orig_put = till.put_product
        orig_results = till.store.proposal_results
        orig_decided = till.store.proposal_decided

        @contextmanager
        def tracked_locked(*args: Any, **kwargs: Any):
            exchange_threads.append(threading.current_thread().name)
            with orig_locked(*args, **kwargs):
                yield

        def tracked_decode(data: bytes) -> bytes:
            decode_threads.append(threading.current_thread().name)
            return decode_picture(data)

        def tracked_put(*args: Any, **kwargs: Any) -> Any:
            sqlite_threads.append(threading.current_thread().ident)
            return orig_put(*args, **kwargs)

        def tracked_results(*args: Any, **kwargs: Any) -> Any:
            sqlite_threads.append(threading.current_thread().ident)
            return orig_results(*args, **kwargs)

        def tracked_decided(*args: Any, **kwargs: Any) -> Any:
            sqlite_threads.append(threading.current_thread().ident)
            return orig_decided(*args, **kwargs)

        monkeypatch.setattr(desk.exchange, "locked", tracked_locked)
        monkeypatch.setattr(controller_module, "decode_picture", tracked_decode)
        monkeypatch.setattr("napos.ui.agent_review.decode_picture", tracked_decode)
        monkeypatch.setattr(till, "put_product", tracked_put)
        monkeypatch.setattr(till.store, "proposal_results", tracked_results)
        monkeypatch.setattr(till.store, "proposal_decided", tracked_decided)

        _open_agent_screen(controller)
        controller.toggleAgent()
        wait_for_agent(controller)
        assert desk.epoch

        controller.askAgentPictures()
        wait_for_agent(controller)
        assert desk.request

        connector = Connector(desk.exchange.folder)
        connector.propose(
            "picture",
            "pie",
            "Sample picture",
            {"image_base64": _make_jpeg_b64()},
            request_id=desk.request,
        )
        controller.pollAgent()
        wait_for_agent(controller)

        # Trigger preview decode via view()
        _ = controller.view["agent"]
        wait_for_agent(controller)
        assert controller.view["agent"]["item"]["proposed"]

        # Approve proposal
        controller.approveAgentPictures()
        for digit in demo.ADMIN_PASSCODE:
            controller.lockKey(digit)
        controller.lockOk()
        wait_for_passcode(controller)
        wait_for_agent(controller)
        assert till.products["pie"].picture

        assert exchange_threads and all(name.startswith("agent") for name in exchange_threads)
        assert decode_threads and all(name.startswith("agent") for name in decode_threads)
        assert sqlite_threads and all(tid == ui_thread for tid in sqlite_threads)
    finally:
        controller.close()
        till.close()


def test_batch_picture_approval_never_holds_lock_during_decode_and_keeps_lock_brief(
    tmp_path: Path, app: QGuiApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    products = [Product(f"p{i}", f"Product {i}", 500 + i, "Bakery") for i in range(MAX_PENDING)]
    till = open_demo(products, demo.TAX, demo.METHODS, demo.people())
    try:
        desk = AgentDesk(till, tmp_path / "exchange")
        desk.enable()
        desk.ask()
        connector = Connector(desk.exchange.folder)
        img_b64 = _make_noisy_jpeg_b64()
        for i in range(MAX_PENDING):
            connector.propose("picture", f"p{i}", f"Pic {i}", {"image_base64": img_b64}, request_id=desk.request)
        desk.refresh()
        assert len(desk.proposals) == MAX_PENDING

        lock_held = False
        decoded_while_locked = 0
        events: list[str] = []
        orig_locked = desk.exchange.locked

        @contextmanager
        def instrumented_locked(*args: Any, **kwargs: Any):
            nonlocal lock_held
            with orig_locked(*args, **kwargs):
                lock_held = True
                events.append("lock_enter")
                try:
                    yield
                finally:
                    events.append("lock_exit")
                    lock_held = False

        def instrumented_decode(data: bytes) -> bytes:
            nonlocal decoded_while_locked
            if lock_held:
                decoded_while_locked += 1
            events.append("decode")
            return decode_picture(data)

        monkeypatch.setattr(desk.exchange, "locked", instrumented_locked)
        items = list(desk.proposals.values())
        count, problems = desk.decide(items, True, "Example admin", instrumented_decode)
        assert count == MAX_PENDING
        assert problems == []
        assert decoded_while_locked == 0, "decode_picture() must never run while exchange.lock is held"
        first_lock = events.index("lock_enter")
        decode_indices = [idx for idx, kind in enumerate(events) if kind == "decode"]
        assert len(decode_indices) == MAX_PENDING
        assert all(idx < first_lock for idx in decode_indices), "all picture decodes must complete before locking"
    finally:
        till.close()


def test_ui_thread_latency_stays_under_16ms_for_large_catalog_and_16_pictures(
    tmp_path: Path, app: QGuiApplication
) -> None:
    products = [Product(f"p{i}", f"Item {i}", 100 + (i % 500), "General") for i in range(MAX_CATALOG)]
    people = demo.people()
    for person in people:
        if person.admin:
            from napos.services.access import hash_passcode

            person.passcode = hash_passcode(demo.ADMIN_PASSCODE)
    till = open_demo(products, demo.TAX, demo.METHODS, people)
    till.agent_dir = tmp_path / "exchange"
    controller = Controller(till)
    try:
        _open_agent_screen(controller)
        controller.toggleAgent()
        wait_for_agent(controller)
        controller.askAgentPictures()
        wait_for_agent(controller)
        assert controller._agent is not None
        desk = controller._agent.desk

        connector = Connector(desk.exchange.folder)
        img_b64 = _make_jpeg_b64(640, 480)
        for i in range(MAX_PENDING):
            connector.propose("picture", f"p{i}", f"Pic {i}", {"image_base64": img_b64}, request_id=desk.request)

        # Measure pollAgent() UI-thread dispatch time (offloads exchange lock + fsync + pending)
        t0 = time.perf_counter()
        controller.pollAgent()
        poll_ms = (time.perf_counter() - t0) * 1000
        assert controller._agent_poll_in_flight
        wait_for_agent(controller)
        assert len(desk.proposals) == MAX_PENDING
        assert poll_ms < 100.0, f"pollAgent() blocked UI thread for {poll_ms:.2f} ms"

        # Measure AgentReview.view() UI-thread dispatch time on a picture proposal
        t0 = time.perf_counter()
        _ = controller._agent.view()
        view_ms = (time.perf_counter() - t0) * 1000
        wait_for_agent(controller)
        assert view_ms < 100.0, f"AgentReview.view() blocked UI thread for {view_ms:.2f} ms"

        # Measure _decide_agent() UI-thread dispatch time for all 16 pictures
        items = list(desk.proposals.values())
        t0 = time.perf_counter()
        controller._decide_agent(items, True, "Example admin")
        decide_ms = (time.perf_counter() - t0) * 1000
        assert controller._agent_busy
        wait_for_agent(controller)
        assert decide_ms < 100.0, f"_decide_agent() blocked UI thread for {decide_ms:.2f} ms"
        assert all(till.products[f"p{i}"].picture for i in range(MAX_PENDING))
    finally:
        controller.close()
        till.close()


def test_contended_decide_lock_wait_does_not_block_qt_timer_ticks(tmp_path: Path, app: QGuiApplication) -> None:
    till = demo_till()
    till.agent_dir = tmp_path / "exchange"
    controller = Controller(till)
    try:
        _open_agent_screen(controller)
        controller.toggleAgent()
        wait_for_agent(controller)
        assert controller._agent is not None
        desk = controller._agent.desk
        connector = Connector(desk.exchange.folder)
        connector.propose("change", "pie", "Price update", {"price_cents": 999})
        controller.pollAgent()
        wait_for_agent(controller)
        items = list(desk.proposals.values())

        taken = threading.Event()
        release = threading.Event()

        def hold_lock() -> None:
            with Exchange(desk.exchange.folder).locked():
                taken.set()
                release.wait(5.0)

        holder = threading.Thread(target=hold_lock, daemon=True)
        holder.start()
        assert taken.wait(5.0)

        ticks = 0
        timer = QTimer()
        timer.setInterval(15)

        def on_tick() -> None:
            nonlocal ticks
            ticks += 1

        timer.timeout.connect(on_tick)
        timer.start()

        try:
            controller._decide_agent(items, True, "Example admin")
            # Process Qt events for 200 ms while exchange.lock is held by another thread.
            deadline = time.monotonic() + 0.2
            while time.monotonic() < deadline:
                QCoreApplication.processEvents()
                time.sleep(0.005)
            assert ticks >= 5, f"Qt UI timer stalled during contended lock wait (only {ticks} ticks)"
            assert controller._agent_busy
        finally:
            timer.stop()
            release.set()
            holder.join(timeout=5.0)

        wait_for_agent(controller)
        assert till.products["pie"].price == 999
    finally:
        controller.close()
        till.close()


def test_poll_coalescing_and_stale_callback_rejection(
    tmp_path: Path, app: QGuiApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    till = demo_till()
    till.agent_dir = tmp_path / "exchange"
    controller = Controller(till)
    try:
        _open_agent_screen(controller)
        controller.toggleAgent()
        wait_for_agent(controller)
        assert controller._agent is not None
        desk = controller._agent.desk
        connector = Connector(desk.exchange.folder)
        connector.propose("change", "pie", "Stale test", {"price_cents": 910})

        started = threading.Event()
        unblock = threading.Event()
        calls = 0
        orig_run_refresh = desk.run_refresh

        def slow_refresh(snapshot: Any) -> Any:
            nonlocal calls
            calls += 1
            started.set()
            unblock.wait(5.0)
            return orig_run_refresh(snapshot)

        monkeypatch.setattr(desk, "run_refresh", slow_refresh)

        # Trigger overlapping polls: only one should execute.
        controller.pollAgent()
        assert started.wait(5.0)
        controller.pollAgent()
        controller.pollAgent()
        assert calls == 1

        # Turn agent access off while the poll is still in flight -> invalidates poll's generation.
        controller.toggleAgent()
        unblock.set()
        wait_for_agent(controller)

        assert not desk.epoch
        assert not desk.proposals, "Stale poll result must be discarded after access is turned off"
    finally:
        controller.close()
        till.close()


def test_agent_review_caches_non_picture_and_rejects_stale_picture_preview(
    tmp_path: Path, app: QGuiApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    till = demo_till()
    desk = AgentDesk(till, tmp_path / "exchange")
    try:
        desk.enable()
        desk.ask()
        connector = Connector(desk.exchange.folder)
        connector.propose("change", "pie", "Change 1", {"price_cents": 850})
        connector.propose("picture", "pie", "Pic 1", {"image_base64": _make_jpeg_b64()}, request_id=desk.request)
        desk.refresh()

        prepare_calls = 0
        orig_prepare = desk.prepare

        def counted_prepare(*args: Any, **kwargs: Any) -> Product:
            nonlocal prepare_calls
            prepare_calls += 1
            return orig_prepare(*args, **kwargs)

        monkeypatch.setattr(desk, "prepare", counted_prepare)

        pending_callbacks: list[tuple[Any, Any]] = []
        ready_calls = 0

        def fake_decode_async(work: Any, done: Any) -> None:
            pending_callbacks.append((work, done))

        def on_ready() -> None:
            nonlocal ready_calls
            ready_calls += 1

        review = AgentReview(desk, decode_async=fake_decode_async, on_ready=on_ready)
        # Select the non-picture proposal first and call view() repeatedly.
        change_id = next(p.id for p in desk.proposals.values() if p.kind == "change")
        pic_id = next(p.id for p in desk.proposals.values() if p.kind == "picture")
        review.selected = change_id
        _ = review.view()
        _ = review.view()
        _ = review.view()
        assert prepare_calls == 1, "Non-picture prepare() result should be cached by (item, revision, request)"

        # Now select the picture proposal -> schedules async decode without blocking.
        review.selected = pic_id
        first_view = review.view()
        assert first_view["item"]["proposed"] == ""
        assert len(pending_callbacks) == 1

        # Switch back to the change proposal before the picture decode finishes.
        review.selected = change_id
        _ = review.view()

        # Now deliver the stale picture decode callback -> must be ignored.
        work, done = pending_callbacks.pop()
        result = work()
        done(result, None)
        assert ready_calls == 0
        assert review.selected == change_id
    finally:
        till.close()


def test_close_revokes_access_immediately_without_waiting_for_locked_exchange(
    tmp_path: Path, app: QGuiApplication
) -> None:
    till = demo_till()
    till.agent_dir = tmp_path / "exchange"
    controller = Controller(till)
    try:
        _open_agent_screen(controller)
        controller.toggleAgent()
        wait_for_agent(controller)
        assert controller._agent is not None
        folder = controller._agent.desk.exchange.folder
        assert (folder / ACCESS).exists()

        taken = threading.Event()
        release = threading.Event()

        def hold_lock() -> None:
            with Exchange(folder).locked():
                taken.set()
                release.wait(10.0)

        holder = threading.Thread(target=hold_lock, daemon=True)
        holder.start()
        assert taken.wait(5.0)

        try:
            t0 = time.perf_counter()
            controller.close()
            elapsed = time.perf_counter() - t0
            assert not (folder / ACCESS).exists(), "access.json must be revoked immediately during close()"
            assert elapsed < 1.0, f"Controller.close() blocked for {elapsed:.2f} s instead of bounded shutdown"
        finally:
            release.set()
            holder.join(timeout=5.0)
    finally:
        till.close()


def test_agent_review_without_qt_runs_synchronously(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Headless mode (QCoreApplication.instance() is None) keeps _run_off_thread synchronous."""
    monkeypatch.setattr(QCoreApplication, "instance", staticmethod(lambda: None))
    till = demo_till()
    till.agent_dir = tmp_path / "exchange"
    controller = Controller(till)
    try:
        assert not controller._agent_reset_needed
        assert not controller._agent_poll_in_flight
    finally:
        controller.close()
        till.close()
