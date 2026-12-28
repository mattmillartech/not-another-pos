"""Regression tests for faults found by reviewing the merged branches."""

from __future__ import annotations

import os
import secrets
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, Qt, QUrl
from PySide6.QtGui import QGuiApplication, QKeyEvent
from PySide6.QtQuick import QQuickView
from PySide6.QtTest import QTest
from test_hardware_screens import MadeUp, until
from trial import add_demo_voucher, open_past_setup
from ui_helpers import admin, enter, sell

from napos import demo
from napos.agent.protocol import Proposal
from napos.data import database
from napos.data.database import MIGRATIONS, connect
from napos.data.invoices import InvoiceStore
from napos.data.store import Store
from napos.devices import KeyboardScanner, ReceiptPrinterSimulator
from napos.domain.catalog_csv import auto_map_headers, export_catalog_csv, parse_csv_bytes, validate_import
from napos.domain.money import round_cash
from napos.domain.sale import Product, Sale
from napos.services.agent import AgentDesk
from napos.services.methods import MethodDesk
from napos.services.till import SaveFailed
from napos.ui.controller import Controller
from napos.ui.window import make_view


@pytest.fixture(scope="module")
def app() -> QGuiApplication:
    return QGuiApplication.instance() or QGuiApplication([])  # type: ignore[return-value]


# ----- devices -----


def test_a_till_with_hardware_starts_and_reopening_keeps_the_drawer(tmp_path: Path, app: QGuiApplication) -> None:
    till, _ = open_past_setup(tmp_path)
    hardware = MadeUp()
    controller = Controller(till=till, hardware=hardware)
    try:
        admin(controller, "devices")
        until(lambda: controller._found_printers)
        controller.nextPrinter()  # opens the devices again
        controller.toggleDrawerPluggedIn()  # and again
        until(lambda: controller.printer is not None and controller.till.has_drawer)
        controller.go("sell")
        if controller.view["screen"] == "start":
            controller.start(controller.view["clerks"][0])
        sell(controller, "coffee")
        until(lambda: len(hardware.sink.sent) == 2)  # the drawer pulse and the receipt
    finally:
        controller.close()
        till.close()


# ----- the database -----


def old_database(folder: Path, version: int, set_up: bool) -> tuple[Path, bytes]:
    path, key = folder / "till.db", secrets.token_bytes(32)
    with pytest.MonkeyPatch.context() as old:
        old.setattr(database, "MIGRATIONS", MIGRATIONS[:version])
        db = connect(path, key)
    if set_up:
        db.execute("INSERT INTO setting VALUES ('setup.done', '1')")
        db.execute(
            "INSERT INTO sale (checkout, at, clerk, total, rounding) VALUES ('c', '2026-01-02T03:04:05', 'Alex', 5, 0)"
        )
    db.close()
    return path, key


@pytest.mark.parametrize("version", [19, 20])  # as main 3b7d1ea and main 52f5b7d left a database
def test_an_upgraded_till_goes_on_rounding_to_five_cents(tmp_path: Path, version: int) -> None:
    path, key = old_database(tmp_path, version, set_up=True)
    store = Store(connect(path, key))
    assert store.cash_step() == 5
    assert store.db.execute("SELECT cash_step FROM sale").fetchone()[0] == 5
    store.db.close()


def test_a_new_till_does_not_round(tmp_path: Path) -> None:
    store = Store(connect(tmp_path / "till.db", secrets.token_bytes(32)))
    assert store.cash_step() == 1
    store.db.close()


def schema(db: database.Connection) -> list[tuple[str, str]]:
    return db.execute("SELECT name, sql FROM sqlite_master WHERE sql IS NOT NULL ORDER BY name").fetchall()


@pytest.mark.parametrize("version", [19, 20], ids=["main-3b7d1ea", "main-52f5b7d"])
def test_a_database_from_either_main_upgrades_to_the_schema_of_a_new_one(tmp_path: Path, version: int) -> None:
    fresh = connect(tmp_path / "fresh.db", secrets.token_bytes(32))
    path, key = old_database(tmp_path, version, set_up=True)
    upgraded = connect(path, key)
    assert schema(upgraded) == schema(fresh)
    assert upgraded.execute("PRAGMA user_version").fetchone() == fresh.execute("PRAGMA user_version").fetchone()
    names = [name for name, _ in schema(fresh)]
    assert "catalog_audit" in names and "invoice_payment_by_invoice" not in names
    upgraded.close()
    fresh.close()


