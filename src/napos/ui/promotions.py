"""Settings > Promotions as a composed QObject sub-controller. See services/promotions.py."""

from __future__ import annotations

import math
from collections.abc import Callable
from datetime import datetime
from typing import Any

from PySide6.QtCore import Property, QCoreApplication, QObject, QTimer, Signal, Slot
from PySide6.QtQml import QmlElement, QmlUncreatable

from ..domain.money import money
from ..domain.promotions import next_schedule_boundary
from ..domain.sale import Line, ParkedCart, Sale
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
        on_boundary: Callable[[], str] | None = None,
        note_pay_presented: Callable[[int], None] | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._host = host
        self._sale = sale
        self._get_entry = get_entry
        self._set_entry = set_entry
        self._on_boundary = on_boundary
        self._note_pay_presented = note_pay_presented
        self._promotions = PromotionDesk(self._host.till)
        self._boundary_timer = QTimer(self)
        self._boundary_timer.setSingleShot(True)
        self._boundary_timer.timeout.connect(self.refresh_boundary)
        self._last_signature: tuple[object, ...] | None = None

    def stop_timer(self) -> None:
        self._boundary_timer.stop()

    def sync_boundary_timer(self) -> None:
        """Arm a single-shot timer for the next promotion schedule boundary while an unfrozen checkout is visible."""
        screen = self._host.screen()
        sale = self._sale()
        if (
            screen not in ("sell", "pay")
            or sale.frozen
            or not sale.lines
            or sale.discount is not None
            or not sale.promotions
        ):
            self._boundary_timer.stop()
            self._last_signature = None
            return
        with sale.pin_pricing_instant():
            self._last_signature = (id(sale), sale.total, sale.applied_promotion)
            if screen == "pay" and self._note_pay_presented is not None:
                self._note_pay_presented(sale.due)
        now_dt = datetime.fromtimestamp(self._host.now()).astimezone()
        boundary = next_schedule_boundary(sale.promotions, now_dt)
        if boundary is None or QCoreApplication.instance() is None:
            self._boundary_timer.stop()
            return
        delta_ms = math.ceil((boundary - now_dt).total_seconds() * 1000)
        self._boundary_timer.start(max(50, min(60_000, delta_ms)))

    def refresh_boundary(self) -> None:
        """Refresh visible unfrozen checkout views when a promotion schedule boundary changes pricing."""
        screen = self._host.screen()
        sale = self._sale()
        if (
            screen not in ("sell", "pay")
            or sale.frozen
            or not sale.lines
            or sale.discount is not None
            or not sale.promotions
        ):
            self._boundary_timer.stop()
            self._last_signature = None
            return
        with sale.pin_pricing_instant():
            sig: tuple[object, ...] = (id(sale), sale.total, sale.applied_promotion)
        if sig != self._last_signature:
            self._last_signature = sig
            notice = self._on_boundary() if self._on_boundary is not None else ""
            self._host.emit(notice)
            return
        self.sync_boundary_timer()

    @staticmethod
    def discount_text(sale: Sale, shown_subtotal: Callable[[], int]) -> str:
        """Format the active manual or automatic cart discount under a single pinned pricing instant."""
        with sale.pin_pricing_instant():
            if not sale.discount_total:
                return ""
            shown_off = shown_subtotal() - (sale.total - sale.tax_added)
            if not shown_off:
                return ""
            if sale.discount:
                return f"{money(shown_off)} off"
            promo = sale.applied_promotion
            return f"{promo.label} (-{money(shown_off)})" if promo is not None else ""

    @staticmethod
    def parked_discounts(cart: ParkedCart, sale: Sale, line_discount_text: Callable[[Line], str]) -> list[str]:
        """Return discount and tax-exemption summary fragments for a held basket row."""
        discounts: list[str] = []
        if cart.discount and sale.discount_total:
            discounts.append(f"{money(sale.discount_total)} off the sale ({cart.discount.label})")
        elif cart.auto_promo_label and cart.auto_promo_cents:
            discounts.append(f"{cart.auto_promo_label} (-{money(cart.auto_promo_cents)})")
        if cart.tax_exempt:
            discounts.append(f"Tax-exempt ({cart.tax_exempt_reason})" if cart.tax_exempt_reason else "Tax-exempt")
        elif any(line.tax_exempt for line in cart.lines):
            exempt_count = sum(1 for line in cart.lines if line.tax_exempt)
            discounts.append(
                f"{exempt_count} line tax-exempt" if exempt_count == 1 else f"{exempt_count} lines tax-exempt"
            )
        marked = [line for line in cart.lines if line.discount_kind]
        if len(marked) == 1:
            discounts.append(f"{marked[0].product.name}: {line_discount_text(marked[0])}")
        elif marked:
            discounts.append(f"{len(marked)} lines discounted")
        return discounts

    @staticmethod
    def resume_note(cart: ParkedCart, sale: Sale) -> str:
        """Return a resume notice when a parked basket's automatic promotion ended or changed."""
        old_promo = cart.auto_promo_label
        if not old_promo or sale.discount:
            return ""
        with sale.pin_pricing_instant():
            current_promo = sale.applied_promotion
        if current_promo is None:
            return f"Promotion ended and was removed: {old_promo}."
        if current_promo.label != old_promo:
            return f"Promotion changed from {old_promo} to {current_promo.label}."
        if current_promo.discount_cents != cart.auto_promo_cents:
            return (
                f"Promotion savings changed for {old_promo}: was -{money(cart.auto_promo_cents)}, "
                f"now -{money(current_promo.discount_cents)}."
            )
        return ""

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
