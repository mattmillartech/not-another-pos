"""End-to-end tests for resumable stocktake sessions, variance reconciliation, and stocktake reports."""

from __future__ import annotations

import csv
import io
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest
from sqlcipher3 import dbapi2 as sqlcipher  # type: ignore[import-untyped]
from ui_helpers import ScreenHarness, admin, assert_no_text_overlap, type_keys

from napos import demo
from napos.data import database
from napos.data.database import MIGRATIONS, connect
from napos.data.store import Store
from napos.domain.reports import STOCKTAKES
from napos.domain.sale import ONE, Product, Sale
from napos.domain.stocktake import SCOPE_ALL, SCOPE_CATEGORY, SCOPE_SUPPLIER, STATUS_COMMITTED, STATUS_DRAFT
from napos.services.reports import ReportDesk
from napos.services.till import Till
from napos.ui.controller import Controller

KEY = bytes(range(32))


def _seed_stocktake_products(store: Store) -> None:
    """Seed counted (piece & weighed) and uncounted products across categories and suppliers."""
    products = [
        Product(
            key="milk",
            name="Whole Milk 1L",
            price=450,
            category="Dairy",
            supplier="Valley Dairy",
            barcode="9400001000011",
            stock=0,
            cost=250,
        ),
        Product(
            key="cheese",
            name="Cheddar Block",
            price=900,
            category="Dairy",
            supplier="Valley Dairy",
            barcode="9400001000028",
            stock=0,
            cost=500,
        ),
        Product(
            key="apples",
            name="Royal Gala Apples",
            price=400,
            category="Produce",
            supplier="Orchard Fresh",
            barcode="9400001000035",
            weighed=True,
            unit="kg",
            stock=0,
            cost=200,
        ),
        Product(
            key="coffee",
            name="Flat White",
            price=500,
            category="Cafe",
            supplier="",
            stock=None,
        ),
    ]
    for prod in products:
        store.put_product(prod, actor="Alex")
    store.move_stock("milk", "received", 10 * ONE, "opening")
    store.move_stock("cheese", "received", 4 * ONE, "opening")
    store.move_stock("apples", "received", 2500, "opening")  # 2.500 kg
    if not store.people():
        people = demo.people()
        store.put_people(people)
        store.finish_setup(next(person for person in people if person.admin))


@pytest.fixture
def stocktake_shop(qt_app: QGuiApplication, qt_messages: list[str], tmp_path: Path) -> Iterator[ScreenHarness]:
    assert qt_app
    db = connect(tmp_path / "till.db", KEY)
    store = Store(db)
    _seed_stocktake_products(store)
    till = Till(store)
    shop = ScreenHarness(till=till, messages=qt_messages, start_clerk="Alex")
    yield shop
    shop.close()


