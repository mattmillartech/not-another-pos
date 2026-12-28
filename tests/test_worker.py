"""Tests for the dedicated SQLite writer QThread and controller busy guard."""

from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Any

import pytest
from sqlcipher3 import dbapi2 as sqlcipher

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEventLoop, QTimer
from PySide6.QtGui import QGuiApplication

from napos import demo
from napos.services.till import Till, open_trial
from napos.ui.controller import Controller


@pytest.fixture(scope="module")
def qt_app() -> QCoreApplication:
    return QGuiApplication.instance() or QGuiApplication([])


def wait_until(predicate: Any, timeout_ms: int = 5000) -> None:
    """Pump the Qt event loop until predicate() becomes truthy or timeout expires."""
    loop = QEventLoop()
    timer = QTimer()
    timer.setSingleShot(True)
    timer.timeout.connect(loop.quit)

    poller = QTimer()
    poller.setInterval(5)

    def check() -> None:
        if predicate():
            loop.quit()

    poller.timeout.connect(check)
    timer.start(timeout_ms)
    poller.start()
    if not predicate():
        loop.exec()
    poller.stop()
    timer.stop()
    assert predicate(), "timed out waiting for worker completion"


def wait_saved(controller: Controller) -> None:
    wait_until(lambda: not controller.view["saving"])


def wait_ready(controller: Controller) -> None:
    wait_until(lambda: not controller.view["opening"] and not controller.view["saving"])


def wait_agent_poll(controller: Controller) -> None:
    wait_until(lambda: not controller._agent_polling and not controller.view["saving"])


def run_on_worker(controller: Controller, fn: Any) -> Any:
    """Test helper: run fn(till) asynchronously on TillWorker while pumping the Qt event loop."""
    done = False
    outcome: list[Any] = []

    def on_done(result: Any, error: BaseException | None) -> None:
        nonlocal done
        outcome.append((result, error))
        done = True

    def work(worker: Any) -> Any:
        assert worker._till is not None
        return fn(worker._till)

    controller._run_worker_task(work, on_done, busy=False, with_snapshot=False)
    wait_until(lambda: done)
    result, error = outcome[0]
    if error is not None:
        raise error
    return result


def enter_passcode(controller: Controller, code: str = "1234") -> None:
    for digit in code:
        controller.lockKey(digit)
    controller.lockOk()
    wait_saved(controller)


def open_admin(controller: Controller, screen: str = "admin") -> None:
    controller.go(screen)
    while controller.view["lock"]:
        enter_passcode(controller)
    wait_saved(controller)


def complete_setup(controller: Controller, code: str = "1234") -> None:
    if controller.view["screen"] != "setup":
        return
    controller.setupToggleConfirm()
    for _ in range(2):
        for digit in code:
            controller.setupKey(digit)
        controller.setupOk()
    wait_saved(controller)


def make_trial_controller(folder: Path, on_open: Any = None, *, setup: bool = True) -> Controller:
    def factory() -> Till:
        till = open_trial(folder, demo.PRODUCTS, demo.TAX, demo.people())
        if on_open is not None:
            on_open(till)
        return till

    controller = Controller(factory)
    wait_ready(controller)
    if setup and controller.view["screen"] == "setup":
        complete_setup(controller)
    return controller


def test_demo_mode_does_not_spawn_worker_thread(qt_app: QCoreApplication) -> None:
    controller = Controller()
    assert controller._thread is None
    assert controller._worker is None
    assert not controller.view["saving"]
    assert not controller.view["saves"]


