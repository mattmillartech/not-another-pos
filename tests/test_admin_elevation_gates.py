"""Regression tests for admin elevation, idle-lock isolation, and clerk sign-in gates."""

from __future__ import annotations

from typing import Any, cast

from PySide6.QtCore import QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest
from ui_helpers import admin, enter, sell

from napos.devices.printer import ReceiptPrinterSimulator
from napos.ui.controller import Controller
from napos.ui.window import make_view


def _controller(printer: ReceiptPrinterSimulator | None = None) -> Controller:
    return Controller(printer=printer)


def _close_controller(controller: Controller) -> None:
    controller._idle.stop()
    controller._poll.stop()
    controller.close()


def _view(controller: Controller) -> dict[str, Any]:
    return cast(dict[str, Any], controller.view)


def _close_day(controller: Controller, amount: str = "0") -> None:
    admin(controller, "close")
    for digit in amount:
        controller.key(digit)
    controller.saveCount()
    controller.finishDay()
    if controller._confirming_close:
        controller.confirmClose()
    assert controller._screen == "close_done"


def test_start_ignored_from_elevated_admin_screen_or_while_locked() -> None:
    controller = _controller()
    try:
        controller.start("Alex")
        admin(controller, "admin")
        assert controller._screen == "admin"
        assert controller._elevated is True
        assert controller._admin_actor != ""

        # Calling start() from an elevated admin screen must do nothing.
        controller.start("Sam")
        assert controller._screen == "admin"
        assert controller._clerk == "Alex"
        assert controller._lock is None
        assert controller._elevated is True

        # Calling start() while an admin lock is active must do nothing.
        controller.idle()
        lock_before = controller._lock
        assert lock_before is not None
        controller.start("Sam")
        assert controller._screen == "locked"
        assert controller._clerk == "Alex"
        assert controller._lock is lock_before

        # Even on "start", calling start() while a lock is active must do nothing.
        controller.go("start")
        controller.go("admin")  # opens admin lock while staying on "start"
        start_lock = controller._lock
        assert controller._screen == "start" and start_lock is not None
        controller.start("Alex")
        assert controller._screen == "start"
        assert controller._clerk == ""
        assert controller._lock is start_lock
    finally:
        _close_controller(controller)


def test_clerk_sign_in_from_start_always_clears_elevation_and_admin_actor() -> None:
    controller = _controller()
    try:
        # Calling start() while elevated on the start screen is rejected.
        controller._elevated = True
        controller._admin_actor = "Owner"

        controller.start("Alex")
        assert controller._screen == "start"
        assert controller._clerk == ""
        assert controller._elevated is True

        # Normal clerk sign-in from start clears any stale admin actor and stays un-elevated.
        controller._elevated = False
        controller.start("Alex")
        assert controller._screen == "sell"
        assert controller._clerk == "Alex"
        assert controller._elevated is False
        assert controller._admin_actor == ""

        # Direct _sign_in also clears any stale elevation state.
        controller._elevated = True
        controller._admin_actor = "Owner"
        controller._sign_in("Sam")
        assert controller._screen == "sell"
        assert controller._clerk == "Sam"
        assert controller._elevated is False
        assert controller._admin_actor == ""
    finally:
        _close_controller(controller)


def test_idle_locked_close_done_rejects_print_pagination_and_navigation() -> None:
    printer = ReceiptPrinterSimulator()
    controller = _controller(printer=printer)
    try:
        controller.start("Alex")
        sell(controller, "bread", new_sale=True)
        _close_day(controller, "100")

        # Seed multiple payment methods so closeDoneTurnMethods would advance a page if unguarded.
        controller._close_done = {
            **controller._close_done,
            "byMethod": [{"method": f"Way {i}", "sales": "$1.00", "refunds": "$0.00"} for i in range(10)],
        }
        assert _view(controller)["closeDone"] != {}

        controller.idle()
        controller._screen = "close_done"
        assert controller._elevated is False
        assert controller._lock is not None
        assert _view(controller)["closeDone"] == {}

        printed_before = len(printer.printed)
        page_before = controller._close_done_method_page

        controller.printZReport()
        assert len(printer.printed) == printed_before
        assert not controller._close_done.get("printing")

        controller.closeDoneTurnMethods(1)
        assert controller._close_done_method_page == page_before

        controller.closeDone()
        assert controller._screen == "close_done"
        assert controller._lock is not None
    finally:
        _close_controller(controller)


