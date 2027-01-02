"""What the longest names and the fullest days look like: every word can be read, and nothing lies over anything else."""

from __future__ import annotations

import base64
from collections.abc import Iterator
from dataclasses import replace
from itertools import pairwise
from pathlib import Path

import pytest
from PySide6.QtCore import QBuffer, QCoreApplication, QEvent, QIODevice, QPoint, QRect, QRectF, Qt, QUrl
from PySide6.QtGui import QColor, QGuiApplication, QImage, QKeyEvent, QPainter
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest
from trial import open_past_setup, wait_for_passcode
from ui_helpers import ScreenHarness, admin

from napos.__main__ import till_for
from napos.agent.server import Connector
from napos.data.corrections import CorrectionStore
from napos.devices.hardware import Hardware
from napos.domain.branding import BrandingSettings
from napos.domain.invoices import CUSTOMER_LENGTH, WAYS
from napos.domain.methods import OtherMethod
from napos.domain.payouts import Payee, PayeeKind, Rate
from napos.domain.sale import Product, Sale
from napos.domain.shop import ShopProfile
from napos.services.day_close import DayCloseService
from napos.services.invoices import InvoiceService
from napos.services.till import Till
from napos.ui import agent_review
from napos.ui.controller import Controller, demo_till
from napos.ui.window import make_view

LONG_CUSTOMER = "Worshipful Company of Mapmakers, Ledgers"  # as long as a customer's name may be
LONG_PAYEE = "Bartholomew Featherstonehaugh-Wetherby"


class Shop(ScreenHarness):
    """The till's window, and what can be read on it."""

    def __init__(self, till: Till | None = None, *, messages: list[str] | None = None) -> None:
        super().__init__(till=till, messages=messages, start_clerk="Alex" if till is None else None)


@pytest.fixture
def shop(qt_app: QGuiApplication, qt_messages: list[str]) -> Iterator[Shop]:
    assert qt_app
    shop = Shop(messages=qt_messages)
    yield shop
    shop.close()


def pay_every_way(shop: ScreenHarness) -> list[str]:
    """Take a payment in as many ways as there can be at once, and give their names."""
    app = shop.app
    names = [f"Harbour market card no {number}" for number in range(8)]
    app.till.put_method(replace(app.till.others["Voucher"], active=False))
    for number, name in enumerate(names):
        app.till.put_method(OtherMethod(f"m{number}", name))
    app.sale.methods = app.till.methods
    app.tap("pie")
    app.tap("pie")
    app.go("pay")
    app.payMode("others")
    for number in range(8):
        app.paying.payOther(f"m{number}")
        shop.press("1.25")
        app.paying.acceptOther()
        app.payMode("others")
    for card in ("Debit", "Credit"):
        app.payMode("others")
        shop.press("1")
        app.paying.stageCard(card)
        app.paying.startCard()
        app.paying.takeException()
        app.cardResult("approved")
    app.payMode("others")
    shop.press("2")
    app.paying.payInvoice()
    app.paying.invoiceTypeCustomer()
    shop.write("ash")
    app.paying.acceptInvoice()
    app.quickCash(0)
    app.acceptCash()
    assert app.view["screen"] == "saved"
    app.newSale()
    return [*names, "Cash", "Debit", "Credit", "Invoice"]


@pytest.mark.parametrize(
    "screen", ["payouts", "reports", "invoices", "methods", "staff", "settings", "close", "refund"]
)
def test_each_admin_section_leads_back_to_admin_without_locking(shop: Shop, screen: str) -> None:
    shop.admin(screen)
    assert shop.app.view["screen"] == screen
    for saves in (False, True):  # a trial has more to say in the middle
        shop.app.till.saves = saves
        shop.app.changed.emit()
        header = [words for words in shop.words() if words.at.bottom() <= 56]
        assert any(words.text.startswith("TRIAL" if saves else "DEMO") for words in header)
        for number, one in enumerate(header):
            assert not one.cut and one.size >= 15, one
            assert not any(one.at.intersects(other.at) for other in header[number + 1 :]), one
    if up := {"methods": "Settings", "staff": "Settings", "close": "Reports"}.get(screen):
        shop.tap(f"\u2039 {up}")
    shop.tap("\u2039 Admin")
    assert shop.app.view["screen"] == "admin_home" and not shop.app.view["lock"]


