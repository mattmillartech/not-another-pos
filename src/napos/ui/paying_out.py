"""The Payouts screen: what its buttons do, mixed into the controller. The rules are in services/payouts.py."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import Slot

from .. import demo
from ..domain.money import money
from ..domain.payouts import CASH, Payee, PayeeKind, Rate
from ..services.access import Attempt
from ..services.day_close import DaySummary
from ..services.payouts import PayoutDesk, PayoutService
from ..services.till import SaveFailed, Till
from .importing import CatalogImportDesk, FolderPicker, write_report_file
from .state import Good


def demo_payees(till: Till) -> None:
    """Give the demo its invented payees and rates."""
    service = PayoutService(till, till.cash_step)
    kinds = {}
    for kind, names in demo.PAYEES.items():
        kinds[kind] = service.put_kind(PayeeKind(0, kind, kind == demo.SUPPLIERS))
        for name in names:
            service.put_payee(Payee(0, kinds[kind], name))
    for unit, cents, who in demo.RATES:
        service.put_rate(Rate(0, unit, cents, kinds[who] if who else None))


class PayingOut:
    """The part of the controller behind PayoutScreen.qml."""

    if TYPE_CHECKING:  # what the controller has
        till: Till
        now: Callable[[], float]
        _entry: str
        _screen: str
        _elevated: bool
        _clerk: str
        _drawer_activity: int
        _message: str
        _importer: CatalogImportDesk

        def _emit(self, message: str = "") -> None: ...
        def _open_naming(
            self,
            purpose: str,
            text: str = "",
            *,
            title: str = "",
            hint: str = "",
            done: Callable[[str], str] | None = None,
        ) -> None: ...
        def _run_action(
            self,
            screen: str,
            act: Callable[[], str | None],
            *,
            allow: bool = True,
            save_prefix: str = "Not saved: ",
            before: Callable[[], None] | None = None,
            after: Callable[[], None] | None = None,
        ) -> None: ...
        def _emit_drawer_fallback(self, problem: str) -> None: ...
        def _dispatch_drawer(
            self,
            pulses: list[Callable[[], str]],
            on_problem: Callable[[str], None],
            *,
            then: Callable[[], None] | None = None,
        ) -> None: ...
        def _day(self) -> DaySummary: ...
        def _run_off_thread(
            self, work: Callable[[], Any], on_done: Callable[[Any, Exception | None], None]
        ) -> None: ...
        def _scan_picker(
            self,
            picker: FolderPicker,
            folder: Path | None = None,
            *,
            probe_usb: bool = True,
            require_dir: bool = False,
            reset_page: bool = False,
            clear_messages: bool = False,
            busy_text: str = "Loading folder...",
            is_active: Callable[[], bool] | None = None,
        ) -> None: ...
        def _ask_admin(
            self,
            then: str,
            message: str = "",
            act: Callable[[str], None] | None = None,
            record: Callable[[tuple[Attempt, str]], tuple[Attempt, str]] | None = None,
        ) -> None: ...

    def _start_paying_out(self, cash_step: int) -> None:
        self._payout_service = PayoutService(self.till, cash_step)
        self._new_payouts()

    def _new_payouts(self) -> None:
        self._payouts = PayoutDesk(self._payout_service, lambda: datetime.fromtimestamp(self.now()).date())
        self._payout_saving_to: FolderPicker | None = None
        self._entry = ""

    @property
    def _payout_busy(self) -> bool:
        return self._payout_saving_to is not None and self._payout_saving_to.io_busy

    def _payouts_view(self) -> dict[str, Any]:
        self._payouts.typed = self._entry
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

    def _sync_payout_before(self) -> None:
        self._payouts.typed = self._entry

    def _sync_payout_after(self) -> None:
        self._entry = self._payouts.typed

    def _payout_does(self, act: Callable[[], str | None], saving: bool = False) -> None:
        """Run one action on the Payouts screen, which needs the admin passcode."""
        self._run_action(
            "payouts",
            act,
            allow=not self._payout_busy and saving == (self._payout_saving_to is not None),
            before=self._sync_payout_before,
            after=self._sync_payout_after,
        )

    def _payout_types(
        self, title: str, text: str, done: Callable[[str], str | None], unit: bool = False, hint: str = ""
    ) -> None:
        """Open the on-screen keyboard. `done` takes what was typed, and says what is wrong with it."""
        if not self._elevated or self._screen != "payouts":
            return

        def take(name: str) -> str:
            self._payouts.typed = self._entry
            try:
                problem = done(name) or ""
            except SaveFailed as error:
                problem = f"Not saved: {error}"
            self._entry = self._payouts.typed
            return problem

        self._open_naming("unit" if unit else "payout", text, title=title, hint=hint, done=take)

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
        if self._elevated and self._screen == "payouts" and (question := self._payouts.question()):
            self._ask_admin("", question, record=self._record_payout)

    def _record_payout(self, verified: tuple[Attempt, str]) -> tuple[Attempt, str]:
        clerk = self._clerk or self.till.admins()[0].name
        pulses: list[Callable[[], str]] = []
        with self.till.defer_drawer(pulses.append):
            attempt, problem = self._payouts.confirm(clerk, "", self.now(), verified=verified)
        made = self._payouts.done
        if made is not None:
            self._entry = ""
            if made.source == CASH:
                self._drawer_activity += 1

            def on_payout_drawer_problem(drawer_problem: str) -> None:
                if self._screen == "payouts" and self._payouts.done is made:
                    self._payouts.trouble = f"{self._payouts.trouble} {drawer_problem}".strip()
                    self._emit(self._message)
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
            picker = FolderPicker(
                self._importer.folder,
                default_folder=self._importer.default_folder,
                scan=False,
            )
            self._payout_saving_to = picker
            self._scan_picker(
                picker,
                probe_usb=True,
                is_active=lambda: self._elevated and self._screen == "payouts" and self._payout_saving_to is picker,
            )

        self._payout_does(ask)

    def _payout_picker_does(self, act: Callable[[FolderPicker], None]) -> None:
        picker = self._payout_saving_to
        if picker is not None:
            self._payout_does(lambda: act(picker), saving=True)

    @Slot(str)
    def payoutBrowse(self, folder: str) -> None:
        def browse(picker: FolderPicker) -> None:
            self._scan_picker(
                picker,
                Path(folder),
                probe_usb=True,
                require_dir=True,
                reset_page=True,
                clear_messages=True,
                is_active=lambda: self._elevated and self._screen == "payouts" and self._payout_saving_to is picker,
            )

        self._payout_picker_does(browse)

    @Slot()
    def payoutUp(self) -> None:
        def up(picker: FolderPicker) -> None:
            parent = picker.folder.parent
            if parent != picker.folder:
                self._scan_picker(
                    picker,
                    parent,
                    probe_usb=True,
                    require_dir=True,
                    reset_page=True,
                    clear_messages=True,
                    is_active=lambda: self._elevated and self._screen == "payouts" and self._payout_saving_to is picker,
                )

        self._payout_picker_does(up)

    @Slot(int)
    def payoutFolderTurn(self, by: int) -> None:
        def turn(picker: FolderPicker) -> None:
            if not picker.busy:
                picker.turn(by)

        self._payout_picker_does(turn)

    @Slot()
    def payoutCancelExport(self) -> None:
        def cancel(picker: FolderPicker) -> None:
            picker.cancel_pending()
            self._payout_saving_to = None

        self._payout_picker_does(cancel)

    @Slot()
    def payoutSaveHere(self) -> None:
        def save(picker: FolderPicker) -> None:
            if picker.io_busy:
                return
            picker.cancel_pending()
            name, text = self._payouts.export_history_csv(datetime.fromtimestamp(self.now()))
            folder = picker.folder
            picker.busy, picker.busy_text, picker.error = True, "Saving the payouts...", ""

            def done(result: Any, error: Exception | None) -> None:
                picker.busy = False
                picker.busy_text = ""
                if error is not None:
                    picker.error = f"Not saved: {error}"
                    self._emit()
                    return
                self._payout_saving_to = None
                self._importer.set_folder(folder)
                self._emit(Good(f"Saved {result.name} in {folder.name or folder}."))

            self._run_off_thread(lambda: write_report_file(folder, name, text), done)

        self._payout_picker_does(save)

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
        self._payout_types("Reason for the reversal", "", self._payouts.set_reason)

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
