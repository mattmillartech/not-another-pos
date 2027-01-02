"""Tests for close review confirmation, 18px paged CloseScreen, CloseDoneScreen Z-report, and Day closes history."""

from __future__ import annotations

import csv
import io
import logging
from collections.abc import Iterator
from dataclasses import replace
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
from napos.data.corrections import CorrectionStore
from napos.data.reports import ReportStore
from napos.data.store import Store
from napos.devices.base import DeviceError
from napos.devices.printer import REPRINT_MARKER, ReceiptPrinterSimulator
from napos.domain.money import ONE
from napos.domain.sale import Product, Sale
from napos.domain.stored_value import StoredValueSummary
from napos.domain.tax import TaxRate, TaxSettings
from napos.services.day_close import DENOMINATIONS, denomination_total, format_x_report, format_z_report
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

    # Double-tap Finish day coordinates: first tap opens confirmation, second tap hits empty space
    finish_btn = qshop.read("Finish day")
    center = finish_btn.at.center().toPoint()
    qshop.tap_at(center.x(), center.y())
    assert app.view["screen"] == "close"
    assert app.view["close"]["confirming"] is True
    assert app.till.store.db.execute("SELECT count(*) FROM day_close").fetchone() == (0,)
    qshop.clear()
    # Keep editing sits left of Confirm close, and both sit clear of Finish day
    keep_btn = qshop.read("Keep editing")
    confirm_btn = qshop.read("Confirm close")
    assert keep_btn.at.center().x() < confirm_btn.at.center().x()
    assert abs(confirm_btn.at.center().y() - center.y()) > 40

    # Second tap at Finish day's exact location confirms nothing and keeps the dialog open
    qshop.tap_at(center.x(), center.y())
    assert app.view["screen"] == "close"
    assert app.view["close"]["confirming"] is True
    assert app.till.store.db.execute("SELECT count(*) FROM day_close").fetchone() == (0,)

    # Tapping Keep editing cancels and returns to keypad without closing
    qshop.tap("Keep editing")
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
        app.paying.stageCard("Debit")
        app.paying.startCard()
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


def test_denomination_counter_ui_mode_switching_zero_drawer_and_layout(qshop: ScreenHarness) -> None:
    app = qshop.app
    qshop.admin("close")
    # Default mode is lump_sum; save a lump-sum count first
    assert app.view["close"]["mode"] == "lump_sum"
    _type_and_save_count(app, "100.00")
    assert app.view["close"]["counted"] == "$100.00"
    qshop.clear()

    # Switching to denomination mode must not overwrite the already saved count
    qshop.tap("Count bills & coins")
    assert app.view["close"]["mode"] == "denominations"
    assert app.view["close"]["counted"] == "$100.00"
    assert app.view["close"]["denominationTotal"] == "$0.00"
    assert app.view["close"]["canSave"] is True
    qshop.clear()

    # Saving a zero-dollar drawer with all counts at zero is valid
    qshop.tap("Save count")
    assert app.view["close"]["counted"] == "$0.00"

    # Build expected demo total ($516.35): $100x2, $50x4, $20x5, $10x1, $5x1, $1x1, 25cx1, 10cx1
    for cents, times in ((10000, 2), (5000, 4), (2000, 5), (1000, 1), (500, 1), (100, 1), (25, 1), (10, 1)):
        for _ in range(times):
            app.stepDenomination(cents, 1)
    assert app.view["close"]["denominationTotal"] == "$516.35"
    assert app.view["close"]["denominationStatus"] == "Matches expected"
    assert app.view["close"]["denominationDiff"] == 0
    qshop.clear()

    # Clear requires a second tap to reset all counts to zero without erasing the saved count
    qshop.tap("Clear")
    assert app.view["close"]["confirmClear"] is True
    assert app.view["close"]["denominationTotal"] == "$516.35"
    qshop.tap("Confirm clear")
    assert app.view["close"]["denominationTotal"] == "$0.00"
    assert app.view["close"]["counted"] == "$0.00"

    # Re-enter $516.35, save, and finish day -> balanced close opens CloseDoneScreen with breakdown
    for cents, times in ((10000, 2), (5000, 4), (2000, 5), (1000, 1), (500, 1), (100, 1), (25, 1), (10, 1)):
        for _ in range(times):
            app.stepDenomination(cents, 1)
    qshop.tap("Save count")
    assert app.view["close"]["counted"] == "$516.35"
    assert app.view["close"]["hasVariance"] is False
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
        app.stepDenomination(200, 1)
        app.stepDenomination(50, 1)
        app.stepDenomination(25, 1)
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


def _closes(app: Controller) -> int:
    return int(app.till.store.db.execute("SELECT count(*) FROM day_close").fetchone()[0])


def _counting(shop: ScreenHarness) -> Controller:
    shop.admin("close")
    shop.tap("Count bills & coins")
    return shop.app


def test_a_count_is_typed_on_the_keypad(qshop: ScreenHarness) -> None:
    app = _counting(qshop)
    app.stepDenomination(2000, 1)
    qshop.tap("$20 \u00d7 1")
    qshop.clear()
    qshop.tap("8")  # the first digit replaces what was there
    qshop.tap("0")
    assert app.view["close"]["denominationTotal"] == "$1,600.00"
    qshop.tap("\u232b")
    assert app.view["close"]["denominationTotal"] == "$160.00"
    qshop.tap("0")
    qshop.tap("OK")
    qshop.tap("$20 \u00d7 80")  # the rows are back
    qshop.tap("OK")
    assert app.view["entry"] == ""  # none of it went into the lump sum

    app.typeDenomination(1)
    for digit in "99999":  # a fifth digit is more than a drawer holds
        app.denominationKey(digit)
    assert app.view["close"]["typingCount"] == 9999
    app.stepDenomination(1, 1)
    assert app.view["close"]["typingCount"] == 9999
    app.denominationKey(".")  # a count is whole notes and coins
    assert app.view["close"]["typingCount"] == 9999
    app.setCloseMode("lump_sum")
    app.denominationKey("1")
    assert app.view["close"]["typing"] == 0


