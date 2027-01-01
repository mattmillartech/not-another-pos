"""Tests for reversal button styling, setup validation feedback, report export overlay/breadcrumbs, and payout review paging."""

from __future__ import annotations

import itertools
import threading
from pathlib import Path

import pytest
from PySide6.QtCore import QPoint, QRectF
from PySide6.QtGui import QGuiApplication
from PySide6.QtQml import QQmlProperty
from PySide6.QtQuick import QQuickItem, QQuickView
from PySide6.QtTest import QTest
from trial import wait_for_passcode
from ui_helpers import assert_no_text_overlap
from ui_helpers import enter as _enter_lock
from ui_helpers import tap as click_view

from napos.__main__ import till_for
from napos.ui import importing, reporting
from napos.ui.controller import Controller
from napos.ui.window import make_view


def _walk(item: QQuickItem) -> list[QQuickItem]:
    items = [item]
    for child in item.childItems():
        items.extend(_walk(child))
    return items


def _find_visible_text(view: QQuickView, text: str) -> QQuickItem | None:
    for item in _walk(view.rootObject()):
        if (
            item.isVisible()
            and item.metaObject().className().startswith(("QQuickText", "Label_"))
            and item.property("text") == text
        ):
            return item
    return None


def _find_visible_btn(view: QQuickView, text: str) -> QQuickItem:
    for item in _walk(view.rootObject()):
        if item.isVisible() and item.metaObject().className().startswith("Btn_") and item.property("text") == text:
            return item
    raise AssertionError(f"Visible Btn with text {text!r} not found")


def _tap_item(view: QQuickView, item: QQuickItem) -> None:
    QTest.qWait(30)
    center = item.mapToScene(QPoint(int(item.width() / 2), int(item.height() / 2))).toPoint()
    click_view(view, center.x(), center.y())


def _assert_no_text_overlap(view: QQuickView) -> None:
    assert_no_text_overlap(view)


def test_setup_ok_enabled_before_recovery_confirmation_shows_reminder(
    app: QGuiApplication, qt_messages: list[str], tmp_path: Path
) -> None:
    till = till_for(["--trial", str(tmp_path)])
    assert till.needs_setup
    controller = Controller(till)
    qt_messages.clear()
    view = make_view(controller)
    view.show()
    QTest.qWait(50)
    try:
        assert controller.view["screen"] == "setup"
        assert controller.view["setup"]["canSubmit"] is False
        ok_btn = _find_visible_btn(view, "OK")
        assert not ok_btn.isEnabled()

        for digit in "1234":
            controller.setupKey(digit)
        QTest.qWait(30)

        assert controller.view["setup"]["canSubmit"] is True
        assert ok_btn.isEnabled()

        _tap_item(view, ok_btn)
        assert controller.view["setup"]["message"] == "Confirm that you have recorded the recovery key first."
        assert controller.view["setup"]["confirming"] is False
        assert till.needs_setup is True
        assert _find_visible_text(view, "Confirm that you have recorded the recovery key first.") is not None

        controller.setupToggleConfirm()
        controller.setupOk()
        wait_for_passcode(controller)
        assert controller.view["setup"]["confirming"] is True
        for digit in "1234":
            controller.setupKey(digit)
        controller.setupOk()
        wait_for_passcode(controller)
        assert till.needs_setup is False
        assert controller.view["screen"] == "start"
    finally:
        view.close()
        till.close()
    assert not [m for m in qt_messages if ".qml" in m]


