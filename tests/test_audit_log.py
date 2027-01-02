"""Tests for the unified Audit log tab: SQLite epoch index migration, ReportStore queries, CSV export, ReportDesk state, and QML UI."""

from __future__ import annotations

import csv
import io
import os
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_BACKEND", "software")

from PySide6.QtCore import QRectF
from PySide6.QtGui import QGuiApplication
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest
from trial import wait_for_passcode

from napos.__main__ import till_for
from napos.data import database
from napos.data.corrections import REASON_LENGTH
from napos.data.keys import create_key
from napos.data.reports import ReportStore, local
from napos.domain.methods import OtherMethod
from napos.domain.reports import (
    AUDIT,
    audit_amount_kind,
    audit_authorised_by,
    audit_detail,
    audit_event_label,
    audit_signed_amount,
    audit_table,
    export_csv,
)
from napos.services.reports import AUDIT_ROWS, ReportDesk
from napos.services.till import Till
from napos.ui import importing
from napos.ui.controller import Controller
from napos.ui.window import make_view


def _wait_until(predicate, timeout_ms: int = 3000) -> None:
    elapsed = 0
    while not predicate() and elapsed < timeout_ms:
        QTest.qWait(20)
        elapsed += 20
    assert predicate()


def _unlock(app: Controller, screen: str) -> None:
    app.go(screen)
    if app.view["lock"]:
        for digit in "1234":
            app.lockKey(digit)
        app.lockOk()
        wait_for_passcode(app)


def _seed_sale(
    db: database.Connection, sale_id: int, at: str, clerk: str = "Sam", amount: int = 1800, method: str = "Cash"
) -> None:
    db.execute(
        "INSERT INTO sale (id, checkout, at, clerk, total, rounding) VALUES (?, ?, ?, ?, ?, 0)",
        (sale_id, f"chk-sale-{sale_id}", at, clerk, amount),
    )
    db.execute(
        "INSERT INTO payment (sale_id, position, method, applied, received, vouchers, denomination,"
        " restricted, same_form, gives_change) VALUES (?, 0, ?, ?, ?, 0, 0, 0, 0, 1)",
        (sale_id, method, amount, amount),
    )


def _seed_drawer(
    db: database.Connection,
    request: str,
    at: str,
    kind: str,
    amount: int,
    clerk: str,
    reason: str,
    authorised_by: str = "Hannah",
) -> None:
    db.execute(
        "INSERT INTO cash_drawer_event (request, at, kind, amount, clerk, reason, authorised_by)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (request, at, kind, amount, clerk, reason, authorised_by),
    )


def _seed_reversal(
    db: database.Connection,
    request: str,
    at: str,
    clerk: str,
    method: str,
    amount: int,
    authorised_by: str = "Hannah",
    checkout: str = "chk-rev-1",
) -> None:
    db.execute(
        "INSERT INTO payment_reversal (request, position, checkout, at, clerk, method, amount, received, authorised_by)"
        " VALUES (?, 0, ?, ?, ?, ?, ?, ?, ?)",
        (request, checkout, at, clerk, method, amount, amount, authorised_by),
    )


def _seed_correction(
    db: database.Connection,
    request: str,
    at: str,
    sale_id: int,
    old_method: str,
    old_amount: int,
    new_method: str,
    new_amount: int,
    reason: str,
    clerk: str,
    authorised_by: str = "Hannah",
) -> None:
    db.execute(
        "INSERT INTO payment_correction (request, at, sale_id, position, previous, old_method, old_amount,"
        " new_method, new_amount, reason, clerk, authorised_by) VALUES (?, ?, ?, 0, NULL, ?, ?, ?, ?, ?, ?, ?)",
        (request, at, sale_id, old_method, old_amount, new_method, new_amount, reason, clerk, authorised_by),
    )


class _PlanSpy:
    """Record EXPLAIN QUERY PLAN output for every SELECT executed through a store."""

    def __init__(self, db: database.Connection) -> None:
        self._db = db
        self.plans: list[tuple[str, list[str]]] = []

    def execute(self, sql: str, params: tuple[object, ...] = ()) -> object:
        if sql.lstrip().upper().startswith("SELECT"):
            rows = self._db.execute(f"EXPLAIN QUERY PLAN {sql}", params).fetchall()
            self.plans.append((sql, [str(row[3]) for row in rows]))
        return self._db.execute(sql, params)


