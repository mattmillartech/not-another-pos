"""The file and wire boundary can be verified without loading Qt."""

from __future__ import annotations

import errno
import json
import os
import stat
import subprocess
import sys
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace

import anyio
import anyio.lowlevel
import pytest
from mcp import Client, StdioServerParameters, types
from sqlcipher3 import dbapi2 as sqlcipher

from napos import demo
from napos.agent import exchange as exchange_module
from napos.agent import sdk as sdk_module
from napos.agent import server as server_module
from napos.agent.exchange import ACCESS, CATALOG, LOCK, REQUEST, RESULTS, Exchange, ExchangeBusy, read_json
from napos.agent.protocol import MAX_BASE64, MAX_PENDING, MAX_PROPOSAL, Proposal
from napos.agent.sdk import MAX_FRAME
from napos.agent.server import Connector
from napos.domain.sale import Product
from napos.services import agent as agent_service
from napos.services.agent import AgentDesk
from napos.services.till import SaveFailed, open_demo

PRODUCT = Product(
    "fixture",
    "A paper kite",
    725,
    "Toys",
    stock=1000,
    eligible=frozenset({"private"}),
    barcode="12345678",
    code="93",
)


@pytest.fixture
def desk(tmp_path: Path) -> Iterator[AgentDesk]:
    till = open_demo([PRODUCT], demo.TAX, (), demo.people())
    try:
        yield AgentDesk(till, tmp_path / "exchange")
    finally:
        till.close()


def test_connector_import_does_not_load_till() -> None:
    code = """
import sys
import napos.agent.server
assert not [name for name in sys.modules if name.startswith((
    'napos.data', 'napos.services', 'sqlcipher', 'PySide6',
))]
"""
    subprocess.run([sys.executable, "-c", code], check=True)


def test_exact_export_and_revocation(desk: AgentDesk) -> None:
    connector = Connector(desk.exchange.folder)
    assert not desk.exchange.folder.exists()
    desk.enable()
    assert connector.list_products(False) == [
        {
            "product_key": PRODUCT.key,
            "name": PRODUCT.name,
            "category": PRODUCT.category,
            "unit": "",
            "weighed": False,
            "price_cents": 725,
            "hidden": False,
            "has_picture": False,
            "barcode": "12345678",
            "short_code": "93",
            "pack_name": "",
            "pack_size": 0,
            "pack_price_cents": 0,
            "decimals": False,
        }
    ]
    with pytest.raises(ValueError, match="no open picture request"):
        connector.propose("picture", PRODUCT.key, "", {"image_base64": "YQ=="})
    desk.ask()
    assert connector.get_request()["product_keys"] == [PRODUCT.key]
    connector.propose("picture", PRODUCT.key, "", {"image_base64": "YQ=="}, request_id=desk.request)
    desk.reset()
    assert not any((desk.exchange.folder / name).exists() for name in (ACCESS, CATALOG, REQUEST, RESULTS))
    assert not any(path.exists() for path in desk.exchange.slots())
    with pytest.raises(ValueError, match="off"):
        connector.list_products(False)


def test_change_requires_current_revision_and_is_audited(desk: AgentDesk) -> None:
    desk.enable()
    connector = Connector(desk.exchange.folder)
    stale = connector.propose("change", PRODUCT.key, "", {"price_cents": 800})["id"]
    desk.till.put_product(replace(PRODUCT, price=750), actor="Example admin")
    desk.till.put_product(PRODUCT, actor="Example admin")
    desk.refresh()
    item = desk.proposals[stale]
    count, problems = desk.decide([item], True, "Example admin", bytes)
    assert count == 0 and "changed" in problems[0]
    assert desk.till.products[PRODUCT.key].price == 725
    assert desk.decide([item], False, "Example admin", bytes) == (1, [])
    fresh = connector.propose("change", PRODUCT.key, "", {"price_cents": 800})["id"]
    desk.refresh()
    item = desk.proposals[fresh]
    with pytest.raises(ValueError, match="authorization"):
        desk.decide([item], True, "", bytes)
    assert desk.decide([item], True, "Example admin", bytes) == (1, [])
    assert desk.till.products[PRODUCT.key].price == 800
    rows = desk.till.store.db.execute("SELECT actor, kind, decision, before, after FROM catalog_audit ORDER BY id")
    events = list(rows)
    assert [row[1:3] for row in events] == [
        ("manual price", "approved"),
        ("manual price", "approved"),
        ("change", "rejected"),
        ("change", "approved"),
    ]
    assert events[-1][0] == "Example admin"
    assert json.loads(events[-1][3])["price_cents"] == 725
    assert json.loads(events[-1][4])["price_cents"] == 800
    assert {row["id"]: row["status"] for row in connector.list_proposals()} == {stale: "rejected", fresh: "approved"}


