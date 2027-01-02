"""Tests for LockScreen and SetupScreen busy feedback, immediate lockout notices, setup guards, restart, and boxed slots."""

from __future__ import annotations

import threading
from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtCore import QPoint, Qt, QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtQuick import QQuickItem, QQuickView
from PySide6.QtTest import QTest
from trial import wait_for_passcode
from ui_helpers import admin, assert_no_text_overlap, enter
from ui_helpers import tap as click_view

from napos import demo
from napos.domain.access import Person
from napos.services import access
from napos.services.till import open_trial
from napos.ui import controller as controller_mod
from napos.ui.controller import Controller
from napos.ui.window import make_view

KEYPAD_LABELS = ("7", "8", "9", "4", "5", "6", "1", "2", "3", "\u232b", "0", "OK")


def _walk(item: QQuickItem) -> list[QQuickItem]:
    items = [item]
    for child in item.childItems():
        items.extend(_walk(child))
    return items


def _find_by_object_name(view: QQuickView, name: str) -> list[QQuickItem]:
    return [item for item in _walk(view.rootObject()) if item.isVisible() and item.objectName() == name]


def _find_visible_btn(view: QQuickView, text: str) -> QQuickItem:
    for item in _walk(view.rootObject()):
        if item.isVisible() and item.metaObject().className().startswith("Btn_") and item.property("text") == text:
            return item
    raise AssertionError(f"Visible Btn with text {text!r} not found")


def _find_visible_text(view: QQuickView, substring: str) -> QQuickItem | None:
    for item in _walk(view.rootObject()):
        if (
            item.isVisible()
            and item.metaObject().className().startswith(("QQuickText", "Label_"))
            and substring in str(item.property("text") or "")
        ):
            return item
    return None


def _tap_item(view: QQuickView, item: QQuickItem) -> None:
    QTest.qWait(30)
    center = item.mapToScene(QPoint(int(item.width() / 2), int(item.height() / 2))).toPoint()
    click_view(view, center.x(), center.y())


def _close_view(view: QQuickView, controller: Controller) -> None:
    view.setSource(QUrl())
    view.close()
    controller.close()


def _lock_root(view: QQuickView) -> QQuickItem:
    for item in _walk(view.rootObject()):
        if item.isVisible() and item.metaObject().className().startswith("LockScreen_"):
            return item
    raise AssertionError("Visible LockScreen not found")


def _assert_subtree_no_overlap(root: QQuickItem, *, width: int = 1024, height: int = 768) -> None:
    from PySide6.QtCore import QRectF

    bounds = QRectF(0, 0, width, height)
    rects: list[tuple[str, QRectF]] = []
    for item in _walk(root):
        if not item.isVisible():
            continue
        if item.metaObject().className().startswith(("QQuickText", "Label_")):
            text = str(item.property("text") or "").strip()
            if not text:
                continue
            rect = item.mapRectToScene(QRectF(0, 0, item.width(), item.height()))
            assert bounds.contains(rect), (text, rect)
            rects.append((text, rect))
    for i, (t1, r1) in enumerate(rects):
        for t2, r2 in rects[i + 1 :]:
            shared = r1.intersected(r2)
            assert shared.width() <= 1 or shared.height() <= 4, ((t1, r1), (t2, r2))