def test_migration_50_adds_cash_drawer_event_epoch_index_and_audit_queries_use_epoch_indexes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = create_key(tmp_path / "till.key")
    db_path = tmp_path / "till.db"

    # Build a pre-migration-50 database with existing cash_drawer_event rows
    before_drawer_epoch_index = 49
    with monkeypatch.context() as old:
        old.setattr(database, "MIGRATIONS", database.MIGRATIONS[:before_drawer_epoch_index])
        db = database.connect(db_path, key)
        assert db.execute("PRAGMA user_version").fetchone()[0] == before_drawer_epoch_index
        _seed_drawer(db, "d-old", "2026-06-15T10:00:00+00:00", "no_sale", 0, "Sam", "Change for customer")
        for day in range(1, 21):
            _seed_drawer(db, f"d-hist-{day}", f"2026-05-{day:02d}T10:00:00+00:00", "no_sale", 0, "Sam", "Prior day")
        assert (
            db.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = 'cash_drawer_event_by_epoch'"
            ).fetchone()
            is None
        )
        database.close_database(db)

    # Upgrade to current migrations
    db = database.connect(db_path, key)
    try:
        idx = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = 'cash_drawer_event_by_epoch'"
        ).fetchone()
        assert idx is not None

        _seed_sale(db, 1084, "2026-06-15T09:00:00+00:00", "Sam", 1800)
        _seed_reversal(db, "rev-1", "2026-06-15T12:15:00+00:00", "Maya", "Card", 4250)
        _seed_correction(
            db, "cor-1", "2026-06-15T11:03:00+00:00", 1084, "Cash", 1800, "Card", 1800, "Wrong button", "Sam"
        )

        class _StoreStub:
            def __init__(self, conn: object) -> None:
                self.db = conn

        spy = _PlanSpy(db)
        book = ReportStore(_StoreStub(spy))  # type: ignore[arg-type]
        start = int(datetime(2026, 6, 15, 0, 0, tzinfo=UTC).timestamp())
        end = start + 86400
        summary = book.audit_summary(seconds=(start, end))
        events = book.audit_events(seconds=(start, end))
        assert summary.count == 3
        assert len(events) == 3

        all_lines = [line for _, lines in spy.plans for line in lines]
        joined = "\n".join(all_lines)
        for index_name in ("cash_drawer_event_by_epoch", "payment_reversal_by_epoch", "correction_by_epoch"):
            assert any("SEARCH " in line and index_name in line for line in all_lines), (index_name, joined)
        assert not any(line.startswith("SCAN ") for line in all_lines), joined
    finally:
        database.close_database(db)