def test_migration_upgrade_and_committed_stocktake_immutability(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "upgrade.db"
    prior_version = next(i for i, sql in enumerate(MIGRATIONS) if "CREATE TABLE stocktake_session" in sql)

    with monkeypatch.context() as old:
        old.setattr(database, "MIGRATIONS", MIGRATIONS[:prior_version])
        prior_db = connect(path, KEY)
        try:
            assert prior_db.execute("PRAGMA user_version").fetchone()[0] == prior_version
            _seed_stocktake_products(Store(prior_db))
        finally:
            prior_db.close()

    db = connect(path, KEY)
    try:
        assert db.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)
        store = Store(db)
        session = store.start_stocktake(SCOPE_CATEGORY, "Dairy", started_by="Alex")
        assert session.status == STATUS_DRAFT
        store.set_stocktake_count(session.id, "milk", 8 * ONE)
        result = store.commit_stocktake(session.id, "Stock count", committed_by="Admin")
        assert result.adjusted_lines == 1

        # Committed session and lines are immutable via triggers.
        with pytest.raises(sqlcipher.IntegrityError, match="never changed"):
            db.execute("UPDATE stocktake_session SET reason = 'tampered' WHERE id = ?", (session.id,))
        with pytest.raises(sqlcipher.IntegrityError, match="never deleted"):
            db.execute("DELETE FROM stocktake_session WHERE id = ?", (session.id,))
        with pytest.raises(sqlcipher.IntegrityError, match="never changed"):
            db.execute("UPDATE stocktake_line SET counted_qty = 0 WHERE session_id = ?", (session.id,))
        with pytest.raises(sqlcipher.IntegrityError, match="never deleted"):
            db.execute("DELETE FROM stocktake_line WHERE session_id = ?", (session.id,))
        with pytest.raises(sqlcipher.IntegrityError, match="never added"):
            db.execute(
                "INSERT INTO stocktake_line (session_id, product_key, product_name, snapshot_qty)"
                " VALUES (?, 'coffee', 'Flat White', 0)",
                (session.id,),
            )

        # Reassigning a draft line into a committed session must also be rejected.
        draft = store.start_stocktake(SCOPE_CATEGORY, "Produce", started_by="Alex")
        with pytest.raises(sqlcipher.IntegrityError, match="never changed"):
            db.execute(
                "UPDATE stocktake_line SET session_id = ? WHERE session_id = ? AND product_key = 'apples'",
                (session.id, draft.id),
            )
        committed_after = store.stocktake_session(session.id)
        assert committed_after is not None
        assert {line.product_key for line in committed_after.lines} == {"milk", "cheese"}
    finally:
        db.close()


def test_scoped_sessions_include_only_matching_counted_products(tmp_path: Path) -> None:
    db = connect(tmp_path / "scopes.db", KEY)
    try:
        store = Store(db)
        _seed_stocktake_products(store)

        all_session = store.start_stocktake(SCOPE_ALL)
        assert {line.product_key for line in all_session.lines} == {"milk", "cheese", "apples"}
        assert "coffee" not in {line.product_key for line in all_session.lines}

        dairy_session = store.start_stocktake(SCOPE_CATEGORY, "Dairy")
        assert {line.product_key for line in dairy_session.lines} == {"milk", "cheese"}

        orchard_session = store.start_stocktake(SCOPE_SUPPLIER, "Orchard Fresh")
        assert {line.product_key for line in orchard_session.lines} == {"apples"}

        with pytest.raises(ValueError, match="No counted products"):
            store.start_stocktake(SCOPE_CATEGORY, "Cafe")
    finally:
        db.close()


def test_commit_recomputes_live_drift_links_movements_and_is_atomic(tmp_path: Path) -> None:
    db = connect(tmp_path / "commit.db", KEY)
    try:
        store = Store(db)
        _seed_stocktake_products(store)

        session = store.start_stocktake(SCOPE_ALL, started_by="Alex")
        # Milk snapshot is 10, cheese snapshot is 4, apples snapshot is 2.500 kg.
        store.set_stocktake_count(session.id, "milk", 7 * ONE)  # physical shelf count: 7
        store.set_stocktake_count(session.id, "cheese", 5 * ONE)  # physical shelf count: 5 (+1)

        # While the draft is paused, a sale sells 2 milk (live stock drops from 10 -> 8).
        sale = Sale()
        milk = {p.key: p for p in store.products()}["milk"]
        sale.add(milk, 2 * ONE)
        sale.pay_exact("Cash", 900)
        store.save_sale("chk-drift-1", "Alex", sale)
        assert {p.key: p for p in store.products()}["milk"].stock == 8 * ONE

        # Reason is required before commit.
        with pytest.raises(ValueError, match="needs a reason"):
            store.commit_stocktake(session.id, "   ", committed_by="Admin")

        # Commit recalculates live delta for milk: 7 - 8 = -1 (not 7 - 10 = -3).
        result = store.commit_stocktake(session.id, "Stock count", committed_by="Admin")
        assert result.session_id == session.id
        assert result.counted_lines == 2
        assert result.adjusted_lines == 2
        assert result.drifted_lines == 1
        assert set(result.affected_keys) == {"milk", "cheese"}
        # Net cost impact: milk (-1 * 250 = -250) + cheese (+1 * 500 = +500) = +250 cents.
        assert result.net_cost_impact == 250

        # Product balances match counted quantities.
        products = {p.key: p for p in store.products()}
        assert products["milk"].stock == 7 * ONE
        assert products["cheese"].stock == 5 * ONE
        assert products["apples"].stock == 2500  # uncounted, untouched

        # Committed session & linked stock_movement rows are recorded.
        committed = store.stocktake_session(session.id)
        assert committed is not None
        assert committed.status == STATUS_COMMITTED
        assert committed.reason == "Stock count"
        by_key = {line.product_key: line for line in committed.lines}
        assert by_key["milk"].snapshot_qty == 10 * ONE
        assert by_key["milk"].committed_expected_qty == 8 * ONE
        assert by_key["milk"].variance_qty == -ONE
        assert by_key["milk"].cost_impact == -250
        assert by_key["milk"].movement_id is not None

        movement = db.execute(
            "SELECT product_key, kind, quantity, note FROM stock_movement WHERE id = ?",
            (by_key["milk"].movement_id,),
        ).fetchone()
        assert movement == ("milk", "corrected", -ONE, f"Stocktake #{session.id}: Stock count")
    finally:
        db.close()