def test_writes_execute_off_gui_thread_and_preserve_pragmas(qt_app: QCoreApplication, tmp_path: Path) -> None:
    gui_tid = threading.get_ident()
    seen_threads: dict[str, int] = {}
    pragmas: dict[str, Any] = {}

    def instrument(till: Till) -> None:
        seen_threads["open"] = threading.get_ident()
        pragmas["journal_mode"] = till.store.db.execute("PRAGMA journal_mode").fetchone()[0]
        pragmas["synchronous"] = till.store.db.execute("PRAGMA synchronous").fetchone()[0]
        pragmas["foreign_keys"] = till.store.db.execute("PRAGMA foreign_keys").fetchone()[0]

        for name in (
            "complete_setup",
            "complete",
            "put_product",
            "receive_stock",
            "correct_stock",
            "set_tax",
            "put_code",
            "keep",
            "refund",
            "close_day",
        ):
            real = getattr(till, name)

            def make_wrapper(method_name: str, fn: Any) -> Any:
                def wrapped(*args: Any, **kwargs: Any) -> Any:
                    seen_threads[method_name] = threading.get_ident()
                    return fn(*args, **kwargs)

                return wrapped

            setattr(till, name, make_wrapper(name, real))

    controller = make_trial_controller(tmp_path, on_open=instrument, setup=False)
    try:
        # 0. First-run setup (complete_setup)
        assert controller.view["screen"] == "setup"
        complete_setup(controller)
        assert controller.view["screen"] == "start"

        # 1. Sale completion (cash)
        controller.start("Alex")
        controller.tap("bread")
        controller.go("pay")
        controller.quickCash(0)
        controller.acceptCash()
        wait_saved(controller)
        assert controller.view["screen"] == "saved"
        assert controller.view["saved"]["receipt"] == "1"
        assert controller.products["bread"].stock == 7000
        controller.newSale()

        # 2. Admin passcode (keep), product price (put_product), stock receive (receive), correction (correct_stock)
        open_admin(controller, "admin")
        controller.pick("bread")
        controller.editPrice()
        for ch in "4.50":
            controller.key(ch)
        controller.savePrice()
        wait_saved(controller)
        assert controller.products["bread"].price == 450

        controller.startReceive()
        controller.key("5")
        controller.saveReceive()
        wait_saved(controller)
        assert controller.products["bread"].stock == 12000

        controller.startCorrection()
        controller.setCorrectionReason("Counted")
        for ch in "10":
            controller.key(ch)
        controller.saveCorrection()
        wait_saved(controller)
        assert controller.products["bread"].stock == 10000

        # 3. Settings: tax (set_tax) and discount code (put_code)
        controller.go("settings")
        controller.toggleTax()
        wait_saved(controller)
        assert controller.tax.enabled

        controller.startCode()
        for ch in "999":
            controller.key(ch)
        controller.saveCode()
        for ch in "10":
            controller.key(ch)
        controller.saveCode()
        wait_saved(controller)
        assert "999" in controller._codes

        # 4. Refund on Sales screen (async reads + async refund write)
        controller.go("refund")
        wait_saved(controller)
        controller.refundOpen(1)
        wait_saved(controller)
        controller.refundAll(True)
        wait_saved(controller)
        controller.refundReason("Changed their mind")
        wait_saved(controller)
        controller.refundReview()
        wait_saved(controller)
        controller.refundConfirm()
        wait_saved(controller)
        assert controller.view["refund"]["mode"] == "done"

        # 5. Close day (close_day)
        controller.go("close")
        controller.key("0")
        controller.saveCount()
        controller.finishDay()
        wait_saved(controller)
        assert controller.view["screen"] == "start"

        assert pragmas["journal_mode"].lower() == "wal"
        assert pragmas["synchronous"] == 2  # FULL
        assert pragmas["foreign_keys"] == 1  # ON

        expected = (
            "open",
            "complete_setup",
            "complete",
            "put_product",
            "receive_stock",
            "correct_stock",
            "set_tax",
            "put_code",
            "keep",
            "refund",
            "close_day",
        )
        for method_name in expected:
            assert method_name in seen_threads, f"{method_name} was not invoked"
            assert seen_threads[method_name] != gui_tid, f"{method_name} ran on the Qt GUI thread"
        assert len(set(seen_threads.values())) == 1, "all SQLite work must share one dedicated writer QThread"
    finally:
        controller.close()


