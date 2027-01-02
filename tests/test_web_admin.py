"""The web editor only commits a reviewed batch against the same catalogue."""

from dataclasses import replace

import pytest

from napos import demo
from napos.ui.controller import demo_till
from napos.web.catalogue import Catalogue


@pytest.fixture
def editor():
    till = demo_till()
    try:
        yield Catalogue(till, demo.ADMIN)
    finally:
        till.close()


def batch(editor):
    view = editor.snapshot()
    product = next(row for row in view["products"] if row["key"] == "bread")
    return {
        "shop": "Example Shop",
        "footer": "Thank you",
        "previous": [view["shop"], view["footer"], view["currency"]["code"]],
        "products": [dict(product, cents=787)],
    }


def test_review_and_single_use_confirmation(editor) -> None:
    original = editor.till.products["bread"]
    review = editor.review(batch(editor))
    assert editor.till.products["bread"] == original
    assert len(review["summary"]) == 3
    editor.approve(review["token"])
    assert editor.till.products["bread"].price == 787
    assert editor.till.store.shop_profile().name == "Example Shop"
    with pytest.raises(ValueError):
        editor.approve(review["token"])


def test_stale_catalogue_and_disabled_admin(editor) -> None:
    review = editor.review(batch(editor))
    editor.till.put_product(replace(editor.till.products["bread"], price=112))
    with pytest.raises(ValueError):
        editor.approve(review["token"])
    assert editor.till.products["bread"].price == 112
    editor.administrator = "Alex"
    with pytest.raises(ValueError):
        editor.snapshot()


def test_failed_settings_save_rolls_back_product_and_audit(editor, monkeypatch) -> None:
    store = editor.till.store
    original = store.products()
    review = editor.review(batch(editor))
    before = store.db.execute("SELECT count(*) FROM catalog_audit").fetchone()

    def fail(profile, *, actor=""):
        raise OSError

    monkeypatch.setattr(store, "put_shop_profile", fail)
    with pytest.raises(OSError):
        editor.approve(review["token"])
    assert store.products() == original
    assert store.db.execute("SELECT count(*) FROM catalog_audit").fetchone() == before
    assert editor.till.products["bread"].price != 787


def test_products_sharing_a_name_are_identified_by_size_and_key(editor) -> None:
    products = editor.till.products
    products["bread"] = replace(products["bread"], name="Loaf", size_label="Large")
    products["coffee"] = replace(products["coffee"], name="Loaf", size_label="Small")
    request = batch(editor)
    assert request["products"][0]["variant"] == "Large"
    changes = editor.review(request)["summary"]
    assert any("bread" in change and "Size Large" in change for change in changes)


def test_exact_variant_rename_and_duplicate_keys(editor) -> None:
    old = replace(editor.till.products["bread"], name="Loaf", size_label="Large")
    editor.till.products["bread"] = old
    request = batch(editor)
    row = request["products"][0]
    row.update(name="Loaf (Large)", cents=old.price)
    assert any("'Loaf' " in line and "'Loaf (Large)' " in line for line in editor.review(request)["summary"])
    request["products"].insert(0, dict(row, name="Loaf"))
    with pytest.raises(ValueError, match="repeated"):
        editor.review(request)


def test_keep_established_shop_name(editor) -> None:
    editor.till.shop_profile = replace(editor.till.shop_profile, name="Test")
    with pytest.raises(ValueError):
        editor.review(dict(batch(editor), shop="  "))


def test_rename_zero_priced_product(editor) -> None:
    editor.till.products["bread"] = replace(editor.till.products["bread"], price=0)
    request = batch(editor)
    request["products"][0].update(cents=0, name="Free sample")
    assert editor.review(request)["token"]


@pytest.mark.parametrize("field", ["name", "shop", "footer"])
def test_web_names_follow_till_editor_limits(editor, field):
    proposal = batch(editor)
    row = proposal["products"][0] if field == "name" else proposal
    row[field] = "x" * 41
    with pytest.raises(ValueError):
        editor.review(proposal)
    row[field] = "x" * 40
    assert editor.review(proposal)["token"]


def test_price_only_edit_preserves_long_imported_name(editor):
    product = replace(editor.till.products["bread"], name="X" * 45)
    editor.till.put_product(product)
    review = editor.review(batch(editor))
    editor.approve(review["token"])
    assert editor.till.products["bread"].name == product.name


def test_weighed_price_review_uses_till_unit(editor) -> None:
    product = next(p for p in editor.till.products.values() if p.weighed and not p.hidden)
    row = next(r for r in editor.snapshot()["products"] if r["key"] == product.key)
    assert row["unit"] == product.unit
    request = batch(editor)
    request["products"] = [dict(row, cents=product.price + 1, unit="wrong")]
    review = editor.review(request)
    assert " ".join(review["summary"]).count(f"per {product.unit}") == 2


def test_rename_preserves_large_imported_price(editor) -> None:
    from napos.web.catalogue import MAX_PRICE

    products = editor.till.products
    products["bread"] = replace(products["bread"], price=MAX_PRICE + 1)
    request = batch(editor)
    row = request["products"][0]
    row.update(name="Large loaf", cents=MAX_PRICE + 1)
    assert editor.review(request)["token"]
    row.update(cents=MAX_PRICE + 2)
    with pytest.raises(ValueError, match="price"):
        editor.review(request)


def test_approved_batch_invalidates_previous_basket_undo(app) -> None:
    from concurrent.futures import Future

    pytest.importorskip("uvicorn")
    pytest.importorskip("starlette")
    from napos import demo
    from napos.ui.controller import Controller
    from napos.web.server import Portal

    controller = Controller()
    try:
        portal = Portal(controller, demo.ADMIN)
        draft = portal.catalogue.review(batch(portal.catalogue))
        controller._undo = ([], {})
        reply = Future()
        portal.requests.put(("/approve", {"token": draft["token"]}, demo.ADMIN, reply))
        portal.dispatch()
        assert reply.result()["saved"]
        assert controller._undo is None
    finally:
        controller.close()


