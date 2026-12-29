"""Runtime QML tests for ReceiptPreviewModal chrome/scroll, BusyOverlay wrapping/indicator, and ShopScreen scroll."""

from __future__ import annotations

from PySide6.QtCore import QRectF
from PySide6.QtGui import QColor, QGuiApplication
from PySide6.QtQml import QQmlExpression, qmlContext
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest
from ui_helpers import ScreenHarness

from napos.domain.sale import Product
from napos.domain.shop import ShopProfile


def _walk(item: QQuickItem) -> list[QQuickItem]:
    items = [item]
    for child in item.childItems():
        items.extend(_walk(child))
    return items


def _find_by_object_name(root: QQuickItem, name: str) -> QQuickItem | None:
    for item in _walk(root):
        if item.objectName() == name:
            return item
    return None


def _type_name(harness: ScreenHarness, text: str) -> None:
    app = harness.app
    while app.view["naming"]["text"]:
        app.nameBack()
    for ch in text:
        if ch.isupper():
            app.nameShift()
            app.nameKey(ch.lower())
        else:
            app.nameKey(ch)
    app.nameOk()
    QTest.qWait(50)


def test_receipt_preview_modal_uses_modal_overlay_chrome_and_scrollbar(
    qt_app: QGuiApplication, qt_messages: list[str]
) -> None:
    assert qt_app
    harness = ScreenHarness(messages=qt_messages, start_clerk="Alex")
    try:
        app = harness.app
        # Build a tall sale with many distinct line items so receipt exceeds modal viewport height.
        app.till.set_shop_profile(
            ShopProfile(
                name="Corner Bakery & Cafe",
                receipt_header="142 High Street, Melbourne\nABN 12 345 678 901",
                receipt_footer="Thank you for visiting! Bring your cup back for 50c off.",
                cash_step=5,
            )
        )
        # Add distinct products so the saved receipt exceeds the modal viewport height.
        for idx in range(20):
            key = f"tall_item_{idx}"
            app.till.put_product(Product(key, f"Artisan Loaf #{idx + 1}", 450 + idx * 10, "Bakery"))
            app.sale.products = app.till.products
            app.tap(key)
        app.go("pay")
        app.quickCash(0)
        app.acceptCash()
        sale_id = int(app.view["saved"]["receipt"])
        app.newSale()

        harness.admin("refund")
        app.refundOpen(sale_id)
        harness.tap("Receipt")
        QTest.qWait(50)

        root = harness.view.rootObject()
        assert root is not None

        # Verify ModalOverlay root chrome: dialogWidth=520, dialogHeight=660, Theme.scrimModal, borderless Theme.surface.
        modals = [item for item in _walk(root) if item.metaObject().className().startswith("ReceiptPreviewModal_")]
        assert len(modals) == 1
        modal = modals[0]
        assert modal.metaObject().superClass().className().startswith("ModalOverlay_")
        assert modal.property("dialogWidth") == 520
        assert modal.property("dialogHeight") == 660
        assert QColor(modal.property("color")) == QColor("#99000000")

        # Card inside ModalOverlay is 520x660 with Theme.surface (#ffffff) and no Theme.selected 2px border.
        cards = [
            child
            for child in modal.childItems()
            if child.metaObject().className() == "QQuickRectangle" and child.width() == 520 and child.height() == 660
        ]
        assert len(cards) == 1
        card = cards[0]
        assert QColor(card.property("color")) == QColor("#ffffff")
        border_color, _ = QQmlExpression(qmlContext(card), card, "border.color").evaluate()
        assert QColor(border_color) != QColor("#1f3b57")

        # Verify Flickable and visible ScrollBar when contentHeight > height.
        flick = _find_by_object_name(modal, "receiptPreviewFlickable")
        scrollbar = _find_by_object_name(modal, "receiptPreviewScrollBar")
        assert flick is not None
        assert scrollbar is not None
        assert flick.property("contentHeight") > flick.height()
        assert scrollbar.isVisible()

        # Verify scrolling works within bounds.
        max_y = flick.property("contentHeight") - flick.height()
        flick.setProperty("contentY", max_y)
        QTest.qWait(20)
        assert abs(flick.property("contentY") - max_y) < 1.0
    finally:
        harness.close()
    assert not [m for m in qt_messages if ".qml" in m], qt_messages