def test_audited_price_save_survives_failed_post_write_read(desk: AgentDesk, monkeypatch: pytest.MonkeyPatch) -> None:
    def unavailable(*args: object) -> list[Product]:
        raise sqlcipher.OperationalError("busy")

    monkeypatch.setattr(desk.till.store, "products", unavailable)
    desk.till.put_product(replace(PRODUCT, price=815), actor="Example admin")
    assert desk.till.products[PRODUCT.key].price == 815
    before, after = desk.till.store.db.execute("SELECT before, after FROM catalog_audit").fetchone()
    assert json.loads(before)["price_cents"] == 725
    assert json.loads(after)["price_cents"] == 815


def test_new_request_and_replaced_file_invalidate_review(desk: AgentDesk) -> None:
    desk.enable()
    desk.ask()
    connector = Connector(desk.exchange.folder)
    previous_request = desk.request
    proposed = connector.propose("picture", PRODUCT.key, "", {"image_base64": "YQ=="}, request_id=previous_request)[
        "id"
    ]
    desk.refresh()
    before = desk.proposals[proposed]
    desk.ask()
    assert "no longer covers" in desk.decide([before], True, "Example admin", bytes)[1][0]
    with pytest.raises(ValueError, match="request changed"):
        connector.propose("picture", PRODUCT.key, "", {"image_base64": "YQ=="}, request_id=previous_request)
    proposed = connector.propose("change", PRODUCT.key, "", {"name": "New name"})["id"]
    desk.refresh()
    before = desk.proposals[proposed]
    with desk.exchange.locked():
        known = desk.exchange.pending(desk.epoch)
        path = next(path for path, item in known.items() if item.id == proposed)
        path.write_text(json.dumps(replace(before, fields={"name": "Swapped name"}).json()))
    assert desk.decide([before], True, "Example admin", bytes)[0] == 0
    assert desk.till.products[PRODUCT.key].name == PRODUCT.name


