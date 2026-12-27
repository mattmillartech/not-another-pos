"""Dedicated Qt worker thread that owns Till and its SQLCipher connection."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, TypeVar

from PySide6.QtCore import QObject, Signal, Slot

from ..data.invoices import InvoiceStore
from ..data.payouts import PayoutStore
from ..data.reports import ReportStore
from ..data.store import CatalogDecision, DayClose, DayTotals, Handover, PastSale, Quote
from ..domain.access import Person
from ..domain.devices import DeviceSettings
from ..domain.discount import Discount
from ..domain.methods import OtherMethod
from ..domain.refunds import Method
from ..domain.sale import ParkedCart, PendingCheckout, Product, Sale
from ..domain.scale import WeighSettings
from ..domain.tax import TaxSettings
from ..services.access import Attempt
from ..services.till import SaveFailed, Till

T = TypeVar("T")


@dataclass(frozen=True)
class TillSnapshot:
    """Immutable UI-thread view of the till's in-memory state."""

    products: dict[str, Product]
    catalog_revisions: dict[str, str]
    tax: TaxSettings
    weigh: WeighSettings
    devices: DeviceSettings
    people: dict[str, Person]
    codes: dict[str, Discount]
    others: dict[str, OtherMethod]
    methods: dict[str, Method]
    saves: bool
    custom_passcode: bool
    staff_discount_limit: int
    drawer_passcode: bool
    has_drawer: bool
    opens_drawer: bool
    drawer_simulated: bool
    parked: tuple[ParkedCart, ...]
    pending: PendingCheckout | None
    day_totals: DayTotals
    recovery_key: str
    agent_dir: Path | None = None
    result: Any = None

    @property
    def needs_setup(self) -> bool:
        return bool(self.recovery_key)


def snapshot_till(till: Till, result: Any = None) -> TillSnapshot:
    """Copy the till's state so the UI thread never shares mutable objects with the worker."""
    pending = replace(till.pending, sale=snapshot_sale(till.pending.sale)) if till.pending is not None else None
    return TillSnapshot(
        products=dict(till.products),
        catalog_revisions=dict(till.catalog_revisions),
        tax=till.tax,
        weigh=till.weigh,
        devices=till.devices,
        people={name: replace(person) for name, person in till.people.items()},
        codes=dict(till.codes),
        others=dict(till.others),
        methods=dict(till.methods),
        saves=till.saves,
        custom_passcode=till.custom_passcode,
        staff_discount_limit=till.staff_discount_limit,
        drawer_passcode=till.drawer_passcode,
        has_drawer=till.has_drawer,
        opens_drawer=till.opens_drawer,
        drawer_simulated=till.drawer_simulated,
        parked=tuple(till.parked),
        pending=pending,
        day_totals=till.day_totals(),
        recovery_key=till.recovery_key,
        agent_dir=till.agent_dir,
        result=result,
    )


def snapshot_sale(sale: Sale) -> Sale:
    """Copy a Sale and its mutable lines/lists before sending it across threads."""
    return Sale(
        cash_step=sale.cash_step,
        tax=sale.tax,
        lines=[replace(line) for line in sale.lines],
        payments=list(sale.payments),
        rounding=sale.rounding,
        pending=sale.pending,
        methods=dict(sale.methods),
        discount=sale.discount,
        expected=sale.expected,
    )


