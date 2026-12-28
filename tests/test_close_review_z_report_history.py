"""Tests for close review confirmation, 18px paged CloseScreen, CloseDoneScreen Z-report, and Day closes history."""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from PySide6.QtCore import QCoreApplication, QPoint, QRectF, Qt, QThread
from PySide6.QtGui import QGuiApplication
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest
from test_screen_fit import pay_every_way
from trial import wait_for_passcode
from ui_helpers import ScreenHarness, header_buttons, wait_out_shield

from napos.__main__ import till_for
from napos.data import database
from napos.data.database import MIGRATIONS, connect
from napos.data.reports import ReportStore
from napos.data.store import Store
from napos.devices.printer import REPRINT_MARKER, ReceiptPrinterSimulator
from napos.services.day_close import DENOMINATIONS, denomination_total, format_z_report
from napos.services.till import Till
from napos.ui.controller import Controller
from napos.ui.window import make_view


def _wait_bg(done) -> None:
    for _ in range(300):
        for _ in range(5):
            QCoreApplication.processEvents()
        if done():
            return
        QThread.msleep(10)
    raise AssertionError("background operation did not finish")


def _trial_controller(
    tmp_path: Path, *, printer: ReceiptPrinterSimulator | None = None
) -> tuple[Controller, list[datetime]]:
    now = [datetime(2026, 12, 27, 10, 0)]
    till = till_for(["--trial", str(tmp_path)])
    assert isinstance(till, Till)
    till.store.clock = lambda: now[0].astimezone().isoformat()
    app = Controller(till, printer=printer)
    app.now = lambda: now[0].timestamp()
    app.setupToggleConfirm()
    for _ in range(2):
        for digit in "1234":
            app.setupKey(digit)
        app.setupOk()
        wait_for_passcode(app)
    app.start("Alex")
    return app, now


def _admin(app: Controller, screen: str) -> None:
    app.go(screen)
    if app.view["lock"]:
        for digit in "1234":
            app.lockKey(digit)
        app.lockOk()
        wait_for_passcode(app)


def _type_and_save_count(app: Controller, amount: str) -> None:
    for ch in amount:
        app.key(ch)
    app.saveCount()


@pytest.fixture
def qshop(qt_app: QGuiApplication, qt_messages: list[str]) -> Iterator[ScreenHarness]:
    assert qt_app
    shop = ScreenHarness(messages=qt_messages, start_clerk="Alex")
    yield shop
    shop.close()


def test_close_screen_10_plus_methods_stays_18px_with_paging_and_no_collision(qshop: ScreenHarness) -> None:
    ways = pay_every_way(qshop)
    assert len(ways) >= 10
    close = qshop.admin("close")
    assert len(close["byMethod"]) == len(ways)
    assert close["methodPages"] == 3
    assert close["methodPage"] == 0
    assert len(close["pagedMethods"]) == 4

    qshop.clear()
    actions_label = qshop.read("Cash drawer actions")
    assert actions_label.at.top() >= 632

    # Every visible payment method row and cash drawer row is rendered at 18px and above y: 632
    visible_methods = [row["method"] for row in close["pagedMethods"]]
    for name in visible_methods:
        w = qshop.read(name)
        assert w.size == 18, (name, w.size)
        assert w.at.bottom() < 632, (name, w.at)
    for drawer_row in ("Opening float", "Cash sales", "Float top-ups", "Cash refunds", "Cash payouts", "Cash drops"):
        w = qshop.read(drawer_row)
        assert w.size == 18, (drawer_row, w.size)
        assert w.at.bottom() < 632, (drawer_row, w.at)

    # Visible Next/Previous paging cycles through all payment methods
    seen = list(visible_methods)
    qshop.tap("Next")
    assert qshop.app.view["close"]["methodPage"] == 1
    seen += [row["method"] for row in qshop.app.view["close"]["pagedMethods"]]
    qshop.tap("Next")
    assert qshop.app.view["close"]["methodPage"] == 2
    seen += [row["method"] for row in qshop.app.view["close"]["pagedMethods"]]
    assert set(seen) == set(ways)
    qshop.tap("Previous")
    assert qshop.app.view["close"]["methodPage"] == 1
    qshop.clear()


