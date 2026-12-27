"""Tests for durable pending checkouts, Check checkout UI, DatabaseWorker, busy_timeout, and reload alerts."""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import pytest
from sqlcipher3 import dbapi2 as sqlcipher

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_BACKEND", "software")

from PySide6.QtCore import QCoreApplication, QTimer, qInstallMessageHandler
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest

from napos import demo
from napos.data.database import BUSY_TIMEOUT_MS, MIGRATIONS, backup, connect
from napos.data.keys import create_key
from napos.data.store import Store
from napos.domain.discount import Discount
from napos.domain.sale import Sale
from napos.services.till import SaveFailed, Till, open_trial
from napos.ui.controller import Controller
from napos.ui.window import make_view
from napos.ui.worker import DatabaseWorker

QML_MESSAGES: list[str] = []


@pytest.fixture(scope="module")
def qt_app() -> QGuiApplication:
    qInstallMessageHandler(lambda kind, context, text: QML_MESSAGES.append(text))
    return QGuiApplication.instance() or QGuiApplication([])


def wait_until(predicate, timeout_ms: int = 3000) -> None:
    deadline = time.monotonic() + timeout_ms / 1000.0
    while time.monotonic() < deadline:
        QCoreApplication.processEvents()
        if predicate():
            return
        QTest.qWait(10)
    assert predicate(), "timed out waiting for condition"


def open_trial_till(folder: Path) -> Till:
    return open_trial(folder, demo.PRODUCTS, demo.TAX, demo.METHODS, lambda _: None, demo.people())


# ----- Database busy_timeout & normalized pending schema -----


def test_connect_sets_busy_timeout_and_keeps_required_pragmas(tmp_path: Path) -> None:
    key = create_key(tmp_path / "till.key")
    db = connect(tmp_path / "till.db", key)
    try:
        assert db.execute("PRAGMA busy_timeout").fetchone()[0] == BUSY_TIMEOUT_MS
        assert db.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert db.execute("PRAGMA synchronous").fetchone()[0] == 2  # FULL
        assert db.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert db.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)
    finally:
        db.close()


def test_busy_timeout_waits_for_concurrent_writer_and_backup_sets_busy_timeout(tmp_path: Path) -> None:
    key = create_key(tmp_path / "till.key")
    db = connect(tmp_path / "till.db", key, busy_timeout_ms=2000)
    try:
        store = Store(db)
        store.initialise(demo.PRODUCTS, demo.TAX)

        # In WAL mode, a second writer blocks on BEGIN IMMEDIATE until the first commits.
        # With busy_timeout configured, our write waits and succeeds instead of failing immediately.
        locked = threading.Event()
        errors: list[BaseException] = []

        def hold_writer() -> None:
            writer = connect(tmp_path / "till.db", key, busy_timeout_ms=2000)
            try:
                writer.execute("BEGIN IMMEDIATE")
                writer.execute("INSERT INTO setting VALUES ('lock.test', '1')")
                locked.set()
                time.sleep(0.15)
                writer.execute("COMMIT")
            except BaseException as err:  # noqa: BLE001
                errors.append(err)
                locked.set()
            finally:
                writer.close()

        thread = threading.Thread(target=hold_writer)
        thread.start()
        assert locked.wait(timeout=2.0)
        try:
            # This write would raise "database is locked" immediately without PRAGMA busy_timeout.
            store.put_code_tries(1, 0.0, 100.0)
            # Concurrent backup also runs cleanly with PRAGMA busy_timeout configured.
            backup(db, tmp_path / "copy.db", key, busy_timeout_ms=2000)
        finally:
            thread.join()
        assert not errors

        copy = connect(tmp_path / "copy.db", key)
        try:
            assert copy.execute("SELECT value FROM setting WHERE name = 'lock.test'").fetchone() == ("1",)
        finally:
            copy.close()
    finally:
        db.close()