def test_discard_draft_leaves_no_stock_movements(tmp_path: Path) -> None:
    db = connect(tmp_path / "discard.db", KEY)
    try:
        store = Store(db)
        _seed_stocktake_products(store)
        before_movements = db.execute("SELECT count(*) FROM stock_movement").fetchone()[0]

        session = store.start_stocktake(SCOPE_ALL)
        store.set_stocktake_count(session.id, "milk", 3 * ONE)
        store.discard_stocktake(session.id)

        assert store.stocktake_session(session.id) is None
        assert store.stocktake_drafts() == []
        assert db.execute("SELECT count(*) FROM stock_movement").fetchone()[0] == before_movements
    finally:
        db.close()


def test_draft_survives_database_restart_and_preserves_sell_basket(tmp_path: Path) -> None:
    db_path = tmp_path / "restart.db"
    db1 = connect(db_path, KEY)
    try:
        store1 = Store(db1)
        _seed_stocktake_products(store1)
        till1 = Till(store1)
        app1 = Controller(till1)
        try:
            # Select clerk and ring up an item on Sell screen first.
            app1.start("Alex")
            app1.tap("coffee")
            assert len(app1.sale.lines) == 1

            # Enter Admin -> Stocktake, scope to Dairy, start a draft, scan a barcode twice, then exit to Sell.
            admin(app1, "stocktake")
            app1.stocktakePickScope(SCOPE_CATEGORY)
            app1.choose("Dairy")
            app1.stocktakeStart()
            app1._on_scan("9400001000011")  # milk -> 1
            app1._on_scan("9400001000011")  # milk -> 2
            draft_id = cast(dict[str, Any], app1.view)["stocktake"]["id"]
            assert draft_id > 0

            app1.stocktakePause()
            app1.go("sell")
            assert cast(dict[str, Any], app1.view)["screen"] == "sell"
            # Sell basket is completely intact!
            assert len(app1.sale.lines) == 1
            assert app1.sale.lines[0].product.key == "coffee"
        finally:
            app1.stop_timers()
            app1.close()
    finally:
        db1.close()

    # Reopen database fresh (simulating app restart).
    db2 = connect(db_path, KEY)
    try:
        store2 = Store(db2)
        drafts = store2.stocktake_drafts()
        assert len(drafts) == 1
        assert drafts[0].id == draft_id
        resumed = store2.stocktake_session(draft_id)
        assert resumed is not None
        milk_line = next(line for line in resumed.lines if line.product_key == "milk")
        assert milk_line.counted_qty == 2 * ONE
    finally:
        db2.close()