def test_review_distinguishes_pack_from_unit_price(editor) -> None:
    products = editor.till.products
    products["bread"] = replace(products["bread"], pack_name="Box", pack_size=6, pack_price=250)
    request = batch(editor)
    assert request["products"][0]["packSize"] == 6
    assert "6 for 250¢" in " ".join(editor.review(request)["summary"])


class _FakePortalHost:
    """Minimal PortalHost fake with no Controller or QObject inheritance."""

    def __init__(self, till, *, allow_changes: bool = True) -> None:
        self._till = till
        self.allow_changes = allow_changes
        self.applied_count = 0
        self.queued_count = 0
        self.apply_threads: list[int] = []

    @property
    def till(self):
        return self._till

    def can_apply_web_changes(self) -> bool:
        import threading

        self.apply_threads.append(threading.get_ident())
        return self.allow_changes

    def note_web_changes_applied(self) -> None:
        import threading

        self.apply_threads.append(threading.get_ident())
        self.applied_count += 1

    def note_web_changes_queued(self) -> None:
        import threading

        self.apply_threads.append(threading.get_ident())
        self.queued_count += 1


def _make_request(
    path: str,
    body: bytes = b"{}",
    *,
    method: str = "POST",
    scheme: str = "https",
    host: str = "localhost:8443",
    origin: str = "https://localhost:8443",
    content_type: str = "application/json",
):
    from starlette.requests import Request

    headers = [(b"host", host.encode())]
    if method == "POST":
        headers.append((b"origin", origin.encode()))
        headers.append((b"content-type", content_type.encode()))
    sent = False

    async def receive():
        nonlocal sent
        if sent:
            return {"type": "http.request", "body": b"", "more_body": False}
        sent = True
        return {"type": "http.request", "body": body, "more_body": False}

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": scheme,
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": headers,
        "client": ("127.0.0.1", 50000),
        "server": ("127.0.0.1", 8443),
    }
    return Request(scope, receive)


@pytest.mark.parametrize(
    ("platform_name", "exclusive_opt", "expected_opt"),
    [
        ("posix", None, "SO_REUSEADDR"),
        ("nt", 9876, 9876),
        ("nt", None, None),
    ],
)
def test_portal_start_sets_platform_socket_options_before_bind(
    app, tmp_path, monkeypatch, platform_name, exclusive_opt, expected_opt
) -> None:
    import os
    import socket

    pytest.importorskip("uvicorn")
    pytest.importorskip("starlette")
    from napos.web import server as web_server

    events: list[tuple[str, object]] = []
    started = __import__("threading").Event()

    class _FakeSocket:
        def __init__(self, family, socktype) -> None:
            events.append(("create", (family, socktype)))
            self.closed = False

        def setsockopt(self, level, optname, value) -> None:
            events.append(("setsockopt", (level, optname, value)))

        def bind(self, addr) -> None:
            events.append(("bind", addr))

        def listen(self, backlog) -> None:
            events.append(("listen", backlog))

        def setblocking(self, flag) -> None:
            events.append(("setblocking", flag))

        def close(self) -> None:
            self.closed = True

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.close()

    class _FakeConfig:
        def __init__(self, asgi_app, **kwargs) -> None:
            self.host = kwargs["host"]
            self.port = kwargs["port"]
            self.backlog = 128

        def load(self) -> None:
            pass

    class _FakeServer:
        def __init__(self, config) -> None:
            self.config = config
            self.should_exit = False
            self._stop = __import__("threading").Event()

        def run(self, sockets=None) -> None:
            started.set()
            while not self.should_exit:
                self._stop.wait(0.01)

    till = demo_till()
    try:
        monkeypatch.setattr(os, "name", platform_name)
        if exclusive_opt is None:
            monkeypatch.delattr(socket, "SO_EXCLUSIVEADDRUSE", raising=False)
        else:
            monkeypatch.setattr(socket, "SO_EXCLUSIVEADDRUSE", exclusive_opt, raising=False)
        monkeypatch.setattr(socket, "socket", _FakeSocket)
        monkeypatch.setattr(web_server.uvicorn, "Config", _FakeConfig)
        monkeypatch.setattr(web_server.uvicorn, "Server", _FakeServer)

        portal = web_server.Portal(_FakePortalHost(till), demo.ADMIN)
        portal.start(tmp_path)
        assert started.wait(timeout=2.0)
        portal.stop()
    finally:
        till.close()

    sockopts = [payload for kind, payload in events if kind == "setsockopt"]
    bind_index = next(i for i, (kind, _) in enumerate(events) if kind == "bind")
    assert events[bind_index] == ("bind", ("127.0.0.1", 8443))

    if expected_opt == "SO_REUSEADDR":
        assert sockopts == [(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)]
        opt_index = next(i for i, (kind, _) in enumerate(events) if kind == "setsockopt")
        assert opt_index < bind_index
    elif isinstance(expected_opt, int):
        assert sockopts == [(socket.SOL_SOCKET, expected_opt, 1)]
        assert all(opt != socket.SO_REUSEADDR for _, opt, _ in sockopts)
        opt_index = next(i for i, (kind, _) in enumerate(events) if kind == "setsockopt")
        assert opt_index < bind_index
    else:
        assert sockopts == []