def test_inline_confirmation_and_double_tap_safety_on_variance_and_parked(qshop: ScreenHarness) -> None:
    app = qshop.app
    app._simulated = True
    app.printer = ReceiptPrinterSimulator(connected=True)
    # Park one basket and open Close day
    app.tap("coffee")
    app.holdCart()
    qshop.admin("close")
    expected = app.view["close"]["expected"]
    # Count $1.00 short of expected
    short_cents = round(float(expected.strip("$").replace(",", "")) * 100) - 100
    _type_and_save_count(app, f"{short_cents / 100:.2f}")

    # Double-tap Finish day coordinates: first tap opens confirmation, second tap hits Keep editing
    finish_btn = qshop.read("Finish day")
    center = finish_btn.at.center().toPoint()
    qshop.tap_at(center.x(), center.y())
    assert app.view["screen"] == "close"
    assert app.view["close"]["confirming"] is True
    assert app.till.store.db.execute("SELECT count(*) FROM day_close").fetchone() == (0,)
    qshop.clear()
    # Keep editing sits in the exact position of Finish day
    keep_btn = qshop.read("Keep editing")
    assert abs(keep_btn.at.center().x() - center.x()) < 5
    assert abs(keep_btn.at.center().y() - center.y()) < 5

    # Second tap at the exact same location cancels and returns to keypad without closing
    qshop.tap_at(center.x(), center.y())
    assert app.view["screen"] == "close"
    assert app.view["close"]["confirming"] is False
    assert app.till.store.db.execute("SELECT count(*) FROM day_close").fetchone() == (0,)

    # Open confirmation again and tap Confirm close -> writes 1 day_close row and opens CloseDoneScreen
    qshop.tap("Finish day")
    assert app.view["close"]["confirming"] is True
    qshop.tap("Confirm close")
    assert app.view["screen"] == "close_done"
    assert app.till.store.db.execute("SELECT count(*) FROM day_close").fetchone() == (1,)
    done = app.view["closeDone"]
    assert done["hasVariance"] is True
    assert done["difference"] == "$1.00 short"
    assert done["parkedCount"] == 1
    assert done["simulated"] == "Demo: the printer is simulated, so nothing prints."
    qshop.clear()

    shown = [word.text for word in qshop.words()]
    assert "Exit admin" not in shown and not any(word.startswith("\u2039") for word in shown)  # only Done leaves

    # Tapping Done navigates to StartScreen and clears transient close state
    qshop.tap("Done")
    assert app.view["screen"] == "start"
    assert app.view["closeDone"] == {}


def test_balanced_close_skips_confirmation_and_prints_z_report_with_reprint_marker(tmp_path: Path) -> None:
    printer = ReceiptPrinterSimulator(connected=True)
    app, _ = _trial_controller(tmp_path, printer=printer)
    try:
        app.tap("coffee")
        app.go("pay")
        app.quickCash(0)
        app.acceptCash()
        app.newSale()

        _admin(app, "close")
        _type_and_save_count(app, "2.75")
        # Balanced close with 0 parked baskets skips confirmation and opens CloseDoneScreen directly
        app.finishDay()
        assert app.view["screen"] == "close_done"
        done = app.view["closeDone"]
        assert done["counted"] == "$2.75"
        assert done["expected"] == "$2.75"
        assert done["differenceText"] == "No difference"
        assert done["nextFloat"] == "$2.75"
        assert done["canPrint"] is True
        assert done["reprint"] is False

        # First Print Z-report -> plain-text slip without REPRINT_MARKER
        printer.printed.clear()
        app.printZReport()
        _wait_bg(lambda: not app.view["closeDone"]["printing"])
        assert len(printer.printed) == 1
        assert printer.printed[0].reprint is False
        assert REPRINT_MARKER not in printer.printed[0].lines
        assert any("Z-REPORT" in line for line in printer.printed[0].lines)
        assert any("Counted  $2.75" in line for line in printer.printed[0].lines)
        assert app.view["closeDone"]["reprint"] is True

        # Subsequent tap -> Reprint Z-report marked with REPRINT_MARKER
        app.printZReport()
        _wait_bg(lambda: not app.view["closeDone"]["printing"])
        assert len(printer.printed) == 2
        assert printer.printed[1].reprint is True
        assert printer.printed[1].lines[0] == REPRINT_MARKER

        # Done returns to StartScreen
        app.closeDone()
        assert app.view["screen"] == "start"
    finally:
        app.till.close()