def test_busy_guard_blocks_double_taps_and_screen_transitions_while_saving(
    qt_app: QCoreApplication, tmp_path: Path
) -> None:
    started = threading.Event()
    release = threading.Event()
    calls = {"complete": 0, "receive_stock": 0, "set_tax": 0}

    def instrument(till: Till) -> None:
        real_complete = till.complete
        real_receive = till.receive_stock
        real_set_tax = till.set_tax

        def gated_complete(*args: Any, **kwargs: Any) -> int:
            calls["complete"] += 1
            started.set()
            release.wait(timeout=5)
            return real_complete(*args, **kwargs)

        def gated_receive(*args: Any, **kwargs: Any) -> None:
            calls["receive_stock"] += 1
            started.set()
            release.wait(timeout=5)
            real_receive(*args, **kwargs)

        def gated_set_tax(*args: Any, **kwargs: Any) -> None:
            calls["set_tax"] += 1
            started.set()
            release.wait(timeout=5)
            real_set_tax(*args, **kwargs)

        till.complete = gated_complete  # type: ignore[method-assign]
        till.receive_stock = gated_receive  # type: ignore[method-assign]
        till.set_tax = gated_set_tax  # type: ignore[method-assign]

    controller = make_trial_controller(tmp_path, on_open=instrument)
    try:
        controller.start("Alex")
        controller.tap("bread")
        controller.go("pay")
        controller.quickCash(0)

        # First tap dispatches immediately and marks saving=True
        controller.acceptCash()
        assert controller.view["saving"] is True
        assert started.wait(timeout=2)

        # Conflicting actions during save must be ignored
        controller.acceptCash()
        controller.go("sell")
        controller.newSale()
        assert controller.view["screen"] == "pay"

        release.set()
        wait_saved(controller)
        assert controller.view["screen"] == "saved"
        assert calls["complete"] == 1
        controller.newSale()

        # Admin double-tap guard on receive
        open_admin(controller, "admin")
        controller.pick("bread")
        controller.startReceive()
        controller.key("1")
        started.clear()
        release.clear()
        controller.saveReceive()
        assert controller.view["saving"] is True
        assert started.wait(timeout=2)
        controller.saveReceive()
        controller.toggleCounted()
        controller.cycleTax()
        controller.go("sell")
        release.set()
        wait_saved(controller)
        assert calls["receive_stock"] == 1
        assert controller.products["bread"].stock == 8000

        # Settings double-tap guard on tax
        controller.go("settings")
        started.clear()
        release.clear()
        controller.toggleTax()
        assert controller.view["saving"] is True
        assert started.wait(timeout=2)
        controller.toggleTax()
        controller.toggleTaxIncluded()
        release.set()
        wait_saved(controller)
        assert calls["set_tax"] == 1
        assert controller.tax.enabled is True
    finally:
        release.set()
        controller.close()


def test_failed_sale_preserves_unsaved_state_and_retries_idempotently(qt_app: QCoreApplication, tmp_path: Path) -> None:
    controller = make_trial_controller(tmp_path)
    try:
        run_on_worker(
            controller,
            lambda till: till.store.db.execute(
                "CREATE TRIGGER fail BEFORE INSERT ON sale BEGIN SELECT RAISE(ABORT, 'disk full'); END"
            ),
        )
        controller.start("Alex")
        controller.tap("coffee")
        controller.go("pay")
        controller.quickCash(2000)
        checkout_id = controller._checkout

        controller.acceptCash()
        wait_saved(controller)

        view = controller.view
        assert view["screen"] == "pay"
        assert view["pay"]["unsaved"] is True
        assert view["pay"]["change"] == "$17.25"
        assert "disk full" in view["message"]
        assert controller._checkout == checkout_id

        # Cannot leave pay screen while unsaved
        controller.go("sell")
        assert controller.view["screen"] == "pay"

        # Drop trigger and retry under the same checkout UUID
        run_on_worker(controller, lambda till: till.store.db.execute("DROP TRIGGER fail"))
        controller.saveAgain()
        wait_saved(controller)

        assert controller.view["screen"] == "saved"
        assert controller.view["saved"]["receipt"] == "1"
        assert controller.view["saved"]["change"] == "$17.25"
        count = run_on_worker(controller, lambda till: till.store.db.execute("SELECT count(*) FROM sale").fetchone()[0])
        assert count == 1
    finally:
        controller.close()


def test_failed_admin_write_keeps_in_memory_catalogue_clean(qt_app: QCoreApplication, tmp_path: Path) -> None:
    controller = make_trial_controller(tmp_path)
    try:
        controller.start("Alex")
        open_admin(controller, "admin")
        run_on_worker(
            controller,
            lambda till: till.store.db.execute(
                "CREATE TRIGGER fail BEFORE UPDATE ON product BEGIN SELECT RAISE(ABORT, 'disk full'); END"
            ),
        )
        controller.pick("coffee")
        controller.toggleCounted()
        wait_saved(controller)
        assert "disk full" in controller.view["message"]
        assert controller.view["admin"]["counted"] is False
        assert controller.products["coffee"].stock is None
    finally:
        controller.close()