def test_report_store_audit_merges_orders_filters_and_handles_mixed_offsets(tmp_path: Path) -> None:
    till = till_for(["--trial", str(tmp_path)])
    assert isinstance(till, Till)
    db = till.store.db
    try:
        tz_west = timezone(timedelta(hours=-5))
        tz_east = timezone(timedelta(hours=5, minutes=30))
        base = datetime(2026, 6, 15, 12, 0, tzinfo=UTC)

        t1 = (base - timedelta(hours=3)).astimezone(tz_west).isoformat(timespec="seconds")  # 09:00 UTC
        t2 = (base - timedelta(hours=2)).astimezone(tz_east).isoformat(timespec="seconds")  # 10:00 UTC
        t3 = (base - timedelta(hours=1)).astimezone(UTC).isoformat(timespec="seconds")  # 11:00 UTC
        t4 = base.astimezone(tz_west).isoformat(timespec="seconds")  # 12:00 UTC
        t5 = (base + timedelta(hours=1)).astimezone(tz_east).isoformat(timespec="seconds")  # 13:00 UTC

        _seed_sale(db, 1084, t1, "Sam", 1800)
        _seed_drawer(db, "d1", t1, "no_sale", 0, "Maya", "Check till tape", "Sam")
        _seed_drawer(db, "d2", t2, "float_top_up", 5000, "Hannah", "Extra $10 coins", "Hannah")
        _seed_correction(db, "c1", t3, 1084, "Cash", 1800, "Card", 1800, "Wrong button", "Sam", "Hannah")
        _seed_reversal(db, "r1", t4, "Maya", "Card", 4250, "Hannah", "chk-42")
        _seed_drawer(db, "d3", t5, "cash_drop", -20000, "Sam", "Safe drop envelope #4", "Hannah")

        book = ReportStore(till.store)
        assert book.audit_clerks() == ["Hannah", "Maya", "Sam"]

        events = book.audit_events()
        assert [e.kind for e in events] == [
            "cash_drop",
            "payment_reversal",
            "payment_correction",
            "float_top_up",
            "no_sale",
        ]
        assert [e.amount for e in events] == [-20000, -4250, 1800, 5000, 0]
        assert events[1].reference == "chk-42"
        assert events[2].reference == "Sale #1084"

        summary = book.audit_summary()
        assert (summary.count, summary.no_sale_count, summary.net_drawer, summary.reversals_total) == (
            5,
            1,
            -15000,
            4250,
        )

        # Event type filters
        assert [e.kind for e in book.audit_events(event_type="drawer")] == ["cash_drop", "float_top_up", "no_sale"]
        assert [e.kind for e in book.audit_events(event_type="reversals")] == ["payment_reversal"]
        assert [e.kind for e in book.audit_events(event_type="corrections")] == ["payment_correction"]

        # Clerk filter
        maya_summary = book.audit_summary(clerk="Maya")
        assert (
            maya_summary.count,
            maya_summary.no_sale_count,
            maya_summary.net_drawer,
            maya_summary.reversals_total,
        ) == (
            2,
            1,
            0,
            4250,
        )
        assert [e.kind for e in book.audit_events(clerk="Maya")] == ["payment_reversal", "no_sale"]

        # Offset-agnostic epoch window: [10:00 UTC, 12:30 UTC) includes t2, t3, t4
        window = (int((base - timedelta(hours=2)).timestamp()), int((base + timedelta(minutes=30)).timestamp()))
        assert [e.kind for e in book.audit_events(seconds=window)] == [
            "payment_reversal",
            "payment_correction",
            "float_top_up",
        ]

        # Pagination
        assert [e.kind for e in book.audit_events(limit=2, offset=0)] == ["cash_drop", "payment_reversal"]
        assert [e.kind for e in book.audit_events(limit=2, offset=2)] == ["payment_correction", "float_top_up"]
        assert [e.kind for e in book.audit_events(limit=2, offset=4)] == ["no_sale"]
    finally:
        till.close()


def test_domain_audit_formatting_and_csv_sanitization() -> None:
    assert audit_event_label("no_sale") == "No sale"
    assert audit_event_label("cash_drop") == "Cash drop"
    assert audit_event_label("float_top_up") == "Float top-up"
    assert audit_event_label("payment_reversal") == "Payment reversal"
    assert audit_event_label("payment_correction") == "Payment correction"

    assert audit_signed_amount("no_sale", 0) == "$0.00"
    assert audit_signed_amount("cash_drop", -20000) == "-$200.00"
    assert audit_signed_amount("float_top_up", 5000) == "+$50.00"
    assert audit_signed_amount("payment_reversal", -4250) == "-$42.50"
    assert audit_signed_amount("payment_correction", 1800) == "$18.00"

    assert audit_amount_kind("cash_drop", -20000) == "negative"
    assert audit_amount_kind("payment_reversal", -4250) == "negative"
    assert audit_amount_kind("float_top_up", 5000) == "positive"
    assert audit_amount_kind("no_sale", 0) == "neutral"
    assert audit_amount_kind("payment_correction", 1800) == "neutral"

    assert audit_authorised_by("Hannah") == "Allowed by Hannah"
    assert audit_authorised_by("") == ""

    assert audit_detail("no_sale", reason="Change for customer") == "Change for customer"
    assert audit_detail("payment_reversal", method="Card") == "Card aborted before sale finished"
    assert (
        audit_detail(
            "payment_correction",
            reason="Wrong button",
            sale_id=1084,
            old_method="Cash",
            old_amount=1800,
            new_method="Card",
            new_amount=1800,
        )
        == "Sale #1084: Cash to Card \u00b7 Wrong button"
    )

    # CSV formula injection sanitization + exact cent amounts
    rows = [
        (
            "2026-06-15T14:18:00+00:00",
            "drawer",
            "cash_drop",
            "=cmd|' /C calc'!A0",
            "@Hannah",
            -20000,
            "+SUM(A1:A2)",
            "",
            0,
            "",
            0,
            "",
            0,
            "",
        ),
        (
            "2026-06-15T12:15:00+00:00",
            "reversal",
            "payment_reversal",
            "Maya",
            "Hannah",
            -4250,
            "",
            "Card",
            0,
            "",
            0,
            "",
            0,
            "-chk-99",
        ),
        (
            "2026-06-15T11:03:00+00:00",
            "correction",
            "payment_correction",
            "Sam",
            "Hannah",
            1800,
            "Wrong button",
            "",
            1084,
            "Cash",
            1800,
            "Card",
            1800,
            "Sale #1084",
        ),
    ]
    table = audit_table(rows, local)
    csv_text = export_csv(table, [("Report", "Audit log")])
    parsed = list(csv.reader(io.StringIO(csv_text)))
    assert parsed[0] == ["Timestamp", "Event", "Detail", "Clerk", "Allowed by", "Reference", "Amount"]
    assert parsed[1][1:] == ["Cash drop", "'+SUM(A1:A2)", "'=cmd|' /C calc'!A0", "'@Hannah", "", "-200.00"]
    assert parsed[2][1:] == [
        "Payment reversal",
        "Card aborted before sale finished",
        "Maya",
        "Hannah",
        "'-chk-99",
        "-42.50",
    ]
    assert parsed[3][1:] == [
        "Payment correction",
        "Cash to Card \u00b7 Wrong button",
        "Sam",
        "Hannah",
        "Sale #1084",
        "18.00",
    ]
    assert parsed[4] == ["Total (3 events)", "", "", "", "", "", ""]
    assert ["Net cash drawer movement", "-200.00"] in parsed
    assert ["Total reversed", "42.50"] in parsed


