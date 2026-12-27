"""The file and wire boundary can be verified without loading Qt."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Event

import anyio
import pytest
from mcp import Client, StdioServerParameters
from sqlcipher3 import dbapi2 as sqlcipher

from napos import demo
from napos.agent.exchange import ACCESS, CATALOG, REQUEST, RESULTS
from napos.agent.protocol import MAX_PENDING, MAX_PROPOSAL, Proposal
from napos.agent.server import Connector
from napos.domain.sale import Product
from napos.services.agent import AgentDesk
from napos.services.till import open_demo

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
            valid = await client.call_tool("propose_change", {"product_key": PRODUCT.key, "price_cents": 850})
            assert not valid.is_error
        assert desk.refresh() and len(desk.proposals) == 1

    anyio.run(interact)