class TillWorker(QObject):
    """Runs all Till and SQLCipher operations on a single dedicated QThread."""

    saleSaved = Signal(int, object)
    saleFailed = Signal(str, bool)
    writeSucceeded = Signal(object)
    writeFailed = Signal(str)

    def __init__(self, open_till: Callable[[], Till]) -> None:
        super().__init__()
        self._open_till = open_till
        self._till: Till | None = None
        self._opened = threading.Event()
        self._open_snapshot: TillSnapshot | None = None
        self._open_error: BaseException | None = None

    @Slot()
    def open(self) -> None:
        """Open the Till and SQLCipher connection on the writer QThread."""
        try:
            self._till = self._open_till()
            self._open_snapshot = snapshot_till(self._till)
        except BaseException as error:  # noqa: BLE001  # forward startup error to the UI thread
            self._open_error = error
        finally:
            self._opened.set()

    @Slot(str, str, object, object)
    def complete(self, checkout: str, clerk: str, sale: Sale, active: int | None) -> None:
        assert self._till is not None
        try:
            number = self._till.complete(checkout, clerk, sale, active)
        except SaveFailed as error:
            kept = False
            if sale.frozen:
                try:
                    self._till.save_pending(checkout, clerk, sale, active)
                except SaveFailed:
                    kept = False
                else:
                    kept = True
            self.saleFailed.emit(str(error), kept)
            return
        drawer_alert = self._till.open_for_sale(number)
        self.saleSaved.emit(number, snapshot_till(self._till, result=drawer_alert))

    @Slot(str, str, object, object)
    def save_pending(self, checkout: str, clerk: str, sale: Sale, active: int | None) -> None:
        assert self._till is not None
        try:
            self._till.save_pending(checkout, clerk, sale, active)
        except SaveFailed as error:
            self.writeFailed.emit(str(error))
            return
        self.writeSucceeded.emit(snapshot_till(self._till))

    @Slot(object, object, bool)
    def import_products(self, products: list[Product], counts: Mapping[str, int] | None, add_only: bool) -> None:
        assert self._till is not None
        try:
            result = self._till.import_products(products, counts, add_only=add_only)
        except SaveFailed as error:
            self.writeFailed.emit(str(error))
            return
        self.writeSucceeded.emit(snapshot_till(self._till, result=result))

    @Slot(object, str)
    def put_product(self, product: Product, actor: str = "") -> None:
        assert self._till is not None
        try:
            self._till.put_product(product, actor=actor)
        except SaveFailed as error:
            self.writeFailed.emit(str(error))
            return
        self.writeSucceeded.emit(snapshot_till(self._till))

    @Slot(str)
    def complete_setup(self, code: str) -> None:
        assert self._till is not None
        try:
            self._till.complete_setup(code)
        except (SaveFailed, ValueError) as error:
            self.writeFailed.emit(str(error))
            return
        self.writeSucceeded.emit(snapshot_till(self._till))

    @Slot(str, int, str)
    def receive_stock(self, key: str, quantity: int, note: str) -> None:
        assert self._till is not None
        try:
            self._till.receive_stock(key, quantity, note)
        except (SaveFailed, ValueError) as error:
            self.writeFailed.emit(str(error))
            return
        self.writeSucceeded.emit(snapshot_till(self._till))

    @Slot(str, int, str)
    def correct_stock(self, key: str, counted: int, reason: str) -> None:
        assert self._till is not None
        try:
            self._till.correct_stock(key, counted, reason)
        except (SaveFailed, ValueError) as error:
            self.writeFailed.emit(str(error))
            return
        self.writeSucceeded.emit(snapshot_till(self._till))

    @Slot(object)
    def set_tax(self, settings: TaxSettings) -> None:
        assert self._till is not None
        try:
            self._till.set_tax(settings)
        except SaveFailed as error:
            self.writeFailed.emit(str(error))
            return
        self.writeSucceeded.emit(snapshot_till(self._till))

    @Slot(str, object)
    def put_code(self, code: str, discount: Discount | None) -> None:
        assert self._till is not None
        try:
            self._till.put_code(code, discount)
        except SaveFailed as error:
            self.writeFailed.emit(str(error))
            return
        self.writeSucceeded.emit(snapshot_till(self._till))

    @Slot(object)
    def keep(self, people: list[Person]) -> None:
        assert self._till is not None
        try:
            self._till.keep(people)
        except SaveFailed as error:
            self.writeFailed.emit(str(error))
            return
        self.writeSucceeded.emit(snapshot_till(self._till))

    @Slot(str, float)
    def try_code(self, code: str, now: float) -> None:
        assert self._till is not None
        result = self._till.try_code(code, now)
        self.writeSucceeded.emit(snapshot_till(self._till, result=result))

    @Slot(str, int, str, str, object, object, int, bool)
    def refund(
        self,
        request: str,
        number: int,
        clerk: str,
        reason: str,
        confirmed: Quote,
        restock: frozenset[int],
        cash_step: int,
        cash_instead: bool,
    ) -> None:
        assert self._till is not None
        try:
            handover = self._till.refund(request, number, clerk, reason, confirmed, restock, cash_step, cash_instead)
        except SaveFailed as error:
            self.writeFailed.emit(str(error))
            return
        drawer_alert = self._till.open_for_refund(request) if handover.cash else ""
        self.writeSucceeded.emit(snapshot_till(self._till, result=(handover, drawer_alert)))

    @Slot(str, object, int, int)
    def close_day(self, admin: str, confirmed: DayTotals, expected: int, counted: int) -> None:
        assert self._till is not None
        try:
            closed = self._till.close_day(admin, confirmed, expected, counted)
        except (SaveFailed, ValueError) as error:
            self.writeFailed.emit(str(error))
            return
        self.writeSucceeded.emit(snapshot_till(self._till, result=closed))

    @Slot(int)
    def set_staff_discount_limit(self, limit: int) -> None:
        assert self._till is not None
        try:
            self._till.set_staff_discount_limit(limit)
        except (SaveFailed, ValueError) as error:
            self.writeFailed.emit(str(error))
            return
        self.writeSucceeded.emit(snapshot_till(self._till))

    @Slot(bool)
    def set_custom_passcode(self, required: bool) -> None:
        assert self._till is not None
        try:
            self._till.set_custom_passcode(required)
        except SaveFailed as error:
            self.writeFailed.emit(str(error))
            return
        self.writeSucceeded.emit(snapshot_till(self._till))

    @Slot(object)
    def set_weigh(self, settings: WeighSettings) -> None:
        assert self._till is not None
        try:
            self._till.set_weigh(settings)
        except SaveFailed as error:
            self.writeFailed.emit(str(error))
            return
        self.writeSucceeded.emit(snapshot_till(self._till))

    @Slot(object)
    def set_devices(self, settings: DeviceSettings) -> None:
        assert self._till is not None
        try:
            self._till.set_devices(settings)
        except SaveFailed as error:
            self.writeFailed.emit(str(error))
            return
        self.writeSucceeded.emit(snapshot_till(self._till))

    @Slot(str, object, str, object)
    def park(self, clerk: str, sale: Sale, checkout: str, active: int | None) -> None:
        assert self._till is not None
        try:
            cart = self._till.park(clerk, sale, checkout, active)
        except SaveFailed as error:
            self.writeFailed.emit(str(error))
            return
        self.writeSucceeded.emit(snapshot_till(self._till, result=cart))

    @Slot(int, str, object, str, float)
    def resume(
        self,
        parked_id: int,
        clerk: str,
        current: tuple[Sale, str, int | None] | None,
        code: str,
        now: float,
    ) -> None:
        assert self._till is not None
        try:
            result = self._till.resume(parked_id, clerk, current, code, now)
        except (SaveFailed, ValueError) as error:
            self.writeFailed.emit(str(error))
            return
        self.writeSucceeded.emit(snapshot_till(self._till, result=result))

    @Slot(int)
    def discard_parked(self, parked_id: int) -> None:
        assert self._till is not None
        try:
            self._till.discard_parked(parked_id)
        except SaveFailed as error:
            self.writeFailed.emit(str(error))
            return
        self.writeSucceeded.emit(snapshot_till(self._till))

    @Slot(int, str)
    def set_parked_note(self, parked_id: int, note: str) -> None:
        assert self._till is not None
        try:
            self._till.set_parked_note(parked_id, note)
        except SaveFailed as error:
            self.writeFailed.emit(str(error))
            return
        self.writeSucceeded.emit(snapshot_till(self._till))

    @Slot(bool, str, str, float)
    def try_passcode(self, admin_only: bool, name: str, code: str, now: float) -> None:
        assert self._till is not None
        people = self._till.admins() if admin_only else [self._till.people[name]]
        result = self._till.try_passcode(people, code, now)
        self.writeSucceeded.emit(snapshot_till(self._till, result=result))

    @Slot(str, str, str, object, object, str, float)
    def reverse_payments(
        self,
        request: str,
        checkout: str,
        clerk: str,
        sale: Sale,
        voided: frozenset[int],
        code: str,
        now: float,
    ) -> None:
        assert self._till is not None
        try:
            result = self._till.reverse_payments(request, checkout, clerk, sale, voided, code, now)
        except (SaveFailed, ValueError) as error:
            self.writeFailed.emit(str(error))
            return
        self.writeSucceeded.emit(snapshot_till(self._till, result=result))

    @Slot(bool, str, float)
    def set_drawer_passcode(self, required: bool, code: str, now: float) -> None:
        assert self._till is not None
        try:
            result = self._till.set_drawer_passcode(required, code, now)
        except (SaveFailed, ValueError) as error:
            self.writeFailed.emit(str(error))
            return
        self.writeSucceeded.emit(snapshot_till(self._till, result=result))

    @Slot(str, str, int, str, str, str, float)
    def record_drawer_event(
        self,
        request: str,
        kind: str,
        cents: int,
        clerk: str,
        reason: str,
        code: str,
        now: float,
    ) -> None:
        assert self._till is not None
        try:
            result = self._till.record_drawer_event(request, kind, cents, clerk, reason, code, now)
        except (SaveFailed, ValueError) as error:
            self.writeFailed.emit(str(error))
            return
        self.writeSucceeded.emit(snapshot_till(self._till, result=result))

    @Slot(object, object, object)
    def run_read(self, call: Callable[[Till], Any], box: list[Any], done: threading.Event) -> None:
        """Execute a read-only call on the writer QThread and signal completion."""
        assert self._till is not None
        try:
            box.append((True, call(self._till)))
        except BaseException as error:  # noqa: BLE001  # forward read error to the calling thread
            box.append((False, error))
        finally:
            done.set()

    @Slot()
    def shutdown(self) -> None:
        """Close the SQLCipher connection on this thread and stop the event loop."""
        try:
            if self._till is not None:
                self._till.close()
                self._till = None
        finally:
            thread = self.thread()
            if thread is not None:
                thread.quit()


