"""End-to-end QML screen tests for preset tare, live scale tare, manual override, and passcodes."""

from __future__ import annotations

import threading
import time

import pytest
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest
from trial import wait_for_passcode

from napos.devices.base import DeviceStatus
from napos.domain.scale import ScaleSimulator, WeighSettings
from napos.ui import controller as controller_mod
from napos.ui.controller import Controller
from napos.ui.window import make_view


def enter_passcode(controller: Controller, code: str = "1234") -> None:
    for digit in code:
        controller.lockKey(digit)
    controller.lockOk()
    wait_for_passcode(controller)


def open_admin(controller: Controller, screen: str = "admin") -> None:
    controller.go(screen)
    while controller.view["lock"]:
        enter_passcode(controller)


def type_digits(controller: Controller, text: str) -> None:
    for ch in text:
        controller.key(ch)


@pytest.fixture
def scale_screen(app, qt_messages: list[str]):
    qt_messages.clear()
    clock = [1000.0]
    scale = ScaleSimulator(connected=True, clock=lambda: clock[0])
    controller = Controller(scale=scale)
    controller.now = lambda: clock[0]
    controller.scale_clock = lambda: clock[0]
    view = make_view(controller)
    view.show()
    QTest.qWait(40)
    yield controller, scale, clock, view
    view.close()
    errors = [m for m in qt_messages if ".qml" in m]
    assert not errors, errors


def test_admin_preset_tare_preloads_and_bills_net_weight(scale_screen) -> None:
    controller, scale, _, _ = scale_screen
    controller.start("Alex")

    # Admin sets 0.025 kg default tare on Cheese ($18.99 / kg).
    open_admin(controller, "admin")
    controller.pick("cheese")
    controller.editTare()
    type_digits(controller, "0.025")
    controller.saveTare()
    assert controller.products["cheese"].tare == 25
    assert controller.view["admin"]["tareText"] == "0.025 kg"

    # Clerk opens Cheese: preset tare is automatically loaded.
    controller.go("sell")
    controller.tap("cheese")
    w = controller.view["weigh"]
    assert w["tareText"] == "0.025 kg"
    assert w["tareSource"] == "Preset"
    assert w["mode"] == "scale"

    # Scale reports 1.157 lb, converted to 0.525 kg gross -> 0.500 kg net -> $9.50.
    scale.set_reading(1157, unit="lb", stable=True)
    controller.refreshScale()
    w = controller.view["weigh"]
    assert w["grossText"] == "0.525 kg"
    assert w["netText"] == "0.5 kg"
    assert w["total"] == "$9.50"
    assert w["valid"]

    # One tap on Add records the net weight line.
    controller.acceptEntry()
    assert controller.view["weigh"] == {}
    row = controller.view["cart"][0]
    assert row["quantity"] == "0.5 kg"
    assert row["total"] == "$9.50"
    assert row["weights"] == "Gross 0.525 \u2212 Tare 0.025 (Preset)"

    # Complete sale and verify receipt lines & refund display.
    controller.go("pay")
    controller.quickCash(0)
    controller.acceptCash()
    assert controller.view["screen"] == "saved"
    assert any(
        "Net 0.5 kg (Gross 0.525 kg, Tare 0.025 kg Preset)" in line for line in controller.view["saved"]["lines"]
    )

    # Refund screen shows net/gross/tare and bases returnable qty on net weight (0.5).
    open_admin(controller, "refund")
    controller.refundOpen(1)
    sold_text = controller.view["refund"]["rows"][0]["sold"]
    assert "Net 0.5 kg" in sold_text and "Gross 0.525 kg" in sold_text and "Tare 0.025 kg Preset" in sold_text