def test_reload_failure_is_not_reported_as_save_failure(qt_app: QCoreApplication, tmp_path: Path) -> None:
    controller = make_trial_controller(tmp_path)
    try:
        controller.start("Alex")
        open_admin(controller, "admin")
        controller.pick("bread")

        def break_reload(till: Till) -> None:
            def fail(keys: object = None) -> list[object]:
                raise sqlcipher.OperationalError("busy")

            till.store.products = fail  # type: ignore[assignment,method-assign]

        run_on_worker(controller, break_reload)
        controller.startReceive()
        controller.key("4")
        controller.saveReceive()
        wait_saved(controller)

        assert controller.view["message"] == ""
        stock = run_on_worker(controller, lambda till: till.store.stock("bread"))
        assert stock == 12000
    finally:
        controller.close()


def test_close_drains_queued_commit_and_closes_database_cleanly(qt_app: QCoreApplication, tmp_path: Path) -> None:
    started = threading.Event()
    release = threading.Event()

    def instrument(till: Till) -> None:
        real_complete = till.complete

        def slow_complete(*args: Any, **kwargs: Any) -> int:
            started.set()
            release.wait(timeout=5)
            return real_complete(*args, **kwargs)

        till.complete = slow_complete  # type: ignore[method-assign]

    controller = make_trial_controller(tmp_path, on_open=instrument)
    controller.start("Alex")
    controller.tap("bread")
    controller.go("pay")
    controller.quickCash(0)
    controller.acceptCash()
    assert started.wait(timeout=2)

    # Release the commit shortly after close() begins waiting
    threading.Timer(0.05, release.set).start()
    controller.close()
    assert controller._thread is None

    # Reopen from disk to confirm the queued sale committed cleanly
    reopened = open_trial(tmp_path, demo.PRODUCTS, demo.TAX, demo.people())
    try:
        assert reopened.store.sale_count() == 1
        assert reopened.products["bread"].stock == 7000
    finally:
        reopened.close()


def test_new_till_operations_execute_off_gui_thread(qt_app: QCoreApplication, tmp_path: Path) -> None:
    gui_tid = threading.get_ident()
    seen_threads: dict[str, int] = {}
    callback_threads: list[int] = []

    def instrument(till: Till) -> None:
        seen_threads["open"] = threading.get_ident()
        for name in (
            "park",
            "resume",
            "set_parked_note",
            "discard_parked",
            "record_drawer_event",
            "reverse_payments",
            "save_pending",
            "set_staff_discount_limit",
            "set_custom_passcode",
            "set_weigh",
            "set_drawer_passcode",
        ):
            real = getattr(till, name)

            def make_wrapper(method_name: str, fn: Any) -> Any:
                def wrapped(*args: Any, **kwargs: Any) -> Any:
                    seen_threads[method_name] = threading.get_ident()
                    return fn(*args, **kwargs)

                return wrapped

            setattr(till, name, make_wrapper(name, real))

    controller = make_trial_controller(tmp_path, on_open=instrument)
    controller.changed.connect(lambda: callback_threads.append(threading.get_ident()))
    try:
        controller.start("Alex")

        # 1. Parked carts: hold, edit note, resume, hold again, discard
        controller.tap("bread")
        controller.holdCart()
        wait_saved(controller)
        assert controller.view["parkedCount"] == 1
        parked_id = controller._parked[0].id

        controller.toggleParked()
        controller.editParkedNote(parked_id)
        for ch in "table 1":
            controller.nameKey(ch)
        controller.nameOk()
        wait_saved(controller)
        assert controller._parked[0].note == "Table 1"

        controller.resumeParked(parked_id)
        wait_saved(controller)
        assert len(controller.sale.lines) == 1

        controller.holdCart()
        wait_saved(controller)
        parked_id = controller._parked[0].id
        controller.toggleParked()
        controller.askDiscardParked(parked_id)
        controller.confirmDiscardParked(parked_id)
        wait_saved(controller)
        assert controller.view["parkedCount"] == 0

        # 2. Partial payment reversal (requires admin passcode)
        controller.tap("bread")
        controller.tap("bread")
        controller.go("pay")
        controller.quickCash(100)
        controller.acceptCash()
        wait_saved(controller)
        assert controller.sale.frozen
        controller.startReverse()
        controller.confirmReverse()
        while controller.view["lock"]:
            enter_passcode(controller)
        assert controller.view["screen"] == "sell"
        assert not controller.sale.frozen

        # 3. Cash drawer no-sale event (requires admin passcode by default)
        controller.openDrawer("no_sale")
        controller.drawerReason("Make change")
        controller.drawerConfirm()
        while controller.view["lock"]:
            enter_passcode(controller)
        assert controller.view["drawer"]["done"]
        controller.drawerCancel()

        # 4. Settings: custom passcode, weigh settings, drawer passcode
        open_admin(controller, "settings")
        custom_before = controller.view["customPasscode"]
        controller.toggleCustomPasscode()
        wait_saved(controller)
        assert controller.view["customPasscode"] is (not custom_before)

        weight_before = controller.view["weighSettings"]["manualWeightAdmin"]
        controller.toggleManualWeightAdmin()
        wait_saved(controller)
        assert controller.view["weighSettings"]["manualWeightAdmin"] is (not weight_before)

        drawer_before = controller.view["drawerPasscode"]
        controller.toggleDrawerPasscode()
        while controller.view["lock"]:
            enter_passcode(controller)
        assert controller.view["drawerPasscode"] is (not drawer_before)

        controller.editStaffDiscountLimit()
        for ch in "15":
            controller.key(ch)
        controller.saveStaffDiscountLimit()
        wait_saved(controller)
        assert controller.view["staffLimit"] == "15%"

        expected = (
            "open",
            "park",
            "resume",
            "set_parked_note",
            "discard_parked",
            "record_drawer_event",
            "reverse_payments",
            "save_pending",
            "set_staff_discount_limit",
            "set_custom_passcode",
            "set_weigh",
            "set_drawer_passcode",
        )
        for method_name in expected:
            assert method_name in seen_threads, f"{method_name} was not invoked"
            assert seen_threads[method_name] != gui_tid, f"{method_name} ran on the Qt GUI thread"
        assert len(set(seen_threads.values())) == 1, "all SQLite work must share one dedicated writer QThread"
        assert callback_threads and set(callback_threads) == {gui_tid}, "UI updates must run on the Qt GUI thread"
    finally:
        controller.close()


