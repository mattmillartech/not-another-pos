"""Bounded daemon thread pools for UI background work.

Unlike ``concurrent.futures.ThreadPoolExecutor``, worker threads created here are real
daemon threads that are not registered with Python's ``atexit`` join hook. When shutdown
bounds its wait and gives up on an unresponsive drive or device, the process can still
exit cleanly without hanging at interpreter teardown.
"""

from __future__ import annotations

import functools
import queue
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future
from typing import Any, TypeVar

T = TypeVar("T")


class DaemonPool:
    """Bounded pool of daemon worker threads with ``Future`` results and timeout-bounded shutdown."""

    def __init__(self, max_workers: int, *, thread_name_prefix: str = "worker") -> None:
        if max_workers < 1:
            raise ValueError("max_workers must be at least 1")
        self._max_workers = max_workers
        self._prefix = thread_name_prefix
        self._lock = threading.Lock()
        self._queue: queue.SimpleQueue[tuple[Future[Any], Callable[[], Any]] | None] = queue.SimpleQueue()
        self._threads: list[threading.Thread] = []
        self._pending = 0
        self._shutdown = False

    def submit(self, fn: Callable[..., T], /, *args: Any, **kwargs: Any) -> Future[T]:
        """Schedule ``fn(*args, **kwargs)`` on a bounded daemon worker and return its ``Future``."""
        call: Callable[[], T] = fn if not (args or kwargs) else functools.partial(fn, *args, **kwargs)
        future: Future[T] = Future()
        with self._lock:
            if self._shutdown:
                raise RuntimeError("cannot schedule new futures after shutdown")
            self._pending += 1
            self._queue.put((future, call))
            if len(self._threads) < self._max_workers and len(self._threads) < self._pending:
                thread = threading.Thread(
                    target=self._worker,
                    name=f"{self._prefix}_{len(self._threads)}",
                    daemon=True,
                )
                self._threads.append(thread)
                thread.start()
        return future

    def shutdown(
        self,
        wait: bool = True,
        *,
        cancel_futures: bool = False,
        timeout: float | None = None,
    ) -> None:
        """Stop accepting work, optionally cancel queued futures, and join workers up to ``timeout``."""
        cancelled: list[Future[Any]] = []
        with self._lock:
            already_shutdown = self._shutdown
            self._shutdown = True
            if cancel_futures:
                cancelled = self._drain_queue_locked()
            threads = list(self._threads)
            if not already_shutdown:
                for _ in threads:
                    self._queue.put(None)
        for future in cancelled:
            future.cancel()
        if not wait:
            return
        deadline = None if timeout is None else time.monotonic() + max(0.0, timeout)
        current = threading.current_thread()
        for thread in threads:
            if thread is current:
                continue
            if deadline is None:
                thread.join()
            else:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                thread.join(timeout=remaining)

    def _drain_queue_locked(self) -> list[Future[Any]]:
        """Remove queued work items while preserving any shutdown sentinels."""
        cancelled: list[Future[Any]] = []
        sentinels = 0
        while True:
            try:
                item = self._queue.get_nowait()
            except queue.Empty:
                break
            if item is None:
                sentinels += 1
                continue
            future, _ = item
            cancelled.append(future)
            self._pending -= 1
        for _ in range(sentinels):
            self._queue.put(None)
        return cancelled

    def _worker(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                return
            future, call = item
            del item
            try:
                if future.set_running_or_notify_cancel():
                    try:
                        result = call()
                    except BaseException as exc:  # noqa: BLE001 - propagated via Future
                        future.set_exception(exc)
                        del exc
                    else:
                        future.set_result(result)
                        del result
            finally:
                del future, call
                with self._lock:
                    self._pending -= 1
