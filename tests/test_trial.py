"""The screens on a real encrypted database: what is sold stays sold."""

import io
import os
import stat
import sys
from dataclasses import replace
from pathlib import Path

import pytest
from sqlcipher3 import dbapi2 as sqlcipher

from napos import __main__ as start
from napos import demo
from napos.__main__ import NeedsTerminal, show_recovery, till_for
from napos.data import database
from napos.data.keys import create_key, read_key, recovery_text
from napos.domain.sale import Sale
from napos.services.till import Till, open_trial
from napos.ui.controller import Controller


def open_in(folder: Path) -> tuple[Till, list[str]]:
    shown: list[str] = []
    till = open_trial(folder, demo.PRODUCTS, demo.TAX, demo.METHODS, shown.append, demo.people())
    return till, shown


def enter(controller: Controller, code: str = "1234") -> None:
    for digit in code:
        controller.lockKey(digit)
    controller.lockOk()


def admin(controller: Controller, screen: str = "admin") -> None:
    """Open an admin screen, giving the passcode (or choosing it) when asked."""
    controller.go(screen)
    while controller.view["lock"]:
        enter(controller)


def sell(controller: Controller, *keys: str) -> None:
    for key in keys:
        controller.tap(key)
    controller.go("pay")
    controller.quickCash(0)
    controller.acceptCash()


def test_sales_stock_prices_and_tax_survive_a_restart(tmp_path: Path) -> None:
    till, recovery = open_in(tmp_path)
    assert len(recovery) == 1
    controller = Controller(till)
    controller.start("Alex")
    sell(controller, "bread", "coffee")
    assert controller.view["screen"] == "saved" and controller.view["saved"]["receipt"] == "1"
    controller.newSale()
    admin(controller)
    controller.pick("coffee")
    controller.editPrice()
    for pressed in "3.10":
        controller.key(pressed)
    controller.savePrice()
    admin(controller, "settings")
    controller.toggleTax()
    till.store.db.close()

    again, recovery = open_in(tmp_path)
    assert recovery == []
    assert again.products["bread"].stock == 7000
    assert again.products["coffee"].price == 310
    assert again.tax.enabled
    assert again.store.db.execute("SELECT count(*), sum(total) FROM sale").fetchone() == (1, 925)


def test_a_sale_that_cannot_be_saved_stays_on_screen(tmp_path: Path) -> None:
    till, _ = open_in(tmp_path)
    till.store.db.execute("CREATE TRIGGER fail BEFORE INSERT ON sale BEGIN SELECT RAISE(ABORT, 'disk full'); END")
    controller = Controller(till)
    controller.start("Alex")
    sell(controller, "coffee")
    view = controller.view
    assert view["screen"] == "pay" and view["pay"]["unsaved"] and "disk full" in view["message"]
    controller.go("sell")
    assert controller.view["screen"] == "pay"
    till.store.db.execute("DROP TRIGGER fail")
    controller.saveAgain()
    assert controller.view["screen"] == "saved"
    assert till.store.db.execute("SELECT count(*) FROM sale").fetchone()[0] == 1


def test_close_day_is_enabled_in_a_trial_with_real_totals(tmp_path: Path) -> None:
    till, _ = open_in(tmp_path)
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
    till, _ = open_in(tmp_path)
    till.store.db.close()
    (tmp_path / "till.key").unlink()
    with pytest.raises(FileNotFoundError):
        open_in(tmp_path)
    assert not (tmp_path / "till.key").exists()


def test_an_admin_change_that_cannot_be_saved_says_so(tmp_path: Path) -> None:
    till, _ = open_in(tmp_path)
    till.store.db.execute("CREATE TRIGGER fail BEFORE UPDATE ON product BEGIN SELECT RAISE(ABORT, 'disk full'); END")
    controller = Controller(till)
    controller.start("Alex")
    admin(controller)
    controller.pick("coffee")
    controller.toggleCounted()
    assert "disk full" in controller.view["message"] and not controller.view["admin"]["counted"]