def test_the_connector_migration_keeps_the_number_main_released_it_under() -> None:
    assert "CREATE TABLE catalog_audit" in MIGRATIONS[19]


def test_an_upgrade_from_main_keeps_its_audit_trail(tmp_path: Path) -> None:
    path, key = old_database(tmp_path, 20, set_up=False)
    with pytest.MonkeyPatch.context() as old:
        old.setattr(database, "MIGRATIONS", MIGRATIONS[:20])
        db = connect(path, key)
    db.execute(
        "INSERT INTO catalog_audit (at, actor, product_key, kind, decision) VALUES ('t', 'Admin', 'k', 'a', 'b')"
    )
    db.close()
    upgraded = connect(path, key)
    assert upgraded.execute("SELECT actor, product_key FROM catalog_audit").fetchall() == [("Admin", "k")]
    upgraded.close()


@pytest.mark.parametrize(("sold_at", "now"), [(1, 5), (1, 10), (5, 1)])
def test_a_refund_rounds_as_its_sale_did(app: QGuiApplication, sold_at: int, now: int) -> None:
    controller = Controller()
    controller.till.put_product(Product("thing", "Thing", 102, "Food"))
    controller.till.set_cash_step(sold_at)
    controller._apply_cash_step()
    controller.start("Alex")
    controller.tap("thing")
    paid = controller.sale.cash_due
    controller.go("pay")
    controller.quickCash(0)
    controller.acceptCash()
    controller.till.set_cash_step(now)
    controller._apply_cash_step()
    desk = controller._desk
    desk.open(1)
    desk.everything(True)
    desk.reason = "returned"
    desk.review()
    desk.confirm("Alex")
    assert desk.done is not None and desk.done.cash == paid


# ----- a renamed cashier -----


def test_held_baskets_follow_a_renamed_cashier(tmp_path: Path, app: QGuiApplication) -> None:
    till, _ = open_past_setup(tmp_path)
    till.add_clerk("Robin")
    controller = Controller(till=till)
    controller.start("Robin")
    controller.tap("coffee")
    controller.holdCart()
    till.rename_clerk("Robin", "Jo")
    assert [cart.clerk for cart in till.parked] == ["Jo"]
    assert [cart.clerk for cart in till.store.parked_carts()] == ["Jo"]
    controller.close()
    till.close()


def test_the_basket_left_on_screen_follows_a_rename(tmp_path: Path, app: QGuiApplication) -> None:
    till, _ = open_past_setup(tmp_path)
    till.add_clerk("Robin")
    controller = Controller(till=till)
    controller.start("Robin")
    controller.tap("coffee")
    controller.go("start")
    admin(controller, "staff")
    controller.staffPick("Robin")
    controller.staffRename()
    controller.nameClear()
    for char in "Jo":
        controller.nameKey(char)
    controller.nameOk()
    assert controller._owner == "Jo"
    controller.close()
    till.close()


# ----- the sale screen and admin -----


def test_new_rounding_applies_to_an_unpaid_basket(app: QGuiApplication) -> None:
    controller = Controller()
    controller.start("Alex")
    controller.tap("coffee")
    controller.till.set_cash_step(10)
    controller._apply_cash_step()
    assert controller.sale.cash_step == 10 and len(controller.sale.lines) == 1


def test_a_till_that_started_empty_can_edit_what_was_imported(tmp_path: Path, app: QGuiApplication) -> None:
    till, _ = open_past_setup(tmp_path)
    till.products = {}
    controller = Controller(till=till)
    admin(controller, "admin")
    controller.renameProduct()  # nothing to rename yet
    assert not controller.view["naming"]
    till.put_product(Product("thing", "Thing", 100, "Food"))
    controller.clearSearch()  # any redraw
    controller.renameProduct()
    assert controller.view["naming"]["text"] == "Thing"
    controller.close()
    till.close()