def test_day_closes_history_tab_csv_export_and_past_z_report_reprint(qt_app: QGuiApplication, tmp_path: Path) -> None:
    assert qt_app
    printer = ReceiptPrinterSimulator(connected=True)
    app, now = _trial_controller(tmp_path, printer=printer)
    view = make_view(app)
    view.show()
    try:
        # Day 1: Cash sale $2.75, close $0.25 short ($2.50 counted)
        app.tap("coffee")
        app.go("pay")
        app.quickCash(0)
        app.acceptCash()
        app.newSale()
        _admin(app, "close")
        _type_and_save_count(app, "2.50")
        app.finishDay()
        app.confirmClose()
        app.closeDone()

        # Day 2: Debit sale $6.50, close $0.50 over ($3.00 counted vs $2.50 opening float)
        now[0] += timedelta(days=1, hours=2)
        app.start("Alex")
        app.tap("bread")
        app.go("pay")
        app.payMode("others")
        app.stageCard("Debit")
        app.startCard()
        app.cardResult("approved")
        app.newSale()
        _admin(app, "close")
        _type_and_save_count(app, "3.00")
        app.finishDay()
        app.confirmClose()
        app.closeDone()

        # Verify ReportStore.close_history() returns newest first
        store_reports = ReportStore(app.till.store)
        history = store_reports.close_history()
        assert len(history) == 2
        assert history[0].counted == 300 and history[0].difference == 50
        assert history[1].counted == 250 and history[1].difference == -25

        # Open Admin -> Reports -> Day closes tab
        _admin(app, "reports")
        app.reportTab("closes")
        r = app.view["reports"]
        assert r["mode"] == "closes"
        assert r["report"] == "closes"
        assert len(r["rows"]) == 2
        assert r["rows"][0]["expected"] == "$2.50"
        assert r["rows"][0]["counted"] == "$3.00"
        assert r["rows"][0]["difference"] == "$0.50 over"
        assert r["rows"][1]["expected"] == "$2.75"
        assert r["rows"][1]["counted"] == "$2.50"
        assert r["rows"][1]["difference"] == "$0.25 short"
        assert r["totalDifference"] == "$0.25 over"

        # Export CSV of Day closes history
        export_dir = tmp_path / "exports"
        export_dir.mkdir()
        app.set_import_folder(export_dir)
        app.reportExport()
        assert set(header_buttons(view)) == {"\u2039 Day closes", "Exit admin"}
        app.reportSaveHere()
        _wait_bg(lambda: not app._report_busy and app.view["reports"]["mode"] == "closes")
        csv_files = list(export_dir.glob("day-closes-*.csv"))
        assert len(csv_files) == 1
        rows = list(csv.reader(io.StringIO(csv_files[0].read_text(encoding="utf-8-sig"))))
        assert rows[0][:5] == ["Date", "Admin", "Expected", "Counted", "Over / short"]
        assert rows[1][1:5] == ["Admin", "2.50", "3.00", "0.50"]
        assert rows[2][1:5] == ["Admin", "2.75", "2.50", "-0.25"]

        # Open Day 2 close row -> derives Debit $6.50 via ReportStore.between_closes() and reprints with REPRINT_MARKER
        app.reportOpenClose(r["rows"][0]["id"])
        assert app.view["screen"] == "close_done"
        done = app.view["closeDone"]
        assert done["fromHistory"] is True
        assert done["reprint"] is True
        assert {m["method"]: m["sales"] for m in done["byMethod"]} == {"Debit": "$6.50"}
        assert done["counted"] == "$3.00"
        assert done["difference"] == "$0.50 over"

        printer.printed.clear()
        app.printZReport()
        _wait_bg(lambda: not app.view["closeDone"]["printing"])
        assert len(printer.printed) == 1
        assert printer.printed[0].reprint is True
        assert printer.printed[0].lines[0] == REPRINT_MARKER
        assert any("Debit  Sales $6.50" in line for line in printer.printed[0].lines)

        # Back on a close from history returns to the Day closes tab
        assert set(header_buttons(view)) == {"\u2039 Day closes", "Exit admin"}
        wait_out_shield(view)
        QTest.mouseClick(view, Qt.MouseButton.LeftButton, pos=QPoint(96, 28))
        assert app.view["screen"] == "reports"
        assert app.view["reports"]["mode"] == "closes"
        assert QRectF(0, 0, 1024, 768).contains(QPoint(512, 384))
    finally:
        view.close()
        app.till.close()