def test_pending_restore_and_csv_import_execute_off_gui_thread(qt_app: QCoreApplication, tmp_path: Path) -> None:
    gui_tid = threading.get_ident()
    seen_threads: dict[str, int] = {}

    def instrument(till: Till) -> None:
        seen_threads["open"] = threading.get_ident()
        for name in ("save_pending", "restore_pending", "complete", "import_products"):
            real = getattr(till, name)

            def make_wrapper(method_name: str, fn: Any) -> Any:
                def wrapped(*args: Any, **kwargs: Any) -> Any:
                    seen_threads[method_name] = threading.get_ident()
                    return fn(*args, **kwargs)

                return wrapped

            setattr(till, name, make_wrapper(name, real))

    # 1. Start a partial cash payment and simulate restart
    first = make_trial_controller(tmp_path, on_open=instrument)
    try:
        first.start("Alex")
        first.tap("bread")
        first.tap("bread")
        first.go("pay")
        first.quickCash(100)
        first.acceptCash()
        wait_saved(first)
        assert first.sale.frozen
        assert not first.sale.complete
    finally:
        first.close()

    # 2. Restart: unfinished checkout is shown on Start, restored off GUI thread, and completed
    second = make_trial_controller(tmp_path, on_open=instrument)
    try:
        assert second.view["unfinished"]["clerk"] == "Alex"
        second.start("Alex")
        wait_saved(second)
        assert second.view["screen"] == "pay"
        assert second.sale.paid == 100
        second.quickCash(0)
        second.acceptCash()
        wait_saved(second)
        assert second.view["screen"] == "saved"
        second.newSale()

        # 3. CSV import commits on the writer thread
        csv_file = tmp_path / "catalog.csv"
        csv_file.write_text("key,name,price,category\ntest_tea,Green Tea,3.50,Drinks\n", encoding="utf-8")
        open_admin(second, "import")
        second.importSelectFile(str(csv_file))
        wait_until(lambda: not second.view["importing"]["busy"] and second.view["importing"]["step"] == "mapping")
        second.importRunPreview()
        wait_until(lambda: not second.view["importing"]["busy"] and second.view["importing"]["step"] == "preview")
        second.importCommit()
        wait_until(lambda: not second.view["saving"] and not second.view["importing"]["busy"])
        assert second.view["importing"]["step"] == "done"
        assert "test_tea" in second.products

        for method_name in ("save_pending", "restore_pending", "complete", "import_products"):
            assert method_name in seen_threads, f"{method_name} was not invoked"
            assert seen_threads[method_name] != gui_tid, f"{method_name} ran on the Qt GUI thread"
    finally:
        second.close()


