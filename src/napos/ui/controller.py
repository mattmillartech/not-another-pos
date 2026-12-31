"""What the QML screens see. The demo saves nothing; a trial saves sales, products and tax."""

from __future__ import annotations

import inspect
import logging
import math
import re
import threading
from collections.abc import Callable, Iterable, Sequence
from contextlib import suppress
from dataclasses import dataclass, field, replace
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from time import monotonic, time
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote
from uuid import uuid4

from PySide6.QtCore import Property, QCoreApplication, QObject, QTimer, Signal, Slot
from PySide6.QtGui import QGuiApplication
from PySide6.QtQml import QmlElement, QmlUncreatable

from .. import demo
from ..agent.exchange import ExchangeBusy
from ..agent.protocol import Proposal
from ..data.invoices import InvoiceStore
from ..data.reports import ReportStore
from ..data.reports import local as local_time
from ..data.store import MAX_DRAWER_CASH, SavedReceipt, SavedRefundReceipt
from ..devices import BarcodeScanner, CashDrawer, DeviceError, Patience, PrinterReadiness, ReceiptPrinter
from ..devices.base import readiness_from_error
from ..devices.escpos import lay_out
from ..devices.hardware import Devices, Hardware
from ..devices.printer import EscposPrinter
from ..devices.receipt_logo import monochrome_preview_png
from ..devices.serial_scale import SerialScale
from ..domain.access import DIGITS, MAX_WAIT, Person, usable, wait_after
from ..domain.branding import DEFAULT_THEME_KEY, THEME_PRESETS, BrandingSettings, resolve_theme, valid_theme_key
from ..domain.catalog_csv import (
    MAX_COUNT,
    MAX_CSV_BYTES,
    MAX_PRICE,
    ImportMode,
    PresetName,
    parse_csv_bytes,
    validate_import,
)
from ..domain.corrections import blocked as correction_blocked
from ..domain.devices import PAPER_COLUMNS, SCALE_SPEEDS, DeviceSettings
from ..domain.discount import CODE, PERCENT_POINTS, STAFF, Discount, admin_discount_label
from ..domain.invoices import TERM_DAYS, TERMS, WAYS
from ..domain.money import (
    CASH_STEPS,
    CURRENCIES,
    ONE,
    QUICK_CURRENCIES,
    CurrencySpec,
    active_currency,
    cash_step_label,
    currency_spec,
    denomination_text,
    format_entry,
    line_total,
    money,
    pack_text,
    parse_decimal,
    quantity_text,
)
from ..domain.payouts import MAX_RATE, clock_minutes
from ..domain.receipt import (
    ReceiptLine,
    code128b_bars,
    format_gift_receipt,
    format_gift_receipt_lines,
    format_receipt,
    format_receipt_line,
    format_receipt_line_parts,
    format_receipt_lines,
    format_refund_receipt,
    is_sample_receipt_barcode,
    parse_receipt_barcode,
    receipt_barcode,
    sample_receipt,
    sample_receipt_barcode,
)
from ..domain.refunds import CARDS, GIFT_CARD, INVOICE
from ..domain.reports import Corrected
from ..domain.sale import (
    CUSTOM_LABEL,
    MAX_CUSTOM,
    MAX_NOTE,
    MAX_PACK_NAME,
    Line,
    Payment,
    Product,
    Sale,
    item_count,
    pack_problem,
    part_of_a_piece,
    scanned,
    supplier_problem,
)
from ..domain.scale import (
    TARE_MANUAL,
    TARE_NONE,
    TARE_PRESET,
    TARE_SCALE,
    Scale,
    check_reading,
    scale_time,
    tare_source_label,
)
from ..domain.shop import ShopProfile
from ..domain.stored_value import StoredValueSummary, mask_code
from ..domain.tax import NO_TAX, TaxRate, TaxSettings, tax_on
from ..services.access import Attempt, check, hash_passcode, in_use, length, lockout_remaining
from ..services.agent import AgentDesk
from ..services.catalog import filter_products
from ..services.day_close import (
    DayCloseService,
    DaySummary,
    corrections_listed,
    corrections_text,
    denomination_label,
    denomination_lines,
    denomination_total,
    denominations_for,
    format_x_report,
    format_z_report,
)
from ..services.names import unique
from ..services.refunds import RefundDesk
from ..services.till import Resumed, SaveFailed, Till, open_demo
from .agent_review import AgentReview
from .backing_up import BackupController
from .configuring import ConfigController
from .correcting import Correcting
from .customers import ManagingCustomers
from .devices import after, devices_view, scale_line, scan_summary, test_slip
from .gift_cards import GiftCards
from .importing import CatalogImportDesk, FolderPicker, write_catalog_file, write_errors_file, write_template_file
from .invoicing import Invoicing
from .methods import MethodsController
from .models import CartListModel, CategoryListModel, TileListModel
from .paying import PayingController, split_error
from .paying_out import PayingOut, demo_payees
from .picking import UNGROUPED, Choosing, Picking, counted
from .pictures import (
    PICTURES_PER_PAGE,
    decode_picture,
    find_logos,
    find_pictures,
    logo_picker_url,
    logo_picture_url,
    picker_picture_url,
    product_picture_url,
    read_csv_picture,
    read_logo,
    receipt_logo_preview_url,
)
from .pictures import picture_roots as picture_roots  # noqa: PLC0414 - re-exported for tests and scripts
from .reporting import Reporting
from .staff import StaffController
from .state import AdminPanel, Good, InputMode, Naming, SellPanel
from .workers import DaemonPool

SELL_KEYPAD_PANELS = frozenset({SellPanel.WEIGH, SellPanel.DISCOUNT, SellPanel.CUSTOM, SellPanel.GIFT_CARD_SELL})
ADMIN_KEYPAD_PANELS = frozenset(
    {
        AdminPanel.PRICING,
        AdminPanel.COST,
        AdminPanel.RECEIVING,
        AdminPanel.CORRECTING,
        AdminPanel.TARE,
        AdminPanel.THRESHOLD,
        AdminPanel.SELLING,
    }
)
ADMIN_QUANTITY_PANELS = frozenset(
    {
        AdminPanel.CORRECTING,
        AdminPanel.RECEIVING,
        AdminPanel.TARE,
        AdminPanel.THRESHOLD,
    }
)

PAGE = 16  # product tiles on one page
CLERK_PAGE = 6  # active clerks on one page of the start screen
CUSTOMER_ROWS = 5  # the newest lines; 5 two-line 68 px rows end above the weighing card at y 506
SIZE_ROWS = 8  # choices on one page of an open group
GROUP_PREFIX = "__group__:"
ROWS = 4  # cart rows on one page
REVERSAL_ROWS = 5  # payments on one page of the reversal panel
RECORDED_ROWS = 4  # payments shown one by one in the payment summary
PARKED_ROWS = 4  # parked baskets on one page
NOTICE_ROWS = 6  # things listed on one page about a resumed basket
FAVOURITES = "Favourites"  # pinned favourites in tile order, or every product when none are pinned
TABS = 5  # category buttons on the sale screen, Favourites and More included
ADMIN_ROWS = 7  # products on one page of the admin list
HISTORY_ROWS = 7  # stock movement rows on one page of inline stock history
_MOVEMENT_LABELS = {
    "received": "Received",
    "sold": "Sold",
    "returned": "Returned",
    "corrected": "Corrected",
    "thrown out": "Thrown out",
}
# Those that need the admin passcode.
ADMIN_SCREENS = (
    "admin_home",
    "admin",
    "agent",
    "settings",
    "tax",
    "shop",
    "branding",
    "devices",
    "methods",
    "staff",
    "refund",
    "customers",
    "correction",
    "invoices",
    "close",
    "close_done",
    "import",
    "payouts",
    "reports",
    "backups",
    "config",
    "gift_cards",
)
CLOSE_METHOD_ROWS = 4  # payment methods on one page of CloseScreen
MOST_OF_A_DENOMINATION = 9999  # notes or coins of one kind in a drawer count
CLOSE_DONE_METHOD_ROWS = 5  # payment methods on one page of CloseDoneScreen
AGENT_POLL = 2000  # milliseconds between checks for newly submitted proposals
SCALE_POLL = 250  # milliseconds between looks at the scale while something is weighed
PRINTER_FAILED = "The receipt did not print. The sale is saved."
REFUND_PRINTER_FAILED = "The refund receipt did not print. The refund is saved."
_UNCONFIRMED_PRINT_CODES = ("printer_status_unknown", "printer_cancel_unconfirmed")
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


def _over_short(cents: int) -> str:
    """How far a count is from the cash expected, in words: a minus sign is easily missed."""
    return money(abs(cents)) + (" over" if cents > 0 else " short" if cents < 0 else "")


def _percent(points: int) -> str:
    whole, part = divmod(points, 100)
    return f"{whole}.{part:02d}".rstrip("0").rstrip(".") + "%"


@dataclass
class Lock:
    """A passcode being asked for or set."""

    kind: str  # "clerk", "admin", "payout" or "set"
    name: str = ""
    then: str = ""  # the screen to open once it is right
    entry: str = ""
    first: str = ""  # when setting: the first typing, to compare the second with
    message: str = ""
    act: Callable[[str], None] | None = None  # done once it is right, given who allowed it, in place of `then`
    instead: Callable[[], None] | None = None  # done when it is cancelled
    cancel: str = ""  # what the Cancel button says when it does that
    record: Callable[[tuple[Attempt, str]], tuple[Attempt, str]] | None = (
        None  # the till checks the passcode as it does this
    )
    busy: bool = False  # Argon2id hashing or verification is running off the UI thread
    token: int = 0  # identifies the active background job so stale callbacks are ignored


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
NAME_KEYS = "abcdefghijklmnopqrstuvwxyz0123456789 -'&().,/#@$%:_+"
CORRECTION_REASONS = ("Stock count", "Damaged", "Spoiled", "Missing")
TAX_EXEMPT_REASONS = ("Charity / non-profit", "School / government", "Reseller", "Agricultural", "Other")


def demo_till(drawer: CashDrawer | None = None) -> Till:
    people = demo.people()
    for person in people:
        if person.admin:
            person.passcode = hash_passcode(demo.ADMIN_PASSCODE)
    till = open_demo(
        demo.PRODUCTS,
        demo.TAX,
        demo.METHODS,
        people,
        drawer=drawer,
        shop=ShopProfile(name=demo.SHOP, cash_step=demo.CASH_STEP),
    )
    till.put_code(demo.DISCOUNT_CODE, Discount(CODE + demo.DISCOUNT_CODE, points=1000))
    demo_payees(till)
    return till


# What a basket says besides its lines, all brought back together by Undo.
BASKET_FIELDS = (
    "discount",
    "note",
    "customer_id",
    "customer_name",
    "tax_exempt",
    "tax_exempt_reason",
    "tax_exempt_ref",
    "tax_exempt_by",
)


# Bounded daemon worker pools for UI background tasks:
# general I/O (exports, scans, receipt printing, backup folder prep) and dedicated CPU-only passcodes.
BG_WORKERS = 4
PASSCODE_WORKERS = 2
# How long close() waits for background pools to drain after cancelling queued work, in seconds.
BG_CLOSE_WAIT = 2.0


class _ShellBridge:
    """Single ShellHost adapter exposing shared shell capabilities from Controller."""

    def __init__(self, controller: Controller) -> None:
        self._controller = controller

    @property
    def till(self) -> Till:
        return self._controller.till

    def now(self) -> float:
        return self._controller.now()

    def screen(self) -> str:
        return self._controller._screen

    def elevated(self) -> bool:
        return self._controller._elevated

    def admin_actor(self) -> str:
        return self._controller._admin_actor

    def clerk(self) -> str:
        return self._controller._clerk

    def emit(self, message: str = "") -> None:
        self._controller._emit(message)

    def open_naming(
        self,
        purpose: str,
        text: str = "",
        *,
        title: str = "",
        hint: str = "",
        done: Callable[[str], str] | None = None,
    ) -> None:
        self._controller._open_naming(purpose, text, title=title, hint=hint, done=done)

    def ask_admin(
        self,
        then: str,
        message: str = "",
        act: Callable[[str], None] | None = None,
        record: Callable[[tuple[Attempt, str]], tuple[Attempt, str]] | None = None,
    ) -> None:
        self._controller._ask_admin(then, message, act=act, record=record)

    def run_action(
        self,
        screen: str,
        act: Callable[[], str | None],
        *,
        allow: bool = True,
        save_prefix: str = "Not saved: ",
        before: Callable[[], None] | None = None,
        after: Callable[[], None] | None = None,
    ) -> None:
        self._controller._run_action(screen, act, allow=allow, save_prefix=save_prefix, before=before, after=after)

    def run_off_thread(
        self,
        work: Callable[[], Any],
        on_done: Callable[[Any, Exception | None], None],
        *,
        executor: DaemonPool | None = None,
        cancel: threading.Event | None = None,
    ) -> threading.Event | None:
        kwargs: dict[str, Any] = {}
        if executor is not None:
            kwargs["executor"] = executor
        if cancel is not None:
            kwargs["cancel"] = cancel
        return self._controller._run_off_thread(work, on_done, **kwargs)


class _PayingBridge:
    """Narrow checkout-only adapter exposing Controller's checkout session to PayingController."""

    def __init__(self, controller: Controller) -> None:
        self._controller = controller

    @property
    def sale(self) -> Sale:
        return self._controller.sale

    @property
    def pay_mode(self) -> str:
        return self._controller._pay

    @pay_mode.setter
    def pay_mode(self, value: str) -> None:
        self._controller._pay = value

    @property
    def entry(self) -> str:
        return self._controller._entry

    @entry.setter
    def entry(self, value: str) -> None:
        self._controller._entry = value

    @property
    def staged_card(self) -> str:
        return self._controller._staged_card

    @staged_card.setter
    def staged_card(self, value: str) -> None:
        self._controller._staged_card = value

    @property
    def reversing(self) -> bool:
        return self._controller._reversing

    @reversing.setter
    def reversing(self, value: bool) -> None:
        self._controller._reversing = value

    @property
    def unsaved(self) -> int | None:
        return self._controller._unsaved

    def note_drawer_activity(self) -> None:
        self._controller._drawer_activity += 1

    def split_amount(self) -> int:
        return self._controller._split()

    def typed_cents(self) -> int | None:
        return self._controller._typed_cents()

    def gc_guess(self, code: str) -> str:
        return self._controller._gc_guess(code)

    def pay_step(self, change: Callable[[], object]) -> str:
        return self._controller._pay_step(change)

    def finish_or_stay(self, change: int) -> None:
        self._controller._finish_or_stay(change)


QML_IMPORT_NAME = "Napos"
QML_IMPORT_MAJOR_VERSION = 1


@QmlElement
@QmlUncreatable("Use the controller supplied by the till")  # type: ignore[operator]  # PySide omits the decorator call in its stubs.
class Controller(
    GiftCards,
    PayingOut,
    Invoicing,
    ManagingCustomers,
    Correcting,
    Reporting,
    Choosing,
    QObject,
):
    changed = Signal()
    weighingChanged = Signal()  # apart from `changed`, so a moving scale does not redraw the cart
    navigationChanged = Signal()
    sellChanged = Signal()
    cartChanged = Signal()
    payChanged = Signal()
    adminChanged = Signal()
    statusChanged = Signal()
    customerChanged = Signal()
    themeChanged = Signal()

    def __init__(
        self,
        till: Till | None = None,
        scale: Scale | None = None,
        printer: ReceiptPrinter | None = None,
        scanner: BarcodeScanner | None = None,
        hardware: Hardware | None = None,
    ) -> None:
        super().__init__()
        self._closed = False
        self._bg_executor = DaemonPool(max_workers=BG_WORKERS, thread_name_prefix="bg")
        self._passcode_executor = DaemonPool(max_workers=PASSCODE_WORKERS, thread_name_prefix="passcode")
        self._backup_executor = DaemonPool(max_workers=1, thread_name_prefix="backup")
        self._retired_backup_executors: list[DaemonPool] = []
        self._drawer_executor = DaemonPool(max_workers=1, thread_name_prefix="drawer")
        self._scale_executor = DaemonPool(max_workers=1, thread_name_prefix="scale")
        self._scale_lock = threading.Lock()
        self._scale_generation = 0
        self._opened_scale: SerialScale | None = None
        self.till = till or demo_till()
        self.scale = scale
        self.printer = printer
        self.hardware = hardware  # this computer's ports and printers; None where stand-ins are used
        self._devices: Devices | None = None
        self._found_printers: list[str] = []
        self._found_ports: list[str] = []
        self._devices_scanned = False
        if hardware is not None:
            self._open_devices()
        self._simulated = self.till.drawer_simulated or (self.printer is not None and self.printer.status().simulated)
        self._test_print: object | None = None
        self._printer_calls: dict[str, Patience] = {}  # by printer name, kept while the till runs
        self._device_scan: object | None = None
        self._printer_probe: object | None = None
        self.scanner = scanner
        self._last_receipt: tuple[str, ...] = ()
        self._last_gift_receipt: tuple[str, ...] = ()
        if self.scanner is not None:
            self.scanner.subscribe(self._on_scan)
        self.now: Callable[[], float] = time
        self.monotonic: Callable[[], float] = monotonic
        self.scale_clock: Callable[[], float] = scale_time
        self._locked_monotonic: dict[str, float] = {}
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
        self._lockout_timer = QTimer(self)
        self._lockout_timer.setSingleShot(True)
        self._lockout_timer.timeout.connect(self._refresh_lockout)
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
        self._setup_shop_name = self.till.shop_profile.name
        self._setup_cash_step = self.till.shop_profile.cash_step
        self._setup_currency_code = self.till.shop_profile.currency_code
        self._currency_picker_open = False
        self._currency_picker_page = 0
        self._setup_busy = False
        self._setup_token = 0
        self._clashes, self._clash_until = 0, 0.0  # refused passcodes that someone else has
        self._passcode_verifying = False
        self._rate: str | None = None  # tax rate whose percentage is being typed
        self._rate_added = False  # it was added just now, so Cancel takes it away again
        self._clerk = ""
        self._clerk_page = 0
        self._owner = ""  # the clerk whose basket is on screen, also after a switch of clerks
        self._category = FAVOURITES
        self._tab_page = 0  # which category buttons are shown
        self._known_categories: list[str] = []  # those the Category button in Admin has gone through
        self._query = ""  # what the product tiles are narrowed to
        self._unknown_code = ""  # scanned just now and no product's
        self._page = 0
        self._sell_panel: SellPanel = SellPanel.GRID
        self._admin_panel: AdminPanel = AdminPanel.DETAIL
        self._size_group: str | None = None  # the group whose choices are open on Sell
        self._size_page = 0
        self._cart_back = 0  # how many lines before the newest the cart view ends
        self._entry = ""
        self._weigh: str | None = None
        self._line: int | None = None  # cart line whose quantity is being typed
        self._custom_label = ""
        self._custom_tax = ""  # "", NO_TAX, or a rate key
        self._weigh_mode = "manual"  # "scale" or "manual"
        self._tare_weight = 0
        self._tare_source = TARE_NONE
        self._entering_tare = False
        self._tare_admin_ok = False
        self._weight_admin_ok = False
        self._weigh_session = 0
        self._pack_name, self._pack_size, self._pack_price = "", "", ""  # the pack as typed, not yet saved
        self._pack_field = "size"  # which of the two the keypad types
        self._pack_notice = ""  # confirmation message shown in the selling panel
        self._confirm_discard_pack = False
        self._pack_exit: tuple[str, str] | None = None
        self._threshold_prefilled = False  # the keypad holds the saved alert, and the next key replaces it
        self._history_page = 0
        self._ask: tuple[str, Callable[[], str]] | None = None  # waiting on "Sell anyway"
        self._allowed: set[str] = set()  # items already allowed past their count in this sale
        self._pay = "cash"
        self._staged_card = ""
        self._reversing = False
        self._voided: set[int] = set()  # card payments the clerk says were voided on the terminal
        self._reversal = ""  # one id per reversal, so a retry cannot record it twice
        self._reversal_page = 0
        self._shell = _ShellBridge(self)
        self._paying_ctrl = PayingController(self._shell, _PayingBridge(self), parent=self)
        self._init_gift_cards()
        self._saved: dict[str, Any] = {}
        self._past_reprint: dict[str, Any] = {}
        self._refund_print: dict[str, Any] = {}
        self._receipt_preview: dict[str, Any] = {}
        self._branding_preview_theme: str | None = None
        self._logo_picker_open = False
        self._logo_picker_busy = False
        self._logo_picker_choices: list[tuple[str, bytes]] = []
        self._logo_picker_batch_id = 0
        self._logo_picker_page = 0
        self._logo_picker_error = ""
        self._message = ""
        self._admin = next(iter(self.products), "")
        self._admin_page = 0
        self._admin_query = ""
        self._admin_category = ""
        self._admin_low_stock = False
        self._admin_group = ""  # a group to show, or UNGROUPED
        self._choosing: Picking | None = None
        self._bulk_mode = False
        self._bulk_keys: set[str] = set()
        self._bulk_category: str | None = None
        self._bulk_tax: str | None = None
        self._bulk_supplier: str | None = None
        self._bulk_hidden: bool | None = None
        self._bulk_price_mode = "none"  # "none", "percent", or "fixed"
        self._bulk_price_percent = 0
        self._bulk_price_delta_cents = 0
        self._bulk_confirming = False
        self._picture_for = ""
        self._picture_busy = False
        self._picture_choices: list[tuple[str, bytes]] = []
        self._picture_batch_id = 0
        self._picture_page = 0
        self._picture_error = ""
        self._desk = self._new_desk()
        self._refund_return = ""  # "customers" when a receipt was opened from CustomersScreen
        self._importer = CatalogImportDesk()
        self._admin_export_picker: FolderPicker | None = None
        self._admin_export_kind = ""
        self._start_paying_out(self.till.cash_step)
        self._start_invoicing(self.till.cash_step)
        self._start_customers()
        self._start_correcting()
        self._methods_ctrl = MethodsController(
            self._shell,
            sale=lambda: self.sale,
            get_entry=lambda: self._entry,
            set_entry=self._set_entry,
            take_marks=self._take_marks,
            parent=self,
        )
        self.changed.connect(self._methods_ctrl.changed)
        self._staff_ctrl = StaffController(
            self._shell,
            pending_owner=lambda: self._owner if self._restored and self.sale.lines else "",
            rename_owner=self._rename_pending_owner,
            parent=self,
        )
        self._new_reports()
        self._backups = BackupController(
            self._shell,
            clear_good_message=self._clear_good_message,
            default_folder=lambda: self._importer.default_folder,
            notify_changed=self.changed.emit,
            backup_executor=lambda: self._backup_executor,
            bg_executor=lambda: self._bg_executor,
            rotate_backup_executor=self._rotate_backup_executor,
            parent=self,
        )
        self._config = ConfigController(
            self._shell,
            default_folder=lambda: self._importer.default_folder,
            bg_executor=lambda: self._bg_executor,
            on_applied=self._on_config_applied,
            parent=self,
        )
        self.changed.connect(self._staff_ctrl.changed)
        self.changed.connect(self._backups.changed)
        self.changed.connect(self._config.changed)
        self._emitting = False
        self._sell_rev = 0
        self._sell_cache_rev = -1
        self._sell_cache: dict[str, Any] | None = None
        self._last_screen = self._screen
        self._last_weighing = False
        self._last_nav: tuple[Any, ...] | None = None
        self._last_status: tuple[str, bool] = ("", False)
        self._last_theme_key: str = self.till.branding.theme
        self._last_notified_customer: dict[str, Any] | None = None
        self._last_customer: dict[str, Any] | None = None
        self.changed.connect(self._backups.note_told)
        self.changed.connect(self._config.note_told)
        self.changed.connect(self._on_external_changed)
        self._bg = _BgBridge(self)
        self._bg.done.connect(self._on_bg_done)
        self._bg_seq = 0
        self._bg_generation = 0
        self._bg_callbacks: dict[int, Callable[[Any, Exception | None], None]] = {}
        self._bg_jobs: dict[int, tuple[int, threading.Event]] = {}
        self._admin_notice = ""  # non-error status message on Admin Products (e.g. export saved)
        self._discounting = ""  # "", "staff", "code" or "admin"
        self._tax_exempt_line: int | None = None  # cart line being exempted, or None for whole sale
        self._tax_exempt_reason = TAX_EXEMPT_REASONS[0]
        self._tax_exempt_ref = ""
        self._tax_exempt_approver = ""
        self._editing_staff_limit = False
        self._editing_payout_limit = ""  # which limit is being typed: "per", "day", "own_per" or "own_day"
        self._payout_panel = False
        self._clerk_payouts = False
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
        self._correction_reason = ""
        self._recorded = False  # the sale on screen is saved, so its cash is already in the day's total
        self._drawer_activity = 0  # goes up with every change to the drawer, so a count can go stale
        self._drawer_action: DrawerAction | None = None
        self._admin_home_scan_key = ""
        self._day_close = DayCloseService(self.till)
        saved_denoms = self._day_close.denominations
        self._close_mode = "denominations" if saved_denoms is not None else "lump_sum"
        self._close_denominations: dict[int, int] = {
            denom: (saved_denoms.get(denom, 0) if saved_denoms is not None else 0) for denom in denominations_for()
        }
        self._close_saved_counts = dict(self._close_denominations)  # as they were at the last Save count
        self._close_typing = 0  # the denomination whose count is being typed, or 0
        self._close_typing_fresh = False  # the next digit replaces the count
        self._close_typing_prior: int | None = None  # count before row typing began, for Cancel
        self._close_confirm_clear = False  # second tap on Clear zeroes all 12 rows
        self._close_method_page = 0
        self._confirming_close = False
        self._x_report_printing = False
        self._close_done: dict[str, Any] = {}
        self._last_z_report: tuple[str, ...] = ()
        self._close_done_method_page = 0
        self._close_done_from_history = False
        self._undo: tuple[list[Line], dict[str, Any]] | None = None  # basket before the last removal
        self._parked_page = 0
        self._active: int | None = None  # the parked cart that the sale on screen was resumed from
        self._resuming = 0  # the parked cart waiting for the admin passcode
        self._notice: list[str] = []  # what the clerk is told about a resumed basket
        self._notice_page = 0
        self._short: set[str] = set()  # its items that go past their count
        self._confirm_discard: int | None = None
        self._confirm_clear = False
        self._note_for: int | None = None
        self._note_line: int | None = None

        self._agent = AgentReview(AgentDesk(self.till, self.till.agent_dir)) if self.till.agent_dir else None
        self._agent_error = ""
        self._agent_reset_needed = self._agent is not None
        self._agent_poll = QTimer(self)
        self._agent_poll.setInterval(AGENT_POLL)
        self._agent_poll.timeout.connect(self.pollAgent)
        self.pollAgent()
        if self._agent is not None and QCoreApplication.instance() is not None:
            self._agent_poll.start()
        self._tile_model = TileListModel(self)
        self._cart_model = CartListModel(self)
        self._category_model = CategoryListModel(self)
        self._sync_cart_model()
        self._sync_sell_models()
        self._backups.start()
        self._last_nav = self._nav_state()
        self._last_status = (str(self._message), isinstance(self._message, Good))
        self._last_customer_inputs: tuple[Any, ...] | None = None

    if TYPE_CHECKING:

        @property
        def backups(self) -> BackupController: ...

        @property
        def config(self) -> ConfigController: ...

        @property
        def staff(self) -> StaffController: ...

        @property
        def methods(self) -> MethodsController: ...

        @property
        def paying(self) -> PayingController: ...

        @property
        def tileModel(self) -> TileListModel: ...

        @property
        def cartModel(self) -> CartListModel: ...

        @property
        def categoryModel(self) -> CategoryListModel: ...
    else:

        @Property(BackupController, constant=True)
        def backups(self) -> BackupController:
            return self._backups

        @Property(ConfigController, constant=True)
        def config(self) -> ConfigController:
            return self._config

        @Property(StaffController, constant=True)
        def staff(self) -> StaffController:
            return self._staff_ctrl

        @Property(MethodsController, constant=True)
        def methods(self) -> MethodsController:
            return self._methods_ctrl

        @Property(PayingController, constant=True)
        def paying(self) -> PayingController:
            return self._paying_ctrl

        @Property(TileListModel, constant=True)
        def tileModel(self) -> TileListModel:
            return self._tile_model

        @Property(CartListModel, constant=True)
        def cartModel(self) -> CartListModel:
            return self._cart_model

        @Property(CategoryListModel, constant=True)
        def categoryModel(self) -> CategoryListModel:
            return self._category_model

    @Property(int, constant=True)
    def doubleClickInterval(self) -> int:
        app = QGuiApplication.instance()
        if isinstance(app, QGuiApplication):
            return app.styleHints().mouseDoubleClickInterval()
        return 400

    def _set_entry(self, value: str) -> None:
        self._entry = value

    def _clear_good_message(self) -> None:
        if isinstance(self._message, Good):
            self._message = ""

    def _on_config_applied(self) -> None:
        self._apply_cash_step()
        self.sale.tax = self.till.tax
        self._methods_ctrl.sync_methods()
        self._new_reports()

    def _rename_pending_owner(self, old: str, new: str) -> None:
        if new != old and old in self._locked_monotonic:
            self._locked_monotonic[new] = self._locked_monotonic.pop(old)
        if self._owner == old:
            self._owner = new

    def _set_naming(self, naming: Naming) -> None:
        self._naming = naming
        self._emit()

    def field_snapshot(self) -> tuple[object, ...]:
        """What is typed in every field that physical keys reach."""
        lock, naming = self._lock, self._naming
        return (
            self._entry,
            self._threshold_prefilled,
            self._setup_entry,
            lock,
            lock.entry if lock else "",
            naming,
            naming.text if naming else "",
            naming.shift if naming else False,
            naming.caps_lock if naming else False,
        )

    def field_restore(self, snapshot: tuple[object, ...]) -> None:
        """Put the fields back as they were: what came since was a barcode, not typing."""
        if snapshot == self.field_snapshot():
            return
        entry, prefilled, setup, lock, code, naming, text, shift, caps_lock = snapshot
        self._entry, self._setup_entry = str(entry), str(setup)
        self._threshold_prefilled = bool(prefilled)
        if self._lock is not None and self._lock is lock:
            self._lock.entry = str(code)
        if self._naming is not None and self._naming is naming:
            self._naming.text, self._naming.shift, self._naming.caps_lock = str(text), bool(shift), bool(caps_lock)
        self._emit(self._message)

    @property
    def products(self) -> dict[str, Product]:
        return self.till.products

    @property
    def tax(self) -> TaxSettings:
        return self.till.tax

    def _new_sale(self) -> Sale:
        return Sale(cash_step=self.till.cash_step, tax=self.till.tax, methods=self.till.methods)

    def _new_desk(self) -> RefundDesk:
        return RefundDesk(self.till, lambda: datetime.fromtimestamp(self.now()).date())

    def _apply_cash_step(self) -> None:
        """Refresh services and any unpaid sale after cash rounding changes; leave paid checkouts untouched."""
        step = self.till.shop_profile.cash_step
        self._desk = self._new_desk()
        self._start_paying_out(step)
        self._start_invoicing(step)
        if not self.sale.frozen and not self._restored:
            self.sale.cash_step = step

    def _save(self, write: Callable[[], None]) -> bool:
        """Write a change, telling the clerk if it could not be saved."""
        try:
            write()
        except SaveFailed as error:
            self._emit(f"Not saved: {error}")
            return False
        return True

    def _open_naming(
        self,
        purpose: str,
        text: str = "",
        *,
        title: str = "",
        hint: str = "",
        done: Callable[[str], str] | None = None,
    ) -> None:
        """Open the on-screen keyboard and refresh the view."""
        self._naming = Naming(purpose, text, title=title, hint=hint, done=done)
        self._emit()

    def _run_action(
        self,
        screen: str,
        act: Callable[[], str | None],
        *,
        allow: bool = True,
        save_prefix: str = "Not saved: ",
        before: Callable[[], None] | None = None,
        after: Callable[[], None] | None = None,
    ) -> None:
        """Run one elevated screen action, formatting SaveFailed and ValueError before emitting."""
        if not (self._elevated or (screen == "payouts" and self._clerk_payouts)) or self._screen != screen or not allow:
            return
        if before is not None:
            before()
        try:
            problem = act() or ""
        except SaveFailed as error:
            problem = f"{save_prefix}{error}"
        except ValueError as error:
            problem = str(error)
        finally:
            if after is not None:
                after()
        self._emit(problem)

    def _nav_state(self) -> tuple[Any, ...]:
        drawer = self._drawer_action
        drawer_kind = drawer.kind if drawer is not None else ""
        receipt_open = bool(self._receipt_preview)
        admin_home_scan = self._admin_home_scan_view()
        admin_home_scan_state = (
            (
                admin_home_scan["key"],
                admin_home_scan["name"],
                admin_home_scan["detail"],
                admin_home_scan["addNote"],
            )
            if admin_home_scan
            else None
        )
        lock_title = str(self._lock_view().get("title", ""))
        naming_title = str(self._naming_view().get("title", ""))
        return (
            self._screen,
            drawer_kind,
            receipt_open,
            admin_home_scan_state,
            lock_title,
            naming_title,
            self._unknown_code,
            self._backups.warning(),
            self.till.backups is not None,
            self.till.saves,
        )

    def _invalidate_sell_cache(self) -> None:
        self._sell_rev += 1
        self._sell_cache = None

    def _sync_scoped_signals(self, *, cart_only: bool = False) -> None:
        prev_screen = self._last_screen
        self._last_screen = self._screen

        nav_now = self._nav_state()
        if nav_now != self._last_nav:
            self._last_nav = nav_now
            self.navigationChanged.emit()

        status_now = (str(self._message), isinstance(self._message, Good))
        if status_now != self._last_status:
            self._last_status = status_now
            self.statusChanged.emit()

        theme_now = self._active_theme_key()
        if theme_now != self._last_theme_key:
            self._last_theme_key = theme_now
            self.themeChanged.emit()

        if not cart_only:
            self._invalidate_sell_cache()
        if self._screen in ("sell", "pay") or prev_screen in ("sell", "pay"):
            self._sync_cart_model()
            self.cartChanged.emit()
        if not cart_only and (self._screen == "sell" or prev_screen == "sell"):
            self._sync_sell_models()
            self.sellChanged.emit()
        if self._screen == "pay" or prev_screen == "pay":
            self.payChanged.emit()
        if self._screen == "admin":
            self.adminChanged.emit()

        if not self.receivers("2customerChanged()"):
            self._last_notified_customer = None
            self._last_customer_inputs = None
            self._last_customer = None
            return
        current = self._current_customer()
        if current != self._last_notified_customer:
            self._last_notified_customer = current
            self.customerChanged.emit()

    def _on_external_changed(self) -> None:
        if not self._emitting:
            self._invalidate_sell_cache()
            self._sync_scoped_signals()

    def _emit(self, message: str = "", *, cart_only: bool = False, pack_exit: tuple[str, str] | None = None) -> None:
        self._pack_exit = pack_exit
        self._confirm_discard_pack = pack_exit is not None
        if self._admin_panel == AdminPanel.PICTURES and (
            not self._elevated or self._screen != "admin" or self._picture_for != self._admin
        ):
            self._set_admin_panel(AdminPanel.DETAIL)
        if self.sale.clear_excess_staff_discounts(self.till.staff_discount_limit):
            message = f"{message} {STAFF_DISCOUNTS_CLEARED}".strip()
        if self._screen not in ("devices", "shop") or not self._elevated:
            self._test_print = None
        if self._screen != "branding" or not self._elevated:
            self._branding_preview_theme = None
            self._logo_picker_open = False
        if self._screen != "devices" or not self._elevated:
            self._device_scan = None
            self._printer_probe = None
        if self._admin_home_scan_key:
            if not self._admin_home_scan_prompt_active():
                self._clear_admin_home_scan()
            elif self._admin_home_scan_key not in self.products:
                self._clear_admin_home_scan()
                if not message:
                    message = "That product is no longer available."
        if self.till.switched_off:
            names, self.till.switched_off = ", ".join(self.till.switched_off), []
            self._methods_ctrl.sync_methods()
            message = f"{message} {names} is now switched off: no product is marked for it.".strip()
        prev_status = (str(self._message), isinstance(self._message, Good))
        self._message = message
        next_status = (str(self._message), isinstance(self._message, Good))
        if message or next_status != prev_status:
            cart_only = False
        if not cart_only:
            self._invalidate_sell_cache()
        if self._admin not in self.products:  # a till that started with no products has some after an import
            self._admin = next(iter(self.products), "")
        if message:
            self._admin_notice = ""
        if QCoreApplication.instance() is not None:
            if self._elevated or self._admin_sell_panel_open():
                self._idle.start()  # every action puts the lock off again
            else:
                self._idle.stop()
            self._sync_scale_poll()
            self._sync_lockout_timer()
        prev_live = self._live
        self._live = self._sample()
        weighing_active = self._weighing_product() is not None
        prev_screen = self._last_screen
        emit_weighing = (
            weighing_active
            or self._last_weighing
            or self._live != prev_live
            or self._screen == "devices"
            or prev_screen == "devices"
        )
        self._last_weighing = weighing_active
        self._emitting = True
        try:
            self.changed.emit()
        finally:
            self._emitting = False
        if emit_weighing:
            self.weighingChanged.emit()
        self._sync_scoped_signals(cart_only=cart_only)

    @property
    def _backup_timed_out(self) -> bool:
        return self._backups.timed_out

    def _rotate_backup_executor(self) -> None:
        """Retire a busy backup executor and start a fresh single-worker pool for a newly chosen folder."""
        old = self._backup_executor
        self._retired_backup_executors.append(old)
        old.shutdown(wait=False, cancel_futures=True)
        self._backup_executor = DaemonPool(max_workers=1, thread_name_prefix="backup")

    def _cancel_pending_bg_jobs(self) -> None:
        """Invalidate queued background work and drop all pending UI callbacks."""
        self._bg_generation += 1
        for _, token in self._bg_jobs.values():
            token.set()
        self._bg_jobs.clear()
        self._bg_callbacks.clear()

    def _run_off_thread(
        self,
        work: Callable[[], Any],
        on_done: Callable[[Any, Exception | None], None],
        *,
        executor: DaemonPool | None = None,
        cancel: threading.Event | None = None,
    ) -> threading.Event | None:
        """Run file I/O, CSV parsing, validation or Argon2id off the Qt UI thread. Never on the till's own connection."""
        if self._closed:
            return None
        self._bg_seq += 1
        job_id = self._bg_seq
        generation = self._bg_generation
        token = cancel if cancel is not None else threading.Event()
        self._bg_callbacks[job_id] = on_done
        self._bg_jobs[job_id] = (generation, token)

        if QCoreApplication.instance() is None:
            if self._closed or token.is_set() or generation != self._bg_generation:
                self._bg_callbacks.pop(job_id, None)
                self._bg_jobs.pop(job_id, None)
                return token
            try:
                result = work()
                error: Exception | None = None
            except Exception as exc:  # noqa: BLE001
                result = None
                error = exc
            self._on_bg_done(job_id, result, error)
            return token

        cancellable = executor is not self._drawer_executor

        def runner() -> None:
            if cancellable and (self._closed or token.is_set() or generation != self._bg_generation):
                if not self._closed:
                    with suppress(RuntimeError):
                        self._bg.done.emit(job_id, None, None)
                return
            try:
                result = work()
                error: Exception | None = None
            except Exception as exc:  # noqa: BLE001
                result = None
                error = exc
            if self._closed:
                return
            with suppress(RuntimeError):
                self._bg.done.emit(job_id, result, error)

        pool = self._bg_executor if executor is None else executor
        try:
            pool.submit(runner)
        except RuntimeError:
            self._bg_callbacks.pop(job_id, None)
            self._bg_jobs.pop(job_id, None)
        return token

    @Slot(int, object, object)
    def _on_bg_done(self, job_id: int, result: Any, error: Any) -> None:
        job = self._bg_jobs.pop(job_id, None)
        callback = self._bg_callbacks.pop(job_id, None)
        if self._closed or job is None or callback is None:
            return
        generation, token = job
        if generation != self._bg_generation or token.is_set():
            return
        callback(result, error)

    def _emit_drawer_fallback(self, problem: str) -> None:
        """Surface a late cash drawer failure without overwriting the active screen state."""
        if not problem:
            return
        self._emit(f"{self._message}\n{problem}" if self._message else problem)

    def _dispatch_drawer(
        self,
        pulses: list[Callable[[], str]],
        on_problem: Callable[[str], None],
        *,
        then: Callable[[], None] | None = None,
    ) -> None:
        """Run any deferred cash drawer pulse off the Qt thread, then run `then` if given."""
        if not pulses:
            if then is not None:
                then()
            return

        def work() -> str:
            problems = [problem for pulse in pulses if (problem := pulse())]
            return "\n".join(problems)

        def done(result: Any, error: Exception | None) -> None:
            if error is not None:
                problem = f"The drawer did not open, so use its key. ({error})"
            else:
                problem = str(result) if result else ""
            if problem:
                on_problem(problem)
            if then is not None:
                then()

        self._run_off_thread(work, done, executor=self._drawer_executor)

    # ----- first-run setup -----

    def _currency_summary(self, code: str) -> str:
        spec = currency_spec(code)
        decimals = "0 decimals" if spec.decimals == 0 else f"{spec.decimals} decimals"
        return f"{spec.code} ({spec.symbol}) \u00b7 {spec.name} \u00b7 {decimals}"

    def _currency_picker_view(self, selected_code: str, *, locked: bool) -> dict[str, Any]:
        if not self._currency_picker_open:
            return {"open": False}
        current_spec = currency_spec(selected_code)
        per_page = 6
        specs = list(CURRENCIES.values())
        pages = max((len(specs) - 1) // per_page + 1, 1)
        page = max(0, min(self._currency_picker_page, pages - 1))
        choices = []
        for spec in specs[page * per_page : (page + 1) * per_page]:
            precision_blocked = locked and spec.decimals != current_spec.decimals
            decimals = "0 decimals" if spec.decimals == 0 else f"{spec.decimals} decimals"
            choices.append(
                {
                    "code": spec.code,
                    "label": f"{spec.code} ({spec.symbol})",
                    "note": f"{spec.name} \u00b7 {decimals}",
                    "on": spec.code == current_spec.code,
                    "enabled": not precision_blocked,
                }
            )
        return {
            "open": True,
            "choices": choices,
            "page": page,
            "pages": pages,
            "locked": locked,
            "lockNote": (
                "Switching between 0-decimal and 2-decimal currencies is locked after sales or products exist. "
                "You can still switch currencies with the same decimal places, or start a new till database."
                if locked
                else ""
            ),
        }

    def _currency_view(self) -> dict[str, Any]:
        spec = active_currency()
        return {
            "code": spec.code,
            "name": spec.name,
            "symbol": spec.symbol,
            "placement": spec.placement,
            "space": spec.space,
            "decimals": spec.decimals,
            "allowDecimal": spec.decimals > 0,
            "zero": money(0, spec),
            "entry": format_entry(self._entry, spec),
            "quickCash": [{"amount": amount, "label": denomination_text(amount, spec)} for amount in spec.quick_cash],
            "giftCardQuick": [
                {"amount": amount, "label": denomination_text(amount, spec)} for amount in spec.gift_card_quick
            ],
        }

    @Slot()
    def openCurrencyPicker(self) -> None:
        if self.till.needs_setup:
            if self._setup_busy:
                return
        elif not (self._elevated and self._screen == "shop"):
            return
        selected = self._setup_currency_code if self.till.needs_setup else self.till.shop_profile.currency_code
        codes = list(CURRENCIES)
        idx = codes.index(selected) if selected in codes else 0
        self._currency_picker_page = idx // 6
        self._currency_picker_open = True
        self._emit()

    @Slot()
    def closeCurrencyPicker(self) -> None:
        if not self._currency_picker_open:
            return
        self._currency_picker_open = False
        self._emit()

    @Slot(int)
    def turnCurrencyPicker(self, by: int) -> None:
        if not self._currency_picker_open:
            return
        pages = max((len(CURRENCIES) - 1) // 6 + 1, 1)
        self._currency_picker_page = max(0, min(self._currency_picker_page + by, pages - 1))
        self._emit()

    @Slot(str)
    def chooseCurrency(self, code: str) -> None:
        try:
            spec = currency_spec(code)
        except ValueError:
            return
        if self.till.needs_setup:
            if self._setup_busy:
                return
            self._setup_currency_code = spec.code
            if self._setup_cash_step not in spec.cash_steps:
                self._setup_cash_step = spec.cash_steps[0]
            self._currency_picker_open = False
            self._setup_message = ""
            self._emit()
            return
        if not (self._elevated and self._screen == "shop"):
            return
        step = self.till.shop_profile.cash_step
        if step not in spec.cash_steps:
            step = spec.cash_steps[0]
        problem = self._save_shop_profile(replace(self.till.shop_profile, currency_code=spec.code, cash_step=step))
        if not problem:
            self._currency_picker_open = False
        self._emit(problem)

    def _setup_view(self) -> dict[str, Any]:
        if not self.till.needs_setup:
            return {}
        groups = self.till.recovery_key.split()
        spec = currency_spec(self._setup_currency_code)
        digit_count = len(self._setup_entry)
        return {
            "recoveryKey": "\n".join("   ".join(groups[at : at + 4]) for at in range(0, len(groups), 4)),
            "confirmed": self._setup_confirmed,
            "confirming": bool(self._setup_first),
            "shopName": self._setup_shop_name,
            "currencyCode": spec.code,
            "currencySummary": self._currency_summary(spec.code),
            "currencyPicker": self._currency_picker_view(spec.code, locked=False),
            "cashStep": self._setup_cash_step,
            "cashSteps": [{"step": s, "label": cash_step_label(s, spec)} for s in spec.cash_steps],
            "prompt": "Type the admin passcode again"
            if self._setup_first
            else "Choose an admin passcode (4 to 8 digits)",
            "dots": "\u25cf " * digit_count,
            "digitCount": digit_count,
            "busy": self._setup_busy,
            "canSubmit": digit_count > 0 and not self._setup_busy,
            "message": self._setup_message,
        }

    @Slot()
    def setupEditShopName(self) -> None:
        if not self.till.needs_setup or self._setup_busy:
            return

        def done(text: str) -> str:
            self._setup_shop_name = text
            self._setup_message = ""
            return ""

        self._naming = Naming(
            "setup_shop_name",
            self._setup_shop_name,
            title="Shop name",
            hint="Shown on the till screens and printed receipts.",
            done=done,
        )
        self._emit()

    @Slot(int)
    def setupCashStep(self, step: int) -> None:
        if not self.till.needs_setup or self._setup_busy or step not in CASH_STEPS:
            return
        self._setup_cash_step = step
        self._setup_message = ""
        self._emit()

    @Slot()
    def setupRestart(self) -> None:
        if not self.till.needs_setup or self._setup_busy:
            return
        if not self._setup_first and not self._setup_entry:
            return
        self._setup_first = ""
        self._setup_entry = ""
        self._setup_message = ""
        self._emit()

    @Slot()
    def setupToggleConfirm(self) -> None:
        if not self.till.needs_setup or self._setup_busy:
            return
        self._setup_confirmed = not self._setup_confirmed
        self._setup_message = ""
        self._emit()

    def setupKey(self, digit: str) -> None:
        if (
            self.till.needs_setup
            and not self._setup_busy
            and digit in "0123456789"
            and len(digit) == 1
            and len(self._setup_entry) < DIGITS[-1]
        ):
            self._setup_entry += digit
            self._setup_message = ""
            self._emit()

    @Slot(str)
    def setupTap(self, digit: str) -> None:
        """A digit tapped on the screen: the one that completes a passcode sends it."""
        self.setupKey(digit)
        if len(self._setup_entry) == (len(self._setup_first) or DIGITS[-1]):
            self.setupOk()

    @Slot()
    def setupBack(self) -> None:
        if self.till.needs_setup and not self._setup_busy:
            self._setup_entry = self._setup_entry[:-1]
            self._setup_message = ""
            self._emit()

    @Slot()
    def setupOk(self) -> None:
        if not self.till.needs_setup or self._setup_busy:
            return
        if not self._setup_confirmed:
            self._setup_message = "Confirm that you have recorded the recovery key first."
            self._emit()
            return
        code, self._setup_entry = self._setup_entry, ""
        if not usable(code):
            self._setup_message = "Use 4 to 8 digits."
            self._emit()
            return
        if not self._setup_first:
            self._setup_first = code
            self._setup_message = ""
            self._emit()
            return
        if code != self._setup_first:
            self._setup_first = ""
            self._setup_message = "They did not match. Start again."
            self._emit()
            return
        profile = replace(
            self.till.shop_profile,
            name=self._setup_shop_name,
            cash_step=self._setup_cash_step,
            currency_code=self._setup_currency_code,
        )
        self._setup_busy = True
        self._setup_token += 1
        token = self._setup_token
        self._setup_message = ""
        self._emit()

        def done(hashed: Any, error: Exception | None) -> None:
            if token != self._setup_token or not self.till.needs_setup:
                return
            self._setup_busy = False
            if error is not None:
                self._setup_first = ""
                self._setup_message = f"Not saved: {error}"
                self._emit()
                return
            try:
                self.till.complete_setup(code, shop=profile, hashed=hashed)
            except (SaveFailed, ValueError) as save_error:
                self._setup_first = ""
                self._setup_message = f"Not saved: {save_error}"
                self._emit()
                return
            self._locked_monotonic.clear()
            self._setup_confirmed = False
            self._setup_first = ""
            self._setup_message = ""
            self._apply_cash_step()
            self._reset_close_denominations()
            self._currency_picker_open = False
            self._screen = "start"
            self._emit()

        self._run_off_thread(lambda: hash_passcode(code), done, executor=self._passcode_executor)

    # ----- passcodes -----

    def _lock_view(self) -> dict[str, Any]:
        lock = self._lock
        if lock is None:
            return {}
        escalate = ""
        if lock.kind == "set":
            title = f"Choose a passcode for {lock.name}" if not lock.first else "Type it again"
            hint = "4 to 8 digits."
        else:
            title = f"{lock.name}'s passcode" if lock.kind == "clerk" else "Admin passcode"
            if lock.kind == "payout" and any(not person.admin for person in self._payout_approvers()):
                title = f"{lock.name}'s passcode"
                if self.till.admins():
                    escalate = "Admin passcode"
            demo_hint = lock.kind == "admin" and self._demo_hint
            hint = f"Demo passcode: {demo.ADMIN_PASSCODE}" if demo_hint else ""
        # Only the number of digits typed ever reaches the screen.
        digit_count = len(lock.entry)
        dots = "\u25cf " * digit_count
        busy = bool(lock.busy or self._passcode_verifying)
        busy_text = ("Saving..." if lock.kind == "set" else "Checking...") if busy else ""
        lockout_seconds = self._lockout_seconds(lock)
        return {
            "title": title,
            "hint": hint,
            "dots": dots,
            "digitCount": digit_count,
            "busy": busy,
            "busyText": busy_text,
            "lockoutSeconds": lockout_seconds,
            "confirming": lock.kind == "set" and bool(lock.first),
            "canSubmit": digit_count > 0 and not busy and lockout_seconds == 0,
            "message": lock.message,
            "cancel": lock.cancel or "Cancel",
            "escalate": escalate,
            "canEscalate": bool(escalate) and not lock.busy and not self._passcode_verifying,
        }

    def _full_length(self, lock: Lock) -> int:
        """The most digits the passcode being asked for can have."""
        if lock.kind == "set":
            return len(lock.first) or DIGITS[-1]  # typed again, it is as long as the first time
        person = self.till.people.get(lock.name) if lock.kind == "clerk" else None
        asked = [person] if person else self._payout_approvers() if lock.kind == "payout" else self.till.admins()
        lengths = [length(one.passcode) for one in asked if one.passcode]
        return max(lengths) if lengths and all(lengths) else DIGITS[-1]

    def lockKey(self, digit: str) -> None:
        if (
            self._lock
            and not self._lock.busy
            and digit in "0123456789"
            and len(digit) == 1
            and len(self._lock.entry) < DIGITS[-1]
        ):
            self._lock.entry += digit
            self._lock.message = ""
            self._emit()

    @Slot(str)
    def lockTap(self, digit: str) -> None:
        """A digit tapped on the screen. The last one answers the passcode.

        Typed digits do not: a barcode scanner types too, and is only known for one at its Enter.
        """
        self.lockKey(digit)
        if self._lock and len(self._lock.entry) == self._full_length(self._lock):
            self.lockOk()

    @Slot()
    def lockBack(self) -> None:
        if self._lock and not self._lock.busy:
            self._lock.entry = self._lock.entry[:-1]
            self._emit()

    @Slot()
    def lockRestart(self) -> None:
        lock = self._lock
        if lock is None or lock.busy or lock.kind != "set":
            return
        if not lock.first and not lock.entry:
            return
        lock.first = ""
        lock.entry = ""
        lock.message = ""
        self._emit()

    @Slot()
    def lockCancel(self) -> None:
        if self._lock is None:
            return
        lock, self._lock = self._lock, None
        lock.busy = False
        lock.token += 1
        self._new_code = None
        if lock.instead:
            lock.instead()
            return
        if self._screen == "locked" or (
            self._screen in ADMIN_SCREENS and not self._elevated and not self._clerk_payouts
        ):
            # the screen had locked itself
            self._screen = "pay" if self.sale.frozen else "sell" if self._clerk else "start"
        self._emit()

    @Slot()
    def lockEscalate(self) -> None:
        """Switch a clerk payout confirmation to a separate admin passcode prompt."""
        lock = self._lock
        if lock is None or lock.kind != "payout" or lock.busy or self._passcode_verifying:
            return
        if not any(not person.admin for person in self._payout_approvers()):
            return
        question = self._payouts.question()
        if not question:
            return
        lock.token += 1
        self._ask_admin("", question, record=self._record_payout)

    @Slot()
    def lockOk(self) -> None:
        lock = self._lock
        if lock is None or lock.busy or self._passcode_verifying or not lock.entry:
            return
        code, lock.entry = lock.entry, ""
        if lock.kind == "set":
            self._set_passcode(lock, code)
        else:
            self._try_passcode(lock, code)

    def _person_locked_monotonic(self, person: Person, mono_now: float, wall_now: float) -> float:
        """In-process monotonic lockout deadline for a person, lazily anchored from persisted wall-clock time."""
        if person.name in self._locked_monotonic:
            return self._locked_monotonic[person.name]
        if person.locked_until <= 0.0:
            return 0.0
        remaining = min(max(person.locked_until - wall_now, 0.0), float(MAX_WAIT))
        return mono_now + remaining if remaining > 0.0 else 0.0

    def _lock_candidates(self, lock: Lock) -> list[Person]:
        if lock.kind == "payout":
            return self._payout_approvers()
        if lock.kind != "clerk":
            return self.till.admins()
        person = self.till.people.get(lock.name)
        return [person] if person is not None and person.active else []

    def _lockout_remaining(self, lock: Lock) -> float:
        mono_now = self.monotonic()
        if lock.kind == "set":
            left = self._clash_until - mono_now
            return min(left, float(MAX_WAIT)) if left > 0 else 0.0
        wall_now = self.now()
        candidates = [
            replace(person, locked_until=self._person_locked_monotonic(person, mono_now, wall_now))
            for person in self._lock_candidates(lock)
        ]
        return lockout_remaining(candidates, mono_now)

    def _lockout_seconds(self, lock: Lock) -> int:
        left = self._lockout_remaining(lock)
        return math.ceil(left) if left > 0 else 0

    def _sync_lockout_timer(self) -> None:
        lock = self._lock
        if lock is None or lock.busy or self._passcode_verifying:
            self._lockout_timer.stop()
            return
        left = self._lockout_remaining(lock)
        if left <= 0.0:
            self._lockout_timer.stop()
            return
        frac = left - math.floor(left)
        step = frac if frac > 0.0 else min(left, 1.0)
        delay_ms = max(50, min(1000, math.ceil(step * 1000)))
        self._lockout_timer.start(delay_ms)

    def _refresh_lockout(self) -> None:
        lock = self._lock
        if lock is None or lock.busy or self._passcode_verifying:
            return
        remaining = self._lockout_seconds(lock)
        if "Wait " in lock.message:
            if remaining == 0:
                lock.message = re.sub(r"(?:Too many wrong tries\.\s+)?Wait \d+ seconds\.", "", lock.message).strip()
            else:
                lock.message = re.sub(r"Wait \d+ seconds\.", f"Wait {remaining} seconds.", lock.message)
        self._emit()

    def _set_passcode(self, lock: Lock, code: str) -> None:
        # Being told a passcode is taken is a right guess at someone's, so clashes make one wait too.
        mono = self.monotonic()
        if (left := self._clash_until - mono) > 0:
            if left > MAX_WAIT:
                left = float(MAX_WAIT)
                self._clash_until = mono + MAX_WAIT
            lock.first, lock.message = "", f"Wait {math.ceil(left)} seconds."
            self._emit()
            return
        if not usable(code):
            lock.message = "Use 4 to 8 digits."
            self._emit()
            return
        if not lock.first:
            lock.first = code
            self._emit()
            return
        if code != lock.first:
            lock.first, lock.message = "", "They did not match. Start again."
            self._emit()
            return
        lock.busy = True
        lock.token += 1
        token = lock.token
        lock.message = ""
        self._emit()

        # No two people share a passcode: it is what says who is at the till.
        others = [person.passcode for name, person in self.till.people.items() if name != lock.name]

        def done(hashed: Any, error: Exception | None) -> None:
            if self._lock is not lock or lock.token != token:
                return
            lock.busy = False
            if error is not None:
                lock.first, lock.message = "", f"Not saved: {error}"
                self._emit()
                return
            if hashed is None:
                self._clashes += 1
                wait = wait_after(self._clashes)
                self._clash_until = self.monotonic() + wait if wait else 0.0
                lock.first, lock.message = "", "That passcode is already used. Choose another."
                self._emit()
                return
            person = replace(self.till.people[lock.name], passcode=hashed, failures=0, locked_until=0.0)
            if not self._save(lambda: self.till.keep([person])):
                lock.first, lock.message = "", "Not saved. Try again."
                self._emit()
                return
            self._locked_monotonic.pop(lock.name, None)
            self._lock = None
            if person.admin:
                self._demo_hint = False
            if lock.record or lock.then in ("reverse", "drawer", "drawer_passcode", "resume"):
                self._finish_verified(lock, (Attempt(person=person), ""))
            else:
                self._unlocked(lock, lock.name)

        self._run_off_thread(
            lambda: None if in_use(others, code) else hash_passcode(code),
            done,
            executor=self._passcode_executor,
        )

    def _try_passcode(self, lock: Lock, code: str) -> None:
        snapshot = [replace(person) for person in self._lock_candidates(lock)]
        if not snapshot:
            self._lock = None
            self._emit("No active account can authorize this action.")
            return
        mono_now = self.monotonic()
        wall_now = self.now()
        copies = [
            replace(person, locked_until=self._person_locked_monotonic(person, mono_now, wall_now))
            for person in snapshot
        ]
        self._passcode_verifying = True
        lock.busy = True
        lock.token += 1
        token = lock.token
        lock.message = ""
        self._emit()

        def work() -> tuple[Attempt, list[Person]]:
            return check(copies, code, mono_now), copies

        def done(outcome: Any, error: Exception | None) -> None:
            self._passcode_verifying = False
            current = self._lock is lock and lock.token == token
            if current:
                lock.busy = False
            if error is not None or self._lock_candidates(lock) != snapshot:
                if current:
                    lock.message = f"Not saved: {error}" if error else "Passcode settings changed. Try again."
                    self._emit()
                elif self._lock is not None:
                    self._emit()
                return
            attempt, updated = outcome
            if not current and attempt.person is not None:
                if self._lock is not None:
                    self._emit()
                return
            for person in updated:
                mono_deadline = person.locked_until
                self._locked_monotonic[person.name] = mono_deadline
                if mono_deadline > mono_now:
                    person.locked_until = wall_now + min(mono_deadline - mono_now, float(MAX_WAIT))
                else:
                    person.locked_until = 0.0
            if not current:
                _, warning = self.till.keep_attempt(updated, attempt)
                if warning:
                    self._emit(warning)
                elif self._lock is not None:
                    self._emit()
                return
            verified = self.till.keep_attempt(updated, attempt)
            self._finish_verified(lock, verified)

        self._run_off_thread(work, done, executor=self._passcode_executor)

    def _finish_verified(self, lock: Lock, verified: tuple[Attempt, str]) -> None:
        result, unsaved = verified
        person = result.person
        if person is None:
            if result.wait:
                lock.message = f"Too many wrong tries. Wait {result.wait} seconds."
            else:
                lock.message = "Wrong passcode."
            lock.message = f"{lock.message} {unsaved}".strip()
            self._emit()
            return
        if lock.then == "reverse":
            taken = list(self.sale.payments)
            pulses: list[Callable[[], str]] = []
            try:
                with self.till.defer_drawer(pulses.append):
                    result, unsaved = self.till.reverse_payments(
                        self._reversal,
                        self._checkout,
                        self._seller,
                        self.sale,
                        frozenset(self._voided),
                        "",
                        self.now(),
                        verified=verified,
                    )
            except (SaveFailed, ValueError) as error:  # the payments stay on the sale
                self._lock = None
                self._emit(f"Not reversed: {error}")
                return
            if result.person:
                self._lock = None
                self._reversed(taken, unsaved)
                reversal_msg = self._message

                def on_reverse_drawer_problem(drawer_problem: str) -> None:
                    if self._message == reversal_msg:
                        done = "Payments reversed. The basket is unlocked."
                        details = "\n".join(filter(None, (drawer_problem, unsaved)))
                        self._emit(f"{done}\n{details}")
                    else:
                        self._emit_drawer_fallback(drawer_problem)

                self._dispatch_drawer(pulses, on_reverse_drawer_problem)
                return
        elif lock.then == "resume":
            try:
                _, unsaved = self._resume(self._resuming, "", verified=verified)
            except (SaveFailed, ValueError) as error:
                self._lock = None
                self._emit(f"Not resumed: {error}")
                return
            self._lock = None
            self._emit(unsaved)
            return
        if lock.then in ("drawer", "drawer_passcode"):
            try:
                if lock.then == "drawer":
                    _, unsaved = self._record_drawer("", verified=verified)
                else:
                    _, unsaved = self.till.set_drawer_passcode(
                        not self.till.drawer_passcode, "", self.now(), verified=verified
                    )
            except (SaveFailed, ValueError) as error:
                self._lock = None
                if self._drawer_action:
                    self._drawer_action.message = f"Not recorded: {error}"
                self._emit(f"Not saved: {error}")
                return
            self._lock = None
            self._emit(unsaved)
            return
        if lock.record:
            try:
                _, unsaved = lock.record(verified)
            except (SaveFailed, ValueError) as error:
                self._lock = None
                self._emit(f"Not saved: {error}")
                return
            self._lock = None
            self._emit(unsaved)
            return
        self._lock = None
        self._unlocked(lock, person.name, unsaved)

    def _unlocked(self, lock: Lock, by: str, message: str = "") -> None:
        """Do what the passcode was asked for."""
        if lock.kind == "admin":
            self._clashes = 0  # the run of refused passcodes ends when an admin proves who they are
        if lock.then in ADMIN_SCREENS and not self._elevated:
            self._admin_actor = by
        if lock.act:
            self._message = ""
            lock.act(by)
            self._emit(f"{self._message} {message}" if self._message and message else self._message or message)
        else:
            self._approver = by
            self._open(lock.then, message)

    def _open(self, screen: str, message: str = "") -> None:
        """Go where the passcode was asked for. An empty screen stays where it is."""
        if screen in ADMIN_SCREENS:
            self._elevated = True
        if screen == "discount":  # the admin allows a discount without opening the admin screens
            keep_entry = self._entry if self._sell_panel == SellPanel.DISCOUNT and self._discounting == "staff" else ""
            keep_line = self._discount_line if self._sell_panel == SellPanel.DISCOUNT else None
            self._set_sell_panel(SellPanel.DISCOUNT)
            self._discounting, self._discount_line, self._entry = "admin", keep_line, keep_entry
            self._by_amount, self._discount_kind = False, "percent"
        elif screen == "custom":  # the admin allows one custom amount without opening the admin screens
            self._start_custom()
        elif screen:
            self._screen = screen
        self._emit(message)
        if screen == "devices":
            self._scan_devices(keep_message=True)

    def _admin_sell_panel_open(self) -> bool:
        """Whether the active Sell panel requires admin idle-timeout locking."""
        return (
            (self._sell_panel == SellPanel.DISCOUNT and self._discounting == "admin")
            or self._sell_panel == SellPanel.TAX_EXEMPT
            or (self._sell_panel == SellPanel.CUSTOM and self.till.custom_passcode)
            or (self._sell_panel == SellPanel.WEIGH and (self._weight_admin_ok or self._tare_admin_ok))
        )

    @Slot()
    def idle(self) -> None:
        """Lock an admin screen or panel nobody has touched for a while."""
        if self._admin_sell_panel_open():
            self._set_sell_panel(SellPanel.GRID)
            self._emit()
        if self._sell_panel != SellPanel.WEIGH:
            self._cancel_weigh_lock()
        self._weight_admin_ok = False
        self._tare_admin_ok = False
        if not self._elevated:
            return
        self._elevated = False
        self._admin_actor = ""
        self._clear_receipt_preview()
        self._clear_admin_home_scan()
        self._branding_preview_theme = None
        self._logo_picker_open = False
        self._editing_staff_limit = False
        self._editing_payout_limit = ""
        self._drop_new_rate()
        self._set_admin_panel(AdminPanel.DETAIL)
        self._clear_bulk_mode()
        self._entry = ""
        self._new_code = None
        self._naming, self._new_name, self._new_barcode = None, "", ""
        self._drawer_action = None
        self._confirming_close = False
        self._lock = Lock("admin", then=self._screen)
        self._screen = "locked"
        self._emit()

    @Slot(str)
    def choosePasscode(self, name: str) -> None:
        person = self.till.people.get(name)
        if not self._elevated or person is None:
            return
        if person.admin:
            if self._screen != "settings":
                return
            if any(admin.passcode for admin in self.till.admins()):

                def open_set(_by: str) -> None:
                    if self._elevated and self._screen == "settings" and name in self.till.people:
                        self._lock = Lock("set", name)

                self._ask_admin("", f"To change {name}'s passcode.", act=open_set)
                return
        self._lock = Lock("set", name)
        self._emit()

    @Slot(str)
    def removePasscode(self, name: str) -> None:
        person = self.till.people.get(name)
        if not self._elevated or person is None or person.admin:
            return  # the admin always has one
        cleared = replace(person, passcode="", failures=0, locked_until=0.0)
        if self._save(lambda: self.till.keep([cleared])):
            self._locked_monotonic.pop(name, None)
            self._emit(Good(f"{name}'s passcode removed."))

    # ----- what the screens read -----

    def _naming_view(self) -> dict[str, Any]:
        naming = self._naming
        if naming is None:
            return {}
        if naming.title:
            title = naming.title
        elif naming.purpose == "custom":
            title = "Label for custom amount"
        elif naming.purpose == "tax_exempt_ref":
            title = "Certificate / ID"
        elif naming.purpose == "drawer_reason":
            title = "Reason for drawer action"
        elif naming.purpose == "note":
            title = f"Note for Hold #{self._note_for}"
        elif naming.purpose == "search":
            title = "Find a product"
        elif naming.purpose == "barcode":
            title = f"Barcode for {self.products[self._admin].name}"
        elif naming.purpose == "correction_reason":
            title = "Reason for stock correction"
        elif naming.purpose == "new":
            title = "Name of the new product"
        else:
            title = "New name"
        auto_upper = not naming.cursor and naming.purpose not in (
            "search",
            "admin_search",
            "pick_search",
            "barcode",
            "unit",
            "pack_name",
        )
        return {
            "title": title,
            "text": naming.text,
            "cursor": naming.cursor,
            # A capital starts each name; Caps Lock holds uppercase, and one-shot Shift inverts it for one keystroke.
            "upper": (naming.caps_lock != naming.shift) if (naming.caps_lock or naming.shift) else auto_upper,
            "shift": naming.shift,
            "capsLock": naming.caps_lock,
            "hint": "Scan it, or type it here."
            if naming.purpose == "barcode" and self.scanner is not None
            else naming.hint,
            "message": naming.message,
            "admin": naming.purpose
            not in (
                "custom",
                "note",
                "line_note",
                "sale_note",
                "search",
                "invoice",
                "setup_shop_name",
                "tax_exempt_ref",
            )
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
        if self._sell_panel != SellPanel.CUSTOM:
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

    def _line_shown_subtotal(self, line: Line) -> int:
        """Line subtotal as shown on the cart: strips included tax when tax-exempt."""
        if line.tax_included and (line.tax_exempt or self.sale.tax_exempt):
            return line.subtotal - tax_on(line.subtotal, line.tax_points, True)
        return line.subtotal

    def _shown_subtotal(self) -> int:
        return sum(self._line_shown_subtotal(line) for line in self.sale.lines)

    def _discount_text(self) -> str:
        sale = self.sale
        if not sale.discount or not sale.discount_total:
            return ""
        shown_off = self._shown_subtotal() - (sale.total - sale.tax_added)
        return f"{money(shown_off)} off" if shown_off else ""

    def _typed_discount(self) -> Discount | None:
        """The discount as typed so far, if it is one."""
        typed = self._typed_cents() if self._by_amount else self._typed_percent()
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
        typed = self._typed_percent() if self._discount_kind == "percent" else self._typed_cents()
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

    def _staff_discount(self) -> tuple[Sale | None, str, str]:
        if self._discount_line is not None and not 0 <= self._discount_line < len(self.sale.lines):
            return None, "That line is no longer in the basket.", "Line removed"
        label = self._discount_label()
        if label is not None and admin_discount_label(label):
            return None, "Ask the admin to change this discount.", "Admin required"
        limit = self.till.staff_discount_limit
        typed = self._typed_percent()
        if typed is None or typed <= 0:
            return None, "", ""
        if typed > limit:
            return None, f"Over the {_percent(limit)} staff limit. Ask an admin for more.", "Over limit"
        candidate = replace(self.sale, lines=list(self.sale.lines))
        staff = STAFF + self._clerk
        if self._discount_line is None:
            candidate.set_discount(Discount(staff, points=typed))
        else:
            candidate.set_line_discount(self._discount_line, "percent", typed, staff)
        if not candidate.staff_discounts_fit(limit):
            return None, "Combined discounts exceed the staff limit on an item.", "Combined limit"
        return candidate, "", ""

    def _line_discount_preview(self, line: Line, changed: Sale, index: int, *, cleared: bool = False) -> str:
        candidate = changed.lines[index]
        preview = f"{money(line.subtotal)} becomes {money(candidate.subtotal)}"
        if self.sale.discount or cleared:
            preview += f"\nSale total {money(self.sale.total)} becomes {money(changed.total)}"
            if changed.tax_total:
                preview += f", {money(changed.tax_total)} tax " + (
                    "included" if all(x.tax_included for x in changed.lines if x.tax_points) else "in total"
                )
        elif candidate.tax_points:
            if candidate.tax_included:
                preview += f"\n{money(candidate.tax)} tax included"
            else:
                preview += f"\n+ {money(candidate.tax)} tax ({money(candidate.gross)})"
        return preview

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
        if self._sell_panel != SellPanel.DISCOUNT or not self._discounting:
            return {}
        sale = self.sale
        label = self._discount_label()
        removable = label is not None and (self._discounting == "admin" or not admin_discount_label(label))
        can_use_staff = bool(self.till.staff_discount_limit)
        if self._discounting == "staff":
            with_staff, error, reason = self._staff_discount() if not sale.frozen else (None, "", "")
            index = self._discount_line
            line = sale.lines[index] if index is not None and 0 <= index < len(sale.lines) else None
            if with_staff is None:
                preview = ""
            elif line is not None and index is not None:
                preview = self._line_discount_preview(line, with_staff, index)
            else:
                preview = f"{money(sale.total)} becomes {money(with_staff.total)}"
            return {
                "mode": "staff",
                "title": f"Discount {line.product.name}" if line else "Discount on this sale",
                "hint": f"Staff limit: {_percent(self.till.staff_discount_limit)} per item.",
                "error": error,
                "reason": reason,
                "canUseStaff": can_use_staff,
                "line": line is not None,
                "current": self._line_discount_text(line) if line else self._discount_text(),
                "removable": removable,
                "preview": preview,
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
                "removable": removable,
                "hint": f"Demo code: {demo.DISCOUNT_CODE}"
                if not self.till.saves and self._discounting == "code"
                else "",
                "canUseStaff": can_use_staff,
                "kind": self._discount_kind,
                "byAmount": self._discount_kind != "percent",
                "unit": f" / {line.product.unit}" if line.product.weighed else " each",
                "dots": "\u25cf " * len(self._entry) if self._discounting == "code" else "",
                "preview": "",
            }
            if changed is not None:
                view["preview"] = self._line_discount_preview(line, changed, self._discount_line, cleared=cleared)
            return view
        view = {
            "mode": self._discounting,
            "line": False,
            "title": "Discount on this sale" if self._discounting == "admin" else "Discount code",
            "current": self._discount_text(),
            "removable": removable,
            "hint": f"Demo code: {demo.DISCOUNT_CODE}" if not self.till.saves and self._discounting == "code" else "",
            "canUseStaff": can_use_staff,
            "kind": "amount" if self._by_amount else "percent",
            "byAmount": self._by_amount,
            "unit": "",
            "dots": "\u25cf " * len(self._entry) if self._discounting == "code" else "",
            "preview": "",
        }
        if changed is not None:
            view["preview"] = f"{money(sale.total)} becomes {money(changed.total)}"
        return view

    def _customer_view(self) -> dict[str, Any]:
        """What the screen facing the customer may show: their own sale and nothing else.

        It is built from nothing the clerk or an administrator is typing, so no
        passcode, cost, report or other customer can reach it.
        """
        sale = self.sale
        view: dict[str, Any] = {
            "shop": self.till.shop_profile.name or "Not Another POS",
            "logoSource": logo_picture_url(self.till.branding.logo_png),
            "mode": "idle",
        }
        if self._screen == "saved" and self._saved:
            return view | {
                "mode": "done",
                "total": self._saved["roundedTotal"] if self._saved["cashRounded"] else self._saved["total"],
                "cashRounded": self._saved["cashRounded"],
                "roundedNote": self._saved["roundedNote"],
                "change": self._saved["change"],
                "hasChange": self._saved["hasChange"],
            }
        if not sale.lines:
            return view
        rows = [
            self._row(i, for_customer=True) for i in range(max(len(sale.lines) - CUSTOMER_ROWS, 0), len(sale.lines))
        ]
        cash_rounded = self._screen == "pay" and self._pay == "cash" and sale.cash_due != sale.due
        return view | {
            "mode": "sale",
            "lines": [
                {
                    "name": r["name"],
                    "quantity": r["quantity"],
                    "total": r["total"],
                    "detail": r["detail"],
                    "weights": r["weights"],
                }
                for r in rows
            ],
            "earlier": len(sale.lines) - len(rows),
            "subtotal": money(self._shown_subtotal()),
            "discount": self._discount_text(),
            "tax": self._tax_text(),
            "total": money(sale.total),
            "paid": money(sale.paid) if sale.paid else "",
            "due": money(sale.cash_due if cash_rounded else sale.due) if sale.paid else "",
            "cashDue": money(sale.cash_due),
            "cashRounded": cash_rounded,
            "roundedNote": f"{money(sale.due)} before rounding" if cash_rounded else "",
            "hasPending": sale.pending is not None,
            "pendingMethod": self._method_name(sale.pending.method) if sale.pending else "",
            "pending": money(sale.pending.applied if sale.pending else 0),
        }

    def _current_customer(self) -> dict[str, Any]:
        sale = self.sale
        inputs = (
            self.till.shop_profile.name,
            self.till.branding.logo_hash,
            tuple(self._saved.items()) if self._screen == "saved" and self._saved else None,
            self._screen == "pay" and self._pay == "cash",
            sale._pricing_inputs(),
            sale.tax,
            sale.cash_step,
            sale.rounding,
            sale.expected,
            tuple(sale.payments),
            sale.pending,
            self._method_name(sale.pending.method) if sale.pending else "",
        )
        if self._last_customer is None or self._last_customer_inputs != inputs:
            self._last_customer = self._customer_view()
            self._last_customer_inputs = inputs
        return self._last_customer

    @Property(dict, notify=customerChanged)
    def customer(self) -> dict[str, Any]:
        return self._current_customer()

    @Property(dict, notify=weighingChanged)
    def weighing(self) -> dict[str, Any]:
        """The weighing panel, which also follows the scale between other changes."""
        return self._entry_view()

    def _new_code_view(self) -> dict[str, Any]:
        if self._new_code is None:
            return {}
        if not self._new_code:
            return {"code": "", "title": "New code, 3 to 8 digits"}
        return {"code": self._new_code, "title": f"Code {self._new_code} takes off", "byAmount": self._by_amount}

    def _tax_exempt_view(self) -> dict[str, Any]:
        if self._sell_panel != SellPanel.TAX_EXEMPT:
            return {}
        line_index = self._tax_exempt_line
        if line_index is not None and 0 <= line_index < len(self.sale.lines):
            target_line = self.sale.lines[line_index]
            taxed_lines = [replace(line) for line in self.sale.lines]
            taxed_lines[line_index] = replace(
                taxed_lines[line_index], tax_exempt=False, tax_exempt_reason="", tax_exempt_ref="", tax_exempt_by=""
            )
            taxed = replace(self.sale, lines=taxed_lines)
            exempt_lines = [replace(line) for line in taxed_lines]
            exempt_lines[line_index] = replace(
                exempt_lines[line_index],
                tax_exempt=True,
                tax_exempt_reason=self._tax_exempt_reason,
                tax_exempt_ref=self._tax_exempt_ref,
                tax_exempt_by=self._tax_exempt_approver or self._approver,
            )
            exempt = replace(self.sale, lines=exempt_lines)
            active = target_line.tax_exempt
            subtitle = f"Remove sales tax for {target_line.product.display_name} without changing till settings."
        else:
            taxed = replace(
                self.sale,
                lines=[replace(line) for line in self.sale.lines],
                tax_exempt=False,
                tax_exempt_reason="",
                tax_exempt_ref="",
                tax_exempt_by="",
            )
            exempt = replace(
                taxed,
                lines=[replace(line) for line in taxed.lines],
                tax_exempt=True,
                tax_exempt_reason=self._tax_exempt_reason,
                tax_exempt_ref=self._tax_exempt_ref,
                tax_exempt_by=self._tax_exempt_approver or self._approver,
            )
            active = self.sale.tax_exempt
            subtitle = "Remove sales tax for this sale without changing till settings."
        removed = max(taxed.total - exempt.total, 0)
        return {
            "open": True,
            "subtitle": subtitle,
            "reasons": list(TAX_EXEMPT_REASONS),
            "reason": self._tax_exempt_reason,
            "ref": self._tax_exempt_ref,
            "removed": f"-{money(removed)}" if removed else money(0),
            "hasRemoved": removed > 0,
            "before": money(taxed.total),
            "after": money(exempt.total),
            "active": active,
            "canApply": bool(self._tax_exempt_reason) and bool(self.sale.lines) and not self.sale.frozen,
        }

    def _product_picture_url(self, product: Product) -> str:
        return product_picture_url(
            product.key,
            product.picture,
            self.till.catalog_revisions.get(product.key, ""),
        )

    def picture_bytes(self, image_id: str) -> bytes:
        parts = image_id.split("/")
        if len(parts) < 2:
            return b""
        kind = parts[0]
        if kind == "product":
            key = unquote(parts[1])
            product = self.products.get(key)
            return product.picture if product is not None else b""
        if kind == "proposal":
            if self._agent is None:
                return b""
            return self._agent.picture_bytes(unquote(parts[1]))
        if kind == "picker" and len(parts) >= 3:
            try:
                batch_id = int(parts[1])
                index = int(parts[2])
            except ValueError:
                return b""
            if batch_id == self._picture_batch_id and 0 <= index < len(self._picture_choices):
                return self._picture_choices[index][1]
        if kind == "logo":
            return self.till.branding.logo_png
        if kind == "receipt_logo" and len(parts) >= 3:
            try:
                columns = int(parts[1])
            except ValueError:
                return b""
            return monochrome_preview_png(self.till.branding.logo_png, columns=columns)
        if kind == "logo_picker" and len(parts) >= 3:
            try:
                batch_id = int(parts[1])
                index = int(parts[2])
            except ValueError:
                return b""
            if batch_id == self._logo_picker_batch_id and 0 <= index < len(self._logo_picker_choices):
                return self._logo_picker_choices[index][1]
        return b""

    def can_apply_web_changes(self) -> bool:
        """Commit administrative batches only between clerk sessions."""
        return (
            self._screen == "start"
            and self._lock is None
            and self._drawer_action is None
            and self._naming is None
            and not self._elevated
            and not self._clerk
            and not self.till.pending
            and not self.sale.lines
        )

    def note_web_changes_applied(self) -> None:
        """Drop stale basket undo state and refresh views after a web catalogue batch."""
        # Undo can restore a removed line at its previous catalogue price.
        self._undo = None
        self._emit()

    def _navigation_view(self) -> dict[str, Any]:
        return {
            "screen": self._screen,
            "adminScreen": self._screen in ADMIN_SCREENS,
            "drawer": self._drawer_view(),
            "receiptPreview": self._receipt_preview_view(),
            "adminHomeScan": self._admin_home_scan_view(),
            "lock": self._lock_view(),
            "naming": self._naming_view(),
            "unknownCode": self._unknown_code,
            "banner": "TRIAL: saved on this computer" if self.till.saves else "DEMO: nothing is saved",
            "backupWarning": self._backups.warning(),
            "canBackUp": self.till.backups is not None,
        }

    def _status_view(self) -> dict[str, Any]:
        return {
            "message": str(self._message),
            "messageGood": isinstance(self._message, Good),
        }

    def _visible_cart_rows(self) -> list[dict[str, Any]]:
        count = len(self.sale.lines)
        end = max(count - self._cart_back, min(ROWS, count))
        first = max(end - ROWS, 0)
        return [self._row(i) | {"lineIdentity": self.sale.lines[i]} for i in range(first, end)]

    def _sync_cart_model(self) -> None:
        self._cart_model.sync(self._visible_cart_rows())

    def _sync_sell_models(self) -> None:
        snapshot = self._cached_sell()
        self._category_model.sync(snapshot["categories"])
        self._tile_model.sync(snapshot["tiles"])

    def _cart_view(self) -> dict[str, Any]:
        sale = self.sale
        count = len(sale.lines)
        end = max(count - self._cart_back, min(ROWS, count))
        first = max(end - ROWS, 0)
        return {
            "screen": self._screen,
            "cart": [self._row(i) for i in range(first, end)],
            "cartBefore": first > 0,
            "cartAfter": end < count,
            "canUndo": self._undo is not None and self._can_edit(),
            "count": count,
            "lines": f"Lines {first + 1}-{end} of {count}" if count > ROWS else "",
            "entering": self._sell_panel in (SellPanel.WEIGH, SellPanel.CUSTOM, SellPanel.GIFT_CARD_SELL),
            "frozen": not self._can_edit(),
            "subtotal": money(self._shown_subtotal()),
            "total": money(sale.total),
            "saleNote": sale.note,
            "taxText": self._tax_text(),
            "taxExempt": sale.tax_exempt,
            "taxExemptOpen": self._sell_panel == SellPanel.TAX_EXEMPT,
            "taxSettings": {"enabled": self.tax.enabled},
            "discountText": self._discount_text(),
            "confirmClear": self._confirm_clear,
            "canHold": self._can_hold(),
        }

    def _sell_view(self) -> dict[str, Any]:
        categories, visible_groups = self._sell_catalog_index()
        tab = self._tab_for(categories)
        tab_pages = self._tab_pages(categories)
        tab_page_now = self._tab_page_now(categories)
        tabs_shown = self._tabs_shown(categories)
        shown = self._shown(visible_groups, categories)
        pages = self._pages(shown)
        page = min(self._page, pages - 1)  # products can be hidden or moved away
        parked_open = self._sell_panel == SellPanel.PARKED
        return {
            "shop": self.till.shop_profile.name or "Not Another POS",
            "clerk": self._seller,
            "offerPayouts": bool(self._clerk and self.till.clerk_limits(self._clerk)[0]),
            "activePanel": self._sell_panel.value,
            "parkedOpen": parked_open,
            "parkedCount": len(self.till.parked),
            "parked": self._parked_view() if parked_open else [],
            "parkedPage": min(self._parked_page, self._parked_pages() - 1),
            "parkedPages": self._parked_pages(),
            "agentPending": len(self._agent.desk.proposals) if self._agent else 0,
            "scannerProblem": self._scanner_problem(),
            "search": self._query,
            "frozen": not self._can_edit(),
            "customerName": self.sale.customer_name,
            "categories": tabs_shown,
            "moreCategories": f"More ({tab_page_now + 1}/{tab_pages})" if tab_pages > 1 else "",
            "category": tab,
            "unknownCode": self._unknown_code,
            "page": page,
            "pages": pages,
            "tiles": [self._tile(entry, visible_groups) for entry in shown[page * PAGE : (page + 1) * PAGE]],
            "sizes": self._sizes_view(),
            "sellCustomer": self._sell_customer_view(),
            "discount": self._discount_view(),
            "weigh": self._entry_view(),
            "custom": self._custom_view(),
            "taxExemptPanel": self._tax_exempt_view(),
            "giftCardSell": self._gc_sell_view(),
            "currency": self._currency_view(),
            "notice": self._notice_view(),
            "ask": self.products[self._ask[0]].display_name if self._ask else "",
            "entry": "" if self._discounting == "code" else self._entry,
            **self._status_view(),
        }

    @Property(dict, notify=navigationChanged)
    def navigation(self) -> dict[str, Any]:
        return self._navigation_view()

    @Property(dict, notify=statusChanged)
    def status(self) -> dict[str, Any]:
        return self._status_view()

    @Property(dict, notify=cartChanged)
    def cart(self) -> dict[str, Any]:
        return self._cart_view()

    @Property(dict, notify=sellChanged)
    def sell(self) -> dict[str, Any]:
        return self._cached_sell()

    def _cached_sell(self) -> dict[str, Any]:
        if self._sell_cache is None or self._sell_cache_rev != self._sell_rev:
            self._sell_cache = self._sell_view()
            self._sell_cache_rev = self._sell_rev
        else:
            problem = self._scanner_problem()
            if self._sell_cache["scannerProblem"] != problem:
                self._sell_cache = {**self._sell_cache, "scannerProblem": problem}
        return self._sell_cache

    @Property(dict, notify=payChanged)
    def pay(self) -> dict[str, Any]:
        return {**self._pay_view(), "clerk": self._seller} if self._screen == "pay" else {}

    @Property(dict, notify=adminChanged)
    def admin(self) -> dict[str, Any]:
        return self._admin_view() if self._screen == "admin" and self._elevated else {}

    @Property(dict, notify=themeChanged)
    def theme(self) -> dict[str, str]:
        return dict(resolve_theme(self._active_theme_key()).tokens)

    @Property(dict, notify=changed)
    def view(self) -> dict[str, Any]:
        sale = self.sale
        clerks = self.till.clerks()
        clerk_pages = max((len(clerks) - 1) // CLERK_PAGE + 1, 1)
        clerk_page = min(self._clerk_page, clerk_pages - 1)
        return {
            **self._navigation_view(),
            **self._status_view(),
            **self._cart_view(),
            **self._sell_view(),
            "setup": self._setup_view(),
            **self._backups.shell_view(),
            "unfinished": self._unfinished_view(),
            "clerks": clerks,
            "clerkRows": clerks[clerk_page * CLERK_PAGE : (clerk_page + 1) * CLERK_PAGE],
            "clerkPage": clerk_page,
            "clerkPages": clerk_pages,
            "drawerPasscode": self.till.drawer_passcode,
            "people": [{"name": p.name, "set": bool(p.passcode), "admin": p.admin} for p in self.till.people.values()],
            "adminNotice": self._admin_notice,
            "giftCards": self._gift_cards_view(),
            "customPasscode": self.till.custom_passcode,
            "cashStep": self.till.cash_step,
            "currency": self._currency_view(),
            "staffLimit": _percent(self.till.staff_discount_limit),
            "editingStaffLimit": self._editing_staff_limit,
            "clerkLimits": self._clerk_limits_view() if self._screen == "staff" and self._elevated else {},
            "editingPayoutLimit": self._editing_payout_limit,
            "payoutPanel": self._payout_panel,
            "payoutLimitTyped": money(self._typed_cents() or 0) if self._editing_payout_limit else "",
            "clerkPayouts": self._clerk_payouts,
            "customerId": sale.customer_id or 0,
            "taxAdded": money(sale.tax_added),
            "taxIncluded": money(sale.tax_included),
            "taxSettings": self._tax_view(),
            "weighSettings": {
                "manualWeightAdmin": self.till.weigh.manual_weight_admin,
                "manualTareAdmin": self.till.weigh.manual_tare_admin,
            },
            "codes": [
                {"code": code, "off": money(d.amount) if d.amount else _percent(d.points)}
                for code, d in self.till.codes.items()
            ]
            if self._elevated and self._screen == "settings"
            else [],
            "newCode": self._new_code_view(),
            "pay": self._pay_view(),
            "saved": self._saved,
            "admin": self._admin_view() if self._screen == "admin" and self._elevated else {},
            "adminHome": self._admin_home_view() if self._screen == "admin_home" and self._elevated else {},
            "hasAgent": self._agent is not None,
            "agentError": self._agent_error,
            "agent": self._agent.view() if self._screen == "agent" and self._elevated and self._agent else {},
            "importing": self._importer.view() if self._screen == "import" and self._elevated else {},
            "refund": self._refund_view() if self._screen == "refund" and self._elevated else {},
            "correction": self._corrections.view() if self._screen == "correction" and self._elevated else {},
            "close": self._close_view() if self._screen == "close" and self._elevated else {},
            "closeDone": self._close_done_view() if self._screen == "close_done" and self._elevated else {},
            "payouts": (
                self._payouts_view() if self._screen == "payouts" and (self._elevated or self._clerk_payouts) else {}
            ),
            "reports": self._reports_view() if self._screen == "reports" and self._elevated else {},
            "invoices": self._invoices_view() if self._screen == "invoices" and self._elevated else {},
            "customers": self._customers_view() if self._screen == "customers" and self._elevated else {},
            "methods": self._methods_ctrl.build_view() if self._screen == "methods" and self._elevated else {},
            "staff": self._staff_ctrl.build_view() if self._screen == "staff" and self._elevated else {},
            "shopSettings": self._shop_view() if self._screen == "shop" and self._elevated else {},
            "branding": self._branding_view() if self._screen == "branding" and self._elevated else {},
            "config": self._config.build_view() if self._screen == "config" and self._elevated else {},
            "themeName": resolve_theme(self.till.branding.theme).name,
            "hasHardware": self.hardware is not None,
            "devices": (
                devices_view(
                    self.till.devices,
                    self.till.weigh.unit,
                    printing=self._test_print is not None and self._screen == "devices",
                    scanning=self._device_scan is not None and self._screen == "devices",
                    scanned=self._devices_scanned,
                    probing=self._printer_probe is not None and self._screen == "devices",
                    readiness=self.printer.readiness if isinstance(self.printer, EscposPrinter) else None,
                )
                if self._screen == "devices" and self._elevated
                else {}
            ),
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

    def _sell_catalog_index(self) -> tuple[list[str], dict[str, list[Product]]]:
        """Scan visible products once to collect category tabs and folded product groups."""
        found_categories: dict[str, None] = {}
        groups: dict[str, list[Product]] = {}
        for product in self.products.values():
            if product.hidden:
                continue
            if product.category and product.category != FAVOURITES:
                found_categories[product.category] = None
            if product.group_name:
                groups.setdefault(product.group_name.casefold(), []).append(product)
        return list(found_categories), groups

    def _categories(self) -> list[str]:
        """The categories of the products on sale, each a tab on the sale screen beside Favourites."""
        found = dict.fromkeys(p.category for p in self.products.values() if not p.hidden)
        return [category for category in found if category and category != FAVOURITES]

    def _tab_pages(self, categories: list[str] | None = None) -> int:
        count = len(self._categories() if categories is None else categories)
        return 1 if count < TABS else (count - 1) // (TABS - 2) + 1

    def _tab_page_now(self, categories: list[str] | None = None) -> int:
        return min(self._tab_page, self._tab_pages(categories) - 1)  # a category goes with its last product

    def _tabs_shown(self, categories: list[str] | None = None) -> list[str]:
        """Favourites and the categories beside it: all of them, or one page when More is needed."""
        resolved = self._categories() if categories is None else categories
        if self._tab_pages(resolved) > 1:
            first = self._tab_page_now(resolved) * (TABS - 2)
            resolved = resolved[first : first + TABS - 2]
        return [FAVOURITES, *resolved]

    def _tab_for(self, categories: list[str] | None = None) -> str:
        """The chosen tab, or Favourites once the category has no products on sale."""
        resolved = self._categories() if categories is None else categories
        return self._category if self._category in resolved else FAVOURITES

    @property
    def _tab(self) -> str:
        """The chosen tab, or Favourites once the category has no products on sale."""
        return self._tab_for()

    def _visible_groups(self) -> dict[str, list[Product]]:
        """Non-hidden products with a group name, indexed by folded group name."""
        groups: dict[str, list[Product]] = {}
        for product in self.products.values():
            if not product.hidden and product.group_name:
                groups.setdefault(product.group_name.casefold(), []).append(product)
        return groups

    def _grouped(self, group: str) -> list[Product]:
        """The products on sale in this group, whatever their categories."""
        return [p for p in self._members(group) if not p.hidden]

    def _shown(
        self,
        visible_groups: dict[str, list[Product]] | None = None,
        categories: list[str] | None = None,
    ) -> list[list[Product]]:
        """The sell-grid tiles on the chosen tab or search query, one for each group.

        A category's tile for a group holds the whole group. A search or a pinned favourite holds the members
        found, so that one alone is added with one tap.
        """
        tab = self._tab_for(categories)
        filtered = filter_products(
            self.products.values(),
            self._query,
            "" if tab == FAVOURITES else tab,
            favourites_only=(tab == FAVOURITES),
        )
        browsing = tab != FAVOURITES and not self._query.split()
        if browsing and visible_groups is None:
            visible_groups = self._visible_groups()
        entries: list[list[Product]] = []
        groups: dict[str, list[Product]] = {}
        for product in filtered:
            if not product.group_name:
                entries.append([product])
                continue
            group = product.group_name.casefold()
            if group not in groups:
                groups[group] = (
                    list(visible_groups.get(group, ())) if browsing and visible_groups is not None else [product]
                )
                entries.append(groups[group])
            elif not browsing:
                groups[group].append(product)
        return entries

    def _pages(self, shown: list[list[Product]] | None = None) -> int:
        items = self._shown() if shown is None else shown
        return max((len(items) - 1) // PAGE + 1, 1)

    def _remaining(self, product: Product) -> int | None:
        if product.stock is None:
            return None
        return max(product.stock - self.sale.in_basket(product.key, product), 0)

    def _left(self, product: Product) -> str:
        rem = self._remaining(product)
        if rem is None:
            return ""
        return quantity_text(rem) + " left"

    def _tile_low_stock(self, product: Product) -> bool:
        rem = self._remaining(product)
        return rem is not None and product.low_stock_threshold is not None and 0 < rem <= product.low_stock_threshold

    def _tile(self, entry: list[Product], visible_groups: dict[str, list[Product]] | None = None) -> dict[str, Any]:
        if len(entry) > 1:
            first = entry[0]
            pictured = next((p for p in entry if p.picture), None)
            choices = (
                len(visible_groups.get(first.group_name.casefold(), ()))
                if visible_groups is not None
                else len(self._grouped(first.group_name))
            )
            return {
                "key": f"{GROUP_PREFIX}{first.group_name}",
                "picture": self._product_picture_url(pictured) if pictured is not None else "",
                "name": first.group_name,
                "price": f"{choices} choices",
                "unitPrice": "",
                "packPrice": "",
                "left": "",
                "lowStock": False,
                "grouped": True,
                "group": first.group_name,
                "category": first.category,
            }
        p = entry[0]
        price = money(p.price) + (f" / {p.unit}" if p.weighed else "")
        if p.pack_size:
            price += f" \u00b7 {p.pack_size}/{money(p.pack_price)}"
        return {
            "key": p.key,
            "picture": self._product_picture_url(p),
            "name": p.display_name,
            "price": price,
            "unitPrice": money(p.price) if p.pack_size else price,
            "packPrice": f"{p.pack_size}/{money(p.pack_price)}" if p.pack_size else "",
            "left": self._left(p),
            "lowStock": self._tile_low_stock(p),
            "grouped": False,
            "group": p.group_name,
            "category": p.category,
        }

    def _size_options(self) -> list[Product]:
        """What the open group offers."""
        return [] if self._size_group is None else self._grouped(self._size_group)

    def _size_pages(self, options: list[Product] | None = None) -> int:
        items = self._size_options() if options is None else options
        return max((len(items) - 1) // SIZE_ROWS + 1, 1)

    def _sizes_view(self) -> dict[str, Any]:
        if self._size_group is None:
            return {"open": False}
        options = self._size_options()
        if not options:
            return {"open": False}
        pages = self._size_pages(options)
        page = min(self._size_page, pages - 1)
        shown = options[page * SIZE_ROWS : (page + 1) * SIZE_ROWS]
        # A label alone tells apart sizes of one thing, not different things that share a label.
        one_thing = len({p.name.casefold() for p in options}) == 1
        return {
            "open": True,
            "group": options[0].group_name,
            "page": page,
            "pages": pages,
            "options": [
                {
                    "key": p.key,
                    "label": (p.size_label or p.name) if one_thing else p.display_name,
                    "price": money(p.price) + (f" / {p.unit}" if p.weighed else ""),
                    "left": self._left(p),
                    "lowStock": self._tile_low_stock(p),
                }
                for p in shown
            ],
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
            if cart.customer_name:
                parts.append(cart.customer_name)
            if held.date() < today:
                parts[0] = f"Held on an earlier day: {held:%b} {held.day}, {held:%H:%M}"
            sale = cart.sale
            discounts = []
            if cart.discount and sale.discount_total:
                discounts.append(f"{money(sale.discount_total)} off the sale ({cart.discount.label})")
            if cart.tax_exempt:
                discounts.append(f"Tax-exempt ({cart.tax_exempt_reason})" if cart.tax_exempt_reason else "Tax-exempt")
            elif any(line.tax_exempt for line in cart.lines):
                exempt_count = sum(1 for line in cart.lines if line.tax_exempt)
                discounts.append(
                    f"{exempt_count} line tax-exempt" if exempt_count == 1 else f"{exempt_count} lines tax-exempt"
                )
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

    def _row(self, index: int, *, for_customer: bool = False) -> dict[str, Any]:
        line = self.sale.lines[index]
        unit = f" {line.product.unit}" if line.product.weighed else ""
        parts = self._price_parts(line)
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
        if line.is_gift_card:
            if not for_customer:
                parts.append(f"Card {line.gift_card_code}")
            parts.append("No tax")
        line_off = self._line_discount_text(line)
        if line_off:
            parts.append(line_off)
        if line.tax_exempt and not self.sale.tax_exempt:
            parts.append(
                f"Tax exempt ({line.tax_exempt_reason})"
                if line.tax_exempt_reason and not for_customer
                else "Tax exempt"
            )
        if not for_customer:
            if not line.custom and not line.is_gift_card and self._product_removed(line.product.key):
                parts.append("Removed from catalogue")
            if line.note:
                parts.append(f"Note: {line.note}")
        shown_total = self._line_shown_subtotal(line)
        return {
            "index": index,
            "name": line.product.display_name,
            "detail": " \u00b7 ".join(parts),
            "note": line.note,
            "quantity": quantity_text(line.quantity) + unit,
            "weights": weights,
            "weighed": line.product.weighed,
            "packName": line.product.pack_name,
            "canDropPack": bool(line.product.pack_size) and line.quantity > line.product.pack_size * ONE,
            "canStepDown": not line.product.weighed
            and not line.custom
            and not line.is_gift_card
            and line.quantity > ONE,
            "editing": self._line == index,
            "custom": line.custom,
            "taxExempt": line.tax_exempt or self.sale.tax_exempt,
            "giftCard": line.is_gift_card,
            "total": money(shown_total),
        }

    def _price_parts(self, line: Line) -> list[str]:
        """How a cart line is priced. A pack line must not read as a multiplication that does not add up."""
        product = line.product
        if product.weighed:
            return [f"{money(product.price)} / {product.unit}"]
        each = f"{money(product.price)} each"
        if not product.pack_size or line.discount_kind == "override":
            return [each]
        size = product.pack_size * ONE
        if packs := pack_text(line.quantity, product.pack_name, product.pack_size):
            return [packs, f"{money(product.pack_price)} a {product.pack_name}"]
        # Buying up to the pack can come to less than the pieces now in the basket.
        full = self._line_shown_subtotal(replace(line, quantity=size))
        if full >= self._line_shown_subtotal(line):
            return [each]
        article = "an" if product.pack_name[0].lower() in "aeiou" else "a"
        more = quantity_text(size - line.quantity)
        return [f"{more} more makes {article} {product.pack_name}, {money(full)}", each]

    def _scale_connected(self) -> bool:
        return self.scale is not None and self.scale.connected

    def _scale_warning(self, connected: bool) -> str:
        if self.scale is None or connected:
            return ""
        status = getattr(self.scale, "status", None)
        message = status().message if callable(status) else ""
        return message or "Scale disconnected. Check the scale or enter weight manually."

    def _sample(self) -> tuple[bool, int | None, str]:
        """The scale now: whether it is connected, the weight if it can be used, and if not, why."""
        product = self._weighing_product()
        if product is None or not product.weighed or self.scale is None or not self.scale.connected:
            return False, None, ""
        return True, *check_reading(self.scale.read(), product.unit, self.scale_clock())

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

    def _weigh_binding(self) -> tuple[int, str | None, int | None]:
        """Identity of the currently active weigh panel session and item."""
        return (self._weigh_session, self._weigh, self._line)

    def _cancel_weigh_lock(self) -> None:
        """Dismiss and invalidate any pending manual weigh/tare approval lock."""
        lock = self._lock
        if lock is not None and lock.then in ("type_tare", "type_weight"):
            self._lock = None
            lock.busy = False
            lock.token += 1

    def _reset_weighing(self) -> None:
        self._weigh_session += 1
        self._cancel_weigh_lock()
        self._weigh, self._line, self._entry = None, None, ""
        self._weigh_mode, self._tare_weight, self._tare_source = "manual", 0, TARE_NONE
        self._entering_tare, self._tare_admin_ok, self._weight_admin_ok = False, False, False

    def _evaluate_weigh(self) -> tuple[int, int, str, str, bool]:
        """Return (gross, net, mode, blocked_reason, can_tare) for a weighed item."""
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
        return gross, net, mode, blocked, can_tare

    def _entry_view(self) -> dict[str, Any]:
        """The keypad/weighing panel: a weight for a new line, or a new quantity for an old one."""
        product = self._weighing_product()
        if product is None:
            return {}
        existing = self.sale.lines[self._line] if self._line is not None else None
        replacing = existing is not None
        discount_text = self._line_discount_text(existing) if existing is not None else ""
        line_tax_exempt = bool(existing is not None and (existing.tax_exempt or self.sale.tax_exempt))
        can_toggle_tax = bool(
            existing is not None and (existing.tax_points > 0 or existing.tax_exempt) and not self.sale.tax_exempt
        )

        def cents(quantity: int, tare: int = 0) -> int:
            """What the line would cost, with any discount it already has."""
            if existing is None or quantity <= 0:
                return line_total(product.price, quantity)
            return self._line_shown_subtotal(replace(existing, quantity=quantity, tare_weight=tare))

        if not product.weighed:
            try:
                quantity = parse_decimal(self._entry, 3)
            except ValueError:
                quantity = 0
            valid = quantity > 0 and not part_of_a_piece(quantity, False, product.decimals)
            price = money(product.price) + " each"
            if product.pack_size:
                price += f"  \u00b7  {money(product.pack_price)} for {product.pack_size} ({product.pack_name})"
            wanted = (
                "Type a quantity with at most two decimal places."
                if product.decimals
                else "Type a whole number above zero."
            )
            return {
                "name": product.name,
                "price": price,
                "allowDecimal": product.decimals,
                "noteLine": self._line if existing is not None else -1,
                "hasNote": bool(existing is not None and existing.note),
                "note": existing.note if existing is not None else "",
                "unit": product.unit,
                "weighed": False,
                "replacing": replacing,
                "help": "Type the new quantity.",
                "action": "Replace " + money(cents(quantity)),
                "total": money(cents(quantity)),
                "valid": valid,
                "blocked": "" if valid else wanted,
                "discount": discount_text,
                "taxExempt": line_tax_exempt,
                "canToggleTax": can_toggle_tax,
                "saleTaxExempt": self.sale.tax_exempt,
            }

        gross, net, mode, blocked, can_tare = self._evaluate_weigh()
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
        scale_offline = self.scale is not None and not self._live[0]
        scale_warning = self._scale_warning(self._live[0])
        return {
            "name": product.name,
            "price": money(product.price) + f" / {unit}",
            "unit": unit,
            "noteLine": self._line if existing is not None else -1,
            "hasNote": bool(existing is not None and existing.note),
            "weighed": True,
            "replacing": replacing,
            "scaleConnected": self._live[0],
            "scaleOffline": scale_offline,
            "scaleWarning": scale_warning,
            "mode": mode,
            "enteringTare": self._entering_tare,
            "tareEntryValid": tare_entry_valid,
            "grossText": gross_text,
            "tareText": f"{quantity_text(self._tare_weight)} {unit}",
            "tareSource": tare_source_label(self._tare_source),
            "hasTare": self._tare_weight > 0,
            "netText": f"{quantity_text(net)} {unit}",
            "canTare": can_tare,
            "help": help_text,
            "action": ("Replace " if replacing else "Add ") + money(total_cents),
            "total": money(total_cents),
            "valid": valid,
            "blocked": "" if valid else blocked,
            "discount": discount_text,
            "taxExempt": line_tax_exempt,
            "canToggleTax": can_toggle_tax,
            "saleTaxExempt": self.sale.tax_exempt,
        }

    def _typed_percent(self) -> int | None:
        """Parse a typed percentage into basis points (always up to 2 decimal places)."""
        try:
            return parse_decimal(self._entry, 2)
        except ValueError:
            return None

    def _typed_cents(self) -> int | None:
        try:
            return parse_decimal(self._entry, active_currency().decimals)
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
            elif payment.method == GIFT_CARD:
                todo = f"Restore {money(payment.applied)} to gift card {payment.gift_card_code}"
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
        found = self._paying_ctrl.in_use()
        items = self._item_count()
        part_remaining = max(sale.due - received, 0)
        zero_cash_due = (
            sale.pending is None
            and not sale.mismatch
            and sale.due > 0
            and sale.cash_due == 0
            and (typed is None or received == 0)
        )
        split = self._split()
        split_err = split_error(split, sale.due)
        return {
            "unsaved": self._unsaved is not None,
            "mode": self._pay,
            "customerName": sale.customer_name,
            "total": money(sale.total),
            "itemCountText": f"{items} {'item' if items == 1 else 'items'} in basket",
            "remainingDue": money(sale.due),
            "cashDue": money(sale.cash_due),
            "cashRounded": rounded,
            "paidTotal": money(sale.paid),
            "headline": "Cash due (rounded)" if rounded and cash_view else "Still to pay",
            "due": money(sale.cash_due if rounded and cash_view else sale.due),
            "rounded": f"{money(sale.due)} before rounding" if rounded and cash_view else "",
            "received": money(received),
            "change": money(change),
            "partRemaining": money(part_remaining),
            "hint": f"Cash must be a multiple of {money(sale.cash_step)}" if received % sale.cash_step else "",
            "nothingDue": bool(sale.lines) and sale.total == 0 and not sale.mismatch,
            "zeroCashDue": zero_cash_due,
            "canAccept": sale.pending is None
            and (
                (bool(sale.lines) and sale.total == 0 and not sale.mismatch)
                or zero_cash_due
                or (
                    typed is not None
                    and not sale.mismatch
                    and sale.due > 0
                    and received % sale.cash_step == 0
                    and received > 0
                )
            ),
            "part": 0 < received < sale.cash_due,
            "payments": [{"method": self._method_name(p.method), "amount": money(p.applied)} for p in sale.payments],
            "earlier": max(len(sale.payments) - RECORDED_ROWS, 0),
            "earlierTotal": money(sum(p.applied for p in sale.payments[:-RECORDED_ROWS])),
            "cards": list(CARDS),
            "splitAmount": money(split),
            "splitValid": not split_err,
            "splitError": split_err,
            "stagedCard": self._staged_card,
            "canStageCard": self._paying_ctrl.can_stage,
            "locked": sale.frozen,
            "lockReason": self._lock_reason(),
            "canReverse": sale.reversible,
            "reversing": self._reversing,
            "reversal": self._reversal_view(),
            "hasPending": sale.pending is not None,
            "pendingMethod": self._method_name(sale.pending.method) if sale.pending else "",
            "others": [{"key": method.key, "name": method.name} for method in found],
            "othersText": found[0].name if len(found) == 1 else f"{len(found)} more ways" if found else "None set up",
            "other": self._paying_ctrl.other_view(),
            "invoice": self._paying_ctrl.invoice_view(),
            "giftCard": self._paying_ctrl.gift_card_view(),
            "hasInvoice": sale.invoice is not None,
            "canAdmin": sale.frozen and sale.pending is None and self._unsaved is None,
            "pending": money(sale.pending.applied if sale.pending else 0),
            "currency": self._currency_view(),
        }

    def _pinned_products(self) -> list[Product]:
        """Pinned products in tile order, then catalogue order."""
        return sorted(
            (product for product in self.products.values() if product.favourite),
            key=lambda product: product.favourite_order,
        )

    def _low_stock_count(self) -> int:
        """How many counted products are currently at or below their low-stock threshold."""
        return sum(1 for p in self.products.values() if p.is_low_stock)

    def _admin_products(self) -> list[Product]:
        """The products shown in Admin Products, including hidden ones, narrowed by category, low stock, and search."""
        items: Iterable[Product] = self.products.values()
        if self._admin_category:
            category = self._admin_category.casefold()
            items = (p for p in items if p.category.casefold() == category)
        if self._admin_group == UNGROUPED:
            items = (p for p in items if not p.group_name)
        elif self._admin_group:
            wanted = self._admin_group.casefold()
            items = (p for p in items if p.group_name.casefold() == wanted)
        if self._admin_low_stock:
            items = (p for p in items if p.is_low_stock)
        return filter_products(items, self._admin_query, include_hidden=True)

    def _supplier_names(self) -> list[str]:
        """Suppliers products have, and the payees paid for stock, who can be one before anything is filed."""
        payees = (
            payee.name
            for payee in self._payout_service.payees.values()
            if payee.active
            and (kind := self._payout_service.kinds.get(payee.kind_id)) is not None
            and kind.active
            and kind.brings_stock
        )
        found = [p.supplier for p in self.products.values()]
        return unique([*found, *(name for name in payees if not supplier_problem(name))])

    def _admin_pages(self, count: int) -> int:
        return max((count - 1) // ADMIN_ROWS + 1, 1)

    def _low_stock_badge(self, product: Product) -> str:
        if not product.is_low_stock or product.stock is None or product.low_stock_threshold is None:
            return ""
        if product.stock <= 0:
            return f"{quantity_text(max(product.stock, 0))} left \u00b7 Out"
        return f"{quantity_text(product.stock)} left \u00b7 Alert {quantity_text(product.low_stock_threshold)}"

    def _format_movement_at(self, iso: str) -> str:
        dt = datetime.fromisoformat(iso).astimezone()
        today = datetime.fromtimestamp(self.now()).date()
        if dt.date() == today:
            return f"Today {dt:%H:%M}"
        if (today - dt.date()).days == 1:
            return f"Yesterday {dt:%H:%M}"
        return f"{dt:%b} {dt.day} {dt:%H:%M}"

    def _stock_history_view(self, product: Product) -> dict[str, Any]:
        if product.stock is None:
            return {"rows": [], "page": 0, "pages": 1, "total": 0}
        requested = max(0, self._history_page)
        movements, total = self.till.stock_history(product.key, limit=HISTORY_ROWS, offset=requested * HISTORY_ROWS)
        pages = max((total - 1) // HISTORY_ROWS + 1, 1)
        page = min(requested, pages - 1)
        if page != requested and total:
            movements, total = self.till.stock_history(product.key, limit=HISTORY_ROWS, offset=page * HISTORY_ROWS)
        rows = []
        for m in movements:
            sign = "+" if m.quantity > 0 else "-" if m.quantity < 0 else ""
            bal_sign = "-" if m.balance < 0 else ""
            if m.sale_id is not None and m.note:
                note = f"Sale #{m.sale_id} \u00b7 {m.note}"
            elif m.sale_id is not None:
                note = f"Sale #{m.sale_id}"
            else:
                note = m.note
            rows.append(
                {
                    "id": m.id,
                    "at": self._format_movement_at(m.at),
                    "kind": _MOVEMENT_LABELS.get(m.kind, m.kind.capitalize()),
                    "delta": f"{sign}{quantity_text(abs(m.quantity))}",
                    "positive": m.quantity > 0,
                    "negative": m.quantity < 0,
                    "balance": f"{bal_sign}{quantity_text(abs(m.balance))}",
                    "note": note,
                }
            )
        return {"rows": rows, "page": page, "pages": pages, "total": total}

    @property
    def _admin_export_busy(self) -> bool:
        return self._admin_export_picker is not None and self._admin_export_picker.busy

    def _admin_export_file_name(self) -> str:
        if self._admin_export_kind == "template":
            return "napos-catalogue-template.csv"
        if self._admin_export_kind == "catalogue":
            return "napos-catalogue-export.csv"
        return ""

    def _admin_home_view(self) -> dict[str, str]:
        """The line under each tile: what is waiting there."""
        unpaid = InvoiceStore(self.till.store).counts()[0]
        last_at = ReportStore(self.till.store).last_close_at()
        last = datetime.fromisoformat(last_at).astimezone() if last_at else None
        waiting = len(self._agent.desk.proposals) if self._agent else 0
        active_customers = self._customer_service.count_customers("", active_only=True)
        liability = self.till.gift_card_liability()
        return {
            "admin": f"{len(self.products)} products",
            "refund": "Refund or correct a past sale",
            "invoices": f"{unpaid} unpaid" if unpaid else "Nothing unpaid",
            "customers": f"{active_customers} active" if active_customers else "No customers yet",
            "payouts": "Pay out, and what was paid",
            "reports": f"Last close {last:%b} {last.day}" if last else "Not closed yet",
            "settings": "No backup set up" if self._backups.warning() else "Staff, shop, devices, backups",
            "agent": f"{waiting} to review" if waiting else "Nothing waiting",
            "gift_cards": f"{money(liability)} liability" if liability else "No active balance",
        }

    def _admin_view(self) -> dict[str, Any]:
        p = self.products.get(self._admin)
        if p is None:
            p = next(iter(self.products.values()), None) or Product("", "", 0, "")
        every = self._admin_products()
        pages = self._admin_pages(len(every))
        page = min(self._admin_page, pages - 1)
        shown = every[page * ADMIN_ROWS : (page + 1) * ADMIN_ROWS]
        pinned = self._pinned_products()
        pinned_at = next((i for i, q in enumerate(pinned) if q.key == p.key), None)
        pricing = self._admin_panel == AdminPanel.PRICING
        editing_cost = self._admin_panel == AdminPanel.COST
        viewing_history = self._admin_panel == AdminPanel.HISTORY and p.stock is not None
        active_panel = (
            AdminPanel.DETAIL.value
            if self._admin_panel == AdminPanel.HISTORY and p.stock is None
            else self._admin_panel.value
        )
        price_typed = self._typed_cents() if pricing else None
        price_invalid = pricing and self._entry != "" and (price_typed is None or price_typed <= 0)
        cost_typed = self._typed_cents() if editing_cost else None
        cost_invalid = editing_cost and self._entry != "" and (cost_typed is None or cost_typed < 0)
        bulk = self._bulk_view()
        return {
            "activePanel": active_panel,
            "list": [
                {
                    "key": q.key,
                    "name": q.display_name + (" (hidden)" if q.hidden else ""),
                    "price": money(q.price),
                    "note": f"Group: {q.group_name}" if q.group_name else "",
                    "on": q.key == p.key and (self._attach_picked or self._admin_panel != AdminPanel.ATTACHING),
                    "bulkOn": q.key in self._bulk_keys,
                    "lowStock": q.is_low_stock,
                    "outOfStock": q.stock is not None and q.stock <= 0,
                    "badge": self._low_stock_badge(q),
                }
                for q in shown
            ],
            **bulk,
            "search": self._admin_query,
            "categoryFilter": self._admin_category,
            "groupFilter": "Not grouped" if self._admin_group == UNGROUPED else self._admin_group,
            "lowStockFilter": self._admin_low_stock,
            "lowStockCount": self._low_stock_count(),
            "filtered": bool(self._admin_query or self._admin_category or self._admin_group or self._admin_low_stock),
            "newName": self._new_name,
            "newBarcode": self._new_barcode,
            "attaching": self._attaching if self._admin_panel == AdminPanel.ATTACHING else "",
            "attachPicked": self._attach_picked,
            "barcode": p.barcode,
            "groupName": p.group_name,
            "sizeLabel": p.size_label,
            "supplier": p.supplier,
            "picker": self._picker_view(),
            "groupEdit": self._group_view(),
            "receiving": self._admin_panel == AdminPanel.RECEIVING,
            "correcting": self._admin_panel == AdminPanel.CORRECTING,
            "correctionReason": self._correction_reason,
            "correctionReasons": list(CORRECTION_REASONS),
            "category": p.category,
            "weighed": p.weighed,
            "unit": p.unit,
            "tareText": f"{quantity_text(p.tare)} {p.unit}" if p.tare else "none",
            "editingTare": self._admin_panel == AdminPanel.TARE,
            "sellingText": f"Pack: {p.pack_size} a {p.pack_name}"
            if p.pack_size
            else "Decimal quantities"
            if p.decimals
            else "Whole numbers",
            "editingSelling": self._admin_panel == AdminPanel.SELLING,
            "decimals": p.decimals,
            "hasPack": bool(p.pack_size),
            "packName": self._pack_name,
            "packSize": self._entry if self._pack_field == "size" else self._pack_size,
            "packPrice": self._entry if self._pack_field == "price" else self._pack_price,
            "packPriceDisplay": format_entry(self._entry if self._pack_field == "price" else self._pack_price),
            "packField": self._pack_field,
            "packDirty": self._pack_dirty(p),
            "packNotice": self._pack_notice,
            "confirmDiscardPack": self._confirm_discard_pack,
            "threshold": "" if p.low_stock_threshold is None else quantity_text(p.low_stock_threshold),
            "editingThreshold": self._admin_panel == AdminPanel.THRESHOLD,
            "viewingHistory": viewing_history,
            "history": self._stock_history_view(p)
            if viewing_history
            else {"rows": [], "page": 0, "pages": 1, "total": 0},
            "marking": self._admin_panel == AdminPanel.MARKING,
            "marks": [{"key": k, "name": name, "on": k in p.eligible} for k, name in self.till.markable.items()],
            "marksText": self._marks_text(p),
            "hidden": p.hidden,
            "favourite": p.favourite,
            "canMoveFavouriteUp": pinned_at is not None and pinned_at > 0,
            "canMoveFavouriteDown": pinned_at is not None and pinned_at + 1 < len(pinned),
            "page": page,
            "pages": pages,
            "key": p.key,
            "name": p.name,
            "picture": self._product_picture_url(p),
            "price": money(p.price),
            "pricing": pricing,
            # The screens' data is built whoever is at the till, so the cost goes in only for an admin.
            "cost": money(p.cost) if self._elevated and p.cost is not None else "",
            "editingCost": editing_cost,
            "canSaveCost": editing_cost and cost_typed is not None and cost_typed >= 0,
            "costHint": f"Unit cost must be {money(0)} or more." if cost_invalid else "",
            "pictures": self._picture_view(),
            "canSavePrice": pricing and price_typed is not None and price_typed > 0,
            "priceHint": f"Price must be more than {money(0)}." if price_invalid else "",
            "taxOn": self.tax.enabled,
            "taxChoice": "Tax: " + self._choice_name(p.tax),
            "counted": p.stock is not None,
            "stock": "" if p.stock is None else quantity_text(p.stock),
            "exportFiles": self._admin_export_picker.folder_view() if self._admin_export_picker is not None else None,
            "exportKind": self._admin_export_kind,
            "exportFileName": self._admin_export_file_name(),
            "entry": "" if self._discounting == "code" else self._entry,
            "currency": self._currency_view(),
            "adminNotice": self._admin_notice,
        }

    def _picture_view(self) -> dict[str, Any]:
        start = self._picture_page * PICTURES_PER_PAGE
        return {
            "open": self._admin_panel == AdminPanel.PICTURES,
            "busy": self._picture_busy,
            "page": self._picture_page,
            "pages": max(1, (len(self._picture_choices) + PICTURES_PER_PAGE - 1) // PICTURES_PER_PAGE),
            "error": self._picture_error,
            "choices": [
                {"name": name, "source": picker_picture_url(self._picture_batch_id, index, data), "index": index}
                for index, (name, data) in enumerate(self._picture_choices[start : start + PICTURES_PER_PAGE], start)
            ],
        }

    @Slot()
    def openPictures(self) -> None:
        if not (
            self._elevated and self._screen == "admin" and not self._new_name and self._admin_panel == AdminPanel.DETAIL
        ):
            return
        self._set_admin_panel(AdminPanel.PICTURES)
        self._picture_for = self._admin
        self._picture_choices = []
        self._picture_batch_id += 1
        self._picture_page = 0
        self._picture_error = ""
        self.lookForPictures()

    @Slot()
    def lookForPictures(self) -> None:
        if not self._elevated or self._screen != "admin" or self._admin_panel != AdminPanel.PICTURES:
            return
        if self._picture_busy:
            self._emit()
            return
        self._picture_busy = True
        self._picture_choices = []
        self._picture_batch_id += 1
        self._picture_page = 0
        self._picture_error = ""
        self._emit()

        def done(result: Any, error: Exception | None) -> None:
            self._picture_busy = False
            if self._admin_panel == AdminPanel.PICTURES and self._elevated and self._screen == "admin":
                if error is None:
                    self._picture_choices = result
                    self._picture_batch_id += 1
                else:
                    self._picture_error = "Could not look for pictures."
                self._emit()

        self._run_off_thread(lambda: find_pictures(picture_roots()), done)

    @Slot()
    def closePictures(self) -> None:
        self._set_admin_panel(AdminPanel.DETAIL)
        self._emit()

    @Slot(int)
    def turnPictures(self, step: int) -> None:
        pages = max(1, (len(self._picture_choices) + PICTURES_PER_PAGE - 1) // PICTURES_PER_PAGE)
        self._picture_page = max(0, min(self._picture_page + step, pages - 1))
        self._emit()

    @Slot(int)
    def choosePicture(self, index: int) -> None:
        if (
            self._elevated
            and self._screen == "admin"
            and self._admin_panel == AdminPanel.PICTURES
            and self._picture_for == self._admin
            and 0 <= index < len(self._picture_choices)
        ):
            _, picture = self._picture_choices[index]
            product = replace(self.products[self._admin], picture=picture)
            if self._save(lambda: self.till.put_product(product)):
                self.closePictures()

    @Slot()
    def removePicture(self) -> None:
        if self._elevated and self._screen == "admin" and self.products[self._admin].picture:
            product = replace(self.products[self._admin], picture=b"")
            if self._save(lambda: self.till.put_product(product)):
                self._emit()

    def _marks_text(self, product: Product) -> str:
        methods = self.till.markable
        on = sum(key in product.eligible for key in methods)
        if len(methods) == 1:
            return f"{next(iter(methods.values()))}: {'yes' if on else 'no'}"
        return f"Vouchers: {on} of {len(methods)}" if methods else "No vouchers set up"

    def _tax_text(self) -> str:
        sale = self.sale
        if sale.tax_exempt:
            if sale.tax_exempt_reason:
                return f"Exempt \u00b7 {sale.tax_exempt_reason} ({money(0)})"
            return f"Exempt ({money(0)})"
        added = sale.tax_added
        included = sale.tax_included
        if added and included:
            return f"+{money(added)} added \u00b7 {money(included)} included"
        if added:
            return f"+{money(added)} tax added"
        if included:
            return f"Includes {money(included)} tax"
        if any(line.tax_exempt for line in sale.lines):
            reasons = {line.tax_exempt_reason for line in sale.lines if line.tax_exempt and line.tax_exempt_reason}
            if len(reasons) == 1:
                return f"Exempt \u00b7 {next(iter(reasons))} ({money(0)})"
            return f"Exempt ({money(0)})"
        return ""

    def _choice_name(self, choice: str) -> str:
        if choice == NO_TAX:
            return "none"
        key = choice or self.tax.default
        name = next((r.name + " " + _percent(r.points) for r in self.tax.rates if r.key == key), "none")
        return name if choice else f"default ({name})"

    def _tax_view(self) -> dict[str, Any]:
        rate_typed = self._typed_percent() if self._rate is not None else None
        rate_invalid = self._rate is not None and self._entry != "" and (rate_typed is None or rate_typed > 10000)
        return {
            "enabled": self.tax.enabled,
            "included": self.tax.included,
            "noDefault": not self.tax.default,
            "editing": next((r.name for r in self.tax.rates if r.key == self._rate), ""),
            "canSaveRate": self._rate is not None and rate_typed is not None and 0 <= rate_typed <= 10000,
            "rateHint": "Type a percentage from 0 to 100, such as 7.25." if rate_invalid else "",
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
        blocked = self._close_blocked()
        refunds = dict(day.totals.refunds_by_method)
        methods = dict.fromkeys([*dict(day.sales_by_method), *refunds])
        by_method = [
            {
                "method": self._method_name(method),
                "sales": money(dict(day.sales_by_method).get(method, 0)),
                "refunds": money(refunds.get(method, 0)),
            }
            for method in methods
        ]
        method_pages = max((len(by_method) - 1) // CLOSE_METHOD_ROWS + 1, 1)
        method_page = min(self._close_method_page, method_pages - 1)
        paged_methods = by_method[method_page * CLOSE_METHOD_ROWS : (method_page + 1) * CLOSE_METHOD_ROWS]
        diff = 0 if counted is None or stale else counted - day.expected
        since = day.totals.since and datetime.fromisoformat(day.totals.since).astimezone()
        denom_total = denomination_total(self._close_denominations)
        denom_diff = denom_total - day.expected
        denom_status = (
            "Matches expected"
            if denom_diff == 0
            else f"Over by {money(denom_diff)}"
            if denom_diff > 0
            else f"Short by {money(abs(denom_diff))}"
        )
        denom_rows = [
            {
                "cents": denom,
                "label": denomination_label(denom),
                "count": self._close_denominations.get(denom, 0),
                "subtotal": money(denom * self._close_denominations.get(denom, 0)),
            }
            for denom in denominations_for()
        ]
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
            "cashCorrections": money(day.totals.drawer_corrections) if day.totals.drawer_corrections else "",
            **self._corrections_view(
                day.totals.corrections,
                day.totals.drawer_corrections,
                self._reports.book.corrections(self._reports.book.between_closes(0)),
            ),
            "expected": money(day.expected),
            "byMethod": by_method,
            "pagedMethods": paged_methods,
            "methodPage": method_page,
            "methodPages": method_pages,
            "totalSales": money(day.total_sales),
            "totalRefunds": money(day.total_refunds),
            "drawerEvents": day.totals.events,
            "counted": "" if counted is None else money(counted),
            "countedLabel": "Previous count" if stale else "Counted",
            "difference": "" if counted is None or stale else _over_short(diff),
            "hasVariance": diff != 0,
            "stale": stale,
            "mode": self._close_mode,
            "denominations": denom_rows,
            "denominationTotal": money(denom_total),
            "denominationStatus": denom_status,
            "denominationDiff": denom_diff,
            "typing": self._close_typing,
            "typingLabel": denomination_label(self._close_typing) if self._close_typing else "",
            "typingCount": self._close_denominations.get(self._close_typing, 0),
            "confirmClear": self._close_confirm_clear,
            "hasDenominations": denom_total > 0,
            "unsaved": self._close_unsaved(),
            "canSave": True if self._close_mode == "denominations" else self._typed_cents() is not None,
            "canFinish": not blocked,
            "finishReason": blocked,
            "confirming": self._confirming_close and not blocked,
            "canPrint": self.printer is not None,
            "printingXReport": self._x_report_printing,
            "parkedCount": len(self.till.parked),
            "storedValue": (
                f"Gift cards & store credit  \u00b7  Liability {money(day.totals.stored_value.outstanding)}"
                if day.totals.stored_value.any_activity
                else ""
            ),
        }

    def _corrections_view(
        self,
        corrections: Sequence[tuple[str, int]],
        drawer_cash: int,
        entries: Sequence[Corrected] = (),
    ) -> dict[str, Any]:
        note, ways = corrections_listed(corrections, drawer_cash, self._method_name)
        items = [
            {
                "sale": f"Sale {each.sale}",
                "when": f"{each.at:%b} {each.at.day}, {each.at:%H:%M}",
                "change": (
                    f"{self._method_name(each.old_method)} {money(each.old_amount)}"
                    f" to {self._method_name(each.new_method)} {money(each.new_amount)}"
                ),
                "reason": each.reason,
                "by": f"By {each.clerk}, allowed by {each.authorised_by}",
            }
            for each in reversed(entries)
        ]
        return {
            "corrections": corrections_text(corrections, drawer_cash, self._method_name),
            "correctionNote": note,
            "correctionWays": [{"way": way, "amount": amount} for way, amount in ways],
            "correctionEntries": items,
        }

    def _close_done_view(self) -> dict[str, Any]:
        if not self._close_done:
            return {}
        by_method = self._close_done.get("byMethod", [])
        pages = max((len(by_method) - 1) // CLOSE_DONE_METHOD_ROWS + 1, 1)
        page = min(self._close_done_method_page, pages - 1)
        return {
            **self._close_done,
            "pagedMethods": by_method[page * CLOSE_DONE_METHOD_ROWS : (page + 1) * CLOSE_DONE_METHOD_ROWS],
            "methodPage": page,
            "methodPages": pages,
        }

    # ----- what the screens do -----

    @Slot(int)
    def clerkTurn(self, by: int) -> None:
        if self._screen != "start":
            return
        pages = max((len(self.till.clerks()) - 1) // CLERK_PAGE + 1, 1)
        self._clerk_page = max(0, min(self._clerk_page + by, pages - 1))
        self._emit()

    @Slot(str)
    def start(self, clerk: str) -> None:
        if self.till.needs_setup or self._screen != "start" or self._elevated or self._lock is not None:
            return
        person = self.till.people.get(clerk)
        if person is None or person.admin or not person.active:
            return
        pending = self.till.pending
        if pending and clerk != pending.clerk:
            self._emit("Settle the unfinished checkout first.")
            return
        self._elevated = False
        self._admin_actor = ""
        if person.passcode:
            self._lock = Lock("clerk", clerk, then="sell", act=self._restore_checkout if pending else self._sign_in)
        elif pending:
            self._restore_checkout(clerk)
        else:
            self._sign_in(clerk)
        self._emit()

    def _sign_in(self, clerk: str) -> None:
        """Open the sale screen for a clerk.

        What an admin allowed on another clerk's basket is allowed again first, as when that
        clerk's held basket is resumed. Without the admin the basket is held for its own clerk.
        """
        self._elevated = False
        self._admin_actor = ""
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
            self._emit(message)

        self._clerk = ""
        self._ask_admin("", f"An admin allowed {owner} {what} on the basket here.", allowed)
        if self._lock is not None:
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
        if not self._allow_pack_exit(("screen", screen)):
            return
        if (
            self.till.needs_setup
            or (screen == "agent" and self._agent is None)
            or screen == "correction"  # only from a sale, by correctionOpen
            or (screen == "backups" and self.till.backups is None)
        ):
            return
        if (
            (self._screen == "import" and self._importer.busy)
            or (self._screen == "reports" and self._report_busy)
            or (self._screen == "payouts" and self._payout_busy)
            or (self._screen == "admin" and self._admin_export_busy)
        ):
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
            self._clerk, self._settling, self._clerk_page = "", "", 0
        self._entry = ""  # a number half typed on one screen is not carried to the next
        self._close_sell_panels()
        self._set_admin_panel(AdminPanel.DETAIL)
        self._clear_bulk_mode()
        self._drop_new_rate()
        self._ask = None
        self._new_code = None
        self._editing_staff_limit = False
        self._editing_payout_limit = ""
        self._naming, self._new_name, self._new_barcode = None, "", ""
        self._admin_export_picker, self._admin_export_kind = None, ""
        self._drawer_action = None
        self._receipt_preview = {}
        self._clear_admin_home_scan()
        self._branding_preview_theme = None
        self._logo_picker_open = False
        self._confirming_close = False
        self._reset_close_typing()
        if screen == "close" and self._screen != "close":
            self._close_method_page = 0
        if screen != "close_done":
            self._close_done, self._last_z_report, self._close_done_method_page = {}, (), 0
            self._close_done_from_history = False
        self._search_for("")
        self._pay = "card" if self.sale.pending else "cash"
        self._staged_card, self._reversing = "", False
        self._note_for = None
        self._notice, self._short = [], set()
        self._paying_ctrl.reset()
        if screen != "refund" or self._screen != "refund":
            self._refund_return = ""
        if screen == "reports" and self._screen != "reports":
            self._new_reports()  # before the passcode, so that an old report never comes back as today's
        entering_devices = screen == "devices" and self._screen != "devices"
        if entering_devices and self.hardware is None:
            return
        self._clerk_payouts = (
            screen == "payouts"
            and not self._elevated
            and (self._clerk_payouts or self._screen == "sell")
            and bool(self._clerk and self.till.clerk_limits(self._clerk)[0])
        )
        if screen not in ADMIN_SCREENS or self._clerk_payouts:
            self._elevated = False  # leaving the admin screens locks them
            self._admin_actor = ""
        elif not self._elevated:
            self._ask_admin(screen)
            return
        if screen == "refund" and self._screen != "refund":
            self._desk = self._new_desk()
        if screen == "payouts" and self._screen != "payouts":
            self._new_payouts()
            self._payouts.clerk_only = self._clerk_payouts
        if screen == "invoices" and self._screen != "invoices":
            self._new_invoices()
        if screen == "customers" and self._screen != "customers":
            self._new_customers()
        if screen == "methods" and self._screen != "methods":
            self._methods_ctrl.reset()
        if screen != "staff":
            self._payout_panel = False
        if screen == "staff" and self._screen != "staff":
            self._staff_ctrl.reset()
        if screen == "import" and self._screen != "import" and not self._importer.busy:
            self._importer.reset()
        self._admin_notice = ""
        self._screen = screen
        self._emit(" ".join(marks))
        if entering_devices:
            self._scan_devices(keep_message=True)

    @Slot(str)
    def category(self, name: str) -> None:
        self._confirm_clear = False
        self._category = name
        self._search_for("")
        self._emit()

    @Slot()
    def openSearch(self) -> None:
        """Type part of a name or a code on the screen. Keys are left to the scanner, which types too."""
        if self._can_edit():
            self._confirm_clear = False
            self._unknown_code = ""
            self._naming = Naming("search", self._query, hint="Name, code, category, supplier or group.")
            self._emit()

    def _search_for(self, text: str) -> None:
        self._query, self._unknown_code, self._page = text, "", 0
        if self._sell_panel == SellPanel.SIZES:
            self._set_sell_panel(SellPanel.GRID)

    @Slot()
    def clearSearch(self) -> None:
        self._search_for("")
        self._emit()

    @Slot()
    def dismissUnknownCode(self) -> None:
        self._unknown_code = ""
        self._emit()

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
            self._set_admin_panel(AdminPanel.ATTACHING)
            self._attaching, self._attach_picked = code, False

        self._ask_admin("admin", f"To give the code {code[:20]} to a product.", open_list)

    @Slot()
    def cancelAttach(self) -> None:
        if self._admin_panel == AdminPanel.ATTACHING:
            self._set_admin_panel(AdminPanel.DETAIL)
        self._emit()

    @Slot()
    def saveAttached(self) -> None:
        """Save the scanned code as the barcode of the product picked for it."""
        code = self._attaching
        if not self._elevated or self._admin_panel != AdminPanel.ATTACHING or not code or not self._attach_picked:
            return
        if taken := self._code_taken(code):
            self._emit(taken)
            return
        changed = replace(self.products[self._admin], barcode=code)
        if self._save(lambda: self.till.put_product(changed)):
            self._set_admin_panel(AdminPanel.DETAIL)
            self._emit()
            self._admin_notice = f"{changed.name} has the barcode {code[:20]} now."
            self.changed.emit()

    def _code_taken(self, code: str) -> str:
        """Asked as a scan would, so that no two products answer to the same code."""
        other = scanned((p for p in self.products.values() if p.key != self._admin), code)
        return f"{other.name} already has that code." if other is not None else ""

    @Slot(int)
    def turnCategories(self, by: int) -> None:
        """Show more category buttons, and after the last of them the first again."""
        self._confirm_clear = False
        self._tab_page = (self._tab_page_now() + by) % self._tab_pages()
        self._emit()

    @Slot(int)
    def turnPage(self, by: int) -> None:
        self._confirm_clear = False
        self._page = max(min(self._page, self._pages() - 1) + by, 0)
        self._emit()

    @Slot(int)
    def turnCart(self, by: int) -> None:
        """Move the cart view by a page: -1 to older lines, 1 to newer ones."""
        self._confirm_clear = False
        most = max(len(self.sale.lines) - ROWS, 0)
        self._cart_back = max(0, min(self._cart_back - by * ROWS, most))
        self._emit(cart_only=True)

    # ----- discounts -----

    @Slot()
    def openDiscount(self) -> None:
        if self._can_edit() and self.sale.lines:
            self._set_sell_panel(SellPanel.DISCOUNT)
            self._start_discount(None)
            self._emit()

    @Slot()
    def openLineDiscount(self) -> None:
        if self._can_edit() and self._line is not None and 0 <= self._line < len(self.sale.lines):
            index = self._line
            self._set_sell_panel(SellPanel.DISCOUNT)
            self._start_discount(index)
            self._emit()

    def _start_discount(self, index: int | None) -> None:
        self._discounting = "staff" if self.till.staff_discount_limit else "code"
        self._discount_line = index
        self._entry, self._by_amount, self._discount_kind = "", False, "percent"

    @Slot()
    def discountCode(self) -> None:
        if self._sell_panel == SellPanel.DISCOUNT and self._discounting == "staff" and self._can_edit():
            self._discounting, self._entry = "code", ""
            self._emit()

    @Slot()
    def discountStaff(self) -> None:
        if (
            self._sell_panel == SellPanel.DISCOUNT
            and self._discounting == "code"
            and self.till.staff_discount_limit
            and self._can_edit()
        ):
            self._discounting, self._entry = "staff", ""
            self._emit()

    @Slot(int)
    def discountCustom(self, index: int) -> None:
        """A custom amount has no quantity to tap, so its discount opens from the cart."""
        if self._can_edit() and self.sale.lines[index].custom:
            self._set_sell_panel(SellPanel.DISCOUNT)
            self._start_discount(index)
            self._emit()

    @Slot()
    def closeDiscount(self) -> None:
        if self._sell_panel == SellPanel.DISCOUNT:
            self._set_sell_panel(SellPanel.GRID)
        self._emit()

    # ----- tax exemption -----

    def _close_tax_exempt_panel(self) -> None:
        self._tax_exempt_line = None
        self._tax_exempt_approver = ""
        if self._naming and self._naming.purpose == "tax_exempt_ref":
            self._naming = None

    def _open_tax_exempt(self, line_index: int | None, by: str) -> None:
        if not self._can_edit() or not self.sale.lines:
            return
        if line_index is not None:
            if not 0 <= line_index < len(self.sale.lines) or self.sale.tax_exempt:
                return
            line = self.sale.lines[line_index]
            if not line.tax_points and not line.tax_exempt:
                return
            reason = line.tax_exempt_reason or TAX_EXEMPT_REASONS[0]
            ref = line.tax_exempt_ref
        else:
            if (
                not self.tax.enabled
                and not self.sale.tax_exempt
                and not any(line.tax_points for line in self.sale.lines)
            ):
                return
            reason = self.sale.tax_exempt_reason or TAX_EXEMPT_REASONS[0]
            ref = self.sale.tax_exempt_ref
        self._set_sell_panel(SellPanel.TAX_EXEMPT)
        self._tax_exempt_line = line_index
        self._tax_exempt_reason = reason
        self._tax_exempt_ref = ref
        self._tax_exempt_approver = by
        self._approver = by

    @Slot()
    def openTaxExempt(self) -> None:
        if not self._can_edit() or not self.sale.lines:
            return
        if not self.tax.enabled and not self.sale.tax_exempt and not any(line.tax_points for line in self.sale.lines):
            return
        self._ask_admin("", "To change tax exemption.", act=lambda by: self._open_tax_exempt(None, by))

    @Slot()
    def closeTaxExempt(self) -> None:
        if self._sell_panel == SellPanel.TAX_EXEMPT:
            self._set_sell_panel(SellPanel.GRID)
        self._emit()

    @Slot(str)
    def selectTaxExemptReason(self, reason: str) -> None:
        if self._sell_panel == SellPanel.TAX_EXEMPT and self._can_edit() and reason in TAX_EXEMPT_REASONS:
            self._tax_exempt_reason = reason
            self._emit()

    @Slot()
    def editTaxExemptRef(self) -> None:
        if self._sell_panel == SellPanel.TAX_EXEMPT and self._can_edit():
            self._naming = Naming("tax_exempt_ref", self._tax_exempt_ref)
            self._emit()

    @Slot()
    def applyTaxExempt(self) -> None:
        if self._sell_panel != SellPanel.TAX_EXEMPT or not self._can_edit() or not self.sale.lines:
            return
        if not self._tax_exempt_reason:
            return
        self._confirm_clear = False
        self._undo = self._basket()
        by = self._tax_exempt_approver or self._approver
        if self._tax_exempt_line is not None and 0 <= self._tax_exempt_line < len(self.sale.lines):
            self.sale.set_line_tax_exempt(
                self._tax_exempt_line, True, self._tax_exempt_reason, self._tax_exempt_ref, by
            )
        else:
            self.sale.set_tax_exempt(True, self._tax_exempt_reason, self._tax_exempt_ref, by)
        self._set_sell_panel(SellPanel.GRID)
        self._emit()

    @Slot()
    def clearTaxExempt(self) -> None:
        if not self._can_edit():
            return
        if self._tax_exempt_line is not None and 0 <= self._tax_exempt_line < len(self.sale.lines):
            if not self.sale.lines[self._tax_exempt_line].tax_exempt:
                if self._sell_panel == SellPanel.TAX_EXEMPT:
                    self._set_sell_panel(SellPanel.GRID)
                self._emit()
                return
            self._confirm_clear = False
            self._undo = None  # an older basket would take the tax off again, unasked
            self.sale.set_line_tax_exempt(self._tax_exempt_line, False)
            if self._sell_panel == SellPanel.TAX_EXEMPT:
                self._set_sell_panel(SellPanel.GRID)
            self._tax_exempt_ref = ""
            self._emit()
            return
        if not self.sale.tax_exempt:
            if self._sell_panel == SellPanel.TAX_EXEMPT:
                self._set_sell_panel(SellPanel.GRID)
            self._emit()
            return
        self._confirm_clear = False
        self._undo = None  # an older basket would take the tax off again, unasked
        self.sale.set_tax_exempt(False)
        if self._sell_panel == SellPanel.TAX_EXEMPT:
            self._set_sell_panel(SellPanel.GRID)
        self._tax_exempt_ref = ""
        self._emit()

    @Slot()
    def toggleLineTaxExempt(self) -> None:
        if not self._can_edit() or self._line is None or not 0 <= self._line < len(self.sale.lines):
            return
        if self.sale.tax_exempt:
            return
        line = self.sale.lines[self._line]
        if not line.tax_points and not line.tax_exempt:
            return
        index = self._line
        self._ask_admin("", "To change tax exemption.", act=lambda by: self._open_tax_exempt(index, by))

    @Slot()
    def adminDiscount(self) -> None:
        if self._discounting in ("code", "staff") and self._can_edit():
            self._ask_admin("discount")

    @Slot()
    def applyCode(self) -> None:
        if self._discounting != "code" or not self._can_edit() or not self._entry:
            return
        code, self._entry = self._entry, ""
        discount, wait = self.till.try_code(code, self.monotonic(), wall_now=self.now())
        if wait:
            self._emit(f"Too many wrong codes. Wait {wait} seconds.")
            return
        if discount is None:
            self._emit("No discount has that code.")
            return
        if discount.amount and self.sale.amount_used(discount.label, self._discount_line):
            self._emit(f"{discount.label} is already used on this sale.")
            return
        index = self._discount_line
        if (
            index is not None
            and 0 <= index < len(self.sale.lines)
            and self.sale.lines[index].discount_kind == "override"
        ):
            self._emit("The admin set this price. A code cannot change it.")
            return
        label = self._discount_label()
        if label is not None and admin_discount_label(label):
            self._emit("Ask the admin to change this discount.")
            return
        if self._discount_line is not None and 0 <= self._discount_line < len(self.sale.lines):
            self._undo = self._basket_before_discount(self._discount_line)
            kind = "percent" if discount.points else "amount"
            value = discount.points if discount.points else discount.amount
            self.sale.set_line_discount(self._discount_line, kind, value, discount.label)
            self._set_sell_panel(SellPanel.GRID)
        else:
            self.sale.set_discount(discount)
            self._undo = None  # an older basket would bring its older discount
            self._set_sell_panel(SellPanel.GRID)
        self._emit()

    @Slot(bool)
    def discountByAmount(self, by_amount: bool) -> None:
        if (self._sell_panel == SellPanel.DISCOUNT and self._discounting == "admin") or self._new_code:
            self._by_amount, self._entry = by_amount, ""
            self._emit()

    @Slot(str)
    def discountKind(self, kind: str) -> None:
        if (
            self._sell_panel == SellPanel.DISCOUNT
            and self._discounting == "admin"
            and kind in ("percent", "amount", "override")
        ):
            self._discount_kind, self._entry = kind, ""
            self._emit()

    @Slot()
    def applyDiscount(self) -> None:
        if self._sell_panel != SellPanel.DISCOUNT or not self._can_edit() or self._lock:
            return
        if self._discounting == "staff":
            candidate, problem, _ = self._staff_discount()
            if candidate is None:
                self._emit(problem)
                return
            self._undo = self._basket() if self._discount_line is not None else None
            self.sale.lines, self.sale.discount = candidate.lines, candidate.discount
            self.closeDiscount()
            return
        if self._discounting != "admin":
            return
        candidate, cleared = self._admin_discount()
        if candidate is None:
            return
        self._undo = self._basket_before_discount(self._discount_line) if self._discount_line is not None else None
        self.sale.lines, self.sale.discount = candidate.lines, candidate.discount
        self._set_sell_panel(SellPanel.GRID)
        self._emit(STAFF_DISCOUNTS_CLEARED if cleared else "")

    @Slot()
    def removeDiscount(self) -> None:
        if self._sell_panel != SellPanel.DISCOUNT or not self._discounting or not self._can_edit() or self._lock:
            return
        label = self._discount_label()
        if self._discounting != "admin" and label is not None and admin_discount_label(label):
            self._emit("Ask the admin to change this discount.")
            return
        if self._discount_line is not None and 0 <= self._discount_line < len(self.sale.lines):
            self._undo = self._basket_before_discount(self._discount_line)
            self.sale.set_line_discount(self._discount_line)
            self._set_sell_panel(SellPanel.GRID)
            self._emit()
            return
        self.sale.set_discount(None)
        self._undo = None  # an older basket would bring its older discount
        self._set_sell_panel(SellPanel.GRID)
        self._emit()

    def _ask_admin(
        self,
        then: str,
        message: str = "",
        act: Callable[[str], None] | None = None,
        record: Callable[[tuple[Attempt, str]], tuple[Attempt, str]] | None = None,
    ) -> None:
        """Ask for the admin passcode, or on first set-up have one chosen."""
        admins = self.till.admins()
        if not admins:
            self._lock = None
            self._emit("No active account can authorize this action.")
            return
        if any(person.passcode for person in admins):
            self._lock = Lock("admin", then=then, message=message, act=act, record=record)
        else:
            self._lock = Lock("set", admins[0].name, then=then, message=message, act=act, record=record)
        self._emit()

    def _ask_payout(self, question: str) -> None:
        """A clerk confirms their own payout; over the limit, or with no passcode, an admin has to."""
        if all(person.admin for person in self._payout_approvers()):
            over = self._payout_service.refusal(self._clerk, self._payouts.amount_due())
            question += f": {over}" if over else ": you have no passcode yet"
            self._ask_admin("", question, record=self._record_payout)
            return
        self._lock = Lock("payout", self._clerk, message=question, record=self._record_payout)
        self._emit()

    def _payout_approvers(self) -> list[Person]:
        """The signed-in clerk when this payout is within their limit and they have a passcode, else admins."""
        clerk = self.till.people.get(self._clerk)
        due = self._payouts.amount_due()
        within = due > 0 and not self._payout_service.refusal(self._clerk, due)
        if self._clerk_payouts and within and clerk and clerk.active and clerk.passcode and not clerk.admin:
            return [clerk]
        return self.till.admins()

    def _can_edit(self) -> bool:
        """The basket changes only on the sale screen, before any money is involved."""
        return self._screen == "sell" and not self.sale.frozen and self._ask is None and not self._notice

    def _show_last(self) -> None:
        self._cart_back = 0

    def _start_custom(self) -> None:
        self._entry = ""
        self._set_sell_panel(SellPanel.CUSTOM)
        self._custom_label = ""
        self._custom_tax = ""

    @Slot()
    def openCustomAmount(self) -> None:
        if not self._can_edit():
            return
        self._confirm_clear = False
        if self.till.custom_passcode:
            self._ask_admin("custom")
            return
        self._start_custom()
        self._emit()

    @Slot()
    def cancelCustomAmount(self) -> None:
        if self._sell_panel == SellPanel.CUSTOM:
            self._set_sell_panel(SellPanel.GRID)
        self._emit()

    @Slot()
    def editCustomLabel(self) -> None:
        if self._sell_panel == SellPanel.CUSTOM and self._can_edit():
            self._naming = Naming("custom", self._custom_label)
            self._emit()

    @Slot()
    def toggleCustomTax(self) -> None:
        if self._sell_panel != SellPanel.CUSTOM or not self.tax.enabled:
            return
        current = self.tax.rate_for(self._custom_tax)
        if current is not None:
            self._custom_tax = NO_TAX
        elif self.tax.default:
            self._custom_tax = ""
        elif self.tax.rates:
            self._custom_tax = self.tax.rates[0].key
        self._emit()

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
        if self._sell_panel != SellPanel.CUSTOM or not self._can_edit() or not typed or typed > MAX_CUSTOM:
            return
        self._confirm_clear = False
        self.sale.add_custom(typed, self._custom_label, self._custom_tax)
        self._set_sell_panel(SellPanel.GRID)
        self._undo = None
        self._show_last()
        self._emit(self._clear_admin_discount())

    @Slot()
    def toggleCustomPasscode(self) -> None:
        if not self._elevated:
            return
        if self._save(lambda: self.till.set_custom_passcode(not self.till.custom_passcode)):
            self._emit()

    def _open_sizes(self, group: str) -> None:
        if not self._can_edit():
            return
        self._set_sell_panel(SellPanel.SIZES)
        self._unknown_code = ""
        self._size_group, self._size_page = group, 0
        self._emit()

    @Slot()
    def closeSizes(self) -> None:
        if self._sell_panel == SellPanel.SIZES:
            self._set_sell_panel(SellPanel.GRID)
        self._emit()

    @Slot(int)
    def turnSizes(self, by: int) -> None:
        if self._sell_panel != SellPanel.SIZES or self._size_group is None:
            return
        last = self._size_pages() - 1
        self._size_page = max(0, min(self._size_page + by, last))
        self._emit()

    @Slot(str)
    def chooseSize(self, key: str) -> None:
        if not self._can_edit():
            return
        self._add_product(key, close_sizes=True)

    def _add_product(self, key: str, *, close_sizes: bool = False) -> None:
        self._confirm_clear = False
        product = self.products.get(key)
        if product is None or product.hidden:
            self._unknown_code = ""
            name = product.display_name if product else "This product"
            self._emit(f"{name} is not on sale. Nothing was added.")
            return
        cart_only = (
            product.stock is None
            and not close_sizes
            and self._size_group is None
            and self._sell_panel == SellPanel.GRID
            and self._query == ""
            and self._unknown_code == ""
            and self._page == 0
            and self._sell_cache is not None
            and self._sell_cache["scannerProblem"] == self._scanner_problem()
            and self._message == ""
        )
        if self._sell_panel == SellPanel.CUSTOM:
            self._set_sell_panel(SellPanel.GRID)
        if not close_sizes:
            self._search_for("")  # found, so the next item starts from all of them
        if product.weighed:
            self._search_for("")
            self._set_sell_panel(SellPanel.WEIGH)
            self._weigh, self._line, self._entry = key, None, ""
            self._tare_admin_ok, self._weight_admin_ok = False, False
            self._weigh_by("scale" if self._scale_connected() else "manual")
            self._emit()
            return

        def add() -> str:
            self.sale.add(product)
            self._undo = None
            self._show_last()
            self._search_for("")
            return self._clear_admin_discount()

        self._within_stock(key, self.sale.in_basket(key, product) + ONE, add, cart_only=cart_only)

    @Slot(str)
    def tap(self, key: str) -> None:
        if not self._can_edit():
            return
        if key.startswith(GROUP_PREFIX):
            self._open_sizes(key.removeprefix(GROUP_PREFIX))
            return
        self._add_product(key)

    def _within_stock(self, key: str, wanted: int, change: Callable[[], str], *, cart_only: bool = False) -> None:
        """Make the change, asking first if it takes a counted item past its count."""
        product = self.products.get(key)
        stock = product.stock if product is not None else None
        if stock is not None and wanted > max(stock, 0) and key not in self._allowed:
            self._ask = (key, change)
            self._emit()
        else:
            self._emit(change(), cart_only=cart_only)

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
        self._emit(message)

    def _integer_only(self) -> bool:
        """Whether the active keypad accepts whole numbers only (no decimal point)."""
        if self._drawer_action is not None:
            return False
        if self._typing_code():
            return True
        if self._screen == "sell" and self._line is not None:
            product = self._weighing_product()
            return product is not None and not product.weighed and not product.decimals
        if self._screen == "admin" and self._admin_panel == AdminPanel.SELLING:
            return self._pack_field == "size"
        if self._screen == "refund":
            return not self._desk.typing_allows_decimal()
        return False

    def _quantity_places(self) -> int:
        """Decimal places the quantity being typed may have: two for a product sold in decimal amounts."""
        product = None
        if self._screen == "sell":
            product = self._weighing_product()
        elif self._screen == "admin":
            product = self.products.get(self._admin)
        elif self._screen == "payouts":
            product = self.products.get(self._payouts.counting)
        elif self._screen == "refund" and self._desk.typing is not None and self._desk.past is not None:
            return 2 if self._desk.past.decimals[self._desk.typing] else 3
        return 2 if product is not None and product.decimals else 3

    @Slot(str)
    def key(self, pressed: str) -> None:
        if pressed == ":" and not (
            self._screen == "payouts" and self._drawer_action is None and self._payouts.wants_time
        ):
            return
        if self._drawer_action is not None and self._drawer_action.kind == "no_sale":
            return
        if self._screen == "pay" and self._pay == "voucher" and self._drawer_action is None:
            self._paying_ctrl.voucherKey(pressed)
            return
        if self._screen == "admin" and self._admin_panel == AdminPanel.SELLING:
            p = self.products.get(self._admin)
            if p is not None and p.decimals:
                return
        before = self._entry
        prefilled, self._threshold_prefilled = (
            self._admin_panel == AdminPanel.THRESHOLD and self._threshold_prefilled,
            False,
        )
        if pressed == "back":
            self._entry = self._entry[:-1]
            if self._screen == "pay" and self._pay == "giftcard" and self._drawer_action is None:
                self._paying_ctrl.note_gift_card_edit()
        else:
            if prefilled:
                self._entry = ""
            candidate = self._entry + pressed
            if self._screen == "payouts" and self._drawer_action is None and self._payouts.wants_time:
                try:
                    clock_minutes(candidate)
                except ValueError as error:
                    self._emit(str(error))
                    return
                self._entry = candidate
                self._emit()
                return
            if self._integer_only():
                if pressed.isascii() and pressed.isdigit() and len(candidate) <= 8:
                    self._entry = candidate
                    if self._screen == "admin" and self._admin_panel == AdminPanel.SELLING and self._entry != before:
                        self._pack_notice, self._confirm_discard_pack = "", False
                    self._emit()
                return
            quantity = self._drawer_action is None and (
                self._sell_panel == SellPanel.WEIGH
                or self._screen == "refund"
                or (self._screen == "payouts" and self._payouts.wants_quantity)
                or self._admin_panel in ADMIN_QUANTITY_PANELS
            )
            percent = self._drawer_action is None and (
                (self._screen == "tax" and self._rate is not None)
                or (self._screen == "staff" and self._editing_staff_limit)
                or (self._screen == "settings" and bool(self._new_code) and not self._by_amount)
                or (
                    self._screen == "sell"
                    and self._sell_panel == SellPanel.DISCOUNT
                    and (
                        not self._approver
                        or (
                            self._discount_kind == "percent" if self._discount_line is not None else not self._by_amount
                        )
                    )
                )
            )
            places = self._quantity_places() if quantity else (2 if percent else active_currency().decimals)
            try:
                parse_decimal(candidate if candidate != "." else "0.", places)
            except ValueError:
                return
            if len(candidate) <= 8:
                self._entry = candidate
                if self._screen == "pay" and self._pay == "giftcard" and self._drawer_action is None:
                    self._paying_ctrl.note_gift_card_edit()
        if self._screen == "admin" and self._admin_panel == AdminPanel.SELLING and self._entry != before:
            self._pack_notice, self._confirm_discard_pack = "", False
        self._emit()

    @Slot()
    def captureTare(self) -> None:
        product = self._weighing_product()
        if product is None or not product.weighed or not self._can_edit() or not self._scale_connected():
            return
        _, weight, fault = self._sample()
        if weight is None:
            self._emit(fault)
            return
        self._tare_weight, self._tare_source = weight, TARE_SCALE
        self._entering_tare, self._entry = False, ""
        self._emit()

    @Slot()
    def startTypeTare(self) -> None:
        product = self._weighing_product()
        if product is None or not product.weighed or not self._can_edit():
            return
        if self._scale_connected() and self.till.weigh.manual_tare_admin and not self._tare_admin_ok:
            binding = self._weigh_binding()

            def allow_tare(_by: str) -> None:
                if self._sell_panel == SellPanel.WEIGH and self._weigh_binding() == binding:
                    self._tare_admin_ok = True
                    self._entering_tare, self._entry = True, ""

            self._ask_admin("type_tare", act=allow_tare)
            return
        self._entering_tare, self._entry = True, ""
        self._emit()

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
        self._emit()

    @Slot()
    def cancelTare(self) -> None:
        if self._entering_tare:
            self._entering_tare, self._entry = False, ""
            self._emit()

    @Slot()
    def clearTare(self) -> None:
        product = self._weighing_product()
        if product is None or not product.weighed or not self._can_edit():
            return
        self._tare_weight, self._tare_source = 0, TARE_NONE
        self._entering_tare = False
        self._emit()

    @Slot()
    def useManualWeight(self) -> None:
        product = self._weighing_product()
        if product is None or not product.weighed or not self._can_edit():
            return
        if self._scale_connected() and self.till.weigh.manual_weight_admin and not self._weight_admin_ok:
            binding = self._weigh_binding()

            def allow_weight(_by: str) -> None:
                if self._sell_panel == SellPanel.WEIGH and self._weigh_binding() == binding:
                    self._weight_admin_ok = True
                    self._weigh_by("manual")

            self._ask_admin("type_weight", act=allow_weight)
            return
        self._weigh_by("manual")
        self._emit()

    @Slot()
    def useScaleWeight(self) -> None:
        product = self._weighing_product()
        if product is None or not product.weighed or not self._can_edit() or not self._scale_connected():
            return
        self._weigh_by("scale")
        self._emit()

    def _sync_scale_poll(self) -> None:
        if QCoreApplication.instance() is not None:
            product = self._weighing_product()
            weighing = product is not None and product.weighed
            if self.scale is None or not (weighing or self._screen == "devices"):
                self._poll.stop()
            elif not self._poll.isActive():
                self._poll.start()

    @Slot()
    def refreshScale(self) -> None:
        """Show what the scale reads now. A timer calls this while something is weighed."""
        live = self._sample()
        line = self._scale_line() if self._screen == "devices" else self._scale_warning(live[0])
        if live != self._live or line != self._line_shown:
            self._live, self._line_shown = live, line
            self._invalidate_sell_cache()
            self.weighingChanged.emit()

    @Slot()
    def acceptEntry(self) -> None:
        self._confirm_clear = False
        product = self._weighing_product()
        if product is None or not self._can_edit():
            return
        index, weighing = self._line, self._weigh
        if not product.weighed:
            if not self._entry_view().get("valid"):
                return
            quantity = parse_decimal(self._entry, 3)
            self._set_sell_panel(SellPanel.GRID)
            if index is not None:

                def change() -> str:
                    self.sale.set_quantity(index, quantity)
                    self._undo = None
                    return self._clear_admin_discount()

                self._set_quantity(index, quantity, change)
            return

        # Only the weight on the screen is ever billed. Read the scale again, and refuse if it has moved.
        shown, self._live = self._live, self._sample()
        _, net, mode, blocked, _ = self._evaluate_weigh()
        if not blocked and self._weigh_mode == "scale" and self._live != shown:
            blocked = "The weight changed. Check it, then tap Add again."
        if blocked or self._entering_tare or net <= 0:
            self._emit(blocked)
            return
        tare_weight, tare_source = self._tare_weight, self._tare_source
        typed = mode == "manual"
        self._set_sell_panel(SellPanel.GRID)
        if index is not None:

            def change_weighed() -> str:
                self.sale.set_quantity(
                    index,
                    net,
                    tare_weight=tare_weight,
                    tare_source=tare_source,
                    typed_weight=typed,
                )
                self._undo = None
                return self._clear_admin_discount()

            self._set_quantity(index, net, change_weighed)
        elif weighing:

            def add_weighed() -> str:
                self.sale.add(
                    self.products[weighing],
                    net,
                    typed_weight=typed,
                    tare_weight=tare_weight,
                    tare_source=tare_source,
                )
                self._undo = None
                self._show_last()
                return self._clear_admin_discount()

            self._within_stock(weighing, self.sale.in_basket(weighing, product) + net, add_weighed)

    @Slot(int)
    def typeQuantity(self, index: int) -> None:
        if self._can_edit() and not (self.sale.lines[index].custom or self.sale.lines[index].is_gift_card):
            line = self.sale.lines[index]
            self._set_sell_panel(SellPanel.WEIGH)
            self._line, self._weigh, self._entry = index, None, ""
            self._tare_admin_ok, self._weight_admin_ok = False, False
            self._weigh_by("scale" if line.product.weighed and self._scale_connected() else "manual")
            self._emit()

    @Slot()
    def cancelEntry(self) -> None:
        if self._sell_panel == SellPanel.WEIGH:
            self._set_sell_panel(SellPanel.GRID)
        self._emit()

    @Slot(int, int)
    def step(self, index: int, by: int) -> None:
        was_confirm = self._confirm_clear
        self._confirm_clear = False
        line = self.sale.lines[index]
        if line.custom or line.is_gift_card:
            if was_confirm:
                self._emit()
            return
        quantity = line.quantity + by * ONE
        product = line.product
        # A basket from before may hold part of a piece.
        if not (product.weighed or product.decimals) and line.quantity % ONE:
            quantity = (quantity if by > 0 else line.quantity) // ONE * ONE  # to whole pieces
        self._step_to(index, quantity, by, was_confirm)

    @Slot(int, int)
    def stepPack(self, index: int, by: int) -> None:
        """Add or take off one pack's worth of pieces."""
        was_confirm = self._confirm_clear
        self._confirm_clear = False
        line = self.sale.lines[index]
        if not line.product.pack_size or by not in (-1, 1):
            return
        self._step_to(index, line.quantity + by * line.product.pack_size * ONE, by, was_confirm)

    def _step_to(self, index: int, quantity: int, by: int, was_confirm: bool) -> None:
        if self._can_edit() and quantity > 0:

            def change() -> str:
                self.sale.set_quantity(index, quantity)
                self._undo = None
                return self._clear_admin_discount()

            if by > 0:
                self._set_quantity(index, quantity, change)
            else:
                self._emit(change())
        elif was_confirm:
            self._emit()

    def _admins_line_discount(self, line: Line) -> bool:
        """Whether an admin, not a code or staff, allowed a price or discount on this line."""
        return bool(line.discount_kind) and admin_discount_label(line.discount_label)

    def _set_quantity(self, index: int, quantity: int, change: Callable[[], str]) -> None:
        """Change a line's quantity. More with what the admin allowed on it needs the admin again."""
        line = self.sale.lines[index]
        key = line.product.key
        now = self.products.get(key)
        wanted = 0  # nothing off the count, when the product is sold another way since
        if now is not None and now.counted_like(line.product.weighed, line.product.unit):
            wanted = self.sale.in_basket(key, now) - line.quantity + quantity
        if quantity <= line.quantity or not self._admins_line_discount(line):
            self._within_stock(key, wanted, change)
            return

        def approved(by: str) -> None:
            def allowed() -> str:
                message = change()
                line.discount_label = by
                return message

            self._within_stock(key, wanted, allowed)

        if line.discount_kind == "override":
            asked = f"More at {money(line.discount_value)} needs the admin."
        else:
            asked = f"More with {self._line_discount_text(line)} needs the admin."
        self._ask_admin("", asked, approved)

    @Slot(int)
    def remove(self, index: int) -> None:
        if not self._can_edit():
            return
        self._confirm_clear = False
        if len(self.sale.lines) == 1 and not self._let_go():
            return
        self._undo = self._basket()
        if self._line is not None or self._discount_line is not None:
            self._set_sell_panel(SellPanel.GRID)
        self.sale.remove(index)
        message = ""
        if not self.sale.lines:  # nothing said about this basket carries over to the next customer
            self.sale.discount = None
            if self._sell_panel in (SellPanel.DISCOUNT, SellPanel.TAX_EXEMPT):
                self._set_sell_panel(SellPanel.GRID)
            self.sale.note = ""
            self._note_line = None
            self.sale.set_customer(None)
            self.sale.set_tax_exempt(False)
            self._checkout = uuid4().hex
            self._allowed = set()  # nor does the answer to "Sell anyway"
        else:
            message = self._clear_admin_discount()
        self._emit(message)

    @Slot()
    def clear(self) -> None:
        if not self._can_edit() or not self.sale.lines:
            return
        if not self._confirm_clear:
            self._confirm_clear = True
            self._emit()
            return
        self._confirm_clear = False
        if not self._let_go():
            return
        self._undo = self._basket()
        if self._line is not None or self._sell_panel in (SellPanel.DISCOUNT, SellPanel.TAX_EXEMPT):
            self._set_sell_panel(SellPanel.GRID)
        self.sale.lines.clear()
        self.sale.note = ""
        self._note_line = None
        self._checkout = uuid4().hex  # a reversal recorded so far belongs to this customer, not the next
        self.sale.discount = None
        self.sale.set_customer(None)
        self.sale.set_tax_exempt(False)
        self._allowed = set()
        self._emit()

    def _basket_before_discount(self, index: int) -> tuple[list[Line], dict[str, Any]] | None:
        """What Undo may bring back. Never an admin's price or discount that has been taken off since."""
        return None if self._admins_line_discount(self.sale.lines[index]) else self._basket()

    def _basket(self) -> tuple[list[Line], dict[str, Any]]:
        """The basket and everything said about it, so that Undo brings it all back together."""
        kept = {name: getattr(self.sale, name) for name in BASKET_FIELDS}
        return [replace(line) for line in self.sale.lines], kept

    @Slot()
    def undo(self) -> None:
        if self._undo is not None and self._can_edit():
            self._confirm_clear = False
            (self.sale.lines, kept), self._undo = self._undo, None
            for name, value in kept.items():
                setattr(self.sale, name, value)
            self._note_line = None
            if self._line is not None or self._discount_line is not None or self._sell_panel == SellPanel.TAX_EXEMPT:
                self._set_sell_panel(SellPanel.GRID)
            self._emit()

    # ----- parked carts -----

    def _can_hold(self) -> bool:
        busy = self._sell_panel in (SellPanel.WEIGH, SellPanel.CUSTOM)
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
        self._allowed, self._ask, self._undo, self._cart_back = set(), None, None, 0
        self._close_sell_panels()
        self._tax_exempt_reason, self._tax_exempt_ref = TAX_EXEMPT_REASONS[0], ""
        self._notice, self._short = [], set()
        self._unsaved, self._kept, self._restored, self._settling = None, True, False, ""

    @Slot()
    def holdCart(self) -> None:
        """Set the unpaid basket aside in one tap and start an empty one."""
        if self._can_hold():
            self._emit(self._park(self._clerk))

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
        if self._sell_panel != SellPanel.PARKED:
            self._set_sell_panel(SellPanel.PARKED)
            self._parked_page = 0
        else:
            self._confirm_clear = False
            self._set_sell_panel(SellPanel.GRID)
        self._emit()

    @Slot()
    def closeParked(self) -> None:
        if self._sell_panel == SellPanel.PARKED:
            self._set_sell_panel(SellPanel.GRID)
        self._emit()

    @Slot(int)
    def turnParked(self, by: int) -> None:
        last = self._parked_pages() - 1
        self._parked_page = max(0, min(self._parked_page + by, last))
        self._confirm_discard = None
        self._emit()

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
        self._emit(message)

    def _resume(self, parked_id: int, code: str, *, verified: tuple[Attempt, str] | None = None) -> tuple[Attempt, str]:
        current = (self.sale, self._checkout, self._active) if self.sale.lines else None
        resumed, attempt, problem = self.till.resume(
            parked_id, self._clerk, current, code, self.now(), verified=verified
        )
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
        sale.note = cart.sale_note
        sale.customer_id = cart.customer_id
        sale.customer_name = cart.customer_name
        sale.tax_exempt = cart.tax_exempt
        sale.tax_exempt_reason = cart.tax_exempt_reason
        sale.tax_exempt_ref = cart.tax_exempt_ref
        sale.tax_exempt_by = cart.tax_exempt_by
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
            text = money(product.price) + (f" / {product.unit}" if product.weighed else "")
            if product.pack_size:
                text += f", {money(product.pack_price)} for {product.pack_size}"
            return text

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
        self._emit()

    @Slot(bool)
    def answerNotice(self, go_on: bool) -> None:
        """Go on with the resumed basket, or hold it again."""
        if not self._notice:
            return
        if go_on:
            self._allowed |= self._short
        self._notice, self._short = [], set()
        if go_on:
            self._emit()
        else:
            self.holdCart()

    @Slot(int)
    def askDiscardParked(self, parked_id: int) -> None:
        if self._sell_panel == SellPanel.PARKED:
            self._confirm_discard = parked_id
            self._emit()

    @Slot()
    def cancelDiscardParked(self) -> None:
        self._confirm_discard = None
        self._emit()

    @Slot(int)
    def confirmDiscardParked(self, parked_id: int) -> None:
        if self._confirm_discard != parked_id:
            return
        if self._save(lambda: self.till.discard_parked(parked_id)):
            self._confirm_discard = None
            self._parked_page = min(self._parked_page, self._parked_pages() - 1)
            self._emit()

    @Slot(int)
    def editParkedNote(self, parked_id: int) -> None:
        cart = next((c for c in self.till.parked if c.id == parked_id), None)
        if cart is None:
            return
        self._note_for = parked_id
        self._confirm_discard = None
        self._naming = Naming(
            "note",
            cart.note,
            hint=f"Leave blank to clear. Up to {MAX_NOTE} characters.",
            max_length=MAX_NOTE,
        )
        self._emit()

    @Slot(int)
    def editLineNote(self, index: int) -> None:
        if not self._can_edit() or not (0 <= index < len(self.sale.lines)):
            return
        self._confirm_clear = False
        self._note_line = index
        line = self.sale.lines[index]
        self._naming = Naming(
            "line_note",
            line.note,
            title=f"Note for {line.product.display_name}",
            hint=f"Leave blank to clear. Up to {MAX_NOTE} characters.",
            max_length=MAX_NOTE,
        )
        self._emit()

    @Slot()
    def editSaleNote(self) -> None:
        if not self._can_edit() or not self.sale.lines:
            return
        self._confirm_clear = False
        self._note_line = None
        self._naming = Naming(
            "sale_note",
            self.sale.note,
            title="Note for this sale",
            hint=f"Leave blank to clear. Up to {MAX_NOTE} characters.",
            max_length=MAX_NOTE,
        )
        self._emit()

    # ----- paying -----

    def _split(self) -> int:
        typed = self._typed_cents()
        return typed if typed else self.sale.due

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
            self._paying_ctrl.startCard()
            return
        if mode not in ("cash", "others"):
            return
        self._pay = mode
        self._staged_card, self._reversing, self._entry = "", False, ""  # an amount is typed for one mode alone
        self._paying_ctrl.reset()
        self._emit()

    @Slot()
    def startReverse(self) -> None:
        if self._reversing or not self.sale.reversible:
            return
        self._reversing, self._staged_card, self._entry = True, "", ""
        self._reversal, self._voided, self._reversal_page = uuid4().hex, set(), 0
        self._emit()

    @Slot(int)
    def turnReversal(self, by: int) -> None:
        last = max(len(self.sale.payments) - 1, 0) // REVERSAL_ROWS
        self._reversal_page = max(0, min(self._reversal_page + by, last))
        self._emit()

    @Slot(int)
    def toggleVoided(self, index: int) -> None:
        """The clerk says this card payment was voided on the terminal, or takes that back."""
        if not self._reversing or not 0 <= index < len(self.sale.payments):
            return
        if self.sale.payments[index].method in CARDS:
            self._voided ^= {index}
            self._emit()

    @Slot()
    def cancelReverse(self) -> None:
        if self._reversing:
            self._reversing = False
            self._emit()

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
        self.sale.cash_step = self.till.cash_step
        done = "Payments reversed. The basket is unlocked."
        key = "Open the drawer with its key." if cash_back and not self.till.has_drawer else ""
        details = "\n".join(filter(None, (key, problem)))
        message = f"{done}\n{details}" if details else done
        self._emit(message if problem else Good(message))

    @Slot(int)
    def quickCash(self, cents: int) -> None:
        value = cents or self.sale.cash_due
        self._entry = str(value) if active_currency().decimals == 0 else f"{value // 100}.{value % 100:02d}"
        self._reversing = False
        self._emit()

    @Slot()
    def acceptCash(self) -> None:
        if self.sale.pending is not None or not self._pay_view()["canAccept"]:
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
            self._emit(" ".join(["Not approved. Nothing was taken.", *self._take_marks()]))
        else:
            self._emit("Check the terminal's record before going on. This payment stays pending.")

    # ----- devices -----

    def _open_devices(self) -> None:
        """Set up the printer, drawer and scale as the settings say, letting go of the ones before."""
        assert self.hardware is not None
        self._close_devices()
        self._devices = self.hardware.open(self.till.devices)
        with self._scale_lock:
            self._opened_scale = self._devices.scale
        self.printer, self.scale = self._devices.printer, self._devices.scale
        self.till.use_drawer(self._devices.drawer)

    def _reopen_printer(self, settings: DeviceSettings) -> None:
        """Rebuild only the printer and drawer, keeping the active scale untouched."""
        assert self.hardware is not None
        printer, drawer = self.hardware.open_printer(settings)
        current_scale = self._devices.scale if self._devices is not None else None
        self._devices = Devices(printer, drawer, current_scale)
        self.printer = printer
        self.till.use_drawer(drawer)

    def _reopen_scale(self, settings: DeviceSettings) -> None:
        """Close the previous scale and open the new one on a serialized background worker."""
        hardware = self.hardware
        assert hardware is not None
        with self._scale_lock:
            self._scale_generation += 1
            generation = self._scale_generation
        if self._devices is not None:
            self._devices = Devices(self._devices.printer, self._devices.drawer, None)
        self.scale = None
        self._line_shown = ""

        def swap() -> SerialScale | None:
            with self._scale_lock:
                previous = self._opened_scale
                self._opened_scale = None
            if previous is not None:
                previous.close()
            with self._scale_lock:
                if self._closed or self._scale_generation != generation:
                    return None
            opened = hardware.open_scale(settings)
            if opened is None:
                return None
            with self._scale_lock:
                if self._closed or self._scale_generation != generation:
                    keep = False
                else:
                    self._opened_scale = opened
                    keep = True
            if not keep:
                opened.close()
                return None
            return opened

        def done(opened: Any, error: Exception | None) -> None:
            with self._scale_lock:
                stale = self._closed or self._scale_generation != generation
            if stale:
                return
            if error is not None:
                logging.getLogger(__name__).warning("Could not open the scale: %s", error)
                self.scale = None
            else:
                self.scale = opened
                if self._devices is not None:
                    self._devices = Devices(self._devices.printer, self._devices.drawer, opened)
            self._sync_scale_poll()
            self.refreshScale()

        self._run_off_thread(swap, done, executor=self._scale_executor)

    def stop_timers(self) -> None:
        """Stop the UI timers so a closed window does not leave active timers behind."""
        self._idle.stop()
        self._poll.stop()
        self._lockout_timer.stop()
        self._agent_poll.stop()
        self._backups.stop_timer()

    def close(self) -> None:
        """Stop timers, cancel pending UI work, finish final backup and drawer work, and release devices."""
        if self._closed:
            return
        self._closed = True
        with self._scale_lock:
            self._scale_generation += 1
        self.stop_timers()
        self._cancel_pending_bg_jobs()
        self._backups.take_last_copy()
        if self._agent is not None:
            try:
                self._agent.desk.reset(wait=True)  # gives up after a while, so the till can still close
            except (OSError, ValueError) as error:
                logging.getLogger(__name__).warning("Could not clear the agent exchange: %s", error)
        # Signal every pool to stop accepting work and cancel queued cancellable futures immediately.
        self._bg_executor.shutdown(wait=False, cancel_futures=True)
        self._passcode_executor.shutdown(wait=False, cancel_futures=True)
        self._backup_executor.shutdown(wait=False, cancel_futures=True)
        for retired in self._retired_backup_executors:
            retired.shutdown(wait=False, cancel_futures=True)
        self._retired_backup_executors.clear()
        self._drawer_executor.shutdown(wait=False, cancel_futures=False)
        self._scale_executor.shutdown(wait=False, cancel_futures=True)
        # Wait under a single shared deadline so healthy pulses/jobs drain cleanly while hung I/O is given up on.
        deadline = monotonic() + BG_CLOSE_WAIT
        pools = [self._drawer_executor, self._scale_executor, self._passcode_executor, self._bg_executor]
        if not self._backups.timed_out:
            pools.append(self._backup_executor)
        for pool in pools:
            remaining = deadline - monotonic()
            if remaining <= 0:
                break
            pool.shutdown(wait=True, timeout=remaining)
        self._backups.release()
        self._config.release()
        self._close_devices()

    def _close_devices(self) -> None:
        with self._scale_lock:
            self._scale_generation += 1
            opened_scale = self._opened_scale
            self._opened_scale = None
        devices = self._devices
        self._devices = None
        self.scale = None
        if opened_scale is not None:
            opened_scale.close()
        if devices is not None and devices.scale is not None and devices.scale is not opened_scale:
            devices.close()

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
        printer_selected_changed = settings.printer != before.printer
        printer_changed = (settings.printer, settings.columns) != (before.printer, before.columns)
        printer_or_drawer_changed = printer_changed or settings.drawer != before.drawer
        scale_changed = (settings.scale_port, settings.scale_baud) != (before.scale_port, before.scale_baud)
        if self._save(lambda: self.till.set_devices(settings)):
            if printer_changed:
                self._test_print = None
            if printer_selected_changed:
                self._printer_probe = None
            if printer_or_drawer_changed:
                self._reopen_printer(settings)
            if scale_changed:
                self._reopen_scale(settings)
            self._emit()
            if printer_selected_changed and isinstance(self.printer, EscposPrinter):
                self._probe_printer()

    @Slot()
    def nextPrinter(self) -> None:
        if not self._devices_scanned or self._device_scan is not None:
            return
        self._set_devices(printer=after(self.till.devices.printer, ["", *self._found_printers]))

    @Slot()
    def togglePaper(self) -> None:
        self._set_devices(columns=after(self.till.devices.columns, PAPER_COLUMNS))

    @Slot()
    def toggleDrawerPluggedIn(self) -> None:
        self._set_devices(drawer=not self.till.devices.drawer)

    @Slot()
    def nextScalePort(self) -> None:
        if not self._devices_scanned or self._device_scan is not None:
            return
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
            self._emit()

    @Slot()
    def rescanDevices(self) -> None:
        self._scan_devices()

    def _scan_devices(self, *, keep_message: bool = False) -> None:
        hardware = self.hardware
        if not (self._elevated and self._screen == "devices") or hardware is None or self._device_scan is not None:
            return
        carried = self._message if keep_message else ""
        request = self._device_scan = object()

        def scan() -> tuple[list[str], list[str], str]:
            try:
                printers = list(hardware.printers())
            except DeviceError as problem:
                return [], list(hardware.ports()), str(problem)
            return printers, list(hardware.ports()), ""

        def done(result: Any, error: Exception | None) -> None:
            if self._device_scan is not request:
                return
            self._device_scan = None
            if not (self._elevated and self._screen == "devices"):
                return
            keep = carried if carried and self._message == carried else ""
            if error is not None:
                problem = str(error) if isinstance(error, DeviceError) else "Could not scan for devices."
                self._emit(f"{keep} {problem}" if keep else problem)
                return
            printers, ports, warning = result
            self._found_printers = list(printers)
            self._found_ports = list(ports)
            self._devices_scanned = True
            if warning:
                self._emit(f"{keep} {warning}" if keep else warning)
                return
            summary = scan_summary(len(self._found_printers), len(self._found_ports))
            self._emit(f"{keep} {summary}" if keep else Good(summary))
            if isinstance(self.printer, EscposPrinter):
                self._probe_printer()

        self._emit(carried)
        self._run_off_thread(scan, done)

    def _probe_printer(self) -> None:
        printer = self.printer
        if not (self._elevated and self._screen == "devices") or not isinstance(printer, EscposPrinter):
            self._printer_probe = None
            return
        drawer = self._devices.drawer if self._devices is not None else None
        request = self._printer_probe = object()
        gate = self._printer_gate()

        def work() -> PrinterReadiness:
            deadline = monotonic() + PRINTER_WAIT
            result: list[PrinterReadiness] = []

            def run_probe() -> None:
                readiness = printer.refresh_status(deadline=deadline)
                if drawer is not None:
                    drawer.update_readiness(readiness)
                result.append(readiness)

            try:
                gate.call(run_probe, deadline=deadline)
            except DeviceError as error:
                readiness = readiness_from_error(error)
                printer.update_readiness(readiness)
                if drawer is not None:
                    drawer.update_readiness(readiness)
                return readiness
            return result[0]

        def done(_result: Any, error: Exception | None) -> None:
            if self._printer_probe is not request:
                return
            self._printer_probe = None
            if not (self._elevated and self._screen == "devices"):
                return
            if error is not None:
                logging.getLogger(__name__).warning("printer probe failed: %s", type(error).__name__)
            self._emit(self._message)

        self._emit(self._message)
        self._run_off_thread(work, done)

    @Slot()
    def testPrinter(self) -> None:
        printer = self.printer
        if not (self._elevated and self._screen == "devices") or printer is None or self._test_print is not None:
            return

        self._printer_probe = None
        drawer = self._devices.drawer if self._devices is not None else None
        request = self._test_print = object()

        gate = self._printer_gate()
        currency = active_currency()
        slip = test_slip()

        def work() -> None:
            self._send_receipt(printer, gate, slip, currency=currency)
            if isinstance(printer, EscposPrinter):
                deadline = monotonic() + PRINTER_WAIT

                def run_probe() -> None:
                    readiness = printer.refresh_status(deadline=deadline)
                    if drawer is not None:
                        drawer.update_readiness(readiness)

                # Print was already accepted; leave readiness unconfirmed if post-print probe fails.
                with suppress(DeviceError):
                    gate.call(run_probe, deadline=deadline)

        def done(_result: Any, error: Exception | None) -> None:
            if self._test_print is not request:
                return
            self._test_print = None
            if drawer is not None and isinstance(printer, EscposPrinter) and printer.readiness is not None:
                drawer.update_readiness(printer.readiness)
            if error is None:
                self._emit(Good("Sent to the printer. Check the paper."))
            else:
                self._emit(str(error) if isinstance(error, DeviceError) else "The test slip did not print.")

        self._emit()
        self._run_off_thread(work, done)

    # ----- shop & receipts -----

    def _shop_preview_lines(self) -> tuple[str, ...]:
        when = datetime.fromtimestamp(self.now()).strftime("%Y-%m-%d %H:%M")
        clerk = self._seller or next(iter(self.till.clerks()), "Alex")
        return sample_receipt(self.till.shop_profile, when=when, clerk=clerk)

    def _reset_close_denominations(self) -> None:
        self._close_denominations = dict.fromkeys(denominations_for(), 0)
        self._close_saved_counts = dict(self._close_denominations)

    def _reconcile_close_after_currency_change(self) -> None:
        """Reset in-memory close state after a currency switch atomically invalidated any persisted drawer count."""
        self._day_close.reset_count()
        self._reset_close_denominations()
        self._reset_close_typing()
        self._confirming_close = False

    def _shop_view(self) -> dict[str, Any]:
        profile = self.till.shop_profile
        headers = profile.header_lines
        spec = currency_spec(profile.currency_code)
        locked = self.till.currency_precision_locked
        columns = self.till.devices.columns
        preview_rows = [
            row for line in self._shop_preview_lines() for row in lay_out(line, columns, encoding=spec.escpos_codepage)
        ]
        barcode = sample_receipt_barcode()
        bars, modules = code128b_bars(barcode)
        return {
            "name": profile.name,
            "headerLine1": headers[0] if len(headers) > 0 else "",
            "headerLine2": headers[1] if len(headers) > 1 else "",
            "footer": profile.receipt_footer,
            "currencyCode": spec.code,
            "currencyName": spec.name,
            "currencySymbol": spec.symbol,
            "currencySummary": self._currency_summary(spec.code),
            "currencyPresets": [
                {
                    "code": preset.code,
                    "label": f"{preset.code} {preset.symbol}",
                    "on": preset.code == spec.code,
                    "enabled": not (locked and preset.decimals != spec.decimals),
                }
                for code in QUICK_CURRENCIES
                for preset in (CURRENCIES[code],)
            ],
            "currencyPrecisionLocked": locked,
            "currencyLockNote": (
                "Decimal places are locked after sales or products exist. Start a new till database to switch between 0 and 2 decimals."
                if locked
                else ""
            ),
            "currencyPicker": self._currency_picker_view(spec.code, locked=locked),
            "cashStep": profile.cash_step,
            "cashSteps": [{"step": s, "label": cash_step_label(s, spec)} for s in spec.cash_steps],
            "terms": [
                {"key": key, "label": label, "on": key == self.till.invoice_default_terms} for key, label, _ in TERMS
            ],
            "preview": "\n".join(preview_rows),
            "printerNote": spec.escpos_note,
            "receiptLogoSource": self._receipt_logo_preview_source(),
            "barcode": barcode,
            "barcodeBars": bars,
            "barcodeModules": modules,
            "hasPrinter": self.printer is not None,
            "printing": self._test_print is not None and self._screen == "shop",
        }

    def _save_shop_profile(self, profile: ShopProfile) -> str:
        before_step = self.till.shop_profile.cash_step
        before_currency = self.till.shop_profile.currency_code
        try:
            self.till.set_shop_profile(profile)
        except (SaveFailed, ValueError) as error:
            return f"Not saved: {error}"
        if self.till.shop_profile.cash_step != before_step:
            self._apply_cash_step()
        if self.till.shop_profile.currency_code != before_currency:
            self._reconcile_close_after_currency_change()
        return ""

    def _edit_shop_profile_field(
        self,
        text: str,
        *,
        title: str,
        hint: str,
        update: Callable[[ShopProfile, str], ShopProfile],
        empty_error: str = "",
    ) -> None:
        if not (self._elevated and self._screen == "shop"):
            return

        def done(value: str) -> str:
            if empty_error and not value:
                return empty_error
            return self._save_shop_profile(update(self.till.shop_profile, value))

        self._open_naming("shop_profile", text, title=title, hint=hint, done=done)

    @Slot()
    def editShopName(self) -> None:
        self._edit_shop_profile_field(
            self.till.shop_profile.name,
            title="Shop name",
            hint="Shown on the till screens and printed receipts.",
            update=lambda profile, text: replace(profile, name=text),
            empty_error="Type a shop name.",
        )

    @Slot(int)
    def editReceiptHeader(self, line_index: int) -> None:
        if line_index not in (0, 1):
            return
        headers = list(self.till.shop_profile.header_lines)
        while len(headers) < 2:
            headers.append("")

        def update(profile: ShopProfile, text: str) -> ShopProfile:
            updated = list(headers)
            updated[line_index] = text
            header = "\n".join(line for line in updated if line)
            return replace(profile, receipt_header=header)

        self._edit_shop_profile_field(
            headers[line_index],
            title="Receipt header" if line_index == 0 else "Receipt header (line 2)",
            hint="Optional address, phone number, or tax ID. Leave blank to remove.",
            update=update,
        )

    @Slot()
    def editReceiptFooter(self) -> None:
        self._edit_shop_profile_field(
            self.till.shop_profile.receipt_footer,
            title="Receipt footer",
            hint="Optional return policy or thank-you note. Leave blank to remove.",
            update=lambda profile, text: replace(profile, receipt_footer=text),
        )

    @Slot(int)
    def setCashStep(self, step: int) -> None:
        if not (self._elevated and self._screen == "shop") or step not in CASH_STEPS:
            return
        problem = self._save_shop_profile(replace(self.till.shop_profile, cash_step=step))
        self._emit(problem)

    @Slot(str)
    def setDefaultInvoiceTerm(self, term: str) -> None:
        if not (self._elevated and self._screen == "shop") or term not in TERM_DAYS:
            return
        problem = ""
        try:
            self.till.set_invoice_default_terms(term)
        except (SaveFailed, ValueError) as error:
            problem = f"Not saved: {error}"
        self._emit(problem)

    @Slot()
    def printTestReceipt(self) -> None:
        printer = self.printer
        if not (self._elevated and self._screen == "shop") or printer is None or self._test_print is not None:
            return
        lines = self._shop_preview_lines()
        request = self._test_print = object()

        def done(_result: Any, error: Exception | None) -> None:
            if self._test_print is not request:
                return
            self._test_print = None
            if error is None:
                self._emit(Good("Test receipt sent to printer."))
            else:
                self._emit(str(error) if isinstance(error, DeviceError) else "The test receipt did not print.")

        gate = self._printer_gate()
        barcode = sample_receipt_barcode()
        currency = active_currency()
        logo = self._active_receipt_logo()
        self._emit()
        self._run_off_thread(
            lambda: self._send_receipt(printer, gate, lines, barcode=barcode, currency=currency, logo=logo),
            done,
        )

    # ----- theme & merchant branding -----

    def _active_theme_key(self) -> str:
        if self._elevated and self._screen == "branding" and self._branding_preview_theme:
            return self._branding_preview_theme
        return self.till.branding.theme

    def _active_receipt_logo(self) -> bytes:
        branding = self.till.branding
        return branding.logo_png if branding.receipt_logo and branding.logo_png else b""

    def _receipt_logo_preview_source(self) -> str:
        branding = self.till.branding
        if not (branding.receipt_logo and branding.logo_png):
            return ""
        return receipt_logo_preview_url(branding.logo_png, self.till.devices.columns)

    def _branding_view(self) -> dict[str, Any]:
        branding = self.till.branding
        active_key = self._active_theme_key()
        previewing = self._branding_preview_theme is not None and self._branding_preview_theme != branding.theme
        start = self._logo_picker_page * PICTURES_PER_PAGE
        pages = max(1, (len(self._logo_picker_choices) + PICTURES_PER_PAGE - 1) // PICTURES_PER_PAGE)
        columns = self.till.devices.columns
        headers = self.till.shop_profile.header_lines
        header_preview = [self.till.shop_profile.name or demo.SHOP, *headers]
        return {
            "savedTheme": branding.theme,
            "activeTheme": active_key,
            "savedThemeName": resolve_theme(branding.theme).name,
            "activeThemeName": resolve_theme(active_key).name,
            "previewing": previewing,
            "isDefault": branding.theme == DEFAULT_THEME_KEY and not previewing,
            "presets": [
                {
                    "key": preset.key,
                    "name": preset.name,
                    "description": preset.description,
                    "swatches": list(preset.swatches),
                    "saved": preset.key == branding.theme,
                    "active": preset.key == active_key,
                }
                for preset in THEME_PRESETS
            ],
            "hasLogo": branding.has_logo,
            "logoSource": logo_picture_url(branding.logo_png),
            "receiptLogo": branding.receipt_logo,
            "receiptLogoSource": (receipt_logo_preview_url(branding.logo_png, columns) if branding.has_logo else ""),
            "receiptColumns": columns,
            "headerPreview": "\n".join(line for line in header_preview if line),
            "pickerOpen": self._logo_picker_open,
            "picker": {
                "busy": self._logo_picker_busy,
                "error": self._logo_picker_error,
                "page": self._logo_picker_page,
                "pages": pages,
                "choices": [
                    {
                        "name": name,
                        "source": logo_picker_url(self._logo_picker_batch_id, index, data),
                        "index": index,
                    }
                    for index, (name, data) in enumerate(
                        self._logo_picker_choices[start : start + PICTURES_PER_PAGE], start
                    )
                ],
            },
        }

    def _save_branding(self, settings: BrandingSettings, *, ok_message: str = "") -> bool:
        try:
            self.till.set_branding(settings)
        except (SaveFailed, ValueError) as error:
            self._emit(f"Not saved: {error}")
            return False
        self._emit(Good(ok_message) if ok_message else "")
        return True

    @Slot(str)
    def previewTheme(self, key: str) -> None:
        if not (self._elevated and self._screen == "branding") or not valid_theme_key(key):
            return
        self._branding_preview_theme = None if key == self.till.branding.theme else key
        self._emit()

    @Slot()
    def saveTheme(self) -> None:
        if not (self._elevated and self._screen == "branding"):
            return
        chosen = self._branding_preview_theme or self.till.branding.theme
        if not valid_theme_key(chosen):
            return
        updated = replace(self.till.branding, theme=chosen)
        self._branding_preview_theme = None
        self._save_branding(updated, ok_message=f"Theme saved: {resolve_theme(chosen).name}.")

    @Slot()
    def cancelThemePreview(self) -> None:
        if not (self._elevated and self._screen == "branding"):
            return
        self._branding_preview_theme = None
        self._emit()

    @Slot()
    def resetTheme(self) -> None:
        if not (self._elevated and self._screen == "branding"):
            return
        self._branding_preview_theme = None
        updated = replace(self.till.branding, theme=DEFAULT_THEME_KEY)
        self._save_branding(updated, ok_message="Theme reset to Classic NAPOS.")

    @Slot()
    def openLogoPicker(self) -> None:
        if not (self._elevated and self._screen == "branding"):
            return
        self._logo_picker_open = True
        self._logo_picker_choices = []
        self._logo_picker_batch_id += 1
        self._logo_picker_page = 0
        self._logo_picker_error = ""
        self.lookForLogos()

    @Slot()
    def lookForLogos(self) -> None:
        if not (self._elevated and self._screen == "branding" and self._logo_picker_open):
            return
        if self._logo_picker_busy:
            self._emit()
            return
        self._logo_picker_busy = True
        self._logo_picker_choices = []
        self._logo_picker_batch_id += 1
        self._logo_picker_page = 0
        self._logo_picker_error = ""
        self._emit()

        def done(result: Any, error: Exception | None) -> None:
            self._logo_picker_busy = False
            if self._elevated and self._screen == "branding" and self._logo_picker_open:
                if error is None:
                    self._logo_picker_choices = result
                    self._logo_picker_batch_id += 1
                else:
                    self._logo_picker_error = "Could not look for logo images."
                self._emit()

        self._run_off_thread(lambda: find_logos(picture_roots()), done)

    @Slot()
    def closeLogoPicker(self) -> None:
        if not (self._elevated and self._screen == "branding"):
            return
        self._logo_picker_open = False
        self._emit()

    @Slot(int)
    def turnLogos(self, step: int) -> None:
        if not (self._elevated and self._screen == "branding" and self._logo_picker_open):
            return
        pages = max(1, (len(self._logo_picker_choices) + PICTURES_PER_PAGE - 1) // PICTURES_PER_PAGE)
        self._logo_picker_page = max(0, min(self._logo_picker_page + step, pages - 1))
        self._emit()

    @Slot(int)
    def chooseLogo(self, index: int) -> None:
        if not (
            self._elevated
            and self._screen == "branding"
            and self._logo_picker_open
            and 0 <= index < len(self._logo_picker_choices)
        ):
            return
        _, logo_png = self._logo_picker_choices[index]
        updated = replace(self.till.branding, logo_png=logo_png)
        if self._save_branding(updated, ok_message="Merchant logo saved."):
            self._logo_picker_open = False
            self._emit(Good("Merchant logo saved."))

    def import_logo_file(self, path_text: str) -> None:
        if not (self._elevated and self._screen == "branding"):
            return
        cleaned = path_text.strip()
        if not cleaned:
            self._emit("Choose a logo file.")
            return
        try:
            logo_png = read_logo(Path(cleaned))
        except ValueError as error:
            self._emit(str(error))
            return
        updated = replace(self.till.branding, logo_png=logo_png)
        if self._save_branding(updated, ok_message="Merchant logo saved."):
            self._logo_picker_open = False

    @Slot()
    def removeLogo(self) -> None:
        if not (self._elevated and self._screen == "branding") or not self.till.branding.has_logo:
            return
        updated = replace(self.till.branding, logo_png=b"", receipt_logo=False)
        self._save_branding(updated, ok_message="Merchant logo removed.")

    @Slot()
    def toggleReceiptLogo(self) -> None:
        if not (self._elevated and self._screen == "branding"):
            return
        if not self.till.branding.has_logo:
            self._emit("Add a merchant logo first.")
            return
        want = not self.till.branding.receipt_logo
        updated = replace(self.till.branding, receipt_logo=want)
        note = "Receipt header logo enabled." if want else "Receipt header logo disabled."
        self._save_branding(updated, ok_message=note)

    # ----- scanner, receipt printer -----

    def _keypad_active(self) -> bool:
        """Whether a screen or panel with an active Keypad.qml is shown without a modal overlay."""
        if self._lock is not None or self._naming is not None:
            return False
        if self._drawer_action is not None:
            action = self._drawer_action
            return not action.done and not action.asking and action.kind != "no_sale"
        screen = self._screen
        if screen == "sell":
            if self._ask is not None or self._notice or self._sell_panel not in SELL_KEYPAD_PANELS:
                return False
            if self._sell_panel in (SellPanel.DISCOUNT, SellPanel.CUSTOM, SellPanel.GIFT_CARD_SELL):
                return True
            product = self._weighing_product()
            if product is None:
                return False
            if not product.weighed:
                return True
            return self._entering_tare or not (self._live[0] and self._weigh_mode == "scale")
        if screen == "pay":
            return not self._reversing and self._pay in ("cash", "others", "amount", "voucher")
        if screen == "close":
            return True
        if screen == "admin":
            return self._admin_panel in ADMIN_KEYPAD_PANELS
        if screen == "settings":
            return self._new_code is not None
        if screen == "tax":
            return self.till.tax.enabled and self._rate is not None
        if screen == "staff":
            return self._editing_staff_limit or bool(self._editing_payout_limit)
        if screen == "refund":
            return self._desk.past is None or self._desk.number is None or self._desk.typing is not None
        if screen == "payouts":
            if self._payouts.done is not None:
                return False
            if self._payouts.tab == "pay" and not self._payouts.reviewing:
                if self._payouts.stage == "amount":
                    return self._payouts.by_hand or (
                        self._payouts.rate is not None and self._payouts.rate in self._payout_service.rates
                    )
                if self._payouts.stage == "stock":
                    return bool(self._payouts.counting)
                return False
            if self._payouts.tab not in ("pay", "history"):
                return self._payouts.pricing
            return False
        if screen == "methods":
            return self._methods_ctrl.desk.pricing
        return False

    @property
    def input_mode(self) -> InputMode:
        """What kind of physical keyboard input the active screen expects."""
        if self._lock is not None:
            return InputMode.LOCK
        if self._naming is not None:
            if self._naming.purpose == "barcode" and self._elevated:
                return InputMode.BARCODE
            return InputMode.NAME
        if self._drawer_action is not None:
            return InputMode.KEYPAD if self._keypad_active() else InputMode.NONE
        if self._screen == "setup":
            return InputMode.SETUP
        if self._scan_active():
            return InputMode.SCAN
        if self._keypad_active():
            return InputMode.KEYPAD
        return InputMode.NONE

    @property
    def field_takes_scan(self) -> bool:
        """Whether the open field is one that a scan is meant for: a product search, refund search, or discount code."""
        if self._lock is not None:
            return False
        if self._naming is not None:
            return self._naming.purpose in ("search", "admin_search", "refund_search")
        return self._drawer_action is None and self._typing_code()

    def scan_field(self, code: str | None) -> None:
        """A scan for the open field (see `field_takes_scan`), in place of what was typed.

        `code` is None when the scan could not be read in full.
        """
        naming = self._naming
        if naming is not None:
            if code is None:
                naming.message = "Not read. Scan again."
                self._emit()
            elif naming.purpose == "refund_search" and is_sample_receipt_barcode(code):
                naming.message = "That is a sample test receipt barcode, not a real sale."
                self._emit()
            elif (
                naming.purpose == "refund_search"
                and (sale_number := parse_receipt_barcode(code, allow_plain_number=True)) is not None
            ):
                self._naming = None
                self.refundOpen(sale_number)
            else:
                naming.text = code[:NAME_LENGTH]
                self.nameOk()
        elif code and code.isascii() and code.isdigit() and len(code) <= 8:
            self._entry = code
            self._emit()
        else:
            self._emit("Scan not used: a discount code is up to 8 digits.")

    def _typing_code(self) -> bool:
        return (self._sell_panel == SellPanel.DISCOUNT and self._discounting == "code" and self._screen == "sell") or (
            self._new_code == "" and self._screen == "settings"
        )

    def _scan_active(self) -> bool:
        """Whether a scan adds to the basket. No other screen, panel or field ever gets one."""
        return (
            self._can_edit()
            and self._lock is None
            and self._naming is None
            and self._drawer_action is None
            and self._sell_panel in (SellPanel.GRID, SellPanel.SIZES)
        )

    def _scanner_problem(self) -> str:
        """Empty for a till with no scanner, which is a normal way to sell."""
        if self.scanner is None:
            return ""
        status = self.scanner.status()
        return "" if status.connected else status.message or "Barcode scanner is unplugged. Tap items to sell."

    def _admin_scan_active(self) -> bool:
        """Whether a barcode scan on Admin Products looks up and selects a product."""
        return (
            self._screen == "admin"
            and self._elevated
            and not self._bulk_mode
            and self._lock is None
            and self._naming is None
            and self._drawer_action is None
            and self._admin_panel == AdminPanel.DETAIL
        )

    def _clear_admin_home_scan(self) -> None:
        self._admin_home_scan_key = ""

    def _admin_home_scan_prompt_active(self) -> bool:
        """Whether the Admin home known-product barcode choice prompt is currently active."""
        return (
            self._screen == "admin_home"
            and self._elevated
            and bool(self._admin_home_scan_key)
            and not (self._lock or self._naming or self._drawer_action or self._receipt_preview)
        )

    def _admin_home_scan_view(self) -> dict[str, Any]:
        """Fresh view data for the three-choice product barcode prompt on Admin home."""
        if not self._admin_home_scan_prompt_active():
            return {}
        product = self.products.get(self._admin_home_scan_key)
        if product is None:
            return {}
        price = f"{money(product.price)} / {product.unit}" if product.weighed else money(product.price)
        barcode = product.barcode or product.code
        parts = [price]
        if barcode:
            parts.append(f"Barcode {barcode}")
        if product.hidden:
            parts.append("Not on sale")
        if not self._clerk:
            add_note = "Leave Admin and sign in first"
        elif self.sale.frozen:
            add_note = "Leave Admin and return to active checkout"
        elif product.hidden:
            add_note = "Not currently on sale"
        elif product.weighed:
            add_note = "Leave Admin and weigh on Sell"
        elif self.sale.lines:
            add_note = "Leave Admin and add to current sale"
        else:
            add_note = "Leave Admin and start a sale"
        return {
            "open": True,
            "key": product.key,
            "name": product.display_name,
            "price": price,
            "barcode": barcode,
            "detail": "  \u00b7  ".join(parts),
            "hidden": product.hidden,
            "addNote": add_note,
        }

    def _select_scanned_admin_product(self, product: Product) -> None:
        """Select a scanned product in Admin Products, clearing filters if needed to show it."""
        keys = [item.key for item in self._admin_products()]
        if product.key not in keys:
            self._admin_query, self._admin_category, self._admin_group, self._admin_low_stock = "", "", "", False
            keys = [item.key for item in self._admin_products()]
        self._admin = product.key
        self._admin_page = keys.index(product.key) // ADMIN_ROWS
        self._admin_notice = f"Found {product.name}."
        self._emit()

    @Slot()
    def addAdminHomeScanToSale(self) -> None:
        """Leave Admin home for Sell and add the scanned product via normal sell behavior."""
        if not self._admin_home_scan_prompt_active():
            if self._admin_home_scan_key:
                self._clear_admin_home_scan()
                self._emit()
            return
        key = self._admin_home_scan_key
        product = self.products.get(key)
        self._clear_admin_home_scan()
        if product is None:
            self._emit("That product is no longer available.")
            return
        self.go("sell")
        if self._screen == "start":
            self._emit("Sign in first, then scan again.")
            return
        if self._screen == "pay" and self.sale.frozen:
            self._emit("Not added: finish this sale first, then scan again.")
            return
        if self._screen == "sell" and self._scan_active():
            self.tap(product.key)

    @Slot()
    def findAdminHomeScanInProducts(self) -> None:
        """Open Admin Products on the scanned product while retaining Admin elevation."""
        if not self._admin_home_scan_prompt_active():
            if self._admin_home_scan_key:
                self._clear_admin_home_scan()
                self._emit()
            return
        key = self._admin_home_scan_key
        product = self.products.get(key)
        self._clear_admin_home_scan()
        if product is None:
            self._emit("That product is no longer available.")
            return
        self.go("admin")
        if self._screen != "admin" or not self._elevated:
            return
        fresh = self.products.get(key)
        if fresh is None:
            self._emit("That product is no longer available.")
            return
        self._select_scanned_admin_product(fresh)

    @Slot()
    def dismissAdminHomeScan(self) -> None:
        """Close the Admin home product scan prompt without mutating navigation, basket, or elevation."""
        if not self._admin_home_scan_key:
            return
        self._clear_admin_home_scan()
        self._emit()

    def _admin_home_scan_active(self) -> bool:
        """An unlocked Admin home accepts receipt and product scans without another passcode."""
        return (
            self._screen == "admin_home"
            and self._elevated
            and not (self._admin_home_scan_key and self._admin_home_scan_key in self.products)
            and not (self._lock or self._naming or self._drawer_action or self._receipt_preview)
        )

    def _refund_scan_active(self) -> bool:
        """Whether a receipt barcode scan on Sales & refunds opens a sale directly."""
        return (
            self._screen == "refund"
            and self._elevated
            and self._desk.number is None
            and self._lock is None
            and self._naming is None
            and self._drawer_action is None
            and not self._receipt_preview
        )

    def _refund_sale_scan_active(self) -> bool:
        """Whether the open refund can provide feedback without changing the sale."""
        return (
            self._screen == "refund"
            and self._elevated
            and self._desk.number is not None
            and not self._desk.reviewing
            and self._desk.done is None
            and self._desk.typing is None
            and not (self._lock or self._naming or self._drawer_action or self._receipt_preview)
        )

    def _open_scanned_receipt(self, number: int) -> None:
        """Open a scanned receipt in Sales & refunds after enforcing the admin passcode gate."""
        if self._unsaved is not None:
            self._emit("Save this sale first.")
            return
        if self.sale.pending:
            self._emit("Settle the card payment first.")
            return
        if self._elevated:
            self.go("refund")
            self.refundOpen(number)
            return

        def open_sale(by: str) -> None:
            self._unknown_code = ""
            self._elevated, self._approver = True, by
            self.go("refund")
            self.refundOpen(number)

        self._ask_admin("refund", f"To open receipt {receipt_barcode(number)} in Sales & refunds.", open_sale)

    def scan_not_read(self) -> None:
        """Say that a scan was lost, wherever one that was read would have said or done something."""
        message = "Not read. Scan again."
        if self._naming and self._naming.purpose == "barcode" and self._elevated and not self._lock:
            self._naming.message = message
            self._emit()
        elif self._admin_scan_active():
            self._admin_notice = message
            self._emit()
        elif (
            self._admin_home_scan_active()
            or self._refund_scan_active()
            or self._refund_sale_scan_active()
            or (self._screen in ("sell", "pay", "saved") and not (self._lock or self._naming or self._drawer_action))
        ):
            self._emit(message)

    def _on_scan(self, code: str) -> None:
        """Add what was scanned, or say why it was not."""
        if self._screen == "pay" and self._pay == "giftcard" and not self._lock and not self._naming:
            self._paying_ctrl.giftCardPayLookup(code)
            return
        if (
            self._screen == "sell"
            and self._sell_panel == SellPanel.GIFT_CARD_SELL
            and not self._lock
            and not self._naming
        ):
            self._emit(self._set_gc_sell_code(code))
            return
        if self._naming and self._naming.purpose == "barcode" and self._elevated and not self._lock:
            self._naming.text, self._naming.message = code, self._code_taken(code)  # saved only by OK
            self._emit()
            return
        if self._admin_home_scan_active():
            if is_sample_receipt_barcode(code):
                self._emit("That is a sample test receipt barcode, not a real sale.")
                return
            number = parse_receipt_barcode(code)
            if number is not None:
                self._open_scanned_receipt(number)
                return
            product = scanned(self.products.values(), code)
            if product is None:
                self._emit("Open Products to look up a product, or scan a receipt here.")
                return
            self._admin_home_scan_key = product.key
            self._emit()
            return
        if self._admin_scan_active():
            product = scanned(self.products.values(), code)
            if product is None:
                self._admin_notice = f"No product has the barcode {code[:20]}."
                self._emit()
                return
            self._select_scanned_admin_product(product)
            return
        if self._refund_scan_active():
            if is_sample_receipt_barcode(code):
                self._emit("That is a sample test receipt barcode, not a real sale.")
                return
            sale_number = parse_receipt_barcode(code)
            if sale_number is None:
                self._emit("Scan a receipt barcode (for example R-104) or type the receipt number.")
                return
            self.refundOpen(sale_number)
            return
        if self._refund_sale_scan_active():
            if is_sample_receipt_barcode(code):
                self._emit("That is a sample test receipt barcode, not a real sale.")
                return
            self._emit(
                "Go back to Sales list to scan another receipt."
                if parse_receipt_barcode(code) is not None
                else "Scan products on the selling screen."
            )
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
            if is_sample_receipt_barcode(code):
                self._emit("That is a sample test receipt barcode, not a real sale.")
                return
            receipt_number = parse_receipt_barcode(code)
            if receipt_number is not None:
                self._open_scanned_receipt(receipt_number)
                return
            self._unknown_code = code
            self._emit(f"No product has the barcode {code[:20]}. Nothing was added.")
        else:
            self.tap(product.key)

    def _sale_receipt_lines(self) -> list[ReceiptLine]:
        """Structured receipt lines for the current sale."""
        whole_exempt = self.sale.tax_exempt
        return [
            ReceiptLine(
                name=line.product.display_name,
                unit=line.product.unit if line.product.weighed else "",
                quantity=line.quantity,
                gross_weight=line.gross_weight,
                tare_weight=line.tare_weight,
                tare_source=line.tare_source,
                typed_weight=line.typed_weight,
                total_cents=line.gross,
                note=line.note,
                tax_exempt=line.tax_exempt and not whole_exempt,
                tax_exempt_reason=line.tax_exempt_reason if line.tax_exempt and not whole_exempt else "",
                tax_exempt_ref=line.tax_exempt_ref if line.tax_exempt and not whole_exempt else "",
                detail=(
                    f"Card {mask_code(line.gift_card_code)}  \u00b7  Balance {money(self.till.gift_card_balance(line.gift_card_code))}"
                    if line.is_gift_card
                    else ""
                ),
                pack_name=line.product.pack_name,
                pack_size=line.product.pack_size,
            )
            for line in self.sale.priced()
        ]

    def _receipt(self, number: int, lines: list[str], change: int) -> tuple[str, ...]:
        """The whole receipt for the sale on screen, for the printer."""
        sale = self.sale
        when = datetime.fromtimestamp(self.now()).strftime("%Y-%m-%d %H:%M")
        prefix = ("TRIAL: not a real sale",) if self.hardware is not None else ()
        payments: list[tuple[str, int, str]] = []
        for payment in sale.payments:
            name = self._method_name(payment.method)
            note = payment.note
            if payment.method == INVOICE:
                name = f"Invoice to {payment.customer}, not paid yet"
            elif payment.method == GIFT_CARD and payment.gift_card_code:
                remaining = self.till.gift_card_balance(payment.gift_card_code)
                note = f"Card {mask_code(payment.gift_card_code)}  \u00b7  Remaining {money(remaining)}"
            payments.append((name, payment.received or payment.applied, note))
        exempt_lines = (
            ()
            if sale.tax_exempt
            else tuple(
                (line.product.display_name, line.tax_exempt_reason, line.tax_exempt_ref)
                for line in sale.priced()
                if line.tax_exempt
            )
        )
        return format_receipt(
            self.till.shop_profile,
            number=number,
            clerk=self._seller,
            when=when,
            lines=lines,
            total=sale.total,
            payments=payments,
            discounts=sale.shelf_total - sale.subtotal + sale.discount_total,
            tax_total=sale.tax_total,
            tax_exempt=sale.tax_exempt,
            tax_exempt_reason=sale.tax_exempt_reason,
            tax_exempt_ref=sale.tax_exempt_ref,
            exempt_lines=exempt_lines,
            rounding=sale.rounding,
            change=change,
            sale_note=sale.note,
            prefix=prefix,
            customer=sale.customer_name,
        )

    def _gift_receipt(self, number: int, lines: Sequence[str]) -> tuple[str, ...]:
        """The price-hidden gift receipt for the sale on screen, for the printer."""
        when = datetime.fromtimestamp(self.now()).strftime("%Y-%m-%d %H:%M")
        prefix = ("TRIAL: not a real sale",) if self.hardware is not None else ()
        return format_gift_receipt(
            self.till.shop_profile,
            number=number,
            clerk=self._seller,
            when=when,
            lines=lines,
            prefix=prefix,
        )

    def _gift_receipt_for_saved(self, saved: SavedReceipt) -> tuple[str, ...]:
        """Format a price-hidden gift receipt for a persisted sale with the current shop header."""
        when = datetime.fromisoformat(saved.at).astimezone().strftime("%Y-%m-%d %H:%M")
        prefix = ("TRIAL: not a real sale",) if self.hardware is not None else ()
        return format_gift_receipt(
            self.till.shop_profile,
            number=saved.number,
            clerk=saved.clerk,
            when=when,
            lines=format_gift_receipt_lines(saved.lines),
            prefix=prefix,
        )

    def _receipt_for_saved(self, saved: SavedReceipt) -> tuple[str, ...]:
        """Reprint persisted transaction values with the current shop header and method names."""
        when = datetime.fromisoformat(saved.at).astimezone().strftime("%Y-%m-%d %H:%M")
        payments = []
        for payment in saved.payments:
            name = self._method_name(payment.method)
            if payment.method == INVOICE:
                name = f"Invoice to {payment.customer}, not paid yet"
            payments.append((name, payment.received or payment.applied, payment.note))
        exempt_lines = (
            ()
            if saved.tax_exempt
            else tuple(
                (line.name, line.tax_exempt_reason, line.tax_exempt_ref) for line in saved.lines if line.tax_exempt
            )
        )
        return format_receipt(
            self.till.shop_profile,
            number=saved.number,
            clerk=saved.clerk,
            when=when,
            lines=format_receipt_lines(saved.lines),
            total=saved.total,
            payments=payments,
            discounts=saved.discount,
            tax_total=saved.tax_total,
            tax_exempt=saved.tax_exempt,
            tax_exempt_reason=saved.tax_exempt_reason,
            tax_exempt_ref=saved.tax_exempt_ref,
            exempt_lines=exempt_lines,
            rounding=saved.rounding,
            change=saved.change,
            sale_note=saved.note,
            prefix=(
                *(("TRIAL: not a real sale",) if self.hardware is not None else ()),
                *(("Way of paying corrected after the sale",) if saved.corrected else ()),
            ),
            customer=saved.customer_name,
        )

    def _refund_receipt_for_saved(self, saved: SavedRefundReceipt) -> tuple[str, ...]:
        """Format a persisted refund receipt with the current shop header and method names."""
        when = datetime.fromisoformat(saved.at).astimezone().strftime("%Y-%m-%d %H:%M")
        tenders: list[tuple[str, int, str]] = []
        # What the coins added or took off: the cash handed over, less what was owed in cash.
        owed = saved.total - sum(back.amount for back in saved.handover.other) - saved.handover.forfeited
        rounding = saved.handover.cash - (owed - saved.voucher_amount)
        if 0 < abs(rounding) < max(CASH_STEPS):
            tenders.append(("Cash rounding", rounding, ""))
        if saved.handover.cash:
            tenders.append(("Cash", saved.handover.cash, ""))
        for back in saved.handover.other:
            note = ""
            if back.method == INVOICE:
                label = "Take off the invoice"
            elif back.method == GIFT_CARD:
                label = "Store credit" if back.originally == 0 else "Back on gift card"
                if back.gift_card_code:
                    bal = self.till.store.stored_value.balance_after(back.gift_card_code, refund_id=saved.refund_id)
                    note = f"Card {mask_code(back.gift_card_code)}  \u00b7  Balance {money(bal)}"
            elif back.method in CARDS:
                label = f"Back on {back.method}"
            elif back.method in WAYS:
                label = "Back another way" if back.method == WAYS[-1] else f"Back by {back.method.lower()}"
            else:
                label = f"Back on {self._method_name(back.method)}"
            tenders.append((label, back.amount, note))
        if saved.handover.vouchers:
            name = self._method_name(saved.voucher_method) if saved.voucher_method else "voucher"
            face = saved.handover.vouchers * saved.voucher_denomination
            note = f"Face value {money(face)}" if face > saved.voucher_amount else ""
            tenders.append((f"{saved.handover.vouchers} \u00d7 {name}", saved.voucher_amount, note))
        return format_refund_receipt(
            self.till.shop_profile,
            refund_id=saved.refund_id,
            sale_number=saved.sale_number,
            clerk=saved.clerk,
            when=when,
            lines=[format_receipt_line(line) for line in saved.lines],
            total=saved.total,
            tenders=tenders,
            tax_total=saved.tax_total,
            forfeited=saved.handover.forfeited,
            reason=saved.reason,
            prefix=("TRIAL: not a real sale",) if self.hardware is not None else (),
        )

    def _clear_refund_print(self) -> None:
        if not self._refund_print.get("printing"):
            self._refund_print = {}

    def _showing_refund_print(self, mode: str, sale_number: int, refund_id: int) -> bool:
        if self._screen != "refund":
            return False
        if mode == "done":
            return self._desk.done is not None and self._desk.done_refund_id == refund_id
        return self._desk.done is None and not self._desk.reviewing and self._desk.number == sale_number

    def _print_refund_receipt(
        self,
        printer: ReceiptPrinter,
        gate: Patience,
        receipt: tuple[str, ...],
        refund_id: int,
        sale_number: int,
        *,
        mode: str,
        reprint: bool,
        token: object,
    ) -> None:
        def on_done(problem: str, unconfirmed: bool) -> None:
            status = (
                ""
                if problem
                else (
                    f"Refund receipt {'reprinted' if reprint else 'printed'}"
                    f"  \u00b7  Refund #{refund_id} for Sale #{sale_number}"
                )
            )
            current = self._refund_print.get("token") is token
            if unconfirmed:
                note = f"Refund receipt #{refund_id} unconfirmed. Check the printer and its queue."
            else:
                note = f"The refund receipt #{refund_id} did not print. The refund is saved."
            if problem and not current:
                self._emit(f"{self._message} {note}".strip())
            if current:
                self._refund_print = {
                    "token": token,
                    "mode": mode,
                    "saleNumber": sale_number,
                    "refundId": refund_id,
                    "printing": False,
                    "printerAlert": problem,
                    "reprintStatus": status,
                }
                message = self._message
                if problem and not self._showing_refund_print(mode, sale_number, refund_id):
                    message = f"{message} {note}".strip()
                self._emit(message)

        barcode = receipt_barcode(sale_number) if sale_number > 0 else ""
        logo = self._active_receipt_logo()
        self._dispatch_print(
            printer=printer,
            gate=gate,
            lines=receipt,
            log_label="the refund receipt",
            fallback_problem=REFUND_PRINTER_FAILED,
            device_error_suffix=" The refund is saved.",
            on_done=on_done,
            reprint=reprint,
            barcode=barcode,
            logo=logo,
        )

    def _clear_past_reprint(self) -> None:
        if not self._past_reprint.get("printing"):
            self._past_reprint = {}

    def _clear_receipt_preview(self) -> None:
        self._receipt_preview = {}

    def _open_receipt_preview(self, number: int, screen: str) -> None:
        """Build an on-screen receipt preview from persisted data without touching printer or drawer."""
        try:
            saved = self.till.sale_receipt(number)
        except KeyError:
            self._emit(f"There is no sale {number}.")
            return
        lines = self._receipt_for_saved(saved)
        gift_lines = self._gift_receipt_for_saved(saved)
        barcode = receipt_barcode(number)
        bars, modules = code128b_bars(barcode)
        self._receipt_preview = {
            "screen": screen,
            "number": number,
            "title": f"Receipt #{number}",
            "mode": "standard",
            "standardText": "\n".join(lines),
            "giftText": "\n".join(gift_lines),
            "barcode": barcode,
            "barcodeBars": bars,
            "barcodeModules": modules,
        }
        self._emit()

    def _receipt_preview_view(self) -> dict[str, Any]:
        if not self._elevated or not self._receipt_preview:
            return {"open": False}
        screen = str(self._receipt_preview["screen"])
        number = int(self._receipt_preview["number"])
        mode = str(self._receipt_preview.get("mode", "standard"))
        text_key = "giftText" if mode == "gift" else "standardText"
        return {
            "open": True,
            "number": number,
            "title": str(self._receipt_preview["title"]),
            "mode": mode,
            "text": str(self._receipt_preview[text_key]),
            "receiptLogoSource": self._receipt_logo_preview_source(),
            "barcode": str(self._receipt_preview.get("barcode", "")),
            "barcodeBars": self._receipt_preview.get("barcodeBars", []),
            "barcodeModules": int(self._receipt_preview.get("barcodeModules", 0)),
            **self._past_reprint_view(screen, number),
        }

    def _past_reprint_view(self, screen: str, number: int | None) -> dict[str, Any]:
        same = (
            number is not None
            and self._past_reprint.get("screen") == screen
            and self._past_reprint.get("number") == number
        )
        return {
            "canViewReceipt": number is not None,
            "canReprint": self.printer is not None and number is not None,
            # One at a time, whichever sale it is for.
            "printing": bool(self._past_reprint.get("printing") or self._refund_print.get("printing")),
            "printerAlert": str(self._past_reprint.get("printerAlert", "")) if same else "",
            "reprintStatus": str(self._past_reprint.get("reprintStatus", "")) if same else "",
        }

    def _showing_past_sale(self, screen: str, number: int) -> bool:
        if self._screen != screen:
            return False
        if screen == "refund":
            return self._desk.number == number
        return self._invoices.one is not None and self._invoices.one.number == number

    def _reprint_past(self, number: int, screen: str, *, gift: bool = False) -> None:
        """Rebuild and reprint a saved sale receipt (or gift receipt) off-thread. Never opens the drawer or alters records."""
        printer = self.printer
        if printer is None or self._past_reprint.get("printing") or self._refund_print.get("printing"):
            return
        self._clear_refund_print()
        try:
            saved = self.till.sale_receipt(number)
        except KeyError:
            self._emit(f"There is no sale {number}.")
            return
        receipt = self._gift_receipt_for_saved(saved) if gift else self._receipt_for_saved(saved)
        reprint_flag = not gift
        done_status = "Gift receipt printed." if gift else "Receipt reprinted."
        token = object()
        self._past_reprint = {
            "token": token,
            "screen": screen,
            "number": number,
            "printing": True,
            "printerAlert": "",
            "reprintStatus": "",
        }

        def on_done(problem: str, unconfirmed: bool) -> None:
            if self._past_reprint.get("token") is token:
                self._past_reprint = {
                    "token": token,
                    "screen": screen,
                    "number": number,
                    "printing": False,
                    "printerAlert": problem,
                    "reprintStatus": "" if problem else done_status,
                }
                message = self._message
                if problem and not self._showing_past_sale(screen, number):
                    if unconfirmed:
                        note = f"Receipt {number} unconfirmed. Check the printer and its queue."
                    else:
                        note = f"The receipt for sale {number} did not print. The sale is saved."
                    message = f"{message} {note}".strip()
                self._emit(message)

        gate = self._printer_gate()
        barcode = receipt_barcode(number)
        currency = active_currency()
        logo = self._active_receipt_logo()
        self._emit()
        self._dispatch_print(
            printer=printer,
            gate=gate,
            lines=receipt,
            log_label="the past receipt",
            fallback_problem=PRINTER_FAILED,
            device_error_suffix=" The sale record is unchanged.",
            on_done=on_done,
            reprint=reprint_flag,
            barcode=barcode,
            currency=currency,
            logo=logo,
        )

    def _printer_gate(self) -> Patience:
        """The wait that belongs to the chosen printer. Take it along with the printer itself.

        A call stuck on one printer does not hold up another, and coming back to it, or changing
        something else about it, does not send it a second job beside the first.
        """
        return self._printer_calls.setdefault(self.till.devices.printer, Patience("printer", PRINTER_WAIT))

    @staticmethod
    def _printer_accepts_barcode(printer: ReceiptPrinter) -> bool:
        try:
            params = inspect.signature(printer.print_receipt).parameters
        except (TypeError, ValueError):
            return False
        return "barcode" in params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())

    @staticmethod
    def _printer_accepts_logo(printer: ReceiptPrinter) -> bool:
        if not getattr(printer, "supports_raster_logo", True):
            return False
        try:
            params = inspect.signature(printer.print_receipt).parameters
        except (TypeError, ValueError):
            return False
        return "logo" in params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())

    def _send_receipt(
        self,
        printer: ReceiptPrinter,
        gate: Patience,
        lines: tuple[str, ...],
        *,
        reprint: bool = False,
        barcode: str = "",
        currency: CurrencySpec | str | None = None,
        logo: bytes = b"",
    ) -> None:
        if not isinstance(printer, EscposPrinter):
            kwargs: dict[str, Any] = {"reprint": reprint}
            if barcode and self._printer_accepts_barcode(printer):
                kwargs["barcode"] = barcode
            if logo and self._printer_accepts_logo(printer):
                kwargs["logo"] = logo
            gate.call(lambda: printer.print_receipt(lines, **kwargs))
            return
        deadline = monotonic() + PRINTER_WAIT
        try:
            gate.call(
                lambda: printer.print_receipt(
                    lines, reprint=reprint, barcode=barcode, logo=logo, deadline=deadline, currency=currency
                ),
                deadline=deadline,
            )
        except DeviceError as error:
            if error.code == "timeout":
                raise DeviceError(
                    "The printer did not answer. Check the printer and its queue before retrying.",
                    code="printer_status_unknown",
                ) from error
            raise

    def _dispatch_print(
        self,
        *,
        printer: ReceiptPrinter,
        gate: Patience,
        lines: tuple[str, ...],
        log_label: str,
        fallback_problem: str,
        on_done: Callable[[str, bool], None],
        device_error_suffix: str = "",
        reprint: bool = False,
        barcode: str | None = None,
        currency: CurrencySpec | str | None = None,
        logo: bytes = b"",
    ) -> None:
        def done(_: Any, error: Exception | None) -> None:
            problem = ""
            unconfirmed = False
            if error is not None:
                code = error.code if isinstance(error, DeviceError) else type(error).__name__
                logging.getLogger(__name__).warning("%s did not print: %s", log_label, code)
                problem = f"{error}{device_error_suffix}" if isinstance(error, DeviceError) else fallback_problem
                unconfirmed = code in _UNCONFIRMED_PRINT_CODES
            on_done(problem, unconfirmed)

        captured_currency = active_currency() if currency is None else currency

        def send() -> None:
            if logo:
                self._send_receipt(
                    printer, gate, lines, reprint=reprint, barcode=barcode or "", currency=captured_currency, logo=logo
                )
            else:
                self._send_receipt(
                    printer, gate, lines, reprint=reprint, barcode=barcode or "", currency=captured_currency
                )

        self._run_off_thread(send, done)

    def _print(self, reprint: bool) -> None:
        """Print the last receipt away from the screen thread. The sale is saved whatever happens."""
        printer, receipt, number = self.printer, self._last_receipt, self._saved["receipt"]
        if printer is None:
            return
        self._saved = {**self._saved, "printing": True, "printerAlert": "", "reprintStatus": ""}
        self._print_receipt(printer, self._printer_gate(), receipt, number, reprint=reprint)

    def _print_receipt(
        self,
        printer: ReceiptPrinter,
        gate: Patience,
        receipt: tuple[str, ...],
        number: str,
        *,
        reprint: bool,
        status_text: str = "",
    ) -> None:
        def on_done(problem: str, unconfirmed: bool) -> None:
            if self._saved.get("receipt") == number:
                printed = "" if problem else (status_text if status_text else ("Receipt reprinted." if reprint else ""))
                self._saved = {**self._saved, "printing": False, "printerAlert": problem, "reprintStatus": printed}
                self._emit(self._message)
            elif problem and self._scan_active() and not self._message:
                if unconfirmed:
                    self._emit(f"Receipt {number} unconfirmed. Check the printer and its queue.")
                else:
                    self._emit(f"The receipt for sale {number} did not print. The sale is saved.")

        barcode = receipt_barcode(int(number)) if number.isdigit() and int(number) > 0 else ""
        logo = self._active_receipt_logo()
        self._dispatch_print(
            printer=printer,
            lines=receipt,
            log_label="the receipt",
            fallback_problem=PRINTER_FAILED,
            device_error_suffix=" The sale is saved.",
            on_done=on_done,
            gate=gate,
            reprint=reprint,
            barcode=barcode,
            logo=logo,
        )

    def _finish_or_stay(self, change: int) -> None:
        if not self.sale.complete:
            self._emit()
            return
        try:
            number = self.till.complete(self._checkout, self._seller, self.sale, self._active)
        except SaveFailed as error:  # the paid sale stays on screen, and its payments are kept for a restart
            self._unsaved, self._kept = change, self.sale.frozen and not self._keep()
            self._emit(f"Not saved: {error}")
            return
        self._unsaved, self._recorded, self._active, self._restored = None, True, None, False
        receipt_lines = self._sale_receipt_lines()
        lines = format_receipt_lines(receipt_lines)
        items = [
            {"label": label, "price": price, "note": line.note}
            for line in receipt_lines[:RECEIPT_ROWS]
            for label, price in (format_receipt_line_parts(line),)
        ]
        self._last_receipt = self._receipt(number, lines, change)
        self._last_gift_receipt = self._gift_receipt(number, format_gift_receipt_lines(receipt_lines))
        more = len(receipt_lines) - RECEIPT_ROWS
        bill = self.sale.invoice
        pulses: list[Callable[[], str]] = []
        with self.till.defer_drawer(pulses.append):
            drawer_alert = self.till.open_for_sale(number)
        receipt_no = str(number)
        printer, receipt, gate = self.printer, self._last_receipt, self._printer_gate()
        self._saved = {
            "receipt": receipt_no,
            "customer": self.sale.customer_name,
            "total": money(self.sale.total),
            "roundedTotal": money(self.sale.total + self.sale.rounding),
            "cashRounded": self.sale.rounding != 0,
            "roundedNote": f"{money(self.sale.total)} before rounding" if self.sale.rounding else "",
            "change": money(change),
            "hasChange": change > 0,
            "invoice": f"{money(bill.applied)} on an invoice to {bill.customer}, not paid yet" if bill else "",
            "lines": [format_receipt_line(line) for line in receipt_lines[:RECEIPT_ROWS]],
            "items": items,
            "saleNote": self.sale.note,
            "more": f"and {more} more {'line' if more == 1 else 'lines'}" if more > 0 else "",
            "drawerAlert": drawer_alert,
            "printerAlert": "",
            "reprintStatus": "",
            "printing": printer is not None,
            "canReprint": printer is not None,
            "simulated": "Demo: the printer and drawer are simulated, so nothing prints or opens."
            if self._simulated
            else "",
        }
        self._screen = "saved"
        self._emit()

        def on_sale_drawer_problem(problem: str) -> None:
            if self._saved.get("receipt") == receipt_no:
                self._saved = {**self._saved, "drawerAlert": problem}
                self._emit(self._message)
            else:
                self._emit_drawer_fallback(problem)

        start_print = (
            (lambda: self._print_receipt(printer, gate, receipt, receipt_no, reprint=False))
            if printer is not None
            else None
        )
        # Pulse the drawer before the receipt prints: the clerk owes change, and a shared transport must not drop it.
        self._dispatch_drawer(pulses, on_sale_drawer_problem, then=start_print)

    @Slot()
    def reprintReceipt(self) -> None:
        """Print another copy, marked as one. The drawer stays shut and nothing is recorded."""
        if self._screen == "saved" and self.printer is not None and not self._saved["printing"]:
            self._print(reprint=True)
            self._emit()

    @Slot()
    def printGiftReceipt(self) -> None:
        """Print a price-hidden gift receipt for the saved sale. The drawer stays shut and nothing is recorded."""
        printer = self.printer
        if self._screen == "saved" and printer is not None and not self._saved["printing"] and self._last_gift_receipt:
            self._saved = {**self._saved, "printing": True, "printerAlert": "", "reprintStatus": ""}
            self._print_receipt(
                printer,
                self._printer_gate(),
                self._last_gift_receipt,
                self._saved["receipt"],
                reprint=False,
                status_text="Gift receipt printed.",
            )
            self._emit()

    @Slot()
    def saveAgain(self) -> None:
        if self._unsaved is not None:
            self._finish_or_stay(self._unsaved)

    @Slot()
    def newSale(self) -> None:
        if self.sale.frozen and not self._recorded:
            return  # money has been taken for the sale on screen
        self._last_receipt, self._last_gift_receipt, self._saved = (), (), {}
        self._show_sale(self._new_sale(), uuid4().hex, None, self._clerk)
        self._screen = "sell" if self._clerk else "start"  # nobody is signed in after an admin settled a checkout
        self._staged_card, self._reversing, self._note_for = "", False, None
        self._emit()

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
                    self._emit(Good(f"Agent access is off.{later}"))
            else:
                panel.desk.enable()
                self._emit(Good("Agent access is on."))
        except (ValueError, OSError, SaveFailed) as error:
            self._emit(f"Could not change agent access: {error}")

    @Slot()
    def askAgentPictures(self) -> None:
        panel = self._agent_admin()
        if panel is None or not panel.desk.epoch:
            return
        try:
            panel.desk.ask()
            self._emit(Good(f"Asked for pictures for {len(panel.desk.requested)} products."))
        except (ValueError, OSError, SaveFailed) as error:
            self._emit(f"Could not request pictures: {error}")

    @Slot()
    def cancelAgentRequest(self) -> None:
        panel = self._agent_admin()
        if panel is None or not panel.desk.epoch or not panel.desk.request:
            return
        try:
            panel.desk.cancel_request()
            self._emit(Good("Cancelled the open picture request."))
        except (ValueError, OSError, SaveFailed) as error:
            self._emit(f"Could not cancel the picture request: {error}")

    @Slot(int)
    def turnAgent(self, step: int) -> None:
        panel = self._agent_admin()
        if panel is not None:
            panel.turn(step)
            self._emit()

    @Slot(str, bool)
    def reviewAgentProposal(self, ticket: str, approve: bool) -> None:
        panel = self._agent_admin()
        if panel is not None and (item := panel.reviewed(ticket)) is not None:
            self._authorize_agent_decision([item], approve)

    @Slot()
    def approveAgentPictures(self) -> None:
        panel = self._agent_admin()
        if panel is not None:
            pictures = panel.valid_pictures()
            if pictures:
                self._authorize_agent_decision(pictures, True)

    def _authorize_agent_decision(self, items: list[Proposal], approve: bool) -> None:
        action = "Approve" if approve else "Reject"
        if len(items) == 1:
            item = items[0]
            product = self.products.get(item.product_key)
            name = product.display_name if product else str(item.fields.get("name", "unavailable product"))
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
            self._emit(f"Could not finish the review: {error}")
            return
        self.pollAgent()
        action = "Approved" if approve else "Rejected"
        if problems:
            failed = len(items) - count or len(problems)
            self._emit(f"{action} {count}, {failed} failed. {problems[0]}")
        else:
            self._emit(Good(f"{action} {count} proposal(s)."))

    # ----- admin, refund, close -----

    @Slot(str)
    def pick(self, key: str) -> None:
        if not self._elevated or self._screen != "admin" or not self._allow_pack_exit(("product", key)):
            return
        self._admin = key
        self._admin_notice = ""
        if self._admin_panel == AdminPanel.ATTACHING:
            self._attach_picked = True
        elif self._admin_panel != AdminPanel.MARKING:
            self._set_admin_panel(AdminPanel.DETAIL)
        self._pack_notice, self._confirm_discard_pack = "", False
        self._emit()

    @Slot(int)
    def turnAdmin(self, by: int) -> None:
        if not self._elevated or self._screen != "admin":
            return
        last = self._admin_pages(len(self._admin_products())) - 1
        self._admin_page = max(0, min(min(self._admin_page, last) + by, last))
        self._emit()

    @Slot()
    def openAdminSearch(self) -> None:
        if self._elevated and self._screen == "admin":
            self._naming = Naming(
                "admin_search",
                self._admin_query,
                title="Search products",
                hint="Name, code, category, supplier or group. Blank shows all.",
            )
            self._emit()

    @Slot()
    def clearAdminFilters(self) -> None:
        if self._elevated and self._screen == "admin":
            self._admin_query, self._admin_category, self._admin_group, self._admin_low_stock = "", "", "", False
            self._admin_page, self._admin_notice = 0, ""
            self._emit()

    @Slot()
    def toggleAdminLowStock(self) -> None:
        if self._elevated and self._screen == "admin":
            self._admin_low_stock = not self._admin_low_stock
            self._admin_page = 0
            self._emit()

    # ----- bulk edit in Admin Products -----

    def _clear_bulk_fields(self) -> None:
        self._bulk_category = None
        self._bulk_tax = None
        self._bulk_supplier = None
        self._bulk_hidden = None
        self._bulk_price_mode = "none"
        self._bulk_price_percent = 0
        self._bulk_price_delta_cents = 0
        self._bulk_confirming = False

    def _clear_bulk_mode(self) -> None:
        self._bulk_mode = False
        self._bulk_keys.clear()
        self._clear_bulk_fields()

    def _bulk_selected_keys(self) -> list[str]:
        return [key for key in self.products if key in self._bulk_keys]

    def _bulk_price_args(self) -> tuple[int | None, int | None]:
        if self._bulk_price_mode == "percent" and self._bulk_price_percent != 0:
            return self._bulk_price_percent, None
        if self._bulk_price_mode == "fixed" and self._bulk_price_delta_cents != 0:
            return None, self._bulk_price_delta_cents
        return None, None

    def _bulk_price_problem(self, keys: Sequence[str]) -> str:
        price_percent, price_delta_cents = self._bulk_price_args()
        if price_percent is None and price_delta_cents is None:
            return ""
        percent_factor = (Decimal(100) + Decimal(price_percent)) / Decimal(100) if price_percent is not None else None
        for key in keys:
            product = self.products.get(key)
            if product is None:
                continue
            if percent_factor is not None:
                new_price = int((Decimal(product.price) * percent_factor).quantize(Decimal(1), rounding=ROUND_HALF_UP))
            else:
                assert price_delta_cents is not None
                new_price = product.price + price_delta_cents
            if new_price > MAX_PRICE:
                return f"{product.display_name} would exceed {money(MAX_PRICE)}."
            if new_price <= 0:
                return f"{product.display_name} would drop to {money(new_price)}. Prices must stay above {money(0)}."
        return ""

    def _bulk_change_parts(self) -> list[str]:
        parts: list[str] = []
        if self._bulk_category is not None:
            parts.append(f"Category \u2192 {self._bulk_category}")
        if self._bulk_tax is not None:
            parts.append(f"Tax \u2192 {self._choice_name(self._bulk_tax)}")
        if self._bulk_supplier is not None:
            supplier_name = self._bulk_supplier or "No supplier"
            parts.append(f"Supplier \u2192 {supplier_name}")
        if self._bulk_hidden is not None:
            parts.append("Visibility \u2192 Hidden" if self._bulk_hidden else "Visibility \u2192 Shown")
        price_percent, price_delta_cents = self._bulk_price_args()
        if price_percent is not None:
            sign = "+" if price_percent > 0 else ""
            parts.append(f"Price {sign}{price_percent}%")
        elif price_delta_cents is not None:
            sign = "+" if price_delta_cents > 0 else ""
            parts.append(f"Price {sign}{money(price_delta_cents)}")
        return parts

    def _bulk_view(self) -> dict[str, Any]:
        selected_keys = self._bulk_selected_keys()
        count = len(selected_keys)
        parts = self._bulk_change_parts()
        has_changes = bool(parts)
        if self._bulk_price_mode == "percent":
            sign = "+" if self._bulk_price_percent > 0 else ""
            price_text = f"{sign}{self._bulk_price_percent}%"
        elif self._bulk_price_mode == "fixed":
            sign = "+" if self._bulk_price_delta_cents > 0 else ""
            price_text = f"{sign}{money(self._bulk_price_delta_cents)}"
        else:
            price_text = "No change"

        if count == 0 and not has_changes:
            summary = "Select products on the left and choose fields to change."
        elif count == 0:
            summary = f"{len(parts)} change{'s' if len(parts) != 1 else ''} staged: {', '.join(parts)}. Select products on the left."
        elif not has_changes:
            summary = f"{counted(count)} selected. Choose at least one field to change."
        else:
            summary = (
                f"{len(parts)} change{'s' if len(parts) != 1 else ''} staged for {counted(count)}: {', '.join(parts)}."
            )

        can_review = count > 0 and has_changes
        disabled_reason = (
            "Select at least one product" if count == 0 else "Choose a field to change" if not has_changes else ""
        )
        spec = active_currency()
        fixed_small = 10 if spec.decimals == 0 else 25
        fixed_big = 100
        is_percent = self._bulk_price_mode == "percent"
        step_big_down = -5 if is_percent else -fixed_big
        step_small_down = -1 if is_percent else -fixed_small
        step_small_up = 1 if is_percent else fixed_small
        step_big_up = 5 if is_percent else fixed_big
        step_big_down_label = "-5%" if is_percent else f"-{money(fixed_big, spec)}"
        step_small_down_label = "-1%" if is_percent else f"-{money(fixed_small, spec)}"
        step_small_up_label = "+1%" if is_percent else f"+{money(fixed_small, spec)}"
        step_big_up_label = "+5%" if is_percent else f"+{money(fixed_big, spec)}"
        price_hint = f"Prices round to nearest {money(1, spec)} and stay above {money(0, spec)}"
        visibility = "unchanged" if self._bulk_hidden is None else "hide" if self._bulk_hidden else "show"
        return {
            "bulkMode": self._bulk_mode,
            "bulkCount": count,
            "bulkCountText": f"{counted(count)} selected",
            "bulkHasChanges": has_changes,
            "bulkCategoryLabel": self._bulk_category if self._bulk_category is not None else "No change",
            "bulkCategoryStaged": self._bulk_category is not None,
            "bulkTaxLabel": self._choice_name(self._bulk_tax) if self._bulk_tax is not None else "No change",
            "bulkTaxStaged": self._bulk_tax is not None,
            "bulkSupplierLabel": (self._bulk_supplier or "No supplier")
            if self._bulk_supplier is not None
            else "No change",
            "bulkSupplierStaged": self._bulk_supplier is not None,
            "bulkVisibility": visibility,
            "bulkPriceMode": self._bulk_price_mode,
            "bulkPriceText": price_text,
            "bulkPriceFixedLabel": f"Fixed {spec.symbol}",
            "bulkPricePrompt": f"Choose Percent % or Fixed {spec.symbol} to adjust prices",
            "bulkPriceStepBigDown": step_big_down,
            "bulkPriceStepSmallDown": step_small_down,
            "bulkPriceStepSmallUp": step_small_up,
            "bulkPriceStepBigUp": step_big_up,
            "bulkPriceStepBigDownLabel": step_big_down_label,
            "bulkPriceStepSmallDownLabel": step_small_down_label,
            "bulkPriceStepSmallUpLabel": step_small_up_label,
            "bulkPriceStepBigUpLabel": step_big_up_label,
            "bulkPriceHint": price_hint,
            "bulkSummary": summary,
            "bulkDetails": "\n".join(parts),
            "bulkConfirming": self._bulk_confirming,
            "canReviewBulk": can_review,
            "bulkDisabledReason": disabled_reason,
            "bulkReviewText": f"Review & apply to {counted(count)}" if count > 0 else "Review & apply",
            "bulkApplyText": f"Apply to {counted(count)}",
        }

    @Slot()
    def toggleBulkMode(self) -> None:
        if not self._elevated or self._screen != "admin":
            return
        if self._bulk_mode:
            self._clear_bulk_mode()
        else:
            self._set_admin_panel(AdminPanel.DETAIL)
            self._bulk_mode = True
            self._bulk_keys.clear()
            self._clear_bulk_fields()
            self._admin_notice = ""
        self._emit()

    @Slot(str)
    def toggleBulkProduct(self, key: str) -> None:
        if not (self._elevated and self._screen == "admin" and self._bulk_mode and key in self.products):
            return
        if key in self._bulk_keys:
            self._bulk_keys.remove(key)
        else:
            self._bulk_keys.add(key)
        self._bulk_confirming = False
        self._emit()

    @Slot()
    def selectVisibleBulk(self) -> None:
        if not (self._elevated and self._screen == "admin" and self._bulk_mode):
            return
        every = self._admin_products()
        page = min(self._admin_page, self._admin_pages(len(every)) - 1)
        for product in every[page * ADMIN_ROWS : (page + 1) * ADMIN_ROWS]:
            self._bulk_keys.add(product.key)
        self._bulk_confirming = False
        self._emit()

    @Slot()
    def clearBulkSelection(self) -> None:
        if not (self._elevated and self._screen == "admin" and self._bulk_mode):
            return
        self._bulk_keys.clear()
        self._bulk_confirming = False
        self._emit()

    @Slot()
    def resetBulkFields(self) -> None:
        if not (self._elevated and self._screen == "admin" and self._bulk_mode):
            return
        self._clear_bulk_fields()
        self._emit()

    @Slot()
    def cycleBulkTax(self) -> None:
        if not (self._elevated and self._screen == "admin" and self._bulk_mode and self.tax.enabled):
            return
        choices: list[str | None] = [None, "", NO_TAX, *(rate.key for rate in self.tax.rates)]
        current = choices.index(self._bulk_tax) if self._bulk_tax in choices else 0
        self._bulk_tax = choices[(current + 1) % len(choices)]
        self._bulk_confirming = False
        self._emit()

    @Slot(str)
    def setBulkVisibility(self, mode: str) -> None:
        if not (self._elevated and self._screen == "admin" and self._bulk_mode):
            return
        if mode == "show":
            self._bulk_hidden = False
        elif mode == "hide":
            self._bulk_hidden = True
        elif mode in ("unchanged", ""):
            self._bulk_hidden = None
        else:
            return
        self._bulk_confirming = False
        self._emit()

    @Slot(str, int)
    def editBulkPrice(self, mode: str, delta: int) -> None:
        if not (self._elevated and self._screen == "admin" and self._bulk_mode):
            return
        if mode == "none":
            self._bulk_price_mode = "none"
            self._bulk_price_percent = 0
            self._bulk_price_delta_cents = 0
        elif mode == "percent":
            if self._bulk_price_mode != "percent":
                self._bulk_price_mode = "percent"
                self._bulk_price_delta_cents = 0
            self._bulk_price_percent += delta
        elif mode == "fixed":
            if self._bulk_price_mode != "fixed":
                self._bulk_price_mode = "fixed"
                self._bulk_price_percent = 0
            self._bulk_price_delta_cents += delta
        elif mode == "set_percent":
            self._bulk_price_mode = "percent"
            self._bulk_price_percent = delta
            self._bulk_price_delta_cents = 0
        elif mode == "set_fixed":
            self._bulk_price_mode = "fixed"
            self._bulk_price_delta_cents = delta
            self._bulk_price_percent = 0
        else:
            return
        self._bulk_confirming = False
        self._emit()

    @Slot()
    def reviewBulkEdit(self) -> None:
        if not (self._elevated and self._screen == "admin" and self._bulk_mode):
            return
        selected = self._bulk_selected_keys()
        if not selected:
            self._emit("Select at least one product first.")
            return
        if not self._bulk_change_parts():
            self._emit("Choose at least one field to change.")
            return
        if problem := self._bulk_price_problem(selected):
            self._bulk_confirming = False
            self._emit(problem)
            return
        self._bulk_confirming = True
        self._emit()

    @Slot()
    def cancelBulkEdit(self) -> None:
        if not (self._elevated and self._screen == "admin" and self._bulk_mode):
            return
        self._bulk_confirming = False
        self._emit()

    @Slot()
    def applyBulkEdit(self) -> None:
        if not (self._elevated and self._screen == "admin" and self._bulk_mode and self._bulk_confirming):
            return
        selected = self._bulk_selected_keys()
        if not selected:
            self._bulk_confirming = False
            self._emit("Select at least one product first.")
            return
        if not self._bulk_change_parts():
            self._bulk_confirming = False
            self._emit("Choose at least one field to change.")
            return
        price_percent, price_delta_cents = self._bulk_price_args()
        updated = 0
        try:
            updated = self.till.bulk_update_products(
                selected,
                category=self._bulk_category,
                tax=self._bulk_tax,
                supplier=self._bulk_supplier,
                hidden=self._bulk_hidden,
                price_percent=price_percent,
                price_delta_cents=price_delta_cents,
                actor=self._admin_actor,
            )
        except ValueError as error:
            self._bulk_confirming = False
            self._emit(str(error))
            return
        except SaveFailed as error:
            self._bulk_confirming = False
            self._emit(f"Not saved: {error}")
            return
        if self._bulk_category:
            self._known_categories = list(dict.fromkeys([*self._known_categories, self._bulk_category]))
        self._clear_bulk_mode()
        self._admin_notice = f"Updated {counted(updated)}." if updated else "No products needed changes."
        self._emit()

    @Slot()
    def editPrice(self) -> None:
        if not self._elevated or self._screen != "admin":
            return
        self._set_admin_panel(AdminPanel.PRICING)
        self._new_name, self._new_barcode, self._entry = "", "", ""
        self._emit()

    @Slot()
    def editCost(self) -> None:
        if self._elevated and self._screen == "admin" and self._admin in self.products:
            self._set_admin_panel(AdminPanel.COST)
            self._entry = ""
            self._emit()

    @Slot()
    def saveCost(self) -> None:
        typed = self._typed_cents()
        if not self._elevated or self._admin_panel != AdminPanel.COST or self._admin not in self.products:
            return
        if typed is None or typed < 0:
            self._emit(f"Unit cost must be {money(0)} or more.")
            return
        changed = replace(self.products[self._admin], cost=typed)
        if self._save(lambda: self.till.put_product(changed, actor=self._admin_actor)):
            self._set_admin_panel(AdminPanel.DETAIL)
            self._emit()

    @Slot()
    def clearCost(self) -> None:
        if not self._elevated or self._admin_panel != AdminPanel.COST or self._admin not in self.products:
            return
        changed = replace(self.products[self._admin], cost=None)
        if self._save(lambda: self.till.put_product(changed, actor=self._admin_actor)):
            self._set_admin_panel(AdminPanel.DETAIL)
            self._emit()

    @Slot()
    def editBarcode(self) -> None:
        if self._elevated and self._screen == "admin" and self._admin in self.products:
            self._naming = Naming("barcode", self.products[self._admin].barcode)
            self._emit()

    @Slot()
    def editSize(self) -> None:
        if self._elevated and self._screen == "admin" and self._admin in self.products:
            p = self.products[self._admin]
            self._naming = Naming(
                "size",
                p.size_label,
                title=f"Option label for {p.name}",
                hint="What sets it apart in its group, e.g. Small or Vanilla. Leave blank for none.",
            )
            self._emit()

    def editSupplier(self, new: bool = False) -> None:
        """Type the product's supplier: the one it has, or with `new` another, which cannot be blank."""
        if self._elevated and self._screen == "admin" and self._admin in self.products:
            p = self.products[self._admin]
            self._naming = Naming(
                "supplier_new" if new else "supplier",
                "" if new else p.supplier,
                title=f"Supplier of {p.display_name}",
                hint="Where this product comes from." + ("" if new else " Leave blank for none."),
            )
            self._emit()

    @Slot()
    def editTare(self) -> None:
        if self._elevated and self._admin in self.products and self.products[self._admin].weighed:
            self._set_admin_panel(AdminPanel.TARE)
            self._entry = ""
            self._emit()

    @Slot()
    def saveTare(self) -> None:
        if not self._elevated or self._admin_panel != AdminPanel.TARE:
            return
        try:
            tare = parse_decimal(self._entry, 3)
        except ValueError:
            return
        changed = replace(self.products[self._admin], tare=tare)
        if self._save(lambda: self.till.put_product(changed)):
            self._set_admin_panel(AdminPanel.DETAIL)
            self._emit()

    @Slot()
    def editThreshold(self) -> None:
        if self._elevated and self._admin in self.products and self.products[self._admin].stock is not None:
            p = self.products[self._admin]
            self._set_admin_panel(AdminPanel.THRESHOLD)
            self._entry = "" if p.low_stock_threshold is None else quantity_text(p.low_stock_threshold)
            self._threshold_prefilled = bool(self._entry)
            self._emit()

    @Slot()
    def saveThreshold(self) -> None:
        if not self._elevated or self._admin_panel != AdminPanel.THRESHOLD or self._admin not in self.products:
            return
        if self._entry == "":
            threshold: int | None = None
        else:
            try:
                parsed = parse_decimal(self._entry, 3)
            except ValueError:
                self._emit("Type a valid low-stock threshold.")
                return
            if parsed < 0 or parsed > MAX_COUNT:
                self._emit("Low alert threshold is out of range.")
                return
            product = self.products[self._admin]
            if part_of_a_piece(parsed, product.weighed, product.decimals):
                places = "Use at most two decimal places."
                self._emit(places if product.decimals else "Set the alert in whole items.")
                return
            threshold = parsed
        changed = replace(self.products[self._admin], low_stock_threshold=threshold)
        if self._save(lambda: self.till.put_product(changed)):
            self._set_admin_panel(AdminPanel.DETAIL)
            self._emit()

    @Slot()
    def clearThreshold(self) -> None:
        if not self._elevated or self._admin_panel != AdminPanel.THRESHOLD or self._admin not in self.products:
            return
        changed = replace(self.products[self._admin], low_stock_threshold=None)
        if self._save(lambda: self.till.put_product(changed)):
            self._set_admin_panel(AdminPanel.DETAIL)
            self._emit()

    @Slot()
    def openStockHistory(self) -> None:
        if self._elevated and self._admin in self.products and self.products[self._admin].stock is not None:
            self._set_admin_panel(AdminPanel.HISTORY)
            self._history_page = 0
            self._emit()

    @Slot()
    def closeStockHistory(self) -> None:
        if self._admin_panel == AdminPanel.HISTORY:
            self._set_admin_panel(AdminPanel.DETAIL)
            self._emit()

    @Slot(int)
    def turnStockHistory(self, by: int) -> None:
        if not (self._elevated and self._admin_panel == AdminPanel.HISTORY and self._admin in self.products):
            return
        _, total = self.till.stock_history(self._admin, limit=0, offset=0)
        last = max((total - 1) // HISTORY_ROWS, 0)
        self._history_page = max(0, min(min(self._history_page, last) + by, last))
        self._emit()

    @Slot()
    def savePrice(self) -> None:
        typed = self._typed_cents()
        if not self._elevated or self._admin_panel != AdminPanel.PRICING:
            return
        if typed is None or typed <= 0:
            self._emit(f"Price must be more than {money(0)}.")
            return
        if self._new_name:
            category = self._admin_category or (
                self._tab if self._tab != FAVOURITES else next(iter(self._categories()), "Food")
            )
            changed = Product(uuid4().hex[:8], self._new_name, typed, category, barcode=self._new_barcode)
        else:
            changed = replace(self.products[self._admin], price=typed)
        if self._save(lambda: self.till.put_product(changed, actor=self._admin_actor)):
            self._admin = changed.key
            keys = [item.key for item in self._admin_products()]
            if changed.key not in keys:
                self._admin_query, self._admin_category, self._admin_group, self._admin_low_stock = "", "", "", False
                keys = [item.key for item in self._admin_products()]
            self._admin_page = keys.index(changed.key) // ADMIN_ROWS
            self._set_admin_panel(AdminPanel.DETAIL)
            self._emit()

    @Slot()
    def cycleTax(self) -> None:
        """Default, then no tax, then each rate in turn."""
        if not self._elevated or self._admin not in self.products:
            return
        p = self.products[self._admin]
        choices = ["", NO_TAX, *(r.key for r in self.tax.rates)]
        changed = replace(p, tax=choices[(choices.index(p.tax) + 1) % len(choices)])
        if self._save(lambda: self.till.put_product(changed)):
            self._emit()

    # ----- product names and details -----

    @Slot()
    def newProduct(self) -> None:
        if self._elevated and self._screen == "admin":
            self._set_admin_panel(AdminPanel.DETAIL)
            self._naming = Naming("new")
            self._emit()

    @Slot()
    def renameProduct(self) -> None:
        if self._elevated and self._screen == "admin" and self._admin in self.products:
            self._naming = Naming("rename", self.products[self._admin].name)
            self._emit()

    @Slot(str)
    def nameKey(self, key: str) -> None:
        naming = self._naming
        limit = (naming.max_length or NAME_LENGTH) if naming else NAME_LENGTH
        if naming and len(key) == 1 and key.lower() in NAME_KEYS and len(naming.text) < limit:
            char = key if key.isupper() else (key.upper() if self._naming_view()["upper"] else key)
            at = naming.cursor
            naming.text = naming.text[:at] + char + naming.text[at:]
            naming.shift, naming.message = False, ""
            self._emit()

    @Slot()
    def nameBack(self) -> None:
        naming = self._naming
        if naming:
            at = naming.cursor
            naming.text, naming.message = naming.text[: max(at - 1, 0)] + naming.text[at:], ""
            self._emit()

    @Slot()
    def nameClear(self) -> None:
        if self._naming:
            self._naming.text, self._naming.message, self._naming.after = "", "", 0
            self._emit()

    @Slot(int)
    def nameCursor(self, position: int) -> None:
        if self._naming:
            self._naming.move_to(position)
            self._emit()

    @Slot(int)
    def nameStep(self, by: int) -> None:
        if self._naming:
            self.nameCursor(self._naming.cursor + by)

    @Slot()
    def nameShift(self) -> None:
        if self._naming:
            self._naming.shift = not self._naming.shift
            self._emit()

    @Slot()
    def nameCapsLock(self) -> None:
        if self._naming:
            self._naming.caps_lock = not self._naming.caps_lock
            self._naming.shift = False
            self._emit()

    @Slot()
    def nameCancel(self) -> None:
        self._naming, self._note_for, self._note_line, self._new_barcode = None, None, None, ""
        self._emit()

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
            self._emit()
            return
        if naming.purpose == "custom":
            self._custom_label = name
            self._naming = None
            self._emit()
            return
        if naming.purpose == "tax_exempt_ref":
            self._tax_exempt_ref = name
            self._naming = None
            self._emit()
            return
        if naming.purpose == "search":
            self._naming = None
            self._search_for(name)
            self._emit()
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
            self._emit()
            return
        if naming.purpose == "note":
            if len(name) > MAX_NOTE:
                naming.message = f"Use {MAX_NOTE} characters or fewer."
                self._emit()
                return
            parked_id = self._note_for
            if parked_id is None:
                self._naming = None
                self._emit()
                return
            if self._save(lambda: self.till.set_parked_note(parked_id, name)):
                self._naming, self._note_for = None, None
            else:
                naming.message = self._message
            self._emit()
            return
        if naming.purpose == "line_note":
            if len(name) > MAX_NOTE:
                naming.message = f"Use {MAX_NOTE} characters or fewer."
                self._emit()
                return
            index = self._note_line
            if index is None or not self._can_edit() or not (0 <= index < len(self.sale.lines)):
                self._naming, self._note_line = None, None
                self._emit()
                return
            if self.sale.lines[index].note != name:
                self._undo = self._basket()
                self.sale.set_line_note(index, name)
            self._naming, self._note_line = None, None
            self._emit()
            return
        if naming.purpose == "sale_note":
            if len(name) > MAX_NOTE:
                naming.message = f"Use {MAX_NOTE} characters or fewer."
                self._emit()
                return
            if not self._can_edit():
                self._naming = None
                self._emit()
                return
            if self.sale.note != name:
                self._undo = self._basket()
                self.sale.set_note(name)
            self._naming = None
            self._emit()
            return
        if not self._elevated:
            return
        if naming.purpose == "admin_search":
            self._admin_query = name
            self._admin_page = 0
            self._naming = None
            self._emit()
            return
        if naming.purpose == "category":
            if not name:
                naming.message = "Type a category name."
                self._emit()
                return
            if name.casefold() == FAVOURITES.casefold():
                naming.message = f"{FAVOURITES} is the till's own tab. Choose another name."
                self._emit()
                return
            found = (p.category for p in self.products.values() if p.category)
            known = list(dict.fromkeys([*self._known_categories, *found]))
            category = next((c for c in known if c.casefold() == name.casefold()), name)
            if self._change_product(category=category):
                self._known_categories = list(dict.fromkeys([*known, category]))
                self._naming = None
                self._set_admin_panel(AdminPanel.DETAIL)
                self._emit()
            else:
                naming.message = self._message
                self._emit()
            return
        if naming.purpose == "barcode":
            barcode = naming.text.strip()
            if taken := self._code_taken(barcode):
                naming.message = taken
                self._emit()
                return
            changed = replace(self.products[self._admin], barcode=barcode)
            if self._save(lambda: self.till.put_product(changed)):
                self._naming = None
            else:
                naming.message = self._message
            self._emit()
            return
        if naming.purpose == "size":
            changed = replace(self.products[self._admin], size_label=name)
            if self._save(lambda: self.till.put_product(changed)):
                self._naming = None
            else:
                naming.message = self._message
            self._emit()
            return
        if naming.purpose in ("supplier", "supplier_new"):
            blank = naming.purpose == "supplier_new" and not name
            if problem := "Type a supplier name." if blank else supplier_problem(name):
                naming.message = problem
                self._emit()
                return
            # One already used keeps its spelling. Retyping this product's own in other capitals corrects it.
            supplier = name
            if name.casefold() != self.products[self._admin].supplier.casefold():
                supplier = next(
                    (p.supplier for p in self.products.values() if p.supplier.casefold() == name.casefold()), name
                )
            changed = replace(self.products[self._admin], supplier=supplier)
            if self._save(lambda: self.till.put_product(changed)):
                self._naming = None
                self._set_admin_panel(AdminPanel.DETAIL)
            else:
                naming.message = self._message
            self._emit()
            return
        if naming.purpose == "correction_reason":
            if not name:
                naming.message = "Type a reason."
            else:
                self._correction_reason = name
                self._naming = None
            self._emit()
            return
        if not name:
            naming.message = "Type a name."
        elif any(p.name.casefold() == name.casefold() and (naming.purpose == "new" or p.key != self._admin)
                 for p in self.products.values()):  # fmt: skip
            naming.message = f"There is already a product called {name}."
        elif naming.purpose == "new":
            self._naming = None
            self._set_admin_panel(AdminPanel.PRICING)
            self._new_name, self._entry = name, ""
        else:
            changed = replace(self.products[self._admin], name=name)
            if self._save(lambda: self.till.put_product(changed)):
                self._naming = None
            else:
                naming.message = self._message
        self._emit()

    def _change_product(self, *, audit: bool = False, **changes: object) -> bool:
        if not self._elevated or self._screen != "admin":
            return False
        changed = replace(self.products[self._admin], **changes)  # type: ignore[arg-type]
        actor = self._admin_actor if audit else ""
        if self._save(lambda: self.till.put_product(changed, actor=actor)):
            self._emit()
            return True
        return False

    def newCategory(self) -> None:
        if self._elevated and self._screen == "admin" and self._admin in self.products:
            self._naming = Naming(
                "category",
                title=f"New category for {self.products[self._admin].name}",
                hint="Type a category name for this product.",
            )
            self._emit()

    @Slot()
    def toggleWeighed(self) -> None:
        product = self.products[self._admin]
        if product.stock is not None:  # a count of pieces is not a count of kilograms
            self._emit("Turn Count stock off first, then count again in the new unit.")
            return
        threshold = product.low_stock_threshold
        if threshold is not None and part_of_a_piece(threshold, not product.weighed):
            threshold = None  # an alert at part of a kilogram means nothing for pieces
        self._change_product(
            weighed=not product.weighed,
            pack_name="",
            pack_size=0,
            pack_price=0,
            decimals=False,
            unit="" if product.weighed else self.till.weigh.unit,
            tare=0 if product.weighed else product.tare,
            low_stock_threshold=threshold,
        )

    # ----- decimal quantities and the pack -----

    @Slot()
    def editSelling(self) -> None:
        if not (self._elevated and self._screen == "admin" and self._admin in self.products):
            return
        p = self.products[self._admin]
        if p.weighed:
            return
        self._set_admin_panel(AdminPanel.SELLING)
        self._pack_name = p.pack_name
        self._pack_size = str(p.pack_size) if p.pack_size else ""
        self._pack_price = (
            (
                str(p.pack_price)
                if active_currency().decimals == 0
                else f"{p.pack_price // 100}.{p.pack_price % 100:02d}"
            )
            if p.pack_size
            else ""
        )
        self._pack_field, self._entry = "size", self._pack_size
        self._pack_notice, self._confirm_discard_pack = "", False
        self._emit()

    def _pack_draft(self) -> tuple[str, str, str]:
        size = self._entry if self._pack_field == "size" else self._pack_size
        price = self._entry if self._pack_field == "price" else self._pack_price
        return self._pack_name, size, price

    def _pack_dirty(self, p: Product) -> bool:
        if self._admin_panel != AdminPanel.SELLING or p.decimals:
            return False
        saved_size = str(p.pack_size) if p.pack_size else ""
        saved_price = f"{p.pack_price // 100}.{p.pack_price % 100:02d}" if p.pack_size else ""
        return self._pack_draft() != (p.pack_name, saved_size, saved_price)

    @Slot(bool)
    def setDecimals(self, decimals: bool) -> None:
        if not (self._elevated and self._admin_panel == AdminPanel.SELLING):
            return
        p = self.products[self._admin]
        if decimals == p.decimals:
            return
        if decimals and p.pack_size:
            self._pack_notice, self._confirm_discard_pack = "", False
            self._emit("Remove the pack first.")
            return
        threshold = p.low_stock_threshold
        if threshold is not None and part_of_a_piece(threshold, p.weighed, decimals):
            threshold = None  # an alert at part of a piece means nothing for whole ones
        if self._change_product(audit=True, decimals=decimals, low_stock_threshold=threshold):
            updated = self.products[self._admin]
            self._pack_name = updated.pack_name
            self._pack_size = str(updated.pack_size) if updated.pack_size else ""
            self._pack_price = (
                f"{updated.pack_price // 100}.{updated.pack_price % 100:02d}" if updated.pack_size else ""
            )
            self._pack_field, self._entry = "size", self._pack_size
            self._confirm_discard_pack = False
            self._pack_notice = "Saved: Up to 2 decimals" if decimals else "Saved: Whole numbers"
            self._emit()

    @Slot(str)
    def pickPackField(self, field: str) -> None:
        if not (self._elevated and self._admin_panel == AdminPanel.SELLING) or field not in ("size", "price"):
            return
        if self.products[self._admin].decimals:
            return
        self._keep_pack_entry()
        self._pack_field = field
        self._entry = self._pack_size if field == "size" else self._pack_price
        self._confirm_discard_pack = False
        self._emit()

    def _keep_pack_entry(self) -> None:
        if self._pack_field == "size":
            self._pack_size = self._entry
        else:
            self._pack_price = self._entry

    @Slot()
    def editPackName(self) -> None:
        if not (self._elevated and self._admin_panel == AdminPanel.SELLING):
            return
        if self.products[self._admin].decimals:
            return

        def take(name: str) -> str:
            self._pack_name = " ".join(name.split())
            self._pack_notice, self._confirm_discard_pack = "", False
            return ""

        self._naming = Naming(
            "pack_name",
            self._pack_name,
            title="Name of the pack",
            hint="Such as dozen.",
            done=take,
            max_length=MAX_PACK_NAME,
        )
        self._emit()

    @Slot()
    def savePack(self) -> None:
        if not (self._elevated and self._admin_panel == AdminPanel.SELLING):
            return
        p = self.products[self._admin]
        self._pack_notice, self._confirm_discard_pack = "", False
        if p.decimals:
            self._emit("Choose whole numbers first.")
            return
        self._keep_pack_entry()
        try:
            size = parse_decimal(self._pack_size, 0)
        except ValueError:
            size = 0
        try:
            price = parse_decimal(self._pack_price, active_currency().decimals)
        except ValueError:
            price = 0
        problem = pack_problem(self._pack_name, size, price)
        if not (self._pack_name or size or price):
            problem = "Type a name, size and price for the pack."
        if problem:
            self._emit(problem)
            return
        if self._change_product(audit=True, pack_name=self._pack_name, pack_size=size, pack_price=price):
            self._pack_size = str(size)
            self._pack_price = f"{price // 100}.{price % 100:02d}"
            self._entry = self._pack_size if self._pack_field == "size" else self._pack_price
            self._pack_notice = f"Saved: {size} a {self._pack_name} for {money(price)}"
            self._emit()

    @Slot()
    def removePack(self) -> None:
        if not (self._elevated and self._admin_panel == AdminPanel.SELLING):
            return
        if self._change_product(audit=True, pack_name="", pack_size=0, pack_price=0):
            self._pack_name, self._pack_size, self._pack_price, self._entry = "", "", "", ""
            self._confirm_discard_pack = False
            self._pack_notice = "Saved: Pack removed"
            self._emit()

    @Slot()
    def closeSelling(self) -> None:
        if not (self._elevated and self._admin_panel == AdminPanel.SELLING):
            return
        kind, target = self._pack_exit or ("product", self._admin)
        if kind == "screen":
            self.go(target)
        else:
            self.pick(target)

    def _allow_pack_exit(self, destination: tuple[str, str]) -> bool:
        if self._admin_panel == AdminPanel.PICKER and self._choosing and self._choosing.covered == AdminPanel.SELLING:
            self._admin_panel = AdminPanel.SELLING
            self._choosing = None
        if self._screen != "admin" or self._admin_panel != AdminPanel.SELLING:
            return True
        p = self.products.get(self._admin)
        if p is not None and self._pack_dirty(p) and self._pack_exit != destination:
            self._pack_notice = ""
            self._emit("Unsaved pack changes. Tap again to discard.", pack_exit=destination)
            return False
        return True

    @Slot()
    def openMarks(self) -> None:
        """Say which vouchers may pay for this product: at once when there is one sort, or in a list of them."""
        methods = list(self.till.markable)
        if len(methods) == 1:
            self.markProduct(methods[0])
        elif methods and self._elevated and self._screen == "admin":
            self._set_admin_panel(AdminPanel.MARKING)
            self._emit()

    @Slot()
    def closeMarks(self) -> None:
        if self._admin_panel == AdminPanel.MARKING:
            self._set_admin_panel(AdminPanel.DETAIL)
        self._emit()

    @Slot(str)
    def markProduct(self, method: str) -> None:
        if method not in self.till.markable:
            return
        eligible = self.products[self._admin].eligible
        if not self._change_product(eligible=eligible ^ {method}) or method in eligible:
            return  # not saved, or the mark was taken off: neither undoes a switch-off
        try:
            name = self.till.switch_back_on(method)
        except (ValueError, SaveFailed) as error:
            self._emit(str(error))
            return
        if name:
            self._methods_ctrl.sync_methods()
            self._emit(f"{name} is switched on again.")

    @Slot()
    def toggleHidden(self) -> None:
        self._change_product(hidden=not self.products[self._admin].hidden)

    @Slot()
    def toggleFavourite(self) -> None:
        product = self.products[self._admin]
        if product.favourite:
            self._change_product(favourite=False, favourite_order=0)
        else:
            next_order = max((q.favourite_order for q in self.products.values() if q.favourite), default=0) + 1
            self._change_product(favourite=True, favourite_order=next_order)

    @Slot(int)
    def moveFavourite(self, delta: int) -> None:
        if not self._elevated or self._screen != "admin" or delta not in (-1, 1):
            return
        product = self.products[self._admin]
        if not product.favourite:
            return
        pinned = self._pinned_products()
        index = next((i for i, q in enumerate(pinned) if q.key == product.key), None)
        if index is None:
            return
        target = index + delta
        if not (0 <= target < len(pinned)):
            return
        neighbour = pinned[target]
        if product.favourite_order != neighbour.favourite_order:
            updates = [
                replace(product, favourite_order=neighbour.favourite_order),
                replace(neighbour, favourite_order=product.favourite_order),
            ]
        else:
            pinned[index], pinned[target] = pinned[target], pinned[index]
            updates = [
                replace(q, favourite_order=order)
                for order, q in enumerate(pinned, start=1)
                if q.favourite_order != order
            ]

        def save_order() -> None:
            self.till.import_products(updates)

        if updates and self._save(save_order):
            self._emit()

    @Slot()
    def startReceive(self) -> None:
        if self._elevated and self.products[self._admin].stock is not None:
            self._set_admin_panel(AdminPanel.RECEIVING)
            self._entry = ""
            self._emit()

    @Slot()
    def saveReceive(self) -> None:
        if not self._elevated or self._admin_panel != AdminPanel.RECEIVING:
            return
        try:
            quantity = parse_decimal(self._entry, 3)
        except ValueError:
            return
        if quantity <= 0:
            self._emit("Type a quantity above zero.")
            return
        product = self.products[self._admin]
        if part_of_a_piece(quantity, product.weighed, product.decimals):
            self._emit("Use at most two decimal places." if product.decimals else "Receive whole items.")
            return
        if self._save(lambda: self.till.receive_stock(self._admin, quantity)):
            self._set_admin_panel(AdminPanel.DETAIL)
            self._emit()

    @Slot()
    def startCorrection(self) -> None:
        if self._elevated and self.products[self._admin].stock is not None:
            self._set_admin_panel(AdminPanel.CORRECTING)
            self._entry, self._correction_reason = "", ""
            self._emit()

    @Slot(str)
    def setCorrectionReason(self, reason: str) -> None:
        if self._elevated and self._admin_panel == AdminPanel.CORRECTING:
            self._correction_reason = " ".join(reason.split())
            self._emit()

    @Slot()
    def editCorrectionReason(self) -> None:
        if self._elevated and self._admin_panel == AdminPanel.CORRECTING:
            self._naming = Naming("correction_reason", self._correction_reason)
            self._emit()

    @Slot()
    def saveCorrection(self) -> None:
        if not self._elevated or self._admin_panel != AdminPanel.CORRECTING:
            return
        try:
            counted = parse_decimal(self._entry, 3)
        except ValueError:
            return
        product = self.products[self._admin]
        # Pieces are whole unless parts of one have already been sold.
        if part_of_a_piece(counted, product.weighed, product.decimals) and not part_of_a_piece(
            product.stock or 0, product.weighed, product.decimals
        ):
            self._emit("Use at most two decimal places." if product.decimals else "Count whole items.")
            return
        reason = self._correction_reason
        if not reason:
            self._emit("Choose or type a reason.")
            return
        if self._save(lambda: self.till.correct_stock(self._admin, counted, reason)):
            self._set_admin_panel(AdminPanel.DETAIL)
            self._emit()

    @Slot()
    def editStaffDiscountLimit(self) -> None:
        if self._elevated and self._screen == "staff":
            self._editing_payout_limit = ""
            self._editing_staff_limit, self._entry, self._new_code, self._rate = True, "", None, None
            self._emit()

    @Slot()
    def cancelStaffDiscountLimit(self) -> None:
        self._editing_staff_limit, self._entry = False, ""
        self._editing_payout_limit = ""
        self._emit()

    @Slot()
    def saveStaffDiscountLimit(self) -> None:
        if not (self._elevated and self._screen == "staff" and self._editing_staff_limit):
            return
        value = self._typed_percent()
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
        self.cancelStaffDiscountLimit()

    @Slot()
    def openClerkPayouts(self) -> None:
        if self._elevated and self._screen == "staff":
            self._payout_panel = True
            self._emit()

    @Slot()
    def closeClerkPayouts(self) -> None:
        if self._elevated and self._screen == "staff":
            self._payout_panel = False
            self._emit()

    @Slot(str)
    def editClerkPayoutLimit(self, which: str) -> None:
        if not (self._elevated and self._screen == "staff" and which in ("per", "day", "own_per", "own_day")):
            return
        if which.startswith("own") and not self._limited_clerk():
            return
        self._editing_staff_limit, self._editing_payout_limit, self._entry = False, which, ""
        self._emit()

    @Slot()
    def saveClerkPayoutLimit(self) -> None:
        which = self._editing_payout_limit
        if not (self._elevated and self._screen == "staff" and which):
            return
        cents = self._typed_cents()
        if cents is None or not 0 <= cents <= MAX_RATE:
            self._emit(f"A limit is from {money(0)} to {money(MAX_RATE)}.")
            return
        try:
            if which == "per":
                self.till.set_clerk_payout_limit(cents)
            elif which == "day":
                self.till.set_clerk_daily_limit(cents)
            elif name := self._limited_clerk():
                per, daily = self.till.clerk_limits(name)
                self.till.set_own_clerk_limits(name, (cents, daily) if which == "own_per" else (per, cents))
        except SaveFailed as error:
            self._emit(f"Not saved: {error}")
            return
        self.cancelStaffDiscountLimit()

    @Slot()
    def shareClerkLimits(self) -> None:
        """Put the picked clerk back on everyone's limits."""
        if not (self._elevated and self._screen == "staff" and (name := self._limited_clerk())):
            return
        try:
            self.till.set_own_clerk_limits(name, None)
        except SaveFailed as error:
            self._emit(f"Not saved: {error}")
            return
        self._emit(Good(f"{name} now uses everyone's payout limits."))

    def _limited_clerk(self) -> str:
        """The clerk picked on the Staff screen, if limits apply to them (an admin has none)."""
        name = str(self._staff_ctrl.build_view().get("one", {}).get("name", ""))
        person = self.till.people.get(name)
        return name if person and not person.admin else ""

    def _clerk_limits_view(self) -> dict[str, Any]:
        def per_text(cents: int) -> str:
            return money(cents) if cents else "Off"

        def day_text(cents: int) -> str:
            return money(cents) if cents else "No limit"

        name = self._limited_clerk()
        per, daily = self.till.clerk_limits(name) if name else (0, 0)
        return {
            "per": per_text(self.till.clerk_payout_limit),
            "day": day_text(self.till.clerk_daily_limit),
            "name": name,
            "ownPer": per_text(per),
            "ownDay": day_text(daily),
            "own": bool(name and self.till.own_clerk_limits(name)),
        }

    # ----- discount codes -----

    @Slot()
    def startCode(self) -> None:
        if self._elevated and len(self.till.codes) < 4:
            self._new_code, self._by_amount, self._entry, self._rate = "", False, "", None
            self._emit()

    @Slot()
    def cancelCode(self) -> None:
        self._new_code, self._entry = None, ""
        self._emit()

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
            self._emit()
            return
        discount = self._typed_discount()
        if discount is None:
            self._emit("Type a percentage up to 100, or an amount.")
            return
        code = self._new_code
        saved = replace(discount, label=CODE + code)
        if self._save(lambda: self.till.put_code(code, saved)):
            self._new_code, self._entry = None, ""
            self._emit()

    @Slot(str)
    def removeCode(self, code: str) -> None:
        if self._elevated and self._save(lambda: self.till.put_code(code, None)):
            self._emit()

    # ----- tax settings -----

    def _set_tax(self, **changes: object) -> None:
        if not self._elevated:
            return
        settings = replace(self.tax, **changes)  # type: ignore[arg-type]
        if self._save(lambda: self.till.set_tax(settings)):
            self.sale.tax = self.tax  # lines already in the basket keep their rate
            self._emit()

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
            self._emit()

    @Slot()
    def toggleManualTareAdmin(self) -> None:
        if not self._elevated:
            return
        changed = replace(self.till.weigh, manual_tare_admin=not self.till.weigh.manual_tare_admin)
        if self._save(lambda: self.till.set_weigh(changed)):
            self._emit()

    @Slot(str)
    def defaultRate(self, key: str) -> None:
        self._set_tax(default=key)

    @Slot(str)
    def editRate(self, key: str) -> None:
        self._rate, self._rate_added, self._entry, self._new_code = key, False, "", None
        self._emit()

    @Slot()
    def cancelRate(self) -> None:
        """Leave the rate as it was. One added just now goes again, unless it is the default already."""
        key, added = self._rate, self._rate_added
        self._rate, self._rate_added, self._entry = None, False, ""
        if added and key != self.tax.default:
            self._set_tax(rates=tuple(r for r in self.tax.rates if r.key != key))
        else:
            self._emit()

    def _drop_new_rate(self) -> None:
        """Stop typing a rate. One added just now and never saved goes again, as with Cancel."""
        key, added = self._rate, self._rate_added
        self._rate, self._rate_added = None, False
        if key is None or not added or key == self.tax.default:
            return
        settings = replace(self.tax, rates=tuple(r for r in self.tax.rates if r.key != key))
        if self._save(lambda: self.till.set_tax(settings)):
            self.sale.tax = self.tax

    @Slot()
    def saveRate(self) -> None:
        typed = self._typed_percent()  # two decimals of a percent are hundredths of it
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
            if changed.stock is None and self._admin_panel in (
                AdminPanel.THRESHOLD,
                AdminPanel.HISTORY,
                AdminPanel.SELLING,
                AdminPanel.RECEIVING,
                AdminPanel.CORRECTING,
            ):
                self._set_admin_panel(AdminPanel.DETAIL)
            self._emit()

    # ----- past sales and refunds -----

    def _correction_eligibility(self, number: int) -> tuple[bool, str]:
        """Whether any payment on `number` can be corrected, and a short inline reason when not."""
        book = self._corrections.book
        try:
            book.check(number)
        except ValueError as error:
            if book.history(number):
                return True, ""
            return False, "Sale has a refund" if "refund" in str(error).lower() else "Cannot be corrected"
        standing = book.standing(number)
        if not standing:
            return False, "Cannot be corrected"
        if any(not correction_blocked(p, self._method_name(p.method)) for p in standing):
            return True, ""
        if all(p.method == INVOICE for p in standing):
            return False, "Use Invoices screen"
        return False, "Cannot be corrected"

    def _refund_view(self) -> dict[str, Any]:
        view = self._desk.view()
        mode = view.get("mode")
        if mode == "done":
            refund_id = self._desk.done_refund_id
            same = (
                refund_id is not None
                and self._refund_print.get("mode") == "done"
                and self._refund_print.get("refundId") == refund_id
            )
            view.update(
                {
                    "canReprint": self.printer is not None and refund_id is not None,
                    "printing": bool(self._refund_print.get("printing") or self._past_reprint.get("printing")),
                    "printerAlert": str(self._refund_print.get("printerAlert", "")) if same else "",
                    "reprintStatus": str(self._refund_print.get("reprintStatus", "")) if same else "",
                }
            )
            return view
        number = self._desk.number if mode == "sale" else None
        reprint = self._past_reprint_view("refund", number)
        if mode == "sale":
            same_refund = (
                number is not None
                and self._refund_print.get("mode") == "sale"
                and self._refund_print.get("saleNumber") == number
            )
            reprint["printing"] = bool(reprint["printing"] or self._refund_print.get("printing"))
            if same_refund and (self._refund_print.get("printerAlert") or self._refund_print.get("reprintStatus")):
                reprint["printerAlert"] = str(self._refund_print.get("printerAlert", ""))
                reprint["reprintStatus"] = str(self._refund_print.get("reprintStatus", ""))
        view.update(reprint)
        has_tenders = number is not None and bool(self._desk.past and self._desk.past.tenders)
        can_correct, correct_reason = (
            self._correction_eligibility(number) if has_tenders and number is not None else (False, "")
        )
        view["showCorrect"] = has_tenders
        view["canCorrect"] = can_correct
        view["correctReason"] = correct_reason
        view["fromCustomers"] = self._refund_return == "customers"
        if number is not None and self._corrections.book.history(number):
            view["paid"] += " (corrected)"
        return view

    def _set_sell_panel(self, panel: SellPanel) -> None:
        """Switch the active Sell left-hand panel, clearing outgoing panel payloads."""
        previous = self._sell_panel
        self._confirm_clear = False
        if not self._naming or self._naming.purpose != "line_note":
            self._note_line = None
        if previous == SellPanel.WEIGH:
            self._reset_weighing()
        elif previous == SellPanel.SIZES:
            self._size_group, self._size_page = None, 0
        elif previous == SellPanel.DISCOUNT:
            self._discounting, self._discount_line = "", None
        elif previous == SellPanel.CUSTOM:
            if self._naming and self._naming.purpose == "custom":
                self._naming = None
            self._custom_label, self._custom_tax = "", ""
        elif previous == SellPanel.TAX_EXEMPT:
            self._close_tax_exempt_panel()
        elif previous == SellPanel.PARKED:
            self._confirm_discard = None
        elif previous == SellPanel.CUSTOMER:
            self._reset_sell_customer()
        elif previous == SellPanel.GIFT_CARD_SELL:
            self._reset_gc_sell()
        if previous != panel:
            self._entry = ""
        if panel == SellPanel.WEIGH:
            self._weigh_session += 1
        self._sell_panel = panel

    def _set_admin_panel(self, panel: AdminPanel) -> None:
        """Switch the active Admin sub-panel, clearing outgoing panel payloads."""
        previous = self._admin_panel
        if previous == AdminPanel.PICKER and self._choosing and self._choosing.covered is not None:
            previous = self._choosing.covered
            self._choosing = None
        if panel != AdminPanel.PRICING:
            self._new_name, self._new_barcode = "", ""
        if previous == AdminPanel.THRESHOLD:
            self._threshold_prefilled = False
        elif previous == AdminPanel.HISTORY:
            self._history_page = 0
        elif previous == AdminPanel.CORRECTING:
            self._correction_reason = ""
        elif previous == AdminPanel.ATTACHING:
            self._attaching, self._attach_picked = "", False
        elif previous == AdminPanel.PICKER:
            self._choosing = None
        elif previous == AdminPanel.PICTURES:
            self._picture_choices = []
            self._picture_batch_id += 1
            self._picture_for = ""
            self._picture_page = 0
        if previous != panel:
            self._entry = ""
        self._admin_panel = panel

    def _close_sell_panels(self) -> None:
        """Close every left-hand panel on the Sell screen before opening another."""
        self._set_sell_panel(SellPanel.GRID)

    def _open_sale_from_customers(self, number: int) -> None:
        self._desk = self._new_desk()
        self._entry = ""
        self._clear_past_reprint()
        self._clear_refund_print()
        self._clear_receipt_preview()
        problem = self._desk.open(number)
        if problem:
            self._emit(problem)
            return
        self._refund_return = "customers"
        self._screen = "refund"
        self._emit()

    def _desk_does(self, act: Callable[[], str | None]) -> None:
        """Run one action on the Sales screen, which needs the admin passcode."""
        if self._elevated and self._screen == "refund":
            self._emit(act() or "")

    @Slot(str)
    def refundDatePreset(self, preset: str) -> None:
        self._desk_does(lambda: self._desk.set_date_preset(preset))

    @Slot()
    def refundSearch(self) -> None:
        if self._elevated and self._screen == "refund" and self._desk.number is None:

            def take(query: str) -> str:
                self._desk.set_query(query)
                return ""

            self._naming = Naming(
                "refund_search",
                self._desk.query,
                title="Search sales",
                hint="Customer, clerk, payment method, product or amount",
                done=take,
            )
            self._emit()

    @Slot()
    def refundResetFilters(self) -> None:
        self._desk_does(self._desk.reset_filters)

    @Slot(int)
    def refundTurn(self, by: int) -> None:
        self._desk_does(lambda: self._desk.turn(by))

    @Slot(int)
    def refundOpen(self, number: int) -> None:
        self._entry = ""
        self._clear_past_reprint()
        self._clear_refund_print()
        self._clear_receipt_preview()
        self._desk_does(lambda: self._desk.open(number))

    @Slot()
    def refundViewReceipt(self) -> None:
        if (
            self._elevated
            and self._screen == "refund"
            and self._desk.number is not None
            and not self._desk.reviewing
            and self._desk.done is None
        ):
            self._open_receipt_preview(self._desk.number, "refund")

    @Slot()
    def closeReceiptPreview(self) -> None:
        if self._receipt_preview:
            self._receipt_preview = {}
            self._emit()

    @Slot(str)
    def setReceiptPreviewMode(self, mode: str) -> None:
        if not self._elevated or not self._receipt_preview:
            return
        if mode not in ("standard", "gift"):
            return
        if self._receipt_preview.get("mode") != mode:
            self._receipt_preview["mode"] = mode
            self._emit()

    @Slot()
    def reprintReceiptPreview(self) -> None:
        if not self._elevated or not self._receipt_preview:
            return
        screen = str(self._receipt_preview["screen"])
        number = int(self._receipt_preview["number"])
        gift = str(self._receipt_preview.get("mode", "standard")) == "gift"
        if self._showing_past_sale(screen, number):
            self._reprint_past(number, screen, gift=gift)

    @Slot(int)
    def refundReprintSlip(self, refund_id: int = 0) -> None:
        """Rebuild and reprint a saved refund receipt off-thread. Never opens the drawer or alters records."""
        printer = self.printer
        if (
            not self._elevated
            or self._screen != "refund"
            or printer is None
            or self._refund_print.get("printing")
            or self._past_reprint.get("printing")
        ):
            return
        if self._desk.done is not None:
            mode = "done"
            target_id = refund_id if refund_id > 0 else (self._desk.done_refund_id or 0)
            sale_number = self._desk.number
        elif self._desk.number is not None and not self._desk.reviewing:
            mode = "sale"
            sale_number = self._desk.number
            sale_refunds = self.till.sale_refund_ids(sale_number)
            if not sale_refunds:
                return
            target_id = refund_id if refund_id > 0 else sale_refunds[0]
            if target_id not in sale_refunds:
                return
        else:
            return
        if target_id <= 0 or sale_number is None:
            return
        try:
            saved_refund = self.till.refund_receipt(target_id)
        except KeyError:
            self._emit(f"There is no refund {target_id}.")
            return
        receipt = self._refund_receipt_for_saved(saved_refund)
        self._clear_past_reprint()
        token = object()
        self._refund_print = {
            "token": token,
            "mode": mode,
            "saleNumber": sale_number,
            "refundId": target_id,
            "printing": True,
            "printerAlert": "",
            "reprintStatus": "",
        }
        gate = self._printer_gate()
        self._emit()
        self._print_refund_receipt(printer, gate, receipt, target_id, sale_number, mode=mode, reprint=True, token=token)

    @Slot()
    def refundOpenTyped(self) -> None:
        if self._entry.isdigit():
            self.refundOpen(int(self._entry))
        else:
            self._desk_does(lambda: "Type a whole receipt number.")

    @Slot()
    def refundBack(self) -> None:
        self._entry = ""
        self._clear_past_reprint()
        self._clear_refund_print()
        self._clear_receipt_preview()
        if (
            self._elevated
            and self._screen == "refund"
            and self._refund_return == "customers"
            and self._desk.number is not None
            and not self._desk.reviewing
            and self._desk.done is None
        ):
            self._refund_return = ""
            self._desk = self._new_desk()
            self._screen = "customers"
            self._emit()
            return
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

    @Slot()
    def refundStoreCredit(self) -> None:
        self._desk_does(self._desk.toggle_store_credit)

    @Slot()
    def refundStoreCreditNewCode(self) -> None:
        self._desk_does(self._desk.new_store_credit_code)

    @Slot()
    def refundStoreCreditEnterCode(self) -> None:
        if not self._elevated or self._screen != "refund":
            return

        def take(text: str) -> str:
            return self._desk.set_store_credit_code(text)

        self._open_naming(
            "refund_sc_code",
            self._desk.store_credit_code,
            title="Store credit card code",
            hint="Enter an existing gift card code to reload, or a new code.",
            done=take,
        )

    @Slot(int)
    def refundChoose(self, index: int) -> None:
        self._desk_does(lambda: self._desk.choose(index))

    @Slot(str)
    def refundReason(self, reason: str) -> None:
        self._desk_does(lambda: self._desk.set_reason(reason))

    @Slot()
    def refundReview(self) -> None:
        self._desk_does(self._desk.review)

    @Slot()
    def refundConfirm(self) -> None:
        pulses: list[Callable[[], str]] = []
        just_saved: list[tuple[int, int]] = []

        def act() -> str:
            saved = self._desk.done
            with self.till.defer_drawer(pulses.append):
                problem = self._desk.confirm(self._clerk or self._approver or demo.ADMIN)
            if saved is None and self._desk.done is not None:
                if self._desk.done.cash:
                    self._drawer_activity += 1
                if self._desk.done_refund_id is not None and self._desk.number is not None:
                    just_saved.append((self._desk.done_refund_id, self._desk.number))
            return problem

        self._desk_does(act)
        start_print: Callable[[], None] | None = None
        if just_saved and self.printer is not None:
            refund_id, sale_number = just_saved[0]
            printer, gate = self.printer, self._printer_gate()
            token = object()
            self._refund_print = {
                "token": token,
                "mode": "done",
                "saleNumber": sale_number,
                "refundId": refund_id,
                "printing": True,
                "printerAlert": "",
                "reprintStatus": "",
            }
            self._emit(self._message)

            def _start() -> None:
                try:
                    receipt = self._refund_receipt_for_saved(self.till.refund_receipt(refund_id))
                except Exception:
                    logging.getLogger(__name__).exception("the refund receipt could not be made")
                    self._refund_print = {**self._refund_print, "printing": False}
                    self._refund_print["printerAlert"] = REFUND_PRINTER_FAILED
                    self._emit(self._message)
                    return
                self._print_refund_receipt(
                    printer, gate, receipt, refund_id, sale_number, mode="done", reprint=False, token=token
                )

            start_print = _start
        self._dispatch_drawer(pulses, self._emit_drawer_fallback, then=start_print)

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
        self._set_sell_panel(SellPanel.GRID)  # the panel uses the same keypad
        self._entry = ""
        self._confirming_close = False
        self._reset_close_typing()
        self._drawer_action = DrawerAction(kind)
        self._emit()

    @Slot(str)
    def drawerKind(self, kind: str) -> None:
        """Start again as another kind. Nothing typed for the first one carries over."""
        action = self._drawer_action
        if action and not action.done and kind in DRAWER_TITLES and kind != action.kind:
            self._drawer_action, self._entry = DrawerAction(kind), ""
            self._emit()

    @Slot(str)
    def drawerReason(self, reason: str) -> None:
        action = self._drawer_action
        if action and not action.done:
            action.reason, action.message = " ".join(reason.split()), ""
            self._emit()

    @Slot()
    def drawerTypeReason(self) -> None:
        action = self._drawer_action
        if action and not action.done:
            self._naming = Naming(
                "drawer_reason", "" if action.reason in DRAWER_REASONS[action.kind] else action.reason
            )
            self._emit()

    @Slot()
    def drawerCancel(self) -> None:
        """Leave the panel, also once the event is recorded."""
        if self._drawer_action:
            self._drawer_action, self._entry = None, ""
            self._emit()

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
            self._emit()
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
                self._emit()

    def _ask_or_record_drawer(self) -> None:
        if self.till.drawer_passcode:
            self._ask_admin("drawer", self._drawer_view()["confirmText"])
            return
        try:
            self._record_drawer("")
        except (SaveFailed, ValueError) as error:
            assert self._drawer_action
            self._drawer_action.message = f"Not recorded: {error}"
        self._emit()

    def _record_drawer(self, code: str, *, verified: tuple[Attempt, str] | None = None) -> tuple[Attempt, str]:
        """Have the till record what the panel shows, with the passcode typed for it."""
        action = self._drawer_action
        if action is None or action.done:
            raise ValueError("there is nothing to record")
        cents = 0 if action.kind == "no_sale" else (self._typed_cents() or 0)
        clerk = self._clerk or self.till.admins()[0].name
        pulses: list[Callable[[], str]] = []
        with self.till.defer_drawer(pulses.append):
            event, attempt, problem = self.till.record_drawer_event(
                action.request, action.kind, cents, clerk, action.reason, code, self.now(), verified=verified
            )
        if event is None:
            return attempt, problem
        self._drawer_activity += 1
        self._entry = ""
        label = DRAWER_TITLES[event.kind]
        action.done = f"{label} of {money(abs(event.amount))} recorded." if event.amount else f"{label} recorded."
        action.message = problem or ("" if self.till.has_drawer else "Open the drawer with its key.")
        if self.till.drawer_simulated and not problem:
            action.message = "The demo has a simulated drawer, so nothing opened."

        def on_drawer_problem(drawer_problem: str) -> None:
            if self._drawer_action is action:
                action.message = f"{problem} {drawer_problem}".strip()
                self._emit(self._message)
            else:
                self._emit_drawer_fallback(drawer_problem)

        self._dispatch_drawer(pulses, on_drawer_problem)
        return attempt, ""

    def _reset_close_typing(self) -> None:
        self._close_typing = 0
        self._close_typing_fresh = False
        self._close_typing_prior = None
        self._close_confirm_clear = False

    @Slot(str)
    def setCloseMode(self, mode: str) -> None:
        if not self._elevated or self._screen != "close" or mode not in ("lump_sum", "denominations"):
            return
        if self._close_mode != mode:
            self._close_mode = mode
            self._reset_close_typing()
            self._entry = ""  # nothing half typed stays out of sight
            self._emit()

    def _set_denomination(self, cents: int, count: int) -> None:
        self._close_denominations[cents] = count
        self._confirming_close = False

    @Slot(int, int)
    def stepDenomination(self, cents: int, delta: int) -> None:
        if not self._elevated or self._screen != "close" or cents not in self._close_denominations:
            return
        was_confirm = self._close_confirm_clear
        self._close_confirm_clear = False
        updated = max(0, min(self._close_denominations[cents] + delta, MOST_OF_A_DENOMINATION))
        if updated != self._close_denominations[cents]:
            self._set_denomination(cents, updated)
            self._close_typing_fresh = True
            self._emit()
        elif was_confirm:
            self._emit()

    @Slot(int)
    def typeDenomination(self, cents: int) -> None:
        """Type how many there are of one denomination on the keypad."""
        if not self._elevated or self._screen != "close" or cents not in self._close_denominations:
            return
        self._close_typing = cents
        self._close_typing_fresh = True
        self._close_typing_prior = self._close_denominations[cents]
        self._close_confirm_clear = False
        self._emit()

    @Slot()
    def cancelDenomination(self) -> None:
        """Cancel row typing and restore the denomination's prior count."""
        cents = self._close_typing
        if not self._elevated or self._screen != "close" or not cents:
            return
        if self._close_typing_prior is not None and cents in self._close_denominations:
            self._close_denominations[cents] = self._close_typing_prior
        self._reset_close_typing()
        self._emit()

    @Slot(str)
    def denominationKey(self, pressed: str) -> None:
        cents = self._close_typing
        if not self._elevated or self._screen != "close" or not cents:
            return
        count = self._close_denominations[cents]
        if pressed == "OK":
            self._reset_close_typing()
        elif pressed == "back":
            self._close_confirm_clear = False
            self._set_denomination(cents, count // 10)
            self._close_typing_fresh = False
        elif pressed.isascii() and pressed.isdigit() and len(pressed) == 1:
            typed = int(pressed) + (0 if self._close_typing_fresh else count * 10)
            if typed > MOST_OF_A_DENOMINATION:
                return
            self._close_confirm_clear = False
            self._set_denomination(cents, typed)
            self._close_typing_fresh = False
        else:
            return
        self._emit()

    @Slot()
    def clearDenominations(self) -> None:
        if not self._elevated or self._screen != "close" or self._close_typing:
            return
        if not any(self._close_denominations.values()):
            if self._close_confirm_clear:
                self._close_confirm_clear = False
                self._emit()
            return
        if not self._close_confirm_clear:
            self._close_confirm_clear = True
            self._emit()
            return
        self._close_denominations = dict.fromkeys(denominations_for(), 0)
        self._reset_close_typing()
        self._confirming_close = False
        self._emit()

    def _close_unsaved(self) -> bool:
        """Whether something was counted or typed in the active mode since Save count."""
        if self._day_close.counted is None:
            return False
        if self._close_mode == "denominations":
            return self._close_denominations != self._close_saved_counts
        return self._drawer_action is None and bool(self._entry)

    def _close_blocked(self) -> str:
        """Why the day cannot be finished from this screen, or nothing when it can."""
        problem = self._day_close.blocked(self._drawer_activity, self._unfinished())
        if not problem and self._close_unsaved():
            problem = "The count changed after Save count. Save it again."
        return problem

    @Slot()
    def saveCount(self) -> None:
        if not self._elevated or self._screen != "close":
            return
        if self._close_mode == "denominations":
            total = denomination_total(self._close_denominations)
            counts = {denom: qty for denom, qty in self._close_denominations.items() if qty > 0}
            if self._save(lambda: self._day_close.save_count(total, self._drawer_activity, counts)):
                self._close_saved_counts = dict(self._close_denominations)
                self._reset_close_typing()
                self._entry = ""
                self._confirming_close = False
                self._emit()
            return
        typed = self._typed_cents()
        if typed is None:
            return
        if self._save(lambda: self._day_close.save_count(typed, self._drawer_activity, None)):
            self._close_saved_counts = dict(self._close_denominations)
            self._close_confirm_clear = False
            self._confirming_close = False
            self._entry = ""
            self._emit()

    @Slot(int)
    def closeTurnMethods(self, by: int) -> None:
        if not self._elevated or self._screen != "close":
            return
        day = self._day()
        count = len(dict.fromkeys([*dict(day.sales_by_method), *dict(day.totals.refunds_by_method)]))
        pages = max((count - 1) // CLOSE_METHOD_ROWS + 1, 1)
        self._close_method_page = max(0, min(self._close_method_page + by, pages - 1))
        self._emit()

    @Slot()
    def finishDay(self) -> None:
        if not self._elevated or self._screen != "close":
            return
        self._close_confirm_clear = False
        problem = self._close_blocked()
        if problem or self._day_close.counted is None:
            self._emit(f"Not closed: {problem}")
            return
        day = self._day()
        difference = self._day_close.counted - day.expected
        if difference != 0 or self.till.parked:
            self._confirming_close = True
            self._emit()
            return
        self._commit_close()

    @Slot()
    def cancelClose(self) -> None:
        if self._screen == "close" and self._confirming_close:
            self._confirming_close = False
            self._emit()

    @Slot()
    def confirmClose(self) -> None:
        if not self._elevated or self._screen != "close" or not self._confirming_close:
            return
        self._confirming_close = False
        if problem := self._close_blocked():
            self._emit(f"Not closed: {problem}")
            return
        self._commit_close()

    def _commit_close(self) -> None:
        day = self._day()
        parked = len(self.till.parked)
        try:
            closed = self._day_close.finish(self._approver, self._drawer_activity, self._unfinished())
        except (SaveFailed, ValueError) as error:
            self._emit(f"Not closed: {error}")
            return
        sales_map = dict(day.sales_by_method)
        refunds_map = dict(day.totals.refunds_by_method)
        methods = dict.fromkeys([*sales_map, *refunds_map])
        by_method = [(self._method_name(m), sales_map.get(m, 0), refunds_map.get(m, 0)) for m in methods]
        invoices_paid = ", ".join(f"{way} {money(paid)}" for way, paid in day.totals.invoices_by_way)
        self._set_close_done(
            at=closed.at,
            closed_by=closed.closed_by,
            by_method=by_method,
            total_sales=day.total_sales,
            total_refunds=day.total_refunds,
            opening_float=day.opening_float,
            cash_sales=day.cash_sales,
            invoice_cash=day.totals.invoice_cash,
            top_ups=day.totals.top_ups,
            cash_refunds=day.totals.cash_refunds,
            payouts=day.payouts,
            drops=day.totals.drops,
            expected=closed.expected,
            counted=closed.counted,
            denominations=closed.denominations,
            invoices_paid=invoices_paid,
            cash_corrections=day.totals.drawer_corrections,
            corrections=day.totals.corrections,
            correction_entries=self._reports.book.corrections(self._reports.book.between_closes(1)),
            stored_value=day.totals.stored_value,
            parked_count=parked,
            from_history=False,
            reprint=False,
        )
        self._close_denominations = dict.fromkeys(denominations_for(), 0)
        self._close_saved_counts = dict(self._close_denominations)
        self._close_mode = "lump_sum"
        self._reset_close_typing()
        self._screen = "close_done"
        self._emit()

    def _open_close_history(self, close_id: int) -> str:
        """Open a historical day_close row on CloseDoneScreen using ReportStore.between_closes()."""
        record = self._reports.book.close_record(close_id)
        if record is None:
            return "That day close could not be found."
        reach = self._reports.book.close_reach(close_id)
        payments = self._reports.book.payments(reach)
        by_method = [
            (self._method_name(way.method), way.taken, way.back) for way in payments.ways if way.taken or way.back
        ]
        cards = payments.stored_value
        total_sales = sum(sales for _, sales, _ in by_method) - cards.issued - cards.reloaded
        total_refunds = sum(refunds for _, _, refunds in by_method) - cards.refunded
        invoices_paid = ", ".join(f"{way} {money(paid)}" for way, paid in payments.invoices)
        self._set_close_done(
            at=record.at,
            closed_by=record.closed_by,
            by_method=by_method,
            total_sales=total_sales,
            total_refunds=total_refunds,
            opening_float=record.opening_float,
            cash_sales=record.cash_sales,
            invoice_cash=record.invoice_cash,
            top_ups=record.top_ups,
            cash_refunds=record.cash_refunds,
            payouts=record.payouts,
            drops=record.drops,
            expected=record.expected,
            counted=record.counted,
            denominations=record.denominations,
            invoices_paid=invoices_paid,
            cash_corrections=record.cash_corrections,
            corrections=[(way.method, way.corrected) for way in payments.ways if way.corrected],
            correction_entries=payments.corrections,
            stored_value=payments.stored_value,
            parked_count=0,
            from_history=True,
            reprint=True,
        )
        self._screen = "close_done"
        return ""

    def _set_close_done(
        self,
        *,
        at: str,
        closed_by: str,
        by_method: list[tuple[str, int, int]],
        total_sales: int,
        total_refunds: int,
        opening_float: int,
        cash_sales: int,
        invoice_cash: int,
        top_ups: int,
        cash_refunds: int,
        payouts: int,
        drops: int,
        expected: int,
        counted: int,
        denominations: dict[int, int] | None = None,
        invoices_paid: str,
        cash_corrections: int,
        corrections: Sequence[tuple[str, int]],
        correction_entries: Sequence[Corrected] = (),
        stored_value: StoredValueSummary | None = None,
        parked_count: int,
        from_history: bool,
        reprint: bool,
    ) -> None:
        moment = local_time(at)
        when = f"{moment:%b} {moment.day}, {moment.year}  \u00b7  {moment:%H:%M}"
        diff = counted - expected
        diff_words = _over_short(diff)
        diff_text = f"Difference {diff_words}" if diff else "No difference"
        self._last_z_report = format_z_report(
            shop=self.till.shop_profile.name or demo.SHOP,
            when=when,
            closed_by=closed_by,
            by_method=by_method,
            total_sales=total_sales,
            total_refunds=total_refunds,
            opening_float=opening_float,
            cash_sales=cash_sales,
            invoice_cash=invoice_cash,
            top_ups=top_ups,
            cash_refunds=cash_refunds,
            payouts=payouts,
            drops=drops,
            expected=expected,
            counted=counted,
            denominations=denominations,
            invoices_paid=invoices_paid,
            cash_corrections=cash_corrections,
            corrections=corrections_text(corrections, cash_corrections, self._method_name),
            stored_value=stored_value,
            parked_count=parked_count,
            trial=self.hardware is not None,
        )
        self._close_done_method_page = 0
        self._close_done_from_history = from_history
        denom_lines = denomination_lines(denominations)
        self._close_done = {
            "token": uuid4().hex,
            "when": when,
            "closedBy": closed_by,
            "counted": money(counted),
            "expected": money(expected),
            "difference": diff_words,
            "differenceText": diff_text,
            "hasVariance": diff != 0,
            "nextFloat": money(counted),
            "denominations": [
                {"label": label, "count": qty, "subtotal": money(subtotal)} for label, qty, subtotal in denom_lines
            ],
            "denominationSummary": ", ".join(f"{label} \u00d7 {qty}" for label, qty, _ in denom_lines),
            "byMethod": [
                {"method": name, "sales": money(sales), "refunds": money(refunds)} for name, sales, refunds in by_method
            ],
            "totalSales": money(total_sales),
            "totalRefunds": money(total_refunds),
            "invoicesPaid": invoices_paid,
            "storedValue": (
                f"Gift cards & store credit  \u00b7  Liability {money(stored_value.outstanding)}"
                if stored_value is not None and stored_value.any_activity
                else ""
            ),
            "cashCorrections": money(cash_corrections) if cash_corrections else "",
            **self._corrections_view(corrections, cash_corrections, correction_entries),
            "float": money(opening_float),
            "sales": money(cash_sales),
            "invoiceCash": money(invoice_cash) if invoice_cash else "",
            "topUps": money(top_ups),
            "refunds": money(cash_refunds),
            "payouts": money(payouts),
            "drops": money(drops),
            "parkedCount": parked_count,
            "fromHistory": from_history,
            "canPrint": self.printer is not None,
            "reprint": reprint,
            "printing": False,
            "printerAlert": "",
            "printStatus": "",
            "simulated": "Demo: the printer is simulated, so nothing prints." if self._simulated else "",
        }

    @Slot()
    def printXReport(self) -> None:
        """Print a non-closing mid-day X-report snapshot via ReceiptPrinter.print_receipt()."""
        if not self._elevated or self._screen != "close" or self.printer is None or self._x_report_printing:
            return
        if self._unfinished():
            self._emit("Settle the unfinished checkout first.")
            return
        if not self.till.day_totals_current():
            self._emit("Could not read current totals. Try again before printing.")
            return
        printer = self.printer
        day = self._day()
        moment = datetime.fromtimestamp(self.now()).astimezone()
        when = f"{moment:%b} {moment.day}, {moment.year}  \u00b7  {moment:%H:%M}"
        sales_map = dict(day.sales_by_method)
        refunds_map = dict(day.totals.refunds_by_method)
        methods = dict.fromkeys([*sales_map, *refunds_map])
        by_method = [(self._method_name(m), sales_map.get(m, 0), refunds_map.get(m, 0)) for m in methods]
        invoices_paid = ", ".join(f"{way} {money(paid)}" for way, paid in day.totals.invoices_by_way)
        lines = format_x_report(
            shop=self.till.shop_profile.name or demo.SHOP,
            when=when,
            by_method=by_method,
            total_sales=day.total_sales,
            total_refunds=day.total_refunds,
            tax_net=day.totals.tax_net,
            opening_float=day.opening_float,
            cash_sales=day.cash_sales,
            invoice_cash=day.totals.invoice_cash,
            top_ups=day.totals.top_ups,
            cash_refunds=day.totals.cash_refunds,
            payouts=day.payouts,
            drops=day.totals.drops,
            expected=day.expected,
            invoices_paid=invoices_paid,
            cash_corrections=day.totals.drawer_corrections,
            corrections=corrections_text(day.totals.corrections, day.totals.drawer_corrections, self._method_name),
            stored_value=day.totals.stored_value,
            parked_count=len(self.till.parked),
            trial=self.hardware is not None,
        )
        gate = self._printer_gate()
        self._x_report_printing = True
        self._emit()

        def on_done(problem: str, _unconfirmed: bool) -> None:
            self._x_report_printing = False
            if self._screen != "close" or self._message:
                self._emit(self._message)
                return
            if problem:
                self._emit(problem)
            else:
                status = "Simulated X-report sent to printer (demo mode)." if self._simulated else "X-report printed."
                self._emit(Good(status))

        self._dispatch_print(
            printer=printer,
            gate=gate,
            lines=lines,
            log_label="the X-report",
            fallback_problem="The X-report did not print.",
            on_done=on_done,
        )

    @Slot()
    def printZReport(self) -> None:
        """Print or reprint the Z-report slip via ReceiptPrinter.print_receipt()."""
        if (
            not self._elevated
            or self._screen != "close_done"
            or self.printer is None
            or self._close_done.get("printing")
        ):
            return
        printer = self.printer
        gate = self._printer_gate()
        lines = self._last_z_report
        reprint = bool(self._close_done.get("reprint"))
        token = self._close_done.get("token")
        self._close_done = {**self._close_done, "printing": True, "printerAlert": "", "printStatus": ""}
        self._emit()

        def on_done(problem: str, _unconfirmed: bool) -> None:
            if self._close_done.get("token") == token:
                if problem:
                    self._close_done = {
                        **self._close_done,
                        "printing": False,
                        "printerAlert": problem,
                        "printStatus": "",
                    }
                else:
                    status = (
                        "Simulated Z-report sent to printer (demo mode)."
                        if self._simulated
                        else ("Z-report reprinted." if reprint else "Z-report printed.")
                    )
                    self._close_done = {
                        **self._close_done,
                        "printing": False,
                        "reprint": True,
                        "printerAlert": "",
                        "printStatus": status,
                    }
                self._emit(self._message)

        self._dispatch_print(
            printer=printer,
            gate=gate,
            lines=lines,
            log_label="the Z-report",
            fallback_problem="The Z-report did not print.",
            on_done=on_done,
            reprint=reprint,
        )

    @Slot(int)
    def closeDoneTurnMethods(self, by: int) -> None:
        if not self._elevated or self._screen != "close_done" or not self._close_done:
            return
        count = len(self._close_done.get("byMethod", []))
        pages = max((count - 1) // CLOSE_DONE_METHOD_ROWS + 1, 1)
        self._close_done_method_page = max(0, min(self._close_done_method_page + by, pages - 1))
        self._emit()

    @Slot()
    def closeDone(self) -> None:
        """Leave CloseDoneScreen: return to StartScreen (or Reports when opened from history)."""
        if not self._elevated or self._screen != "close_done":
            return
        if self._close_done_from_history:
            self._close_done, self._last_z_report, self._close_done_method_page = {}, (), 0
            self._close_done_from_history = False
            self._reports.refresh_closes()
            self._screen = "reports"
            self._emit()
            return
        counted = self._close_done.get("counted", "")
        has_var = self._close_done.get("hasVariance", False)
        diff = self._close_done.get("difference", "")
        self.go("start")  # clears transient close state and signs out clerk
        off = f", {diff}" if has_var else ", as expected"
        self._emit(Good(f"Day closed with {counted} in the drawer{off}."))

    # ----- CSV catalog import and export -----

    def set_import_folder(self, folder: Path) -> None:
        """Set the starting folder for CSV import/export (used by tests and configuration)."""
        self._importer.default_folder = folder.resolve()
        self._importer.browse(folder)

    def _open_admin_export_picker(self, kind: str) -> None:
        if self._admin_export_busy or self._admin_export_picker is not None:
            return
        picker = FolderPicker(self._importer.default_folder)
        picker.browse(self._importer.folder)
        self._admin_export_picker = picker
        self._admin_export_kind = kind
        self._emit()

    def _admin_export_picker_does(self, act: Callable[[FolderPicker], None]) -> None:
        picker = self._admin_export_picker
        if not self._elevated or self._screen != "admin" or self._admin_export_busy or picker is None:
            return
        act(picker)
        self._emit()

    @Slot(str)
    def adminExportBrowse(self, folder: str) -> None:
        self._admin_export_picker_does(lambda picker: picker.browse(Path(folder)))

    @Slot()
    def adminExportUp(self) -> None:
        self._admin_export_picker_does(lambda picker: picker.go_up())

    @Slot(int)
    def adminExportFolderTurn(self, by: int) -> None:
        self._admin_export_picker_does(lambda picker: picker.turn(by))

    @Slot()
    def adminExportCancel(self) -> None:
        def cancel(_picker: FolderPicker) -> None:
            self._admin_export_picker = None
            self._admin_export_kind = ""

        self._admin_export_picker_does(cancel)

    @Slot()
    def adminExportSaveHere(self) -> None:
        picker = self._admin_export_picker
        if not self._elevated or self._screen != "admin" or picker is None or picker.busy:
            return
        self._export_products(self._admin_export_kind, picker)

    @Slot()
    def exportTemplate(self) -> None:
        self._export_products("template")

    @Slot()
    def exportCatalog(self) -> None:
        self._export_products("catalogue")

    def _export_products(self, kind: str, picker: FolderPicker | None = None) -> None:
        if not self._elevated or self._screen not in ("admin", "import") or kind not in ("template", "catalogue"):
            return
        if picker is None and self._screen == "admin":
            self._open_admin_export_picker(kind)
            return
        target = picker if picker is not None else self._importer
        if target.busy:
            return
        folder = target.folder
        snapshot = list(self.products.values()) if kind == "catalogue" else []
        methods = self.till.for_marked
        target.busy, target.busy_text, target.error = True, f"Exporting {kind}...", ""
        if picker is None:
            self._importer.notice = ""
        self._emit()

        def work() -> Path:
            if kind == "template":
                return write_template_file(folder)
            return write_catalog_file(folder, snapshot, methods)

        def done(dest: Any, error: Exception | None) -> None:
            target.busy = False
            if error is not None:
                target.error = f"Could not export {kind}: {error}"
            elif picker is not None:
                self._admin_export_picker = None
                self._admin_export_kind = ""
                self._importer.browse(folder)
                self._admin_notice = f"Saved {dest.name} in {dest.parent.name or dest.parent}"
            else:
                self._importer.refresh_entries()
                self._importer.notice = (
                    f"Saved template: {dest.name}"
                    if kind == "template"
                    else f"Exported {len(snapshot)} products to {dest.name}"
                )
            self._emit()

        self._run_off_thread(work, done)

    @Slot(str)
    def importBrowse(self, folder_path: str) -> None:
        if self._elevated and self._screen == "import" and not self._importer.busy:
            self._importer.browse(Path(folder_path))
            self._emit()

    @Slot()
    def importUp(self) -> None:
        if self._elevated and self._screen == "import" and not self._importer.busy:
            self._importer.go_up()
            self._emit()

    @Slot()
    def importRefresh(self) -> None:
        if self._elevated and self._screen == "import" and not self._importer.busy:
            self._importer.error = ""
            self._importer.notice = ""
            if not self._importer.folder.is_dir() and self._importer.default_folder.is_dir():
                self._importer.folder = self._importer.default_folder.resolve()
                self._importer.file_page = 0
            self._importer.refresh_entries()
            self._emit()

    @staticmethod
    def _friendly_import_file_error(path: Path, error: OSError) -> str:
        if isinstance(error, FileNotFoundError):
            return f"Could not find {path.name}. Check that the file or USB drive is still connected, then tap Refresh."
        if isinstance(error, PermissionError):
            return (
                f"Could not open {path.name} because permission was denied. Check the file permissions and try again."
            )
        if isinstance(error, IsADirectoryError):
            return f"{path.name} is a folder, not a CSV file."
        return f"Could not read {path.name}. Check that the file or USB drive is still connected and try again."

    @Slot(str)
    def importSelectFile(self, file_path: str) -> None:
        if not self._elevated or self._screen != "import" or self._importer.busy:
            return
        path = Path(file_path)
        was_dir = any(entry["path"] == file_path and entry["isDir"] for entry in self._importer._entries_cache)
        if path.is_dir() or was_dir:
            self._importer.browse(path)
            self._emit()
            return
        self._importer.busy = True
        self._importer.busy_text = f"Reading {path.name}..."
        self._importer.error = ""
        self._importer.notice = ""
        self._emit()

        def work() -> Any:
            with path.open("rb") as stream:
                return parse_csv_bytes(stream.read(MAX_CSV_BYTES + 1))

        def done(result: Any, error: Exception | None) -> None:
            self._importer.busy = False
            if error is not None:
                if isinstance(error, OSError):
                    self._importer.refresh_entries()
                    self._importer.error = self._friendly_import_file_error(path, error)
                else:
                    self._importer.error = str(error)
            else:
                self._importer.set_parsed(path, result)
            self._emit()

        self._run_off_thread(work, done)

    @Slot(int)
    def importTurn(self, by: int) -> None:
        if self._elevated and self._screen == "import" and not self._importer.busy:
            self._importer.turn(by)
            self._emit()

    @Slot(str)
    def importSetMode(self, mode: str) -> None:
        if self._elevated and self._screen == "import" and not self._importer.busy and mode in ("upsert", "add_only"):
            typed_mode: ImportMode = "add_only" if mode == "add_only" else "upsert"
            self._importer.set_mode(typed_mode)
            self._emit()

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
            self._emit()

    @Slot(str)
    def importCycleColumn(self, field_name: str) -> None:
        if self._elevated and self._screen == "import" and not self._importer.busy:
            self._importer.cycle_column(field_name)
            self._emit()

    @Slot(str)
    def importCycleColumnBack(self, field_name: str) -> None:
        if self._elevated and self._screen == "import" and not self._importer.busy:
            self._importer.cycle_column(field_name, -1)
            self._emit()

    def _start_import_preview(self) -> None:
        parsed = self._importer.parsed
        if parsed is None:
            return
        path = self._importer.file_path
        mapping = dict(self._importer.mapping)
        existing = dict(self.products)
        tax_keys = tuple(r.key for r in self.tax.rates)
        mode = self._importer.mode
        source, methods = self._importer.source, self.till.for_marked
        self._importer.busy = True
        self._importer.busy_text = "Validating rows..."
        self._importer.error = ""
        self._emit()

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
            self._emit()

        self._run_off_thread(work, done)

    @Slot()
    def importRunPreview(self) -> None:
        if not self._elevated or self._screen != "import" or self._importer.busy or self._importer.parsed is None:
            return
        missing = self._importer.missing_required_fields()
        if missing:
            self._importer.error = f"Map required fields before previewing: {', '.join(missing)}."
            self._emit()
            return
        self._start_import_preview()

    @Slot()
    def importReloadFile(self) -> None:
        if not self._elevated or self._screen != "import" or self._importer.busy or self._importer.file_path is None:
            return
        path = self._importer.file_path
        self._importer.dry_run = None
        self._importer.parsed = None
        self._importer.busy = True
        self._importer.busy_text = f"Reloading {path.name}..."
        self._importer.error = ""
        self._importer.notice = ""
        self._emit()

        def work() -> Any:
            with path.open("rb") as stream:
                return parse_csv_bytes(stream.read(MAX_CSV_BYTES + 1))

        def done(result: Any, error: Exception | None) -> None:
            if error is not None:
                self._importer.busy = False
                if isinstance(error, OSError):
                    self._importer.error = self._friendly_import_file_error(path, error)
                else:
                    self._importer.error = str(error)
                self._emit()
                return
            prior = self._importer.mapping.copy()
            old_headers = self._importer.headers
            self._importer.set_parsed(path, result, preserve_mapping=True)
            if prior != self._importer.mapping or old_headers != self._importer.headers:
                self._importer.busy = False
                self._importer.notice = "Columns changed. Check the mapping before previewing."
                self._emit()
                return
            if self._importer.missing_required_fields():
                self._importer.busy = False
                self._emit()
                return
            self._start_import_preview()

        self._run_off_thread(work, done)

    @Slot(str)
    def importSetFilter(self, mode: str) -> None:
        if self._elevated and self._screen == "import" and not self._importer.busy:
            self._importer.set_filter(mode)
            self._emit()

    @Slot()
    def importExportErrors(self) -> None:
        if not self._elevated or self._screen != "import" or self._importer.busy:
            return
        dry = self._importer.dry_run
        if dry is None or not dry.errors:
            return
        folder = self._importer.folder
        folder_label = self._importer._folder_label()
        self._importer.busy = True
        self._importer.busy_text = "Saving error report..."
        self._importer.error = ""
        self._emit()

        def done(result: Any, error: Exception | None) -> None:
            self._importer.busy = False
            if error is not None:
                self._importer.error = f"Could not save error report: {error}"
            else:
                dest: Path = result
                self._importer.notice = f"Saved error report: {dest.name} in {folder_label}"
            self._emit()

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
        self._emit()

        # On this thread: the database connection belongs to it, and nothing else can write meanwhile.
        try:
            added, updated = self.till.import_products(batch, counts, add_only=add_only)
        except SaveFailed as error:
            self._importer.error = f"Nothing was imported: {error}"
        else:
            self._importer.set_done(added, updated)
            if off := ", ".join(self.till.switched_off):
                self._importer.done_notice = f"{off} is now switched off: no product is marked for it."
        self._importer.busy = False
        self._emit()

    @Slot()
    def importBack(self) -> None:
        if not self._elevated or self._screen != "import" or self._importer.busy:
            return
        if not self._importer.back_step():
            self.go("admin")
        else:
            self._emit()