def test_denomination_total_math_negative_rejection_and_z_report_lines() -> None:
    counts = {10000: 2, 5000: 4, 2000: 5, 1000: 1, 500: 1, 100: 1, 25: 1, 10: 1, 1: 0}
    assert denomination_total(counts) == 51635
    assert denomination_total({}) == 0
    assert denomination_total(dict.fromkeys(DENOMINATIONS, 0)) == 0

    with pytest.raises(ValueError, match="negative"):
        denomination_total({100: -1})
    with pytest.raises(ValueError, match="negative"):
        denomination_total({100: True})  # type: ignore[dict-item]
    with pytest.raises(ValueError, match="positive"):
        denomination_total({0: 1})

    base_args = {
        "shop": "Harbour Market",
        "when": "Dec 27, 2026  \u00b7  18:10",
        "closed_by": "Admin",
        "by_method": [("Cash", 42635, 0)],
        "total_sales": 42635,
        "total_refunds": 0,
        "opening_float": 15000,
        "cash_sales": 42635,
        "invoice_cash": 0,
        "top_ups": 0,
        "cash_refunds": 0,
        "payouts": 6000,
        "drops": 0,
        "expected": 51635,
        "counted": 51635,
    }
    without = format_z_report(**base_args)  # type: ignore[arg-type]
    assert "Counted  $516.35" in without
    assert not any(" x " in line for line in without)

    with_denoms = format_z_report(**base_args, denominations=counts)  # type: ignore[arg-type]
    counted_idx = with_denoms.index("Counted  $516.35")
    assert with_denoms[counted_idx + 1 : counted_idx + 9] == (
        "  $100 x 2  $200.00",
        "  $50 x 4  $200.00",
        "  $20 x 5  $100.00",
        "  $10 x 1  $10.00",
        "  $5 x 1  $5.00",
        "  $1 x 1  $1.00",
        "  25c x 1  $0.25",
        "  10c x 1  $0.10",
    )
    assert not any("1c x" in line for line in with_denoms)


def _enter_denomination(app: Controller, cents: int, qty: int) -> None:
    app.selectDenomination(cents)
    for digit in str(qty):
        app.key(digit)
    app.applyDenomination()


def _visible_buttons(root: QQuickItem) -> list[QQuickItem]:
    found: list[QQuickItem] = []

    def walk(item: QQuickItem) -> None:
        if not item.isVisible() or item.opacity() == 0:
            return
        if item.property("tapped") is not None and item.width() > 0 and item.height() > 0:
            found.append(item)
            return
        for child in item.childItems():
            walk(child)

    walk(root)
    return found