def test_live_scale_tare_capture_and_blocking_conditions(scale_screen) -> None:
    controller, scale, clock, _ = scale_screen
    controller.start("Alex")
    controller.tap("nuts")  # $24.50 / kg, no preset tare

    # No reading yet -> Add and Tare disabled with plain message.
    assert not controller.view["weigh"]["valid"]
    assert not controller.view["weigh"]["canTare"]
    assert controller.view["weigh"]["blocked"] == "No reading from the scale."

    # Unsteady reading -> blocked.
    scale.set_reading(150, unit="kg", stable=False)
    controller.refreshScale()
    assert not controller.view["weigh"]["valid"]
    assert not controller.view["weigh"]["canTare"]
    assert "settle" in controller.view["weigh"]["blocked"].lower()

    # A different scale unit is accepted and converted to the product unit.
    scale.set_reading(150, unit="lb", stable=True)
    controller.refreshScale()
    assert controller.view["weigh"]["valid"]
    assert controller.view["weigh"]["grossText"] == "0.068 kg"
    assert not controller.view["weigh"]["blocked"]

    # Stale reading -> blocked.
    scale.set_reading(150, unit="kg", stable=True, at=clock[0] - 10.0)
    controller.refreshScale()
    assert not controller.view["weigh"]["valid"]
    assert "stale" in controller.view["weigh"]["blocked"].lower()

    # Place empty jar on scale reporting 0.331 lb (0.150 kg rounded) and tap Tare.
    scale.set_reading(331, unit="lb", stable=True)
    controller.refreshScale()
    assert controller.view["weigh"]["canTare"]
    controller.captureTare()
    w = controller.view["weigh"]
    assert w["tareText"] == "0.15 kg"
    assert w["tareSource"] == "Scale"
    # Gross (0.150) == Tare (0.150) -> Add blocked!
    assert not w["valid"]
    assert "more than the tare" in w["blocked"].lower()

    # Fill jar to 1.433 lb (0.650 kg gross) -> 0.500 kg net -> $12.25.
    scale.set_reading(1433, unit="lb", stable=True)
    controller.refreshScale()
    assert controller.view["weigh"]["netText"] == "0.5 kg"
    assert controller.view["weigh"]["total"] == "$12.25"
    assert controller.view["weigh"]["valid"]

    # Even if reading becomes stale right before Add tap, acceptEntry re-checks and refuses.
    clock[0] += 10.0
    controller.acceptEntry()
    assert controller.view["count"] == 0
    assert "stale" in controller.view["message"].lower()

    # Fresh reading succeeds and clears live tare override for next weighing.
    scale.set_reading(1433, unit="lb", stable=True)
    controller.refreshScale()
    controller.acceptEntry()
    assert controller.view["count"] == 1
    assert controller.sale.lines[0].quantity == 500
    assert controller.sale.lines[0].gross_weight == 650
    assert controller.sale.lines[0].tare_weight == 150
    assert controller.sale.lines[0].tare_source == "scale"

    controller.tap("nuts")
    assert controller.view["weigh"]["tareText"] == "0 kg"
    assert controller.view["weigh"]["tareSource"] == "None"


def test_clear_tare_type_tare_and_mode_switch_clearing(scale_screen) -> None:
    controller, _, _, _ = scale_screen
    controller.start("Alex")

    # Configure 0.025 kg preset tare on cheese.
    open_admin(controller, "admin")
    controller.pick("cheese")
    controller.editTare()
    type_digits(controller, "0.025")
    controller.saveTare()
    controller.go("sell")

    controller.tap("cheese")
    assert controller.view["weigh"]["tareSource"] == "Preset"

    # Clear tare sets tare to 0.
    controller.clearTare()
    assert controller.view["weigh"]["tareText"] == "0 kg"
    assert controller.view["weigh"]["tareSource"] == "None"

    # Manual tare sets manual tare up to 3 decimal places.
    controller.startTypeTare()
    assert controller.view["weigh"]["enteringTare"]
    type_digits(controller, "0.045")
    controller.acceptTare()
    assert not controller.view["weigh"]["enteringTare"]
    assert controller.view["weigh"]["tareText"] == "0.045 kg"
    assert controller.view["weigh"]["tareSource"] == "Manual"

    # Switching weighing mode goes back to the product's own tare.
    controller.useManualWeight()
    assert controller.view["weigh"]["mode"] == "manual"
    assert controller.view["weigh"]["tareText"] == "0.025 kg"
    assert controller.view["weigh"]["tareSource"] == "Preset"
    assert controller.view["weigh"]["help"].startswith("Type gross weight, container included")

    # Manual tare + manual weight works cleanly.
    controller.startTypeTare()
    type_digits(controller, "0.05")
    controller.acceptTare()
    type_digits(controller, "0.55")
    assert controller.view["weigh"]["netText"] == "0.5 kg"
    assert controller.view["weigh"]["valid"]
    controller.acceptEntry()
    assert controller.sale.lines[0].typed_weight is True
    assert controller.sale.lines[0].quantity == 500
    assert controller.sale.lines[0].tare_weight == 50
    assert controller.sale.lines[0].tare_source == "manual"


