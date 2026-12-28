"""UI and end-to-end screen tests for Exchange mode in RefundScreen.qml."""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator, Sequence

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_BACKEND", "software")

from PySide6.QtCore import QRectF, QUrl, qInstallMessageHandler
from PySide6.QtGui import QGuiApplication
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest
from ui_helpers import admin

from napos.devices.printer import ReceiptPrinter
from napos.domain.money import ONE
from napos.domain.sale import Product
from napos.ui.controller import Controller
from napos.ui.window import make_view

MESSAGES: list[str] = []


@pytest.fixture(scope="module")
def app_qt() -> QGuiApplication:
    existing = QGuiApplication.instance()
    if isinstance(existing, QGuiApplication):
        return existing
    return QGuiApplication([])


@pytest.fixture
def screen(app_qt: QGuiApplication) -> Iterator[tuple[Controller, object]]:
    MESSAGES.clear()
    previous = qInstallMessageHandler(lambda _t, _c, msg: MESSAGES.append(msg))
    controller = Controller()
    view = make_view(controller)
    view.show()
    QTest.qWait(50)
    try:
        yield controller, view
    finally:
        view.setSource(QUrl())
        view.close()
        app_qt.processEvents()
        qInstallMessageHandler(previous)
        qml_errors = [m for m in MESSAGES if ".qml" in m]
        assert not qml_errors, qml_errors


class CapturingPrinter(ReceiptPrinter):
    def __init__(self) -> None:
        self.printed: list[tuple[tuple[str, ...], bool]] = []

    def print_receipt(self, lines: Sequence[str], *, reprint: bool = False) -> None:
        self.printed.append((tuple(lines), reprint))


def _visible_text_rects(root: QQuickItem) -> list[tuple[str, QRectF, bool]]:
    found: list[tuple[str, QRectF, bool]] = []

    def walk(item: QQuickItem) -> None:
        if not item.isVisible() or item.opacity() <= 0:
            return
        text = item.property("text")
        if isinstance(text, str) and text.strip():
            rect = item.mapRectToScene(QRectF(0, 0, item.width(), item.height()))
            truncated = bool(item.property("truncated"))
            found.append((text, rect, truncated))
        for child in item.childItems():
            walk(child)

    walk(root)
    return found


def _wait_until(predicate: Callable[[], bool], timeout_ms: int = 5000) -> None:
    elapsed = 0
    while not predicate() and elapsed < timeout_ms:
        QTest.qWait(20)
        elapsed += 20
    assert predicate()


def _assert_no_clip_or_out_of_bounds(view: object) -> None:
    QTest.qWait(50)
    root = view.rootObject()  # type: ignore[attr-defined]
    assert root is not None
    items = _visible_text_rects(root)
    assert items
    for text, rect, truncated in items:
        assert not truncated, f"Truncated text: {text!r}"
        assert rect.left() >= -1 and rect.right() <= 1025, f"Out of horizontal bounds: {text!r} at {rect}"
        assert rect.top() >= -1 and rect.bottom() <= 769, f"Out of vertical bounds: {text!r} at {rect}"