def test_barcode_scan_piece_vs_weighed_and_unknown(tmp_path: Path) -> None:
    db = connect(tmp_path / "scan.db", KEY)
    try:
        store = Store(db)
        _seed_stocktake_products(store)
        app = Controller(Till(store))
        try:
            app.start("Alex")
            admin(app, "stocktake")
            app.stocktakeStart()

            # Piece barcode increments immediately by 1 and persists.
            app._on_scan("9400001000011")
            st = cast(dict[str, Any], app.view)["stocktake"]
            assert not st["editing"]["open"]
            assert "counted 1" in cast(dict[str, Any], app.view)["message"]
            milk_row = next(r for r in st["rows"] if r["key"] == "milk")
            assert milk_row["counted"] == "1"

            # Weighed barcode opens keypad editor without incrementing by 1.
            app._on_scan("9400001000035")
            st = cast(dict[str, Any], app.view)["stocktake"]
            assert st["editing"]["open"]
            assert st["editing"]["key"] == "apples"
            type_keys(app, "2.25")
            app.stocktakeSaveEdit()
            st = cast(dict[str, Any], app.view)["stocktake"]
            assert not st["editing"]["open"]
            apples_row = next(r for r in st["rows"] if r["key"] == "apples")
            assert apples_row["counted"] == "2.25 kg"

            # Unknown barcode shows clear error without changing counts.
            app._on_scan("9999999999999")
            assert "No product has the barcode" in cast(dict[str, Any], app.view)["message"]
        finally:
            app.stop_timers()
            app.close()
    finally:
        db.close()


def test_reports_stocktakes_tab_and_formula_safe_csv(tmp_path: Path) -> None:
    db = connect(tmp_path / "reports.db", KEY)
    try:
        store = Store(db)
        # Include spreadsheet formula-injection characters in product name & reason.
        store.put_product(
            Product(
                key="formula",
                name="=SUM(A1:A2) Honey",
                price=800,
                category="+Dairy",
                supplier="@Farm",
                stock=0,
                cost=300,
            ),
            actor="Alex",
        )
        store.move_stock("formula", "received", 5 * ONE, "opening")
        session = store.start_stocktake(SCOPE_ALL, started_by="Alex")
        store.set_stocktake_count(session.id, "formula", 3 * ONE)
        store.commit_stocktake(session.id, "=Stock count", committed_by="Admin")

        desk = ReportDesk(Till(store), now=lambda: datetime(2026, 3, 11, 12, 0, tzinfo=UTC))
        desk.choose_report(STOCKTAKES)
        view = desk.view()
        assert view["report"] == "stocktakes"
        assert len(view["rows"]) == 1
        assert view["rows"][0]["id"] == session.id

        # Export summary CSV first and verify formula-leading reason is neutralized.
        summary_name, summary_csv = desk.prepare_export()()
        assert summary_name.endswith(".csv")
        summary_rows = list(csv.reader(io.StringIO(summary_csv)))
        summary_hdr = next(i for i, r in enumerate(summary_rows) if r and r[0] == "Date")
        assert any(cell.startswith("'=Stock count") for cell in summary_rows[summary_hdr + 1])

        # Drill into session detail and export detail CSV.
        desk.open_stocktake(session.id)
        detail = desk.view()
        assert detail["mode"] == "table"
        assert len(detail["rows"]) == 1
        assert "-2" in detail["rows"][0]["cells"]

        filename, csv_text = desk.prepare_export()()
        assert filename.endswith(".csv")
        rows = list(csv.reader(io.StringIO(csv_text)))
        # Find header row (export_csv prepends metadata lines).
        header_idx = next(i for i, r in enumerate(rows) if r and r[0] == "Product")
        data_row = rows[header_idx + 1]
        # Formula-leading cells must be neutralized with a leading apostrophe.
        assert data_row[0].startswith("'=SUM")
        assert data_row[1].startswith("'+Dairy")
        assert data_row[2].startswith("'@Farm")
    finally:
        db.close()