def test_report_desk_audit_filters_pagination_reset_and_full_csv_export(tmp_path: Path) -> None:
    now = datetime(2026, 6, 15, 16, 0).astimezone()
    till = till_for(["--trial", str(tmp_path)])
    assert isinstance(till, Till)
    db = till.store.db
    try:
        # 8 events across 45 days so pagination spans 2 pages (AUDIT_ROWS = 6)
        _seed_sale(db, 1084, (now - timedelta(days=45)).isoformat(timespec="seconds"), "Sam", 1800)
        _seed_drawer(
            db, "d1", (now - timedelta(days=45)).isoformat(timespec="seconds"), "no_sale", 0, "Maya", "Old open"
        )
        _seed_drawer(
            db, "d2", (now - timedelta(days=20)).isoformat(timespec="seconds"), "float_top_up", 5000, "Hannah", "Coins"
        )
        _seed_drawer(
            db, "d3", (now - timedelta(days=10)).isoformat(timespec="seconds"), "cash_drop", -10000, "Sam", "Safe #1"
        )
        _seed_reversal(
            db, "r1", (now - timedelta(days=5)).isoformat(timespec="seconds"), "Maya", "Card", 1250, "Hannah", "c1"
        )
        _seed_correction(
            db,
            "c1",
            (now - timedelta(days=2)).isoformat(timespec="seconds"),
            1084,
            "Cash",
            1800,
            "Card",
            1800,
            "Wrong button",
            "Sam",
            "Hannah",
        )
        _seed_drawer(
            db,
            "d4",
            (now - timedelta(hours=3)).isoformat(timespec="seconds"),
            "no_sale",
            0,
            "Sam",
            "Change for customer",
        )
        _seed_drawer(
            db, "d5", (now - timedelta(hours=2)).isoformat(timespec="seconds"), "cash_drop", -20000, "Sam", "Safe #2"
        )
        _seed_reversal(
            db, "r2", (now - timedelta(hours=1)).isoformat(timespec="seconds"), "Maya", "Card", 4250, "Hannah", "c2"
        )

        desk = ReportDesk(till, lambda: now, till.method_name)
        desk.choose_report(AUDIT)
        v = desk.view()
        assert v["report"] == AUDIT and v["mode"] == "audit"
        assert v["count"] == 8 and v["noSaleCount"] == 2
        assert v["netDrawer"] == "-$250.00" and v["reversalsTotal"] == "$55.00"
        assert v["pages"] == 2 and len(v["rows"]) == AUDIT_ROWS
        assert v["filtered"] is False and v["clerkLabel"] == "Clerk: All"

        # Page 2
        desk.turn(1)
        assert desk.view()["page"] == 1 and len(desk.view()["rows"]) == 2

        # Export CSV across all pages (must include all 8 rows, not just page 2)
        name, text = desk.export()
        assert name == "audit-log-2026-06-15.csv"
        parsed = list(csv.reader(io.StringIO(text)))
        data_rows = parsed[1 : parsed.index([]) - 1]
        assert len(data_rows) == 8

        # Date preset: Today -> 3 events (d4, d5, r2)
        desk.set_audit_date_preset("today")
        v = desk.view()
        assert (v["count"], v["noSaleCount"], v["netDrawer"], v["reversalsTotal"]) == (3, 1, "-$200.00", "$42.50")
        assert v["page"] == 0 and v["pages"] == 1 and v["filtered"] is True

        # Event type: Drawer + Today -> 2 events (d4, d5)
        desk.set_audit_event_type("drawer")
        v = desk.view()
        assert (v["count"], v["noSaleCount"], v["netDrawer"], v["reversalsTotal"]) == (2, 1, "-$200.00", "$0.00")

        # Filtered-out combination: Corrections + Today -> 0 events, still exports applied dates in metadata
        desk.set_audit_event_type("corrections")
        v = desk.view()
        assert v["count"] == 0 and v["rows"] == []
        assert v["summary"] == "0 events \u00b7 0 no-sale opens \u00b7 Net drawer $0.00 \u00b7 Reversals $0.00"
        empty_name, empty_csv = desk.export()
        assert empty_name == "audit-log-2026-06-15.csv"
        empty_parsed = list(csv.reader(io.StringIO(empty_csv)))
        assert empty_parsed[1] == ["Total (0 events)", "", "", "", "", "", ""]
        assert ["Period", "Today: Mon, Jun 15, 2026 \u00b7 Corrections"] in empty_parsed

        # 7d and 30d presets include their actual date ranges in CSV metadata
        desk.set_audit_event_type("all")
        desk.set_audit_date_preset("7d")
        _, csv_7d = desk.export()
        assert ["Period", "Last 7 days: Jun 9 to Jun 15, 2026"] in list(csv.reader(io.StringIO(csv_7d)))
        desk.set_audit_date_preset("30d")
        _, csv_30d = desk.export()
        assert ["Period", "Last 30 days: May 17 to Jun 15, 2026"] in list(csv.reader(io.StringIO(csv_30d)))

        # Reset restores all 8 events
        desk.reset_audit_filters()
        v = desk.view()
        assert v["count"] == 8 and v["filtered"] is False and v["datePreset"] == "all" and v["eventType"] == "all"

        # Clerk cycling: All -> Hannah -> Maya -> Sam -> All
        desk.cycle_audit_clerk()
        assert desk.view()["clerkLabel"] == "Clerk: Hannah" and desk.view()["count"] == 1
        desk.cycle_audit_clerk()
        assert desk.view()["clerkLabel"] == "Clerk: Maya" and desk.view()["count"] == 3
        desk.cycle_audit_clerk()
        assert desk.view()["clerkLabel"] == "Clerk: Sam" and desk.view()["count"] == 4
        desk.cycle_audit_clerk()
        assert desk.view()["clerkLabel"] == "Clerk: All" and desk.view()["count"] == 8
    finally:
        till.close()


