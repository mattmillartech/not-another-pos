"""Unit and end-to-end tests for plain-Python workflow services and wired trial screens."""

from __future__ import annotations

import ast
import re
from dataclasses import fields, replace
from pathlib import Path

import pytest
from trial import open_past_setup, wait_for_passcode

from napos import demo
from napos.__main__ import till_for
from napos.data import database
from napos.data.keys import create_key, read_key, recovery_text
from napos.devices import BarcodeScannerSimulator, CashDrawerSimulator
from napos.domain.money import ONE
from napos.domain.payouts import CASH as PAYOUT_CASH
from napos.domain.payouts import OTHER as PAYOUT_OTHER
from napos.domain.payouts import Order, Payee, PayeeKind
from napos.domain.refunds import CASH
from napos.domain.sale import Product, Sale
from napos.services.access import hash_passcode
from napos.services.catalog import filter_products
from napos.services.day_close import DayCloseService
from napos.services.invoices import InvoiceService
from napos.services.payouts import PayoutService
from napos.services.refunds import RefundDesk
from napos.services.till import SaveFailed, Till
from napos.ui.controller import Controller


def _enter_lock(controller: Controller, code: str) -> None:
    for digit in code:
        controller.lockKey(digit)
    controller.lockOk()
    wait_for_passcode(controller)


def _enter_setup(controller: Controller, code: str) -> None:
    for digit in code:
        controller.setupKey(digit)
    controller.setupOk()
    wait_for_passcode(controller)


def _type_name(controller: Controller, text: str) -> None:
    for ch in text:
        controller.nameKey(ch.lower())
    controller.nameOk()


def _type_digits(controller: Controller, text: str) -> None:
    for ch in text:
        controller.key(ch)


# ----- plain-Python service isolation (no Qt imports) -----


def test_workflow_services_do_not_import_qt() -> None:
    services_dir = Path(__file__).resolve().parent.parent / "src" / "napos" / "services"
    py_files = sorted(services_dir.glob("*.py"))
    assert py_files
    for path in py_files:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith(("PySide6", "PyQt")), f"{path.name} imports {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith(("PySide6", "PyQt")), f"{path.name} imports {node.module}"


# ----- finding products -----


def test_products_are_found_by_name_barcode_and_code() -> None:
    products = [
        Product("jam", "Strawberry Jam", 500, "Pantry", barcode="5012345678901", code="JAM1"),
        Product("tea", "Green Tea", 350, "Drinks", barcode="5098765432109", code="TEA"),
        Product("old", "Discontinued Tea", 300, "Drinks", barcode="5098765432999", hidden=True),
    ]
    for query, category, found in (
        ("", "", ["jam", "tea"]),
        ("", "Drinks", ["tea"]),
        (" straw", "Drinks", ["jam"]),
        ("509876", "", ["tea"]),
        ("jam1", "", ["jam"]),
        ("   ", "Pantry", ["jam"]),
        ("cheese", "", []),
    ):
        assert [p.key for p in filter_products(products, query, category)] == found


def test_filter_products_can_include_hidden_items() -> None:
    products = [
        Product("jam", "Strawberry Jam", 500, "Pantry", barcode="5012345678901", code="JAM1"),
        Product("tea", "Green Tea", 350, "Drinks", barcode="5098765432109", code="TEA"),
        Product("old", "Discontinued Tea", 300, "Drinks", barcode="5098765432999", code="OLD", hidden=True),
    ]
    for query, category, found in (
        ("", "", ["jam", "tea", "old"]),
        ("", "Drinks", ["tea", "old"]),
        ("tea", "", ["tea", "old"]),
        ("5098765432999", "", ["old"]),
        ("old", "", ["old"]),
        ("cheese", "", []),
    ):
        assert [p.key for p in filter_products(products, query, category, include_hidden=True)] == found


def test_favourites_filter_orders_pinned_products_and_falls_back_when_none_visible() -> None:
    products = [
        Product("bread", "Bread", 650, "Food", favourite=True, favourite_order=20),
        Product("coffee", "Coffee", 275, "Drinks", favourite=True, favourite_order=10),
        Product("cookie", "Cookie", 175, "Food", favourite=True, favourite_order=10),
        Product("jam", "Jam", 799, "Food"),
        Product("old", "Old Tea", 300, "Drinks", hidden=True, favourite=True, favourite_order=1),
    ]
    assert [p.key for p in filter_products(products, "", favourites_only=True)] == ["coffee", "cookie", "bread"]
    # Text search still finds non-pinned visible products when on Favourites.
    assert [p.key for p in filter_products(products, "jam", favourites_only=True)] == ["jam"]
    # When no visible products are pinned (including when only hidden products are pinned), fall back to all visible.
    only_hidden_pinned = [
        Product("bread", "Bread", 650, "Food"),
        Product("coffee", "Coffee", 275, "Drinks"),
        Product("old", "Old Tea", 300, "Drinks", hidden=True, favourite=True, favourite_order=1),
    ]
    assert [p.key for p in filter_products(only_hidden_pinned, "", favourites_only=True)] == ["bread", "coffee"]


