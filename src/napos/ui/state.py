"""Shared UI state types used by the controller and its composed sub-controllers."""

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

    from ..services.access import Attempt
    from ..services.till import Till
    from .workers import DaemonPool


class Good(str):
    """A message that says something went as asked, so it is not shown as an error."""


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


NO_AUTO_UPPER_PURPOSES = frozenset(
    {
        "search",
        "admin_search",
        "pick_search",
        "barcode",
        "unit",
        "pack_name",
        "shop_profile_lower",
        "network_printer",
    }
)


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
    tokens: tuple[dict[str, Any], ...] = ()

    @property
    def cursor(self) -> int:
        return max(0, len(self.text) - self.after)

    @property
    def auto_upper(self) -> bool:
        return not self.cursor and self.purpose not in NO_AUTO_UPPER_PURPOSES

    def move_to(self, position: int) -> None:
        self.after = len(self.text) - min(max(position, 0), len(self.text))

    def insert_token(self, token: str, *, default_limit: int) -> bool:
        """Insert an explicitly allowlisted identity token at the cursor within max_length."""
        allowed = {str(item.get("token", "")) for item in self.tokens}
        if not token or token not in allowed:
            return False
        at = self.cursor
        before = self.text[:at]
        after = self.text[at:]
        prefix = ""
        if before and before.endswith("}"):
            prefix = " \u00b7 "
        elif before and not before[-1].isspace() and before[-1] not in ("(", "/"):
            prefix = " "
        inserted = f"{prefix}{token}"
        limit = self.max_length or default_limit
        if len(self.text) + len(inserted) > limit:
            self.message = f"Line is limited to {limit} characters."
            return False
        self.text = before + inserted + after
        self.shift = False
        self.message = ""
        return True


class ShellHost(Protocol):
    """Shared shell capabilities exposed by Controller to composed QObject sub-controllers."""

    @property
    def till(self) -> Till: ...

    def now(self) -> float: ...
    def monotonic(self) -> float: ...
    def screen(self) -> str: ...
    def elevated(self) -> bool: ...
    def refund_allowed(self) -> bool: ...
    def admin_actor(self) -> str: ...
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
        max_length: int = 0,
        tokens: tuple[dict[str, Any], ...] = (),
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
