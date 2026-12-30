"""The Payouts screen: what its buttons do, mixed into the controller. The rules are in services/payouts.py."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import Property, QObject, Signal, Slot
from PySide6.QtQml import QmlElement, QmlUncreatable

from .. import demo
from ..domain.money import money
from ..domain.payouts import CASH, OTHER, Order, Payee, PayeeKind, Rate, check_order, pay_for
from ..services.access import Attempt
from ..services.day_close import DaySummary
from ..services.payouts import REASONS, PayoutDesk, PayoutService
from ..services.till import SaveFailed, Till
from .importing import FolderPicker, write_report_file
from .state import Good, ShellHost


def demo_payees(till: Till) -> None:
    """Give a till the invented payees and rates it does not already have by name."""
    service = PayoutService(till, till.cash_step)
    kinds = {kind.name.casefold(): kind.id for kind in service.kinds.values()}
    for kind, names in demo.PAYEES.items():
        number = kinds.get(kind.casefold()) or service.put_kind(PayeeKind(0, kind, kind == demo.SUPPLIERS))
        kinds[kind.casefold()] = number
        there = {payee.name.casefold() for payee in service.payees.values() if payee.kind_id == number}
        for name in names:
            if name.casefold() not in there:
                service.put_payee(Payee(0, number, name))
    units = {rate.unit.casefold() for rate in service.rates.values()}
    for unit, cents, who in demo.RATES:
        if unit.casefold() not in units:
            service.put_rate(Rate(0, unit, cents, kinds[who.casefold()] if who else None))


def demo_payouts(till: Till) -> None:
    """Fill the payout history with invented payouts, none of them from the drawer, so Close day is left alone."""
    service = PayoutService(till, till.cash_step)
    kinds = {kind.name.casefold(): kind.id for kind in service.kinds.values()}
    payees = {(payee.kind_id, payee.name): payee.id for payee in service.payees.values()}
    who = {name: payees[kinds[kind.casefold()], name] for kind, names in demo.PAYEES.items() for name in names}
    rates = {unit: cents for unit, cents, _ in demo.RATES}  # its own figures, whatever the till charges
    for number, (name, unit, figure) in enumerate(demo.PAYOUTS):
        if unit:
            amount = pay_for(rates[unit], unit, figure)
            order = Order(who[name], amount, OTHER, "Sample", rates[unit], unit, figure)
        else:
            order = Order(who[name], figure, OTHER, "Sample")
        paid = check_order(order, till.cash_step)
        service.book.save(f"sample-{number}", order, paid, demo.CLERKS[0], demo.ADMIN)


def add_sample_payouts(till: Till) -> str:
    """Add the invented payees, rates and history beside whatever the till has, once. Says what it did."""
    if till.store.db.execute("SELECT 1 FROM payout WHERE request LIKE 'sample-%'").fetchone():
        return "The sample payouts are already on this till."
    demo_payees(till)
    demo_payouts(till)
    return "Added sample payees, rates and payouts."


QML_IMPORT_NAME = "Napos"
QML_IMPORT_MAJOR_VERSION = 1


@QmlElement
@QmlUncreatable("Use the controller supplied by the till")  # type: ignore[operator]  # PySide omits the decorator call in its stubs.
class PayoutController(QObject):
    """Composed QObject sub-controller behind PayoutScreen.qml."""

    changed = Signal()

    def __init__(
        self,
        host: ShellHost,
        cash_step: int,
        *,
        get_entry: Callable[[], str],
        set_entry: Callable[[str], None],
        get_clerk_payouts: Callable[[], bool],
        day: Callable[[], DaySummary],
        ask_payout: Callable[[str], None],
        bump_drawer_activity: Callable[[], None],
        dispatch_drawer: Callable[[list[Callable[[], str]], Callable[[str], None]], None],
        emit_drawer_fallback: Callable[[str], None],
        get_message: Callable[[], str],
        get_import_default_folder: Callable[[], Path],
        get_import_folder: Callable[[], Path],
        browse_import_folder: Callable[[Path], None],
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._host = host
        self._get_entry = get_entry
        self._set_entry = set_entry
        self._get_clerk_payouts = get_clerk_payouts
        self._day = day
        self._ask_payout = ask_payout
        self._bump_drawer_activity = bump_drawer_activity
        self._dispatch_drawer = dispatch_drawer
        self._emit_drawer_fallback = emit_drawer_fallback
        self._get_message = get_message
        self._get_import_default_folder = get_import_default_folder
        self._get_import_folder = get_import_folder
        self._browse_import_folder = browse_import_folder
        self._payout_service = PayoutService(host.till, cash_step)
        self._payouts = PayoutDesk(self._payout_service, lambda: datetime.fromtimestamp(self._host.now()).date())
        self._payout_saving_to: FolderPicker | None = None

    def start(self, cash_step: int) -> None:
        self._payout_service = PayoutService(self._host.till, cash_step)
        self.reset()

    def reset(self) -> None:
        self._payouts = PayoutDesk(self._payout_service, lambda: datetime.fromtimestamp(self._host.now()).date())
        self._payout_saving_to = None
        self._set_entry("")

    @property
    def busy(self) -> bool:
        return self._payout_saving_to is not None and self._payout_saving_to.busy

    def payouts_view(self) -> dict[str, Any]:
        self._payouts.typed = self._get_entry()
        view = self._payouts.view()
        if self._payout_saving_to is not None:
            view["mode"] = "export"
            view["files"] = self._payout_saving_to.folder_view()
            view["fileName"] = self._payouts.history_export_name()
        elif view["mode"] == "review" and view["cash"]:
            expected = self._day().expected
            if view["paidCents"] > expected:
                view["warning"] = f"That is more than the {money(max(expected, 0))} expected in the drawer."
        return view

    @Property(dict, notify=changed)
    def view(self) -> dict[str, Any]:
        """Payouts screen view model for PayoutScreen.qml and its sub-views."""
        if self._host.screen() != "payouts" or not (self._host.elevated() or self._get_clerk_payouts()):
            return {}
        data = self.payouts_view()
        data["entry"] = self._get_entry()
        data["clerkPayouts"] = self._get_clerk_payouts()
        return data

    def _sync_payout_before(self) -> None:
        self._payouts.typed = self._get_entry()

    def _sync_payout_after(self) -> None:
        self._set_entry(self._payouts.typed)

    def _payout_does(self, act: Callable[[], str | None], saving: bool = False) -> None:
        """Run one action on the Payouts screen, which needs the admin passcode."""
        self._host.run_action(
            "payouts",
            act,
            allow=not self.busy and saving == (self._payout_saving_to is not None),
            before=self._sync_payout_before,
            after=self._sync_payout_after,
        )

    def _payout_types(
        self, title: str, text: str, done: Callable[[str], str | None], unit: bool = False, hint: str = ""
    ) -> None:
        """Open the on-screen keyboard. `done` takes what was typed, and says what is wrong with it."""
        if not (self._host.elevated() or self._get_clerk_payouts()) or self._host.screen() != "payouts":
            return

        def take(name: str) -> str:
            self._payouts.typed = self._get_entry()
            try:
                problem = done(name) or ""
            except SaveFailed as error:
                problem = f"Not saved: {error}"
            self._set_entry(self._payouts.typed)
            return problem

        self._host.open_naming("unit" if unit else "payout", text, title=title, hint=hint, done=take)

    @Slot(str)
    def payoutTab(self, tab: str) -> None:
        self._payout_does(lambda: self._payouts.choose_tab(tab))

    @Slot(str, int)
    def payoutTurn(self, name: str, by: int) -> None:
        self._payout_does(lambda: self._payouts.turn(name, by))

    # ----- a new payout -----

    @Slot(int)
    def payoutKind(self, number: int) -> None:
        self._payout_does(lambda: self._payouts.choose_kind(number))

    @Slot(int)
    def payoutPayee(self, number: int) -> None:
        self._payout_does(lambda: self._payouts.choose_payee(number))

    @Slot()
    def payoutChangePayee(self) -> None:
        self._payout_does(self._payouts.change_payee)

    @Slot(int)
    def payoutRate(self, number: int) -> None:
        self._payout_does(lambda: self._payouts.choose_rate(number))

    @Slot(str)
    def payoutFrom(self, source: str) -> None:
        self._payout_does(lambda: self._payouts.pay_from(source))

    @Slot()
    def payoutNote(self) -> None:
        self._payout_types("Note for this payout", self._payouts.note, self._payouts.set_note)

    @Slot()
    def payoutStock(self) -> None:
        self._payout_does(self._payouts.open_stock)

    @Slot()
    def payoutStockDone(self) -> None:
        self._payout_does(self._payouts.close_stock)

    @Slot(str)
    def payoutStockBy(self, mode: str) -> None:
        self._payout_does(lambda: self._payouts.stock_by(mode))

    @Slot(str)
    def payoutStockPick(self, row: str) -> None:
        """A product to count, or a lot already received."""
        if self._payouts.stock_mode == "now":
            self._payout_does(lambda: self._payouts.count_product(row))
        elif row.isdigit():
            self._payout_does(lambda: self._payouts.toggle_receipt(int(row)))

    @Slot()
    def payoutStockSet(self) -> None:
        self._payout_does(self._payouts.set_received)

    @Slot()
    def payoutReview(self) -> None:
        self._payout_does(self._payouts.review)

    @Slot()
    def payoutChange(self) -> None:
        self._payout_does(self._payouts.change)

    @Slot()
    def payoutConfirm(self) -> None:
        """Pay or reverse what is on screen. The till checks the passcode again for each one."""
        if self._host.screen() != "payouts" or not (question := self._payouts.question()):
            return
        if self._host.elevated():
            self._host.ask_admin("", question, record=self.record_payout)
        elif self._get_clerk_payouts():
            self._ask_payout(question)

    def record_payout(self, verified: tuple[Attempt, str]) -> tuple[Attempt, str]:
        clerk = self._host.clerk() or self._host.till.admins()[0].name
        pulses: list[Callable[[], str]] = []
        with self._host.till.defer_drawer(pulses.append):
            attempt, problem = self._payouts.confirm(clerk, "", self._host.now(), verified=verified)
        made = self._payouts.done
        if made is not None:
            self._set_entry("")
            if made.source == CASH:
                self._bump_drawer_activity()

            def on_payout_drawer_problem(drawer_problem: str) -> None:
                if self._host.screen() == "payouts" and self._payouts.done is made:
                    self._payouts.trouble = f"{self._payouts.trouble} {drawer_problem}".strip()
                    self._host.emit(self._get_message())
                else:
                    self._emit_drawer_fallback(drawer_problem)

            self._dispatch_drawer(pulses, on_payout_drawer_problem)
        return attempt, problem

    @Slot()
    def payoutDone(self) -> None:
        self._payout_does(self._payouts.finish)

    # ----- looking back -----

    @Slot(str)
    def payoutsBy(self, unit: str) -> None:
        self._payout_does(lambda: self._payouts.look_by(unit))

    @Slot(int)
    def payoutsBack(self, by: int) -> None:
        self._payout_does(lambda: self._payouts.look_back(by))

    @Slot()
    def payoutFilterPayee(self) -> None:
        if self._payout_saving_to is not None:
            return
        self._payout_types("Filter payouts by payee", self._payouts.payee_filter, self._payouts.set_payee_filter)

    @Slot()
    def payoutFilterKind(self) -> None:
        self._payout_does(self._payouts.next_kind_filter)

    @Slot()
    def payoutFilterSource(self) -> None:
        self._payout_does(self._payouts.next_source_filter)

    @Slot()
    def payoutResetFilters(self) -> None:
        self._payout_does(self._payouts.reset_history_filters)

    @Slot()
    def payoutExport(self) -> None:
        """Ask for a folder to save the filtered payout history CSV."""

        def ask() -> None:
            if self._payouts.tab != "history" or self._payouts.reversing:
                return
            self._payout_saving_to = FolderPicker(self._get_import_default_folder())
            self._payout_saving_to.browse(self._get_import_folder())

        self._payout_does(ask)

    def _payout_picker_does(self, act: Callable[[FolderPicker], None]) -> None:
        picker = self._payout_saving_to
        if picker is not None:
            self._payout_does(lambda: act(picker), saving=True)

    @Slot(str)
    def payoutBrowse(self, folder: str) -> None:
        self._payout_picker_does(lambda picker: picker.browse(Path(folder)))

    @Slot()
    def payoutUp(self) -> None:
        self._payout_picker_does(lambda picker: picker.go_up())

    @Slot(int)
    def payoutFolderTurn(self, by: int) -> None:
        self._payout_picker_does(lambda picker: picker.turn(by))

    @Slot()
    def payoutCancelExport(self) -> None:
        def cancel(_picker: FolderPicker) -> None:
            self._payout_saving_to = None

        self._payout_picker_does(cancel)

    @Slot()
    def payoutSaveHere(self) -> None:
        picker = self._payout_saving_to
        if (
            not (self._host.elevated() or self._get_clerk_payouts())
            or self._host.screen() != "payouts"
            or picker is None
            or picker.busy
        ):
            return
        folder = picker.folder
        build = self._payouts.prepare_history_export(datetime.fromtimestamp(self._host.now()))
        picker.busy, picker.busy_text, picker.error = True, "Saving the payouts...", ""
        self._host.emit()

        def work() -> Path:
            name, text = build()
            return write_report_file(folder, name, text)

        def done(result: Any, error: Exception | None) -> None:
            picker.busy = False
            if error is not None:
                picker.error = f"Not saved: {error}"
                self._host.emit()
                return
            self._payout_saving_to = None
            self._browse_import_folder(folder)
            self._host.emit(Good(f"Saved {result.name} in {folder.name or folder}."))

        self._host.run_off_thread(work, done)

    @Slot(int)
    def payoutLook(self, number: int) -> None:
        self._payout_does(lambda: self._payouts.look_at(number))

    @Slot()
    def payoutReverse(self) -> None:
        self._payout_does(self._payouts.start_reversal)

    @Slot()
    def payoutKeep(self) -> None:
        self._payout_does(self._payouts.stop_reversal)

    @Slot(str)
    def payoutReason(self, reason: str) -> None:
        self._payout_does(lambda: self._payouts.set_reason(reason))

    @Slot()
    def payoutTypeReason(self) -> None:
        if not self._payouts.reversing or self._payouts.done is not None:
            return
        current = "" if self._payouts.reason in REASONS else self._payouts.reason
        self._payout_types("Reason for the reversal", current, self._payouts.set_reason)

    # ----- payees, kinds and rates -----

    @Slot(int)
    def payoutPick(self, number: int) -> None:
        self._payout_does(lambda: self._payouts.pick(number))

    @Slot()
    def payoutAdd(self) -> None:
        titles = {"kinds": "Name of the new kind of payee", "rates": "New rate: paid per\u2026"}
        tab = self._payouts.tab
        hint = "Such as hour, crate or load. Its price comes next." if tab == "rates" else ""
        self._payout_types(titles.get(tab, "Name of the new payee"), "", self._payouts.add, tab == "rates", hint)

    @Slot()
    def payoutRename(self) -> None:
        if name := self._payouts.name_now():
            rates = self._payouts.tab == "rates"
            self._payout_types("What this rate pays for" if rates else "New name", name, self._payouts.rename, rates)

    @Slot()
    def payoutActive(self) -> None:
        self._payout_does(self._payouts.toggle_active)

    @Slot()
    def payoutDelete(self) -> None:
        self._payout_does(self._payouts.delete)

    @Slot()
    def payoutBringsStock(self) -> None:
        self._payout_does(self._payouts.toggle_stock)

    @Slot()
    def payoutNextKind(self) -> None:
        self._payout_does(self._payouts.next_kind)

    @Slot()
    def payoutPrice(self) -> None:
        self._payout_does(self._payouts.edit_price)

    @Slot()
    def payoutSavePrice(self) -> None:
        self._payout_does(self._payouts.save_price)
