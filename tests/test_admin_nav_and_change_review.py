"""Regression tests for Issue #498: Admin navigation IA and unified pending change review."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import QUrl
from PySide6.QtGui import QGuiApplication
from trial import open_past_setup
from ui_helpers import ScreenHarness, admin, wait_for_passcode, wait_out_shield

from napos.agent.protocol import Proposal
from napos.agent.server import Connector
from napos.services.agent import AgentDesk, enqueue_web_proposals
from napos.ui.controller import Controller, demo_till
from napos.web.catalogue import Catalogue, CatalogueError


def _product_revision(catalogue: Catalogue, key: str) -> str:
    products = catalogue.snapshot()["products"]
    assert isinstance(products, list)
    for item in products:
        if item["key"] == key:
            return str(item["revision"])
    raise KeyError(key)


def _approve_with_passcode(app: Controller, code: str = "1234") -> None:
    assert app.view["lock"]
    for digit in code:
        app.lockKey(digit)
    app.lockOk()
    wait_for_passcode(app)


def test_admin_navigation_ia_shop_and_branding_vs_settings(qt_app: QGuiApplication, qt_messages: list[str]) -> None:
    """Admin home separates Shop & branding from operational Settings with clean cross-links and no duplication."""
    assert qt_app
    shop = ScreenHarness(Controller(demo_till()), messages=qt_messages)
    try:
        app = shop.app
        app.start("Alex")

        # Legacy routes remain blocked when admin is locked.
        for route in ("shop", "branding", "settings", "agent"):
            app.go(route)
            assert app.view["screen"] == "sell"
            if app.view["lock"]:
                app.lockCancel()

        # Enter Admin home once.
        shop.tap("Admin")
        shop.enter()
        assert app.view["screen"] == "admin_home"
        shop.read("Shop & branding")
        shop.read("Settings")
        shop.clear()

        # Admin home -> Shop & branding
        shop.tap("Shop & branding")
        assert app.view["screen"] == "shop"
        shop.read("Shop & branding")
        shop.read("\u2039 Admin")
        shop.read("Shop name")
        shop.read("Receipt header")
        shop.read("Receipt footer")
        shop.read("Theme & branding")
        shop.read("Live receipt preview")
        shop.read("Operational settings")
        # Operational controls are NOT duplicated on Shop & branding.
        assert not any("Cash rounding (smallest coin)" in w.text for w in shop.words())
        assert not any("Default invoice payment terms" in w.text for w in shop.words())
        shop.clear()

        # Shop & branding -> Theme & branding -> back to Shop & branding
        shop.tap("Theme & branding")
        assert app.view["screen"] == "branding"
        shop.read("\u2039 Shop & branding")
        shop.clear()
        shop.tap("\u2039 Shop & branding")
        assert app.view["screen"] == "shop"
        shop.clear()

        # Shop & branding -> Operational settings (cross-link)
        shop.tap("Operational settings")
        assert app.view["screen"] == "settings"
        shop.read("\u2039 Admin")
        shop.read("Cash rounding (smallest coin)")
        shop.read("Default invoice payment terms")
        shop.read("Shop & branding")
        # Identity/receipt text controls are NOT duplicated on Settings.
        assert not any(w.text == "Shop name" for w in shop.words())
        assert not any(w.text == "Receipt footer" for w in shop.words())
        shop.clear()

        # Operational settings work directly on Settings.
        shop.tap("5¢")
        assert app.till.cash_step == 5
        shop.tap("Net 15")
        assert app.till.invoice_default_terms == "net_15"
        shop.clear()

        # Settings -> Shop & branding cross-link -> Admin home -> Exit admin
        shop.tap("Shop & branding")
        assert app.view["screen"] == "shop"
        shop.tap("\u2039 Admin")
        assert app.view["screen"] == "admin_home"
        shop.tap("Exit admin")
        assert app.view["screen"] == "sell"

        # Exiting admin re-locks privileged navigation.
        app.go("shop")
        assert app.view["lock"]
    finally:
        shop.close()


def test_unified_review_changes_web_admin_and_mcp_agent_end_to_end(
    qt_app: QGuiApplication, qt_messages: list[str], tmp_path: Path
) -> None:
    """Web-admin queued changes and MCP agent proposals share one durable Review changes queue."""
    assert qt_app
    till_dir = tmp_path / "till"
    exchange = tmp_path / "exchange"
    till, _ = open_past_setup(till_dir)
    till.agent_dir = exchange
    shop = ScreenHarness(Controller(till), messages=qt_messages)
    try:
        app = shop.app
        app.start("Alex")
        assert app.view["screen"] == "sell"

        # 1. Submit web-admin edits for till review while till is busy on Sell and MCP access is OFF.
        catalogue = Catalogue(till, "Admin")
        pie = till.products["pie"]
        draft = catalogue.review(
            {
                "previous": [till.shop_profile.name, till.shop_profile.receipt_footer],
                "shop": "Harbor Market",
                "footer": "Fresh daily",
                "products": [
                    {
                        "key": pie.key,
                        "revision": _product_revision(catalogue, pie.key),
                        "name": "Apple Tart",
                        "cents": pie.price + 75,
                    }
                ],
            },
            "Admin",
        )
        token = str(draft["token"])
        queued = catalogue.submit_for_review(token, "Admin")
        assert queued["count"] == 2
        proposal_ids = queued["ids"]
        assert isinstance(proposal_ids, list)
        assert len(proposal_ids) == 2

        # Replay of consumed draft token is rejected.
        with pytest.raises(CatalogueError, match="Review this batch again"):
            catalogue.submit_for_review(token, "Admin")

        # Live till values are NOT changed yet (pending review).
        assert till.shop_profile.name != "Harbor Market"
        assert till.products["pie"].name != "Apple Tart"

        # Notify controller; Sell header shows Admin (2) even though MCP agent access is OFF.
        app.note_web_changes_applied()
        assert app.view["agentPending"] == 2
        shop.read("Admin (2)")

        # 2. Verify persistence across a till/controller restart with MCP access still OFF.
        shop.view.setSource(QUrl())
        shop.view.close()
        app.close()
        till.close()

        till, _ = open_past_setup(till_dir)
        till.agent_dir = exchange
        shop = ScreenHarness(Controller(till), messages=qt_messages)
        app = shop.app
        app.start("Alex")
        assert app.view["agentPending"] == 2

        # Open Admin home -> Review changes (MCP access is OFF).
        shop.read("Admin (2)")
        admin(app, "admin_home")
        wait_out_shield(shop.view)
        assert app.view["screen"] == "admin_home"
        shop.read("Review changes")
        shop.read("2 to review")
        shop.clear()

        shop.tap("Review changes")
        assert app.view["screen"] == "agent"
        agent_view = app.view["agent"]
        assert not agent_view["enabled"]
        assert agent_view["totalCount"] == 2
        assert agent_view["webCount"] == 2
        assert agent_view["agentCount"] == 0
        shop.read("Review changes")
        shop.read("Web admin")
        shop.read("Pending review")
        shop.read("All (2)")
        shop.read("Web admin (2)")
        shop.read("MCP agent (0)")
        shop.clear()

        # 3. Turn MCP agent access ON and submit an MCP proposal into the SAME queue.
        shop.tap("Agent access: off")
        connector = Connector(exchange)
        bread = till.products["bread"]
        connector.propose("change", bread.key, "Fresh loaf price", {"price_cents": bread.price + 50})
        app.pollAgent()

        agent_view = app.view["agent"]
        assert agent_view["totalCount"] == 3
        assert agent_view["webCount"] == 2
        assert agent_view["agentCount"] == 1
        shop.read("All (3)")
        shop.read("Web admin (2)")
        shop.read("MCP agent (1)")
        shop.clear()

        # 4. Filter by source: MCP agent -> Web admin -> All.
        shop.tap("MCP agent (1)")
        assert app.view["agent"]["sourceFilter"] == "agent"
        assert app.view["agent"]["count"] == 1
        assert app.view["agent"]["item"]["source"] == "agent"
        assert app.view["agent"]["item"]["sourceLabel"] == "MCP agent"
        shop.clear()

        shop.tap("Web admin (2)")
        assert app.view["agent"]["sourceFilter"] == "web_admin"
        assert app.view["agent"]["count"] == 2
        assert app.view["agent"]["item"]["source"] == "web_admin"
        assert app.view["agent"]["item"]["sourceLabel"] == "Web admin"
        assert app.view["agent"]["item"]["submittedBy"] == "Admin"
        assert app.view["agent"]["item"]["submittedAt"]
        shop.clear()

        shop.tap("All (3)")
        assert app.view["agent"]["sourceFilter"] == "all"
        assert app.view["agent"]["count"] == 3

        # 5. Approve both web-admin changes (product change + shop profile change) with fresh passcode.
        shop.tap("Web admin (2)")
        for _ in range(2):
            wait_out_shield(shop.view)
            assert not app.view["agent"]["item"]["problem"], app.view["agent"]["item"]
            shop.tap("Approve")
            _approve_with_passcode(app)

        assert till.shop_profile.name == "Harbor Market"
        assert till.shop_profile.receipt_footer == "Fresh daily"
        assert till.products["pie"].name == "Apple Tart"
        assert till.products["pie"].price == pie.price + 75
        assert app.view["agent"]["webCount"] == 0
        assert app.view["agent"]["agentCount"] == 1
        assert app.view["agent"]["totalCount"] == 1
        shop.read("No pending changes match this filter.")
        shop.clear()

        # 6. Switch to All and reject the MCP agent proposal with fresh passcode.
        shop.tap("All (1)")
        assert app.view["agent"]["item"]["source"] == "agent"
        shop.tap("Reject")
        _approve_with_passcode(app)

        assert till.products["bread"].price == bread.price
        assert app.view["agent"]["totalCount"] == 0
        shop.read("No pending changes to review.")
        shop.clear()

        # 7. Audit records exist for all 3 decisions, and MCP results NEVER leak web-admin decisions.
        assert till.store.pending_web_proposals() == []
        for pid in proposal_ids:
            assert till.store.proposal_decided(str(pid))
        mcp_results = connector.list_proposals()
        leaked_ids = {r["id"] for r in mcp_results} & {str(pid) for pid in proposal_ids}
        assert not leaked_ids
    finally:
        shop.close()
        shop.app.close()
        till.close()


def test_web_admin_security_dedupe_stale_and_direct_apply_stay_distinct(tmp_path: Path) -> None:
    """Duplicate, replay, stale revision, MCP spoofing, and direct-apply semantics are enforced."""
    till_dir = tmp_path / "till"
    till, _ = open_past_setup(till_dir)
    try:
        # 1. MCP Exchange parser rejects spoofed web-admin fields or 'shop' kind.
        spoofed_shop: dict[str, object] = {
            "id": "a" * 32,
            "epoch": "e" * 32,
            "kind": "shop",
            "product_key": "",
            "request_id": "",
            "note": "spoof",
            "fields": {"shop_name": "Evil"},
            "created_at": "2027-01-01T00:00:00Z",
        }
        with pytest.raises(ValueError, match="Invalid proposal record"):
            Proposal.parse(spoofed_shop)

        spoofed_source: dict[str, object] = {
            "id": "b" * 32,
            "epoch": "e" * 32,
            "kind": "change",
            "product_key": "pie",
            "request_id": "",
            "note": "spoof",
            "fields": {"price_cents": 100},
            "created_at": "2027-01-01T00:00:00Z",
            "source": "web_admin",
        }
        with pytest.raises(ValueError, match="Invalid proposal record"):
            Proposal.parse(spoofed_source)

        # 2. Duplicate pending web-admin submissions deduplicate instead of inflating the queue.
        catalogue = Catalogue(till, "Admin")
        pie = till.products["pie"]
        body: dict[str, Any] = {
            "previous": [till.shop_profile.name, till.shop_profile.receipt_footer],
            "shop": till.shop_profile.name,
            "footer": till.shop_profile.receipt_footer,
            "products": [
                {
                    "key": pie.key,
                    "revision": _product_revision(catalogue, pie.key),
                    "name": pie.name,
                    "cents": pie.price + 25,
                }
            ],
        }
        d1 = catalogue.review(body, "Admin")
        r1 = catalogue.submit_for_review(str(d1["token"]), "Admin")
        assert r1["count"] == 1
        d2 = catalogue.review(body, "Admin")
        with pytest.raises(ValueError, match="identical pending change"):
            catalogue.submit_for_review(str(d2["token"]), "Admin")
        assert len(till.store.pending_web_proposals()) == 1

        # 3. Stale revision detection: editing the product on the till invalidates the queued proposal.
        till.put_product(replace(pie, price=pie.price + 10), actor="Admin")
        desk = AgentDesk(till, tmp_path / "exchange")
        desk.refresh()
        items = list(desk.proposals.values())
        assert len(items) == 1
        with pytest.raises(ValueError, match="changed"):
            desk.prepare(items[0], decode=lambda b: b)
        applied, errors = desk.decide([items[0]], approve=True, actor="Admin", decode=lambda b: b)
        assert applied == 0
        assert errors

        # Rejecting the stale proposal clears it and records it as decided (idempotent against re-enqueue).
        rejected, rej_errors = desk.decide([items[0]], approve=False, actor="Admin", decode=lambda b: b)
        assert rejected == 1
        assert not rej_errors
        assert till.store.proposal_decided(items[0].id)
        with pytest.raises(ValueError, match="already submitted or reviewed"):
            enqueue_web_proposals(till, [items[0]])

        # 4. Direct-apply path (approve without mode="queue") still applies directly without queuing.
        fresh_pie = till.products["pie"]
        direct_draft = catalogue.review(
            {
                "previous": [till.shop_profile.name, till.shop_profile.receipt_footer],
                "shop": "Direct Shop",
                "footer": "Direct footer",
                "products": [
                    {
                        "key": fresh_pie.key,
                        "revision": _product_revision(catalogue, fresh_pie.key),
                        "name": fresh_pie.name,
                        "cents": fresh_pie.price + 40,
                    }
                ],
            },
            "Admin",
        )
        catalogue.approve(str(direct_draft["token"]), "Admin")
        assert till.shop_profile.name == "Direct Shop"
        assert till.shop_profile.receipt_footer == "Direct footer"
        assert till.products["pie"].price == fresh_pie.price + 40
        assert till.store.pending_web_proposals() == []
    finally:
        till.close()


def test_shop_proposal_persists_across_restart_and_validates_all_fields(tmp_path: Path) -> None:
    """Shop proposals persist across till restart, reject stale local edits, and validate structured fields."""
    from napos.ui.agent_review import AgentReview

    till_dir = tmp_path / "till"
    exchange_dir = tmp_path / "exchange"
    till, _ = open_past_setup(till_dir)
    try:
        # 1. Protocol accepts structured shop identity fields and rejects control chars / over-length / unknown keys.
        structured = Proposal.create_web(
            "shop",
            "",
            till.shop_profile_revision(),
            {
                "short_name": "Harbor",
                "phone": "555-0199",
                "website": "example.test",
                "address": "12 Wharf Lane",
                "social": "@harbor",
            },
            submitted_by="Admin",
            submitted_at="2027-01-02T12:00:00Z",
        )
        assert Proposal.parse_internal(structured.internal_json()) == structured
        with pytest.raises(ValueError, match="Invalid phone"):
            Proposal.create_web(
                "shop",
                "",
                till.shop_profile_revision(),
                {"phone": "555\x1b0199"},
                submitted_by="Admin",
                submitted_at="2027-01-02T12:00:00Z",
            )
        with pytest.raises(ValueError, match="Invalid phone"):
            Proposal.create_web(
                "shop",
                "",
                till.shop_profile_revision(),
                {"phone": "5" * 121},
                submitted_by="Admin",
                submitted_at="2027-01-02T12:00:00Z",
            )
        with pytest.raises(ValueError, match="Invalid shop fields"):
            Proposal.create_web(
                "shop",
                "",
                till.shop_profile_revision(),
                {"unknown_field": "x"},
                submitted_by="Admin",
                submitted_at="2027-01-02T12:00:00Z",
            )

        # 2. Queue a footer-only Web Admin shop edit, close and reopen the till, prove before/after persists, approve.
        catalogue = Catalogue(till, "Admin")
        draft = catalogue.review(
            {
                "previous": [till.shop_profile.name, till.shop_profile.receipt_footer],
                "shop": till.shop_profile.name,
                "footer": "Thank you for visiting!",
                "products": [],
            },
            "Admin",
        )
        queued = catalogue.submit_for_review(str(draft["token"]), "Admin")
        assert queued["count"] == 1
        old_footer = till.shop_profile.receipt_footer
    finally:
        till.close()

    reopened, _ = open_past_setup(till_dir)
    try:
        desk = AgentDesk(reopened, exchange_dir)
        desk.refresh()
        review = AgentReview(desk)
        view = review.view()
        assert view["webCount"] == 1
        assert view["item"]["source"] == "web_admin"
        assert any(
            f"Receipt footer: {old_footer or '(blank)'} → Thank you for visiting!" in line
            for line in view["item"]["details"]
        )
        proposal = review.current()
        assert proposal is not None
        applied, errors = desk.decide([proposal], approve=True, actor="Admin", decode=lambda b: b)
        assert applied == 1
        assert not errors
        assert reopened.shop_profile.receipt_footer == "Thank you for visiting!"

        # 3. Queue a second shop edit, change shop profile locally before approval, verify stale rejects without clobber.
        cat2 = Catalogue(reopened, "Admin")
        draft2 = cat2.review(
            {
                "previous": [reopened.shop_profile.name, reopened.shop_profile.receipt_footer],
                "shop": reopened.shop_profile.name,
                "footer": "Stale web footer",
                "products": [],
            },
            "Admin",
        )
        cat2.submit_for_review(str(draft2["token"]), "Admin")
        reopened.set_shop_profile(
            replace(reopened.shop_profile, receipt_footer="Local till footer"),
            actor="Admin",
        )
        desk.refresh()
        stale_item = next(iter(desk.proposals.values()))
        applied2, errors2 = desk.decide([stale_item], approve=True, actor="Admin", decode=lambda b: b)
        assert applied2 == 0
        assert any("changed" in err.lower() for err in errors2)
        assert reopened.shop_profile.receipt_footer == "Local till footer"
    finally:
        reopened.close()
