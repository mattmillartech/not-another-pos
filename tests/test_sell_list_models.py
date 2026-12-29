"""Unit and offscreen QML regression tests for persistent sell screen list models."""

from __future__ import annotations

import os
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_BACKEND", "software")

import shiboken6
from PySide6.QtCore import QModelIndex, QUrl, qInstallMessageHandler
from PySide6.QtGui import QGuiApplication
from PySide6.QtQuick import QQuickItem, QQuickView

from napos import demo
from napos.domain.money import ONE
from napos.domain.sale import Product
from napos.domain.shop import ShopProfile
from napos.services.till import open_demo
from napos.ui.controller import Controller
from napos.ui.models import CartListModel, CategoryListModel, TileListModel
from napos.ui.window import make_view


@pytest.fixture(scope="module")
def app() -> QGuiApplication:
    instance = QGuiApplication.instance()
    if isinstance(instance, QGuiApplication):
        return instance
    return QGuiApplication([])


def _role_id(model: TileListModel | CartListModel | CategoryListModel, name: bytes) -> int:
    for role, role_name in model.roleNames().items():
        if bytes(role_name.data()) == name:
            return role
    raise AssertionError(f"Role {name!r} not found")


def _sample_tile(
    key: str, *, left: str = "10 left", low_stock: bool = False, picture: str = "image://pictures/product/p1"
) -> dict[str, Any]:
    return {
        "key": key,
        "picture": picture,
        "name": f"Item {key}",
        "price": "$2.50",
        "unitPrice": "$2.50",
        "packPrice": "",
        "left": left,
        "lowStock": low_stock,
        "grouped": False,
        "group": "",
        "category": "Drinks",
    }


def _sample_cart_row(line_index: int, *, quantity: str = "1", total: str = "$2.50") -> dict[str, Any]:
    return {
        "index": line_index,
        "name": f"Item {line_index}",
        "detail": "$2.50 each",
        "note": "",
        "quantity": quantity,
        "weights": "",
        "weighed": False,
        "packName": "",
        "canDropPack": False,
        "canStepDown": False,
        "editing": False,
        "custom": False,
        "taxExempt": False,
        "giftCard": False,
        "total": total,
    }


def test_tile_model_emits_only_changed_roles_without_reset() -> None:
    model = TileListModel()
    data_changes: list[tuple[int, int, list[int]]] = []
    inserts: list[tuple[int, int]] = []
    removes: list[tuple[int, int]] = []
    resets: list[bool] = []
    count_signals: list[int] = []

    model.dataChanged.connect(lambda tl, br, roles: data_changes.append((tl.row(), br.row(), list(roles))))
    model.rowsInserted.connect(lambda _p, first, last: inserts.append((first, last)))
    model.rowsRemoved.connect(lambda _p, first, last: removes.append((first, last)))
    model.modelReset.connect(lambda: resets.append(True))
    model.countChanged.connect(lambda: count_signals.append(model.count))

    tiles = [_sample_tile(f"p{i}") for i in range(4)]
    model.sync(tiles)
    assert model.count == 4
    assert model.rowCount() == 4
    assert inserts == [(0, 3)]
    assert count_signals == [4]
    assert not data_changes
    assert not resets

    # Identical sync emits nothing.
    inserts.clear()
    count_signals.clear()
    model.sync(tiles)
    assert not data_changes
    assert not inserts
    assert not removes
    assert not count_signals

    # Stock-counted tap updates only row 1's stockLeft role; picture and other roles stay quiet.
    updated = [*tiles]
    updated[1] = _sample_tile("p1", left="9 left")
    model.sync(updated)

    stock_left_role = _role_id(model, b"stockLeft")
    picture_role = _role_id(model, b"picture")
    assert data_changes == [(1, 1, [stock_left_role])]
    assert picture_role not in data_changes[0][2]
    assert model.data(model.index(1, 0), stock_left_role) == "9 left"
    assert not inserts
    assert not removes
    assert not count_signals
    assert not resets

    # Partial page and empty search shrink without resetting.
    data_changes.clear()
    model.sync(updated[:2])
    assert model.count == 2
    assert removes == [(2, 3)]
    assert count_signals == [2]

    model.sync([])
    assert model.count == 0
    assert removes == [(2, 3), (0, 1)]
    assert count_signals == [2, 0]
    assert not resets


