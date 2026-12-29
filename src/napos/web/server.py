"""Opt-in loopback HTTPS. Only the dedicated administrator CA is trusted."""

from __future__ import annotations

import asyncio
import json
import socket
import ssl
from concurrent.futures import Future
from pathlib import Path
from queue import Empty, Full, Queue
from threading import Thread

import uvicorn
from PySide6.QtCore import QTimer
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from ..agent.protocol import mapping
from ..ui.controller import Controller
from .catalogue import Catalogue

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
Reply = Future[dict[str, object]]


class Portal:
    def __init__(self, controller: Controller, administrator: str) -> None:
        self.controller = controller
        self.catalogue = Catalogue(controller.till, administrator)
        self.requests: Queue[tuple[str, object, Reply]] = Queue(maxsize=8)
        self.timer = QTimer(controller)
        self.timer.timeout.connect(self.dispatch)

    def dispatch(self) -> None:
        """All till access stays on the Qt thread. Skip abandoned requests."""
        try:
            operation, data, reply = self.requests.get_nowait()
        except Empty:
            return
        if not reply.set_running_or_notify_cancel():
            return
        try:
            if operation == "/catalogue":
                result = self.catalogue.snapshot()
            elif operation == "/review":
                result = self.catalogue.review(data)
            elif operation == "/approve":
                app = self.controller
                if not app.can_apply_web_changes():
                    raise ValueError("Finish selling and return to Sign in before approving.")
                result = self.catalogue.approve(mapping(data).get("token"))
                # Undo can restore a removed line at its previous catalogue price.
                app._undo = None
                app._emit()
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
            self.requests.put_nowait((path, data, reply))
            result = await asyncio.wait_for(asyncio.wrap_future(reply), timeout=5)
        except ValueError as error:
            return JSONResponse({"error": str(error)}, status_code=409, headers=HEADERS)
        except (Full, TimeoutError, RuntimeError):
            reply.cancel()
            return JSONResponse(
                {"error": "Till unavailable. Reload and check before retrying."}, status_code=503, headers=HEADERS
            )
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
        self.server = uvicorn.Server(config)
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            listener.bind((config.host, config.port))
            listener.listen(config.backlog)
            listener.setblocking(False)

            def serve() -> None:
                with listener:
                    self.server.run(sockets=[listener])

            self.thread = Thread(target=serve, daemon=True)
            self.thread.start()
        except BaseException:
            listener.close()
            raise
        self.timer.start(100)

    def stop(self) -> None:
        self.timer.stop()
        self.server.should_exit = True