def test_no_category_may_be_called_favourites(app: QGuiApplication) -> None:
    controller = Controller()
    admin(controller, "admin")
    controller.pick("coffee")
    controller.newCategory()
    for char in "favourites":
        controller.nameKey(char)
    controller.nameOk()
    assert controller.view["naming"]["message"]
    assert controller.products["coffee"].category != "favourites"


@pytest.mark.parametrize(
    ("name", "size", "shown"),
    [
        ("T-Shirt", "S", "T-Shirt (S)"),
        ("Kid's Cap", "S", "Kid's Cap (S)"),
        ("Cup 500 ml", "500 ml", "Cup 500 ml"),
        ("Large Cup", "large", "Large Cup"),
        ("Cup (L)", "L", "Cup (L)"),
    ],
)
def test_a_size_is_left_off_only_when_the_name_has_it_as_words(name: str, size: str, shown: str) -> None:
    assert Product("p", name, 1, "Food", size_label=size).display_name == shown


def test_a_held_sized_product_stays_one_line(tmp_path: Path, app: QGuiApplication) -> None:
    till, _ = open_past_setup(tmp_path)
    shirt = Product("shirt", "Shirt", 100, "Food", group_name="Shirts", size_label="S")
    till.put_product(shirt)
    sale = Sale(tax=till.tax, methods=till.methods)
    sale.add(shirt)
    held = till.park("Alex", sale, "c1")
    resumed = till.store.parked_carts()[0].sale
    resumed.tax = till.tax
    resumed.add(till.products["shirt"])
    assert held.id and [line.quantity for line in resumed.lines] == [2000]
    till.close()


def test_a_method_with_nothing_marked_is_switched_off(tmp_path: Path, app: QGuiApplication) -> None:
    till, _ = open_past_setup(tmp_path)
    add_demo_voucher(till)
    marked = [p.key for p in till.products.values() if "Voucher" in p.eligible]
    till.set_eligible(marked[:-1], "Voucher", False)
    assert till.others["Voucher"].active
    till.put_product(replace(till.products[marked[-1]], eligible=frozenset()))
    assert not till.others["Voucher"].active
    till.close()


def test_the_admin_is_told_a_method_was_switched_off(app: QGuiApplication) -> None:
    controller = Controller()
    controller.start("Alex")
    admin(controller, "admin")
    *others, last = [p.key for p in controller.products.values() if "Voucher" in p.eligible]
    controller.till.set_eligible(others, "Voucher", False)
    controller.pick(last)
    controller.markProduct("Voucher")
    assert "is now switched off" in controller.view["message"]
    assert not controller.till.others["Voucher"].active and "Voucher" not in controller.sale.methods


def test_marking_and_agent_proposals_respect_each_other(tmp_path: Path, app: QGuiApplication) -> None:
    till, _ = open_past_setup(tmp_path)
    add_demo_voucher(till)
    key = next(iter(till.products))
    before = till.catalog_revisions[key]
    till.set_eligible([key], "Voucher", "Voucher" not in till.products[key].eligible)
    assert till.catalog_revisions[key] != before
    desk = AgentDesk(till, tmp_path / "exchange")
    for category in ("Favourites", "FAVOURITES"):
        fields = {"name": "New thing", "price_cents": 100, "category": category, "weighed": False, "unit": ""}
        with pytest.raises(ValueError, match="own tab"):
            desk.prepare(Proposal.create("a" * 32, "product", "", "", "", "", fields), lambda data: data)
    till.close()


def test_owed_in_all_ignores_the_search(app: QGuiApplication) -> None:
    controller = Controller()
    controller.start("Alex")
    controller.tap("coffee")
    controller.go("pay")
    controller.payMode("others")
    controller.payInvoice()
    controller.invoiceTypeCustomer()
    for char in "Abc":
        controller.nameKey(char)
    controller.nameOk()
    controller.acceptInvoice()
    controller.newSale()
    admin(controller, "invoices")
    total = controller.view["invoices"]["totalOwed"]
    controller.invoicesSearch()
    for char in "zzz":
        controller.nameKey(char)
    controller.nameOk()
    assert controller.view["invoices"]["rows"] == []
    assert controller.view["invoices"]["totalOwed"] == total != "$0.00"


# ----- the scanner and physical keys -----