class _WorkerBookProxy:
    """Proxies PayoutStore or ReportStore calls onto the writer QThread."""

    def __init__(self, book_cls: type[Any], call: Callable[[Callable[[Till], Any]], Any]) -> None:
        self._book_cls = book_cls
        self._call = call

    def __getattr__(self, name: str) -> Callable[..., Any]:
        def method(*args: Any, **kwargs: Any) -> Any:
            return self._call(lambda till: getattr(self._book_cls(till.store), name)(*args, **kwargs))

        return method


class _WorkerStoreProxy:
    """Proxies Store calls used by AgentDesk onto the writer QThread."""

    def __init__(
        self,
        read: Callable[[Callable[[Till], Any]], Any],
        mutate: Callable[[Callable[[Till], Any]], Any],
    ) -> None:
        self._read = read
        self._mutate = mutate

    def proposal_results(self, epoch: str, limit: int) -> list[dict[str, str]]:
        return list(self._read(lambda till: till.store.proposal_results(epoch, limit)))

    def proposal_decided(self, proposal_id: str) -> bool:
        return bool(self._read(lambda till: till.store.proposal_decided(proposal_id)))

    def reject_product_proposal(self, actor: str, decision: CatalogDecision) -> None:
        self._mutate(lambda till: till.store.reject_product_proposal(actor, decision))


