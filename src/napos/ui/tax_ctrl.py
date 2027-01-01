"""Sales tax settings screen as a composed QObject sub-controller."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import Any

from PySide6.QtCore import Property, QObject, Signal, Slot
from PySide6.QtQml import QmlElement, QmlUncreatable

from ..domain.sale import Sale
from ..domain.tax import TaxRate, TaxSettings
from .state import ShellHost


def _percent(points: int) -> str:
    whole, part = divmod(points, 100)
    return f"{whole}.{part:02d}".rstrip("0").rstrip(".") + "%"


QML_IMPORT_NAME = "Napos"
QML_IMPORT_MAJOR_VERSION = 1


@QmlElement
@QmlUncreatable("Use the controller supplied by the till")  # type: ignore[operator]  # PySide omits the decorator call in its stubs.
class TaxController(QObject):
    """Composed QObject sub-controller behind TaxScreen.qml."""

    changed = Signal()

    def __init__(
        self,
        host: ShellHost,
        *,
        sale: Callable[[], Sale],
        get_entry: Callable[[], str],
        set_entry: Callable[[str], None],
        typed_cents: Callable[[], int | None],
        clear_new_code: Callable[[], None],
        save: Callable[[Callable[[], Any]], bool],
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._host = host
        self._sale = sale
        self._get_entry = get_entry
        self._set_entry = set_entry
        self._typed_cents = typed_cents
        self._clear_new_code = clear_new_code
        self._save = save
        self.rate: str | None = None  # tax rate whose percentage is being typed
        self.rate_added = False  # it was added just now, so Cancel takes it away again

    @property
    def _tax(self) -> TaxSettings:
        return self._host.till.tax

    def build_view(self) -> dict[str, Any]:
        rate_typed = self._typed_cents() if self.rate is not None else None
        rate_invalid = self.rate is not None and self._get_entry() != "" and (rate_typed is None or rate_typed > 10000)
        return {
            "enabled": self._tax.enabled,
            "included": self._tax.included,
            "noDefault": not self._tax.default,
            "editing": next((r.name for r in self._tax.rates if r.key == self.rate), ""),
            "canSaveRate": self.rate is not None and rate_typed is not None and 0 <= rate_typed <= 10000,
            "rateHint": "Type a percentage from 0 to 100, such as 7.25." if rate_invalid else "",
            "rates": [
                {"key": r.key, "name": r.name, "percent": _percent(r.points), "isDefault": r.key == self._tax.default}
                for r in self._tax.rates
            ],
        }

    @Property(dict, notify=changed)
    def view(self) -> dict[str, Any]:
        data = self.build_view()
        data["entry"] = self._get_entry()
        return data

    def _set_tax(self, **changes: object) -> None:
        if not self._host.elevated():
            return
        settings = replace(self._tax, **changes)  # type: ignore[arg-type]
        if self._save(lambda: self._host.till.set_tax(settings)):
            self._sale().tax = self._tax  # lines already in the basket keep their rate
            self._host.emit()

    @Slot()
    def toggleTax(self) -> None:
        self._set_tax(enabled=not self._tax.enabled)

    @Slot()
    def toggleTaxIncluded(self) -> None:
        self._set_tax(included=not self._tax.included)

    @Slot(str)
    def defaultRate(self, key: str) -> None:
        self._set_tax(default=key)

    @Slot(str)
    def editRate(self, key: str) -> None:
        self.rate = key
        self.rate_added = False
        self._set_entry("")
        self._clear_new_code()
        self._host.emit()

    @Slot()
    def cancelRate(self) -> None:
        """Leave the rate as it was. One added just now goes again, unless it is the default already."""
        key, added = self.rate, self.rate_added
        self.rate, self.rate_added = None, False
        self._set_entry("")
        if added and key != self._tax.default:
            self._set_tax(rates=tuple(r for r in self._tax.rates if r.key != key))
        else:
            self._host.emit()

    def drop_new_rate(self) -> None:
        """Stop typing a rate. One added just now and never saved goes again, as with Cancel."""
        key, added = self.rate, self.rate_added
        self.rate, self.rate_added = None, False
        if key is None or not added or key == self._tax.default:
            return
        settings = replace(self._tax, rates=tuple(r for r in self._tax.rates if r.key != key))
        if self._save(lambda: self._host.till.set_tax(settings)):
            self._sale().tax = self._tax

    @Slot()
    def saveRate(self) -> None:
        typed = self._typed_cents()  # two decimals of a percent are hundredths of it
        if self.rate is None:
            return
        if typed is None or typed > 10000:
            self._host.emit("Type a percentage from 0 to 100, such as 7.25.")
            return
        key = self.rate
        self.rate = None
        self._set_entry("")
        self._set_tax(rates=tuple(replace(r, points=typed) if r.key == key else r for r in self._tax.rates))

    @Slot()
    def addRate(self) -> None:
        if not self._host.elevated():
            return
        number = len(self._tax.rates) + 1
        if number > 5:
            return
        rate = TaxRate(f"rate{number}", f"Rate {number}", 0)
        self.rate = rate.key
        self.rate_added = True
        self._set_entry("")
        self._clear_new_code()
        self._set_tax(rates=(*self._tax.rates, rate))