@pytest.mark.parametrize("mode", ["Lump sum", "Count bills & coins"])
def test_close_count_buttons_are_big_enough_to_touch(qshop: ScreenHarness, mode: str) -> None:
    qshop.admin("close")
    qshop.tap(mode)
    QTest.qWait(50)
    small: list[tuple[str, float, float]] = []
    seen: list[str] = []

    def look(item: QQuickItem) -> None:
        if not item.isVisible():
            return
        if item.metaObject().className().startswith("Btn_"):
            at = item.mapRectToScene(QRectF(0, 0, item.width(), item.height()))
            if at.left() >= 600:
                seen.append(item.property("text"))
                if at.width() < 48 or at.height() < 48:
                    small.append((item.property("text"), at.width(), at.height()))
        for child in item.childItems():
            look(child)

    root = qshop.view.rootObject()
    assert root is not None
    look(root)
    assert "Finish day" in seen
    assert not small
    qshop.clear()


@pytest.mark.parametrize(
    "change",
    [
        [("stepDenomination", 100, 1)],
        [("clearDenominations",), ("clearDenominations",)],
        [("setCloseMode", "lump_sum"), ("key", "7")],
    ],
    ids=["stepped", "cleared", "amount-typed"],
)
def test_a_count_changed_after_saving_stops_the_finish(qshop: ScreenHarness, change: list[tuple]) -> None:
    app = _counting(qshop)
    app.stepDenomination(500, 1)
    app.saveCount()
    for name, *arguments in change:
        getattr(app, name)(*arguments)
    close = app.view["close"]
    assert close["canFinish"] is False
    assert close["canSave"] is True
    assert close["finishReason"] == "The count changed after Save count. Save it again."
    app.finishDay()
    app.confirmClose()
    assert app.view["screen"] == "close"
    assert _closes(app) == 0
    qshop.clear()

    app.setCloseMode("denominations")
    app.saveCount()  # saved again, it is what the day closes with
    assert app.view["close"]["canFinish"] is True


def test_switching_modes_scopes_unsaved_state_to_active_tab(qshop: ScreenHarness) -> None:
    qshop.admin("close")
    app = qshop.app
    # Save a count in Lump sum
    for digit in "150":
        app.key(digit)
    app.saveCount()
    assert app.view["close"]["counted"] == "$150.00"
    assert app.view["close"]["canFinish"] is True

    # Switch to Count bills & coins and edit a denomination without saving
    qshop.tap("Count bills & coins")
    app.stepDenomination(2000, 2)
    assert app.view["close"]["unsaved"] is True
    assert app.view["close"]["canSave"] is True
    assert app.view["close"]["canFinish"] is False
    assert app.view["close"]["finishReason"] == "The count changed after Save count. Save it again."

    # Return to Lump sum: saved count is shown and Finish day stays enabled
    qshop.tap("Lump sum")
    QTest.qWait(50)
    close = app.view["close"]
    assert close["mode"] == "lump_sum"
    assert close["unsaved"] is False
    assert close["canFinish"] is True
    root = qshop.view.rootObject()
    assert root is not None
    readout = root.findChild(QQuickItem, "closeKeypadReadout")
    assert readout is not None
    assert readout.property("text") == "$150.00"

    # Switching back to Count bills & coins still flags the unsaved denomination edits
    qshop.tap("Count bills & coins")
    assert app.view["close"]["unsaved"] is True
    assert app.view["close"]["canFinish"] is False
    assert app.view["close"]["canSave"] is True
    qshop.clear()


def test_denomination_row_cancel_restores_prior_count_and_disables_clear(qshop: ScreenHarness) -> None:
    app = _counting(qshop)
    app.stepDenomination(2000, 3)  # $60.00
    app.saveCount()
    assert app.view["close"]["canFinish"] is True

    qshop.tap("$20 \u00d7 3")
    QTest.qWait(50)
    assert app.view["close"]["typing"] == 2000

    root = qshop.view.rootObject()
    assert root is not None
    clear_btn = root.findChild(QQuickItem, "clearDenominationsBtn")
    assert clear_btn is not None
    assert clear_btn.property("enabled") is False

    # Programmatic clear while typing is also ignored
    app.clearDenominations()
    assert app.view["close"]["confirmClear"] is False

    qshop.tap("9")
    qshop.tap("9")
    assert app.view["close"]["typingCount"] == 99
    assert app.view["close"]["unsaved"] is True

    qshop.tap("Cancel")
    QTest.qWait(50)
    close = app.view["close"]
    assert close["typing"] == 0
    assert close["denominationTotal"] == "$60.00"
    assert close["unsaved"] is False
    assert close["canFinish"] is True
    assert clear_btn.property("enabled") is True
    qshop.clear()


