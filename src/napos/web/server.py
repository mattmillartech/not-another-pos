"""Opt-in loopback HTTPS. Only the dedicated administrator CA is trusted."""

from __future__ import annotations

import asyncio
import json
import os
import socket
import ssl
import time
from collections.abc import Callable
from concurrent.futures import Future
from contextlib import suppress
from pathlib import Path
from queue import Empty, Full, Queue
from threading import Event, Lock, RLock, Thread, current_thread
from typing import TYPE_CHECKING, Literal, Protocol

import uvicorn
from PySide6.QtCore import QCoreApplication, QObject, Qt, Signal, Slot
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from ..agent.protocol import mapping
from .catalogue import Catalogue

if TYPE_CHECKING:
    from ..services.till import Till

HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
}
ASSETS = {
    "/": ("index.html", "text/html"),
    "/app.js": ("app.js", "text/javascript"),
    "/style.css": ("style.css", "text/css"),
}
DEFAULT_PORT = 8443
DISPATCH_MAX_OPS = 4
DISPATCH_TIME_BUDGET = 0.05
STOP_JOIN_TIMEOUT = 2.0
PortalState = Literal["idle", "starting", "running", "stopping", "stopped", "stop_timed_out", "failed"]
Reply = Future[dict[str, object]]


class PortalHost(Protocol):
    @property
    def till(self) -> Till: ...

    def can_apply_web_changes(self) -> bool: ...

    def note_web_changes_applied(self) -> None: ...


class _Dispatcher(QObject):
    """Wakes the Qt main thread on demand when a web request is queued."""

    requested = Signal()

    def __init__(self, on_dispatch: Callable[[], None]) -> None:
        super().__init__()
        app = QCoreApplication.instance()
        if app is not None and self.thread() != app.thread():
            self.moveToThread(app.thread())
        self._on_dispatch = on_dispatch
        self.requested.connect(self._run, Qt.ConnectionType.QueuedConnection)

    @Slot()
    def _run(self) -> None:
        self._on_dispatch()


def _configure_listener(listener: socket.socket) -> None:
    if os.name == "nt":
        exclusive: int | None = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
        if exclusive is not None:
            listener.setsockopt(socket.SOL_SOCKET, exclusive, 1)
    elif os.name == "posix":
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)


