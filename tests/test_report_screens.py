"""Make, save and export reports through the real screens, off screen."""

from __future__ import annotations

import csv
from datetime import UTC, datetime
from pathlib import Path

import pytest
from PySide6.QtTest import QTest
from trial import open_past_setup
from ui_helpers import enter
from ui_helpers import tap as click_view

from napos.services.access import hash_passcode
from napos.ui import importing
from napos.ui.controller import Controller
from napos.ui.window import make_view

NOON = datetime(2026, 3, 11, 12, 0)  # a Wednesday, by this computer's clock


def _pin_clock(controller: Controller, at: datetime = NOON) -> None:
    ts = at.timestamp()
    iso = at.astimezone(UTC).isoformat(timespec="seconds")
    controller.now = lambda: ts
    controller.till.store.clock = lambda: iso
    controller._reports.first = controller._reports.last = at.date()


def sell(controller: Controller, *keys: str, vouchers: int = 0, cheese: str = "") -> None:
    for key in keys:
        controller.tap(key)
    if cheese:
        controller.tap("cheese")
        for pressed in cheese:
            controller.key(pressed)
        controller.acceptEntry()
    controller.go("pay")
    if vouchers:
        controller.paying.payOther("")
        for _ in range(vouchers - 1):
            controller.paying.voucherStep(1)
        controller.paying.acceptOther()
        controller.payMode("cash")
    if controller.view["screen"] == "pay":
        controller.quickCash(0)
        controller.acceptCash()
    controller.newSale()


def reports(controller: Controller) -> dict:
    return controller.view["reports"]


def wait(controller: Controller) -> None:
    for _ in range(300):
        if not controller._report_busy:
            return
        QTest.qWait(10)
    raise AssertionError("the file was not written")


@pytest.fixture
def screen(app, qt_messages: list[str], monkeypatch, tmp_path):
    monkeypatch.setattr(importing, "_usb_roots", list)
    controller = Controller()
    _pin_clock(controller)
    qt_messages.clear()
    view = make_view(controller)
    view.show()

    def tap(x: int, y: int) -> None:
        click_view(view, x, y, before_ms=30)  # let what was just changed be laid out

    (tmp_path / "Books").mkdir()
    controller.set_import_folder(tmp_path)
    controller.start("Alex")
    yield controller, tap
    view.close()
    errors = [m for m in qt_messages if ".qml" in m]
    assert not errors, errors


def test_a_report_is_made_saved_and_exported_by_touch(screen, tmp_path) -> None:
    controller, tap = screen
    sell(controller, "bread", "bread", "soap", cheese="0.5")
    controller.go("admin_home")
    enter(controller)
    tap(512, 324)  # the Reports tile
    assert controller.view["screen"] == "reports" and reports(controller)["mode"] == "setup"
    tap(131, 510)  # Category
    tap(133, 600)  # without Gross
    tap(384, 244)  # Since last close
    tap(820, 656)  # Save as a new layout
    for letter in "books":
        controller.nameKey(letter)
    controller.nameOk()
    assert [layout["name"] for layout in reports(controller)["layouts"]] == ["Books"]
    tap(80, 180)  # Today
    assert reports(controller)["changed"]
    tap(820, 180)  # the layout again
    assert not reports(controller)["changed"]
    tap(300, 728)  # Show report
    tap(300, 728)
    r = reports(controller)
    assert (r["mode"], r["title"]) == ("table", "Sales by category") and "Gross" not in r["heads"]
    assert [(row["name"], row["cells"][0], row["cells"][-1]) for row in r["rows"]] == [
        ("By weight", "0.5 kg", "$9.50"),
        ("Food", "2", "$13.00"),
        ("Gifts", "1", "$5.99"),
    ]
    assert r["rows"][0]["below"] == "Typed 0.5 kg" and "$426.35" in r["notes"]
    kept = next(line["amount"] for line in r["lines"] if line["label"] == "Taken less given back")
    tap(856, 728)  # Export CSV
    tap(856, 728)
    assert reports(controller)["mode"] == "files"
    tap(300, 248)  # the folder Books, under the row of drives
    assert reports(controller)["files"]["folder"] == str((tmp_path / "Books").resolve())
    controller.reportTab("payouts")  # nothing else can be done meanwhile
    controller.reportChange()
    assert reports(controller)["mode"] == "files"
    tap(820, 632)  # Save here
    tap(820, 632)
    wait(controller)
    assert reports(controller)["mode"] == "table" and controller.view["messageGood"]
    (made,) = (tmp_path / "Books").iterdir()
    assert made.name in controller.view["message"]
    rows = list(csv.reader(made.read_text(encoding="utf-8-sig").splitlines()))
    assert rows[1][0] == "By weight" and ["Taken less given back", kept.lstrip("$")] in rows
    assert ["Layout", "Books"] in rows
    tap(96, 28)  # Back to the report setup
    tap(892, 92)  # Close day
    assert controller.view["screen"] == "close"
    assert controller.view["close"]["sales"] == "$454.85"  # what the demo opens with, and this sale
    assert kept == "$28.50"