def _make_synthetic_header_logo(width: int, height: int, *, transparent: bool) -> bytes:
    """Create a generic geometric synthetic PNG logo in memory for layout tests."""
    fmt = QImage.Format.Format_ARGB32 if transparent else QImage.Format.Format_RGB32
    image = QImage(width, height, fmt)
    image.fill(Qt.GlobalColor.transparent if transparent else Qt.GlobalColor.white)
    painter = QPainter(image)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#1f3b57"))
    painter.drawRoundedRect(QRect(4, 4, max(8, width // 3), max(8, height - 8)), 6, 6)
    painter.setBrush(QColor("#14633f"))
    painter.drawEllipse(QRect(width // 2, 4, max(8, min(width // 3, height - 8)), max(8, min(width // 3, height - 8))))
    painter.end()
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    assert image.save(buf, "PNG")
    return bytes(buf.data().data())


@pytest.mark.parametrize("refunds", [False, True])
@pytest.mark.parametrize("payouts", [False, True])
def test_sale_header_merchant_logo_and_toolbar_fit_at_1024x768(
    qt_app: QGuiApplication, qt_messages: list[str], tmp_path: Path, refunds: bool, payouts: bool
) -> None:
    """Clerk SellScreen header logo, clerk identity, banner/warning, and toolbar never overlap at 1024x768."""
    assert qt_app
    till, _ = open_past_setup(tmp_path / "till")
    long_clerk = "Bartholomew Featherstonehaugh"
    till.add_clerk(long_clerk)
    till.set_shop_profile(ShopProfile(name="Worshipful Company of Harbourside Bakers & Roasters"))
    till.set_clerk_can_refund(long_clerk, refunds)
    till.set_clerk_payout_limit(5000 if payouts else 0)

    shop = Shop(till=till, messages=qt_messages)
    try:
        shop.app.start(long_clerk)
        assert shop.app.sell["offerRefunds"] == refunds
        assert shop.app.sell["offerPayouts"] == payouts

        names = (["Refunds"] if refunds else []) + (["Payouts"] if payouts else [])
        names += ["Parked", "Drawer", "Switch clerk", "Admin"]
        buttons = [shop.button(name) for name in names]
        rects = [item.mapRectToScene(QRectF(0, 0, item.width(), item.height())) for item in buttons]
        assert rects[-1].right() == 1016
        for left, right in pairwise(rects):
            assert right.left() - left.right() == 8, (names, rects)

        root = shop.view.rootObject()
        assert root is not None
        logo_cases: list[tuple[str, bytes, bool]] = [
            ("wide", _make_synthetic_header_logo(360, 90, transparent=False), True),
            ("tall", _make_synthetic_header_logo(90, 240, transparent=True), True),
            ("transparent", _make_synthetic_header_logo(260, 110, transparent=True), True),
            ("fallback_text", _make_synthetic_header_logo(260, 110, transparent=True), False),
        ]

        for label, logo_bytes, enable_logo in logo_cases:
            till.set_branding(
                BrandingSettings(theme="berry_hut", logo_png=logo_bytes, receipt_logo=False, header_logo=enable_logo)
            )
            for saves in (True, False):
                till.saves = saves
                shop.app._emit()
                QTest.qWait(50)

                header_words = [words for words in shop.words() if words.at.top() < 56]
                banner = shop.read("TRIAL: saved on this computer" if saves else "DEMO: nothing is saved")
                warning = shop.read("NO BACKUP SET UP")
                banner_left = min(banner.at.left(), warning.at.left())
                for words in (banner, warning):
                    assert words.at.right() <= rects[0].left() - 8, (label, saves, words, rects)
                    assert words.size >= 14, (label, saves, words)
                    assert not words.cut, (label, saves, words)

                for number, one in enumerate(header_words):
                    assert one.at.left() >= 0 and one.at.right() <= 1024 and one.at.bottom() <= 56, (label, one)
                    assert not any(one.at.intersects(other.at) for other in header_words[number + 1 :]), (
                        label,
                        one,
                        header_words,
                    )

                brand_row = root.findChild(QQuickItem, "headerBrandRow")
                logo_frame = root.findChild(QQuickItem, "headerBrandLogoFrame")
                logo_img = root.findChild(QQuickItem, "headerBrandLogo")
                clerk_item = root.findChild(QQuickItem, "headerClerkName")
                title_item = root.findChild(QQuickItem, "headerTitleText")
                assert brand_row is not None and logo_frame is not None and logo_img is not None
                assert clerk_item is not None and title_item is not None

                if enable_logo:
                    assert brand_row.isVisible(), label
                    assert not title_item.isVisible(), label
                    frame_rect = logo_frame.mapRectToScene(QRectF(0, 0, logo_frame.width(), logo_frame.height()))
                    clerk_rect = clerk_item.mapRectToScene(QRectF(0, 0, clerk_item.width(), clerk_item.height()))
                    assert frame_rect.left() >= 0 and frame_rect.top() >= 0 and frame_rect.bottom() <= 56
                    assert clerk_rect.left() >= frame_rect.right()
                    assert clerk_rect.right() <= banner_left - 8, (label, clerk_rect, banner_left)
                    assert not frame_rect.intersects(banner.at) and not frame_rect.intersects(warning.at)
                    assert not clerk_rect.intersects(banner.at) and not clerk_rect.intersects(warning.at)

                    # Aspect ratio preserved cleanly inside logo_img
                    imp_w = float(logo_img.property("implicitWidth"))
                    imp_h = float(logo_img.property("implicitHeight"))
                    painted_w = float(logo_img.property("paintedWidth"))
                    painted_h = float(logo_img.property("paintedHeight"))
                    assert painted_w > 0 and painted_h > 0
                    assert abs((painted_w / painted_h) - (imp_w / imp_h)) < 0.08, (
                        label,
                        imp_w,
                        imp_h,
                        painted_w,
                        painted_h,
                    )
                else:
                    assert not brand_row.isVisible(), label
                    assert title_item.isVisible(), label
                    title_rect = title_item.mapRectToScene(QRectF(0, 0, title_item.width(), title_item.height()))
                    assert title_rect.right() <= banner_left - 8, (label, title_rect, banner_left)
    finally:
        shop.close()


def test_refund_header_geometry_in_list_and_detail_modes(shop: Shop) -> None:
    app = shop.app
    app.tap("coffee")
    app.go("pay")
    app.quickCash(0)
    app.acceptCash()
    receipt = app.view["saved"]["receipt"]
    app.newSale()
    shop.admin("refund")

    def header_items() -> tuple[QQuickItem, dict[str, QRectF]]:
        QTest.qWait(50)
        headers: list[QQuickItem] = []
        buttons: dict[str, QRectF] = {}

        def walk(item: QQuickItem) -> None:
            if not item.isVisible():
                return
            name = item.metaObject().className()
            if name.startswith("Header_"):
                headers.append(item)
            elif name.startswith("Btn_"):
                rect = item.mapRectToScene(QRectF(0, 0, item.width(), item.height()))
                if rect.bottom() <= 56:
                    buttons[item.property("text")] = rect
            for child in item.childItems():
                walk(child)

        walk(shop.view.rootObject())
        assert len(headers) == 1
        return headers[0], buttons

    def check_header_fit() -> None:
        for saves in (False, True):
            app.till.saves = saves
            app.changed.emit()
            header = [words for words in shop.words() if words.at.bottom() <= 56]
            assert any(words.text.startswith("TRIAL" if saves else "DEMO") for words in header)
            for number, one in enumerate(header):
                assert not one.cut and one.size >= 15, one
                assert not any(one.at.intersects(other.at) for other in header[number + 1 :]), one

    def check(mode: str, back: str) -> None:
        header, buttons = header_items()
        assert app.view["refund"]["mode"] == mode
        assert header.property("bannerRight") == 848
        assert buttons == {back: QRectF(8, 4, 176, 48), "Exit admin": QRectF(864, 4, 152, 48)}
        check_header_fit()

    # Back is at the left and named for where it goes; Exit admin stays at the right.
    check("list", "\u2039 Admin")
    app.refundOpen(receipt)
    check("sale", "\u2039 Sales list")
    app.refundAll(True)
    app.refundReason("Changed their mind")
    app.refundReview()
    check("review", f"\u2039 Sale {receipt}")

    shop.tap(f"\u2039 Sale {receipt}")
    assert app.view["refund"]["mode"] == "sale"
    shop.tap("\u2039 Sales list")
    check("list", "\u2039 Admin")


def test_a_report_with_every_way_of_paying_can_be_read(shop: Shop) -> None:
    ways = pay_every_way(shop)
    shop.admin("reports")
    shop.app.reportShow()
    lines = shop.app._reports.table.lines
    assert len(lines) == 15
    seen: list[str] = []
    for page in range(1, 3):
        shop.clear()
        for words in shop.words():
            if words.at.top() >= 580:  # the sums under the total
                assert not words.cut and words.size >= 13, words
        seen += [line["label"] for line in shop.app.view["reports"]["lines"]]
        assert [label for label, _ in lines][: len(seen)] == seen
        shop.tap(f"More\n{page} of 2")
    assert {f"Of that, {way}" for way in ways} <= set(seen) and len(seen) == 15
    assert shop.app.view["reports"]["linePage"] == 0  # round to the first again


@pytest.mark.parametrize("corrected", [False, True])
def test_a_full_day_with_both_warnings_fits_the_close(shop: Shop, corrected: bool) -> None:
    app = shop.app
    old = 0
    if corrected:
        old = sold_on(shop)
        day = DayCloseService(app.till)
        day.save_count(0, 0)
        day.finish("Admin", 0, False)
    app.tap("coffee")
    app.holdCart()
    ways = pay_every_way(shop)
    for number, way in enumerate(WAYS):  # and an invoice paid in each way there is
        app.tap("pie")
        app.go("pay")
        app.sale.pay_invoice(app.sale.due, "Ash")
        app._finish_or_stay(0)
        service = InvoiceService(app.till, app.sale.cash_step)
        invoice = service.book.invoice(app.view["saved"]["receipt"])
        assert service.mark_paid(f"w{number}", invoice, way, "", "Alex", "1234", 0.0)[0]
        app.newSale()
    if corrected:  # one of today's, and one of a day already closed, which the close says apart
        book = CorrectionStore(app.till.store)
        today = sold_on(shop)
        book.correct("one", old, book.standing(old)[0], "Cash", "Wrong button", "Alex", "Admin")
        book.correct("two", today, book.standing(today)[0], "Cash", "Wrong button", "Alex", "Admin")
        app.till.saved()
    shop.admin("close")
    shop.press("100")
    app.saveCount()
    app.go("sell")
    app.tap("coffee")
    app.go("pay")
    app.quickCash(0)
    app.acceptCash()
    app.newSale()
    close = shop.admin("close")
    assert close["stale"] and close["parkedCount"] == 1
    assert len(close["byMethod"]) == len(ways) == 12
    if corrected:
        assert close["cashCorrections"] and close["corrections"].startswith("Cash +$16.50 is for closed days")
    shop.clear()
    assert shop.read("The drawer changed after this count. Count again.").at.right() < 600
    parked = next(words for words in shop.words() if words.text.startswith("1 parked basket"))
    assert parked.at.left() >= 620 and not parked.cut
    shop.press(close["expected"].lstrip("$").replace(",", ""))
    app.saveCount()
    app.finishDay()
    app.confirmClose()
    assert app.view["screen"] == "close_done"
    shop.clear()


def test_eur_close_denominations_fit_1024x768(shop: Shop) -> None:
    """All 13 EUR denominations (including 2c) fit CloseScreen at 1024x768 with warnings and >=48px targets."""
    from napos.domain.shop import ShopProfile

    app = shop.app
    app.till.set_shop_profile(ShopProfile(name=app.till.shop_profile.name, currency_code="EUR", cash_step=1))
    app.tap("coffee")
    app.holdCart()
    shop.admin("close")
    app.setCloseMode("denominations")
    app.stepDenomination(2, 3)
    app.saveCount()
    # Create a sale after saving the count so the stale-count warning also renders alongside parked basket.
    app.go("sell")
    app.tap("coffee")
    app.go("pay")
    app.quickCash(0)
    app.acceptCash()
    app.newSale()
    close = shop.admin("close")
    app.setCloseMode("denominations")
    assert close["stale"] and close["parkedCount"] == 1
    labels = [d["label"] for d in app.view["close"]["denominations"]]
    assert len(labels) == 13
    assert "2c" in labels
    shop.clear()
    assert shop.read("2c \u00d7 0").at.bottom() <= 768


@pytest.mark.parametrize("corrected", [False, True])
@pytest.mark.parametrize("stale", [False, True])
def test_a_full_day_with_stored_value_and_wrapped_invoices_fits_the_close(
    shop: Shop, corrected: bool, stale: bool
) -> None:
    app = shop.app
    old = 0
    if corrected:
        old = sold_on(shop)
        day = DayCloseService(app.till)
        day.save_count(0, 0)
        day.finish("Admin", 0, False)
    pay_every_way(shop)
    for number, way in enumerate(WAYS):
        app.tap("pie")
        app.go("pay")
        app.sale.pay_invoice(app.sale.due, "Ash")
        app._finish_or_stay(0)
        service = InvoiceService(app.till, app.sale.cash_step)
        invoice = service.book.invoice(app.view["saved"]["receipt"])
        assert service.mark_paid(f"sv-w{number}", invoice, way, "", "Alex", "1234", 0.0)[0]
        app.newSale()
    gift_sale = Sale()
    gift_sale.add_gift_card(2500, "GC-CLOSE-FIT-01")
    gift_sale.pay_cash(2500)
    app.till.store.save_sale("sale-close-fit-gc", "Alex", gift_sale)
    app.till.saved()
    if corrected:
        book = CorrectionStore(app.till.store)
        today = sold_on(shop)
        book.correct("sv-one", old, book.standing(old)[0], "Cash", "Wrong button", "Alex", "Admin")
        book.correct("sv-two", today, book.standing(today)[0], "Cash", "Wrong button", "Alex", "Admin")
        app.till.saved()
    shop.admin("close")
    shop.press("100")
    app.saveCount()
    if stale:
        app.go("sell")
        app.tap("coffee")
        app.go("pay")
        app.quickCash(0)
        app.acceptCash()
        app.newSale()
        close = shop.admin("close")
    else:
        close = app.view["close"]

    assert close["methodPages"] > 1
    assert close["invoicesPaid"]
    assert close["storedValue"]
    assert bool(close["stale"]) is stale
    assert bool(close["cashCorrections"]) is corrected

    shop.clear()
    actions = shop.read("Cash drawer actions")
    assert actions.at.top() >= 632

    root = shop.view.rootObject()
    assert root is not None
    flickable = root.findChild(QQuickItem, "closeSummaryFlickable")
    assert flickable is not None
    assert bool(flickable.property("clip")) is True
    assert float(flickable.height()) == 560.0
    assert bool(flickable.property("interactive")) is False

    summary_words = [
        words for words in shop.words() if words.at.left() < 600 and 64 <= words.at.top() < actions.at.top()
    ]
    assert summary_words
    assert max(words.at.bottom() for words in summary_words) <= 624.0
    if stale:
        warning = shop.read("The drawer changed after this count. Count again.")
        assert warning.at.bottom() <= 624.0
        assert warning.at.bottom() < actions.at.top()
    else:
        difference = shop.read("Difference")
        assert difference.at.bottom() <= 624.0
        assert difference.at.bottom() < actions.at.top()


def test_quiet_day_close_keeps_default_row_size(shop: Shop) -> None:
    shop.admin("close")
    shop.clear()
    assert shop.read("Opening float").size == 18


def test_overflowing_close_summary_exposes_keyboard_scroll_and_stale_warning(shop: Shop) -> None:
    app = shop.app
    old = sold_on(shop)
    day = DayCloseService(app.till)
    day.save_count(0, 0)
    day.finish("Admin", 0, False)

    pay_every_way(shop)

    # Pay high-value invoices across every way so "Besides that, invoices paid: ..." wraps to 3 lines.
    bulk = Product("bulk-order", "Bulk order", 12_345_678, "Bakery")
    service = InvoiceService(app.till, app.sale.cash_step)
    for number, way in enumerate(WAYS):
        inv_sale = Sale()
        inv_sale.add(bulk)
        inv_sale.pay_invoice(inv_sale.due, "Ash")
        receipt = app.till.store.save_sale(f"close-overflow-inv-{number}", "Alex", inv_sale)
        invoice = service.book.invoice(receipt)
        assert service.mark_paid(f"ov-w{number}", invoice, way, "", "Alex", "1234", 0.0)[0]

    gift_sale = Sale()
    gift_sale.add_gift_card(2500, "GC-CLOSE-OVERFLOW-01")
    gift_sale.pay_cash(2500)
    app.till.store.save_sale("sale-close-overflow-gc", "Alex", gift_sale)
    app.till.saved()

    book = CorrectionStore(app.till.store)
    today = sold_on(shop)
    book.correct("ov-one", old, book.standing(old)[0], "Cash", "Wrong button", "Alex", "Admin")
    book.correct("ov-two", today, book.standing(today)[0], "Cash", "Wrong button", "Alex", "Admin")
    app.till.saved()

    shop.admin("close")
    shop.press("100")
    app.saveCount()
    app.go("sell")
    app.tap("coffee")
    app.go("pay")
    app.quickCash(0)
    app.acceptCash()
    app.newSale()
    close = shop.admin("close")
    QTest.qWait(50)

    assert close["methodPages"] > 1
    assert close["cashCorrections"]
    assert close["storedValue"]
    assert close["stale"] is True

    root = shop.view.rootObject()
    assert root is not None
    flickable = root.findChild(QQuickItem, "closeSummaryFlickable")
    scroll_buttons = root.findChild(QQuickItem, "closeSummaryScrollButtons")
    stale_warning = root.findChild(QQuickItem, "closeStaleWarning")
    finish_reason = root.findChild(QQuickItem, "closeFinishReasonLabel")
    status_message = root.findChild(QQuickItem, "closeStatusMessageLabel")
    assert flickable is not None
    assert scroll_buttons is not None
    assert stale_warning is not None
    assert finish_reason is not None
    assert status_message is not None

    # Summary genuinely overflows the 560px budget, revealing ScrollButtons and clipping staleWarning at contentY=0.
    assert float(flickable.property("contentHeight")) > 560.0
    assert float(flickable.height()) == 504.0
    assert bool(flickable.property("interactive")) is True
    assert float(flickable.property("contentY")) == pytest.approx(0.0)
    assert scroll_buttons.isVisible()

    # While staleWarning is clipped below the viewport, the separate warning messages must NOT be suppressed.
    flick_rect = flickable.mapRectToScene(QRectF(0, 0, flickable.width(), flickable.height()))
    stale_rect_top = stale_warning.mapRectToScene(QRectF(0, 0, stale_warning.width(), stale_warning.height()))
    assert stale_rect_top.bottom() > flick_rect.bottom()
    assert finish_reason.isVisible()
    assert finish_reason.property("text") == "The drawer changed after this count. Count again."

    # Attempting to finish while staleWarning is clipped also keeps the status message visible.
    app.finishDay()
    QTest.qWait(30)
    assert status_message.isVisible()
    assert str(status_message.property("text")).endswith("The drawer changed after this count. Count again.")

    # ScrollButtons sit cleanly between the Flickable viewport and "Cash drawer actions" with no overlap.
    scroll_rect = scroll_buttons.mapRectToScene(QRectF(0, 0, scroll_buttons.width(), scroll_buttons.height()))
    actions = shop.read("Cash drawer actions")
    assert flick_rect.bottom() <= scroll_rect.top()
    assert scroll_rect.bottom() < actions.at.top()
    finish_rect = finish_reason.mapRectToScene(QRectF(0, 0, finish_reason.width(), finish_reason.height()))
    status_rect = status_message.mapRectToScene(QRectF(0, 0, status_message.width(), status_message.height()))
    canvas = QRectF(0, 0, 1024, 768)
    assert canvas.contains(scroll_rect)
    assert canvas.contains(finish_rect)
    assert canvas.contains(status_rect)
    assert finish_rect.bottom() < 696.0

    # Navigate via keyboard Tab to "Summary down" and activate it with Space.
    clock = [5000]

    def send_key(key: Qt.Key, text: str) -> None:
        clock[0] += 150
        ev = QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier, text, False)
        ev.setTimestamp(clock[0])
        QCoreApplication.sendEvent(shop.view, ev)
        QTest.qWait(20)

    down_btn = shop.button("Summary down")
    up_btn = shop.button("Summary up")
    assert down_btn.isEnabled()
    assert not up_btn.isEnabled()
    assert bool(down_btn.property("activeFocusOnTab")) is True

    for _ in range(40):
        send_key(Qt.Key.Key_Tab, "\t")
        if shop.view.activeFocusItem() is down_btn:
            break
    assert shop.view.activeFocusItem() is down_btn

    send_key(Qt.Key.Key_Space, " ")
    QTest.qWait(30)
    assert float(flickable.property("contentY")) > 0.0
    assert up_btn.isEnabled()
    assert not down_btn.isEnabled()

    # Stale warning is now fully visible inside the Flickable viewport, and duplicates are suppressed.
    stale_rect_scrolled = stale_warning.mapRectToScene(QRectF(0, 0, stale_warning.width(), stale_warning.height()))
    assert stale_rect_scrolled.top() >= flick_rect.top()
    assert stale_rect_scrolled.bottom() <= flick_rect.bottom() + 1.0
    assert not finish_reason.isVisible()
    assert not status_message.isVisible()

    # Navigate via keyboard Tab to "Summary up" and activate it with Return to scroll back to top.
    for _ in range(40):
        send_key(Qt.Key.Key_Tab, "\t")
        if shop.view.activeFocusItem() is up_btn:
            break
    assert shop.view.activeFocusItem() is up_btn

    send_key(Qt.Key.Key_Return, "\r")
    QTest.qWait(30)
    assert float(flickable.property("contentY")) == pytest.approx(0.0)
    assert finish_reason.isVisible()
    assert status_message.isVisible()


def test_the_payee_is_whole_in_the_totals(shop: Shop) -> None:
    app = shop.app
    shop.admin("payouts")
    app._payout_service.put_payee(Payee(0, 1, LONG_PAYEE))
    app.payoutPayee(max(app._payout_service.payees))
    app.payoutRate(0)
    shop.press("4321")
    app.payoutReview()
    app.payoutConfirm()
    for digit in "1234":
        app.lockKey(digit)
    app.lockOk()
    wait_for_passcode(app)
    app.payoutDone()
    app.payoutTab("history")
    shop.clear()
    totals = [words for words in shop.words() if words.text == LONG_PAYEE and words.at.left() > 620]
    assert len(totals) == 1 and not totals[0].cut


def test_a_new_rate_is_asked_for_in_words_that_fit(shop: Shop) -> None:
    shop.admin("payouts")
    shop.app.payoutTab("rates")
    shop.app.payoutAdd()
    shop.read("New rate: paid per\u2026")
    shop.read("Such as hour, crate or load. Its price comes next.")
    shop.app.nameOk()
    shop.read("Type a name.")  # in place of the example


def test_what_was_just_added_or_renamed_is_on_the_page_shown(shop: Shop) -> None:
    app = shop.app
    shop.admin("payouts")
    service = app._payout_service
    for number in range(20):
        service.put_payee(Payee(0, 1, f"Hand {number:02d}"))
        service.put_kind(PayeeKind(0, f"Crew {number:02d}"))
        service.put_rate(Rate(0, f"box {number:02d}", 100))

    def picked() -> list[str]:
        return [row["name"] for row in app.view["payouts"]["rows"] if row["on"]]

    app.payoutTab("payees")
    app.payoutAdd()
    shop.write("mallory")
    assert picked() == ["Mallory"]
    app.payoutRename()
    for _ in "mallory":
        app.nameBack()
    shop.write("aaron")
    assert picked() == ["Aaron"] and app.view["payouts"]["page"] == 0
    app.payoutTab("kinds")
    app.payoutAdd()
    shop.write("drivers")
    assert picked() == ["Drivers"]
    app.payoutTab("rates")
    app.payoutAdd()
    shop.write("mile")
    shop.press("0.60")
    app.payoutSavePrice()
    assert picked() == ["$0.60 per mile"]
    app.payoutTab("pay")
    app.payoutKind(1)
    app.payoutAdd()
    shop.write("zelda")
    app.payoutChangePayee()
    assert [row["name"] for row in app.view["payouts"]["payees"] if row["on"]] == ["Zelda"]


def test_a_long_customer_is_whole_on_every_invoice_screen(shop: Shop) -> None:
    app = shop.app
    assert len(LONG_CUSTOMER) == CUSTOMER_LENGTH
    for customer in (LONG_CUSTOMER, "W" * 12 + " " + "M" * 12 + " Ash"):
        app.tap("tea")
        app.go("pay")
        app.sale.pay_invoice(app.sale.due, customer)
        app._finish_or_stay(0)
        app.newSale()
    shop.admin("invoices")
    for number, customer in ((1, LONG_CUSTOMER), (2, "W" * 12 + " " + "M" * 12 + " Ash")):
        app.invoicesTab("unpaid")
        app.invoiceLook(number)
        shop.clear()
        named = [words for words in shop.words() if words.text == customer]
        assert len(named) == 2 and not any(words.cut for words in named)
        app.invoicePay()
        app.invoiceWay("Cheque")
        shop.read(customer)
        app.invoiceConfirm()
        for digit in "1234":
            app.lockKey(digit)
        app.lockOk()
        wait_for_passcode(app)
        shop.read(customer)
        shop.clear()
        app.invoiceDone()
        assert app.view["invoices"]["tab"] == "paid"


def test_pictured_tile_keeps_long_price_and_stock_inside_it(shop: Shop, tmp_path: Path) -> None:
    image = QImage(20, 20, QImage.Format.Format_RGB32)
    image.fill(Qt.GlobalColor.green)
    path = tmp_path / "tile.jpg"
    assert image.save(str(path))
    product = Product(
        "tile-fixture", "Bulk almonds", 9999, "Food", weighed=True, unit="kg", stock=1234567, picture=path.read_bytes()
    )
    shop.app.till.put_product(product)
    shop.app.changed.emit()
    for _ in range(shop.app.view["pages"] - 1):
        shop.app.turnPage(1)  # the new product is last
    QTest.qWait(30)

    name = shop.read(product.name)
    price = shop.read("$99.99 / kg")
    stock = shop.read("1234.567 left")
    middle = name.at.center().x()
    for words in (price, stock):
        assert middle - 72 <= words.at.left() < words.at.right() <= middle + 72
        assert words.size >= 12
    assert stock.at.bottom() <= name.at.top() and name.at.bottom() <= price.at.top()  # stock is on the picture


def test_one_name_for_the_other_payment_methods(shop: Shop) -> None:
    app = shop.app
    app.tap("juice")
    app.go("pay")
    shop.tap("Other payment methods")
    assert app.view["pay"]["mode"] == "others"
    app.payMode("cash")
    app.go("sell")
    shop.admin("settings")
    shop.tap("Other payment methods")
    shop.tap("New payment method")
    shop.read("Name of the new payment method")


def test_a_rate_asks_for_the_number_of_units(shop: Shop) -> None:
    app = shop.app
    shop.admin("payouts")
    app.payoutPayee(1)
    app.payoutRate(1)  # by the hour
    shop.read("Hours, or H:MM (for example, 7:20)")
    shop.read("Type the hours, then : and the minutes.")
    app.payoutRate(2)
    unit = app._payout_service.rates[2].unit
    shop.read(f"Number of units ({unit})")
    shop.read(f"Type the number of units ({unit}).")


def test_vouchers_stop_at_what_they_can_pay_for(shop: Shop) -> None:
    app = shop.app
    app.tap("juice")
    app.go("pay")
    app.payMode("others")
    app.paying.payOther("")
    assert app.view["pay"]["other"]["canMore"] is False
    for _ in range(2):
        shop.tap_at(250, 328)  # +
    other = app.view["pay"]["other"]
    assert (other["count"], other["applied"], other["ready"]) == (1, "$4.50", True)
    app.paying.acceptOther()
    assert app.view["screen"] == "saved"
    assert app.till.store.db.execute("SELECT vouchers, received FROM payment").fetchall() == [(1, 500)]


def test_much_change_for_a_certificate_waits_for_the_admin(shop: Shop) -> None:
    app = shop.app
    app.till.put_method(OtherMethod("gift", "Gift certificate", same_form=True, change=True))
    app.sale.methods = app.till.methods
    app.tap("coffee")  # $2.75
    app.go("pay")
    app.paying.payOther("gift")
    shop.press("150")
    shop.read("Change above $100.00 needs the admin passcode.")
    app.paying.acceptOther()
    assert app.view["lock"]["message"] == "Give $147.25 in change for Gift certificate" and not app.sale.payments
    app.lockCancel()
    assert not app.sale.payments and app.view["pay"]["other"]["typed"] == "$150.00"
    app.paying.acceptOther()
    app.lockKey("9")
    app.lockOk()
    wait_for_passcode(app)
    assert app.view["lock"]["message"] == "Wrong passcode." and not app.sale.payments
    for digit in "1234":
        app.lockKey(digit)
    app.lockOk()
    wait_for_passcode(app)
    assert not app.view["lock"] and app.view["screen"] == "saved" and app.view["saved"]["change"] == "$147.25"
    app.newSale()
    app.tap("coffee")
    app.go("pay")
    app.paying.payOther("gift")
    shop.press("99999")
    other = app.view["pay"]["other"]
    assert not other["ready"] and other["problem"] == "It gives $10,000.00 in change at most."
    app.paying.acceptOther()
    assert not app.view["lock"] and not app.sale.payments


def test_lock_screen_keypad_renders_and_dispatches_taps(shop: Shop) -> None:
    app = shop.app
    app.go("admin")
    assert app.view["lock"]
    assert app.view["lock"]["digitCount"] == 0
    assert app.view["lock"]["canSubmit"] is False
    shop.read("\u232b")
    shop.read("OK")
    ok = shop.button("OK")
    assert not ok.isEnabled() and ok.property("primary") is True

    def visible_slots() -> list[QQuickItem]:
        QTest.qWait(30)
        found: list[QQuickItem] = []

        def look(item: QQuickItem) -> None:
            if not item.isVisible():
                return
            if item.objectName() == "passcodeSlot":
                found.append(item)
            for child in item.childItems():
                look(child)

        look(shop.view.rootObject())
        return found

    slots = visible_slots()
    assert len(slots) == 4
    assert all(slot.property("filled") is False for slot in slots)

    for boss in app.till.admins():  # a passcode of unknown length, so eight digits can be shown
        boss.passcode = boss.passcode.partition("#")[0]
    for key in ("1", "2", "3", "4", "5", "6", "7"):
        shop.tap(key)
    app.lockKey("8")  # typed, so the screen stays to be measured
    assert app.view["lock"]["digitCount"] == 8
    assert app.view["lock"]["canSubmit"] is True
    assert "12345678" not in str(app.view["lock"])
    assert ok.isEnabled()
    slots = visible_slots()
    assert len(slots) == 8
    assert all(slot.property("filled") is True for slot in slots)
    left = min(slot.mapToScene(QPoint(0, 0)).x() for slot in slots)
    right = max(slot.mapToScene(QPoint(int(slot.width()), 0)).x() for slot in slots)
    assert right - left <= 328

    for _ in range(5):
        shop.tap("\u232b")
    assert app.view["lock"]["dots"] == "\u25cf " * 3
    assert app.view["lock"]["digitCount"] == 3
    slots = visible_slots()
    assert len(slots) == 4
    assert [slot.property("filled") for slot in slots] == [True, True, True, False]

    shop.tap("4")
    shop.tap("OK")
    wait_for_passcode(app)
    assert not app.view["lock"] and app.view["screen"] == "admin"


def test_setup_screen_keypad_disables_ok_until_ready_and_completes_setup(
    qt_app: QGuiApplication, qt_messages: list[str], tmp_path: Path
) -> None:
    assert qt_app
    till = till_for(["--trial", str(tmp_path)])
    assert isinstance(till, Till)
    setup_shop = Shop(till, messages=qt_messages)
    try:
        app = setup_shop.app
        assert app.view["screen"] == "setup"
        setup_shop.clear()
        setup_shop.read("\u232b")
        ok = setup_shop.button("OK")
        assert ok.property("primary") is True
        assert not ok.isEnabled() and ok.property("color").name() == "#dde1e5"

        # Clicking disabled OK does not invoke setupOk
        setup_shop.tap("OK")
        assert app.view["setup"]["message"] == ""

        # With digits typed, OK answers, and says what is still missing
        for key in ("4", "8", "2", "9"):
            setup_shop.tap(key)
        assert app.view["setup"]["dots"] == "\u25cf " * 4
        assert ok.isEnabled()
        setup_shop.tap("OK")
        assert app.view["setup"]["message"] == "Confirm that you have recorded the recovery key first."
        assert not app.view["setup"]["confirming"]

        setup_shop.tap("\u232b")
        assert app.view["setup"]["dots"] == "\u25cf " * 3
        setup_shop.tap("1")
        assert app.view["setup"]["dots"] == "\u25cf " * 4

        # Confirming recovery key enables OK with primary styling
        setup_shop.tap("I have recorded the recovery key")
        assert app.view["setup"]["canSubmit"] is True
        ok = setup_shop.button("OK")
        assert ok.isEnabled() and ok.property("color").name() == "#14633f"

        setup_shop.tap("OK")
        assert app.view["setup"]["confirming"] is True
        assert not setup_shop.button("OK").isEnabled()

        for key in ("4", "8", "2", "1"):
            setup_shop.tap(key)
        setup_shop.tap("OK")
        wait_for_passcode(app)
        assert app.view["screen"] == "start" and not till.needs_setup
    finally:
        till.close()
        setup_shop.close()


def test_admin_search_filters_and_new_category_fit_the_screen(shop: Shop) -> None:
    app = shop.app
    shop.admin("admin")
    shop.clear()
    shop.tap("Category: " + app.view["admin"]["category"])
    shop.clear()
    shop.tap("New category")
    shop.write("artisan sourdough bakery")
    assert app.view["admin"]["category"] == "Artisan sourdough bakery"
    shop.clear()
    shop.tap("Search")
    shop.write("zzzz-no-match")
    shop.read("No matching products")
    shop.clear()
    shop.tap("Clear filters")
    assert not app.view["admin"]["filtered"]


def test_admin_product_details_with_favourites_tare_and_stock_fit(shop: Shop) -> None:
    app = shop.app
    # Pick a product with a two-line name and turn on weighed, counted, tare, and favourite together.
    pie = app.products["pie"]
    app.till.put_product(
        replace(pie, weighed=True, unit="kg", stock=12000, tare=150, favourite=True, favourite_order=1)
    )
    shop.admin("admin")
    app.pick("pie")
    shop.read("Pinned to Favourites")
    shop.read("Earlier")
    shop.read("Later")
    shop.read("Import CSV")
    shop.read("New product")


def test_cash_rounding_is_set_on_shop_and_settings_fits_four_codes(shop: Shop) -> None:
    app = shop.app
    shop.admin("settings")
    for code in ("111", "222", "333"):  # fill to 4 codes total (555 is already present in demo)
        app.startCode()
        shop.press(code)
        app.saveCode()
        shop.press("5")
        app.saveCode()
    assert len(app.view["codes"]) == 4
    shop.clear()
    for label, step in (("5\u00a2", 5), ("10\u00a2", 10), ("Off (1\u00a2)", 1)):
        shop.tap(label)
        assert app.till.cash_step == step
        shop.clear()

    app.go("shop")
    assert not any("Cash rounding (smallest coin)" in words.text for words in shop.words())
    assert not any(words.text == "5\u00a2" for words in shop.words())
    shop.clear()


def test_settings_and_shop_screen_fit(shop: Shop) -> None:
    app = shop.app
    shop.admin("settings")
    shop.read("Shop & branding")
    shop.read("Other payment methods")
    shop.clear()

    shop.tap("Shop & branding")
    assert app.view["screen"] == "shop"
    shop.read("Shop & branding")
    shop.read("Shop name")
    shop.read("Receipt header")
    shop.read("Receipt footer")
    shop.read("Live receipt preview")
    shop.read("Print test receipt")
    shop.clear()

    app.editShopName()
    while app.view["naming"]["text"]:
        app.nameBack()
    shop.write("maple street bakery")
    app.editReceiptHeader(0)
    shop.write("142 maple st")
    app.editReceiptHeader(1)
    shop.write("(555) 014-2890")
    app.editReceiptFooter()
    shop.write("returns within 14 days with receipt")
    app.setCashStep(1)
    shop.read("Maple street bakery")
    shop.clear()


def test_calendar_picker_and_bulk_marking_fit_the_screen(shop: Shop) -> None:
    app = shop.app
    shop.admin("reports")
    app.reportPeriod("dates")
    shop.clear()
    app.reportOpenCalendar("first")
    shop.clear()
    app.reportCalendarMonth(-1)
    shop.clear()
    app.reportCloseCalendar()

    shop.admin("methods")
    app.methods.methodPick("Voucher")
    shop.clear()
    app.methods.methodOpenMarking()
    shop.clear()
    app.methods.methodTurnProducts(1)
    shop.clear()
    app.methods.methodCloseMarking()


def test_settings_with_five_tax_rates_and_hardware_clears_error_label(shop: Shop) -> None:
    app = shop.app
    app.hardware = Hardware()
    shop.admin("tax")
    app.toggleTax()
    while len(app.tax.rates) < 5:
        app.addRate()
        shop.press("8")
        app.saveRate()
    assert len(app.view["taxSettings"]["rates"]) == 5

    def button_rect(label: str) -> QRectF:
        found: list[QRectF] = []

        def look(item: QQuickItem) -> None:
            if not item.isVisible():
                return
            if item.metaObject().className().startswith("Btn_") and item.property("text") == label:
                found.append(item.mapRectToScene(QRectF(0, 0, item.width(), item.height())))
            for child in item.childItems():
                look(child)

        look(shop.view.rootObject())
        assert len(found) == 1, (label, found)
        return found[0]

    for tax_label in ("Tax is added to shelf prices", "Shelf prices include tax"):
        app._emit("Could not save settings.")
        shop.read("Charge sales tax: yes")
        shop.read(tax_label)
        error = shop.read("Could not save settings.")
        shop.clear()
        add_button = button_rect("Add a rate")
        assert add_button.bottom() < 700, add_button
        assert not add_button.intersects(error.at), (add_button, error)
        app.toggleTaxIncluded()


def test_agent_reviews_fit_and_require_a_fresh_passcode(shop: Shop, tmp_path: Path) -> None:
    shop.app.till.close()
    till = demo_till()
    exchange = tmp_path / "exchange"
    till.agent_dir = exchange
    shop.view.setSource(QUrl())
    shop.view.close()
    shop.app = app = Controller(till)
    shop.view = make_view(app)
    shop.view.show()
    try:
        app.start("Alex")
        app.toggleAgent()  # The controller has no admin authorization yet.
        assert not exchange.exists()
        shop.admin("admin_home")
        shop.tap("Review changes")
        shop.read(str(exchange))
        shop.read(f"napos-mcp --dir {exchange}")
        shop.read(
            "The till does not call AI services. Every proposal stays local until an administrator approves it with a passcode."
        )
        shop.clear()
        shop.tap("Agent access: off")
        shop.read("No pending changes to review.")
        shop.read(str(exchange))
        shop.read(f"napos-mcp --dir {exchange}")
        shop.clear()
        app.askAgentPictures()
        assert app.view["agent"]["requestedCount"] == len(app.till.products)

        image = QImage(512, 384, QImage.Format.Format_RGB32)
        image.fill(0xFFB77543)
        image.setText("Comment", "Metadata fixture")
        path = tmp_path / "sample.png"
        assert image.save(str(path))
        connector = Connector(exchange)
        connector.propose(
            "picture",
            "pie",
            "A sample picture for the product listing.",
            {"image_base64": base64.b64encode(path.read_bytes()).decode("ascii")},
            request_id=str(connector.get_request()["id"]),
        )
        connector.propose("change", "pie", "A sample price change.", {"price_cents": 878})
        app.pollAgent()
        shop.read("Current picture")
        shop.read("Proposed picture")
        shop.clear()
        old_ticket = app.view["agent"]["item"]["ticket"]
        app.turnAgent(1)
        app.reviewAgentProposal(old_ticket, True)
        assert not app.view["lock"]
        app.turnAgent(-1)

        shop.tap("Approve")
        app.lockCancel()
        assert not till.products["pie"].picture
        shop.tap("Review picture batch (1)")
        shop.read("Picture batch preview (1 ready)")
        shop.read("Back to single view")
        shop.clear()
        shop.tap("Approve 1 picture")
        for digit in "1234":
            app.lockKey(digit)
        app.lockOk()
        wait_for_passcode(app)
        assert till.products["pie"].picture
        stored = QImage.fromData(till.products["pie"].picture, "JPEG")
        assert max(stored.width(), stored.height()) == 320
        assert not stored.text("Comment")

        # The other proposal is stale because approving the photo changed that product.
        shop.read("Product change")
        assert "changed" in app.view["agent"]["item"]["problem"]
        shop.clear()
        shop.tap("\u2039 Admin")
        shop.read("1 to review")
    finally:
        shop.view.setSource(QUrl())
        app.close()
        till.close()


def test_agent_diff_pages_with_buttons_and_fits_without_swiping(
    shop: Shop, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shop.app.till.close()
    till = demo_till()
    base_price = till.products["pie"].price

    def twelve_fields(product: Product) -> dict[str, str]:
        changed = product.price != base_price
        return {f"Attribute {index:02d}": f"{'New' if changed else 'Old'} value {index:02d}" for index in range(1, 13)}

    monkeypatch.setattr(agent_review, "_product_fields", twelve_fields)
    exchange = tmp_path / "exchange"
    till.agent_dir = exchange
    shop.view.setSource(QUrl())
    shop.view.close()
    shop.app = app = Controller(till)
    shop.view = make_view(app)
    shop.view.show()
    try:
        app.start("Alex")
        shop.admin("admin_home")
        shop.tap("Review changes")
        shop.tap("Agent access: off")

        image = QImage(320, 240, QImage.Format.Format_RGB32)
        image.fill(0xFFB77543)
        path = tmp_path / "sample.png"
        assert image.save(str(path))
        app.askAgentPictures()
        connector = Connector(exchange)
        connector.propose("change", "pie", "Updated twelve product fields for review.", {"price_cents": 878})
        connector.propose(
            "picture",
            "pie",
            "A picture proposal should not show diff paging buttons.",
            {"image_base64": base64.b64encode(path.read_bytes()).decode("ascii")},
            request_id=str(connector.get_request()["id"]),
        )
        app.pollAgent()

        expected = [f"Attribute {index:02d}: Old value {index:02d} → New value {index:02d}" for index in range(1, 13)]
        assert not any("Swipe" in words.text for words in shop.words())

        earlier = shop.button("Earlier fields")
        more = shop.button("More fields")
        assert earlier.width() >= 48 and earlier.height() >= 48
        assert more.width() >= 48 and more.height() >= 48
        assert not earlier.isEnabled()
        assert more.isEnabled()

        # Page 1: attributes 1-4
        for line in expected[0:4]:
            shop.read(line)
        shop.read("Page 1 of 3")
        shop.clear()

        # Page 2: attributes 5-8
        shop.tap("More fields")
        for line in expected[4:8]:
            shop.read(line)
        shop.read("Page 2 of 3")
        assert shop.button("Earlier fields").isEnabled()
        assert shop.button("More fields").isEnabled()
        shop.clear()

        # A no-op poll keeps the admin on the current diff page.
        app.pollAgent()
        shop.read("Page 2 of 3")
        shop.read(expected[4])

        # Page 3: attributes 9-12
        shop.tap("More fields")
        for line in expected[8:12]:
            shop.read(line)
        shop.read("Page 3 of 3")
        assert shop.button("Earlier fields").isEnabled()
        assert not shop.button("More fields").isEnabled()
        shop.clear()

        # Navigate back one diff page.
        shop.tap("Earlier fields")
        for line in expected[4:8]:
            shop.read(line)
        shop.read("Page 2 of 3")
        shop.clear()

        # Switching to the picture proposal hides diff paging; returning resets to page 1.
        shop.tap("Next")
        shop.read("Current picture")
        shop.read("Proposed picture")
        assert not any(words.text in ("Earlier fields", "More fields") for words in shop.words())
        shop.clear()

        shop.tap("Previous")
        for line in expected[0:4]:
            shop.read(line)
        shop.read("Page 1 of 3")
        shop.clear()
    finally:
        shop.view.setSource(QUrl())
        app.close()
        till.close()


def test_agent_screen_cancel_request_batch_validation_and_separate_errors(
    shop: Shop, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shop.app.till.close()
    till = demo_till()
    exchange = tmp_path / "exchange"
    till.agent_dir = exchange
    shop.view.setSource(QUrl())
    shop.view.close()
    shop.app = app = Controller(till)
    shop.view = make_view(app)
    shop.view.show()
    try:
        app.start("Alex")
        shop.admin("admin_home")
        shop.tap("Review changes")
        shop.tap("Agent access: off")
        app.askAgentPictures()
        connector = Connector(exchange)
        req_id = str(connector.get_request()["id"])

        image = QImage(320, 240, QImage.Format.Format_RGB32)
        image.fill(0xFF4477AA)
        img_path = tmp_path / "valid.png"
        assert image.save(str(img_path))
        valid_b64 = base64.b64encode(img_path.read_bytes()).decode("ascii")

        # Two valid picture proposals and one invalid/corrupt picture proposal.
        keys = [p.key for p in till.products.values() if not p.hidden and not p.picture]
        connector.propose("picture", keys[0], "Pie note", {"image_base64": valid_b64}, request_id=req_id)
        connector.propose("picture", keys[1], "Bread note", {"image_base64": valid_b64}, request_id=req_id)
        connector.propose("picture", keys[2], "Bad image", {"image_base64": "YQ=="}, request_id=req_id)
        connector.propose("change", keys[3], "Price note", {"price_cents": 450})
        app.pollAgent()

        agent_view = app.view["agent"]
        assert agent_view["exchangeFolder"] == str(exchange)
        assert agent_view["pictures"] == 3
        assert agent_view["validPictures"] == 2
        assert len(agent_view["pictureBatch"]) == 2
        assert all(item["proposed"].startswith("image://pictures/") for item in agent_view["pictureBatch"])

        # Both message (good) and agentError (red) remain visible simultaneously in separate slots.
        app._agent_poll.stop()  # a poll would replace the injected error with the real one
        app._agent_error = "Queue warning: 1 unreadable proposal file was skipped."
        app.changed.emit()
        shop.read(f"Asked for pictures for {len(keys)} products.")
        shop.read("Queue warning: 1 unreadable proposal file was skipped.")
        shop.clear()
        app._agent_error = ""
        app.changed.emit()

        # Opening batch preview shows only valid pictures before passcode prompt.
        shop.tap("Review picture batch (2)")
        assert not app.view["lock"]
        shop.read("Picture batch preview (2 ready)")
        shop.read("Agent note: Pie note")
        shop.read("Agent note: Bread note")
        shop.clear()
        shop.tap("Back to single view")

        # Partial batch failure message reports succeeded count, failed count, and first failure reason.
        assert app._agent is not None
        monkeypatch.setattr(
            app._agent.desk,
            "decide",
            lambda items, approve, actor, decode: (1, ["First failure reason.", "Second failure reason."]),
        )
        all_pics = [p for p in app._agent.desk.proposals.values() if p.kind == "picture"]
        app._decide_agent(all_pics, True, "Admin")
        assert app.view["message"] == "Approved 1, 2 failed. First failure reason."
        assert not app.view["messageGood"]

        # Cancelling the open picture request removes REQUEST without clearing proposals or turning access off.
        shop.tap("Cancel request")
        assert app.view["agent"]["enabled"]
        assert not app.view["agent"]["request"]
        assert app.view["agent"]["requestedCount"] == 0
        assert app.view["agent"]["count"] == 4
        assert app.view["agent"]["validPictures"] == 0
        assert not (exchange / "request.json").exists()
        shop.read("Cancelled the open picture request.")
        shop.clear()
    finally:
        shop.view.setSource(QUrl())
        app.close()
        till.close()


def test_price_audit_keeps_admin_after_editing_clerk_passcode(shop: Shop) -> None:
    app = shop.app
    shop.admin("settings")
    app.choosePasscode("Alex")
    for _ in range(2):
        for digit in "2468":
            app.lockKey(digit)
        app.lockOk()
    app.go("admin")
    app.pick("pie")
    app.editPrice()
    shop.press("8.78")
    app.savePrice()
    (actor,) = app.till.store.db.execute("SELECT actor FROM catalog_audit").fetchone()
    assert actor == "Admin"


def test_a_long_supplier_fits_the_product_screen_and_its_report(shop: Shop) -> None:
    app = shop.app
    supplier = "Wetherby Hollow Growers Cooperative Ltd"  # about as long as one can be typed
    # The fullest product screen: a two-line name, weighed, counted, with a tare and pinned.
    pie = app.products["pie"]
    app.till.put_product(
        replace(pie, weighed=True, unit="kg", stock=12000, tare=150, favourite=True, favourite_order=1)
    )
    app.till.put_product(replace(app.products["bread"], supplier=supplier))
    shop.admin("admin")
    app.pick("pie")
    shop.tap("Supplier: none")
    shop.clear()
    shop.tap(supplier)  # picked from those in use
    assert app.products["pie"].supplier == supplier
    shop.read(f"Supplier: {supplier}")
    shop.read("In stock: 12")
    shop.clear()

    def area(text: str) -> QRectF:
        button = shop.button(text)
        return button.mapRectToScene(QRectF(0, 0, button.width(), button.height()))

    # The fullest card stays beside the list's own actions.
    assert area("Import CSV").right() < area("Correct count").left()
    shop.tap(f"Supplier: {supplier}")
    shop.clear()
    shop.tap("No supplier")
    shop.read("Supplier: none")

    shop.admin("reports")
    shop.tap("Supplier")
    for group in ("Product", "Category", "Way of paying", "Day", "Clerk"):
        shop.read(group)
    shop.clear()
    sale = Sale(cash_step=5, tax=app.till.tax, methods=app.till.methods)
    sale.add(app.products["bread"])
    sale.add(app.products["coffee"])
    sale.pay_exact("Cash", sale.due)
    app.till.complete("supplied", "Alex", sale)
    app.reportShow()
    shop.read("Sales by supplier")
    shop.read("No supplier")
    shop.read(supplier)
    shop.clear()


def test_the_backup_warning_and_screen_fit(shop: Shop, tmp_path: Path) -> None:
    shop.app.till.close()
    till, _ = open_past_setup(tmp_path / "till")
    shop.view.setSource(QUrl())
    shop.view.close()
    shop.app = app = Controller(till)
    shop.view = make_view(app)
    shop.view.show()
    assert till.backups is not None
    try:
        app.start("Alex")
        shop.read("NO BACKUP SET UP")
        header = [words for words in shop.words() if words.at.bottom() <= 56]
        for number, one in enumerate(header):
            assert not one.cut and one.size >= 15, one
            assert not any(one.at.intersects(other.at) for other in header[number + 1 :]), one
        app.hardware = Hardware()
        admin(app, "settings")
        shop.read("Printer, drawer and scale")
        shop.clear()
        shop.tap("Backups")
        assert app.view["screen"] == "backups"
        shop.read("Last good backup: Never")
        shop.clear()
        shop.tap("Choose folder")
        shop.read("Use this folder")
        shop.clear()
        shop.tap("Cancel")
        app.backups._backup_timer.stop()
        till.backups.folder = Path("/media") / ("a long name " * 12) / "napos-backups-3f9a2c"
        till.backups.error = "The backup drive is not connected: " + str(till.backups.folder) + " is not there."
        app.changed.emit()
        shop.read("Change folder")
        shop.read("Back up now")
        shop.clear()
    finally:
        shop.view.setSource(QUrl())
        app.close()
        till.close()


def test_saved_screen_adapts_hero_and_aligns_receipt_columns(shop: Shop) -> None:
    app = shop.app
    long_key = next(iter(app.products))
    original = app.products[long_key]
    app.products[long_key] = replace(
        original,
        name="Artisan Handcrafted Sourdough Country Loaf with Roasted Garlic and Rosemary",
    )

    def visible_by_name(name: str) -> list[QQuickItem]:
        QTest.qWait(30)
        found: list[QQuickItem] = []

        def look(item: QQuickItem) -> None:
            if not item.isVisible():
                return
            if item.objectName() == name:
                found.append(item)
            for child in item.childItems():
                look(child)

        look(shop.view.rootObject())
        return found

    # 1. Invoice sale: hides Change $0.00 and promotes "Invoice recorded"
    app.tap(long_key)
    app.go("pay")
    app.sale.pay_invoice(app.sale.due, "Sample School")
    app._finish_or_stay(0)
    assert app.view["screen"] == "saved"
    assert app.view["saved"]["hasChange"] is False
    shop.read("Invoice recorded")
    assert not any(words.text.startswith("Change ") for words in shop.words())
    labels = visible_by_name("receiptItemLabel")
    prices = visible_by_name("receiptItemPrice")
    assert len(labels) == 1 and len(prices) == 1
    assert prices[0].property("truncated") is False
    assert labels[0].mapToScene(QPoint(int(labels[0].width()), 0)).x() < prices[0].mapToScene(QPoint(0, 0)).x()
    assert any(app.view["saved"]["items"][0]["price"] in line for line in app._last_receipt)
    shop.clear()
    app.newSale()

    # 2. Exact-amount payment (zero change): hides Change $0.00 and promotes "Paid in full"
    app.tap("bread")
    app.go("pay")
    app.quickCash(0)
    app.acceptCash()
    assert app.view["screen"] == "saved"
    assert app.view["saved"]["hasChange"] is False
    shop.read("Paid in full")
    assert not any(words.text.startswith("Change ") for words in shop.words())
    shop.clear()
    app.newSale()

    # 3. Cash sale with change due: shows 60px bold Change hero
    app.tap("bread")
    app.go("pay")
    app.quickCash(2000)
    app.acceptCash()
    assert app.view["screen"] == "saved"
    assert app.view["saved"]["hasChange"] is True
    hero = shop.read("Change " + app.view["saved"]["change"])
    assert hero.size == 60
    assert not any(words.text in ("Paid in full", "Invoice recorded") for words in shop.words())
    shop.clear()


def test_saved_screen_pins_actions_and_scrolls_overflowing_receipt(shop: Shop) -> None:
    app = shop.app
    canvas = QRectF(0, 0, 1024, 768)

    def find_item(name: str) -> QQuickItem:
        QTest.qWait(50)
        found: list[QQuickItem] = []

        def look(item: QQuickItem) -> None:
            if item.objectName() == name:
                found.append(item)
            for child in item.childItems():
                look(child)

        root = shop.view.rootObject()
        assert root is not None
        look(root)
        assert len(found) == 1, (name, len(found))
        return found[0]

    def scene_rect(item: QQuickItem) -> QRectF:
        return item.mapRectToScene(QRectF(0, 0, item.width(), item.height()))

    # 1. Short 1-item sale fits without overflowing or showing idle scroll cues.
    app.tap("bread")
    app.go("pay")
    app.quickCash(0)
    app.acceptCash()
    assert app.view["screen"] == "saved"
    flickable = find_item("savedFlickable")
    thumb = find_item("savedScrollThumb")
    divider = find_item("savedFooterDivider")
    assert flickable.clip() is True
    assert float(flickable.property("contentHeight")) <= float(flickable.property("height"))
    assert not thumb.isVisible()
    assert not divider.isVisible()
    shop.clear()
    app.newSale()

    # 2. Overflowing 6-item cash sale with per-line notes, sale note, customer, alerts, and status message.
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
    assert app.view["saved"]["hasChange"] is True
    assert len(app.view["saved"]["items"]) == 6

    app._saved = {
        **app._saved,
        "canReprint": True,
        "printing": False,
        "printerAlert": "The receipt did not print. The sale is saved.",
        "drawerAlert": "Cash drawer did not open. Check the cable and open with the key.",
    }
    app._emit("Printer offline - reconnect and tap Reprint receipt.")

    flickable = find_item("savedFlickable")
    footer = find_item("savedFooter")
    thumb = find_item("savedScrollThumb")
    divider = find_item("savedFooterDivider")
    message = find_item("savedMessage")
    reprint_btn = shop.button("Reprint receipt")
    new_sale_btn = shop.button("New sale")

    flick_rect = scene_rect(flickable)
    footer_rect = scene_rect(footer)
    reprint_rect = scene_rect(reprint_btn)
    new_sale_rect = scene_rect(new_sale_btn)
    message_rect = scene_rect(message)

    # Actions and status message stay pinned inside the 1024x768 canvas without overlapping.
    assert flick_rect.top() == pytest.approx(56.0)
    assert flick_rect.bottom() <= footer_rect.top()
    assert canvas.contains(footer_rect)
    assert canvas.contains(reprint_rect)
    assert canvas.contains(new_sale_rect)
    assert canvas.contains(message_rect)
    assert not reprint_rect.intersects(new_sale_rect)
    assert reprint_rect.bottom() < message_rect.top()
    assert new_sale_rect.bottom() < message_rect.top()

    # Body overflows, starts at top, and shows both scroll cues.
    content_height = float(flickable.property("contentHeight"))
    viewport_height = float(flickable.property("height"))
    assert content_height > viewport_height
    assert float(flickable.property("contentY")) == pytest.approx(0.0)
    assert thumb.isVisible()
    assert divider.isVisible()
    thumb_y_top = thumb.y()
    shop.tap("Sale down")
    assert float(flickable.property("contentY")) > 0
    shop.tap("Sale up")
    assert float(flickable.property("contentY")) == pytest.approx(0.0)

    # Scrolling to the bottom reveals the sale note, moves the thumb, hides the bottom divider, and keeps footer pinned.
    max_scroll = content_height - viewport_height
    flickable.setProperty("contentY", max_scroll)
    QTest.qWait(50)
    assert float(flickable.property("contentY")) == pytest.approx(max_scroll, abs=1.0)
    assert thumb.y() > thumb_y_top
    assert not divider.isVisible()
    sale_note = find_item("savedSaleNote")
    sale_note_rect = scene_rect(sale_note)
    assert sale_note_rect.top() >= flick_rect.top()
    assert sale_note_rect.bottom() <= flick_rect.bottom()
    assert scene_rect(reprint_btn) == reprint_rect
    assert scene_rect(new_sale_btn) == new_sale_rect
    assert scene_rect(message) == message_rect

    # Changing the saved receipt resets scroll position to the top.
    next_receipt = str(int(app._saved["receipt"]) + 1)
    app._saved = {**app._saved, "receipt": next_receipt}
    app.changed.emit()
    QTest.qWait(50)
    assert float(flickable.property("contentY")) == pytest.approx(0.0, abs=1.0)
    assert divider.isVisible()


def test_drawer_screen_uses_interactive_reason_buttons_and_aligned_footer(shop: Shop) -> None:
    app = shop.app
    app.openDrawer("cash_drop")
    assert not any(words.text == "Pick or type one" for words in shop.words())

    app.drawerReason("Safe drop")
    safe_drop_words = [words for words in shop.words() if words.text == "Safe drop"]
    assert len(safe_drop_words) == 1
    assert shop.button("Safe drop").property("selected") is True
    assert shop.button("Type another reason").property("selected") is False

    app.drawerReason("Armoured courier pickup")
    assert shop.button("Safe drop").property("selected") is False
    custom_btn = shop.button("Armoured courier pickup")
    assert custom_btn.objectName() == "drawerCustomReasonBtn"
    assert custom_btn.property("selected") is True

    app.key("2")
    app.key("0")
    cancel_btn = shop.button("Cancel")
    confirm_btn = shop.button("Record drop $20.00")
    assert cancel_btn.mapToScene(QPoint(0, 0)).y() == confirm_btn.mapToScene(QPoint(0, 0)).y()
    assert cancel_btn.height() == confirm_btn.height() >= 56


def test_devices_screen_fit_rescan_print_progress_and_disabled_reasons(shop: Shop, tmp_path: Path) -> None:
    class DemoHardware(Hardware):
        def printers(self) -> list[str]:
            return ["Counter printer"]

        def ports(self) -> list[str]:
            return ["COM3"]

    shop.app.till.close()
    till, _ = open_past_setup(tmp_path / "till")
    shop.view.setSource(QUrl())
    shop.view.close()
    shop.app = app = Controller(till, hardware=DemoHardware())
    shop.view = make_view(app)
    shop.view.show()
    try:
        app.start("Alex")
        admin(app, "devices")
        # No printer chosen: Print a test slip and Plugged into the printer show inline reasons.
        assert not shop.button("Print a test slip").isEnabled()
        assert not shop.button("Plugged into the printer: no").isEnabled()
        assert shop.button("Rescan").isEnabled()
        reasons = [w for w in shop.words() if w.text == "Choose a receipt printer first"]
        assert len(reasons) == 2 and all(not w.cut for w in reasons), reasons
        shop.clear()

        # Scanning state disables Rescan and switches label to Scanning...
        app._device_scan = object()
        app.changed.emit()
        assert not shop.button("Scanning...").isEnabled()
        shop.clear()
        app._device_scan = None

        # Choosing a printer clears disabled reasons; printing disables Print a test slip with Printing...
        app.nextPrinter()
        assert shop.button("Print a test slip").isEnabled()
        assert shop.button("Plugged into the printer: no").isEnabled()
        app._test_print = object()
        app.changed.emit()
        assert not shop.button("Printing...").isEnabled()
        shop.clear()
        app._test_print = None
        app._emit("Found 1 printer and 1 scale port.")
        shop.clear()
    finally:
        shop.view.setSource(QUrl())
        app.close()
        till.close()


def passcode(shop: Shop) -> None:
    for digit in "1234":
        shop.app.lockKey(digit)
    shop.app.lockOk()
    wait_for_passcode(shop.app)


def sold_on(shop: Shop, card: str = "Debit") -> int:
    app = shop.app
    app.tap("pie")
    app.go("pay")
    app.sale.pay_exact(card, app.sale.due)
    app._finish_or_stay(0)
    number = int(app.view["saved"]["receipt"])
    app.newSale()
    return number


def test_a_payment_is_corrected_from_its_sale_with_the_passcode(shop: Shop) -> None:
    app = shop.app
    number = sold_on(shop)
    shop.admin("refund")
    app.refundOpen(number)
    shop.tap("Correct payment")
    view = app.view["correction"]
    assert app.view["screen"] == "correction" and [p["on"] for p in view["payments"]] == [True]
    assert not view["ready"]
    shop.tap("Cash")
    shop.tap("Wrong button")
    shop.clear()
    shop.tap("Record correction")
    assert app.view["lock"] and app.till.sale_receipt(number).payments[0].method == "Debit"
    passcode(shop)
    assert app.view["correction"]["done"]["title"] == f"Sale {number} is corrected"
    assert app.till.sale_receipt(number).payments[0].method == "Cash"
    shop.clear()
    app.idle()  # left alone, it locks and shows nothing of the sale
    assert app.view["lock"] and app.view["correction"] == {}
    passcode(shop)
    assert app.view["screen"] == "correction" and app.view["correction"]["done"]
    shop.clear()
    shop.tap("Done")
    assert app.view["screen"] == "refund" and app.view["refund"]["paid"].endswith("(corrected)")
    shop.admin("close")
    shop.clear()
    assert app.view["close"]["cashCorrections"] and app.view["close"]["corrections"].startswith("Payments corrected")
    app.go("sell")
    app.go("correction")  # only a sale leads there
    assert app.view["screen"] == "sell"


def test_the_fullest_correction_screen_fits(shop: Shop) -> None:
    app = shop.app
    names = [f"Harbour market card no {number}" for number in range(8)]
    app.till.put_method(replace(app.till.others["Voucher"], active=False))
    for number, name in enumerate(names):
        app.till.put_method(OtherMethod(f"m{number}", name))
    app.sale.methods = app.till.methods
    app.tap("pie")
    app.go("pay")
    for _ in range(5):
        app.sale.pay_exact("Debit", 100)
    app.sale.pay_exact("Credit", app.sale.due)
    app._finish_or_stay(0)
    number = int(app.view["saved"]["receipt"])
    app.newSale()
    shop.admin("refund")
    app.refundOpen(number)
    app.correctionOpen()
    for target in ("Cash", "m0", "Cash"):
        app.correctionPayment(0)
        app.correctionMethod(target)
        app.correctionReason("The terminal shows that it was paid some other way, see slip")
        app.correctionConfirm()
        passcode(shop)
        app.correctionBack()
        app.correctionOpen()
    app.correctionPayment(0)
    app.correctionMethod("Debit")
    app.correctionReason("Wrong button")
    view = app.view["correction"]
    assert view["pages"] == 2 and len(view["targets"]) == 10 and len(view["history"]) == 3 and view["ready"]
    shop.clear()
    app.correctionTurn(1)
    assert len(app.view["correction"]["payments"]) == 2
    shop.clear()


def test_single_pager_correction_screens_fit(shop: Shop) -> None:
    app = shop.app
    names = [f"Harbour market card no {number}" for number in range(8)]
    app.till.put_method(replace(app.till.others["Voucher"], active=False))
    for number, name in enumerate(names):
        app.till.put_method(OtherMethod(f"m{number}", name))
    app.sale.methods = app.till.methods
    long_reason = "The terminal shows that it was paid some other way, see slip"

    # Case 1: payment pager only (pages=2, historyPages=1) with 24-char methods and 3 history rows.
    app.tap("pie")
    app.go("pay")
    for _ in range(5):
        app.sale.pay_exact("Debit", 100)
    app.sale.pay_exact("Credit", app.sale.due)
    app._finish_or_stay(0)
    sale_one = int(app.view["saved"]["receipt"])
    app.newSale()
    shop.admin("refund")
    app.refundOpen(sale_one)
    app.correctionOpen()
    for target in ("m0", "m1", "m2"):
        app.correctionPayment(0)
        app.correctionMethod(target)
        app.correctionReason(long_reason)
        app.correctionConfirm()
        passcode(shop)
        app.correctionBack()
        app.correctionOpen()
    app.correctionPayment(0)
    app.correctionMethod("m3")
    app.correctionReason("Wrong button")
    view = app.view["correction"]
    assert view["pages"] == 2 and view["historyPages"] == 1 and len(view["history"]) == 3 and view["ready"]
    shop.clear()
    app.correctionTurn(1)
    assert len(app.view["correction"]["payments"]) == 2
    shop.clear()

    # Case 2: history pager only (pages=1, historyPages=2) with 4 payments and 4 history rows.
    app.go("sell")
    app.tap("pie")
    app.go("pay")
    for _ in range(3):
        app.sale.pay_exact("Debit", 100)
    app.sale.pay_exact("Credit", app.sale.due)
    app._finish_or_stay(0)
    sale_two = int(app.view["saved"]["receipt"])
    app.newSale()
    shop.admin("refund")
    app.refundOpen(sale_two)
    app.correctionOpen()
    for target in ("m0", "m1", "m2", "m3"):
        app.correctionPayment(0)
        app.correctionMethod(target)
        app.correctionReason(long_reason)
        app.correctionConfirm()
        passcode(shop)
        app.correctionBack()
        app.correctionOpen()
    app.correctionPayment(0)
    app.correctionMethod("m0")
    app.correctionReason("Wrong button")
    view = app.view["correction"]
    assert view["pages"] == 1 and view["historyPages"] == 2 and len(view["history"]) == 3 and view["ready"]
    shop.clear()
    app.correctionHistoryTurn(1)
    assert len(app.view["correction"]["history"]) == 1
    shop.clear()


def test_a_close_with_corrections_and_invoice_cash_fits(shop: Shop) -> None:
    app = shop.app
    number = sold_on(shop)
    app.tap("pie")
    app.go("pay")
    app.sale.pay_invoice(app.sale.due, "Ash")
    app._finish_or_stay(0)
    service = InvoiceService(app.till, app.sale.cash_step)
    invoice = service.book.invoice(app.view["saved"]["receipt"])
    assert service.mark_paid("w", invoice, "Cash", "", "Alex", "1234", 0.0)[0]
    app.newSale()
    shop.admin("refund")
    app.refundOpen(number)
    app.correctionOpen()
    app.correctionMethod("Cash")
    app.correctionReason("Wrong button")
    app.correctionConfirm()
    passcode(shop)
    close = shop.admin("close")
    shop.clear()
    shop.press(str(int(close["expected"].lstrip("$").replace(",", "").replace(".", ""))))
    app.saveCount()
    app.finishDay()
    if app.view["close"].get("confirming"):
        app.confirmClose()
    assert app.view["screen"] == "close_done" and app.view["closeDone"]["cashCorrections"]
    assert any(line.startswith("Cash corrections") for line in app._last_z_report)
    shop.clear()
    live = app.view["closeDone"]
    app.closeDone()
    shop.admin("reports")
    assert app._open_close_history(1) == ""
    again = app.view["closeDone"] if app._emit() is None else {}
    for key in ("cashCorrections", "corrections", "expected"):
        assert again[key] == live[key]


def test_every_corrected_way_can_be_read_at_the_close(shop: Shop) -> None:
    app = shop.app
    old = sold_on(shop)
    day = DayCloseService(app.till)
    day.save_count(0, 0)
    day.finish("Admin", 0, False)
    names = [f"Harbour market card no {number}" for number in range(8)]
    app.till.put_method(replace(app.till.others["Voucher"], active=False))
    for number, name in enumerate(names):
        app.till.put_method(OtherMethod(f"m{number}", name))
    app.sale.methods = app.till.methods
    sales = []
    for way in [f"m{number}" for number in range(8)] + ["Debit", "Credit"]:
        app.tap("pie")
        app.go("pay")
        if way.startswith("m"):
            app.sale.pay_other(way, app.sale.due)
        else:
            app.sale.pay_exact(way, app.sale.due)
        app._finish_or_stay(0)
        sales.append(int(app.view["saved"]["receipt"]))
        app.newSale()
    book = CorrectionStore(app.till.store)
    for number in [old, *sales]:  # every way but cash loses what cash gains, one of them for a closed day
        book.correct(f"r{number}", number, book.standing(number)[0], "Cash", "Wrong button", "Alex", "Admin")
    app.till.saved()

    def read_the_list() -> None:
        shop.tap("Payments corrected\nincl. closed days")
        for name in ["Cash", "Debit", "Credit", *names]:
            shop.read(name)
        assert any(words.text.startswith("Cash +$") and "closed days" in words.text for words in shop.words())
        shop.clear()
        shop.tap("Close list")
        shop.clear()

    close = shop.admin("close")
    app._emit("A message that the close screen is showing.")
    shop.read("A message that the close screen is showing.")
    read_the_list()
    shop.read("A message that the close screen is showing.")
    shop.press(close["expected"].lstrip("$").replace(",", "").replace(".", ""))
    app.saveCount()
    app.finishDay()
    if app.view["close"].get("confirming"):
        app.confirmClose()
    assert app.view["screen"] == "close_done"
    read_the_list()
    app.closeDone()
    shop.admin("reports")
    assert app._open_close_history(2) == ""
    app._emit()
    read_the_list()


def test_the_corrections_button_and_a_backup_warning_share_the_header(shop: Shop, tmp_path: Path) -> None:
    shop.app.till.close()
    till, _ = open_past_setup(tmp_path / "till")
    shop.view.setSource(QUrl())
    shop.view.close()
    shop.app = app = Controller(till)
    shop.view = make_view(app)
    shop.view.show()

    def header() -> None:
        shop.read("NO BACKUP SET UP")
        shop.read("Payments corrected\nincl. closed days")
        words = [words for words in shop.words() if words.at.bottom() <= 56]
        for number, one in enumerate(words):
            assert not one.cut and one.size >= 15, one
            assert not any(one.at.intersects(other.at) for other in words[number + 1 :]), one

    def corrected_day() -> None:
        old = sold_on(shop)
        day = DayCloseService(till)
        day.save_count(0, 0)
        day.finish("Admin", 0, False)
        book = CorrectionStore(till.store)
        for number in (old, sold_on(shop)):
            book.correct(f"r{number}", number, book.standing(number)[0], "Cash", "Wrong button", "Alex", "Admin")
        till.saved()

    try:
        app.start("Alex")
        corrected_day()
        admin(app, "close")
        close = app.view["close"]
        header()
        shop.press(close["expected"].lstrip("$").replace(",", "").replace(".", ""))
        app.saveCount()
        app.finishDay()
        if app.view["close"].get("confirming"):
            app.confirmClose()
        header()
        app.closeDone()
        app.go("sell")
        admin(app, "reports")
        assert app._open_close_history(2) == ""
        app._emit()
        header()
    finally:
        shop.view.setSource(QUrl())
        app.close()
        till.close()


def test_backup_header_shortcuts_chooser_busy_and_error_message(
    shop: Shop, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading
    from typing import Any

    from napos.services import backups
    from napos.ui.state import Good

    shop.app.till.close()
    till, _ = open_past_setup(tmp_path / "till")
    shop.view.setSource(QUrl())
    shop.view.close()
    shop.app = app = Controller(till)
    shop.view = make_view(app)
    shop.view.show()
    assert till.backups is not None
    try:
        # 1. Tapping NO BACKUP SET UP while locked prompts for admin passcode and opens backups.
        app.start("Alex")

        def open_from_the_warning() -> None:
            shop.tap("NO BACKUP SET UP")
            assert app.view["lock"]["title"]
            while app.view["lock"]:
                for digit in "1234":
                    app.lockKey(digit)
                app.lockOk()
                wait_for_passcode(app)
            assert app.view["screen"] == "backups"

        open_from_the_warning()

        # 2. BackupScreen header shows its way back and Exit admin without overlap, and Back goes to Settings.
        header = [words for words in shop.words() if words.at.bottom() <= 56]
        for number, one in enumerate(header):
            assert not one.cut and one.size >= 15, one
            assert not any(one.at.intersects(other.at) for other in header[number + 1 :]), one
        shop.read("\u2039 Settings")
        shop.read("Exit admin")
        shop.tap("\u2039 Settings")
        assert app.view["screen"] == "settings"

        # 3. Tapping NO BACKUP SET UP while already elevated jumps straight to backups.
        shop.tap("NO BACKUP SET UP")
        assert app.view["screen"] == "backups" and not app.view["lock"]

        # 4. Chooser shows Look again, Checking folder... while busy, and keeps Cancel enabled.
        released = threading.Event()
        real_prepare = backups.prepare

        def slow_prepare(*arguments: Any) -> Path:
            released.wait()  # rule20-signal: set in finally
            return real_prepare(*arguments)

        monkeypatch.setattr(backups, "prepare", slow_prepare)
        shop.tap("Choose folder")
        shop.read("Use this folder")
        shop.read("Look again")
        shop.read("Cancel")
        shop.clear()
        try:
            shop.tap("Use this folder")
            shop.read("Checking folder...")
            assert shop.button("Cancel").isEnabled()
            shop.tap("Cancel")
            assert app.view["screen"] == "backups"
            assert not app.view["backups"]["choosing"]

            # A folder that never answers must not hold anyone on this screen.
            for way_out, screens in (("\u2039 Backups", ("backups",)), ("Exit admin", ("start", "sell"))):
                shop.clear()
                shop.tap("Choose folder")
                shop.tap("Use this folder")
                shop.read("Checking folder...")
                assert shop.button(way_out).isEnabled()
                shop.tap(way_out)
                assert app.view["screen"] in screens
                if screens == ("backups",):
                    assert not app.view["backups"]["choosing"]
        finally:
            released.set()
        open_from_the_warning()

        # 5. Positive v.message is hidden when screen.b.error is non-empty.
        app.backups._backup_timer.stop()
        till.backups.error = "The backup drive is not connected."
        app._emit(Good("Backup folder chosen."))
        shop.read("Last error: The backup drive is not connected.")
        assert not any(w.text == "Backup folder chosen." for w in shop.words())

        # 6. A fresh day close ends with Done: the warning is not a way out of it.
        app.go("close")
        shop.press(app.view["close"]["expected"].lstrip("$").replace(",", "").replace(".", ""))
        app.saveCount()
        app.finishDay()
        if app.view["close"].get("confirming"):
            app.confirmClose()
        assert app.view["screen"] == "close_done"
        shop.clear()
        shop.tap("NO BACKUP SET UP")
        assert app.view["screen"] == "close_done"
        app.closeDone()

        # 7. Nor is it one during a card payment, and Backups stays refused.
        app.start("Alex")
        assert app.view["screen"] == "sell"
        app.tap("coffee")
        app.go("pay")
        app.payMode("others")
        app.paying.stageCard("Debit")
        app.paying.startCard()
        assert app.sale.pending
        shop.clear()
        shop.tap("NO BACKUP SET UP")
        assert app.view["screen"] == "pay" and not app.view["message"] and not app.view["lock"]
        app.go("backups")
        assert app.view["screen"] == "pay"
        assert app.view["message"] == "Settle the card payment first."
    finally:
        shop.view.setSource(QUrl())
        app.close()
        till.close()


def test_correction_entry_guard_back_preservation_reason_editing_and_paged_history(shop: Shop) -> None:
    app = shop.app
    # 1. Refunded sale: Correct payment stays visible, disabled, with inline reason.
    refunded_sale = sold_on(shop)
    quantities = [line.quantity for line in app.till.past_sale(refunded_sale).lines]
    (quote,) = app.till.quotes(refunded_sale, quantities, False)
    app.till.refund("ref-1", refunded_sale, "Alex", "Changed their mind", quote, frozenset(), False)

    # 2. Invoice-only sale: disabled with Use Invoices screen.
    app.tap("pie")
    app.go("pay")
    app.sale.pay_invoice(app.sale.due, "Maple Hall")
    app._finish_or_stay(0)
    invoice_sale = int(app.view["saved"]["receipt"])
    app.newSale()

    # 3. Voucher-only sale: disabled with Cannot be corrected.
    app.till.set_eligible(["pie"], "Voucher", True)
    app.tap("pie")
    app.go("pay")
    while app.sale.due > 0:
        app.sale.pay_other("Voucher", 500, admin=True)
    app._finish_or_stay(0)
    voucher_sale = int(app.view["saved"]["receipt"])
    app.newSale()

    # 4. Correctable sale with a counted product (so restock toggle is available).
    counted = replace(app.till.products["pie"], stock=10)
    app.till.put_product(counted)
    normal_sale = sold_on(shop)

    shop.admin("refund")

    for number, expected_reason in (
        (refunded_sale, "Sale has a refund"),
        (invoice_sale, "Use Invoices screen"),
        (voucher_sale, "Cannot be corrected"),
    ):
        app.refundOpen(number)
        r = app.view["refund"]
        assert r["showCorrect"] is True
        assert r["canCorrect"] is False
        assert r["correctReason"] == expected_reason
        shop.read(expected_reason)
        shop.clear()
        app.refundBack()

    # Payment buttons on CorrectionScreen are disabled when problem is set (defensive check).
    app.refundOpen(refunded_sale)
    app.correctionOpen()
    assert app.view["correction"]["problem"]
    assert all(not p["enabled"] for p in app.view["correction"]["payments"])
    app.correctionBack()
    app.refundBack()

    # 5. Back without saving preserves in-progress refund selections.
    app.refundOpen(normal_sale)
    assert app.view["refund"]["canCorrect"] is True
    assert app.view["refund"]["correctReason"] == ""
    app.refundStep(0, 1)
    app.refundRestock(0)
    app.refundReason("Damaged or spoiled")
    before = app.view["refund"]
    assert before["rows"][0]["back"] == "1"
    assert before["rows"][0]["restock"] is True
    assert before["reason"] == "Damaged or spoiled"

    app.correctionOpen()
    # 6. Custom reason pre-fill and blank validation.
    app.correctionMethod("Cash")
    app.correctionTypeReason()
    assert app.view["naming"]["text"] == ""
    for ch in "Customer switched to debit card":
        app.nameKey(ch)
    app.nameOk()
    assert app.view["correction"]["reason"] == "Customer switched to debit card"

    # Reopening pre-fills the custom reason.
    app.correctionTypeReason()
    assert app.view["naming"]["text"] == "Customer switched to debit card"
    # Clearing and pressing OK keeps NameScreen open with "Type a reason." in red.
    app.nameClear()
    app.nameOk()
    assert app.view["naming"]["message"] == "Type a reason."
    # Cancelling leaves previous custom reason intact.
    app.nameCancel()
    assert app.view["correction"]["reason"] == "Customer switched to debit card"

    # Returning via The sale without saving preserves RefundDesk state.
    app.correctionBack()
    assert app.view["screen"] == "refund"
    after = app.view["refund"]
    assert after["rows"][0]["back"] == "1"
    assert after["rows"][0]["restock"] is True
    assert after["reason"] == "Damaged or spoiled"

    # 7. Recording 4 corrections shows paged history (Page 1 of 2 / Page 2 of 2) and (corrected) badge in Sales list.
    app.correctionOpen()
    for target in ("Cash", "Credit", "Debit", "Cash"):
        app.correctionMethod(target)
        app.correctionReason("Wrong button")
        app.correctionConfirm()
        passcode(shop)
        app.correctionBack()
        # After saving, RefundDesk reloads the sale (selections reset).
        assert app.view["refund"]["rows"][0]["back"] == "0"
        app.correctionOpen()

    c = app.view["correction"]
    assert c["historyPage"] == 0 and c["historyPages"] == 2 and len(c["history"]) == 3
    shop.read("Page 1 of 2")
    shop.clear()
    app.correctionHistoryTurn(1)
    c2 = app.view["correction"]
    assert c2["historyPage"] == 1 and len(c2["history"]) == 1
    shop.read("Page 2 of 2")
    shop.clear()

    # Back to Sales list -> corrected sale has (corrected) badge.
    app.correctionBack()
    app.refundBack()
    sales = {row["number"]: row for row in app.view["refund"]["sales"]}
    assert sales[normal_sale]["corrected"] is True
    assert sales[invoice_sale]["corrected"] is False
    assert any("(corrected)" in w.text for w in shop.words())
    shop.clear()


def test_day_close_corrections_list_switches_between_totals_and_paged_by_sale(shop: Shop) -> None:
    app = shop.app
    sales = [sold_on(shop) for _ in range(7)]
    book = CorrectionStore(app.till.store)
    for idx, number in enumerate(sales):
        book.correct(
            f"close-corr-{idx}",
            number,
            book.standing(number)[0],
            "Cash",
            f"Reason number {idx + 1}",
            "Alex",
            "Admin",
        )
    app.till.saved()

    def check_overlay() -> None:
        shop.tap("Payments corrected")
        shop.read("Totals")
        shop.read("By sale")
        shop.read("Cash")
        shop.clear()
        shop.tap("By sale")
        shop.read("Page 1 of 2")
        assert any(w.text.startswith(f"Sale {sales[-1]}  \u00b7  ") for w in shop.words())
        shop.read("Reason number 7")
        assert any(w.text == "By Alex, allowed by Admin" for w in shop.words())
        shop.clear()
        shop.tap("Next")
        shop.read("Page 2 of 2")
        assert any(w.text.startswith(f"Sale {sales[0]}  \u00b7  ") for w in shop.words())
        shop.read("Reason number 1")
        shop.clear()
        shop.tap("Totals")
        shop.read("Cash")
        shop.clear()
        shop.tap("Close list")
        shop.clear()

    close = shop.admin("close")
    check_overlay()
    shop.press(close["expected"].lstrip("$").replace(",", "").replace(".", ""))
    app.saveCount()
    app.finishDay()
    if app.view["close"].get("confirming"):
        app.confirmClose()
    assert app.view["screen"] == "close_done"
    check_overlay()
    app.closeDone()
    shop.admin("reports")
    assert app._open_close_history(1) == ""
    app._emit()
    check_overlay()


def test_groups_are_made_and_changed_by_tapping_and_everything_fits(shop: Shop) -> None:
    app = shop.app
    long = "Hand poured seasonal candle, large size"
    app.till.put_product(replace(app.products["bread"], name=long, group_name="Winter gift range for the window"))
    shop.admin("admin")
    shop.tap("Groups")
    shop.clear()
    shop.tap("Winter gift range for the window")
    shop.clear()
    shop.read(long)
    QTest.qWait(QGuiApplication.styleHints().mouseDoubleClickInterval())  # the editor ignores a double tap's second
    shop.tap("Coffee")
    assert app.products["coffee"].group_name == "Winter gift range for the window"
    shop.clear()
    shop.tap("Remove group")
    shop.clear()
    shop.tap("Keep it")
    shop.tap("Done")
    shop.tap("Cancel")
    app.go("sell")
    app.tap("__group__:Winter gift range for the window")
    shop.read(long)  # whole, on its choice
    shop.clear()


def test_a_group_that_cannot_be_saved_is_said_on_the_panel(shop: Shop, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args: object, **kwargs: object) -> None:
        raise OSError(28, "No space left on device")

    app = shop.app
    app.till.put_product(replace(app.products["bread"], group_name="Gifts"))
    shop.admin("admin")
    monkeypatch.setattr(app.till.store, "import_products", refuse)
    for panel in ("Groups", "Gifts"):
        shop.tap(panel)
    QTest.qWait(QGuiApplication.styleHints().mouseDoubleClickInterval())  # the editor ignores a double tap's second
    shop.tap("Coffee")
    shop.read(app.view["message"])
    shop.clear()
    shop.tap("Done")
    shop.tap("Cancel")
    app.pick("coffee")
    shop.tap("Group: none")
    shop.tap("Gifts")
    shop.read(app.view["message"])
    shop.clear()


def _assert_btn_note_clearance(btn: QQuickItem) -> None:
    """Assert visible clearance between a Btn's main label, secondary note, and bottom bevel edge."""
    label = btn.findChild(QQuickItem, "btnLabel")
    note = btn.findChild(QQuickItem, "btnNote")
    edge = btn.findChild(QQuickItem, "btnEdge")
    assert label is not None and note is not None and edge is not None
    assert label.isVisible() and note.isVisible() and edge.isVisible()
    assert not bool(label.property("truncated")), label.property("text")
    assert not bool(note.property("truncated")), note.property("text")
    label_rect = label.mapRectToScene(QRectF(0, 0, label.width(), label.height()))
    note_rect = note.mapRectToScene(QRectF(0, 0, note.width(), note.height()))
    edge_rect = edge.mapRectToScene(QRectF(0, 0, edge.width(), edge.height()))
    assert label_rect.bottom() < note_rect.top(), (label_rect, note_rect)
    assert note_rect.bottom() < edge_rect.top(), (note_rect, edge_rect)


def test_button_note_spacing_and_overlay_footer_layouts(shop: Shop) -> None:
    app = shop.app
    long_group = "Artisanal Seasonal Holiday Bakery and Specialty Pastry Selection"
    wrapped_name = "Deep dish apple and blackcurrant family pie, extra large"
    app.till.put_product(replace(app.products["cheese"], tare=150))
    app.till.put_product(replace(app.products["bread"], group_name=long_group))
    app.till.put_product(replace(app.products["pie"], name=wrapped_name, group_name=long_group))

    # 48px Cart buttons with note (weighed net/tare + sale note)
    app.tap("cheese")
    app.useManualWeight()
    shop.press("0.57")
    app.acceptEntry()
    app.editSaleNote()
    shop.write("call customer")
    shop.clear()
    _assert_btn_note_clearance(shop.button("0.42 kg net"))
    _assert_btn_note_clearance(shop.button("Sale note"))

    # SellScreen 2-option group: barcode hint sits directly below the option cards, not at y: 656
    app.tap(f"__group__:{long_group}")
    shop.clear()
    hint = shop.read("Or scan its barcode to add it directly.")
    assert hint.at.top() < 320, hint.at
    assert hint.at.right() <= 608, hint.at
    app.closeSizes()

    # 48px CloseScreen denomination buttons with note
    shop.admin("close")
    app.setCloseMode("denominations")
    app.stepDenomination(2000, 3)
    shop.clear()
    _assert_btn_note_clearance(shop.button("$20 \u00d7 3"))

    # 54px AdminScreen rows with note + ChoicePicker left-aligned footer
    app.go("admin")
    app.pick("bread")
    shop.clear()
    _assert_btn_note_clearance(shop.button("Bread loaf"))
    app.openPicker("category")
    shop.clear()
    new_cat = shop.button("New category")
    new_cat_rect = new_cat.mapRectToScene(QRectF(0, 0, new_cat.width(), new_cat.height()))
    assert new_cat_rect.left() == 8

    # GroupEditor: 64px header (primary Done >= 64px), eliding name + non-eliding count,
    # 64px tile note clearance, left-docked helper when Pager is hidden, and Keep it at exact Remove group coordinates
    app.openPicker("groups")
    app.choose(long_group)
    shop.clear()
    root = shop.view.rootObject()
    assert root is not None
    assert shop.button("Search").height() == 64
    assert shop.button("Done").height() == 64
    heading_name = root.findChild(QQuickItem, "groupHeadingName")
    heading_count = root.findChild(QQuickItem, "groupHeadingCount")
    assert heading_name is not None and heading_count is not None
    assert bool(heading_name.property("truncated"))
    assert not bool(heading_count.property("truncated"))
    assert heading_count.property("text") == "2 products"
    _assert_btn_note_clearance(shop.button(wrapped_name))
    helper = root.findChild(QQuickItem, "groupHelperLabel")
    assert helper is not None
    helper_rect = helper.mapRectToScene(QRectF(0, 0, helper.width(), helper.height()))
    assert helper_rect.left() == 8

    remove_btn = shop.button("Remove group")
    remove_rect = remove_btn.mapRectToScene(QRectF(0, 0, remove_btn.width(), remove_btn.height()))
    shop.tap("Remove group")
    keep_btn = shop.button("Keep it")
    keep_rect = keep_btn.mapRectToScene(QRectF(0, 0, keep_btn.width(), keep_btn.height()))
    assert keep_rect == remove_rect
    shop.tap("Keep it")

    # With >21 products so Pager is visible, helper shifts beside Pager at x: 620
    for idx in range(25):
        app.till.put_product(replace(app.products["cookie"], key=f"extra-{idx}", name=f"Extra item {idx}", barcode=""))
    app.closeGroup()
    app.choose(long_group)
    QTest.qWait(50)
    helper_paged = helper.mapRectToScene(QRectF(0, 0, helper.width(), helper.height()))
    assert helper_paged.left() == 620
    shop.clear()