class Portal:
    def __init__(self, host: PortalHost, administrator: str, *, port: int = DEFAULT_PORT) -> None:
        self.host = host
        self.port = port
        self.catalogue = Catalogue(host.till, administrator)
        self.requests: Queue[tuple[str, object, Reply]] = Queue(maxsize=8)
        self._lock = Lock()
        self._dispatch_lock = RLock()
        self._closing = False
        self._dispatch_scheduled = False
        self._state: PortalState = "idle"
        self._ready = False
        self._ready_event = Event()
        self._server_exited = Event()
        self._startup_error: BaseException | None = None
        self._pending_replies: set[Reply] = set()
        self._listener: socket.socket | None = None
        self.server: uvicorn.Server | None = None
        self.thread: Thread | None = None
        self._dispatcher = _Dispatcher(self.dispatch)

    @property
    def state(self) -> PortalState:
        with self._lock:
            return self._state

    @property
    def is_ready(self) -> bool:
        with self._lock:
            return (
                self._ready
                and self._state == "running"
                and not self._closing
                and not self._server_exited.is_set()
                and self.thread is not None
                and self.thread.is_alive()
            )

    @property
    def startup_error(self) -> BaseException | None:
        with self._lock:
            return self._startup_error

    def wait_until_ready(self, timeout: float = 5.0) -> bool:
        with self._lock:
            if self._state in ("idle", "stopped", "stop_timed_out", "failed") or self._closing:
                return False
        self._ready_event.wait(timeout=max(0.0, timeout))
        return self.is_ready

    def _unavailable(self) -> JSONResponse:
        return JSONResponse(
            {"error": "Till unavailable. Reload and check before retrying."}, status_code=503, headers=HEADERS
        )

    def _drain_pending_locked(self) -> None:
        while True:
            try:
                _, _, reply = self.requests.get_nowait()
            except Empty:
                break
            reply.cancel()
        for reply in list(self._pending_replies):
            reply.cancel()

    def _close_listener(self, target: socket.socket | None = None) -> None:
        with self._lock:
            sock = self._listener if target is None else target
            if sock is None:
                return
            if sock is self._listener:
                self._listener = None
        with suppress(OSError):
            sock.close()

    def dispatch(self) -> None:
        """All till access stays on the Qt thread. Process a bounded turn and reschedule if work remains."""
        with self._lock:
            if self._closing:
                self._dispatch_scheduled = False
                self._drain_pending_locked()
                return

        deadline = time.monotonic() + DISPATCH_TIME_BUDGET
        processed = 0
        while processed < DISPATCH_MAX_OPS:
            if processed > 0 and time.monotonic() >= deadline:
                break
            with self._lock:
                if self._closing:
                    self._dispatch_scheduled = False
                    self._drain_pending_locked()
                    return
                try:
                    operation, data, reply = self.requests.get_nowait()
                except Empty:
                    break
            processed += 1
            with self._dispatch_lock:
                if self._closing:
                    reply.cancel()
                    break
                if not reply.set_running_or_notify_cancel():
                    continue
                try:
                    if operation == "/catalogue":
                        result = self.catalogue.snapshot()
                    elif operation == "/review":
                        result = self.catalogue.review(data)
                    elif operation == "/approve":
                        if not self.host.can_apply_web_changes():
                            raise ValueError("Finish selling and return to Sign in before approving.")
                        result = self.catalogue.approve(mapping(data).get("token"))
                        self.host.note_web_changes_applied()
                    else:
                        raise ValueError("Unknown operation.")
                except ValueError as error:
                    reply.set_exception(error)
                except Exception:  # noqa: BLE001 - keep the Qt event loop alive and omit database details
                    reply.set_exception(RuntimeError("Reload and check the result before retrying."))
                else:
                    reply.set_result(result)

        should_wake = False
        with self._lock:
            if self._closing:
                self._dispatch_scheduled = False
                self._drain_pending_locked()
            elif not self.requests.empty():
                self._dispatch_scheduled = True
                should_wake = True
            else:
                self._dispatch_scheduled = False
        if should_wake:
            self._dispatcher.requested.emit()

    async def handle(self, request: Request) -> Response:
        path = request.url.path
        expected_host = f"localhost:{self.port}"
        if request.url.scheme != "https" or request.headers.get("host") != expected_host:
            return Response(status_code=403, headers=HEADERS)
        if self._closing:
            return self._unavailable()
        if path in ASSETS:
            name, media = ASSETS[path]
            return Response(Path(__file__).with_name(name).read_bytes(), media_type=media, headers=HEADERS)
        if (
            request.headers.get("origin") != f"https://{expected_host}"
            or request.headers.get("content-type") != "application/json"
        ):
            return Response(status_code=403, headers=HEADERS)
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > 32768:
                return JSONResponse(
                    {"error": "Request exceeds 32 KiB. Review fewer edits or edit this product on the till."},
                    status_code=413,
                    headers=HEADERS,
                )
            raw.extend(chunk)
        try:
            data = json.loads(raw)
        except (ValueError, RecursionError):
            return Response(status_code=400, headers=HEADERS)
        reply: Reply = Future()
        should_wake = False
        tracked = False
        try:
            with self._lock:
                if self._closing:
                    return self._unavailable()
                self.requests.put_nowait((path, data, reply))
                self._pending_replies.add(reply)
                tracked = True
                if not self._dispatch_scheduled:
                    self._dispatch_scheduled = True
                    should_wake = True
            if should_wake:
                self._dispatcher.requested.emit()
            result = await asyncio.wait_for(asyncio.wrap_future(reply), timeout=5)
        except ValueError as error:
            return JSONResponse({"error": str(error)}, status_code=409, headers=HEADERS)
        except (Full, TimeoutError, RuntimeError, asyncio.CancelledError):
            reply.cancel()
            return self._unavailable()
        finally:
            if tracked:
                with self._lock:
                    self._pending_replies.discard(reply)
        return JSONResponse(result, headers=HEADERS)

    def start(self, folder: Path, *, port: int | None = None) -> None:
        with self._lock:
            if self._closing:
                raise RuntimeError("Portal has already been stopped.")
            if self._state != "idle":
                raise RuntimeError("Portal has already been started.")
            self._state = "starting"
            self._ready = False
            self._startup_error = None
            self._ready_event.clear()
            self._server_exited.clear()
            bind_port = self.port if port is None else port

        listener: socket.socket | None = None
        try:

            async def _notify_ready() -> None:
                if self._ready_event.is_set():
                    return
                await asyncio.sleep(0)
                with self._lock:
                    if self._closing or self._server_exited.is_set():
                        return
                    self._ready = True
                    self._ready_event.set()

            app = Starlette(
                routes=[
                    *[Route(path, self.handle, methods=["GET"]) for path in ASSETS],
                    *[Route(path, self.handle, methods=["POST"]) for path in ("/catalogue", "/review", "/approve")],
                ]
            )
            config = uvicorn.Config(
                app,
                host="127.0.0.1",
                port=bind_port,
                proxy_headers=False,
                access_log=False,
                ssl_certfile=str(folder / "server.pem"),
                ssl_keyfile=str(folder / "server.key"),
                ssl_ca_certs=str(folder / "admin-ca.pem"),
                ssl_cert_reqs=ssl.CERT_REQUIRED,
                limit_concurrency=16,
                ws="none",
                log_config=None,
                callback_notify=_notify_ready,
            )
            config.load()
            server = uvicorn.Server(config)
            listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            _configure_listener(listener)
            listener.bind((config.host, config.port))
            bound_port = int(listener.getsockname()[1]) if hasattr(listener, "getsockname") else bind_port

            def serve() -> None:
                exit_error: BaseException | None = None
                try:
                    with self._lock:
                        if self._closing:
                            return
                    server.run(sockets=[listener])
                except BaseException as exc:  # noqa: BLE001 - record background server startup/runtime failure
                    exit_error = exc
                finally:
                    self._close_listener(listener)
                    with self._lock:
                        if exit_error is not None and self._startup_error is None:
                            self._startup_error = exit_error
                        was_ready = self._ready
                        self._ready = False
                        self._server_exited.set()
                        self._ready_event.set()
                        if self._state in ("starting", "running"):
                            if self._closing:
                                self._state = "stopped"
                            elif exit_error is not None or not was_ready:
                                self._state = "failed"
                            else:
                                self._state = "stopped"

            with self._lock:
                if self._closing:
                    with suppress(OSError):
                        listener.close()
                    return
                self.port = bound_port
                self._listener = listener
                self.server = server
                self.thread = Thread(target=serve, daemon=True)
                self._state = "running"
                self.thread.start()
        except BaseException:
            if listener is not None:
                self._close_listener(listener)
            with self._lock:
                self.server = None
                self.thread = None
                self._listener = None
                self._ready = False
                self._ready_event.set()
                if self._state == "starting":
                    self._state = "stopped" if self._closing else "idle"
            raise

    def stop(self, *, timeout: float | None = None) -> bool:
        with self._lock:
            already_timed_out = self._state == "stop_timed_out"
            self._closing = True
            self._dispatch_scheduled = False
            if self._state not in ("stopped", "stop_timed_out"):
                self._state = "stopping"
            self._drain_pending_locked()
            self._ready = False
            self._ready_event.set()
            server = self.server
            thread = self.thread

        # Ensure any in-flight Qt dispatch operation settles and no further dispatch can touch host/till.
        with self._dispatch_lock:
            pass

        with self._lock:
            self._drain_pending_locked()

        if server is not None:
            server.should_exit = True

        join_timeout = (0.0 if already_timed_out else STOP_JOIN_TIMEOUT) if timeout is None else max(0.0, timeout)
        if thread is not None and thread is not current_thread():
            thread.join(timeout=join_timeout)
            if thread.is_alive():
                if server is not None and hasattr(server, "force_exit"):
                    server.force_exit = True
                self._close_listener()
                with self._lock:
                    self._state = "stop_timed_out"
                return False

        self._close_listener()
        with self._lock:
            if thread is None or not thread.is_alive():
                self.thread = None
                self._state = "stopped"
                return True
            self._state = "stop_timed_out"
            return False
