"""Per-employee allowances: a higher discount limit and refunds, short of admin."""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import QUrl
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest
from ui_helpers import admin, header_buttons, make_view, sell, tap, type_keys, visible_labels

from napos import demo
from napos.domain.sale import Product
from napos.domain.tax import TaxSettings
from napos.services.till import open_demo, open_trial
from napos.ui.controller import Controller


def test_own_discount_limit_and_refund_allowance_persist_and_rename(tmp_path: Path) -> None:
    till = open_trial(tmp_path, demo.PRODUCTS, demo.TAX, demo.people())
    try:
        clerk = demo.CLERKS[0]
        assert till.staff_discount_limit_for(clerk) == till.staff_discount_limit
        assert not till.clerk_can_refund(clerk)
        till.set_own_staff_discount_limit(clerk, 2500)
        till.set_clerk_can_refund(clerk, True)
        assert till.staff_discount_limit_for(clerk) == 2500
        assert till.staff_discount_limit_for(demo.CLERKS[1]) == till.staff_discount_limit
        assert till.clerk_can_refund(clerk)
        with pytest.raises(ValueError, match="0 to 100"):
            till.set_own_staff_discount_limit(clerk, 10001)
        till.rename_clerk(clerk, "Renamed")
        assert till.own_staff_discount_limit("Renamed") == 2500
        assert till.clerk_can_refund("Renamed")
        till.set_own_staff_discount_limit("Renamed", None)
        till.set_clerk_can_refund("Renamed", False)
        assert till.own_staff_discount_limit("Renamed") is None
        assert not till.clerk_can_refund("Renamed")
    finally:
        till.close()


@pytest.mark.parametrize("line", [False, True])
def test_rename_keeps_held_basket_discount_attribution(tmp_path: Path, line: bool) -> None:
    """A held basket's staff discount follows its clerk's new name; saved sales keep theirs."""
    from napos.domain.discount import STAFF, Discount
    from napos.domain.sale import Line, Sale

    clerk = demo.CLERKS[0]
    till = open_trial(tmp_path, demo.PRODUCTS, demo.TAX, demo.people())
    try:
        till.set_staff_discount_limit(1000)
        till.set_own_staff_discount_limit(clerk, 2500)
        product = next(iter(till.products.values()))

        def discounted() -> Sale:
            sale = Sale(lines=[Line(product, 1000)])
            if line:
                sale.set_line_discount(0, "percent", 2000, STAFF + clerk)
            else:
                sale.set_discount(Discount(STAFF + clerk, points=2000))
            return sale

        saved = discounted()
        saved.pay_cash(saved.total)
        till.store.save_sale("saved-before-rename", clerk, saved)
        parked = till.park(clerk, discounted(), "held-before-rename")
        held_total = parked.total
        till.rename_clerk(clerk, "Renamed")
    finally:
        till.close()

    till = open_trial(tmp_path, demo.PRODUCTS, demo.TAX, demo.people())
    try:
        resumed, _, _ = till.resume(parked.id, "Renamed")
        assert resumed is not None
        assert not resumed.staff_discounts_cleared
        assert resumed.cart.sale.total == held_total
        assert resumed.cart.sale.staff_discount_labels() == (STAFF + "Renamed",)
        # The sale saved before the rename keeps the name it was made under.
        table = "sale_line" if line else "sale"
        labels = [row[0] for row in till.store.db.execute(f"SELECT discount_label FROM {table}").fetchall()]
        assert STAFF + clerk in labels
    finally:
        till.close()


def _controller() -> Controller:
    products = [Product("mug", "Ceramic Mug", 2000, "Home", tax="none")]
    till = open_demo(products, TaxSettings(), [], demo.people())
    till.set_staff_discount_limit(1000)
    return Controller(till)


def test_clerk_with_own_limit_discounts_past_everyones(app) -> None:
    controller = _controller()
    try:
        controller.till.set_own_staff_discount_limit(demo.CLERKS[0], 2500)
        controller.start(demo.CLERKS[0])
        controller.tap("mug")
        controller.openDiscount()
        assert controller.view["discount"]["hint"] == "Staff limit: 25% per item."
        type_keys(controller, "20")
        controller.applyDiscount()
        assert controller.sale.discount is not None
        assert controller.sale.discount.points == 2000
        # The higher discount is not cleared as excess on the next emit.
        controller._emit()
        assert controller.sale.discount is not None
    finally:
        controller.till.close()


def test_clerk_without_own_limit_stays_at_everyones(app) -> None:
    controller = _controller()
    try:
        controller.till.set_own_staff_discount_limit(demo.CLERKS[0], 2500)
        controller.start(demo.CLERKS[1])
        controller.tap("mug")
        controller.openDiscount()
        type_keys(controller, "20")
        controller.applyDiscount()
        assert controller.sale.discount is None
        assert "Over the 10% staff limit" in controller.view["message"]
    finally:
        controller.till.close()