def test_exchange_mode_full_ui_flow_scan_browse_and_reprint(screen: tuple[Controller, object]) -> None:
    app, view = screen
    app.start("Alex")
    printer = CapturingPrinter()
    app.printer = printer

    p_m = Product("crew_m", "Merino Crewneck (M)", 4800, "Apparel", stock=5 * ONE, barcode="880011223344", code="CRM")
    p_l = Product("crew_l", "Merino Crewneck (L)", 6000, "Apparel", stock=5 * ONE, barcode="880011223355", code="CRL")
    p_s = Product("crew_s", "Merino Crewneck (S)", 4800, "Apparel", stock=5 * ONE, barcode="880011223366", code="CRS")
    for p in (p_m, p_l, p_s):
        app.till.put_product(p)

    # Make an initial sale of crew_m paid by Debit.
    app.tap("crew_m")
    app.go("pay")
    app.payMode("card")
    app.cardResult("approved")
    _wait_until(lambda: not app.view["saved"].get("printing"))
    receipt = app.view["saved"]["receipt"]
    app.newSale()
    printer.printed.clear()

    # Open the sale in RefundScreen and switch to Exchange mode.
    admin(app, "refund")
    app.refundOpen(receipt)
    assert app.view["refund"]["flow"] == "refund"

    app.refundSetFlow("exchange")
    assert app.view["refund"]["flow"] == "exchange"
    assert app.view["refund"]["title"] == f"Exchange  \u00b7  sale {receipt}"

    # Select returned line and toggle restock.
    app.refundLineAll(0)
    app.refundRestock(0)

    # Scan replacement barcode (crew_l, $60.00 -> +$12.00 net balance to collect).
    app._on_scan("880011223355")
    rview = app.view["refund"]
    assert rview["returnCredit"] == "-$48.00"
    assert rview["replacementTotal"] == "$60.00"
    assert rview["netBalance"] == 1200
    assert rview["netLabel"] == "Net balance to collect"
    assert rview["netDisplay"] == "$12.00"

    # Choose Debit and reason, verify layout has zero clipping or out-of-bounds text.
    app.exchangePayMethod("Debit")
    app.refundReason("Changed their mind")
    assert app.view["refund"]["ready"] is True
    _assert_no_clip_or_out_of_bounds(view)

    # Test inline browse picker opens and closes cleanly.
    app.exchangeBrowse(True)
    assert app.view["refund"]["browsing"] is True
    _assert_no_clip_or_out_of_bounds(view)
    app.exchangeBrowse(False)
    assert app.view["refund"]["browsing"] is False

    # Review exchange and verify layout.
    app.refundReview()
    assert app.view["refund"]["mode"] == "review"
    _assert_no_clip_or_out_of_bounds(view)

    # Confirm exchange -> prints unified exchange receipt automatically.
    app.refundConfirm()
    _wait_until(lambda: len(printer.printed) == 1 and not app.view["refund"]["printing"])
    done_view = app.view["refund"]
    assert done_view["mode"] == "done"
    assert done_view["flow"] == "exchange"
    assert done_view["collected"] == "$12.00 by Debit"
    _assert_no_clip_or_out_of_bounds(view)

    printed_text = "\n".join(printer.printed[0][0])
    assert "Merino Crewneck (M)" in printed_text
    assert "Merino Crewneck (L)" in printed_text
    assert "Net balance collected  $12.00" in printed_text

    # Reprint from done screen.
    app.refundReprint()
    _wait_until(lambda: len(printer.printed) == 2 and not app.view["refund"]["printing"])
    assert printer.printed[1][1] is True

    # Stock reloaded on controller products.
    assert app.products["crew_m"].stock == 5 * ONE
    assert app.products["crew_l"].stock == 4 * ONE


def test_even_exchange_screen_flow_and_search_by_short_code(screen: tuple[Controller, object]) -> None:
    app, view = screen
    app.start("Alex")
    p_m = Product("tee_m", "Cotton Tee (M)", 2500, "Apparel", stock=4 * ONE, code="TM")
    p_l = Product("tee_l", "Cotton Tee (L)", 2500, "Apparel", stock=4 * ONE, code="TL")
    app.till.put_product(p_m)
    app.till.put_product(p_l)

    app.tap("tee_m")
    app.go("pay")
    app.payMode("card")
    app.cardResult("approved")
    receipt = app.view["saved"]["receipt"]
    app.newSale()

    admin(app, "refund")
    app.refundOpen(receipt)
    app.refundSetFlow("exchange")
    app.refundLineAll(0)
    app.refundRestock(0)

    # Use exchangeSearch with exact short code -> adds immediately!
    app.exchangeSearch()
    assert app.view["naming"]["title"] == "Find replacement item"
    for ch in "TL":
        app.nameKey(ch)
    app.nameOk()

    rview = app.view["refund"]
    assert rview["netBalance"] == 0
    assert rview["netLabel"] == "Even exchange"
    app.refundReason("Changed their mind")
    app.refundReview()
    app.refundConfirm()

    done = app.view["refund"]
    assert done["mode"] == "done"
    assert done["evenExchange"] is True
    assert done["openByKey"] is False
    _assert_no_clip_or_out_of_bounds(view)
