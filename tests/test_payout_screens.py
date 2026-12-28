"""Pay workers and suppliers through the real screens, off screen."""

from __future__ import annotations

import os
import threading
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_BACKEND", "software")

from PySide6.QtCore import QPoint, Qt, qInstallMessageHandler
from PySide6.QtGui import QGuiApplication
from PySide6.QtQuick import QQuickItem, QQuickView
from PySide6.QtTest import QTest
from trial import open_past_setup, wait_for_passcode

from napos.devices import CashDrawerSimulator
from napos.ui import importing, paying_out
from napos.ui.controller import Controller, demo_till
from napos.ui.window import make_view

MESSAGES: list[str] = []


def enter(controller: Controller, code: str = "1234") -> None:
    for digit in code:
        controller.lockKey(digit)
    controller.lockOk()
    wait_for_passcode(controller)


def write(controller: Controller, text: str) -> None:
    for letter in text:
        controller.nameKey(letter)
    controller.nameOk()


def press(controller: Controller, text: str) -> None:
    for pressed in text:
        controller.key(pressed)


@pytest.fixture(scope="module")
def app() -> QGuiApplication:
    qInstallMessageHandler(lambda kind, context, text: MESSAGES.append(text))
    return QGuiApplication.instance() or QGuiApplication([])


def shown(controller: Controller):
    MESSAGES.clear()
    view = make_view(controller)
    view.show()
    QTest.qWait(50)

    def tap(x: int, y: int) -> None:
        QTest.qWait(30)  # let what was just changed be laid out
        QTest.mouseClick(view, Qt.MouseButton.LeftButton, pos=QPoint(x, y))
        QTest.qWait(30)

    return view, tap


@pytest.fixture
def screen(app):
    controller = Controller()
    view, tap = shown(controller)
    controller.start("Alex")
    controller.go("payouts")
    enter(controller)
    QTest.qWait(30)
    yield controller, tap
    view.close()
    errors = [m for m in MESSAGES if ".qml" in m]
    assert not errors, errors


def payouts(controller: Controller) -> dict:
    return controller.view["payouts"]


def rows(controller: Controller) -> list[tuple]:
    return controller.till.store.db.execute("SELECT payee, paid, source, reverses FROM payout ORDER BY id").fetchall()


def passcode_by_touch(tap) -> None:
    for x, y in ((400, 412), (512, 412), (624, 412), (400, 332)):  # 1 2 3 4
        tap(x, y)
    tap(624, 492)  # OK


def test_hours_are_paid_by_touch_and_only_once(app) -> None:
    drawer = CashDrawerSimulator()
    controller = Controller(demo_till(drawer))
    view, tap = shown(controller)
    controller.start("Alex")
    controller.go("admin")
    enter(controller)
    QTest.qWait(30)
    tap(595, 92)  # Payouts, after Products, Sales and Invoices
    assert controller.view["screen"] == "payouts" and payouts(controller)["mode"] == "payee"
    tap(230, 156)  # Staff
    tap(150, 316)  # Sam
    assert payouts(controller)["payee"] == "Sam"
    tap(130, 164)  # per hour
    tap(324, 252)  # 7
    tap(324, 492)  # .
    tap(436, 332)  # 5
    p = payouts(controller)
    assert (p["shown"], p["paid"], p["exact"]) == ("7.5 \u00d7 $17.25", "$129.40", "$129.38 before rounding")
    tap(820, 724)  # Review
    tap(820, 724)  # and again: nothing is there now
    assert payouts(controller)["mode"] == "review" and not controller.view["lock"]
    tap(220, 724)  # Pay out
    tap(220, 724)
    assert controller.view["lock"]["message"] == "Pay $129.40 to Sam" and rows(controller) == []
    passcode_by_touch(tap)
    tap(624, 492)  # OK twice
    wait_for_passcode(controller)
    tap(220, 724)
    controller.payoutConfirm()
    assert rows(controller) == [("Sam", 12940, "cash", None)] and drawer.pulses == 1
    done = payouts(controller)["done"]
    assert "$129.40" in done["do"] and "simulated" in done["drawer"]
    tap(512, 676)  # Done
    assert payouts(controller)["mode"] == "payee" and payouts(controller)["payee"] == ""
    view.close()
    assert not [m for m in MESSAGES if ".qml" in m]


