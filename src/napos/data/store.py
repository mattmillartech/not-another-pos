"""Save and load the catalogue, sales, refunds and stock."""

from __future__ import annotations

import base64
import binascii
import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime

from ..domain.access import Person
from ..domain.branding import DEFAULT_THEME_KEY, MAX_STORED_LOGO_BYTES, BrandingSettings
from ..domain.devices import DeviceSettings
from ..domain.discount import Discount
from ..domain.invoices import DEFAULT_TERM, TERM_DAYS
from ..domain.methods import OtherMethod
from ..domain.money import CASH_STEPS, DEFAULT_CURRENCY, currency_spec
from ..domain.refunds import CASH as CASH_KEY
from ..domain.refunds import Plan, SaleFilter
from ..domain.sale import ParkedCart, PendingCheckout, Product, Sale, StockMovement
from ..domain.scale import WeighSettings
from ..domain.shop import ShopProfile
from ..domain.stored_value import StoredValueSummary
from ..domain.tax import TaxRate, TaxSettings
from .catalog import CatalogDecision, CatalogStore, _audit_product, _marked, _marks
from .customers import CustomerStore
from .database import Connection, maintain_database, transaction
from .invoices import STANDING, InvoiceStore
from .sales import (
    CHANGE,
    LINE_COLUMNS,
    ROUNDING,
    Back,
    Handover,
    InvoiceWay,
    PastSale,
    Quote,
    ReceiptPayment,
    RefundChanged,
    SaleListContext,
    SaleStore,
    SavedReceipt,
    SavedRefundReceipt,
)
from .staff import StaffStore
from .stored_value import StoredValueStore

__all__ = [
    "CHANGE",
    "DRAWER_COUNT_SETTING",
    "DRAWER_EVENT_KINDS",
    "LINE_COLUMNS",
    "MAX_DRAWER_CASH",
    "ROUNDING",
    "STANDING",
    "Back",
    "CashDrawerEvent",
    "CatalogDecision",
    "CatalogStore",
    "DayClose",
    "DayTotals",
    "DrawerCount",
    "Handover",
    "InvoiceWay",
    "LedgerPosition",
    "PastSale",
    "Quote",
    "ReceiptPayment",
    "RefundChanged",
    "SaleListContext",
    "SaleStore",
    "SavedReceipt",
    "SavedRefundReceipt",
    "StaffStore",
    "Store",
    "_audit_product",
    "_marked",
    "_marks",
    "check_drawer_event",
    "parse_denominations",
    "serialize_denominations",
]


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


DRAWER_EVENT_KINDS = ("no_sale", "cash_drop", "float_top_up")
MAX_DRAWER_CASH = 1_000_000  # cents: the most one cash drop or float top-up may be


@dataclass(frozen=True)
class CashDrawerEvent:
    """One open of the cash drawer without a sale: a no-sale, a cash drop or a float top-up."""

    id: int
    at: str
    kind: str
    amount: int  # signed cents: 0 for no_sale, below 0 for cash_drop, above 0 for float_top_up
    clerk: str
    reason: str
    authorised_by: str  # the admin who allowed it; empty when no passcode was needed


DRAWER_COUNT_SETTING = "day_close.count"


@dataclass(frozen=True)
class LedgerPosition:
    """The ledger position a drawer count was saved at."""

    since: str
    last_sale: int
    last_refund: int
    last_event: int
    last_payout: int
    last_invoice_payment: int
    last_payment_reversal: int = 0
    last_payment_correction: int = 0
    last_stored_value_entry: int = 0


def _normalize_denominations(denominations: Mapping[int, int]) -> dict[int, int]:
    """Validate positive cent keys and non-negative integer counts, returning non-zero pairs largest first."""
    normalized: dict[int, int] = {}
    for denom, qty in sorted(denominations.items(), reverse=True):
        if type(denom) is not int or denom <= 0:
            raise ValueError("denomination value must be a positive integer")
        if type(qty) is not int or qty < 0:
            raise ValueError("denomination counts cannot be negative")
        if qty > 0:
            normalized[denom] = qty
    return normalized


def serialize_denominations(denominations: Mapping[int, int] | None) -> str | None:
    """Serialize optional denomination counts to JSON text, or None when absent."""
    if denominations is None:
        return None
    normalized = _normalize_denominations(denominations)
    return json.dumps({str(denom): qty for denom, qty in normalized.items()})


def parse_denominations(raw: str | None) -> dict[int, int] | None:
    """Parse stored JSON denomination counts, or None when absent."""
    if raw is None:
        return None
    data = json.loads(raw)
    if not isinstance(data, dict):
        return None
    return {int(k): int(v) for k, v in data.items() if int(v) > 0}


@dataclass(frozen=True)
class DrawerCount:
    """A drawer count saved for the open day, and the ledger position it was taken at."""

    counted: int
    position: LedgerPosition
    denominations: dict[int, int] | None = None