def test_folder_picker_folder_label_maps_home_usb_and_outside_paths(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    home = tmp_path / "home"
    books = home / "Books" / "2026"
    books.mkdir(parents=True)
    usb = tmp_path / "usb_stick"
    usb_sub = usb / "Reports"
    usb_sub.mkdir(parents=True)
    outside = tmp_path / "other"
    outside.mkdir()

    monkeypatch.setattr(importing, "_usb_roots", lambda: [("USB: STICK", usb)])
    picker = importing.FolderPicker(home)

    view = picker.folder_view()
    assert view["folder"] == str(home.resolve())
    assert view["folderLabel"] == "Home"

    picker.browse(books)
    view = picker.folder_view()
    assert view["folder"] == str(books.resolve())
    assert view["folderLabel"] == "Home / Books / 2026"

    picker.browse(usb)
    view = picker.folder_view()
    assert view["folder"] == str(usb.resolve())
    assert view["folderLabel"] == "USB: STICK"

    picker.browse(usb_sub)
    view = picker.folder_view()
    assert view["folder"] == str(usb_sub.resolve())
    assert view["folderLabel"] == "USB: STICK / Reports"

    picker.browse(outside)
    view = picker.folder_view()
    assert view["folder"] == str(outside.resolve())
    assert view["folderLabel"] == str(outside.resolve())


def test_report_screen_shows_folder_label_and_busy_overlay_during_export(
    app: QGuiApplication, qt_messages: list[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(importing, "_usb_roots", list)
    books = tmp_path / "Books"
    books.mkdir()
    started = threading.Event()
    release = threading.Event()
    original_write = reporting.write_report_file

    def slow_write(folder: Path, name: str, text: str) -> Path:
        started.set()
        release.wait(timeout=5)
        return original_write(folder, name, text)

    monkeypatch.setattr(reporting, "write_report_file", slow_write)

    controller = Controller()
    controller.set_import_folder(tmp_path)
    controller.start("Alex")
    qt_messages.clear()
    view = make_view(controller)
    view.show()
    QTest.qWait(50)
    try:
        controller.go("reports")
        _enter_lock(controller)
        controller.reportShow()
        controller.reportExport()
        controller.reportBrowse(str(books))
        QTest.qWait(50)

        assert _find_visible_text(view, "Folder: Home / Books") is not None
        assert _find_visible_text(view, "Saving the report...") is None

        save_btn = _find_visible_btn(view, "Save here")
        _tap_item(view, save_btn)
        assert started.wait(timeout=2)
        QTest.qWait(30)

        assert _find_visible_text(view, "Saving the report...") is not None
        # Tapping underlying Cancel while modal overlay is active does not cancel export
        cancel_btn = _find_visible_btn(view, "Cancel")
        _tap_item(view, cancel_btn)
        assert controller.view["reports"]["mode"] == "files"
        assert controller.view["reports"]["files"]["busy"] is True

        release.set()
        for _ in range(300):
            if not controller._report_busy:
                break
            QTest.qWait(10)
        assert not controller._report_busy
        QTest.qWait(30)
        assert _find_visible_text(view, "Saving the report...") is None
        assert controller.view["reports"]["mode"] == "table"
    finally:
        release.set()
        view.close()
    assert not [m for m in qt_messages if ".qml" in m]


def test_reversal_confirmation_buttons_use_danger_style_and_pay_keeps_primary(
    app: QGuiApplication, qt_messages: list[str]
) -> None:
    controller = Controller()
    controller.start("Alex")
    qt_messages.clear()
    view = make_view(controller)
    view.show()
    QTest.qWait(50)
    try:
        # 1. PayoutHistory reversal confirmation button
        controller.go("payouts")
        _enter_lock(controller)
        kit = next(p.id for p in controller._payout_service.payees.values() if p.name == "Kit")
        controller.payoutPayee(kit)
        controller.payoutRate(0)
        for ch in "20":
            controller.key(ch)
        controller.payoutReview()
        controller.payoutConfirm()
        _enter_lock(controller)
        controller.payoutDone()
        controller.payoutTab("history")
        controller.payoutLook(1)
        controller.payoutReverse()
        controller.payoutReason("Wrong amount")
        QTest.qWait(50)

        rev_btn = _find_visible_btn(view, "Reverse $20.00")
        assert rev_btn.property("danger") is True
        assert rev_btn.property("primary") is False
        controller.payoutKeep()

        # 2. InvoiceScreen pay confirmation (primary) vs undo confirmation (danger)
        controller.go("sell")
        controller.tap("tea")
        controller.go("pay")
        controller.sale.pay_invoice(controller.sale.due, "Acme Co")
        controller._finish_or_stay(0)
        controller.newSale()

        controller.go("invoices")
        _enter_lock(controller)
        controller.invoiceLook(1)
        controller.invoicePay()
        controller.invoiceWay("Cash")
        QTest.qWait(50)

        pay_btn = _find_visible_btn(view, f"Record {controller.view['invoices']['amount']} by cash")
        assert pay_btn.property("primary") is True
        assert pay_btn.property("danger") is False

        controller.invoiceConfirm()
        _enter_lock(controller)
        controller.invoiceDone()
        controller.invoicesTab("paid")
        controller.invoiceLook(1)
        controller.invoiceUndo()
        controller.invoiceReason("Paid by mistake")
        QTest.qWait(50)

        undo_btn = _find_visible_btn(view, "Undo payment")
        assert undo_btn.property("danger") is True
        assert undo_btn.property("primary") is False
    finally:
        view.close()
    assert not [m for m in qt_messages if ".qml" in m]


def test_payout_review_pages_stock_lines_and_hides_pager_for_five_or_fewer(
    app: QGuiApplication, qt_messages: list[str]
) -> None:
    controller = Controller()
    controller.start("Alex")
    qt_messages.clear()
    view = make_view(controller)
    view.show()
    QTest.qWait(50)
    try:
        controller.go("payouts")
        _enter_lock(controller)
        supplier = next(p.id for p in controller._payout_service.payees.values() if "Preserves" in p.name)
        controller.payoutPayee(supplier)
        controller.payoutRate(0)
        for ch in "120":
            controller.key(ch)
        controller.payoutNote()
        for ch in "delivery":
            controller.nameKey(ch)
        controller.nameOk()

        # Add 5 stock lines -> pager must stay hidden
        stock_keys = [p.key for p in controller.products.values() if not p.weighed and p.stock is not None][:7]
        assert len(stock_keys) == 7
        controller.payoutStock()
        for key in stock_keys[:5]:
            controller.payoutStockPick(key)
            controller.key("2")
            controller.payoutStockSet()
        controller.payoutStockDone()
        controller.payoutReview()
        QTest.qWait(50)

        lines_5 = controller.view["payouts"]["lines"]
        assert len(lines_5) == 5
        for line in lines_5:
            assert _find_visible_text(view, line) is not None
        assert _find_visible_text(view, "Page 1 of 1") is None
        _assert_no_text_overlap(view)

        # Add 2 more stock lines (7 total) -> 5 per page with working Pager.qml
        controller.payoutChange()
        controller.payoutStock()
        for key in stock_keys[5:7]:
            controller.payoutStockPick(key)
            controller.key("3")
            controller.payoutStockSet()
        controller.payoutStockDone()
        controller.payoutReview()
        QTest.qWait(50)

        lines_7 = controller.view["payouts"]["lines"]
        assert len(lines_7) == 7
        for line in lines_7[:5]:
            assert _find_visible_text(view, line) is not None
        for line in lines_7[5:]:
            assert _find_visible_text(view, line) is None
        assert _find_visible_text(view, "Page 1 of 2") is not None
        prev_btn = _find_visible_btn(view, "Previous")
        next_btn = _find_visible_btn(view, "Next")
        assert not prev_btn.isEnabled()
        assert next_btn.isEnabled()
        _assert_no_text_overlap(view)

        # Go to page 2
        _tap_item(view, next_btn)
        assert _find_visible_text(view, "Page 2 of 2") is not None
        for line in lines_7[:5]:
            assert _find_visible_text(view, line) is None
        for line in lines_7[5:]:
            assert _find_visible_text(view, line) is not None
        assert prev_btn.isEnabled()
        assert not next_btn.isEnabled()
        _assert_no_text_overlap(view)

        # Go back to page 1
        _tap_item(view, prev_btn)
        assert _find_visible_text(view, "Page 1 of 2") is not None
        assert _find_visible_text(view, lines_7[0]) is not None
    finally:
        view.close()
    assert not [m for m in qt_messages if ".qml" in m]


def _find_visible_btns(view: QQuickView, text: str) -> list[QQuickItem]:
    return [
        item
        for item in _walk(view.rootObject())
        if item.isVisible() and item.metaObject().className().startswith("Btn_") and item.property("text") == text
    ]


def _find_visible_keypad(view: QQuickView) -> QQuickItem:
    found = [
        item
        for item in _walk(view.rootObject())
        if item.isVisible() and item.metaObject().className().startswith("Keypad_")
    ]
    assert len(found) == 1, len(found)
    return found[0]


def _assert_action_row_spans_left_pane(view: QQuickView, labels: list[str]) -> None:
    rects = []
    for label in labels:
        btn = _find_visible_btn(view, label)
        rect = btn.mapRectToScene(QRectF(0, 0, btn.width(), btn.height()))
        assert rect.height() >= 48, (label, rect)
        rects.append(rect)
    assert round(rects[0].left()) == 8, rects
    assert round(rects[-1].right()) == 608, rects
    for left, right in itertools.pairwise(rects):
        assert round(left.top()) == round(right.top()), (left, right)
        assert round(right.left() - left.right()) == 8, (left, right)


def test_sell_screen_cart_remove_scan_field_and_toolbar_alignment(app: QGuiApplication, qt_messages: list[str]) -> None:
    controller = Controller()
    controller.start("Alex")
    qt_messages.clear()
    view = make_view(controller)
    view.show()
    QTest.qWait(50)
    try:
        for key in ("pie", "jam", "coffee", "bread"):
            controller.tap(key)
        QTest.qWait(50)

        remove_btns = _find_visible_btns(view, "Remove")
        assert len(remove_btns) == 4
        for btn in remove_btns:
            assert btn.property("danger") is False and btn.property("primary") is False
            assert btn.property("color").name() == "#ffffff"
            assert btn.property("edge").name() == "#6b7580"  # as strong as every other button
            assert btn.height() >= 48

        clear_btn = _find_visible_btn(view, "Clear")
        assert clear_btn.property("danger") is True

        pill = next(
            item for item in _walk(view.rootObject()) if item.isVisible() and item.objectName() == "scanStatusPill"
        )
        assert pill.property("color").name() == "#ffffff"
        border = QQmlProperty(pill, "border.color").read(), QQmlProperty(pill, "border.width").read()
        assert (border[0].name(), border[1]) == ("#6b7580", 1)  # it can be tapped, so it has an edge
        search_btn = _find_visible_btn(view, "Search")
        custom_btn = _find_visible_btn(view, "Custom amount")
        pill_rect = pill.mapRectToScene(QRectF(0, 0, pill.width(), pill.height()))
        search_rect = search_btn.mapRectToScene(QRectF(0, 0, search_btn.width(), search_btn.height()))
        custom_rect = custom_btn.mapRectToScene(QRectF(0, 0, custom_btn.width(), custom_btn.height()))
        assert round(pill_rect.height()) == 56
        assert round(search_rect.height()) == 56
        assert round(custom_rect.height()) == 56
        assert round(pill_rect.top()) == round(search_rect.top()) == round(custom_rect.top())
        assert round(pill_rect.bottom()) == round(search_rect.bottom()) == round(custom_rect.bottom())
        _assert_no_text_overlap(view)

        # Tapping one Remove button still removes immediately and Undo restores it.
        _tap_item(view, remove_btns[0])
        assert controller.view["count"] == 3
        controller.undo()
        assert controller.view["count"] == 4

        # Tapping the idle scan status pill opens Search.
        _tap_item(view, pill)
        assert controller.view["naming"]
        controller.nameCancel()

        # Once something is found it only says so.
        controller.openSearch()
        for letter in "pie":
            controller.nameKey(letter)
        controller.nameOk()
        _tap_item(view, pill)
        assert not controller.view["naming"]
    finally:
        view.close()
    assert not [m for m in qt_messages if ".qml" in m]


def test_sell_screen_inline_keypads_centered_with_full_width_action_rows(
    app: QGuiApplication, qt_messages: list[str]
) -> None:
    from types import SimpleNamespace

    controller = Controller()
    controller.start("Alex")
    qt_messages.clear()
    view = make_view(controller)
    view.show()
    QTest.qWait(50)
    try:
        controller.tap("pie")

        # 1. Discount panel: staff (4 buttons), code with staff enabled (4 buttons),
        #    admin (2 buttons), and code without staff enabled (3 buttons)
        controller.openDiscount()
        controller.key("1")
        controller.key("0")
        QTest.qWait(40)
        assert round(_find_visible_keypad(view).mapToScene(QPoint(0, 0)).x()) == 144
        _assert_action_row_spans_left_pane(view, ["Cancel", "Apply", "Ask admin", "Use code"])
        _assert_no_text_overlap(view)

        controller.discountCode()
        QTest.qWait(40)
        assert round(_find_visible_keypad(view).mapToScene(QPoint(0, 0)).x()) == 144
        _assert_action_row_spans_left_pane(view, ["Cancel", "Apply", "Ask admin", "Staff discount"])
        _assert_no_text_overlap(view)

        controller.adminDiscount()
        _enter_lock(controller)
        controller.key("2")
        controller.key("0")
        QTest.qWait(40)
        preview = _find_visible_text(view, controller.view["discount"]["preview"])
        assert preview is not None
        assert preview.property("color").name() == "#16202a"  # what will be charged is not faint
        assert preview.property("minimumPixelSize") >= 14
        assert round(_find_visible_keypad(view).mapToScene(QPoint(0, 0)).x()) == 144
        _assert_action_row_spans_left_pane(view, ["Cancel", "Apply"])
        _assert_no_text_overlap(view)
        controller.closeDiscount()

        controller.till.set_staff_discount_limit(0)
        controller.openDiscount()
        QTest.qWait(40)
        assert round(_find_visible_keypad(view).mapToScene(QPoint(0, 0)).x()) == 144
        _assert_action_row_spans_left_pane(view, ["Cancel", "Apply", "Ask admin"])
        _assert_no_text_overlap(view)
        controller.closeDiscount()
        controller.till.set_staff_discount_limit(10)

        # 2. Piece quantity panel (2 primary buttons + bottom secondary action row)
        controller.typeQuantity(0)
        QTest.qWait(40)
        assert round(_find_visible_keypad(view).mapToScene(QPoint(0, 0)).x()) == 144
        _assert_action_row_spans_left_pane(view, ["Cancel", controller.weighing["action"]])
        _assert_action_row_spans_left_pane(view, ["Note", "Discount item"])
        _assert_no_text_overlap(view)
        controller.cancelEntry()

        # 3. Manual weight panel
        controller.tap("nuts")
        controller.key("0")
        controller.key(".")
        controller.key("3")
        QTest.qWait(40)
        assert round(_find_visible_keypad(view).mapToScene(QPoint(0, 0)).x()) == 144
        _assert_action_row_spans_left_pane(view, ["Cancel", controller.weighing["action"]])
        _assert_no_text_overlap(view)
        said = "That weight could not be taken. Check the container and the tare, then type the weight again."
        controller._emit(said)
        QTest.qWait(40)
        message = _find_visible_text(view, said)
        assert message is not None
        assert message.property("contentHeight") <= message.height() and not message.property("truncated")
        controller.cancelEntry()

        # 4. Custom amount panel with tax enabled
        controller.go("settings")
        if controller.view["lock"]:
            _enter_lock(controller)
        controller.toggleTax()
        controller.go("sell")
        controller.openCustomAmount()
        if controller.view["lock"]:
            _enter_lock(controller)
        for ch in "10.00":
            controller.key(ch)
        QTest.qWait(40)
        assert round(_find_visible_keypad(view).mapToScene(QPoint(0, 0)).x()) == 144
        _assert_action_row_spans_left_pane(view, ["Cancel", controller.view["custom"]["action"]])
        _assert_no_text_overlap(view)
        # The tax switch changes the total, so it comes before Add, beside the keys.
        tax = _find_visible_btn(view, controller.view["custom"]["taxText"])
        keys = _find_visible_keypad(view)
        add = _find_visible_btn(view, controller.view["custom"]["action"])
        assert tax.mapToScene(QPoint(0, int(tax.height()))).y() < add.mapToScene(QPoint(0, 0)).y()
        assert tax.mapToScene(QPoint(0, 0)).x() >= keys.mapToScene(QPoint(int(keys.width()), 0)).x() + 8
        controller.cancelCustomAmount()
    finally:
        view.close()
        controller.till.close()

    # 5. Manual weight with Scale offline warning banner
    class FaultyScale:
        connected = False

        def read(self) -> None:
            return None

        def status(self) -> SimpleNamespace:
            return SimpleNamespace(
                connected=False,
                message="Permission denied on /dev/ttyUSB99. Check access or join the dialout or uucp group.",
            )

    offline_controller = Controller(scale=FaultyScale())  # type: ignore[arg-type]
    offline_controller.start("Alex")
    offline_view = make_view(offline_controller)
    offline_view.show()
    QTest.qWait(50)
    try:
        offline_controller.tap("nuts")
        offline_controller.key("0")
        offline_controller.key(".")
        offline_controller.key("2")
        offline_controller.key("5")
        QTest.qWait(40)
        # With the warning up the keys stay at the left, full height, and the warning is whole beside them.
        keys = _find_visible_keypad(offline_view)
        assert round(keys.mapToScene(QPoint(0, 0)).x()) == 8
        assert all(key.height() >= 64 for key in _find_visible_btns(offline_view, "7"))
        warning = _find_visible_text(offline_view, offline_controller.weighing["scaleWarning"])
        assert warning is not None and not warning.property("truncated")
        assert warning.property("font").pixelSize() >= 14
        _assert_action_row_spans_left_pane(offline_view, ["Cancel", offline_controller.weighing["action"]])
        _assert_no_text_overlap(offline_view)
    finally:
        offline_view.close()
    assert not [m for m in qt_messages if ".qml" in m]


def test_drawing_a_folder_does_not_look_for_drives_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    looks: list[int] = []

    def look() -> list[tuple[str, Path]]:
        looks.append(1)
        return [("USB: STICK", tmp_path)]

    monkeypatch.setattr(importing, "_usb_roots", look)
    picker = importing.FolderPicker(tmp_path)
    assert not looks  # nothing is looked for until a chooser is drawn
    first = picker.folder_view()
    assert picker.folder_view() == first and len(looks) == 1
    picker.browse(tmp_path)
    picker.folder_view()
    assert len(looks) == 2
    picker.browse(tmp_path / "pulled-out")
    picker.folder_view()
    assert len(looks) == 3


def test_piece_and_weighed_panels_bound_text_and_share_secondary_action_row(
    app: QGuiApplication, qt_messages: list[str]
) -> None:
    from napos.domain.sale import Product
    from napos.domain.tax import TaxRate, TaxSettings

    controller = Controller()
    controller.start("Alex")
    controller.till.set_tax(TaxSettings(enabled=True, rates=(TaxRate("std", "Sales tax", 800),), default="std"))
    controller.sale.tax = controller.till.tax
    # Pack product (long w.price next to line discount) and decimal product (long decimal quantity + unit).
    pack_piece = Product(
        "soda",
        "Craft Ginger Beer",
        350,
        "Drinks",
        unit="bottles",
        pack_size=6,
        pack_price=1800,
        pack_name="6-pack",
    )
    dec_piece = Product("ribbon", "Silk Ribbon", 250, "Craft", unit="metres", decimals=True)
    weighed = Product("cheese", "Aged Farmhouse Cheddar", 1600, "Deli", weighed=True, unit="kg")
    controller.sale.add(pack_piece, 1000)
    controller.sale.set_line_discount(0, "percent", 1500, "Promo")
    controller.sale.add(dec_piece, 1000)
    controller.sale.add(weighed, 500)
    controller._emit()
    qt_messages.clear()

    view = make_view(controller)
    view.show()
    QTest.qWait(50)
    try:
        # 1a. Pack piece-quantity panel: long pack price + line discount and 3-button secondary row.
        controller.typeQuantity(0)
        for ch in "12345":
            controller.key(ch)
        QTest.qWait(40)

        w = controller.weighing
        price_item = _find_visible_text(view, w["price"])
        discount_item = _find_visible_text(view, "Line discount: " + w["discount"])
        qty_item = _find_visible_text(view, "12345 bottles")
        total_item = _find_visible_text(view, w["total"])
        assert price_item is not None and discount_item is not None
        assert qty_item is not None and total_item is not None
        price_rect = price_item.mapRectToScene(QRectF(0, 0, price_item.width(), price_item.height()))
        discount_rect = discount_item.mapRectToScene(QRectF(0, 0, discount_item.width(), discount_item.height()))
        qty_rect = qty_item.mapRectToScene(QRectF(0, 0, qty_item.width(), qty_item.height()))
        total_rect = total_item.mapRectToScene(QRectF(0, 0, total_item.width(), total_item.height()))
        assert price_rect.right() < discount_rect.left()
        assert qty_rect.right() < total_rect.left()

        _assert_action_row_spans_left_pane(view, ["Cancel", w["action"]])
        _assert_action_row_spans_left_pane(view, ["Note", "Discount item", "Tax exempt"])
        piece_note = _find_visible_btn(view, "Note")
        piece_secondary_y = round(piece_note.mapToScene(QPoint(0, 0)).y())
        assert piece_note.objectName() == "entryNoteBtn"
        _assert_no_text_overlap(view)
        controller.cancelEntry()

        # 1b. Decimal piece-quantity panel: long decimal quantity + unit fits left of w.total.
        controller.typeQuantity(1)
        for ch in "1234.56":
            controller.key(ch)
        QTest.qWait(40)
        w = controller.weighing
        dec_qty_item = _find_visible_text(view, "1234.56 metres")
        dec_total_item = _find_visible_text(view, w["total"])
        assert dec_qty_item is not None and dec_total_item is not None
        assert (
            dec_qty_item.mapRectToScene(QRectF(0, 0, dec_qty_item.width(), dec_qty_item.height())).right()
            < dec_total_item.mapRectToScene(QRectF(0, 0, dec_total_item.width(), dec_total_item.height())).left()
        )
        _assert_no_text_overlap(view)
        controller.cancelEntry()

        # 2. Weighed-item panel: Note, Discount item, and Tax exempt appear in the same bottom secondary row.
        controller.typeQuantity(2)
        QTest.qWait(40)
        w = controller.weighing
        _assert_action_row_spans_left_pane(view, ["Cancel", w["action"]])
        _assert_action_row_spans_left_pane(view, ["Note", "Discount item", "Tax exempt"])
        weighed_note = _find_visible_btn(view, "Note")
        assert round(weighed_note.mapToScene(QPoint(0, 0)).y()) == piece_secondary_y
        _assert_no_text_overlap(view)

        # With a line discount on the weighed item too, all 3 buttons and Line discount stay separated.
        controller.sale.set_line_discount(2, "percent", 1000, "Deli")
        controller._emit()
        QTest.qWait(40)
        _assert_no_text_overlap(view)
        controller.cancelEntry()
    finally:
        view.close()
    assert not [m for m in qt_messages if ".qml" in m]