def test_product_display_name_and_search_fields_cache_and_invalidate_on_replace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from napos.domain import sale as sale_module

    original_search = re.search
    original_escape = re.escape
    search_calls = 0
    escape_calls = 0

    def counting_search(pattern: str, string: str, flags: int = 0) -> re.Match[str] | None:
        nonlocal search_calls
        search_calls += 1
        return original_search(pattern, string, flags)

    def counting_escape(pattern: str) -> str:
        nonlocal escape_calls
        escape_calls += 1
        return original_escape(pattern)

    monkeypatch.setattr(sale_module.re, "search", counting_search)
    monkeypatch.setattr(sale_module.re, "escape", counting_escape)

    # Empty size_label returns name immediately without invoking regex escaping or matching.
    unsized = Product("bread", "Bread", 650, "Food", barcode="5001", code="BR")
    assert unsized.display_name == "Bread"
    assert unsized.search_fields == ("bread", "5001", "br")
    assert search_calls == 0 and escape_calls == 0

    # Sized products compute display_name with re.search at most once across repeated searches.
    sized = [
        Product("cof-s", "Coffee", 275, "Drinks", group_name="Coffee", size_label="Small", barcode="9001", code="CS"),
        Product("cof-l", "Coffee", 425, "Drinks", group_name="Coffee", size_label="Large", barcode="9003", code="CL"),
        unsized,
    ]
    for query in ("coffee", "large", "9001", "nomatch", "coffee (small)"):
        filter_products(sized, query)
    assert search_calls == 2
    assert sized[0].display_name == "Coffee (Small)"
    assert sized[0].search_fields == ("coffee", "small", "coffee (small)", "9001", "cs")
    assert search_calls == 2

    # Equality, hashing, repr, and dataclasses.fields are unaffected by cached_property values.
    fresh = Product(
        "cof-s", "Coffee", 275, "Drinks", group_name="Coffee", size_label="Small", barcode="9001", code="CS"
    )
    assert sized[0] == fresh
    assert hash(sized[0]) == hash(fresh)
    assert repr(sized[0]) == repr(fresh)
    assert [f.name for f in fields(sized[0])] == [f.name for f in fields(fresh)]

    # dataclasses.replace() creates a fresh instance that recomputes display_name and search_fields.
    renamed = replace(sized[0], name="Espresso", size_label="Double", barcode="9999", code="ED")
    assert renamed.display_name == "Espresso (Double)"
    assert renamed.search_fields == ("espresso", "coffee", "double", "espresso (double)", "9999", "ed")
    assert sized[0].display_name == "Coffee (Small)"
    assert sized[0].search_fields == ("coffee", "small", "coffee (small)", "9001", "cs")

    sold = sale_module._as_sold(sized[0])
    assert sold.display_name == "Coffee (Small)"
    assert sold.search_fields == ("coffee", "small", "coffee (small)")


def test_filter_products_does_not_false_match_across_field_boundaries() -> None:
    products = [
        Product("apple", "Apple", 200, "Produce", group_name="Fruit", size_label="Large", barcode="1234", code="APL"),
    ]
    for query in ("apple fruit", "fruit large", "large 1234", "1234 apl", "apple1234", "apple apl"):
        assert filter_products(products, query) == []
    # Matches within individual fields (including display_name) still work.
    for query in ("apple", "fruit", "large", "apple (large)", "1234", "apl"):
        assert [p.key for p in filter_products(products, query)] == ["apple"]


# ----- closing the day -----