def test_admin_passcode_settings_for_manual_weight_and_manual_tare(scale_screen) -> None:
    controller, _, _, _ = scale_screen
    controller.start("Alex")

    # Enable both settings in Settings screen.
    open_admin(controller, "settings")
    controller.toggleManualWeightAdmin()
    controller.toggleManualTareAdmin()
    assert controller.till.weigh == WeighSettings(manual_weight_admin=True, manual_tare_admin=True)
    controller.go("sell")

    controller.tap("nuts")
    # Tapping Manual tare asks for admin passcode.
    controller.startTypeTare()
    assert controller.view["lock"]["title"] == "Admin passcode"
    enter_passcode(controller, "1234")
    assert not controller.view["lock"]
    assert controller.view["weigh"]["enteringTare"]
    type_digits(controller, "0.1")
    controller.acceptTare()
    assert controller.view["weigh"]["tareSource"] == "Manual"

    # Tapping Manual weight asks for admin passcode.
    controller.useManualWeight()
    assert controller.view["lock"]["title"] == "Admin passcode"
    enter_passcode(controller, "1234")
    assert not controller.view["lock"]
    assert controller.view["weigh"]["mode"] == "manual"
    # Mode switch cleared the manual tare override.
    assert controller.view["weigh"]["tareSource"] == "None"


def test_admin_weigh_overrides_arm_idle_and_reset_on_idle_lock(scale_screen) -> None:
    controller, _, _, _ = scale_screen
    controller.start("Alex")

    open_admin(controller, "settings")
    controller.toggleManualWeightAdmin()
    controller.toggleManualTareAdmin()
    controller.go("sell")

    # Admin manual tare approval arms the idle timer and resets on idle().
    controller.tap("nuts")
    assert not controller._idle.isActive()
    controller.startTypeTare()
    enter_passcode(controller, "1234")
    assert controller._tare_admin_ok
    assert controller._idle.isActive()

    controller.idle()
    assert not controller.view["weigh"]
    assert not controller._idle.isActive()
    assert not controller._tare_admin_ok
    assert not controller._weight_admin_ok

    # Subsequent startTypeTare() requires admin passcode again.
    controller.tap("nuts")
    controller.startTypeTare()
    assert controller.view["lock"]["title"] == "Admin passcode"
    controller.lockCancel()

    # Admin manual weight approval arms the idle timer and resets on idle().
    controller.useManualWeight()
    enter_passcode(controller, "1234")
    assert controller._weight_admin_ok
    assert controller._idle.isActive()

    controller.idle()
    assert not controller.view["weigh"]
    assert not controller._idle.isActive()
    assert not controller._weight_admin_ok
    assert not controller._tare_admin_ok

    # Subsequent useManualWeight() requires admin passcode again.
    controller.tap("nuts")
    controller.useManualWeight()
    assert controller.view["lock"]["title"] == "Admin passcode"
    controller.lockCancel()
    controller.cancelEntry()

    # Defensive reset clears override flags even when another sell panel is active.
    controller._weight_admin_ok = True
    controller._tare_admin_ok = True
    controller.idle()
    assert not controller._weight_admin_ok
    assert not controller._tare_admin_ok


