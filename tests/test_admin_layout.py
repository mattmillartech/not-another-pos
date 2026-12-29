"""The Products cards, the totals at the close, and the foot of a report."""

from __future__ import annotations

import base64
from collections.abc import Iterator
from dataclasses import replace

import pytest
from PySide6.QtCore import QRectF
from PySide6.QtGui import QGuiApplication
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest
from ui_helpers import ScreenHarness

from napos.domain.sale import Sale

# One transparent pixel: all that matters here is that the product has a picture.
PIXEL = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)


@pytest.fixture
def shop(qt_app: QGuiApplication, qt_messages: list[str]) -> Iterator[ScreenHarness]:
    assert qt_app
    harness = ScreenHarness(messages=qt_messages, start_clerk="Alex")
    yield harness
    harness.close()
    assert not [message for message in qt_messages if ".qml" in message]


def item(shop: ScreenHarness, name: str) -> QQuickItem:
    QTest.qWait(50)
    root = shop.view.rootObject()
    assert root is not None

    def look(node: QQuickItem) -> QQuickItem | None:
        if node.objectName() == name and node.isVisible():
            return node
        return next((found for child in node.childItems() if (found := look(child))), None)

    found = look(root)
    assert found is not None, name
    return found


def box(node: QQuickItem) -> QRectF:
    return node.mapRectToScene(node.boundingRect())


def pictured(shop: ScreenHarness) -> None:
    app = shop.app
    app.till.put_product(replace(app.products["honey"], picture=PIXEL))
    shop.admin("admin")
    app.pick("honey")


@pytest.mark.parametrize("away", ["price", "rename"])
def test_a_question_about_the_picture_does_not_wait_behind_another_job(shop: ScreenHarness, away: str) -> None:
    pictured(shop)
    shop.tap("Remove picture")
    shop.read("Keep picture")
    if away == "price":
        shop.app.editPrice()
        QTest.qWait(30)
        shop.app.pick("honey")
    else:
        shop.app.renameProduct()
        QTest.qWait(30)
        shop.app.nameCancel()
    # Still asking would put "Remove the picture" where "Receive stock" is.
    shop.read("Remove picture")
    shop.read("Receive stock")
    assert shop.app.products["honey"].picture


def test_keeping_the_picture_stands_where_removing_it_was(shop: ScreenHarness) -> None:
    pictured(shop)
    remove = box(shop.button("Remove picture"))
    shop.tap("Remove picture")
    assert box(shop.button("Keep picture")) == remove


def test_the_product_is_in_two_cards_and_the_list_has_its_own_actions(shop: ScreenHarness) -> None:
    app = shop.app
    honey = app.products["honey"]
    app.till.put_product(replace(honey, picture=PIXEL, weighed=True, unit="kg", stock=12000, tare=150))
    shop.admin("admin")
    app.pick("honey")
    shop.read("Price and selling")
    shop.read("Catalogue and stock")
    price, stock = box(item(shop, "priceCard")), box(item(shop, "stockCard"))
    assert price.bottom() < stock.top() and stock.bottom() <= 768
    actions = box(item(shop, "adminCatalogueActions"))
    assert actions.right() <= 508 and box(item(shop, "adminProductList")).bottom() < actions.top()
    assert actions.bottom() <= box(item(shop, "adminPager")).top() - 8
    assert shop.button("New product").height() >= 64
    assert len(app.view["admin"]["list"]) == 7  # as many to a page as before
    shop.clear()


def test_the_close_totals_stand_under_their_figures_and_a_saved_count_stays_up(shop: ScreenHarness) -> None:
    shop.admin("close")
    shop.press("12")
    shop.app.saveCount()
    amounts = [item(shop, f"close{name}Amount") for name in ("Expected", "Counted", "Difference")]
    assert len({round(box(amount).right()) for amount in amounts}) == 1
    assert item(shop, "closeKeypadReadout").property("text") == "$12.00"
    shop.read("Saved count. Type to count again.")
    shop.press("3")
    assert item(shop, "closeKeypadReadout").property("text") == "$3"
    shop.clear()


def test_an_overtaken_count_is_not_shown_as_the_saved_one(shop: ScreenHarness) -> None:
    app = shop.app
    shop.admin("close")
    shop.press("12")
    app.saveCount()
    # Unsaved edits in the inactive Count bills & coins tab do not hide the saved lump-sum count.
    app.setCloseMode("denominations")
    app.stepDenomination(500, 1)
    app.setCloseMode("lump_sum")
    assert item(shop, "closeKeypadReadout").property("text") == "$12.00"
    shop.read("Saved count. Type to count again.")
    assert app.view["close"]["canFinish"] is True

    # A drawer change (sale) still overtakes the saved count and resets the readout to $0.
    app.go("sell")
    app.tap("coffee")
    app.go("pay")
    app.quickCash(0)
    app.acceptCash()
    app.newSale()
    shop.admin("close")
    assert item(shop, "closeKeypadReadout").property("text") == "$0"
    shop.read("Type the counted cash")


