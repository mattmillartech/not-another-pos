"""Opt-in loopback HTTPS. Only the dedicated administrator CA is trusted."""

from __future__ import annotations

import asyncio
import json
import os
import socket
import ssl
from collections.abc import Callable
from concurrent.futures import Future
from pathlib import Path
from queue import Empty, Full, Queue
from threading import Lock, Thread, current_thread
from typing import TYPE_CHECKING, Protocol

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
STOP_JOIN_TIMEOUT = 2.0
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
    def __init__(self, host: PortalHost, administrator: str) -> None:
        self.host = host
        self.catalogue = Catalogue(host.till, administrator)
        self.requests: Queue[tuple[str, object, Reply]] = Queue(maxsize=8)
        self._lock = Lock()
        self._closing = False
        self.server: uvicorn.Server | None = None
        self.thread: Thread | None = None
        self._dispatcher = _Dispatcher(self.dispatch)

    def _unavailable(self) -> JSONResponse:
        return JSONResponse(
            {"error": "Till unavailable. Reload and check before retrying."}, status_code=503, headers=HEADERS
        )

    def dispatch(self) -> None:
        """All till access stays on the Qt thread. Drain queued requests and skip abandoned ones."""
        while True:
            try:
                operation, data, reply = self.requests.get_nowait()
            except Empty:
                return
            if self._closing:
                reply.cancel()
                continue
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

    async def handle(self, request: Request) -> Response:
        path = request.url.path
        if request.url.scheme != "https" or request.headers.get("host") != "localhost:8443":
            return Response(status_code=403, headers=HEADERS)
        if self._closing:
            return self._unavailable()
        if path in ASSETS:
            name, media = ASSETS[path]
            return Response(Path(__file__).with_name(name).read_bytes(), media_type=media, headers=HEADERS)
        if (
            request.headers.get("origin") != "https://localhost:8443"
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
        try:
            with self._lock:
                if self._closing:
                    return self._unavailable()
                self.requests.put_nowait((path, data, reply))
            self._dispatcher.requested.emit()
            result = await asyncio.wait_for(asyncio.wrap_future(reply), timeout=5)
        except ValueError as error:
            return JSONResponse({"error": str(error)}, status_code=409, headers=HEADERS)
        except (Full, TimeoutError, RuntimeError, asyncio.CancelledError):
            reply.cancel()
            return self._unavailable()
        return JSONResponse(result, headers=HEADERS)

    def start(self, folder: Path) -> None:
        app = Starlette(
            routes=[
                *[Route(path, self.handle, methods=["GET"]) for path in ASSETS],
                *[Route(path, self.handle, methods=["POST"]) for path in ("/catalogue", "/review", "/approve")],
            ]
        )
        config = uvicorn.Config(
            app,
            host="127.0.0.1",
            port=8443,
            proxy_headers=False,
            access_log=False,
            ssl_certfile=str(folder / "server.pem"),
            ssl_keyfile=str(folder / "server.key"),
            ssl_ca_certs=str(folder / "admin-ca.pem"),
            ssl_cert_reqs=ssl.CERT_REQUIRED,
            limit_concurrency=16,
            ws="none",
            log_config=None,
        )
        config.load()
        server = uvicorn.Server(config)
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            _configure_listener(listener)
            listener.bind((config.host, config.port))
            listener.listen(config.backlog)
            listener.setblocking(False)

            def serve() -> None:
                with listener:
                    server.run(sockets=[listener])

            self.server = server
            self.thread = Thread(target=serve, daemon=True)
            self.thread.start()
        except BaseException:
            listener.close()
            raise

    def stop(self) -> None:
        with self._lock:
            self._closing = True
            while True:
                try:
                    _, _, reply = self.requests.get_nowait()
                except Empty:
                    break
                reply.cancel()
        if self.server is not None:
            self.server.should_exit = True
        thread = self.thread
        if thread is not None and thread is not current_thread():
            thread.join(timeout=STOP_JOIN_TIMEOUT)
            if not thread.is_alive():
                self.thread = None
