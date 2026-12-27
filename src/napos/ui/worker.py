"""Dedicated Qt worker thread that owns Till and its SQLCipher connection."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any, TypeVar

from PySide6.QtCore import QObject, Signal, Slot

from ..data.store import Handover, PastSale, Quote
from ..domain.access import Person
from ..domain.discount import Discount
from ..domain.refunds import Method
from ..domain.sale import Product, Sale
from ..domain.tax import TaxSettings
from ..services.till import SaveFailed, Till

T = TypeVar("T")


@dataclass(frozen=True)
class TillSnapshot:
    """Immutable UI-thread view of the till's in-memory state."""

    products: dict[str, Product]
    tax: TaxSettings
    people: dict[str, Person]
    codes: dict[str, Discount]
    methods: dict[str, Method]
    saves: bool
    result: Any = None


def snapshot_till(till: Till, result: Any = None) -> TillSnapshot:
    """Copy the till's state so the UI thread never shares mutable objects with the worker."""
    return TillSnapshot(
        products=dict(till.products),
        tax=till.tax,
        people={name: replace(person) for name, person in till.people.items()},
        codes=dict(till.codes),
        methods=dict(till.methods),
        saves=till.saves,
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
    )


class TillWorker(QObject):
    """Runs all Till and SQLCipher operations on a single dedicated QThread."""

    saleSaved = Signal(int, object)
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

    @Slot(str, str, object)
    def complete(self, checkout: str, clerk: str, sale: Sale) -> None:
        assert self._till is not None
        try:
            number = self._till.complete(checkout, clerk, sale)
        except SaveFailed as error:
            self.writeFailed.emit(str(error))
            return
        self.saleSaved.emit(number, snapshot_till(self._till))

    @Slot(object)
    def put_product(self, product: Product) -> None:
        assert self._till is not None
        try:
            self._till.put_product(product)
        except SaveFailed as error:
            self.writeFailed.emit(str(error))
            return
        self.writeSucceeded.emit(snapshot_till(self._till))

    @Slot(str, int)
    def receive(self, key: str, units: int) -> None:
        assert self._till is not None
        try:
            self._till.receive(key, units)
        except SaveFailed as error:
            self.writeFailed.emit(str(error))
            return
        self.writeSucceeded.emit(snapshot_till(self._till))

    @Slot(str, int)
    def correct_stock(self, key: str, counted: int) -> None:
        assert self._till is not None
        try:
            self._till.correct_stock(key, counted)
        except SaveFailed as error:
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
        self.writeSucceeded.emit(snapshot_till(self._till, result=handover))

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
                self._till.store.db.close()
                self._till = None
        finally:
            thread = self.thread()
            if thread is not None:
                thread.quit()


class WorkerTillProxy:
    """Read-only proxy for RefundDesk so SQLCipher reads stay on the writer QThread."""

    def __init__(
        self,
        get_products: Callable[[], dict[str, Product]],
        read: Callable[[Callable[[Till], Any]], Any],
    ) -> None:
        self._get_products = get_products
        self._read = read

    @property
    def products(self) -> dict[str, Product]:
        return self._get_products()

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