def test_payouts_and_reports_execute_off_gui_thread(qt_app: QCoreApplication, tmp_path: Path) -> None:
    gui_tid = threading.get_ident()
    seen_threads: dict[str, int] = {}

    def instrument(till: Till) -> None:
        seen_threads["open"] = threading.get_ident()
        for name in ("saved", "try_passcode"):
            real = getattr(till, name)

            def make_wrapper(method_name: str, fn: Any) -> Any:
                def wrapped(*args: Any, **kwargs: Any) -> Any:
                    seen_threads[method_name] = threading.get_ident()
                    return fn(*args, **kwargs)

                return wrapped

            setattr(till, name, make_wrapper(name, real))

    controller = make_trial_controller(tmp_path, on_open=instrument)
    try:
        # 1. Payouts: add kind, add payee, record a cash payout
        open_admin(controller, "payouts")
        controller.payoutTab("kinds")
        wait_saved(controller)
        controller.payoutAdd()
        for ch in "helper":
            controller.nameKey(ch)
        controller.nameOk()
        wait_saved(controller)

        controller.payoutTab("payees")
        wait_saved(controller)
        controller.payoutAdd()
        for ch in "sam":
            controller.nameKey(ch)
        controller.nameOk()
        wait_saved(controller)

        controller.payoutTab("pay")
        wait_saved(controller)
        kind_id = controller.view["payouts"]["kinds"][0]["id"]
        controller.payoutKind(kind_id)
        wait_saved(controller)
        payee_id = controller.view["payouts"]["payees"][0]["id"]
        controller.payoutPayee(payee_id)
        wait_saved(controller)
        controller.key("5")
        wait_until(lambda: controller.view["payouts"].get("paidCents") == 500)
        controller.payoutReview()
        wait_saved(controller)
        controller.payoutConfirm()
        while controller.view["lock"]:
            enter_passcode(controller)
        assert controller.view["payouts"]["mode"] == "done"
        assert controller._day_totals().payouts == 500
        controller.payoutDone()
        wait_saved(controller)

        # 2. Reports: show payouts report and save a report layout
        controller.go("reports")
        wait_saved(controller)
        controller.reportTab("payouts")
        wait_saved(controller)
        controller.reportShow()
        wait_saved(controller)
        assert controller.view["reports"]["mode"] == "table"
        assert controller.view["reports"]["rows"]
        controller.reportChange()
        wait_saved(controller)
        controller.reportSaveAs()
        for ch in "daily":
            controller.nameKey(ch)
        controller.nameOk()
        wait_saved(controller)
        assert any(layout["name"] == "Daily" for layout in controller.view["reports"]["layouts"])

        for method_name in ("open", "saved", "try_passcode"):
            assert method_name in seen_threads, f"{method_name} was not invoked"
            assert seen_threads[method_name] != gui_tid, f"{method_name} ran on the Qt GUI thread"
        assert len(set(seen_threads.values())) == 1, "all SQLite work must share one dedicated writer QThread"
    finally:
        controller.close()