def test_portal_stop_is_idempotent_and_joins_server_thread(app, tmp_path, monkeypatch) -> None:
    import socket
    import threading

    pytest.importorskip("uvicorn")
    pytest.importorskip("starlette")
    from napos.web import server as web_server

    till = demo_till()
    try:
        # Safe before start and safe when called repeatedly.
        portal = web_server.Portal(_FakePortalHost(till), demo.ADMIN)
        portal.stop()
        portal.stop()
        assert portal.server is None
        assert portal.thread is None
    finally:
        till.close()

    # Start and stop lifecycle joins the background server thread cleanly.
    started = threading.Event()
    exited = threading.Event()

    class _FakeSocket:
        def __init__(self, family, socktype) -> None:
            pass

        def setsockopt(self, level, optname, value) -> None:
            pass

        def bind(self, addr) -> None:
            pass

        def listen(self, backlog) -> None:
            pass

        def setblocking(self, flag) -> None:
            pass

        def close(self) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            pass

    class _FakeConfig:
        def __init__(self, asgi_app, **kwargs) -> None:
            self.host = kwargs["host"]
            self.port = kwargs["port"]
            self.backlog = 128

        def load(self) -> None:
            pass

    class _FakeServer:
        def __init__(self, config) -> None:
            self.should_exit = False

        def run(self, sockets=None) -> None:
            started.set()
            while not self.should_exit:
                exited.wait(0.01)
            exited.set()

    monkeypatch.setattr(socket, "socket", _FakeSocket)
    monkeypatch.setattr(web_server.uvicorn, "Config", _FakeConfig)
    monkeypatch.setattr(web_server.uvicorn, "Server", _FakeServer)

    till = demo_till()
    try:
        portal = web_server.Portal(_FakePortalHost(till), demo.ADMIN)
        portal.start(tmp_path)
        assert started.wait(timeout=2.0)
        worker = portal.thread
        assert worker is not None and worker.is_alive()
        portal.stop()
        assert portal.server is not None and portal.server.should_exit is True
        assert exited.is_set()
        assert not worker.is_alive()
        # Repeated stop is a safe no-op.
        portal.stop()
    finally:
        till.close()


def test_portal_uses_queued_qt_dispatch_without_qtimer_and_drains_batch(app) -> None:
    import asyncio
    import json
    import threading
    import time
    from concurrent.futures import Future

    from PySide6.QtCore import QTimer

    pytest.importorskip("uvicorn")
    pytest.importorskip("starlette")
    from napos.web.server import HEADERS, Portal

    till = demo_till()
    try:
        host = _FakePortalHost(till)
        portal = Portal(host, demo.ADMIN)
        assert not hasattr(portal, "timer")
        assert not any(isinstance(value, QTimer) for value in vars(portal).values())

        # 1. Cross-thread queued dispatch runs on the Qt main thread via QueuedConnection.
        draft = portal.catalogue.review(batch(portal.catalogue))
        main_thread_id = threading.get_ident()
        response_box: list[object] = []
        done = threading.Event()

        def worker() -> None:
            req = _make_request("/approve", json.dumps({"token": draft["token"]}).encode())
            response_box.append(asyncio.run(portal.handle(req)))
            done.set()

        thread = threading.Thread(target=worker, daemon=True)
        thread.start()
        deadline = time.monotonic() + 3.0
        while not done.is_set() and time.monotonic() < deadline:
            app.processEvents()
            done.wait(0.01)
        thread.join(timeout=2.0)

        assert done.is_set()
        assert len(response_box) == 1
        response = response_box[0]
        assert response.status_code == 200
        for key, value in HEADERS.items():
            assert response.headers[key] == value
        assert json.loads(response.body)["saved"] is True
        assert host.applied_count == 1
        assert host.apply_threads == [main_thread_id, main_thread_id]

        # 2. dispatch() drains multiple queued requests in one wakeup and skips cancelled futures.
        first: Future = Future()
        cancelled: Future = Future()
        third: Future = Future()
        cancelled.cancel()
        portal.requests.put(("/catalogue", {}, demo.ADMIN, first))
        portal.requests.put(("/catalogue", {}, demo.ADMIN, cancelled))
        portal.requests.put(("/catalogue", {}, demo.ADMIN, third))
        portal.dispatch()
        assert portal.requests.empty()
        assert "products" in first.result()
        assert cancelled.cancelled()
        assert "products" in third.result()
    finally:
        till.close()


def test_portal_stop_immediately_unblocks_pending_requests_with_503(app) -> None:
    import asyncio
    import json

    pytest.importorskip("uvicorn")
    pytest.importorskip("starlette")
    from napos.web.server import HEADERS, Portal

    till = demo_till()
    try:
        portal = Portal(_FakePortalHost(till), demo.ADMIN)

        async def run_scenario():
            pending_task = asyncio.create_task(portal.handle(_make_request("/catalogue", b"{}")))
            # Let handle() enqueue its Reply future and block on wait_for.
            while portal.requests.empty():
                await asyncio.sleep(0.005)
            portal.stop()
            pending_response = await asyncio.wait_for(pending_task, timeout=1.0)
            after_stop_response = await portal.handle(_make_request("/catalogue", b"{}"))
            bad_host_response = await portal.handle(_make_request("/catalogue", b"{}", host="evil.example:8443"))
            return pending_response, after_stop_response, bad_host_response

        pending_response, after_stop_response, bad_host_response = asyncio.run(run_scenario())
        assert portal.requests.empty()
        assert pending_response.status_code == 503
        assert "Till unavailable" in json.loads(pending_response.body)["error"]
        for key, value in HEADERS.items():
            assert pending_response.headers[key] == value

        assert after_stop_response.status_code == 503
        assert bad_host_response.status_code == 403
    finally:
        till.close()