def test_committed_decision_is_reported_even_if_publication_fails(
    desk: AgentDesk, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk.enable()
    connector = Connector(desk.exchange.folder)
    item_id = connector.propose("change", PRODUCT.key, "", {"price_cents": 815})["id"]
    desk.refresh()
    write = desk.exchange.write

    def fail_catalogue(name: str, value: object) -> None:
        if name == CATALOG:
            raise OSError("export fixture failure")
        write(name, value)

    monkeypatch.setattr(desk.exchange, "write", fail_catalogue)
    count, problems = desk.decide([desk.proposals[item_id]], True, "Example admin", bytes)
    assert count == 1
    assert "export could not be updated" in problems[0]
    assert desk.till.products[PRODUCT.key].price == 815
    assert desk.till.store.proposal_decided(item_id)


def test_shutdown_revokes_then_waits_for_exchange_cleanup(desk: AgentDesk, monkeypatch: pytest.MonkeyPatch) -> None:
    desk.enable()
    connector = Connector(desk.exchange.folder)
    connector.propose("change", PRODUCT.key, "", {"price_cents": 815})
    revoked = Event()
    revoke = desk.exchange.revoke

    def signal_revocation() -> None:
        revoke()
        revoked.set()

    monkeypatch.setattr(desk.exchange, "revoke", signal_revocation)
    with ThreadPoolExecutor(max_workers=1) as executor:
        with desk.exchange.locked():
            cleanup = executor.submit(desk.reset, wait=True)
            assert revoked.wait(10)
            with pytest.raises(ValueError, match="off"):
                connector.list_products(False)
            assert (desk.exchange.folder / CATALOG).exists()
        cleanup.result(timeout=10)
    assert not (desk.exchange.folder / CATALOG).exists()
    assert not any(path.exists() for path in desk.exchange.slots())


def test_off_till_preserves_unmanaged_directory(desk: AgentDesk) -> None:
    desk.exchange.folder.mkdir()
    unrelated = desk.exchange.folder / CATALOG
    unrelated.write_text("unrelated data")
    desk.reset(wait=True)
    with pytest.raises(ValueError, match="dedicated exchange directory"):
        desk.enable()
    assert unrelated.read_text() == "unrelated data"


def test_only_regular_bounded_files_and_fixed_slots(desk: AgentDesk, tmp_path: Path) -> None:
    desk.enable()
    slot = next(desk.exchange.slots())
    secret = tmp_path / "private"
    secret.write_text("private fixture")
    if sys.platform != "win32":
        slot.symlink_to(secret)
        assert not desk.exchange.pending(desk.epoch)
        slot.unlink()
    os.link(secret, slot)
    assert not desk.exchange.pending(desk.epoch)
    slot.unlink()
    with slot.open("wb") as stream:
        stream.truncate(MAX_PROPOSAL + 1)
    desk.refresh()
    assert not slot.exists()
    assert secret.read_text() == "private fixture"
    connector = Connector(desk.exchange.folder)
    for number in range(MAX_PENDING):
        connector.propose(
            "product",
            "",
            "",
            {"name": f"Fixture {number}", "price_cents": 100, "category": "Toys", "weighed": False, "unit": ""},
        )
    with pytest.raises(ValueError, match="queue is full"):
        connector.propose("change", PRODUCT.key, "", {"hidden": True})


@pytest.mark.parametrize("fields", [{"price_cents": True}, {"hidden": "true"}, {"sales": 12}, {"name": []}])
def test_invalid_types_and_unlisted_fields_fail(desk: AgentDesk, fields: dict[str, object]) -> None:
    desk.enable()
    with pytest.raises(ValueError):
        Proposal.create(desk.epoch, "change", PRODUCT.key, desk.till.catalog_revisions[PRODUCT.key], "", "", fields)


def test_official_sdk_stdio_tools(desk: AgentDesk) -> None:
    desk.enable()

    async def interact() -> None:
        script = "from napos.agent.server import main; main()"
        params = StdioServerParameters(
            command=sys.executable,
            args=["-c", script, "--dir", str(desk.exchange.folder)],
        )
        async with Client(params) as client:
            tools = (await client.list_tools()).tools
            assert {tool.name for tool in tools} == {
                "get_request",
                "list_products",
                "propose_picture",
                "propose_change",
                "propose_product",
                "list_proposals",
            }
            invalid = await client.call_tool("propose_change", {"product_key": PRODUCT.key, "price_cents": "850"})
            assert invalid.is_error
            invalid = await client.call_tool("propose_change", {"product_key": PRODUCT.key, "hidden": None})
            assert invalid.is_error
            valid = await client.call_tool(
                "propose_change", {"product_key": PRODUCT.key, "price_cents": 850, "name": None, "hidden": None}
            )
            assert not valid.is_error
        assert desk.refresh() and len(desk.proposals) == 1
        assert next(iter(desk.proposals.values())).fields == {"price_cents": 850}

    anyio.run(interact)


@pytest.mark.skipif(sys.platform == "win32", reason="Windows does not open a directory this way")
def test_a_directory_in_place_of_a_file_leaks_no_descriptor(desk: AgentDesk, monkeypatch: pytest.MonkeyPatch) -> None:
    desk.enable()
    slot = next(desk.exchange.slots())
    slot.mkdir()
    opened: list[int] = []
    open_regular = exchange_module._open_regular

    def remember(path: Path, writable: bool) -> int:
        opened.append(open_regular(path, writable))
        return opened[-1]

    monkeypatch.setattr(exchange_module, "_open_regular", remember)
    with pytest.raises(ValueError, match="regular files"):
        read_json(slot, MAX_PROPOSAL)
    assert len(opened) == 1
    with pytest.raises(OSError) as closed:
        os.fstat(opened[0])
    assert closed.value.errno == errno.EBADF
    desk.refresh()
    assert slot.is_dir() and not desk.proposals and not desk.problem


def test_an_unreadable_proposal_is_kept_and_reported(desk: AgentDesk, monkeypatch: pytest.MonkeyPatch) -> None:
    desk.enable()
    connector = Connector(desk.exchange.folder)
    first = connector.propose("change", PRODUCT.key, "", {"price_cents": 800})["id"]
    second = connector.propose("change", PRODUCT.key, "", {"price_cents": 900})["id"]
    slot = next(desk.exchange.slots())
    read = exchange_module._read_json

    def denied(path: Path, limit: int) -> tuple[object, exchange_module.Stamp]:
        if path == slot:
            raise PermissionError(errno.EACCES, "Permission denied")
        return read(path, limit)

    with monkeypatch.context() as patch:
        patch.setattr(exchange_module, "_read_json", denied)
        desk.refresh()
        assert slot.exists()
        assert list(desk.proposals) == [second]
        assert desk.problem == "A proposal could not be read: Permission denied."
    desk.refresh()
    assert set(desk.proposals) == {first, second} and not desk.problem


def test_a_failed_first_publication_leaves_access_off(desk: AgentDesk, monkeypatch: pytest.MonkeyPatch) -> None:
    def unavailable(*args: object) -> list[dict[str, str]]:
        raise sqlcipher.OperationalError("busy")

    with monkeypatch.context() as patch:
        patch.setattr(desk.till.store, "proposal_results", unavailable)
        with pytest.raises(SaveFailed):
            desk.enable()
    assert not desk.epoch
    assert not desk.refresh()
    assert not any((desk.exchange.folder / name).exists() for name in (ACCESS, CATALOG, RESULTS))


@pytest.fixture
def held(desk: AgentDesk) -> Iterator[Event]:
    """Another process holding the lock, until the event is set."""
    desk.enable()
    taken, release = Event(), Event()

    def hold() -> None:
        with Exchange(desk.exchange.folder).locked():
            taken.set()
            release.wait(5)  # an endless wait for the lock then ends, and the test fails

    holder = Thread(target=hold)
    holder.start()
    assert taken.wait(10)
    yield release
    release.set()
    holder.join()


def test_cleanup_gives_up_on_a_lock_that_stays_held(
    desk: AgentDesk, held: Event, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(agent_service, "LOCK_WAIT", 0.2)
    with pytest.raises(ValueError, match="busy"):
        desk.reset(wait=True)
    assert not desk.epoch
    assert not (desk.exchange.folder / ACCESS).exists()
    assert (desk.exchange.folder / CATALOG).exists()


def test_a_decision_waits_a_moment_for_the_lock(desk: AgentDesk, held: Event, monkeypatch: pytest.MonkeyPatch) -> None:
    item = Proposal.create(
        desk.epoch, "change", PRODUCT.key, desk.till.catalog_revisions[PRODUCT.key], "", "", {"price_cents": 800}
    )
    next(desk.exchange.slots()).write_text(json.dumps(item.json()))
    try_lock = exchange_module._try_lock

    def release_once_refused(fd: int) -> None:
        try:
            try_lock(fd)
        except OSError:
            held.set()
            raise

    monkeypatch.setattr(exchange_module, "_try_lock", release_once_refused)
    assert desk.decide([item], True, "Example admin", bytes) == (1, [])


@pytest.mark.skipif(sys.platform == "win32", reason="making links needs a privilege on Windows")
def test_links_are_followed_above_the_exchange_only(desk: AgentDesk, tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    (tmp_path / "link").symlink_to(real)
    linked = AgentDesk(desk.till, tmp_path / "link" / "exchange")
    linked.enable()
    assert Connector(tmp_path / "link" / "exchange").list_products(False)
    assert (real / "exchange" / LOCK).exists()
    linked.reset()

    (tmp_path / "root").symlink_to(real / "exchange")
    with pytest.raises((ValueError, OSError)):
        AgentDesk(desk.till, tmp_path / "root").enable()
    inbox = real / "exchange" / "inbox"
    inbox.rmdir()
    inbox.symlink_to(tmp_path)
    with pytest.raises((ValueError, OSError)):
        linked.enable()


def _frame(request_id: int, note: str, *, id_last: bool = False, size: int = 0) -> bytes:
    """A tools/call line, padded to `size` bytes with its newline when one is given."""
    call = {"name": "list_products", "arguments": {"note": note} if note else {}}
    message: dict[str, object] = {"jsonrpc": "2.0", "id": request_id, "method": "tools/call", "params": call}
    if id_last:
        message = {"method": "tools/call", "params": {**call, "id": 999}, "jsonrpc": "2.0", "id": request_id}
    line = json.dumps(message).encode()
    if size:
        call["arguments"] = {"note": note + "x" * (size - len(line) - 1)}
        line = json.dumps(message).encode()
    return line + b"\n"


def test_oversized_frames_are_answered_and_the_session_goes_on(desk: AgentDesk) -> None:
    desk.enable()
    script = "from napos.agent.server import main; main()"
    command = [sys.executable, "-c", script, "--dir", str(desk.exchange.folder)]
    hello = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}},
    }
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as process:
        assert process.stdin and process.stdout

        def exchange(line: bytes) -> dict:
            process.stdin.write(line)
            process.stdin.flush()
            return json.loads(process.stdout.readline())

        assert exchange(json.dumps(hello).encode() + b"\n")["id"] == 1
        process.stdin.write(b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
        for number, frame in enumerate(
            (
                _frame(2, "x" * (MAX_FRAME + 200_000)),
                _frame(3, "x" * (MAX_FRAME + 200_000), id_last=True),
                _frame(4, "x", size=MAX_FRAME + 1),  # its newline is the last byte of the first read
            ),
            start=2,
        ):
            reply = exchange(frame)
            assert reply["id"] == number and reply["error"]["message"] == "Request exceeds the size limit."
        largest = exchange(_frame(5, "x", size=MAX_FRAME))  # parsed, then refused for its extra argument
        assert largest["id"] == 5 and largest["result"]["isError"]
        normal = exchange(_frame(6, ""))
        assert normal["id"] == 6 and not normal["result"].get("isError")
        process.stdin.close()


def _deny(patch: pytest.MonkeyPatch, denied: Path) -> None:
    """Answer for a file as Windows does when it may not be opened: no link count, and no reading."""
    lstat, read = Path.lstat, exchange_module._read_json
    listed = SimpleNamespace(st_mode=stat.S_IFREG, st_nlink=0, st_dev=0, st_ino=0, st_size=1)
    listed.st_mtime_ns = listed.st_ctime_ns = 0

    def fake_lstat(path: Path) -> object:
        return listed if path == denied else lstat(path)

    def fake_read(path: Path, limit: int) -> tuple[object, exchange_module.Stamp]:
        if path == denied:
            raise PermissionError(errno.EACCES, "Permission denied")
        return read(path, limit)

    patch.setattr(Path, "lstat", fake_lstat)
    patch.setattr(exchange_module, "_read_json", fake_read)


def test_a_file_listed_without_a_link_count_is_not_removed(desk: AgentDesk, monkeypatch: pytest.MonkeyPatch) -> None:
    desk.enable()
    item = Connector(desk.exchange.folder).propose("change", PRODUCT.key, "", {"price_cents": 800})["id"]
    slot = next(desk.exchange.slots())
    with monkeypatch.context() as patch:
        _deny(patch, slot)
        desk.refresh()
        assert desk.problem == "A proposal could not be read: Permission denied."
    assert slot.exists()
    desk.refresh()
    assert list(desk.proposals) == [item]


def test_approving_an_unreadable_proposal_says_why(desk: AgentDesk, monkeypatch: pytest.MonkeyPatch) -> None:
    desk.enable()
    Connector(desk.exchange.folder).propose("change", PRODUCT.key, "", {"price_cents": 800})
    desk.refresh()
    captured = list(desk.proposals.values())
    slot = next(desk.exchange.slots())
    with monkeypatch.context() as patch:
        _deny(patch, slot)
        assert desk.decide(captured, True, "Example admin", bytes) == (
            0,
            ["A proposal could not be read: Permission denied."],
        )
    assert slot.exists() and desk.till.products[PRODUCT.key].price == 725


def test_a_loop_of_links_is_refused_without_stopping_the_start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def looped(path: Path, strict: bool = False) -> Path:
        raise RuntimeError("Symlink loop")  # what Python 3.12 does

    with monkeypatch.context() as patch:
        patch.setattr(Path, "resolve", looped)
        exchange = Exchange(tmp_path / "file" / "exchange")
    assert exchange.folder == tmp_path / "file" / "exchange"
    (tmp_path / "file").write_text("not a directory")
    with pytest.raises(ValueError, match="real directories"):
        exchange.initialise()


def test_cancel_request_clears_request_while_keeping_access_and_proposals(desk: AgentDesk) -> None:
    desk.enable()
    connector = Connector(desk.exchange.folder)
    desk.ask()
    request_id = desk.request
    assert (desk.exchange.folder / REQUEST).exists()
    change_id = connector.propose("change", PRODUCT.key, "Adjust price", {"price_cents": 800})["id"]
    pic_id = connector.propose("picture", PRODUCT.key, "Kite photo", {"image_base64": "YQ=="}, request_id=request_id)[
        "id"
    ]
    desk.refresh()
    epoch_before = desk.epoch
    assert set(desk.proposals) == {change_id, pic_id}

    desk.cancel_request()
    assert desk.epoch == epoch_before
    assert not desk.request
    assert not desk.requested
    assert not (desk.exchange.folder / REQUEST).exists()
    assert set(desk.proposals) == {change_id, pic_id}
    assert connector.get_request() == {}
    with pytest.raises(ValueError, match="no open picture request"):
        connector.propose("picture", PRODUCT.key, "", {"image_base64": "YQ=="}, request_id=request_id)

    # Idempotent while access is on; refuses once access is off.
    desk.cancel_request()
    desk.reset()
    with pytest.raises(ValueError, match="off"):
        desk.cancel_request()


@pytest.mark.parametrize("method", ["list_products", "get_request", "propose", "list_proposals"])
def test_connector_waits_for_briefly_held_lock(
    desk: AgentDesk, held: Event, monkeypatch: pytest.MonkeyPatch, method: str
) -> None:
    connector = Connector(desk.exchange.folder)
    try_lock = exchange_module._try_lock
    contended = False

    def release_once_refused(fd: int) -> None:
        nonlocal contended
        try:
            try_lock(fd)
        except OSError:
            contended = True
            held.set()
            raise

    monkeypatch.setattr(exchange_module, "_try_lock", release_once_refused)
    if method == "list_products":
        result: object = connector.list_products(False)
        assert isinstance(result, list) and len(result) == 1
    elif method == "get_request":
        assert connector.get_request() == {}
    elif method == "propose":
        proposed = connector.propose("change", PRODUCT.key, "", {"price_cents": 800})
        assert proposed["status"] == "pending"
    else:
        assert connector.list_proposals() == []
    assert contended


def test_connector_times_out_when_lock_held_longer_than_wait(
    desk: AgentDesk, held: Event, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(server_module, "CONNECTOR_LOCK_WAIT", 0.15)
    connector = Connector(desk.exchange.folder)

    with pytest.raises(ExchangeBusy, match=r"^The exchange is busy\. Try again\.$"):
        connector.list_products(False)

    async def call_over_sdk() -> types.CallToolResult:
        params = types.CallToolRequestParams(name="list_products", arguments={})
        return await sdk_module._call_tool(connector, params)

    result = anyio.run(call_over_sdk)
    assert result.is_error
    assert len(result.content) == 1
    assert isinstance(result.content[0], types.TextContent)
    assert result.content[0].text == "The exchange is busy. Try again."


def test_connector_fails_if_access_revoked_while_waiting_for_lock(
    desk: AgentDesk, held: Event, monkeypatch: pytest.MonkeyPatch
) -> None:
    connector = Connector(desk.exchange.folder)
    try_lock = exchange_module._try_lock

    def revoke_and_release_once_refused(fd: int) -> None:
        try:
            try_lock(fd)
        except OSError:
            desk.exchange.revoke()
            held.set()
            raise

    monkeypatch.setattr(exchange_module, "_try_lock", revoke_and_release_once_refused)
    with pytest.raises(ValueError, match="Agent access is off"):
        connector.list_products(False)


def test_call_tool_offloads_blocking_io_and_keeps_heartbeat_responsive(
    desk: AgentDesk, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk.enable()
    connector = Connector(desk.exchange.folder)
    worker_threads: list[int] = []
    worker_entered = threading.Event()
    release_worker = threading.Event()
    woken_by_heartbeat = False

    def slow_list_products(missing_picture_only: bool) -> list[dict[str, object]]:
        nonlocal woken_by_heartbeat
        worker_threads.append(threading.get_ident())
        worker_entered.set()
        woken_by_heartbeat = release_worker.wait(timeout=10.0)
        return []

    monkeypatch.setattr(connector, "list_products", slow_list_products)

    async def run_with_heartbeat() -> tuple[int, types.CallToolResult, int]:
        loop_thread = threading.get_ident()
        ticks_while_blocked = 0
        done = anyio.Event()

        async def heartbeat() -> None:
            nonlocal ticks_while_blocked
            try:
                while not worker_entered.is_set() and not done.is_set():
                    await anyio.lowlevel.checkpoint()
                while ticks_while_blocked < 5 and not done.is_set():
                    ticks_while_blocked += 1
                    await anyio.lowlevel.checkpoint()
            finally:
                release_worker.set()

        async def invoke() -> types.CallToolResult:
            try:
                params = types.CallToolRequestParams(name="list_products", arguments={})
                return await sdk_module._call_tool(connector, params)
            finally:
                done.set()

        result_box: list[types.CallToolResult] = []

        async def run_invoke() -> None:
            result_box.append(await invoke())

        try:
            async with anyio.create_task_group() as group:
                group.start_soon(heartbeat)
                group.start_soon(run_invoke)
        finally:
            release_worker.set()

        return loop_thread, result_box[0], ticks_while_blocked

    loop_thread, result, ticks_while_blocked = anyio.run(run_with_heartbeat)
    assert not result.is_error
    assert worker_threads and worker_threads[0] != loop_thread
    assert woken_by_heartbeat is True
    assert ticks_while_blocked >= 5


def _error_text(result: types.CallToolResult) -> str:
    assert result.is_error
    assert len(result.content) == 1
    assert isinstance(result.content[0], types.TextContent)
    return result.content[0].text


def test_validation_errors_report_sanitized_fields_and_omit_raw_values(desk: AgentDesk) -> None:
    desk.enable()
    connector = Connector(desk.exchange.folder)

    async def call(name: str, arguments: dict[str, object]) -> str:
        params = types.CallToolRequestParams(name=name, arguments=arguments)
        return _error_text(await sdk_module._call_tool(connector, params))

    async def check_all() -> None:
        # propose_change: wrong type, missing required field, unknown extra key
        wrong_price = await call("propose_change", {"product_key": PRODUCT.key, "price_cents": "SECRET_PRICE_850"})
        assert "price_cents" in wrong_price and "int_type" in wrong_price
        assert "SECRET_PRICE_850" not in wrong_price

        missing_key = await call("propose_change", {})
        assert "product_key" in missing_key and "missing" in missing_key

        extra_key = await call("propose_change", {"product_key": PRODUCT.key, "bogus": "SECRET_EXTRA_VAL"})
        assert "bogus" in extra_key and "extra_forbidden" in extra_key
        assert "SECRET_EXTRA_VAL" not in extra_key

        # propose_picture: oversized image_base64 and short request_id must not echo raw payload
        huge_image = "SECRET_IMAGE_DATA_" + ("A" * (MAX_BASE64 + 10))
        bad_picture = await call(
            "propose_picture",
            {"product_key": PRODUCT.key, "image_base64": huge_image, "request_id": "SECRET_SHORT_REQ"},
        )
        assert "image_base64" in bad_picture and "string_too_long" in bad_picture
        assert "request_id" in bad_picture and "string_too_short" in bad_picture
        assert "SECRET_IMAGE_DATA_" not in bad_picture
        assert "SECRET_SHORT_REQ" not in bad_picture
        assert len(bad_picture) <= sdk_module._MAX_VALIDATION_CHARS

        # propose_product: wrong types on required fields
        bad_product = await call("propose_product", {"name": 12345, "price_cents": True, "category": "Toys"})
        assert "name" in bad_product and "string_type" in bad_product
        assert "price_cents" in bad_product and "int_type" in bad_product
        assert "12345" not in bad_product

        # list_products: invalid bool, oversized extra key name, and many extra keys are bounded
        bad_list = await call("list_products", {"missing_picture_only": "SECRET_BOOL_STR"})
        assert "missing_picture_only" in bad_list and "bool_type" in bad_list
        assert "SECRET_BOOL_STR" not in bad_list

        huge_key_name = "k" * 500
        many_extras: dict[str, object] = {huge_key_name: "SECRET_HUGE_VAL"}
        for index in range(10):
            many_extras[f"extra_{index}"] = f"SECRET_VAL_{index}"
        bounded = await call("list_products", many_extras)
        assert "extra_forbidden" in bounded
        assert "SECRET_HUGE_VAL" not in bounded
        assert "SECRET_VAL_0" not in bounded
        assert huge_key_name not in bounded
        assert len(bounded) <= sdk_module._MAX_VALIDATION_CHARS

    anyio.run(check_all)
