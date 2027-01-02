"""UI and layout regression tests for TouchScrollArea and high-contrast scrollbar thumbs."""

from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_BACKEND", "software")

from PySide6.QtCore import QRectF
from PySide6.QtGui import QColor, QGuiApplication
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest
from ui_helpers import ScreenHarness

from napos.devices import ReceiptPrinterSimulator
from napos.domain.refunds import CASH
from napos.domain.sale import Sale
from napos.domain.tax import TaxRate, TaxSettings
from napos.services.invoices import InvoiceService
from napos.ui.controller import Controller

SCROLLBAR_THUMB_HEX = "#6b7580"
CANVAS = QRectF(0, 0, 1024, 768)


def _walk(item: QQuickItem) -> list[QQuickItem]:
    out = [item]
    for child in item.childItems():
        out.extend(_walk(child))
    return out


def _find(root: QQuickItem, object_name: str) -> QQuickItem:
    matches = [item for item in _walk(root) if item.objectName() == object_name]
    assert len(matches) == 1, (object_name, len(matches))
    return matches[0]


def _scene_rect(item: QQuickItem) -> QRectF:
    return item.mapRectToScene(QRectF(0, 0, item.width(), item.height()))


def _color_hex(item: QQuickItem) -> str:
    color = item.property("color")
    assert isinstance(color, QColor), color
    return color.name().lower()


def _visible_buttons_in(container: QQuickItem, label: str) -> list[QQuickItem]:
    return [
        item
        for item in _walk(container)
        if item.isVisible() and item.metaObject().className().startswith("Btn_") and item.property("text") == label
    ]