def test_change_owed_stays_on_screen_when_a_cash_sale_cannot_be_saved(tmp_path: Path) -> None:
    till, _ = open_in(tmp_path)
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
    shown: list[str] = []
    with pytest.raises(ValueError):
        open_trial(tmp_path, broken, demo.TAX, demo.METHODS, shown.append, demo.people())
    till, again = open_in(tmp_path)
    assert shown == again and len(again) == 1
    assert len(till.products) == len(demo.PRODUCTS) and till.products["bread"].stock == 8000


def test_counting_switched_on_again_starts_from_nothing(tmp_path: Path) -> None:
    till, _ = open_in(tmp_path)
    controller = Controller(till)
    controller.start("Alex")
    admin(controller)
    controller.pick("bread")
    controller.toggleCounted()
    controller.toggleCounted()
    assert till.products["bread"].stock == 0


def test_a_missing_database_is_not_replaced_by_an_empty_one(tmp_path: Path) -> None:
    till, _ = open_in(tmp_path)
    till.store.db.close()
    (tmp_path / "till.db").rename(tmp_path / "moved.db")
    with pytest.raises(FileNotFoundError):
        open_in(tmp_path)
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

    till, recovery = open_in(tmp_path)
    till.store.db.close()

    assert len(recovery) == 1
    key_index = events.index("create_key")
    assert "fsync" in events[:key_index]
    assert "sync_folder" in events[:key_index]


def test_open_trial_recovers_from_empty_database_without_key(tmp_path: Path) -> None:
    (tmp_path / "till.db").touch()
    assert not (tmp_path / "till.key").exists()

    till, recovery = open_in(tmp_path)
    assert (tmp_path / "till.key").exists()
    assert len(recovery) == 1
    assert len(till.products) == len(demo.PRODUCTS)
    till.store.db.close()

    again, again_recovery = open_in(tmp_path)
    assert again_recovery == []
    assert len(again.products) == len(demo.PRODUCTS)
    again.store.db.close()


def test_stock_received_is_not_reported_unsaved_when_only_the_reread_fails(tmp_path: Path) -> None:
    till, _ = open_in(tmp_path)
    real = till.store.products

    def fail(keys: object = None) -> list[object]:
        raise sqlcipher.OperationalError("busy")

    till.store.products = fail  # type: ignore[assignment,method-assign]
    till.receive("bread", 12)  # no SaveFailed: it was written
    till.store.products = real  # type: ignore[method-assign]
    assert till.store.stock("bread") == 20000
    assert till.products["bread"].stock != 20000
    till.put_product(till.products["coffee"])  # the next write reads the missed product too
    assert till.products["bread"].stock == 20000


def test_a_new_trial_asks_for_an_admin_passcode_and_keeps_it(tmp_path: Path) -> None:
    till, _ = open_in(tmp_path)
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
    till.store.db.close()

    again, _ = open_in(tmp_path)
    assert b"4821" not in again.people["Admin"].passcode.encode()
    assert again.people["Admin"].passcode.startswith("$argon2id$")
    controller = Controller(again)
    controller.start("Alex")
    controller.go("admin")
    enter(controller, "4821")
    assert controller.view["screen"] == "admin"


def test_the_count_of_wrong_tries_survives_a_restart(tmp_path: Path) -> None:
    till, _ = open_in(tmp_path)
    controller = Controller(till)
    controller.now = lambda: 1000.0
    controller.start("Alex")
    admin(controller)
    controller.go("sell")
    controller.go("admin")
    for _attempt in range(5):
        enter(controller, "0000")
    till.store.db.close()
    again, _ = open_in(tmp_path)
    assert (again.people["Admin"].failures, again.people["Admin"].locked_until) == (5, 1030.0)


