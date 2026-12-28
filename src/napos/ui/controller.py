"""What the QML screens see. The demo saves nothing; a trial saves sales, products and tax."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterable
from contextlib import suppress
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from time import monotonic, time
from typing import Any
from uuid import uuid4

from PySide6.QtCore import Property, QCoreApplication, QObject, QTimer, Signal, SignalInstance, Slot

from .. import demo
from ..agent.exchange import ExchangeBusy
from ..agent.protocol import Proposal
from ..data.store import MAX_DRAWER_CASH
from ..devices import BarcodeScanner, DeviceError, DrawerDevice, Patience, ReceiptPrinter
from ..devices.hardware import Devices, Hardware
from ..devices.printer import EscposPrinter
from ..domain.access import usable
from ..domain.catalog_csv import ImportMode, PresetName, parse_csv_bytes, validate_import
from ..domain.devices import PAPER_COLUMNS, SCALE_SPEEDS
from ..domain.discount import CODE, PERCENT_POINTS, STAFF, Discount, admin_discount_label
from ..domain.money import ONE, line_total, money, parse_decimal, quantity_text
from ..domain.receipt import ReceiptLine, format_receipt_line
from ..domain.refunds import CARDS, INVOICE
from ..domain.sale import CUSTOM_LABEL, MAX_CUSTOM, Line, Payment, Product, Sale, item_count, scanned
from ..domain.scale import (
    TARE_MANUAL,
    TARE_NONE,
    TARE_PRESET,
    TARE_SCALE,
    Scale,
    check_reading,
    tare_source_label,
)
from ..domain.tax import NO_TAX, TaxRate, TaxSettings, tax_on
from ..services.access import Attempt, hash_passcode
from ..services.agent import AgentDesk
from ..services.catalog import filter_products
from ..services.day_close import DayCloseService, DaySummary
from ..services.refunds import RefundDesk
from ..services.till import Resumed, SaveFailed, Till, open_demo
from .agent_review import AgentReview
from .devices import TEST_SLIP, after, devices_view, scale_line
from .importing import CatalogImportDesk, write_catalog_file, write_errors_file, write_template_file
from .invoicing import Invoicing
from .methods import SettingUpMethods
from .paying import Paying
from .paying_out import PayingOut, demo_payees
from .pictures import PICTURES_PER_PAGE, decode_picture, find_pictures, picture_roots, picture_source, read_csv_picture
from .reporting import Reporting

PAGE = 16  # product tiles on one page
ROWS = 4  # cart rows on one page
REVERSAL_ROWS = 5  # payments on one page of the reversal panel
RECORDED_ROWS = 4  # payments shown one by one in the payment summary
PARKED_ROWS = 4  # parked baskets on one page
NOTICE_ROWS = 6  # things listed on one page about a resumed basket
FAVOURITES = "Favourites"  # the tab that shows every product
TABS = 5  # category buttons on the sale screen, Favourites and More included
ADMIN_ROWS = 8  # products on one page of the admin list
# Those that need the admin passcode.
ADMIN_SCREENS = (
    "admin",
    "agent",
    "settings",
    "devices",
    "methods",
    "refund",
    "invoices",
    "close",
    "import",
    "payouts",
    "reports",
)
AGENT_POLL = 2000  # milliseconds between checks for newly submitted proposals
SCALE_POLL = 250  # milliseconds between looks at the scale while something is weighed
PRINTER_FAILED = "The receipt did not print. The sale is saved."
PRINTER_WAIT = 5.0  # seconds before the clerk is told that the printer does not answer
RECEIPT_ROWS = 6  # lines listed on the saved screen
IDLE_SECONDS = 120  # an unattended admin screen locks after this
MAX_IMPORT_PICTURES = 512  # bound decoder calls per CSV preview, including failed reads
MAX_IMPORT_PICTURE_MIB = 16  # bound the JPEG data retained across the preview and commit
MAX_IMPORT_PICTURE_BYTES = MAX_IMPORT_PICTURE_MIB * 1024 * 1024
STAFF_DISCOUNTS_CLEARED = "Staff discounts cleared because they exceed the limit."


class _BgBridge(QObject):
    """Delivers off-UI-thread task results back onto the Qt main thread."""

    done = Signal(int, object, object)


class Good(str):
    """A message that says something went as asked, so it is not shown as an error."""


def _over_short(cents: int) -> str:
    """How far a count is from the cash expected, in words: a minus sign is easily missed."""
    return money(abs(cents)) + (" over" if cents > 0 else " short" if cents < 0 else "")


def _percent(points: int) -> str:
    whole, part = divmod(points, 100)
    return f"{whole}.{part:02d}".rstrip("0").rstrip(".") + "%"


@dataclass
class Lock:
    """A passcode being asked for or set."""

    kind: str  # "clerk", "admin" or "set"
    name: str = ""
    then: str = ""  # the screen to open once it is right
    entry: str = ""
    first: str = ""  # when setting: the first typing, to compare the second with
    message: str = ""
    act: Callable[[str], None] | None = None  # done once it is right, given who allowed it, in place of `then`
    instead: Callable[[], None] | None = None  # done when it is cancelled
    cancel: str = ""  # what the Cancel button says when it does that
    record: Callable[[str], tuple[Attempt, str]] | None = None  # the till checks the passcode as it does this


@dataclass
class Naming:
    """A name being typed on the screen keyboard."""

    purpose: str  # "new", "rename", or "drawer_reason"
    text: str = ""
    shift: bool = False
    message: str = ""
    title: str = ""
    hint: str = ""  # an example, or what else helps, under what is typed
    done: Callable[[str], str] | None = None  # takes the text on OK, and says what is wrong with it, if anything


DRAWER_TITLES = {
    "no_sale": "No-Sale",
    "cash_drop": "Cash Drop",
    "float_top_up": "Float Top-Up",
}
DRAWER_REASONS = {
    "no_sale": ["Make change", "Check drawer", "Mistake"],
    "cash_drop": ["Safe drop", "Bank deposit", "Excess cash"],
    "float_top_up": ["Add change", "Mid-shift float", "Manager top-up"],
}


@dataclass
class DrawerAction:
    """A no-sale, cash drop or float top-up being entered. It holds no approval: the till checks that."""

    kind: str  # "no_sale", "cash_drop", or "float_top_up"
    reason: str = ""
    message: str = ""
    asking: str = ""  # a question to answer before going on
    done: str = ""  # what was recorded, shown until the clerk taps Done
    request: str = field(default_factory=lambda: uuid4().hex)  # so a retry cannot record it twice


NAME_LENGTH = 40
NAME_KEYS = "abcdefghijklmnopqrstuvwxyz0123456789 -'&().,/"
CORRECTION_REASONS = ("Stock count", "Damaged", "Spoiled", "Missing")


def demo_till(drawer: DrawerDevice | None = None) -> Till:
    people = demo.people()
    for person in people:
        if person.admin:
            person.passcode = hash_passcode(demo.ADMIN_PASSCODE)
    till = open_demo(demo.PRODUCTS, demo.TAX, demo.METHODS, people, drawer=drawer)
    till.put_code(demo.DISCOUNT_CODE, Discount(CODE + demo.DISCOUNT_CODE, points=1000))
    demo_payees(till)
    return till


_ACTIVE_SLICES: dict[str, frozenset[str]] = {
    "setup": frozenset({"setup", "lock", "naming", "drawer"}),
    "start": frozenset({"unfinished", "lock", "naming", "drawer"}),
    "sell": frozenset({"sell", "entry_view", "custom", "discount", "parked", "cart", "lock", "naming", "drawer"}),
    "pay": frozenset({"pay", "cart", "lock", "naming", "drawer"}),
    "saved": frozenset({"saved", "lock", "naming", "drawer"}),
    "admin": frozenset({"admin", "lock", "naming", "drawer"}),
    "agent": frozenset({"agent", "lock", "naming", "drawer"}),
    "import": frozenset({"importing", "lock", "naming", "drawer"}),
    "refund": frozenset({"refund", "lock", "naming", "drawer"}),
    "invoices": frozenset({"invoices", "lock", "naming", "drawer"}),
    "methods": frozenset({"methods", "lock", "naming", "drawer"}),
    "close": frozenset({"close", "lock", "naming", "drawer"}),
    "payouts": frozenset({"payouts", "lock", "naming", "drawer"}),
    "reports": frozenset({"reports", "lock", "naming", "drawer"}),
    "settings": frozenset({"tax", "settings", "lock", "naming", "drawer"}),
    "devices": frozenset({"devices", "entry_view", "lock", "naming", "drawer"}),
}
_ALL_SLICES: tuple[str, ...] = (
    "setup",
    "unfinished",
    "sell",
    "entry_view",
    "custom",
    "discount",
    "parked",
    "cart",
    "pay",
    "saved",
    "admin",
    "agent",
    "importing",
    "refund",
    "invoices",
    "methods",
    "close",
    "payouts",
    "reports",
    "tax",
    "settings",
    "devices",
    "lock",
    "naming",
    "drawer",
)


class Controller(Paying, PayingOut, Invoicing, Reporting, SettingUpMethods, QObject):
    changed = Signal()
    modeChanged = Signal()
    weighingChanged = Signal()  # apart from `changed`, so a moving scale does not redraw the cart
    screenChanged = Signal()
    clerkChanged = Signal()
    messageChanged = Signal()
    messageGoodChanged = Signal()
    adminNoticeChanged = Signal()
    askChanged = Signal()
    entryChanged = Signal()
    scannerProblemChanged = Signal()
    agentPendingChanged = Signal()
    agentErrorChanged = Signal()
    setupChanged = Signal()
    lockChanged = Signal()
    namingChanged = Signal()
    drawerChanged = Signal()
    unfinishedChanged = Signal()
    sellChanged = Signal()
    customChanged = Signal()
    discountChanged = Signal()
    parkedChanged = Signal()
    cartChanged = Signal()
    payChanged = Signal()
    savedChanged = Signal()
    adminChanged = Signal()
    agentChanged = Signal()
    importingChanged = Signal()
    refundChanged = Signal()
    invoicesChanged = Signal()
    methodsChanged = Signal()
    closeChanged = Signal()
    payoutsChanged = Signal()
    reportsChanged = Signal()
    taxChanged = Signal()
    settingsChanged = Signal()
    devicesChanged = Signal()

    def __init__(
        self,
        till: Till | None = None,
        scale: Scale | None = None,
        printer: ReceiptPrinter | None = None,
        scanner: BarcodeScanner | None = None,
        hardware: Hardware | None = None,
    ) -> None:
        super().__init__()
        self.till = till or demo_till()
        self.scale = scale
        self.printer = printer
        self.hardware = hardware  # this computer's ports and printers; None where stand-ins are used
        self._devices: Devices | None = None
        self._found_printers: list[str] = []
        self._found_ports: list[str] = []
        if hardware is not None:
            self._open_devices()
        self._simulated = self.till.drawer_simulated or (self.printer is not None and self.printer.status().simulated)
        self._test_print: object | None = None
        self._printer_call = Patience("printer", PRINTER_WAIT)
        self.scanner = scanner
        self._last_receipt: tuple[str, ...] = ()
        if self.scanner is not None:
            self.scanner.subscribe(self._on_scan)
        self.now: Callable[[], float] = time
        self._lock: Lock | None = None
        self._elevated = False  # the admin passcode has been given
        self._demo_hint = not self.till.saves  # until the demo's admin passcode is changed
        self._idle = QTimer(self)
        self._idle.setSingleShot(True)
        self._idle.setInterval(IDLE_SECONDS * 1000)
        self._idle.timeout.connect(self.idle)
        self._poll = QTimer(self)
        self._poll.setInterval(SCALE_POLL)
        self._poll.timeout.connect(self.refreshScale)
        self._live: tuple[bool, int | None, str] = (False, None, "")  # the scale as the screen shows it
        self._line_shown = ""  # and as Admin > Devices shows it
        self.sale = self._new_sale()
        self._checkout = uuid4().hex
        self._unsaved: int | None = None  # change owed on a paid sale that did not save
        self._kept = True  # and whether at least its payments are saved, for a restart
        self._restored = False  # the sale on screen was being paid when the till last stopped
        self._settling = ""  # the admin finishing it in place of its clerk
        self._screen = "setup" if self.till.needs_setup else "start"
        self._setup_confirmed = False
        self._setup_first = ""
        self._setup_entry = ""
        self._setup_message = ""
        self._rate: str | None = None  # tax rate whose percentage is being typed
        self._rate_added = False  # it was added just now, so Cancel takes it away again
        self._clerk = ""
        self._owner = ""  # the clerk whose basket is on screen, also after a switch of clerks
        self._category = FAVOURITES
        self._tab_page = 0  # which category buttons are shown
        self._known_categories: list[str] = []  # those the Category button in Admin has gone through
        self._query = ""  # what the product tiles are narrowed to
        self._unknown_code = ""  # scanned just now and no product's
        self._page = 0
        self._cart_back = 0  # how many lines before the newest the cart view ends
        self._entry = ""
        self._weigh: str | None = None
        self._line: int | None = None  # cart line whose quantity is being typed
        self._custom = False  # custom amount keypad is open
        self._custom_label = ""
        self._custom_tax = ""  # "", NO_TAX, or a rate key
        self._weigh_mode = "manual"  # "scale" or "manual"
        self._tare_weight = 0
        self._tare_source = TARE_NONE
        self._entering_tare = False
        self._tare_admin_ok = False
        self._weight_admin_ok = False
        self._pricing = False
        self._editing_tare = False
        self._ask: tuple[str, Callable[[], str]] | None = None  # waiting on "Sell anyway"
        self._allowed: set[str] = set()  # items already allowed past their count in this sale
        self._pay = "cash"
        self._staged_card = ""
        self._reversing = False
        self._voided: set[int] = set()  # card payments the clerk says were voided on the terminal
        self._reversal = ""  # one id per reversal, so a retry cannot record it twice
        self._reversal_page = 0
        self._reset_paying()
        self._saved: dict[str, Any] = {}
        self._message = ""
        self._admin = "jam" if "jam" in self.products else next(iter(self.products))
        self._admin_page = 0
        self._picture_for = ""
        self._picture_busy = False
        self._picture_choices: list[tuple[str, bytes]] = []
        self._picture_page = 0
        self._picture_error = ""
        self._desk = self._new_desk()
        self._importer = CatalogImportDesk()
        self._start_paying_out(demo.CASH_STEP)
        self._start_invoicing(demo.CASH_STEP)
        self._new_methods()
        self._new_reports()
        self._bg = _BgBridge(self)
        self._bg.done.connect(self._on_bg_done)
        self._bg_seq = 0
        self._bg_callbacks: dict[int, Callable[[Any, Exception | None], None]] = {}
        self._admin_notice = ""  # non-error status message on Admin Products (e.g. export saved)
        self._discounting = ""  # "", "staff", "code" or "admin"
        self._editing_staff_limit = False
        self._discount_line: int | None = None  # cart line being discounted, or None for whole sale
        self._admin_actor = ""  # the administrator who unlocked the current admin session
        self._approver = ""  # the admin who opened the discount panel or the admin screens
        self._discount_kind = "percent"  # for a line: "percent", "amount" or "override"
        self._by_amount = False  # the admin's whole-sale discount is an amount, not a percentage
        self._new_code: str | None = None  # in Settings: "" while the code is typed, then the code
        self._naming: Naming | None = None
        self._new_name = ""  # a new product waiting for its price
        self._new_barcode = ""  # optional barcode pre-filled for a new product
        self._attaching = ""  # a scanned code waiting for the product it belongs to
        self._attach_picked = False  # and whether that product has been picked
        self._receiving = False
        self._marking = False  # which methods may pay for a product is being chosen
        self._correcting = False
        self._correction_reason = ""
        self._recorded = False  # the sale on screen is saved, so its cash is already in the day's total
        self._drawer_activity = 0  # goes up with every change to the drawer, so a count can go stale
        self._drawer_action: DrawerAction | None = None
        self._day_close = DayCloseService(self.till)
        self._undo: tuple[list[Line], Discount | None] | None = None  # the lines and discount before the last removal
        self._parked_open = False
        self._parked_page = 0
        self._active: int | None = None  # the parked cart that the sale on screen was resumed from
        self._resuming = 0  # the parked cart waiting for the admin passcode
        self._notice: list[str] = []  # what the clerk is told about a resumed basket
        self._notice_page = 0
        self._short: set[str] = set()  # its items that go past their count
        self._confirm_discard: int | None = None
        self._note_for: int | None = None

        self._agent = AgentReview(AgentDesk(self.till, self.till.agent_dir)) if self.till.agent_dir else None
        self._agent_error = ""
        self._agent_reset_needed = self._agent is not None
        self._agent_poll = QTimer(self)
        self._agent_poll.setInterval(AGENT_POLL)
        self._agent_poll.timeout.connect(self.pollAgent)

        # Cached catalog / basket lookups and per-slice view snapshots.
        self._catalog_version = 0
        self._shown_version: tuple[int, int] = (-1, -1)
        self._shown_products: dict[str, Product] | None = None
        self._shown_cache: dict[str, list[Product]] = {}
        self._categories_cache: list[str] | None = None
        self._basket_qty_cache: dict[tuple[str, bool, str], int] | None = None

        self._caches: dict[str, dict[str, Any] | None] = {name: None for name in _ALL_SLICES}
        self._slice_signals: dict[str, SignalInstance] = {
            "setup": self.setupChanged,
            "unfinished": self.unfinishedChanged,
            "sell": self.sellChanged,
            "entry_view": self.weighingChanged,
            "custom": self.customChanged,
            "discount": self.discountChanged,
            "parked": self.parkedChanged,
            "cart": self.cartChanged,
            "pay": self.payChanged,
            "saved": self.savedChanged,
            "admin": self.adminChanged,
            "agent": self.agentChanged,
            "importing": self.importingChanged,
            "refund": self.refundChanged,
            "invoices": self.invoicesChanged,
            "methods": self.methodsChanged,
            "close": self.closeChanged,
            "payouts": self.payoutsChanged,
            "reports": self.reportsChanged,
            "tax": self.taxChanged,
            "settings": self.settingsChanged,
            "devices": self.devicesChanged,
            "lock": self.lockChanged,
            "naming": self.namingChanged,
            "drawer": self.drawerChanged,
        }
        self._emitted_screen = self._screen
        self._emitted_clerk = self._seller
        self._emitted_message = str(self._message)
        self._emitted_message_good = isinstance(self._message, Good)
        self._emitted_admin_notice = self._admin_notice
        self._emitted_ask = ""
        self._emitted_entry = self._entry
        self._emitted_scanner_problem = self._scanner_problem()
        self._emitted_agent_pending = len(self._agent.desk.proposals) if self._agent else 0
        self._emitted_agent_error = self._agent_error
        self._emitted_saves = self.till.saves
        self.changed.connect(self._sync_mode)
        self.pollAgent()
        if self._agent is not None and QCoreApplication.instance() is not None:
            self._agent_poll.start()

    def _sync_mode(self) -> None:
        if self.till.saves != self._emitted_saves:
            self._emitted_saves = self.till.saves
            self.modeChanged.emit()

    @property
    def products(self) -> dict[str, Product]:
        return self.till.products

    @property
    def tax(self) -> TaxSettings:
        return self.till.tax

    def _new_sale(self) -> Sale:
        return Sale(cash_step=demo.CASH_STEP, tax=self.till.tax, methods=self.till.methods)

    def _new_desk(self) -> RefundDesk:
        return RefundDesk(self.till, demo.CASH_STEP)

    def _save(self, write: Callable[[], None]) -> bool:
        """Write a change, telling the clerk if it could not be saved."""
        try:
            write()
        except SaveFailed as error:
            self._emit(f"Not saved: {error}")
            return False
        return True

    def _emit(self, message: str = "", dirty: Iterable[str] = ()) -> None:
        dirty_set = set(dirty)
        if self._picture_for and (not self._elevated or self._screen != "admin" or self._picture_for != self._admin):
            self._picture_for = ""
            self._picture_choices = []
            dirty_set.add("admin")
        if self.sale.clear_excess_staff_discounts(self.till.staff_discount_limit):
            message = f"{message} {STAFF_DISCOUNTS_CLEARED}".strip()
            dirty_set.update(("cart", "discount", "pay"))
        if self._screen != "devices" or not self._elevated:
            self._test_print = None
        self._message = message
        if message:
            self._admin_notice = ""
        if QCoreApplication.instance() is not None:
            if self._elevated or self._discounting == "admin" or (self._custom and self.till.custom_passcode):
                self._idle.start()  # every action puts the lock off again
            else:
                self._idle.stop()
            product = self._weighing_product()
            weighing = product is not None and product.weighed
            if self.scale is None or not (weighing or self._screen == "devices"):
                self._poll.stop()
            elif not self._poll.isActive():
                self._poll.start()

        live = self._sample()
        if live != self._live:
            self._live = live
            dirty_set.add("entry_view")
        line = self._scale_line() if self._screen == "devices" else ""
        if line != self._line_shown:
            self._line_shown = line
            dirty_set.add("entry_view")

        screen_changed = self._screen != self._emitted_screen
        if screen_changed and (self._screen in ("sell", "pay") or self._emitted_screen in ("sell", "pay")):
            dirty_set.add("cart")

        for name in dirty_set:
            self._caches[name] = None

        if screen_changed:
            self._emitted_screen = self._screen
            self.screenChanged.emit()

        if self._seller != self._emitted_clerk:
            self._emitted_clerk = self._seller
            self.clerkChanged.emit()

        message_text = str(self._message)
        if message_text != self._emitted_message:
            self._emitted_message = message_text
            self.messageChanged.emit()

        message_good = isinstance(self._message, Good)
        if message_good != self._emitted_message_good:
            self._emitted_message_good = message_good
            self.messageGoodChanged.emit()

        if self._admin_notice != self._emitted_admin_notice:
            self._emitted_admin_notice = self._admin_notice
            self.adminNoticeChanged.emit()

        current_ask = self.products[self._ask[0]].name if self._ask else ""
        if current_ask != self._emitted_ask:
            self._emitted_ask = current_ask
            self.askChanged.emit()

        if self._entry != self._emitted_entry:
            self._emitted_entry = self._entry
            self.entryChanged.emit()

        current_scanner_problem = self._scanner_problem()
        if current_scanner_problem != self._emitted_scanner_problem:
            self._emitted_scanner_problem = current_scanner_problem
            self.scannerProblemChanged.emit()

        current_agent_pending = len(self._agent.desk.proposals) if self._agent else 0
        if current_agent_pending != self._emitted_agent_pending:
            self._emitted_agent_pending = current_agent_pending
            self.agentPendingChanged.emit()

        if self._agent_error != self._emitted_agent_error:
            self._emitted_agent_error = self._agent_error
            self.agentErrorChanged.emit()

        active = _ACTIVE_SLICES.get(self._screen, frozenset({"lock", "naming", "drawer"}))
        for name in dirty_set:
            if name in active:
                self._slice_signals[name].emit()
        self.changed.emit()

    def _run_off_thread(
        self,
        work: Callable[[], Any],
        on_done: Callable[[Any, Exception | None], None],
    ) -> None:
        """Run file I/O, CSV parsing or validation off the Qt UI thread. Never the database."""
        self._bg_seq += 1
        job_id = self._bg_seq
        self._bg_callbacks[job_id] = on_done

        def runner() -> None:
            try:
                result = work()
                error: Exception | None = None
            except Exception as exc:  # noqa: BLE001
                result = None
                error = exc
            self._bg.done.emit(job_id, result, error)

        threading.Thread(target=runner, daemon=True).start()

    @Slot(int, object, object)
    def _on_bg_done(self, job_id: int, result: Any, error: Any) -> None:
        callback = self._bg_callbacks.pop(job_id, None)
        if callback:
            callback(result, error)

    # ----- first-run setup -----

    def _setup_view(self) -> dict[str, Any]:
        if not self.till.needs_setup:
            return {}
        groups = self.till.recovery_key.split()
        return {
            "recoveryKey": "\n".join("   ".join(groups[at : at + 4]) for at in range(0, len(groups), 4)),
            "confirmed": self._setup_confirmed,
            "confirming": bool(self._setup_first),
            "prompt": "Type the admin passcode again"
            if self._setup_first
            else "Choose an admin passcode (4 to 8 digits)",
            "dots": "\u25cf " * len(self._setup_entry),
            "canSubmit": self._setup_confirmed and len(self._setup_entry) > 0,
            "message": self._setup_message,
        }

    @Slot()
    def setupToggleConfirm(self) -> None:
        if not self.till.needs_setup:
            return
        self._setup_confirmed = not self._setup_confirmed
        self._setup_message = ""
        self._emit(dirty=("setup",))

    @Slot(str)
    def setupKey(self, digit: str) -> None:
        if self.till.needs_setup and digit in "0123456789" and len(digit) == 1 and len(self._setup_entry) < 8:
            self._setup_entry += digit
            self._setup_message = ""
            self._emit(dirty=("setup",))

    @Slot()
    def setupBack(self) -> None:
        if self.till.needs_setup:
            self._setup_entry = self._setup_entry[:-1]
            self._setup_message = ""
            self._emit(dirty=("setup",))

    @Slot()
    def setupOk(self) -> None:
        if not self.till.needs_setup:
            return
        if not self._setup_confirmed:
            self._setup_message = "Confirm that you have recorded the recovery key first."
            self._emit(dirty=("setup",))
            return
        code, self._setup_entry = self._setup_entry, ""
        if not usable(code):
            self._setup_message = "Use 4 to 8 digits."
            self._emit(dirty=("setup",))
            return
        if not self._setup_first:
            self._setup_first = code
            self._setup_message = ""
            self._emit(dirty=("setup",))
            return
        if code != self._setup_first:
            self._setup_first = ""
            self._setup_message = "They did not match. Start again."
            self._emit(dirty=("setup",))
            return
        try:
            self.till.complete_setup(code)
        except (SaveFailed, ValueError) as error:
            self._setup_first = ""
            self._setup_message = f"Not saved: {error}"
            self._emit(dirty=("setup",))
            return
        self._setup_confirmed = False
        self._setup_first = ""
        self._setup_message = ""
        self._screen = "start"
        self._emit(dirty=("setup", "unfinished", "settings"))

    # ----- passcodes -----

    def _lock_view(self) -> dict[str, Any]:
        lock = self._lock
        if lock is None:
            return {}
        if lock.kind == "set":
            title = f"Choose a passcode for {lock.name}" if not lock.first else "Type it again"
            hint = "4 to 8 digits."
        else:
            title = f"{lock.name}'s passcode" if lock.kind == "clerk" else "Admin passcode"
            demo_hint = lock.kind == "admin" and self._demo_hint
            hint = f"Demo passcode: {demo.ADMIN_PASSCODE}" if demo_hint else ""
        # Only the number of digits typed ever reaches the screen.
        dots = "\u25cf " * len(lock.entry)
        return {"title": title, "hint": hint, "dots": dots, "message": lock.message, "cancel": lock.cancel or "Cancel"}

    @Slot(str)
    def lockKey(self, digit: str) -> None:
        if self._lock and digit in "0123456789" and len(digit) == 1 and len(self._lock.entry) < 8:
            self._lock.entry += digit
            self._lock.message = ""
            self._emit(dirty=("lock",))

    @Slot()
    def lockBack(self) -> None:
        if self._lock:
            self._lock.entry = self._lock.entry[:-1]
            self._emit(dirty=("lock",))

    @Slot()
    def lockCancel(self) -> None:
        if self._lock is None:
            return
        lock, self._lock = self._lock, None
        self._new_code = None
        if lock.instead:
            lock.instead()
            return
        if self._screen in ADMIN_SCREENS and not self._elevated:
            # the screen had locked itself
            self._screen = "pay" if self.sale.frozen else "sell" if self._clerk else "start"
        self._emit(dirty=("lock", "settings", "pay", "cart", "unfinished"))

    @Slot()
    def lockOk(self) -> None:
        lock = self._lock
        if lock is None or not lock.entry:
            return
        code, lock.entry = lock.entry, ""
        if lock.kind == "set":
            self._set_passcode(lock, code)
        else:
            self._try_passcode(lock, code)

    def _set_passcode(self, lock: Lock, code: str) -> None:
        if not usable(code):
            lock.message = "Use 4 to 8 digits."
        elif not lock.first:
            lock.first = code
        elif code != lock.first:
            lock.first, lock.message = "", "They did not match. Start again."
        else:
            person = replace(self.till.people[lock.name], passcode=hash_passcode(code), failures=0, locked_until=0.0)
            if not self._save(lambda: self.till.keep([person])):
                lock.first, lock.message = "", "Not saved. Try again."
            else:
                self._lock = None
                if person.admin:
                    self._demo_hint = False
                # The till checks these itself.
                if lock.record or lock.then in ("reverse", "drawer", "drawer_passcode", "resume"):
                    self._try_passcode(lock, code)
                else:
                    self._unlocked(lock, lock.name)
                return
        self._emit(dirty=("lock",))

    def _try_passcode(self, lock: Lock, code: str) -> None:
        if lock.then == "reverse":
            taken = list(self.sale.payments)
            try:
                result, unsaved = self.till.reverse_payments(
                    self._reversal, self._checkout, self._seller, self.sale, frozenset(self._voided), code, self.now()
                )
            except (SaveFailed, ValueError) as error:  # the payments stay on the sale
                self._lock = None
                self._emit(f"Not reversed: {error}", dirty=("lock",))
                return
            if result.person:
                self._lock = None
                self._reversed(taken, unsaved)
                return
        elif lock.then == "resume":
            try:
                result, unsaved = self._resume(self._resuming, code)
            except (SaveFailed, ValueError) as error:
                self._lock = None
                self._emit(f"Not resumed: {error}", dirty=("lock",))
                return
            if result.person:
                self._lock = None
                self._emit(unsaved, dirty=("lock", "sell", "cart", "parked", "entry_view", "discount", "custom"))
                return
        elif lock.then in ("drawer", "drawer_passcode"):
            try:
                if lock.then == "drawer":
                    result, unsaved = self._record_drawer(code)
                else:
                    result, unsaved = self.till.set_drawer_passcode(not self.till.drawer_passcode, code, self.now())
            except (SaveFailed, ValueError) as error:
                self._lock = None
                if self._drawer_action:
                    self._drawer_action.message = f"Not recorded: {error}"
                self._emit(f"Not saved: {error}", dirty=("lock", "drawer", "settings"))
                return
            if result.person:
                self._lock = None
                self._emit(unsaved, dirty=("lock", "drawer", "close", "settings"))
                return
        elif lock.record:
            try:
                result, unsaved = lock.record(code)
            except (SaveFailed, ValueError) as error:
                self._lock = None
                self._emit(f"Not saved: {error}", dirty=("lock", "payouts", "invoices", "close"))
                return
            if result.person:
                self._lock = None
                self._emit(unsaved, dirty=("lock", "payouts", "invoices", "close", "admin", "sell"))
                return
        else:
            people = self.till.admins() if lock.kind == "admin" else [self.till.people[lock.name]]
            result, unsaved = self.till.try_passcode(people, code, self.now())
        if result.person:
            self._lock = None
            self._unlocked(lock, result.person.name, unsaved)
            return
        if result.wait:
            lock.message = f"Too many wrong tries. Wait {result.wait} seconds."
        else:
            lock.message = "Wrong passcode."
        lock.message = f"{lock.message} {unsaved}".strip()
        self._emit(dirty=("lock",))

    def _unlocked(self, lock: Lock, by: str, message: str = "") -> None:
        """Do what the passcode was asked for."""
        if lock.then in ADMIN_SCREENS and not self._elevated:
            self._admin_actor = by
        if lock.act:
            self._message = ""
            lock.act(by)
            self._emit(
                f"{self._message} {message}" if self._message and message else self._message or message,
                dirty=(
                    "lock",
                    "sell",
                    "cart",
                    "entry_view",
                    "discount",
                    "pay",
                    "unfinished",
                    "parked",
                    "admin",
                    "agent",
                    "naming",
                ),
            )
        else:
            self._approver = by
            self._open(lock.then, message)

    def _open(self, screen: str, message: str = "") -> None:
        """Go where the passcode was asked for. An empty screen stays where it is."""
        if screen in ADMIN_SCREENS:
            self._elevated = True
        dirty = {"lock", "settings"}
        if screen == "discount":  # the admin allows a discount without opening the admin screens
            self._entry = self._entry if self._discounting == "staff" else ""
            self._discounting, self._by_amount, self._discount_kind = "admin", False, "percent"
            dirty.add("discount")
        elif screen == "custom":  # the admin allows one custom amount without opening the admin screens
            self._start_custom()
            dirty.update({"custom", "entry_view", "discount", "cart"})
        elif screen == "type_tare":
            self._tare_admin_ok = True
            self._entering_tare, self._entry = True, ""
            dirty.add("entry_view")
        elif screen == "type_weight":
            self._weight_admin_ok = True
            self._weigh_by("manual")
            dirty.add("entry_view")
        elif screen:
            self._screen = screen
            dirty.update(_ACTIVE_SLICES.get(screen, frozenset()))
        self._emit(message, dirty=dirty)

    @Slot()
    def idle(self) -> None:
        """Lock an admin screen or panel nobody has touched for a while."""
        if self._discounting == "admin":
            self._discounting, self._discount_line, self._entry = "", None, ""
            self._emit(dirty=("discount",))
        if self._custom and self.till.custom_passcode:
            self._custom, self._entry, self._custom_label, self._custom_tax = False, "", "", ""
            if self._naming and self._naming.purpose == "custom":
                self._naming = None
            self._emit(dirty=("custom", "cart", "naming"))
        if not self._elevated:
            return
        self._elevated = False
        self._admin_actor = ""
        self._editing_staff_limit = False
        self._pricing, self._editing_tare, self._entry, self._rate, self._new_code = False, False, "", None, None
        self._naming, self._new_name, self._new_barcode = None, "", ""
        self._attaching, self._attach_picked = "", False
        self._receiving, self._correcting, self._correction_reason = False, False, ""
        self._drawer_action, self._marking = None, False
        self._lock = Lock("admin", then=self._screen)
        self._emit(dirty=("lock", "naming", "drawer", "admin", "agent", "tax", "settings"))

    @Slot(str)
    def choosePasscode(self, name: str) -> None:
        if self._elevated and name in self.till.people:
            self._lock = Lock("set", name)
            self._emit(dirty=("lock",))

    @Slot(str)
    def removePasscode(self, name: str) -> None:
        person = self.till.people.get(name)
        if not self._elevated or person is None or person.admin:
            return  # the admin always has one
        cleared = replace(person, passcode="", failures=0, locked_until=0.0)
        if self._save(lambda: self.till.keep([cleared])):
            self._emit(dirty=("settings",))

    # ----- what the screens read -----

    def _naming_view(self) -> dict[str, Any]:
        naming = self._naming
        if naming is None:
            return {}
        if naming.title:
            title = naming.title
        elif naming.purpose == "custom":
            title = "Label for custom amount"
        elif naming.purpose == "drawer_reason":
            title = "Reason for drawer action"
        elif naming.purpose == "note":
            title = f"Note for Hold #{self._note_for}"
        elif naming.purpose == "search":
            title = "Find a product by name or code"
        elif naming.purpose == "barcode":
            title = f"Barcode for {self.products[self._admin].name}"
        elif naming.purpose == "correction_reason":
            title = "Reason for stock correction"
        elif naming.purpose == "new":
            title = "Name of the new product"
        else:
            title = "New name"
        return {
            "title": title,
            "text": naming.text,
            # A capital starts each name; Shift gives one anywhere else.
            "upper": naming.shift or (not naming.text and naming.purpose not in ("search", "barcode", "unit")),
            "shift": naming.shift,
            "hint": "Scan it, or type it here."
            if naming.purpose == "barcode" and self.scanner is not None
            else naming.hint,
            "message": naming.message,
            "admin": naming.purpose not in ("custom", "note", "search", "invoice")
            and (naming.purpose != "drawer_reason" or self._elevated),
        }

    def _drawer_view(self) -> dict[str, Any]:
        action = self._drawer_action
        if action is None:
            return {}
        needs_amount = action.kind != "no_sale"
        cents = self._typed_cents() or 0
        hint = ""
        if needs_amount and cents <= 0:
            hint = "Type an amount above zero."
        elif needs_amount and cents > MAX_DRAWER_CASH:
            hint = f"The most for one is {money(MAX_DRAWER_CASH)}."
        elif not action.reason:
            hint = "Pick or type a reason."
        verb = {"no_sale": "Record no-sale", "cash_drop": "Record drop", "float_top_up": "Record top-up"}[action.kind]
        return {
            "kind": action.kind,
            "title": DRAWER_TITLES[action.kind],
            "needsAmount": needs_amount,
            "reason": action.reason,
            "reasons": DRAWER_REASONS[action.kind],
            "canConfirm": not hint,
            "confirmText": f"{verb} {money(cents)}" if needs_amount and cents and not hint else verb,
            "hint": hint,
            "message": action.message,
            "asking": action.asking,
            "done": action.done,
            "admin": self._elevated,
        }

    def _custom_view(self) -> dict[str, Any]:
        if not self._custom:
            return {}
        typed = self._typed_cents()
        amount = typed if typed is not None else 0
        over = amount > MAX_CUSTOM
        if over:
            amount = 0
        rate = self.tax.rate_for(self._custom_tax) if self.tax.enabled else None
        points = rate.points if rate else 0
        tax_cents = tax_on(amount, points, self.tax.included) if points else 0
        gross = amount if self.tax.included else amount + tax_cents
        tax_text = f"Tax: {rate.name} {_percent(rate.points)}" if rate else "Tax: none"
        tax_note = (
            ""
            if not self.tax.enabled
            else ("Tax included in amount" if self.tax.included else "Tax added to amount")
            if rate
            else "No tax on this line"
        )
        return {
            "open": True,
            "label": self._custom_label or CUSTOM_LABEL,
            "hasLabel": bool(self._custom_label),
            "amount": money(amount),
            "total": money(gross),
            "showTotal": bool(rate) and not self.tax.included and amount > 0,
            "taxEnabled": self.tax.enabled,
            "taxOn": rate is not None,
            "taxText": tax_text,
            "taxNote": tax_note,
            "action": f"Add {money(amount)}" if amount > 0 else "Add",
            "valid": amount > 0,
            "problem": f"The most for one custom amount is {money(MAX_CUSTOM)}." if over else "",
        }

    def _discount_text(self) -> str:
        sale = self.sale
        if not sale.discount or not sale.discount_total:
            return ""
        return f"{money(sale.discount_total)} off"

    def _typed_discount(self) -> Discount | None:
        """The discount as typed so far, if it is one."""
        typed = self._typed_cents()  # two decimals of a percent are hundredths of it
        if not typed:
            return None
        try:
            if self._by_amount:
                return Discount(self._approver, amount=typed)
            return Discount(self._approver, points=typed)
        except ValueError:
            return None

    def _line_discount_text(self, line: Line) -> str:
        if line.discount_kind == "percent":
            return f"{_percent(line.discount_value)} off"
        if line.discount_kind == "amount":
            return f"{money(line.discount_cents)} off"
        if line.discount_kind == "override":
            suffix = f" / {line.product.unit}" if line.product.weighed else ""
            return f"Set {money(line.discount_value)}{suffix}"
        return ""

    def _typed_line_discount(self) -> tuple[str, int] | None:
        """The admin's per-line discount or price override as typed so far, if valid."""
        typed = self._typed_cents()
        if typed is None:
            return None
        if self._discount_kind == "percent":
            return ("percent", typed) if 0 < typed <= 10000 else None
        if self._discount_kind == "amount":
            return ("amount", typed) if typed > 0 else None
        if self._discount_kind == "override":
            custom = self._discount_line is not None and self.sale.lines[self._discount_line].custom
            return ("override", typed) if not custom or typed <= MAX_CUSTOM else None
        return None

    def _discount_label(self) -> str | None:
        if self._discount_line is not None:
            if 0 <= self._discount_line < len(self.sale.lines):
                line = self.sale.lines[self._discount_line]
                return line.discount_label if line.discount_kind else None
            return None
        return self.sale.discount.label if self.sale.discount else None

    def _staff_discount(self) -> tuple[Sale | None, str]:
        if self._discount_line is not None and not 0 <= self._discount_line < len(self.sale.lines):
            return None, "That line is no longer in the basket."
        label = self._discount_label()
        if label is not None and admin_discount_label(label):
            return None, "Ask the admin to change this discount."
        limit = self.till.staff_discount_limit
        typed = self._typed_cents()
        if typed is None or not 0 < typed <= limit:
            return None, f"Staff limit: {_percent(limit)} per item."
        candidate = replace(self.sale, lines=list(self.sale.lines))
        staff = STAFF + self._clerk
        if self._discount_line is None:
            candidate.set_discount(Discount(staff, points=typed))
        else:
            candidate.set_line_discount(self._discount_line, "percent", typed, staff)
        if not candidate.staff_discounts_fit(limit):
            return None, "Combined discounts exceed the staff limit on an item."
        return candidate, ""

    def _admin_discount(self) -> tuple[Sale | None, bool]:
        if self.sale.frozen:
            return None, False
        candidate = replace(self.sale, lines=list(self.sale.lines))
        index = self._discount_line
        if index is None:
            discount = self._typed_discount()
            if discount is None:
                return None, False
            candidate.set_discount(discount)
        else:
            if not 0 <= index < len(candidate.lines) or (typed := self._typed_line_discount()) is None:
                return None, False
            kind, value = typed
            candidate.set_line_discount(index, kind, value, self._approver)
        return candidate, candidate.clear_excess_staff_discounts(self.till.staff_discount_limit)

    def _discount_view(self) -> dict[str, Any]:
        if not self._discounting:
            return {}
        sale = self.sale
        if self._discounting == "staff":
            with_staff, hint = self._staff_discount() if not sale.frozen else (None, "")
            label = self._discount_label()
            index = self._discount_line
            line = sale.lines[index] if index is not None and 0 <= index < len(sale.lines) else None
            return {
                "mode": "staff",
                "title": f"Discount {line.product.name}" if line else "Discount on this sale",
                "hint": hint or f"Staff limit: {_percent(self.till.staff_discount_limit)} per item.",
                "line": line is not None,
                "current": self._line_discount_text(line) if line else self._discount_text(),
                "removable": label is not None and not admin_discount_label(label),
                "preview": f"{money(sale.total)} becomes {money(with_staff.total)}" if with_staff else "",
            }
        changed, cleared = self._admin_discount() if self._discounting == "admin" else (None, False)
        if self._discount_line is not None and 0 <= self._discount_line < len(sale.lines):
            line = sale.lines[self._discount_line]
            view = {
                "mode": self._discounting,
                "line": True,
                "title": f"Discount {line.product.name}"
                if self._discounting == "admin"
                else f"Discount code \u00b7 {line.product.name}",
                "current": self._line_discount_text(line),
                "hint": f"Demo code: {demo.DISCOUNT_CODE}"
                if not self.till.saves and self._discounting == "code"
                else "",
                "kind": self._discount_kind,
                "byAmount": self._discount_kind != "percent",
                "unit": f" / {line.product.unit}" if line.product.weighed else " each",
                "preview": "",
            }
            if changed is not None:
                candidate = changed.lines[self._discount_line]
                preview = f"{money(line.subtotal)} becomes {money(candidate.subtotal)}"
                if sale.discount or cleared:
                    preview += f"\nSale total {money(sale.total)} becomes {money(changed.total)}"
                    if changed.tax_total:
                        preview += f", {money(changed.tax_total)} tax " + (
                            "included" if all(x.tax_included for x in changed.lines if x.tax_points) else "in total"
                        )
                elif candidate.tax_points:
                    if candidate.tax_included:
                        preview += f"\n{money(candidate.tax)} tax included"
                    else:
                        preview += f"\n+ {money(candidate.tax)} tax ({money(candidate.gross)})"
                view["preview"] = preview
            return view
        view = {
            "mode": self._discounting,
            "line": False,
            "title": "Discount on this sale" if self._discounting == "admin" else "Discount code",
            "current": self._discount_text(),
            "hint": f"Demo code: {demo.DISCOUNT_CODE}" if not self.till.saves and self._discounting == "code" else "",
            "kind": "amount" if self._by_amount else "percent",
            "byAmount": self._by_amount,
            "unit": "",
            "preview": "",
        }
        if changed is not None:
            view["preview"] = f"{money(sale.total)} becomes {money(changed.total)}"
        return view

    def _cached(self, name: str, build: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        cached = self._caches[name]
        if cached is None:
            cached = build()
            self._caches[name] = cached
        return cached

    # ----- constant metadata properties -----

    @Property(str, constant=True)
    def shop(self) -> str:
        return demo.SHOP

    @Property(bool, notify=modeChanged)
    def saves(self) -> bool:
        return self.till.saves

    @Property(str, notify=modeChanged)
    def banner(self) -> str:
        return "TRIAL: saved on this computer" if self.till.saves else "DEMO: nothing is saved"

    @Property("QVariantList", constant=True)  # type: ignore[arg-type]  # PySide6 stubs omit str type names
    def clerks(self) -> list[str]:
        return self.till.clerks()

    @Property(bool, constant=True)
    def hasHardware(self) -> bool:
        return self.hardware is not None

    @Property(bool, constant=True)
    def hasAgent(self) -> bool:
        return self._agent is not None

    # ----- scalar properties -----

    @Property(str, notify=screenChanged)
    def screen(self) -> str:
        return self._screen

    @Property(str, notify=clerkChanged)
    def clerk(self) -> str:
        return self._seller

    @Property(str, notify=messageChanged)
    def message(self) -> str:
        return str(self._message)

    @Property(bool, notify=messageGoodChanged)
    def messageGood(self) -> bool:
        return isinstance(self._message, Good)

    @Property(str, notify=adminNoticeChanged)
    def adminNotice(self) -> str:
        return self._admin_notice

    @Property(str, notify=askChanged)
    def ask(self) -> str:
        return self.products[self._ask[0]].name if self._ask else ""

    @Property(str, notify=entryChanged)
    def entry(self) -> str:
        return self._entry

    @Property(str, notify=scannerProblemChanged)
    def scannerProblem(self) -> str:
        return self._scanner_problem()

    @Property(int, notify=agentPendingChanged)
    def agentPending(self) -> int:
        return len(self._agent.desk.proposals) if self._agent else 0

    @Property(str, notify=agentErrorChanged)
    def agentError(self) -> str:
        return self._agent_error

    # ----- scoped cached snapshot properties -----

    @Property("QVariantMap", notify=setupChanged)  # type: ignore[arg-type]  # PySide6 stubs omit str type names
    def setupView(self) -> dict[str, Any]:
        return self._cached("setup", self._setup_view)

    @Property("QVariantMap", notify=lockChanged)  # type: ignore[arg-type]  # PySide6 stubs omit str type names
    def lockView(self) -> dict[str, Any]:
        return self._cached("lock", self._lock_view)

    @Property("QVariantMap", notify=namingChanged)  # type: ignore[arg-type]  # PySide6 stubs omit str type names
    def namingView(self) -> dict[str, Any]:
        return self._cached("naming", self._naming_view)

    @Property("QVariantMap", notify=drawerChanged)  # type: ignore[arg-type]  # PySide6 stubs omit str type names
    def drawerView(self) -> dict[str, Any]:
        return self._cached("drawer", self._drawer_view)

    @Property("QVariantMap", notify=unfinishedChanged)  # type: ignore[arg-type]  # PySide6 stubs omit str type names
    def unfinishedView(self) -> dict[str, Any]:
        return self._cached("unfinished", self._unfinished_view)

    @Property("QVariantMap", notify=sellChanged)  # type: ignore[arg-type]  # PySide6 stubs omit str type names
    def sellView(self) -> dict[str, Any]:
        return self._cached("sell", self._sell_view)

    @Property("QVariantMap", notify=weighingChanged)  # type: ignore[arg-type]  # PySide6 stubs omit str type names
    def weighing(self) -> dict[str, Any]:
        """The weighing panel, which also follows the scale between other changes."""
        return self._cached("entry_view", self._entry_view)

    @Property("QVariantMap", notify=weighingChanged)  # type: ignore[arg-type]  # PySide6 stubs omit str type names
    def entryView(self) -> dict[str, Any]:
        return self._cached("entry_view", self._entry_view)

    @Property("QVariantMap", notify=customChanged)  # type: ignore[arg-type]  # PySide6 stubs omit str type names
    def customView(self) -> dict[str, Any]:
        return self._cached("custom", self._custom_view)

    @Property("QVariantMap", notify=discountChanged)  # type: ignore[arg-type]  # PySide6 stubs omit str type names
    def discountView(self) -> dict[str, Any]:
        return self._cached("discount", self._discount_view)

    @Property("QVariantMap", notify=parkedChanged)  # type: ignore[arg-type]  # PySide6 stubs omit str type names
    def parkedView(self) -> dict[str, Any]:
        return self._cached("parked", self._parked_slice)

    @Property("QVariantMap", notify=cartChanged)  # type: ignore[arg-type]  # PySide6 stubs omit str type names
    def cartView(self) -> dict[str, Any]:
        return self._cached("cart", self._cart_view)

    @Property("QVariantMap", notify=payChanged)  # type: ignore[arg-type]  # PySide6 stubs omit str type names
    def payView(self) -> dict[str, Any]:
        return self._cached("pay", self._pay_view)

    @Property("QVariantMap", notify=savedChanged)  # type: ignore[arg-type]  # PySide6 stubs omit str type names
    def savedView(self) -> dict[str, Any]:
        return self._cached("saved", self._saved_view)

    @Property("QVariantMap", notify=adminChanged)  # type: ignore[arg-type]  # PySide6 stubs omit str type names
    def adminView(self) -> dict[str, Any]:
        return self._cached("admin", self._admin_view)

    @Property("QVariantMap", notify=agentChanged)  # type: ignore[arg-type]  # PySide6 stubs omit str type names
    def agentView(self) -> dict[str, Any]:
        return self._cached("agent", self._agent_view)

    @Property("QVariantMap", notify=importingChanged)  # type: ignore[arg-type]  # PySide6 stubs omit str type names
    def importingView(self) -> dict[str, Any]:
        return self._cached("importing", self._importing_view)

    @Property("QVariantMap", notify=refundChanged)  # type: ignore[arg-type]  # PySide6 stubs omit str type names
    def refundView(self) -> dict[str, Any]:
        return self._cached("refund", self._refund_view)

    @Property("QVariantMap", notify=closeChanged)  # type: ignore[arg-type]  # PySide6 stubs omit str type names
    def closeView(self) -> dict[str, Any]:
        return self._cached("close", self._close_view)

    @Property("QVariantMap", notify=payoutsChanged)  # type: ignore[arg-type]  # PySide6 stubs omit str type names
    def payoutsView(self) -> dict[str, Any]:
        return self._cached("payouts", self._payouts_view_slice)

    @Property("QVariantMap", notify=reportsChanged)  # type: ignore[arg-type]  # PySide6 stubs omit str type names
    def reportsView(self) -> dict[str, Any]:
        return self._cached("reports", self._reports_view_slice)

    @Property("QVariantMap", notify=invoicesChanged)  # type: ignore[arg-type]  # PySide6 stubs omit str type names
    def invoicesView(self) -> dict[str, Any]:
        return self._cached("invoices", self._invoices_view_slice)

    @Property("QVariantMap", notify=methodsChanged)  # type: ignore[arg-type]  # PySide6 stubs omit str type names
    def methodsView(self) -> dict[str, Any]:
        return self._cached("methods", self._methods_view_slice)

    @Property("QVariantMap", notify=taxChanged)  # type: ignore[arg-type]  # PySide6 stubs omit str type names
    def taxView(self) -> dict[str, Any]:
        return self._cached("tax", self._tax_view)

    @Property("QVariantMap", notify=settingsChanged)  # type: ignore[arg-type]  # PySide6 stubs omit str type names
    def settingsView(self) -> dict[str, Any]:
        return self._cached("settings", self._settings_view)

    @Property("QVariantMap", notify=devicesChanged)  # type: ignore[arg-type]  # PySide6 stubs omit str type names
    def devicesView(self) -> dict[str, Any]:
        return self._cached("devices", self._devices_view)

    def _new_code_view(self) -> dict[str, Any]:
        if self._new_code is None:
            return {}
        if not self._new_code:
            return {"code": "", "title": "New code, 3 to 8 digits"}
        return {"code": self._new_code, "title": f"Code {self._new_code} takes off", "byAmount": self._by_amount}

    # ----- plain Python aggregate snapshot (for unit tests) -----

    @property
    def view(self) -> dict[str, Any]:
        sell = self._sell_view()
        cart = self._cart_view()
        parked = self._parked_slice()
        settings = self._settings_view()
        return {
            "screen": self._screen,
            "setup": self._setup_view(),
            "shop": demo.SHOP,
            "saves": self.till.saves,
            "banner": "TRIAL: saved on this computer" if self.till.saves else "DEMO: nothing is saved",
            "clerk": self._seller,
            "unfinished": self._unfinished_view(),
            "clerks": self.till.clerks(),
            "lock": self._lock_view(),
            "naming": self._naming_view(),
            "drawer": self._drawer_view(),
            "drawerPasscode": settings["drawerPasscode"],
            "people": settings["people"],
            "message": str(self._message),
            "messageGood": isinstance(self._message, Good),
            "adminNotice": self._admin_notice,
            "categories": sell["categories"],
            "moreCategories": sell["moreCategories"],
            "category": sell["category"],
            "search": sell["search"],
            "unknownCode": sell["unknownCode"],
            "page": sell["page"],
            "pages": sell["pages"],
            "tiles": sell["tiles"],
            "cart": cart["cart"],
            "cartBefore": cart["cartBefore"],
            "cartAfter": cart["cartAfter"],
            "canUndo": cart["canUndo"],
            "count": cart["count"],
            "lines": cart["lines"],
            "entering": cart["entering"],
            "custom": self._custom_view(),
            "customPasscode": settings["customPasscode"],
            "staffLimit": settings["staffLimit"],
            "editingStaffLimit": settings["editingStaffLimit"],
            "canHold": cart["canHold"],
            "parkedOpen": parked["open"],
            "parkedCount": parked["count"],
            "parked": parked["items"],
            "notice": parked["notice"],
            "parkedPage": parked["page"],
            "parkedPages": parked["pages"],
            "total": cart["total"],
            "taxText": cart["taxText"],
            "taxSettings": self._tax_view(),
            "weighSettings": settings["weighSettings"],
            "frozen": cart["frozen"],
            "discount": self._discount_view(),
            "discountText": cart["discountText"],
            "codes": settings["codes"],
            "newCode": settings["newCode"],
            "entry": self._entry,
            "weigh": self._entry_view(),
            "ask": self.products[self._ask[0]].name if self._ask else "",
            "pay": self._pay_view(),
            "saved": self._saved_view(),
            "scannerProblem": self._scanner_problem(),
            "admin": self._admin_view(),
            "hasAgent": self._agent is not None,
            "agentPending": len(self._agent.desk.proposals) if self._agent else 0,
            "agentError": self._agent_error,
            "agent": self._agent_view(),
            "importing": self._importing_view(),
            "refund": self._refund_view(),
            "close": self._close_view() if self._screen == "close" else {},
            "payouts": self._payouts_view_slice(),
            "reports": self._reports_view_slice(),
            "invoices": self._invoices_view_slice(),
            "methods": self._methods_view_slice(),
            "hasHardware": self.hardware is not None,
            "devices": self._devices_view(),
        }

    def _basket_quantities(self) -> dict[tuple[str, bool, str], int]:
        if self._basket_qty_cache is None:
            counts: dict[tuple[str, bool, str], int] = {}
            for line in self.sale.lines:
                if not line.custom and line.product.key:
                    bucket = (line.product.key, line.product.weighed, line.product.unit if line.product.weighed else "")
                    counts[bucket] = counts.get(bucket, 0) + line.quantity
            self._basket_qty_cache = counts
        return self._basket_qty_cache

    def _in_basket(self, product: Product, basket: dict[tuple[str, bool, str], int] | None = None) -> int:
        counts = self._basket_quantities() if basket is None else basket
        return counts.get((product.key, product.weighed, product.unit if product.weighed else ""), 0)

    def _sell_view(self) -> dict[str, Any]:
        shown = self._shown()
        pages = max((len(shown) - 1) // PAGE + 1, 1)
        page = min(self._page, pages - 1)  # products can be hidden or moved away
        basket = self._basket_quantities()
        tab_pages = self._tab_pages()
        return {
            "categories": self._tabs_shown(),
            "moreCategories": f"More ({self._tab_page_now() + 1}/{tab_pages})" if tab_pages > 1 else "",
            "category": self._tab,
            "search": self._query,
            "unknownCode": self._unknown_code,
            "page": page,
            "pages": pages,
            "tiles": [self._tile(p, basket) for p in shown[page * PAGE : (page + 1) * PAGE]],
        }

    def _parked_slice(self) -> dict[str, Any]:
        pages = self._parked_pages()
        return {
            "open": self._parked_open,
            "count": len(self.till.parked),
            "items": self._parked_view() if self._parked_open else [],
            "page": min(self._parked_page, pages - 1),
            "pages": pages,
            "notice": self._notice_view(),
        }

    def _cart_view(self) -> dict[str, Any]:
        sale = self.sale
        count = len(sale.lines)
        end = max(count - self._cart_back, min(ROWS, count))
        first = max(end - ROWS, 0)
        can_edit = self._can_edit()
        return {
            "cart": [self._row(i) for i in range(first, end)],
            "cartBefore": first > 0,
            "cartAfter": end < count,
            "canUndo": self._undo is not None and can_edit,
            "count": count,
            "lines": f"Lines {first + 1}-{end} of {count}" if count > ROWS else "",
            "entering": bool(self._weigh) or self._line is not None or self._custom,
            "canHold": self._can_hold(),
            "total": money(sale.total),
            "taxText": self._tax_text(),
            "frozen": not can_edit,
            "discountText": self._discount_text(),
        }

    def _saved_view(self) -> dict[str, Any]:
        return self._saved

    def _agent_view(self) -> dict[str, Any]:
        return self._agent.view() if self._screen == "agent" and self._elevated and self._agent else {}

    def _importing_view(self) -> dict[str, Any]:
        return self._importer.view() if self._screen == "import" else {}

    def _refund_view(self) -> dict[str, Any]:
        return self._desk.view() if self._screen == "refund" else {}

    def _payouts_view_slice(self) -> dict[str, Any]:
        return self._payouts_view() if self._screen == "payouts" else {}

    def _reports_view_slice(self) -> dict[str, Any]:
        return self._reports_view() if self._screen == "reports" else {}

    def _invoices_view_slice(self) -> dict[str, Any]:
        return self._invoices_view() if self._screen == "invoices" else {}

    def _methods_view_slice(self) -> dict[str, Any]:
        return self._methods_view() if self._screen == "methods" else {}

    def _devices_view(self) -> dict[str, Any]:
        return devices_view(self.till.devices, self.till.weigh.unit) if self._screen == "devices" else {}

    def _settings_view(self) -> dict[str, Any]:
        return {
            "people": [{"name": p.name, "set": bool(p.passcode), "admin": p.admin} for p in self.till.people.values()],
            "codes": [
                {"code": code, "off": money(d.amount) if d.amount else _percent(d.points)}
                for code, d in self.till.codes.items()
            ],
            "newCode": self._new_code_view(),
            "drawerPasscode": self.till.drawer_passcode,
            "customPasscode": self.till.custom_passcode,
            "staffLimit": _percent(self.till.staff_discount_limit),
            "editingStaffLimit": self._editing_staff_limit,
            "weighSettings": {
                "manualWeightAdmin": self.till.weigh.manual_weight_admin,
                "manualTareAdmin": self.till.weigh.manual_tare_admin,
            },
        }

    def _unfinished_view(self) -> dict[str, Any]:
        """The checkout that was being paid when the till stopped, for the start screen."""
        pending = self.till.pending
        if pending is None:
            return {}
        sale = pending.sale
        parts = [f"{money(sale.paid)} taken of {money(sale.expected or 0)}"]
        if sale.pending:
            parts.append(f"{money(sale.pending.applied)} {sale.pending.method} not settled")
        who = (
            f"tap {pending.clerk}, or have the admin do it" if pending.clerk in self.till.clerks() else "ask the admin"
        )
        return {
            "clerk": pending.clerk,
            "text": ", ".join(parts),
            "todo": f"Settle it before selling again: {who}.",
        }

    def _ensure_catalog_cache(self) -> None:
        version = (self._catalog_version, self.till.catalog_version)
        if self._shown_version != version or self._shown_products is not self.products:
            self._shown_cache.clear()
            self._categories_cache = None
            self._shown_version = version
            self._shown_products = self.products

    def _categories(self) -> list[str]:
        """The categories of the products on sale, each a tab on the sale screen beside Favourites."""
        self._ensure_catalog_cache()
        if self._categories_cache is None:
            found = dict.fromkeys(p.category for p in self.products.values() if not p.hidden)
            self._categories_cache = [category for category in found if category and category != FAVOURITES]
        return self._categories_cache

    def _tab_pages(self) -> int:
        count = len(self._categories())
        return 1 if count < TABS else (count - 1) // (TABS - 2) + 1

    def _tab_page_now(self) -> int:
        return min(self._tab_page, self._tab_pages() - 1)  # a category goes with its last product

    def _tabs_shown(self) -> list[str]:
        """Favourites and the categories beside it: all of them, or one page when More is needed."""
        categories = self._categories()
        if self._tab_pages() > 1:
            first = self._tab_page_now() * (TABS - 2)
            categories = categories[first : first + TABS - 2]
        return [FAVOURITES, *categories]

    @property
    def _tab(self) -> str:
        """The chosen tab, or Favourites once the category has no products on sale."""
        return self._category if self._category in self._categories() else FAVOURITES

    def _shown(self) -> list[Product]:
        """The products on the chosen tab or search query of the sale screen."""
        self._ensure_catalog_cache()
        tab = self._tab
        if self._query:
            return filter_products(self.products.values(), self._query, "" if tab == FAVOURITES else tab)
        cached = self._shown_cache.get(tab)
        if cached is None:
            cached = filter_products(self.products.values(), "", "" if tab == FAVOURITES else tab)
            self._shown_cache[tab] = cached
        return cached

    def _pages(self) -> int:
        return max((len(self._shown()) - 1) // PAGE + 1, 1)

    def _left(self, product: Product, basket: dict[tuple[str, bool, str], int] | None = None) -> str:
        if product.stock is None:
            return ""
        in_basket = self._in_basket(product, basket)
        return quantity_text(max(product.stock - in_basket, 0)) + " left"

    def _tile(self, p: Product, basket: dict[tuple[str, bool, str], int] | None = None) -> dict[str, Any]:
        price = money(p.price) + (f" / {p.unit}" if p.weighed else "")
        return {
            "key": p.key,
            "picture": picture_source(p.picture),
            "name": p.name,
            "price": price,
            "left": self._left(p, basket),
        }

    def _product_removed(self, key: str) -> bool:
        product = self.products.get(key)
        return product is None or product.hidden

    def _parked_pages(self) -> int:
        return max((len(self.till.parked) - 1) // PARKED_ROWS + 1, 1)

    def _parked_view(self) -> list[dict[str, Any]]:
        page = min(self._parked_page, self._parked_pages() - 1)
        today = datetime.fromtimestamp(self.now()).date()
        rows = []
        for cart in self.till.parked[page * PARKED_ROWS : (page + 1) * PARKED_ROWS]:
            held = datetime.fromisoformat(cart.at).astimezone()
            count = cart.item_count
            parts = [f"{held:%H:%M}", f"{count} item" if count == 1 else f"{count} items", cart.clerk]
            if held.date() < today:
                parts[0] = f"Held on an earlier day: {held:%b} {held.day}, {held:%H:%M}"
            sale = cart.sale
            discounts = []
            if cart.discount and sale.discount_total:
                discounts.append(f"{money(sale.discount_total)} off the sale ({cart.discount.label})")
            marked = [line for line in cart.lines if line.discount_kind]
            if len(marked) == 1:
                discounts.append(f"{marked[0].product.name}: {self._line_discount_text(marked[0])}")
            elif marked:
                discounts.append(f"{len(marked)} lines discounted")
            warnings = []
            if cart.resumed:
                warnings.append("Not finished when the till closed")
            if any(not line.custom and self._product_removed(line.product.key) for line in cart.lines):
                warnings.append("Item removed from catalogue")
            rows.append(
                {
                    "id": cart.id,
                    "label": f"Hold #{cart.id}" + (f"  \u00b7  {cart.note}" if cart.note else ""),
                    "meta": "  \u00b7  ".join(parts),
                    "earlier": held.date() < today,
                    "discounts": "  \u00b7  ".join(discounts),
                    "warnings": "  \u00b7  ".join(warnings),
                    "total": money(sale.total),
                    "confirming": self._confirm_discard == cart.id,
                }
            )
        return rows

    def _notice_pages(self) -> int:
        return max((len(self._notice) - 1) // NOTICE_ROWS + 1, 1)

    def _notice_view(self) -> dict[str, Any]:
        if not self._notice:
            return {}
        first = self._notice_page * NOTICE_ROWS
        return {
            "title": f"Hold #{self._active} is back",
            "lines": self._notice[first : first + NOTICE_ROWS],
            "page": self._notice_page,
            "pages": self._notice_pages(),
            "action": "Sell anyway" if self._short else "Carry on",
        }

    def _row(self, index: int) -> dict[str, Any]:
        line = self.sale.lines[index]
        unit = f" {line.product.unit}" if line.product.weighed else ""
        parts = [f"{money(line.product.price)}{' / ' + line.product.unit if line.product.weighed else ' each'}"]
        weights = ""
        if line.tare_weight:
            weights = (
                f"Gross {quantity_text(line.gross_weight)} \u2212 Tare {quantity_text(line.tare_weight)}"
                f" ({tare_source_label(line.tare_source)})"
            )
        if line.typed_weight:
            parts.append("Typed")
        if line.custom:
            parts.append("Custom")
        line_off = self._line_discount_text(line)
        if line_off:
            parts.append(line_off)
        if not line.custom and self._product_removed(line.product.key):
            parts.append("Removed from catalogue")
        return {
            "index": index,
            "name": line.product.name,
            "detail": " \u00b7 ".join(parts),
            "quantity": quantity_text(line.quantity) + unit,
            "weights": weights,
            "weighed": line.product.weighed,
            "custom": line.custom,
            "total": money(line.subtotal),
            "discounted": bool(line.discount_kind),
        }

    def _scale_connected(self) -> bool:
        return self.scale is not None and self.scale.connected

    def _sample(self) -> tuple[bool, int | None, str]:
        """The scale now: whether it is connected, the weight if it can be used, and if not, why."""
        product = self._weighing_product()
        if product is None or not product.weighed or self.scale is None or not self.scale.connected:
            return False, None, ""
        return True, *check_reading(self.scale.read(), product.unit, self.now())

    def _weigh_by(self, mode: str) -> None:
        """Start a weighing, or start it again from the scale or the keypad, with the tare it opened with."""
        self._weigh_mode, self._entry, self._entering_tare = mode, "", False
        product = self._weighing_product()
        if self._line is not None:
            line = self.sale.lines[self._line]
            self._tare_weight, self._tare_source = line.tare_weight, line.tare_source
        elif product is not None and product.tare:
            self._tare_weight, self._tare_source = product.tare, TARE_PRESET
        else:
            self._tare_weight, self._tare_source = 0, TARE_NONE

    def _weighing_product(self) -> Product | None:
        if self._line is not None:
            return self.sale.lines[self._line].product
        if self._weigh:
            return self.products[self._weigh]
        return None

    def _reset_weighing(self) -> None:
        self._weigh, self._line, self._entry = None, None, ""
        self._weigh_mode, self._tare_weight, self._tare_source = "manual", 0, TARE_NONE
        self._entering_tare, self._tare_admin_ok, self._weight_admin_ok = False, False, False

    def _evaluate_weigh(self) -> tuple[int, int, str, str, bool, str]:
        """Return (gross, net, mode, blocked_reason, can_tare, tare_fault) for a weighed item."""
        scale_connected, scale_weight, scale_fault = self._live
        mode = "scale" if scale_connected and self._weigh_mode == "scale" else "manual"

        gross = 0
        blocked = ""
        if mode == "scale":
            if scale_weight is None:
                blocked = scale_fault
            else:
                gross = scale_weight
        else:
            if self._entering_tare:
                gross = 0
            else:
                try:
                    gross = parse_decimal(self._entry, 3)
                except ValueError:
                    gross = 0
                if gross <= 0:
                    blocked = (
                        "Type a gross weight above the tare." if self._tare_weight > 0 else "Type a weight above zero."
                    )

        net = max(gross - self._tare_weight, 0)
        if not blocked and not self._entering_tare and gross <= self._tare_weight:
            blocked = "Gross weight must be more than the tare."
        can_tare = scale_connected and scale_weight is not None
        tare_fault = "" if not scale_connected or scale_weight is not None else scale_fault
        return gross, net, mode, blocked, can_tare, tare_fault

    def _entry_view(self) -> dict[str, Any]:
        """The keypad/weighing panel: a weight for a new line, or a new quantity for an old one."""
        product = self._weighing_product()
        if product is None:
            return {}
        existing = self.sale.lines[self._line] if self._line is not None else None
        replacing = existing is not None
        discount_text = self._line_discount_text(existing) if existing is not None else ""

        def cents(quantity: int, tare: int = 0) -> int:
            """What the line would cost, with any discount it already has."""
            if existing is None or quantity <= 0:
                return line_total(product.price, quantity)
            return replace(existing, quantity=quantity, tare_weight=tare).subtotal

        if not product.weighed:
            try:
                quantity = parse_decimal(self._entry, 3)
            except ValueError:
                quantity = 0
            return {
                "name": product.name,
                "price": money(product.price) + " each",
                "unit": product.unit,
                "weighed": False,
                "replacing": replacing,
                "help": "Type the new quantity.",
                "action": "Replace " + money(cents(quantity)),
                "total": money(cents(quantity)),
                "valid": quantity > 0,
                "blocked": "" if quantity > 0 else "Type a quantity above zero.",
                "discount": discount_text,
            }

        gross, net, mode, blocked, can_tare, tare_fault = self._evaluate_weigh()
        valid = not blocked and not self._entering_tare and net > 0
        total_cents = cents(net)
        unit = product.unit
        gross_text = f"{quantity_text(gross)} {unit}" if (mode == "manual" or gross > 0) else f"- {unit}"
        if self._entering_tare:
            help_text = f"Type container tare in {unit} (0 clears tare)."
        elif mode == "scale":
            help_text = "Live scale reading. Tap Tare with empty container, or Add when filled."
        else:
            help_text = (
                "Type gross weight, container included. The tare comes off."
                if self._tare_weight
                else "No tare is set. Type the weight without a container, or set the tare first."
            )
        try:
            tare_entry_valid = self._entry != "" and parse_decimal(self._entry, 3) >= 0
        except ValueError:
            tare_entry_valid = False
        return {
            "name": product.name,
            "price": money(product.price) + f" / {unit}",
            "unit": unit,
            "weighed": True,
            "replacing": replacing,
            "scaleConnected": self._live[0],
            "mode": mode,
            "enteringTare": self._entering_tare,
            "tareEntryValid": tare_entry_valid,
            "grossText": gross_text,
            "tareText": f"{quantity_text(self._tare_weight)} {unit}",
            "tareSource": tare_source_label(self._tare_source),
            "hasTare": self._tare_weight > 0,
            "netText": f"{quantity_text(net)} {unit}",
            "canTare": can_tare,
            "tareFault": tare_fault,
            "help": help_text,
            "action": ("Replace " if replacing else "Add ") + money(total_cents),
            "total": money(total_cents),
            "valid": valid,
            "blocked": "" if valid else blocked,
            "discount": discount_text,
        }

    def _typed_cents(self) -> int | None:
        try:
            return parse_decimal(self._entry, 2)
        except ValueError:
            return None

    def _item_count(self) -> int:
        return item_count(self.sale.lines)

    def _reversal_view(self) -> dict[str, Any]:
        """What to hand back or void before the payments come off the sale."""
        if not self._reversing:
            return {}
        payments = self.sale.payments
        cards = {i for i, payment in enumerate(payments) if payment.method in CARDS}
        rows = []
        first = self._reversal_page * REVERSAL_ROWS
        for index, payment in list(enumerate(payments))[first : first + REVERSAL_ROWS]:
            if index in cards:
                todo = f"Void {money(payment.applied)} on the card terminal"
            elif payment.rules and payment.rules.denomination:
                count = payment.received // payment.rules.denomination
                name = self._method_name(payment.method)
                todo = f"Give back {count} \u00d7 {money(payment.rules.denomination)} {name}"
            elif payment.method == INVOICE:
                todo = f"Nothing to give back: no invoice to {payment.customer} is made"
            elif payment.method == "Cash":
                todo = f"Give back {money(payment.applied)}"
            else:
                todo = f"Give back {money(payment.received)}"
            if payment.cash < 0:  # only on a paid sale that a restart brought back
                todo = f"{todo} and take back {money(payment.change)} change"
            rows.append(
                {"index": index, "method": self._method_name(payment.method), "todo": todo,
                 "card": index in cards, "voided": index in self._voided}
            )  # fmt: skip
        return {
            "title": f"Reverse {money(self.sale.paid)} already taken?",
            "rows": rows,
            "page": self._reversal_page,
            "pages": (len(payments) - 1) // REVERSAL_ROWS + 1,
            "ready": cards <= self._voided,
        }

    def _method_name(self, method: str) -> str:
        return self.till.method_name(method)

    def _lock_reason(self) -> str:
        """Why the basket cannot be changed while paying."""
        sale = self.sale
        if not sale.frozen and self._unsaved is None:
            return ""
        if sale.mismatch:
            how = "Settle the card payment, then use" if sale.pending else "Use"
            if sale.expected == sale.total:
                return (
                    f"The {self._method_name(sale.overpaid_by)} payment covers more than the marked items on this sale come to now."
                    f" It cannot be finished. {how} Reverse payment and ring it up again."
                )
            return (
                f"This sale adds up to {money(sale.total)} now, but it was {money(sale.expected or 0)} when money was"
                f" taken. It cannot be finished. {how} Reverse payment and ring it up again."
            )
        if self._unsaved is not None:
            reason = "Paid in full but not saved. Try saving again."
            if not self._kept:
                reason += " Do not close the till before it is saved, or it will be lost."
            elif self._restored:
                reason += " The till stopped before it was saved. Check whether the change was given."
            return reason
        if sale.pending:
            reason = "Basket locked while a card payment is pending."
            if self._restored:
                reason += " The till stopped before it was settled. Check the terminal's record."
            return reason
        reason = "Basket locked: part of this sale is paid."
        if self._restored:
            reason += " The till stopped before it was finished. Finish it, or use Reverse payment."
        return reason

    def _pay_view(self) -> dict[str, Any]:
        sale = self.sale
        typed = self._typed_cents()
        received = typed if typed is not None else 0
        # A paid sale that would not save still owes its change.
        change = max(received - sale.cash_due, 0) if self._unsaved is None else self._unsaved
        rounded = sale.cash_due != sale.due
        cash_view = self._pay == "cash"
        found = self._in_use()
        items = self._item_count()
        return {
            "unsaved": self._unsaved is not None,
            "mode": self._pay,
            "total": money(sale.total),
            "itemCount": items,
            "itemCountText": f"{items} {'item' if items == 1 else 'items'} in basket",
            "remainingDue": money(sale.due),
            "cashDue": money(sale.cash_due),
            "cashRounded": rounded,
            "paidTotal": money(sale.paid),
            "headline": "Cash due" if rounded and cash_view else "Still to pay",
            "due": money(sale.cash_due if rounded and cash_view else sale.due),
            "rounded": f"{money(sale.due)} before rounding" if rounded and cash_view else "",
            "received": money(received),
            "change": money(change),
            "hint": f"Cash must be a multiple of {money(sale.cash_step)}" if received % sale.cash_step else "",
            "nothingDue": bool(sale.lines) and sale.total == 0 and not sale.mismatch,
            "canAccept": (bool(sale.lines) and sale.total == 0 and not sale.mismatch)
            or (
                typed is not None
                and not sale.mismatch
                and sale.due > 0
                and received % sale.cash_step == 0
                and (received > 0 or sale.cash_due == 0)
            ),
            "part": 0 < received < sale.cash_due,
            "payments": [{"method": self._method_name(p.method), "amount": money(p.applied)} for p in sale.payments],
            "earlier": max(len(sale.payments) - RECORDED_ROWS, 0),
            "earlierTotal": money(sum(p.applied for p in sale.payments[:-RECORDED_ROWS])),
            "cards": list(CARDS),
            "splitAmount": money(self._split()),
            "stagedCard": self._staged_card,
            "canStageCard": self._can_stage,
            "locked": sale.frozen,
            "lockReason": self._lock_reason(),
            "canReverse": sale.reversible,
            "reversing": self._reversing,
            "reversal": self._reversal_view(),
            "hasPending": sale.pending is not None,
            "pendingMethod": self._method_name(sale.pending.method) if sale.pending else "",
            "others": [{"key": method.key, "name": method.name} for method in found],
            "othersText": found[0].name if len(found) == 1 else f"{len(found)} more ways" if found else "None set up",
            "other": self._other_view(),
            "invoice": self._invoice_view(),
            "hasInvoice": sale.invoice is not None,
            "canAdmin": sale.frozen and sale.pending is None and self._unsaved is None,
            "pending": money(sale.pending.applied if sale.pending else 0),
        }

    def _admin_view(self) -> dict[str, Any]:
        p = self.products[self._admin]
        every = list(self.products.values())
        pages = (len(every) - 1) // ADMIN_ROWS + 1
        shown = every[self._admin_page * ADMIN_ROWS : (self._admin_page + 1) * ADMIN_ROWS]
        return {
            "list": [
                {
                    "key": q.key,
                    "name": q.name + (" (hidden)" if q.hidden else ""),
                    "price": money(q.price),
                    "on": q.key == p.key and (self._attach_picked or not self._attaching),
                }
                for q in shown
            ],
            "newName": self._new_name,
            "newBarcode": self._new_barcode,
            "attaching": self._attaching,
            "attachPicked": self._attach_picked,
            "barcode": p.barcode,
            "receiving": self._receiving,
            "correcting": self._correcting,
            "correctionReason": self._correction_reason,
            "correctionReasons": list(CORRECTION_REASONS),
            "category": p.category,
            "weighed": p.weighed,
            "unit": p.unit,
            "tareText": f"{quantity_text(p.tare)} {p.unit}" if p.tare else "none",
            "editingTare": self._editing_tare,
            "marking": self._marking,
            "marks": [{"key": k, "name": name, "on": k in p.eligible} for k, name in self.till.for_marked.items()],
            "marksText": self._marks_text(p),
            "hidden": p.hidden,
            "page": self._admin_page,
            "pages": pages,
            "key": p.key,
            "name": p.name,
            "picture": picture_source(p.picture),
            "price": money(p.price),
            "pricing": self._pricing,
            "pictures": self._picture_view(),
            "taxOn": self.tax.enabled,
            "taxChoice": "Tax: " + self._choice_name(p.tax),
            "counted": p.stock is not None,
            "stock": "" if p.stock is None else quantity_text(p.stock),
        }

    def _picture_view(self) -> dict[str, Any]:
        start = self._picture_page * PICTURES_PER_PAGE
        return {
            "open": bool(self._picture_for),
            "busy": self._picture_busy,
            "page": self._picture_page,
            "pages": max(1, (len(self._picture_choices) + PICTURES_PER_PAGE - 1) // PICTURES_PER_PAGE),
            "error": self._picture_error,
            "choices": [
                {"name": name, "source": picture_source(data), "index": index}
                for index, (name, data) in enumerate(self._picture_choices[start : start + PICTURES_PER_PAGE], start)
            ],
        }

    @Slot()
    def openPictures(self) -> None:
        if not (self._elevated and self._screen == "admin" and not self._new_name and not self._pricing):
            return
        self._picture_for = self._admin
        self._picture_choices = []
        self._picture_page = 0
        self._picture_error = ""
        self.lookForPictures()

    @Slot()
    def lookForPictures(self) -> None:
        if not self._elevated or self._screen != "admin" or not self._picture_for:
            return
        if self._picture_busy:
            self._emit(dirty=("admin",))
            return
        self._picture_busy = True
        self._picture_choices = []
        self._picture_page = 0
        self._picture_error = ""
        self._emit(dirty=("admin",))

        def done(result: Any, error: Exception | None) -> None:
            self._picture_busy = False
            if self._picture_for and self._elevated and self._screen == "admin":
                if error is None:
                    self._picture_choices = result
                else:
                    self._picture_error = "Could not look for pictures."
                self._emit(dirty=("admin",))

        self._run_off_thread(lambda: find_pictures(picture_roots()), done)

    @Slot()
    def closePictures(self) -> None:
        self._picture_for = ""
        self._picture_choices = []
        self._emit(dirty=("admin",))

    @Slot(int)
    def turnPictures(self, step: int) -> None:
        pages = max(1, (len(self._picture_choices) + PICTURES_PER_PAGE - 1) // PICTURES_PER_PAGE)
        self._picture_page = max(0, min(self._picture_page + step, pages - 1))
        self._emit(dirty=("admin",))

    @Slot(int)
    def choosePicture(self, index: int) -> None:
        if (
            self._elevated
            and self._screen == "admin"
            and self._picture_for == self._admin
            and 0 <= index < len(self._picture_choices)
        ):
            _, picture = self._picture_choices[index]
            product = replace(self.products[self._admin], picture=picture)
            if self._save(lambda: self.till.put_product(product)):
                self._catalog_version += 1
                self._picture_for = ""
                self._picture_choices = []
                self._emit(dirty=("admin", "sell"))

    @Slot()
    def removePicture(self) -> None:
        if self._elevated and self._screen == "admin" and self.products[self._admin].picture:
            product = replace(self.products[self._admin], picture=b"")
            if self._save(lambda: self.till.put_product(product)):
                self._catalog_version += 1
                self._emit(dirty=("admin", "sell"))

    def _marks_text(self, product: Product) -> str:
        methods = self.till.for_marked
        on = sum(key in product.eligible for key in methods)
        if len(methods) == 1:
            return f"{next(iter(methods.values()))}: {'yes' if on else 'no'}"
        return f"Vouchers: {on} of {len(methods)}" if methods else "No vouchers set up"

    def _tax_text(self) -> str:
        sale = self.sale
        if not sale.tax_total:
            return ""
        included = all(line.tax_included for line in sale.lines if line.tax_points)
        return f"{money(sale.tax_total)} tax " + ("included" if included else "in total")

    def _choice_name(self, choice: str) -> str:
        if choice == NO_TAX:
            return "none"
        key = choice or self.tax.default
        name = next((r.name + " " + _percent(r.points) for r in self.tax.rates if r.key == key), "none")
        return name if choice else f"default ({name})"

    def _tax_view(self) -> dict[str, Any]:
        return {
            "enabled": self.tax.enabled,
            "included": self.tax.included,
            "noDefault": not self.tax.default,
            "editing": next((r.name for r in self.tax.rates if r.key == self._rate), ""),
            "rates": [
                {"key": r.key, "name": r.name, "percent": _percent(r.points), "isDefault": r.key == self.tax.default}
                for r in self.tax.rates
            ],
        }

    def _day(self) -> DaySummary:
        """The day so far. Cash taken for the sale on screen is in the drawer before that sale is saved."""
        return self._day_close.summary(0 if self._recorded else self.sale.cash_taken)

    def _unfinished(self) -> bool:
        """Whether a checkout has taken money, or may have, that no saved sale has yet."""
        return self.till.pending is not None or (self.sale.frozen and not self._recorded)

    def _close_view(self) -> dict[str, Any]:
        day, close = self._day(), self._day_close
        counted = close.counted
        stale = close.is_stale(self._drawer_activity)
        blocked = close.blocked(self._drawer_activity, self._unfinished())
        refunds = dict(day.totals.refunds_by_method)
        methods = dict.fromkeys([*dict(day.sales_by_method), *refunds])
        since = day.totals.since and datetime.fromisoformat(day.totals.since).astimezone()
        return {
            "since": f"Since the last close, {since:%b} {since.day}, {since:%H:%M}" if since else "Not closed before",
            "float": money(day.opening_float),
            "sales": money(day.cash_sales),
            "topUps": money(day.totals.top_ups),
            "refunds": money(day.totals.cash_refunds),
            "payouts": money(day.payouts),
            "drops": money(day.totals.drops),
            "invoiceCash": money(day.totals.invoice_cash) if day.totals.invoice_cash else "",
            "invoicesPaid": ", ".join(f"{way} {money(paid)}" for way, paid in day.totals.invoices_by_way),
            "expected": money(day.expected),
            "byMethod": [
                {
                    "method": self._method_name(method),
                    "sales": money(dict(day.sales_by_method).get(method, 0)),
                    "refunds": money(refunds.get(method, 0)),
                }
                for method in methods
            ],
            "totalSales": money(day.total_sales),
            "totalRefunds": money(day.total_refunds),
            "drawerEvents": day.totals.events,
            "counted": "" if counted is None else money(counted),
            "countedLabel": "Previous count" if stale else "Counted",
            "difference": "" if counted is None or stale else _over_short(counted - day.expected),
            "stale": stale,
            "canSave": self._typed_cents() is not None,
            "canFinish": not blocked,
            "finishReason": blocked,
            "parkedCount": len(self.till.parked),
        }

    # ----- what the screens do -----

    @Slot(str)
    def start(self, clerk: str) -> None:
        if self.till.needs_setup:
            return
        person = self.till.people.get(clerk)
        if person is None or person.admin:
            return
        pending = self.till.pending
        if pending and clerk != pending.clerk:
            self._emit("Settle the unfinished checkout first.")
            return
        if person.passcode:
            self._lock = Lock("clerk", clerk, then="sell", act=self._restore_checkout if pending else self._sign_in)
            self._emit(dirty=("lock",))
        elif pending:
            self._restore_checkout(clerk)
            self._emit(dirty=("unfinished", "pay", "cart", "sell", "parked"))
        else:
            self._sign_in(clerk)
            self._emit(dirty=("lock", "sell", "cart", "parked"))

    def _sign_in(self, clerk: str) -> None:
        """Open the sale screen for a clerk.

        What an admin allowed on another clerk's basket is allowed again first, as when that
        clerk's held basket is resumed. Without the admin the basket is held for its own clerk.
        """
        owner = self._owner
        if clerk != owner:
            self._undo = None  # what it would bring back was the other clerk's
        what = self.till.admin_reason(owner, clerk, self.sale) if self.sale.lines else ""
        if not what:
            self._clerk, self._owner, self._screen = clerk, clerk, "sell"
            return

        def allowed(by: str) -> None:
            self.sale.allow_again(by)
            self._clerk, self._owner, self._screen = clerk, clerk, "sell"

        def hold() -> None:
            message = self._park(owner)
            if not self.sale.lines:
                self._clerk, self._owner, self._screen = clerk, clerk, "sell"
            self._emit(message, dirty=("lock", "sell", "cart", "parked", "entry_view", "discount", "custom", "close"))

        self._clerk = ""
        self._ask_admin("", f"An admin allowed {owner} {what} on the basket here.", allowed)
        assert self._lock
        self._lock.instead, self._lock.cancel = hold, f"Hold {owner}'s basket instead"

    @Slot()
    def settleUnfinished(self) -> None:
        """The admin settles the unfinished checkout, when its clerk is not there to."""
        if self._screen == "start" and self.till.pending:
            self._ask_admin("", f"To settle {self.till.pending.clerk}'s unfinished checkout.", self._restore_checkout)

    def _restore_checkout(self, by: str) -> None:
        """Put the unfinished checkout back on the pay screen for its clerk, or for the admin."""
        if self.till.pending is None:
            return
        pending = self.till.restore_pending()
        sale = pending.sale
        self._show_sale(sale, pending.checkout, pending.parked_id, pending.clerk)
        if self.till.people[by].admin:
            self._clerk, self._settling = "", by
        else:
            self._clerk, self._settling = by, ""
        self._restored = True
        if sale.complete:  # paid in full, and only the save is missing
            self._unsaved, self._kept = sale.payments[-1].change if sale.payments else 0, True
        self._screen, self._pay = "pay", "card" if sale.pending else "cash"
        self._staged_card, self._reversing = "", False

    @property
    def _seller(self) -> str:
        """Who is answerable for the sale on screen."""
        return self._clerk or self._settling

    @Slot(str)
    def go(self, screen: str) -> None:
        if self.till.needs_setup or (screen == "agent" and self._agent is None):
            return
        if (self._screen == "import" and self._importer.busy) or (self._screen == "reports" and self._report_busy):
            return  # a file is being read or written; it takes a moment
        if screen == "pay" and not self.sale.lines:
            return
        if self._unsaved is not None and screen != "pay":
            self._emit("Save this sale first.")
            return
        if self.sale.pending and screen != "pay":
            self._emit("Settle the card payment first.")
            return
        if screen in ("sell", "start") and self.sale.frozen:
            if self._screen == "pay":
                self._emit("Part of this sale is paid. Finish it, or use Reverse payment.")
                return
            screen = "pay"  # a part-paid sale is finished or reversed on the pay screen
        if screen == "sell" and not self._clerk:
            screen = "start"  # admin was opened before anyone signed in
        marks = self._take_marks() if screen == "pay" and self._screen != "pay" else []
        if screen == "start":
            self._clerk, self._settling = "", ""
        self._reset_weighing()
        self._custom, self._custom_label, self._custom_tax = False, "", ""
        self._ask, self._rate = None, None
        self._discounting, self._discount_line, self._new_code = "", None, None
        self._editing_staff_limit = False
        self._naming, self._new_name, self._new_barcode = None, "", ""
        self._attaching, self._attach_picked = "", False
        self._receiving, self._correcting, self._correction_reason = False, False, ""
        self._drawer_action = None
        self._search_for("")
        self._pay, self._pricing, self._editing_tare = "card" if self.sale.pending else "cash", False, False
        self._staged_card, self._reversing = "", False
        self._parked_open, self._confirm_discard, self._note_for = False, None, None
        self._notice, self._short, self._marking = [], set(), False
        self._reset_paying()
        if screen == "reports" and self._screen != "reports":
            self._new_reports()  # before the passcode, so that an old report never comes back as today's
        if screen == "devices" and self._screen != "devices":
            if self.hardware is None:
                return
            self._found_printers, self._found_ports = self.hardware.printers(), self.hardware.ports()
        if screen not in ADMIN_SCREENS:
            self._elevated = False  # leaving the admin screens locks them
            self._admin_actor = ""
        elif not self._elevated:
            self._ask_admin(screen)
            return
        if screen == "refund" and self._screen != "refund":
            self._desk = self._new_desk()
        if screen == "payouts" and self._screen != "payouts":
            self._new_payouts()
        if screen == "invoices" and self._screen != "invoices":
            self._new_invoices()
        if screen == "methods" and self._screen != "methods":
            self._new_methods()
        if screen == "import" and self._screen != "import" and not self._importer.busy:
            self._importer.reset()
        self._admin_notice = ""
        self._screen = screen
        self._emit(" ".join(marks), dirty=_ALL_SLICES)

    @Slot(str)
    def category(self, name: str) -> None:
        self._category = name
        self._search_for("")
        self._emit(dirty=("sell",))

    @Slot()
    def openSearch(self) -> None:
        """Type part of a name or a code on the screen. Keys are left to the scanner, which types too."""
        if self._can_edit():
            self._unknown_code = ""
            self._naming = Naming("search", self._query)
            self._emit(dirty=("naming", "sell"))

    def _search_for(self, text: str) -> None:
        self._query, self._unknown_code, self._page = text, "", 0

    @Slot()
    def clearSearch(self) -> None:
        self._search_for("")
        self._emit(dirty=("sell",))

    @Slot()
    def dismissUnknownCode(self) -> None:
        self._unknown_code = ""
        self._emit(dirty=("sell",))

    @Slot()
    def addUnknownProduct(self) -> None:
        """Start a new product with the scanned code, once the admin allows it. The basket stays."""
        code = self._unknown_code
        if not code or not self._can_edit():
            return

        def open_new(by: str) -> None:
            self._unknown_code = ""
            self._elevated, self._approver, self._screen = True, by, "admin"
            self.newProduct()
            self._new_barcode = code

        self._ask_admin("admin", f"To add a product with the code {code[:20]}.", open_new)

    @Slot()
    def attachUnknownCode(self) -> None:
        """Give the scanned code to a product that is already there, once the admin allows it. The basket stays."""
        code = self._unknown_code
        if not code or not self._can_edit():
            return

        def open_list(by: str) -> None:
            self._unknown_code = ""
            self._elevated, self._approver, self._screen = True, by, "admin"
            self._attaching, self._attach_picked = code, False

        self._ask_admin("admin", f"To give the code {code[:20]} to a product.", open_list)

    @Slot()
    def cancelAttach(self) -> None:
        self._attaching, self._attach_picked = "", False
        self._emit(dirty=("admin",))

    @Slot()
    def saveAttached(self) -> None:
        """Save the scanned code as the barcode of the product picked for it."""
        code = self._attaching
        if not self._elevated or not code or not self._attach_picked:
            return
        if taken := self._code_taken(code):
            self._emit(taken)
            return
        changed = replace(self.products[self._admin], barcode=code)
        if self._save(lambda: self.till.put_product(changed)):
            self._catalog_version += 1
            self._attaching, self._attach_picked = "", False
            self._admin_notice = f"{changed.name} has the barcode {code[:20]} now."
            self._emit(dirty=("admin", "sell"))

    def _code_taken(self, code: str) -> str:
        """Asked as a scan would, so that no two products answer to the same code."""
        other = scanned((p for p in self.products.values() if p.key != self._admin), code)
        return f"{other.name} already has that code." if other is not None else ""

    @Slot(int)
    def turnCategories(self, by: int) -> None:
        """Show more category buttons, and after the last of them the first again."""
        self._tab_page = (self._tab_page_now() + by) % self._tab_pages()
        self._emit(dirty=("sell",))

    @Slot(int)
    def turnPage(self, by: int) -> None:
        self._page = max(min(self._page, self._pages() - 1) + by, 0)
        self._emit(dirty=("sell",))

    @Slot(int)
    def turnCart(self, by: int) -> None:
        """Move the cart view by a page: -1 to older lines, 1 to newer ones."""
        most = max(len(self.sale.lines) - ROWS, 0)
        self._cart_back = max(0, min(self._cart_back - by * ROWS, most))
        self._emit(dirty=("cart",))

    # ----- discounts -----

    @Slot()
    def openDiscount(self) -> None:
        if self._can_edit() and self.sale.lines:
            self._reset_weighing()
            self._start_discount(None)
            self._custom, self._custom_label, self._custom_tax = False, "", ""
            self._parked_open, self._confirm_discard = False, None
            self._emit(dirty=("discount", "entry_view", "custom", "parked", "cart"))

    @Slot()
    def openLineDiscount(self) -> None:
        if self._can_edit() and self._line is not None and 0 <= self._line < len(self.sale.lines):
            index = self._line
            self._reset_weighing()
            self._start_discount(index)
            self._parked_open, self._confirm_discard = False, None
            self._emit(dirty=("discount", "entry_view", "custom", "parked", "cart"))

    def _start_discount(self, index: int | None) -> None:
        self._discounting = "staff" if self.till.staff_discount_limit else "code"
        self._discount_line = index
        self._entry, self._by_amount, self._discount_kind = "", False, "percent"

    @Slot()
    def discountCode(self) -> None:
        if self._discounting == "staff" and self._can_edit():
            self._discounting, self._entry = "code", ""
            self._emit(dirty=("discount",))

    @Slot(int)
    def discountCustom(self, index: int) -> None:
        """A custom amount has no quantity to tap, so its discount opens from the cart."""
        if self._can_edit() and self.sale.lines[index].custom:
            self._line = index
            self._custom, self._custom_label, self._custom_tax = False, "", ""
            self.openLineDiscount()

    @Slot()
    def closeDiscount(self) -> None:
        self._discounting, self._discount_line, self._entry = "", None, ""
        self._emit(dirty=("discount",))

    @Slot()
    def adminDiscount(self) -> None:
        if self._discounting in ("code", "staff") and self._can_edit():
            self._ask_admin("discount")

    @Slot()
    def applyCode(self) -> None:
        if self._discounting != "code" or not self._can_edit() or not self._entry:
            return
        code, self._entry = self._entry, ""
        discount, wait = self.till.try_code(code, self.now())
        if wait:
            self._emit(f"Too many wrong codes. Wait {wait} seconds.")
            return
        if discount is None:
            self._emit("No discount has that code.")
            return
        if discount.amount and self.sale.amount_used(discount.label, self._discount_line):
            self._emit(f"{discount.label} is already used on this sale.")
            return
        if self._discount_line is not None and 0 <= self._discount_line < len(self.sale.lines):
            if self.sale.lines[self._discount_line].discount_kind == "override":
                self._emit("The admin set this price. A code cannot change it.")
                return
            self._undo = self._basket()
            kind = "percent" if discount.points else "amount"
            value = discount.points if discount.points else discount.amount
            self.sale.set_line_discount(self._discount_line, kind, value, discount.label)
            self._discounting, self._discount_line = "", None
        else:
            self.sale.set_discount(discount)
            self._undo = None  # an older basket would bring its older discount
            self._discounting = ""
        self._emit(dirty=("discount", "cart"))

    @Slot(bool)
    def discountByAmount(self, by_amount: bool) -> None:
        if self._discounting == "admin" or self._new_code:
            self._by_amount, self._entry = by_amount, ""
            self._emit(dirty=("discount", "settings"))

    @Slot(str)
    def discountKind(self, kind: str) -> None:
        if self._discounting == "admin" and kind in ("percent", "amount", "override"):
            self._discount_kind, self._entry = kind, ""
            self._emit(dirty=("discount",))

    @Slot()
    def applyDiscount(self) -> None:
        if not self._can_edit() or self._lock:
            return
        if self._discounting == "staff":
            candidate, problem = self._staff_discount()
            if candidate is None:
                self._emit(problem)
                return
            self._undo = self._basket() if self._discount_line is not None else None
            self.sale.lines, self.sale.discount = candidate.lines, candidate.discount
            self._discounting, self._discount_line, self._entry = "", None, ""
            self._emit(dirty=("discount", "cart"))
            return
        if self._discounting != "admin":
            return
        candidate, cleared = self._admin_discount()
        if candidate is None:
            return
        self._undo = self._basket_before_discount(self._discount_line) if self._discount_line is not None else None
        self.sale.lines, self.sale.discount = candidate.lines, candidate.discount
        self._discounting, self._discount_line, self._entry = "", None, ""
        self._emit(
            STAFF_DISCOUNTS_CLEARED if cleared else "",
            dirty=("discount", "cart", "pay") if cleared else ("discount", "cart"),
        )

    @Slot()
    def removeDiscount(self) -> None:
        if not self._discounting or not self._can_edit() or self._lock:
            return
        label = self._discount_label()
        if self._discounting == "staff" and label is not None and admin_discount_label(label):
            self._emit("Ask the admin to change this discount.")
            return
        if self._discount_line is not None and 0 <= self._discount_line < len(self.sale.lines):
            self._undo = self._basket_before_discount(self._discount_line)
            self.sale.set_line_discount(self._discount_line)
            self._discounting, self._discount_line, self._entry = "", None, ""
            self._emit(dirty=("discount", "cart"))
            return
        self.sale.set_discount(None)
        self._undo = None  # an older basket would bring its older discount
        self._discounting, self._entry = "", ""
        self._emit(dirty=("discount", "cart"))

    def _ask_admin(
        self,
        then: str,
        message: str = "",
        act: Callable[[str], None] | None = None,
        record: Callable[[str], tuple[Attempt, str]] | None = None,
    ) -> None:
        """Ask for the admin passcode, or on first set-up have one chosen."""
        admins = self.till.admins()
        if any(person.passcode for person in admins):
            self._lock = Lock("admin", then=then, message=message, act=act, record=record)
        else:
            self._lock = Lock("set", admins[0].name, then=then, message=message, act=act, record=record)
        self._emit(dirty=("lock",))

    def _can_edit(self) -> bool:
        """The basket changes only on the sale screen, before any money is involved."""
        return self._screen == "sell" and not self.sale.frozen and self._ask is None and not self._notice

    def _show_last(self) -> None:
        self._cart_back = 0

    def _start_custom(self) -> None:
        self._custom = True
        self._custom_label = ""
        self._custom_tax = ""
        self._reset_weighing()
        self._discounting, self._discount_line = "", None

    @Slot()
    def openCustomAmount(self) -> None:
        if not self._can_edit():
            return
        if self.till.custom_passcode:
            self._ask_admin("custom")
            return
        self._start_custom()
        self._emit(dirty=("custom", "entry_view", "discount", "cart"))

    @Slot()
    def cancelCustomAmount(self) -> None:
        self._custom, self._entry, self._custom_label, self._custom_tax = False, "", "", ""
        if self._naming and self._naming.purpose == "custom":
            self._naming = None
        self._emit(dirty=("custom", "cart", "naming"))

    @Slot()
    def editCustomLabel(self) -> None:
        if self._custom and self._can_edit():
            self._naming = Naming("custom", self._custom_label)
            self._emit(dirty=("naming",))

    @Slot()
    def toggleCustomTax(self) -> None:
        if not self._custom or not self.tax.enabled:
            return
        current = self.tax.rate_for(self._custom_tax)
        if current is not None:
            self._custom_tax = NO_TAX
        elif self.tax.default:
            self._custom_tax = ""
        elif self.tax.rates:
            self._custom_tax = self.tax.rates[0].key
        self._emit(dirty=("custom",))

    def _clear_admin_discount(self) -> str:
        """Take off a discount on the sale that an admin, not a code, allowed: it was for the basket as it was.

        Returns what to tell the clerk. Undo of a removal brings that basket and its discount back together.
        """
        if self.sale.discount is not None and admin_discount_label(self.sale.discount.label):
            self.sale.set_discount(None)
            return "Admin discount cleared. Ask an admin to approve again."
        return ""

    @Slot()
    def acceptCustomAmount(self) -> None:
        typed = self._typed_cents()
        if not self._custom or not self._can_edit() or not typed or typed > MAX_CUSTOM:
            return
        self.sale.add_custom(typed, self._custom_label, self._custom_tax)
        self._basket_qty_cache = None
        self._custom, self._entry, self._custom_label, self._custom_tax = False, "", "", ""
        self._undo = None
        self._show_last()
        self._emit(self._clear_admin_discount(), dirty=("custom", "cart"))

    @Slot()
    def toggleCustomPasscode(self) -> None:
        if not self._elevated:
            return
        if self._save(lambda: self.till.set_custom_passcode(not self.till.custom_passcode)):
            self._emit(dirty=("settings",))

    @Slot(str)
    def tap(self, key: str) -> None:
        if not self._can_edit():
            return
        product = self.products.get(key)
        if product is None or product.hidden:
            self._unknown_code = ""
            name = product.name if product else "This product"
            self._emit(f"{name} is not on sale. Nothing was added.", dirty=("sell",))
            return
        was_custom = self._custom
        self._custom, self._custom_label, self._custom_tax = False, "", ""
        self._search_for("")  # found, so the next item starts from all of them
        if product.weighed:
            self._weigh, self._line, self._entry, self._discounting, self._discount_line = key, None, "", "", None
            self._tare_admin_ok, self._weight_admin_ok = False, False
            self._weigh_by("scale" if self._scale_connected() else "manual")
            dirty = ("entry_view", "discount", "cart", "custom") if was_custom else ("entry_view", "discount", "cart")
            self._emit(dirty=dirty)
            return

        def add() -> str:
            self.sale.add(product)
            self._basket_qty_cache = None
            self._undo = None
            self._show_last()
            return self._clear_admin_discount()

        wanted = self._in_basket(product) + ONE
        extra = ("custom",) if was_custom else ()
        self._within_stock(key, wanted, add, extra=extra)

    def _within_stock(
        self,
        key: str,
        wanted: int,
        change: Callable[[], str],
        extra: tuple[str, ...] = (),
    ) -> None:
        """Make the change, asking first if it takes a counted item past its count."""
        product = self.products.get(key)
        stock = product.stock if product is not None else None
        if stock is not None and wanted > max(stock, 0) and key not in self._allowed:
            self._ask = (key, change)
            self._emit(dirty=("cart", *extra))
            return
        message = change()
        dirty: tuple[str, ...] = ("cart", "sell", *extra) if stock is not None else ("cart", *extra)
        self._emit(message, dirty=dirty)

    @Slot(bool)
    def answer(self, sell: bool) -> None:
        if self._ask is None:
            return
        key, change = self._ask
        self._ask = None
        message = ""
        if sell:
            self._allowed.add(key)
            message = change()
            self._emit(message, dirty=("cart", "sell"))
        else:
            self._emit(message, dirty=("cart",))

    def _key_dirty(self) -> tuple[str, ...]:
        if self._drawer_action is not None:
            return ("drawer",)
        if self._screen == "sell":
            if self._weigh or self._line is not None:
                return ("entry_view",)
            if self._custom:
                return ("custom",)
            if self._discounting:
                return ("discount",)
            return ()
        if self._screen == "pay":
            return ("pay",)
        if self._screen == "close":
            return ("close",)
        if self._screen == "settings":
            return ("settings",) if self._new_code is not None or self._editing_staff_limit else ("tax",)
        if self._screen == "admin":
            return ("admin",)
        if self._screen == "refund":
            return ("refund",)
        if self._screen == "payouts":
            return ("payouts",)
        if self._screen == "methods":
            return ("methods",)
        return ()

    @Slot(str)
    def key(self, pressed: str) -> None:
        if self._drawer_action is not None and self._drawer_action.kind == "no_sale":
            return
        if pressed == "back":
            self._entry = self._entry[:-1]
        else:
            candidate = self._entry + pressed
            typing_code = self._drawer_action is None and (
                (self._discounting == "code" and self._screen == "sell")
                or (self._new_code == "" and self._screen == "settings")
            )
            if typing_code:  # a code is plain digits
                if pressed.isdigit() and len(candidate) <= 8:
                    self._entry = candidate
                    self._emit(dirty=self._key_dirty())
                return
            quantity = self._drawer_action is None and (
                self._weigh
                or self._line is not None
                or self._screen == "refund"
                or (self._screen == "payouts" and self._payouts.wants_quantity)
                or self._correcting
                or self._receiving
                or self._editing_tare
            )
            places = 3 if quantity else 2
            try:
                parse_decimal(candidate if candidate != "." else "0.", places)
            except ValueError:
                return
            if len(candidate) <= 8:
                self._entry = candidate
        self._emit(dirty=self._key_dirty())

    @Slot()
    def captureTare(self) -> None:
        product = self._weighing_product()
        if product is None or not product.weighed or not self._can_edit() or not self._scale_connected():
            return
        _, weight, fault = self._sample()
        if weight is None:
            self._emit(fault, dirty=("entry_view",))
            return
        self._tare_weight, self._tare_source = weight, TARE_SCALE
        self._entering_tare, self._entry = False, ""
        self._emit(dirty=("entry_view",))

    @Slot()
    def startTypeTare(self) -> None:
        product = self._weighing_product()
        if product is None or not product.weighed or not self._can_edit():
            return
        if self._scale_connected() and self.till.weigh.manual_tare_admin and not self._tare_admin_ok:
            self._ask_admin("type_tare")
            return
        self._entering_tare, self._entry = True, ""
        self._emit(dirty=("entry_view",))

    @Slot()
    def acceptTare(self) -> None:
        if not self._entering_tare or not self._can_edit():
            return
        try:
            value = parse_decimal(self._entry, 3)
        except ValueError:
            return
        self._tare_weight = value
        self._tare_source = TARE_MANUAL if value > 0 else TARE_NONE
        self._entering_tare, self._entry = False, ""
        self._emit(dirty=("entry_view",))

    @Slot()
    def cancelTare(self) -> None:
        if self._entering_tare:
            self._entering_tare, self._entry = False, ""
            self._emit(dirty=("entry_view",))

    @Slot()
    def clearTare(self) -> None:
        product = self._weighing_product()
        if product is None or not product.weighed or not self._can_edit():
            return
        self._tare_weight, self._tare_source = 0, TARE_NONE
        self._entering_tare = False
        self._emit(dirty=("entry_view",))

    @Slot()
    def useManualWeight(self) -> None:
        product = self._weighing_product()
        if product is None or not product.weighed or not self._can_edit():
            return
        if self._scale_connected() and self.till.weigh.manual_weight_admin and not self._weight_admin_ok:
            self._ask_admin("type_weight")
            return
        self._weigh_by("manual")
        self._emit(dirty=("entry_view",))

    @Slot()
    def useScaleWeight(self) -> None:
        product = self._weighing_product()
        if product is None or not product.weighed or not self._can_edit() or not self._scale_connected():
            return
        self._weigh_by("scale")
        self._emit(dirty=("entry_view",))

    @Slot()
    def refreshScale(self) -> None:
        """Show what the scale reads now. A timer calls this while something is weighed."""
        live = self._sample()
        line = self._scale_line() if self._screen == "devices" else ""
        changed = False
        if live != self._live:
            self._live = live
            self._caches["entry_view"] = None
            changed = True
        if line != self._line_shown:
            self._line_shown = line
            changed = True
        if changed:
            self.weighingChanged.emit()

    @Slot()
    def acceptEntry(self) -> None:
        product = self._weighing_product()
        if product is None or not self._can_edit():
            return
        index, weighing = self._line, self._weigh
        if not product.weighed:
            if not self._entry_view().get("valid"):
                return
            quantity = parse_decimal(self._entry, 3)
            self._reset_weighing()
            if index is not None:

                def change() -> str:
                    self.sale.set_quantity(index, quantity)
                    self._basket_qty_cache = None
                    self._undo = None
                    return self._clear_admin_discount()

                self._set_quantity(index, quantity, change, extra=("entry_view",))
            return

        # Only the weight on the screen is ever billed. Read the scale again, and refuse if it has moved.
        shown, self._live = self._live, self._sample()
        _, net, mode, blocked, _, _ = self._evaluate_weigh()
        if not blocked and self._weigh_mode == "scale" and self._live != shown:
            blocked = "The weight changed. Check it, then tap Add again."
        if blocked or self._entering_tare or net <= 0:
            self._emit(blocked, dirty=("entry_view",))
            return
        tare_weight, tare_source = self._tare_weight, self._tare_source
        typed = mode == "manual"
        self._reset_weighing()
        if index is not None:

            def change_weighed() -> str:
                self.sale.set_quantity(
                    index,
                    net,
                    tare_weight=tare_weight,
                    tare_source=tare_source,
                    typed_weight=typed,
                )
                self._basket_qty_cache = None
                self._undo = None
                return self._clear_admin_discount()

            self._set_quantity(index, net, change_weighed, extra=("entry_view",))
        elif weighing:

            def add_weighed() -> str:
                self.sale.add(
                    self.products[weighing],
                    net,
                    typed_weight=typed,
                    tare_weight=tare_weight,
                    tare_source=tare_source,
                )
                self._basket_qty_cache = None
                self._undo = None
                self._show_last()
                return self._clear_admin_discount()

            self._within_stock(
                weighing,
                self._in_basket(product) + net,
                add_weighed,
                extra=("entry_view",),
            )

    @Slot(int)
    def typeQuantity(self, index: int) -> None:
        if self._can_edit() and not self.sale.lines[index].custom:
            line = self.sale.lines[index]
            self._line, self._weigh, self._entry, self._discounting, self._discount_line = index, None, "", "", None
            self._custom, self._custom_label, self._custom_tax = False, "", ""
            self._tare_admin_ok, self._weight_admin_ok = False, False
            self._weigh_by("scale" if line.product.weighed and self._scale_connected() else "manual")
            self._parked_open, self._confirm_discard = False, None
            self._emit(dirty=("entry_view", "discount", "custom", "parked", "cart"))

    @Slot()
    def cancelEntry(self) -> None:
        self._reset_weighing()
        self._emit(dirty=("entry_view", "cart"))

    @Slot(int, int)
    def step(self, index: int, by: int) -> None:
        line = self.sale.lines[index]
        if line.custom:
            return
        quantity = line.quantity + by * ONE
        if self._can_edit() and quantity > 0:

            def change() -> str:
                self.sale.set_quantity(index, quantity)
                self._basket_qty_cache = None
                self._undo = None
                return self._clear_admin_discount()

            if by > 0:
                self._set_quantity(index, quantity, change)
            else:
                message = change()
                stock = line.product.stock
                self._emit(message, dirty=("cart", "sell") if stock is not None else ("cart",))

    def _set_quantity(
        self,
        index: int,
        quantity: int,
        change: Callable[[], str],
        extra: tuple[str, ...] = (),
    ) -> None:
        """Change a line's quantity. More at a price the admin set needs the admin again."""
        line = self.sale.lines[index]
        key = line.product.key
        now = self.products.get(key)
        wanted = 0  # nothing off the count, when the product is sold another way since
        if now is not None and now.counted_like(line.product.weighed, line.product.unit):
            wanted = self._in_basket(now) - line.quantity + quantity
        if line.discount_kind != "override" or quantity <= line.quantity:
            self._within_stock(key, wanted, change, extra=extra)
            return

        def approved(by: str) -> None:
            def allowed() -> str:
                message = change()
                line.discount_label = by
                return message

            self._within_stock(key, wanted, allowed, extra=extra)

        for name in extra:
            self._caches[name] = None
        self._ask_admin("", f"More at {money(line.discount_value)} needs the admin.", approved)

    @Slot(int)
    def remove(self, index: int) -> None:
        if not self._can_edit():
            return
        if len(self.sale.lines) == 1 and not self._let_go():
            return
        self._undo = self._basket()
        if self._line is not None:
            self._reset_weighing()
        if self._discount_line is not None:
            self._discounting, self._discount_line, self._entry = "", None, ""
        self.sale.remove(index)
        self._basket_qty_cache = None
        message = ""
        if not self.sale.lines:  # a discount does not carry over to the next customer
            self.sale.discount, self._discounting = None, ""
            self._checkout = uuid4().hex
            self._allowed = set()  # nor does the answer to "Sell anyway"
        else:
            message = self._clear_admin_discount()
        self._emit(message, dirty=("cart", "sell", "entry_view", "discount", "parked"))

    @Slot()
    def clear(self) -> None:
        if not self._can_edit() or not self.sale.lines or not self._let_go():
            return
        self._undo = self._basket()
        if self._line is not None:
            self._reset_weighing()
        self.sale.lines.clear()
        self._basket_qty_cache = None
        self._checkout = uuid4().hex  # a reversal recorded so far belongs to this customer, not the next
        self.sale.discount, self._discounting, self._discount_line = None, "", None
        self._allowed = set()
        self._emit(dirty=("cart", "sell", "entry_view", "discount", "parked"))

    def _basket_before_discount(self, index: int) -> tuple[list[Line], Discount | None] | None:
        """What Undo may bring back. Never a price that an admin set and that has been taken off since."""
        return None if self.sale.lines[index].discount_kind == "override" else self._basket()

    def _basket(self) -> tuple[list[Line], Discount | None]:
        return [replace(line) for line in self.sale.lines], self.sale.discount

    @Slot()
    def undo(self) -> None:
        if self._undo is not None and self._can_edit():
            (self.sale.lines, self.sale.discount), self._undo = self._undo, None
            self._basket_qty_cache = None
            if self._line is not None:  # its position in the old list means nothing now
                self._reset_weighing()
            if self._discount_line is not None:
                self._discounting, self._discount_line, self._entry = "", None, ""
            self._emit(dirty=("cart", "sell", "entry_view", "discount"))

    # ----- parked carts -----

    def _can_hold(self) -> bool:
        busy = self._weigh or self._line is not None or self._custom
        return self._can_edit() and self.sale.can_park and not busy

    def _let_go(self) -> bool:
        """The basket is being cleared, so the parked cart it came from goes too."""
        active = self._active
        if active is not None:
            if not self._save(lambda: self.till.discard_parked(active)):
                return False
            self._active = None
        return True

    def _show_sale(self, sale: Sale, checkout: str, active: int | None, owner: str) -> None:
        """Put another basket on the sale screen, with nothing left over from the last one."""
        self._owner = owner
        self.sale, self._recorded, self._checkout, self._active = sale, False, checkout, active
        self._basket_qty_cache = None
        self._allowed, self._ask, self._undo, self._cart_back = set(), None, None, 0
        self._reset_weighing()
        self._discounting, self._discount_line = "", None
        self._custom, self._custom_label, self._custom_tax = False, "", ""
        self._parked_open, self._confirm_discard = False, None
        self._notice, self._short = [], set()
        self._unsaved, self._kept, self._restored, self._settling = None, True, False, ""

    @Slot()
    def holdCart(self) -> None:
        """Set the unpaid basket aside in one tap and start an empty one."""
        if self._can_hold():
            self._emit(
                self._park(self._clerk),
                dirty=("sell", "cart", "parked", "entry_view", "discount", "custom", "close"),
            )

    def _park(self, clerk: str) -> str:
        """Hold the basket on screen for this clerk and put an empty one there. Returns what to say."""
        try:
            held = self.till.park(clerk, self.sale, self._checkout, self._active)
        except SaveFailed as error:
            return f"Not held: {error}"
        self._show_sale(self._new_sale(), uuid4().hex, None, clerk)
        return Good(f"Basket held as Hold #{held.id}.")

    @Slot()
    def toggleParked(self) -> None:
        if self._screen != "sell" or self._ask or self._notice:
            return
        self._parked_open = not self._parked_open
        self._confirm_discard = None
        if self._parked_open:
            self._reset_weighing()
            self._discounting, self._discount_line = "", None
            self._custom, self._custom_label, self._custom_tax = False, "", ""
            self._parked_page = 0
        self._emit(dirty=("parked", "entry_view", "discount", "custom", "cart"))

    @Slot()
    def closeParked(self) -> None:
        self._parked_open, self._confirm_discard = False, None
        self._emit(dirty=("parked",))

    @Slot(int)
    def turnParked(self, by: int) -> None:
        last = self._parked_pages() - 1
        self._parked_page = max(0, min(self._parked_page + by, last))
        self._confirm_discard = None
        self._emit(dirty=("parked",))

    @Slot(int)
    def resumeParked(self, parked_id: int) -> None:
        """Bring a parked basket back, holding the one on screen first."""
        if self._screen != "sell" or self._ask or self._notice:
            return
        if self.sale.frozen:
            self._emit("Finish or reverse the current payment first.")
            return
        try:
            if what := self.till.resume_needs_admin(parked_id, self._clerk):
                self._resuming = parked_id
                clerk = self.till.parked_cart(parked_id).clerk
                self._ask_admin("resume", f"An admin allowed {clerk} {what} on this basket.")
                return
            _, message = self._resume(parked_id, "")
        except (SaveFailed, ValueError) as error:
            message = f"Not resumed: {error}"
        self._emit(message, dirty=("sell", "cart", "parked", "entry_view", "discount", "custom", "close"))

    def _resume(self, parked_id: int, code: str) -> tuple[Attempt, str]:
        current = (self.sale, self._checkout, self._active) if self.sale.lines else None
        resumed, attempt, problem = self.till.resume(parked_id, self._clerk, current, code, self.now())
        if resumed is None:
            return attempt, problem
        cart = resumed.cart
        sale = self._new_sale()
        for line in cart.lines:
            product = self.products.get(line.product.key)
            if product is not None and not line.custom:
                line = replace(line, product=replace(line.product, stock=product.stock, hidden=product.hidden))
            sale.lines.append(line)
        sale.discount = cart.discount
        self._show_sale(sale, cart.checkout, cart.id, self._clerk)
        (self._notice, self._short), self._notice_page = self._resume_notes(resumed), 0
        if resumed.held:
            moved = f"The basket that was here is now Hold #{resumed.held.id}."
            if self._notice:
                self._notice.insert(0, moved)
            else:
                problem = f"{moved} {problem}" if problem else Good(moved)
        return attempt, problem

    def _resume_notes(self, resumed: Resumed) -> tuple[list[str], set[str]]:
        """What the clerk should know about a basket that comes back, and the items past their count.

        What needs an answer or a check comes first, since a long list has more than one page.
        """
        first = []
        if resumed.cart.resumed:
            first.append("The till closed before this sale was finished. Check whether money was taken for it.")
        notes = [f"Taken off, because the code has gone or changed: {gone}." for gone in resumed.gone]
        if resumed.staff_discounts_cleared:
            notes.append(STAFF_DISCOUNTS_CLEARED)
        notes += self._take_marks()
        short: set[str] = set()

        def price(product: Product) -> str:
            return money(product.price) + (f" / {product.unit}" if product.weighed else "")

        for line in self.sale.lines:
            name, now = line.product.name, None if line.custom else self.products.get(line.product.key)
            if not line.custom and (now is None or now.hidden):
                notes.append(f"{name} has been removed from the catalogue.")
            sold_alike = now is not None and now.counted_like(line.product.weighed, line.product.unit)
            if now is not None and not sold_alike:
                how = f"by the {now.unit}" if now.weighed else "by the piece"
                uncounted = "" if now.stock is None else " Its stock count will not change."
                notes.append(f"{name} is sold {how} now. This basket keeps {price(line.product)}.{uncounted}")
            elif now is not None and price(now) != price(line.product):
                notes.append(f"{name} is {price(now)} now. This basket keeps {price(line.product)}.")
            rate = self.tax.rate_for(now.tax if now else line.product.tax)
            if (line.tax_points, line.tax_included) != ((rate.points, self.tax.included) if rate else (0, False)):
                old = _percent(line.tax_points) + (" included" if line.tax_included else " added")
                notes.append(
                    f"The tax on {name} has changed. This basket keeps {old if line.tax_points else 'no tax'}."
                )
            if now is None or not sold_alike or now.stock is None or now.key in short:
                continue
            wanted = self.sale.in_basket(now.key, now)
            if wanted > now.stock:
                short.add(now.key)
                left = quantity_text(max(now.stock, 0))
                first.append(f"Not enough {name}: {quantity_text(wanted)} in this basket, {left} left.")
        return list(dict.fromkeys(first + notes)), short

    def _take_marks(self) -> list[str]:
        """Before any payment, let each method for marked products pay for what is marked for it now. Returns what changed."""
        if self.sale.frozen:
            return []
        methods = self.till.for_marked
        changed: dict[tuple[str, bool], dict[str, None]] = {(key, ok): {} for key in methods for ok in (False, True)}
        for index, line in enumerate(self.sale.lines):
            now = None if line.custom else self.products.get(line.product.key)
            if now is not None and now.eligible != line.product.eligible:
                for key in methods.keys() & (now.eligible ^ line.product.eligible):
                    changed[key, key in now.eligible][line.product.name] = None
                marked = replace(line.product, eligible=now.eligible)
                self.sale.lines[index] = replace(line, product=marked)
        notes = []
        for (key, ok), found in changed.items():
            names = list(found)
            if names:
                more = f" and {len(names) - 2} more" if len(names) > 2 else ""
                can = "can now" if ok else "can no longer"
                notes.append(f"{methods[key]} {can} pay for {', '.join(names[:2])}{more}.")
        return notes

    @Slot(int)
    def turnNotice(self, by: int) -> None:
        self._notice_page = max(0, min(self._notice_page + by, self._notice_pages() - 1))
        self._emit(dirty=("parked",))

    @Slot(bool)
    def answerNotice(self, go_on: bool) -> None:
        """Go on with the resumed basket, or hold it again."""
        if not self._notice:
            return
        if go_on:
            self._allowed |= self._short
        self._notice, self._short = [], set()
        if go_on:
            self._emit(dirty=("parked", "cart"))
        else:
            self.holdCart()

    @Slot(int)
    def askDiscardParked(self, parked_id: int) -> None:
        if self._parked_open:
            self._confirm_discard = parked_id
            self._emit(dirty=("parked",))

    @Slot()
    def cancelDiscardParked(self) -> None:
        self._confirm_discard = None
        self._emit(dirty=("parked",))

    @Slot(int)
    def confirmDiscardParked(self, parked_id: int) -> None:
        if self._confirm_discard != parked_id:
            return
        if self._save(lambda: self.till.discard_parked(parked_id)):
            self._confirm_discard = None
            self._parked_page = min(self._parked_page, self._parked_pages() - 1)
            self._emit(dirty=("parked", "close"))

    @Slot(int)
    def editParkedNote(self, parked_id: int) -> None:
        cart = next((c for c in self.till.parked if c.id == parked_id), None)
        if cart is None:
            return
        self._note_for = parked_id
        self._confirm_discard = None
        self._naming = Naming("note", cart.note)
        self._emit(dirty=("naming", "parked"))

    # ----- paying -----

    def _split(self) -> int:
        typed = self._typed_cents()
        return min(typed, self.sale.due) if typed else self.sale.due

    def _keep(self) -> str:
        """Save the payments of the sale on screen for a restart. Returns what went wrong."""
        try:
            self.till.save_pending(self._checkout, self._seller, self.sale, self._active)
        except SaveFailed as error:
            return str(error)
        return ""

    def _pay_step(self, change: Callable[[], object]) -> str:
        """Change the payments and save them, or do neither. Returns what went wrong.

        The payment that completes the sale is left to the sale itself, which is saved next.
        """
        sale = self.sale
        before = (list(sale.payments), sale.pending, sale.rounding, sale.expected)
        change()
        problem = "" if sale.complete else self._keep()
        if problem:
            sale.payments, sale.pending, sale.rounding, sale.expected = before
        return problem

    @Slot(str)
    def payMode(self, mode: str) -> None:
        if self.sale.pending:
            self._emit("Settle the card payment first.")
            return
        if mode == "card":
            if self._pay != "others":
                self._entry = ""
            self.startCard()
            return
        if mode not in ("cash", "others"):
            return
        self._pay = mode
        self._staged_card, self._reversing, self._entry = "", False, ""  # an amount is typed for one mode alone
        self._reset_paying()
        self._emit(dirty=("pay",))

    @Slot()
    def startReverse(self) -> None:
        if self._reversing or not self.sale.reversible:
            return
        self._reversing, self._staged_card, self._entry = True, "", ""
        self._reversal, self._voided, self._reversal_page = uuid4().hex, set(), 0
        self._emit(dirty=("pay",))

    @Slot(int)
    def turnReversal(self, by: int) -> None:
        last = max(len(self.sale.payments) - 1, 0) // REVERSAL_ROWS
        self._reversal_page = max(0, min(self._reversal_page + by, last))
        self._emit(dirty=("pay",))

    @Slot(int)
    def toggleVoided(self, index: int) -> None:
        """The clerk says this card payment was voided on the terminal, or takes that back."""
        if not self._reversing or not 0 <= index < len(self.sale.payments):
            return
        if self.sale.payments[index].method in CARDS:
            self._voided ^= {index}
            self._emit(dirty=("pay",))

    @Slot()
    def cancelReverse(self) -> None:
        if self._reversing:
            self._reversing = False
            self._emit(dirty=("pay",))

    @Slot()
    def confirmReverse(self) -> None:
        """Ask for the admin passcode. Nothing changes until the till has checked it."""
        if self._reversing and self.sale.reversible and self._reversal_view()["ready"]:
            self._ask_admin("reverse")

    def _reversed(self, payments: list[Payment], problem: str) -> None:
        """The till has recorded the reversal and taken the payments off the sale."""
        cash_back = any(p.cash for p in payments)
        if cash_back:
            self._drawer_activity += 1
        self._reversing, self._staged_card, self._entry = False, "", ""
        self._pay, self._undo, self._screen = "cash", None, "sell" if self._clerk else "start"
        self._restored, self._settling = False, ""
        done = "Payments reversed. The basket is unlocked."
        key = "Open the drawer with its key." if cash_back and not self.till.has_drawer else ""
        details = "\n".join(filter(None, (key, problem)))
        message = f"{done}\n{details}" if details else done
        self._emit(
            message if problem else Good(message),
            dirty=("lock", "pay", "cart", "sell", "parked", "close", "unfinished"),
        )

    @Slot(int)
    def quickCash(self, cents: int) -> None:
        value = cents or self.sale.cash_due
        self._entry = f"{value // 100}.{value % 100:02d}"
        self._reversing = False
        self._emit(dirty=("pay",))

    @Slot()
    def acceptCash(self) -> None:
        if not self._pay_view()["canAccept"]:
            return
        self._reversing, self._staged_card = False, ""
        if self.sale.total == 0:  # discounted to nothing: saved with no payment
            self._finish_or_stay(0)
            return
        received = self._typed_cents() or 0
        problem = self._pay_step(lambda: self.sale.pay_cash(received))
        if problem:
            self._emit(f"Cash not recorded. Hand it back or try again: {problem}")
            return
        payment = self.sale.payments[-1]
        if payment.applied:
            self._drawer_activity += 1
        self._entry = ""
        self._finish_or_stay(payment.change)

    @Slot(str)
    def cardResult(self, result: str) -> None:
        if self.sale.pending is None:
            return
        if result in ("approved", "declined"):
            problem = self._pay_step(lambda: self.sale.settle_card(result == "approved"))
            if problem:
                self._emit(f"Not recorded, so the payment stays pending. Try again: {problem}")
                return
        if result == "approved":
            self._pay, self._entry, self._staged_card, self._reversing = "cash", "", "", False
            self._finish_or_stay(0)
        elif result == "declined":
            self._pay, self._entry, self._staged_card, self._reversing = "cash", "", "", False
            self._emit(" ".join(["Not approved. Nothing was taken.", *self._take_marks()]), dirty=("pay", "cart"))
        else:
            self._emit("Check the terminal's record before going on. This payment stays pending.")

    # ----- devices -----

    def _open_devices(self) -> None:
        """Set up the printer, drawer and scale as the settings say, letting go of the ones before."""
        assert self.hardware is not None
        self._close_devices()
        self._devices = self.hardware.open(self.till.devices)
        self.printer, self.scale = self._devices.printer, self._devices.scale
        self.till.use_drawer(self._devices.drawer)

    def close(self) -> None:
        """Revoke agent access and give the ports back."""
        self._agent_poll.stop()
        if self._agent is not None:
            try:
                self._agent.desk.reset(wait=True)  # gives up after a while, so the till can still close
            except (OSError, ValueError) as error:
                logging.getLogger(__name__).warning("Could not clear the agent exchange: %s", error)
        self._close_devices()

    def _close_devices(self) -> None:
        if self._devices is not None:
            self._devices.close()
            self._devices = None

    def _scale_line(self) -> str:
        if self.scale is None:
            return "No scale chosen."
        reading = self.scale.read()
        if reading is None:
            status = getattr(self.scale, "status", None)
            return status().message if status else "Nothing heard from the scale."
        return scale_line(reading)

    @Property(str, notify=weighingChanged)
    def scaleLine(self) -> str:
        return self._scale_line() if self._screen == "devices" else ""

    def _set_devices(self, **changes: Any) -> None:
        if not (self._elevated and self._screen == "devices"):
            return
        before = self.till.devices
        settings = replace(before, **changes)
        printer_changed = (settings.printer, settings.columns) != (before.printer, before.columns)
        if self._save(lambda: self.till.set_devices(settings)):
            if printer_changed:
                self._test_print = None
            self._open_devices()
            self._emit(dirty=("devices",))

    @Slot()
    def nextPrinter(self) -> None:
        self._set_devices(printer=after(self.till.devices.printer, ["", *self._found_printers]))

    @Slot()
    def togglePaper(self) -> None:
        self._set_devices(columns=after(self.till.devices.columns, PAPER_COLUMNS))

    @Slot()
    def toggleDrawerPluggedIn(self) -> None:
        self._set_devices(drawer=not self.till.devices.drawer)

    @Slot()
    def nextScalePort(self) -> None:
        self._set_devices(scale_port=after(self.till.devices.scale_port, ["", *self._found_ports]))

    @Slot()
    def nextScaleSpeed(self) -> None:
        self._set_devices(scale_baud=after(self.till.devices.scale_baud, SCALE_SPEEDS))

    @Slot()
    def toggleWeightUnit(self) -> None:
        if not (self._elevated and self._screen == "devices"):
            return
        changed = replace(self.till.weigh, unit=after(self.till.weigh.unit, ("kg", "lb")))
        if self._save(lambda: self.till.set_weigh(changed)):
            self._emit(dirty=("devices",))

    @Slot()
    def testPrinter(self) -> None:
        printer = self.printer
        if not (self._elevated and self._screen == "devices") or printer is None:
            return

        request = self._test_print = object()

        def done(_result: Any, error: Exception | None) -> None:
            if self._test_print is not request:
                return
            self._test_print = None
            if error is None:
                self._emit(Good("Sent to the printer. Check the paper."))
            else:
                self._emit(str(error) if isinstance(error, DeviceError) else "The test slip did not print.")

        self._emit()
        self._run_off_thread(lambda: self._send_receipt(printer, TEST_SLIP), done)

    # ----- scanner, receipt printer -----

    def _scan_active(self) -> bool:
        """Whether a scan adds to the basket. No other screen, panel or field ever gets one."""
        return (
            self._can_edit()
            and self._lock is None
            and self._naming is None
            and self._drawer_action is None
            and self._weigh is None
            and self._line is None
            and not self._discounting
            and not self._custom
            and not self._parked_open
        )

    def _scanner_problem(self) -> str:
        """Empty for a till with no scanner, which is a normal way to sell."""
        if self.scanner is None:
            return ""
        status = self.scanner.status()
        return "" if status.connected else status.message or "Barcode scanner is unplugged. Tap items to sell."

    def _on_scan(self, code: str) -> None:
        """Add what was scanned, or say why it was not."""
        if self._naming and self._naming.purpose == "barcode" and self._elevated and not self._lock:
            self._naming.text, self._naming.message = code, self._code_taken(code)  # saved only by OK
            self._emit(dirty=("naming",))
            return
        if not self._scan_active():
            if self._screen == "sell":
                first = "finish this first"
            elif self._screen == "saved":
                first = "tap New sale"
            else:
                first = "finish this sale first" if self.sale.frozen else "go back to the sale"
            if self._screen in ("sell", "pay", "saved") and not (self._lock or self._naming or self._drawer_action):
                self._emit(f"Not added: {first}, then scan again.")
            return
        product = scanned(self.products.values(), code)
        if product is None:
            self._unknown_code = code
            self._emit(f"No product has the barcode {code[:20]}. Nothing was added.", dirty=("sell",))
        else:
            self.tap(product.key)

    def _receipt_lines(self) -> list[str]:
        """Each line of the sale on screen as the customer pays it."""
        return [
            format_receipt_line(
                ReceiptLine(
                    name=line.product.name,
                    unit=line.product.unit if line.product.weighed else "",
                    quantity=line.quantity,
                    gross_weight=line.gross_weight,
                    tare_weight=line.tare_weight,
                    tare_source=line.tare_source,
                    typed_weight=line.typed_weight,
                    total_cents=line.gross,
                )
            )
            for line in self.sale.priced()
        ]

    def _receipt(self, number: int, lines: list[str], change: int) -> tuple[str, ...]:
        """The whole receipt for the sale on screen, for the printer."""
        sale = self.sale
        when = datetime.fromtimestamp(self.now()).strftime("%Y-%m-%d %H:%M")
        receipt = ["TRIAL: not a real sale"] if self.hardware is not None else []
        receipt += [demo.SHOP, f"Receipt #{number}  \u00b7  {self._seller}", when, *lines]
        if (saved := sale.shelf_total - sale.subtotal + sale.discount_total) > 0:
            receipt.append(f"Discounts, taken off above  {money(saved)}")
        receipt.append(f"Total  {money(sale.total)}")
        if sale.tax_total:
            receipt.append(f"Tax, included above  {money(sale.tax_total)}")
        if sale.rounding:
            receipt.append(f"Cash rounding  {money(sale.rounding)}")
        for payment in sale.payments:
            name = self._method_name(payment.method)
            if payment.method == INVOICE:
                name = f"Invoice to {payment.customer}, not paid yet"
            receipt.append(f"{name}  {money(payment.received or payment.applied)}")
            if payment.note:
                receipt.append(payment.note)
        if change:
            receipt.append(f"Change  {money(change)}")
        return tuple(receipt)

    def _send_receipt(self, printer: ReceiptPrinter, lines: tuple[str, ...], *, reprint: bool = False) -> None:
        if not isinstance(printer, EscposPrinter):
            self._printer_call.call(lambda: printer.print_receipt(lines, reprint=reprint))
            return
        deadline = monotonic() + PRINTER_WAIT
        try:
            self._printer_call.call(
                lambda: printer.print_receipt(lines, reprint=reprint, deadline=deadline), deadline=deadline
            )
        except DeviceError as error:
            if error.code == "timeout":
                raise DeviceError(
                    "The printer did not answer. Check the printer and its queue before retrying.",
                    code="printer_status_unknown",
                ) from error
            raise

    def _print(self, reprint: bool) -> None:
        """Print the last receipt away from the screen thread. The sale is saved whatever happens."""
        printer, receipt, number = self.printer, self._last_receipt, self._saved["receipt"]
        if printer is None:
            return
        self._saved = {**self._saved, "printing": True, "printerAlert": "", "reprintStatus": ""}

        def done(_: Any, error: Exception | None) -> None:
            problem = code = ""
            if error is not None:
                code = error.code if isinstance(error, DeviceError) else type(error).__name__
                logging.getLogger(__name__).warning("the receipt did not print: %s", code)
                problem = f"{error} The sale is saved." if isinstance(error, DeviceError) else PRINTER_FAILED
            if self._saved.get("receipt") == number:
                printed = "" if problem or not reprint else "Receipt reprinted."
                self._saved = {**self._saved, "printing": False, "printerAlert": problem, "reprintStatus": printed}
                self._emit(self._message, dirty=("saved",))
            elif problem and self._scan_active() and not self._message:
                if code in ("printer_status_unknown", "printer_cancel_unconfirmed"):
                    self._emit(f"Receipt {number} unconfirmed. Check the printer and its queue.")
                else:
                    self._emit(f"The receipt for sale {number} did not print. The sale is saved.")

        self._run_off_thread(lambda: self._send_receipt(printer, receipt, reprint=reprint), done)

    def _finish_or_stay(self, change: int) -> None:
        if not self.sale.complete:
            self._emit(dirty=("pay", "cart", "close"))
            return
        try:
            number = self.till.complete(self._checkout, self._seller, self.sale, self._active)
        except SaveFailed as error:  # the paid sale stays on screen, and its payments are kept for a restart
            self._unsaved, self._kept = change, self.sale.frozen and not self._keep()
            self._emit(f"Not saved: {error}", dirty=("pay", "cart", "unfinished"))
            return
        self._catalog_version += 1
        self._unsaved, self._recorded, self._active, self._restored = None, True, None, False
        lines = self._receipt_lines()
        self._last_receipt = self._receipt(number, lines, change)
        more = len(lines) - RECEIPT_ROWS
        bill = self.sale.invoice
        self._saved = {
            "receipt": str(number),
            "total": money(self.sale.total),
            "change": money(change),
            "invoice": f"{money(bill.applied)} on an invoice to {bill.customer}, not paid yet" if bill else "",
            "lines": lines[:RECEIPT_ROWS],
            "more": f"and {more} more {'line' if more == 1 else 'lines'}" if more > 0 else "",
            "drawerAlert": self.till.open_for_sale(number),  # before the receipt: the clerk owes change
            "printerAlert": "",
            "reprintStatus": "",
            "printing": False,
            "canReprint": self.printer is not None,
            "simulated": "Demo: the printer and drawer are simulated, so nothing prints or opens."
            if self._simulated
            else "",
        }
        self._print(reprint=False)
        self._screen = "saved"
        self._emit(dirty=("saved", "pay", "cart", "sell", "parked", "admin", "close", "refund", "unfinished"))

    @Slot()
    def reprintReceipt(self) -> None:
        """Print another copy, marked as one. The drawer stays shut and nothing is recorded."""
        if self._screen == "saved" and self.printer is not None and not self._saved["printing"]:
            self._print(reprint=True)
            self._emit(dirty=("saved",))

    @Slot()
    def saveAgain(self) -> None:
        if self._unsaved is not None:
            self._finish_or_stay(self._unsaved)

    @Slot()
    def newSale(self) -> None:
        if self.sale.frozen and not self._recorded:
            return  # money has been taken for the sale on screen
        self._last_receipt, self._saved = (), {}
        self._show_sale(self._new_sale(), uuid4().hex, None, self._clerk)
        self._screen = "sell" if self._clerk else "start"  # nobody is signed in after an admin settled a checkout
        self._staged_card, self._reversing, self._note_for = "", False, None
        self._emit(dirty=("sell", "cart", "entry_view", "discount", "custom", "parked", "pay", "unfinished"))

    # ----- agent connector -----

    @Slot()
    def pollAgent(self) -> None:
        if self._agent is None:
            return
        old_error, changed = self._agent_error, False
        try:
            if self._agent_reset_needed:
                with suppress(ExchangeBusy):  # access is revoked; refresh() clears the files later
                    self._agent.desk.reset()
                self._agent_reset_needed = False
            changed = self._agent.desk.refresh()
            self._agent_error = self._agent.desk.problem
        except (ValueError, OSError, SaveFailed) as error:
            self._agent_error = str(error)
        if changed or old_error != self._agent_error:
            self._caches["agent"] = None
            current_agent_pending = len(self._agent.desk.proposals)
            if current_agent_pending != self._emitted_agent_pending:
                self._emitted_agent_pending = current_agent_pending
                self.agentPendingChanged.emit()
            if self._agent_error != self._emitted_agent_error:
                self._emitted_agent_error = self._agent_error
                self.agentErrorChanged.emit()
            if self._screen == "agent":
                self.agentChanged.emit()
            self.changed.emit()  # an agent cannot extend the administrator's idle timer

    def _agent_admin(self) -> AgentReview | None:
        if self._screen == "agent" and self._elevated and not self._lock and not self._agent_reset_needed:
            return self._agent
        return None

    @Slot()
    def toggleAgent(self) -> None:
        panel = self._agent_admin()
        if panel is None:
            return
        try:
            if panel.desk.epoch:
                self._agent_reset_needed = True
                self.pollAgent()
                if not panel.desk.epoch:
                    later = " Cleanup is pending." if panel.desk.cleanup_pending else ""
                    self._emit(Good(f"Agent access is off.{later}"), dirty=("agent",))
            else:
                panel.desk.enable()
                self._emit(Good("Agent access is on."), dirty=("agent",))
        except (ValueError, OSError, SaveFailed) as error:
            self._emit(f"Could not change agent access: {error}", dirty=("agent",))

    @Slot()
    def askAgentPictures(self) -> None:
        panel = self._agent_admin()
        if panel is None or not panel.desk.epoch:
            return
        try:
            panel.desk.ask()
            self._emit(Good(f"Asked for pictures for {len(panel.desk.requested)} products."), dirty=("agent",))
        except (ValueError, OSError, SaveFailed) as error:
            self._emit(f"Could not request pictures: {error}", dirty=("agent",))

    @Slot(int)
    def turnAgent(self, step: int) -> None:
        panel = self._agent_admin()
        if panel is not None:
            panel.turn(step)
            self._emit(dirty=("agent",))

    @Slot(str, bool)
    def reviewAgentProposal(self, ticket: str, approve: bool) -> None:
        panel = self._agent_admin()
        if panel is not None and (item := panel.reviewed(ticket)) is not None:
            self._authorize_agent_decision([item], approve)

    @Slot()
    def approveAgentPictures(self) -> None:
        panel = self._agent_admin()
        if panel is not None:
            pictures = [item for item in panel.desk.proposals.values() if item.kind == "picture"]
            if pictures:
                self._authorize_agent_decision(pictures, True)

    def _authorize_agent_decision(self, items: list[Proposal], approve: bool) -> None:
        action = "Approve" if approve else "Reject"
        if len(items) == 1:
            item = items[0]
            product = self.products.get(item.product_key)
            name = product.name if product else str(item.fields.get("name", "unavailable product"))
            kind = {"picture": "picture for", "change": "changes to", "product": "new product"}[item.kind]
            target = f"{kind} {name}"
        else:
            target = f"{len(items)} picture proposals"
        self._ask_admin("agent", f"{action} {target}.", act=lambda actor: self._decide_agent(items, approve, actor))

    def _decide_agent(self, items: list[Proposal], approve: bool, actor: str) -> None:
        panel = self._agent_admin()
        if panel is None:
            return
        try:
            count, problems = panel.desk.decide(items, approve, actor, decode_picture)
        except (ValueError, OSError, SaveFailed) as error:
            self.pollAgent()
            self._emit(f"Could not finish the review: {error}", dirty=("agent",))
            return
        if approve and count:
            self._catalog_version += 1
        self.pollAgent()
        action = "Approved" if approve else "Rejected"
        if problems:
            self._emit(f"{action} {count}. {problems[0]}", dirty=("agent", "admin", "sell"))
        else:
            self._emit(Good(f"{action} {count} proposal(s)."), dirty=("agent", "admin", "sell"))

    # ----- admin, refund, close -----

    @Slot(str)
    def pick(self, key: str) -> None:
        self._admin, self._pricing, self._editing_tare, self._entry = key, False, False, ""
        self._attach_picked = bool(self._attaching)
        self._new_name, self._new_barcode, self._receiving = "", "", False
        self._correcting, self._correction_reason = False, ""
        self._emit(dirty=("admin",))

    @Slot(int)
    def turnAdmin(self, by: int) -> None:
        last = (len(self.products) - 1) // ADMIN_ROWS
        self._admin_page = max(0, min(self._admin_page + by, last))
        self._emit(dirty=("admin",))

    @Slot()
    def editPrice(self) -> None:
        self._pricing, self._editing_tare, self._receiving, self._correcting, self._entry = (
            True,
            False,
            False,
            False,
            "",
        )
        self._emit(dirty=("admin",))

    @Slot()
    def editBarcode(self) -> None:
        if self._elevated and self._screen == "admin":
            self._naming = Naming("barcode", self.products[self._admin].barcode)
            self._emit(dirty=("naming",))

    @Slot()
    def editTare(self) -> None:
        if self._elevated and self.products[self._admin].weighed:
            self._editing_tare, self._pricing, self._receiving, self._correcting = True, False, False, False
            self._entry, self._new_name, self._new_barcode, self._correction_reason = "", "", "", ""
            self._emit(dirty=("admin",))

    @Slot()
    def saveTare(self) -> None:
        if not self._elevated or not self._editing_tare:
            return
        try:
            tare = parse_decimal(self._entry, 3)
        except ValueError:
            return
        changed = replace(self.products[self._admin], tare=tare)
        if self._save(lambda: self.till.put_product(changed)):
            self._catalog_version += 1
            self._editing_tare, self._entry = False, ""
            self._emit(dirty=("admin", "sell"))

    @Slot()
    def savePrice(self) -> None:
        typed = self._typed_cents()
        if not self._elevated or not self._pricing or not typed:
            return
        if self._new_name:
            category = self._tab if self._tab != FAVOURITES else next(iter(self._categories()), "Food")
            changed = Product(uuid4().hex[:8], self._new_name, typed, category, barcode=self._new_barcode)
        else:
            changed = replace(self.products[self._admin], price=typed)
        if self._save(lambda: self.till.put_product(changed, actor=self._admin_actor)):
            self._catalog_version += 1
            self._admin, self._new_name, self._new_barcode = changed.key, "", ""
            self._admin_page = list(self.products).index(changed.key) // ADMIN_ROWS
            self._pricing, self._entry = False, ""
            self._emit(dirty=("admin", "sell"))

    @Slot()
    def cycleTax(self) -> None:
        """Default, then no tax, then each rate in turn."""
        if not self._elevated:
            return
        p = self.products[self._admin]
        choices = ["", NO_TAX, *(r.key for r in self.tax.rates)]
        changed = replace(p, tax=choices[(choices.index(p.tax) + 1) % len(choices)])
        if self._save(lambda: self.till.put_product(changed)):
            self._catalog_version += 1
            self._emit(dirty=("admin", "sell"))

    # ----- product names and details -----

    @Slot()
    def newProduct(self) -> None:
        if self._elevated and self._screen == "admin":
            self._naming = Naming("new")
            self._pricing, self._editing_tare, self._receiving, self._correcting = False, False, False, False
            self._entry, self._new_name, self._new_barcode, self._correction_reason = "", "", "", ""
            self._marking = False
            self._emit(dirty=("naming", "admin"))

    @Slot()
    def renameProduct(self) -> None:
        if self._elevated and self._screen == "admin":
            self._naming = Naming("rename", self.products[self._admin].name)
            self._emit(dirty=("naming",))

    @Slot(str)
    def nameKey(self, key: str) -> None:
        naming = self._naming
        if naming and len(key) == 1 and key in NAME_KEYS and len(naming.text) < NAME_LENGTH:
            naming.text += key.upper() if self._naming_view()["upper"] else key
            naming.shift, naming.message = False, ""
            self._emit(dirty=("naming",))

    @Slot()
    def nameBack(self) -> None:
        if self._naming:
            self._naming.text, self._naming.message = self._naming.text[:-1], ""
            self._emit(dirty=("naming",))

    @Slot()
    def nameShift(self) -> None:
        if self._naming:
            self._naming.shift = not self._naming.shift
            self._emit(dirty=("naming",))

    @Slot()
    def nameCancel(self) -> None:
        self._naming, self._note_for, self._new_barcode = None, None, ""
        self._emit(dirty=("naming",))

    @Slot()
    def nameOk(self) -> None:
        naming = self._naming
        if naming is None:
            return
        name = " ".join(naming.text.split())
        if naming.done:
            naming.message = naming.done(name)
            if not naming.message:
                self._naming = None
            self._emit(dirty=("naming", "payouts", "reports", "invoices", "methods", "pay"))
            return
        if naming.purpose == "custom":
            self._custom_label = name
            self._naming = None
            self._emit(dirty=("naming", "custom"))
            return
        if naming.purpose == "search":
            self._naming = None
            self._search_for(name)
            self._emit(dirty=("naming", "sell"))
            return
        if naming.purpose == "drawer_reason":
            if self._drawer_action is None:
                self._naming = None
            elif not name:
                naming.message = "Type a reason."
            else:
                self._drawer_action.reason = name
                self._drawer_action.message = ""
                self._naming = None
            self._emit(dirty=("naming", "drawer"))
            return
        if naming.purpose == "note":
            parked_id = self._note_for
            if parked_id is None:
                self._naming = None
                self._emit(dirty=("naming",))
                return
            if self._save(lambda: self.till.set_parked_note(parked_id, name)):
                self._naming, self._note_for = None, None
            else:
                naming.message = self._message
            self._emit(dirty=("naming", "parked"))
            return
        if not self._elevated:
            return
        if naming.purpose == "barcode":
            barcode = naming.text.strip()
            if taken := self._code_taken(barcode):
                naming.message = taken
                self._emit(dirty=("naming",))
                return
            changed = replace(self.products[self._admin], barcode=barcode)
            if self._save(lambda: self.till.put_product(changed)):
                self._catalog_version += 1
                self._naming = None
            else:
                naming.message = self._message
            self._emit(dirty=("naming", "admin", "sell"))
            return
        if naming.purpose == "correction_reason":
            if not name:
                naming.message = "Type a reason."
            else:
                self._correction_reason = name
                self._naming = None
            self._emit(dirty=("naming", "admin"))
            return
        if not name:
            naming.message = "Type a name."
        elif any(p.name.casefold() == name.casefold() and (naming.purpose == "new" or p.key != self._admin)
                 for p in self.products.values()):  # fmt: skip
            naming.message = f"There is already a product called {name}."
        elif naming.purpose == "new":
            self._naming, self._new_name, self._pricing, self._entry = None, name, True, ""
        else:
            changed = replace(self.products[self._admin], name=name)
            if self._save(lambda: self.till.put_product(changed)):
                self._catalog_version += 1
                self._naming = None
            else:
                naming.message = self._message
        self._emit(dirty=("naming", "admin", "sell"))

    def _change_product(self, **changes: object) -> None:
        if not self._elevated or self._screen != "admin":
            return
        changed = replace(self.products[self._admin], **changes)  # type: ignore[arg-type]
        if self._save(lambda: self.till.put_product(changed)):
            self._catalog_version += 1
            self._emit(dirty=("admin", "sell"))

    @Slot()
    def cycleCategory(self) -> None:
        """The next category that products have, hidden ones too.

        They keep their order and stay on offer when their last product moves on, so that going round finds each one.
        """
        found = (p.category for p in self.products.values() if p.category)
        self._known_categories = choices = list(dict.fromkeys([*self._known_categories, *found]))
        current = self.products[self._admin].category
        at = choices.index(current) + 1 if current in choices else 0
        if choices:
            self._change_product(category=choices[at % len(choices)])

    @Slot()
    def toggleWeighed(self) -> None:
        product = self.products[self._admin]
        if product.stock is not None:  # a count of pieces is not a count of kilograms
            self._emit("Turn Count stock off first, then count again in the new unit.")
            return
        self._change_product(
            weighed=not product.weighed,
            unit="" if product.weighed else self.till.weigh.unit,
            tare=0 if product.weighed else product.tare,
        )

    @Slot()
    def openMarks(self) -> None:
        """Say which vouchers may pay for this product: at once when there is one sort, or in a list of them."""
        methods = list(self.till.for_marked)
        if len(methods) == 1:
            self.markProduct(methods[0])
        elif methods and self._elevated and self._screen == "admin":
            self._marking = True
            self._emit(dirty=("admin",))

    @Slot()
    def closeMarks(self) -> None:
        self._marking = False
        self._emit(dirty=("admin",))

    @Slot(str)
    def markProduct(self, method: str) -> None:
        if method in self.till.for_marked:
            self._change_product(eligible=self.products[self._admin].eligible ^ {method})

    @Slot()
    def toggleHidden(self) -> None:
        self._change_product(hidden=not self.products[self._admin].hidden)

    @Slot()
    def startReceive(self) -> None:
        if self._elevated and self.products[self._admin].stock is not None:
            self._receiving, self._pricing, self._editing_tare, self._correcting = True, False, False, False
            self._entry, self._new_name, self._new_barcode, self._correction_reason = "", "", "", ""
            self._emit(dirty=("admin",))

    @Slot()
    def saveReceive(self) -> None:
        if not self._elevated or not self._receiving:
            return
        try:
            quantity = parse_decimal(self._entry, 3)
        except ValueError:
            return
        if quantity <= 0:
            self._emit("Type a quantity above zero.")
            return
        if quantity % ONE and not self.products[self._admin].weighed:
            self._emit("Receive whole items.")
            return
        if self._save(lambda: self.till.receive_stock(self._admin, quantity)):
            self._catalog_version += 1
            self._receiving, self._entry = False, ""
            self._emit(dirty=("admin", "sell"))

    @Slot()
    def startCorrection(self) -> None:
        if self._elevated and self.products[self._admin].stock is not None:
            self._correcting, self._receiving, self._pricing, self._editing_tare = True, False, False, False
            self._entry, self._new_name, self._new_barcode, self._correction_reason = "", "", "", ""
            self._emit(dirty=("admin",))

    @Slot(str)
    def setCorrectionReason(self, reason: str) -> None:
        if self._elevated and self._correcting:
            self._correction_reason = " ".join(reason.split())
            self._emit(dirty=("admin",))

    @Slot()
    def editCorrectionReason(self) -> None:
        if self._elevated and self._correcting:
            self._naming = Naming("correction_reason", self._correction_reason)
            self._emit(dirty=("naming",))

    @Slot()
    def saveCorrection(self) -> None:
        if not self._elevated or not self._correcting:
            return
        try:
            counted = parse_decimal(self._entry, 3)
        except ValueError:
            return
        product = self.products[self._admin]
        # Pieces are whole unless parts of one have already been sold.
        if counted % ONE and not product.weighed and not (product.stock or 0) % ONE:
            self._emit("Count whole items.")
            return
        reason = self._correction_reason
        if not reason:
            self._emit("Choose or type a reason.")
            return
        if self._save(lambda: self.till.correct_stock(self._admin, counted, reason)):
            self._catalog_version += 1
            self._correcting, self._correction_reason, self._entry = False, "", ""
            self._emit(dirty=("admin", "sell"))

    @Slot()
    def editStaffDiscountLimit(self) -> None:
        if self._elevated and self._screen == "settings":
            self._editing_staff_limit, self._entry, self._new_code, self._rate = True, "", None, None
            self._emit(dirty=("settings", "tax"))

    @Slot()
    def cancelStaffDiscountLimit(self) -> None:
        self._editing_staff_limit, self._entry = False, ""
        self._emit(dirty=("settings",))

    @Slot()
    def saveStaffDiscountLimit(self) -> None:
        if not (self._elevated and self._screen == "settings" and self._editing_staff_limit):
            return
        value = self._typed_cents()
        if value is None or not 0 <= value <= PERCENT_POINTS:
            self._emit("Type a percentage from 0 to 100.")
            return
        try:
            if self.sale.frozen and not self._recorded:
                raise ValueError("Finish or reverse the unfinished checkout first.")
            self.till.set_staff_discount_limit(value)
        except (SaveFailed, ValueError) as error:
            self._emit(f"Not saved: {error}")
            return
        self._editing_staff_limit, self._entry = False, ""
        self._emit(dirty=("settings", "discount"))

    # ----- discount codes -----

    @Slot()
    def startCode(self) -> None:
        if self._elevated and len(self.till.codes) < 4:
            self._new_code, self._by_amount, self._entry, self._rate = "", False, "", None
            self._emit(dirty=("settings", "tax"))

    @Slot()
    def cancelCode(self) -> None:
        self._new_code, self._entry = None, ""
        self._emit(dirty=("settings",))

    @Slot()
    def saveCode(self) -> None:
        if not self._elevated or self._new_code is None:
            return
        if not self._new_code:
            typed = self._entry
            if not (typed.isdigit() and 3 <= len(typed) <= 8):
                self._emit("Use 3 to 8 digits.")
                return
            self._new_code, self._entry = typed, ""
            self._emit(dirty=("settings",))
            return
        discount = self._typed_discount()
        if discount is None:
            self._emit("Type a percentage up to 100, or an amount.")
            return
        code = self._new_code
        saved = replace(discount, label=CODE + code)
        if self._save(lambda: self.till.put_code(code, saved)):
            self._new_code, self._entry = None, ""
            self._emit(dirty=("settings",))

    @Slot(str)
    def removeCode(self, code: str) -> None:
        if self._elevated and self._save(lambda: self.till.put_code(code, None)):
            self._emit(dirty=("settings",))

    # ----- tax settings -----

    def _set_tax(self, **changes: object) -> None:
        if not self._elevated:
            return
        settings = replace(self.tax, **changes)  # type: ignore[arg-type]
        if self._save(lambda: self.till.set_tax(settings)):
            self.sale.tax = self.tax  # lines already in the basket keep their rate
            self._emit(dirty=("tax", "admin", "cart"))

    @Slot()
    def toggleTax(self) -> None:
        self._set_tax(enabled=not self.tax.enabled)

    @Slot()
    def toggleTaxIncluded(self) -> None:
        self._set_tax(included=not self.tax.included)

    @Slot()
    def toggleManualWeightAdmin(self) -> None:
        if not self._elevated:
            return
        changed = replace(self.till.weigh, manual_weight_admin=not self.till.weigh.manual_weight_admin)
        if self._save(lambda: self.till.set_weigh(changed)):
            self._emit(dirty=("settings",))

    @Slot()
    def toggleManualTareAdmin(self) -> None:
        if not self._elevated:
            return
        changed = replace(self.till.weigh, manual_tare_admin=not self.till.weigh.manual_tare_admin)
        if self._save(lambda: self.till.set_weigh(changed)):
            self._emit(dirty=("settings",))

    @Slot(str)
    def defaultRate(self, key: str) -> None:
        self._set_tax(default=key)

    @Slot(str)
    def editRate(self, key: str) -> None:
        self._rate, self._rate_added, self._entry, self._new_code = key, False, "", None
        self._emit(dirty=("tax", "settings"))

    @Slot()
    def cancelRate(self) -> None:
        """Leave the rate as it was. One added just now goes again, unless it is the default already."""
        key, added = self._rate, self._rate_added
        self._rate, self._rate_added, self._entry = None, False, ""
        if added and key != self.tax.default:
            self._set_tax(rates=tuple(r for r in self.tax.rates if r.key != key))
        else:
            self._emit(dirty=("tax",))

    @Slot()
    def saveRate(self) -> None:
        typed = self._typed_cents()  # two decimals of a percent are hundredths of it
        if self._rate is None:
            return
        if typed is None or typed > 10000:
            self._emit("Type a percentage from 0 to 100, such as 7.25.")
            return
        key, self._rate, self._entry = self._rate, None, ""
        self._set_tax(rates=tuple(replace(r, points=typed) if r.key == key else r for r in self.tax.rates))

    @Slot()
    def addRate(self) -> None:
        if not self._elevated:
            return
        number = len(self.tax.rates) + 1
        if number > 5:
            return
        rate = TaxRate(f"rate{number}", f"Rate {number}", 0)
        self._rate, self._rate_added, self._entry, self._new_code = rate.key, True, "", None
        self._set_tax(rates=(*self.tax.rates, rate))

    @Slot()
    def toggleCounted(self) -> None:
        if not self._elevated:
            return
        p = self.products[self._admin]
        changed = replace(p, stock=0 if p.stock is None else None)
        if self._save(lambda: self.till.put_product(changed)):
            self._catalog_version += 1
            self._emit(dirty=("admin", "sell"))

    # ----- past sales and refunds -----

    def _desk_does(self, act: Callable[[], str | None], dirty: tuple[str, ...] = ("refund",)) -> None:
        """Run one action on the Sales screen, which needs the admin passcode."""
        if self._elevated and self._screen == "refund":
            self._emit(act() or "", dirty=dirty)

    @Slot(int)
    def refundTurn(self, by: int) -> None:
        self._desk_does(lambda: self._desk.turn(by))

    @Slot(int)
    def refundOpen(self, number: int) -> None:
        self._entry = ""
        self._desk_does(lambda: self._desk.open(number))

    @Slot()
    def refundOpenTyped(self) -> None:
        if self._entry.isdigit():
            self.refundOpen(int(self._entry))
        else:
            self._desk_does(lambda: "Type a whole receipt number.")

    @Slot()
    def refundBack(self) -> None:
        self._entry = ""
        self._desk_does(self._desk.leave_sale)

    @Slot(int, int)
    def refundStep(self, row: int, by: int) -> None:
        self._desk_does(lambda: self._desk.step(row, by))

    @Slot(int)
    def refundLineAll(self, row: int) -> None:
        self._desk_does(lambda: self._desk.all(row))

    @Slot(bool)
    def refundAll(self, everything: bool) -> None:
        self._desk_does(lambda: self._desk.everything(everything))

    @Slot(int)
    def refundType(self, row: int) -> None:
        self._entry = ""
        self._desk_does(lambda: self._desk.type_for(row))

    @Slot()
    def refundTyped(self) -> None:
        def act() -> str:
            problem = self._desk.typed(self._entry)
            if not problem:
                self._entry = ""
            return problem

        self._desk_does(act)

    @Slot()
    def refundTypeCancel(self) -> None:
        self._entry = ""
        self._desk_does(lambda: self._desk.type_for(-1))

    @Slot(int)
    def refundRestock(self, row: int) -> None:
        self._desk_does(lambda: self._desk.toggle_restock(row))

    @Slot()
    def refundCashInstead(self) -> None:
        self._desk_does(self._desk.toggle_cash)

    @Slot(int)
    def refundChoose(self, index: int) -> None:
        self._desk_does(lambda: self._desk.choose(index))

    @Slot(str)
    def refundReason(self, reason: str) -> None:
        def act() -> None:
            self._desk.reason = reason

        self._desk_does(act)

    @Slot()
    def refundReview(self) -> None:
        self._desk_does(self._desk.review)

    @Slot()
    def refundConfirm(self) -> None:
        def act() -> str:
            saved = self._desk.done
            problem = self._desk.confirm(self._clerk or demo.ADMIN)
            if saved is None and self._desk.done is not None:
                self._catalog_version += 1
                if self._desk.done.cash:
                    self._drawer_activity += 1
            return problem

        self._desk_does(act, dirty=("refund", "sell", "admin", "close"))

    # ----- cash drawer actions -----

    @Slot()
    def toggleDrawerPasscode(self) -> None:
        """The till asks for the admin passcode again, so an open settings screen is not enough."""
        if self._elevated:
            self._ask_admin("drawer_passcode")

    @Slot(str)
    def openDrawer(self, kind: str) -> None:
        if kind not in DRAWER_TITLES or self._screen not in ("sell", "close") or self._ask or self._notice:
            return
        if self._screen == "close" and not self._elevated:
            return
        if self.sale.pending:
            self._emit("Settle the card payment first.")
            return
        self._reset_weighing()  # the panel uses the same keypad
        self._discounting, self._discount_line = "", None
        self._custom, self._custom_label, self._custom_tax = False, "", ""
        self._drawer_action = DrawerAction(kind)
        self._emit(dirty=("drawer", "entry_view", "discount", "custom", "cart"))

    @Slot(str)
    def drawerKind(self, kind: str) -> None:
        """Start again as another kind. Nothing typed for the first one carries over."""
        action = self._drawer_action
        if action and not action.done and kind in DRAWER_TITLES and kind != action.kind:
            self._drawer_action, self._entry = DrawerAction(kind), ""
            self._emit(dirty=("drawer",))

    @Slot(str)
    def drawerReason(self, reason: str) -> None:
        action = self._drawer_action
        if action and not action.done:
            action.reason, action.message = " ".join(reason.split()), ""
            self._emit(dirty=("drawer",))

    @Slot()
    def drawerTypeReason(self) -> None:
        action = self._drawer_action
        if action and not action.done:
            self._naming = Naming(
                "drawer_reason", "" if action.reason in DRAWER_REASONS[action.kind] else action.reason
            )
            self._emit(dirty=("naming",))

    @Slot()
    def drawerCancel(self) -> None:
        """Leave the panel, also once the event is recorded."""
        if self._drawer_action:
            self._drawer_action, self._entry = None, ""
            self._emit(dirty=("drawer", "close"))

    @Slot()
    def drawerConfirm(self) -> None:
        action = self._drawer_action
        if action is None or action.done or action.asking or not self._drawer_view()["canConfirm"]:
            return
        day = self._day()
        if action.kind == "cash_drop" and (self._typed_cents() or 0) > day.expected:
            action.asking = f"That is more than the {money(max(day.expected, 0))} expected in the drawer."
            if self.till.saves and not day.totals.since:
                action.asking += " An opening float counts only once it is recorded as a Float Top-Up."
            self._emit(dirty=("drawer",))
            return
        self._ask_or_record_drawer()

    @Slot(bool)
    def drawerAnswer(self, yes: bool) -> None:
        action = self._drawer_action
        if action and action.asking:
            action.asking = ""
            if yes:
                self._ask_or_record_drawer()
            else:
                self._emit(dirty=("drawer",))

    def _ask_or_record_drawer(self) -> None:
        if self.till.drawer_passcode:
            self._ask_admin("drawer", self._drawer_view()["confirmText"])
            return
        try:
            self._record_drawer("")
        except (SaveFailed, ValueError) as error:
            assert self._drawer_action
            self._drawer_action.message = f"Not recorded: {error}"
        self._emit(dirty=("drawer", "close"))

    def _record_drawer(self, code: str) -> tuple[Attempt, str]:
        """Have the till record what the panel shows, with the passcode typed for it."""
        action = self._drawer_action
        if action is None or action.done:
            raise ValueError("there is nothing to record")
        cents = 0 if action.kind == "no_sale" else (self._typed_cents() or 0)
        clerk = self._clerk or self.till.admins()[0].name
        event, attempt, problem = self.till.record_drawer_event(
            action.request, action.kind, cents, clerk, action.reason, code, self.now()
        )
        if event is None:
            return attempt, problem
        self._drawer_activity += 1
        self._entry = ""
        label = DRAWER_TITLES[event.kind]
        action.done = f"{label} of {money(abs(event.amount))} recorded." if event.amount else f"{label} recorded."
        action.message = problem or ("" if self.till.opens_drawer else "Open the drawer with its key.")
        if self.till.drawer_simulated and not problem:
            action.message = "The demo has a simulated drawer, so nothing opened."
        return attempt, ""

    @Slot()
    def saveCount(self) -> None:
        typed = self._typed_cents()
        if typed is None or not self._elevated or self._screen != "close":
            return
        self._day_close.save_count(typed, self._drawer_activity)
        self._entry = ""
        self._emit(dirty=("close",))

    @Slot()
    def finishDay(self) -> None:
        if not self._elevated or self._screen != "close":
            return
        try:
            closed = self._day_close.finish(self._approver, self._drawer_activity, self._unfinished())
        except (SaveFailed, ValueError) as error:
            self._emit(f"Not closed: {error}")
            return
        self.go("start")  # an unpaid basket stays with its clerk, as when clerks switch
        off = f", {_over_short(closed.difference)}" if closed.difference else ", as expected"
        self._emit(Good(f"Day closed with {money(closed.counted)} in the drawer{off}."))

    # ----- CSV catalog import and export -----

    def set_import_folder(self, folder: Path) -> None:
        """Set the starting folder for CSV import/export (used by tests and configuration)."""
        self._importer.default_folder = folder.resolve()
        self._importer.browse(folder)

    @Slot()
    def exportTemplate(self) -> None:
        if not self._elevated or self._screen not in ("admin", "import"):
            return
        folder = self._importer.folder
        if self._screen == "import":
            self._importer.busy, self._importer.busy_text = True, "Exporting template..."
            self._importer.error, self._importer.notice = "", ""
            self._emit(dirty=("importing",))

        def done(result: Any, error: Exception | None) -> None:
            self._importer.busy = False
            if error is not None:
                if self._screen == "import":
                    self._importer.error = f"Could not export template: {error}"
                    self._emit(dirty=("importing",))
                else:
                    self._emit(f"Could not export template: {error}")
                return
            dest: Path = result
            self._importer.refresh_entries()
            if self._screen == "import":
                self._importer.notice = f"Saved template: {dest.name}"
                self._emit(dirty=("importing",))
            else:
                self._admin_notice = f"Saved {dest.name} in {dest.parent.name or dest.parent}"
                self._emit(dirty=("importing",))

        self._run_off_thread(lambda: write_template_file(folder), done)

    @Slot()
    def exportCatalog(self) -> None:
        if not self._elevated or self._screen not in ("admin", "import"):
            return
        folder = self._importer.folder
        snapshot, methods = list(self.products.values()), self.till.for_marked
        if self._screen == "import":
            self._importer.busy, self._importer.busy_text = True, "Exporting catalogue..."
            self._importer.error, self._importer.notice = "", ""
            self._emit(dirty=("importing",))

        def done(result: Any, error: Exception | None) -> None:
            self._importer.busy = False
            if error is not None:
                if self._screen == "import":
                    self._importer.error = f"Could not export catalogue: {error}"
                    self._emit(dirty=("importing",))
                else:
                    self._emit(f"Could not export catalogue: {error}")
                return
            dest: Path = result
            self._importer.refresh_entries()
            if self._screen == "import":
                self._importer.notice = f"Exported {len(snapshot)} products to {dest.name}"
                self._emit(dirty=("importing",))
            else:
                self._admin_notice = f"Saved {dest.name} in {dest.parent.name or dest.parent}"
                self._emit(dirty=("importing",))

        self._run_off_thread(lambda: write_catalog_file(folder, snapshot, methods), done)

    @Slot(str)
    def importBrowse(self, folder_path: str) -> None:
        if self._elevated and self._screen == "import" and not self._importer.busy:
            self._importer.browse(Path(folder_path))
            self._emit(dirty=("importing",))

    @Slot()
    def importUp(self) -> None:
        if self._elevated and self._screen == "import" and not self._importer.busy:
            self._importer.go_up()
            self._emit(dirty=("importing",))

    @Slot(str)
    def importSelectFile(self, file_path: str) -> None:
        if not self._elevated or self._screen != "import" or self._importer.busy:
            return
        path = Path(file_path)
        if path.is_dir():
            self._importer.browse(path)
            self._emit(dirty=("importing",))
            return
        self._importer.busy = True
        self._importer.busy_text = f"Reading {path.name}..."
        self._importer.error = ""
        self._importer.notice = ""
        self._emit(dirty=("importing",))

        def work() -> Any:
            return parse_csv_bytes(path.read_bytes())

        def done(result: Any, error: Exception | None) -> None:
            self._importer.busy = False
            if error is not None:
                self._importer.error = str(error)
            else:
                self._importer.set_parsed(path, result)
            self._emit(dirty=("importing",))

        self._run_off_thread(work, done)

    @Slot(int)
    def importTurn(self, by: int) -> None:
        if self._elevated and self._screen == "import" and not self._importer.busy:
            self._importer.turn(by)
            self._emit(dirty=("importing",))

    @Slot(str)
    def importSetMode(self, mode: str) -> None:
        if self._elevated and self._screen == "import" and not self._importer.busy and mode in ("upsert", "add_only"):
            typed_mode: ImportMode = "add_only" if mode == "add_only" else "upsert"
            self._importer.set_mode(typed_mode)
            self._emit(dirty=("importing",))

    @Slot(str)
    def importSetPreset(self, preset: str) -> None:
        if (
            self._elevated
            and self._screen == "import"
            and not self._importer.busy
            and preset in ("native", "square", "shopify", "custom")
        ):
            typed_preset: PresetName = preset  # type: ignore[assignment]
            self._importer.set_preset(typed_preset)
            self._emit(dirty=("importing",))

    @Slot(str)
    def importCycleColumn(self, field_name: str) -> None:
        if self._elevated and self._screen == "import" and not self._importer.busy:
            self._importer.cycle_column(field_name)
            self._emit(dirty=("importing",))

    @Slot(str)
    def importCycleColumnBack(self, field_name: str) -> None:
        if self._elevated and self._screen == "import" and not self._importer.busy:
            self._importer.cycle_column(field_name, -1)
            self._emit(dirty=("importing",))

    @Slot()
    def importRunPreview(self) -> None:
        if not self._elevated or self._screen != "import" or self._importer.busy or self._importer.parsed is None:
            return
        parsed = self._importer.parsed
        path = self._importer.file_path
        mapping = dict(self._importer.mapping)
        existing = dict(self.products)
        tax_keys = tuple(r.key for r in self.tax.rates)
        mode = self._importer.mode
        source, methods = self._importer.source, self.till.for_marked
        self._importer.busy = True
        self._importer.busy_text = "Validating rows..."
        self._importer.error = ""
        self._emit(dirty=("importing",))

        def work() -> Any:
            folder = path.resolve().parent if path else None
            pictures: dict[str, bytes | str] = {}
            picture_bytes = 0
            byte_limit_reached = False

            def load_picture(name: str) -> bytes:
                nonlocal picture_bytes, byte_limit_reached
                if folder is None:
                    raise ValueError("Picture files need a CSV folder.")
                too_big = f"Pictures exceed {MAX_IMPORT_PICTURE_MIB} MiB per CSV. Split the import."
                cached = pictures.get(name)
                if cached is None:
                    if len(pictures) >= MAX_IMPORT_PICTURES:
                        raise ValueError(
                            f"Use at most {MAX_IMPORT_PICTURES} different pictures per CSV. Split the import."
                        )
                    if byte_limit_reached:
                        raise ValueError(too_big)
                    try:
                        cached = read_csv_picture(folder, name)
                    except ValueError as error:
                        cached = str(error)
                    pictures[name] = cached
                if isinstance(cached, str):
                    raise ValueError(cached)  # noqa: TRY004  (a remembered failure, not a wrong type)
                # Each product stores its own copy, so a picture counts once for every row that uses it.
                if picture_bytes + len(cached) > MAX_IMPORT_PICTURE_BYTES:
                    byte_limit_reached = True
                    raise ValueError(too_big)
                picture_bytes += len(cached)
                return cached

            return validate_import(parsed, mapping, existing, tax_keys, mode, source, methods, load_picture)

        def done(result: Any, error: Exception | None) -> None:
            self._importer.busy = False
            if error is not None:
                self._importer.error = str(error)
            else:
                self._importer.set_dry_run(result)
            self._emit(dirty=("importing",))

        self._run_off_thread(work, done)

    @Slot(str)
    def importSetFilter(self, mode: str) -> None:
        if self._elevated and self._screen == "import" and not self._importer.busy:
            self._importer.set_filter(mode)
            self._emit(dirty=("importing",))

    @Slot()
    def importExportErrors(self) -> None:
        if not self._elevated or self._screen != "import" or self._importer.busy:
            return
        dry = self._importer.dry_run
        if dry is None or not dry.errors:
            return
        folder = self._importer.folder
        self._importer.busy = True
        self._importer.busy_text = "Saving error report..."
        self._importer.error = ""
        self._emit(dirty=("importing",))

        def done(result: Any, error: Exception | None) -> None:
            self._importer.busy = False
            if error is not None:
                self._importer.error = f"Could not save error report: {error}"
            else:
                dest: Path = result
                self._importer.notice = f"Saved error report: {dest.name}"
            self._emit(dirty=("importing",))

        self._run_off_thread(lambda: write_errors_file(folder, dry), done)

    @Slot()
    def importCommit(self) -> None:
        if not self._elevated or self._screen != "import" or self._importer.busy:
            return
        dry = self._importer.dry_run
        if dry is None or not dry.can_commit:
            return
        batch, counts = dry.commit_products, dry.stock_counts
        add_only = self._importer.mode == "add_only"
        self._importer.busy = True
        self._importer.busy_text = f"Importing {len(batch)} products..."
        self._importer.error = ""
        self._emit(dirty=("importing",))

        # On this thread: the database connection belongs to it, and nothing else can write meanwhile.
        try:
            added, updated = self.till.import_products(batch, counts, add_only=add_only)
        except SaveFailed as error:
            self._importer.error = f"Nothing was imported: {error}"
        else:
            self._catalog_version += 1
            self._importer.set_done(added, updated)
        self._importer.busy = False
        self._emit(dirty=("importing", "admin", "sell"))

    @Slot()
    def importBack(self) -> None:
        if not self._elevated or self._screen != "import" or self._importer.busy:
            return
        if not self._importer.back_step():
            self.go("admin")
        else:
            self._emit(dirty=("importing",))
