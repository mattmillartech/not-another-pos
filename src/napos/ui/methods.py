"""Settings > Other payment methods: what its buttons do, mixed into the controller. See services/methods.py."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import Slot

from ..domain.sale import Sale
from ..services.methods import MethodDesk
from ..services.till import SaveFailed, Till
from .worker import MethodDeskState, TillWorker, capture_method_state

if TYPE_CHECKING:
    from ..domain.refunds import Method
    from .controller import Naming


class SettingUpMethods:
    """The part of the controller behind MethodScreen.qml."""

    if TYPE_CHECKING:  # what the controller has
        till: Till | None
        _worker: TillWorker | None
        _saving: bool
        sale: Sale
        _screen: str
        _elevated: bool
        _entry: str
        _naming: Naming | None

        @property
        def _payment_methods(self) -> dict[str, Method]: ...
        def _emit(self, message: str = "") -> None: ...
        def _run_worker_task(
            self,
            work: Callable[[TillWorker], Any],
            on_done: Callable[[Any, BaseException | None], None],
            *,
            busy: bool = True,
            with_snapshot: bool = True,
        ) -> None: ...

    def _new_methods(self, *, fetch: bool = True) -> None:
        self._entry = ""
        self._methods_state: MethodDeskState | None = None
        if self._worker is not None:
            if not fetch:
                return

            def done(state: MethodDeskState, error: BaseException | None) -> None:
                if error is not None:
                    self._emit(str(error))
                    return
                self._methods_state = state
                self._emit()

            self._run_worker_task(lambda worker: worker.reset_method_desk(), done, with_snapshot=False)
            return
        assert self.till is not None
        self._methods = MethodDesk(self.till)

    def _methods_view(self) -> dict[str, Any]:
        if self._worker is not None:
            return dict(self._methods_state.view) if self._methods_state is not None else {}
        return self._methods.view()

    def _change_method(self, act: Callable[[MethodDesk], None]) -> str:
        """Run one change, and say what is wrong with it, if anything."""
        try:
            act(self._methods)
        except SaveFailed as error:
            return f"Not saved: {error}"
        except ValueError as error:
            return str(error)
        finally:
            self.sale.methods = self._payment_methods  # what has been paid on it keeps the rules it had
        return ""

    def _method_does(
        self,
        act: Callable[[MethodDesk], None],
        *,
        mutates: bool = False,
        clear_entry_if_not_pricing: bool = False,
    ) -> None:
        if self._saving or not self._elevated or self._screen != "methods":
            return
        if self._worker is not None:

            def work(worker: TillWorker) -> tuple[str, MethodDeskState]:
                assert worker.method_desk is not None
                problem = ""
                try:
                    act(worker.method_desk)
                except SaveFailed as error:
                    problem = f"Not saved: {error}"
                except ValueError as error:
                    problem = str(error)
                return problem, capture_method_state(worker.method_desk)

            def done(result: tuple[str, MethodDeskState], error: BaseException | None) -> None:
                if error is not None:
                    self._emit(str(error))
                    return
                problem, state = result
                self._methods_state = state
                self.sale.methods = self._payment_methods
                if clear_entry_if_not_pricing and not state.pricing:
                    self._entry = ""
                self._emit(problem)

            self._run_worker_task(work, done, with_snapshot=mutates)
            return
        problem = self._change_method(act)
        if clear_entry_if_not_pricing and not self._methods.pricing:
            self._entry = ""
        self._emit(problem)

    def _method_types(self, title: str, text: str, done_fn: Callable[[MethodDesk, str], None]) -> None:
        from .controller import Naming

        if self._saving or not self._elevated or self._screen != "methods":
            return
        if self._worker is not None:

            def take_async(name: str, finish: Callable[[str], None]) -> None:
                def work(worker: TillWorker) -> tuple[str, MethodDeskState]:
                    assert worker.method_desk is not None
                    problem = ""
                    try:
                        done_fn(worker.method_desk, name)
                    except SaveFailed as error:
                        problem = f"Not saved: {error}"
                    except ValueError as error:
                        problem = str(error)
                    return problem, capture_method_state(worker.method_desk)

                def on_done(result: tuple[str, MethodDeskState], error: BaseException | None) -> None:
                    if error is not None:
                        finish(str(error))
                        return
                    problem, state = result
                    self._methods_state = state
                    self.sale.methods = self._payment_methods
                    finish(problem)

                self._run_worker_task(work, on_done, with_snapshot=True)

            self._naming = Naming("method", text, title=title, done_async=take_async)
            self._emit()
            return

        def take(name: str) -> str:
            return self._change_method(lambda desk: done_fn(desk, name))

        self._naming = Naming("method", text, title=title, done=take)
        self._emit()

    @Slot(int)
    def methodTurn(self, by: int) -> None:
        self._method_does(lambda desk: desk.turn(by))

    @Slot(str)
    def methodPick(self, key: str) -> None:
        self._entry = ""
        self._method_does(lambda desk: desk.pick(key))

    @Slot()
    def methodAdd(self) -> None:
        self._method_types("Name of the new payment method", "", lambda desk, name: desk.add(name))

    @Slot()
    def methodRename(self) -> None:
        if self._worker is not None:
            if self._methods_state is None or not self._methods_state.one_name:
                return
            name = self._methods_state.one_name
        else:
            if not self._methods.one:
                return
            name = self._methods.one.name
        self._method_types("New name", name, lambda desk, text: desk.rename(text))

    @Slot(str)
    def methodToggle(self, rule: str) -> None:
        self._method_does(lambda desk: desk.toggle(rule), mutates=True)

    @Slot()
    def methodAnyAmount(self) -> None:
        self._method_does(lambda desk: desk.any_amount(), mutates=True)

    @Slot()
    def methodTypeFace(self) -> None:
        self._entry = ""
        self._method_does(lambda desk: desk.type_face())

    @Slot()
    def methodSaveFace(self) -> None:
        entry = self._entry
        self._method_does(
            lambda desk: desk.set_face(entry),
            mutates=True,
            clear_entry_if_not_pricing=True,
        )