def test_idle_locked_refund_rejects_store_credit_code_and_hides_receipt_preview() -> None:
    controller = _controller()
    try:
        controller.start("Alex")
        sell(controller, "bread", new_sale=True)
        sale_id = controller.till.store.db.execute("SELECT id FROM sale ORDER BY id DESC LIMIT 1").fetchone()[0]

        admin(controller, "refund")
        controller.refundOpen(sale_id)
        controller.refundViewReceipt()
        assert _view(controller)["receiptPreview"]["open"] is True
        assert _view(controller)["refund"] != {}

        controller.idle()
        controller._screen = "refund"
        assert controller._elevated is False
        assert controller._receipt_preview == {}
        assert _view(controller)["receiptPreview"] == {"open": False}
        assert _view(controller)["refund"] == {}

        controller.refundStoreCreditEnterCode()
        assert controller._naming is None
        assert _view(controller)["naming"] == {}

        # Even if _receipt_preview were populated while not elevated, _receipt_preview_view stays closed.
        controller._receipt_preview = {
            "screen": "refund",
            "number": sale_id,
            "title": f"Receipt #{sale_id}",
            "text": "x",
        }
        assert controller._receipt_preview_view() == {"open": False}
    finally:
        _close_controller(controller)


def test_idle_locked_admin_rejects_pick_and_turn_admin_and_hides_admin_property() -> None:
    controller = _controller()
    try:
        controller.start("Alex")
        admin(controller, "admin")
        assert cast(dict[str, Any], controller.admin) != {}
        assert _view(controller)["admin"] != {}

        picked_before = controller._admin
        page_before = controller._admin_page

        controller.idle()
        controller._screen = "admin"
        assert cast(dict[str, Any], controller.admin) == {}
        assert _view(controller)["admin"] == {}

        other_key = next(key for key in controller.products if key != picked_before)
        controller.pick(other_key)
        assert controller._admin == picked_before

        controller.turnAdmin(1)
        assert controller._admin_page == page_before
    finally:
        _close_controller(controller)


def test_idle_locked_admin_screens_return_empty_payloads_for_all_13_keys() -> None:
    screen_to_keys: list[tuple[str, list[str]]] = [
        ("staff", ["staff", "clerkLimits"]),
        ("admin", ["admin"]),
        ("import", ["importing"]),
        ("refund", ["refund"]),
        ("close", ["close"]),
        ("payouts", ["payouts"]),
        ("reports", ["reports"]),
        ("invoices", ["invoices"]),
        ("methods", ["methods"]),
        ("shop", ["shopSettings"]),
        ("devices", ["devices"]),
    ]

    controller = _controller()
    try:
        controller.hardware = object()
        controller.start("Alex")

        for screen_name, view_keys in screen_to_keys:
            admin(controller, screen_name)
            view_unlocked = _view(controller)
            for key in view_keys:
                assert view_unlocked[key] != {}, f"{key} should be populated on unlocked {screen_name}"

            controller.idle()
            controller._screen = screen_name
            view_locked = _view(controller)
            for key in view_keys:
                assert view_locked[key] == {}, f"{key} must be empty when {screen_name} is idle-locked"
            if screen_name == "admin":
                assert cast(dict[str, Any], controller.admin) == {}

            enter(controller)

        # Also verify closeDone on close_done (the 13th key).
        _close_day(controller, "0")
        assert _view(controller)["closeDone"] != {}
        controller.idle()
        controller._screen = "close_done"
        assert _view(controller)["closeDone"] == {}
    finally:
        _close_controller(controller)


def test_clerk_only_payouts_keeps_working_without_elevation() -> None:
    controller = _controller()
    try:
        controller.till.set_clerk_payout_limit(5000)
        controller.start("Alex")
        controller.go("payouts")
        assert controller._screen == "payouts"
        assert controller._clerk_payouts is True
        assert controller._elevated is False
        assert _view(controller)["payouts"] != {}
        assert _view(controller)["admin"] == {}
    finally:
        _close_controller(controller)


def test_idle_locked_admin_and_close_done_qml_emit_no_warnings(app: QGuiApplication, qt_messages: list[str]) -> None:
    assert app
    qt_messages.clear()
    controller = _controller()
    view = make_view(controller)
    try:
        view.show()
        QTest.qWait(40)
        controller.start("Alex")

        admin(controller, "admin")
        QTest.qWait(30)
        controller.idle()
        QTest.qWait(30)
        assert _view(controller)["admin"] == {}

        enter(controller)
        _close_day(controller, "0")
        QTest.qWait(30)
        controller.idle()
        QTest.qWait(30)
        assert _view(controller)["closeDone"] == {}
    finally:
        controller._idle.stop()
        controller._poll.stop()
        view.setSource(QUrl())
        view.close()
        controller.close()

    assert not [m for m in qt_messages if ".qml" in m], qt_messages
