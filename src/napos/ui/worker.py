"""Dedicated database worker QThread that owns the SQLCipher connection exclusively."""

from __future__ import annotations

import logging
import queue
import threading
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass
from typing import Any, TypeVar

from PySide6.QtCore import QObject, Qt, QThread, Signal, Slot

from ..data.store import DrawerDay, Handover, PastSale, PendingCheckout, Quote
from ..domain.access import Person
from ..domain.discount import Discount
from ..domain.refunds import Method
from ..domain.sale import ParkedCart, Product
from ..domain.scale import WeighSettings
from ..domain.tax import TaxSettings
from ..services.till import Till

T = TypeVar("T")


@dataclass(frozen=True)
class TillSnapshot:
    """Immutable view of Till state safe to pass from the worker thread to the GUI thread."""

    saves: bool
    products: dict[str, Product]
    tax: TaxSettings
    weigh: WeighSettings
    people: dict[str, Person]
    codes: dict[str, Discount]
    methods: dict[str, Method]
    stock_stale: bool
    reload_error: str
    pending: tuple[PendingCheckout, ...]
    custom_passcode: bool
    drawer_passcode: bool
    opens_drawer: bool
    parked: tuple[ParkedCart, ...]
    day: DrawerDay


def snapshot_till(till: Till) -> TillSnapshot:
    return TillSnapshot(
        saves=till.saves,
        products=dict(till.products),
        tax=till.tax,
        weigh=till.weigh,
        people=dict(till.people),
        codes=dict(till.codes),
        methods=dict(till.methods),
        stock_stale=till.stock_stale,
        reload_error=till.reload_error,
        pending=tuple(till.pending),
        custom_passcode=till.custom_passcode,
        drawer_passcode=till.drawer_passcode,
        opens_drawer=till.opens_drawer,
        parked=tuple(till.parked),
        day=till.drawer_day(),
    )


@dataclass
class _Task:
    fn: Callable[[Till], Any]
    future: Future[Any] | None = None
    on_done: Callable[[Any], None] | None = None
    on_error: Callable[[BaseException], None] | None = None


class DatabaseWorker(QThread):
    """Runs all SQLCipher reads and writes on one dedicated thread.

    The SQLCipher connection is opened inside `run()` and closed before `run()`
    exits, so no other thread ever touches the connection directly.
    """

    _delivered = Signal(object, object, object)

    def __init__(self, open_till: Callable[[], Till], parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._open_till = open_till
        self._queue: queue.Queue[_Task | None] = queue.Queue()
        self._ready = threading.Event()
        self._start_error: BaseException | None = None
        self._thread_id: int | None = None
        self._stopped = False
        self._delivered.connect(self._finish_on_gui, Qt.ConnectionType.QueuedConnection)

    @property
    def thread_id(self) -> int | None:
        return self._thread_id

    def start_and_wait(self) -> None:
        """Start the worker thread and wait until the database connection is open."""
        self.start()
        self._ready.wait()
        if self._start_error is not None:
            self.wait()
            raise self._start_error

    def run(self) -> None:
        self._thread_id = threading.get_ident()
        till: Till | None = None
        try:
            till = self._open_till()
        except BaseException as error:  # noqa: BLE001 - forwarded to the starting thread
            self._start_error = error
            self._ready.set()
            return
        self._ready.set()
        try:
            while True:
                task = self._queue.get()
                if task is None:
                    break
                result: Any = None
                error_out: BaseException | None = None
                try:
                    result = task.fn(till)
                except BaseException as error:  # noqa: BLE001 - forwarded to caller callback/future
                    error_out = error
                if task.future is not None:
                    if error_out is not None:
                        task.future.set_exception(error_out)
                    else:
                        task.future.set_result(result)
                if task.on_done is not None or task.on_error is not None:
                    self._delivered.emit(task, result, error_out)
        finally:
            if till is not None:
                try:
                    till.store.db.close()
                except Exception:
                    logging.getLogger(__name__).exception("could not close database on worker shutdown")

    @Slot(object, object, object)
    def _finish_on_gui(self, task: _Task, result: Any, error: BaseException | None) -> None:
        if error is not None:
            if task.on_error is not None:
                task.on_error(error)
        elif task.on_done is not None:
            task.on_done(result)

    def submit(
        self,
        fn: Callable[[Till], T],
        on_done: Callable[[T], None] | None = None,
        on_error: Callable[[BaseException], None] | None = None,
    ) -> None:
        """Enqueue a database operation without blocking the GUI thread."""
        if self._stopped:
            raise RuntimeError("database worker is stopped")
        self._queue.put(_Task(fn=fn, on_done=on_done, on_error=on_error))

    def call_sync(self, fn: Callable[[Till], T]) -> T:
        """Execute a database operation on the worker thread and wait for its result."""
        if self._stopped:
            raise RuntimeError("database worker is stopped")
        future: Future[T] = Future()
        self._queue.put(_Task(fn=fn, future=future))
        return future.result()

    def stop(self) -> None:
        """Stop the worker thread cleanly and close its SQLCipher connection."""
        if self._stopped:
            return
        self._stopped = True
        self._queue.put(None)
        self.wait()


class WorkerTillProxy:
    """Thin proxy so RefundDesk runs all SQLCipher reads and writes on DatabaseWorker."""

    def __init__(
        self,
        worker: DatabaseWorker,
        get_products: Callable[[], dict[str, Product]],
        on_snapshot: Callable[[TillSnapshot], None],
    ) -> None:
        self._worker = worker
        self._get_products = get_products
        self._on_snapshot = on_snapshot

    @property
    def products(self) -> dict[str, Product]:
        return self._get_products()

    def sale_count(self) -> int:
        return self._worker.call_sync(lambda till: till.sale_count())

    def recent_sales(self, limit: int, offset: int) -> list[tuple[int, str, str, int, int]]:
        return self._worker.call_sync(lambda till: till.recent_sales(limit, offset))

    def past_sale(self, number: int) -> PastSale:
        return self._worker.call_sync(lambda till: till.past_sale(number))

    def quotes(self, number: int, quantities: list[int], cash_step: int, cash_instead: bool) -> list[Quote]:
        return self._worker.call_sync(lambda till: till.quotes(number, quantities, cash_step, cash_instead))

    def line_amounts(self, number: int, quantities: list[int]) -> tuple[int, ...]:
        return self._worker.call_sync(lambda till: till.line_amounts(number, quantities))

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
        def _do(till: Till) -> tuple[Handover, TillSnapshot]:
            handover = till.refund(request, number, clerk, reason, confirmed, restock, cash_step, cash_instead)
            return handover, snapshot_till(till)

        handover, snap = self._worker.call_sync(_do)
        self._on_snapshot(snap)
        return handover