def test_a_report_agrees_with_the_day_close_before_and_after_it(screen) -> None:
    controller, tap = screen
    sell(controller, "bread", "jam", "coffee", vouchers=2)
    controller.go("close")
    enter(controller)
    close = controller.view["close"]
    controller.go("reports")
    controller.reportGroup("method")
    controller.reportPeriod("close")
    controller.reportShow()
    rows = {row["name"]: row["cells"] for row in reports(controller)["rows"]}
    assert rows["Town voucher"][1:3] == [
        next(row[way] for row in close["byMethod"] if row["method"] == "Town voucher") for way in ("sales", "refunds")
    ]
    before = reports(controller)
    controller.go("close")
    for pressed in "500":
        controller.key(pressed)
    controller.saveCount()
    controller.finishDay()
    controller.confirmClose()
    controller.closeDone()
    controller.start("Alex")
    sell(controller, "tea")
    controller.go("reports")
    enter(controller)
    controller.reportGroup("method")
    controller.reportPeriod("close")
    assert reports(controller)["canBack"] and not reports(controller)["canForward"]
    tap(156, 356)  # Day closed before
    assert reports(controller)["when"].startswith("Closed ") and not reports(controller)["canBack"]
    controller.reportShow()
    after = reports(controller)
    assert (after["rows"], after["total"], after["lines"]) == (before["rows"], before["total"], before["lines"])
    controller.reportChange()
    tap(460, 356)  # Later
    controller.reportShow()
    assert [row["cells"][3] for row in reports(controller)["rows"]] == ["$10.00"]


def test_claim_sheet_and_payouts_have_their_own_tabs_and_pages(screen) -> None:
    controller, tap = screen
    for _ in range(11):
        sell(controller, "jam", vouchers=1)
    controller.go("reports")
    enter(controller)
    tap(257, 92)  # Voucher claim
    tap(300, 728)
    r = reports(controller)
    assert (r["title"], len(r["rows"]), r["pages"]) == ("Voucher claim sheet", 9, 2)
    assert r["total"]["cells"] == ["", "11", "", "$55.00", "$55.00", "$0.00"]
    tap(410, 728)  # Next
    assert [row["cells"][0] for row in reports(controller)["rows"]] == ["10", "11"]
    tap(96, 28)  # Back to the report setup
    tap(426, 92)  # Payouts
    tap(185, 510)  # Every payout
    tap(300, 728)
    assert reports(controller)["title"] == "Every payout" and reports(controller)["rows"] == []


