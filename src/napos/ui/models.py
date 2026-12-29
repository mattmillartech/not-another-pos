"""Persistent QAbstractListModel instances for sell screen lists.

Keeping stable list models lets Qt Quick Repeaters reuse delegates across taps,
page turns, and category switches instead of destroying and rebuilding visual
subtrees on every update.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from PySide6.QtCore import (
    Property,
    QAbstractListModel,
    QByteArray,
    QModelIndex,
    QObject,
    QPersistentModelIndex,
    Qt,
    Signal,
    SignalInstance,
)
from PySide6.QtQml import QmlElement, QmlUncreatable

QML_IMPORT_NAME = "Napos"
QML_IMPORT_MAJOR_VERSION = 1

_INVALID_INDEX = QModelIndex()
_USER_ROLE = int(Qt.ItemDataRole.UserRole)


def _build_roles(
    fields: tuple[tuple[str, bytes], ...],
) -> tuple[tuple[str, ...], tuple[int, ...], dict[int, QByteArray], dict[int, int]]:
    keys = tuple(key for key, _ in fields)
    role_ids = tuple(_USER_ROLE + 1 + i for i in range(len(fields)))
    role_names = {role_id: QByteArray(name) for role_id, (_, name) in zip(role_ids, fields, strict=True)}
    role_to_col = {role_id: i for i, role_id in enumerate(role_ids)}
    return keys, role_ids, role_names, role_to_col


def _sync_rows(
    model: QAbstractListModel,
    stored: list[tuple[Any, ...]],
    incoming: list[tuple[Any, ...]],
    role_ids: tuple[int, ...],
    count_changed: SignalInstance,
) -> None:
    """Diff incoming row tuples against stored rows in place without resetting the model."""
    old_count = len(stored)
    new_count = len(incoming)
    common = min(old_count, new_count)
    for row in range(common):
        old_values = stored[row]
        new_values = incoming[row]
        if old_values == new_values:
            continue
        changed_roles = [
            role_id
            for role_id, old_val, new_val in zip(role_ids, old_values, new_values, strict=True)
            if old_val != new_val
        ]
        stored[row] = new_values
        idx = model.index(row, 0)
        model.dataChanged.emit(idx, idx, changed_roles)
    if new_count > old_count:
        model.beginInsertRows(_INVALID_INDEX, old_count, new_count - 1)
        stored.extend(incoming[old_count:])
        model.endInsertRows()
        count_changed.emit()
    elif new_count < old_count:
        model.beginRemoveRows(_INVALID_INDEX, new_count, old_count - 1)
        del stored[new_count:]
        model.endRemoveRows()
        count_changed.emit()


_TILE_KEYS, _TILE_ROLE_IDS, _TILE_ROLE_NAMES, _TILE_ROLE_TO_COL = _build_roles(
    (
        ("key", b"key"),
        ("picture", b"picture"),
        ("name", b"name"),
        ("price", b"price"),
        ("unitPrice", b"unitPrice"),
        ("packPrice", b"packPrice"),
        # Named stockLeft in QML so it does not collide with QQuickItem.left anchor line.
        ("left", b"stockLeft"),
        ("lowStock", b"lowStock"),
        ("grouped", b"grouped"),
        ("group", b"group"),
        ("category", b"category"),
    )
)

_CART_KEYS, _CART_ROLE_IDS, _CART_ROLE_NAMES, _CART_ROLE_TO_COL = _build_roles(
    (
        # Named lineIndex in QML so it does not collide with Repeater's built-in delegate index.
        ("index", b"lineIndex"),
        ("name", b"name"),
        ("detail", b"detail"),
        ("note", b"note"),
        ("quantity", b"quantity"),
        ("weights", b"weights"),
        ("weighed", b"weighed"),
        ("packName", b"packName"),
        ("canDropPack", b"canDropPack"),
        ("canStepDown", b"canStepDown"),
        ("editing", b"editing"),
        ("custom", b"custom"),
        ("taxExempt", b"taxExempt"),
        ("giftCard", b"giftCard"),
        ("total", b"total"),
    )
)

_CATEGORY_ROLE_ID = _USER_ROLE + 1
_CATEGORY_ROLE_IDS = (_CATEGORY_ROLE_ID,)
_CATEGORY_ROLE_NAMES: dict[int, QByteArray] = {_CATEGORY_ROLE_ID: QByteArray(b"name")}


@QmlElement
@QmlUncreatable("Use the model supplied by the controller")  # type: ignore[operator]  # PySide omits the decorator call in its stubs.
class TileListModel(QAbstractListModel):
    """Persistent list model for visible sell screen product tiles."""

    countChanged = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._rows: list[tuple[Any, ...]] = []

    @Property(int, notify=countChanged)
    def count(self) -> int:
        return len(self._rows)

    def rowCount(self, parent: QModelIndex | QPersistentModelIndex = _INVALID_INDEX) -> int:
        if parent.isValid():
            return 0
        return len(self._rows)

    def data(self, index: QModelIndex | QPersistentModelIndex, role: int = int(Qt.ItemDataRole.DisplayRole)) -> Any:
        if not index.isValid():
            return None
        row = index.row()
        if row < 0 or row >= len(self._rows):
            return None
        col = _TILE_ROLE_TO_COL.get(role)
        if col is None:
            return None
        return self._rows[row][col]

    def roleNames(self) -> dict[int, QByteArray]:
        return _TILE_ROLE_NAMES

    def sync(self, tiles: Sequence[Mapping[str, Any]]) -> None:
        incoming = [tuple(tile[k] for k in _TILE_KEYS) for tile in tiles]
        _sync_rows(self, self._rows, incoming, _TILE_ROLE_IDS, self.countChanged)


@QmlElement
@QmlUncreatable("Use the model supplied by the controller")  # type: ignore[operator]  # PySide omits the decorator call in its stubs.
class CartListModel(QAbstractListModel):
    """Persistent list model for visible cart rows."""

    countChanged = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._rows: list[tuple[Any, ...]] = []
        self._lines: list[object] = []

    @Property(int, notify=countChanged)
    def count(self) -> int:
        return len(self._rows)

    def rowCount(self, parent: QModelIndex | QPersistentModelIndex = _INVALID_INDEX) -> int:
        if parent.isValid():
            return 0
        return len(self._rows)

    def data(self, index: QModelIndex | QPersistentModelIndex, role: int = int(Qt.ItemDataRole.DisplayRole)) -> Any:
        if not index.isValid():
            return None
        row = index.row()
        if row < 0 or row >= len(self._rows):
            return None
        col = _CART_ROLE_TO_COL.get(role)
        if col is None:
            return None
        return self._rows[row][col]

    def roleNames(self) -> dict[int, QByteArray]:
        return _CART_ROLE_NAMES

    def sync(self, rows: Sequence[Mapping[str, Any]]) -> None:
        incoming = [tuple(row[k] for k in _CART_KEYS) for row in rows]
        lines = [row.get("lineIdentity") for row in rows]
        replaced = any(a is not b for a, b in zip(self._lines, lines, strict=False))
        self._lines = lines
        # Do not retarget a pressed button when the visible cart window moves.
        if replaced or any(old[:2] != new[:2] for old, new in zip(self._rows, incoming, strict=False)):
            count_changed = len(self._rows) != len(incoming)
            self.beginResetModel()
            self._rows = incoming
            self.endResetModel()
            if count_changed:
                self.countChanged.emit()
            return
        _sync_rows(self, self._rows, incoming, _CART_ROLE_IDS, self.countChanged)


@QmlElement
@QmlUncreatable("Use the model supplied by the controller")  # type: ignore[operator]  # PySide omits the decorator call in its stubs.
class CategoryListModel(QAbstractListModel):
    """Persistent list model for visible sell screen category tabs."""

    countChanged = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._rows: list[tuple[str]] = []

    @Property(int, notify=countChanged)
    def count(self) -> int:
        return len(self._rows)

    def rowCount(self, parent: QModelIndex | QPersistentModelIndex = _INVALID_INDEX) -> int:
        if parent.isValid():
            return 0
        return len(self._rows)

    def data(self, index: QModelIndex | QPersistentModelIndex, role: int = int(Qt.ItemDataRole.DisplayRole)) -> Any:
        if not index.isValid() or role != _CATEGORY_ROLE_ID:
            return None
        row = index.row()
        if row < 0 or row >= len(self._rows):
            return None
        return self._rows[row][0]

    def roleNames(self) -> dict[int, QByteArray]:
        return _CATEGORY_ROLE_NAMES

    def sync(self, categories: Sequence[str]) -> None:
        incoming = [(name,) for name in categories]
        _sync_rows(self, self._rows, incoming, _CATEGORY_ROLE_IDS, self.countChanged)