@dataclass(frozen=True)
class DayTotals:
    """What the till saved since the last close, or since its first sale before there is one."""

    since: str  # when that close was; empty before the first
    opening_float: int  # what was counted in the drawer then
    sales_by_method: tuple[tuple[str, int], ...]  # after rounding and change; cash is less what any gave
    refunds_by_method: tuple[tuple[str, int], ...]  # by how it was given back
    top_ups: int
    drops: int
    events: int  # how many drawer events, no-sales included
    last_sale: int  # the last of each kind counted here
    last_refund: int
    last_event: int
    payouts: int = 0  # cash paid out of the drawer to payees, less what was reversed
    last_payout: int = 0  # counts the payouts not made in cash too
    invoices_by_way: tuple[tuple[str, int], ...] = ()  # invoices paid, less what was undone; no sale is in it twice
    last_invoice_payment: int = 0
    last_payment_reversal: int = 0
    # Payments put right in this day, by method: what each one gained or lost. The sales above are as rung up.
    corrections: tuple[tuple[str, int], ...] = ()
    # The cash of those for this day's own sales. A closed day's drawer was counted as it was, so a correction
    # to one of its sales is already in the float and moves no expected cash.
    drawer_corrections: int = 0
    last_payment_correction: int = 0
    last_stored_value_entry: int = 0
    stored_value: StoredValueSummary = field(default_factory=StoredValueSummary)
    tax_net: int = 0

    @property
    def invoice_cash(self) -> int:
        return dict(self.invoices_by_way).get(CASH_KEY, 0)

    @property
    def cash_sales(self) -> int:
        return dict(self.sales_by_method).get(CASH_KEY, 0)

    @property
    def cash_refunds(self) -> int:
        return dict(self.refunds_by_method).get(CASH_KEY, 0)

    @property
    def position(self) -> LedgerPosition:
        return LedgerPosition(
            self.since,
            self.last_sale,
            self.last_refund,
            self.last_event,
            self.last_payout,
            self.last_invoice_payment,
            self.last_payment_reversal,
            self.last_payment_correction,
            self.last_stored_value_entry,
        )


@dataclass(frozen=True)
class DayClose:
    """A closed day, as it was recorded."""

    at: str
    closed_by: str
    expected: int
    counted: int
    denominations: dict[int, int] | None = None
    currency_code: str = ""

    @property
    def difference(self) -> int:
        return self.counted - self.expected


def check_drawer_event(kind: str, cents: int, reason: str) -> str:
    """Refuse an event that cannot be recorded. Returns the reason, tidied."""
    if kind not in DRAWER_EVENT_KINDS:
        raise ValueError(f"unknown drawer event kind: {kind!r}")
    if type(cents) is not int:  # a bool or a float is not an amount of cents
        raise ValueError("the amount must be whole cents")
    if kind == "no_sale" and cents:
        raise ValueError("opening the drawer without a sale moves no money")
    if kind != "no_sale" and cents <= 0:
        raise ValueError("the amount must be positive")
    if cents > MAX_DRAWER_CASH:
        raise ValueError("that is more than one drop or top-up may be")
    cleaned = " ".join(reason.split())
    if not cleaned:
        raise ValueError("a drawer event needs a reason")
    return cleaned


