"""The screens on a real encrypted database: what is sold stays sold."""

import ctypes
import errno
import logging
import os
import stat
import subprocess
import sys
import tomllib
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlcipher3 import dbapi2 as sqlcipher
from trial import open_past_setup
from ui_helpers import admin, enter, sell, type_keys

from napos import __main__ as start
from napos import demo
from napos.data import database
from napos.data.keys import create_key, read_key, recovery_text
from napos.data.lock import TillInUse
from napos.domain.access import MAX_WAIT
from napos.domain.sale import Sale
from napos.services.access import hash_passcode
from napos.services.till import SaveFailed, open_trial, writing
from napos.ui.controller import Controller


def test_sales_stock_prices_and_tax_survive_a_restart(tmp_path: Path) -> None:
    till, recovery = open_past_setup(tmp_path)
    assert len(recovery) == 1
    controller = Controller(till)
    controller.start("Alex")
    sell(controller, "bread", "coffee")
    assert controller.view["screen"] == "saved" and controller.view["saved"]["receipt"] == "1"
    controller.newSale()
    admin(controller)
    controller.pick("coffee")
    controller.editPrice()
    type_keys(controller, "3.10")
    controller.savePrice()
    admin(controller, "settings")
    controller.toggleTax()
    till.close()

    again, recovery = open_past_setup(tmp_path)
    assert recovery == []
    assert again.products["bread"].stock == 7000
    assert again.products["coffee"].price == 310
    assert again.tax.enabled
    assert again.store.db.execute("SELECT count(*), sum(total) FROM sale").fetchone() == (1, 925)