@pytest.fixture
def scanning(app: QGuiApplication) -> Iterator[tuple[Controller, QQuickView]]:
    controller = Controller(scanner=KeyboardScanner())
    view = make_view(controller)
    try:
        yield controller, view
    finally:
        view.setSource(QUrl())
        view.close()


_AT = [100_000]


def press(view: QQuickView, text: str, gap: int) -> None:
    for char in text:
        _AT[0] += gap
        ends = {"\r": Qt.Key.Key_Return, "\t": Qt.Key.Key_Tab, "\n": Qt.Key.Key_Return}
        key = ends.get(char) or Qt.Key(ord(char.upper()))
        event = QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier, char)
        event.setTimestamp(_AT[0])
        QCoreApplication.sendEvent(view, event)


def scan(view: QQuickView, code: str = "0001005") -> None:
    _AT[0] += 1000
    press(view, code + "\r", 10)


def test_a_scan_types_nothing_into_cash_received(scanning: tuple[Controller, QQuickView]) -> None:
    controller, view = scanning
    controller.start("Alex")
    controller.tap("bread")
    controller.go("pay")
    press(view, "2", 200)
    scan(view)
    assert controller.view["entry"] == "2"
    assert controller.view["screen"] == "pay" and not controller.sale.payments
    assert controller.view["message"].startswith("Not added")


def test_a_scan_neither_types_nor_submits_a_passcode(scanning: tuple[Controller, QQuickView]) -> None:
    controller, view = scanning
    controller.start("Alex")
    controller.go("admin")
    press(view, "12", 200)
    scan(view)
    assert controller._lock is not None and controller._lock.entry == "12" and not controller._lock.busy


def test_a_scan_neither_types_nor_submits_a_name(scanning: tuple[Controller, QQuickView]) -> None:
    controller, view = scanning
    admin(controller, "admin")
    controller.pick("coffee")
    controller.renameProduct()
    scan(view)
    assert controller.view["naming"]["text"] == "Coffee"


def test_a_scan_finds_the_product_on_admin_products(scanning: tuple[Controller, QQuickView]) -> None:
    controller, view = scanning
    controller.start("Alex")
    controller.go("admin")
    enter(controller, demo.ADMIN_PASSCODE)
    scan(view)
    assert controller._admin == "coffee"


def test_a_day_can_be_counted_and_closed_after_a_reversal(app: QGuiApplication) -> None:
    controller = Controller()
    controller.start("Alex")
    controller.tap("bread")
    controller.go("pay")
    controller.key("1")
    controller.acceptCash()
    controller.go("sell")
    controller.startReverse()
    controller.confirmReverse()
    enter(controller, demo.ADMIN_PASSCODE)
    assert not controller.sale.payments
    controller.clear()
    controller.clear()
    admin(controller, "close")
    controller.key("0")
    controller.saveCount()
    controller.finishDay()
    controller.confirmClose()
    assert controller.view["screen"] == "close_done"


def test_a_z_report_is_headed_with_the_shop_profile_name(app: QGuiApplication) -> None:
    controller = Controller()
    controller.till.set_shop_profile(replace(controller.till.shop_profile, name="Corner Example"))
    controller.start("Alex")
    sell(controller, "coffee", new_sale=True)
    admin(controller, "close")
    for char in "2.75":
        controller.key(char)
    controller.saveCount()
    controller.finishDay()
    controller.confirmClose()
    assert "Corner Example" in "\n".join(controller._last_z_report)


def test_mark_products_tells_sizes_apart(tmp_path: Path, app: QGuiApplication) -> None:
    till, _ = open_past_setup(tmp_path)
    for size in ("S", "L"):
        till.put_product(Product(f"tee-{size}", "Tee", 100, "Kit", group_name="Tees", size_label=size))
    desk = MethodDesk(till)
    desk.pick("Voucher")
    desk.open_marking()
    names: list[str] = []
    for _ in range(desk.view()["markPages"]):
        names += [row["name"] for row in desk.view()["markProducts"]]
        desk.turn_products(1)
    assert "Tee (S)" in names and "Tee (L)" in names
    till.close()


def shown(view: QQuickView) -> list[str]:
    found, items = [], [view.rootObject()]
    while items:
        item = items.pop()
        if item.isVisible():
            items += item.childItems()
            if isinstance(item.property("text"), str):
                found.append(item.property("text"))
    return found