def pay(controller: Controller, payee: str, typed: str, rate: int = 0, source: str = "cash") -> None:
    number = next(p.id for p in controller._payout_service.payees.values() if p.name == payee)
    controller.payoutPayee(number)
    controller.payoutRate(rate)
    press(controller, typed)
    controller.payoutFrom(source)
    controller.payoutReview()
    controller.payoutConfirm()


def test_cash_payouts_are_in_the_close_and_make_a_count_stale(screen) -> None:
    controller, _ = screen

    def close() -> dict:
        controller.go("close")
        return controller.view["close"]

    assert (close()["payouts"], close()["expected"]) == ("$60.00", "$516.35")
    press(controller, "516.35")
    controller.saveCount()
    controller.go("payouts")
    pay(controller, "Kit", "20")
    enter(controller, "0000")
    assert controller.view["lock"]["message"] == "Wrong passcode." and not close()["stale"]
    controller.lockCancel()
    controller.go("payouts")
    pay(controller, "Kit", "20", source="other")
    enter(controller)
    assert close()["stale"] and close()["payouts"] == "$60.00"  # ledger moved, drawer cash unchanged
    press(controller, "516.35")
    controller.saveCount()
    assert not close()["stale"]
    controller.go("payouts")
    pay(controller, "Kit", "20")
    enter(controller)
    assert close()["stale"] and (close()["payouts"], close()["expected"]) == ("$80.00", "$496.35")
    press(controller, "496.35")
    controller.saveCount()
    controller.finishDay()
    assert controller.view["screen"] == "close_done"
    controller.closeDone()
    assert "as expected" in controller.view["message"]


def test_a_payout_is_reversed_from_the_history(screen) -> None:
    controller, tap = screen
    pay(controller, "Kit", "33.33")
    enter(controller)
    controller.payoutDone()
    tap(308, 92)  # History
    p = payouts(controller)
    assert [row["paid"] for row in p["rows"]] == ["$33.35"] and p["all"]["cash"] == "$33.35"
    tap(300, 268)  # the payout
    assert payouts(controller)["looking"]["title"] == "Payout 1: Kit"
    tap(820, 648)  # Reverse this payout
    assert payouts(controller)["mode"] == "reverse"
    controller.payoutConfirm()  # no reason yet
    assert not controller.view["lock"]
    tap(820, 142)  # Wrong amount
    tap(220, 724)  # Reverse
    assert controller.view["lock"]["message"] == "Reverse $33.35 paid to Kit"
    passcode_by_touch(tap)
    wait_for_passcode(controller)
    assert rows(controller) == [("Kit", 3335, "cash", None), ("Kit", -3335, "cash", 1)]
    assert "back in the drawer" in payouts(controller)["done"]["do"]
    tap(512, 676)
    p = payouts(controller)
    assert [row["state"] for row in p["rows"]] == ["reverses 1", "reversed"] and p["all"]["paid"] == "$0.00"
    controller.payoutLook(1)
    assert not payouts(controller)["looking"]["canReverse"]
    controller.payoutReverse()
    assert payouts(controller)["mode"] == "history"
    controller.payoutLook(0)
    for unit in ("week", "month", "day"):
        controller.payoutsBy(unit)
        assert len(payouts(controller)["rows"]) == 2
    controller.payoutsBack(1)
    assert payouts(controller)["rows"] == [] and not payouts(controller)["atLatest"]


