"""Opt-in HTTPS portal. Only the dedicated administrator CA is trusted.

Loopback with a single named administrator by default. An optional
``access.json`` in the configuration folder can bind a private LAN address
instead and map each client certificate, by SHA-256 fingerprint, to the
administrator it acts as, so access is attributed per person and one
certificate can be revoked without replacing the CA.
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import os
import re
import socket
import ssl
import time
from collections.abc import Callable
from concurrent.futures import Future
from contextlib import suppress
from contextvars import ContextVar
from dataclasses import dataclass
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
from uvicorn.protocols.http.h11_impl import H11Protocol

from ..agent.protocol import mapping
from .catalogue import Catalogue, CatalogueError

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

# The client certificate fingerprint of the connection serving this request.
# Uvicorn does not put the peer certificate in the ASGI scope, so the
# protocol below records it here before the application task is created;
# the task inherits it through its context.
_client_fingerprint: ContextVar[str | None] = ContextVar("napos_web_client_fingerprint", default=None)

_HOSTNAME = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*\Z")
_FINGERPRINT = re.compile(r"[0-9a-f]{64}\Z")


class _ClientCertProtocol(H11Protocol):
    """H11 with the peer certificate fingerprint recorded per request."""

    def data_received(self, data: bytes) -> None:
        fingerprint: str | None = None
        ssl_object = self.transport.get_extra_info("ssl_object") if self.transport is not None else None
        if ssl_object is not None:
            der = ssl_object.getpeercert(binary_form=True)
            if der:
                fingerprint = hashlib.sha256(der).hexdigest()
        _client_fingerprint.set(fingerprint)
        super().data_received(data)


@dataclass(frozen=True)
class Access:
    """Who may reach the portal, and where it listens.

    ``administrators`` maps a client certificate SHA-256 fingerprint to the
    administrator name it acts as. ``None`` is the original arrangement:
    every certificate from the dedicated CA acts as the single administrator
    named in ``administrator.txt``.
    """

    bind: str = "127.0.0.1"
    host: str = "localhost"
    administrators: dict[str, str] | None = None


# Loopback and the RFC 1918 private ranges, spelled out: ipaddress.is_private
# also covers reserved, documentation and other special ranges that must
# never be bound.
_BIND_NETWORKS = tuple(
    ipaddress.IPv4Network(network) for network in ("127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)


def _parse_bind(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("access.json bind must be an IP address string.")  # noqa: TRY004 - a bad config value, reported like every other access.json error
    try:
        address = ipaddress.ip_address(value.strip())
    except ValueError:
        raise ValueError("access.json bind must be an IP address, not a hostname.") from None
    if not isinstance(address, ipaddress.IPv4Address):
        raise ValueError("access.json bind must be an IPv4 address.")  # noqa: TRY004 - a bad config value, reported like every other access.json error
    if not any(address in network for network in _BIND_NETWORKS):
        raise ValueError(
            "access.json bind must be a loopback or RFC 1918 private LAN address, never a public or reserved one."
        )
    return str(address)


def _parse_host(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("access.json host must be a hostname string.")  # noqa: TRY004 - a bad config value, reported like every other access.json error
    host = value.strip().lower()
    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        pass
    if len(host) > 253 or not _HOSTNAME.match(host):
        raise ValueError("access.json host must be a hostname or IP address, without a port.")
    return host


def _parse_administrators(value: object) -> dict[str, str]:
    if not isinstance(value, list) or not value:
        raise ValueError("access.json administrators must be a non-empty list.")
    administrators: dict[str, str] = {}
    for entry in value:
        record = mapping(entry)
        if set(record) != {"name", "sha256"}:
            raise ValueError('Each access.json administrator needs exactly "name" and "sha256".')
        name = record["name"]
        if not isinstance(name, str) or not name.strip() or len(name) > 40 or not name.isprintable():
            raise ValueError("access.json administrator name must be the exact active administrator name.")
        raw = record["sha256"]
        if not isinstance(raw, str):
            raise ValueError("access.json sha256 must be the client certificate fingerprint string.")  # noqa: TRY004 - a bad config value, reported like every other access.json error
        fingerprint = re.sub(r"[:\s]", "", raw).lower()
        if not _FINGERPRINT.match(fingerprint):
            raise ValueError("access.json sha256 must be a SHA-256 fingerprint (64 hex digits).")
        if fingerprint in administrators:
            raise ValueError("access.json lists the same client certificate twice.")
        administrators[fingerprint] = name.strip()
    return administrators


def parse_access(raw: object) -> Access:
    """Parse access.json contents; unknown or unsafe values refuse startup."""
    record = mapping(raw)
    unknown = set(record) - {"bind", "host", "administrators"}
    if unknown:
        raise ValueError(f"access.json has unknown fields: {', '.join(sorted(unknown))}.")
    access = Access(
        bind=_parse_bind(record["bind"]) if "bind" in record else "127.0.0.1",
        host=_parse_host(record["host"]) if "host" in record else "localhost",
        administrators=_parse_administrators(record["administrators"]) if "administrators" in record else None,
    )
    if access.administrators is None and not ipaddress.IPv4Address(access.bind).is_loopback:
        # Beyond loopback there is no legacy fallback: every certificate
        # from the CA acting as one administrator is a same-machine
        # arrangement only.
        raise ValueError("access.json bind beyond loopback requires administrators listing each certificate.")
    return access


def _read_access_file(path: Path) -> tuple[str, tuple[int, int, int]]:
    """Read access.json with the stamp of the exact bytes read.

    Stamping a read with a later stat would bind old contents to a new
    file's identity after an atomic replacement, so a revoked certificate
    could stay accepted until the next edit. Stat before and after, retry
    on change, and refuse rather than guess if it keeps changing.
    """
    for _ in range(3):
        before = path.stat()
        text = path.read_text(encoding="utf-8")
        after = path.stat()
        stamp = (after.st_ino, after.st_mtime_ns, after.st_size)
        if stamp == (before.st_ino, before.st_mtime_ns, before.st_size):
            return text, stamp
    raise ValueError("access.json kept changing while it was read.")


class PortalHost(Protocol):
    @property
    def till(self) -> Till: ...

    def can_apply_web_changes(self) -> bool: ...

    def note_web_changes_applied(self) -> None: ...

    def note_web_changes_queued(self) -> None: ...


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
    def __init__(self, host: PortalHost, administrator: str = "", *, port: int = DEFAULT_PORT) -> None:
        self.host = host
        self.port = port
        self.administrator = administrator
        self.access = Access()
        self._access_folder: Path | None = None
        self._access_stamp: tuple[int, int, int] | None = None
        self._access_existed = False
        self._administrators_required = False
        self._access_current: Access | None = Access()
        self.catalogue = Catalogue(host.till, administrator)
        self.requests: Queue[tuple[str, object, str, Reply]] = Queue(maxsize=8)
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

    def _current_access(self) -> Access | None:
        """Access for this request, reloading administrators from access.json.

        Removing a certificate from access.json revokes it on the next
        request, without restarting the till. Bind and host are fixed at
        startup. A file that existed and then vanishes or stops parsing
        fails closed rather than widening access back to every certificate
        from the CA.
        """
        if self._access_folder is None:
            return self._access_current
        path = self._access_folder / "access.json"
        try:
            stat = path.stat()
        except FileNotFoundError:
            return None if self._access_existed else self._access_current
        except OSError:
            return None
        stamp = (stat.st_ino, stat.st_mtime_ns, stat.st_size)
        if stamp == self._access_stamp:
            return self._access_current
        self._access_existed = True
        try:
            text, stamp = _read_access_file(path)
            self._access_stamp = stamp
            parsed = parse_access(json.loads(text))
        except (OSError, ValueError, RecursionError):
            self._access_current = None
            return None
        if parsed.administrators is not None:
            self._administrators_required = True
        elif self._administrators_required:
            # Dropping the list must not widen access back to every
            # certificate from the CA.
            self._access_current = None
            return None
        self._access_current = Access(
            bind=self.access.bind, host=self.access.host, administrators=parsed.administrators
        )
        return self._access_current

    def _drain_pending_locked(self) -> None:
        while True:
            try:
                _, _, _, reply = self.requests.get_nowait()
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
                    operation, data, administrator, reply = self.requests.get_nowait()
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
                        result = self.catalogue.snapshot(administrator)
                    elif operation == "/review":
                        result = self.catalogue.review(data, administrator)
                    elif operation == "/approve":
                        payload = mapping(data)
                        if payload.get("mode") == "queue":
                            result = self.catalogue.submit_for_review(payload.get("token"), administrator)
                            self.host.note_web_changes_queued()
                        else:
                            if not self.host.can_apply_web_changes():
                                raise ValueError("Finish selling and return to Sign in before approving.")
                            result = self.catalogue.approve(payload.get("token"), administrator)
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
        expected_host = f"{self.access.host}:{self.port}"
        if request.url.scheme != "https" or request.headers.get("host") != expected_host:
            return Response(status_code=403, headers=HEADERS)
        access = self._current_access()
        if access is None:
            return Response(status_code=403, headers=HEADERS)
        if access.administrators is not None:
            administrator = access.administrators.get(_client_fingerprint.get() or "")
            if administrator is None:
                return Response(status_code=403, headers=HEADERS)
        elif self.administrator:
            administrator = self.administrator
        else:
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
                self.requests.put_nowait((path, data, administrator, reply))
                self._pending_replies.add(reply)
                tracked = True
                if not self._dispatch_scheduled:
                    self._dispatch_scheduled = True
                    should_wake = True
            if should_wake:
                self._dispatcher.requested.emit()
            result = await asyncio.wait_for(asyncio.wrap_future(reply), timeout=5)
        except CatalogueError as error:
            return JSONResponse(error.to_payload(), status_code=409, headers=HEADERS)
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
            access_path = folder / "access.json"
            if access_path.exists():
                text, stamp = _read_access_file(access_path)
                access = parse_access(json.loads(text))
                self._access_stamp = stamp
                self._access_existed = True
            else:
                access = Access()
            if access.administrators is None and not self.administrator:
                raise ValueError("Web administration needs administrator.txt, or administrators in access.json.")
            self.access = access
            self._access_folder = folder
            self._administrators_required = access.administrators is not None
            self._access_current = access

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
                host=access.bind,
                port=bind_port,
                http=_ClientCertProtocol,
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