def test_clear_denominations_requires_confirm_tap_and_resets_on_other_actions(qshop: ScreenHarness) -> None:
    app = _counting(qshop)
    app.stepDenomination(10000, 1)
    app.stepDenomination(2000, 2)
    assert app.view["close"]["denominationTotal"] == "$140.00"

    # First tap arms confirmation without clearing
    qshop.tap("Clear")
    QTest.qWait(50)
    assert app.view["close"]["confirmClear"] is True
    assert app.view["close"]["denominationTotal"] == "$140.00"

    # Any other denomination action resets pending confirmation
    app.stepDenomination(500, 1)
    assert app.view["close"]["confirmClear"] is False
    assert app.view["close"]["denominationTotal"] == "$145.00"

    # First tap arms again, second tap clears all 12 rows
    qshop.tap("Clear")
    QTest.qWait(50)
    assert app.view["close"]["confirmClear"] is True
    qshop.tap("Confirm clear")
    QTest.qWait(50)
    close = app.view["close"]
    assert close["confirmClear"] is False
    assert close["denominationTotal"] == "$0.00"
    assert close["hasDenominations"] is False
    assert all(row["count"] == 0 for row in close["denominations"])
    qshop.clear()


def test_close_done_renders_all_twelve_denominations_without_truncation(qshop: ScreenHarness) -> None:
    app = _counting(qshop)
    for idx, row in enumerate(app.view["close"]["denominations"], start=1):
        app.stepDenomination(row["cents"], idx)
    app.saveCount()
    app.finishDay()
    if app.view["close"]["confirming"]:
        app.confirmClose()
    assert app.view["screen"] == "close_done"
    QTest.qWait(50)

    root = qshop.view.rootObject()
    assert root is not None
    summary = root.findChild(QQuickItem, "closeDoneDenominationSummary")
    scroll = root.findChild(QQuickItem, "closeDoneDenominationScroll")
    assert summary is not None
    assert scroll is not None
    assert summary.property("truncated") is False
    original = summary.property("text")
    summary.setProperty("text", "Cash breakdown " * 100)
    QTest.qWait(50)
    qshop.tap("Cash down")
    assert scroll.property("contentY") > 0
    qshop.tap("Cash up")
    assert scroll.property("contentY") == pytest.approx(0.0)
    summary.setProperty("text", original)
    text = summary.property("text")
    for label in ("$100", "$50", "$20", "$10", "$5", "$2", "$1", "50c", "25c", "10c", "5c", "1c"):
        assert f"{label} \u00d7 " in text
    qshop.clear()


def test_a_count_changed_while_confirming_is_not_closed_over(qshop: ScreenHarness) -> None:
    app = _counting(qshop)
    app.stepDenomination(500, 1)
    app.saveCount()
    app.finishDay()  # $5.00 is not what is expected, so it asks
    assert app.view["close"]["confirming"] is True
    app.stepDenomination(500, 1)
    app.confirmClose()
    assert _closes(app) == 0
    app.stepDenomination(500, -1)  # back to what was saved
    assert app.view["close"]["canFinish"] is True and app.view["close"]["confirming"] is False
    app.finishDay()
    app.confirmClose()
    assert _closes(app) == 1