def test_a_supplier_is_paid_and_the_delivery_counted_once(screen) -> None:
    controller, tap = screen
    jam = controller.products["jam"].stock
    controller.payoutPayee(next(p.id for p in controller._payout_service.payees.values() if "Preserves" in p.name))
    assert payouts(controller)["bringsStock"]
    controller.payoutRate(0)
    press(controller, "48")
    tap(820, 524)  # Stock that came with it
    tap(300, 604)  # Jam
    assert payouts(controller)["stock"]["counting"] == "Jam"
    press(controller, "2.5")
    controller.payoutStockSet()
    assert controller.view["message"] == "Receive whole items."
    controller.key("back")
    controller.key("back")
    controller.key("4")
    tap(264, 604)  # Set
    assert payouts(controller)["stockText"] == "Stock: 1 item" and payouts(controller)["paid"] == "$48.00"
    controller.payoutReview()
    assert payouts(controller)["lines"] == ["Receive now: 24 \u00d7 Jam"]
    controller.payoutChange()
    assert payouts(controller)["paid"] == "$48.00"
    controller.payoutReview()
    controller.payoutConfirm()
    enter(controller)
    controller.payoutDone()
    assert controller.products["jam"].stock == jam + 24000

    # One received at the back door before is linked instead.
    controller.till.receive_stock("honey", 3000)
    controller.payoutPayee(next(p.id for p in controller._payout_service.payees.values() if "Honey" in p.name))
    controller.payoutRate(0)
    press(controller, "9")
    controller.payoutStock()
    controller.payoutStockBy("before")
    (lot,) = payouts(controller)["stock"]["rows"]
    assert lot["name"] == "3 \u00d7 Honey jar"
    controller.payoutStockPick(lot["id"])
    controller.payoutStockDone()
    controller.payoutReview()
    controller.payoutConfirm()
    enter(controller)
    assert controller.products["honey"].stock == 8000
    controller.payoutTab("history")
    controller.payoutLook(2)
    assert {"label": "Stock", "text": "3 \u00d7 Honey jar"} in payouts(controller)["looking"]["rows"]


def test_someone_new_is_added_while_paying_with_a_note(screen) -> None:
    controller, tap = screen
    tap(156, 656)  # Add a payee
    assert controller.view["naming"]["title"] == "Name of the new payee"
    write(controller, "ash")
    assert "already in Pickers" in controller.view["naming"]["message"]
    controller.nameCancel()
    controller.payoutAdd()
    write(controller, "indigo")
    assert payouts(controller)["payee"] == "Indigo" and payouts(controller)["mode"] == "amount"
    controller.payoutRate(2)  # per quart
    press(controller, "12.25")
    controller.payoutNote()
    write(controller, "row four")
    controller.payoutRate(0)  # hours are not dollars, so the number goes
    assert controller.view["entry"] == "" and not payouts(controller)["ready"]
    press(controller, "4.125")
    assert controller.view["entry"] == "4.12"  # money has two decimals
    # What was entered waits while a look is taken elsewhere, and an idle till asks for the passcode again.
    controller.payoutTab("rates")
    controller.payoutTab("pay")
    assert payouts(controller)["paid"] == "$4.10" and payouts(controller)["note"] == "Row four"
    controller.payoutReview()
    controller.payoutConfirm()
    controller.idle()
    enter(controller)
    assert rows(controller) == [] and payouts(controller)["mode"] == "review" and payouts(controller)["ready"]
    controller.payoutConfirm()
    enter(controller)
    assert rows(controller) == [("Indigo", 410, "cash", None)]


def test_more_cash_than_the_drawer_should_hold_is_said_on_the_review(screen) -> None:
    controller, _ = screen
    controller.payoutPayee(1)
    controller.payoutRate(0)
    press(controller, "600")
    controller.payoutReview()
    assert "more than the $516.35 expected" in payouts(controller)["warning"]
    controller.payoutChange()
    controller.payoutFrom("other")
    controller.payoutReview()
    assert "warning" not in payouts(controller)


def test_nothing_happens_without_the_admin(screen) -> None:
    controller, _ = screen
    controller.go("sell")
    controller.payoutPayee(1)
    controller.payoutAdd()
    controller.payoutConfirm()
    assert not controller.view["naming"] and not controller.view["lock"] and rows(controller) == []
    controller.go("payouts")
    assert controller.view["screen"] == "sell" and controller.view["lock"]


