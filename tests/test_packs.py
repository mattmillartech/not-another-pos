"""Pack pricing and decimal quantities for products sold by the piece."""

from __future__ import annotations

import os
import random
from collections.abc import Iterator
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import pytest
from PySide6.QtGui import QGuiApplication
from ui_helpers import ScreenHarness, admin, assert_no_text_overlap, type_keys

from napos import demo
from napos.data import database
from napos.data.database import MIGRATIONS, connect
from napos.data.reports import Reach, ReportStore
from napos.data.store import Store
from napos.domain.catalog_csv import auto_map_headers, export_catalog_csv, parse_csv_bytes, validate_import
from napos.domain.discount import Discount
from napos.domain.money import pack_text, shelf_total
from napos.domain.payouts import Payee, PayeeKind
from napos.domain.receipt import format_receipt_lines
from napos.domain.refunds import SoldLine, line_refund
from napos.domain.sale import Product, Sale, item_count
from napos.domain.tax import TaxRate, TaxSettings
from napos.services.access import hash_passcode
from napos.services.payouts import PayoutDesk, PayoutService
from napos.services.refunds import RefundDesk
from napos.services.till import SaveFailed, Till, open_demo
from napos.ui.controller import Controller

ROLL = Product("roll", "Roll", 50, "Food", pack_name="half dozen", pack_size=6, pack_price=250)
BUN = Product("bun", "Bun", 100, "Food", pack_name="dozen", pack_size=12, pack_price=1000)
ODD = Product("tart", "Tart", 40, "Food", pack_name="trio", pack_size=3, pack_price=100)
CORD = Product("cord", "Cord", 80, "Food", decimals=True)
PIN = Product("pin", "Pin", 30, "Food")
PRODUCTS = (ROLL, BUN, ODD, CORD, PIN)
TAXED = TaxSettings(True, False, (TaxRate("vat", "Tax", 825),), "vat")
INCLUDED = TaxSettings(True, True, (TaxRate("vat", "Tax", 1000),), "vat")


def open_till(tax: TaxSettings | None = None, *products: Product) -> Till:
    people = demo.people()
    people[-1].passcode = hash_passcode("1234")
    return open_demo(products or PRODUCTS, tax or TaxSettings(), demo.METHODS, people, cash_step=1)


@pytest.fixture
def till() -> Iterator[Till]:
    opened = open_till()
    yield opened
    opened.close()


def sale_of(till: Till, *items: tuple[str, int]) -> Sale:
    sale = Sale(tax=till.tax)
    for key, quantity in items:
        sale.add(till.products[key], quantity)
    return sale


def save(till: Till, sale: Sale) -> int:
    sale.pay_cash(sale.cash_due)
    return till.complete(uuid4().hex, "Sam", sale)


def give_back(till: Till, number: int, *quantities: int) -> int:
    """Refund these quantities and return the money handed over."""
    quote = till.quotes(number, list(quantities), False)[0]
    handover = till.refund(uuid4().hex, number, "Sam", "Changed their mind", quote, frozenset(), False)
    return handover.cash


# ----- the price of a line -----


@pytest.mark.parametrize(
    ("pieces", "cents"),
    [(1, 50), (5, 250), (6, 250), (7, 292), (11, 458), (12, 500), (18, 750)],
)
def test_below_at_and_above_the_pack_size(pieces: int, cents: int) -> None:
    sale = Sale()
    sale.add(ROLL, pieces * 1000)
    assert sale.total == cents


def test_the_rate_comes_from_the_pack_price_and_is_rounded_once_for_the_line() -> None:
    # 100 for 3 is 33.33 each: rounding a piece first would give 132 and 264.
    assert [shelf_total(40, n * 1000, 3, 100) for n in (2, 3, 4, 5, 8)] == [80, 100, 133, 167, 267]
    assert shelf_total(40, 3000, 2, 25) == 38  # 37.5, halves up


def test_lines_that_merge_reach_the_pack_and_separate_lines_count_on_their_own() -> None:
    sale = Sale()
    for _ in range(6):
        sale.add(ROLL)
    assert (len(sale.lines), sale.total) == (1, 250)
    sale.set_line_note(0, "boxed")
    sale.add(ROLL, 2000)
    assert (len(sale.lines), sale.total) == (2, 250 + 100)


