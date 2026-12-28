"""The last digit of a passcode answers it: no OK."""

from __future__ import annotations

from PySide6.QtGui import QGuiApplication
from trial import wait_for_passcode

from napos import demo
from napos.domain.access import Person
from napos.services import access
from napos.ui.controller import Controller


def test_a_wrong_passcode_of_full_length_is_refused_without_ok(qt_app: QGuiApplication) -> None:
    controller = Controller()
    controller.start("Alex")
    controller.go("admin")

    for digit in "9" * (len(demo.ADMIN_PASSCODE) - 1):
        controller.lockTap(digit)
    assert controller._lock is not None and controller._lock.entry
    controller.lockTap("9")
    wait_for_passcode(controller)

    assert controller._lock is not None and controller._lock.entry == ""
    assert controller.view["lock"]["message"] == "Wrong passcode."


def test_the_right_passcode_is_accepted_on_its_last_digit(qt_app: QGuiApplication) -> None:
    controller = Controller()
    controller.start("Alex")
    controller.go("admin")

    for digit in demo.ADMIN_PASSCODE:
        controller.lockTap(digit)
    wait_for_passcode(controller)

    assert controller._lock is None


def test_typed_digits_wait_for_enter_because_a_scanner_types_too(qt_app: QGuiApplication) -> None:
    controller = Controller()
    controller.start("Alex")
    controller.go("admin")

    for digit in demo.ADMIN_PASSCODE:
        controller.lockKey(digit)

    assert controller._lock is not None and controller._lock.entry == demo.ADMIN_PASSCODE


def test_an_older_passcode_learns_its_length_the_first_time_it_is_right() -> None:
    saved = access.hash_passcode("2580").partition("#")[0]
    person = Person("Admin", admin=True, passcode=saved)

    assert access.length(person.passcode) == 0
    assert access.check([person], "2580", 0.0).person is person
    assert access.length(person.passcode) == 4
    assert access.check([person], "2580", 0.0).person is person
