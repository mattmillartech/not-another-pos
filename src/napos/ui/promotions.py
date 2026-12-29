"""Settings > Promotions: what its buttons do, mixed into the controller. See services/promotions.py."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtCore import Slot

from ..services.promotions import PromotionDesk
from ..services.till import SaveFailed
from .state import ControllerHost, Good


class SettingUpPromotions(ControllerHost):
    """The part of the controller behind PromotionsScreen.qml."""

    def _new_promotions(self) -> None:
        self._promotions = PromotionDesk(self.till)
        self._entry = ""

    def _promotions_view(self) -> dict[str, Any]:
        return self._promotions.view()

    def _sync_promotions(self) -> None:
        if not self.sale.frozen:
            self.sale.promotions = tuple(self.till.promotions)
            self.sale._invalidate_pricing()

    def _promo_does(self, act: Callable[[], object], *, message: str = "") -> None:
        if not (self._elevated and self._screen == "promotions"):
            return
        try:
            act()
        except SaveFailed as error:
            self._emit(f"Not saved: {error}")
            return
        except ValueError as error:
            self._emit(str(error))
            return
        self._sync_promotions()
        self._emit(message)

    @Slot(int)
    def promoTurn(self, delta: int) -> None:
        self._promo_does(lambda: self._promotions.turn(delta))

    @Slot(int)
    def promoPick(self, promo_id: int) -> None:
        self._entry = ""
        self._promo_does(lambda: self._promotions.pick(promo_id))

    @Slot()
    def promoNew(self) -> None:
        self._entry = ""
        self._promo_does(self._promotions.start_new)

    @Slot()
    def promoCancel(self) -> None:
        self._entry = ""
        self._promo_does(self._promotions.cancel)

    @Slot()
    def promoToggleActive(self) -> None:
        self._promo_does(self._promotions.toggle_active)

    @Slot()
    def promoEditName(self) -> None:
        if not (self._elevated and self._screen == "promotions"):
            return

        def done(text: str) -> str:
            try:
                self._promotions.set_name(text)
            except ValueError as error:
                return str(error)
            return ""

        self._open_naming("promo_name", str(self._promotions.draft["name"]), title="Promotion name", done=done)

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
        self._entry = ""
        self._promo_does(lambda: self._promotions.open_keypad(field))

    @Slot()
    def promoCloseSubpanel(self) -> None:
        self._entry = ""
        self._promo_does(self._promotions.close_subpanel)

    @Slot()
    def promoApplyKeypad(self) -> None:
        entry = self._entry

        def apply() -> None:
            self._promotions.apply_keypad(entry)
            self._entry = ""

        self._promo_does(apply)

    @Slot()
    def promoClearKeypad(self) -> None:
        self._entry = ""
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
        if not (self._elevated and self._screen == "promotions"):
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

        self._open_naming(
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