def test_audit_csv_export_resolves_inactive_custom_method_names(tmp_path: Path) -> None:
    now = datetime(2026, 6, 15, 16, 0).astimezone()
    till = till_for(["--trial", str(tmp_path)])
    assert isinstance(till, Till)
    try:
        voucher = OtherMethod(key="custom-voucher-1", name="Market Voucher", active=True)
        till.put_method(voucher)
        till.put_method(OtherMethod(key="custom-voucher-1", name="Market Voucher", active=False))
        assert "custom-voucher-1" not in till.methods
        assert "custom-voucher-1" in till.others

        db = till.store.db
        _seed_sale(
            db,
            2001,
            (now - timedelta(hours=3)).isoformat(timespec="seconds"),
            "Sam",
            1500,
            method="custom-voucher-1",
        )
        _seed_correction(
            db,
            "cor-inactive",
            (now - timedelta(hours=2)).isoformat(timespec="seconds"),
            2001,
            "custom-voucher-1",
            1500,
            "Card",
            1500,
            "Retendered",
            "Sam",
            "Hannah",
        )
        _seed_reversal(
            db,
            "rev-inactive",
            (now - timedelta(hours=1)).isoformat(timespec="seconds"),
            "Maya",
            "custom-voucher-1",
            2500,
            "Hannah",
            "chk-old-voucher",
        )

        desk = ReportDesk(till, lambda: now, till.method_name)
        desk.choose_report(AUDIT)
        screen_rows = desk.view()["rows"]
        assert len(screen_rows) == 2
        assert "Market Voucher" in screen_rows[0]["detail"]
        assert "Market Voucher" in screen_rows[1]["detail"]
        assert "custom-voucher-1" not in screen_rows[0]["detail"]
        assert "custom-voucher-1" not in screen_rows[1]["detail"]

        name, csv_text = desk.export()
        assert name == "audit-log-2026-06-15.csv"
        parsed = list(csv.reader(io.StringIO(csv_text)))
        assert parsed[1][1] == "Payment reversal"
        assert "Market Voucher" in parsed[1][2]
        assert "custom-voucher-1" not in parsed[1][2]
        assert parsed[2][1] == "Payment correction"
        assert "Market Voucher to Card" in parsed[2][2]
        assert "custom-voucher-1" not in parsed[2][2]
    finally:
        till.close()