def test_denomination_counter_ui_mode_switching_zero_drawer_and_layout(qshop: ScreenHarness) -> None:
    app = qshop.app
    qshop.admin("close")
    # Default mode is lump_sum; save a lump-sum count first
    assert app.view["close"]["mode"] == "lump_sum"
    _type_and_save_count(app, "100.00")
    assert app.view["close"]["counted"] == "$100.00"
    assert app.view["close"]["canFinish"] is True
    qshop.clear()

    # Switching to denomination mode must not overwrite the already saved count
    qshop.tap("Count bills & coins")
    assert app.view["close"]["mode"] == "denominations"
    assert app.view["close"]["counted"] == "$100.00"
    assert app.view["close"]["denominationTotal"] == "$0.00"
    assert app.view["close"]["canSave"] is True
    assert app.view["close"]["canFinish"] is True
    qshop.clear()

    # Every visible button on the denomination grid meets the 48x48 touch target floor
    root = qshop.view.rootObject()
    assert root is not None
    for btn in _visible_buttons(root):
        assert btn.width() >= 48 and btn.height() >= 48, (btn.property("text"), btn.width(), btn.height())

    # Saving a zero-dollar drawer with all counts at zero is valid
    qshop.tap("Save count")
    assert app.view["close"]["counted"] == "$0.00"
    assert app.view["close"]["canFinish"] is True

    # Tap a denomination tile (25c) and type 80 quarters on the integer keypad (decimal rejected)
    qshop.tap("25c")
    assert app.view["close"]["editingDenomination"] == 25
    qshop.press("80")
    app.key(".")
    assert app.view["close"]["editingCount"] == "80"
    assert app.view["close"]["editingSubtotal"] == "$20.00"
    qshop.clear()
    for btn in _visible_buttons(root):
        assert btn.width() >= 48 and btn.height() >= 48, (btn.property("text"), btn.width(), btn.height())
    qshop.tap("Set")
    assert app.view["close"]["editingDenomination"] == 0
    assert app.view["close"]["denominationTotal"] == "$20.00"

    # Changing counts after "Save count" without saving again blocks "Finish day"
    assert app.view["close"]["unsaved"] is True
    assert app.view["close"]["canFinish"] is False
    app.finishDay()
    assert app.view["screen"] == "close"
    assert "Save count" in app.view["message"]

    # Cancel editing leaves the count unchanged
    qshop.tap("25c")
    qshop.press("5")
    qshop.tap("Cancel")
    assert app.view["close"]["denominationTotal"] == "$20.00"

    # Clear resets all counts to zero without erasing the saved count
    qshop.tap("Clear")
    assert app.view["close"]["denominationTotal"] == "$0.00"
    assert app.view["close"]["counted"] == "$0.00"
    assert app.view["close"]["unsaved"] is False

    # Build expected demo total ($516.35): $100x2, $50x4, $20x5, $10x1, $5x1, $1x1, 25cx1, 10cx1
    for cents, times in ((10000, 2), (5000, 4), (2000, 5), (1000, 1), (500, 1), (100, 1), (25, 1), (10, 1)):
        _enter_denomination(app, cents, times)
    assert app.view["close"]["denominationTotal"] == "$516.35"
    assert app.view["close"]["denominationStatus"] == "Matches expected"
    assert app.view["close"]["denominationDiff"] == 0
    assert app.view["close"]["unsaved"] is True
    assert app.view["close"]["canFinish"] is False
    qshop.clear()

    # Save count clears unsaved state and re-enables Finish day with the new count
    qshop.tap("Save count")
    assert app.view["close"]["counted"] == "$516.35"
    assert app.view["close"]["hasVariance"] is False
    assert app.view["close"]["unsaved"] is False
    assert app.view["close"]["canFinish"] is True

    # Editing again after saving $516.35 blocks Finish day until saved again
    _enter_denomination(app, 25, 80)
    assert app.view["close"]["unsaved"] is True
    assert app.view["close"]["canFinish"] is False
    app.finishDay()
    assert app.view["screen"] == "close"

    # Restore 25c back to 1 -> matches saved count again, so Finish day succeeds
    _enter_denomination(app, 25, 1)
    assert app.view["close"]["unsaved"] is False
    assert app.view["close"]["canFinish"] is True

    qshop.tap("Finish day")
    assert app.view["screen"] == "close_done"
    done = app.view["closeDone"]
    assert done["counted"] == "$516.35"
    assert "$100 \u00d7 2" in done["denominationSummary"]
    assert "25c \u00d7 1" in done["denominationSummary"]
    qshop.clear()