def test_custom_methods_and_invoices_execute_off_gui_thread(qt_app: QCoreApplication, tmp_path: Path) -> None:
    gui_tid = threading.get_ident()
    seen_threads: dict[str, int] = {}

    def instrument(till: Till) -> None:
        seen_threads["open"] = threading.get_ident()
        for name in ("put_method", "put_product", "complete", "saved", "try_passcode"):
            real = getattr(till, name)

            def make_wrapper(method_name: str, fn: Any) -> Any:
                def wrapped(*args: Any, **kwargs: Any) -> Any:
                    seen_threads[method_name] = threading.get_ident()
                    return fn(*args, **kwargs)

                return wrapped

            setattr(till, name, make_wrapper(name, real))

    controller = make_trial_controller(tmp_path, on_open=instrument)
    try:
        # 1. Add and activate a custom payment method in Settings > Other payment methods
        open_admin(controller, "methods")
        controller.methodAdd()
        for ch in "coupon":
            controller.nameKey(ch)
        controller.nameOk()
        wait_saved(controller)
        controller.methodToggle("restricted")
        wait_saved(controller)
        controller.methodToggle("active")
        wait_saved(controller)
        assert any(row["name"] == "Coupon" for row in controller.view["methods"]["rows"])

        # 2. Mark a product for the new method
        controller.go("admin")
        controller.openMarks()
        wait_saved(controller)

        # 3. Sell an item on an invoice
        controller.go("sell")
        controller.start("Alex")
        controller.tap("jam")
        controller.go("pay")
        controller.payMode("others")
        controller.payInvoice()
        controller.invoiceTypeCustomer()
        for ch in "cafe":
            controller.nameKey(ch)
        controller.nameOk()
        controller.acceptInvoice()
        wait_saved(controller)
        assert controller.view["screen"] == "saved"

        # 4. Mark the invoice as paid in Invoices screen
        open_admin(controller, "invoices")
        rows = controller.view["invoices"]["rows"]
        assert len(rows) == 1
        controller.invoiceLook(rows[0]["id"])
        wait_saved(controller)
        controller.invoicePay()
        wait_saved(controller)
        controller.invoiceWay("Cash")
        wait_saved(controller)
        controller.invoiceConfirm()
        while controller.view["lock"]:
            enter_passcode(controller)
        assert controller.view["invoices"]["mode"] == "done"
        controller.invoiceDone()
        wait_saved(controller)

        for method_name in ("open", "put_method", "put_product", "complete", "saved", "try_passcode"):
            assert method_name in seen_threads, f"{method_name} was not invoked"
            assert seen_threads[method_name] != gui_tid, f"{method_name} ran on the Qt GUI thread"
        assert len(set(seen_threads.values())) == 1, "all SQLite work must share one dedicated writer QThread"
    finally:
        controller.close()


def test_agent_proposals_execute_off_gui_thread(qt_app: QCoreApplication, tmp_path: Path) -> None:
    from napos.agent.sdk import Connector

    gui_tid = threading.get_ident()
    seen_threads: dict[str, int] = {}

    def instrument(till: Till) -> None:
        seen_threads["open"] = threading.get_ident()
        for target, names in (
            (till, ("put_product",)),
            (till.store, ("proposal_results", "proposal_decided", "reject_product_proposal")),
        ):
            for name in names:
                real = getattr(target, name)

                def make_wrapper(method_name: str, fn: Any) -> Any:
                    def wrapped(*args: Any, **kwargs: Any) -> Any:
                        seen_threads[method_name] = threading.get_ident()
                        return fn(*args, **kwargs)

                    return wrapped

                setattr(target, name, make_wrapper(name, real))

    controller = make_trial_controller(tmp_path, on_open=instrument)
    try:
        assert controller.view["hasAgent"] is True
        assert controller._agent_dir is not None
        wait_agent_poll(controller)
        open_admin(controller, "agent")
        wait_agent_poll(controller)
        controller.toggleAgent()
        wait_saved(controller)
        assert controller.view["agent"]["enabled"] is True

        connector = Connector(controller._agent_dir)
        connector.propose("change", "jam", "Update price", {"price_cents": 625})
        connector.propose("change", "bread", "Hide bread", {"hidden": True})
        controller.pollAgent()
        wait_agent_poll(controller)
        assert controller.view["agent"]["count"] == 2

        # Approve first proposal
        first_ticket = controller.view["agent"]["item"]["ticket"]
        controller.reviewAgentProposal(first_ticket, True)
        while controller.view["lock"]:
            enter_passcode(controller)
        wait_saved(controller)
        assert controller.view["agent"]["count"] == 1

        # Reject second proposal
        second_ticket = controller.view["agent"]["item"]["ticket"]
        controller.reviewAgentProposal(second_ticket, False)
        while controller.view["lock"]:
            enter_passcode(controller)
        wait_saved(controller)
        assert controller.view["agent"]["count"] == 0

        for method_name in (
            "open",
            "proposal_results",
            "proposal_decided",
            "put_product",
            "reject_product_proposal",
        ):
            assert method_name in seen_threads, f"{method_name} was not invoked"
            assert seen_threads[method_name] != gui_tid, f"{method_name} ran on the Qt GUI thread"
        assert len(set(seen_threads.values())) == 1, "all SQLite work must share one dedicated writer QThread"
    finally:
        controller.close()