def test_a_trial_is_set_up_from_nothing_and_keeps_its_payouts(app, tmp_path: Path) -> None:
    till, _ = open_past_setup(tmp_path)
    controller = Controller(till)
    view, tap = shown(controller)
    controller.start("Alex")
    controller.go("payouts")
    enter(controller)
    enter(controller)  # a new passcode is typed twice
    QTest.qWait(30)
    assert not payouts(controller)["canAdd"]
    tap(156, 656)  # Set up kinds
    assert payouts(controller)["tab"] == "kinds"
    tap(772, 728)  # New kind
    write(controller, "growers")
    controller.payoutBringsStock()
    controller.payoutRename()
    for _ in "Growers":
        controller.nameBack()
    write(controller, "suppliers")
    assert payouts(controller)["picked"] == {
        "name": "Suppliers", "detail": "brings stock", "active": True, "bringsStock": True
    }  # fmt: skip
    controller.payoutAdd()
    write(controller, "crew")
    controller.payoutTab("payees")
    controller.payoutAdd()
    write(controller, "robin")
    controller.payoutNextKind()
    assert payouts(controller)["picked"]["detail"] == "Crew"
    controller.payoutTab("rates")
    controller.payoutAdd()
    write(controller, "hour")
    assert payouts(controller)["pricing"]
    press(controller, "0")
    controller.payoutSavePrice()
    assert "from $0.01" in controller.view["message"]
    press(controller, "20.50")
    tap(696, 556)  # Save rate
    controller.payoutNextKind()
    controller.payoutNextKind()
    assert payouts(controller)["picked"] == {
        "name": "$20.50 per hour", "detail": "Crew", "active": True, "unit": "hour"
    }  # fmt: skip
    controller.payoutTab("pay")
    controller.payoutKind(2)
    pay(controller, "Robin", "7.5", rate=1)
    enter(controller)
    assert "key" in payouts(controller)["done"]["drawer"]  # a trial has no drawer to open
    controller.payoutDone()
    controller.payoutTab("payees")
    controller.payoutPick(1)
    controller.payoutActive()
    controller.payoutTab("pay")
    assert payouts(controller)["payees"] == []  # switched off
    view.close()
    till.close()
    assert not [m for m in MESSAGES if ".qml" in m]
    till, _ = open_past_setup(tmp_path)
    assert till.day_totals().payouts == 15375
    till.close()


def test_a_payout_that_does_not_save_can_be_tried_again(screen, monkeypatch: pytest.MonkeyPatch) -> None:
    controller, _ = screen

    def full(*_: object) -> None:
        raise OSError("disk full")

    with monkeypatch.context() as broken:
        broken.setattr(controller._payout_service.book, "save", full)
        pay(controller, "Kit", "20")
        enter(controller)
    assert (
        controller.view["message"] == "Not saved: The disk is full. Free some space and try again."
        and payouts(controller)["mode"] == "review"
    )
    controller.payoutConfirm()
    enter(controller)
    assert rows(controller) == [("Kit", 2000, "cash", None)]


@pytest.mark.parametrize("mode", ["demo", "trial"])
def test_the_window_is_named_after_the_mode_it_runs_in(app, tmp_path: Path, mode: str) -> None:
    controller = Controller(open_past_setup(tmp_path)[0]) if mode == "trial" else Controller()
    view, _ = shown(controller)
    assert view.title() == f"Not Another POS ({mode})"


def _walk_items(item: QQuickItem) -> list[QQuickItem]:
    items = [item]
    for child in item.childItems():
        items.extend(_walk_items(child))
    return items


def _find_visible_text(view: QQuickView, text: str) -> QQuickItem | None:
    for item in _walk_items(view.rootObject()):
        if (
            item.isVisible()
            and item.metaObject().className().startswith(("QQuickText", "Label_"))
            and item.property("text") == text
        ):
            return item
    return None