def test_denomination_persistence_across_restart_and_legacy_null_reprint(tmp_path: Path) -> None:
    printer = ReceiptPrinterSimulator(connected=True)
    app, now = _trial_controller(tmp_path, printer=printer)
    try:
        # Day 1: Lump-sum close (stores NULL denominations, backward compatible)
        app.tap("coffee")
        app.go("pay")
        app.quickCash(0)
        app.acceptCash()
        app.newSale()
        _admin(app, "close")
        _type_and_save_count(app, "2.75")
        app.finishDay()
        assert app.view["screen"] == "close_done"
        assert app.view["closeDone"]["denominations"] == []
        assert app.view["closeDone"]["denominationSummary"] == ""
        raw_day1 = app.till.store.db.execute("SELECT denominations FROM day_close WHERE id = 1").fetchone()
        assert raw_day1 == (None,)
        app.closeDone()

        # Day 2: Count using denominations ($2.75 = $2 x 1 + 50c x 1 + 25c x 1), save count, then restart till
        now[0] += timedelta(days=1)
        app.start("Alex")
        _admin(app, "close")
        app.setCloseMode("denominations")
        _enter_denomination(app, 200, 1)
        _enter_denomination(app, 50, 1)
        _enter_denomination(app, 25, 1)
        app.saveCount()
        assert app.view["close"]["counted"] == "$2.75"
    finally:
        app.till.close()

    # Restart Till & Controller on the same database directory
    till2 = till_for(["--trial", str(tmp_path)])
    assert isinstance(till2, Till)
    till2.store.clock = lambda: now[0].astimezone().isoformat()
    app2 = Controller(till2, printer=printer)
    app2.now = lambda: now[0].timestamp()
    try:
        saved = till2.drawer_count()
        assert saved is not None
        assert saved.counted == 275
        assert saved.denominations == {200: 1, 50: 1, 25: 1}

        app2.start("Alex")
        _admin(app2, "close")
        assert app2.view["close"]["mode"] == "denominations"
        assert app2.view["close"]["counted"] == "$2.75"
        assert app2.view["close"]["denominationTotal"] == "$2.75"
        app2.finishDay()
        assert app2.view["screen"] == "close_done"
        done2 = app2.view["closeDone"]
        assert done2["denominationSummary"] == "$2 \u00d7 1, 50c \u00d7 1, 25c \u00d7 1"

        printer.printed.clear()
        app2.printZReport()
        _wait_bg(lambda: not app2.view["closeDone"]["printing"])
        assert "  $2 x 1  $2.00" in printer.printed[0].lines
        assert "  50c x 1  $0.50" in printer.printed[0].lines
        assert "  25c x 1  $0.25" in printer.printed[0].lines
        app2.closeDone()

        # Verify ReportStore reads both legacy NULL (Day 1) and breakdown (Day 2) closes cleanly
        history = ReportStore(till2.store).close_history()
        assert len(history) == 2
        assert history[0].denominations == {200: 1, 50: 1, 25: 1}
        assert history[1].denominations is None

        # Open historical Day 1 (NULL denominations) and reprint without errors
        _admin(app2, "reports")
        app2.reportTab("closes")
        app2.reportOpenClose(history[1].id)
        assert app2.view["screen"] == "close_done"
        assert app2.view["closeDone"]["denominationSummary"] == ""
        printer.printed.clear()
        app2.printZReport()
        _wait_bg(lambda: not app2.view["closeDone"]["printing"])
        assert printer.printed[0].reprint is True
        assert not any(" x " in line for line in printer.printed[0].lines)
        app2.closeDone()

        # Open historical Day 2 (with denominations) and reprint with breakdown
        app2.reportOpenClose(history[0].id)
        assert app2.view["closeDone"]["denominationSummary"] == "$2 \u00d7 1, 50c \u00d7 1, 25c \u00d7 1"
        printer.printed.clear()
        app2.printZReport()
        _wait_bg(lambda: not app2.view["closeDone"]["printing"])
        assert "  $2 x 1  $2.00" in printer.printed[0].lines
    finally:
        till2.close()