def test_cart_model_preserves_line_index_and_diffs_in_place() -> None:
    model = CartListModel()
    data_changes: list[tuple[int, int, list[int]]] = []
    inserts: list[tuple[int, int]] = []
    removes: list[tuple[int, int]] = []
    resets: list[bool] = []

    model.dataChanged.connect(lambda tl, br, roles: data_changes.append((tl.row(), br.row(), list(roles))))
    model.rowsInserted.connect(lambda _p, first, last: inserts.append((first, last)))
    model.rowsRemoved.connect(lambda _p, first, last: removes.append((first, last)))
    model.modelReset.connect(lambda: resets.append(True))

    rows = [_sample_cart_row(16 + i) for i in range(4)]
    model.sync(rows)
    assert model.count == 4
    line_index_role = _role_id(model, b"lineIndex")
    assert [model.data(model.index(i, 0), line_index_role) for i in range(4)] == [16, 17, 18, 19]

    inserts.clear()
    updated = [*rows]
    updated[3] = _sample_cart_row(19, quantity="2", total="$5.00")
    model.sync(updated)

    qty_role = _role_id(model, b"quantity")
    total_role = _role_id(model, b"total")
    assert data_changes == [(3, 3, [qty_role, total_role])]
    assert not inserts
    assert not removes
    assert not resets

    model.sync([_sample_cart_row(17 + i) for i in range(4)])
    assert resets == [True]
    first, second = object(), object()
    model.sync([_sample_cart_row(17) | {"lineIdentity": first}])
    resets.clear()
    model.sync([_sample_cart_row(17) | {"lineIdentity": second}])
    assert resets == [True]
    assert model.data(model.index(0, 0), line_index_role) == 17

    # Invalid index returns None safely.
    assert model.data(QModelIndex(), qty_role) is None
    assert model.rowCount(model.index(0, 0)) == 0


def test_category_model_reuses_rows_when_turning_pages() -> None:
    model = CategoryListModel()
    data_changes: list[tuple[int, int, list[int]]] = []
    inserts: list[tuple[int, int]] = []
    removes: list[tuple[int, int]] = []
    resets: list[bool] = []

    model.dataChanged.connect(lambda tl, br, roles: data_changes.append((tl.row(), br.row(), list(roles))))
    model.rowsInserted.connect(lambda _p, first, last: inserts.append((first, last)))
    model.rowsRemoved.connect(lambda _p, first, last: removes.append((first, last)))
    model.modelReset.connect(lambda: resets.append(True))

    model.sync(["Favourites", "Cat0", "Cat1", "Cat2"])
    inserts.clear()

    model.sync(["Favourites", "Cat3", "Cat4", "Cat5"])
    name_role = _role_id(model, b"name")
    # Row 0 ("Favourites") did not change; rows 1..3 updated in place.
    assert data_changes == [
        (1, 1, [name_role]),
        (2, 2, [name_role]),
        (3, 3, [name_role]),
    ]
    assert not inserts
    assert not removes
    assert not resets


def _walk(item: QQuickItem) -> list[QQuickItem]:
    found = [item]
    for child in item.childItems():
        found.extend(_walk(child))
    return found


def _tile_delegates(view: QQuickView) -> list[QQuickItem]:
    grid_container = view.rootObject().findChild(QQuickItem, "productGridContainer")
    assert grid_container is not None
    grid = next(c for c in grid_container.childItems() if c.metaObject().className() == "QQuickGrid")
    return [c for c in grid.childItems() if c.metaObject().className().startswith("QQuickRectangle")]


def _cart_delegates(view: QQuickView) -> list[QQuickItem]:
    return [
        item
        for item in _walk(view.rootObject())
        if item.isVisible()
        and item.metaObject().className().startswith("QQuickRectangle")
        and int(item.width()) == 400
        and int(item.height()) == 90
    ]


