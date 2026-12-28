"""Dedicated Qt worker thread that owns Till, its SQLCipher connection, and worker-side desks."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from time import time
from typing import Any

from PySide6.QtCore import QObject, Signal, Slot

from .. import demo
from ..agent.protocol import Proposal
from ..data.invoices import InvoiceStore
from ..data.store import DayTotals, Quote
from ..devices import DrawerDevice
from ..domain.access import Person
from ..domain.devices import DeviceSettings
from ..domain.discount import Discount
from ..domain.methods import OtherMethod
from ..domain.refunds import Method
from ..domain.sale import ParkedCart, PendingCheckout, Product, Sale
from ..domain.scale import WeighSettings
from ..domain.tax import TaxSettings
from ..services.agent import AgentDesk
from ..services.invoices import InvoiceDesk, InvoiceService
from ..services.methods import MethodDesk
from ..services.payouts import PayoutDesk, PayoutService
from ..services.refunds import RefundDesk
from ..services.reports import ReportDesk
from ..services.till import SaveFailed, Till
from .agent_review import AgentReview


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
    invoice_customers: tuple[str, ...] = ()
    agent_dir: Path | None = None
    result: Any = None

    @property
    def needs_setup(self) -> bool:
        return bool(self.recovery_key)


@dataclass(frozen=True)
class InvoiceDeskState:
    """Immutable UI-thread snapshot of InvoiceDesk."""

    view: dict[str, Any]
    note: str
    question: str


@dataclass(frozen=True)
class PayoutDeskState:
    """Immutable UI-thread snapshot of PayoutDesk."""

    view: dict[str, Any]
    wants_quantity: bool
    stock_mode: str
    note: str
    question: str
    tab: str
    name_now: str
    typed: str


@dataclass(frozen=True)
class ReportDeskState:
    """Immutable UI-thread snapshot of ReportDesk."""

    view: dict[str, Any]
    has_table: bool
    file_name: str


@dataclass(frozen=True)
class MethodDeskState:
    """Immutable UI-thread snapshot of MethodDesk."""

    view: dict[str, Any]
    one_name: str
    pricing: bool


@dataclass(frozen=True)
class AgentDeskState:
    """Immutable UI-thread snapshot of AgentReview / AgentDesk."""

    view: dict[str, Any]
    pending: int
    epoch: str
    cleanup_pending: bool
    requested: int
    problem: str
    proposals: tuple[Proposal, ...]
    reviewed_ticket: str
    reviewed_item: Proposal | None


def snapshot_till(till: Till, result: Any = None) -> TillSnapshot:
    """Copy the till's state so the UI thread never shares mutable objects with the worker."""
    pending = replace(till.pending, sale=snapshot_sale(till.pending.sale)) if till.pending is not None else None
    customers = tuple(InvoiceStore(till.store).customers())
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
        invoice_customers=customers,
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


def capture_invoice_state(desk: InvoiceDesk) -> InvoiceDeskState:
    return InvoiceDeskState(view=desk.view(), note=desk.note, question=desk.question())


def capture_payout_state(desk: PayoutDesk) -> PayoutDeskState:
    return PayoutDeskState(
        view=desk.view(),
        wants_quantity=desk.wants_quantity,
        stock_mode=desk.stock_mode,
        note=desk.note,
        question=desk.question(),
        tab=desk.tab,
        name_now=desk.name_now(),
        typed=desk.typed,
    )


def capture_report_state(desk: ReportDesk) -> ReportDeskState:
    return ReportDeskState(view=desk.view(), has_table=desk.table is not None, file_name=desk.file_name)


def capture_method_state(desk: MethodDesk) -> MethodDeskState:
    return MethodDeskState(view=desk.view(), one_name=desk.one.name if desk.one else "", pricing=desk.pricing)


def capture_agent_state(review: AgentReview, *, include_view: bool = True) -> AgentDeskState:
    view = review.view() if include_view else {}
    ticket = str(view.get("item", {}).get("ticket", "")) if include_view else review._ticket
    return AgentDeskState(
        view=view,
        pending=len(review.desk.proposals),
        epoch=review.desk.epoch,
        cleanup_pending=review.desk.cleanup_pending,
        requested=len(review.desk.requested),
        problem=review.desk.problem,
        proposals=tuple(review.desk.proposals.values()),
        reviewed_ticket=ticket,
        reviewed_item=review.current(),
    )


