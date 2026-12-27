"""The screens on a real encrypted database: what is sold stays sold."""

from pathlib import Path

import pytest

from napos import demo
from napos.services.till import SavedTill, open_trial
from napos.ui.controller import Controller


def open_in(folder: Path) -> tuple[SavedTill, str | None]:
    return open_trial(folder, demo.PRODUCTS, demo.TAX, demo.METHODS)


def sell(controller: Controller, *keys: str) -> None:
    for key in keys:
        controller.tap(key)
    controller.go("pay")
    controller.quickCash(0)
    controller.acceptCash()


def test_sales_stock_prices_and_tax_survive_a_restart(tmp_path: Path) -> None:
    till, recovery = open_in(tmp_path)
    assert recovery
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
    assert recovery is None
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