def test_portal_host_boundary_and_fake_host_rejection(app) -> None:
    import ast
    from concurrent.futures import Future
    from pathlib import Path

    pytest.importorskip("uvicorn")
    pytest.importorskip("starlette")
    from napos.web import server as web_server

    # server.py must not import Controller or reference private Controller attributes.
    source = Path(web_server.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and "controller" in node.module:
            pytest.fail(f"server.py must not import from {node.module}")
        if isinstance(node, ast.Attribute) and node.attr in {"_undo", "_emit"}:
            pytest.fail(f"server.py must not access private Controller attribute {node.attr}")

    # Fake PortalHost can reject approval when can_apply_web_changes() is False.
    till = demo_till()
    try:
        host = _FakePortalHost(till, allow_changes=False)
        portal = web_server.Portal(host, demo.ADMIN)
        draft = portal.catalogue.review(batch(portal.catalogue))
        reply: Future = Future()
        portal.requests.put(("/approve", {"token": draft["token"]}, demo.ADMIN, reply))
        portal.dispatch()
        with pytest.raises(ValueError, match="Sign in"):
            reply.result()
        assert host.applied_count == 0
    finally:
        till.close()


def test_main_stops_portal_in_finally_before_closing_controller_and_till(tmp_path, monkeypatch) -> None:
    import sys
    from types import SimpleNamespace

    pytest.importorskip("uvicorn")
    pytest.importorskip("starlette")
    from napos import __main__ as main_mod
    from napos.web import server as web_server

    web_dir = tmp_path / "web"
    web_dir.mkdir()
    (web_dir / "administrator.txt").write_text(demo.ADMIN, encoding="utf-8")

    events: list[str] = []

    class _FakeSignal:
        def connect(self, fn) -> None:
            events.append(f"connect:{fn.__name__}")

    class _FakeApp:
        def __init__(self, argv) -> None:
            self.aboutToQuit = _FakeSignal()

        def exec(self) -> int:
            events.append("app.exec")
            return 0

    class _FakeTill:
        def close(self, before_unlock=None) -> None:
            events.append("till.close")

    class _FakeController:
        def close(self) -> None:
            events.append("controller.close")

    class _FakePortal:
        def __init__(self, controller, administrator: str) -> None:
            self.state = "idle"
            events.append(f"portal.init:{administrator}")

        def start(self, folder) -> None:
            self.state = "running"
            events.append("portal.start")

        def stop(self) -> bool:
            self.state = "stopped"
            events.append("portal.stop")
            return True

    fake_diagnostics = SimpleNamespace(
        attach_file_logging=lambda **kwargs: None,
        install_qt_handler=lambda: None,
        close=lambda: None,
    )

    monkeypatch.setattr(main_mod, "bootstrap_diagnostics", lambda **kwargs: fake_diagnostics)
    monkeypatch.setattr(main_mod, "open_till", lambda options: _FakeTill())
    monkeypatch.setattr(main_mod, "QGuiApplication", _FakeApp)
    monkeypatch.setattr(main_mod, "controller_for", lambda till: _FakeController())
    monkeypatch.setattr(web_server, "Portal", _FakePortal)
    monkeypatch.setattr(
        main_mod, "make_view", lambda controller, mode=None: (_ for _ in ()).throw(RuntimeError("boom"))
    )
    monkeypatch.setattr(sys, "argv", ["napos", "--trial", str(tmp_path / "trial"), "--web-admin", str(web_dir)])

    with pytest.raises(RuntimeError, match="boom"):
        main_mod.main()

    assert "portal.stop" in events
    assert "controller.close" in events
    assert "till.close" in events
    assert events.index("portal.stop") < events.index("controller.close") < events.index("till.close")


def test_portal_dispatch_bounds_turn_under_replenishing_producer(app) -> None:
    import asyncio
    import threading
    import time
    from concurrent.futures import Future

    from PySide6.QtCore import QTimer

    pytest.importorskip("uvicorn")
    pytest.importorskip("starlette")
    from napos.web.server import DISPATCH_MAX_OPS, Portal

    till = demo_till()
    try:
        host = _FakePortalHost(till)
        portal = Portal(host, demo.ADMIN)

        # 1. Deterministic replenishing producer: refill the queue on every consumed item and
        #    schedule a Qt main-thread callback during turn 1. Bounded dispatch must yield back to
        #    the Qt event loop after at most DISPATCH_MAX_OPS items so the callback runs between
        #    turns, while every queued request still settles cleanly.
        total = DISPATCH_MAX_OPS * 3
        replies: list[Future] = [Future() for _ in range(total)]
        next_to_enqueue = 0
        events: list[str] = []

        def enqueue_available() -> None:
            nonlocal next_to_enqueue
            while next_to_enqueue < total and not portal.requests.full():
                portal.requests.put_nowait(("/catalogue", {}, demo.ADMIN, replies[next_to_enqueue]))
                next_to_enqueue += 1

        real_snapshot = portal.catalogue.snapshot
        consumed = 0

        def replenishing_snapshot(administrator=None):
            nonlocal consumed
            consumed += 1
            events.append(f"op:{consumed}")
            if consumed == 1:
                QTimer.singleShot(0, lambda: events.append("qt_turn"))
            enqueue_available()
            return real_snapshot(administrator)

        portal.catalogue.snapshot = replenishing_snapshot  # type: ignore[method-assign]
        enqueue_available()
        portal._dispatcher.requested.emit()

        deadline = time.monotonic() + 5.0
        while not all(reply.done() for reply in replies) and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.002)

        assert all(reply.done() for reply in replies)
        assert all("products" in reply.result() for reply in replies)
        assert "qt_turn" in events
        qt_turn_index = events.index("qt_turn")
        assert 1 <= qt_turn_index <= DISPATCH_MAX_OPS
        assert len([item for item in events if item.startswith("op:")]) == total

        # 2. Concurrent cross-thread replenishing requests via handle() never lose a wakeup.
        portal.catalogue.snapshot = real_snapshot  # type: ignore[method-assign]
        burst_count = 12
        responses: list[object] = []
        done = threading.Event()

        def worker() -> None:
            async def run_burst():
                sem = asyncio.Semaphore(6)

                async def send_one():
                    async with sem:
                        return await portal.handle(_make_request("/catalogue", b"{}"))

                return await asyncio.gather(*(send_one() for _ in range(burst_count)))

            responses.extend(asyncio.run(run_burst()))
            done.set()

        thread = threading.Thread(target=worker, daemon=True)
        thread.start()
        deadline = time.monotonic() + 5.0
        while not done.is_set() and time.monotonic() < deadline:
            app.processEvents()
            done.wait(0.005)
        thread.join(timeout=2.0)

        assert done.is_set()
        assert len(responses) == burst_count
        assert all(resp.status_code == 200 for resp in responses)
        assert portal.stop() is True
        assert portal.state == "stopped"
    finally:
        till.close()