def test_a_database_from_before_passcodes_is_upgraded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with monkeypatch.context() as old:
        old.setattr(database, "MIGRATIONS", database.MIGRATIONS[:1])
        key = create_key(tmp_path / "till.key")
        db = database.connect(tmp_path / "till.db", key)
        db.execute("INSERT INTO product (key, name, price, category) VALUES ('tea', 'Tea', 250, 'Drinks')")
        db.execute("INSERT INTO setting VALUES ('setup.done', '1')")
        db.close()
    till, _ = open_in(tmp_path)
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
    till, _ = open_in(tmp_path)
    assert till.store.db.execute("PRAGMA user_version").fetchone()[0] == len(database.MIGRATIONS)
    assert till.products["ham"].stock == -500
    assert till.store.db.execute("SELECT discount_kind, discount_label FROM sale_line").fetchone() == ("", "")
    quote = till.quotes(1, [500], 5, False)[0]
    till.refund("r1", 1, "Alex", "Damaged", quote, frozenset({0}), 5, False)
    assert quote.handover.cash == 1000 and till.products["ham"].stock == 0
    # What later versions added works on it too.
    assert (till.drawer_day().sales, till.drawer_day().refunds) == (0, 1000)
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
    till, _ = open_in(tmp_path)
    controller = Controller(till)
    controller.start("Alex")
    admin(controller)
    controller.go("sell")
    till.store.db.execute("CREATE TRIGGER fail BEFORE UPDATE ON person BEGIN SELECT RAISE(ABORT, 'disk full'); END")
    controller.go("admin")
    enter(controller, "0000")
    assert "disk full" in controller.view["lock"]["message"]


def test_a_new_trial_has_a_passcode_chosen_before_an_admin_discount(tmp_path: Path) -> None:
    till, _ = open_in(tmp_path)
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
    till, _ = open_in(tmp_path)
    for _attempt in range(5):
        till.try_code("000", 100.0)
    till.store.db.close()
    again, _ = open_in(tmp_path)
    assert again.try_code("000", 101.0)[1] == 30


def test_sitting_out_the_longest_wait_does_not_give_a_new_set_of_tries(tmp_path: Path) -> None:
    till, _ = open_in(tmp_path)
    now = 100.0
    for _attempt in range(12):
        till.try_code("000", now)
        now += 901
    till.try_code("000", now)
    assert till.try_code("000", now + 1)[1] > 800


def test_stock_and_new_products_stay_right_when_the_reread_fails(tmp_path: Path) -> None:
    till, _ = open_in(tmp_path)
    real = till.store.products

    def fail(keys: object = None) -> list[object]:
        raise sqlcipher.OperationalError("busy")

    till.store.products = fail  # type: ignore[assignment,method-assign]
    till.receive("bread", 2)  # saved, but the screen still shows 8
    assert till.products["bread"].stock == 8000
    till.correct_stock("bread", 5000)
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
    till, _ = open_in(tmp_path)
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
    till.receive("bread", 5)
    assert calls == [("bread",)]
    assert till.products["bread"].stock == 12000

    calls.clear()
    till.correct_stock("bread", 9000)
    assert calls == [("bread",)]
    assert till.products["bread"].stock == 9000

    # Refunding without restock skips reload; refunding with restock refreshes only the restocked counted key.
    calls.clear()
    quote = till.quotes(2, [1000, 0], demo.CASH_STEP, False)[0]
    till.refund("r1", 2, "Alex", "returned", quote, frozenset(), demo.CASH_STEP, False)
    assert calls == []

    # A second sale to test restocking on refund.
    controller.newSale()
    sell(controller, "bread")
    calls.clear()
    quote = till.quotes(3, [1000], demo.CASH_STEP, False)[0]
    till.refund("r2", 3, "Alex", "returned", quote, frozenset({0}), demo.CASH_STEP, False)
    assert calls == [("bread",)]
    assert till.products["bread"].stock == 9000


def test_the_till_itself_refuses_a_reversal_without_the_passcode_or_the_void(tmp_path: Path) -> None:
    till, _ = open_in(tmp_path)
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
    till.store.db.close()
    again, _ = open_in(tmp_path)
    assert again.store.db.execute(count).fetchone()[0] == 1


def test_the_drawers_cash_is_right_after_a_restart(tmp_path: Path) -> None:
    till, _ = open_in(tmp_path)
    controller = Controller(till)
    controller.start("Alex")
    sell(controller, "bread")  # $6.50 in cash
    controller.newSale()
    controller.openDrawer("float_top_up")
    for pressed in "100":
        controller.key(pressed)
    controller.drawerReason("Add change")
    controller.drawerConfirm()
    while controller.view["lock"]:  # chosen, typed again, and that same typing allows the top-up
        enter(controller)
    assert "Float Top-Up of $100.00" in controller.view["drawer"]["done"]
    till.store.db.close()

    again, _ = open_in(tmp_path)
    controller = Controller(again)
    controller.start("Alex")
    assert controller._drawer_cash()["expected"] == 10650
    controller.openDrawer("cash_drop")
    for pressed in "106.51":
        controller.key(pressed)
    controller.drawerReason("Safe drop")
    controller.drawerConfirm()
    asking = controller.view["drawer"]["asking"]
    assert "$106.50" in asking and "opening float" in asking