def test_audit_date_filtered_paging_and_export_stay_consistent_across_midnight(tmp_path: Path) -> None:
    before_midnight = datetime(2026, 6, 15, 23, 55).astimezone()
    after_midnight = datetime(2026, 6, 16, 0, 5).astimezone()
    clock = [before_midnight]

    till = till_for(["--trial", str(tmp_path)])
    assert isinstance(till, Till)
    db = till.store.db
    try:
        # 8 events on June 15 (spans 2 pages with AUDIT_ROWS = 6)
        for i in range(8):
            ts = (before_midnight - timedelta(hours=8 - i)).isoformat(timespec="seconds")
            _seed_drawer(db, f"d-june15-{i}", ts, "no_sale", 0, "Sam", f"June 15 open #{i}")
        # 1 event on June 16 (just after midnight)
        _seed_drawer(
            db,
            "d-june16-0",
            (after_midnight - timedelta(minutes=3)).isoformat(timespec="seconds"),
            "cash_drop",
            -5000,
            "Maya",
            "June 16 early drop",
        )

        desk = ReportDesk(till, lambda: clock[0], till.method_name)
        desk.choose_report(AUDIT)
        desk.set_audit_date_preset("today")
        v = desk.view()
        assert v["count"] == 8 and v["pages"] == 2 and len(v["rows"]) == AUDIT_ROWS
        assert desk.file_name == "audit-log-2026-06-15.csv"

        # Clock crosses midnight while the date-filtered report remains open
        clock[0] = after_midnight

        # Paging retains the applied June 15 bounds instead of leaking June 16 events
        desk.turn(1)
        v2 = desk.view()
        assert v2["page"] == 1 and len(v2["rows"]) == 2
        assert all("June 15 open" in row["detail"] for row in v2["rows"])
        assert not any("June 16" in row["detail"] for row in v2["rows"])

        # Exporting retains the applied June 15 bounds matching summary, filename, and explicit Period dates
        name, csv_text = desk.export()
        assert name == "audit-log-2026-06-15.csv"
        parsed = list(csv.reader(io.StringIO(csv_text)))
        data_rows = parsed[1 : parsed.index([]) - 1]
        assert len(data_rows) == 8
        assert all("June 15 open" in row[2] for row in data_rows)
        assert not any("June 16" in row[2] for row in data_rows)
        assert ["Period", "Today: Mon, Jun 15, 2026"] in parsed
        assert ["Made", "2026-06-16 00:05"] in parsed

        # Re-applying the preset refreshes bounds, summary, rows, and filename to June 16
        desk.set_audit_date_preset("today")
        v3 = desk.view()
        assert v3["count"] == 1 and v3["pages"] == 1 and len(v3["rows"]) == 1
        assert "June 16 early drop" in v3["rows"][0]["detail"]
        assert desk.file_name == "audit-log-2026-06-16.csv"
        name2, csv_text2 = desk.export()
        assert name2 == "audit-log-2026-06-16.csv"
        parsed2 = list(csv.reader(io.StringIO(csv_text2)))
        data_rows2 = parsed2[1 : parsed2.index([]) - 1]
        assert len(data_rows2) == 1
        assert "June 16 early drop" in data_rows2[0][2]
        assert ["Period", "Today: Tue, Jun 16, 2026"] in parsed2
    finally:
        till.close()


