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
        "previous": [view["shop"], view["footer"]],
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

    def fail(profile):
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
        portal.requests.put(("/approve", {"token": draft["token"]}, reply))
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
        portal.requests.put(("/catalogue", {}, first))
        portal.requests.put(("/catalogue", {}, cancelled))
        portal.requests.put(("/catalogue", {}, third))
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
        portal.requests.put(("/approve", {"token": draft["token"]}, reply))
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
            events.append(f"portal.init:{administrator}")

        def start(self, folder) -> None:
            events.append("portal.start")

        def stop(self) -> None:
            events.append("portal.stop")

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