def test_a_changed_pack_goes_on_a_line_of_its_own() -> None:
    sale = Sale()
    sale.add(ROLL, 3000)
    sale.add(replace(ROLL, pack_price=240), 3000)
    assert [line.shelf_total for line in sale.lines] == [150, 150]


def test_an_override_price_goes_by_the_piece() -> None:
    sale = Sale()
    sale.add(ROLL, 6000)
    sale.set_line_discount(0, "override", 45, "admin")
    assert sale.total == 270


def test_whole_products_refuse_fractions_and_decimal_ones_take_two_places() -> None:
    sale = Sale()
    with pytest.raises(ValueError, match="whole numbers"):
        sale.add(PIN, 1500)
    with pytest.raises(ValueError, match="whole numbers"):
        sale.add(ROLL, 1500)
    sale.add(CORD, 1250)
    assert sale.total == 100
    with pytest.raises(ValueError, match="two decimal places"):
        sale.add(CORD, 1255)
    with pytest.raises(ValueError, match="two decimal places"):
        sale.set_quantity(0, 1)
    sale.set_quantity(0, 2000)
    sale.add(PIN, 2000)
    assert item_count(sale.lines) == 3  # the cord is one item however long


@pytest.mark.parametrize(
    "bad",
    [
        {"weighed": True, "unit": "kg", "pack_name": "box", "pack_size": 2, "pack_price": 5},
        {"weighed": True, "unit": "kg", "decimals": True},
        {"decimals": True, "pack_name": "box", "pack_size": 2, "pack_price": 5},
        {"pack_name": "box", "pack_size": 1, "pack_price": 5},
        {"pack_name": "", "pack_size": 6, "pack_price": 5},
        {"pack_name": "box", "pack_size": 6, "pack_price": 0},
    ],
)
def test_a_product_refuses_a_pack_or_decimals_it_cannot_have(bad: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        Product("x", "X", 10, "Food", **bad)


def test_the_receipt_describes_packs_without_a_sum_that_does_not_add_up(till: Till) -> None:
    number = save(till, sale_of(till, ("bun", 18000)))
    lines = format_receipt_lines(till.sale_receipt(number).lines)
    assert lines == ["Bun  × 18 (1 dozen + 6)  $15.00"]
    assert pack_text(24000, "dozen", 12) == "2 dozen"


# ----- what a sale keeps -----


def test_a_later_pack_price_does_not_change_an_old_sale(till: Till) -> None:
    number = save(till, sale_of(till, ("bun", 18000)))
    before = till.sale_receipt(number)
    till.put_product(replace(till.products["bun"], price=500, pack_name="box", pack_size=2, pack_price=900))
    assert till.sale_receipt(number) == before
    report = ReportStore(till.store).entries(Reach((0, 1 << 40)))
    assert (report[0].gross, report[0].discounts) == (1500, 0)
    assert give_back(till, number, 6000) == 500
    assert give_back(till, number, 12000) == 1000


def test_held_and_unfinished_baskets_keep_the_pack(till: Till) -> None:
    sale = sale_of(till, ("bun", 18000), ("cord", 1250))
    cart = till.park("Sam", sale, uuid4().hex)
    till.put_product(replace(till.products["bun"], pack_price=2000))
    till.put_product(replace(till.products["cord"], decimals=False))
    kept = till.store.parked_carts()[0]
    assert (kept.id, kept.total) == (cart.id, 1600)
    assert [line.product.decimals for line in kept.lines] == [False, True]
    sale.pay_cash(100)
    till.save_pending(uuid4().hex, "Sam", sale)
    assert till.store.pending_checkouts()[0].sale.total == 1600


def test_a_database_from_before_packs_upgrades(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path, key = tmp_path / "till.db", bytes(range(32))
    with monkeypatch.context() as old:
        old.setattr(database, "MIGRATIONS", MIGRATIONS[:41])
        db = connect(path, key)
        db.execute("INSERT INTO product (key, name, price, category) VALUES ('pin', 'Pin', 30, 'Food')")
        db.close()
    db = connect(path, key)
    assert db.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)
    product = Store(db).products()[0]
    assert (product.pack_size, product.pack_name, product.decimals) == (0, "", False)
    db.close()


# ----- refunds -----


def test_returning_from_a_dozen_when_fewer_would_cost_more(till: Till) -> None:
    # 12 cost 10.00 and 11 would cost 11.00: nothing comes back for one, and it is never negative.
    number = save(till, sale_of(till, ("bun", 12000)))
    assert [till.line_amounts(number, [n * 1000])[0] for n in (1, 2, 3, 12)] == [0, 0, 100, 1000]
    assert give_back(till, number, 1000) == 0
    assert give_back(till, number, 1000) == 0
    assert give_back(till, number, 1000) == 100
    assert give_back(till, number, 9000) == 900


def test_part_of_a_pack_line_in_one_step(till: Till) -> None:
    number = save(till, sale_of(till, ("bun", 18000)))
    assert give_back(till, number, 6000) == 500  # twelve kept cost 10.00 of the 15.00


@pytest.mark.parametrize("seed", range(150))
def test_any_run_of_returns_from_a_pack_line_ends_exact(seed: int) -> None:
    rng = random.Random(seed)
    size, price, pieces = rng.randrange(2, 13), rng.randrange(1, 300), rng.randrange(1, 60)
    pack_price = rng.randrange(1, 2 * price * size)
    paid = rng.randrange(0, shelf_total(price, pieces * 1000, size, pack_price) + 1)
    returned = back = 0
    while returned < pieces:
        now = rng.randrange(1, pieces - returned + 1)
        line = SoldLine(paid, pieces * 1000, frozenset(), returned * 1000, back, price, size, pack_price)
        value = line_refund(line, now * 1000)
        assert 0 <= value <= paid - back
        returned, back = returned + now, back + value
    assert back == paid


@pytest.mark.parametrize("tax", [TaxSettings(), TAXED, INCLUDED], ids=["none", "added", "included"])
def test_discounts_and_tax_on_a_pack_line_come_back_exactly(tax: TaxSettings) -> None:
    till = open_till(tax)
    try:
        sale = sale_of(till, ("bun", 13000), ("tart", 4000), ("pin", 1000))
        sale.set_line_discount(0, "percent", 1000, "admin")
        sale.set_line_discount(1, "amount", 7, "admin")
        sale.set_discount(Discount("admin", amount=111))
        paid = sale.total
        taxes = [line.tax for line in sale.priced()]
        number = save(till, sale)
        money = 0
        for quantities in ((1000, 1000, 0), (1000, 0, 0), (5000, 2000, 1000), (6000, 1000, 0)):
            money += give_back(till, number, *quantities)
            for amount, taxed in till.store.db.execute("SELECT amount, tax FROM refund_line").fetchall():
                assert 0 <= taxed <= amount
        assert money == paid
        rows = till.store.db.execute(
            "SELECT position, sum(tax), sum(amount) FROM refund_line GROUP BY position ORDER BY position"
        ).fetchall()
        assert [row[1] for row in rows] == taxes
        assert sum(row[2] for row in rows) == paid
    finally:
        till.close()


def test_a_return_for_nothing_says_so_and_can_restock(till: Till) -> None:
    till.put_product(replace(till.products["bun"], stock=20000))
    number = save(till, sale_of(till, ("bun", 12000)))
    desk = RefundDesk(till)
    desk.open(number)
    desk.set(0, 1000)
    desk.toggle_restock(0)
    desk.set_reason("Changed their mind")
    desk.review()
    view = desk.view()
    assert view["ready"]
    expected_give = [
        {"label": "Nothing to give back \u2014 remaining items revert to single-piece pricing", "amount": "$0.00"}
    ]
    assert view["gives"] == expected_give
    assert desk.confirm("Sam") == ""
    assert desk.view()["gives"] == expected_give
    assert till.products["bun"].stock == 9000


def test_a_pack_line_with_its_own_price_comes_back_by_the_piece(till: Till) -> None:
    sale = sale_of(till, ("bun", 12000))
    sale.set_line_discount(0, "override", 90, "admin")
    number = save(till, sale)
    assert [give_back(till, number, n * 1000) for n in (1, 5, 6)] == [90, 450, 540]


def test_a_payout_receives_two_decimal_places_and_no_more(till: Till) -> None:
    till.put_product(replace(till.products["cord"], stock=0))
    service = PayoutService(till, 5)
    kind = service.put_kind(PayeeKind(0, "Suppliers", brings_stock=True))
    payee = service.put_payee(Payee(0, kind, "Example Supplier"))
    desk = PayoutDesk(service, lambda: date(2026, 3, 14))
    desk.choose_payee(payee)
    desk.open_stock()
    desk.count_product("cord")
    desk.typed = "1.255"
    assert desk.set_received() == "Use at most two decimal places."
    desk.typed = "1.25"
    assert desk.set_received() == ""
    assert desk.received == {"cord": 1250}


def test_a_fraction_already_in_stock_does_not_let_a_third_place_in(till: Till) -> None:
    existing = {"cord": replace(CORD, stock=2250)}
    head = "key,name,price,stock\n"
    assert read(head + "cord,Cord,0.80,2.5\n", existing).can_commit
    assert not read(head + "cord,Cord,0.80,2.255\n", existing).can_commit
    till.put_product(replace(till.products["cord"], stock=2250))
    controller = Controller(till)
    admin(controller)
    controller.pick("cord")
    controller.startCorrection()
    controller.setCorrectionReason("Counted")
    type_keys(controller, "2.255")
    controller.saveCorrection()
    assert till.products["cord"].stock == 2250


def test_refunding_a_decimal_line(till: Till) -> None:
    number = save(till, sale_of(till, ("cord", 2500), ("pin", 2000)))
    till.put_product(replace(till.products["cord"], decimals=False))  # the sale keeps how it was sold
    desk = RefundDesk(till)
    desk.open(number)
    desk.type_for(0)
    assert desk.typing_allows_decimal()
    assert desk.typed("1.255") == "Use at most two decimal places."
    assert desk.typed("1.25") == ""
    desk.type_for(1)
    assert desk.typed("0.5") == "Type a whole number."
    assert give_back(till, number, 1250, 0) == 100
    with pytest.raises(SaveFailed, match="whole numbers"):
        give_back(till, number, 1, 0)


# ----- the catalogue file -----


def read(text: str, existing: dict[str, Product]) -> Any:
    parsed = parse_csv_bytes(text.encode())
    return validate_import(parsed, auto_map_headers(parsed.headers)[1], existing, ())


def test_the_catalogue_file_round_trips_and_lists_changes() -> None:
    existing = {p.key: p for p in PRODUCTS}
    assert read(export_catalog_csv(PRODUCTS), existing).unchanged_count == len(PRODUCTS)
    assert read(export_catalog_csv(PRODUCTS), {}).new_products == PRODUCTS
    changed = [replace(ROLL, pack_price=240), replace(PIN, decimals=True)]
    result = read(export_catalog_csv(changed), existing)
    assert result.preview_rows[0].detail == ("Update · pack half dozen of 6 for $2.50 -> half dozen of 6 for $2.40")
    assert result.preview_rows[1].detail == "Update · decimal quantities"


def test_a_file_without_the_columns_leaves_them_and_blank_ones_clear_them() -> None:
    existing = {p.key: p for p in PRODUCTS}
    kept = read("key,name,price\nroll,Roll,0.55\ncord,Cord,0.80\n", existing)
    assert kept.updated_products == (replace(ROLL, price=55),)
    cleared = read("key,name,price,pack_name,pack_size,pack_price\nroll,Roll,0.50,,,\n", existing)
    assert cleared.updated_products == (replace(ROLL, pack_name="", pack_size=0, pack_price=0),)


@pytest.mark.parametrize(
    ("row", "column"),
    [
        ("x,X,1,true,box,6,5,", "pack_size"),
        ("x,X,1,true,,,,true", "decimals"),
        ("x,X,1,false,box,6,5,true", "decimals"),
        ("x,X,1,false,box,,,", "pack_size"),
        ("x,X,1,false,box,1.5,5,", "pack_size"),
    ],
)
def test_the_file_refuses_what_a_product_cannot_have(row: str, column: str) -> None:
    result = read(f"key,name,price,weighed,pack_name,pack_size,pack_price,decimals\n{row}\n", {})
    assert [error.column for error in result.errors] == [column]


def test_a_file_that_makes_a_pack_product_weighed_drops_the_pack() -> None:
    result = read("key,name,price,weighed\nroll,Roll,0.50,true\n", {"roll": ROLL})
    assert result.updated_products[0].pack_size == 0 and result.updated_products[0].weighed


def test_decimal_stock_counts_in_the_file() -> None:
    head = "key,name,price,stock,decimals\n"
    assert read(head + "c,C,1,2.25,true\n", {}).can_commit
    assert not read(head + "c,C,1,2.255,true\n", {}).can_commit
    assert not read(head + "c,C,1,2.25,false\n", {}).can_commit


# ----- the screens -----


def view_of(controller: Controller) -> dict[str, Any]:
    return cast(dict[str, Any], controller.view)


def test_the_cart_adds_and_removes_packs(app: QGuiApplication, till: Till, qt_messages: list[str]) -> None:
    ui = ScreenHarness(till=till, messages=qt_messages, start_clerk="Sam")
    try:
        ui.app.tap("bun")
        for _ in range(10):
            ui.app.step(0, 1)
        row = view_of(ui.app)["cart"][0]
        assert row["detail"] == "1 more makes a dozen, $10.00 · $1.00 each"
        ui.tap("+ dozen")
        row = view_of(ui.app)["cart"][0]
        assert (row["quantity"], row["detail"]) == ("23", "1 dozen + 11 · $10.00 a dozen")
        assert row["total"] == "$19.17"
        ui.clear()
        ui.read("Remove")
        ui.app.typeQuantity(0)
        ui.tap("Note")
        ui.write("boxed")
        assert view_of(ui.app)["cart"][0]["note"] == "Boxed"
        ui.clear()
        ui.app.cancelEntry()
        ui.tap("\u2212 dozen")
        assert view_of(ui.app)["cart"][0]["quantity"] == "11"
        assert not view_of(ui.app)["cart"][0]["canDropPack"]
        ui.app.stepPack(0, -1)
        assert view_of(ui.app)["cart"][0]["quantity"] == "11"
    finally:
        ui.close(clear_source=True)


def test_typing_a_quantity_takes_two_places_for_a_decimal_product(till: Till) -> None:
    controller = Controller(till)
    controller.start("Sam")
    controller.tap("cord")
    controller.typeQuantity(0)
    type_keys(controller, "1.255")
    assert view_of(controller)["entry"] == "1.25"
    assert view_of(controller)["weigh"]["allowDecimal"]
    controller.acceptEntry()
    assert view_of(controller)["cart"][0]["quantity"] == "1.25"
    controller.step(0, 1)
    assert view_of(controller)["cart"][0]["quantity"] == "2.25"
    controller.tap("pin")
    controller.typeQuantity(1)
    type_keys(controller, "1.5")
    assert view_of(controller)["entry"] == "15"


def test_stock_of_a_decimal_product_is_received_and_counted_to_two_places(till: Till) -> None:
    till.put_product(replace(till.products["cord"], stock=0))
    controller = Controller(till)
    admin(controller)
    controller.pick("cord")
    controller.startReceive()
    type_keys(controller, "2.755")
    controller.saveReceive()
    assert till.products["cord"].stock == 2750
    controller.startCorrection()
    controller.setCorrectionReason("Counted")
    type_keys(controller, "1.5")
    controller.saveCorrection()
    assert till.products["cord"].stock == 1500


def test_the_product_editor_sets_a_pack_and_decimals(app: QGuiApplication, till: Till, qt_messages: list[str]) -> None:
    ui = ScreenHarness(till=till, messages=qt_messages)
    try:
        ui.admin()
        ui.app.pick("pin")
        ui.tap("Whole numbers")
        ui.app.editPackName()
        ui.write("box")
        type_keys(ui.app, "4")
        ui.app.pickPackField("price")
        type_keys(ui.app, "1.00")
        ui.clear()
        ui.tap("Save pack")
        pin = till.products["pin"]
        assert (pin.pack_name, pin.pack_size, pin.pack_price) == ("box", 4, 100)
        assert till.store.db.execute("SELECT count(*) FROM catalog_audit").fetchone()[0] == 1
        ui.app.setDecimals(True)
        assert not till.products["pin"].decimals
        ui.tap("Remove pack")
        assert till.products["pin"].pack_size == 4
        ui.tap("Tap again to remove")
        ui.tap("Up to 2 decimals")
        assert till.products["pin"].decimals and not till.products["pin"].pack_size
        ui.tap("Done")
        assert_no_text_overlap(ui.view)
        ui.app.toggleWeighed()
        assert till.products["pin"].weighed and not till.products["pin"].decimals
    finally:
        ui.close(clear_source=True)


def test_a_long_pack_name_fits_the_cart(app: QGuiApplication, qt_messages: list[str]) -> None:
    long = replace(BUN, pack_name="family carton"[:12], pack_size=100, pack_price=8000)
    till = open_till(None, long)
    ui = ScreenHarness(till=till, messages=qt_messages, start_clerk="Sam")
    try:
        ui.app.tap("bun")
        ui.app.stepPack(0, 1)
        assert view_of(ui.app)["cart"][0]["quantity"] == "101"
        assert_no_text_overlap(ui.view)
        ui.view.grabWindow().save(os.environ.get("PACK_SHOT", "") or os.devnull, "PNG")
    finally:
        ui.close(clear_source=True)
        till.close()


def test_decimal_mode_disables_pack_keypad_and_clears_stale_entry(
    app: QGuiApplication, till: Till, qt_messages: list[str]
) -> None:
    ui = ScreenHarness(till=till, messages=qt_messages)
    try:
        ui.admin()
        ui.app.pick("pin")
        ui.app.editSelling()
        # Type unsaved pack text, then switch to decimal mode.
        type_keys(ui.app, "6")
        assert view_of(ui.app)["admin"]["packSize"] == "6"
        assert view_of(ui.app)["admin"]["packDirty"]

        ui.app.setDecimals(True)
        admin_view = view_of(ui.app)["admin"]
        assert admin_view["decimals"]
        assert not admin_view["packDirty"]
        assert admin_view["packNotice"] == "Saved: Up to 2 decimals"
        assert admin_view["packSize"] == ""

        # Keypad input is ignored in decimal mode and QML keypad + keys are disabled.
        type_keys(ui.app, "99")
        ui.app.key("back")
        assert view_of(ui.app)["admin"]["packSize"] == ""
        assert view_of(ui.app)["entry"] == ""

        root = ui.view.rootObject()
        assert root is not None
        panel = root.findChild(object, "sellingPanel")
        assert panel is not None
        keypads = [child for child in panel.childItems() if child.property("bottomLeftKey") is not None]
        assert len(keypads) == 1
        assert not keypads[0].isEnabled()
        # Every visible child key button inside the Keypad is also disabled.
        key_buttons = [
            btn
            for slot in keypads[0].childItems()
            for btn in slot.childItems()
            if btn.property("text") is not None and btn.isVisible()
        ]
        assert key_buttons and all(not btn.isEnabled() for btn in key_buttons)
        assert_no_text_overlap(ui.view)

        # Switching back to Whole numbers re-enables the keypad with no stale entry text.
        ui.app.setDecimals(False)
        admin_view = view_of(ui.app)["admin"]
        assert not admin_view["decimals"]
        assert admin_view["packNotice"] == "Saved: Whole numbers"
        assert admin_view["packSize"] == ""
        assert view_of(ui.app)["entry"] == ""
        assert keypads[0].isEnabled()
        type_keys(ui.app, "4")
        assert view_of(ui.app)["admin"]["packSize"] == "4"
    finally:
        ui.close(clear_source=True)


def test_pack_save_state_confirmation_and_two_tap_discard(
    app: QGuiApplication, till: Till, qt_messages: list[str]
) -> None:
    ui = ScreenHarness(till=till, messages=qt_messages)
    try:
        ui.admin()
        ui.app.pick("pin")
        ui.app.editSelling()
        assert not view_of(ui.app)["admin"]["packDirty"]

        # Unsaved edits mark packDirty and require two taps on Done to discard.
        ui.app.editPackName()
        ui.write("box")
        type_keys(ui.app, "4")
        ui.app.pickPackField("price")
        type_keys(ui.app, "1.00")
        ui.app.setDecimals(False)
        assert view_of(ui.app)["admin"]["packDirty"]
        assert not view_of(ui.app)["admin"]["confirmDiscardPack"]
        ui.app.openPicker("filter_category")
        ui.app.go("admin_home")
        assert view_of(ui.app)["admin"]["confirmDiscardPack"]
        ui.app.toggleAdminLowStock()
        assert not view_of(ui.app)["admin"]["confirmDiscardPack"]
        ui.app.toggleAdminLowStock()

        ui.tap("Done")
        assert view_of(ui.app)["admin"]["editingSelling"]
        assert view_of(ui.app)["admin"]["confirmDiscardPack"]
        assert "Unsaved pack changes" in view_of(ui.app)["message"]
        assert_no_text_overlap(ui.view)

        ui.tap("Tap again to discard")
        assert not view_of(ui.app)["admin"]["editingSelling"]
        assert not till.products["pin"].pack_size

        # Saving shows confirmation notice and resets packDirty so Done exits in one tap.
        ui.app.editSelling()
        ui.app.editPackName()
        ui.write("box")
        type_keys(ui.app, "4")
        ui.app.pickPackField("price")
        type_keys(ui.app, "1")
        ui.clear()
        ui.tap("Save pack")
        admin_view = view_of(ui.app)["admin"]
        assert not admin_view["packDirty"]
        assert admin_view["packNotice"] == "Saved: 4 a box for $1.00"
        assert admin_view["packPrice"] == "1.00"
        assert_no_text_overlap(ui.view)

        # Remove pack requires two taps, shows confirmation notice, and resets packDirty so Done exits on one tap.
        ui.tap("Remove pack")
        admin_view = view_of(ui.app)["admin"]
        assert admin_view["hasPack"]
        assert admin_view["confirmRemovePack"]
        ui.tap("Tap again to remove")
        admin_view = view_of(ui.app)["admin"]
        assert not admin_view["hasPack"]
        assert not admin_view["confirmRemovePack"]
        assert not admin_view["packDirty"]
        assert admin_view["packNotice"] == "Saved: Pack removed"
        ui.tap("Done")
        assert not view_of(ui.app)["admin"]["editingSelling"]
    finally:
        ui.close(clear_source=True)


def test_sell_tiles_show_pack_pricing_and_entry_note_btn_reflects_note(
    app: QGuiApplication, till: Till, qt_messages: list[str]
) -> None:
    weighed = Product("apple", "Apple", 299, "Food", weighed=True, unit="kg")
    till.put_product(weighed)
    till.put_product(Product("bulk", "Bulk", 10000, "Food", pack_name="Box", pack_size=1000, pack_price=9000000))
    ui = ScreenHarness(till=till, messages=qt_messages, start_clerk="Sam")
    try:
        assert any(text == "1000/$90,000.00" and not truncated for text, _, truncated in ui.visible_texts())
        tiles = {tile["key"]: tile["price"] for tile in view_of(ui.app)["tiles"]}
        assert tiles["bun"] == "$1.00 \u00b7 12/$10.00"
        assert tiles["roll"] == "$0.50 \u00b7 6/$2.50"
        assert tiles["pin"] == "$0.30"
        assert tiles["apple"] == "$2.99 / kg"
        assert_no_text_overlap(ui.view)

        # Packed line entryNoteBtn reflects selected state when a note is set.
        ui.app.tap("bun")
        ui.app.typeQuantity(0)
        assert view_of(ui.app)["weigh"]["note"] == ""
        root = ui.view.rootObject()
        assert root is not None
        note_btn = root.findChild(object, "entryNoteBtn")
        assert note_btn is not None
        assert not bool(note_btn.property("selected"))

        ui.tap("Note")
        ui.write("boxed")
        assert view_of(ui.app)["weigh"]["note"] == "Boxed"
        assert bool(note_btn.property("selected"))
        assert_no_text_overlap(ui.view)
    finally:
        ui.close(clear_source=True)


def test_partial_pack_zero_refund_explains_repricing_on_screen(
    app: QGuiApplication, till: Till, qt_messages: list[str]
) -> None:
    number = save(till, sale_of(till, ("bun", 12000)))
    ui = ScreenHarness(till=till, messages=qt_messages, start_clerk="Sam")
    try:
        ui.admin("refund")
        ui.app.refundOpen(number)
        ui.app.refundStep(0, 1)
        gives = view_of(ui.app)["refund"]["gives"]
        assert gives == [
            {
                "label": "Nothing to give back \u2014 remaining items revert to single-piece pricing",
                "amount": "$0.00",
            }
        ]
        assert_no_text_overlap(ui.view)
    finally:
        ui.close(clear_source=True)