def test_audit_screen_timestamps_include_year_across_years(tmp_path: Path) -> None:
    now = datetime(2026, 6, 15, 16, 0).astimezone()
    t_2026 = datetime(2026, 6, 15, 14, 30).astimezone().isoformat(timespec="seconds")
    t_2025 = datetime(2025, 6, 15, 14, 30).astimezone().isoformat(timespec="seconds")
    till = till_for(["--trial", str(tmp_path)])
    assert isinstance(till, Till)
    try:
        _seed_drawer(till.store.db, "d-2025", t_2025, "no_sale", 0, "Sam", "2025 open")
        _seed_drawer(till.store.db, "d-2026", t_2026, "no_sale", 0, "Sam", "2026 open")

        desk = ReportDesk(till, lambda: now, till.method_name)
        desk.choose_report(AUDIT)
        rows = desk.view()["rows"]
        assert len(rows) == 2
        assert rows[0]["when"] == "Jun 15, 2026, 14:30"
        assert rows[1]["when"] == "Jun 15, 2025, 14:30"
        assert rows[0]["when"] != rows[1]["when"]
    finally:
        till.close()


def test_audit_log_qml_screen_admin_gate_filters_and_off_thread_csv_export(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, qt_messages: list[str]
) -> None:
    monkeypatch.setattr(importing, "_usb_roots", list)
    qt = QGuiApplication.instance() or QGuiApplication([])
    assert qt

    now = datetime(2026, 6, 15, 16, 0).astimezone()
    till = till_for(["--trial", str(tmp_path)])
    assert isinstance(till, Till)
    till.store.clock = lambda: now.isoformat(timespec="seconds")
    _seed_sale(till.store.db, 1084, (now - timedelta(hours=4)).isoformat(timespec="seconds"), "Sam", 1800)
    _seed_drawer(
        till.store.db,
        "d1",
        (now - timedelta(hours=1)).isoformat(timespec="seconds"),
        "cash_drop",
        -20000,
        "Sam",
        "Safe drop envelope #4",
        "Hannah",
    )
    _seed_reversal(
        till.store.db,
        "r1",
        (now - timedelta(minutes=30)).isoformat(timespec="seconds"),
        "Maya",
        "Card",
        4250,
        "Hannah",
        "chk-rev-1",
    )

    controller = Controller(till)
    controller.now = lambda: now.timestamp()
    controller.setupToggleConfirm()
    for _ in range(2):
        for digit in "1234":
            controller.setupKey(digit)
        controller.setupOk()
        wait_for_passcode(controller)
    export_dir = tmp_path / "Exports"
    export_dir.mkdir()
    controller.set_import_folder(export_dir)
    controller.start("Alex")

    qt_messages.clear()
    view = make_view(controller)
    view.show()
    try:
        # Admin gate: audit filter slots do nothing when not unlocked on reports
        controller.reports.reportTab(AUDIT)
        controller.reports.reportAuditDatePreset("today")
        controller.reports.reportAuditEventType("drawer")
        controller.reports.reportAuditCycleClerk()
        controller.reports.reportAuditResetFilters()
        assert controller.view["screen"] == "sell"

        # Unlock Reports and switch to Audit log tab
        _unlock(controller, "reports")
        controller.reports.reportTab(AUDIT)
        QTest.qWait(50)
        r = controller.view["reports"]
        assert r["mode"] == "audit" and r["count"] == 2
        assert len(r["rows"]) == 2
        assert r["rows"][0]["event"] == "Payment reversal" and r["rows"][0]["amount"] == "-$42.50"
        assert r["rows"][1]["event"] == "Cash drop" and r["rows"][1]["amount"] == "-$200.00"

        # Filter to Drawer via slot
        controller.reports.reportAuditEventType("drawer")
        QTest.qWait(30)
        assert controller.view["reports"]["count"] == 1

        # Export CSV off the UI thread via FolderPicker
        controller.reports.reportExport()
        QTest.qWait(30)
        assert controller.view["reports"]["mode"] == "files"
        controller.reports.reportSaveHere()
        _wait_until(lambda: not controller._report_busy)
        QTest.qWait(30)
        assert controller.view["reports"]["mode"] == "audit"
        assert controller.view["messageGood"] is True
        (exported,) = export_dir.iterdir()
        rows = list(csv.reader(exported.read_text(encoding="utf-8-sig").splitlines()))
        assert rows[0] == ["Timestamp", "Event", "Detail", "Clerk", "Allowed by", "Reference", "Amount"]
        assert rows[1][1] == "Cash drop" and rows[1][6] == "-200.00"
    finally:
        view.setSource(view.source().fromEncoded(b""))
        view.close()
        controller.close()

    errors = [m for m in qt_messages if ".qml" in m]
    assert not errors, errors