class TillWorker(QObject):
    """Runs all Till, SQLCipher, and service-desk operations on a single dedicated QThread."""

    opened = Signal(object)
    openFailed = Signal(object)
    saleSaved = Signal(int, object)
    saleFailed = Signal(str, bool)
    writeSucceeded = Signal(object)
    writeFailed = Signal(str)
    snapshotUpdated = Signal(object)
    taskDone = Signal(int, object, object, object)

    def __init__(self, open_till: Callable[[], Till], now: Callable[[], float] = time) -> None:
        super().__init__()
        self._open_till = open_till
        self._now = now
        self._till: Till | None = None
        self.refund_desk: RefundDesk | None = None
        self.invoice_service: InvoiceService | None = None
        self.invoice_desk: InvoiceDesk | None = None
        self.payout_service: PayoutService | None = None
        self.payout_desk: PayoutDesk | None = None
        self.report_desk: ReportDesk | None = None
        self.method_desk: MethodDesk | None = None
        self.agent_review: AgentReview | None = None

    def _init_desks(self) -> None:
        assert self._till is not None
        self.refund_desk = RefundDesk(self._till, demo.CASH_STEP)
        self.invoice_service = InvoiceService(self._till, demo.CASH_STEP)
        self.invoice_desk = InvoiceDesk(self.invoice_service)
        self.payout_service = PayoutService(self._till, demo.CASH_STEP)
        self.payout_desk = PayoutDesk(self.payout_service, lambda: datetime.fromtimestamp(self._now()).date())
        self.report_desk = ReportDesk(self._till, lambda: datetime.fromtimestamp(self._now()), self._till.method_name)
        self.method_desk = MethodDesk(self._till)
        self.agent_review = (
            AgentReview(AgentDesk(self._till, self._till.agent_dir)) if self._till.agent_dir is not None else None
        )

    def reset_refund_desk(self) -> dict[str, Any]:
        assert self._till is not None
        self.refund_desk = RefundDesk(self._till, demo.CASH_STEP)
        return self.refund_desk.view()

    def reset_invoice_desk(self) -> InvoiceDeskState:
        assert self.invoice_service is not None
        self.invoice_desk = InvoiceDesk(self.invoice_service)
        return capture_invoice_state(self.invoice_desk)

    def reset_payout_desk(self) -> PayoutDeskState:
        assert self.payout_service is not None
        self.payout_desk = PayoutDesk(self.payout_service, lambda: datetime.fromtimestamp(self._now()).date())
        return capture_payout_state(self.payout_desk)

    def reset_report_desk(self) -> ReportDeskState:
        assert self._till is not None
        self.report_desk = ReportDesk(self._till, lambda: datetime.fromtimestamp(self._now()), self._till.method_name)
        return capture_report_state(self.report_desk)

    def reset_method_desk(self) -> MethodDeskState:
        assert self._till is not None
        self.method_desk = MethodDesk(self._till)
        return capture_method_state(self.method_desk)

    @Slot()
    def open(self) -> None:
        """Open the Till and SQLCipher connection on the writer QThread."""
        try:
            self._till = self._open_till()
            self._init_desks()
            snapshot = snapshot_till(self._till)
        except BaseException as error:  # noqa: BLE001  # forward startup error asynchronously to the UI thread
            self.openFailed.emit(error)
            return
        self.opened.emit(snapshot)

    @Slot(object)
    def use_drawer(self, drawer: DrawerDevice | None) -> None:
        if self._till is None:
            return
        self._till.use_drawer(drawer)
        self.snapshotUpdated.emit(snapshot_till(self._till))

    @Slot()
    def restore_pending(self) -> None:
        assert self._till is not None
        try:
            pending = self._till.restore_pending()
        except (SaveFailed, ValueError) as error:
            self.writeFailed.emit(str(error))
            return
        self.writeSucceeded.emit(snapshot_till(self._till, result=pending))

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

    @Slot(int, object, bool)
    def run_task(self, seq: int, work: Callable[[TillWorker], Any], with_snapshot: bool) -> None:
        """Execute an asynchronous desk read/write on the writer QThread."""
        if self._till is None:
            self.taskDone.emit(seq, None, None, RuntimeError("till is not open"))
            return
        try:
            result = work(self)
            snapshot = snapshot_till(self._till) if with_snapshot else None
        except BaseException as error:  # noqa: BLE001  # forward task error asynchronously to the UI thread
            self.taskDone.emit(seq, None, None, error)
            return
        self.taskDone.emit(seq, result, snapshot, None)

    @Slot()
    def shutdown(self) -> None:
        """Revoke agent exchange, close the SQLCipher connection on this thread, and stop the event loop."""
        try:
            if self.agent_review is not None:
                try:
                    self.agent_review.desk.reset(wait=True)
                except (OSError, ValueError) as error:
                    logging.getLogger(__name__).warning("Could not clear the agent exchange: %s", error)
                self.agent_review = None
            if self._till is not None:
                self._till.close()
                self._till = None
        finally:
            thread = self.thread()
            if thread is not None:
                thread.quit()