def test_stocktake_screen_and_reports_qml_render_cleanly(stocktake_shop: ScreenHarness) -> None:
    app = stocktake_shop.app
    admin(app, "admin_home")
    QTest.qWait(50)
    assert any(word.text == "Stocktake" for word in stocktake_shop.words())

    # Open Stocktake screen -> landing view.
    app.go("stocktake")
    QTest.qWait(50)
    assert cast(dict[str, Any], app.view)["screen"] == "stocktake"
    assert not cast(dict[str, Any], app.view)["stocktake"]["active"]
    assert_no_text_overlap(stocktake_shop.view)

    # Start All counted products session -> active draft view.
    app.stocktakeStart()
    QTest.qWait(50)
    st = cast(dict[str, Any], app.view)["stocktake"]
    assert st["active"]
    assert len(st["rows"]) == 3
    assert_no_text_overlap(stocktake_shop.view)

    # Scan milk, verify filter switching works.
    app._on_scan("9400001000011")
    QTest.qWait(50)
    app.stocktakeFilter("variances")
    QTest.qWait(50)
    assert len(cast(dict[str, Any], app.view)["stocktake"]["rows"]) == 1
    app.stocktakeFilter("uncounted")
    QTest.qWait(50)
    assert len(cast(dict[str, Any], app.view)["stocktake"]["rows"]) == 2
    app.stocktakeFilter("all")
    QTest.qWait(50)

    # Select reason and commit.
    app.stocktakeReason("Stock count")
    app.stocktakeCommit()
    QTest.qWait(50)
    assert not cast(dict[str, Any], app.view)["stocktake"]["active"]

    # Verify Reports -> Stocktakes tab renders the committed session and its detail view.
    app.go("reports")
    QTest.qWait(50)
    app.reportTab("stocktakes")
    QTest.qWait(50)
    report = cast(dict[str, Any], app.view)["reports"]
    assert report["report"] == "stocktakes"
    assert report["mode"] == "stocktakes"
    assert len(report["rows"]) == 1
    assert_no_text_overlap(stocktake_shop.view)
    app.reportOpenStocktake(report["rows"][0]["id"])
    QTest.qWait(50)
    assert cast(dict[str, Any], app.view)["reports"]["mode"] == "table"
    assert_no_text_overlap(stocktake_shop.view)

    # No QML errors or warnings throughout the entire flow.
    assert not stocktake_shop.messages


