"""Unit and end-to-end tests for plain-Python workflow services and wired trial screens."""

from __future__ import annotations

import ast
from dataclasses import replace
from pathlib import Path

import pytest

from napos import demo
from napos.__main__ import till_for
from napos.data import database
from napos.data.keys import create_key
from napos.domain.money import ONE
from napos.domain.sale import Product, Sale
from napos.services.catalog import CatalogSearch, filter_products, lookup_code
from napos.services.day_close import DayCloseService
from napos.services.refunds import RefundDesk
from napos.services.till import Till, open_trial
from napos.ui.controller import Controller


def _enter_lock(controller: Controller, code: str) -> None:
    for digit in code:
        controller.lockKey(digit)
    controller.lockOk()


def _enter_setup(controller: Controller, code: str) -> None:
    for digit in code:
        controller.setupKey(digit)
    controller.setupOk()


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


# ----- plain-Python CatalogSearch service -----


def test_catalog_search_filters_by_name_barcode_and_code() -> None:
    products = [
        Product("jam", "Strawberry Jam", 500, "Pantry", barcode="5012345678901", code="JAM1"),
        Product("tea", "Green Tea", 350, "Drinks", barcode="5098765432109", code="TEA"),
        Product("old", "Discontinued Tea", 300, "Drinks", barcode="5098765432999", hidden=True),
    ]
    assert [p.key for p in filter_products(products, "", "Favourites")] == ["jam", "tea"]
    assert [p.key for p in filter_products(products, "", "Drinks")] == ["tea"]
    assert [p.key for p in filter_products(products, "straw", "Drinks")] == ["jam"]
    assert [p.key for p in filter_products(products, "509876", "Favourites")] == ["tea"]
    assert [p.key for p in filter_products(products, "jam1", "Favourites")] == ["jam"]

    assert lookup_code(products, "5012345678901") == products[0]
    assert lookup_code(products, "tea") == products[1]
    assert lookup_code(products, "5098765432999") is None  # hidden


def test_catalog_search_tracks_unknown_code_and_clears_on_match() -> None:
    products = [Product("jam", "Strawberry Jam", 500, "Pantry", barcode="123456")]
    search = CatalogSearch()
    assert search.submit_scan(products, "999999") is None
    assert search.unknown_code == "999999"
    assert search.query == ""

    assert search.submit_scan(products, "123456") == products[0]
    assert search.unknown_code == ""
    assert search.query == ""


# ----- plain-Python DayCloseService & Migration 13 -----


def test_day_close_service_reconciles_tenders_refunds_staleness_and_closure(tmp_path: Path) -> None:
    till = open_trial(tmp_path, demo.PRODUCTS, demo.TAX, demo.METHODS, lambda _: None, demo.people())
    till.open_day(opening_float=10000, opened_by="Alex")

    # Sale 1: Cash ($5.00) + Debit ($4.25)
    sale1 = Sale(cash_step=demo.CASH_STEP, tax=till.tax, methods=till.methods)
    sale1.add(till.products["bread"])  # $6.50
    sale1.add(till.products["coffee"])  # $2.75 -> total $9.25
    sale1.start_card("Debit", 425)
    sale1.settle_card(True)
    sale1.pay_cash(500)
    receipt1 = till.complete("chk-1", "Alex", sale1)

    # Refund coffee ($2.75) in cash via RefundDesk
    desk = RefundDesk(till, demo.CASH_STEP, {"Voucher": (demo.VOUCHER_NAME, demo.VOUCHER_VALUE)})
    assert desk.open(receipt1) == ""
    desk.all(1)
    desk.reason = "Changed their mind"
    desk.cash_instead = True
    assert desk.review() == ""
    assert desk.confirm("Alex") == ""

    service = DayCloseService(till)
    summary = service.summary()
    assert summary.opening_float == 10000
    assert dict(summary.sales_by_method) == {"Debit": 425, "Cash": 500}
    assert summary.total_sales == 925
    assert summary.cash_sales == 500
    assert summary.cash_refunds == 275
    assert summary.total_refunds == 275
    # Expected = 10000 + 500 - 275 = 10225
    assert summary.expected_cash == 10225

    # Cannot finish before saving a count
    allowed, reason = service.can_finish(activity=0, has_pending_card=False)
    assert not allowed and "Save a drawer count" in reason

    # Save count -> ready to finish unless card pending
    service.save_count(10225, activity=0)
    assert service.can_finish(activity=0, has_pending_card=False) == (True, "")
    allowed, reason = service.can_finish(activity=0, has_pending_card=True)
    assert not allowed and "pending card" in reason.lower()

    # Subsequent cash activity marks count stale
    assert service.is_stale(activity=1)
    allowed, reason = service.can_finish(activity=1, has_pending_card=False)
    assert not allowed and "changed after this count" in reason

    # Recount and finish day
    service.save_count(10200, activity=1)
    closed = service.finish_day("Admin", activity=1, has_pending_card=False)
    assert closed.closed_at != ""
    assert closed.closed_by == "Admin"
    assert closed.expected_cash == 10225
    assert closed.counted_cash == 10200
    assert closed.difference == -25
    assert service.counted is None