def test_portal_held_server_stop_reports_timeout_closes_listener_and_blocks_dispatch(
    app, tmp_path, monkeypatch
) -> None:
    import asyncio
    import json
    import socket
    import threading
    import time
    from concurrent.futures import Future

    pytest.importorskip("uvicorn")
    pytest.importorskip("starlette")
    from napos.web import server as web_server

    started = threading.Event()
    release = threading.Event()
    created_sockets: list[object] = []

    class _TrackingSocket:
        def __init__(self, family, socktype) -> None:
            self.closed = False
            created_sockets.append(self)

        def setsockopt(self, level, optname, value) -> None:
            pass

        def bind(self, addr) -> None:
            pass

        def getsockname(self) -> tuple[str, int]:
            return ("127.0.0.1", 8443)

        def listen(self, backlog) -> None:
            pass

        def setblocking(self, flag) -> None:
            pass

        def close(self) -> None:
            self.closed = True

    class _FakeConfig:
        def __init__(self, asgi_app, **kwargs) -> None:
            self.host = kwargs["host"]
            self.port = kwargs["port"]
            self.backlog = 128

        def load(self) -> None:
            pass

    class _HeldServer:
        def __init__(self, config) -> None:
            self.should_exit = False
            self.force_exit = False

        def run(self, sockets=None) -> None:
            started.set()
            # Simulate a hung graceful shutdown that ignores should_exit until released.
            release.wait(timeout=5.0)

    till = demo_till()
    worker: threading.Thread | None = None
    try:
        host = _FakePortalHost(till)
        portal = web_server.Portal(host, demo.ADMIN)
        assert portal.state == "idle"
        with monkeypatch.context() as mp:
            mp.setattr(socket, "socket", _TrackingSocket)
            mp.setattr(web_server.uvicorn, "Config", _FakeConfig)
            mp.setattr(web_server.uvicorn, "Server", _HeldServer)
            portal.start(tmp_path)
        assert started.wait(timeout=2.0)
        assert portal.state == "running"
        worker = portal.thread
        assert worker is not None and worker.is_alive()

        # Queue a pending request via handle() on a worker thread before stopping.
        pending_response_box: list[object] = []
        pending_done = threading.Event()

        def pending_client() -> None:
            pending_response_box.append(asyncio.run(portal.handle(_make_request("/catalogue", b"{}"))))
            pending_done.set()

        client_thread = threading.Thread(target=pending_client, daemon=True)
        client_thread.start()
        wait_deadline = time.monotonic() + 2.0
        while portal.requests.empty() and time.monotonic() < wait_deadline:
            time.sleep(0.005)
        assert not portal.requests.empty()

        # Bounded stop times out cleanly: observable False return, terminal stop_timed_out state,
        # force_exit requested, listener socket closed, pending request unblocked with 503.
        assert portal.stop(timeout=0.05) is False
        assert portal.state == "stop_timed_out"
        assert portal.server is not None and portal.server.should_exit is True
        assert portal.server.force_exit is True
        assert len(created_sockets) == 1 and created_sockets[0].closed is True
        assert worker.is_alive()
        assert portal.requests.empty()

        client_thread.join(timeout=2.0)
        assert pending_done.is_set()
        pending_response = pending_response_box[0]
        assert pending_response.status_code == 503
        assert "Till unavailable" in json.loads(pending_response.body)["error"]

        # Repeated default stop() while still held does not block for STOP_JOIN_TIMEOUT.
        t0 = time.monotonic()
        assert portal.stop() is False
        assert time.monotonic() - t0 < 0.5
        assert portal.state == "stop_timed_out"

        # No further dispatch or controller/till access is permitted once stopping/stopped.
        canary: Future = Future()
        portal.requests.put_nowait(("/approve", {"token": "synthetic"}, demo.ADMIN, canary))
        portal.dispatch()
        assert canary.cancelled()
        assert host.apply_threads == []
        assert host.applied_count == 0

        after_stop = asyncio.run(portal.handle(_make_request("/catalogue", b"{}")))
        assert after_stop.status_code == 503

        with pytest.raises(RuntimeError, match="stopped"):
            portal.start(tmp_path)

        # Once the held server finally exits, a subsequent stop() observes terminal "stopped".
        release.set()
        worker.join(timeout=2.0)
        assert not worker.is_alive()
        assert portal.stop() is True
        assert portal.state == "stopped"
        assert portal.thread is None
    finally:
        release.set()
        if worker is not None:
            worker.join(timeout=2.0)
        till.close()