class WorkerTillProxy:
    """Proxy for RefundDesk, DayCloseService, PayoutService, InvoiceService, MethodDesk, ReportDesk and AgentDesk."""

    def __init__(
        self,
        get_products: Callable[[], dict[str, Product]],
        get_catalog_revisions: Callable[[], dict[str, str]],
        get_weigh: Callable[[], WeighSettings],
        get_people: Callable[[], dict[str, Person]],
        get_others: Callable[[], dict[str, OtherMethod]],
        get_methods: Callable[[], dict[str, Method]],
        get_saves: Callable[[], bool],
        get_has_drawer: Callable[[], bool],
        get_opens_drawer: Callable[[], bool],
        get_drawer_simulated: Callable[[], bool],
        get_day_totals: Callable[[], DayTotals],
        read: Callable[[Callable[[Till], Any]], Any],
        mutate: Callable[[Callable[[Till], Any]], Any],
    ) -> None:
        self._get_products = get_products
        self._get_catalog_revisions = get_catalog_revisions
        self._get_weigh = get_weigh
        self._get_people = get_people
        self._get_others = get_others
        self._get_methods = get_methods
        self._get_saves = get_saves
        self._get_has_drawer = get_has_drawer
        self._get_opens_drawer = get_opens_drawer
        self._get_drawer_simulated = get_drawer_simulated
        self._get_day_totals = get_day_totals
        self._read = read
        self._mutate = mutate
        self._store = _WorkerStoreProxy(read, mutate)

    @property
    def store(self) -> _WorkerStoreProxy:
        return self._store

    @property
    def products(self) -> dict[str, Product]:
        return self._get_products()

    @property
    def catalog_revisions(self) -> dict[str, str]:
        return self._get_catalog_revisions()

    @property
    def weigh(self) -> WeighSettings:
        return self._get_weigh()

    def put_product(self, product: Product, *, actor: str = "", proposal: CatalogDecision | None = None) -> None:
        self._mutate(lambda till: till.put_product(product, actor=actor, proposal=proposal))

    @property
    def people(self) -> dict[str, Person]:
        return self._get_people()

    @property
    def others(self) -> dict[str, OtherMethod]:
        return self._get_others()

    @property
    def methods(self) -> dict[str, Method]:
        return self._get_methods()

    @property
    def for_marked(self) -> dict[str, str]:
        return {key: method.name for key, method in self._get_others().items() if method.restricted and method.active}

    def method_name(self, method: str) -> str:
        other = self._get_others().get(method)
        return other.name if other else method

    def put_method(self, method: OtherMethod) -> None:
        self._mutate(lambda till: till.put_method(method))

    @property
    def saves(self) -> bool:
        return self._get_saves()

    @property
    def has_drawer(self) -> bool:
        return self._get_has_drawer()

    @property
    def opens_drawer(self) -> bool:
        return self._get_opens_drawer()

    @property
    def drawer_simulated(self) -> bool:
        return self._get_drawer_simulated()

    def admins(self) -> list[Person]:
        return [person for person in self._get_people().values() if person.admin]

    def try_passcode(self, people: Iterable[Person], code: str, now: float) -> tuple[Attempt, str]:
        names = [person.name for person in people]
        result: tuple[Attempt, str] = self._mutate(
            lambda till: till.try_passcode([till.people[name] for name in names], code, now)
        )
        return result

    def saved(self, keys: Iterable[str] = (), cash: bool = False) -> str:
        key_tuple = tuple(keys)
        return str(self._mutate(lambda till: till.saved(key_tuple, cash=cash)))

    def payout_book(self) -> _WorkerBookProxy:
        return _WorkerBookProxy(PayoutStore, self._read)

    def invoice_book(self) -> _WorkerBookProxy:
        return _WorkerBookProxy(InvoiceStore, self._read)

    def report_book(self) -> _WorkerBookProxy:
        return _WorkerBookProxy(ReportStore, self._read)

    def day_totals(self) -> DayTotals:
        return self._get_day_totals()

    def close_day(self, admin: str, confirmed: DayTotals, expected: int, counted: int) -> DayClose:
        raise RuntimeError("day close writes must be dispatched asynchronously through Controller")

    def sale_count(self) -> int:
        return int(self._read(lambda till: till.sale_count()))

    def recent_sales(self, limit: int, offset: int) -> list[tuple[int, str, str, int, int]]:
        return list(self._read(lambda till: till.recent_sales(limit, offset)))

    def past_sale(self, number: int) -> PastSale:
        result: PastSale = self._read(lambda till: till.past_sale(number))
        return result

    def quotes(self, number: int, quantities: list[int], cash_step: int, cash_instead: bool) -> list[Quote]:
        return list(self._read(lambda till: till.quotes(number, quantities, cash_step, cash_instead)))

    def line_amounts(self, number: int, quantities: list[int]) -> tuple[int, ...]:
        return tuple(self._read(lambda till: till.line_amounts(number, quantities)))

    def refund(
        self,
        request: str,
        number: int,
        clerk: str,
        reason: str,
        confirmed: Quote,
        restock: frozenset[int],
        cash_step: int,
        cash_instead: bool,
    ) -> Handover:
        raise RuntimeError("refund writes must be dispatched asynchronously through Controller")