def test_migration_12_to_13_backs_up_and_adds_trading_day(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with monkeypatch.context() as old:
        old.setattr(database, "MIGRATIONS", database.MIGRATIONS[:12])
        key = create_key(tmp_path / "till.key")
        db = database.connect(tmp_path / "till.db", key)
        db.execute("INSERT INTO setting VALUES ('setup.done', '1')")
        db.close()
    till = open_trial(tmp_path, demo.PRODUCTS, demo.TAX, demo.METHODS, lambda _: None, demo.people())
    assert till.store.db.execute("PRAGMA user_version").fetchone()[0] == len(database.MIGRATIONS)
    assert list(tmp_path.glob(f"till.db.before-{len(database.MIGRATIONS)}-from-12*"))
    day = till.open_day(5000, "Alex")
    assert day.opening_float == 5000


# ----- First-run GUI setup (Requirement 1) -----


def test_first_run_trial_shows_recovery_key_setup_screen_and_persists_passcode(tmp_path: Path) -> None:
    till = till_for(["--trial", str(tmp_path)])
    assert isinstance(till, Till)
    assert till.needs_setup and till.recovery_key != ""

    controller = Controller(till)
    assert controller.view["screen"] == "setup"
    assert controller.view["setup"]["recoveryKey"] == till.recovery_key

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
    till.store.db.close()

    # Restart opens straight on start screen, no setup prompt
    again = till_for(["--trial", str(tmp_path)])
    assert isinstance(again, Till)
    assert not again.needs_setup
    controller2 = Controller(again)
    assert controller2.view["screen"] == "start"


# ----- Barcode search, unknown code -> Add product, and Admin stock flows -----


def test_barcode_scan_unknown_code_and_admin_stock_flows_persist(tmp_path: Path) -> None:
    till = till_for(["--trial", str(tmp_path)])
    assert isinstance(till, Till)
    controller = Controller(till)

    # Complete first-run setup
    controller.setupToggleConfirm()
    _enter_setup(controller, "1234")
    _enter_setup(controller, "1234")
    controller.start("Alex")

    # Add an item to the basket first to verify Admin preserves clerk & basket
    controller.tap("coffee")
    assert len(controller.sale.lines) == 1

    # Scan unknown barcode -> offers Add product / Dismiss
    controller.submitScan("5012345000011")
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
    controller.setSearch("organic oat")
    assert [t["key"] for t in controller.view["tiles"]] == [created_key]
    controller.clearSearch()

    # Scanning a known piece barcode adds directly to the basket
    bread = replace(till.products["bread"], barcode="99001122")
    till.put_product(bread)
    controller.submitScan("99001122")
    assert len(controller.sale.lines) == 2
    assert controller.sale.lines[1].product.key == "bread"

    # Scanning while in Pay screen or Lock screen is ignored
    controller.go("pay")
    controller.submitScan("99001122")
    assert len(controller.sale.lines) == 2

    # Persist across restart
    till.store.db.close()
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
    controller.payMode("other")
    controller.stageCard("Debit")
    controller.startCard()
    controller.cardResult("approved")
    controller.newSale()

    # Open Close day via Admin
    controller.go("close")
    _enter_lock(controller, "1234")
    assert controller.view["screen"] == "close"
    close = controller.view["close"]
    assert {row["method"]: row["amount"] for row in close["salesByMethod"]} == {"Cash": "$2.75", "Debit": "$6.50"}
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

    # Recount and Finish day -> persists closure and returns to StartScreen
    _type_digits(controller, "5.50")
    controller.saveCount()
    assert controller.view["close"]["canFinish"]
    controller.finishDay()
    assert controller.view["screen"] == "start"
    assert controller.view["clerk"] == ""
    closed_rows = till.store.db.execute(
        "SELECT closed_by, expected_cash, counted_cash, difference FROM trading_day WHERE closed_at <> ''"
    ).fetchall()
    assert closed_rows == [("Alex", 550, 550, 0)]