def test_a_day_close_from_before_denominations_survives_the_upgrade(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path, key = tmp_path / "till.db", bytes(range(32))
    with monkeypatch.context() as old:
        old.setattr(database, "MIGRATIONS", database.MIGRATIONS[:32])
        db = database.connect(path, key)
        db.execute(
            "INSERT INTO day_close (at, closed_by, opening_float, cash_sales, cash_refunds, top_ups, drops,"
            " expected, counted, last_sale, last_refund, last_event)"
            " VALUES ('2026-01-05T18:00:00+00:00', 'Admin', 100, 250, 0, 0, 0, 350, 340, 0, 0, 0)"
        )
        before = db.execute("SELECT * FROM day_close").fetchall()
        db.close()
    db = database.connect(path, key)
    try:
        assert db.execute("PRAGMA user_version").fetchone()[0] == len(database.MIGRATIONS)
        assert db.execute("SELECT * FROM day_close").fetchall() == [(*before[0], None, 0)]
        record = ReportStore(Store(db)).close_record(1)
        assert record is not None and record.counted == 340 and record.denominations is None
        for change in ("UPDATE day_close SET counted = 0", "DELETE FROM day_close"):
            with pytest.raises(Exception, match=r"never (changed|deleted)"):
                db.execute(change)
    finally:
        db.close()


def test_admin_home_last_close_and_lazy_closes_export(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app, _ = _trial_controller(tmp_path)
    try:
        # Admin Home should not call ReportStore.close_history() when rendering.
        def forbid_full_history(self, *args, **kwargs):
            raise AssertionError("Admin Home must use last_close_at(), not close_history()")

        with monkeypatch.context() as patch:
            patch.setattr(ReportStore, "close_history", forbid_full_history)
            _admin(app, "admin_home")
            assert app.view["adminHome"]["reports"] == "Not closed yet"

        # Record a close and verify Admin Home updates using last_close_at().
        _admin(app, "close")
        _type_and_save_count(app, "0.00")
        app.finishDay()
        app.closeDone()

        app.start("Alex")
        with monkeypatch.context() as patch:
            patch.setattr(ReportStore, "close_history", forbid_full_history)
            _admin(app, "admin_home")
            assert app.view["adminHome"]["reports"] == "Last close Dec 27"

        # In Reports -> Sales setup mode, can_export is False so reportExport() does nothing.
        _admin(app, "reports")
        assert app._reports.table is None
        assert app._reports.can_export is False
        app.reportExport()
        assert app.view["reports"]["mode"] == "setup"

        # In Reports -> Day closes, table stays None while can_export is True and export works.
        app.reportTab("closes")
        assert app._reports.table is None
        assert app._reports.can_export is True
        export_dir = tmp_path / "exports"
        export_dir.mkdir()
        app.set_import_folder(export_dir)
        app.reportExport()
        assert app.view["reports"]["mode"] == "files"
        app.reportSaveHere()
        _wait_bg(lambda: not app._report_busy and app.view["reports"]["mode"] == "closes")
        assert len(list(export_dir.glob("day-closes-*.csv"))) == 1
    finally:
        app.till.close()


def _cash_sale(app: Controller, checkout: str, *items: Product, gift_card: tuple[int, str] | None = None) -> int:
    sale = Sale()
    for item in items:
        sale.add(item)
    if gift_card is not None:
        amount, code = gift_card
        sale.add_gift_card(amount, code)
    sale.pay_cash(sale.due)
    return app.till.complete(checkout, "Alex", sale)


def _cash_refund_all(app: Controller, checkout: str, sale_number: int) -> None:
    receipt = app.till.store.sale_receipt(sale_number)
    assert receipt is not None
    quantities = [ONE for _ in receipt.lines]
    quote = app.till.store.quotes(sale_number, quantities)[0]
    app.till.refund(checkout, sale_number, "Alex", "Returned", quote, frozenset(), False)


def _close_and_reopen_latest(
    app: Controller, printer: ReceiptPrinterSimulator, counted: str
) -> tuple[dict, tuple[str, ...], dict, tuple[str, ...]]:
    _admin(app, "close")
    _type_and_save_count(app, counted)
    app.finishDay()
    assert app.view["screen"] == "close_done"
    live_done = dict(app.view["closeDone"])
    printer.printed.clear()
    app.printZReport()
    _wait_bg(lambda: not app.view["closeDone"]["printing"])
    live_lines = printer.printed[-1].lines
    app.closeDone()

    app.start("Alex")
    _admin(app, "reports")
    app.reportTab("closes")
    close_id = app.view["reports"]["rows"][0]["id"]
    app.reportOpenClose(close_id)
    assert app.view["screen"] == "close_done"
    hist_done = dict(app.view["closeDone"])
    printer.printed.clear()
    app.printZReport()
    _wait_bg(lambda: not app.view["closeDone"]["printing"])
    hist_lines = printer.printed[-1].lines
    return live_done, live_lines, hist_done, hist_lines


def test_historical_z_report_excludes_refunded_gift_card_from_total_refunds(tmp_path: Path) -> None:
    printer = ReceiptPrinterSimulator(connected=True)
    app, _ = _trial_controller(tmp_path, printer=printer)
    try:
        # Scenario 1: Sell a $30.00 gift card and a $12.00 item for cash, then refund the gift card for cash.
        card_sale = _cash_sale(app, "gc-1", gift_card=(3000, "GC-3000-1001"))
        _cash_sale(app, "item-1", Product("mug", "Ceramic Mug", 1200, "Goods"))
        _cash_refund_all(app, "gc-ref-1", card_sale)

        live_done, live_lines, hist_done, hist_lines = _close_and_reopen_latest(app, printer, "12.00")

        assert live_done["totalSales"] == "$12.00"
        assert live_done["totalRefunds"] == "$0.00"
        assert hist_done["totalSales"] == "$12.00"
        assert hist_done["totalRefunds"] == "$0.00"
        assert "Total  Sales $12.00  Ref $0.00" in live_lines
        assert "Total  Sales $12.00  Ref $0.00" in hist_lines
        assert "Card sales refunded  $30.00" in hist_lines
        assert hist_lines[0] == REPRINT_MARKER
    finally:
        app.till.close()


def test_historical_z_report_subtracts_only_gift_card_refunds_when_mixed_with_merchandise(tmp_path: Path) -> None:
    printer = ReceiptPrinterSimulator(connected=True)
    app, _ = _trial_controller(tmp_path, printer=printer)
    try:
        # Scenario 2: Refund both a $40.00 gift card and a $15.00 item for cash on the same day.
        card_sale = _cash_sale(app, "gc-2", gift_card=(4000, "GC-4000-2002"))
        item_sale = _cash_sale(app, "item-2", Product("bowl", "Ceramic Bowl", 1500, "Goods"))
        _cash_refund_all(app, "gc-ref-2", card_sale)
        _cash_refund_all(app, "item-ref-2", item_sale)

        live_done, live_lines, hist_done, hist_lines = _close_and_reopen_latest(app, printer, "0.00")

        assert live_done["totalSales"] == "$15.00"
        assert live_done["totalRefunds"] == "$15.00"
        assert hist_done["totalSales"] == "$15.00"
        assert hist_done["totalRefunds"] == "$15.00"
        assert {row["method"]: row["refunds"] for row in hist_done["byMethod"]} == {"Cash": "$55.00"}
        assert hist_done["refunds"] == "$55.00"
        assert "Cash  Sales $55.00  Ref $55.00" in hist_lines
        assert "Total  Sales $15.00  Ref $15.00" in live_lines
        assert "Total  Sales $15.00  Ref $15.00" in hist_lines
        assert "Cash refunds  $55.00" in hist_lines
        assert "Card sales refunded  $40.00" in hist_lines
    finally:
        app.till.close()


def test_historical_z_report_keeps_merchandise_refunds_without_gift_card_activity(tmp_path: Path) -> None:
    printer = ReceiptPrinterSimulator(connected=True)
    app, _ = _trial_controller(tmp_path, printer=printer)
    try:
        # Scenario 3: Close a day with a $20.00 merchandise refund and zero gift card refunds.
        item_sale = _cash_sale(app, "item-3", Product("plate", "Dinner Plate", 2000, "Goods"))
        _cash_refund_all(app, "item-ref-3", item_sale)

        live_done, live_lines, hist_done, hist_lines = _close_and_reopen_latest(app, printer, "0.00")

        assert live_done["totalRefunds"] == "$20.00"
        assert hist_done["totalRefunds"] == "$20.00"
        assert "Total  Sales $20.00  Ref $20.00" in live_lines
        assert "Total  Sales $20.00  Ref $20.00" in hist_lines
        assert not any("Card sales refunded" in line for line in hist_lines)
    finally:
        app.till.close()


def test_report_save_here_closes_emits_busy_before_csv_and_avoids_main_db_on_worker(
    qt_app: QGuiApplication, monkeypatch, tmp_path: Path
) -> None:
    import threading

    from napos.services import reports as reports_svc

    assert qt_app
    till_dir = tmp_path / "till"
    export_dir = tmp_path / "exports"
    export_dir.mkdir()
    app, _now = _trial_controller(till_dir)
    csv_started = threading.Event()
    csv_release = threading.Event()
    try:
        assert app.till.backups is not None
        # Record a day close so Day closes history has a row
        _admin(app, "close")
        _type_and_save_count(app, "0.00")
        app.finishDay()
        app.confirmClose()
        assert app.view["screen"] == "close_done"
        app.closeDone()

        _admin(app, "reports")
        app.reportTab("closes")
        expected_name, expected_csv = app._reports.export()

        app.set_import_folder(export_dir)
        app.reportExport()
        assert app.view["reports"]["mode"] == "files"

        main_thread = threading.get_ident()
        busy_emitted_before_csv: list[bool] = []
        csv_threads: list[int] = []
        original_export_csv = reports_svc.export_csv

        def on_changed() -> None:
            if not csv_started.is_set():
                files = app.view["reports"].get("files") or {}
                if files.get("busy") is True:
                    busy_emitted_before_csv.append(True)

        app.changed.connect(on_changed)

        def slow_export_csv(table, about) -> str:
            csv_threads.append(threading.get_ident())
            csv_started.set()
            csv_release.wait(timeout=5)
            return original_export_csv(table, about)

        def forbid_main_db(*args, **kwargs):
            raise AssertionError("worker must not touch till.store.db on file-backed till")

        monkeypatch.setattr(reports_svc, "export_csv", slow_export_csv)
        monkeypatch.setattr(app._reports.book, "close_history", forbid_main_db)

        app.reportSaveHere()
        assert csv_started.wait(timeout=3)
        assert busy_emitted_before_csv == [True]
        assert len(csv_threads) == 1
        assert csv_threads[0] != main_thread
        assert app.view["reports"]["files"]["busy"] is True

        csv_release.set()
        _wait_bg(lambda: not app._report_busy and app.view["reports"]["mode"] == "closes")
        exported = export_dir / expected_name
        assert exported.exists()
        assert exported.read_bytes() == expected_csv.encode("utf-8-sig")
    finally:
        csv_release.set()
        app.close()
        app.till.close()


def test_report_save_here_demo_in_memory_and_error_handling(
    qt_app: QGuiApplication, monkeypatch, tmp_path: Path
) -> None:
    import threading

    from napos.services import reports as reports_svc

    assert qt_app
    now = datetime(2026, 12, 27, 13, 0)
    app = Controller()
    app.now = lambda: now.timestamp()
    try:
        assert app.till.backups is None
        app.start("Alex")
        _admin(app, "reports")

        main_thread = threading.get_ident()
        csv_threads: list[int] = []
        original_export_csv = reports_svc.export_csv

        def track_export_csv(table, about) -> str:
            csv_threads.append(threading.get_ident())
            return original_export_csv(table, about)

        monkeypatch.setattr(reports_svc, "export_csv", track_export_csv)

        # 1. Demo SALES report exports off-thread with identical CSV bytes
        sales_dir = tmp_path / "sales"
        sales_dir.mkdir()
        app.reportShow()
        expected_sales_name, expected_sales_csv = app._reports.export()
        csv_threads.clear()
        app.set_import_folder(sales_dir)
        app.reportExport()
        app.reportSaveHere()
        _wait_bg(lambda: not app._report_busy and app.view["reports"]["mode"] == "table")
        assert (sales_dir / expected_sales_name).read_bytes() == expected_sales_csv.encode("utf-8-sig")
        assert len(csv_threads) == 1
        assert csv_threads[0] != main_thread

        # 2. Demo CLOSES report snapshots rows on UI thread and exports off-thread with identical bytes
        closes_dir = tmp_path / "closes"
        closes_dir.mkdir()
        app.reportTab("closes")
        expected_closes_name, expected_closes_csv = app._reports.export()
        csv_threads.clear()
        app.set_import_folder(closes_dir)
        app.reportExport()
        app.reportSaveHere()
        _wait_bg(lambda: not app._report_busy and app.view["reports"]["mode"] == "closes")
        assert (closes_dir / expected_closes_name).read_bytes() == expected_closes_csv.encode("utf-8-sig")
        assert len(csv_threads) == 1
        assert csv_threads[0] != main_thread

        # 3. Off-thread error clears busy, displays error, and keeps picker open
        def fail_export_csv(table, about) -> str:
            raise RuntimeError("boom during report csv")

        monkeypatch.setattr(reports_svc, "export_csv", fail_export_csv)
        app.reportExport()
        app.reportSaveHere()
        _wait_bg(lambda: not app._report_busy and bool(app.view["reports"]["files"]["error"]))
        assert app.view["reports"]["mode"] == "files"
        assert app.view["reports"]["files"]["busy"] is False
        assert "boom during report csv" in app.view["reports"]["files"]["error"]
    finally:
        app.close()


def test_format_x_report_contents_and_edge_cases() -> None:
    sv = StoredValueSummary(issued=2500, reloaded=1000, redeemed=1500, outstanding=2000)
    lines = format_x_report(
        shop="Corner Shop",
        when="Dec 29, 2026  \u00b7  12:30",
        by_method=[("Cash", 42635, 1250), ("Debit", 31800, 0)],
        total_sales=74435,
        total_refunds=1250,
        tax_net=5210,
        opening_float=15000,
        cash_sales=42635,
        invoice_cash=2000,
        top_ups=5000,
        cash_refunds=1250,
        payouts=6000,
        drops=10000,
        expected=47385,
        invoices_paid="Cash $20.00",
        cash_corrections=-500,
        corrections="Payments corrected: Cash -$5.00, Debit +$5.00",
        stored_value=sv,
        parked_count=2,
        trial=True,
    )
    assert lines[0] == "TRIAL: not a real close"
    assert "Corner Shop" in lines
    assert "X-REPORT (MID-DAY SNAPSHOT - NOT CLOSED)" in lines
    assert "Dec 29, 2026  \u00b7  12:30" in lines
    assert "Cash  Sales $426.35  Ref $12.50" in lines
    assert "Debit  Sales $318.00  Ref $0.00" in lines
    assert "Total  Sales $744.35  Ref $12.50" in lines
    assert "Net tax  $52.10" in lines
    assert "Invoices paid: Cash $20.00" in lines
    assert "Payments corrected: Cash -$5.00, Debit +$5.00" in lines
    assert "Invoices paid in cash  $20.00" in lines
    assert "Cash corrections  -$5.00" in lines
    assert "Cash payouts  $60.00" in lines
    assert "Expected in drawer  $473.85" in lines
    assert "Gift cards & store credit" in lines
    assert "Issued  $25.00" in lines
    assert "Reloaded  $10.00" in lines
    assert "Redeemed  $15.00" in lines
    assert "Outstanding liability  $20.00" in lines
    assert "2 parked baskets held" in lines

    # Closing-only fields must be omitted
    for forbidden in ("Closed by", "Counted", "Difference", "Next opening float", "Z-REPORT"):
        assert not any(forbidden in line for line in lines), (forbidden, lines)

    # Zero-sales open day and negative net tax
    empty = format_x_report(
        shop="Corner Shop",
        when="Dec 29, 2026  \u00b7  08:05",
        by_method=[],
        total_sales=0,
        total_refunds=0,
        tax_net=-125,
        opening_float=15000,
        cash_sales=0,
        invoice_cash=0,
        top_ups=0,
        cash_refunds=0,
        payouts=0,
        drops=0,
        expected=15000,
        trial=False,
    )
    assert "TRIAL: not a real close" not in empty
    assert "No sales or refunds" in empty
    assert "Net tax  -$1.25" in empty
    assert "Expected in drawer  $150.00" in empty


def test_day_totals_open_day_net_tax(tmp_path: Path) -> None:
    app, _ = _trial_controller(tmp_path, printer=ReceiptPrinterSimulator(connected=True))
    try:
        # Enable 10% tax (1000 basis points, tax-excluded)
        tax = TaxSettings(enabled=True, included=False, rates=(TaxRate("std", "Tax", 1000),), default="std")
        app.till.set_tax(tax)
        app.sale.tax = tax

        # Zero-sales open day starts at 0 net tax
        assert app.till.day_totals().tax_net == 0

        # Sell two coffees in two sales ($2.75 each -> $0.28 tax each)
        for _ in range(2):
            app.tap("coffee")
            app.go("pay")
            app.quickCash(0)
            app.acceptCash()
            app.newSale()

        totals_after_sale = app.till.day_totals()
        sale_tax = app.till.store.db.execute("SELECT sum(tax) FROM sale_line").fetchone()[0]
        assert sale_tax == 56
        assert totals_after_sale.tax_net == sale_tax

        # Refund sale 1 -> net tax decreases by refund_line.tax
        _cash_refund_all(app, "x-tax-ref-1", 1)

        totals_after_refund = app.till.day_totals()
        refund_tax = app.till.store.db.execute("SELECT sum(tax) FROM refund_line").fetchone()[0]
        assert refund_tax == 28
        assert totals_after_refund.tax_net == sale_tax - refund_tax

        # Close day -> next open day resets net tax to 0
        _admin(app, "close")
        expected = app.view["close"]["expected"].strip("$").replace(",", "")
        _type_and_save_count(app, expected)
        app.finishDay()
        app.closeDone()
        assert app.till.day_totals().tax_net == 0
    finally:
        app.till.close()


@pytest.mark.parametrize("later_error", ["", "Count could not be saved."])
def test_print_x_report_off_thread_non_closing_and_preserves_counts(
    qt_app: QGuiApplication, monkeypatch, tmp_path: Path, later_error: str
) -> None:
    import threading

    assert qt_app
    printer = ReceiptPrinterSimulator(connected=True)
    app, _ = _trial_controller(tmp_path, printer=printer)
    app._simulated = False
    started = threading.Event()
    release = threading.Event()
    print_threads: list[int] = []
    main_thread = threading.get_ident()
    original_print = printer.print_receipt

    def slow_print(lines, *, reprint=False):
        print_threads.append(threading.get_ident())
        started.set()
        release.wait(timeout=5)
        original_print(lines, reprint=reprint)

    try:
        tax = TaxSettings(enabled=True, included=False, rates=(TaxRate("std", "Tax", 1000),), default="std")
        app.till.set_tax(tax)
        app.sale.tax = tax

        app.tap("coffee")
        app.go("pay")
        app.quickCash(0)
        app.acceptCash()
        app.newSale()
        _wait_bg(lambda: len(printer.printed) >= 1)

        _admin(app, "close")
        # Type an unsaved drawer count before printing X-report
        for ch in "12.34":
            app.key(ch)
        assert app.view["entry"] == "12.34"
        assert app.view["close"]["canPrint"] is True
        assert app.view["close"]["printingXReport"] is False

        with monkeypatch.context() as pending:
            pending.setattr(app, "_unfinished", lambda: True)
            app.printXReport()
            assert "unfinished checkout" in app.view["message"]
            assert not app.view["close"]["printingXReport"]
            assert app.view["entry"] == "12.34"

        printer.printed.clear()
        with monkeypatch.context() as stale:
            stale.setattr(app.till, "day_totals_current", lambda: False)
            app.printXReport()
            assert "Could not read current totals" in app.view["message"]
            assert not app.view["close"]["printingXReport"]
            assert not printer.printed

        monkeypatch.setattr(printer, "print_receipt", slow_print)
        app.printXReport()
        assert started.wait(timeout=3)
        assert app.view["close"]["printingXReport"] is True
        assert len(print_threads) == 1
        assert print_threads[0] != main_thread
        if later_error:
            app._emit(later_error)

        release.set()
        _wait_bg(lambda: not app.view["close"]["printingXReport"])

        assert len(printer.printed) == 1
        slip = printer.printed[0]
        assert slip.reprint is False
        assert REPRINT_MARKER not in slip.lines
        assert any("X-REPORT (MID-DAY SNAPSHOT - NOT CLOSED)" in line for line in slip.lines)
        assert any("Net tax  $0.28" in line for line in slip.lines)
        assert any("Expected in drawer  $3.03" in line for line in slip.lines)
        assert not any("Closed by" in line for line in slip.lines)
        assert not any("Counted" in line for line in slip.lines)
        assert not any("Next opening float" in line for line in slip.lines)

        # Must not close the day, sign out, or clear unsaved entry
        assert app.till.store.db.execute("SELECT count(*) FROM day_close").fetchone() == (0,)
        assert app.view["screen"] == "close"
        assert app.view["clerk"] == "Alex"
        assert app.view["entry"] == "12.34"
        assert app.view["message"] == (later_error or "X-report printed.")
        assert app.view["messageGood"] == (not later_error)
    finally:
        release.set()
        app.close()
        app.till.close()


def test_print_x_report_error_preserves_unsaved_count_and_no_printer_hides_button(
    qt_app: QGuiApplication, monkeypatch, tmp_path: Path
) -> None:
    assert qt_app
    printer = ReceiptPrinterSimulator(connected=True)
    app, _ = _trial_controller(tmp_path, printer=printer)

    def fail_print(lines, *, reprint=False):
        raise DeviceError("The printer is out of paper.", code="printer_paper")

    monkeypatch.setattr(printer, "print_receipt", fail_print)
    try:
        _admin(app, "close")
        for ch in "45.67":
            app.key(ch)
        assert app.view["entry"] == "45.67"

        app.printXReport()
        _wait_bg(lambda: not app.view["close"]["printingXReport"])
        assert app.view["screen"] == "close"
        assert app.view["clerk"] == "Alex"
        assert app.view["entry"] == "45.67"
        assert app.view["message"] == "The printer is out of paper."
        assert app.view["messageGood"] is False
        assert app.till.store.db.execute("SELECT count(*) FROM day_close").fetchone() == (0,)

        # Without a configured printer, canPrint is False and printXReport is a no-op
        app.printer = None
        app._emit()
        assert app.view["close"]["canPrint"] is False
        app.printXReport()
        assert app.view["close"]["printingXReport"] is False
    finally:
        app.close()
        app.till.close()


def test_close_screen_x_report_button_visibility_and_layout_1024x768(qshop: ScreenHarness) -> None:
    app = qshop.app
    # Make a cash sale and correct its payment so "Payments corrected" is also visible
    app.tap("coffee")
    app.go("pay")
    app.quickCash(0)
    app.acceptCash()
    app.newSale()
    book = CorrectionStore(app.till.store)
    book.correct("x-corr-1", 1, book.standing(1)[0], "Debit", "Wrong tender", "Alex", "Admin")
    app.till.saved()

    # Hidden when no printer is configured
    app.printer = None
    qshop.admin("close")
    assert app.view["close"]["canPrint"] is False
    qshop.clear()
    shown_without_printer = [word.text for word in qshop.words()]
    assert "Print X-report" not in shown_without_printer

    # Visible beside "Payments corrected" when printer is configured, with no overlap on 1024x768
    printer = ReceiptPrinterSimulator(connected=True)
    app.printer = printer
    app._simulated = True
    app._emit()
    qshop.clear()

    x_btn = qshop.read("Print X-report")
    corr_btn = qshop.read("Payments corrected")
    assert x_btn.at.right() < corr_btn.at.left()
    assert corr_btn.at.right() <= 1024
    assert x_btn.at.bottom() <= 768
    assert corr_btn.at.bottom() <= 768

    # Tapping prints X-report without closing the day or leaving CloseScreen
    qshop.tap("Print X-report")
    _wait_bg(lambda: not app.view["close"]["printingXReport"])
    assert len(printer.printed) == 1
    assert any("X-REPORT (MID-DAY SNAPSHOT - NOT CLOSED)" in line for line in printer.printed[0].lines)
    assert app.view["screen"] == "close"
    assert app.till.store.db.execute("SELECT count(*) FROM day_close").fetchone() == (0,)
    assert app.view["message"] == "Simulated X-report sent to printer (demo mode)."
    assert app.view["messageGood"] is True


def test_print_z_report_device_error_and_generic_exception_paths(
    qt_app: QGuiApplication,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    tmp_path: Path,
) -> None:
    assert qt_app
    printer = ReceiptPrinterSimulator(connected=True)
    app, _ = _trial_controller(tmp_path, printer=printer)
    try:
        app.tap("coffee")
        app.go("pay")
        app.quickCash(0)
        app.acceptCash()
        _wait_bg(lambda: not app.view["saved"].get("printing"))
        app.newSale()

        _admin(app, "close")
        _type_and_save_count(app, "2.75")
        app.finishDay()
        assert app.view["screen"] == "close_done"

        def fail_device(lines: tuple[str, ...], *, reprint: bool = False) -> None:
            raise DeviceError("The printer is out of paper.", code="printer_paper")

        monkeypatch.setattr(printer, "print_receipt", fail_device)
        with caplog.at_level(logging.WARNING, logger="napos.ui.controller"):
            app.printZReport()
            _wait_bg(lambda: not app.view["closeDone"]["printing"])

        assert app.view["closeDone"]["printerAlert"] == "The printer is out of paper."
        assert app.view["closeDone"]["printStatus"] == ""
        assert app.view["closeDone"]["reprint"] is False
        assert app.view["message"] == ""
        assert any(
            record.name == "napos.ui.controller" and record.getMessage() == "the Z-report did not print: printer_paper"
            for record in caplog.records
        )

        def fail_generic(lines: tuple[str, ...], *, reprint: bool = False) -> None:
            raise RuntimeError("usb dropped")

        caplog.clear()
        monkeypatch.setattr(printer, "print_receipt", fail_generic)
        with caplog.at_level(logging.WARNING, logger="napos.ui.controller"):
            app.printZReport()
            _wait_bg(lambda: not app.view["closeDone"]["printing"])

        assert app.view["closeDone"]["printerAlert"] == "The Z-report did not print."
        assert app.view["closeDone"]["printStatus"] == ""
        assert app.view["closeDone"]["reprint"] is False
        assert app.view["message"] == ""
        assert any(
            record.name == "napos.ui.controller" and record.getMessage() == "the Z-report did not print: RuntimeError"
            for record in caplog.records
        )
    finally:
        app.close()
        app.till.close()


def test_x_and_z_reports_keep_printer_and_gate_paired_on_reentrant_device_change(
    qt_app: QGuiApplication,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    assert qt_app
    printer_a = ReceiptPrinterSimulator(connected=True)
    printer_b = ReceiptPrinterSimulator(connected=True)
    printer_c = ReceiptPrinterSimulator(connected=True)
    app, _ = _trial_controller(tmp_path, printer=printer_a)
    try:
        app.till.set_devices(replace(app.till.devices, printer="Printer A"))
        app.tap("coffee")
        app.go("pay")
        app.quickCash(0)
        app.acceptCash()
        _wait_bg(lambda: not app.view["saved"].get("printing"))
        app.newSale()

        dispatched: list[tuple[object, object]] = []
        original_send = app._send_receipt

        def record_send(printer, gate, lines, *, reprint=False, barcode="", currency=None):
            dispatched.append((printer, gate))
            return original_send(printer, gate, lines, reprint=reprint, barcode=barcode, currency=currency)

        monkeypatch.setattr(app, "_send_receipt", record_send)

        _admin(app, "close")
        gate_a = app._printer_gate()
        switched_x = False

        def switch_on_x_emit() -> None:
            nonlocal switched_x
            if not switched_x and app._x_report_printing:
                switched_x = True
                app.till.set_devices(replace(app.till.devices, printer="Printer B"))
                app.printer = printer_b

        app.changed.connect(switch_on_x_emit)
        try:
            app.printXReport()
            _wait_bg(lambda: not app._x_report_printing)
        finally:
            app.changed.disconnect(switch_on_x_emit)

        assert switched_x is True
        gate_b = app._printer_gate()
        assert gate_b is not gate_a
        assert dispatched == [(printer_a, gate_a)]

        dispatched.clear()
        _type_and_save_count(app, "2.75")
        app.finishDay()
        assert app.view["screen"] == "close_done"

        switched_z = False

        def switch_on_z_emit() -> None:
            nonlocal switched_z
            if not switched_z and app._close_done.get("printing"):
                switched_z = True
                app.till.set_devices(replace(app.till.devices, printer="Printer C"))
                app.printer = printer_c

        app.changed.connect(switch_on_z_emit)
        try:
            app.printZReport()
            _wait_bg(lambda: not app.view["closeDone"]["printing"])
        finally:
            app.changed.disconnect(switch_on_z_emit)

        assert switched_z is True
        assert app._printer_gate() is not gate_b
        assert dispatched == [(printer_b, gate_b)]
    finally:
        app.close()
        app.till.close()