def test_startup_is_non_blocking_while_opening_database(qt_app: QCoreApplication, tmp_path: Path) -> None:
    started = threading.Event()
    release = threading.Event()

    def slow_open() -> Till:
        started.set()
        release.wait(timeout=5)
        return open_trial(tmp_path, demo.PRODUCTS, demo.TAX, demo.people())

    controller = Controller(slow_open)
    try:
        # Controller.__init__ must return immediately before open_trial finishes
        assert controller.view["opening"] is True
        assert controller.view["screen"] == "opening"
        assert controller.view["saving"] is True
        assert started.wait(timeout=2)

        # Qt event loop stays responsive while open_trial is blocked
        ticks = 0

        def tick() -> None:
            nonlocal ticks
            ticks += 1

        timer = QTimer()
        timer.setInterval(5)
        timer.timeout.connect(tick)
        timer.start()
        wait_until(lambda: ticks >= 3)
        timer.stop()
        assert controller.view["opening"] is True

        # Releasing open_trial transitions asynchronously to setup
        release.set()
        wait_ready(controller)
        assert controller.view["opening"] is False
        assert controller.view["screen"] == "setup"
    finally:
        release.set()
        controller.close()


def test_startup_failure_is_reported_asynchronously(qt_app: QCoreApplication, tmp_path: Path) -> None:
    started = threading.Event()
    release = threading.Event()
    failures: list[BaseException] = []

    def failing_open() -> Till:
        started.set()
        release.wait(timeout=5)
        raise FileNotFoundError("Restore till.key")

    controller = Controller(failing_open)
    controller.openFailed.connect(failures.append)
    try:
        assert controller.view["opening"] is True
        assert started.wait(timeout=2)
        assert failures == []

        release.set()
        wait_until(lambda: len(failures) == 1)
        assert isinstance(failures[0], FileNotFoundError)
        assert controller._open_error is failures[0]
        assert controller.view["opening"] is False
    finally:
        release.set()
        controller.close()


def test_reads_are_non_blocking_across_desks(qt_app: QCoreApplication, tmp_path: Path) -> None:
    started = threading.Event()
    release = threading.Event()
    gate_enabled = {"recent_sales": False, "proposal_results": False}

    def instrument(till: Till) -> None:
        real_recent = till.recent_sales
        real_results = till.store.proposal_results

        def gated_recent(*args: Any, **kwargs: Any) -> Any:
            if gate_enabled["recent_sales"]:
                started.set()
                release.wait(timeout=5)
            return real_recent(*args, **kwargs)

        def gated_results(*args: Any, **kwargs: Any) -> Any:
            if gate_enabled["proposal_results"]:
                started.set()
                release.wait(timeout=5)
            return real_results(*args, **kwargs)

        till.recent_sales = gated_recent  # type: ignore[method-assign]
        till.store.proposal_results = gated_results  # type: ignore[method-assign]

    controller = make_trial_controller(tmp_path, on_open=instrument)
    try:
        # Verify no synchronous worker wait helpers remain
        assert not hasattr(controller, "_worker_read")
        assert not hasattr(controller, "_worker_mutate_sync")
        assert controller._worker is not None
        assert not hasattr(controller._worker, "run_read")

        # Complete a sale so Refunds has a row to read
        controller.start("Alex")
        controller.tap("bread")
        controller.go("pay")
        controller.quickCash(0)
        controller.acceptCash()
        wait_saved(controller)
        controller.newSale()
        open_admin(controller, "admin")

        # 1. Refund read must not block the UI thread
        gate_enabled["recent_sales"] = True
        controller.go("refund")
        assert controller.view["saving"] is True
        assert started.wait(timeout=2)

        ticks = 0

        def tick() -> None:
            nonlocal ticks
            ticks += 1

        timer = QTimer()
        timer.setInterval(5)
        timer.timeout.connect(tick)
        timer.start()
        wait_until(lambda: ticks >= 3)
        timer.stop()

        release.set()
        wait_saved(controller)
        assert len(controller.view["refund"]["sales"]) == 1
        gate_enabled["recent_sales"] = False

        # 2. Background Agent poll read must not block the UI thread or set saving=True
        wait_agent_poll(controller)
        controller.go("agent")
        wait_agent_poll(controller)
        controller.toggleAgent()
        wait_saved(controller)

        started.clear()
        release.clear()
        gate_enabled["proposal_results"] = True
        controller.pollAgent()
        assert controller._agent_polling is True
        assert controller.view["saving"] is False
        assert started.wait(timeout=2)

        ticks = 0
        timer.start()
        wait_until(lambda: ticks >= 3)
        timer.stop()

        release.set()
        wait_agent_poll(controller)
        assert controller.view["agent"]["enabled"] is True
    finally:
        release.set()
        controller.close()