def test_parked_carts_survive_a_restart_as_they_were(tmp_path: Path) -> None:
    till, _ = open_in(tmp_path)
    controller = Controller(till)
    controller.start("Alex")
    admin(controller, "settings")
    controller.toggleTax()
    controller.go("sell")

    # Basket 1: piece item + weighed typed item + note
    controller.tap("bread")
    controller.tap("cheese")
    for ch in "0.35":
        controller.key(ch)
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
    for ch in "4.00":
        controller.key(ch)
    controller.savePrice()
    controller.toggleHidden()
    till.store.db.close()

    # Restart from encrypted SQLCipher database
    reopened, recovery = open_in(tmp_path)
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
    reopened.store.db.close()


def test_a_resumed_basket_comes_back_after_a_crash(tmp_path: Path) -> None:
    till, _ = open_in(tmp_path)
    controller = Controller(till)
    controller.start("Alex")
    controller.tap("bread")
    controller.holdCart()
    controller.tap("coffee")
    controller.resumeParked(1)  # the coffee is held as 2
    assert [cart.id for cart in till.parked] == [2]
    till.store.db.close()  # the till stops with the first basket on screen

    again, _ = open_in(tmp_path)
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
    again.store.db.close()

    last, _ = open_in(tmp_path)
    assert [cart.id for cart in last.parked] == [2] and last.sale_count() == 1


def test_reversed_payments_still_belong_to_a_sale_that_was_parked(tmp_path: Path) -> None:
    till, _ = open_in(tmp_path)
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


class _TtyStringIO(io.StringIO):
    def isatty(self) -> bool:
        return True


def test_show_recovery_refuses_non_tty_stderr(monkeypatch: pytest.MonkeyPatch) -> None:
    stream = io.StringIO()
    monkeypatch.setattr(sys, "stderr", stream)
    secret = "AAAA-BBBB-CCCC-DDDD"
    with pytest.raises(RuntimeError, match="interactive terminal") as exc_info:
        show_recovery(secret)
    assert secret not in str(exc_info.value)
    assert stream.getvalue() == ""


def test_show_recovery_refuses_missing_stderr(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "stderr", None)
    secret = "AAAA-BBBB-CCCC-DDDD"
    with pytest.raises(RuntimeError, match="interactive terminal") as exc_info:
        show_recovery(secret)
    assert secret not in str(exc_info.value)


def test_show_recovery_prints_key_to_interactive_tty(monkeypatch: pytest.MonkeyPatch) -> None:
    stream = _TtyStringIO()
    monkeypatch.setattr(sys, "stderr", stream)
    secret = "AAAA-BBBB-CCCC-DDDD"
    show_recovery(secret)
    assert secret in stream.getvalue()


def test_trial_first_start_uses_gui_setup_without_tty_and_show_recovery_requires_tty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # CLI show_recovery callback still guards against non-TTY stderr when explicitly used.
    cli_dir = tmp_path / "cli"
    redirected = io.StringIO()
    monkeypatch.setattr(sys, "stderr", redirected)
    with pytest.raises(NeedsTerminal, match="interactive terminal"):
        open_trial(cli_dir, demo.PRODUCTS, demo.TAX, demo.METHODS, show_recovery, demo.people())
    assert redirected.getvalue() == ""

    tty = _TtyStringIO()
    monkeypatch.setattr(sys, "stderr", tty)
    cli_till = open_trial(cli_dir, demo.PRODUCTS, demo.TAX, demo.METHODS, show_recovery, demo.people())
    assert "Write this recovery key down" in tty.getvalue()
    cli_till.store.db.close()

    # Default GUI launch via till_for works without a TTY and passes the recovery key to SetupScreen.
    gui_dir = tmp_path / "gui"
    supervised = io.StringIO()
    monkeypatch.setattr(sys, "stderr", supervised)
    till = till_for(["--trial", str(gui_dir)])
    assert till is not None
    assert till.needs_setup and till.recovery_key == recovery_text(read_key(gui_dir / "till.key"))
    assert supervised.getvalue() == ""
    till.complete_setup("4821")
    till.store.db.close()

    reopened = till_for(["--trial", str(gui_dir)])
    assert reopened is not None
    assert not reopened.needs_setup
    assert supervised.getvalue() == ""
    reopened.store.db.close()

    monkeypatch.setattr(sys, "stderr", None)
    reopened_without_stderr = till_for(["--trial", str(gui_dir)])
    assert reopened_without_stderr is not None
    assert not reopened_without_stderr.needs_setup
    reopened_without_stderr.store.db.close()


