"""Staff lifecycle: migration 20, add/rename/deactivate/reactivate, passcodes, reports, and Start screen paging."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import pytest
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest
from ui_helpers import ScreenHarness

from napos import demo
from napos.data import database
from napos.data.store import Store
from napos.domain.sale import PendingCheckout, Sale
from napos.services.access import hash_passcode
from napos.services.reports import ReportDesk
from napos.services.till import open_trial
from napos.ui.controller import Controller, demo_till


class StaffShop(ScreenHarness):
    """Offscreen QQuickView wrapper for testing Staff, Settings, and Start screens."""

    def __init__(self, controller: Controller, *, messages: list[str]) -> None:
        super().__init__(controller, messages=messages, wait_ms=50)

    def tap(self, x: int, y: int) -> None:  # type: ignore[override]
        self.tap_at(x, y, before_ms=30)

    def admin(self, screen: str = "admin", *, wait_ms: int = 30) -> dict:
        return super().admin(screen, wait_ms=wait_ms)

    def close(self, *, clear_source: bool = True) -> None:
        super().close(clear_source=clear_source)


@pytest.fixture
def shop(app: QGuiApplication, qt_messages: list[str]) -> Iterator[StaffShop]:
    s = StaffShop(Controller(demo_till()), messages=qt_messages)
    yield s
    s.close()


# ----- Migration & persistence -----


def test_migration_20_defaults_existing_people_to_active(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_path = tmp_path / "till.db"
    key = bytes(range(32))
    with monkeypatch.context() as old:
        old.setattr(database, "MIGRATIONS", database.MIGRATIONS[:19])
        conn = database.connect(db_path, key)
        conn.execute(
            "INSERT INTO person (name, admin, passcode, failures, locked_until) VALUES "
            "('Admin', 1, 'hash-admin', 0, 0.0), "
            "('Alex', 0, 'hash-alex', 2, 123.0), "
            "('Sam', 0, '', 0, 0.0)"
        )
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 19
        conn.close()

    upgraded = database.connect(db_path, key)
    try:
        assert upgraded.execute("PRAGMA user_version").fetchone()[0] == len(database.MIGRATIONS)
        store = Store(upgraded)
        people = store.people()
        assert [(p.name, p.admin, p.active, p.passcode, p.failures) for p in people] == [
            ("Admin", True, True, "hash-admin", 0),
            ("Alex", False, True, "hash-alex", 2),
            ("Sam", False, True, "", 0),
        ]
    finally:
        upgraded.close()


# ----- Service rules & guardrails -----


def test_add_rename_and_deactivate_rules_and_persistence(tmp_path: Path) -> None:
    till = open_trial(tmp_path, demo.PRODUCTS, demo.TAX, demo.people())
    try:
        till.complete_setup("1234")
        # Add trims whitespace and rejects blank or case-insensitive duplicates (including Admin).
        maya = till.add_clerk("  Maya   Lin  ")
        assert maya.name == "Maya Lin" and maya.active and not maya.admin
        assert "Maya Lin" in till.clerks()

        with pytest.raises(ValueError, match="Type a name"):
            till.add_clerk("   ")
        with pytest.raises(ValueError, match="already someone named"):
            till.add_clerk("maya lin")
        with pytest.raises(ValueError, match="already someone named"):
            till.add_clerk("admin")

        # Set a passcode and failure count on Sam, then rename Sam -> Samuel.
        sam_hash = hash_passcode("4567")
        till.keep([replace(till.people["Sam"], passcode=sam_hash, failures=2, locked_until=500.0)])
        renamed = till.rename_clerk("Sam", "  Samuel  ")
        assert renamed.name == "Samuel"
        assert renamed.passcode == sam_hash
        assert renamed.failures == 2
        assert renamed.locked_until == 500.0
        assert renamed.active is True
        assert "Sam" not in till.people
        assert "Samuel" in till.clerks()

        # Duplicate rename (case-insensitive) and Admin rename are rejected.
        with pytest.raises(ValueError, match="already someone named"):
            till.rename_clerk("Samuel", "alex")
        with pytest.raises(ValueError, match="Admin"):
            till.rename_clerk("Admin", "Owner")

        # Deactivate Alex; duplicate add against deactivated name is still rejected.
        till.set_clerk_active("Alex", False)
        assert "Alex" not in till.clerks()
        assert any(p.name == "Alex" and not p.active for p in till.staff())
        with pytest.raises(ValueError, match="already someone named"):
            till.add_clerk("ALEX")

        # Admin cannot be deactivated.
        with pytest.raises(ValueError, match="Admin"):
            till.set_clerk_active("Admin", False)

        # Deactivating down to 1 active clerk succeeds; deactivating the last one is blocked.
        till.set_clerk_active("Riley", False)
        till.set_clerk_active("Samuel", False)
        assert till.clerks() == ["Maya Lin"]
        with pytest.raises(ValueError, match="At least one active cashier"):
            till.set_clerk_active("Maya Lin", False)

        # Reactivate Samuel.
        till.set_clerk_active("Samuel", True)
        assert till.clerks() == ["Samuel", "Maya Lin"]
    finally:
        till.close()

    # Reopen from encrypted disk to confirm persistence.
    reopened = open_trial(tmp_path, demo.PRODUCTS, demo.TAX, demo.people())
    try:
        assert reopened.clerks() == ["Samuel", "Maya Lin"]
        assert reopened.people["Samuel"].passcode == sam_hash
        assert reopened.people["Alex"].active is False
    finally:
        reopened.close()


def test_signed_in_and_pending_checkout_block_rename_and_deactivation() -> None:
    till = demo_till()
    with pytest.raises(ValueError, match="signed in"):
        till.rename_clerk("Alex", "Avery", signed_in="Alex")
    with pytest.raises(ValueError, match="signed in"):
        till.set_clerk_active("Alex", False, signed_in="Alex")

    # Simulate an unfinished pending checkout owned by Sam.
    sale = Sale(cash_step=demo.CASH_STEP, tax=till.tax, methods=till.methods)
    sale.add(till.products["coffee"])
    till.pending = PendingCheckout("chk-1", "Sam", sale)

    with pytest.raises(ValueError, match="unfinished checkout"):
        till.rename_clerk("Sam", "Samuel")
    with pytest.raises(ValueError, match="unfinished checkout"):
        till.set_clerk_active("Sam", False)


def test_rename_and_deactivate_preserve_historical_sales_and_clerk_reports(tmp_path: Path) -> None:
    till = open_trial(tmp_path, demo.PRODUCTS, demo.TAX, demo.people())
    try:
        till.complete_setup("1234")
        # Alex makes a sale.
        sale1 = Sale(cash_step=demo.CASH_STEP, tax=till.tax, methods=till.methods)
        sale1.add(till.products["coffee"])
        sale1.pay_cash(sale1.due)
        till.complete("chk-alex-1", "Alex", sale1)

        # Rename Alex -> Maya, then Maya makes a sale, then deactivate Maya.
        till.rename_clerk("Alex", "Maya")
        sale2 = Sale(cash_step=demo.CASH_STEP, tax=till.tax, methods=till.methods)
        sale2.add(till.products["bread"])
        sale2.pay_cash(sale2.due)
        till.complete("chk-maya-1", "Maya", sale2)
        till.set_clerk_active("Maya", False)

        # Historical sale rows are immutable and keep their original recorded clerk names.
        clerks_in_db = [row[0] for row in till.store.db.execute("SELECT clerk FROM sale ORDER BY id").fetchall()]
        assert clerks_in_db == ["Alex", "Maya"]

        # Per-clerk sales report keeps both historical names even after rename and deactivation.
        desk = ReportDesk(till, datetime.now)
        desk.group = "clerk"
        desk.show()
        assert desk.table is not None
        row_names = {row[0] for row in desk.table.rows}
        assert {"Alex", "Maya"} <= row_names
    finally:
        till.close()


# ----- UI screen tests -----


def test_settings_header_has_staff_button_and_only_admin_passcode_row(shop: StaffShop) -> None:
    shop.admin("settings")
    texts = {text for text, _, _ in shop.visible_texts()}
    assert "Staff" in texts
    assert "Admin" in texts
    # Clerk names should no longer crowd the Passcodes list in Settings.
    assert "Alex" not in texts
    assert "Sam" not in texts
    assert "Riley" not in texts

    # Tapping Staff opens ADMIN · Staff without asking for passcode again.
    staff_rect = next(rect for text, rect, _ in shop.visible_texts() if text == "Staff")
    shop.tap(round(staff_rect.center().x()), round(staff_rect.center().y()))
    assert shop.app.view["screen"] == "staff"
    assert not shop.app.view["lock"]


def test_day_one_onboarding_and_deactivated_clerk_loses_access(shop: StaffShop) -> None:
    app = shop.app
    shop.admin("staff")
    assert app.view["staff"]["one"]["name"] == "Alex"

    # Add two real cashiers using NameScreen.
    app.staff.add()
    assert app.view["naming"]["title"] == "Name of the new staff member"
    # Blank name shows inline error and keeps NameScreen open.
    app.nameOk()
    assert app.view["naming"]["message"]
    shop.write("maya")
    assert not app.view["naming"]
    assert app.view["staff"]["one"]["name"] == "Maya"

    # Duplicate (case-insensitive) shows inline error.
    app.staff.add()
    shop.write("maya")
    assert "already someone named Maya" in app.view["naming"]["message"]
    app.nameCancel()

    # Add Jordan and set a passcode for Maya.
    app.staff.add()
    shop.write("jordan")
    app.staff.pick("Maya")
    app.choosePasscode("Maya")
    shop.enter("5678")
    shop.enter("5678")
    assert app.view["staff"]["one"]["set"] is True

    # Deactivate all three demo clerks.
    for demo_clerk in ("Alex", "Sam", "Riley"):
        app.staff.pick(demo_clerk)
        app.staff.toggleActive()
    assert app.view["clerks"] == ["Maya", "Jordan"]

    # Go to Start screen: only Maya and Jordan appear; deactivated Alex cannot sign in.
    app.go("start")
    assert app.view["clerkRows"] == ["Maya", "Jordan"]
    app.start("Alex")
    assert app.view["screen"] == "start" and not app.view["lock"]

    # Maya signs in with passcode; while Maya is signed in, Staff screen blocks deactivating/renaming Maya.
    app.start("Maya")
    assert app.view["lock"]["title"] == "Maya's passcode"
    shop.enter("5678")
    assert app.view["screen"] == "sell" and app.view["clerk"] == "Maya"

    shop.admin("staff")
    app.staff.pick("Maya")
    app.staff.toggleActive()
    assert "signed in" in app.view["message"]
    app.staff.rename()
    assert "signed in" in app.view["message"]
    assert not app.view["naming"]


def test_start_screen_pages_eight_active_clerks_in_two_column_grid_without_clipping(shop: StaffShop) -> None:
    app = shop.app
    # Demo starts with 3 clerks (Alex, Sam, Riley); add 5 more to reach 8 active clerks.
    for name in ("Maya", "Jordan", "Casey", "Devon", "Taylor"):
        app.till.add_clerk(name)
    app.go("start")
    QTest.qWait(50)

    assert len(app.view["clerks"]) == 8
    assert app.view["clerkPage"] == 0
    assert app.view["clerkPages"] == 2
    assert app.view["clerkRows"] == ["Alex", "Sam", "Riley", "Maya", "Jordan", "Casey"]

    # Verify page 1 layout: 6 clerks rendered in 2 columns x 3 rows, Pager visible, no clipping or overflow.
    page1_texts = shop.visible_texts()
    clerk_rects = [rect for text, rect, cut in page1_texts if text in app.view["clerkRows"] and not cut]
    assert len(clerk_rects) == 6
    assert len({round(r.center().x()) for r in clerk_rects}) == 2
    assert len({round(r.center().y()) for r in clerk_rects}) == 3
    for text, rect, cut in page1_texts:
        assert not cut, text
        assert rect.left() >= 0 and rect.right() <= 1024, (text, rect)
        assert rect.top() >= 0 and rect.bottom() <= 768, (text, rect)
    assert any(text == "Page 1 of 2" for text, _, _ in page1_texts)

    # Tap Next on Pager to go to page 2 (2 clerks).
    next_rect = next(rect for text, rect, _ in page1_texts if text == "Next")
    shop.tap(round(next_rect.center().x()), round(next_rect.center().y()))
    assert app.view["clerkPage"] == 1
    assert app.view["clerkRows"] == ["Devon", "Taylor"]
    page2_texts = shop.visible_texts()
    assert any(text == "Page 2 of 2" for text, _, _ in page2_texts)
    assert any(text == "Devon" for text, _, _ in page2_texts)
    assert any(text == "Taylor" for text, _, _ in page2_texts)
    assert not any(text == "Alex" for text, _, _ in page2_texts)


def test_staff_screen_pages_five_rows_and_fits_1024x768(shop: StaffShop) -> None:
    app = shop.app
    for name in ("Maya", "Jordan", "Casey"):
        app.till.add_clerk(name)
    shop.admin("staff")
    QTest.qWait(50)

    assert app.view["staff"]["page"] == 0
    assert app.view["staff"]["pages"] == 2
    assert len(app.view["staff"]["rows"]) == 5

    for text, rect, cut in shop.visible_texts():
        assert not cut, text
        assert rect.left() >= 0 and rect.right() <= 1024, (text, rect)
        assert rect.top() >= 0 and rect.bottom() <= 768, (text, rect)

    app.staff.turn(1)
    assert app.view["staff"]["page"] == 1
    assert len(app.view["staff"]["rows"]) == 1
    assert app.view["staff"]["rows"][0]["name"] == "Casey"


def _tap_text(shop: StaffShop, needle: str) -> None:
    rect = next(rect for text, rect, _ in shop.visible_texts() if text == needle)
    shop.tap(round(rect.center().x()), round(rect.center().y()))


def test_risky_staff_actions_require_two_taps_and_emit_good_messages(shop: StaffShop) -> None:
    app = shop.app
    shop.admin("staff")
    assert app.view["staff"]["one"]["name"] == "Alex"

    # Give Alex a passcode so Remove is enabled.
    app.choosePasscode("Alex")
    shop.enter("5678")
    shop.enter("5678")
    assert app.view["staff"]["one"]["set"] is True
    QTest.qWait(50)

    # First tap arms passcode removal without clearing the passcode.
    _tap_text(shop, "Remove")
    assert app.view["staff"]["one"]["set"] is True
    assert any(text == "Tap again to remove" for text, _, _ in shop.visible_texts())

    # Switching clerks clears arming.
    _tap_text(shop, "Sam")
    _tap_text(shop, "Alex")
    texts = {text for text, _, _ in shop.visible_texts()}
    assert "Remove" in texts and "Tap again to remove" not in texts

    # Tapping Rename or Change clears arming.
    _tap_text(shop, "Remove")
    assert any(text == "Tap again to remove" for text, _, _ in shop.visible_texts())
    _tap_text(shop, "Rename")
    app.nameCancel()
    QTest.qWait(30)
    assert any(text == "Remove" for text, _, _ in shop.visible_texts())

    _tap_text(shop, "Remove")
    assert any(text == "Tap again to remove" for text, _, _ in shop.visible_texts())
    _tap_text(shop, "Change")
    app.lockCancel()
    QTest.qWait(30)
    assert any(text == "Remove" for text, _, _ in shop.visible_texts())

    # Second tap removes passcode and emits a Good confirmation message.
    _tap_text(shop, "Remove")
    _tap_text(shop, "Tap again to remove")
    assert app.view["staff"]["one"]["set"] is False
    assert app.view["message"] == "Alex's passcode removed."
    assert app.view["messageGood"] is True
    assert any(text == "Alex's passcode removed." and not cut for text, _, cut in shop.visible_texts())

    # First tap on active cashier arms deactivation without deactivating.
    _tap_text(shop, "Active on till. Tap to deactivate")
    assert app.view["staff"]["one"]["active"] is True
    assert any(text == "Tap again to deactivate" for text, _, _ in shop.visible_texts())

    # Opening payoutPanel clears arming.
    payout_btn = next(text for text, _, _ in shop.visible_texts() if text.startswith("Clerk payouts:"))
    _tap_text(shop, payout_btn)
    _tap_text(shop, "Done")
    assert any(text == "Active on till. Tap to deactivate" for text, _, _ in shop.visible_texts())

    # Second tap deactivates and emits a Good confirmation message.
    _tap_text(shop, "Active on till. Tap to deactivate")
    _tap_text(shop, "Tap again to deactivate")
    assert app.view["staff"]["one"]["active"] is False
    assert app.view["message"] == "Alex deactivated."
    assert app.view["messageGood"] is True
    assert any(text == "Alex deactivated." and not cut for text, _, cut in shop.visible_texts())

    # Reactivating remains a single tap and emits a Good confirmation message.
    _tap_text(shop, "Deactivated. Tap to reactivate")
    assert app.view["staff"]["one"]["active"] is True
    assert app.view["message"] == "Alex reactivated."
    assert app.view["messageGood"] is True
    assert any(text == "Alex reactivated." and not cut for text, _, cut in shop.visible_texts())


def test_staff_discount_limit_editor_shows_current_limit(shop: StaffShop) -> None:
    app = shop.app
    shop.admin("staff")
    app.editStaffDiscountLimit()
    for digit in "15":
        app.key(digit)
    app.saveStaffDiscountLimit()
    assert app.view["staffLimit"] == "15%"

    app.editStaffDiscountLimit()
    QTest.qWait(50)
    visible = shop.visible_texts()
    assert any(text == "Current limit: 15%" and not cut for text, _, cut in visible)
    for text, rect, cut in visible:
        assert not cut, text
        assert rect.left() >= 0 and rect.right() <= 1024, (text, rect)
        assert rect.top() >= 0 and rect.bottom() <= 768, (text, rect)