def test_migration_33_upgrades_existing_database_with_day_close(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path, key = tmp_path / "till.db", bytes(range(32))
    prior_version = len(MIGRATIONS) - 1
    with monkeypatch.context() as old:
        old.setattr(database, "MIGRATIONS", MIGRATIONS[:prior_version])
        db = connect(path, key)
        try:
            assert db.execute("PRAGMA user_version").fetchone()[0] == prior_version
            db.execute(
                "INSERT INTO day_close (at, closed_by, opening_float, cash_sales, cash_refunds, top_ups, drops,"
                " expected, counted, last_sale, last_refund, last_event, payouts, last_payout, invoice_cash,"
                " last_invoice_payment, cash_corrections, last_payment_correction)"
                " VALUES ('2026-12-27T18:00:00+00:00', 'Admin', 10000, 5000, 0, 0, 0, 15000, 15000,"
                " 0, 0, 0, 0, 0, 0, 0, 0, 0)"
            )
            db.execute(
                "INSERT INTO setting (name, value) VALUES ('day_close.count', ?)",
                (
                    json.dumps(
                        {
                            "counted": 15000,
                            "since": "2026-12-27T18:00:00+00:00",
                            "last_sale": 0,
                            "last_refund": 0,
                            "last_event": 0,
                            "last_payout": 0,
                            "last_invoice_payment": 0,
                            "last_payment_reversal": 0,
                            "last_payment_correction": 0,
                        }
                    ),
                ),
            )
            db.commit()
        finally:
            db.close()

    upgraded = connect(path, key)
    try:
        assert upgraded.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)
        assert (tmp_path / f"till.db.before-{len(MIGRATIONS)}-from-{prior_version}").exists()

        store = Store(upgraded)
        # Pre-existing drawer_count without denominations loads cleanly
        saved_count = store.drawer_count()
        assert saved_count is not None
        assert saved_count.counted == 15000
        assert saved_count.denominations is None

        # Pre-existing day_close row has NULL denominations and reads back cleanly
        reports = ReportStore(store)
        history = reports.close_history()
        assert len(history) == 1
        assert history[0].counted == 15000
        assert history[0].denominations is None

        # Append-only triggers on day_close remain intact after ALTER TABLE
        with pytest.raises(Exception, match="never changed"):
            upgraded.execute("UPDATE day_close SET counted = 0 WHERE id = 1")
        with pytest.raises(Exception, match="never deleted"):
            upgraded.execute("DELETE FROM day_close WHERE id = 1")

        # Subsequent day close with denomination breakdown persists and reads back
        totals = store.day_totals()
        closed = store.close_day("Admin", totals, totals.opening_float, 2000, denominations={25: 80})
        assert closed.denominations == {25: 80}
        updated_history = reports.close_history()
        assert len(updated_history) == 2
        assert updated_history[0].denominations == {25: 80}
        assert updated_history[1].denominations is None
    finally:
        upgraded.close()
