"""The typing screen's cursor: letters go in, and come out, wherever it is."""

from __future__ import annotations

import os

from PySide6.QtTest import QTest
from ui_helpers import enter, tap

from napos.ui.controller import Controller
from napos.ui.state import Naming
from napos.ui.window import make_view


def test_position_is_kept_from_the_end() -> None:
    naming = Naming("new", "Jam")
    assert naming.cursor == 3
    naming.move_to(1)
    assert naming.cursor == 1
    naming.text = naming.text[:1] + "x" + naming.text[1:]
    assert naming.cursor == 2
    naming.move_to(-5)
    assert naming.cursor == 0
    naming.move_to(99)
    assert naming.cursor == len(naming.text)
    naming.text = ""
    assert naming.cursor == 0


def test_tapping_the_text_and_the_arrows_moves_where_letters_go(app, qt_messages: list[str]) -> None:
    controller = Controller()
    view = make_view(controller)
    view.show()
    QTest.qWait(50)
    controller.start("Alex")
    controller.go("payouts")
    enter(controller)
    controller.payoutTab("payees")
    controller.payoutAdd()
    for letter in "jam":
        controller.nameKey(letter)
    assert (controller.view["naming"]["text"], controller.view["naming"]["cursor"]) == ("Jam", 3)

    tap(view, 33, 116, before_ms=30)  # left of the first letter
    assert controller.view["naming"]["cursor"] == 0
    controller.nameKey("a")
    assert controller.view["naming"]["text"] == "AJam"

    tap(view, 968, 116, before_ms=30)  # right arrow
    tap(view, 968, 116, before_ms=30)
    assert controller.view["naming"]["cursor"] == 3
    controller.nameBack()
    assert (controller.view["naming"]["text"], controller.view["naming"]["cursor"]) == ("AJm", 2)

    tap(view, 880, 116, before_ms=30)  # left arrow
    assert controller.view["naming"]["cursor"] == 1
    QTest.qWait(50)
    if picture := os.environ.get("NAPOS_SHOT"):
        assert view.grabWindow().save(picture), "picture not saved"
    view.close()
    assert not [message for message in qt_messages if ".qml" in message]