def _category_delegates(view: QQuickView) -> list[QQuickItem]:
    return [
        item
        for item in _walk(view.rootObject())
        if item.isVisible()
        and item.metaObject().className().startswith("Btn_")
        and int(item.width()) == 113
        and int(item.height()) == 56
        and not str(item.property("text")).startswith("More")
    ]


def test_sell_screen_reuses_tile_cart_and_category_delegates(app: QGuiApplication) -> None:
    """Stock-counted taps and category page turns must reuse visible delegates without QML warnings."""
    messages: list[str] = []
    previous_handler = qInstallMessageHandler(lambda _kind, _ctx, text: messages.append(text))

    products = [
        Product(
            key=f"p{i:04d}",
            name=f"Product {i:04d}",
            price=150 + (i % 50) * 10,
            category=f"Cat{i % 10}",
            stock=100_000 * ONE,
        )
        for i in range(500)
    ]
    till = open_demo(
        products,
        demo.TAX,
        demo.METHODS,
        demo.people(),
        shop=ShopProfile(name=demo.SHOP, cash_step=demo.CASH_STEP),
    )
    ctrl = Controller(till)
    view = make_view(ctrl)
    view.show()
    try:
        ctrl.start("Alex")
        for i in range(1, 20):
            ctrl.tap(f"p{i:04d}")
        ctrl.tap("p0000")
        app.processEvents()

        tiles_before = _tile_delegates(view)
        cart_before = _cart_delegates(view)
        assert len(tiles_before) == 16
        assert len(cart_before) == 4
        tile_ptrs_before = [shiboken6.getCppPointer(d)[0] for d in tiles_before]
        cart_ptrs_before = [shiboken6.getCppPointer(d)[0] for d in cart_before]

        # Stock-counted tap updates p0000 in both tile 0 and cart row 3 without recreating delegates.
        ctrl.tap("p0000")
        app.processEvents()

        tiles_after = _tile_delegates(view)
        cart_after = _cart_delegates(view)
        assert [shiboken6.getCppPointer(d)[0] for d in tiles_after] == tile_ptrs_before
        assert [shiboken6.getCppPointer(d)[0] for d in cart_after] == cart_ptrs_before
        assert tiles_after[0].property("stockLeft") == "99998 left"
        assert cart_after[3].property("quantity") == "2"

        # Turning category pages keeps all 4 category tab delegates alive.
        cats_before = _category_delegates(view)
        assert len(cats_before) == 4
        cat_ptrs_before = [shiboken6.getCppPointer(d)[0] for d in cats_before]
        labels_before = [str(c.property("text")) for c in cats_before]

        ctrl.turnCategories(1)
        app.processEvents()

        cats_after = _category_delegates(view)
        assert [shiboken6.getCppPointer(d)[0] for d in cats_after] == cat_ptrs_before
        labels_after = [str(c.property("text")) for c in cats_after]
        assert labels_after[0] == labels_before[0] == "Favourites"
        assert labels_after[1:] != labels_before[1:]

        # Empty search renders the empty-grid state via tileModel.count === 0.
        ctrl.openSearch()
        for ch in "zzznomatch":
            ctrl.nameKey(ch)
        ctrl.nameOk()
        app.processEvents()
        assert ctrl.tileModel.count == 0
        assert len(_tile_delegates(view)) == 0
        empty_labels = [
            item
            for item in _walk(view.rootObject())
            if item.isVisible() and item.property("text") == "No matching products"
        ]
        assert len(empty_labels) == 1

        ctrl.clearSearch()
        app.processEvents()
        assert ctrl.tileModel.count == 16
        assert len(_tile_delegates(view)) == 16

        # Existing dictionary contracts remain intact.
        assert len(ctrl.sell["tiles"]) == 16
        assert len(ctrl.sell["categories"]) == 4
        assert len(ctrl.cart["cart"]) == 4
    finally:
        view.setSource(QUrl())
        view.close()
        ctrl.close()
        qInstallMessageHandler(previous_handler)

    assert not [m for m in messages if ".qml" in m], messages
