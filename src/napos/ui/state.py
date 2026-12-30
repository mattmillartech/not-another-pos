"""Shared UI state types used by the controller and its screen mixins."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Protocol


class SellPanel(StrEnum):
    """Mutually exclusive left-hand panels on the Sell screen."""

    GRID = "grid"
    WEIGH = "weigh"
    SIZES = "sizes"
    DISCOUNT = "discount"
    CUSTOM = "custom"
    PARKED = "parked"
    CUSTOMER = "customer"
    TAX_EXEMPT = "tax_exempt"
    GIFT_CARD_SELL = "gift_card_sell"


class AdminPanel(StrEnum):
    """Mutually exclusive detail and overlay sub-panels on the Admin Products screen."""

    DETAIL = "detail"
    PRICING = "pricing"
    COST = "cost"
    RECEIVING = "receiving"
    CORRECTING = "correcting"
    TARE = "tare"
    THRESHOLD = "threshold"
    SELLING = "selling"
    HISTORY = "history"
    ATTACHING = "attaching"
    MARKING = "marking"
    PICKER = "picker"
    PICTURES = "pictures"


class InputMode(StrEnum):
    """Physical keyboard input routing mode for the active screen."""

    LOCK = "lock"
    BARCODE = "barcode"
    NAME = "name"
    SETUP = "setup"
    SCAN = "scan"
    KEYPAD = "keypad"
    NONE = "none"


if TYPE_CHECKING:
    import threading
    from typing import Any

    from ..domain.sale import Product, Sale
    from ..services.access import Attempt
    from ..services.day_close import DaySummary
    from ..services.refunds import RefundDesk
    from ..services.till import Till
    from .importing import CatalogImportDesk
    from .picking import Picking
    from .workers import DaemonPool


class Good(str):
    """A message that says something went as asked, so it is not shown as an error."""


@dataclass
class Naming:
    """A name being typed on the screen keyboard."""

    purpose: str  # "new", "rename", or "drawer_reason"
    text: str = ""
    shift: bool = False
    caps_lock: bool = False
    message: str = ""
    title: str = ""
    hint: str = ""  # an example, or what else helps, under what is typed
    done: Callable[[str], str] | None = None  # takes the text on OK, and says what is wrong with it, if anything
    max_length: int = 0  # 0 falls back to NAME_LENGTH
    after: int = 0  # characters to the right of the cursor, so text put in whole leaves it at the end

    @property
    def cursor(self) -> int:
        return max(0, len(self.text) - self.after)

    def move_to(self, position: int) -> None:
        self.after = len(self.text) - min(max(position, 0), len(self.text))


class ControllerHost:
    """Type-checking base for UI screen mixins; empty at runtime so QObject's metaclass is unaffected."""

    if TYPE_CHECKING:
        till: Till
        sale: Sale
        now: Callable[[], float]
        monotonic: Callable[[], float]
        _screen: str
        _elevated: bool
        _admin_actor: str
        _clerk_payouts: bool
        _clerk: str
        _lock: Any
        _naming: Naming | None
        _drawer_action: Any
        _drawer_activity: int
        _message: str
        _entry: str
        _st_scope_kind: str
        _st_scope_value: str
        _sell_panel: SellPanel
        _admin_panel: AdminPanel
        _attaching: str
        _attach_picked: bool
        _active: int | None
        _checkout: str
        _gc_adjust_open: bool
        _importer: CatalogImportDesk
        _desk: RefundDesk
        _admin: str
        _admin_category: str
        _admin_group: str
        _admin_page: int
        _known_categories: list[str]
        _choosing: Picking | None
        _bulk_mode: bool
        _bulk_keys: set[str]
        _bulk_category: str | None
        _bulk_supplier: str | None
        _bulk_confirming: bool
        _bg_executor: DaemonPool
        _passcode_executor: DaemonPool
        _backup_executor: DaemonPool

        @property
        def products(self) -> dict[str, Product]: ...

        def _emit(self, message: str = "") -> None: ...
        def _ask_payout(self, question: str) -> None: ...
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
        def _ask_admin(
            self,
            then: str,
            message: str = "",
            act: Callable[[str], None] | None = None,
            record: Callable[[tuple[Attempt, str]], tuple[Attempt, str]] | None = None,
        ) -> None: ...
        def _rotate_backup_executor(self) -> None: ...
        def _run_off_thread(
            self,
            work: Callable[[], Any],
            on_done: Callable[[Any, Exception | None], None],
            *,
            executor: DaemonPool | None = None,
            cancel: threading.Event | None = None,
        ) -> threading.Event | None: ...
        def _clear_past_reprint(self) -> None: ...
        def _clear_receipt_preview(self) -> None: ...
        def _open_receipt_preview(self, number: int, screen: str) -> None: ...
        def _past_reprint_view(self, screen: str, number: int | None) -> dict[str, Any]: ...
        def _reprint_past(self, number: int, screen: str) -> None: ...
        def _take_marks(self) -> list[str]: ...
        def _typed_cents(self) -> int | None: ...
        def _gc_guess(self, code: str) -> str: ...
        def _day(self) -> DaySummary: ...
        def _unfinished(self) -> bool: ...
        def _method_name(self, method: str) -> str: ...
        def _open_close_history(self, close_id: int) -> str: ...
        def _change_product(self, *, audit: bool = False, **changes: object) -> bool: ...
        def _supplier_names(self) -> list[str]: ...
        def _save(self, write: Callable[[], None]) -> bool: ...
        def newCategory(self) -> None: ...
        def editSupplier(self, new: bool = False) -> None: ...
        def _set_sell_panel(self, panel: SellPanel) -> None: ...
        def _set_admin_panel(self, panel: AdminPanel) -> None: ...
        def _close_sell_panels(self) -> None: ...
        def _open_sale_from_customers(self, number: int) -> None: ...
        def _stocktake_apply_scope(self, scope_kind: str, scope_value: str) -> None: ...
        def _picker_view(self) -> dict[str, Any]: ...
        def openPicker(self, purpose: str) -> None: ...


class ShellHost(Protocol):
    """Shared shell capabilities exposed by Controller to composed QObject sub-controllers."""

    @property
    def till(self) -> Till: ...

    def now(self) -> float: ...
    def screen(self) -> str: ...
    def elevated(self) -> bool: ...
    def clerk(self) -> str: ...
    def emit(self, message: str = "") -> None: ...
    def open_naming(
        self,
        purpose: str,
        text: str = "",
        *,
        title: str = "",
        hint: str = "",
        done: Callable[[str], str] | None = None,
    ) -> None: ...
    def ask_admin(
        self,
        then: str,
        message: str = "",
        act: Callable[[str], None] | None = None,
        record: Callable[[tuple[Attempt, str]], tuple[Attempt, str]] | None = None,
    ) -> None: ...
    def run_action(
        self,
        screen: str,
        act: Callable[[], str | None],
        *,
        allow: bool = True,
        save_prefix: str = "Not saved: ",
        before: Callable[[], None] | None = None,
        after: Callable[[], None] | None = None,
    ) -> None: ...
    def run_off_thread(
        self,
        work: Callable[[], Any],
        on_done: Callable[[Any, Exception | None], None],
        *,
        executor: DaemonPool | None = None,
        cancel: threading.Event | None = None,
    ) -> threading.Event | None: ...
