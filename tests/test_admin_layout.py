"""The Products cards, the totals at the close, and the foot of a report."""

from __future__ import annotations

import base64
from collections.abc import Iterator
from dataclasses import replace

import pytest
from PySide6.QtCore import QRectF
from PySide6.QtGui import QGuiApplication
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest
from ui_helpers import ScreenHarness

# One transparent pixel: all that matters here is that the product has a picture.
PIXEL = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)


@pytest.fixture
def shop(qt_app: QGuiApplication, qt_messages: list[str]) -> Iterator[ScreenHarness]:
    assert qt_app
    harness = ScreenHarness(messages=qt_messages, start_clerk="Alex")
    yield harness
    harness.close()
    assert not [message for message in qt_messages if ".qml" in message]


def item(shop: ScreenHarness, name: str) -> QQuickItem:
    QTest.qWait(50)
    root = shop.view.rootObject()
    assert root is not None

    def look(node: QQuickItem) -> QQuickItem | None:
        if node.objectName() == name and node.isVisible():
            return node
        return next((found for child in node.childItems() if (found := look(child))), None)

    found = look(root)
    assert found is not None, name
    return found


def box(node: QQuickItem) -> QRectF:
    return node.mapRectToScene(node.boundingRect())


def pictured(shop: ScreenHarness) -> None:
    app = shop.app
    app.till.put_product(replace(app.products["honey"], picture=PIXEL))
    shop.admin("admin")
    app.pick("honey")


@pytest.mark.parametrize("away", ["price", "rename"])
def test_a_question_about_the_picture_does_not_wait_behind_another_job(shop: ScreenHarness, away: str) -> None:
    pictured(shop)
    shop.tap("Remove picture")
    shop.read("Keep picture")
    if away == "price":
        shop.app.editPrice()
        QTest.qWait(30)
        shop.app.pick("honey")
    else:
        shop.app.renameProduct()
        QTest.qWait(30)
        shop.app.nameCancel()
    # Still asking would put "Remove the picture" where "Receive stock" is.
    shop.read("Remove picture")
    shop.read("Receive stock")
    assert shop.app.products["honey"].picture


def test_keeping_the_picture_stands_where_removing_it_was(shop: ScreenHarness) -> None:
    pictured(shop)
    remove = box(shop.button("Remove picture"))
    shop.tap("Remove picture")
    assert box(shop.button("Keep picture")) == remove