def test_pending_tables_enforce_foreign_keys_and_check_constraints(tmp_path: Path) -> None:
    key = create_key(tmp_path / "till.key")
    db = connect(tmp_path / "till.db", key)
    try:
        # Foreign key: pending_line without parent pending_checkout must fail.
        with pytest.raises(sqlcipher.IntegrityError):
            db.execute(
                "INSERT INTO pending_line (checkout, position, product_key, name, price, category,"
                " weighed, unit, quantity, net, typed_weight, voucher_ok, tax_points, tax, tax_included, discount)"
                " VALUES ('missing', 0, 'bread', 'Bread', 650, 'Food', 0, '', 1000, 650, 0, 1, 0, 0, 0, 0)"
            )
        # Check constraint: negative total or non-positive quantity must fail.
        with pytest.raises(sqlcipher.IntegrityError):
            db.execute(
                "INSERT INTO pending_checkout (checkout, at, clerk, total, rounding)"
                " VALUES ('c1', '2026-01-01T00:00:00Z', 'Alex', -1, 0)"
            )
    finally:
        db.close()


def test_store_save_pending_and_atomic_promotion_in_save_sale(tmp_path: Path) -> None:
    key = create_key(tmp_path / "till.key")
    db = connect(tmp_path / "till.db", key)
    try:
        store = Store(db)
        store.initialise(demo.PRODUCTS, demo.TAX)
        bread = demo.PRODUCTS[0]
        sale = Sale(cash_step=demo.CASH_STEP, tax=demo.TAX, methods=demo.METHODS)
        sale.add(bread, 2000)
        sale.set_discount(Discount("Admin", points=1000))
        sale.pay_vouchers(500)
        sale.start_card("Debit", sale.due)

        store.save_pending("chk-1", "Alex", sale)
        assert db.execute("SELECT count(*) FROM pending_checkout").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM pending_line").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM pending_payment").fetchone()[0] == 2

        restored = store.pending_checkouts(demo.TAX, demo.METHODS)
        assert len(restored) == 1
        assert restored[0].checkout == "chk-1"
        assert restored[0].clerk == "Alex"
        assert restored[0].sale.total == sale.total
        assert restored[0].sale.discount == sale.discount
        assert len(restored[0].sale.payments) == 1
        assert restored[0].sale.pending is not None
        assert restored[0].sale.pending.applied == sale.pending.applied

        # If save_sale fails mid-transaction, pending rows must remain intact.
        sale.settle_card(True)
        db.execute("CREATE TRIGGER fail_pay BEFORE INSERT ON payment BEGIN SELECT RAISE(ABORT, 'disk'); END")
        with pytest.raises(sqlcipher.IntegrityError, match="disk"):
            store.save_sale("chk-1", "Alex", sale)
        assert db.execute("SELECT count(*) FROM pending_checkout").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM sale").fetchone()[0] == 0

        # Once the failure clears, save_sale promotes and deletes pending rows atomically.
        db.execute("DROP TRIGGER fail_pay")
        receipt = store.save_sale("chk-1", "Alex", sale)
        assert receipt == 1
        assert db.execute("SELECT count(*) FROM sale").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM pending_checkout").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM pending_line").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM pending_payment").fetchone()[0] == 0
    finally:
        db.close()


# ----- Card payment persistence & restart recovery -----


