"""Settings > Promotions as a composed QObject sub-controller. See services/promotions.py."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtCore import Property, QObject, Signal, Slot
from PySide6.QtQml import QmlElement, QmlUncreatable

from ..domain.sale import Sale
from ..services.promotions import PromotionDesk
from ..services.till import SaveFailed
from .state import Good, ShellHost

QML_IMPORT_NAME = "Napos"
QML_IMPORT_MAJOR_VERSION = 1


@QmlElement
@QmlUncreatable("Use the controller supplied by the till")  # type: ignore[operator]  # PySide omits the decorator call in its stubs.
class PromotionController(QObject):
    """Composed QObject sub-controller behind PromotionsScreen.qml."""

    changed = Signal()

    def __init__(
        self,
        host: ShellHost,
        *,
        sale: Callable[[], Sale],
        get_entry: Callable[[], str],
        set_entry: Callable[[str], None],
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._host = host
        self._sale = sale
        self._get_entry = get_entry
        self._set_entry = set_entry
        self._promotions = PromotionDesk(self._host.till)

    def reset(self) -> None:
        self._promotions = PromotionDesk(self._host.till)
        self._set_entry("")

    def build_view(self) -> dict[str, Any]:
        return self._promotions.view()

    @Property(dict, notify=changed)
    def view(self) -> dict[str, Any]:
        if not (self._host.elevated() and self._host.screen() == "promotions"):
            return {}
        data = self.build_view()
        data["entry"] = self._get_entry()
        return data

    def sync_promotions(self) -> None:
        sale = self._sale()
        if not sale.frozen:
            sale.promotions = tuple(self._host.till.promotions)
            sale._invalidate_pricing()

    def _promo_does(self, act: Callable[[], object], *, message: str = "") -> None:
        if not (self._host.elevated() and self._host.screen() == "promotions"):
            return
        try:
            act()
        except SaveFailed as error:
            self._host.emit(f"Not saved: {error}")
            return
        except ValueError as error:
            self._host.emit(str(error))
            return
        self.sync_promotions()
        self._host.emit(message)

    @Slot(int)
    def promoTurn(self, delta: int) -> None:
        self._promo_does(lambda: self._promotions.turn(delta))

    @Slot(int)
    def promoPick(self, promo_id: int) -> None:
        self._set_entry("")
        self._promo_does(lambda: self._promotions.pick(promo_id))

    @Slot()
    def promoNew(self) -> None:
        self._set_entry("")
        self._promo_does(self._promotions.start_new)

    @Slot()
    def promoCancel(self) -> None:
        self._set_entry("")
        self._promo_does(self._promotions.cancel)

    @Slot()
    def promoToggleActive(self) -> None:
        self._promo_does(self._promotions.toggle_active)

    @Slot()
    def promoEditName(self) -> None:
        if not (self._host.elevated() and self._host.screen() == "promotions"):
            return

        def done(text: str) -> str:
            try:
                self._promotions.set_name(text)
            except ValueError as error:
                return str(error)
            return ""

        self._host.open_naming("promo_name", str(self._promotions.draft["name"]), title="Promotion name", done=done)

    @Slot(str)
    def promoRuleType(self, rule_type: str) -> None:
        self._promo_does(lambda: self._promotions.set_rule_type(rule_type))

    @Slot()
    def promoToggleDiscountMode(self) -> None:
        self._promo_does(self._promotions.toggle_discount_mode)

    @Slot(int)
    def promoToggleDay(self, day: int) -> None:
        self._promo_does(lambda: self._promotions.toggle_day(day))

    @Slot(str)
    def promoOpenKeypad(self, field: str) -> None:
        self._set_entry("")
        self._promo_does(lambda: self._promotions.open_keypad(field))

    @Slot()
    def promoCloseSubpanel(self) -> None:
        self._set_entry("")
        self._promo_does(self._promotions.close_subpanel)

    @Slot()
    def promoApplyKeypad(self) -> None:
        entry = self._get_entry()

        def apply() -> None:
            self._promotions.apply_keypad(entry)
            self._set_entry("")

        self._promo_does(apply)

    @Slot()
    def promoClearKeypad(self) -> None:
        self._set_entry("")
        self._promo_does(self._promotions.clear_keypad_field)

    @Slot(str)
    def promoOpenPicker(self, which: str) -> None:
        self._promo_does(lambda: self._promotions.open_picker(which))

    @Slot(str)
    def promoPickerTab(self, tab: str) -> None:
        self._promo_does(lambda: self._promotions.set_picker_tab(tab))

    @Slot(int)
    def promoTurnPicker(self, delta: int) -> None:
        self._promo_does(lambda: self._promotions.turn_picker(delta))

    @Slot(str, str)
    def promoChooseScope(self, kind: str, value: str) -> None:
        self._promo_does(lambda: self._promotions.choose_scope(kind, value))

    @Slot(str)
    def promoEditDate(self, which: str) -> None:
        if not (self._host.elevated() and self._host.screen() == "promotions"):
            return
        is_start = which == "start"
        current = str(self._promotions.draft["start_date" if is_start else "end_date"])
        title = "Start date (YYYY-MM-DD, blank for always)" if is_start else "End date (YYYY-MM-DD, blank for always)"

        def done(text: str) -> str:
            clean = text.strip()
            start = clean if is_start else str(self._promotions.draft["start_date"])
            end = str(self._promotions.draft["end_date"]) if is_start else clean
            self._promotions.set_dates(start, end)
            return ""

        self._host.open_naming(
            "promo_date",
            current,
            title=title,
            hint="Use YYYY-MM-DD or leave blank for no limit.",
            done=done,
        )

    @Slot()
    def promoSave(self) -> None:
        self._promo_does(lambda: self._promotions.save(), message=Good("Promotion saved."))

    @Slot()
    def promoDelete(self) -> None:
        self._promo_does(self._promotions.delete, message=Good("Promotion deleted."))