def test_portal_startup_readiness_and_failure_transitions(app, tmp_path, monkeypatch) -> None:
    import asyncio
    import socket
    import threading
    import time

    pytest.importorskip("uvicorn")
    pytest.importorskip("starlette")
    from napos.web import server as web_server

    class _FakeSocket:
        def __init__(self, family, socktype) -> None:
            self.closed = False

        def setsockopt(self, level, optname, value) -> None:
            pass

        def bind(self, addr) -> None:
            pass

        def getsockname(self) -> tuple[str, int]:
            return ("127.0.0.1", 8443)

        def close(self) -> None:
            self.closed = True

    class _FakeConfig:
        def __init__(self, asgi_app, **kwargs) -> None:
            self.host = kwargs["host"]
            self.port = kwargs["port"]
            self.backlog = 128
            self.callback_notify = kwargs.get("callback_notify")

        def load(self) -> None:
            pass

    # 1. Idle portal reports not ready immediately without blocking.
    till = demo_till()
    try:
        portal = web_server.Portal(_FakePortalHost(till), demo.ADMIN)
        assert portal.is_ready is False
        t0 = time.monotonic()
        assert portal.wait_until_ready(timeout=2.0) is False
        assert time.monotonic() - t0 < 0.5
    finally:
        till.close()

    # 2. Readiness unblocks deterministically once uvicorn invokes callback_notify.
    allow_notify = threading.Event()
    release_server = threading.Event()

    class _NotifyServer:
        def __init__(self, config) -> None:
            self.config = config
            self.should_exit = False

        def run(self, sockets=None) -> None:
            allow_notify.wait(timeout=2.0)
            if self.config.callback_notify is not None:
                asyncio.run(self.config.callback_notify())
            while not self.should_exit and not release_server.is_set():
                release_server.wait(0.01)

    till = demo_till()
    try:
        portal = web_server.Portal(_FakePortalHost(till), demo.ADMIN)
        with monkeypatch.context() as mp:
            mp.setattr(socket, "socket", _FakeSocket)
            mp.setattr(web_server.uvicorn, "Config", _FakeConfig)
            mp.setattr(web_server.uvicorn, "Server", _NotifyServer)
            portal.start(tmp_path)
        assert portal.is_ready is False
        allow_notify.set()
        assert portal.wait_until_ready(timeout=2.0) is True
        assert portal.is_ready is True
        assert portal.startup_error is None
        assert portal.stop() is True
        assert portal.is_ready is False
        assert portal.state == "stopped"
    finally:
        allow_notify.set()
        release_server.set()
        till.close()

    # 3. Early background startup failure unblocks wait_until_ready immediately and sets state="failed".
    class _FailingServer:
        def __init__(self, config) -> None:
            self.config = config
            self.should_exit = False

        def run(self, sockets=None) -> None:
            raise RuntimeError("synthetic startup failure")

    till = demo_till()
    try:
        with monkeypatch.context() as mp:
            mp.setattr(socket, "socket", _FakeSocket)
            mp.setattr(web_server.uvicorn, "Config", _FakeConfig)
            mp.setattr(web_server.uvicorn, "Server", _FailingServer)
            portal = web_server.Portal(_FakePortalHost(till), demo.ADMIN)
            portal.start(tmp_path)
            t0 = time.monotonic()
            assert portal.wait_until_ready(timeout=2.0) is False
            assert time.monotonic() - t0 < 1.0
            assert portal.state == "failed"
            assert portal.is_ready is False
            assert isinstance(portal.startup_error, RuntimeError)
            assert "synthetic startup failure" in str(portal.startup_error)
            assert portal.stop() is True
            assert portal.state == "stopped"
    finally:
        till.close()

    # 4. Concurrent stop() unblocks wait_until_ready immediately with False.
    entered = threading.Event()
    stop_release = threading.Event()

    class _BlockedStartupServer:
        def __init__(self, config) -> None:
            self.config = config
            self.should_exit = False

        def run(self, sockets=None) -> None:
            entered.set()
            while not self.should_exit and not stop_release.is_set():
                stop_release.wait(0.01)

    till = demo_till()
    try:
        with monkeypatch.context() as mp:
            mp.setattr(socket, "socket", _FakeSocket)
            mp.setattr(web_server.uvicorn, "Config", _FakeConfig)
            mp.setattr(web_server.uvicorn, "Server", _BlockedStartupServer)
            portal = web_server.Portal(_FakePortalHost(till), demo.ADMIN)
            portal.start(tmp_path)
            assert entered.wait(timeout=2.0)
            wait_result: list[bool] = []
            waiter = threading.Thread(target=lambda: wait_result.append(portal.wait_until_ready(timeout=5.0)))
            waiter.start()
            t0 = time.monotonic()
            assert portal.stop() is True
            waiter.join(timeout=2.0)
            assert time.monotonic() - t0 < 1.0
            assert wait_result == [False]
    finally:
        stop_release.set()
        till.close()