def test_lock_screen_busy_checking_and_saving_disables_all_keypad_keys(
    qt_app: QGuiApplication, qt_messages: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert qt_app
    controller = Controller()
    check_started = threading.Event()
    check_release = threading.Event()
    hash_started = threading.Event()
    hash_release = threading.Event()
    real_check = access.check
    real_hash = access.hash_passcode

    def slow_check(people: list[Person], code: str, now: float) -> access.Attempt:
        check_started.set()
        assert check_release.wait(5.0)
        return real_check(people, code, now)

    def slow_hash(code: str) -> str:
        hash_started.set()
        assert hash_release.wait(5.0)
        return real_hash(code)

    monkeypatch.setattr(controller_mod, "check", slow_check)
    monkeypatch.setattr(controller_mod, "hash_passcode", slow_hash)

    qt_messages.clear()
    view = make_view(controller)
    view.show()
    QTest.qWait(50)
    try:
        controller.start("Alex")
        controller.go("admin")
        for digit in demo.ADMIN_PASSCODE:
            controller.lockKey(digit)
        controller.lockOk()

        assert check_started.wait(5.0)
        QTest.qWait(40)
        assert controller.view["lock"]["busy"] is True
        assert controller.view["lock"]["busyText"] == "Checking..."
        assert controller.view["lock"]["canSubmit"] is False
        assert _find_visible_text(view, "Checking...") is not None
        for label in KEYPAD_LABELS:
            assert not _find_visible_btn(view, label).isEnabled(), f"Key {label!r} should be disabled while checking"
        assert _find_visible_btn(view, "Cancel").isEnabled()
        _assert_subtree_no_overlap(_lock_root(view))

        check_release.set()
        wait_for_passcode(controller)
        assert controller.view["screen"] == "admin"

        # Now test passcode creation ("Saving...")
        controller.go("settings")
        controller.choosePasscode("Riley")
        for digit in "5678":
            controller.lockKey(digit)
        controller.lockOk()
        for digit in "5678":
            controller.lockKey(digit)
        controller.lockOk()

        assert hash_started.wait(5.0)
        QTest.qWait(40)
        assert controller.view["lock"]["busy"] is True
        assert controller.view["lock"]["busyText"] == "Saving..."
        assert controller.view["lock"]["confirming"] is True
        assert _find_visible_text(view, "Saving...") is not None
        for label in KEYPAD_LABELS:
            assert not _find_visible_btn(view, label).isEnabled(), f"Key {label!r} should be disabled while saving"
        assert not _find_visible_btn(view, "Start over").isEnabled()
        assert _find_visible_btn(view, "Cancel").isEnabled()
        _assert_subtree_no_overlap(_lock_root(view))

        hash_release.set()
        wait_for_passcode(controller)
        assert not controller.view["lock"]
    finally:
        check_release.set()
        hash_release.set()
        _close_view(view, controller)
    assert not [m for m in qt_messages if ".qml" in m]


def test_lock_screen_shows_immediate_lockout_banner_on_reopen(qt_app: QGuiApplication, qt_messages: list[str]) -> None:
    assert qt_app
    controller = Controller()
    mono = [1000.0]
    wall = [50_000.0]
    controller.monotonic = lambda: mono[0]
    controller.now = lambda: wall[0]

    # Give Alex a passcode so clerk lockout can also be tested.
    alex = replace(controller.till.people["Alex"], passcode=access.hash_passcode("2468"))
    controller.till.keep([alex])

    qt_messages.clear()
    view = make_view(controller)
    view.show()
    QTest.qWait(50)
    try:
        # 1. Lock out the clerk Alex, cancel, and reopen via start("Alex").
        controller.start("Alex")
        for _ in range(5):
            enter(controller, "9999")
        assert controller.view["lock"]["lockoutSeconds"] == 30
        controller.lockCancel()
        assert not controller.view["lock"]

        mono[0] += 5.0
        controller.start("Alex")
        QTest.qWait(40)
        assert controller.view["lock"]["lockoutSeconds"] == 25
        assert controller.view["lock"]["message"] == ""
        assert _find_by_object_name(view, "lockoutBanner")
        assert _find_visible_text(view, "Wait 25 seconds.") is not None
        for label in KEYPAD_LABELS:
            assert not _find_visible_btn(view, label).isEnabled()
        _tap_item(view, _find_visible_btn(view, "2"))
        assert controller.view["lock"]["digitCount"] == 0
        _assert_subtree_no_overlap(_lock_root(view))
        controller.lockCancel()

        # 2. Lock out the admin, cancel, and reopen via _ask_admin (go("admin")).
        controller.go("admin")
        for _ in range(5):
            enter(controller, "0000")
        assert controller.view["lock"]["lockoutSeconds"] == 30
        controller.lockCancel()

        mono[0] += 10.0
        controller.go("admin")
        QTest.qWait(40)
        assert controller.view["lock"]["lockoutSeconds"] == 20
        assert _find_by_object_name(view, "lockoutBanner")
        assert _find_visible_text(view, "Wait 20 seconds.") is not None
        for label in KEYPAD_LABELS:
            assert not _find_visible_btn(view, label).isEnabled()
        _assert_subtree_no_overlap(_lock_root(view))

        # 3. After lockout expires, reopening enables the keypad again.
        controller.lockCancel()
        mono[0] += 25.0
        controller.go("admin")
        QTest.qWait(40)
        assert controller.view["lock"]["lockoutSeconds"] == 0
        assert not _find_by_object_name(view, "lockoutBanner")
        assert _find_visible_btn(view, "1").isEnabled()

        # 4. Clash lockout on Lock("set") also surfaces lockoutSeconds immediately.
        enter(controller)
        controller.go("settings")
        controller.choosePasscode("Riley")
        for _ in range(5):
            enter(controller, demo.ADMIN_PASSCODE)
            enter(controller, demo.ADMIN_PASSCODE)
        controller.lockCancel()
        controller.choosePasscode("Riley")
        QTest.qWait(40)
        assert controller.view["lock"]["lockoutSeconds"] == 30
        assert _find_by_object_name(view, "lockoutBanner")
        assert _find_visible_text(view, "Wait 30 seconds.") is not None
    finally:
        _close_view(view, controller)
    assert not [m for m in qt_messages if ".qml" in m]


def test_lock_screen_start_over_resets_confirmation_in_one_tap(qt_app: QGuiApplication, qt_messages: list[str]) -> None:
    assert qt_app
    controller = Controller()
    qt_messages.clear()
    view = make_view(controller)
    view.show()
    QTest.qWait(50)
    try:
        controller.start("Alex")
        admin(controller, "settings")
        controller.choosePasscode("Riley")
        QTest.qWait(40)
        assert controller.view["lock"]["confirming"] is False
        assert controller.view["lock"]["title"] == "Choose a passcode for Riley"

        for digit in "5678":
            controller.lockKey(digit)
        controller.lockOk()
        QTest.qWait(40)
        assert controller.view["lock"]["confirming"] is True
        assert controller.view["lock"]["title"] == "Type it again"

        controller.lockKey("5")
        controller.lockKey("6")
        assert controller.view["lock"]["digitCount"] == 2
        _assert_subtree_no_overlap(_lock_root(view))

        _tap_item(view, _find_visible_btn(view, "Start over"))
        QTest.qWait(40)
        assert controller.view["lock"]["confirming"] is False
        assert controller.view["lock"]["digitCount"] == 0
        assert controller.view["lock"]["title"] == "Choose a passcode for Riley"
        assert controller._lock is not None and controller._lock.first == "" and controller._lock.entry == ""
    finally:
        _close_view(view, controller)
    assert not [m for m in qt_messages if ".qml" in m]


def test_setup_screen_busy_guards_and_disables_all_controls(
    qt_app: QGuiApplication, qt_messages: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert qt_app
    hash_started = threading.Event()
    hash_release = threading.Event()
    real_hash = access.hash_passcode

    def slow_hash(code: str) -> str:
        hash_started.set()
        assert hash_release.wait(5.0)
        return real_hash(code)

    monkeypatch.setattr(controller_mod, "hash_passcode", slow_hash)

    till = open_trial(tmp_path / "till", demo.PRODUCTS, demo.TAX, demo.people())
    controller = Controller(till)
    qt_messages.clear()
    view = make_view(controller)
    view.show()
    QTest.qWait(50)
    try:
        controller.setupToggleConfirm()
        for _ in range(2):
            for digit in "4821":
                controller.setupKey(digit)
            controller.setupOk()

        assert hash_started.wait(5.0)
        QTest.qWait(40)
        assert controller.view["setup"]["busy"] is True
        assert _find_visible_text(view, "Saving...") is not None
        for label in KEYPAD_LABELS:
            assert not _find_visible_btn(view, label).isEnabled(), (
                f"Setup key {label!r} should be disabled while saving"
            )
        assert not _find_visible_btn(view, "\u2713 I have recorded the recovery key").isEnabled()
        assert not _find_visible_btn(view, "Off (1\u00a2)").isEnabled()
        assert not _find_visible_btn(view, "5\u00a2").isEnabled()
        assert not _find_visible_btn(view, "10\u00a2").isEnabled()
        assert not _find_visible_btn(view, "Start over").isEnabled()
        assert_no_text_overlap(view)

        # Controller slots must reject shop name and cash step edits while busy.
        controller.setupEditShopName()
        controller.setupCashStep(5)
        controller.setupRestart()
        assert controller._naming is None
        assert not controller.view["naming"]
        assert controller.view["setup"]["cashStep"] == 1
        assert controller._setup_first == "4821"

        # Tapping the disabled shop name tile must also not open the naming overlay.
        shop_tiles = _find_by_object_name(view, "setupShopNameTile")
        assert len(shop_tiles) == 1
        _tap_item(view, shop_tiles[0])
        assert controller._naming is None

        hash_release.set()
        wait_for_passcode(controller)
        assert not till.needs_setup
        assert controller.view["screen"] == "start"
    finally:
        hash_release.set()
        _close_view(view, controller)
        till.close()
    assert not [m for m in qt_messages if ".qml" in m]


def test_setup_screen_boxed_slots_and_start_over(
    qt_app: QGuiApplication, qt_messages: list[str], tmp_path: Path
) -> None:
    assert qt_app
    till = open_trial(tmp_path / "till", demo.PRODUCTS, demo.TAX, demo.people())
    controller = Controller(till)
    qt_messages.clear()
    view = make_view(controller)
    view.show()
    QTest.qWait(50)
    try:
        assert controller.view["setup"]["digitCount"] == 0
        slots = _find_by_object_name(view, "passcodeSlot")
        assert len(slots) == 4
        assert [slot.property("filled") for slot in slots] == [False, False, False, False]

        for digit in "12345678":
            controller.setupKey(digit)
        QTest.qWait(40)
        assert controller.view["setup"]["digitCount"] == 8
        assert "12345678" not in str(controller.view["setup"])
        slots = _find_by_object_name(view, "passcodeSlot")
        assert len(slots) == 8
        assert all(slot.property("filled") is True for slot in slots)
        assert_no_text_overlap(view)

        controller.setupToggleConfirm()
        controller.setupOk()
        QTest.qWait(40)
        assert controller.view["setup"]["confirming"] is True
        assert controller.view["setup"]["prompt"] == "Type the admin passcode again"
        controller.setupKey("1")
        controller.setupKey("2")
        QTest.qWait(40)
        slots = _find_by_object_name(view, "passcodeSlot")
        assert len(slots) == 4
        assert [slot.property("filled") for slot in slots] == [True, True, False, False]

        _tap_item(view, _find_visible_btn(view, "Start over"))
        QTest.qWait(40)
        assert controller.view["setup"]["confirming"] is False
        assert controller.view["setup"]["digitCount"] == 0
        assert controller.view["setup"]["prompt"] == "Choose an admin passcode (4 to 8 digits)"
        assert controller._setup_first == "" and controller._setup_entry == ""
    finally:
        _close_view(view, controller)
        till.close()
    assert not [m for m in qt_messages if ".qml" in m]


def test_mixed_role_payout_lockout_allows_unlocked_group_via_touch_and_keyboard(
    qt_app: QGuiApplication, qt_messages: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert qt_app
    controller = Controller()
    mono = [1000.0]
    wall = [50_000.0]
    controller.monotonic = lambda: mono[0]
    controller.now = lambda: wall[0]

    alex = replace(controller.till.people["Alex"], passcode=access.hash_passcode("2468"))
    manager = Person("Manager", admin=True, passcode=access.hash_passcode("5678"))
    controller.till.keep([alex, manager])

    authorised: list[str] = []

    def open_mixed_payout() -> None:
        controller._lock = controller_mod.Lock(
            "payout",
            "Alex",
            message="Confirm payout",
            record=lambda verified: (authorised.append(verified[0].person.name), "")[1] or (verified[0], ""),
        )
        controller._emit()

    def mixed_approvers() -> list[Person]:
        return [*controller.till.admins(), controller.till.people["Alex"]]

    monkeypatch.setattr(controller, "_payout_approvers", mixed_approvers)

    qt_messages.clear()
    view = make_view(controller)
    view.show()
    QTest.qWait(50)
    try:
        # 1. Admin group locked (only Manager has deadline; Admin shares group), Alex unlocked.
        controller._locked_monotonic["Manager"] = mono[0] + 50.0
        open_mixed_payout()
        QTest.qWait(40)
        assert controller.view["lock"]["lockoutSeconds"] == 0
        assert not _find_by_object_name(view, "lockoutBanner")
        for label in ("2", "4", "6", "8", "\u232b"):
            assert _find_visible_btn(view, label).isEnabled()

        # Server-side check remains authoritative: locked admin PIN is rejected without naming anyone.
        enter(controller, demo.ADMIN_PASSCODE)
        QTest.qWait(40)
        assert authorised == []
        assert controller.view["lock"]
        assert "Admin" not in controller.view["lock"]["message"]
        assert "Manager" not in controller.view["lock"]["message"]
        assert "Alex" not in controller.view["lock"]["message"]

        # Touch path: unlocked clerk Alex taps valid PIN on touchscreen.
        for digit in "2468":
            _tap_item(view, _find_visible_btn(view, digit))
        wait_for_passcode(controller)
        assert authorised == ["Alex"]
        assert not controller.view["lock"]

        # Physical keyboard path: unlocked clerk Alex types PIN + Enter while admin group is locked.
        authorised.clear()
        open_mixed_payout()
        QTest.qWait(40)
        assert controller.view["lock"]["lockoutSeconds"] == 0
        for digit in "2468":
            QTest.keyClick(view, getattr(Qt.Key, f"Key_{digit}"))
        assert controller.view["lock"]["canSubmit"] is True
        QTest.keyClick(view, Qt.Key.Key_Return)
        wait_for_passcode(controller)
        assert authorised == ["Alex"]
        assert not controller.view["lock"]

        # 2. Vice versa: admin lockout expired, Alex locked, admin group unlocked.
        authorised.clear()
        mono[0] += 60.0
        wall[0] += 60.0
        controller._locked_monotonic["Alex"] = mono[0] + 40.0
        open_mixed_payout()
        QTest.qWait(40)
        assert controller.view["lock"]["lockoutSeconds"] == 0
        assert not _find_by_object_name(view, "lockoutBanner")
        for digit in demo.ADMIN_PASSCODE:
            _tap_item(view, _find_visible_btn(view, digit))
        wait_for_passcode(controller)
        assert authorised == ["Admin"]
        assert not controller.view["lock"]

        # Physical keyboard path for unlocked admin while clerk is locked.
        authorised.clear()
        open_mixed_payout()
        QTest.qWait(40)
        for digit in demo.ADMIN_PASSCODE:
            QTest.keyClick(view, getattr(Qt.Key, f"Key_{digit}"))
        assert controller.view["lock"]["canSubmit"] is True
        QTest.keyClick(view, Qt.Key.Key_Return)
        wait_for_passcode(controller)
        assert authorised == ["Admin"]
        assert not controller.view["lock"]

        # 3. All groups locked: show earliest expiry (20s, not 50s) and hide locked approver identities.
        controller._locked_monotonic["Manager"] = mono[0] + 50.0
        controller._locked_monotonic["Alex"] = mono[0] + 20.0
        open_mixed_payout()
        QTest.qWait(40)
        assert controller.view["lock"]["lockoutSeconds"] == 20
        assert controller.view["lock"]["canSubmit"] is False
        assert _find_by_object_name(view, "lockoutBanner")
        banner_text = _find_visible_text(view, "Wait 20 seconds.")
        assert banner_text is not None
        rendered = str(banner_text.property("text") or "")
        for name in ("Admin", "Manager", "Alex"):
            assert name not in rendered
        for label in KEYPAD_LABELS:
            assert not _find_visible_btn(view, label).isEnabled()
    finally:
        _close_view(view, controller)
    assert not [m for m in qt_messages if ".qml" in m]


def test_lock_screen_wait_expiration_updates_without_keypad_action(
    qt_app: QGuiApplication, qt_messages: list[str]
) -> None:
    assert qt_app
    controller = Controller()
    mono = [1000.0]
    wall = [50_000.0]
    controller.monotonic = lambda: mono[0]
    controller.now = lambda: wall[0]

    qt_messages.clear()
    view = make_view(controller)
    view.show()
    QTest.qWait(50)
    try:
        controller.go("admin")
        for _ in range(5):
            enter(controller, "0000")
        QTest.qWait(40)
        assert controller.view["lock"]["lockoutSeconds"] == 30
        assert _find_by_object_name(view, "lockoutBanner")
        assert _find_visible_text(view, "Wait 30 seconds.") is not None
        assert controller._lockout_timer.isActive()
        for label in KEYPAD_LABELS:
            assert not _find_visible_btn(view, label).isEnabled()

        # Advance clock while staying on the locked screen: countdown refreshes automatically.
        mono[0] += 29.85
        QTest.qWait(1100)
        assert controller.view["lock"]["lockoutSeconds"] == 1
        assert _find_visible_text(view, "Wait 1 seconds.") is not None
        assert controller._lockout_timer.isActive()

        # Advance past expiry without tapping any disabled keypad key or cancelling.
        mono[0] += 0.25
        QTest.qWait(300)
        assert controller.view["lock"]["lockoutSeconds"] == 0
        assert not controller._lockout_timer.isActive()
        assert not _find_by_object_name(view, "lockoutBanner")
        assert _find_visible_text(view, "Wait ") is None
        for label in ("1", "2", "3", "4", "\u232b"):
            assert _find_visible_btn(view, label).isEnabled()

        # Immediately authorize via touchscreen after automatic expiry.
        for digit in demo.ADMIN_PASSCODE:
            _tap_item(view, _find_visible_btn(view, digit))
        wait_for_passcode(controller)
        assert controller.view["screen"] == "admin"
    finally:
        _close_view(view, controller)
    assert not [m for m in qt_messages if ".qml" in m]


def test_setup_screen_shows_nonblocking_preinstall_notice_at_1024x768(
    qt_app: QGuiApplication, qt_messages: list[str], tmp_path: Path
) -> None:
    """Verify SetupScreen displays a neutral, non-blocking preinstall notice at 1024x768 with no lockout."""
    assert qt_app
    till = open_trial(tmp_path / "till", demo.PRODUCTS, demo.TAX, demo.people())
    controller = Controller(till=till)
    qt_messages.clear()
    view = make_view(controller)
    view.resize(1024, 768)
    view.show()
    QTest.qWait(60)
    try:
        assert controller.view["screen"] == "setup"
        notices = _find_by_object_name(view, "setupPreinstallNotice")
        assert len(notices) == 1
        notice_label = _find_visible_text(view, "Pre-installed on POS hardware?")
        assert notice_label is not None
        notice_text = str(notice_label.property("text") or "")
        assert "supplier" in notice_text.lower()
        assert "production rights" in notice_text.lower()
        assert "never blocks setup" in notice_text.lower()

        _assert_subtree_no_overlap(view.rootObject(), width=1024, height=768)

        # Completing setup requires only recovery key confirmation + admin passcode (no notice lockout).
        _tap_item(view, _find_visible_btn(view, "I have recorded the recovery key"))
        QTest.qWait(30)
        assert controller.view["setup"]["confirmed"] is True
        for digit in "4821":
            _tap_item(view, _find_visible_btn(view, digit))
        _tap_item(view, _find_visible_btn(view, "OK"))
        QTest.qWait(30)
        assert controller.view["setup"]["confirming"] is True
        for digit in "4821":
            _tap_item(view, _find_visible_btn(view, digit))
        _tap_item(view, _find_visible_btn(view, "OK"))
        wait_for_passcode(controller)
        assert not till.needs_setup
        assert controller.view["screen"] == "start"
    finally:
        _close_view(view, controller)
        till.close()
    assert not [m for m in qt_messages if ".qml" in m]
