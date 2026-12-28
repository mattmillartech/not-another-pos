"""The Payouts screen: what its buttons do, mixed into the controller. The rules are in services/payouts.py."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import Slot

from .. import demo
from ..domain.money import money
from ..domain.payouts import CASH, Payee, PayeeKind, Rate
from ..services.access import Attempt
from ..services.day_close import DaySummary
from ..services.payouts import PayoutDesk, PayoutService
from ..services.till import SaveFailed, Till
from .worker import PayoutDeskState, TillWorker, capture_payout_state

if TYPE_CHECKING:
    from ..domain.access import Person
    from .controller import Naming


def demo_payees(till: Till) -> None:
    """Give the demo its invented payees and rates."""
    service = PayoutService(till, demo.CASH_STEP)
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
        till: Till | None
        _worker: TillWorker | None
        _saving: bool
        now: Callable[[], float]
        _entry: str
        _screen: str
        _elevated: bool
        _clerk: str
        _naming: Naming | None
        _drawer_activity: int

        def _admins(self) -> list[Person]: ...
        def _emit(self, message: str = "") -> None: ...
        def _day(self) -> DaySummary: ...
        def _run_worker_task(
            self,
            work: Callable[[TillWorker], Any],
            on_done: Callable[[Any, BaseException | None], None],
            *,
            busy: bool = True,
            with_snapshot: bool = True,
        ) -> None: ...
        def _ask_admin(
            self,
            then: str,
            message: str = "",
            act: Callable[[str], None] | None = None,
            record: Callable[[str], tuple[Attempt, str]] | None = None,
            record_async: Callable[[str, Callable[[tuple[Attempt, str]], None], Callable[[str], None]], None]
            | None = None,
        ) -> None: ...

    def _start_paying_out(self, cash_step: int) -> None:
        self._payouts_state: PayoutDeskState | None = None
        if self._worker is not None:
            return
        assert self.till is not None
        self._payout_service = PayoutService(self.till, cash_step)
        self._new_payouts()

    def _new_payouts(self) -> None:
        self._entry = ""
        if self._worker is not None:
            self._payouts_state = None

            def done(state: PayoutDeskState, error: BaseException | None) -> None:
                if error is not None:
                    self._emit(str(error))
                    return
                self._payouts_state = state
                self._entry = state.typed
                self._emit()

            self._run_worker_task(lambda worker: worker.reset_payout_desk(), done, with_snapshot=False)
            return
        self._payouts = PayoutDesk(self._payout_service, lambda: datetime.fromtimestamp(self.now()).date())

    @property
    def _payout_wants_quantity(self) -> bool:
        if self._worker is not None:
            return self._payouts_state.wants_quantity if self._payouts_state is not None else False
        return self._payouts.wants_quantity

    def _payout_sync_typed(self) -> None:
        """Refresh the worker-owned PayoutDesk view after keypad input without blocking."""
        if self._worker is None or self._screen != "payouts":
            return
        entry = self._entry

        def work(worker: TillWorker) -> PayoutDeskState:
            assert worker.payout_desk is not None
            worker.payout_desk.typed = entry
            return capture_payout_state(worker.payout_desk)

        def done(state: PayoutDeskState, error: BaseException | None) -> None:
            if error is None and self._screen == "payouts":
                self._payouts_state = state
                self._emit()

        self._run_worker_task(work, done, busy=False, with_snapshot=False)

    def _payouts_view(self) -> dict[str, Any]:
        if self._worker is not None:
            if self._payouts_state is None:
                return {}
            view = dict(self._payouts_state.view)
        else:
            self._payouts.typed = self._entry
            view = self._payouts.view()
        if view.get("mode") == "review" and view.get("cash"):
            expected = self._day().expected
            if view["paidCents"] > expected:
                view["warning"] = f"That is more than the {money(max(expected, 0))} expected in the drawer."
        return view

    def _payout_does(self, act: Callable[[PayoutDesk], str | None], *, mutates: bool = False) -> None:
        """Run one action on the Payouts screen, which needs the admin passcode."""
        if self._saving or not self._elevated or self._screen != "payouts":
            return
        if self._worker is not None:
            entry = self._entry

            def work(worker: TillWorker) -> tuple[str, PayoutDeskState]:
                assert worker.payout_desk is not None
                worker.payout_desk.typed = entry
                try:
                    problem = act(worker.payout_desk) or ""
                except SaveFailed as error:
                    problem = f"Not saved: {error}"
                except ValueError as error:
                    problem = str(error)
                return problem, capture_payout_state(worker.payout_desk)

            def done(result: tuple[str, PayoutDeskState], error: BaseException | None) -> None:
                if error is not None:
                    self._emit(str(error))
                    return
                problem, state = result
                self._payouts_state = state
                self._entry = state.typed
                self._emit(problem)

            self._run_worker_task(work, done, with_snapshot=mutates)
            return
        self._payouts.typed = self._entry
        try:
            problem = act(self._payouts) or ""
        except SaveFailed as error:
            problem = f"Not saved: {error}"
        except ValueError as error:
            problem = str(error)
        self._entry = self._payouts.typed
        self._emit(problem)

    def _payout_types(
        self,
        title: str,
        text: str,
        done_fn: Callable[[PayoutDesk, str], str | None],
        unit: bool = False,
        hint: str = "",
        *,
        mutates: bool = True,
    ) -> None:
        """Open the on-screen keyboard. `done_fn` takes what was typed, and says what is wrong with it."""
        from .controller import Naming

        if self._saving or not self._elevated or self._screen != "payouts":
            return
        if self._worker is not None:

            def take_async(name: str, finish: Callable[[str], None]) -> None:
                entry = self._entry

                def work(worker: TillWorker) -> tuple[str, PayoutDeskState]:
                    assert worker.payout_desk is not None
                    worker.payout_desk.typed = entry
                    try:
                        problem = done_fn(worker.payout_desk, name) or ""
                    except SaveFailed as error:
                        problem = f"Not saved: {error}"
                    return problem, capture_payout_state(worker.payout_desk)

                def on_done(result: tuple[str, PayoutDeskState], error: BaseException | None) -> None:
                    if error is not None:
                        finish(str(error))
                        return
                    problem, state = result
                    self._payouts_state = state
                    self._entry = state.typed
                    finish(problem)

                self._run_worker_task(work, on_done, with_snapshot=mutates)

            self._naming = Naming("unit" if unit else "payout", text, title=title, hint=hint, done_async=take_async)
            self._emit()
            return

        def take(name: str) -> str:
            self._payouts.typed = self._entry
            try:
                problem = done_fn(self._payouts, name) or ""
            except SaveFailed as error:
                problem = f"Not saved: {error}"
            self._entry = self._payouts.typed
            return problem

        self._naming = Naming("unit" if unit else "payout", text, title=title, hint=hint, done=take)
        self._emit()

    @Slot(str)
    def payoutTab(self, tab: str) -> None:
        self._payout_does(lambda desk: desk.choose_tab(tab))

    @Slot(str, int)
    def payoutTurn(self, name: str, by: int) -> None:
        self._payout_does(lambda desk: desk.turn(name, by))

    # ----- a new payout -----

    @Slot(int)
    def payoutKind(self, number: int) -> None:
        self._payout_does(lambda desk: desk.choose_kind(number))

    @Slot(int)
    def payoutPayee(self, number: int) -> None:
        self._payout_does(lambda desk: desk.choose_payee(number))

    @Slot()
    def payoutChangePayee(self) -> None:
        self._payout_does(lambda desk: desk.change_payee())

    @Slot(int)
    def payoutRate(self, number: int) -> None:
        self._payout_does(lambda desk: desk.choose_rate(number))

    @Slot(str)
    def payoutFrom(self, source: str) -> None:
        self._payout_does(lambda desk: desk.pay_from(source))

    @Slot()
    def payoutNote(self) -> None:
        note = (
            self._payouts_state.note
            if self._worker is not None and self._payouts_state is not None
            else ("" if self._worker is not None else self._payouts.note)
        )
        self._payout_types("Note for this payout", note, lambda desk, text: desk.set_note(text), mutates=False)

    @Slot()
    def payoutStock(self) -> None:
        self._payout_does(lambda desk: desk.open_stock())

    @Slot()
    def payoutStockDone(self) -> None:
        self._payout_does(lambda desk: desk.close_stock())

    @Slot(str)
    def payoutStockBy(self, mode: str) -> None:
        self._payout_does(lambda desk: desk.stock_by(mode))

    @Slot(str)
    def payoutStockPick(self, row: str) -> None:
        """A product to count, or a lot already received."""
        stock_mode = (
            self._payouts_state.stock_mode
            if self._worker is not None and self._payouts_state is not None
            else ("" if self._worker is not None else self._payouts.stock_mode)
        )
        if stock_mode == "now":
            self._payout_does(lambda desk: desk.count_product(row))
        elif row.isdigit():
            self._payout_does(lambda desk: desk.toggle_receipt(int(row)))

    @Slot()
    def payoutStockSet(self) -> None:
        self._payout_does(lambda desk: desk.set_received())

    @Slot()
    def payoutReview(self) -> None:
        self._payout_does(lambda desk: desk.review())

    @Slot()
    def payoutChange(self) -> None:
        self._payout_does(lambda desk: desk.change())

    @Slot()
    def payoutConfirm(self) -> None:
        """Pay or reverse what is on screen. The till checks the passcode again for each one."""
        if self._saving or not self._elevated or self._screen != "payouts":
            return
        if self._worker is not None:
            question = self._payouts_state.question if self._payouts_state is not None else ""
            if question:
                self._ask_admin("", question, record_async=self._record_payout_async)
            return
        if question := self._payouts.question():
            self._ask_admin("", question, record=self._record_payout)

    def _record_payout(self, code: str) -> tuple[Attempt, str]:
        clerk = self._clerk or self._admins()[0].name
        attempt, problem = self._payouts.confirm(clerk, code, self.now())
        made = self._payouts.done
        if made is not None:
            self._entry = ""
            if made.source == CASH:
                self._drawer_activity += 1
        return attempt, problem

    def _record_payout_async(
        self,
        code: str,
        on_done: Callable[[tuple[Attempt, str]], None],
        on_error: Callable[[str], None],
    ) -> None:
        clerk = self._clerk or self._admins()[0].name
        now = self.now()

        def work(worker: TillWorker) -> tuple[Attempt, str, bool, bool, PayoutDeskState]:
            assert worker.payout_desk is not None
            attempt, problem = worker.payout_desk.confirm(clerk, code, now)
            made = worker.payout_desk.done
            return (
                attempt,
                problem,
                made is not None,
                made is not None and made.source == CASH,
                capture_payout_state(worker.payout_desk),
            )

        def done(result: tuple[Attempt, str, bool, bool, PayoutDeskState], error: BaseException | None) -> None:
            if error is not None:
                on_error(str(error))
                return
            attempt, problem, saved, cash_moved, state = result
            self._payouts_state = state
            if saved:
                self._entry = ""
                if cash_moved:
                    self._drawer_activity += 1
            on_done((attempt, problem))

        self._run_worker_task(work, done, with_snapshot=True)

    @Slot()
    def payoutDone(self) -> None:
        self._payout_does(lambda desk: desk.finish())

    # ----- looking back -----

    @Slot(str)
    def payoutsBy(self, unit: str) -> None:
        self._payout_does(lambda desk: desk.look_by(unit))

    @Slot(int)
    def payoutsBack(self, by: int) -> None:
        self._payout_does(lambda desk: desk.look_back(by))

    @Slot(int)
    def payoutLook(self, number: int) -> None:
        self._payout_does(lambda desk: desk.look_at(number))

    @Slot()
    def payoutReverse(self) -> None:
        self._payout_does(lambda desk: desk.start_reversal())

    @Slot()
    def payoutKeep(self) -> None:
        self._payout_does(lambda desk: desk.stop_reversal())

    @Slot(str)
    def payoutReason(self, reason: str) -> None:
        self._payout_does(lambda desk: desk.set_reason(reason))

    @Slot()
    def payoutTypeReason(self) -> None:
        self._payout_types("Reason for the reversal", "", lambda desk, text: desk.set_reason(text), mutates=False)

    # ----- payees, kinds and rates -----

    @Slot(int)
    def payoutPick(self, number: int) -> None:
        self._payout_does(lambda desk: desk.pick(number))

    @Slot()
    def payoutAdd(self) -> None:
        titles = {"kinds": "Name of the new kind of payee", "rates": "New rate: paid per\u2026"}
        tab = (
            self._payouts_state.tab
            if self._worker is not None and self._payouts_state is not None
            else ("" if self._worker is not None else self._payouts.tab)
        )
        hint = "Such as hour, crate or load. Its price comes next." if tab == "rates" else ""
        self._payout_types(
            titles.get(tab, "Name of the new payee"),
            "",
            lambda desk, name: desk.add(name),
            tab == "rates",
            hint,
        )

    @Slot()
    def payoutRename(self) -> None:
        if self._worker is not None:
            if self._payouts_state is None or not self._payouts_state.name_now:
                return
            name, rates = self._payouts_state.name_now, self._payouts_state.tab == "rates"
        else:
            name = self._payouts.name_now()
            if not name:
                return
            rates = self._payouts.tab == "rates"
        self._payout_types(
            "What this rate pays for" if rates else "New name",
            name,
            lambda desk, text: desk.rename(text),
            rates,
        )

    @Slot()
    def payoutActive(self) -> None:
        self._payout_does(lambda desk: desk.toggle_active(), mutates=True)

    @Slot()
    def payoutBringsStock(self) -> None:
        self._payout_does(lambda desk: desk.toggle_stock(), mutates=True)

    @Slot()
    def payoutNextKind(self) -> None:
        self._payout_does(lambda desk: desk.next_kind(), mutates=True)

    @Slot()
    def payoutPrice(self) -> None:
        self._payout_does(lambda desk: desk.edit_price())

    @Slot()
    def payoutSavePrice(self) -> None:
        self._payout_does(lambda desk: desk.save_price(), mutates=True)