def test_non_admin_weighing_stays_open_across_idle(scale_screen) -> None:
    controller, _, _, _ = scale_screen
    controller.start("Alex")

    controller.tap("nuts")
    assert controller.view["weigh"]
    assert not controller._idle.isActive()

    controller.idle()
    assert controller.view["weigh"]
    assert controller.view["weigh"]["mode"] == "scale"

    controller.useManualWeight()
    assert controller.view["weigh"]["mode"] == "manual"
    assert not controller._idle.isActive()

    controller.idle()
    assert controller.view["weigh"]
    assert controller.view["weigh"]["mode"] == "manual"


def test_idle_dismisses_second_admin_weigh_dialog_and_requires_new_approval_for_next_item(scale_screen) -> None:
    controller, _, _, _ = scale_screen
    controller.start("Alex")

    open_admin(controller, "settings")
    controller.toggleManualWeightAdmin()
    controller.toggleManualTareAdmin()
    controller.go("sell")

    # Approve manual tare on nuts, then open a second admin dialog for manual weight.
    controller.tap("nuts")
    controller.startTypeTare()
    enter_passcode(controller, "1234")
    assert controller._tare_admin_ok
    assert controller._idle.isActive()

    controller.useManualWeight()
    assert controller.view["lock"]["title"] == "Admin passcode"
    assert controller._lock is not None

    # Idle transition resets the weigh panel and dismisses the pending second dialog.
    controller.idle()
    assert not controller.view["weigh"]
    assert not controller.view["lock"]
    assert controller._lock is None
    assert not controller._idle.isActive()
    assert not controller._tare_admin_ok
    assert not controller._weight_admin_ok
    assert controller._weigh is None

    # A subsequent weighed item must obtain its own approval, and cancelling preserves its binding.
    controller.tap("cheese")
    assert controller._weigh == "cheese"
    assert controller.view["weigh"]["mode"] == "scale"
    assert not controller._tare_admin_ok
    assert not controller._weight_admin_ok

    controller.startTypeTare()
    assert controller.view["lock"]["title"] == "Admin passcode"
    controller.lockCancel()
    assert controller._weigh == "cheese"
    assert not controller._tare_admin_ok

    controller.useManualWeight()
    assert controller.view["lock"]["title"] == "Admin passcode"
    enter_passcode(controller, "1234")
    assert controller._weigh == "cheese"
    assert controller._weight_admin_ok
    assert controller.view["weigh"]["mode"] == "manual"
    assert controller._idle.isActive()

    # Reverse direction: manual weight approved on cheese, second dialog open for manual tare.
    controller.startTypeTare()
    assert controller.view["lock"]["title"] == "Admin passcode"

    controller.idle()
    assert not controller.view["weigh"]
    assert not controller.view["lock"]
    assert controller._lock is None
    assert not controller._idle.isActive()
    assert not controller._weight_admin_ok
    assert not controller._tare_admin_ok

    controller.tap("nuts")
    controller.startTypeTare()
    assert controller.view["lock"]["title"] == "Admin passcode"
    controller.lockCancel()
    assert controller._weigh == "nuts"