def test_starting_card_payment_persists_pending_rows_and_survives_restart(tmp_path: Path, qt_app) -> None:
    QML_MESSAGES.clear()
    till = open_trial_till(tmp_path)
    controller = Controller(till)
    controller.start("Alex")
    controller.tap("bread")
    controller.tap("coffee")
    controller.go("pay")
    # Take a partial cash tender first, then start a card payment for the remainder.
    controller.quickCash(500)
    controller.acceptCash()
    controller.payMode("others")
    controller.payMode("card")

    checkout = controller.view["pay"]["checkout"]
    assert controller.view["pay"]["mode"] == "card"
    assert till.store.db.execute("SELECT count(*) FROM pending_checkout WHERE checkout = ?", (checkout,)).fetchone()[0] == 1
    assert till.store.db.execute("SELECT count(*) FROM pending_line WHERE checkout = ?", (checkout,)).fetchone()[0] == 2
    assert till.store.db.execute("SELECT count(*) FROM pending_payment WHERE checkout = ?", (checkout,)).fetchone()[0] == 2
    till.store.db.close()

    # Simulate abrupt restart with the same trial folder on a dedicated DatabaseWorker.
    worker = DatabaseWorker(lambda: open_trial_till(tmp_path))
    worker.start_and_wait()
    try:
        recovered = Controller(worker=worker)
        view = make_view(recovered)
        view.show()
        QTest.qWait(50)
        try:
            state = recovered.view
            assert state["screen"] == "pay"
            assert state["pay"]["mode"] == "card"
            assert state["pay"]["checkout"] == checkout
            assert state["pay"]["recovered"] is True
            assert len(state["pay"]["payments"]) == 1

            # Navigation to SellScreen or StartScreen is blocked until settled.
            recovered.go("sell")
            assert recovered.view["screen"] == "pay"
            recovered.go("start")
            assert recovered.view["screen"] == "pay"

            # Settle the card payment as approved.
            recovered.cardResult("approved")
            wait_until(lambda: recovered.view["screen"] == "saved")
            assert recovered.view["saved"]["receipt"] == "1"

            # Pending rows are gone and newSale() returns to SellScreen.
            pending_left = worker.call_sync(
                lambda t: t.store.db.execute("SELECT count(*) FROM pending_checkout").fetchone()[0]
            )
            assert pending_left == 0
            recovered.newSale()
            assert recovered.view["screen"] == "sell"
        finally:
            view.close()
    finally:
        worker.stop()
    errors = [m for m in QML_MESSAGES if ".qml" in m]
    assert not errors, errors


def test_declined_card_without_partial_tenders_clears_pending_rows(tmp_path: Path) -> None:
    till = open_trial_till(tmp_path)
    try:
        controller = Controller(till)
        controller.start("Alex")
        controller.tap("coffee")
        controller.go("pay")
        controller.payMode("others")
        controller.payMode("card")
        assert till.store.db.execute("SELECT count(*) FROM pending_checkout").fetchone()[0] == 1

        controller.cardResult("declined")
        assert controller.view["pay"]["mode"] == "cash"
        assert till.store.db.execute("SELECT count(*) FROM pending_checkout").fetchone()[0] == 0
        assert till.store.db.execute("SELECT count(*) FROM pending_line").fetchone()[0] == 0
        assert till.store.db.execute("SELECT count(*) FROM pending_payment").fetchone()[0] == 0
    finally:
        till.store.db.close()


# ----- Check checkout on SaveFailed and idempotent retry -----


def test_save_failed_displays_check_checkout_and_retry_is_idempotent(tmp_path: Path, qt_app) -> None:
    QML_MESSAGES.clear()
    till = open_trial_till(tmp_path)
    try:
        controller = Controller(till)
        view = make_view(controller)
        view.show()
        QTest.qWait(50)
        try:
            controller.start("Alex")
            controller.tap("coffee")
            controller.go("pay")
            controller.quickCash(1000)
            checkout = controller.view["pay"]["checkout"]

            # Simulate an uncertain save where the DB actually committed, then raised SaveFailed.
            real_complete = till.complete
            called = {"count": 0}

            def uncertain_once(chk: str, clerk: str, sale: Sale, active: int | None = None) -> int:
                called["count"] += 1
                receipt = real_complete(chk, clerk, sale, active)
                if called["count"] == 1:
                    raise SaveFailed("connection interrupted after commit")
                return receipt

            till.complete = uncertain_once  # type: ignore[method-assign]
            controller.acceptCash()
            QTest.qWait(30)

            pay = controller.view["pay"]
            assert controller.view["screen"] == "pay"
            assert pay["unsaved"] is True
            assert pay["checkout"] == checkout
            assert f"Check checkout {checkout}" in pay["checkText"]
            assert f"Check checkout {checkout}" in controller.view["message"]
            assert pay["change"] == "$7.25"

            # Retrying looks up checkout first and returns receipt 1 with no duplicate rows.
            controller.saveAgain()
            QTest.qWait(30)
            assert controller.view["screen"] == "saved"
            assert controller.view["saved"]["receipt"] == "1"
            assert till.store.db.execute("SELECT count(*) FROM sale").fetchone()[0] == 1
        finally:
            view.close()
    finally:
        till.store.db.close()
    errors = [m for m in QML_MESSAGES if ".qml" in m]
    assert not errors, errors


# ----- Off-thread DatabaseWorker responsiveness & busy UI state -----