def _find_visible_btn(view: QQuickView, text: str) -> QQuickItem:
    for item in _walk_items(view.rootObject()):
        if item.isVisible() and item.metaObject().className().startswith("Btn_") and item.property("text") == text:
            return item
    raise AssertionError(f"Visible Btn with text {text!r} not found")


def _tap_item(view: QQuickView, item: QQuickItem) -> None:
    QTest.qWait(30)
    center = item.mapToScene(QPoint(int(item.width() / 2), int(item.height() / 2))).toPoint()
    QTest.mouseClick(view, Qt.MouseButton.LeftButton, pos=center)
    QTest.qWait(30)


def _wait_payout_export(controller: Controller) -> None:
    for _ in range(300):
        if not controller._payout_busy:
            return
        QTest.qWait(10)
    raise AssertionError("payout export did not finish")


def test_payout_export_shows_busy_overlay_and_blocks_taps_during_write(
    app: QGuiApplication, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(importing, "_usb_roots", list)
    folder = tmp_path / "Payouts"
    folder.mkdir()
    started = threading.Event()
    release = threading.Event()
    original_write = paying_out.write_report_file

    def slow_write(dest: Path, name: str, text: str) -> Path:
        started.set()
        release.wait(timeout=5)
        return original_write(dest, name, text)

    monkeypatch.setattr(paying_out, "write_report_file", slow_write)

    controller = Controller()
    controller.set_import_folder(tmp_path)
    controller.start("Alex")
    view, _ = shown(controller)
    try:
        controller.go("payouts")
        enter(controller)
        controller.payoutTab("history")
        controller.payoutExport()
        controller.payoutBrowse(str(folder))
        QTest.qWait(50)

        assert _find_visible_text(view, "Folder: Home / Payouts") is not None
        assert _find_visible_text(view, "Saving the payouts...") is None

        _tap_item(view, _find_visible_btn(view, "Save here"))
        assert started.wait(timeout=2)
        QTest.qWait(30)

        assert controller._payout_busy is True
        assert _find_visible_text(view, "Saving the payouts...") is not None

        # Tapping Cancel behind the modal overlay or navigating away is blocked while busy
        _tap_item(view, _find_visible_btn(view, "Cancel"))
        controller.go("admin")
        assert controller.view["screen"] == "payouts"
        assert payouts(controller)["mode"] == "export"
        assert payouts(controller)["files"]["busy"] is True

        release.set()
        _wait_payout_export(controller)
        QTest.qWait(30)

        assert _find_visible_text(view, "Saving the payouts...") is None
        assert payouts(controller)["mode"] == "history"
        assert controller.view["message"].startswith("Saved ")
        assert controller._importer.folder == folder.resolve()
        assert len(list(folder.glob("payouts-*.csv"))) == 1
    finally:
        release.set()
        view.close()
    assert not [m for m in MESSAGES if ".qml" in m]


def test_payout_export_error_closes_overlay_shows_message_and_unlocks(
    app: QGuiApplication, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(importing, "_usb_roots", list)

    def broken_write(dest: Path, name: str, text: str) -> Path:
        raise OSError("read-only media")

    monkeypatch.setattr(paying_out, "write_report_file", broken_write)

    controller = Controller()
    controller.set_import_folder(tmp_path)
    controller.start("Alex")
    view, _ = shown(controller)
    try:
        controller.go("payouts")
        enter(controller)
        controller.payoutTab("history")
        controller.payoutExport()
        QTest.qWait(50)

        _tap_item(view, _find_visible_btn(view, "Save here"))
        _wait_payout_export(controller)
        QTest.qWait(30)

        assert controller._payout_busy is False
        assert payouts(controller)["mode"] == "export"
        assert _find_visible_text(view, "Saving the payouts...") is None
        assert _find_visible_text(view, "Not saved: read-only media") is not None

        # Buttons and navigation are unlocked again after the error
        _tap_item(view, _find_visible_btn(view, "Cancel"))
        QTest.qWait(30)
        assert payouts(controller)["mode"] == "history"
    finally:
        view.close()
    assert not [m for m in MESSAGES if ".qml" in m]