def _write_synthetic_mtls_certs(folder) -> tuple[object, object]:
    """Generate synthetic self-signed CA, server, and client certificates for localhost testing."""
    import datetime
    import ipaddress

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    now = datetime.datetime.now(datetime.UTC)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Synthetic Test Admin CA")])
    ca_ski = x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key())
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(ca_ski, critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(ca_ski), critical=False)
        .sign(ca_key, hashes.SHA256())
    )

    leaf_key_usage = x509.KeyUsage(
        digital_signature=True,
        content_commitment=False,
        key_encipherment=False,
        data_encipherment=False,
        key_agreement=False,
        key_cert_sign=False,
        crl_sign=False,
        encipher_only=False,
        decipher_only=False,
    )

    server_key = ec.generate_private_key(ec.SECP256R1())
    server_cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")]))
        .issuer_name(ca_name)
        .public_key(server_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(leaf_key_usage, critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(server_key.public_key()), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(ca_ski), critical=False)
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.DNSName("localhost"), x509.IPAddress(ipaddress.IPv4Address("127.0.0.1"))]
            ),
            critical=False,
        )
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .sign(ca_key, hashes.SHA256())
    )

    client_key = ec.generate_private_key(ec.SECP256R1())
    client_cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Synthetic Admin Client")]))
        .issuer_name(ca_name)
        .public_key(client_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(leaf_key_usage, critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(client_key.public_key()), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(ca_ski), critical=False)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False)
        .sign(ca_key, hashes.SHA256())
    )

    ca_path = folder / "admin-ca.pem"
    server_cert_path = folder / "server.pem"
    server_key_path = folder / "server.key"
    client_cert_path = folder / "client.pem"
    client_key_path = folder / "client.key"

    ca_path.write_bytes(ca_cert.public_bytes(serialization.Encoding.PEM))
    server_cert_path.write_bytes(server_cert.public_bytes(serialization.Encoding.PEM))
    server_key_path.write_bytes(
        server_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    client_cert_path.write_bytes(client_cert.public_bytes(serialization.Encoding.PEM))
    client_key_path.write_bytes(
        client_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return client_cert_path, client_key_path


def test_portal_actual_localhost_mtls_synthetic_lifecycle(app, tmp_path) -> None:
    import http.client
    import json
    import os
    import socket
    import ssl
    import threading
    import time
    from contextlib import suppress

    pytest.importorskip("uvicorn")
    pytest.importorskip("starlette")
    pytest.importorskip("cryptography")
    from napos.web.server import HEADERS, Portal

    client_cert_path, client_key_path = _write_synthetic_mtls_certs(tmp_path)
    ssl_ctx = ssl.create_default_context(ssl.Purpose.SERVER_AUTH, cafile=str(tmp_path / "admin-ca.pem"))
    if hasattr(ssl, "VERIFY_X509_STRICT"):
        ssl_ctx.verify_flags |= ssl.VERIFY_X509_STRICT
    ssl_ctx.load_cert_chain(certfile=str(client_cert_path), keyfile=str(client_key_path))

    till = demo_till()
    host = _FakePortalHost(till)
    portal = Portal(host, demo.ADMIN)
    main_thread_id = threading.get_ident()
    try:
        portal.start(tmp_path, port=0)
        assert portal.state == "running"
        bound_port = portal.port
        assert bound_port > 0

        def portal_diagnostics() -> str:
            return (
                f"state={portal.state!r}, is_ready={portal.is_ready}, "
                f"thread_alive={portal.thread is not None and portal.thread.is_alive()}, "
                f"server_started={portal.server is not None and portal.server.started}, "
                f"startup_error={portal.startup_error!r}"
            )

        # Wait deterministically for uvicorn to finish startup and enter its serving loop.
        assert portal.wait_until_ready(timeout=10.0), f"Portal failed to become ready ({portal_diagnostics()})"
        assert portal.is_ready

        def https_request(
            method: str, path: str, payload: dict[str, object] | None = None
        ) -> tuple[int, dict[str, str], bytes]:
            box: list[tuple[int, dict[str, str], bytes]] = []
            err: list[BaseException] = []
            phase = ["init"]
            active_conn: list[http.client.HTTPSConnection] = []
            done = threading.Event()
            socket_timeout = 4.0
            request_timeout = 10.0

            def call() -> None:
                try:
                    conn = http.client.HTTPSConnection("127.0.0.1", bound_port, context=ssl_ctx, timeout=socket_timeout)
                    active_conn.append(conn)
                    try:
                        req_headers = {"Host": f"localhost:{bound_port}"}
                        body_bytes: bytes | None = None
                        if payload is not None:
                            req_headers["Origin"] = f"https://localhost:{bound_port}"
                            req_headers["Content-Type"] = "application/json"
                            body_bytes = json.dumps(payload).encode("utf-8")
                        phase[0] = "connect"
                        conn.connect()
                        phase[0] = "request"
                        conn.request(method, path, body=body_bytes, headers=req_headers)
                        phase[0] = "getresponse"
                        resp = conn.getresponse()
                        phase[0] = "read"
                        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
                        body_data = resp.read()
                        box.append((resp.status, resp_headers, body_data))
                        phase[0] = "done"
                    finally:
                        conn.close()
                except BaseException as exc:  # noqa: BLE001
                    err.append(exc)
                finally:
                    done.set()

            thread = threading.Thread(target=call, daemon=True)
            thread.start()
            deadline = time.monotonic() + request_timeout
            while not done.is_set() and time.monotonic() < deadline:
                app.processEvents()
                done.wait(0.005)
            timed_out = not done.is_set()
            if timed_out and active_conn:
                sock = active_conn[0].sock
                if sock is not None:
                    with suppress(OSError):
                        sock.close()
                with suppress(OSError):
                    active_conn[0].close()
            thread.join(timeout=2.0)
            if timed_out:
                pytest.fail(
                    f"HTTPS {method} {path} timed out after {request_timeout:.1f}s "
                    f"(phase={phase[0]!r}, done={done.is_set()}, err={err!r}, {portal_diagnostics()})"
                )
            if err:
                raise AssertionError(
                    f"HTTPS {method} {path} failed during phase={phase[0]!r} ({portal_diagnostics()})"
                ) from err[0]
            assert done.is_set(), f"HTTPS {method} {path} did not complete (phase={phase[0]!r}, {portal_diagnostics()})"
            return box[0]

        # 1. Static asset over real localhost mTLS.
        status, resp_headers, body = https_request("GET", "/")
        assert status == 200
        assert b"<html" in body.lower()
        for key, value in HEADERS.items():
            assert resp_headers[key.lower()] == value

        # 2. Live /catalogue -> /review -> /approve round-trip through real uvicorn + Qt dispatch.
        status, _, body = https_request("POST", "/catalogue", {})
        assert status == 200
        catalogue_view = json.loads(body)
        bread = next(row for row in catalogue_view["products"] if row["key"] == "bread")

        proposal = {
            "shop": "Synthetic Test Shop",
            "footer": "Thank you",
            "previous": [catalogue_view["shop"], catalogue_view["footer"], catalogue_view["currency"]["code"]],
            "products": [dict(bread, cents=787)],
        }
        status, _, body = https_request("POST", "/review", proposal)
        assert status == 200
        review = json.loads(body)
        assert review["token"]

        status, _, body = https_request("POST", "/approve", {"token": review["token"]})
        assert status == 200
        assert json.loads(body)["saved"] is True
        assert till.products["bread"].price == 787
        assert host.applied_count == 1
        assert host.apply_threads == [main_thread_id, main_thread_id]

        # 3. Clean stop releases server thread and listening socket.
        assert portal.stop() is True
        assert portal.state == "stopped"
        assert portal.thread is None

        with pytest.raises(OSError), socket.create_connection(("127.0.0.1", bound_port), timeout=1.0):
            pass

        # Ephemeral port can be rebound immediately after stop().
        rebind = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if os.name == "posix":
                rebind.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            rebind.bind(("127.0.0.1", bound_port))
        finally:
            rebind.close()
    finally:
        portal.stop()
        till.close()


def test_web_admin_currency_labels_and_summaries_for_jpy_eur_and_usd(tmp_path) -> None:
    from pathlib import Path

    from napos.domain.sale import Product
    from napos.domain.shop import ShopProfile
    from napos.services.till import open_trial

    # Static assets must not hardcode "Price in cents" or "¢".
    web_dir = Path(__file__).resolve().parents[1] / "src" / "napos" / "web"
    assert "Price in cents" not in (web_dir / "index.html").read_text(encoding="utf-8")
    app_js = (web_dir / "app.js").read_text(encoding="utf-8")
    assert "Price in cents" not in app_js
    assert '"¢"' not in app_js

    # 1. JPY (0-decimal)
    jpy_till = open_trial(tmp_path / "jpy", [], demo.TAX, demo.people())
    try:
        jpy_till.complete_setup("4821", shop=ShopProfile(name="Kyoto Shop", currency_code="JPY"))
        jpy_till.put_product(Product("tea", "Green Tea", 500, "Drinks", pack_name="Case", pack_size=6, pack_price=2800))
        admin_name = jpy_till.admins()[0].name
        editor = Catalogue(jpy_till, admin_name)
        snap = editor.snapshot()
        assert snap["currency"]["code"] == "JPY"
        assert snap["currency"]["priceColumn"] == "Price (JPY)"
        assert snap["currency"]["priceAria"] == "Price in JPY"
        assert "cents" not in snap["currency"]["priceColumn"].lower()
        row = snap["products"][0]
        assert row["cents"] == 500
        assert row["packLabel"] == "¥2,800"

        review = editor.review(
            {
                "shop": snap["shop"],
                "footer": snap["footer"],
                "previous": [snap["shop"], snap["footer"], snap["currency"]["code"]],
                "products": [dict(row, cents=600)],
            }
        )
        summary_text = " ".join(review["summary"])
        assert "¥500 per item" in summary_text
        assert "¥600 per item" in summary_text
        assert "6 for ¥2,800" in summary_text
        assert "¢" not in summary_text

        with pytest.raises(ValueError, match="whole JPY"):
            editor.review(
                {
                    "shop": snap["shop"],
                    "footer": snap["footer"],
                    "previous": [snap["shop"], snap["footer"], snap["currency"]["code"]],
                    "products": [dict(row, cents=-1)],
                }
            )
    finally:
        jpy_till.close()

    # 2. EUR (2-decimal, minor unit 'c')
    eur_till = open_trial(tmp_path / "eur", [], demo.TAX, demo.people())
    try:
        eur_till.complete_setup("4821", shop=ShopProfile(name="Lyon Bakery", currency_code="EUR"))
        eur_till.put_product(
            Product("tart", "Apple Tart", 450, "Bakery", pack_name="Box", pack_size=4, pack_price=1600)
        )
        admin_name = eur_till.admins()[0].name
        editor = Catalogue(eur_till, admin_name)
        snap = editor.snapshot()
        assert snap["currency"]["code"] == "EUR"
        assert snap["currency"]["priceColumn"] == "Price (EUR c)"
        row = snap["products"][0]
        assert row["packLabel"] == "1600c"

        review = editor.review(
            {
                "shop": snap["shop"],
                "footer": snap["footer"],
                "previous": [snap["shop"], snap["footer"], snap["currency"]["code"]],
                "products": [dict(row, cents=500)],
            }
        )
        summary_text = " ".join(review["summary"])
        assert "450c per item" in summary_text
        assert "500c per item" in summary_text
        assert "4 for 1600c" in summary_text
        assert "¢" not in summary_text
    finally:
        eur_till.close()


def test_web_review_rejects_stale_snapshot_after_currency_switch(editor) -> None:
    from napos.web.catalogue import CatalogueError

    snap = editor.snapshot()
    assert snap["currency"]["code"] == "USD"
    row = next(r for r in snap["products"] if r["key"] == "bread")

    # Switch shop currency from USD to CAD while the web editor still holds the USD snapshot.
    editor.till.set_shop_profile(replace(editor.till.shop_profile, currency_code="CAD"))

    with pytest.raises(CatalogueError, match="Reload first") as exc_info:
        editor.review(
            {
                "shop": snap["shop"],
                "footer": snap["footer"],
                "previous": [snap["shop"], snap["footer"], snap["currency"]["code"]],
                "products": [dict(row, cents=row["cents"] + 50)],
            }
        )
    assert exc_info.value.code == "stale_revision"

    # After reloading the snapshot under CAD, review succeeds.
    reloaded = editor.snapshot()
    assert reloaded["currency"]["code"] == "CAD"
    reloaded_row = next(r for r in reloaded["products"] if r["key"] == "bread")
    result = editor.review(
        {
            "shop": reloaded["shop"],
            "footer": reloaded["footer"],
            "previous": [reloaded["shop"], reloaded["footer"], reloaded["currency"]["code"]],
            "products": [dict(reloaded_row, cents=reloaded_row["cents"] + 50)],
        }
    )
    assert result["token"]