def _walk_items(item: QQuickItem) -> list[QQuickItem]:
    items = [item]
    for child in item.childItems():
        items.extend(_walk_items(child))
    return items


def _scene_rect(item: QQuickItem) -> QRectF:
    return item.mapRectToScene(QRectF(0, 0, item.width(), item.height()))


def test_audit_log_payment_correction_long_reason_keeps_approver_visible(
    tmp_path: Path, qt_messages: list[str]
) -> None:
    qt = QGuiApplication.instance() or QGuiApplication([])
    assert qt

    now = datetime(2026, 6, 15, 16, 0).astimezone()
    long_reason = "Customer switched payment method after terminal receipt fail"
    assert len(long_reason) == REASON_LENGTH

    till = till_for(["--trial", str(tmp_path)])
    assert isinstance(till, Till)
    till.store.clock = lambda: now.isoformat(timespec="seconds")
    till.put_method(OtherMethod(key="custom-voucher-1", name="Market Voucher", active=True))
    _seed_sale(
        till.store.db,
        1084,
        (now - timedelta(hours=2)).isoformat(timespec="seconds"),
        "Sam",
        2500,
        method="custom-voucher-1",
    )
    _seed_correction(
        till.store.db,
        "cor-long",
        (now - timedelta(minutes=15)).isoformat(timespec="seconds"),
        1084,
        "custom-voucher-1",
        2500,
        "Card",
        1800,
        long_reason,
        "Sam",
        "Hannah",
    )

    controller = Controller(till)
    controller.now = lambda: now.timestamp()
    controller.setupToggleConfirm()
    for _ in range(2):
        for digit in "1234":
            controller.setupKey(digit)
        controller.setupOk()
        wait_for_passcode(controller)
    controller.start("Alex")

    qt_messages.clear()
    view = make_view(controller)
    view.show()
    try:
        _unlock(controller, "reports")
        controller.reports.reportTab(AUDIT)
        QTest.qWait(50)

        rows = controller.view["reports"]["rows"]
        assert len(rows) == 1
        assert rows[0]["event"] == "Payment correction"
        assert rows[0]["authorisedBy"] == "Allowed by Hannah"
        assert long_reason in rows[0]["detail"]

        root = view.rootObject()
        assert isinstance(root, QQuickItem)
        labels = [
            item
            for item in _walk_items(root)
            if item.isVisible() and isinstance(item.property("text"), str) and item.property("text")
        ]
        event_item = next(item for item in labels if item.property("text") == "Payment correction")
        approver_item = next(item for item in labels if item.property("text") == "Allowed by Hannah")
        detail_item = next(item for item in labels if item.property("text").startswith("Sale #1084:"))
        clerk_item = next(item for item in labels if item.property("text") == "Sam")

        assert bool(event_item.property("truncated")) is False
        assert bool(approver_item.property("truncated")) is False

        approver_rect = _scene_rect(approver_item)
        assert approver_rect.left() >= 0 and approver_rect.right() <= 1024
        assert approver_rect.top() >= 0 and approver_rect.bottom() <= 768
        assert not approver_rect.intersects(_scene_rect(event_item))
        assert not approver_rect.intersects(_scene_rect(detail_item))
        assert not approver_rect.intersects(_scene_rect(clerk_item))
    finally:
        view.setSource(view.source().fromEncoded(b""))
        view.close()
        controller.close()

    errors = [m for m in qt_messages if ".qml" in m]
    assert not errors, errors
