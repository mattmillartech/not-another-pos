"""Tests for close review confirmation, 18px paged CloseScreen, CloseDoneScreen Z-report, and Day closes history."""

from __future__ import annotations

import csv
import io
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from PySide6.QtCore import QCoreApplication, QPoint, QRectF, Qt, QThread
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest
from test_screen_fit import pay_every_way
from trial import wait_for_passcode
from ui_helpers import ScreenHarness, header_buttons, wait_out_shield

from napos.__main__ import till_for
from napos.data.reports import ReportStore
from napos.devices.printer import REPRINT_MARKER, ReceiptPrinterSimulator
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
