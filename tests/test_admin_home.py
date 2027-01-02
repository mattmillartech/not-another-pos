"""Admin opens a home screen with one tile for each section."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest
from PySide6.QtCore import QPoint, QRectF, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest
from trial import open_past_setup
from ui_helpers import ScreenHarness, admin, header_buttons, shield_up, wait_out_shield

from napos.devices.hardware import Hardware
from napos.ui.controller import Controller, demo_till

SECTIONS = {
    "Products": "admin",
    "Sales & refunds": "refund",
    "Invoices": "invoices",
    "Payouts": "payouts",
    "Reports & close day": "reports",
    "Settings": "settings",
    "Customers": "customers",
    "Shop & branding": "shop",
}


@pytest.fixture
def shop(app: QGuiApplication, qt_messages: list[str]) -> Iterator[ScreenHarness]:
    shop = ScreenHarness(Controller(demo_till()), messages=qt_messages)
    yield shop
    shop.close()


class DemoHardware(Hardware):
    def printers(self) -> list[str]:
        return ["Counter printer"]

    def ports(self) -> list[str]:
        return ["COM3"]


@pytest.fixture
def trial_shop(app: QGuiApplication, qt_messages: list[str], tmp_path: Path) -> Iterator[ScreenHarness]:
    """A trial till with hardware, which has the devices, backups and agent screens too."""
    till, _ = open_past_setup(tmp_path / "till")
    shop = ScreenHarness(Controller(till, hardware=DemoHardware()), messages=qt_messages)
    yield shop
    shop.close()
    shop.app.close()
    till.close()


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
    shop.tap("Exit admin")
    assert app.view["screen"] == "sell"
    app.go("admin_home")
    assert cast(dict[str, object], app.view["lock"])


def open_admin(shop: ScreenHarness, screen: str = "admin_home") -> None:
    shop.app.start("Alex")
    admin(shop.app, screen)
    wait_out_shield(shop.view)


def click(shop: ScreenHarness, x: int, y: int) -> None:
    """One click with no waiting, as the second of a double tap comes."""
    QTest.mouseClick(shop.view, Qt.MouseButton.LeftButton, pos=QPoint(x, y))


BACK = QRectF(8, 4, 176, 48)
EXIT = QRectF(864, 4, 152, 48)
HEADERS = {
    "admin": "Admin",
    "refund": "Admin",
    "invoices": "Admin",
    "payouts": "Admin",
    "reports": "Admin",
    "settings": "Admin",
    "customers": "Admin",
    "close": "Reports",
    "tax": "Settings",
    "staff": "Settings",
    "shop": "Admin",
    "branding": "Shop & branding",
    "methods": "Settings",
    "import": "Products",
}


@pytest.mark.parametrize(("screen", "back"), HEADERS.items())
def test_a_section_header_has_only_back_and_exit(shop: ScreenHarness, screen: str, back: str) -> None:
    open_admin(shop, screen)
    buttons = header_buttons(shop.view)
    assert {text: rect for text, (rect, _) in buttons.items()} == {f"\u2039 {back}": BACK, "Exit admin": EXIT}
    shop.clear()


@pytest.mark.parametrize(("screen", "back"), [("devices", "Settings"), ("backups", "Settings"), ("agent", "Admin")])
def test_a_trial_header_has_only_back_and_exit(trial_shop: ScreenHarness, screen: str, back: str) -> None:
    open_admin(trial_shop, screen)
    assert trial_shop.app.view["screen"] == screen
    buttons = header_buttons(trial_shop.view)
    assert {text: rect for text, (rect, _) in buttons.items()} == {f"\u2039 {back}": BACK, "Exit admin": EXIT}


def test_a_double_tap_on_the_agent_tile_does_nothing_more(trial_shop: ScreenHarness) -> None:
    open_admin(trial_shop)
    click(trial_shop, 817, 462)
    assert trial_shop.app.view["screen"] == "agent"
    before = trial_shop.app.view
    click(trial_shop, 817, 462)
    QTest.qWait(30)
    assert trial_shop.app.view == before


def test_back_leaves_a_group_and_then_the_picker(shop: ScreenHarness) -> None:
    app: Any = shop.app
    open_admin(shop, "admin")
    app.manageGroups()
    app.choose("Snacks")
    assert app.view["admin"]["groupEdit"]["open"]
    for label, group_open, picker_open in (("Groups", False, True), ("Products", False, False)):
        assert set(header_buttons(shop.view)) == {f"\u2039 {label}", "Exit admin"}
        wait_out_shield(shop.view)
        click(shop, 96, 28)
        QTest.qWait(30)
        assert (app.view["admin"]["groupEdit"]["open"], app.view["admin"]["picker"]["open"]) == (
            group_open,
            picker_open,
        )
    assert app.view["screen"] == "admin"


@pytest.mark.parametrize("leave", ["back", "exit", "idle"])
def test_leaving_drops_a_tax_rate_that_was_never_saved(shop: ScreenHarness, leave: str) -> None:
    app: Any = shop.app
    open_admin(shop, "tax")
    app.toggleTax()
    before = app.tax.rates
    app.addRate()
    assert len(app.tax.rates) == len(before) + 1
    if leave == "idle":
        app.idle()
    else:
        app.go("settings" if leave == "back" else "sell")
    assert app.tax.rates == before


def test_the_admin_home_has_only_exit(shop: ScreenHarness) -> None:
    open_admin(shop)
    assert {text: rect for text, (rect, _) in header_buttons(shop.view).items()} == {"Exit admin": EXIT}


# Each tile's place in the grid. Under each lies something live on the screen it opens.
TILES = {screen: (172 + 340 * (i % 3), 152 + 172 * (i // 3)) for i, screen in enumerate(SECTIONS.values())}


@pytest.mark.parametrize(("screen", "at"), TILES.items())
def test_a_double_tap_on_a_tile_does_nothing_more(shop: ScreenHarness, screen: str, at: tuple[int, int]) -> None:
    open_admin(shop)
    click(shop, *at)
    assert shop.app.view["screen"] == screen
    before = shop.app.view
    click(shop, *at)
    QTest.qWait(30)
    assert shop.app.view == before


def test_the_shield_lifts_so_the_next_tap_works(shop: ScreenHarness) -> None:
    open_admin(shop)
    at = (852, 300)  # the Settings tile, which lies over "Add a code"
    click(shop, *at)
    click(shop, *at)
    assert shop.app.view["screen"] == "settings" and not shop.app.view["newCode"]
    wait_out_shield(shop.view)
    click(shop, *at)
    assert shop.app.view["newCode"]


@pytest.mark.parametrize(
    ("screen", "up"), [("tax", "settings"), ("close", "reports"), ("import", "admin"), ("admin", "admin_home")]
)
def test_a_double_tap_on_back_goes_up_one_level(shop: ScreenHarness, screen: str, up: str) -> None:
    open_admin(shop, screen)
    click(shop, 96, 28)
    click(shop, 96, 28)
    QTest.qWait(30)
    assert shop.app.view["screen"] == up


def test_a_double_tap_on_back_within_a_screen_stops_there(shop: ScreenHarness) -> None:
    app = shop.app
    app.start("Alex")
    app.tap("coffee")
    app.go("pay")
    app.quickCash(0)
    app.acceptCash()
    receipt = app.view["saved"]["receipt"]
    app.newSale()
    shop.admin("refund")
    app.refundOpen(receipt)
    app.refundAll(True)
    app.refundReason("Changed their mind")
    app.refundReview()
    wait_out_shield(shop.view)
    click(shop, 96, 28)
    click(shop, 96, 28)
    assert app.view["refund"]["mode"] == "sale"


def test_a_double_tap_on_exit_does_not_reopen_admin(shop: ScreenHarness) -> None:
    open_admin(shop)
    click(shop, 940, 28)
    click(shop, 940, 28)
    QTest.qWait(30)
    assert shop.app.view["screen"] == "sell" and not shop.app.view["lock"]


def test_a_double_touch_is_swallowed_too(shop: ScreenHarness) -> None:
    open_admin(shop, "tax")
    screen = QTest.createTouchDevice()
    for _ in range(2):
        QTest.touchEvent(shop.view, screen).press(0, QPoint(96, 28), shop.view).commit()
        QTest.touchEvent(shop.view, screen).release(0, QPoint(96, 28), shop.view).commit()
        QTest.qWait(30)
    assert shop.app.view["screen"] == "settings"


def test_selling_screens_are_not_held_up(shop: ScreenHarness) -> None:
    app = shop.app
    app.start("Alex")
    app.tap("coffee")
    app.go("pay")
    assert not shield_up(shop.view)


@pytest.mark.parametrize("screen", ["import", "admin", "reports", "payouts"])
def test_back_and_exit_are_off_while_a_file_is_read_or_written(
    shop: ScreenHarness, screen: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app: Any = shop.app
    app.set_import_folder(tmp_path)
    open_admin(shop, screen)
    if screen == "admin":
        app.exportCatalog()
        monkeypatch.setattr(type(app), "_admin_export_busy", property(lambda self: True))
    elif screen == "reports":
        app.reportShow()
        app.reportExport()
    elif screen == "payouts":
        app.payoutTab("history")
        app.payoutExport()
    QTest.qWait(200)

    def busy() -> None:
        if screen == "import":
            app._importer.busy = True
        elif screen == "admin":
            app._admin_export_picker.busy = True
        elif screen == "reports":
            app._saving_to.busy = True
        else:
            app._payout_saving_to.busy = True
        app.changed.emit()

    busy()
    buttons = header_buttons(shop.view)
    assert len(buttons) == 2 and not any(enabled for _, enabled in buttons.values()), buttons


def test_admin_home_message_does_not_overlap_any_tile_with_agent(
    app: QGuiApplication, qt_messages: list[str], tmp_path: Path
) -> None:
    """With hasAgent=True (11 tiles), the status Message never intersects any tile at 1024x768."""
    from PySide6.QtQuick import QQuickItem

    from napos.devices.scanner import BarcodeScannerSimulator
    from napos.domain.receipt import SAMPLE_RECEIPT_BARCODE

    scanner = BarcodeScannerSimulator()
    till, _ = open_past_setup(tmp_path / "till_msg")
    ctrl = Controller(till, hardware=DemoHardware(), scanner=scanner)
    shop = ScreenHarness(ctrl, messages=qt_messages)
    try:
        open_admin(shop)
        assert ctrl.view["hasAgent"] is True
        scanner.scan(SAMPLE_RECEIPT_BARCODE)
        QTest.qWait(50)
        assert "sample test receipt" in ctrl.status["message"]

        root = shop.view.rootObject()
        assert root is not None
        message = root.findChild(QQuickItem, "adminHomeMessage")
        assert message is not None
        assert message.isVisible()
        msg_rect = message.mapRectToScene(QRectF(0, 0, message.width(), message.height()))
        assert msg_rect.height() > 0
        assert msg_rect.left() >= 0 and msg_rect.right() <= 1024
        assert msg_rect.top() >= 0 and msg_rect.bottom() <= 768

        tiles: list[QQuickItem] = []

        def walk(item: QQuickItem) -> None:
            if item.objectName().startswith("adminTile_") and item.isVisible():
                tiles.append(item)
            for child in item.childItems():
                walk(child)

        walk(root)
        assert len(tiles) == 11
        for tile in tiles:
            tile_rect = tile.mapRectToScene(QRectF(0, 0, tile.width(), tile.height()))
            assert tile_rect.left() >= 0 and tile_rect.right() <= 1024
            assert tile_rect.top() >= 0 and tile_rect.bottom() <= 768
            assert not msg_rect.intersects(tile_rect), (
                f"adminHomeMessage {msg_rect} overlaps {tile.objectName()} {tile_rect}"
            )
        shop.clear()
    finally:
        shop.close()
        ctrl.close()
        till.close()
