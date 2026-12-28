"""Notes, the customer and tax exemption on one basket."""

from __future__ import annotations

from typing import Any, cast

from PySide6.QtGui import QGuiApplication
from ui_helpers import ScreenHarness, enter

from napos.domain.tax import TaxRate, TaxSettings
from napos.services.customers import CustomerService
from napos.ui.controller import Controller, demo_till

SAID = ("note", "customer_name", "tax_exempt", "tax_exempt_reason", "tax_exempt_by")


def _view(app: Controller) -> dict[str, Any]:
    return cast(dict[str, Any], app.view)


def _exempt_basket_with_a_note_and_a_customer() -> Controller:
    till = demo_till()
    till.set_tax(TaxSettings(enabled=True, included=False, rates=(TaxRate("std", "Sales tax", 1000),), default="std"))
    app = Controller(till)
    hannah = CustomerService(till).create("Hannah Brooks")
    app.start("Alex")
    app.tap("coffee")
    app.openSellCustomer()
    app.sellCustomerPick(hannah.id)
    app.editSaleNote()
    for letter in "Gate":
        app.nameKey(letter)
    app.nameOk()
    app.openTaxExempt()
    enter(app)
    app.applyTaxExempt()
    assert app.sale.tax_exempt and app.sale.note and app.sale.customer_name
    return app


def _said(app: Controller) -> list[Any]:
    return [getattr(app.sale, name) for name in SAID]


def test_undo_brings_tax_note_and_customer_back_together_after_the_last_line_goes() -> None:
    app = _exempt_basket_with_a_note_and_a_customer()
    before = _said(app)
    app.remove(0)
    assert _said(app) == ["", "", False, "", ""]
    app.undo()
    assert _said(app) == before


def test_undo_brings_tax_note_and_customer_back_together_after_clear() -> None:
    app = _exempt_basket_with_a_note_and_a_customer()
    before = _said(app)
    app.clear()
    app.clear()
    assert _said(app) == ["", "", False, "", ""]
    app.undo()
    assert _said(app) == before


def test_a_held_basket_keeps_tax_note_and_customer() -> None:
    app = _exempt_basket_with_a_note_and_a_customer()
    before = _said(app)
    app.holdCart()
    assert _said(app) == ["", "", False, "", ""]
    app.toggleParked()
    app.resumeParked(int(_view(app)["parked"][0]["id"]))
    assert _said(app) == before


def test_tax_an_admin_put_back_is_not_taken_off_again_by_undo() -> None:
    app = _exempt_basket_with_a_note_and_a_customer()
    app.openTaxExempt()
    enter(app)
    app.clearTaxExempt()
    assert not app.sale.tax_exempt
    assert not _view(app)["canUndo"]
    app.undo()
    assert not app.sale.tax_exempt


def test_the_sell_screen_header_and_footer_fit_with_all_of_it(qt_app: QGuiApplication, qt_messages: list[str]) -> None:
    assert qt_app
    app = _exempt_basket_with_a_note_and_a_customer()
    shop = ScreenHarness(app, messages=qt_messages)
    try:
        for word in ("Sale note", "Search", "Custom amount", "Scan a barcode or tap an item"):
            shop.read(word)
        for word in shop.words():
            assert word.at.right() <= 1024 and word.at.bottom() <= 768, word
            if word.at.top() >= 580:
                assert not word.cut, word
    finally:
        shop.close()