def test_a_count_holds_until_the_drawer_moves_and_the_next_day_starts_with_it(tmp_path: Path) -> None:
    till, _ = open_past_setup(tmp_path)
    till.store.save_drawer_event("float", "float_top_up", 10000, "Alex", "Opening float", "Admin")
    till.close()
    till = open_past_setup(tmp_path)[0]
    sale = Sale(cash_step=demo.CASH_STEP, tax=till.tax, methods=till.methods)
    sale.add(till.products["bread"])  # $6.50
    sale.add(till.products["coffee"])  # $2.75
    sale.start_card("Debit", 425)
    sale.settle_card(True)
    sale.pay_cash(500)
    number = till.complete("chk-1", "Alex", sale)

    desk = RefundDesk(till)
    desk.open(number)
    desk.all(1)
    desk.reason, desk.cash_instead = "Changed their mind", True
    assert desk.review() == "" and desk.confirm("Alex") == ""

    service = DayCloseService(till)
    day = service.summary()
    assert dict(day.sales_by_method) == {"Debit": 425, "Cash": 500}
    assert (day.total_sales, day.total_refunds, day.totals.top_ups) == (925, 275, 10000)
    assert day.expected == 10000 + 500 - 275

    assert "Save a drawer count" in service.blocked(0, False)
    service.save_count(10225, 0)
    assert service.blocked(0, False) == "" and "unfinished checkout" in service.blocked(0, True)
    assert service.is_stale(1) and "Count again" in service.blocked(1, False)
    with pytest.raises(ValueError, match="Count again"):
        service.finish("Admin", 1, False)

    service.save_count(10200, 1)
    closed = service.finish("Admin", 1, False)
    assert (closed.closed_by, closed.expected, closed.counted, closed.difference) == ("Admin", 10225, 10200, -25)
    day = service.summary()
    assert (day.opening_float, day.expected, day.total_sales, day.total_refunds) == (10200, 10200, 0, 0)
    assert service.counted is None and "Save a drawer count" in service.blocked(1, False)


def test_any_non_cash_or_cash_ledger_activity_marks_saved_count_stale(tmp_path: Path) -> None:
    till, _ = open_past_setup(tmp_path)
    try:
        till.keep([replace(till.admins()[0], passcode=hash_passcode("1234"))])
        payouts = PayoutService(till, demo.CASH_STEP)
        staff = payouts.put_kind(PayeeKind(0, "Staff"))
        payee = payouts.put_payee(Payee(0, staff, "Robin"))
        invoices = InvoiceService(till, demo.CASH_STEP)
        service = DayCloseService(till)

        def new_sale() -> Sale:
            sale = Sale(cash_step=demo.CASH_STEP, tax=till.tax, methods=till.methods)
            sale.add(till.products["bread"])  # $6.50
            return sale

        def assert_stale_and_recount(cents: int) -> None:
            assert service.is_stale(0)
            assert "Count again" in service.blocked(0, False)
            with pytest.raises(ValueError, match="Count again"):
                service.finish("Admin", 0, False)
            service.save_count(cents, 0)
            assert not service.is_stale(0)

        service.save_count(10000, 0)

        # Debit sale (non-cash)
        debit_sale = new_sale()
        debit_sale.start_card("Debit", 650)
        debit_sale.settle_card(True)
        debit_num = till.complete("chk-debit", "Alex", debit_sale)
        assert_stale_and_recount(10000)

        # Credit sale (non-cash)
        credit_sale = new_sale()
        credit_sale.start_card("Credit", 650)
        credit_sale.settle_card(True)
        till.complete("chk-credit", "Alex", credit_sale)
        assert_stale_and_recount(10000)

        # Invoice sale (non-cash)
        inv_sale_1 = new_sale()
        inv_sale_1.pay_invoice(650, "Maple Hall")
        inv_num_1 = till.complete("chk-inv-1", "Alex", inv_sale_1)
        assert_stale_and_recount(10000)

        inv_sale_2 = new_sale()
        inv_sale_2.pay_invoice(650, "Oak Hall")
        inv_num_2 = till.complete("chk-inv-2", "Alex", inv_sale_2)
        assert_stale_and_recount(10000)

        # Non-cash refund (back to Debit card)
        desk = RefundDesk(till)
        desk.open(debit_num)
        desk.all(0)
        desk.reason = "Card return"
        assert desk.review() == "" and desk.confirm("Alex") == ""
        assert_stale_and_recount(10000)

        # Non-cash payout
        paid, _, _ = payouts.pay("po-other", Order(payee, 1000, PAYOUT_OTHER), "Alex", "1234", 0.0)
        assert paid is not None
        assert_stale_and_recount(10000)

        # Non-cash invoice payment
        ok, _, _ = invoices.mark_paid("ip-debit", invoices.book.invoice(inv_num_1), "Debit", "", "Alex", "1234", 0.0)
        assert ok
        assert_stale_and_recount(10000)

        # Cash sale
        cash_sale = new_sale()
        cash_sale.pay_cash(650)
        cash_num = till.complete("chk-cash", "Alex", cash_sale)
        assert_stale_and_recount(10650)

        # Cash refund
        desk = RefundDesk(till)
        desk.open(cash_num)
        desk.all(0)
        desk.reason = "Cash return"
        assert desk.review() == "" and desk.confirm("Alex") == ""
        assert_stale_and_recount(10000)

        # Cash payout
        paid_cash, _, _ = payouts.pay("po-cash", Order(payee, 500, PAYOUT_CASH), "Alex", "1234", 0.0)
        assert paid_cash is not None
        assert_stale_and_recount(9500)

        # Cash invoice payment
        ok, _, _ = invoices.mark_paid("ip-cash", invoices.book.invoice(inv_num_2), CASH, "", "Alex", "1234", 0.0)
        assert ok
        assert_stale_and_recount(10150)

        # Drawer event (no-sale)
        event, _, _ = till.record_drawer_event("ev-1", "no_sale", 0, "Alex", "Check bills", "1234", 0.0)
        assert event is not None
        assert_stale_and_recount(10150)

        closed = service.finish("Admin", 0, False)
        assert closed.counted == 10150
    finally:
        till.close()