def test_a_reprint_is_one_at_a_time_and_hides_no_later_error(app: QGuiApplication) -> None:
    printer = ReceiptPrinterSimulator(connected=True)
    controller = Controller(printer=printer)
    controller.start("Alex")
    sell(controller, "coffee", new_sale=True)
    sell(controller, "bread", new_sale=True)
    view = make_view(controller)
    try:
        admin(controller, "refund")
        controller.refundOpen(1)
        controller.refundReprint()
        until(lambda: not controller.view["refund"]["printing"])
        QTest.qWait(30)
        assert "Receipt reprinted." in shown(view)
        controller._emit("Something else went wrong.")
        QTest.qWait(30)
        assert "Something else went wrong." in shown(view)
        controller._past_reprint = {**controller._past_reprint, "printing": True}
        controller.refundBack()
        controller.refundOpen(2)
        assert controller.view["refund"]["printing"]  # its button waits for the other one
    finally:
        view.setSource(QUrl())
        view.close()


def test_entering_a_quantity_disarms_clear(app: QGuiApplication) -> None:
    controller = Controller()
    controller.start("Alex")
    controller.tap("bread")
    controller.typeQuantity(0)
    controller._confirm_clear = True
    controller.key("2")
    controller.acceptEntry()
    assert not controller.view["confirmClear"]