def test_saved_screen_uses_high_contrast_thumb_and_external_footer_scroll_buttons() -> None:
    assert QGuiApplication.instance() or QGuiApplication([])
    shop = ScreenHarness(start_clerk="Alex")
    try:
        app = shop.app
        for index, key in enumerate(("bread", "pie", "sandwich", "coffee", "lemonade", "jam")):
            app.tap(key)
            app.editLineNote(index)
            shop.write(f"Pack item {index + 1} separately")
        app.editSaleNote()
        shop.write("Call customer when order is ready for pickup")
        app.sale.customer_name = "Harbour Bakery Wholesale"
        app.go("pay")
        tender = ((app.sale.due // 1000) + 2) * 1000
        app.quickCash(tender)
        app.acceptCash()
        assert app.view["screen"] == "saved"
        app._saved = {
            **app._saved,
            "canReprint": True,
            "printing": False,
            "printerAlert": "The receipt did not print. The sale is saved.",
            "drawerAlert": "Cash drawer did not open. Check the cable and open with the key.",
        }
        app._emit("Printer offline - reconnect and tap Reprint receipt.")
        QTest.qWait(50)

        root = shop.view.rootObject()
        assert root is not None
        flickable = _find(root, "savedFlickable")
        thumb = _find(root, "savedScrollThumb")
        assert thumb.isVisible()
        assert _color_hex(thumb) == SCROLLBAR_THUMB_HEX
        assert not _visible_buttons_in(root, "Up")
        assert not _visible_buttons_in(root, "Down")

        shop.tap("Sale down")
        assert float(flickable.property("contentY")) > 0
        shop.tap("Sale up")
        assert float(flickable.property("contentY")) == pytest.approx(0.0, abs=1.0)
    finally:
        shop.close()


def test_refund_summary_touch_scroll_area_shows_high_contrast_thumb_and_paging_buttons() -> None:
    assert QGuiApplication.instance() or QGuiApplication([])
    shop = ScreenHarness(start_clerk="Alex")
    try:
        app = shop.app
        app.tap("bread")
        app.tap("pie")
        app.go("pay")
        app.payMode("others")
        app.key("5")
        app.key("0")
        app.key("0")
        app.paying.stageCard("Debit")
        app.paying.startCard()
        app.cardResult("approved")
        app.quickCash(0)
        app.acceptCash()
        app.newSale()

        shop.admin("refund")
        app.refundOpen(1)
        app.refundAll(True)
        QTest.qWait(50)

        root = shop.view.rootObject()
        assert root is not None
        flickable = _find(root, "refundSummaryFlickable")
        thumb = _find(root, "refundSummaryScrollThumb")
        screen_item = flickable.parentItem().parentItem()
        assert screen_item is not None

        dense_refund = dict(app.view["refund"])
        dense_refund.update(
            {
                "saleNote": "Gift wrap requested and call customer on arrival",
                "gives": [
                    {"amount": "$5.00", "label": "back to Debit"},
                    {"amount": "$10.00", "label": "in cash from the drawer"},
                ],
                "choices": ["Card first", "Cash first"],
                "choice": 0,
                "cardPaid": True,
                "cashInstead": False,
                "cashInsteadText": "Card money as cash: no",
                "storeCreditEligible": True,
                "storeCredit": True,
                "storeCreditCode": "SC-4821",
                "storeCreditNote": "Reloads existing card (balance $12.00)",
                "forfeited": "$1.25",
                "problem": "Check card terminal before confirming.",
            }
        )
        screen_item.setProperty("r", dense_refund)
        QTest.qWait(60)

        assert thumb.isVisible()
        assert _color_hex(thumb) == SCROLLBAR_THUMB_HEX
        summary_pane = flickable.parentItem()
        assert summary_pane is not None

        up_btns = _visible_buttons_in(summary_pane, "Up")
        down_btns = _visible_buttons_in(summary_pane, "Down")
        assert len(up_btns) == 1 and len(down_btns) == 1
        up_btn, down_btn = up_btns[0], down_btns[0]
        assert _scene_rect(up_btn).height() >= 48
        assert _scene_rect(down_btn).height() >= 48
        assert _scene_rect(down_btn).bottom() <= 556
        assert not up_btn.isEnabled()
        assert down_btn.isEnabled()

        shop.tap("Down")
        assert float(flickable.property("contentY")) > 0
        assert up_btn.isEnabled()

        for _ in range(5):
            if down_btn.isEnabled():
                shop.tap("Down")
        assert not down_btn.isEnabled()

        for _ in range(5):
            if up_btn.isEnabled():
                shop.tap("Up")
        assert float(flickable.property("contentY")) == pytest.approx(0.0, abs=1.0)
        assert not up_btn.isEnabled()
    finally:
        shop.close()


def test_refund_done_pins_actions_and_scrolls_overflow_on_three_tender_refund() -> None:
    assert QGuiApplication.instance() or QGuiApplication([])
    printer = ReceiptPrinterSimulator()
    shop = ScreenHarness(Controller(printer=printer), start_clerk="Alex")
    try:
        app = shop.app
        app.till.set_tax(TaxSettings(enabled=True, rates=(TaxRate("std", "Sales tax", 1000),), default="std"))
        app.newSale()
        for key in ("jam", "jam", "jam", "pie", "bread", "coffee"):
            app.tap(key)
        app.go("pay")
        app.paying.payOther("")
        app.paying.voucherStep(1)
        app.paying.acceptOther()
        app.payMode("others")
        for digit in "5.00":
            app.key(digit)
        app.paying.stageCard("Debit")
        app.paying.startCard()
        app.cardResult("approved")
        app.quickCash(0)
        app.acceptCash()
        for _ in range(40):
            if not app.view["saved"].get("printing"):
                break
            QTest.qWait(25)
        app.newSale()

        shop.admin("refund")
        app.refundOpen(1)
        app.refundAll(True)
        app.refundRestock(0)
        app.refundReason("Damaged or spoiled")
        app.refundReview()
        app.refundConfirm()
        for _ in range(40):
            if app.view["refund"].get("mode") == "done" and not app.view["refund"].get("printing"):
                break
            QTest.qWait(25)
        QTest.qWait(60)

        done_view = app.view["refund"]
        assert done_view["mode"] == "done"
        assert done_view["storeCreditEligible"]
        assert len(done_view["gives"]) == 3
        assert done_view["doneLines"]
        assert any("(back into stock)" in line for line in done_view["doneLines"])
        assert done_view["doneMore"] == "and 1 more item"
        assert "Reason: Damaged or spoiled" in done_view["doneSummary"]
        assert "Tax returned:" in done_view["doneSummary"]

        root = shop.view.rootObject()
        assert root is not None
        flickable = _find(root, "refundDoneFlickable")
        thumb = _find(root, "refundDoneScrollThumb")
        footer = _find(root, "refundDoneFooter")
        summary_card = _find(root, "refundDoneSummaryCard")

        screen_item = flickable.parentItem().parentItem().parentItem()
        assert screen_item is not None
        assert screen_item.property("doneBrief") is False
        assert summary_card.isVisible()
        summary_texts = [
            str(item.property("text"))
            for item in _walk(summary_card)
            if item.isVisible() and item.metaObject().className().startswith(("QQuickText", "Label_"))
        ]
        assert any("(back into stock)" in text for text in summary_texts)
        assert any(text == "and 1 more item" for text in summary_texts)
        assert any("Reason: Damaged or spoiled" in text and "Tax returned:" in text for text in summary_texts)

        assert thumb.isVisible()
        assert _color_hex(thumb) == SCROLLBAR_THUMB_HEX
        assert float(flickable.property("contentHeight")) > float(flickable.property("height"))

        done_btn = shop.button("Done")
        reprint_btn = shop.button("Reprint refund receipt")
        footer_rect = _scene_rect(footer)
        done_rect = _scene_rect(done_btn)
        reprint_rect = _scene_rect(reprint_btn)
        assert CANVAS.contains(footer_rect)
        assert CANVAS.contains(done_rect)
        assert CANVAS.contains(reprint_rect)
        assert done_rect.bottom() <= 768
        assert reprint_rect.bottom() <= 768
        assert _scene_rect(flickable).bottom() <= footer_rect.top()

        shop.tap("Down")
        assert float(flickable.property("contentY")) > 0
        assert _scene_rect(done_btn) == done_rect
        assert _scene_rect(reprint_btn) == reprint_rect

        shop.tap("Done")
        assert app.view["refund"]["mode"] == "list"
    finally:
        shop.close()


def test_close_done_places_local_touch_scroll_controls_inside_right_card() -> None:
    assert QGuiApplication.instance() or QGuiApplication([])
    shop = ScreenHarness(start_clerk="Alex")
    try:
        app = shop.app
        shop.admin("close")
        shop.tap("Count bills & coins")
        for idx, row in enumerate(app.view["close"]["denominations"], start=1):
            app.stepDenomination(row["cents"], idx)
        app.saveCount()
        app.finishDay()
        if app.view["close"]["confirming"]:
            app.confirmClose()
        assert app.view["screen"] == "close_done"
        QTest.qWait(50)

        root = shop.view.rootObject()
        assert root is not None
        summary = _find(root, "closeDoneDenominationSummary")
        scroll = _find(root, "closeDoneDenominationScroll")
        thumb = _find(root, "closeDoneDenominationThumb")

        summary.setProperty("text", "Cash breakdown " * 100)
        QTest.qWait(50)

        assert thumb.isVisible()
        assert _color_hex(thumb) == SCROLLBAR_THUMB_HEX

        up_btn = shop.button("Cash up")
        down_btn = shop.button("Cash down")
        up_rect = _scene_rect(up_btn)
        down_rect = _scene_rect(down_btn)
        # Local buttons live inside the right-hand card (x: 536..936, y: 238..670), never detached at y: 688.
        assert up_rect.left() >= 530 and up_rect.bottom() <= 670
        assert down_rect.left() >= 530 and down_rect.bottom() <= 670
        assert up_rect.height() >= 48 and down_rect.height() >= 48
        assert not up_btn.isEnabled()
        assert down_btn.isEnabled()

        shop.tap("Cash down")
        assert float(scroll.property("contentY")) > 0
        assert up_btn.isEnabled()

        shop.tap("Cash up")
        assert float(scroll.property("contentY")) == pytest.approx(0.0, abs=1.0)
    finally:
        shop.close()


def test_invoice_custom_pay_shows_touch_scroll_controls_above_keypad() -> None:
    assert QGuiApplication.instance() or QGuiApplication([])
    shop = ScreenHarness(start_clerk="Alex")
    try:
        till = shop.app.till
        sale = Sale(cash_step=till.shop_profile.cash_step)
        sale.add(till.products["bread"])
        sale.add(till.products["pie"])
        sale.pay_invoice(
            sale.due,
            "Harbourside Organic Bakery and Wholesale Provisioners Co-op Ltd.",
            "Deliver before 07:00 to the rear loading dock and call the receiving desk on arrival.",
            "2026-01-05",
        )
        number = till.complete("inv-scroll-test", "Alex", sale)
        till.refund("r1", number, "Alex", "Damaged", till.quotes(number, [0, 1000], False)[0], frozenset(), False)
        service = InvoiceService(till, cash_step=1)
        assert service.mark_paid("p1", service.book.invoice(number), CASH, "", "Alex", "1234", 0.0, amount=300)[0]

        shop.admin("invoices")
        shop.app.invoiceLook(number)
        shop.app.invoicePay()
        shop.app.invoiceAmountPreset("custom")
        QTest.qWait(60)

        root = shop.view.rootObject()
        assert root is not None
        flickable = _find(root, "invoiceDetailFlickable")
        thumb = _find(root, "invoiceDetailScrollThumb")
        screen_item = flickable.parentItem().parentItem()
        assert screen_item is not None
        long_one = dict(shop.app.view["invoices"]["one"])
        long_one["rows"] = [
            *list(long_one.get("rows", [])),
            {"label": "Purchase order", "text": "PO-2026-04412-NORTH-HARBOUR-BAKERY"},
            {"label": "Delivery window", "text": "06:30 to 07:30 via rear service lane"},
            {"label": "Contact", "text": "Receiving desk extension 204 or mobile on file"},
        ]
        long_one["stands"] = (
            "Original invoice was partially refunded and adjusted for returned goods. "
            "Remaining balance stays open until settled in full across one or more part payments."
        )
        screen_item.setProperty("one", long_one)
        QTest.qWait(60)

        assert thumb.isVisible()
        assert _color_hex(thumb) == SCROLLBAR_THUMB_HEX

        up_btn = shop.button("Up")
        down_btn = shop.button("Down")
        up_rect = _scene_rect(up_btn)
        down_rect = _scene_rect(down_btn)
        assert up_rect.height() >= 48 and down_rect.height() >= 48
        assert not up_btn.isEnabled()
        assert down_btn.isEnabled()

        # Verify local touch paging buttons stay strictly above the Keypad digit keys.
        key_1_rect = _scene_rect(shop.button("1"))
        assert down_rect.bottom() < key_1_rect.top()
        assert up_rect.bottom() < key_1_rect.top()

        shop.tap("Down")
        assert float(flickable.property("contentY")) > 0
        assert up_btn.isEnabled()

        for _ in range(5):
            if down_btn.isEnabled():
                shop.tap("Down")
        assert not down_btn.isEnabled()

        for _ in range(5):
            if up_btn.isEnabled():
                shop.tap("Up")
        assert float(flickable.property("contentY")) == pytest.approx(0.0, abs=1.0)
    finally:
        shop.close()


def test_admin_bulk_confirm_shows_touch_scroll_controls_above_cancel_and_apply() -> None:
    assert QGuiApplication.instance() or QGuiApplication([])
    shop = ScreenHarness(start_clerk="Alex")
    try:
        shop.admin("admin")
        shop.tap("Select")
        shop.tap("Select visible")
        shop.tap("Hide from sale")
        shop.tap("Percent %")
        shop.tap("+5%")
        shop.tap(shop.app.view["admin"]["bulkReviewText"])
        QTest.qWait(60)

        root = shop.view.rootObject()
        assert root is not None
        flickable = _find(root, "bulkConfirmationFlickable")
        thumb = _find(root, "bulkConfirmationScrollThumb")
        cancel_btn = _find(root, "bulkCancelConfirmBtn")
        apply_btn = _find(root, "bulkApplyBtn")

        # Force overflowing bulkDetails text to exercise TouchScrollArea overflow behavior.
        confirm_panel = _find(root, "bulkConfirmPanel")
        details_labels = [
            item
            for item in _walk(flickable)
            if item.metaObject().className().startswith(("QQuickText", "Label_")) and item.property("text")
        ]
        assert details_labels
        details_labels[0].setProperty(
            "text", "\n".join(f"Change line {i}: +5% and hide from sale" for i in range(1, 25))
        )
        QTest.qWait(60)

        assert thumb.isVisible()
        assert _color_hex(thumb) == SCROLLBAR_THUMB_HEX

        up_btns = _visible_buttons_in(confirm_panel, "Up")
        down_btns = _visible_buttons_in(confirm_panel, "Down")
        assert len(up_btns) == 1 and len(down_btns) == 1
        up_btn, down_btn = up_btns[0], down_btns[0]
        assert _scene_rect(up_btn).height() >= 48
        assert _scene_rect(down_btn).height() >= 48
        assert _scene_rect(down_btn).bottom() < _scene_rect(cancel_btn).top()
        assert _scene_rect(down_btn).bottom() < _scene_rect(apply_btn).top()
        assert not up_btn.isEnabled()
        assert down_btn.isEnabled()

        shop.tap("Down")
        assert float(flickable.property("contentY")) > 0
        assert up_btn.isEnabled()

        for _ in range(8):
            if down_btn.isEnabled():
                shop.tap("Down")
        assert not down_btn.isEnabled()

        for _ in range(8):
            if up_btn.isEnabled():
                shop.tap("Up")
        assert float(flickable.property("contentY")) == pytest.approx(0.0, abs=1.0)
    finally:
        shop.close()