class Store:
    """Compatibility facade over focused persistence stores, plus settings, devices, and day close."""

    def __init__(self, connection: Connection, clock: Callable[[], str] = _now) -> None:
        self.db = connection
        self.clock = clock

        def _clock() -> str:
            return self.clock()

        self.stored_value = StoredValueStore(connection, _clock)
        self.catalog = CatalogStore(connection, _clock)
        self.staff = StaffStore(connection, _clock)
        self.customers = CustomerStore(self)
        self.invoices = InvoiceStore(self)
        self.sales = SaleStore(
            connection,
            _clock,
            catalog=self.catalog,
            staff=self.staff,
            stored_value=self.stored_value,
            customers=self.customers,
            invoices=self.invoices,
        )
        self._has_day_close_currency = bool(
            self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='day_close_currency'").fetchone()
        )

    # ----- catalogue and stock (delegated to CatalogStore) -----

    def put_product(self, product: Product, *, actor: str = "", proposal: CatalogDecision | None = None) -> None:
        self.catalog.put_product(product, actor=actor, proposal=proposal)

    def bulk_update_products(self, products: Iterable[Product], *, actor: str = "") -> int:
        return self.catalog.bulk_update_products(products, actor=actor)

    def reject_product_proposal(self, actor: str, proposal: CatalogDecision) -> None:
        self.catalog.reject_product_proposal(actor, proposal)

    def proposal_decided(self, proposal_id: str) -> bool:
        return self.catalog.proposal_decided(proposal_id)

    def proposal_results(self, epoch: str, limit: int) -> list[dict[str, str]]:
        return self.catalog.proposal_results(epoch, limit)

    def import_products(
        self, products: Iterable[Product], counts: Mapping[str, int] | None = None, *, add_only: bool = False
    ) -> tuple[int, int]:
        return self.catalog.import_products(products, counts, add_only=add_only)

    def products(self, keys: Iterable[str] | None = None) -> list[Product]:
        return self.catalog.products(keys)

    def stock(self, key: str) -> int:
        return self.catalog.stock(key)

    def stock_history(self, key: str, *, limit: int = 50, offset: int = 0) -> tuple[list[StockMovement], int]:
        return self.catalog.stock_history(key, limit=limit, offset=offset)

    def move_stock(self, key: str, kind: str, quantity: int, note: str = "") -> None:
        self.catalog.move_stock(key, kind, quantity, note)

    def correct_stock(self, key: str, counted: int, note: str) -> None:
        self.catalog.correct_stock(key, counted, note)

    def receive(self, key: str, quantity: int, note: str) -> int:
        return self.catalog.receive(key, quantity, note)

    def _movement(self, key: str, kind: str, quantity: int, sale_id: int | None, note: str = "") -> int:
        return self.catalog._movement(key, kind, quantity, sale_id, note)

    # ----- staff, setup, and passcode/discount controls (delegated to StaffStore) -----

    def code_tries(self) -> tuple[int, float, float]:
        return self.staff.code_tries()

    def put_code_tries(self, count: int, until: float, last: float) -> None:
        self.staff.put_code_tries(count, until, last)

    def discount_codes(self) -> dict[str, Discount]:
        return self.staff.discount_codes()

    def put_discount_code(self, code: str, discount: Discount) -> None:
        self.staff.put_discount_code(code, discount)

    def remove_discount_code(self, code: str) -> None:
        self.staff.remove_discount_code(code)

    def people(self) -> list[Person]:
        return self.staff.people()

    def put_people(self, people: Iterable[Person]) -> None:
        self.staff.put_people(people)

    def rename_person(self, old_name: str, new_name: str) -> None:
        self.staff.rename_person(old_name, new_name)

    def initialised(self) -> bool:
        return self.staff.initialised()

    def recovery_confirmed(self) -> bool:
        return self.staff.recovery_confirmed()

    def finish_setup(self, admin: Person, shop: ShopProfile | None = None) -> None:
        """Save the admin's first passcode, optional shop profile, and that the recovery key is written down."""
        if shop is not None:
            shop.check()
        with transaction(self.db):
            self.staff.finish_setup(admin)
            if shop is not None:
                self.put_shop_profile(shop)

    def initialise(self, products: Iterable[Product], tax: TaxSettings) -> None:
        """Fill a new database with its first products and settings, all or nothing."""
        with transaction(self.db):
            self.put_tax_settings(tax)
            for product in products:
                self.catalog.put_product(product)
            self.staff.mark_initialised()

    def staff_discount_limit(self) -> int:
        return self.staff.staff_discount_limit()

    def put_staff_discount_limit(self, limit: int) -> None:
        self.staff.put_staff_discount_limit(limit)

    def custom_amount_passcode(self) -> bool:
        return self.staff.custom_amount_passcode()

    def put_custom_amount_passcode(self, required: bool) -> None:
        self.staff.put_custom_amount_passcode(required)

    def drawer_passcode(self) -> bool:
        return self.staff.drawer_passcode()

    def put_drawer_passcode(self, required: bool) -> None:
        self.staff.put_drawer_passcode(required)

    # ----- ways of paying the owner sets up -----

    def methods(self) -> list[OtherMethod]:
        """Every one there has ever been, oldest first, those switched off included."""
        rows = self.db.execute(
            "SELECT key, name, denomination, restricted, same_form, gives_change, active FROM payment_method"
            " ORDER BY rowid"
        )
        return [OtherMethod(key, name, face, *map(bool, rules)) for key, name, face, *rules in rows]

    def put_method(self, method: OtherMethod) -> None:
        """Add a way of paying or change one. Payments made with it keep the rules they were made under."""
        method.check()
        with transaction(self.db):
            self.db.execute(
                "INSERT INTO payment_method (key, name, denomination, restricted, same_form, gives_change, active)"
                " VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(key) DO UPDATE SET name = excluded.name,"
                " denomination = excluded.denomination, restricted = excluded.restricted,"
                " same_form = excluded.same_form, gives_change = excluded.gives_change, active = excluded.active",
                (method.key, method.name, method.face, method.restricted, method.same_form, method.change,
                 method.active),
            )  # fmt: skip

    # ----- single settings -----

    def setting(self, name: str) -> str:
        row = self.db.execute("SELECT value FROM setting WHERE name = ?", (name,)).fetchone()
        return str(row[0]) if row else ""

    def put_setting(self, name: str, value: str) -> None:
        self.put_settings({name: value})

    def put_settings(self, values: dict[str, str]) -> None:
        """Save several that only make sense together: all of them, or none."""
        with transaction(self.db):
            self.db.executemany("INSERT OR REPLACE INTO setting VALUES (?, ?)", values.items())

    # ----- shop profile -----

    def put_shop_profile(
        self,
        profile: ShopProfile,
        *,
        actor: str = "",
        proposal: CatalogDecision | None = None,
    ) -> None:
        profile.check()
        clean = profile.normalized()
        clean.check()
        with transaction(self.db):
            before = self.shop_profile()
            for name, value in (
                ("shop.name", clean.name),
                ("shop.short_name", clean.short_name),
                ("shop.phone", clean.phone),
                ("shop.website", clean.website),
                ("shop.address", clean.address),
                ("shop.social", clean.social),
                ("shop.receipt_header", clean.receipt_header),
                ("shop.receipt_footer", clean.receipt_footer),
                ("shop.currency", clean.currency_code),
                ("cash.step", str(clean.cash_step)),
            ):
                self.db.execute("INSERT OR REPLACE INTO setting VALUES (?, ?)", (name, value))
            if clean.currency_code != before.currency_code:
                self.db.execute("DELETE FROM setting WHERE name = ?", (DRAWER_COUNT_SETTING,))
            if actor and (proposal is not None or before != clean):
                # Same durable audit as catalogue edits, in the same
                # transaction, so a settings-only change is attributed too.
                self.db.execute(
                    "INSERT INTO catalog_audit"
                    " (at, actor, product_key, kind, decision, proposal_id, epoch, before, after)"
                    " VALUES (?, ?, '', ?, 'approved', ?, ?, ?, ?)",
                    (
                        self.clock(),
                        actor,
                        proposal.kind if proposal else "shop profile",
                        proposal.proposal_id if proposal else None,
                        (proposal.epoch or None) if proposal else None,
                        json.dumps(asdict(before), sort_keys=True),
                        json.dumps(asdict(clean), sort_keys=True),
                    ),
                )

    def pending_web_proposals(self) -> list[dict[str, object]]:
        """Read durable pending web-admin proposals stored in the encrypted till database."""
        row = self.db.execute("SELECT value FROM setting WHERE name = 'change_review.pending_web'").fetchone()
        if not row or not row[0]:
            return []
        try:
            raw = json.loads(row[0])
        except ValueError:
            return []
        if not isinstance(raw, list):
            return []
        return [entry for entry in raw if isinstance(entry, dict)]

    def put_pending_web_proposals(self, items: list[dict[str, object]]) -> None:
        """Persist durable pending web-admin proposals atomically inside the encrypted till database."""
        with transaction(self.db):
            if not items:
                self.db.execute("DELETE FROM setting WHERE name = 'change_review.pending_web'")
            else:
                self.db.execute(
                    "INSERT INTO setting VALUES ('change_review.pending_web', ?)"
                    " ON CONFLICT(name) DO UPDATE SET value = excluded.value",
                    (json.dumps(items, separators=(",", ":")),),
                )

    def shop_profile(self) -> ShopProfile:
        values = dict(self.db.execute("SELECT name, value FROM setting WHERE name LIKE 'shop.%'").fetchall())
        return ShopProfile(
            name=values.get("shop.name", ""),
            short_name=values.get("shop.short_name", ""),
            phone=values.get("shop.phone", ""),
            website=values.get("shop.website", ""),
            address=values.get("shop.address", ""),
            social=values.get("shop.social", ""),
            receipt_header=values.get("shop.receipt_header", ""),
            receipt_footer=values.get("shop.receipt_footer", ""),
            cash_step=self.cash_step(),
            currency_code=values.get("shop.currency", "") or DEFAULT_CURRENCY,
        ).normalized()

    def has_sales_or_products(self) -> bool:
        """Whether any persisted monetary ledger, catalog, or payout-limit data exists, locking decimal precision changes."""
        row = self.db.execute(
            "SELECT EXISTS(SELECT 1 FROM sale LIMIT 1)"
            " OR EXISTS(SELECT 1 FROM product LIMIT 1)"
            " OR EXISTS(SELECT 1 FROM cash_drawer_event WHERE amount <> 0 LIMIT 1)"
            " OR EXISTS(SELECT 1 FROM payout LIMIT 1)"
            " OR EXISTS(SELECT 1 FROM payout_rate LIMIT 1)"
            " OR EXISTS(SELECT 1 FROM day_close LIMIT 1)"
            " OR EXISTS(SELECT 1 FROM stored_value_card LIMIT 1)"
            " OR EXISTS(SELECT 1 FROM stored_value_entry LIMIT 1)"
            " OR EXISTS(SELECT 1 FROM payment_reversal LIMIT 1)"
            " OR EXISTS(SELECT 1 FROM parked_cart LIMIT 1)"
            " OR EXISTS(SELECT 1 FROM pending_checkout LIMIT 1)"
            " OR EXISTS(SELECT 1 FROM discount_code WHERE amount <> 0 LIMIT 1)"
            " OR EXISTS(SELECT 1 FROM payment_method WHERE denomination > 0 LIMIT 1)"
            " OR EXISTS(SELECT 1 FROM setting"
            " WHERE name IN ('payouts.clerk_limit', 'payouts.clerk_daily') AND CAST(value AS INTEGER) > 0 LIMIT 1)"
        ).fetchone()
        if row and row[0]:
            return True
        raw_own = self.setting("payouts.clerk_own")
        if raw_own:
            try:
                own = json.loads(raw_own)
            except (TypeError, ValueError):
                own = None
            if isinstance(own, dict):
                for limits in own.values():
                    if isinstance(limits, list | tuple) and any(
                        isinstance(value, int) and not isinstance(value, bool) and value > 0 for value in limits
                    ):
                        return True
        return False

    def open_day_currency_switch_block(self) -> str:
        """Return a reason string when open-day activity, float, held carts, stored-value balances, or unpaid invoices block changing currency, else ''."""
        if self.db.execute("SELECT 1 FROM pending_checkout LIMIT 1").fetchone():
            return "Settle the unfinished checkout before changing currency."
        if self.db.execute("SELECT 1 FROM parked_cart LIMIT 1").fetchone():
            return "Clear or complete parked carts before changing currency."
        closed = self.db.execute(
            "SELECT counted, last_sale, last_refund, last_event, last_payout, last_invoice_payment,"
            " last_payment_correction, last_stored_value_entry FROM day_close ORDER BY id DESC LIMIT 1"
        ).fetchone()
        opening, sale, refund, event, payout, invoice, correction, sv_entry = closed or (0, 0, 0, 0, 0, 0, 0, 0)
        if int(opening) != 0:
            return "Close the day with a zero drawer balance before changing currency."
        row = self.db.execute(
            "SELECT EXISTS(SELECT 1 FROM sale WHERE id > ? LIMIT 1)"
            " OR EXISTS(SELECT 1 FROM refund WHERE id > ? LIMIT 1)"
            " OR EXISTS(SELECT 1 FROM cash_drawer_event WHERE id > ? AND amount <> 0 LIMIT 1)"
            " OR EXISTS(SELECT 1 FROM payout WHERE id > ? LIMIT 1)"
            " OR EXISTS(SELECT 1 FROM invoice_payment WHERE id > ? LIMIT 1)"
            " OR EXISTS(SELECT 1 FROM payment_correction WHERE id > ? LIMIT 1)"
            " OR EXISTS(SELECT 1 FROM stored_value_entry WHERE id > ? LIMIT 1)",
            (sale, refund, event, payout, invoice, correction, sv_entry),
        ).fetchone()
        if row and row[0]:
            return "Close the day with a zero drawer balance before changing currency."
        if self.stored_value.has_outstanding_balance():
            return "Clear all gift-card and store-credit balances before changing currency."
        if self.invoices.has_unpaid():
            return "Settle all unpaid invoices before changing currency."
        return ""

    # ----- branding & themes -----

    def put_branding(self, settings: BrandingSettings) -> None:
        settings.check()
        clean = settings.normalized()
        clean.check()
        encoded_logo = base64.b64encode(clean.logo_png).decode("ascii") if clean.logo_png else ""
        with transaction(self.db):
            for name, value in (
                ("branding.theme", clean.theme),
                ("branding.receipt_logo", "1" if clean.receipt_logo else "0"),
                ("branding.header_logo", "1" if clean.header_logo else "0"),
                ("branding.logo_png", encoded_logo),
            ):
                self.db.execute("INSERT OR REPLACE INTO setting VALUES (?, ?)", (name, value))

    def branding(self) -> BrandingSettings:
        values = dict(self.db.execute("SELECT name, value FROM setting WHERE name LIKE 'branding.%'").fetchall())
        raw_logo = values.get("branding.logo_png", "")
        logo_png = b""
        if raw_logo:
            try:
                decoded = base64.b64decode(raw_logo.encode("ascii"), validate=True)
            except (ValueError, binascii.Error, UnicodeEncodeError):
                decoded = b""
            if 0 < len(decoded) <= MAX_STORED_LOGO_BYTES and decoded.startswith(b"\x89PNG\r\n\x1a\n"):
                logo_png = decoded
        return BrandingSettings(
            theme=values.get("branding.theme", DEFAULT_THEME_KEY),
            logo_png=logo_png,
            receipt_logo=values.get("branding.receipt_logo") == "1",
            header_logo=values.get("branding.header_logo") == "1",
        ).normalized()

    # ----- weighing settings -----

    def put_weigh_settings(self, settings: WeighSettings) -> None:
        with transaction(self.db):
            for name, value in (
                ("weigh.manual_weight_admin", str(int(settings.manual_weight_admin))),
                ("weigh.manual_tare_admin", str(int(settings.manual_tare_admin))),
                ("weigh.unit", settings.unit),
            ):
                self.db.execute("INSERT OR REPLACE INTO setting VALUES (?, ?)", (name, value))

    def weigh_settings(self) -> WeighSettings:
        values = dict(self.db.execute("SELECT name, value FROM setting WHERE name LIKE 'weigh.%'").fetchall())
        return WeighSettings(
            manual_weight_admin=values.get("weigh.manual_weight_admin") == "1",
            manual_tare_admin=values.get("weigh.manual_tare_admin") == "1",
            unit=values.get("weigh.unit", "kg"),
        )

    # ----- devices -----

    def put_device_settings(self, settings: DeviceSettings) -> None:
        with transaction(self.db):
            for name, value in asdict(settings).items():
                stored = str(int(value) if isinstance(value, bool) else value)
                self.db.execute("INSERT OR REPLACE INTO setting VALUES (?, ?)", (f"device.{name}", stored))

    def device_settings(self) -> DeviceSettings:
        values = dict(self.db.execute("SELECT name, value FROM setting WHERE name LIKE 'device.%'").fetchall())
        plain = DeviceSettings()
        return DeviceSettings(
            printer=values.get("device.printer", plain.printer),
            columns=int(values.get("device.columns", plain.columns)),
            drawer=values.get("device.drawer") == "1",
            scale_port=values.get("device.scale_port", plain.scale_port),
            scale_baud=int(values.get("device.scale_baud", plain.scale_baud)),
        )

    # ----- tax -----

    def put_tax_settings(self, settings: TaxSettings) -> None:
        """Replace the till's tax settings. Saved sales keep the tax they were made with."""
        with transaction(self.db):
            keys = {rate.key for rate in settings.rates}
            used = self.db.execute("SELECT DISTINCT tax FROM product WHERE tax NOT IN ('', 'none')").fetchall()
            missing = {row[0] for row in used} | ({settings.default} - {""})
            if missing - keys:
                raise ValueError(f"tax rates still in use: {sorted(missing - keys)}")
            self.db.execute("DELETE FROM tax_rate")
            for rate in settings.rates:
                self.db.execute("INSERT INTO tax_rate VALUES (?, ?, ?)", (rate.key, rate.name, rate.points))
            for name, value in (
                ("tax.enabled", str(int(settings.enabled))),
                ("tax.included", str(int(settings.included))),
                ("tax.default", settings.default),
            ):
                self.db.execute("INSERT OR REPLACE INTO setting VALUES (?, ?)", (name, value))

    def tax_settings(self) -> TaxSettings:
        values = dict(self.db.execute("SELECT name, value FROM setting WHERE name LIKE 'tax.%'").fetchall())
        rates = self.db.execute("SELECT key, name, points FROM tax_rate ORDER BY rowid").fetchall()
        return TaxSettings(
            enabled=values.get("tax.enabled") == "1",
            included=values.get("tax.included") == "1",
            rates=tuple(TaxRate(*rate) for rate in rates),
            default=values.get("tax.default", ""),
        )

    def cash_step(self) -> int:
        """Cash rounding step in cents (1 means no rounding). Defaults to 1 when absent."""
        row = self.db.execute("SELECT value FROM setting WHERE name = 'cash.step'").fetchone()
        if row is None:
            return 1
        step = int(row[0])
        if step not in CASH_STEPS:
            raise ValueError(f"unsupported cash step: {step}")
        return step

    def put_cash_step(self, step: int) -> None:
        row = self.db.execute("SELECT value FROM setting WHERE name = 'shop.currency'").fetchone()
        spec = currency_spec(row[0] if row and row[0] else DEFAULT_CURRENCY)
        if isinstance(step, bool) or step not in spec.cash_steps:
            raise ValueError(f"cash step must be one of {spec.cash_steps}")
        with transaction(self.db):
            self.db.execute(
                "INSERT INTO setting VALUES ('cash.step', ?) ON CONFLICT(name) DO UPDATE SET value = excluded.value",
                (str(step),),
            )

    def invoice_default_terms(self) -> str:
        """Default payment terms for new invoices at checkout."""
        row = self.db.execute("SELECT value FROM setting WHERE name = 'invoice.default_terms'").fetchone()
        if row is None or row[0] not in TERM_DAYS:
            return DEFAULT_TERM
        return str(row[0])

    def put_invoice_default_terms(self, term: str) -> None:
        if term not in TERM_DAYS:
            raise ValueError(f"unknown invoice payment term: {term!r}")
        with transaction(self.db):
            self.db.execute(
                "INSERT INTO setting VALUES ('invoice.default_terms', ?)"
                " ON CONFLICT(name) DO UPDATE SET value = excluded.value",
                (term,),
            )

    # ----- sales, reversals, receipts, refunds, pending, parked (delegated to SaleStore) -----

    def save_sale(self, checkout: str, clerk: str, sale: Sale, parked_id: int | None = None) -> int:
        return self.sales.save_sale(checkout, clerk, sale, parked_id)

    def gift_code_held(self, code: str, parked_id: int | None = None, checkout: str = "") -> bool:
        return self.sales.gift_code_held(code, parked_id, checkout)

    def save_reversal(self, request: str, checkout: str, clerk: str, authorised_by: str, sale: Sale) -> None:
        self.sales.save_reversal(request, checkout, clerk, authorised_by, sale)

    def sale_count(
        self,
        *,
        bounds: tuple[int, int] | None = None,
        query: str = "",
        method_keys: Sequence[str] = (),
        filters: SaleFilter | None = None,
    ) -> int:
        return self.sales.sale_count(bounds=bounds, query=query, method_keys=method_keys, filters=filters)

    def took_cash(self, number: int) -> bool:
        return self.sales.took_cash(number)

    def recent_sales(
        self,
        limit: int,
        offset: int = 0,
        *,
        bounds: tuple[int, int] | None = None,
        query: str = "",
        method_keys: Sequence[str] = (),
        filters: SaleFilter | None = None,
    ) -> list[tuple[int, str, str, int, int, bool, str]]:
        return self.sales.recent_sales(
            limit, offset, bounds=bounds, query=query, method_keys=method_keys, filters=filters
        )

    def sale_list_context(self, sale_ids: Sequence[int]) -> dict[int, SaleListContext]:
        return self.sales.sale_list_context(sale_ids)

    def historical_sale_clerks(self) -> tuple[str, ...]:
        return self.sales.historical_sale_clerks()

    def historical_sale_methods(self) -> tuple[str, ...]:
        return self.sales.historical_sale_methods()

    def sale_receipt(self, number: int) -> SavedReceipt:
        return self.sales.sale_receipt(number)

    def refund_id_for_request(self, request: str) -> int | None:
        return self.sales.refund_id_for_request(request)

    def sale_refund_ids(self, number: int) -> tuple[int, ...]:
        return self.sales.sale_refund_ids(number)

    def sale_refund_summaries(self, number: int) -> tuple[tuple[int, str, int], ...]:
        """Saved refunds for sale `number` as `(id, at, total_cents)`, newest first."""
        rows = self.db.execute(
            "SELECT r.id, r.at, coalesce(sum(l.amount), 0)"
            " FROM refund r"
            " LEFT JOIN refund_line l ON l.refund_id = r.id"
            " WHERE r.sale_id = ?"
            " GROUP BY r.id, r.at"
            " ORDER BY r.id DESC",
            (number,),
        ).fetchall()
        return tuple((int(row[0]), str(row[1]), int(row[2])) for row in rows)

    def refund_receipt(self, refund_id: int) -> SavedRefundReceipt:
        return self.sales.refund_receipt(refund_id)

    def past_sale(self, number: int) -> PastSale:
        return self.sales.past_sale(number)

    def plan(self, number: int, quantities: list[int]) -> Plan:
        return self.sales.plan(number, quantities)

    def quotes(
        self,
        number: int,
        quantities: list[int],
        cash_instead_of_card: bool = False,
        *,
        to_store_credit: bool = False,
        store_credit_code: str = "",
    ) -> list[Quote]:
        return self.sales.quotes(
            number,
            quantities,
            cash_instead_of_card,
            to_store_credit=to_store_credit,
            store_credit_code=store_credit_code,
        )

    def save_refund(
        self,
        request: str,
        number: int,
        clerk: str,
        reason: str,
        confirmed: Quote,
        restock: frozenset[int] = frozenset(),
        cash_instead_of_card: bool = False,
        *,
        to_store_credit: bool = False,
        store_credit_code: str = "",
    ) -> Handover:
        return self.sales.save_refund(
            request,
            number,
            clerk,
            reason,
            confirmed,
            restock,
            cash_instead_of_card,
            to_store_credit=to_store_credit,
            store_credit_code=store_credit_code,
        )

    def save_pending(self, checkout: str, clerk: str, sale: Sale, parked_id: int | None = None) -> None:
        self.sales.save_pending(checkout, clerk, sale, parked_id)

    def pending_checkouts(self) -> list[PendingCheckout]:
        return self.sales.pending_checkouts()

    def park_cart(self, clerk: str, sale: Sale, checkout: str, parked_id: int | None = None) -> ParkedCart:
        return self.sales.park_cart(clerk, sale, checkout, parked_id)

    def resume_cart(
        self, parked_id: int, current: tuple[str, Sale, str, int | None] | None = None
    ) -> tuple[ParkedCart, ParkedCart | None]:
        return self.sales.resume_cart(parked_id, current)

    def parked_carts(self) -> list[ParkedCart]:
        return self.sales.parked_carts()

    def discard_parked_cart(self, parked_id: int) -> None:
        self.sales.discard_parked_cart(parked_id)

    def update_parked_note(self, parked_id: int, note: str) -> None:
        self.sales.update_parked_note(parked_id, note)

    # ----- cash drawer -----

    def save_drawer_event(
        self, request: str, kind: str, cents: int, clerk: str, reason: str, authorised_by: str
    ) -> tuple[CashDrawerEvent, bool]:
        """Record one drawer event, and say whether it is new.

        `cents` is never negative; the sign saved comes from `kind`. Repeating a
        request writes nothing and returns the first record.
        """
        cleaned = check_drawer_event(kind, cents, reason)
        signed = -cents if kind == "cash_drop" else cents
        columns = "id, at, kind, amount, clerk, reason, authorised_by"
        with transaction(self.db):
            found = self.db.execute(f"SELECT {columns} FROM cash_drawer_event WHERE request = ?", (request,)).fetchone()
            if found:
                event = CashDrawerEvent(*found)
                if (event.kind, event.amount, event.clerk, event.reason) != (kind, signed, clerk, cleaned):
                    raise ValueError("that request already recorded something else")
                return event, False
            at = self.clock()
            number = self.db.execute(
                "INSERT INTO cash_drawer_event (request, at, kind, amount, clerk, reason, authorised_by)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (request, at, kind, signed, clerk, cleaned, authorised_by),
            ).lastrowid
        return CashDrawerEvent(int(number), at, kind, signed, clerk, cleaned, authorised_by), True

    # ----- the day -----

    def day_totals(self) -> DayTotals:
        """Every sale, refund, drawer event, payout and invoice paid since the last close.

        They are found by number, not by time: a sale in the same second as a close, or
        one saved after the clock was set back, is counted in exactly one day.
        """
        closed = self.db.execute(
            "SELECT at, counted, last_sale, last_refund, last_event, last_payout, last_invoice_payment,"
            " last_payment_correction, last_stored_value_entry FROM day_close ORDER BY id DESC LIMIT 1"
        ).fetchone()
        since, opening, sale, refund, event, payout, invoice, correction, sv_entry = closed or (
            "",
            0,
            0,
            0,
            0,
            0,
            0,
            0,
            0,
        )
        # Change given for a voucher left the drawer, so it is on top of what the voucher paid for.
        sales: dict[str, int] = {}
        change_given = 0
        for method, amount, change in self.db.execute(
            f"SELECT p.method, sum(p.applied), sum({CHANGE}) FROM payment p WHERE p.sale_id > ?"
            " GROUP BY p.method ORDER BY min(p.rowid)",
            (sale,),
        ).fetchall():
            sales[method] = int(amount + change)
            change_given += int(change)
        if change_given:
            sales[CASH_KEY] = sales.get(CASH_KEY, 0) - change_given
        invoices = self.db.execute(
            "SELECT way, sum(paid) FROM invoice_payment WHERE id > ? GROUP BY way HAVING sum(paid) <> 0"
            " ORDER BY min(rowid)",
            (invoice,),
        ).fetchall()
        corrections = self.db.execute(
            "SELECT method, sum(amount) FROM ("
            " SELECT id, old_method AS method, -old_amount AS amount FROM payment_correction WHERE id > ?"
            " UNION ALL SELECT id, new_method, new_amount FROM payment_correction WHERE id > ?"
            ") GROUP BY method HAVING sum(amount) <> 0 ORDER BY min(id)",
            (correction, correction),
        ).fetchall()
        drawer_corrections = self.db.execute(
            "SELECT coalesce(sum((new_method = ?) * new_amount - (old_method = ?) * old_amount), 0)"
            " FROM payment_correction WHERE id > ? AND sale_id > ?",
            (CASH_KEY, CASH_KEY, correction, sale),
        ).fetchone()[0]
        active_code = self.shop_profile().currency_code
        has_refund_currency = (
            self.db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'refund_currency'").fetchone()
            is not None
        )
        if has_refund_currency:
            cash_back = self.db.execute(
                "SELECT coalesce(sum(r.money_paid), 0) FROM refund r"
                " LEFT JOIN refund_currency rc ON rc.refund_id = r.id"
                " WHERE r.id > ? AND coalesce(rc.currency, ?) = ?",
                (refund, active_code, active_code),
            ).fetchone()[0]
            # Cash is what was handed over, after rounding, so its unrounded parts are left out here.
            others = self.db.execute(
                "SELECT CASE WHEN m.held THEN m.method ELSE m.given_by END AS way, sum(m.amount)"
                " FROM refund_method m"
                " LEFT JOIN refund_currency rc ON rc.refund_id = m.refund_id"
                " WHERE m.refund_id > ? AND (m.held OR m.given_by <> ?)"
                " AND coalesce(rc.currency, ?) = ?"
                " GROUP BY way HAVING sum(m.amount) > 0 ORDER BY min(m.rowid)",
                (refund, CASH_KEY, active_code, active_code),
            ).fetchall()
        else:
            cash_back = self.db.execute(
                "SELECT coalesce(sum(money_paid), 0) FROM refund WHERE id > ?", (refund,)
            ).fetchone()[0]
            # Cash is what was handed over, after rounding, so its unrounded parts are left out here.
            others = self.db.execute(
                "SELECT CASE WHEN held THEN method ELSE given_by END AS way, sum(amount) FROM refund_method"
                " WHERE refund_id > ? AND (held OR given_by <> ?) GROUP BY way HAVING sum(amount) > 0"
                " ORDER BY min(rowid)",
                (refund, CASH_KEY),
            ).fetchall()
        refunds = [(CASH_KEY, cash_back)] if cash_back else []
        top_ups, drops, events = self.db.execute(
            "SELECT coalesce(sum(max(amount, 0)), 0), coalesce(sum(max(-amount, 0)), 0), count(*)"
            " FROM cash_drawer_event WHERE id > ?",
            (event,),
        ).fetchone()
        paid_out = self.db.execute(
            "SELECT coalesce(sum(paid), 0) FROM payout WHERE id > ? AND source = 'cash'", (payout,)
        ).fetchone()[0]
        sale_tax = self.db.execute("SELECT coalesce(sum(tax), 0) FROM sale_line WHERE sale_id > ?", (sale,)).fetchone()[
            0
        ]
        if has_refund_currency:
            refund_tax = self.db.execute(
                "SELECT coalesce(sum(l.tax), 0) FROM refund_line l"
                " LEFT JOIN refund_currency rc ON rc.refund_id = l.refund_id"
                " WHERE l.refund_id > ? AND coalesce(rc.currency, ?) = ?",
                (refund, active_code, active_code),
            ).fetchone()[0]
        else:
            refund_tax = self.db.execute(
                "SELECT coalesce(sum(tax), 0) FROM refund_line WHERE refund_id > ?", (refund,)
            ).fetchone()[0]

        def last(table: str, before: int) -> int:
            return int(self.db.execute(f"SELECT max(coalesce(max(id), 0), ?) FROM {table}", (before,)).fetchone()[0])

        return DayTotals(
            since,
            opening,
            tuple(sales.items()),
            tuple((method, int(amount)) for method, amount in [*refunds, *others]),
            int(top_ups),
            int(drops),
            int(events),
            last("sale", sale),
            last("refund", refund),
            last("cash_drawer_event", event),
            int(paid_out),
            last("payout", payout),
            tuple((way, int(amount)) for way, amount in invoices),
            last("invoice_payment", invoice),
            last("payment_reversal", 0),
            tuple((method, int(amount)) for method, amount in corrections),
            int(drawer_corrections),
            last("payment_correction", correction),
            last("stored_value_entry", sv_entry),
            self.stored_value.period_summary("e.id > ?", (sv_entry,)),
            int(sale_tax) - int(refund_tax),
        )

    def drawer_count(self) -> DrawerCount | None:
        """The drawer count saved for the open day, if any."""
        row = self.db.execute("SELECT value FROM setting WHERE name = ?", (DRAWER_COUNT_SETTING,)).fetchone()
        if not row:
            return None
        data = json.loads(row[0])
        raw_denoms = data.get("denominations")
        denominations = (
            {int(k): int(v) for k, v in raw_denoms.items() if int(v) > 0} if isinstance(raw_denoms, dict) else None
        )
        return DrawerCount(
            int(data["counted"]),
            LedgerPosition(
                str(data["since"]),
                int(data["last_sale"]),
                int(data["last_refund"]),
                int(data["last_event"]),
                int(data["last_payout"]),
                int(data["last_invoice_payment"]),
                int(data.get("last_payment_reversal", 0)),
                int(data.get("last_payment_correction", 0)),
                int(data.get("last_stored_value_entry", 0)),
            ),
            denominations,
        )

    def put_drawer_count(self, count: DrawerCount) -> None:
        """Persist a drawer count and the ledger position it was taken at."""
        if type(count.counted) is not int or count.counted < 0:
            raise ValueError("counted cash cannot be negative")
        body: dict[str, object] = {
            "counted": count.counted,
            "since": count.position.since,
            "last_sale": count.position.last_sale,
            "last_refund": count.position.last_refund,
            "last_event": count.position.last_event,
            "last_payout": count.position.last_payout,
            "last_invoice_payment": count.position.last_invoice_payment,
            "last_payment_reversal": count.position.last_payment_reversal,
            "last_payment_correction": count.position.last_payment_correction,
            "last_stored_value_entry": count.position.last_stored_value_entry,
        }
        if count.denominations is not None:
            normalized = _normalize_denominations(count.denominations)
            if sum(denom * qty for denom, qty in normalized.items()) != count.counted:
                raise ValueError("denomination total does not match counted cash")
            body["denominations"] = {str(denom): qty for denom, qty in normalized.items()}
        payload = json.dumps(body)
        with transaction(self.db):
            self.db.execute(
                "INSERT INTO setting VALUES (?, ?) ON CONFLICT(name) DO UPDATE SET value = excluded.value",
                (DRAWER_COUNT_SETTING, payload),
            )

    def clear_drawer_count(self) -> None:
        """Remove any saved open-day drawer count."""
        with transaction(self.db):
            self.db.execute("DELETE FROM setting WHERE name = ?", (DRAWER_COUNT_SETTING,))

    def close_day(
        self,
        closed_by: str,
        confirmed: DayTotals,
        expected: int,
        counted: int,
        denominations: dict[int, int] | None = None,
    ) -> DayClose:
        """Record the close of the day that was on screen, with what was counted in the drawer.

        If anything has been saved since those totals were read, nothing is closed. Nor
        is it while a checkout holds money that no sale has yet: that cash would be in
        the count of one day and in the sales of the next.
        """
        if type(counted) is not int or counted < 0:
            raise ValueError("counted cash cannot be negative")
        if not closed_by:
            raise ValueError("a close needs the admin who made it")
        normalized: dict[int, int] | None = None
        if denominations is not None:
            normalized = _normalize_denominations(denominations)
            if sum(denom * qty for denom, qty in normalized.items()) != counted:
                raise ValueError("denomination total does not match counted cash")
        denoms_json = serialize_denominations(normalized)
        with transaction(self.db):
            if self.db.execute("SELECT 1 FROM pending_checkout").fetchone():
                raise ValueError("a checkout that has taken money is not finished; settle it first")
            if self.day_totals() != confirmed:
                raise ValueError("something was saved since the count; count again")
            at = self.clock()
            close_currency = (self.setting("shop.currency") or "").strip().upper() or DEFAULT_CURRENCY
            close_id = self.db.execute(
                "INSERT INTO day_close (at, closed_by, opening_float, cash_sales, cash_refunds, top_ups, drops,"
                " expected, counted, last_sale, last_refund, last_event, payouts, last_payout, invoice_cash,"
                " last_invoice_payment, cash_corrections, last_payment_correction, denominations,"
                " last_stored_value_entry)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (at, closed_by, confirmed.opening_float, confirmed.cash_sales, confirmed.cash_refunds,
                 confirmed.top_ups, confirmed.drops, expected, counted, confirmed.last_sale, confirmed.last_refund,
                 confirmed.last_event, confirmed.payouts, confirmed.last_payout, confirmed.invoice_cash,
                 confirmed.last_invoice_payment, confirmed.drawer_corrections, confirmed.last_payment_correction,
                 denoms_json, confirmed.last_stored_value_entry),
            ).lastrowid  # fmt: skip
            if self._has_day_close_currency:
                self.db.execute(
                    "INSERT INTO day_close_currency (close_id, currency) VALUES (?, ?)",
                    (close_id, close_currency),
                )
            self.db.execute("DELETE FROM setting WHERE name = ?", (DRAWER_COUNT_SETTING,))
        maintain_database(self.db)
        return DayClose(at, closed_by, expected, counted, normalized, close_currency)
