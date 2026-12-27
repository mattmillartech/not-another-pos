"""The screens on a real encrypted database: what is sold stays sold."""

from dataclasses import replace
from pathlib import Path

import pytest
from sqlcipher3 import dbapi2 as sqlcipher

from napos import demo
from napos.services.till import SavedTill, open_trial
from napos.ui.controller import Controller


def open_in(folder: Path) -> tuple[SavedTill, list[str]]:
    shown: list[str] = []
    till = open_trial(folder, demo.PRODUCTS, demo.TAX, demo.METHODS, shown.append)
    return till, shown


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
    controller.go("admin")
    controller.pick("coffee")
    controller.editPrice()
    for pressed in "3.10":
        controller.key(pressed)
    controller.savePrice()
    controller.go("settings")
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


def test_screens_with_made_up_figures_are_closed_in_a_trial(tmp_path: Path) -> None:
    till, _ = open_in(tmp_path)
    controller = Controller(till)
    controller.start("Alex")
    for screen in ("refund", "close"):
        controller.go(screen)
        assert controller.view["screen"] == "sell"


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
    controller.go("admin")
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
        open_trial(tmp_path, broken, demo.TAX, demo.METHODS, shown.append)
    till, again = open_in(tmp_path)
    assert shown == again and len(again) == 1
    assert len(till.products) == len(demo.PRODUCTS) and till.products["bread"].stock == 8000


def test_counting_switched_on_again_starts_from_nothing(tmp_path: Path) -> None:
    till, _ = open_in(tmp_path)
    controller = Controller(till)
    controller.start("Alex")
    controller.go("admin")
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


def test_stock_received_is_not_reported_unsaved_when_only_the_reread_fails(tmp_path: Path) -> None:
    till, _ = open_in(tmp_path)
    real = till.store.products

    def fail() -> list[object]:
        raise sqlcipher.OperationalError("busy")

    till.store.products = fail  # type: ignore[assignment,method-assign]
    till.receive("bread", 12)  # no SaveFailed: it was written
    till.store.products = real  # type: ignore[method-assign]
    assert till.store.stock("bread") == 20000