def test_saved_count_survives_restart_and_clears_after_finish(tmp_path: Path) -> None:
    till, _ = open_past_setup(tmp_path)
    try:
        service = DayCloseService(till)
        service.save_count(15000, 0)
        assert not service.is_stale(0)
    finally:
        till.close()

    # Reopen with no later ledger writes: saved count is restored and valid.
    till, _ = open_past_setup(tmp_path)
    try:
        reopened = DayCloseService(till)
        assert reopened.counted == 15000
        assert not reopened.is_stale(0)
        assert reopened.blocked(0, False) == ""

        # Record a Debit sale after the saved count, then restart again.
        sale = Sale(cash_step=demo.CASH_STEP, tax=till.tax, methods=till.methods)
        sale.add(till.products["bread"])
        sale.start_card("Debit", 650)
        sale.settle_card(True)
        till.complete("chk-restart-debit", "Alex", sale)
    finally:
        till.close()

    # Reopen after the sale: restored count is stale and blocks finish until recounted.
    till, _ = open_past_setup(tmp_path)
    try:
        after_sale = DayCloseService(till)
        assert after_sale.counted == 15000
        assert after_sale.is_stale(0)
        assert "Count again" in after_sale.blocked(0, False)
        with pytest.raises(ValueError, match="Count again"):
            after_sale.finish("Admin", 0, False)

        after_sale.save_count(15000, 0)
        assert not after_sale.is_stale(0)
    finally:
        till.close()

    # Reopen after recount: still valid, and finishing clears it atomically.
    till, _ = open_past_setup(tmp_path)
    try:
        ready = DayCloseService(till)
        assert ready.counted == 15000 and not ready.is_stale(0)
        closed = ready.finish("Admin", 0, False)
        assert closed.counted == 15000
        assert ready.counted is None
    finally:
        till.close()

    # Reopen after finish: no saved count remains for the new day.
    till, _ = open_past_setup(tmp_path)
    try:
        next_day = DayCloseService(till)
        assert next_day.counted is None
        assert "Save a drawer count" in next_day.blocked(0, False)
    finally:
        till.close()


def test_finish_rejects_unseen_ledger_write_inside_store_transaction(tmp_path: Path) -> None:
    till, _ = open_past_setup(tmp_path)
    try:
        service = DayCloseService(till)
        service.save_count(5000, 0)
        # Write directly to Store, bypassing Till._day_stale, to prove Store.close_day enforces the check.
        sale = Sale(cash_step=demo.CASH_STEP, tax=till.tax, methods=till.methods)
        sale.add(till.products["bread"])
        sale.start_card("Debit", 650)
        sale.settle_card(True)
        till.store.save_sale("chk-direct", "Alex", sale)

        with pytest.raises(SaveFailed, match="count again"):
            service.finish("Admin", 0, False)
        assert service.counted == 5000
        assert service.is_stale(0)
        assert till.drawer_count() is not None
    finally:
        till.close()


def test_save_count_write_error_preserves_state_and_shows_message(monkeypatch: pytest.MonkeyPatch) -> None:
    controller = Controller()
    try:
        controller.go("admin")
        _enter_lock(controller, "1234")
        controller.go("close")
        _type_digits(controller, "100")
        controller.saveCount()
        assert controller._day_close.counted == 10000
        assert controller.view["entry"] == ""

        def fail_write(_: object) -> None:
            raise SaveFailed("disk full")

        monkeypatch.setattr(controller.till, "save_drawer_count", fail_write)
        _type_digits(controller, "200")
        controller.saveCount()
        assert "Not saved: disk full" in controller.view["message"]
        assert controller._day_close.counted == 10000
        assert controller.view["entry"] == "200"
    finally:
        controller.till.close()