def test_database_worker_runs_off_gui_thread_and_keeps_ui_responsive(tmp_path: Path, qt_app) -> None:
    QML_MESSAGES.clear()
    gui_thread = threading.get_ident()
    write_started = threading.Event()
    allow_finish = threading.Event()
    write_thread: list[int] = []

    def open_slow_till() -> Till:
        till = open_trial_till(tmp_path)
        real_complete = till.complete

        def slow_complete(checkout: str, clerk: str, sale: Sale, active: int | None = None) -> int:
            write_thread.append(threading.get_ident())
            write_started.set()
            allow_finish.wait(timeout=5.0)
            return real_complete(checkout, clerk, sale, active)

        till.complete = slow_complete  # type: ignore[method-assign]
        return till

    worker = DatabaseWorker(open_slow_till)
    worker.start_and_wait()
    try:
        assert worker.thread_id is not None and worker.thread_id != gui_thread
        controller = Controller(worker=worker)
        view = make_view(controller)
        view.show()
        QTest.qWait(50)
        try:
            controller.start("Alex")
            controller.tap("coffee")
            controller.go("pay")
            controller.quickCash(0)

            # acceptCash returns immediately while the write blocks on the worker thread.
            controller.acceptCash()
            assert controller.view["pay"]["busy"] is True
            assert controller.view["screen"] == "pay"
            assert write_started.wait(timeout=2.0)

            # While busy, repeat taps are ignored and the Qt event loop stays responsive.
            ticks = {"count": 0}
            QTimer.singleShot(15, lambda: ticks.__setitem__("count", ticks["count"] + 1))
            controller.acceptCash()
            controller.go("sell")
            QTest.qWait(40)
            assert ticks["count"] == 1
            assert controller.view["screen"] == "pay"
            assert controller.view["pay"]["busy"] is True

            # Unblock the worker write and verify completion on the GUI thread.
            allow_finish.set()
            wait_until(lambda: controller.view["screen"] == "saved")
            assert controller.view["pay"]["busy"] is False
            assert controller.view["saved"]["receipt"] == "1"
            assert write_thread == [worker.thread_id]
            assert worker.call_sync(lambda t: t.store.sale_count()) == 1
        finally:
            view.close()
    finally:
        allow_finish.set()
        worker.stop()
    errors = [m for m in QML_MESSAGES if ".qml" in m]
    assert not errors, errors


# ----- Explicit reload-error state & manual stock refresh -----


def test_reload_failure_shows_saved_screen_with_stale_stock_warning_and_refresh(tmp_path: Path, qt_app) -> None:
    QML_MESSAGES.clear()
    fail_reload = {"active": True}

    def open_flaky_reload_till() -> Till:
        till = open_trial_till(tmp_path)
        real_products = till.store.products

        def flaky_products(keys=None):
            if fail_reload["active"]:
                raise sqlcipher.OperationalError("database busy during reload")
            return real_products(keys)

        till.store.products = flaky_products  # type: ignore[method-assign]
        return till

    worker = DatabaseWorker(open_flaky_reload_till)
    worker.start_and_wait()
    try:
        controller = Controller(worker=worker)
        view = make_view(controller)
        view.show()
        QTest.qWait(50)
        try:
            controller.start("Alex")
            assert controller.products["bread"].stock == 8000
            controller.tap("bread")
            controller.go("pay")
            controller.quickCash(0)
            controller.acceptCash()

            wait_until(lambda: controller.view["screen"] == "saved")
            assert controller.view["saved"]["receipt"] == "1"
            assert controller.view["stockStale"] is True
            assert "database busy during reload" in controller.view["reloadError"]
            # Displayed stock is still stale (8000) until refreshed.
            assert controller.products["bread"].stock == 8000

            # Clerk refreshes stock explicitly after transient failure clears.
            fail_reload["active"] = False
            controller.refreshProducts()
            wait_until(lambda: controller.view["stockStale"] is False)
            assert controller.view["reloadError"] == ""
            assert controller.products["bread"].stock == 7000
        finally:
            view.close()
    finally:
        worker.stop()
    errors = [m for m in QML_MESSAGES if ".qml" in m]
    assert not errors, errors