def test_the_report_sums_are_framed_clear_of_the_paging_buttons(shop: ScreenHarness) -> None:
    shop.app.tap("coffee")
    shop.app.go("pay")
    shop.app.quickCash(0)
    shop.app.acceptCash()
    shop.app.newSale()
    shop.admin("reports")
    shop.app.reportShow()
    frame = box(item(shop, "reportSummaryFrame"))
    assert frame.bottom() <= 696 - 8  # the buttons start at 696, and controls stand 8 apart
    shop.clear()


def test_gift_card_header_and_adjustment_readouts_stay_within_bounds(shop: ScreenHarness) -> None:
    sale = Sale()
    sale.add_gift_card(30000, "GC-8492-1044-VERYLONG-CODE-999")
    sale.pay_cash(30000)
    shop.app.till.store.save_sale("sale-gc-layout-1", "Alexander Bartholomew Vance", sale)

    shop.admin("gift_cards")

    code_item = item(shop, "giftCardCodeLabel")
    meta_item = item(shop, "giftCardMetaLabel")
    initial_item = item(shop, "giftCardInitialLabel")
    balance_item = item(shop, "giftCardBalanceLabel")
    adjust_btn_item = item(shop, "giftCardAdjustBtn")

    code = box(code_item)
    assert not code_item.property("truncated")
    assert code_item.property("contentWidth") <= code_item.width() + 0.5
    meta = box(meta_item)
    initial = box(initial_item)
    balance = box(balance_item)
    adjust_btn = box(adjust_btn_item)

    assert code.right() <= balance.left() - 12 + 0.5
    assert meta.right() <= min(adjust_btn.left(), balance.left()) - 12 + 0.5
    assert initial.right() <= adjust_btn.left() - 12 + 0.5
    assert not code.intersects(balance)
    assert not meta.intersects(adjust_btn)
    assert not initial.intersects(adjust_btn)
    initial_closed_width = initial_item.width()
    shop.clear()

    # Open the adjustment form and enter a large multi-digit amount
    shop.app.giftCardStartAdjust()
    shop.app.giftCardAdjustSign(1)
    shop.press("999999.99")

    meta_open = box(item(shop, "giftCardMetaLabel"))
    initial_open_item = item(shop, "giftCardInitialLabel")
    balance_open = box(item(shop, "giftCardBalanceLabel"))
    assert meta_open.right() <= balance_open.left() - 12 + 0.5
    assert initial_open_item.width() > initial_closed_width
    assert initial_open_item.width() == pytest.approx(540.0)

    card = box(item(shop, "giftCardAdjustCard"))
    amount_item = item(shop, "giftCardAdjustAmount")
    after_item = item(shop, "giftCardAdjustAfter")
    assert bool(item(shop, "giftCardAdjustCard").property("clip")) is True
    assert box(amount_item).right() <= card.right()
    assert box(after_item).right() <= card.right()
    assert float(amount_item.property("contentWidth")) <= amount_item.width() + 1.0
    assert float(after_item.property("contentWidth")) <= after_item.width() + 1.0
    assert card.right() <= 444 + 244 - 12  # 12px clear of Keypad at x: 244 inside the right pane
    shop.clear()


def test_gift_card_empty_state_appears_when_unselected(shop: ScreenHarness) -> None:
    shop.admin("gift_cards")
    empty_state = box(item(shop, "giftCardEmptyState"))
    assert empty_state == QRectF(444, 64, 572, 696)
    shop.read("No gift cards or store credit yet")
    shop.clear()


def test_admin_bulk_edit_panel_and_actions_stay_within_bounds(shop: ScreenHarness) -> None:
    shop.admin("admin")
    shop.tap("Select")

    bulk_actions = box(item(shop, "adminBulkActions"))
    assert bulk_actions.right() <= 508
    assert box(item(shop, "adminProductList")).bottom() < bulk_actions.top()
    assert bulk_actions.bottom() <= box(item(shop, "adminPager")).top() - 8
    assert shop.button("Select visible").height() >= 64

    panel = box(item(shop, "bulkEditPanel"))
    assert panel.left() >= 532 and panel.right() <= 1024
    assert panel.top() >= 64 and panel.bottom() <= 768

    header = box(item(shop, "bulkHeaderCard"))
    catalogue = box(item(shop, "bulkCatalogueCard"))
    price = box(item(shop, "bulkPriceCard"))
    summary = box(item(shop, "bulkSummaryCard"))
    review = box(item(shop, "bulkReviewBtn"))

    assert header.bottom() < catalogue.top()
    assert catalogue.bottom() < price.top()
    assert price.bottom() < summary.top()
    assert summary.bottom() < review.top()
    assert review.bottom() <= 768
    assert review.height() >= 64

    shop.tap("Select visible")
    shop.tap("Hide from sale")
    shop.tap("Percent %")
    shop.tap("+5%")
    shop.tap(shop.app.view["admin"]["bulkReviewText"])

    confirm = box(item(shop, "bulkConfirmPanel"))
    assert header.bottom() < confirm.top()
    assert box(item(shop, "bulkApplyBtn")).bottom() < review.top()
    assert "5%" in shop.app.view["admin"]["bulkDetails"]
    assert confirm.bottom() <= 768
    assert box(item(shop, "bulkApplyBtn")).height() >= 64
    shop.clear()