def test_refund_allowance_opens_refunds_without_admin(app) -> None:
    controller = _controller()
    try:
        controller.start(demo.CLERKS[0])
        assert controller.sell["offerRefunds"] is False
        controller.go("refund")
        assert controller._screen != "refund"  # admin passcode asked instead
        controller.lockCancel()

        controller.till.set_clerk_can_refund(demo.CLERKS[0], True)
        controller._emit()
        assert controller.sell["offerRefunds"] is True
        controller.go("refund")
        assert controller._screen == "refund"
        assert controller._elevated is False
        assert controller.view["refund"]["mode"] == "list"
        assert controller.view["refund"]["clerkRefunds"] is True
        # Settings and reports stay behind the admin passcode.
        controller.go("reports")
        assert controller._screen != "reports"
        controller.lockCancel()
        controller.go("sell")
        assert controller._screen == "sell"
    finally:
        controller.till.close()


def _visible_header(root: QQuickItem) -> QQuickItem:
    found: list[QQuickItem] = []

    def walk(item: QQuickItem) -> None:
        if not item.isVisible():
            return
        if item.metaObject().className().startswith("Header_"):
            found.append(item)
        for child in item.childItems():
            walk(child)

    walk(root)
    assert len(found) == 1, len(found)
    return found[0]


def test_delegated_clerk_refund_header_and_navigation_across_modes(app, qt_messages: list[str]) -> None:
    """Delegated clerk refunds show non-admin header and hide Exit admin across list, sale, review, and done."""
    qt_messages.clear()
    controller = _controller()
    controller.now = lambda: 1_700_000_000.0
    view = make_view(controller)
    view.show()
    try:
        clerk = demo.CLERKS[0]
        controller.till.set_clerk_can_refund(clerk, True)
        controller.start(clerk)
        sell(controller, "mug", new_sale=True)

        controller.go("refund")
        QTest.qWait(50)
        sale_number = controller.view["refund"]["sales"][0]["number"]
        root = view.rootObject()
        assert root is not None

        def check_clerk_header(expected_mode: str, expected_back: str | None) -> None:
            QTest.qWait(50)
            refund_view = controller.view["refund"]
            assert refund_view["mode"] == expected_mode
            assert refund_view["clerkRefunds"] is True
            assert controller._elevated is False
            hdr = _visible_header(root)
            assert bool(hdr.property("admin")) is False
            assert bool(hdr.property("exitShown")) is False
            texts = [text for text, _, _ in visible_labels(root)]
            assert "ADMIN" not in texts
            assert "Exit admin" not in texts
            buttons = header_buttons(view)
            assert "Exit admin" not in buttons
            if expected_back is None:
                assert buttons == {}
            else:
                assert expected_back in buttons

        # 1. list mode
        check_clerk_header("list", "\u2039 Sale")

        # 2. sale mode + back to list + reopen
        controller.refunds.refundOpen(sale_number)
        check_clerk_header("sale", "\u2039 Sales list")
        back_rect, back_enabled = header_buttons(view)["\u2039 Sales list"]
        assert back_enabled
        center = back_rect.center().toPoint()
        tap(view, center.x(), center.y())
        check_clerk_header("list", "\u2039 Sale")

        controller.refunds.refundOpen(sale_number)
        check_clerk_header("sale", "\u2039 Sales list")
        controller.refunds.refundAll(True)
        controller.refunds.refundReason(controller.view["refund"]["reasons"][0])

        # 3. review mode + back to sale + re-enter review
        controller.refunds.refundReview()
        check_clerk_header("review", f"\u2039 Sale {sale_number}")
        back_rect, back_enabled = header_buttons(view)[f"\u2039 Sale {sale_number}"]
        assert back_enabled
        center = back_rect.center().toPoint()
        tap(view, center.x(), center.y())
        check_clerk_header("sale", "\u2039 Sales list")

        controller.refunds.refundReview()
        check_clerk_header("review", f"\u2039 Sale {sale_number}")

        # 4. done mode: clerkRefunds stays True, header stays non-admin, Exit admin hidden
        controller.refunds.refundConfirm()
        check_clerk_header("done", None)

        # Done button returns to list mode, and the Sale back button returns to sell screen.
        done_labels = [rect for text, rect, _ in visible_labels(root) if text == "Done"]
        assert len(done_labels) == 1
        done_center = done_labels[0].center().toPoint()
        tap(view, done_center.x(), done_center.y())
        check_clerk_header("list", "\u2039 Sale")

        sale_rect, sale_enabled = header_buttons(view)["\u2039 Sale"]
        assert sale_enabled
        sale_center = sale_rect.center().toPoint()
        tap(view, sale_center.x(), sale_center.y())
        QTest.qWait(50)
        assert controller._screen == "sell"
        assert controller._elevated is False

        # Clerk still cannot enter admin screens without passcode.
        controller.go("admin_home")
        assert controller._screen == "sell"
        assert controller.view["lock"]
        controller.lockCancel()
    finally:
        view.setSource(QUrl())
        view.close()
        controller.till.close()
    assert not [m for m in qt_messages if ".qml" in m]