def test_busy_overlay_wraps_long_filename_and_runs_indicator_only_when_visible(
    qt_app: QGuiApplication, qt_messages: list[str]
) -> None:
    assert qt_app
    harness = ScreenHarness(messages=qt_messages, start_clerk="Alex")
    try:
        app = harness.app
        harness.admin("import")
        QTest.qWait(50)

        root = harness.view.rootObject()
        assert root is not None
        overlays = [item for item in _walk(root) if item.metaObject().className().startswith("BusyOverlay_")]
        assert len(overlays) == 1
        overlay = overlays[0]
        card = _find_by_object_name(overlay, "busyOverlayCard")
        label = _find_by_object_name(overlay, "busyOverlayLabel")
        indicator = _find_by_object_name(overlay, "busyOverlayIndicator")
        assert card is not None and label is not None and indicator is not None

        # When hidden, BusyIndicator must not be running.
        assert not overlay.isVisible()
        assert indicator.property("running") is False

        # Show BusyOverlay with a 60-character filename via ImportScreen's importer state.
        long_filename = "a" * 56 + ".csv"
        assert len(long_filename) == 60
        app._importer.busy = True
        app._importer.busy_text = f"Reading {long_filename}..."
        app.changed.emit()
        QTest.qWait(50)

        assert overlay.isVisible()
        assert indicator.property("running") is True
        assert card.width() == 420
        assert card.height() >= 120

        # Text must wrap cleanly within card horizontal bounds with zero overflow.
        card_rect = card.mapRectToScene(QRectF(0, 0, card.width(), card.height()))
        label_rect = label.mapRectToScene(QRectF(0, 0, label.width(), label.height()))
        assert label_rect.left() >= card_rect.left() + 20
        assert label_rect.right() <= card_rect.right() - 20
        assert label.property("contentWidth") <= label.width() + 1
        assert label.property("lineCount") >= 2
        assert label_rect.bottom() <= card_rect.bottom() - 16

        # Hide again and confirm indicator stops running.
        app._importer.busy = False
        app._importer.busy_text = ""
        app.changed.emit()
        QTest.qWait(50)
        assert not overlay.isVisible()
        assert indicator.property("running") is False
    finally:
        harness.close()
    assert not [m for m in qt_messages if ".qml" in m], qt_messages


def test_shop_screen_live_preview_scrolls_and_reveals_footer_after_edit(
    qt_app: QGuiApplication, qt_messages: list[str]
) -> None:
    assert qt_app
    harness = ScreenHarness(messages=qt_messages, start_clerk="Alex")
    try:
        app = harness.app
        app.till.set_shop_profile(
            ShopProfile(
                name="Corner Artisan Bakery, Roastery & Neighbourhood General Store",
                receipt_header=(
                    "142 High Street, Northcote, Melbourne VIC 3070 — Open Daily 7am to 6pm, Sat & Sun 8am to 4pm\n"
                    "ABN 12 345 678 901 · Phone (03) 9000 1234 · hello@cornerbakery.example.com · Wholesale & Catering"
                ),
                receipt_footer="",
                cash_step=10,
            )
        )
        harness.admin("shop")
        QTest.qWait(50)

        root = harness.view.rootObject()
        assert root is not None
        flick = _find_by_object_name(root, "shopPreviewFlickable")
        scrollbar = _find_by_object_name(root, "shopPreviewScrollBar")
        assert flick is not None and scrollbar is not None

        # Initial position starts at top.
        assert flick.property("contentY") == 0

        # Edit receipt footer via controller slot and verify preview scrolls to reveal the footer.
        app.editReceiptFooter()
        QTest.qWait(50)
        _type_name(harness, "Thank you for visiting our corner bakery")
        QTest.qWait(50)

        assert "Thank you for visiting our corner bakery" in app.view["shopSettings"]["preview"]
        assert flick.property("contentHeight") > flick.height()
        assert scrollbar.isVisible()
        expected_bottom = flick.property("contentHeight") - flick.height()
        assert abs(flick.property("contentY") - expected_bottom) < 1.0

        # Shrink preview (clear header + footer and turn rounding off) and confirm contentY clamps safely.
        app.till.set_shop_profile(ShopProfile(name="Bakery", receipt_header="", receipt_footer="", cash_step=1))
        app.changed.emit()
        QTest.qWait(50)

        max_y = max(0.0, flick.property("contentHeight") - flick.height())
        assert 0.0 <= flick.property("contentY") <= max_y + 0.5
        if flick.property("contentHeight") <= flick.height():
            assert not scrollbar.isVisible()
    finally:
        harness.close()
    assert not [m for m in qt_messages if ".qml" in m], qt_messages