def test_idle_during_active_second_weigh_verification_blocks_stale_callback_and_preserves_next_item_binding(
    scale_screen, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller, _, _, _ = scale_screen
    controller.start("Alex")

    open_admin(controller, "settings")
    controller.toggleManualWeightAdmin()
    controller.toggleManualTareAdmin()
    controller.go("sell")

    # Approve first override (manual tare) on nuts so the idle timer is armed.
    controller.tap("nuts")
    controller.startTypeTare()
    enter_passcode(controller, "1234")
    assert controller._tare_admin_ok
    assert controller._idle.isActive()

    started = threading.Event()
    release = threading.Event()
    real_check = controller_mod.check
    gate_enabled = [True]

    def gated_check(people, code: str, now: float):
        result = real_check(people, code, now)
        if gate_enabled[0]:
            started.set()
            release.wait(timeout=5.0)
        return result

    monkeypatch.setattr(controller_mod, "check", gated_check)
    try:
        # Start a second admin approval verification (manual weight) on nuts.
        controller.useManualWeight()
        abandoned_lock = controller._lock
        assert abandoned_lock is not None
        abandoned_act = abandoned_lock.act
        assert abandoned_act is not None
        for digit in "1234":
            controller.lockKey(digit)
        controller.lockOk()
        assert started.wait(timeout=5.0)
        assert controller._passcode_verifying

        # Idle fires while the second verification is still running off-thread.
        controller.idle()
        assert not controller.view["weigh"]
        assert not controller.view["lock"]
        assert controller._lock is None
        assert not controller._idle.isActive()
        assert not controller._tare_admin_ok
        assert not controller._weight_admin_ok
        assert controller._weigh is None

        # Open a subsequent weighed item and start its own approval dialog before the late callback finishes.
        controller.tap("cheese")
        assert controller._weigh == "cheese"
        assert controller.view["weigh"]["mode"] == "scale"
        controller.useManualWeight()
        cheese_lock = controller._lock
        assert cheese_lock is not None
        assert cheese_lock is not abandoned_lock
        for digit in "1234":
            controller.lockKey(digit)
        assert not controller.view["lock"]["canSubmit"]

        # Release the abandoned nuts verification and drain Qt events deterministically.
        gate_enabled[0] = False
        release.set()
        deadline = time.monotonic() + 5.0
        while controller._passcode_verifying and time.monotonic() < deadline:
            QGuiApplication.processEvents()
            time.sleep(0.005)
        QGuiApplication.processEvents()
        assert not controller._passcode_verifying

        # Late callback from abandoned nuts must not authorize cheese or clobber its binding/dialog.
        assert controller._weigh == "cheese"
        assert controller.view["weigh"]["mode"] == "scale"
        assert not controller._weight_admin_ok
        assert not controller._tare_admin_ok
        assert not controller._idle.isActive()
        assert controller._lock is cheese_lock
        assert controller.view["lock"]["canSubmit"]

        # Even invoking the stale approval callback directly cannot bind to cheese.
        abandoned_act("Admin")
        assert controller._weigh == "cheese"
        assert controller.view["weigh"]["mode"] == "scale"
        assert not controller._weight_admin_ok

        # Cancelling cheese's lock preserves the cheese item binding.
        controller.lockCancel()
        assert controller._lock is None
        assert controller._weigh == "cheese"
        assert controller.view["weigh"]["mode"] == "scale"
        assert not controller._weight_admin_ok

        # Cheese must obtain its own admin approval.
        controller.useManualWeight()
        assert controller.view["lock"]["title"] == "Admin passcode"
        enter_passcode(controller, "1234")
        assert controller._weigh == "cheese"
        assert controller._weight_admin_ok
        assert controller.view["weigh"]["mode"] == "manual"
        assert controller._idle.isActive()
    finally:
        gate_enabled[0] = False
        release.set()


def preset(controller: Controller, key: str, tare: str) -> None:
    open_admin(controller, "admin")
    controller.pick(key)
    controller.editTare()
    type_digits(controller, tare)
    controller.saveTare()
    controller.go("sell")


def texts(item) -> list:
    """Every visible text item under this one."""
    if not item.isVisible():
        return []
    found = [item] if item.property("truncated") is not None else []
    for child in item.childItems():
        found += texts(child)
    return found


def test_the_screen_follows_the_scale_and_only_the_shown_weight_is_added(scale_screen) -> None:
    controller, scale, _, view = scale_screen
    controller.start("Alex")
    controller.tap("nuts")
    redraws: list[int] = []
    controller.changed.connect(lambda: redraws.append(1))
    scale.set_reading(400)
    QTest.qWait(400)
    assert controller.weighing["netText"] == "0.4 kg" and controller.weighing["valid"]
    assert any(t.property("text") == "0.4 kg" for t in texts(view.rootObject()))
    assert not redraws  # the cart is left alone, so a tap on it is not lost
    scale.set_reading(900)  # heavier in the moment before the tap
    controller.acceptEntry()
    assert controller.view["count"] == 0 and "weight changed" in controller.view["message"].lower()
    assert controller.view["weigh"]["netText"] == "0.9 kg"
    controller.acceptEntry()
    assert controller.sale.lines[0].quantity == 900
    QTest.qWait(300)
    assert not controller._poll.isActive()


def test_changing_mode_restores_the_line_tare_when_weighing_again(scale_screen) -> None:
    controller, scale, _, _ = scale_screen
    controller.start("Alex")
    controller.tap("nuts")
    scale.set_reading(150)
    controller.captureTare()
    scale.set_reading(650)
    controller.refreshScale()
    controller.acceptEntry()
    controller.typeQuantity(0)
    controller.clearTare()
    controller.useManualWeight()
    assert controller.view["weigh"]["tareText"] == "0.15 kg"
    type_digits(controller, "0.75")
    controller.acceptEntry()
    line = controller.sale.lines[0]
    assert (line.quantity, line.gross_weight, line.tare_weight, line.typed_weight) == (600, 750, 150, True)


def test_a_heavier_weight_at_an_admin_price_needs_the_admin(scale_screen) -> None:
    controller, scale, _, _ = scale_screen
    controller.start("Alex")
    preset(controller, "cheese", "0.025")
    controller.tap("cheese")
    scale.set_reading(525)
    controller.refreshScale()
    controller.acceptEntry()
    controller.typeQuantity(0)
    controller.openLineDiscount()
    controller.adminDiscount()
    enter_passcode(controller)
    controller.discountKind("override")
    type_digits(controller, "10")
    controller.applyDiscount()
    assert controller.view["total"] == "$5.00"
    controller.typeQuantity(0)
    controller.clearTare()  # the same reading with no tare is a higher net weight
    assert controller.view["weigh"]["total"] == "$5.25"
    controller.acceptEntry()
    assert controller.view["lock"] and controller.view["total"] == "$5.00"
    enter_passcode(controller)
    assert controller.view["total"] == "$5.25" and controller.sale.lines[0].tare_weight == 0


def test_cart_saved_and_refund_screens_show_everything(scale_screen) -> None:
    controller, _, _, view = scale_screen
    controller.start("Alex")
    preset(controller, "cheese", "0.025")
    controller.tap("cheese")
    controller.useManualWeight()
    type_digits(controller, "10.525")
    controller.acceptEntry()
    controller.typeQuantity(0)
    controller.openLineDiscount()
    controller.adminDiscount()
    enter_passcode(controller)
    controller.discountKind("override")
    type_digits(controller, "12.5")
    controller.applyDiscount()
    QTest.qWait(40)
    shown = texts(view.rootObject())
    for wanted in ("Typed", "Tare 0.025 (Preset)"):
        found = [t for t in shown if wanted in t.property("text")]
        assert found and not any(t.property("truncated") for t in found)
    for key in ("bread", "coffee", "soap", "tea", "juice", "bag", "card"):
        controller.tap(key)
    controller.go("pay")
    controller.quickCash(0)
    controller.acceptCash()
    assert len(controller.view["saved"]["lines"]) == 6 and controller.view["saved"]["more"] == "and 2 more lines"
    controller.newSale()
    open_admin(controller, "refund")
    controller.refundOpen(1)
    controller.refundType(0)
    assert controller.view["refund"]["typing"]["ask"] == (
        "What weight came back, without the container? Up to 10.5 kg net."
    )
    type_digits(controller, "10.525")
    controller.refundTyped()
    assert controller.view["message"] == "Only 10.5 kg net can come back."


def test_offline_scale_warning_and_no_scale_behaviour(app: QGuiApplication) -> None:
    # No scale configured: no offline warning.
    no_scale = Controller(scale=None)
    no_scale.start("Alex")
    no_scale.tap("cheese")
    entry = no_scale.view["weigh"]
    assert entry["scaleConnected"] is False
    assert entry["scaleOffline"] is False
    assert entry["scaleWarning"] == ""
    no_scale.till.close()

    # Connected simulator: no offline warning.
    connected_sim = ScaleSimulator(connected=True)
    with_connected = Controller(scale=connected_sim)
    with_connected.start("Alex")
    with_connected.tap("cheese")
    entry = with_connected.view["weigh"]
    assert entry["scaleConnected"] is True
    assert entry["scaleOffline"] is False
    assert entry["scaleWarning"] == ""
    with_connected.till.close()

    # Disconnected simulator: scaleOffline is True with fallback warning, manual entry still works.
    offline_sim = ScaleSimulator(connected=False)
    with_offline = Controller(scale=offline_sim)
    with_offline.start("Alex")
    with_offline.tap("cheese")
    entry = with_offline.view["weigh"]
    assert entry["scaleConnected"] is False
    assert entry["scaleOffline"] is True
    assert entry["scaleWarning"]
    assert entry["mode"] == "manual"
    type_digits(with_offline, "0.5")
    with_offline.acceptEntry()
    assert with_offline.sale.lines[0].quantity == 500
    assert with_offline.sale.lines[0].typed_weight is True


def test_offline_scale_status_message_surfaces_and_renders_on_disconnect(
    app: QGuiApplication, qt_messages: list[str]
) -> None:
    qt_messages.clear()
    fault_message = "Permission denied on /dev/ttyUSB99. Check access or join the dialout or uucp group."

    class FaultyScale:
        def __init__(self) -> None:
            self.connected = True

        def read(self):
            return None

        def status(self) -> DeviceStatus:
            return DeviceStatus("Scale", connected=self.connected, message="" if self.connected else fault_message)

    scale = FaultyScale()
    controller = Controller(scale=scale)  # type: ignore[arg-type]
    view = make_view(controller)
    view.show()
    try:
        QTest.qWait(40)
        controller.start("Alex")
        controller.tap("nuts")
        assert controller.view["weigh"]["scaleOffline"] is False
        assert controller.view["weigh"]["scaleWarning"] == ""

        # Disconnect while weighing is open and poll updates the screen.
        scale.connected = False
        controller.refreshScale()
        QTest.qWait(40)
        w = controller.weighing
        assert w["scaleOffline"] is True
        assert w["scaleWarning"] == fault_message
        assert w["mode"] == "manual"
        shown = [t.property("text") for t in texts(view.rootObject())]
        assert "Scale offline" in shown
        assert fault_message in shown

        # Manual weight entry remains usable while offline warning is displayed.
        type_digits(controller, "0.25")
        controller.acceptEntry()
        assert controller.sale.lines[0].quantity == 250
    finally:
        view.close()
    errors = [m for m in qt_messages if ".qml" in m]
    assert not errors, errors


def test_scale_freshness_ignores_wall_clock_jumps(app: QGuiApplication) -> None:
    wall = [1_700_000_000.0]
    mono = [1000.0]
    scale = ScaleSimulator(connected=True, clock=lambda: mono[0])
    controller = Controller(scale=scale)
    controller.now = lambda: wall[0]
    controller.scale_clock = lambda: mono[0]
    controller.start("Alex")
    controller.tap("nuts")

    # Live reading captured at mono = 1000.0.
    scale.set_reading(1250, unit="kg", stable=True)
    controller.refreshScale()
    assert controller.view["weigh"]["valid"]
    assert controller.view["weigh"]["netText"] == "1.25 kg"

    # Forward wall-clock jump (+60s) must not mark a fresh monotonic reading stale.
    wall[0] += 60.0
    controller.refreshScale()
    assert controller.view["weigh"]["valid"]
    assert controller.view["weigh"]["blocked"] == ""

    # Backward wall-clock jump (-60s) must not keep a frozen reading fresh past MAX_READING_AGE.
    wall[0] -= 60.0
    mono[0] += 6.0
    controller.refreshScale()
    assert not controller.view["weigh"]["valid"]
    assert "stale" in controller.view["weigh"]["blocked"].lower()

    # Fresh reading again, then acceptEntry succeeds even after another +60s wall-clock step.
    scale.set_reading(1250, unit="kg", stable=True)
    controller.refreshScale()
    assert controller.view["weigh"]["valid"]
    wall[0] += 60.0
    controller.acceptEntry()
    assert controller.view["count"] == 1
    assert controller.sale.lines[0].quantity == 1250