def test_elevated_admin_refund_header_retains_admin_chrome_and_exit_across_modes(app, qt_messages: list[str]) -> None:
    """Elevated admin refunds keep the admin header, ADMIN badge, and Exit admin button across all modes."""
    qt_messages.clear()
    controller = _controller()
    controller.now = lambda: 1_700_000_000.0
    view = make_view(controller)
    view.show()
    try:
        controller.start(demo.CLERKS[0])
        sell(controller, "mug", new_sale=True)

        admin(controller, "refund")
        QTest.qWait(50)
        sale_number = controller.view["refund"]["sales"][0]["number"]
        root = view.rootObject()
        assert root is not None

        def check_admin_header(expected_mode: str, expected_back: str | None) -> None:
            QTest.qWait(50)
            refund_view = controller.view["refund"]
            assert refund_view["mode"] == expected_mode
            assert refund_view["clerkRefunds"] is False
            assert controller._elevated is True
            hdr = _visible_header(root)
            assert bool(hdr.property("admin")) is True
            assert bool(hdr.property("exitShown")) is True
            texts = [text for text, _, _ in visible_labels(root)]
            assert "ADMIN" in texts
            assert "Exit admin" in texts
            buttons = header_buttons(view)
            assert "Exit admin" in buttons
            assert buttons["Exit admin"][1] is True
            if expected_back is None:
                assert set(buttons.keys()) == {"Exit admin"}
            else:
                assert expected_back in buttons

        # 1. list mode
        check_admin_header("list", "\u2039 Admin")

        # 2. sale mode
        controller.refunds.refundOpen(sale_number)
        check_admin_header("sale", "\u2039 Sales list")
        controller.refunds.refundAll(True)
        controller.refunds.refundReason(controller.view["refund"]["reasons"][0])

        # 3. review mode
        controller.refunds.refundReview()
        check_admin_header("review", f"\u2039 Sale {sale_number}")

        # 4. done mode
        controller.refunds.refundConfirm()
        check_admin_header("done", None)

        # Exit admin button returns to sell and drops elevation.
        exit_rect, _ = header_buttons(view)["Exit admin"]
        exit_center = exit_rect.center().toPoint()
        tap(view, exit_center.x(), exit_center.y())
        QTest.qWait(50)
        assert controller._screen == "sell"
        assert controller._elevated is False
    finally:
        view.setSource(QUrl())
        view.close()
        controller.till.close()
    assert not [m for m in qt_messages if ".qml" in m]


@pytest.mark.parametrize("line", [False, True])
@pytest.mark.parametrize("rename", [False, True])
def test_pending_checkout_discount_survives_other_clerk_rename(tmp_path: Path, line: bool, rename: bool) -> None:
    """An unfinished checkout carrying another clerk's discount still completes."""
    from napos.domain.discount import STAFF, Discount
    from napos.domain.sale import Line, Sale

    clerk, other = demo.CLERKS[0], demo.CLERKS[1]
    till = open_trial(tmp_path, demo.PRODUCTS, demo.TAX, demo.people())
    try:
        till.set_staff_discount_limit(1000)
        till.set_own_staff_discount_limit(clerk, 2500)
        product = next(iter(till.products.values()))
        sale = Sale(lines=[Line(product, 1000)])
        if line:
            sale.set_line_discount(0, "percent", 2000, STAFF + clerk)
        else:
            sale.set_discount(Discount(STAFF + clerk, points=2000))
        total = sale.total
        sale.pay_cash(total)
        till.save_pending("pending-rename", other, sale)
    finally:
        till.close()

    till = open_trial(tmp_path, demo.PRODUCTS, demo.TAX, demo.people())
    try:
        assert till.pending is not None
        if rename:
            till.rename_clerk(clerk, "Renamed")
        assert till.pending.sale.total == total
        assert till.pending.sale.staff_discount_labels() == (STAFF + ("Renamed" if rename else clerk),)
        assert till.store.save_sale("pending-rename", other, till.pending.sale) > 0
    finally:
        till.close()


@pytest.mark.parametrize("line", [False, True])
@pytest.mark.parametrize("rename", [False, True])
def test_on_screen_discount_survives_other_clerk_rename(app, line: bool, rename: bool) -> None:
    """Renaming a clerk in Staff does not clear their discount on the basket on screen."""
    from ui_helpers import admin

    from napos.domain.discount import STAFF, Discount

    clerk, other = demo.CLERKS[0], demo.CLERKS[1]
    controller = _controller()
    try:
        controller.till.set_staff_discount_limit(1000)
        controller.till.set_own_staff_discount_limit(clerk, 2500)
        controller.start(other)
        controller.tap("mug")
        if line:
            controller.sale.set_line_discount(0, "percent", 2000, STAFF + clerk)
        else:
            controller.sale.set_discount(Discount(STAFF + clerk, points=2000))
        total = controller.sale.total
        if rename:
            admin(controller, "staff")
            controller.staff.pick(clerk)
            controller.staff.rename()
            for _ in clerk:
                controller.nameBack()
            for letter in "renamed":
                controller.nameKey(letter)
            controller.nameOk()
            assert "Renamed" in controller.till.people
        controller._emit()
        assert controller.sale.total == total
        assert controller.sale.staff_discount_labels() == (STAFF + ("Renamed" if rename else clerk),)
    finally:
        controller.till.close()