def test_commit_revalidates_current_product_quantity_rules_and_unit(tmp_path: Path) -> None:
    db = connect(tmp_path / "rules.db", KEY)
    try:
        store = Store(db)
        fabric = Product(
            key="fabric",
            name="Linen Roll",
            price=1200,
            category="Craft",
            supplier="Mill Co",
            decimals=True,
            unit="m",
            stock=0,
            cost=600,
        )
        apples = Product(
            key="apples",
            name="Royal Gala Apples",
            price=400,
            category="Produce",
            supplier="Orchard Fresh",
            weighed=True,
            unit="kg",
            stock=0,
            cost=200,
        )
        store.put_product(fabric, actor="Alex")
        store.put_product(apples, actor="Alex")
        store.move_stock("fabric", "received", 5 * ONE, "opening")
        store.move_stock("apples", "received", 2500, "opening")

        session = store.start_stocktake(SCOPE_ALL, started_by="Alex")
        store.set_stocktake_count(session.id, "fabric", 1500)  # 1.50 m
        store.set_stocktake_count(session.id, "apples", 2250)  # 2.25 kg

        # Switch fabric to whole numbers while the draft is paused.
        store.put_product(
            Product(
                key="fabric",
                name="Linen Roll",
                price=1200,
                category="Craft",
                supplier="Mill Co",
                decimals=False,
                unit="m",
                stock=0,
                cost=600,
            ),
            actor="Admin",
        )
        with pytest.raises(ValueError, match="too precise"):
            store.commit_stocktake(session.id, "Stock count", committed_by="Admin")
        # Transaction rolled back: still a draft and no correction movements recorded.
        still_draft = store.stocktake_session(session.id)
        assert still_draft is not None and still_draft.status == STATUS_DRAFT
        assert db.execute("SELECT count(*) FROM stock_movement WHERE kind = 'corrected'").fetchone()[0] == 0

        # Fix fabric to a whole number, then change apples' unit from kg to g.
        store.set_stocktake_count(session.id, "fabric", 4 * ONE)
        store.put_product(
            Product(
                key="apples",
                name="Royal Gala Apples",
                price=400,
                category="Produce",
                supplier="Orchard Fresh",
                weighed=True,
                unit="g",
                stock=0,
                cost=200,
            ),
            actor="Admin",
        )
        with pytest.raises(ValueError, match="changed unit or weighing rules"):
            store.commit_stocktake(session.id, "Stock count", committed_by="Admin")
        still_draft = store.stocktake_session(session.id)
        assert still_draft is not None and still_draft.status == STATUS_DRAFT
        assert db.execute("SELECT count(*) FROM stock_movement WHERE kind = 'corrected'").fetchone()[0] == 0

        # Re-entering apples' count under the new unit syncs the draft line and allows commit.
        store.set_stocktake_count(session.id, "apples", 2000)
        result = store.commit_stocktake(session.id, "Stock count", committed_by="Admin")
        assert result.adjusted_lines == 2
        committed = store.stocktake_session(session.id)
        assert committed is not None
        by_key = {line.product_key: line for line in committed.lines}
        assert by_key["fabric"].decimals is False
        assert by_key["apples"].unit == "g"
    finally:
        db.close()


def test_commit_rejects_disabled_stock_tracking_consistently(tmp_path: Path) -> None:
    db = connect(tmp_path / "untracked.db", KEY)
    try:
        store = Store(db)
        _seed_stocktake_products(store)
        session = store.start_stocktake(SCOPE_ALL, started_by="Alex")
        store.set_stocktake_count(session.id, "milk", 7 * ONE)
        store.set_stocktake_count(session.id, "cheese", 5 * ONE)

        # Disable stock tracking on milk while the draft is paused.
        store.put_product(
            Product(
                key="milk",
                name="Whole Milk 1L",
                price=450,
                category="Dairy",
                supplier="Valley Dairy",
                barcode="9400001000011",
                stock=None,
                cost=250,
            ),
            actor="Admin",
        )

        # Commit must reject rather than skipping the movement while keeping variance/cost impact.
        with pytest.raises(ValueError, match="no longer tracks stock"):
            store.commit_stocktake(session.id, "Stock count", committed_by="Admin")
        still_draft = store.stocktake_session(session.id)
        assert still_draft is not None and still_draft.status == STATUS_DRAFT
        assert db.execute("SELECT count(*) FROM stock_movement WHERE kind = 'corrected'").fetchone()[0] == 0
        assert store.completed_stocktakes() == ([], 0)

        # Setting a new non-null count on the untracked product is also rejected, while clearing succeeds.
        with pytest.raises(ValueError, match="does not track stock"):
            store.set_stocktake_count(session.id, "milk", 6 * ONE)
        store.set_stocktake_count(session.id, "milk", None)

        # Now commit succeeds and excludes milk consistently from adjustments and report totals.
        result = store.commit_stocktake(session.id, "Stock count", committed_by="Admin")
        assert result.counted_lines == 1
        assert result.adjusted_lines == 1
        assert result.affected_keys == ("cheese",)
        assert result.net_cost_impact == 500

        completed_list, total = store.completed_stocktakes()
        assert total == 1
        assert completed_list[0].counted_lines == 1
        assert completed_list[0].changed_lines == 1
        assert completed_list[0].net_cost_impact == 500

        committed = store.stocktake_session(session.id)
        assert committed is not None
        by_key = {line.product_key: line for line in committed.lines}
        assert by_key["milk"].counted_qty is None
        assert by_key["milk"].variance_qty is None
        assert by_key["milk"].cost_impact is None
        assert by_key["milk"].movement_id is None
    finally:
        db.close()


