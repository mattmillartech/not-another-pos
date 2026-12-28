"""Admin opens a home screen with one tile for each section."""

from collections.abc import Iterator
from typing import cast

import pytest
from PySide6.QtGui import QGuiApplication
from ui_helpers import ScreenHarness

from napos.ui.controller import Controller, demo_till

SECTIONS = {
    "Products": "admin",
    "Sales & refunds": "refund",
    "Invoices": "invoices",
    "Payouts": "payouts",
    "Reports & close day": "reports",
    "Settings": "settings",
}


@pytest.fixture
def shop(app: QGuiApplication, qt_messages: list[str]) -> Iterator[ScreenHarness]:
    shop = ScreenHarness(Controller(demo_till()), messages=qt_messages)
    yield shop
    shop.close()


@pytest.mark.parametrize(("tile", "screen"), SECTIONS.items())
def test_each_tile_opens_its_section(shop: ScreenHarness, tile: str, screen: str) -> None:
    app = shop.app
    app.start("Alex")
    shop.tap("Admin")
    shop.enter()
    assert app.view["screen"] == "admin_home"
    shop.read("Nothing unpaid")
    shop.tap(tile)
    assert app.view["screen"] == screen
    assert not app.view["lock"]  # one passcode covers the whole visit


def test_leaving_the_home_locks_admin(shop: ScreenHarness) -> None:
    app = shop.app
    app.start("Alex")
    shop.tap("Admin")
    shop.enter()
    shop.tap("Back to sales")
    assert app.view["screen"] == "sell"
    app.go("admin_home")
    assert cast(dict[str, object], app.view["lock"])