@pytest.mark.parametrize("stream", [None, io.StringIO()])
def test_a_first_start_from_an_icon_says_why_in_a_window_and_keeps_the_same_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stream: io.StringIO | None
) -> None:
    said: list[str] = []
    monkeypatch.setattr(start, "show_problem", said.append)
    monkeypatch.setattr(
        start,
        "till_for",
        lambda _args: open_trial(tmp_path, demo.PRODUCTS, demo.TAX, demo.METHODS, show_recovery, demo.people()),
    )
    monkeypatch.setattr(sys, "stderr", stream)
    with pytest.raises(NeedsTerminal):
        start.main(["--trial", str(tmp_path)])
    assert len(said) == 1 and "from a terminal" in said[0]
    key = recovery_text(read_key(tmp_path / "till.key"))
    assert key not in said[0]

    till, shown = open_in(tmp_path)  # the next start shows that key, and only then fills the database
    till.store.db.close()
    assert shown == [key]


def test_a_missing_key_is_reported_in_a_window_when_there_is_no_terminal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    till, _ = open_in(tmp_path)
    till.store.db.close()
    (tmp_path / "till.key").unlink()
    said: list[str] = []
    monkeypatch.setattr(start, "show_problem", said.append)
    monkeypatch.setattr(sys, "stderr", None)
    with pytest.raises(FileNotFoundError):
        start.main(["--trial", str(tmp_path)])
    assert "Restore till.key" in said[0]


def test_the_null_device_is_not_a_terminal() -> None:
    with open(os.devnull, "w") as nowhere:
        assert not start.in_terminal(nowhere)


def test_open_trial_restricts_existing_folder_key_and_database(tmp_path: Path) -> None:
    folder = tmp_path / "trial"
    folder.mkdir(mode=0o755)
    if os.name != "nt":
        os.chmod(folder, 0o755)
    till, _ = open_in(folder)
    try:
        if os.name != "nt":
            assert stat.S_IMODE(folder.stat().st_mode) == 0o700
            assert stat.S_IMODE((folder / "till.key").stat().st_mode) == 0o600
            assert stat.S_IMODE((folder / "till.db").stat().st_mode) == 0o600
    finally:
        till.store.db.close()


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits are not enforced on Windows")
def test_a_folder_already_in_use_keeps_its_permissions(tmp_path: Path) -> None:
    folder = tmp_path / "shared"
    folder.mkdir()
    (folder / "somebody.txt").write_text("x")
    os.chmod(folder, 0o775)
    for _ in range(2):
        till, _ = open_in(folder)
        till.store.db.close()
        assert stat.S_IMODE(folder.stat().st_mode) == 0o775
        assert stat.S_IMODE((folder / "till.key").stat().st_mode) == 0o600


@pytest.mark.parametrize("with_key", [True, False])
def test_an_emptied_database_does_not_cost_the_sales_beside_it(tmp_path: Path, with_key: bool) -> None:
    till, _ = open_in(tmp_path)
    till.store.db.close()
    (tmp_path / "till.db").write_bytes(b"")
    (tmp_path / "till.db-wal").write_bytes(b"sales")
    if not with_key:
        (tmp_path / "till.key").unlink()
    with pytest.raises(FileNotFoundError, match="from a backup"):
        open_in(tmp_path)
    assert (tmp_path / "till.db-wal").read_bytes() == b"sales"
    assert (tmp_path / "till.key").exists() == with_key