def test_a_sale_that_cannot_be_saved_stays_on_screen(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    till, _ = open_past_setup(tmp_path)
    till.store.db.execute("CREATE TRIGGER fail BEFORE INSERT ON sale BEGIN SELECT RAISE(ABORT, 'disk full'); END")
    controller = Controller(till)
    controller.start("Alex")
    with caplog.at_level(logging.ERROR, logger="napos.services.till"):
        sell(controller, "coffee")
    view = controller.view
    assert view["screen"] == "pay" and view["pay"]["unsaved"]
    assert "The disk is full. Free some space and try again." in view["message"]
    assert "disk full" not in view["message"]
    assert any("disk full" in (r.exc_text or "") or "disk full" in str(r.exc_info) for r in caplog.records)
    controller.go("sell")
    assert controller.view["screen"] == "pay"
    till.store.db.execute("DROP TRIGGER fail")
    controller.saveAgain()
    assert controller.view["screen"] == "saved"
    assert till.store.db.execute("SELECT count(*) FROM sale").fetchone()[0] == 1


def test_close_day_is_enabled_in_a_trial_with_real_totals(tmp_path: Path) -> None:
    till, _ = open_past_setup(tmp_path)
    controller = Controller(till)
    controller.start("Alex")
    sell(controller, "coffee")
    controller.newSale()
    admin(controller, "close")
    assert controller.view["screen"] == "close"
    assert controller.view["close"]["sales"] == "$2.75"
    assert controller.view["close"]["expected"] == "$2.75"
    assert not controller.view["close"]["canFinish"]


def test_a_database_without_its_key_is_not_given_a_new_one(tmp_path: Path) -> None:
    till, _ = open_past_setup(tmp_path)
    till.close()
    (tmp_path / "till.key").unlink()
    with pytest.raises(FileNotFoundError):
        open_past_setup(tmp_path)
    assert not (tmp_path / "till.key").exists()


def test_an_admin_change_that_cannot_be_saved_says_so(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    till, _ = open_past_setup(tmp_path)
    till.store.db.execute("CREATE TRIGGER fail BEFORE UPDATE ON product BEGIN SELECT RAISE(ABORT, 'disk full'); END")
    controller = Controller(till)
    controller.start("Alex")
    admin(controller)
    controller.pick("coffee")
    with caplog.at_level(logging.ERROR, logger="napos.services.till"):
        controller.toggleCounted()
    assert "The disk is full. Free some space and try again." in controller.view["message"]
    assert "disk full" not in controller.view["message"]
    assert not controller.view["admin"]["counted"]
    assert any("disk full" in (r.exc_text or "") or "disk full" in str(r.exc_info) for r in caplog.records)


def test_change_owed_stays_on_screen_when_a_cash_sale_cannot_be_saved(tmp_path: Path) -> None:
    till, _ = open_past_setup(tmp_path)
    till.store.db.execute("CREATE TRIGGER fail BEFORE INSERT ON sale BEGIN SELECT RAISE(ABORT, 'disk full'); END")
    controller = Controller(till)
    controller.start("Alex")
    controller.tap("coffee")
    controller.go("pay")
    controller.quickCash(2000)
    controller.acceptCash()
    assert controller.view["pay"]["change"] == "$17.25"


def test_an_interrupted_first_start_is_finished_on_the_next(tmp_path: Path) -> None:
    broken = [*demo.PRODUCTS, replace(demo.PRODUCTS[0], key="bad", tax="no-such-rate")]
    with pytest.raises(ValueError):
        open_trial(tmp_path, broken, demo.TAX, demo.people())
    till, shown = open_past_setup(tmp_path)
    assert shown == [recovery_text(read_key(tmp_path / "till.key"))]
    assert len(till.products) == len(demo.PRODUCTS) and till.products["bread"].stock == 8000


def test_counting_switched_on_again_starts_from_nothing(tmp_path: Path) -> None:
    till, _ = open_past_setup(tmp_path)
    controller = Controller(till)
    controller.start("Alex")
    admin(controller)
    controller.pick("bread")
    controller.toggleCounted()
    controller.toggleCounted()
    assert till.products["bread"].stock == 0


def test_a_missing_database_is_not_replaced_by_an_empty_one(tmp_path: Path) -> None:
    till, _ = open_past_setup(tmp_path)
    till.close()
    (tmp_path / "till.db").rename(tmp_path / "moved.db")
    with pytest.raises(FileNotFoundError):
        open_past_setup(tmp_path)
    assert not (tmp_path / "till.db").exists()


def test_open_trial_creates_and_syncs_database_before_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from napos.services import till as till_module

    events: list[str] = []
    real_fsync = os.fsync
    real_sync_folder = till_module.sync_folder
    real_create_key = till_module.create_key

    def track_fsync(fd: int) -> None:
        events.append("fsync")
        real_fsync(fd)

    def track_sync_folder(folder: Path) -> None:
        events.append("sync_folder")
        real_sync_folder(folder)

    def track_create_key(path: Path) -> bytes:
        db_file = tmp_path / "till.db"
        assert db_file.exists() and db_file.stat().st_size == 0
        if os.name != "nt":
            assert stat.S_IMODE(db_file.stat().st_mode) == 0o600
        events.append("create_key")
        return real_create_key(path)

    monkeypatch.setattr(os, "fsync", track_fsync)
    monkeypatch.setattr(till_module, "sync_folder", track_sync_folder)
    monkeypatch.setattr(till_module, "create_key", track_create_key)

    till, recovery = open_past_setup(tmp_path)
    till.close()

    assert len(recovery) == 1
    key_index = events.index("create_key")
    assert "fsync" in events[:key_index]
    assert "sync_folder" in events[:key_index]


def test_open_trial_recovers_from_empty_database_without_key(tmp_path: Path) -> None:
    (tmp_path / "till.db").touch()
    assert not (tmp_path / "till.key").exists()

    till, recovery = open_past_setup(tmp_path)
    assert (tmp_path / "till.key").exists()
    assert len(recovery) == 1
    assert len(till.products) == len(demo.PRODUCTS)
    till.keep([replace(till.admins()[0], passcode=hash_passcode("4821"))])
    till.close()

    again, again_recovery = open_past_setup(tmp_path)
    assert again_recovery == []
    assert len(again.products) == len(demo.PRODUCTS)
    again.close()


def test_stock_received_is_not_reported_unsaved_when_only_the_reread_fails(tmp_path: Path) -> None:
    till, _ = open_past_setup(tmp_path)
    real = till.store.products

    def fail(keys: object = None) -> list[object]:
        raise sqlcipher.OperationalError("busy")

    till.store.products = fail  # type: ignore[assignment,method-assign]
    till.receive_stock("bread", 12000)  # no SaveFailed: it was written
    till.store.products = real  # type: ignore[method-assign]
    assert till.store.stock("bread") == 20000
    assert till.products["bread"].stock != 20000
    till.put_product(till.products["coffee"])  # the next write reads the missed product too
    assert till.products["bread"].stock == 20000


def test_a_new_trial_asks_for_an_admin_passcode_and_keeps_it(tmp_path: Path) -> None:
    till, _ = open_past_setup(tmp_path)
    controller = Controller(till)
    controller.start("Alex")
    controller.go("admin")
    assert controller.view["lock"]["title"] == "Choose a passcode for Admin"
    enter(controller, "12")
    assert controller.view["lock"]["message"] == "Use 4 to 8 digits."
    enter(controller, "4821")
    enter(controller, "4822")
    assert "did not match" in controller.view["lock"]["message"]
    enter(controller, "4821")
    enter(controller, "4821")
    assert controller.view["screen"] == "admin"
    till.close()

    again, _ = open_past_setup(tmp_path)
    assert b"4821" not in again.people["Admin"].passcode.encode()
    assert again.people["Admin"].passcode.startswith("$argon2id$")
    controller = Controller(again)
    controller.start("Alex")
    controller.go("admin")
    enter(controller, "4821")
    assert controller.view["screen"] == "admin"


def test_the_count_of_wrong_tries_survives_a_restart(tmp_path: Path) -> None:
    till, _ = open_past_setup(tmp_path)
    controller = Controller(till)
    controller.now = lambda: 1000.0
    controller.monotonic = lambda: 50.0
    controller.start("Alex")
    admin(controller)
    controller.go("sell")
    controller.go("admin")
    for _attempt in range(5):
        enter(controller, "0000")
    till.close()
    again, _ = open_past_setup(tmp_path)
    assert (again.people["Admin"].failures, again.people["Admin"].locked_until) == (5, 1030.0)


def test_persisted_passcode_lockout_enforces_remaining_wait_and_clamps_on_restart(tmp_path: Path) -> None:
    till, _ = open_past_setup(tmp_path)
    controller = Controller(till)
    controller.now = lambda: 100_000.0
    controller.monotonic = lambda: 50.0
    controller.start("Alex")
    admin(controller)
    controller.go("sell")
    controller.go("admin")
    for _attempt in range(5):
        enter(controller, "0000")
    till.close()

    # Restart 5 seconds later: remaining 25s wait is enforced and anchored to monotonic time.
    again, _ = open_past_setup(tmp_path)
    restarted = Controller(again)
    wall = [100_005.0]
    mono = [10.0]
    restarted.now = lambda: wall[0]
    restarted.monotonic = lambda: mono[0]
    restarted.start("Alex")
    restarted.go("admin")
    enter(restarted)
    assert restarted.view["screen"] == "sell"
    assert "Wait 26 seconds" in restarted.view["lock"]["message"]
    wall[0] += 900.0  # forward wall-clock jump after restart must not clear the anchored lockout
    enter(restarted)
    assert restarted.view["screen"] == "sell"
    mono[0] += 26.0
    enter(restarted)
    assert restarted.view["screen"] == "admin"
    again.close()

    # Offline backward clock shift of 1 day before restart clamps restored wait to MAX_WAIT.
    skewed, _ = open_past_setup(tmp_path)
    skewed.keep([replace(skewed.people["Admin"], failures=5, locked_until=100_030.0)])
    skewed_ctrl = Controller(skewed)
    skewed_mono = [20.0]
    skewed_ctrl.now = lambda: 13_600.0
    skewed_ctrl.monotonic = lambda: skewed_mono[0]
    skewed_ctrl.start("Alex")
    skewed_ctrl.go("admin")
    enter(skewed_ctrl)
    assert skewed_ctrl.view["screen"] == "sell"
    assert f"Wait {MAX_WAIT + 1} seconds" in skewed_ctrl.view["lock"]["message"]
    skewed_mono[0] += MAX_WAIT
    enter(skewed_ctrl)
    assert skewed_ctrl.view["screen"] == "admin"
    skewed.close()


def test_a_database_from_before_passcodes_is_upgraded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with monkeypatch.context() as old:
        old.setattr(database, "MIGRATIONS", database.MIGRATIONS[:1])
        key = create_key(tmp_path / "till.key")
        db = database.connect(tmp_path / "till.db", key)
        db.execute("INSERT INTO product (key, name, price, category) VALUES ('tea', 'Tea', 250, 'Drinks')")
        db.execute("INSERT INTO setting VALUES ('setup.done', '1')")
        db.close()
    till, _ = open_past_setup(tmp_path)
    assert till.clerks() == demo.CLERKS and till.admins()[0].passcode == ""
    assert list(till.products) == ["tea"] and not till.products["tea"].hidden
    assert list(tmp_path.glob(f"till.db.before-{len(database.MIGRATIONS)}-from-1*"))
    plan = " ".join(
        row[3]
        for row in till.store.db.execute(
            "EXPLAIN QUERY PLAN SELECT coalesce(sum(quantity), 0) FROM stock_movement WHERE product_key = ?", ("tea",)
        ).fetchall()
    )
    assert "USING COVERING INDEX stock_by_product" in plan


def test_a_version_4_database_with_sales_is_upgraded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with monkeypatch.context() as old:
        old.setattr(database, "MIGRATIONS", database.MIGRATIONS[:4])
        db = database.connect(tmp_path / "till.db", create_key(tmp_path / "till.key"))
        db.execute(
            "INSERT INTO product (key, name, price, category, weighed, unit, counted)"
            " VALUES ('ham', 'Ham', 2000, 'Food', 1, 'kg', 1)"
        )
        db.execute("INSERT INTO setting VALUES ('setup.done', '1')")
        db.execute("INSERT INTO sale VALUES (1, 'c1', '2026-01-02T10:00:00+00:00', 'Alex', 1000, 0, 0, '')")
        db.execute("INSERT INTO sale_line VALUES (1, 0, 'ham', 'Ham', 2000, 'kg', 500, 1000, 1, 0, 0, 0, 0, 0)")
        db.execute("INSERT INTO payment VALUES (1, 0, 'Cash', 1000, 1000, 0, 0, 0, 0)")
        db.execute("INSERT INTO stock_movement VALUES (1, 'ham', '2026-01-02', 'sold', -500, 1, '')")
        db.close()
    till, _ = open_past_setup(tmp_path)
    assert till.store.db.execute("PRAGMA user_version").fetchone()[0] == len(database.MIGRATIONS)
    assert till.products["ham"].stock == -500
    assert till.store.db.execute("SELECT discount_kind, discount_label FROM sale_line").fetchone() == ("", "")
    quote = till.quotes(1, [500], False)[0]
    till.refund("r1", 1, "Alex", "Damaged", quote, frozenset({0}), False)
    assert quote.handover.cash == 1000 and till.products["ham"].stock == 0
    # What later versions added works on it too.
    day = till.day_totals()  # no day was ever closed, so the old sale is in it
    assert (day.since, day.cash_sales, day.cash_refunds) == ("", 1000, 1000)
    assert not till.needs_setup  # its key was shown when it was set up
    assert till.close_day("Admin", day, 0, 500).difference == 500
    day = till.day_totals()
    assert (day.opening_float, day.sales_by_method, day.refunds_by_method) == (500, (), ())
    basket = Sale(tax=till.tax, methods=till.methods)
    basket.add_weighed(till.products["ham"], 300, 50, "manual")
    assert till.park("Alex", basket, "c2").lines[0].gross_weight == 300
    basket.start_card("Debit", 100)
    till.save_pending("c3", "Alex", basket)
    assert till.store.pending_checkouts()[0].sale.lines[0].gross_weight == 300
    till.import_products([replace(till.products["ham"], barcode="501", stock=4000)], {"ham": 4000})
    again = till.store.products(["ham"])[0]
    assert (again.barcode, again.stock) == ("501", 4000)
    assert till.past_sale(1).names == ["Ham"]


def test_a_count_that_cannot_be_saved_is_said_on_the_lock_screen(tmp_path: Path) -> None:
    till, _ = open_past_setup(tmp_path)
    controller = Controller(till)
    controller.start("Alex")
    admin(controller)
    controller.go("sell")
    till.store.db.execute("CREATE TRIGGER fail BEFORE UPDATE ON person BEGIN SELECT RAISE(ABORT, 'disk full'); END")
    controller.go("admin")
    enter(controller, "0000")
    assert "The disk is full. Free some space and try again." in controller.view["lock"]["message"]


def test_a_new_trial_has_a_passcode_chosen_before_an_admin_discount(tmp_path: Path) -> None:
    till, _ = open_past_setup(tmp_path)
    controller = Controller(till)
    controller.start("Alex")
    controller.tap("coffee")
    controller.openDiscount()
    controller.adminDiscount()
    assert controller.view["lock"]["title"] == "Choose a passcode for Admin"
    enter(controller, "4821")
    enter(controller, "4821")
    assert controller.view["discount"]["mode"] == "admin" and controller.view["screen"] == "sell"


def test_wrong_discount_codes_are_still_counted_after_a_restart(tmp_path: Path) -> None:
    till, _ = open_past_setup(tmp_path)
    for _attempt in range(5):
        till.try_code("000", 100.0)
    till.close()
    again, _ = open_past_setup(tmp_path)
    assert again.try_code("000", 101.0)[1] == 30


def test_persisted_discount_code_lockout_anchors_and_clamps_on_restart(tmp_path: Path) -> None:
    till, _ = open_past_setup(tmp_path)
    controller = Controller(till)
    controller.now = lambda: 100_000.0
    controller.monotonic = lambda: 50.0
    controller.start("Alex")
    controller.tap("bread")
    controller.openDiscount()
    controller.discountCode()
    for _attempt in range(5):
        type_keys(controller, "9")
        controller.applyCode()
    till.close()

    # Restart 5 seconds later: remaining 25s wait is enforced and immune to forward wall-clock jumps.
    again, _ = open_past_setup(tmp_path)
    restarted = Controller(again)
    wall = [100_005.0]
    mono = [10.0]
    restarted.now = lambda: wall[0]
    restarted.monotonic = lambda: mono[0]
    restarted.start("Alex")
    restarted.tap("bread")
    restarted.openDiscount()
    restarted.discountCode()
    type_keys(restarted, "9")
    restarted.applyCode()
    assert "Wait 26 seconds" in restarted.view["message"]
    wall[0] += 900.0
    type_keys(restarted, "9")
    restarted.applyCode()
    assert "Wait 26 seconds" in restarted.view["message"]
    again.close()

    # Offline backward clock shift of 1 day before restart clamps restored wait to MAX_WAIT.
    skewed, _ = open_past_setup(tmp_path)
    skewed_ctrl = Controller(skewed)
    skewed_mono = [20.0]
    skewed_ctrl.now = lambda: 13_600.0
    skewed_ctrl.monotonic = lambda: skewed_mono[0]
    skewed_ctrl.start("Alex")
    skewed_ctrl.tap("bread")
    skewed_ctrl.openDiscount()
    skewed_ctrl.discountCode()
    type_keys(skewed_ctrl, "9")
    skewed_ctrl.applyCode()
    assert f"Wait {MAX_WAIT + 1} seconds" in skewed_ctrl.view["message"]
    skewed_mono[0] += MAX_WAIT + 1
    type_keys(skewed_ctrl, "9")
    skewed_ctrl.applyCode()
    assert "No discount has that code." in skewed_ctrl.view["message"]
    skewed.close()


def test_sitting_out_the_longest_wait_does_not_give_a_new_set_of_tries(tmp_path: Path) -> None:
    till, _ = open_past_setup(tmp_path)
    now = 100.0
    for _attempt in range(12):
        till.try_code("000", now)
        now += 901
    till.try_code("000", now)
    assert till.try_code("000", now + 1)[1] > 800


def test_stock_and_new_products_stay_right_when_the_reread_fails(tmp_path: Path) -> None:
    till, _ = open_past_setup(tmp_path)
    real = till.store.products

    def fail(keys: object = None) -> list[object]:
        raise sqlcipher.OperationalError("busy")

    till.store.products = fail  # type: ignore[assignment,method-assign]
    till.receive_stock("bread", 2000)  # saved, but the screen still shows 8
    assert till.products["bread"].stock == 8000
    till.correct_stock("bread", 5000, "Stock count")
    assert till.store.stock("bread") == 5000
    till.store.products = real  # type: ignore[method-assign]
    till.store.products = fail  # type: ignore[assignment,method-assign]
    controller = Controller(till)
    controller.start("Alex")
    admin(controller)
    controller.newProduct()
    for letter in "plum":
        controller.nameKey(letter)
    controller.nameOk()
    controller.key("2")
    controller.savePrice()
    assert controller.view["admin"]["name"] == "Plum"


def test_post_write_refreshes_only_affected_products_and_preserves_order(tmp_path: Path) -> None:
    till, _ = open_past_setup(tmp_path)
    original_order = list(till.products)
    calls: list[tuple[str, ...] | None] = []
    real = till.store.products

    def spy(keys: object = None) -> list[object]:
        calls.append(None if keys is None else tuple(keys))  # type: ignore[arg-type]
        return real(keys)  # type: ignore[arg-type,return-value]

    till.store.products = spy  # type: ignore[assignment,method-assign]

    # Selling only an uncounted item skips the reload completely.
    controller = Controller(till)
    controller.start("Alex")
    sell(controller, "coffee")
    assert calls == []

    # Selling a counted + uncounted basket reloads only the counted product key.
    controller.newSale()
    sell(controller, "bread", "coffee")
    assert calls == [("bread",)]
    assert till.products["bread"].stock == 7000
    assert list(till.products) == original_order

    # Editing an existing product refreshes only that key and keeps insertion order.
    calls.clear()
    till.put_product(replace(till.products["coffee"], price=315))
    assert calls == [("coffee",)]
    assert till.products["coffee"].price == 315
    assert list(till.products) == original_order

    # Adding a new product refreshes only that key and appends it at the end.
    calls.clear()
    plum = replace(till.products["coffee"], key="plum", name="Plum", price=200, barcode="")
    till.put_product(plum)
    assert calls == [("plum",)]
    assert list(till.products) == [*original_order, "plum"]

    # Receiving stock and correcting stock refresh only that key.
    calls.clear()
    till.receive_stock("bread", 5000)
    assert calls == [("bread",)]
    assert till.products["bread"].stock == 12000

    calls.clear()
    till.correct_stock("bread", 9000, "Stock count")
    assert calls == [("bread",)]
    assert till.products["bread"].stock == 9000

    # Refunding without restock skips reload; refunding with restock refreshes only the restocked counted key.
    calls.clear()
    quote = till.quotes(2, [1000, 0], False)[0]
    till.refund("r1", 2, "Alex", "returned", quote, frozenset(), False)
    assert calls == []

    # A second sale to test restocking on refund.
    controller.newSale()
    sell(controller, "bread")
    calls.clear()
    quote = till.quotes(3, [1000], False)[0]
    till.refund("r2", 3, "Alex", "returned", quote, frozenset({0}), False)
    assert calls == [("bread",)]
    assert till.products["bread"].stock == 9000


def test_the_till_itself_refuses_a_reversal_without_the_passcode_or_the_void(tmp_path: Path) -> None:
    till, _ = open_past_setup(tmp_path)
    controller = Controller(till)
    controller.start("Alex")
    admin(controller)  # chooses the passcode
    controller.go("sell")
    controller.tap("coffee")
    sale = controller.sale
    sale.pay_exact("Debit", 100)
    with pytest.raises(ValueError, match="void"):
        till.reverse_payments("v1", "c1", "Alex", sale, frozenset(), "1234", 1000.0)
    attempt, _ = till.reverse_payments("v1", "c1", "Alex", sale, frozenset({0}), "0000", 1000.0)
    assert attempt.person is None and sale.paid == 100 and till.people["Admin"].failures == 1
    count = "SELECT count(*) FROM payment_reversal"
    assert till.store.db.execute(count).fetchone()[0] == 0
    attempt, _ = till.reverse_payments("v1", "c1", "Alex", sale, frozenset({0}), "1234", 1000.0)
    assert attempt.person and sale.payments == []
    till.close()
    again, _ = open_past_setup(tmp_path)
    assert again.store.db.execute(count).fetchone()[0] == 1


def test_the_drawers_cash_is_right_after_a_restart(tmp_path: Path) -> None:
    till, _ = open_past_setup(tmp_path)
    controller = Controller(till)
    controller.start("Alex")
    sell(controller, "bread")  # $6.50 in cash
    controller.newSale()
    controller.openDrawer("float_top_up")
    type_keys(controller, "100")
    controller.drawerReason("Add change")
    controller.drawerConfirm()
    while controller.view["lock"]:  # chosen, typed again, and that same typing allows the top-up
        enter(controller)
    assert "Float Top-Up of $100.00" in controller.view["drawer"]["done"]
    till.close()

    again, _ = open_past_setup(tmp_path)
    controller = Controller(again)
    controller.start("Alex")
    assert controller._day().expected == 10650
    controller.openDrawer("cash_drop")
    type_keys(controller, "106.51")
    controller.drawerReason("Safe drop")
    controller.drawerConfirm()
    asking = controller.view["drawer"]["asking"]
    assert "$106.50" in asking and "opening float" in asking


def test_parked_carts_survive_a_restart_as_they_were(tmp_path: Path) -> None:
    till, _ = open_past_setup(tmp_path)
    controller = Controller(till)
    controller.start("Alex")
    admin(controller, "settings")
    controller.toggleTax()
    controller.go("sell")

    # Basket 1: piece item + weighed typed item + note
    controller.tap("bread")
    controller.tap("cheese")
    type_keys(controller, "0.35")
    controller.acceptEntry()
    controller.holdCart()
    controller.editParkedNote(1)
    for letter in "wait":
        controller.nameKey(letter)
    controller.nameOk()

    # Basket 2: coffee (we will later change its price and hide it)
    controller.tap("coffee")
    controller.holdCart()
    assert controller.view["parkedCount"] == 2
    assert till.products["bread"].stock == 8000
    assert till.store.sale_count() == 0

    # Change coffee price and hide it before restart
    admin(controller)
    controller.pick("coffee")
    controller.editPrice()
    type_keys(controller, "4.00")
    controller.savePrice()
    controller.toggleHidden()
    till.close()

    # Restart from encrypted SQLCipher database
    reopened, recovery = open_past_setup(tmp_path)
    assert recovery == []
    c2 = Controller(reopened)
    c2.start("Alex")
    assert c2.view["parkedCount"] == 2

    # Resume basket 1 (weighed + taxed + note survived)
    c2.toggleParked()
    labels = {row["id"]: row["label"] for row in c2.view["parked"]}
    assert "Wait" in labels[1]
    c2.resumeParked(1)
    assert c2.view["parkedCount"] == 1
    assert c2.view["cart"][0]["name"] == "Bread loaf"
    assert "Typed" in c2.view["cart"][1]["detail"] and c2.view["cart"][1]["quantity"] == "0.35 kg"
    assert c2.view["taxText"] != ""

    # Complete basket 1 and check stock drops only on checkout
    c2.go("pay")
    c2.quickCash(0)
    c2.acceptCash()
    c2.newSale()
    assert reopened.products["bread"].stock == 7000

    # Resume basket 2: keeps original $2.75 snapshot and flags removed product
    c2.resumeParked(2)
    assert c2.view["parkedCount"] == 0
    assert c2.view["cart"][0]["total"] == "$2.75"
    assert "Removed from catalogue" in c2.view["cart"][0]["detail"]
    told = " ".join(c2.view["notice"]["lines"])
    assert "removed from the catalogue" in told and "Coffee is $4.00 now. This basket keeps $2.75." in told
    reopened.close()


def test_a_resumed_basket_comes_back_after_a_crash(tmp_path: Path) -> None:
    till, _ = open_past_setup(tmp_path)
    controller = Controller(till)
    controller.start("Alex")
    controller.tap("bread")
    controller.holdCart()
    controller.tap("coffee")
    controller.resumeParked(1)  # the coffee is held as 2
    assert [cart.id for cart in till.parked] == [2]
    till.close()  # the till stops with the first basket on screen

    again, _ = open_past_setup(tmp_path)
    controller = Controller(again)
    controller.start("Alex")
    assert controller.view["count"] == 0 and controller.view["parkedCount"] == 2
    controller.toggleParked()
    rows = {row["id"]: row for row in controller.view["parked"]}
    assert "Not finished" in rows[1]["warnings"] and not rows[2]["warnings"]
    controller.resumeParked(1)
    assert "money was taken" in controller.view["notice"]["lines"][0]
    controller.answerNotice(True)
    controller.go("pay")
    controller.quickCash(0)
    controller.acceptCash()
    again.close()

    last, _ = open_past_setup(tmp_path)
    assert [cart.id for cart in last.parked] == [2] and last.sale_count() == 1


def test_reversed_payments_still_belong_to_a_sale_that_was_parked(tmp_path: Path) -> None:
    till, _ = open_past_setup(tmp_path)
    controller = Controller(till)
    controller.start("Alex")
    controller.tap("bread")
    controller.go("pay")
    controller.quickCash(500)
    controller.acceptCash()
    controller.go("sell")
    controller.holdCart()  # part paid: it cannot be parked
    assert till.parked == [] and controller.sale.paid == 500
    controller.startReverse()
    controller.confirmReverse()
    while controller.view["lock"]:
        enter(controller)
    controller.holdCart()
    controller.resumeParked(1)
    controller.go("pay")
    controller.quickCash(0)
    controller.acceptCash()
    assert till.store.db.execute(
        "SELECT count(*) FROM payment_reversal r JOIN sale s ON s.checkout = r.checkout"
    ).fetchone() == (1,)


def test_a_missing_key_is_reported_in_a_window_when_there_is_no_terminal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    till, _ = open_past_setup(tmp_path)
    till.close()
    (tmp_path / "till.key").unlink()
    said: list[str] = []
    monkeypatch.setattr(start, "show_problem", said.append)
    monkeypatch.setattr(sys, "stderr", None)
    assert start.main(["--trial", str(tmp_path)]) == start.COULD_NOT_START
    assert "Restore till.key" in said[0]


def test_the_null_device_is_not_a_terminal() -> None:
    with open(os.devnull, "w") as nowhere:
        assert not start.in_terminal(nowhere)


def test_pyproject_defines_napos_gui_entry_point() -> None:
    pyproject = tomllib.loads((Path(__file__).resolve().parent.parent / "pyproject.toml").read_text(encoding="utf-8"))
    project = pyproject["project"]
    assert project["scripts"]["napos"] == "napos.__main__:main"
    assert project["gui-scripts"]["napos-gui"] == "napos.__main__:main"


def _fake_tty_stream() -> SimpleNamespace:
    return SimpleNamespace(isatty=lambda: True, fileno=lambda: 2)


def _simulate_windows_console(monkeypatch: pytest.MonkeyPatch, console_mode_result: int) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setitem(sys.modules, "msvcrt", SimpleNamespace(get_osfhandle=lambda _fd: 42))
    monkeypatch.setattr(
        ctypes,
        "windll",
        SimpleNamespace(kernel32=SimpleNamespace(GetConsoleMode=lambda _handle, _mode: console_mode_result)),
        raising=False,
    )


def test_windows_console_mode_controls_in_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    stream = _fake_tty_stream()
    _simulate_windows_console(monkeypatch, 0)
    assert not start.in_terminal(stream)  # type: ignore[arg-type]

    _simulate_windows_console(monkeypatch, 1)
    assert start.in_terminal(stream)  # type: ignore[arg-type]


@pytest.mark.parametrize("consoleless_mode", ["stderr_none", "win32_no_console"])
def test_consoleless_launch_shows_window_for_till_in_use_and_missing_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, consoleless_mode: str
) -> None:
    if consoleless_mode == "stderr_none":
        monkeypatch.setattr(sys, "stderr", None)
    else:
        _simulate_windows_console(monkeypatch, 0)
        monkeypatch.setattr(sys, "stderr", _fake_tty_stream())

    said: list[str] = []
    monkeypatch.setattr(start, "show_problem", said.append)

    till, _ = open_past_setup(tmp_path)
    try:
        assert start.main(["--trial", str(tmp_path)]) == start.COULD_NOT_START
        assert len(said) == 1 and "already open" in said[0]
    finally:
        till.close()

    (tmp_path / "till.key").unlink()
    assert start.main(["--trial", str(tmp_path)]) == start.COULD_NOT_START
    assert len(said) == 2 and "Restore till.key" in said[1]


def test_show_problem_handles_missing_stdio_streams(monkeypatch: pytest.MonkeyPatch) -> None:
    created_apps: list[list[str]] = []
    dialogs: list[tuple[object, str, str]] = []

    class FakeApp:
        def __init__(self, argv: list[str]) -> None:
            created_apps.append(argv)

    class FakeMessageBox:
        @staticmethod
        def critical(parent: object, title: str, text: str) -> None:
            dialogs.append((parent, title, text))

    monkeypatch.setattr(sys, "stderr", None)
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(start, "QApplication", FakeApp)
    monkeypatch.setattr(start, "QMessageBox", FakeMessageBox)
    monkeypatch.setattr(start, "use_bundled_font", lambda: "Inter")

    start.show_problem("Restore till.key")
    assert len(created_apps) == 1
    assert dialogs == [(None, "Not Another POS", "Restore till.key")]


def test_show_problem_loads_bundled_font_before_dialog(monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[str] = []

    class FakeApp:
        def __init__(self, argv: list[str]) -> None:
            events.append("app")

    class FakeMessageBox:
        @staticmethod
        def critical(parent: object, title: str, text: str) -> None:
            events.append("dialog")

    def fake_font() -> str:
        events.append("font")
        return "Inter"

    monkeypatch.setattr(sys, "stderr", None)
    monkeypatch.setattr(start, "QApplication", FakeApp)
    monkeypatch.setattr(start, "QMessageBox", FakeMessageBox)
    monkeypatch.setattr(start, "use_bundled_font", fake_font)

    start.show_problem("Restore till.key")
    assert events == ["app", "font", "dialog"]


def test_show_problem_opens_dialog_when_bundled_font_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    dialogs: list[tuple[object, str, str]] = []

    class FakeApp:
        def __init__(self, argv: list[str]) -> None:
            pass

    class FakeMessageBox:
        @staticmethod
        def critical(parent: object, title: str, text: str) -> None:
            dialogs.append((parent, title, text))

    def broken_font() -> str:
        raise RuntimeError("the font Inter-Regular.otf could not be loaded")

    monkeypatch.setattr(sys, "stderr", None)
    monkeypatch.setattr(start, "QApplication", FakeApp)
    monkeypatch.setattr(start, "QMessageBox", FakeMessageBox)
    monkeypatch.setattr(start, "use_bundled_font", broken_font)

    start.show_problem("Restore till.key")
    assert dialogs == [(None, "Not Another POS", "Restore till.key")]


def test_open_trial_restricts_existing_folder_key_and_database(tmp_path: Path) -> None:
    folder = tmp_path / "trial"
    folder.mkdir(mode=0o755)
    if os.name != "nt":
        os.chmod(folder, 0o755)
    till, _ = open_past_setup(folder)
    try:
        if os.name != "nt":
            assert stat.S_IMODE(folder.stat().st_mode) == 0o700
            assert stat.S_IMODE((folder / "till.key").stat().st_mode) == 0o600
            assert stat.S_IMODE((folder / "till.db").stat().st_mode) == 0o600
    finally:
        till.close()


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits are not enforced on Windows")
def test_a_folder_already_in_use_keeps_its_permissions(tmp_path: Path) -> None:
    folder = tmp_path / "shared"
    folder.mkdir()
    (folder / "somebody.txt").write_text("x")
    os.chmod(folder, 0o775)
    for _ in range(2):
        till, _ = open_past_setup(folder)
        till.close()
        assert stat.S_IMODE(folder.stat().st_mode) == 0o775
        assert stat.S_IMODE((folder / "till.key").stat().st_mode) == 0o600


@pytest.mark.parametrize("with_key", [True, False])
def test_an_emptied_database_does_not_cost_the_sales_beside_it(tmp_path: Path, with_key: bool) -> None:
    till, _ = open_past_setup(tmp_path)
    till.close()
    (tmp_path / "till.db").write_bytes(b"")
    (tmp_path / "till.db-wal").write_bytes(b"sales")
    if not with_key:
        (tmp_path / "till.key").unlink()
    with pytest.raises(FileNotFoundError, match="from a backup"):
        open_past_setup(tmp_path)
    assert (tmp_path / "till.db-wal").read_bytes() == b"sales"
    assert (tmp_path / "till.key").exists() == with_key


def test_a_kill_before_the_key_was_written_is_finished_on_the_next_start(tmp_path: Path) -> None:
    (tmp_path / "till.db").touch()
    (tmp_path / "till.key").touch()
    till, shown = open_past_setup(tmp_path)
    assert shown == [recovery_text(read_key(tmp_path / "till.key"))]
    if os.name != "nt":
        assert stat.S_IMODE((tmp_path / "till.key").stat().st_mode) == 0o600
    till.close()


def test_a_key_is_never_replaced_beside_a_database_with_content(tmp_path: Path) -> None:
    till, _ = open_past_setup(tmp_path)
    till.close()
    saved = (tmp_path / "till.db").read_bytes()
    (tmp_path / "till.key").write_bytes(b"")
    with pytest.raises(ValueError, match="not a database key"):
        open_past_setup(tmp_path)
    assert (tmp_path / "till.key").read_bytes() == b"" and (tmp_path / "till.db").read_bytes() == saved
    # Nor is one that is only cut short, even while the database is empty.
    (tmp_path / "till.db").write_bytes(b"")
    (tmp_path / "till.key").write_bytes(b"half a key")
    with pytest.raises(ValueError, match="not a database key"):
        open_past_setup(tmp_path)
    assert (tmp_path / "till.key").read_bytes() == b"half a key"


HOLD = """
import sys, time
from pathlib import Path
from napos import demo
from napos.services.till import open_trial
till = open_trial(Path(sys.argv[1]), demo.PRODUCTS, demo.TAX, demo.people())
print("open", flush=True)
time.sleep(60)
"""


def test_one_folder_is_open_in_one_till_at_a_time(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    other = subprocess.Popen([sys.executable, "-c", HOLD, str(tmp_path)], stdout=subprocess.PIPE, text=True)
    try:
        assert other.stdout and other.stdout.readline().strip() == "open"
        with pytest.raises(TillInUse, match="already open"):
            open_past_setup(tmp_path)
    finally:
        other.kill()  # as a crash would: nothing is tidied up
        other.communicate()
    till, _ = open_past_setup(tmp_path)
    with pytest.raises(TillInUse):  # also within one program
        open_past_setup(tmp_path)
    till.close()
    open_past_setup(tmp_path)[0].close()


def test_a_second_copy_says_so_instead_of_starting(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    till, _ = open_past_setup(tmp_path)
    said: list[str] = []
    monkeypatch.setattr(start, "show_problem", said.append)
    assert start.main(["--trial", str(tmp_path)]) == start.COULD_NOT_START
    assert "already open" in said[0]
    till.close()


def test_a_start_that_fails_lets_go_of_the_folder(tmp_path: Path) -> None:
    broken = [replace(demo.PRODUCTS[0], tax="no-such-rate")]
    with pytest.raises(ValueError):
        open_trial(tmp_path, broken, demo.TAX, demo.people())
    open_past_setup(tmp_path)[0].close()


def test_an_upgraded_till_without_an_admin_passcode_goes_through_setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Otherwise whoever taps Admin first chooses the passcode."""
    with monkeypatch.context() as old:
        old.setattr(database, "MIGRATIONS", database.MIGRATIONS[:13])
        db = database.connect(tmp_path / "till.db", create_key(tmp_path / "till.key"))
        db.execute("INSERT INTO setting VALUES ('setup.done', '1')")
        db.execute("INSERT INTO person (name, admin) VALUES ('Admin', 1), ('Alex', 0)")
        db.execute("INSERT INTO product (key, name, price, category) VALUES ('tea', 'Tea', 250, 'Drinks')")
        db.close()
    till = open_trial(tmp_path, demo.PRODUCTS, demo.TAX, demo.people())
    assert till.needs_setup and till.recovery_key
    assert Controller(till).view["screen"] == "setup"
    till.complete_setup("4821")
    till.close()
    again = open_trial(tmp_path, demo.PRODUCTS, demo.TAX, demo.people())
    assert not again.needs_setup and again.admins()[0].passcode
    again.close()


@pytest.mark.parametrize(
    ("exc", "expected", "raw"),
    [
        (
            OSError(errno.ENOSPC, "No space left on device"),
            "The disk is full. Free some space and try again.",
            "No space",
        ),
        (
            sqlcipher.OperationalError("database is locked"),
            "The database is busy. Wait a moment and try again.",
            "database is locked",
        ),
        (
            PermissionError(errno.EACCES, "Permission denied"),
            "Cannot write to the till folder. Check permissions and try again.",
            "Permission denied",
        ),
        (
            sqlcipher.OperationalError("attempt to write a readonly database"),
            "Cannot write to the till folder. Check permissions and try again.",
            "readonly",
        ),
        (
            sqlcipher.DatabaseError("file is not a database"),
            "Could not save to the till database. Try again.",
            "not a database",
        ),
        (
            sqlcipher.IntegrityError("UNIQUE constraint failed: product.barcode"),
            "Could not save to the till database. Try again.",
            "UNIQUE constraint failed",
        ),
    ],
)
def test_writing_translates_errors_and_logs_technical_details(
    caplog: pytest.LogCaptureFixture, exc: Exception, expected: str, raw: str
) -> None:
    with (
        caplog.at_level(logging.ERROR, logger="napos.services.till"),
        pytest.raises(SaveFailed) as caught,
        writing(),
    ):
        raise exc
    assert str(caught.value) == expected
    assert raw not in str(caught.value)
    assert any(raw in (r.exc_text or "") or raw in str(r.exc_info) for r in caplog.records)


@pytest.mark.parametrize(
    "exc",
    [
        ValueError("something was saved since the count; count again"),
        sqlcipher.IntegrityError("only stock received and not paid for yet can go with a payout"),
    ],
)
def test_writing_preserves_plain_domain_messages(exc: Exception) -> None:
    with pytest.raises(SaveFailed) as caught, writing():
        raise exc
    assert str(caught.value) == str(exc)


def test_a_log_without_its_database_is_kept_and_says_to_move_it_aside(tmp_path: Path) -> None:
    open_trial(tmp_path, demo.PRODUCTS, demo.TAX).close()
    (tmp_path / "till.db").unlink()
    (tmp_path / "till.db-wal").write_bytes(b"sales")
    with pytest.raises(FileNotFoundError, match=r"move till\.db-wal and till\.db-shm"):
        open_trial(tmp_path, demo.PRODUCTS, demo.TAX)
    assert (tmp_path / "till.db-wal").read_bytes() == b"sales"
    assert not (tmp_path / "till.db").exists()


def test_resume_cannot_open_a_selling_till(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="Maintenance"):
        start.till_for(["--resume", str(tmp_path)])
    assert not list(tmp_path.iterdir())
