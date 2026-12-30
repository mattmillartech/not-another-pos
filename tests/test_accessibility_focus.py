"""Accessibility metadata, keyboard focus navigation, and modal focus trapping tests."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QObject, QPoint, Qt, QUrl
from PySide6.QtGui import QGuiApplication, QKeyEvent
from PySide6.QtQml import QQmlExpression, qmlContext
from PySide6.QtQuick import QQuickItem, QQuickView
from PySide6.QtTest import QTest
from trial import wait_for_passcode
from ui_helpers import admin

from napos import demo
from napos.devices import KeyboardScanner
from napos.domain.money import ONE
from napos.domain.sale import Product
from napos.domain.shop import ShopProfile
from napos.services.till import open_demo, open_trial
from napos.ui.controller import Controller
from napos.ui.window import make_view

QML_DIR = Path(__file__).resolve().parent.parent / "src" / "napos" / "ui" / "qml"

_CLOCK = [5000]


def _mount(controller: Controller) -> QQuickView:
    view = make_view(controller)
    view.show()
    QTest.qWait(40)
    return view


def _unmount(view: QQuickView) -> None:
    view.setSource(QUrl())
    view.close()
    QTest.qWait(20)


@pytest.fixture
def mounted(app: QGuiApplication) -> Iterator[tuple[Controller, QQuickView]]:
    controller = Controller(scanner=KeyboardScanner())
    view = _mount(controller)
    try:
        yield controller, view
    finally:
        _unmount(view)
        controller.close()


def _send_key(
    view: QQuickView,
    key: Qt.Key,
    text: str = "",
    *,
    modifiers: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier,
    gap: int = 120,
    repeated: bool = False,
) -> None:
    _CLOCK[0] += gap
    event = QKeyEvent(QEvent.Type.KeyPress, key, modifiers, text, repeated)
    event.setTimestamp(_CLOCK[0])
    QCoreApplication.sendEvent(view, event)
    QTest.qWait(15)


def _send_scan(view: QQuickView, code: str, *, end: str = "\r") -> None:
    _CLOCK[0] += 1000
    for ch in code:
        _send_key(view, Qt.Key(ord(ch.upper())), ch, gap=10)
    end_key = Qt.Key.Key_Tab if end == "\t" else Qt.Key.Key_Return
    _send_key(view, end_key, end, gap=10)


def _walk(item: QQuickItem) -> list[QQuickItem]:
    found = [item]
    for child in item.childItems():
        found.extend(_walk(child))
    return found


def _eval_prop(item: QQuickItem, expr: str) -> object:
    val, is_undef = QQmlExpression(qmlContext(item), item, expr).evaluate()
    assert not is_undef, f"Expression {expr!r} evaluated to undefined on {item}"
    return val


def _is_descendant(item: QQuickItem | None, ancestor: QQuickItem) -> bool:
    cur = item
    while cur is not None:
        if cur is ancestor:
            return True
        cur = cur.parentItem()
    return False


def _find_btn(root: QQuickItem, text: str, *, visible_only: bool = True) -> QQuickItem:
    for item in _walk(root):
        if (
            item.metaObject().className().startswith("Btn_")
            and item.property("text") == text
            and (not visible_only or item.isVisible())
        ):
            return item
    raise AssertionError(f"Btn {text!r} not found")


# ----- Static audit -----


def test_static_qml_accessibility_focus_and_imports() -> None:
    btn_src = (QML_DIR / "Btn.qml").read_text(encoding="utf-8")
    for token in (
        "Accessible.role: Accessible.Button",
        "Accessible.name:",
        "Accessible.description:",
        "Accessible.checkable:",
        "Accessible.checked:",
        "Accessible.ignored:",
        "activeFocusOnTab:",
        "Keys.onReturnPressed:",
        "Keys.onEnterPressed:",
        "Keys.onSpacePressed:",
        'objectName: "btnFocusRing"',
    ):
        assert token in btn_src, f"Missing {token!r} in Btn.qml"

    card_src = (QML_DIR / "FocusableCard.qml").read_text(encoding="utf-8")
    for token in (
        "Accessible.role:",
        "Accessible.name:",
        "Accessible.description:",
        "activeFocusOnTab:",
        "Keys.onReturnPressed:",
        "Keys.onEnterPressed:",
        "Keys.onSpacePressed:",
        'objectName: "cardFocusRing"',
    ):
        assert token in card_src, f"Missing {token!r} in FocusableCard.qml"

    list_row_src = (QML_DIR / "ListRow.qml").read_text(encoding="utf-8")
    assert "FocusableCard {" in list_row_src

    main_src = (QML_DIR / "Main.qml").read_text(encoding="utf-8")
    for scope_name in ("screenFocusScope", "drawerFocusScope", "receiptPreviewFocusScope", "modalFocusScope"):
        assert f'objectName: "{scope_name}"' in main_src

    for name in ("Btn.qml", "FocusableCard.qml", "ListRow.qml", "Main.qml", "Theme.qml"):
        src = (QML_DIR / name).read_text(encoding="utf-8")
        imports = re.findall(r"^\s*import\s+([^\s]+)", src, flags=re.MULTILINE)
        assert imports == ["QtQuick"], f"{name} must only import QtQuick, got: {imports}"

    for path in sorted(QML_DIR.glob("*.qml")):
        src = path.read_text(encoding="utf-8")
        if path.name not in ("Btn.qml", "FocusableCard.qml"):
            # No raw clickable MouseAreas outside Btn and FocusableCard
            for match in re.finditer(r"MouseArea\s*\{[^}]*onClicked\s*:", src, flags=re.DOTALL):
                raise AssertionError(f"Clickable MouseArea found in {path.name}: {match.group(0)}")


# ----- Btn accessibility metadata & disabled exclusion -----


def test_btn_accessibility_metadata_and_disabled_exclusion(mounted: tuple[Controller, QQuickView]) -> None:
    controller, view = mounted
    controller.start("Alex")
    QTest.qWait(30)
    root = view.rootObject()

    # Enabled Btn on SellScreen
    drawer_btn = _find_btn(root, "Drawer")
    assert _eval_prop(drawer_btn, "Accessible.role") == _eval_prop(drawer_btn, "Accessible.Button")
    assert _eval_prop(drawer_btn, "Accessible.name") == "Drawer"
    assert _eval_prop(drawer_btn, "Accessible.description") == ""
    assert _eval_prop(drawer_btn, "Accessible.ignored") is False
    assert bool(drawer_btn.property("activeFocusOnTab")) is True

    # Disabled Btn with reason stays out of tab chain while exposing name + reason
    controller.tap("bread")
    controller.go("pay")
    QTest.qWait(40)
    accept_btn = root.findChild(QQuickItem, "payAcceptCashBtn")
    assert accept_btn is not None
    assert accept_btn.isEnabled() is False
    assert bool(accept_btn.property("activeFocusOnTab")) is False
    assert _eval_prop(accept_btn, "Accessible.name") == "Accept cash"
    assert _eval_prop(accept_btn, "Accessible.description") == "Enter cash amount"
    assert _eval_prop(accept_btn, "Accessible.ignored") is False

    # Tab traversal skips the disabled Accept cash button
    visited: list[QQuickItem] = []
    for _ in range(30):
        _send_key(view, Qt.Key.Key_Tab, "\t")
        focused = view.activeFocusItem()
        if focused is not None:
            visited.append(focused)
    assert accept_btn not in visited

    # Btn with text + rightText on AdminScreen exposes both in Accessible.name
    admin(controller, "admin")
    QTest.qWait(40)
    price_btns = [
        item
        for item in _walk(root)
        if item.isVisible()
        and item.metaObject().className().startswith("Btn_")
        and item.property("text")
        and item.property("rightText")
    ]
    assert price_btns, "Expected AdminScreen product list Btn with rightText"
    sample = price_btns[0]
    expected_name = f"{sample.property('text')}, {sample.property('rightText')}"
    assert _eval_prop(sample, "Accessible.name") == expected_name


# ----- Tab / Shift+Tab traversal and Enter / Space activation -----


def test_sell_screen_tab_shift_tab_and_enter_space_activation(mounted: tuple[Controller, QQuickView]) -> None:
    controller, view = mounted
    controller.start("Alex")
    QTest.qWait(40)
    root = view.rootObject()

    # Tab forward twice, then Shift+Tab back to the first control
    _send_key(view, Qt.Key.Key_Tab, "\t")
    first = view.activeFocusItem()
    assert first is not None
    ring = first.findChild(QQuickItem, "btnFocusRing") or first.findChild(QQuickItem, "cardFocusRing")
    assert ring is not None and ring.isVisible()

    _send_key(view, Qt.Key.Key_Tab, "\t")
    second = view.activeFocusItem()
    assert second is not None and second is not first

    _send_key(view, Qt.Key.Key_Backtab, "", modifiers=Qt.KeyboardModifier.ShiftModifier)
    assert view.activeFocusItem() is first

    # Tab until a product tile FocusableCard receives focus, then activate with Return
    tile: QQuickItem | None = None
    for _ in range(40):
        _send_key(view, Qt.Key.Key_Tab, "\t")
        cur = view.activeFocusItem()
        if cur is not None and cur.metaObject().className().startswith("FocusableCard_"):
            name = str(_eval_prop(cur, "Accessible.name"))
            if "$" in name:
                tile = cur
                break
    assert tile is not None, "Expected Tab to reach a product tile FocusableCard"
    tile_ring = tile.findChild(QQuickItem, "cardFocusRing")
    assert tile_ring is not None and tile_ring.isVisible()
    assert _eval_prop(tile, "Accessible.role") == _eval_prop(tile, "Accessible.Button")

    assert len(controller.sale.lines) == 0
    _send_key(view, Qt.Key.Key_Return, "\r")
    assert len(controller.sale.lines) == 1

    # Activate Pay button with Space
    pay_btns = [
        item
        for item in _walk(root)
        if item.isVisible()
        and item.metaObject().className().startswith("Btn_")
        and str(item.property("text") or "").startswith("Pay")
    ]
    assert pay_btns, "Expected Pay button in Cart"
    pay_btn = pay_btns[0]
    pay_btn.forceActiveFocus(Qt.FocusReason.TabFocusReason)
    QTest.qWait(20)
    assert view.activeFocusItem() is pay_btn
    _send_key(view, Qt.Key.Key_Space, " ")
    assert controller.view["screen"] == "pay"


def test_pay_screen_keyboard_navigation_and_keypad_digits_coexist(mounted: tuple[Controller, QQuickView]) -> None:
    controller, view = mounted
    controller.start("Alex")
    controller.tap("bread")
    controller.go("pay")
    QTest.qWait(40)
    assert controller.input_mode == "keypad"

    # Tab moves focus across PayScreen controls
    _send_key(view, Qt.Key.Key_Tab, "\t")
    first = view.activeFocusItem()
    assert first is not None
    _send_key(view, Qt.Key.Key_Tab, "\t")
    second = view.activeFocusItem()
    assert second is not None and second is not first

    # Physical keypad digits still route to entry while a control has focus
    _send_key(view, Qt.Key.Key_5, "5")
    assert controller.view["entry"] == "5"

    # Space activates a focused button on PayScreen (e.g., Other payment methods)
    other_btn = _find_btn(view.rootObject(), "Other payment methods")
    other_btn.forceActiveFocus(Qt.FocusReason.TabFocusReason)
    QTest.qWait(20)
    _send_key(view, Qt.Key.Key_Space, " ")
    assert controller.view["pay"]["mode"] == "others"


def test_invoice_screen_list_row_accessibility_and_keyboard_activation(mounted: tuple[Controller, QQuickView]) -> None:
    controller, view = mounted
    controller.start("Alex")
    controller.tap("bread")
    controller.go("pay")
    controller.payMode("others")
    controller.paying.payInvoice()
    controller.paying.invoiceTypeCustomer()
    for ch in "Acme Cafe":
        controller.nameKey(ch)
    controller.nameOk()
    controller.paying.acceptInvoice()
    controller.newSale()

    admin(controller, "invoices")
    QTest.qWait(40)
    root = view.rootObject()

    rows = [item for item in _walk(root) if item.isVisible() and item.metaObject().className().startswith("ListRow_")]
    assert rows, "Expected at least one invoice ListRow"
    row = rows[0]
    assert _eval_prop(row, "Accessible.role") == _eval_prop(row, "Accessible.Button")
    acc_name = str(_eval_prop(row, "Accessible.name"))
    assert "Acme Cafe" in acc_name
    assert bool(row.property("activeFocusOnTab")) is True

    row.forceActiveFocus(Qt.FocusReason.TabFocusReason)
    QTest.qWait(20)
    row_ring = row.findChild(QQuickItem, "cardFocusRing")
    assert row_ring is not None and row_ring.isVisible()

    assert not any(r["on"] for r in controller.view["invoices"]["rows"])
    _send_key(view, Qt.Key.Key_Return, "\r")
    assert any(r["on"] for r in controller.view["invoices"]["rows"])


# ----- Modal focus trapping and restoration -----


@pytest.mark.parametrize("overlay", ["drawer", "lock", "name"])
def test_modal_overlay_traps_focus_and_restores_on_close(
    mounted: tuple[Controller, QQuickView],
    overlay: str,
) -> None:
    controller, view = mounted
    controller.start("Alex")
    QTest.qWait(40)
    root = view.rootObject()

    screen_scope = root.findChild(QQuickItem, "screenFocusScope")
    assert screen_scope is not None

    # Focus a known SellScreen button before opening the overlay
    drawer_btn = _find_btn(root, "Drawer")
    drawer_btn.forceActiveFocus(Qt.FocusReason.TabFocusReason)
    QTest.qWait(20)
    assert view.activeFocusItem() is drawer_btn

    if overlay == "drawer":
        controller.openDrawer("no_sale")
        scope_name = "drawerFocusScope"
    elif overlay == "lock":
        controller.go("admin")
        scope_name = "modalFocusScope"
    else:
        controller.openSearch()
        scope_name = "modalFocusScope"
    QTest.qWait(50)

    overlay_scope = root.findChild(QQuickItem, scope_name)
    assert overlay_scope is not None and overlay_scope.isVisible()
    assert _is_descendant(view.activeFocusItem(), overlay_scope)

    # Tab and Shift+Tab must remain trapped inside the overlay scope
    seen: set[QObject] = set()
    for _ in range(15):
        _send_key(view, Qt.Key.Key_Tab, "\t")
        cur = view.activeFocusItem()
        assert cur is not None and _is_descendant(cur, overlay_scope), f"Focus escaped {scope_name}: {cur}"
        assert not _is_descendant(cur, screen_scope)
        seen.add(cur)
    assert len(seen) >= 2

    for _ in range(5):
        _send_key(view, Qt.Key.Key_Backtab, "", modifiers=Qt.KeyboardModifier.ShiftModifier)
        cur = view.activeFocusItem()
        assert cur is not None and _is_descendant(cur, overlay_scope)

    # Close overlay and verify focus returns to the previously focused SellScreen button
    if overlay == "drawer":
        controller.drawerCancel()
    elif overlay == "lock":
        controller.lockCancel()
    else:
        controller.nameCancel()
    QTest.qWait(50)

    assert view.activeFocusItem() is drawer_btn


def _tab_to_btn(view: QQuickView, text: str, *, backwards: bool = False, limit: int = 80) -> QQuickItem:
    key = Qt.Key.Key_Backtab if backwards else Qt.Key.Key_Tab
    key_text = "" if backwards else "\t"
    modifiers = Qt.KeyboardModifier.ShiftModifier if backwards else Qt.KeyboardModifier.NoModifier
    for _ in range(limit):
        _send_key(view, key, key_text, modifiers=modifiers)
        cur = view.activeFocusItem()
        if cur is not None and cur.metaObject().className().startswith("Btn_") and cur.property("text") == text:
            return cur
    raise AssertionError(f"Tab navigation did not reach Btn {text!r}")


def _type_slow(view: QQuickView, text: str, *, gap: int = 120) -> None:
    _CLOCK[0] += 1000
    for ch in text:
        if ch == " ":
            _send_key(view, Qt.Key.Key_Space, " ", gap=gap)
        else:
            _send_key(view, Qt.Key(ord(ch.upper())), ch, gap=gap)


# ----- Modal keyboard activation (LockScreen, NameScreen, SetupScreen) -----


@pytest.mark.parametrize("activation_key", [Qt.Key.Key_Return, Qt.Key.Key_Space])
def test_lock_screen_focused_cancel_activates_cancel_not_lock_ok(
    mounted: tuple[Controller, QQuickView],
    activation_key: Qt.Key,
) -> None:
    controller, view = mounted
    controller.start("Alex")
    controller.go("admin")
    QTest.qWait(50)
    assert controller.input_mode == "lock"

    # Type a valid PIN while entry owns focus
    _type_slow(view, demo.ADMIN_PASSCODE)
    assert controller.view["lock"]["canSubmit"] is True

    # Navigate to Cancel via Shift+Tab and verify focus ring is visible
    cancel_btn = _tab_to_btn(view, "Cancel", backwards=True)
    ring = cancel_btn.findChild(QQuickItem, "btnFocusRing")
    assert ring is not None and ring.isVisible()

    # Press Enter or Space -> must cancel, never log into Admin
    key_text = "\r" if activation_key == Qt.Key.Key_Return else " "
    _send_key(view, activation_key, key_text)
    QTest.qWait(40)
    assert not controller.view["lock"]
    assert controller.view["screen"] == "sell"


def test_lock_screen_focused_ok_confirms_once_and_typing_returns_to_entry(
    mounted: tuple[Controller, QQuickView],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    controller, view = mounted
    controller.start("Alex")
    controller.go("admin")
    QTest.qWait(50)
    assert controller.input_mode == "lock"

    lock_ok_calls = 0
    original_lock_ok = controller.lockOk

    def _counted_lock_ok() -> None:
        nonlocal lock_ok_calls
        lock_ok_calls += 1
        original_lock_ok()

    monkeypatch.setattr(controller, "lockOk", _counted_lock_ok)

    # Tab to Cancel, then type a digit -> focus returns to entry (Cancel loses focus ring)
    cancel_btn = _tab_to_btn(view, "Cancel", backwards=True)
    assert view.activeFocusItem() is cancel_btn
    _type_slow(view, demo.ADMIN_PASSCODE[0])
    assert view.activeFocusItem() is not cancel_btn
    cancel_ring = cancel_btn.findChild(QQuickItem, "btnFocusRing")
    assert cancel_ring is not None and not cancel_ring.isVisible()

    # Finish typing valid PIN, then Tab forward to explicit OK and press Enter
    _type_slow(view, demo.ADMIN_PASSCODE[1:])
    assert controller.view["lock"]["canSubmit"] is True
    ok_btn = _tab_to_btn(view, "OK", backwards=False)
    ok_ring = ok_btn.findChild(QQuickItem, "btnFocusRing")
    assert ok_ring is not None and ok_ring.isVisible()

    _send_key(view, Qt.Key.Key_Return, "\r")
    wait_for_passcode(controller)
    assert lock_ok_calls == 1
    assert not controller.view["lock"]
    assert controller.view["screen"] == "admin"


@pytest.mark.parametrize("activation_key", [Qt.Key.Key_Return, Qt.Key.Key_Space])
def test_name_screen_focused_cancel_activates_cancel_without_saving_or_inserting_space(
    mounted: tuple[Controller, QQuickView],
    activation_key: Qt.Key,
) -> None:
    controller, view = mounted
    controller.start("Alex")
    admin(controller, "admin")
    controller.pick("coffee")
    controller.renameProduct()
    QTest.qWait(50)
    assert controller.input_mode == "name"

    # Replace with a valid name containing spaces while entry owns focus
    _send_key(view, Qt.Key.Key_Delete)
    _type_slow(view, "Flat White")
    assert controller.view["naming"]["text"] == "Flat White"

    # Navigate to Cancel via Shift+Tab and verify focus ring
    cancel_btn = _tab_to_btn(view, "Cancel", backwards=True)
    ring = cancel_btn.findChild(QQuickItem, "btnFocusRing")
    assert ring is not None and ring.isVisible()

    # Enter or Space activates Cancel (no save, no space inserted)
    key_text = "\r" if activation_key == Qt.Key.Key_Return else " "
    _send_key(view, activation_key, key_text)
    QTest.qWait(40)
    assert not controller.view["naming"]
    assert controller.products["coffee"].name == "Coffee"


def test_name_screen_focused_ok_saves_once_and_entry_typing_spaces_and_scanner_work(
    mounted: tuple[Controller, QQuickView],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    controller, view = mounted
    controller.start("Alex")
    admin(controller, "admin")
    controller.pick("coffee")
    controller.renameProduct()
    QTest.qWait(50)

    name_ok_calls = 0
    original_name_ok = controller.nameOk

    def _counted_name_ok() -> None:
        nonlocal name_ok_calls
        name_ok_calls += 1
        original_name_ok()

    monkeypatch.setattr(controller, "nameOk", _counted_name_ok)

    # Clear, Tab to Cancel, then type a character -> returns focus to entry so Space inserts a space
    _send_key(view, Qt.Key.Key_Delete)
    cancel_btn = _tab_to_btn(view, "Cancel", backwards=True)
    assert view.activeFocusItem() is cancel_btn

    _type_slow(view, "Flat White")
    assert view.activeFocusItem() is not cancel_btn
    assert controller.view["naming"]["text"] == "Flat White"

    # Navigate to explicit OK via Shift+Tab (last button in NameScreen) and confirm once with Enter
    ok_btn = _tab_to_btn(view, "OK", backwards=True)
    ok_ring = ok_btn.findChild(QQuickItem, "btnFocusRing")
    assert ok_ring is not None and ok_ring.isVisible()

    _send_key(view, Qt.Key.Key_Return, "\r")
    QTest.qWait(40)
    assert name_ok_calls == 1
    assert not controller.view["naming"]
    assert controller.products["coffee"].name == "Flat White"

    # Scanner Enter in barcode modal populates field without activating OK or Cancel
    controller.editBarcode()
    QTest.qWait(50)
    assert controller.input_mode == "barcode"
    _send_scan(view, "5901234", end="\r")
    assert controller.view["naming"]
    assert controller.view["naming"]["text"] == "5901234"
    assert controller.products["coffee"].barcode == "0001005"
    assert name_ok_calls == 1

    # Even if Cancel was focused via Shift+Tab, a scanner burst isolates its Enter and populates the field
    _send_key(view, Qt.Key.Key_Delete)
    _tab_to_btn(view, "Cancel", backwards=True)
    _send_scan(view, "5901239", end="\r")
    assert controller.view["naming"]
    assert controller.view["naming"]["text"] == "5901239"
    assert controller.products["coffee"].barcode == "0001005"
    assert name_ok_calls == 1
    controller.nameCancel()


def test_setup_screen_focused_button_activates_that_button_not_setup_ok(
    app: QGuiApplication,
    tmp_path: Path,
) -> None:
    till = open_trial(tmp_path / "setup_focus", demo.PRODUCTS, demo.TAX, demo.people())
    controller = Controller(till=till, scanner=KeyboardScanner())
    view = _mount(controller)
    try:
        assert controller.view["screen"] == "setup"
        assert controller.input_mode == "setup"

        # Type valid 4-digit passcode in entry focus
        _type_slow(view, "2468")
        assert controller.view["setup"]["confirmed"] is False

        # Tab to recovery key confirmation button and press Enter -> toggles confirm, does not submit setup
        confirm_btn = _tab_to_btn(view, "I have recorded the recovery key", backwards=False)
        ring = confirm_btn.findChild(QQuickItem, "btnFocusRing")
        assert ring is not None and ring.isVisible()

        _send_key(view, Qt.Key.Key_Return, "\r")
        QTest.qWait(30)
        assert controller.view["setup"]["confirmed"] is True
        assert controller.view["setup"]["confirming"] is False
        assert controller.view["screen"] == "setup"

        # Tab to explicit OK and press Enter -> advances to confirm-passcode step once
        ok_btn = _tab_to_btn(view, "OK", backwards=False)
        assert view.activeFocusItem() is ok_btn
        _send_key(view, Qt.Key.Key_Return, "\r")
        QTest.qWait(30)
        assert controller.view["setup"]["confirming"] is True
        assert controller.view["screen"] == "setup"
    finally:
        _unmount(view)
        controller.close()
        till.store.db.close()


# ----- USB scanner burst isolation & TillView key forwarding -----


@pytest.mark.parametrize("end", ["\r", "\t"])
def test_scanner_burst_does_not_activate_focused_button(
    mounted: tuple[Controller, QQuickView],
    end: str,
) -> None:
    controller, view = mounted
    controller.start("Alex")
    QTest.qWait(40)
    root = view.rootObject()

    admin_btn = _find_btn(root, "Admin")
    admin_btn.forceActiveFocus(Qt.FocusReason.TabFocusReason)
    QTest.qWait(20)
    assert view.activeFocusItem() is admin_btn

    # Fast barcode scan for coffee ("0001005") ending with Enter or Tab
    _send_scan(view, "0001005", end=end)
    assert [(line.product.key, line.quantity) for line in controller.sale.lines] == [("coffee", 1000)]
    assert controller.view["screen"] == "sell"
    assert not controller.view["lock"]


def test_till_view_forwards_focus_keys_outside_modal_modes(
    mounted: tuple[Controller, QQuickView],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    controller, view = mounted
    controller.start("Alex")
    QTest.qWait(30)

    forwarded: list[Qt.Key] = []
    original_key_press = QQuickView.keyPressEvent

    def _spy(self: QQuickView, event: QKeyEvent) -> None:
        forwarded.append(Qt.Key(event.key()))
        original_key_press(self, event)

    monkeypatch.setattr(QQuickView, "keyPressEvent", _spy)

    keys = [
        (Qt.Key.Key_Tab, "\t"),
        (Qt.Key.Key_Backtab, ""),
        (Qt.Key.Key_Left, ""),
        (Qt.Key.Key_Right, ""),
        (Qt.Key.Key_Up, ""),
        (Qt.Key.Key_Down, ""),
        (Qt.Key.Key_Return, "\r"),
        (Qt.Key.Key_Enter, "\r"),
        (Qt.Key.Key_Space, " "),
    ]
    for key, text in keys:
        _send_key(view, key, text)

    assert forwarded == [k for k, _ in keys]


# ----- Barcode modal forward/backward focus and scanner Enter/Tab regressions -----


@pytest.mark.parametrize("end", ["\r", "\t"])
def test_barcode_modal_forward_backward_focus_and_scanner_terminators(
    mounted: tuple[Controller, QQuickView],
    monkeypatch: pytest.MonkeyPatch,
    end: str,
) -> None:
    controller, view = mounted
    controller.start("Alex")
    admin(controller, "admin")
    controller.pick("coffee")
    controller.editBarcode()
    QTest.qWait(50)
    assert controller.input_mode == "barcode"

    root = view.rootObject()
    modal_scope = root.findChild(QQuickItem, "modalFocusScope")
    assert modal_scope is not None and modal_scope.isVisible()

    name_ok_calls = 0
    original_name_ok = controller.nameOk

    def _counted_name_ok() -> None:
        nonlocal name_ok_calls
        name_ok_calls += 1
        original_name_ok()

    monkeypatch.setattr(controller, "nameOk", _counted_name_ok)

    # Ordinary forward Tab reaches barcode modal controls and Shift+Tab traverses backward
    _send_key(view, Qt.Key.Key_Tab, "\t")
    first = view.activeFocusItem()
    assert first is not None and _is_descendant(first, modal_scope)
    _send_key(view, Qt.Key.Key_Tab, "\t")
    second = view.activeFocusItem()
    assert second is not None and second is not first and _is_descendant(second, modal_scope)
    _send_key(view, Qt.Key.Key_Backtab, "", modifiers=Qt.KeyboardModifier.ShiftModifier)
    assert view.activeFocusItem() is first

    # Forward Tab reaches Cancel; scanner burst ending with Enter or Tab populates field without cancelling or saving
    cancel_btn = _tab_to_btn(view, "Cancel", backwards=False)
    ring = cancel_btn.findChild(QQuickItem, "btnFocusRing")
    assert ring is not None and ring.isVisible()

    _send_scan(view, "5901234", end=end)
    assert controller.view["naming"]
    assert controller.view["naming"]["text"] == "5901234"
    assert controller.products["coffee"].barcode == "0001005"
    assert name_ok_calls == 0

    # Forward Tab to Cancel and press Space -> cancels without saving
    cancel_btn = _tab_to_btn(view, "Cancel", backwards=False)
    assert view.activeFocusItem() is cancel_btn
    _send_key(view, Qt.Key.Key_Space, " ")
    QTest.qWait(40)
    assert not controller.view["naming"]
    assert controller.products["coffee"].barcode == "0001005"

    # Re-open, scan with terminator while entry has focus, then forward Tab to OK and press Enter -> saves once
    controller.editBarcode()
    QTest.qWait(50)
    _send_scan(view, "5909876", end=end)
    assert controller.view["naming"]
    assert controller.view["naming"]["text"] == "5909876"
    assert controller.products["coffee"].barcode == "0001005"

    ok_btn = _tab_to_btn(view, "OK", backwards=False)
    ok_ring = ok_btn.findChild(QQuickItem, "btnFocusRing")
    assert ok_ring is not None and ok_ring.isVisible()
    _send_key(view, Qt.Key.Key_Return, "\r")
    QTest.qWait(40)
    assert name_ok_calls == 1
    assert not controller.view["naming"]
    assert controller.products["coffee"].barcode == "5909876"


# ----- SellScreen retargeted pointer guard + independent keyboard activation -----


def _sell_tile_delegates(view: QQuickView) -> list[QQuickItem]:
    grid_container = view.rootObject().findChild(QQuickItem, "productGridContainer")
    assert grid_container is not None
    grid = next(c for c in grid_container.childItems() if c.metaObject().className() == "QQuickGrid")
    return [c for c in grid.childItems() if c.metaObject().className().startswith("FocusableCard_")]


def _sell_category_delegates(view: QQuickView) -> list[QQuickItem]:
    return [
        item
        for item in _walk(view.rootObject())
        if item.isVisible()
        and item.metaObject().className().startswith("Btn_")
        and int(item.width()) == 113
        and int(item.height()) == 56
        and not str(item.property("text")).startswith("More")
    ]


def _item_center(item: QQuickItem) -> QPoint:
    pt = item.mapToScene(QPoint(int(item.width() // 2), int(item.height() // 2)))
    return QPoint(int(pt.x()), int(pt.y()))


def test_sell_screen_product_tile_retargeted_pointer_guard_and_keyboard_activation(
    mounted: tuple[Controller, QQuickView],
) -> None:
    controller, view = mounted
    controller.start("Alex")
    QTest.qWait(40)

    tiles = _sell_tile_delegates(view)
    assert tiles
    tile = tiles[0]
    first_key = str(tile.property("key"))
    other_category = next(
        cat
        for cat in controller.sell["categories"]
        if cat != controller.sell["category"]
        and any(p.category == cat and p.key != first_key for p in controller.products.values())
        and next((p.key for p in controller.products.values() if p.category == cat), None) != first_key
    )

    # 1) Retargeted pointer press released inside delegate: pointer tap must be suppressed
    center = _item_center(tile)
    QTest.mousePress(view, Qt.MouseButton.LeftButton, pos=center)
    QTest.qWait(20)
    assert bool(tile.property("down")) is True
    assert bool(tile.property("retargeted")) is False

    controller.category(other_category)
    QTest.qWait(30)
    retargeted_key = str(tile.property("key"))
    assert retargeted_key != first_key
    assert bool(tile.property("retargeted")) is True

    QTest.mouseRelease(view, Qt.MouseButton.LeftButton, pos=center)
    QTest.qWait(20)
    assert controller.sale.lines == []
    assert bool(tile.property("retargeted")) is True

    # Focused delegate must still activate on Return without needing another pointer press
    tile.forceActiveFocus(Qt.FocusReason.TabFocusReason)
    QTest.qWait(20)
    assert view.activeFocusItem() is tile
    _send_key(view, Qt.Key.Key_Return, "\r")
    assert [line.product.key for line in controller.sale.lines] == [retargeted_key]

    # 2) Retargeted pointer press released outside (canceled) still allows Space activation
    QTest.mousePress(view, Qt.MouseButton.LeftButton, pos=center)
    QTest.qWait(20)
    controller.category("Favourites")
    QTest.qWait(30)
    fav_key = str(tile.property("key"))
    assert fav_key == first_key
    assert bool(tile.property("retargeted")) is True

    QTest.mouseRelease(view, Qt.MouseButton.LeftButton, pos=QPoint(2, 2))
    QTest.qWait(20)
    assert [line.product.key for line in controller.sale.lines] == [retargeted_key]

    tile.forceActiveFocus(Qt.FocusReason.TabFocusReason)
    QTest.qWait(20)
    _send_key(view, Qt.Key.Key_Space, " ")
    assert [line.product.key for line in controller.sale.lines] == [retargeted_key, fav_key]


def test_sell_screen_category_btn_retargeted_pointer_guard_and_keyboard_activation(
    app: QGuiApplication,
) -> None:
    products = [
        Product(
            key=f"p{i}",
            name=f"Item {i}",
            price=250,
            category=f"Cat{i}",
            stock=10 * ONE,
        )
        for i in range(6)
    ]
    till = open_demo(products, demo.TAX, demo.METHODS, demo.people(), shop=ShopProfile(name="Shop"))
    controller = Controller(till=till, scanner=KeyboardScanner())
    view = _mount(controller)
    try:
        controller.start("Alex")
        QTest.qWait(40)

        cat_btns = _sell_category_delegates(view)
        assert len(cat_btns) >= 2
        cat_btn = cat_btns[1]
        initial_name = str(cat_btn.property("name"))
        assert controller.sell["category"] != initial_name

        # 1) Retargeted pointer press released inside category Btn: pointer tap must be suppressed
        center = _item_center(cat_btn)
        QTest.mousePress(view, Qt.MouseButton.LeftButton, pos=center)
        QTest.qWait(20)
        assert bool(cat_btn.property("down")) is True
        assert bool(cat_btn.property("retargeted")) is False

        controller.turnCategories(1)
        QTest.qWait(30)
        retargeted_name = str(cat_btn.property("name"))
        assert retargeted_name != initial_name
        assert bool(cat_btn.property("retargeted")) is True

        QTest.mouseRelease(view, Qt.MouseButton.LeftButton, pos=center)
        QTest.qWait(20)
        assert controller.sell["category"] != retargeted_name
        assert bool(cat_btn.property("retargeted")) is True

        # Focused category Btn must still activate on Return without another pointer press
        cat_btn.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        QTest.qWait(20)
        assert view.activeFocusItem() is cat_btn
        _send_key(view, Qt.Key.Key_Return, "\r")
        assert controller.sell["category"] == retargeted_name

        # 2) Retargeted pointer press released outside (canceled) still allows Space activation
        QTest.mousePress(view, Qt.MouseButton.LeftButton, pos=center)
        QTest.qWait(20)
        controller.turnCategories(1)
        QTest.qWait(30)
        next_name = str(cat_btn.property("name"))
        assert next_name != retargeted_name
        assert bool(cat_btn.property("retargeted")) is True

        QTest.mouseRelease(view, Qt.MouseButton.LeftButton, pos=QPoint(2, 2))
        QTest.qWait(20)
        assert controller.sell["category"] == retargeted_name

        cat_btn.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        QTest.qWait(20)
        _send_key(view, Qt.Key.Key_Space, " ")
        assert controller.sell["category"] == next_name
    finally:
        _unmount(view)
        controller.close()