def test_an_older_till_gets_the_day_close_and_never_shows_its_key_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as old:
        old.setattr(database, "MIGRATIONS", database.MIGRATIONS[:13])
        db = database.connect(tmp_path / "till.db", create_key(tmp_path / "till.key"))
        db.execute("INSERT INTO setting VALUES ('setup.done', '1')")
        db.execute("INSERT INTO person (name, admin, passcode) VALUES ('Admin', 1, 'chosen before')")
        db.close()
    till = till_for(["--trial", str(tmp_path)])
    assert till and not till.needs_setup and till.recovery_key == ""
    assert list(tmp_path.glob(f"till.db.before-{len(database.MIGRATIONS)}-from-13*"))
    assert till.day_totals().since == ""


# ----- First-run GUI setup (Requirement 1) -----


def test_first_run_trial_shows_recovery_key_setup_screen_and_persists_passcode(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    till = till_for(["--trial", str(tmp_path)])
    assert isinstance(till, Till)
    assert till.needs_setup and till.recovery_key != ""

    key = recovery_text(read_key(tmp_path / "till.key"))
    till.close()  # the till is closed before anyone says the key is written down

    till = till_for(["--trial", str(tmp_path)])
    assert isinstance(till, Till)
    controller = Controller(till)
    assert controller.view["screen"] == "setup"
    assert controller.view["setup"]["recoveryKey"].split() == key.split()

    # Blocked from skipping setup
    controller.start("Alex")
    controller.go("admin")
    assert controller.view["screen"] == "setup"

    # Cannot submit before confirming recovery key
    _enter_setup(controller, "4821")
    assert "Confirm" in controller.view["setup"]["message"]
    assert controller.view["screen"] == "setup"

    # Confirm key, test mismatch, then complete setup
    controller.setupToggleConfirm()
    _enter_setup(controller, "4821")
    assert controller.view["setup"]["confirming"]
    _enter_setup(controller, "4822")
    assert "did not match" in controller.view["setup"]["message"]

    _enter_setup(controller, "4821")
    _enter_setup(controller, "4821")
    assert controller.view["screen"] == "start"
    assert not till.needs_setup
    assert till.people["Admin"].passcode.startswith("$argon2id$")
    assert controller.view["setup"] == {} and till.recovery_key == ""
    with pytest.raises(ValueError, match="finished"):
        till.complete_setup("9999")  # it is no way to change the passcode later
    till.close()

    # Restart opens straight on start screen, no setup prompt
    again = till_for(["--trial", str(tmp_path)])
    assert isinstance(again, Till)
    assert not again.needs_setup
    controller2 = Controller(again)
    assert controller2.view["screen"] == "start"
    assert not again.needs_setup and controller2.view["setup"] == {}
    output = "".join(capfd.readouterr())
    assert key not in output and key.replace(" ", "").lower() not in output.lower()
    saved = "\n".join(map(str, again.store.db.execute("SELECT * FROM setting").fetchall()))
    assert key.split()[0] not in saved


def test_a_setup_that_cannot_be_saved_keeps_the_key_on_screen(tmp_path: Path) -> None:
    till = till_for(["--trial", str(tmp_path)])
    assert isinstance(till, Till)
    till.store.db.execute(
        "CREATE TRIGGER fail BEFORE INSERT ON setting WHEN NEW.name = 'setup.recovery_confirmed'"
        " BEGIN SELECT RAISE(ABORT, 'disk full'); END"
    )
    controller = Controller(till)
    controller.setupToggleConfirm()
    _enter_setup(controller, "4821")
    _enter_setup(controller, "4821")
    assert controller.view["screen"] == "setup" and "The disk is full." in controller.view["setup"]["message"]
    assert till.people["Admin"].passcode == "" and till.store.people()[-1].passcode == ""  # neither was saved


# ----- Barcode search, unknown code -> Add product, and Admin stock flows -----


def test_barcode_scan_unknown_code_and_admin_stock_flows_persist(tmp_path: Path) -> None:
    till = till_for(["--trial", str(tmp_path)])
    assert isinstance(till, Till)
    scanner = BarcodeScannerSimulator()
    controller = Controller(till, scanner=scanner)

    # Complete first-run setup
    controller.setupToggleConfirm()
    _enter_setup(controller, "1234")
    _enter_setup(controller, "1234")
    controller.start("Alex")

    # Add an item to the basket first to verify Admin preserves clerk & basket
    controller.tap("coffee")
    assert len(controller.sale.lines) == 1

    # Scan unknown barcode -> offers Add product / Dismiss
    scanner.scan("5012345000011")
    assert controller.view["unknownCode"] == "5012345000011"

    # Tapping Add product prompts for Admin passcode, then opens New product with barcode pre-filled
    controller.addUnknownProduct()
    assert controller.view["lock"]["title"] == "Admin passcode"
    _enter_lock(controller, "1234")
    assert controller.view["screen"] == "admin"
    assert controller.view["naming"]["title"] == "Name of the new product"
    assert controller.view["admin"]["newBarcode"] == "5012345000011"

    # Finish creating the product (name + price)
    _type_name(controller, "oat milk")
    _type_digits(controller, "4.50")
    controller.savePrice()
    created_key = controller.view["admin"]["key"]
    assert controller.products[created_key].barcode == "5012345000011"
    assert controller.products[created_key].price == 450

    # Rename product, enable stock counting, receive fractional stock, and submit reasoned correction
    controller.renameProduct()
    for _ in range(len(controller.view["naming"]["text"])):
        controller.nameBack()
    _type_name(controller, "organic oat milk")
    assert controller.products[created_key].name == "Organic oat milk"

    controller.toggleWeighed()  # switch to weighed so fractional stock is valid
    controller.toggleCounted()
    controller.startReceive()
    _type_digits(controller, "2.5")
    controller.saveReceive()
    assert controller.products[created_key].stock == int(2.5 * ONE)

    controller.startCorrection()
    _type_digits(controller, "2.25")
    controller.saveCorrection()
    assert controller.view["message"] == "Choose or type a reason."
    assert controller.products[created_key].stock == int(2.5 * ONE)

    controller.setCorrectionReason("Spoiled")
    controller.saveCorrection()
    assert controller.products[created_key].stock == int(2.25 * ONE)

    # Return to Sell: clerk and previous basket line are intact!
    controller.go("sell")
    assert controller.view["clerk"] == "Alex"
    assert len(controller.sale.lines) == 1 and controller.sale.lines[0].product.key == "coffee"

    # Search by name filters tiles
    controller.openSearch()
    _type_name(controller, "ORGANIC oat")
    assert [t["key"] for t in controller.view["tiles"]] == [created_key]
    controller.clearSearch()

    # Scanning a known piece barcode adds directly to the basket
    bread = replace(till.products["bread"], barcode="99001122")
    till.put_product(bread)
    scanner.scan("99001122")
    assert len(controller.sale.lines) == 2
    assert controller.sale.lines[1].product.key == "bread"

    # Scanning while in Pay screen or Lock screen is ignored
    controller.go("pay")
    scanner.scan("99001122")
    assert len(controller.sale.lines) == 2

    # Persist across restart
    till.close()
    again = till_for(["--trial", str(tmp_path)])
    assert isinstance(again, Till)
    assert again.products[created_key].name == "Organic oat milk"
    assert again.products[created_key].barcode == "5012345000011"
    assert again.products[created_key].stock == int(2.25 * ONE)
    note = again.store.db.execute(
        "SELECT note FROM stock_movement WHERE product_key = ? AND kind = 'corrected' ORDER BY id DESC LIMIT 1",
        (created_key,),
    ).fetchone()[0]
    assert note == "Spoiled"


# ----- End-to-end Trial Day Close flow (Requirements 7 & 8) -----


def test_trial_close_day_full_flow_with_stale_warning_and_finish(tmp_path: Path) -> None:
    till = till_for(["--trial", str(tmp_path)])
    assert isinstance(till, Till)
    controller = Controller(till)
    controller.setupToggleConfirm()
    _enter_setup(controller, "1234")
    _enter_setup(controller, "1234")
    controller.start("Alex")

    # Complete a cash sale ($2.75) and a debit sale ($6.50)
    controller.tap("coffee")
    controller.go("pay")
    controller.quickCash(0)
    controller.acceptCash()
    controller.newSale()

    controller.tap("bread")
    controller.go("pay")
    controller.payMode("others")
    controller.stageCard("Debit")
    controller.startCard()
    controller.cardResult("approved")
    controller.newSale()

    # Open Close day via Admin
    controller.go("close")
    _enter_lock(controller, "1234")
    assert controller.view["screen"] == "close"
    close = controller.view["close"]
    assert {row["method"]: row["sales"] for row in close["byMethod"]} == {"Cash": "$2.75", "Debit": "$6.50"}
    assert close["totalSales"] == "$9.25"
    assert close["expected"] == "$2.75"
    assert not close["canFinish"]

    # Save drawer count -> Finish day becomes enabled
    _type_digits(controller, "2.75")
    controller.saveCount()
    assert controller.view["close"]["canFinish"]
    assert controller.view["close"]["difference"] == "$0.00"

    # Make another cash sale -> saved count becomes stale and blocks Finish day
    controller.go("sell")
    controller.tap("coffee")
    controller.go("pay")
    controller.quickCash(0)
    controller.acceptCash()
    controller.newSale()

    controller.go("close")
    _enter_lock(controller, "1234")
    assert controller.view["close"]["stale"]
    assert not controller.view["close"]["canFinish"]
    assert controller.view["close"]["countedLabel"] == "Previous count"
    assert controller.view["close"]["difference"] == ""

    # Recount and Finish day -> persists closure and opens CloseDoneScreen, then Done returns to StartScreen
    _type_digits(controller, "5.50")
    controller.saveCount()
    assert controller.view["close"]["canFinish"]
    controller.finishDay()
    assert controller.view["screen"] == "close_done"
    assert controller.view["closeDone"]["counted"] == "$5.50"
    assert controller.view["closeDone"]["closedBy"] == "Admin"
    closed_rows = till.store.db.execute("SELECT closed_by, expected, counted FROM day_close").fetchall()
    assert closed_rows == [("Admin", 550, 550)]  # the admin, not the clerk who was selling
    controller.closeDone()
    assert controller.view["screen"] == "start"
    assert controller.view["clerk"] == ""
    assert "Day closed with $5.50" in controller.view["message"]


# ----- what must not be lost or done twice around a close -----


@pytest.fixture
def shop(tmp_path: Path) -> tuple[Controller, CashDrawerSimulator, Path]:
    """A trial past its setup, with a drawer connected and Alex signed in."""
    drawer = CashDrawerSimulator()
    till, _ = open_past_setup(tmp_path, drawer)
    controller = Controller(till, scanner=BarcodeScannerSimulator())
    controller.start("Alex")
    return controller, drawer, tmp_path


def _sell(controller: Controller, *keys: str, cash: int = 0) -> None:
    for key in keys:
        controller.tap(key)
    controller.go("pay")
    controller.quickCash(cash)
    controller.acceptCash()


def _admin(controller: Controller, screen: str) -> None:
    controller.go(screen)
    while controller.view["lock"]:
        _enter_lock(controller, "1234")


def _count(controller: Controller, amount: str) -> None:
    _type_digits(controller, amount)
    controller.saveCount()


def test_a_part_paid_sale_blocks_the_close_and_is_counted_once(shop) -> None:
    controller, _, folder = shop
    _sell(controller, "bread", cash=500)
    assert controller.sale.frozen
    _admin(controller, "close")
    _count(controller, "5")
    close = controller.view["close"]
    assert close["expected"] == "$5.00" and not close["canFinish"] and "unfinished checkout" in close["finishReason"]
    controller.finishDay()
    assert "Not closed" in controller.view["message"] and controller.view["screen"] == "close"

    # Nor after a restart, before the checkout is settled.
    controller.till.close()
    till, _ = open_past_setup(folder)
    controller = Controller(till)
    _admin(controller, "close")
    _count(controller, "5")
    controller.finishDay()
    assert "Not closed" in controller.view["message"]
    controller.go("start")
    controller.start("Alex")
    controller.quickCash(0)
    controller.acceptCash()
    controller.newSale()
    _admin(controller, "close")
    assert controller.view["close"]["expected"] == "$6.50"
    _count(controller, "6.50")
    controller.finishDay()
    assert till.day_totals().opening_float == 650 and till.day_totals().sales_by_method == ()


def test_held_and_open_baskets_outlive_the_close(shop) -> None:
    controller, _, _ = shop
    controller.tap("bread")
    controller.holdCart()
    controller.tap("coffee")
    _admin(controller, "close")
    assert controller.view["close"]["parkedCount"] == 1
    _count(controller, "0")
    controller.finishDay()
    assert controller.view["screen"] == "close" and controller.view["close"]["confirming"]
    controller.confirmClose()
    assert controller.view["screen"] == "close_done" and controller.view["closeDone"]["parkedCount"] == 1
    controller.closeDone()
    assert controller.view["screen"] == "start" and controller.view["clerk"] == "" and not controller._elevated
    controller.finishDay()  # a second tap has nothing to close
    assert controller.till.store.db.execute("SELECT count(*) FROM day_close").fetchone() == (1,)
    controller.start("Alex")
    assert controller.view["count"] == 1 and controller.view["parkedCount"] == 1


def test_only_the_admin_counts_and_closes(shop) -> None:
    controller, _, _ = shop
    controller.go("close")
    controller.lockCancel()
    _type_digits(controller, "1")
    controller.saveCount()
    controller.finishDay()
    assert controller._day_close.counted is None and controller.view["screen"] == "sell"
    _admin(controller, "close")
    _count(controller, "0")
    controller.idle()  # left alone, the screen locks and a tap does nothing
    controller.finishDay()
    assert controller.till.day_totals().since == ""


def test_money_given_back_opens_the_drawer_once_after_it_is_recorded(shop) -> None:
    import time

    from PySide6.QtCore import QCoreApplication
    from PySide6.QtGui import QGuiApplication

    QGuiApplication.instance() or QGuiApplication([])

    def drain() -> None:
        deadline = time.monotonic() + 5
        while controller._bg_callbacks:
            assert time.monotonic() < deadline
            QCoreApplication.processEvents()
            time.sleep(0.01)

    controller, drawer, _ = shop
    db = controller.till.store.db
    _sell(controller, "bread")
    drain()
    controller.newSale()
    assert drawer.pulses == 1
    _admin(controller, "refund")
    controller.refundOpen(1)
    controller.refundAll(True)
    controller.refundReason("Damaged or spoiled")
    controller.refundReview()
    db.execute("CREATE TRIGGER fail BEFORE INSERT ON refund BEGIN SELECT RAISE(ABORT, 'disk full'); END")
    controller.refundConfirm()
    drain()
    assert drawer.pulses == 1 and "The disk is full." in controller.view["message"]
    db.execute("DROP TRIGGER fail")
    controller.refundConfirm()
    controller.refundConfirm()
    drain()
    assert drawer.pulses == 2 and db.execute("SELECT count(*) FROM refund").fetchone() == (1,)

    # Payments reversed on an unfinished sale: cash opens it, and a fault is said beside the result.
    controller.go("sell")
    _sell(controller, "bread", cash=500)
    drawer.connected = False
    controller.startReverse()
    controller.confirmReverse()
    _enter_lock(controller, "1234")
    drain()
    message = controller.view["message"]
    assert "Payments reversed" in message and "did not open" in message
    assert db.execute("SELECT count(*) FROM payment_reversal").fetchone() == (1,)


def test_a_voucher_refund_leaves_the_drawer_shut(shop) -> None:
    controller, drawer, _ = shop
    controller.tap("bread")
    controller.go("pay")
    controller.payOther("")
    controller.acceptOther()
    controller.payMode("others")
    controller.startCard()
    controller.cardResult("approved")
    controller.newSale()
    _admin(controller, "refund")
    controller.refundOpen(1)
    controller.refundAll(True)
    controller.refundReason("Damaged or spoiled")
    controller.refundReview()
    controller.refundConfirm()
    assert drawer.pulses == 0
    _admin(controller, "close")
    rows = {row["method"]: (row["sales"], row["refunds"]) for row in controller.view["close"]["byMethod"]}
    assert rows == {demo.VOUCHER_NAME: ("$5.00", "$5.00"), "Debit": ("$1.50", "$1.50")}


def test_an_unknown_code_can_be_dismissed_and_the_next_scan_still_sells(shop) -> None:
    controller, _, _ = shop
    scanner = controller.scanner
    assert isinstance(scanner, BarcodeScannerSimulator)
    scanner.scan("777888999")
    controller.dismissUnknownCode()
    assert controller.view["unknownCode"] == "" and controller.view["count"] == 0
    scanner.scan("777888999")
    scanner.scan("0001005")
    assert controller.view["unknownCode"] == "" and controller.view["count"] == 1
    scanner.scan("777888999")
    controller.addUnknownProduct()
    controller.lockCancel()
    assert controller.view["screen"] == "sell" and controller.view["unknownCode"] == "777888999"
    controller.addUnknownProduct()
    while controller.view["lock"]:
        _enter_lock(controller, "1234")
    controller.nameCancel()  # and the code does not stick to the next new product
    controller.newProduct()
    assert controller.view["admin"]["newBarcode"] == ""


def test_a_barcode_that_a_scan_would_find_elsewhere_is_refused(shop) -> None:
    controller, _, _ = shop
    till = controller.till
    till.put_product(replace(till.products["bread"], barcode="0012345678905"))
    _admin(controller, "admin")
    controller.pick("coffee")
    controller.editBarcode()
    for _ in range(20):
        controller.nameBack()
    _type_name(controller, "012345678905")  # the same code without its leading zero
    assert "Bread loaf already has" in controller.view["naming"]["message"]
    controller.nameCancel()
    assert till.products["coffee"].barcode == "0001005"


def test_pieces_are_received_whole_and_weights_to_the_gram(shop) -> None:
    controller, _, _ = shop
    _admin(controller, "admin")
    controller.pick("bread")
    controller.startReceive()
    _type_digits(controller, "2.5")
    controller.saveReceive()
    assert "whole" in controller.view["message"] and controller.products["bread"].stock == 8000
    controller.pick("cheese")
    controller.toggleCounted()
    controller.startReceive()
    _type_digits(controller, "2.125")
    controller.saveReceive()
    assert controller.products["cheese"].stock == 2125