@pytest.mark.parametrize(("sold_at", "paid_at"), [(1, 5), (5, 10), (5, 1), (10, 1)])
@pytest.mark.parametrize("parts", [1, 2])
def test_a_cash_paid_invoice_refunds_what_was_taken(sold_at: int, paid_at: int, parts: int) -> None:
    store = Store(connect(Path(":memory:"), secrets.token_bytes(32)))
    product = Product("thing", "Thing", 103, "Food")
    store.put_product(product)
    sale = Sale(cash_step=sold_at)
    sale.add(product, 2000)
    sale.pay_invoice(sale.due, "Abc")
    number = store.save_sale("c1", "Alex", sale)
    paid = round_cash(206, paid_at)
    InvoiceStore(store).mark_paid("p1", number, "Cash", 206, paid, "", "Alex", "Admin")
    given = 0
    for index in range(parts):
        quote = store.quotes(number, [2000 // parts])[0]
        given += store.save_refund(f"r{index}", number, "Alex", "back", quote).cash
    assert given == paid
    store.db.close()


@pytest.mark.parametrize("ends", ["\r\n", "\t\r"])
@pytest.mark.parametrize("field", ["lock", "name", "barcode"])
def test_a_scanner_that_sends_two_ends_confirms_nothing(
    scanning: tuple[Controller, QQuickView], field: str, ends: str
) -> None:
    controller, view = scanning
    if field == "lock":
        controller.start("Alex")
        controller.go("admin")
        press(view, "12", 200)
    else:
        admin(controller, "admin")
        controller.pick("coffee")
        if field == "name":
            controller.renameProduct()
        else:
            controller.editBarcode()
    _AT[0] += 1000
    press(view, "0001005" + ends, 10)
    if field == "lock":
        assert controller._lock is not None and controller._lock.entry == "12" and not controller._lock.busy
    else:
        assert controller.view["naming"], "still open, so nothing was saved"


# ----- scans that a field is waiting for -----


@pytest.mark.parametrize("end", ["\r", "\r\n"])
@pytest.mark.parametrize("opened", ["openSearch", "openAdminSearch"])
def test_a_scan_searches(scanning: tuple[Controller, QQuickView], opened: str, end: str) -> None:
    controller, view = scanning
    controller.start("Alex")
    if opened == "openAdminSearch":
        admin(controller, "admin")
    getattr(controller, opened)()
    _AT[0] += 1000
    press(view, "0001005" + end, 10)
    assert not controller.view["naming"]
    assert "0001005" in (controller._query, controller._admin_query)
    assert not controller.sale.lines


def test_a_scan_enters_a_discount_code(scanning: tuple[Controller, QQuickView]) -> None:
    controller, view = scanning
    controller.start("Alex")
    controller.tap("bread")
    controller.openDiscount()
    controller.discountCode()
    _AT[0] += 1000
    press(view, "12345\r\n", 10)
    assert controller._entry == "12345"  # the screen shows dots for a code
    assert [line.quantity for line in controller.sale.lines] == [1000]  # one bread, still


# ----- what an upgrade makes of old money -----


def money_database(folder: Path, confirmed: bool, sales: list[tuple[int, int, int]]) -> tuple[Path, bytes]:
    """A database from main with cash sales given as (total, rounding, cash applied)."""
    path, key = folder / "till.db", secrets.token_bytes(32)
    with pytest.MonkeyPatch.context() as old:
        old.setattr(database, "MIGRATIONS", MIGRATIONS[:20])
        db = connect(path, key)
    db.execute("INSERT INTO setting VALUES ('setup.done', '1')")
    if confirmed:
        db.execute("INSERT INTO setting VALUES ('setup.recovery_confirmed', '1')")
    for number, (total, rounding, applied) in enumerate(sales, 1):
        db.execute(
            "INSERT INTO sale (id, checkout, at, clerk, total, rounding)"
            " VALUES (?, ?, '2026-01-02T03:04:05', 'Alex', ?, ?)",
            (number, f"c{number}", total, rounding),
        )
        db.execute(
            "INSERT INTO sale_line (sale_id, position, product_key, name, price, unit, quantity, net,"
            " typed_weight, eligible, tax_points, tax, tax_included)"
            " VALUES (?, 0, 'thing', 'Thing', ?, '', 1, ?, 0, '', 0, 0, 0)",
            (number, total, total),
        )
        db.execute(
            "INSERT INTO payment (sale_id, position, method, applied, received, vouchers, denomination,"
            " restricted, same_form) VALUES (?, 0, 'Cash', ?, ?, 0, 0, 0, 0)",
            (number, applied, applied),
        )
    db.close()
    return path, key


@pytest.mark.parametrize(
    ("confirmed", "sales", "till_step", "sale_steps"),
    [
        (False, [], 1, []),  # made, never set up
        (True, [], 5, []),
        (True, [(1002, -2, 1000)], 5, [5]),
        (True, [(1004, -4, 1000)], 5, [10]),
        (True, [(1002, 0, 1002)], 1, [1]),
        (True, [(1002, 0, 1002), (1002, -2, 1000)], 1, [1, 5]),
    ],
)
def test_an_upgrade_reads_the_rounding_from_what_was_paid(
    tmp_path: Path, confirmed: bool, sales: list[tuple[int, int, int]], till_step: int, sale_steps: list[int]
) -> None:
    path, key = money_database(tmp_path, confirmed, sales)
    store = Store(connect(path, key))
    assert store.cash_step() == till_step
    assert [row[0] for row in store.db.execute("SELECT cash_step FROM sale ORDER BY id")] == sale_steps
    for number, (total, rounding, _) in enumerate(sales, 1):
        assert store.quotes(number, [1])[0].handover.cash == total + rounding
    store.db.close()


# ----- marked products -----


def test_the_import_says_which_method_it_switched_off(app: QGuiApplication) -> None:
    controller = Controller()
    admin(controller, "admin")
    marked = [p for p in controller.products.values() if "Voucher" in p.eligible]
    rows = "".join(f"{p.key},{p.name},{p.price / 100:.2f},no\n" for p in marked)
    parsed = parse_csv_bytes(f"key,name,price,voucher_ok\n{rows}".encode())
    dry = validate_import(
        parsed,
        auto_map_headers(parsed.headers)[1],
        controller.till.products,
        controller.till.tax.rates,
        methods=controller.till.for_marked,
    )
    assert dry.can_commit, dry.errors
    view = make_view(controller)
    try:
        controller.go("import")
        controller._importer.set_dry_run(dry)
        controller.importCommit()
        controller._emit()  # any later redraw
        QTest.qWait(30)
        assert any("is now switched off" in text for text in shown(view))
    finally:
        view.setSource(QUrl())
        view.close()


def test_the_button_that_switched_a_method_off_switches_it_on(app: QGuiApplication) -> None:
    controller = Controller()
    controller.start("Alex")
    admin(controller, "admin")
    *others, last = [p.key for p in controller.products.values() if "Voucher" in p.eligible]
    controller.till.set_eligible(others, "Voucher", False)
    controller.pick(last)
    controller.openMarks()
    assert not controller.till.others["Voucher"].active
    controller.openMarks()
    assert "Voucher" in controller.products[last].eligible
    assert controller.till.others["Voucher"].active and "Voucher" in controller.sale.methods
    assert "switched on again" in controller.view["message"]
    # One that the owner switched off stays off.
    controller.till.put_method(replace(controller.till.others["Voucher"], active=False))
    assert "Voucher" not in controller.till.markable


# ----- a category called Favourites from before the name was taken -----


def test_an_export_with_an_old_favourites_category_imports_again() -> None:
    old = Product("thing", "Thing", 100, "Favourites")
    parsed = parse_csv_bytes(export_catalog_csv([old]).encode())
    mapping = auto_map_headers(parsed.headers)[1]
    assert not validate_import(parsed, mapping, {"thing": old}, []).errors
    for existing in ({}, {"thing": replace(old, category="Food")}):
        assert validate_import(parsed, mapping, existing, []).errors


# ----- a reprint that fails after the clerk has moved on -----


def test_a_failed_reprint_adds_to_the_message_on_screen(app: QGuiApplication) -> None:
    printer = ReceiptPrinterSimulator(connected=True)
    controller = Controller(printer=printer)
    controller.start("Alex")
    sell(controller, "coffee", new_sale=True)
    admin(controller, "refund")
    controller.refundOpen(1)
    printer.connected = False
    controller.refundReprint()
    controller.refundBack()
    controller._emit("Something else went wrong.")
    until(lambda: not controller._past_reprint["printing"])
    message = controller.view["message"]
    assert message.startswith("Something else went wrong.") and "sale 1" in message


# ----- a scan replaces what a field holds -----


@pytest.mark.parametrize("end", ["\r", "\t", "\t\r"])
@pytest.mark.parametrize("opened", ["openSearch", "openAdminSearch"])
def test_a_scan_replaces_a_search_whatever_ends_it(
    scanning: tuple[Controller, QQuickView], opened: str, end: str
) -> None:
    controller, view = scanning
    controller.start("Alex")
    if opened == "openAdminSearch":
        admin(controller, "admin")
    controller._query = controller._admin_query = "old"
    getattr(controller, opened)()
    assert controller.view["naming"]["text"] == "old"
    _AT[0] += 1000
    press(view, "0001005" + end, 10)
    assert not controller.view["naming"]
    assert (controller._admin_query if opened == "openAdminSearch" else controller._query) == "0001005"
    assert not controller.sale.lines


@pytest.mark.parametrize("field", ["discount", "settings"])
def test_a_code_field_takes_only_a_scan_that_fits(scanning: tuple[Controller, QQuickView], field: str) -> None:
    controller, view = scanning
    controller.start("Alex")
    if field == "discount":
        controller.tap("bread")
        controller.openDiscount()
        controller.discountCode()
    else:
        admin(controller, "settings")
        controller.startCode()
    assert controller.field_takes_scan
    press(view, "7", 200)
    for wrong in ("9300000000017", "AB12345"):
        _AT[0] += 1000
        press(view, wrong + "\r", 10)
        assert controller._entry == "7"
        assert any("Scan not used" in text for text in shown(view))
    _AT[0] += 1000
    press(view, "12345\r", 10)
    assert controller._entry == "12345"


def test_only_a_saved_new_mark_switches_a_method_back_on(app: QGuiApplication, monkeypatch: pytest.MonkeyPatch) -> None:
    controller = Controller()
    controller.start("Alex")
    admin(controller, "admin")
    *others, last = [p.key for p in controller.products.values() if "Voucher" in p.eligible]
    controller.till.set_eligible(others, "Voucher", False)
    controller.pick(last)
    controller.markProduct("Voucher")
    assert not controller.till.others["Voucher"].active
    controller.till.set_eligible(others[:1], "Voucher", True)  # marked elsewhere, so it has a product

    def fail(*args: object, **kwargs: object) -> None:
        raise SaveFailed("disk full")

    with monkeypatch.context() as broken:
        broken.setattr(controller.till, "put_product", fail)
        controller.markProduct("Voucher")
    assert not controller.till.others["Voucher"].active
    controller.pick(others[0])
    controller.markProduct("Voucher")  # takes a mark off
    assert not controller.till.others["Voucher"].active