def test_dates_are_stepped_and_a_layout_is_deleted_only_after_asking(screen) -> None:
    controller, tap = screen
    controller.go("reports")
    enter(controller)
    tap(536, 244)  # Choose dates
    last = reports(controller)["last"]
    tap(156, 360)  # From date button opens inline calendar
    cal = reports(controller)["calendar"]
    assert cal["which"] == "first" and cal["canPrev"] and not cal["canNext"]
    assert any(c["day"] > 0 and not c["enabled"] for c in cal["cells"]) or controller._reports.now().date().day >= 28
    tap(66, 360)  # < month
    assert reports(controller)["calendar"]["canNext"]
    first_enabled = next(c for c in reports(controller)["calendar"]["cells"] if c["enabled"])
    controller.reportPickDate(first_enabled["iso"])
    assert reports(controller)["first"] != last == reports(controller)["last"]
    assert reports(controller)["calendar"] == {}
    tap(156, 360)  # reopen From
    tap(426, 360)  # Today shortcut
    assert reports(controller)["first"] == last and reports(controller)["calendar"] == {}
    for number in range(6):
        controller.reportSaveAs()
        for letter in f"layout {number}":
            controller.nameKey(letter)
        controller.nameOk()
    r = reports(controller)
    assert (r["layoutPage"], r["layoutPages"], r["layout"]) == (1, 2, "Layout 5")
    tap(820, 728)  # Delete this layout
    tap(820, 728)  # twice in a row keeps it
    assert len(controller._reports.layouts) == 6 and not reports(controller)["removing"]
    tap(820, 728)
    tap(820, 584)
    assert len(controller._reports.layouts) == 5 and reports(controller)["layoutPage"] == 0


def test_reports_need_the_passcode_and_lock_again(screen) -> None:
    controller, _ = screen
    controller.go("reports")
    assert controller.view["lock"] and controller.view["screen"] == "sell"
    controller.lockCancel()
    controller.reportShow()
    assert reports(controller) == {}
    controller.go("reports")
    enter(controller)
    controller.reportShow()
    controller.idle()
    controller.reportExport()
    assert controller.view["lock"] and controller.view["reports"] == {}
    enter(controller)
    assert reports(controller)["mode"] == "table"
    controller.reportExport()
    assert reports(controller)["mode"] == "files"


def test_a_folder_that_has_gone_loses_nothing(screen, tmp_path) -> None:
    controller, _ = screen
    controller.go("reports")
    enter(controller)
    controller.reportShow()
    controller.reportExport()
    controller.reportBrowse(str(tmp_path / "Books"))
    (tmp_path / "Books").rmdir()  # the stick was pulled out
    controller.reportSaveHere()
    wait(controller)
    assert reports(controller)["mode"] == "files" and "Not saved" in reports(controller)["files"]["error"]
    controller.reportCancelExport()
    assert reports(controller)["mode"] == "table"


def test_a_trial_keeps_its_layouts_and_reports_after_a_restart(app, tmp_path: Path) -> None:
    for start in range(2):
        till, _ = open_past_setup(tmp_path)
        if not start:
            till.keep([till.admins()[0].__class__("Admin", True, hash_passcode("1234"))])
        controller = Controller(till)
        _pin_clock(controller)
        controller.start("Alex")
        sell(controller, "bread")
        controller.go("reports")
        enter(controller)
        if not start:
            controller.reportSaveAs()
            controller.nameKey("a")
            controller.nameOk()
        controller.reportPick(1)
        controller.reportShow()
        r = reports(controller)
        assert r["rows"][0]["cells"][0] == str(start + 1) and not r["notes"]
        till.close()


def test_sales_by_hour_is_chosen_and_shown_by_touch(screen) -> None:
    controller, tap = screen
    sell(controller, "bread")
    controller.go("reports")
    enter(controller)
    assert [g["key"] for g in reports(controller)["groups"]] == [
        "product",
        "category",
        "supplier",
        "method",
        "day",
        "hour",
        "clerk",
    ]
    tap(471, 510)  # Hour
    assert next(g["key"] for g in reports(controller)["groups"] if g["on"]) == "hour"
    tap(300, 728)  # Show report
    r = reports(controller)
    hour = controller._reports.now().hour
    assert hour == NOON.hour
    assert (r["mode"], r["title"]) == ("table", "Sales by hour")
    assert r["heads"][0] == "Hour"
    assert r["rows"] == [
        {
            "name": f"{hour:02d}:00 - {hour + 1:02d}:00",
            "cells": ["1", "$6.50", "$0.00", "$0.00", "$6.50", "$0.00", "$6.50"],
            "below": "",
        }
    ]