def test_manual_barcode_scan_blocked_during_active_count_edit(tmp_path: Path) -> None:
    db = connect(tmp_path / "manual_scan_block.db", KEY)
    try:
        store = Store(db)
        _seed_stocktake_products(store)
        app = Controller(Till(store))
        try:
            app.start("Alex")
            admin(app, "stocktake")
            app.stocktakeStart()
            session_id = cast(dict[str, Any], app.view)["stocktake"]["id"]

            # Open count editor for milk and type partial input.
            app.stocktakeEditLine("milk")
            type_keys(app, "5")
            st = cast(dict[str, Any], app.view)["stocktake"]
            assert st["editing"]["open"]
            assert st["editing"]["entry"] == "5"

            # Manual barcode input must be blocked while editing.
            app.stocktakeScanInput()
            view = cast(dict[str, Any], app.view)
            assert not view["naming"]
            assert "Save or cancel the current count before scanning" in view["message"]
            assert view["stocktake"]["editing"]["open"]
            assert view["stocktake"]["editing"]["entry"] == "5"

            # Direct callback guard also refuses to mutate persisted counts while editing.
            err = app.stocktake._manual_scan("9400001000011")
            assert "Save or cancel" in err
            session = store.stocktake_session(session_id)
            assert session is not None
            milk_line = next(line for line in session.lines if line.product_key == "milk")
            assert milk_line.counted_qty is None

            # Cancelling the edit re-enables manual barcode scanning.
            app.stocktakeCancelEdit()
            app.stocktakeScanInput()
            assert cast(dict[str, Any], app.view)["naming"]
            for ch in "9400001000011":
                app.nameKey(ch)
            app.nameOk()
            session = store.stocktake_session(session_id)
            assert session is not None
            milk_line = next(line for line in session.lines if line.product_key == "milk")
            assert milk_line.counted_qty == ONE
        finally:
            app.stop_timers()
            app.close()
    finally:
        db.close()


def test_unicode_casefold_scope_preview_matches_session_creation(tmp_path: Path) -> None:
    db = connect(tmp_path / "unicode_scope.db", KEY)
    try:
        store = Store(db)
        for prod in (
            Product(
                key="espresso",
                name="Espresso Beans",
                price=1200,
                category="Café",
                supplier="Éclair Co",
                stock=0,
                cost=600,
            ),
            Product(
                key="latte",
                name="Oat Latte Pack",
                price=900,
                category="CAFÉ",
                supplier="éclair co",
                stock=0,
                cost=400,
            ),
        ):
            store.put_product(prod, actor="Alex")
        people = demo.people()
        store.put_people(people)
        store.finish_setup(next(person for person in people if person.admin))

        app = Controller(Till(store))
        try:
            app.start("Alex")
            admin(app, "stocktake")
            app.stocktakePickScope(SCOPE_CATEGORY)
            app.choose("Café")
            st = cast(dict[str, Any], app.view)["stocktake"]
            assert st["matchingCount"] == 2
            app.stocktakeStart()
            started = cast(dict[str, Any], app.view)["stocktake"]
            assert started["allCount"] == 2
            assert {r["key"] for r in started["rows"]} == {"espresso", "latte"}
        finally:
            app.stop_timers()
            app.close()

        sup_session = store.start_stocktake(SCOPE_SUPPLIER, "éclair co", started_by="Alex")
        assert {line.product_key for line in sup_session.lines} == {"espresso", "latte"}
    finally:
        db.close()
