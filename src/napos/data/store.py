"""Save and load the catalogue, sales, refunds and stock."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from uuid import uuid4

from ..domain.access import Person
from ..domain.devices import DeviceSettings
from ..domain.discount import CODE, DEFAULT_STAFF_LIMIT, PERCENT_POINTS, Discount, code_in
from ..domain.invoices import DEFAULT_TERM, TERM_DAYS, WAYS
from ..domain.methods import OtherMethod
from ..domain.money import CASH_STEPS, line_total, money, round_cash
from ..domain.receipt import ReceiptLine
from ..domain.refunds import (
    CARDS,
    GIFT_CARD,
    INVOICE,
    Choice,
    Method,
    MethodReturn,
    Plan,
    Refunded,
    SoldLine,
    Tender,
    plan_refund,
)
from ..domain.refunds import CASH as CASH_KEY
from ..domain.sale import (
    Line,
    ParkedCart,
    Payment,
    PendingCheckout,
    Product,
    Sale,
    StockMovement,
    part_of_a_piece,
)
from ..domain.scale import WeighSettings
from ..domain.shop import ShopProfile
from ..domain.stored_value import KIND_GIFT_CARD, StoredValueSummary, mask_code, validate_code
from ..domain.tax import TaxRate, TaxSettings
from .database import Connection, transaction
from .stored_value import StoredValueStore

# The columns that hold a line of an unfinished basket, in parked_line and in pending_line.
LINE_COLUMNS = (
    "product_key, name, price, category, weighed, unit, eligible, tax, custom, quantity,"
    " typed_weight, tax_points, tax_included, tax_exempt, tax_exempt_reason, tax_exempt_ref, tax_exempt_by,"
    " discount_kind, discount_value, discount_label,"
    " tare_weight, tare_source, barcode, code, group_name, size_label, supplier, cost, note, gift_card_code, gift_card_action,"
    " pack_name, pack_size, pack_price, decimals"
)
# The cash a payment in another method gave back as change. It came out of the drawer.
CHANGE = "CASE WHEN p.gives_change THEN p.received - p.applied ELSE 0 END"
# The row that says an invoice is paid: one that no later row has undone.
STANDING = "i.reverses IS NULL AND NOT EXISTS (SELECT 1 FROM invoice_payment u WHERE u.reverses = i.id)"


# A sale's cash rounding as its payments stand now: what it was rung up with, and what corrections changed.
ROUNDING = (
    "sale.rounding + (SELECT coalesce(sum(new_amount - old_amount), 0) FROM payment_correction WHERE sale_id = sale.id)"
)


def _marks(eligible: Iterable[str]) -> str:
    """The methods for marked products that may pay for something, as they are saved."""
    return ",".join(sorted(eligible))


def _marked(text: str) -> frozenset[str]:
    return frozenset(filter(None, text.split(",")))


class RefundChanged(ValueError):
    """The sale changed since the clerk saw the refund; show it again."""


@dataclass(frozen=True)
class Back:
    """One amount to give back other than cash or vouchers."""

    method: str  # for an invoice that has been paid, how it was
    amount: int
    payment: int  # which payment on the sale, counting from 0
    originally: int  # what that payment covered, so the clerk can tell two cards apart
    gift_card_code: str = ""  # card code when going back to a gift card or store credit


@dataclass(frozen=True)
class Handover:
    """What the clerk hands back or keys in for one refund."""

    cash: int  # already rounded
    other: tuple[Back, ...]  # card refunds (one per card), invoice reduction, gift value
    vouchers: int
    forfeited: int


@dataclass(frozen=True)
class Quote:
    """One way to make a refund, exactly as the clerk is shown and confirms it."""

    quantities: tuple[int, ...]
    choice: Choice
    handover: Handover


def _saved_label(label: str) -> str:
    """A discount's label as a sale keeps it: without the code, which could be used again."""
    return "Discount code" if code_in(label) else label


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@dataclass(frozen=True)
class ReceiptPayment:
    """One payment line reconstructed from a saved sale."""

    method: str
    applied: int
    received: int
    gives_change: bool
    customer: str = ""
    note: str = ""
    gift_card_code: str = ""


@dataclass(frozen=True)
class SavedReceipt:
    """All persisted fields needed to rebuild a receipt for a saved sale."""

    number: int
    at: str
    clerk: str
    total: int
    rounding: int
    discount: int
    tax_total: int
    lines: tuple[ReceiptLine, ...]
    payments: tuple[ReceiptPayment, ...]
    change: int
    corrected: bool = False  # the way it was paid has been put right since
    note: str = ""
    customer_name: str = ""  # snapshot of customer attached when the sale was saved
    tax_exempt: bool = False
    tax_exempt_reason: str = ""
    tax_exempt_ref: str = ""
    tax_exempt_by: str = ""


@dataclass(frozen=True)
class SavedRefundReceipt:
    """All persisted fields needed to rebuild a refund receipt for a saved refund."""

    refund_id: int
    sale_number: int
    at: str
    clerk: str
    reason: str
    total: int
    tax_total: int
    lines: tuple[ReceiptLine, ...]
    handover: Handover
    voucher_method: str = ""
    voucher_denomination: int = 0
    voucher_amount: int = 0  # what the vouchers settled, which can be less than their face value


@dataclass(frozen=True)
class PastSale:
    lines: list[SoldLine]
    names: list[str]
    keys: list[str]
    tenders: list[Tender]
    refunds: list[Refunded]
    rounding: int
    units: list[str] = field(default_factory=list)
    gross_weights: list[int] = field(default_factory=list)
    tare_weights: list[int] = field(default_factory=list)
    tare_sources: list[str] = field(default_factory=list)
    invoice_parts: tuple[InvoiceWay, ...] = ()  # its standing invoice payments by way, in the order they go back
    invoice_paid: int = 0  # total taken across standing invoice payments (after cash rounding)
    invoice_rounding: int = 0  # what cash rounding added to the cash among them, or took off
    invoice_unpaid: int = 0  # remaining unpaid balance on the invoice before this refund
    cash_step: int = 1  # what its cash was rounded to
    note: str = ""
    notes: list[str] = field(default_factory=list)
    decimals: list[bool] = field(default_factory=list)  # sold in amounts with decimals

    def weighed(self, position: int) -> bool:
        """Whether the line was sold by weight. A line sold by piece can have a unit too, such as a bunch."""
        return self.gross_weights[position] > 0


@dataclass(frozen=True)
class InvoiceWay:
    """What the standing invoice payments made in one way came to."""

    way: str
    left: int  # of what it settled, not given back yet
    paid: int  # what was taken, after cash rounding


def _invoice_parts(parts: dict[str, list[int]], given: dict[str, int]) -> tuple[InvoiceWay, ...]:
    """The ways an invoice was paid, cards first and cash last, each with what can still go back that way."""
    order = sorted(parts, key=lambda way: (way == CASH_KEY, way not in CARDS, WAYS.index(way)))
    left = {way: parts[way][0] - given.get(way, 0) for way in order}
    # Cash given instead of a card can come to more than was paid in cash. The rest of it was the others' money.
    over = -sum(min(amount, 0) for amount in left.values())
    over += sum(amount for way, amount in given.items() if way not in parts)
    for way in order:
        taken = max(0, min(left[way], over))
        left[way], over = max(left[way], 0) - taken, over - taken
    return tuple(InvoiceWay(way, left[way], parts[way][1]) for way in order)


@dataclass(frozen=True)
class _RefundContext:
    """A saved sale with what its earlier refunds did, read in one go."""

    past: PastSale
    line_tax: tuple[int, ...]
    tax_returned: tuple[int, ...]
    line_cost: tuple[int | None, ...]  # unit cost as sold; None if unknown
    restocked: tuple[int, ...]  # how much of each line has been put back into stock
    cash_before: int  # given back as cash, before rounding
    cards_before: int  # given back on a card, or the way a paid invoice was
    paid_before: int  # cash handed over, after rounding
    payment_codes: dict[int, str] = field(default_factory=dict)  # payment position -> gift card code
    line_codes: dict[int, str] = field(default_factory=dict)  # line position -> the card it loaded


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


@dataclass(frozen=True)
class CatalogDecision:
    proposal_id: str
    epoch: str
    kind: str
    product_key: str


def _audit_product(
    name: str,
    price: int,
    category: str,
    weighed: int,
    unit: str,
    hidden: int,
    has_picture: int,
    cost: int | None,
    pack_name: str,
    pack_size: int,
    pack_price: int,
    decimals: int,
) -> str:
    return json.dumps(
        {
            "name": name,
            "price_cents": price,
            "category": category,
            "weighed": bool(weighed),
            "unit": unit,
            "hidden": bool(hidden),
            "has_picture": bool(has_picture),
            "cost_cents": cost,
            "pack_name": pack_name,
            "pack_size": pack_size,
            "pack_price_cents": pack_price,
            "decimals": bool(decimals),
        }
    )


class Store:
    def __init__(self, connection: Connection, clock: Callable[[], str] = _now) -> None:
        self.db = connection
        self.clock = clock
        self.stored_value = StoredValueStore(connection, clock)

    # ----- catalogue and stock -----

    def put_product(self, product: Product, *, actor: str = "", proposal: CatalogDecision | None = None) -> None:
        """Add or change a product, with any audit entry in the same transaction."""
        with transaction(self.db):
            before = None
            if actor:
                before = self.db.execute(
                    "SELECT name, price, category, weighed, unit, hidden, length(picture) > 0, cost, pack_name, pack_size,"
                    " pack_price, decimals FROM product WHERE key = ?",
                    (product.key,),
                ).fetchone()
            self._put_product(product)
            if actor:
                after = _audit_product(
                    product.name,
                    product.price,
                    product.category,
                    product.weighed,
                    product.unit,
                    product.hidden,
                    bool(product.picture),
                    product.cost,
                    product.pack_name,
                    product.pack_size,
                    product.pack_price,
                    product.decimals,
                )
                was = _audit_product(*before) if before else None
                # A save that changes nothing is not an event. A decided proposal always is: its row is what
                # says it was decided.
                if proposal or was != after:
                    self._catalog_audit(actor, product.key, proposal, "approved", was, after)

    def reject_product_proposal(self, actor: str, proposal: CatalogDecision) -> None:
        with transaction(self.db):
            self._catalog_audit(actor, proposal.product_key, proposal, "rejected")

    def _catalog_audit(
        self,
        actor: str,
        key: str,
        proposal: CatalogDecision | None,
        decision: str,
        before: str | None = None,
        after: str | None = None,
    ) -> None:
        self.db.execute(
            "INSERT INTO catalog_audit (at, actor, product_key, kind, decision, proposal_id, epoch, before, after)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                self.clock(),
                actor,
                key,
                proposal.kind if proposal else "manual price",
                decision,
                proposal.proposal_id if proposal else None,
                proposal.epoch if proposal else None,
                before,
                after,
            ),
        )

    def proposal_decided(self, proposal_id: str) -> bool:
        return (
            self.db.execute("SELECT 1 FROM catalog_audit WHERE proposal_id = ?", (proposal_id,)).fetchone() is not None
        )

    def proposal_results(self, epoch: str, limit: int) -> list[dict[str, str]]:
        rows = self.db.execute(
            "SELECT proposal_id, product_key, kind, decision FROM catalog_audit"
            " WHERE epoch = ? ORDER BY id DESC LIMIT ?",
            (epoch, limit),
        )
        return [{"id": id_, "product_key": key, "kind": kind, "status": status} for id_, key, kind, status in rows]

    def import_products(
        self, products: Iterable[Product], counts: Mapping[str, int] | None = None, *, add_only: bool = False
    ) -> tuple[int, int]:
        """Add or change these products, all or none, and say how many were added and changed.

        `counts` is what the file gave as the stock of products already counted.
        Each one is recorded as a correction, and no other product's stock moves.
        """
        batch = list(products)
        with transaction(self.db):
            known = {key for (key,) in self.db.execute("SELECT key FROM product")}
            updated = [product.key for product in batch if product.key in known]
            if updated and add_only:
                raise ValueError(f"product key {updated[0]!r} already exists")
            for key in updated:  # cleared first, so two products can swap barcodes
                self.db.execute("UPDATE product SET barcode = '', code = '' WHERE key = ?", (key,))
            for product in batch:
                self._put_product(product)
            for key, counted in (counts or {}).items():
                self._correct(key, counted, "CSV import")
        return len(batch) - len(updated), len(updated)

    def code_tries(self) -> tuple[int, float, float]:
        """Wrong discount codes so far, when the next may be tried, and when the last was."""
        row = self.db.execute("SELECT value FROM setting WHERE name = 'codes.tries'").fetchone()
        if not row:
            return 0, 0.0, 0.0
        count, until, last = json.loads(row[0])
        return count, until, last

    def put_code_tries(self, count: int, until: float, last: float) -> None:
        with transaction(self.db):
            self.db.execute(
                "INSERT INTO setting VALUES ('codes.tries', ?) ON CONFLICT(name) DO UPDATE SET value = excluded.value",
                (json.dumps([count, until, last]),),
            )

    def discount_codes(self) -> dict[str, Discount]:
        rows = self.db.execute("SELECT code, points, amount FROM discount_code ORDER BY rowid")
        return {code: Discount(CODE + code, points, amount) for code, points, amount in rows}

    def put_discount_code(self, code: str, discount: Discount) -> None:
        with transaction(self.db):
            self.db.execute(
                "INSERT INTO discount_code VALUES (?, ?, ?) ON CONFLICT(code) DO UPDATE SET"
                " points = excluded.points, amount = excluded.amount",
                (code, discount.points, discount.amount),
            )

    def remove_discount_code(self, code: str) -> None:
        with transaction(self.db):
            self.db.execute("DELETE FROM discount_code WHERE code = ?", (code,))

    def people(self) -> list[Person]:
        rows = self.db.execute(
            "SELECT name, admin, passcode, failures, locked_until, active FROM person ORDER BY rowid"
        )
        return [
            Person(name, bool(admin), passcode, failures, until, bool(active))
            for name, admin, passcode, failures, until, active in rows
        ]

    def put_people(self, people: Iterable[Person]) -> None:
        with transaction(self.db):
            for person in people:
                self._put_person(person)

    def _put_person(self, person: Person) -> None:
        self.db.execute(
            "INSERT INTO person (name, admin, passcode, failures, locked_until, active)"
            " VALUES (?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(name) DO UPDATE SET admin = excluded.admin,"
            " passcode = excluded.passcode, failures = excluded.failures,"
            " locked_until = excluded.locked_until, active = excluded.active",
            (person.name, person.admin, person.passcode, person.failures, person.locked_until, person.active),
        )

    def rename_person(self, old_name: str, new_name: str) -> None:
        with transaction(self.db):
            changed = self.db.execute("UPDATE person SET name = ? WHERE name = ?", (new_name, old_name)).rowcount
            if changed != 1:
                raise ValueError(f"there is no person called {old_name!r}")
            # Baskets still to be sold are theirs under the new name. Saved sales keep the name they had.
            for table in ("parked_cart", "pending_checkout"):
                self.db.execute(f"UPDATE {table} SET clerk = ? WHERE clerk = ?", (new_name, old_name))
            # Their own payout limits move with them.
            own = json.loads(self.setting("payouts.clerk_own") or "{}")
            if old_name in own:
                own[new_name] = own.pop(old_name)
                self.db.execute("INSERT OR REPLACE INTO setting VALUES (?, ?)", ("payouts.clerk_own", json.dumps(own)))

    def initialised(self) -> bool:
        return self.db.execute("SELECT 1 FROM setting WHERE name = 'setup.done'").fetchone() is not None

    def recovery_confirmed(self) -> bool:
        """Whether the owner has said that the recovery key is written down, and an admin has a passcode.

        A till upgraded from before there were passcodes may have the first without the second.
        """
        found = self.db.execute(
            "SELECT 1 FROM setting WHERE name = 'setup.recovery_confirmed'"
            " AND EXISTS (SELECT 1 FROM person WHERE admin AND active AND passcode <> '')"
        ).fetchone()
        return found is not None

    def finish_setup(self, admin: Person, shop: ShopProfile | None = None) -> None:
        """Save the admin's first passcode, optional shop profile, and that the recovery key is written down."""
        if shop is not None:
            shop.check()
        with transaction(self.db):
            self._put_person(admin)
            if shop is not None:
                self._put_shop_profile(shop)
            self.db.execute("INSERT INTO setting VALUES ('setup.recovery_confirmed', '1') ON CONFLICT(name) DO NOTHING")

    def initialise(self, products: Iterable[Product], tax: TaxSettings) -> None:
        """Fill a new database with its first products and settings, all or nothing."""
        with transaction(self.db):
            self._put_tax_settings(tax)
            for product in products:
                self._put_product(product)
            self.db.execute("INSERT INTO setting VALUES ('setup.done', '1')")

    def _put_product(self, product: Product) -> None:
        was_counted = self._counted(product.key)
        known = "SELECT 1 FROM tax_rate WHERE key = ?"
        if product.tax not in ("", "none") and not self.db.execute(known, (product.tax,)).fetchone():
            raise ValueError(f"there is no tax rate called {product.tax!r}")
        self.db.execute(
            "INSERT INTO product (key, name, price, category, weighed, unit, counted, eligible, tax, hidden, tare,"
            " barcode, code, picture, favourite, favourite_order, group_name, size_label, supplier,"
            " low_stock_threshold, cost, pack_name, pack_size, pack_price, decimals)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(key) DO UPDATE SET"
            " name = excluded.name,"
            " price = excluded.price, category = excluded.category, weighed = excluded.weighed,"
            " unit = excluded.unit, counted = excluded.counted, eligible = excluded.eligible,"
            " tax = excluded.tax, hidden = excluded.hidden, tare = excluded.tare,"
            " barcode = excluded.barcode, code = excluded.code, picture = excluded.picture,"
            " favourite = excluded.favourite, favourite_order = excluded.favourite_order,"
            " group_name = excluded.group_name, size_label = excluded.size_label, supplier = excluded.supplier,"
            " low_stock_threshold = excluded.low_stock_threshold, cost = excluded.cost,"
            " pack_name = excluded.pack_name, pack_size = excluded.pack_size, pack_price = excluded.pack_price,"
            " decimals = excluded.decimals",
            (
                product.key,
                product.name,
                product.price,
                product.category,
                product.weighed,
                product.unit,
                product.stock is not None,
                _marks(product.eligible),
                product.tax,
                product.hidden,
                product.tare,
                product.barcode,
                product.code,
                product.picture,
                product.favourite,
                product.favourite_order,
                product.group_name,
                product.size_label,
                product.supplier,
                product.low_stock_threshold,
                product.cost,
                product.pack_name,
                product.pack_size,
                product.pack_price,
                product.decimals,
            ),
        )
        # Counting starts, or starts again, from the count given now: sales made
        # while it was off left no movement.
        if product.stock is not None and not was_counted:
            opening = product.stock - self.stock(product.key)
            if opening:
                self._movement(product.key, "corrected", opening, None, "opening count")

    def products(self, keys: Iterable[str] | None = None) -> list[Product]:
        params: tuple[str, ...] = ()
        where = ""
        if keys is not None:
            wanted = tuple(dict.fromkeys(keys))
            if not wanted:
                return []
            where = f" WHERE p.key IN ({', '.join('?' for _ in wanted)})"
            params = wanted
        rows = self.db.execute(
            "SELECT p.key, p.name, p.price, p.category, p.weighed, p.unit, p.counted, p.eligible, p.tax, p.hidden,"
            " p.tare, p.barcode, p.code, p.picture, p.favourite, p.favourite_order, p.group_name, p.size_label,"
            " p.supplier, p.low_stock_threshold, p.cost, p.pack_name, p.pack_size, p.pack_price, p.decimals,"
            " CASE WHEN p.counted"
            " THEN (SELECT coalesce(sum(quantity), 0) FROM stock_movement m WHERE m.product_key = p.key)"
            " ELSE NULL END"
            f" FROM product p{where} ORDER BY p.rowid",
            params,
        ).fetchall()
        return [
            Product(
                key,
                name,
                price,
                category,
                bool(weighed),
                unit,
                count if counted else None,
                _marked(eligible),
                tax,
                bool(hidden),
                int(tare),
                barcode,
                code,
                picture,
                bool(favourite),
                int(favourite_order),
                group_name,
                size_label,
                supplier,
                None if low_stock_threshold is None else int(low_stock_threshold),
                cost,
                pack_name,
                int(pack_size),
                int(pack_price),
                bool(decimals),
            )
            for (
                key,
                name,
                price,
                category,
                weighed,
                unit,
                counted,
                eligible,
                tax,
                hidden,
                tare,
                barcode,
                code,
                picture,
                favourite,
                favourite_order,
                group_name,
                size_label,
                supplier,
                low_stock_threshold,
                cost,
                pack_name,
                pack_size,
                pack_price,
                decimals,
                count,
            ) in rows
        ]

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

    def _put_shop_profile(self, profile: ShopProfile) -> None:
        clean = profile.normalized()
        clean.check()
        for name, value in (
            ("shop.name", clean.name),
            ("shop.receipt_header", clean.receipt_header),
            ("shop.receipt_footer", clean.receipt_footer),
            ("cash.step", str(clean.cash_step)),
        ):
            self.db.execute("INSERT OR REPLACE INTO setting VALUES (?, ?)", (name, value))

    def put_shop_profile(self, profile: ShopProfile) -> None:
        profile.check()
        with transaction(self.db):
            self._put_shop_profile(profile)

    def shop_profile(self) -> ShopProfile:
        values = dict(self.db.execute("SELECT name, value FROM setting WHERE name LIKE 'shop.%'").fetchall())
        return ShopProfile(
            name=values.get("shop.name", ""),
            receipt_header=values.get("shop.receipt_header", ""),
            receipt_footer=values.get("shop.receipt_footer", ""),
            cash_step=self.cash_step(),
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
            self._put_tax_settings(settings)

    def _put_tax_settings(self, settings: TaxSettings) -> None:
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

    def staff_discount_limit(self) -> int:
        row = self.db.execute("SELECT value FROM setting WHERE name = 'staff_discount.limit'").fetchone()
        return int(row[0]) if row is not None else DEFAULT_STAFF_LIMIT

    def _check_staff_discounts(self, sale: Sale) -> None:
        if not sale.staff_discounts_fit(self.staff_discount_limit()):
            raise ValueError("Staff discounts exceed the current limit.")

    def put_staff_discount_limit(self, limit: int) -> None:
        if not 0 <= limit <= PERCENT_POINTS:
            raise ValueError("the staff discount limit must be from 0 to 100 percent")
        with transaction(self.db):
            if self.db.execute("SELECT 1 FROM pending_checkout LIMIT 1").fetchone():
                raise ValueError("Finish or reverse the unfinished checkout first.")
            self.db.execute(
                "INSERT INTO setting VALUES ('staff_discount.limit', ?)"
                " ON CONFLICT(name) DO UPDATE SET value = excluded.value",
                (str(limit),),
            )

    def custom_amount_passcode(self) -> bool:
        """Whether custom amounts need the admin passcode. They do until the owner switches it off."""
        row = self.db.execute("SELECT value FROM setting WHERE name = 'custom_amount.passcode'").fetchone()
        return row is None or row[0] != "0"

    def put_custom_amount_passcode(self, required: bool) -> None:
        with transaction(self.db):
            self.db.execute(
                "INSERT INTO setting VALUES ('custom_amount.passcode', ?)"
                " ON CONFLICT(name) DO UPDATE SET value = excluded.value",
                ("1" if required else "0",),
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
        if isinstance(step, bool) or step not in CASH_STEPS:
            raise ValueError(f"cash step must be one of {CASH_STEPS}")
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

    def stock(self, key: str) -> int:
        row = self.db.execute("SELECT coalesce(sum(quantity), 0) FROM stock_movement WHERE product_key = ?", (key,))
        return int(row.fetchone()[0])

    def stock_history(self, key: str, *, limit: int = 50, offset: int = 0) -> tuple[list[StockMovement], int]:
        """Paged stock movements for a product, newest first, with running balances matching `stock(key)`."""
        if limit < 0 or offset < 0:
            raise ValueError("limit and offset must not be negative")
        count_row = self.db.execute(
            "SELECT count(*), coalesce(sum(quantity), 0) FROM stock_movement WHERE product_key = ?",
            (key,),
        ).fetchone()
        total = int(count_row[0])
        if not total or limit == 0 or offset >= total:
            return [], total
        rows = self.db.execute(
            "SELECT id, product_key, at, kind, quantity, sale_id, note"
            " FROM stock_movement WHERE product_key = ?"
            " ORDER BY id DESC LIMIT ? OFFSET ?",
            (key, limit, offset),
        ).fetchall()
        if not rows:
            return [], total
        balance = int(count_row[1])
        if offset > 0:
            first_id = int(rows[0][0])
            newer_sum = int(
                self.db.execute(
                    "SELECT coalesce(sum(quantity), 0) FROM stock_movement WHERE product_key = ? AND id > ?",
                    (key, first_id),
                ).fetchone()[0]
            )
            balance -= newer_sum
        movements: list[StockMovement] = []
        for movement_id, product_key, at, kind, quantity, sale_id, note in rows:
            qty = int(quantity)
            movements.append(
                StockMovement(
                    int(movement_id),
                    product_key,
                    at,
                    kind,
                    qty,
                    balance,
                    None if sale_id is None else int(sale_id),
                    note,
                )
            )
            balance -= qty
        return movements, total

    def move_stock(self, key: str, kind: str, quantity: int, note: str = "") -> None:
        """Record stock received or thrown out, or a correction."""
        if kind not in ("received", "corrected", "thrown out"):
            raise ValueError(kind)
        if (kind == "received" and quantity <= 0) or (kind == "thrown out" and quantity >= 0):
            raise ValueError("the sign does not match the kind of movement")
        self._movement(key, kind, quantity, None, note)

    def correct_stock(self, key: str, counted: int, note: str) -> None:
        """Bring a counted product's stock to what was counted on the shelf."""
        cleaned = " ".join(note.split())
        if not cleaned:
            raise ValueError("a stock correction needs a reason")
        with transaction(self.db):
            self._correct(key, counted, cleaned)

    def _correct(self, key: str, counted: int, note: str) -> None:
        difference = counted - self.stock(key)
        if difference and self._counted(key):
            self._movement(key, "corrected", difference, None, note)

    def receive(self, key: str, quantity: int, note: str) -> int:
        """Add what was delivered of a counted product, inside the caller's transaction. Returns the movement."""
        if quantity <= 0:
            raise ValueError("received quantity must be above zero")
        if not self._counted(key):
            raise ValueError("the stock of that product is not counted")
        return self._movement(key, "received", quantity, None, note)

    def _movement(self, key: str, kind: str, quantity: int, sale_id: int | None, note: str = "") -> int:
        added = self.db.execute(
            "INSERT INTO stock_movement (product_key, at, kind, quantity, sale_id, note) VALUES (?, ?, ?, ?, ?, ?)",
            (key, self.clock(), kind, quantity, sale_id, note),
        )
        return int(added.lastrowid)

    def _counted(self, key: str) -> bool:
        row = self.db.execute("SELECT counted FROM product WHERE key = ?", (key,)).fetchone()
        return bool(row and row[0])

    def _moves(self, key: str, weighed: bool, unit: str) -> bool:
        """Whether goods sold that way move this product's count.

        They do not once it is sold another way: half a kilogram is not half a piece.
        """
        row = self.db.execute("SELECT counted, weighed, unit FROM product WHERE key = ?", (key,)).fetchone()
        return bool(row and row[0] and bool(row[1]) == weighed and (not weighed or row[2] == unit))

    # ----- sales -----

    def save_sale(self, checkout: str, clerk: str, sale: Sale, parked_id: int | None = None) -> int:
        """Save a completed sale once and return its receipt number.

        The parked cart it was resumed from, if any, and what was kept of it as
        an unfinished checkout go in the same step.

        Saving the same checkout again returns the first receipt number and
        writes nothing.
        """
        if not sale.complete:
            raise ValueError("the sale is not paid")
        with transaction(self.db):
            if parked_id is not None:
                self.db.execute("DELETE FROM parked_cart WHERE id = ?", (parked_id,))
            self._drop_pending(checkout)
            found = self.db.execute("SELECT id FROM sale WHERE checkout = ?", (checkout,)).fetchone()
            if found:
                return int(found[0])
            self._check_staff_discounts(sale)
            discount_label = _saved_label(sale.discount.label) if sale.discount and sale.discount_total else ""
            customer_id = sale.customer_id
            customer_name = " ".join(sale.customer_name.split())
            inv_payment = sale.invoice
            if inv_payment is not None:
                inv_name = " ".join(inv_payment.customer.split())
                inv_cid = inv_payment.customer_id
                if inv_cid is None and inv_name:
                    existing = self.db.execute(
                        "SELECT id FROM customer WHERE name = ? COLLATE NOCASE", (inv_name,)
                    ).fetchone()
                    if existing:
                        inv_cid = int(existing[0])
                    else:
                        inv_cid = int(
                            self.db.execute(
                                "INSERT INTO customer (name, phone, email, note, active, created_at)"
                                " VALUES (?, '', '', '', 1, ?)",
                                (inv_name, self.clock()),
                            ).lastrowid
                        )
                if customer_id is None:
                    customer_id = inv_cid
                if not customer_name:
                    customer_name = inv_name
            else:
                inv_cid = None
            number = self.db.execute(
                "INSERT INTO sale (checkout, at, clerk, total, rounding, discount, discount_label, cash_step, note,"
                " customer_id, customer_name, tax_exempt, tax_exempt_reason, tax_exempt_ref, tax_exempt_by)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (checkout, self.clock(), clerk, sale.total, sale.rounding, sale.discount_total, discount_label,
                 sale.cash_step, sale.note, customer_id, customer_name,
                 sale.tax_exempt, sale.tax_exempt_reason, sale.tax_exempt_ref, sale.tax_exempt_by),
            ).lastrowid  # fmt: skip
            for position, line in enumerate(sale.priced()):
                p = line.product
                self.db.execute(
                    "INSERT INTO sale_line (sale_id, position, product_key, name, price, unit, quantity, net,"
                    " typed_weight, eligible, tax_points, tax, tax_included, tax_exempt,"
                    " tax_exempt_reason, tax_exempt_ref, tax_exempt_by, discount,"
                    " discount_kind, discount_value, discount_cents, discount_label,"
                    " gross_weight, tare_weight, tare_source, category, supplier, cost, note, gift_card_code, gift_card_action,"
                    " pack_name, pack_size, pack_price, decimals)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,"
                    " ?, ?, ?, ?)",
                    (number, position, p.key, p.display_name, p.price, p.unit, line.quantity, line.gross,
                     line.typed_weight, _marks(p.eligible), line.tax_points, line.tax, line.tax_included,
                     line.tax_exempt, line.tax_exempt_reason, line.tax_exempt_ref, line.tax_exempt_by,
                     line.off, line.discount_kind, line.discount_value, line.discount_cents,
                     _saved_label(line.discount_label), line.gross_weight, line.tare_weight, line.tare_source,
                     "" if line.custom else p.category, "" if line.custom else p.supplier,
                     None if line.custom else p.cost, line.note,
                     line.gift_card_code, line.gift_card_action,
                     p.pack_name, p.pack_size, p.pack_price, p.decimals),
                )  # fmt: skip
                if line.is_gift_card:
                    gc_req = f"sale:{number}:line:{position}"
                    if line.gift_card_action == "reload":
                        self.stored_value.reload_in_tx(
                            request=gc_req,
                            code=line.gift_card_code,
                            amount=line.gross,
                            clerk=clerk,
                            sale_id=int(number),
                            note=p.display_name,
                        )
                    else:
                        self.stored_value.issue_in_tx(
                            request=gc_req,
                            code=line.gift_card_code,
                            amount=line.gross,
                            clerk=clerk,
                            kind=KIND_GIFT_CARD,
                            sale_id=int(number),
                            note=p.display_name,
                        )
                elif self._moves(p.key, p.weighed, p.unit):
                    self._movement(p.key, "sold", -line.quantity, number)
            for position, payment in enumerate(sale.payments):
                method = payment.rules
                if method is None:  # every payment taken by Sale carries its rules
                    raise ValueError("a payment has no method rules")
                count = payment.received // method.denomination if method.denomination else 0
                self.db.execute(
                    "INSERT INTO payment (sale_id, position, method, applied, received, vouchers, denomination,"
                    " restricted, same_form, gives_change, gift_card_code) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (number, position, method.key, payment.applied, payment.received, count,
                     method.denomination, method.restricted, method.same_form, method.change,
                     payment.gift_card_code),
                )  # fmt: skip
                if payment.method == INVOICE:
                    self.db.execute(
                        "INSERT INTO invoice (sale_id, customer, note, amount, due_at, customer_id)"
                        " VALUES (?, ?, ?, ?, ?, ?)",
                        (number, payment.customer, payment.note, payment.applied, payment.due_at, inv_cid),
                    )
            self._hold_gift_cards(checkout, clerk, sale, int(number))
        return int(number)

    def _checkout_of(self, number: int) -> str:
        return str(self.db.execute("SELECT checkout FROM sale WHERE id = ?", (number,)).fetchone()[0])

    def _hold_gift_cards(self, checkout: str, clerk: str, sale: Sale, sale_id: int | None = None) -> None:
        """Make the ledger hold what this checkout redeems, however often it is saved or was reversed."""
        wanted: dict[str, int] = {}
        for payment in sale.payments:
            if payment.method == GIFT_CARD:
                wanted[payment.gift_card_code] = wanted.get(payment.gift_card_code, 0) + payment.applied
        for code, amount in wanted.items():
            if (more := amount - self.stored_value.held(checkout, code)) > 0:
                self.stored_value.redeem_in_tx(
                    request=f"checkout:{checkout}:gc:{uuid4().hex}",
                    code=code,
                    amount=more,
                    clerk=clerk,
                    checkout=checkout,
                    sale_id=sale_id,
                )

    def gift_code_held(self, code: str, parked_id: int | None = None, checkout: str = "") -> bool:
        """Whether a basket other than this one (`parked_id`, `checkout`) is selling or reloading this card."""
        row = self.db.execute(
            "SELECT 1 FROM parked_line WHERE gift_card_code = ? AND parked_id IS NOT ?"
            " UNION ALL SELECT 1 FROM pending_line WHERE gift_card_code = ? AND checkout <> ?",
            (code, parked_id, code, checkout),
        ).fetchone()
        return row is not None

    def _check_gift_codes(self, sale: Sale, parked_id: int | None, checkout: str) -> None:
        for line in sale.lines:
            if line.is_gift_card and self.gift_code_held(line.gift_card_code, parked_id, checkout):
                raise ValueError(f"Card {line.gift_card_code} is in a held basket. Finish or discard that one first.")

    def save_reversal(self, request: str, checkout: str, clerk: str, authorised_by: str, sale: Sale) -> None:
        """Record every payment on an unfinished sale as reversed, all or none.

        Written before the payments leave the basket. The checkout is no longer kept
        for a restart from the same step on. Repeating a request writes nothing.
        """
        if not authorised_by:
            raise ValueError("a reversal needs an admin's approval")
        if not sale.reversible:
            raise ValueError("there are no payments to reverse")
        with transaction(self.db):
            if self.db.execute("SELECT 1 FROM payment_reversal WHERE request = ?", (request,)).fetchone():
                return
            if self.db.execute("SELECT 1 FROM sale WHERE checkout = ?", (checkout,)).fetchone():
                raise ValueError("this sale is already saved; refund it instead")
            self._drop_pending(checkout)
            at = self.clock()
            for position, payment in enumerate(sale.payments):
                self.db.execute(
                    "INSERT INTO payment_reversal"
                    " (request, position, checkout, at, clerk, method, amount, received, authorised_by,"
                    " gift_card_code)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (request, position, checkout, at, clerk, payment.method, payment.applied, payment.received,
                     authorised_by, payment.gift_card_code),
                )  # fmt: skip
            for code in {p.gift_card_code for p in sale.payments if p.method == GIFT_CARD}:
                if held := self.stored_value.held(checkout, code):
                    self.stored_value.reverse_in_tx(
                        request=f"reversal:{request}:{code}",
                        code=code,
                        amount=held,
                        clerk=clerk,
                        authorised_by=authorised_by,
                        checkout=checkout,
                        at=at,
                    )

    @staticmethod
    def _like(text: str) -> str:
        escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        return f"%{escaped}%"

    def _sales_where(
        self,
        bounds: tuple[int, int] | None = None,
        query: str = "",
        method_keys: Sequence[str] = (),
    ) -> tuple[str, list[object]]:
        clauses: list[str] = []
        params: list[object] = []
        if bounds is not None:
            clauses.append("CAST(strftime('%s', s.at) AS INTEGER) >= ? AND CAST(strftime('%s', s.at) AS INTEGER) < ?")
            params.extend(bounds)
        cleaned = query.strip()
        if cleaned:
            pattern = self._like(cleaned)
            or_parts = [
                "s.clerk LIKE ? ESCAPE '\\'",
                "CAST(s.id AS TEXT) LIKE ? ESCAPE '\\'",
                "s.customer_name LIKE ? ESCAPE '\\'",
                (
                    "EXISTS (SELECT 1 FROM customer c WHERE c.id = s.customer_id"
                    " AND (c.name LIKE ? ESCAPE '\\' OR c.phone LIKE ? ESCAPE '\\' OR c.email LIKE ? ESCAPE '\\'))"
                ),
                "EXISTS (SELECT 1 FROM invoice v WHERE v.sale_id = s.id AND v.customer LIKE ? ESCAPE '\\')",
                "EXISTS (SELECT 1 FROM sale_line l WHERE l.sale_id = s.id AND l.name LIKE ? ESCAPE '\\')",
                "EXISTS (SELECT 1 FROM standing_payment p WHERE p.sale_id = s.id AND p.method LIKE ? ESCAPE '\\')",
            ]
            params.extend([pattern, pattern, pattern, pattern, pattern, pattern, pattern, pattern, pattern])
            if method_keys:
                marks = ", ".join("?" for _ in method_keys)
                or_parts.append(
                    f"EXISTS (SELECT 1 FROM standing_payment p WHERE p.sale_id = s.id AND p.method IN ({marks}))"
                )
                params.extend(method_keys)
            amount_text = cleaned.replace("$", "").replace(",", "").strip()
            if amount_text and any(ch.isdigit() for ch in amount_text):
                or_parts.append("printf('%.2f', s.total / 100.0) LIKE ? ESCAPE '\\'")
                params.append(self._like(amount_text))
            clauses.append("(" + " OR ".join(or_parts) + ")")
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        return where, params

    def sale_count(
        self,
        *,
        bounds: tuple[int, int] | None = None,
        query: str = "",
        method_keys: Sequence[str] = (),
    ) -> int:
        where, params = self._sales_where(bounds, query, method_keys)
        return int(self.db.execute(f"SELECT count(*) FROM sale s{where}", params).fetchone()[0])

    def took_cash(self, number: int) -> bool:
        """Whether cash was handed over for this saved sale, or given as change."""
        found = self.db.execute(
            f"SELECT 1 FROM payment p WHERE p.sale_id = ? AND ((p.method = 'Cash' AND p.received > 0) OR {CHANGE} > 0)",
            (number,),
        ).fetchone()
        return found is not None

    def recent_sales(
        self,
        limit: int,
        offset: int = 0,
        *,
        bounds: tuple[int, int] | None = None,
        query: str = "",
        method_keys: Sequence[str] = (),
    ) -> list[tuple[int, str, str, int, int, bool]]:
        """Newest first: receipt number, time, clerk, total, refund count, and whether it was corrected."""
        where, params = self._sales_where(bounds, query, method_keys)
        rows = self.db.execute(
            "SELECT s.id, s.at, s.clerk, s.total,"
            " (SELECT count(*) FROM refund r WHERE r.sale_id = s.id),"
            " EXISTS (SELECT 1 FROM payment_correction c WHERE c.sale_id = s.id)"
            f" FROM sale s{where} ORDER BY s.id DESC LIMIT ? OFFSET ?",
            (*params, limit, offset),
        ).fetchall()
        return [
            (int(n), at, clerk, int(total), int(refunds), bool(corrected))
            for n, at, clerk, total, refunds, corrected in rows
        ]

    def sale_receipt(self, number: int) -> SavedReceipt:
        """Load all persisted fields needed to rebuild a receipt for `number`."""
        sale = self.db.execute(
            f"SELECT id, at, clerk, total, {ROUNDING}, discount, note, customer_name,"
            " tax_exempt, tax_exempt_reason, tax_exempt_ref, tax_exempt_by FROM sale WHERE id = ?",
            (number,),
        ).fetchone()
        if not sale:
            raise KeyError(number)
        line_rows = self.db.execute(
            "SELECT name, unit, quantity, net, typed_weight, tax, discount_cents,"
            " gross_weight, tare_weight, tare_source, note, tax_exempt, tax_exempt_reason, tax_exempt_ref, gift_card_code,"
            " pack_name, pack_size FROM sale_line WHERE sale_id = ? ORDER BY position",
            (number,),
        ).fetchall()
        whole_exempt = bool(sale[8])
        lines = tuple(
            ReceiptLine(
                name=name,
                unit=unit if int(gross_weight) > 0 else "",
                quantity=int(quantity),
                gross_weight=int(gross_weight),
                tare_weight=int(tare_weight),
                tare_source=tare_source,
                typed_weight=bool(typed_weight),
                total_cents=int(net),
                note=note,
                tax_exempt=bool(line_tax_exempt) and not whole_exempt,
                tax_exempt_reason=line_exempt_reason if bool(line_tax_exempt) and not whole_exempt else "",
                tax_exempt_ref=line_exempt_ref if bool(line_tax_exempt) and not whole_exempt else "",
                detail=(
                    f"Card {mask_code(gc_code)}  \u00b7  Balance {money(self.stored_value.balance_after(gc_code, sale_id=number))}"
                    if gc_code
                    else ""
                ),
                pack_name=pack_name,
                pack_size=int(pack_size),
            )
            for (
                name,
                unit,
                quantity,
                net,
                typed_weight,
                _tax,
                _disc,
                gross_weight,
                tare_weight,
                tare_source,
                note,
                line_tax_exempt,
                line_exempt_reason,
                line_exempt_ref,
                gc_code,
                pack_name,
                pack_size,
            ) in line_rows
        )
        tax_total = sum(int(row[5]) for row in line_rows)
        discount = int(sale[5]) + sum(int(row[6]) for row in line_rows)
        invoice_row = self.db.execute("SELECT customer, note FROM invoice WHERE sale_id = ?", (number,)).fetchone()
        inv_customer = invoice_row[0] if invoice_row else ""
        inv_note = invoice_row[1] if invoice_row else ""
        pay_rows = self.db.execute(
            "SELECT method, applied, received, gives_change, gift_card_code"
            " FROM standing_payment WHERE sale_id = ? ORDER BY position",
            (number,),
        ).fetchall()
        corrected = self.db.execute("SELECT 1 FROM payment_correction WHERE sale_id = ?", (number,)).fetchone()
        payments = tuple(
            ReceiptPayment(
                method=method,
                applied=int(applied),
                received=int(received),
                gives_change=bool(gives_change),
                customer=inv_customer if method == INVOICE else "",
                note=(
                    inv_note
                    if method == INVOICE
                    else (
                        f"Card {mask_code(gc_code)}  \u00b7  Remaining {money(self.stored_value.balance_after(gc_code, sale_id=number, checkout=self._checkout_of(number)))}"
                        if method == GIFT_CARD and gc_code
                        else ""
                    )
                ),
                gift_card_code=gc_code if method == GIFT_CARD else "",
            )
            for method, applied, received, gives_change, gc_code in pay_rows
        )
        change = sum(max(p.received - p.applied, 0) for p in payments if p.gives_change or p.method == CASH_KEY)
        return SavedReceipt(
            number=int(sale[0]),
            at=sale[1],
            clerk=sale[2],
            total=int(sale[3]),
            rounding=int(sale[4]),
            discount=discount,
            tax_total=tax_total,
            lines=lines,
            payments=payments,
            change=change,
            corrected=corrected is not None,
            note=sale[6],
            customer_name=str(sale[7]),
            tax_exempt=bool(sale[8]),
            tax_exempt_reason=sale[9],
            tax_exempt_ref=sale[10],
            tax_exempt_by=sale[11],
        )

    def refund_id_for_request(self, request: str) -> int | None:
        """Return the saved refund ID for `request`, or None if it has not been saved."""
        row = self.db.execute("SELECT id FROM refund WHERE request = ?", (request,)).fetchone()
        return int(row[0]) if row else None

    def sale_refund_ids(self, number: int) -> tuple[int, ...]:
        """Saved refund IDs for sale `number`, newest first."""
        rows = self.db.execute("SELECT id FROM refund WHERE sale_id = ? ORDER BY id DESC", (number,)).fetchall()
        return tuple(int(row[0]) for row in rows)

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
        """Load all persisted fields needed to rebuild a refund receipt for `refund_id`."""
        row = self.db.execute(
            "SELECT id, sale_id, at, clerk, reason, handover FROM refund WHERE id = ?",
            (refund_id,),
        ).fetchone()
        if not row:
            raise KeyError(refund_id)
        sale_number = int(row[1])
        line_rows = self.db.execute(
            "SELECT s.name, s.unit, s.gross_weight, l.quantity, l.amount, l.tax"
            " FROM refund_line l"
            " JOIN sale_line s ON s.sale_id = ? AND s.position = l.position"
            " WHERE l.refund_id = ?"
            " ORDER BY l.position",
            (sale_number, refund_id),
        ).fetchall()
        lines = tuple(
            ReceiptLine(
                name=name,
                unit=unit if int(gross_weight) > 0 else "",
                quantity=int(quantity),
                gross_weight=int(quantity) if int(gross_weight) > 0 else 0,
                tare_weight=0,
                tare_source="",
                typed_weight=False,
                total_cents=int(amount),
            )
            for name, unit, gross_weight, quantity, amount, _tax in line_rows
        )
        total = sum(int(line_row[4]) for line_row in line_rows)
        tax_total = sum(int(line_row[5]) for line_row in line_rows)
        handover = _handover_from(row[5])
        voucher_method = ""
        voucher_denomination = 0
        voucher_amount = 0
        if handover.vouchers:
            method_row = self.db.execute(
                "SELECT method FROM refund_method WHERE refund_id = ? AND vouchers > 0 LIMIT 1",
                (refund_id,),
            ).fetchone()
            if method_row:
                voucher_method = str(method_row[0])
                denom_row = self.db.execute(
                    "SELECT denomination FROM standing_payment WHERE sale_id = ? AND method = ? AND denomination > 0 LIMIT 1",
                    (sale_number, voucher_method),
                ).fetchone()
                if denom_row:
                    voucher_denomination = int(denom_row[0])
            settled = self.db.execute(
                "SELECT coalesce(sum(amount), 0) FROM refund_method WHERE refund_id = ? AND vouchers > 0",
                (refund_id,),
            ).fetchone()
            voucher_amount = int(settled[0])
        return SavedRefundReceipt(
            refund_id=int(row[0]),
            sale_number=sale_number,
            at=str(row[2]),
            clerk=str(row[3]),
            reason=str(row[4]),
            total=total,
            tax_total=tax_total,
            lines=lines,
            handover=handover,
            voucher_method=voucher_method,
            voucher_denomination=voucher_denomination,
            voucher_amount=voucher_amount,
        )

    def _load_past_sale(self, number: int) -> _RefundContext:
        sale = self.db.execute(f"SELECT {ROUNDING}, cash_step, note FROM sale WHERE id = ?", (number,)).fetchone()
        if not sale:
            raise KeyError(number)
        rows = self.db.execute(
            "SELECT position, product_key, name, net, quantity, eligible, unit, gross_weight, tare_weight,"
            " tare_source, tax, cost, note, gift_card_code, price, discount_kind, pack_size, pack_price, decimals"
            " FROM sale_line WHERE sale_id = ? ORDER BY position",
            (number,),
        ).fetchall()
        tender_rows = self.db.execute(
            "SELECT method, applied, vouchers, denomination, restricted, same_form, gives_change, position,"
            " gift_card_code FROM standing_payment WHERE sale_id = ? ORDER BY position",
            (number,),
        ).fetchall()
        tenders = [
            Tender(Method(key, denomination, bool(restricted), bool(same), bool(change)), applied, vouchers, position)
            for key, applied, vouchers, denomination, restricted, same, change, position, _gc_code in tender_rows
        ]
        invoice_parts: dict[str, list[int]] = {}  # by way: what it settled, and what was taken
        invoice_unpaid = 0
        payment_codes = {int(position): str(gc_code) for *_, position, gc_code in tender_rows if gc_code}
        if any(tender.method.key == INVOICE for tender in tenders):
            for way, settled, paid in self.db.execute(
                "SELECT i.way, sum(i.amount), sum(i.paid) FROM invoice_payment i"
                f" WHERE i.invoice_id = ? AND {STANDING} GROUP BY i.way",
                (number,),
            ):
                invoice_parts[str(way)] = [int(settled), int(paid)]
            inv_row = self.db.execute("SELECT amount FROM invoice WHERE sale_id = ?", (number,)).fetchone()
            inv_returned = self.db.execute(
                "SELECT coalesce(sum(m.amount), 0) FROM refund r JOIN refund_method m ON m.refund_id = r.id"
                " WHERE r.sale_id = ? AND m.given_by = ?",
                (number, INVOICE),
            ).fetchone()
            if inv_row:
                invoice_settled = sum(settled for settled, _ in invoice_parts.values())
                invoice_unpaid = max(int(inv_row[0]) - int(inv_returned[0]) - invoice_settled, 0)
        returned_by_pos = {
            int(position): (int(returned), int(amount), int(tax), int(restocked))
            for position, returned, amount, tax, restocked in self.db.execute(
                "SELECT l.position, coalesce(sum(l.quantity), 0), coalesce(sum(l.amount), 0), coalesce(sum(l.tax), 0),"
                " coalesce(sum(CASE WHEN l.restocked THEN l.quantity END), 0)"
                " FROM refund r JOIN refund_line l ON l.refund_id = r.id"
                " WHERE r.sale_id = ? GROUP BY l.position",
                (number,),
            ).fetchall()
        }
        lines = []
        line_tax = []
        tax_returned = []
        line_cost = []
        restocked_before = []
        for row in rows:
            position, _, _, net, quantity, eligible, _, _, _, _, tax, cost, _, _, price, kind, size, pack_price, _ = row
            returned, amount, already_tax, restocked = returned_by_pos.get(position, (0, 0, 0, 0))
            line_cost.append(cost)
            restocked_before.append(restocked)
            if kind == "override":
                size = pack_price = 0  # a price set by hand goes evenly with the quantity
            lines.append(SoldLine(net, quantity, _marked(eligible), returned, amount, price, size, pack_price))
            line_tax.append(int(tax))
            tax_returned.append(already_tax)
        by_refund: dict[int, dict[int, list[MethodReturn]]] = {}
        cash_before = cards_before = paid_before = 0
        invoice_given: dict[str, int] = {}  # invoice money given back already, by how
        for refund_id, money_paid, method, held, amount_back, vouchers, forfeited, given_by, payment in self.db.execute(
            "SELECT r.id, r.money_paid, m.method, m.held, m.amount, m.vouchers, m.forfeited, m.given_by, m.payment"
            " FROM refund r LEFT JOIN refund_method m ON m.refund_id = r.id"
            " WHERE r.sale_id = ? ORDER BY r.id, m.rowid",
            (number,),
        ).fetchall():
            if refund_id not in by_refund:
                by_refund[refund_id] = {0: [], 1: []}
                paid_before += int(money_paid)
            if method is not None:
                by_refund[refund_id][held].append(MethodReturn(method, amount_back, vouchers, forfeited, payment))
                if held == 0 and given_by == CASH_KEY:
                    cash_before += int(amount_back)
                elif held == 0 and given_by != INVOICE:
                    cards_before += int(amount_back)
                if held == 0 and method == INVOICE and given_by != INVOICE:
                    invoice_given[given_by] = invoice_given.get(given_by, 0) + int(amount_back)
        refunds = [Refunded(tuple(parts[0]), tuple(parts[1])) for parts in by_refund.values()]
        past = PastSale(
            lines,
            [r[2] for r in rows],
            [r[1] for r in rows],
            tenders,
            refunds,
            sale[0],
            units=[r[6] for r in rows],
            gross_weights=[int(r[7]) for r in rows],
            tare_weights=[int(r[8]) for r in rows],
            tare_sources=[r[9] for r in rows],
            invoice_parts=_invoice_parts(invoice_parts, invoice_given),
            invoice_paid=sum(paid for _, paid in invoice_parts.values()),
            invoice_rounding=invoice_parts.get(CASH_KEY, [0, 0])[1] - invoice_parts.get(CASH_KEY, [0, 0])[0],
            invoice_unpaid=invoice_unpaid,
            cash_step=sale[1],
            note=sale[2],
            notes=[r[12] for r in rows],
            decimals=[bool(r[18]) for r in rows],
        )
        return _RefundContext(
            past,
            tuple(line_tax),
            tuple(tax_returned),
            tuple(line_cost),
            tuple(restocked_before),
            cash_before,
            cards_before,
            paid_before,
            payment_codes,
            {position: str(r[13]) for position, r in enumerate(rows) if r[13]},
        )

    def past_sale(self, number: int) -> PastSale:
        return self._load_past_sale(number).past

    # ----- cash drawer -----

    def drawer_passcode(self) -> bool:
        """Whether drawer events need the admin passcode. They do until the owner switches it off."""
        row = self.db.execute("SELECT value FROM setting WHERE name = 'drawer.passcode'").fetchone()
        return row is None or row[0] != "0"

    def put_drawer_passcode(self, required: bool) -> None:
        with transaction(self.db):
            self.db.execute(
                "INSERT INTO setting VALUES ('drawer.passcode', ?)"
                " ON CONFLICT(name) DO UPDATE SET value = excluded.value",
                ("1" if required else "0",),
            )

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
            self.db.execute(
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
            )  # fmt: skip
            self.db.execute("DELETE FROM setting WHERE name = ?", (DRAWER_COUNT_SETTING,))
        return DayClose(at, closed_by, expected, counted, normalized)

    # ----- refunds -----

    @staticmethod
    def _tax_back(tax: int, already: int, line: SoldLine, quantity: int, amount: int) -> int:
        """Tax reversed with this return, cumulatively so a full return reverses every cent.

        On a line charged the pack rate it goes with the money given back, `amount` this time, and not with the
        pieces, which may come back for nothing.
        """
        after = line.returned + quantity
        if line.packed and after != line.quantity:
            back = line.returned_amount + amount
            return int((tax * back * 2 + line.net) // (line.net * 2) - already) if line.net else 0
        return int((tax * after * 2 + line.quantity) // (line.quantity * 2) - already)

    @staticmethod
    def _cost_back(cost: int | None, before: int, quantity: int, restocked: bool) -> int | None:
        """The cost, in cents, that comes back with this much of a sale line. None if its cost is unknown.

        Only goods put back into stock bring their cost back. It is worked out on all of the line put back so
        far (`before` and these), less what came back before, so that part returns never leave a cent behind.
        """
        if cost is None:
            return None
        if not restocked:
            return 0
        return line_total(cost, before + quantity) - line_total(cost, before)

    def plan(self, number: int, quantities: list[int]) -> Plan:
        past = self.past_sale(number)
        return plan_refund(past.lines, past.tenders, quantities, past.refunds, past.rounding)

    def _check_gift_lines(self, context: _RefundContext, quantities: Sequence[int]) -> None:
        for position, code in context.line_codes.items():
            if position < len(quantities) and quantities[position]:
                loaded, left = context.past.lines[position].net, self.stored_value.balance(code)
                if left < loaded:
                    raise ValueError(
                        f"Gift card {code} has been used: only {money(left)} of {money(loaded)} is left,"
                        " so it cannot be refunded."
                    )

    def quotes(
        self,
        number: int,
        quantities: list[int],
        cash_instead_of_card: bool = False,
        *,
        to_store_credit: bool = False,
        store_credit_code: str = "",
    ) -> list[Quote]:
        """What would be handed back, for the review screen. The usual way first."""
        context = self._load_past_sale(number)
        past = context.past
        plan = plan_refund(past.lines, past.tenders, quantities, past.refunds, past.rounding)
        code = validate_code(store_credit_code) if to_store_credit and store_credit_code.strip() else ""
        self._check_gift_lines(context, quantities)
        return [
            Quote(
                tuple(quantities),
                choice,
                self._hand(context, choice, quantities, cash_instead_of_card, to_store_credit, code),
            )
            for choice in plan.choices
        ]

    @staticmethod
    def _given_by(method: str, cash_instead_of_card: bool) -> str:
        """How money paid in this method goes back: on the card it came from, or else in cash."""
        if method == GIFT_CARD:
            return GIFT_CARD  # never paid out in cash
        if method not in CARDS:
            return CASH_KEY
        return CASH_KEY if cash_instead_of_card else method

    @staticmethod
    def _taken(context: _RefundContext) -> int:
        """The money taken for the sale. An invoice still owed, or a method given back in its own form, is not money."""
        paid = sum(t.applied for t in context.past.tenders if t.method.key != INVOICE and not t.method.held)
        return paid + context.past.invoice_paid

    @staticmethod
    def _money_allocations(
        context: _RefundContext, choice: Choice, cash_instead_of_card: bool, to_store_credit: bool = False
    ) -> list[tuple[MethodReturn, str, int]]:
        """Split each refund money_part into (part, given_by, amount).

        A return first reduces what is still owed on an invoice (`INVOICE`). Only what is beyond that
        is given back: the way each standing payment came in, and no more that way than it settled.
        """
        allocations: list[tuple[MethodReturn, str, int]] = []
        for part in choice.money_parts:
            if part.key != INVOICE:
                via = GIFT_CARD if to_store_credit else Store._given_by(part.key, cash_instead_of_card)
                allocations.append((part, via, part.amount))
                continue
            past = context.past
            if not past.invoice_parts:
                allocations.append((part, INVOICE, part.amount))
                continue
            rest = part.amount
            by_way: dict[str, int] = {}
            for via, can in ((INVOICE, past.invoice_unpaid), *((one.way, one.left) for one in past.invoice_parts)):
                take = max(0, min(can, rest))
                if take:
                    if via != INVOICE:
                        via = GIFT_CARD if to_store_credit else CASH_KEY if cash_instead_of_card else via
                    by_way[via] = by_way.get(via, 0) + take
                    rest -= take
            if rest:
                over = GIFT_CARD if to_store_credit else CASH_KEY
                by_way[over] = by_way.get(over, 0) + rest
            allocations += [(part, via, amount) for via, amount in by_way.items()]
        return allocations

    def _to_cards(
        self, context: _RefundContext, choice: Choice, cash_instead_of_card: bool, to_store_credit: bool = False
    ) -> dict[tuple[str, int, str], int]:
        """What goes back on each card payment, or each way an invoice was paid, by the method key,
        the payment's position on the sale, and the way.

        Card money given as cash before may have been rounded up. That came out of what was
        taken too, so a card gets no more than is left of it.
        """
        left = max(self._taken(context) - context.cards_before - context.paid_before, 0)
        amounts: dict[tuple[str, int, str], int] = {}
        for part, via, part_amount in self._money_allocations(context, choice, cash_instead_of_card, to_store_credit):
            if via not in (CASH_KEY, INVOICE):
                given = min(part_amount, left)
                amounts[part.key, part.payment, via] = amounts.get((part.key, part.payment, via), 0) + given
                left -= given
        return amounts

    def _hand(
        self,
        context: _RefundContext,
        choice: Choice,
        quantities: list[int],
        cash_instead_of_card: bool,
        to_store_credit: bool = False,
        store_credit_code: str = "",
    ) -> Handover:
        tenders = context.past.tenders
        cash_step = context.past.cash_step  # the sale's own rounding, whatever the till's is now

        def back(method: str, amount: int, payment: int, via: str = "") -> Back:
            if method == INVOICE and via != INVOICE:
                return Back(
                    via, amount, payment, next(one.paid for one in context.past.invoice_parts if one.way == via)
                )
            mine = [(tender.payment, tender.applied) for tender in tenders if tender.method.key == method]
            position = payment if method in (*CARDS, GIFT_CARD) else mine[0][0]
            originally = sum(applied for p, applied in mine if method not in (*CARDS, GIFT_CARD) or p == position)
            gc_code = context.payment_codes.get(position, "") if method == GIFT_CARD else ""
            return Back(method, amount, position, originally, gc_code)

        allocations = self._money_allocations(context, choice, cash_instead_of_card, to_store_credit)
        cash_now = sum(part_amount for _, via, part_amount in allocations if via == CASH_KEY)
        to_cards = self._to_cards(context, choice, cash_instead_of_card, to_store_credit)
        other: list[Back] = []
        if to_store_credit:
            other = [back(part.key, amount, part.payment, via) for part, via, amount in allocations if via == INVOICE]
            if credit_total := sum(to_cards.values()):
                other.append(Back(GIFT_CARD, credit_total, -1, 0, store_credit_code))
        else:
            other = [
                back(part.key, amount, part.payment, via)
                for part, via, part_amount in allocations
                if via != CASH_KEY
                and (amount := part_amount if via == INVOICE else to_cards.get((part.key, part.payment, via), 0))
            ]
        # The most cash this sale may give back in all: the money taken for it that has not gone back on
        # a card, rounded down to a coin.
        on_cards = context.cards_before + sum(to_cards.values())
        most = (self._taken(context) - on_cards) // cash_step * cash_step
        other += [back(part.key, part.amount, 0) for part in choice.methods if part.amount and not part.vouchers]
        # Rounded on the running total for the sale, less what has already been handed over.
        cash = 0
        if cash_now:
            cash = max(0, min(round_cash(context.cash_before + cash_now, cash_step), most) - context.paid_before)
        # Each cash payment of an invoice was rounded on its own, which the sale's one rounding says nothing
        # about. With everything back, what is left of the money taken goes back.
        everything = all(
            line.returned + q == line.quantity for line, q in zip(context.past.lines, quantities, strict=True)
        )
        if everything and any(one.way == CASH_KEY for one in context.past.invoice_parts):
            left = self._taken(context) - on_cards - context.paid_before
            if abs(left - cash) < abs(context.past.invoice_rounding) + max(CASH_STEPS):
                cash = max(left, 0)
        return Handover(cash, tuple(other), choice.vouchers, choice.forfeited)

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
        """Save the refund the clerk confirmed and return what was handed back.

        The quote is worked out again inside the write. If it is no longer the
        same, nothing is saved. Repeating a request writes nothing.
        """
        if not reason.strip():
            raise ValueError("a refund needs a reason")
        quantities = list(confirmed.quantities)
        code = validate_code(store_credit_code) if to_store_credit and store_credit_code.strip() else ""
        with transaction(self.db):
            found = self.db.execute(
                "SELECT id, sale_id, money, money_paid, handover FROM refund WHERE request = ?", (request,)
            ).fetchone()
            if found:
                stored_id, stored_sale_id, stored_money, stored_money_paid, stored_handover_text = found
                stored_handover = _handover_from(stored_handover_text)
                expected_money = confirmed.choice.money - confirmed.choice.rounding
                stored_lines = [
                    (int(pos), int(qty))
                    for pos, qty in self.db.execute(
                        "SELECT position, quantity FROM refund_line WHERE refund_id = ? ORDER BY position",
                        (stored_id,),
                    ).fetchall()
                ]
                expected_lines = [(pos, qty) for pos, qty in enumerate(quantities) if qty]
                if (
                    stored_sale_id != number
                    or stored_money != expected_money
                    or stored_money_paid != confirmed.handover.cash
                    or stored_handover != confirmed.handover
                    or stored_lines != expected_lines
                ):
                    raise ValueError("that request already recorded something else")
                return stored_handover
            if not any(quantities):
                raise ValueError("nothing is being returned")
            context = self._load_past_sale(number)
            past = context.past
            sold = [line.quantity for line in past.lines]
            if len(quantities) != len(sold) or any(not 0 <= q <= s for q, s in zip(quantities, sold, strict=True)):
                raise ValueError("those quantities are not on this sale")
            for position, (quantity, line) in enumerate(zip(quantities, past.lines, strict=True)):
                whole = not part_of_a_piece(quantity, past.weighed(position), past.decimals[position])
                if not whole and quantity != line.quantity - line.returned:
                    # What was left of a part piece could be reviewed, so it has changed since.
                    raise RefundChanged(
                        "an item sold by the piece comes back in whole numbers, unless it is all that is left;"
                        " look at the refund again"
                    )
            try:
                plan = plan_refund(past.lines, past.tenders, quantities, past.refunds, past.rounding)
            except ValueError as error:  # it could be quoted before, so something has changed since
                raise RefundChanged("this sale has changed; look at the refund again") from error
            if confirmed.choice not in plan.choices:
                raise RefundChanged("this sale has changed; look at the refund again")
            handover = self._hand(context, confirmed.choice, quantities, cash_instead_of_card, to_store_credit, code)
            if handover != confirmed.handover:
                raise RefundChanged("the amounts have changed; look at the refund again")
            for back in handover.other:
                if back.method == GIFT_CARD and back.amount > 0 and not back.gift_card_code:
                    raise ValueError("A store credit code is required.")
                if back.method == GIFT_CARD and to_store_credit and self.gift_code_held(back.gift_card_code):
                    raise ValueError(f"Card {back.gift_card_code} is in a held basket. Use another code.")
            self._check_gift_lines(context, quantities)

            refund_id = self.db.execute(
                "INSERT INTO refund (request, sale_id, at, clerk, reason, money, money_paid, handover)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                # The money and the held methods together come to the value of the goods.
                (request, number, self.clock(), clerk, reason,
                 confirmed.choice.money - confirmed.choice.rounding, handover.cash,
                 _handover_text(handover)),
            ).lastrowid  # fmt: skip
            for position, (quantity, amount) in enumerate(zip(quantities, plan.line_amounts, strict=True)):
                if not quantity:
                    continue
                tax = self._tax_back(
                    context.line_tax[position],
                    context.tax_returned[position],
                    past.lines[position],
                    quantity,
                    amount,
                )
                key = past.keys[position]
                restocked = position in restock and self._moves(key, past.weighed(position), past.units[position])
                cost_back = self._cost_back(
                    context.line_cost[position], context.restocked[position], quantity, restocked
                )
                self.db.execute(
                    "INSERT INTO refund_line (refund_id, position, quantity, amount, tax, restocked, cost_back)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (refund_id, position, quantity, amount, tax, restocked, cost_back),
                )
                if restocked:
                    self._movement(key, "returned", quantity, number)
                if card := context.line_codes.get(position):
                    self.stored_value.refund_debit_in_tx(
                        request=f"refund:{refund_id}:line:{position}",
                        code=card,
                        amount=amount,
                        clerk=clerk,
                        refund_id=int(refund_id),
                    )
            to_cards = self._to_cards(context, confirmed.choice, cash_instead_of_card, to_store_credit)
            rows = [(part, 1, part.key, part.amount) for part in confirmed.choice.methods]
            rows += [
                (part, 0, via, part_amount)
                for part, via, part_amount in self._money_allocations(
                    context, confirmed.choice, cash_instead_of_card, to_store_credit
                )
            ]
            for part, held, by, part_amount in rows:
                as_paid = held or by in (CASH_KEY, INVOICE)
                amount = part_amount if as_paid else to_cards.get((part.key, part.payment, by), 0)
                gc_code = ""
                if not held and by == GIFT_CARD:
                    gc_code = code if to_store_credit else context.payment_codes.get(part.payment, "")
                self.db.execute(
                    "INSERT INTO refund_method"
                    " (refund_id, method, held, amount, vouchers, forfeited, given_by, payment, gift_card_code)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (refund_id, part.key, held, amount, part.vouchers, part.forfeited, by, part.payment, gc_code),
                )
            for idx, back in enumerate(handover.other):
                if back.method == GIFT_CARD and back.amount > 0:
                    self.stored_value.refund_credit_in_tx(
                        request=f"refund:{refund_id}:gc:{idx}",
                        code=back.gift_card_code,
                        amount=back.amount,
                        clerk=clerk,
                        refund_id=int(refund_id),
                        note=reason,
                    )
        return handover

    # ----- the lines of an unfinished basket, parked or part paid -----

    def _put_lines(self, table: str, owner: str, owned_by: int | str, lines: Iterable[Line]) -> None:
        for position, line in enumerate(lines):
            p = line.product
            values = (
                p.key, p.name, p.price, p.category, p.weighed, p.unit,
                _marks(p.eligible), p.tax, line.custom, line.quantity, line.typed_weight, line.tax_points,
                line.tax_included, line.tax_exempt, line.tax_exempt_reason, line.tax_exempt_ref, line.tax_exempt_by,
                line.discount_kind, line.discount_value, line.discount_label,
                line.tare_weight, line.tare_source, p.barcode, p.code, p.group_name, p.size_label,
                p.supplier, None if line.custom else p.cost, line.note, line.gift_card_code, line.gift_card_action,
                p.pack_name, p.pack_size, p.pack_price, p.decimals,
            )  # fmt: skip
            self.db.execute(
                f"INSERT INTO {table} ({owner}, position, {LINE_COLUMNS})"
                f" VALUES (?, ?, {', '.join('?' for _ in values)})",
                (owned_by, position, *values),
            )

    def _lines(self, table: str, owner: str, owned_by: int | str) -> list[Line]:
        return [
            Line(
                Product(
                    key, name, price, category, bool(weighed), unit, eligible=_marked(eligible), tax=tax,
                    barcode=barcode, code=code, group_name=group, size_label=size, supplier=supplier, cost=cost,
                    pack_name=pack_name, pack_size=pack_size, pack_price=pack_price, decimals=bool(decimals),
                ),
                quantity,
                bool(typed),
                tax_points,
                bool(tax_included),
                bool(tax_exempt),
                exempt_reason,
                exempt_ref,
                exempt_by,
                custom=bool(custom),
                discount_kind=kind,
                discount_value=value,
                discount_label=by,
                tare_weight=tare,
                tare_source=source,
                note=note,
                gift_card_code=gc_code,
                gift_card_action=gc_action,
            )
            for key, name, price, category, weighed, unit, eligible, tax, custom, quantity, typed, tax_points,
            tax_included, tax_exempt, exempt_reason, exempt_ref, exempt_by, kind, value, by, tare, source, barcode,
            code, group, size, supplier, cost, note, gc_code,
            gc_action, pack_name, pack_size, pack_price, decimals in self.db.execute(
                f"SELECT {LINE_COLUMNS} FROM {table} WHERE {owner} = ? ORDER BY position",
                (owned_by,),
            ).fetchall()
        ]  # fmt: skip

    # ----- checkouts that have taken money -----

    def save_pending(self, checkout: str, clerk: str, sale: Sale, parked_id: int | None = None) -> None:
        """Keep a checkout with taken or pending payments as it is now, so a restart finds it.

        One whose only payment was declined has nothing left to keep, and goes.
        A checkout that is already saved as a sale is never kept beside it.
        """
        with transaction(self.db):
            self._check_gift_codes(sale, parked_id, checkout)
            if self.db.execute("SELECT 1 FROM sale WHERE checkout = ?", (checkout,)).fetchone():
                self._drop_pending(checkout)
                return
            if (
                not sale.payments
                and self.db.execute(
                    "SELECT 1 FROM pending_payment WHERE checkout = ? AND settled", (checkout,)
                ).fetchone()
            ):
                raise ValueError("this checkout has payments; reverse them first")
            self._drop_pending(checkout)
            if not sale.frozen:
                return
            self._check_staff_discounts(sale)
            off = sale.discount
            self.db.execute(
                "INSERT INTO pending_checkout (checkout, at, clerk, parked_id, total, rounding, cash_step,"
                " discount_label, discount_points, discount_amount, note, customer_id, customer_name,"
                " tax_exempt, tax_exempt_reason, tax_exempt_ref, tax_exempt_by)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (checkout, self.clock(), clerk, parked_id, sale.total if sale.expected is None else sale.expected,
                 sale.rounding, sale.cash_step, off.label if off else "", off.points if off else 0,
                 off.amount if off else 0, sale.note, sale.customer_id, sale.customer_name,
                 sale.tax_exempt, sale.tax_exempt_reason, sale.tax_exempt_ref, sale.tax_exempt_by),
            )  # fmt: skip
            self._put_lines("pending_line", "checkout", checkout, sale.lines)
            payments = [(payment, True) for payment in sale.payments]
            if sale.pending:
                payments.append((sale.pending, False))
            for position, (payment, settled) in enumerate(payments):
                method = payment.rules
                if method is None:  # every payment taken by Sale carries its rules
                    raise ValueError("a payment has no method rules")
                self.db.execute(
                    "INSERT INTO pending_payment (checkout, position, method, applied, received, denomination,"
                    " restricted, same_form, settled, gives_change, customer, note, due_at, customer_id, gift_card_code)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (checkout, position, method.key, payment.applied, payment.received,
                     method.denomination, method.restricted, method.same_form, settled, method.change,
                     payment.customer, payment.note, payment.due_at, payment.customer_id,
                     payment.gift_card_code),
                )  # fmt: skip
            self._hold_gift_cards(checkout, clerk, sale)

    def _drop_pending(self, checkout: str) -> None:
        self.db.execute("DELETE FROM pending_checkout WHERE checkout = ?", (checkout,))

    def pending_checkouts(self) -> list[PendingCheckout]:
        """Checkouts that never finished, oldest first, each with the total it was saved with."""
        found = []
        for (
            checkout,
            clerk,
            parked_id,
            total,
            rounding,
            step,
            label,
            points,
            amount,
            note,
            customer_id,
            customer_name,
            tax_exempt,
            tax_exempt_reason,
            tax_exempt_ref,
            tax_exempt_by,
        ) in self.db.execute(
            "SELECT checkout, clerk, parked_id, total, rounding, cash_step, discount_label, discount_points,"
            " discount_amount, note, customer_id, customer_name, tax_exempt, tax_exempt_reason, tax_exempt_ref, tax_exempt_by"
            " FROM pending_checkout ORDER BY at, rowid"
        ).fetchall():
            sale = Sale(
                cash_step=step,
                lines=self._lines("pending_line", "checkout", checkout),
                rounding=rounding,
                discount=Discount(label, points, amount) if points or amount else None,
                expected=total,
                note=note,
                customer_id=int(customer_id) if customer_id is not None else None,
                customer_name=str(customer_name),
                tax_exempt=bool(tax_exempt),
                tax_exempt_reason=tax_exempt_reason,
                tax_exempt_ref=tax_exempt_ref,
                tax_exempt_by=tax_exempt_by,
            )
            for (
                method,
                applied,
                received,
                settled,
                customer,
                note,
                due_at,
                cid,
                gc_code,
                denomination,
                *flags,
            ) in self.db.execute(
                "SELECT method, applied, received, settled, customer, note, due_at, customer_id, gift_card_code, denomination,"
                " restricted,"
                " same_form, gives_change FROM pending_payment WHERE checkout = ? ORDER BY position",
                (checkout,),
            ).fetchall():
                rules = Method(method, denomination, *map(bool, flags))
                payment = Payment(method, applied, received, rules, customer, note, due_at, cid, gc_code)
                if settled:
                    sale.payments.append(payment)
                else:
                    sale.pending = payment
            found.append(PendingCheckout(checkout, clerk, sale, parked_id))
        return found

    # ----- parked carts -----

    def _put_parked(self, parked_id: int | None, checkout: str, clerk: str, sale: Sale) -> int:
        """Write an unpaid basket as a new parked cart, or over the one it was resumed from."""
        if not sale.lines:
            raise ValueError("cannot park an empty basket")
        if not sale.can_park:
            raise ValueError("cannot park a basket once a payment is taken or pending")
        self._check_gift_codes(sale, parked_id, checkout)
        off = sale.discount
        values = (
            self.clock(), clerk, off.label if off else "", off.points if off else 0,
            off.amount if off else 0, sale.customer_id, sale.customer_name,
            sale.tax_exempt, sale.tax_exempt_reason, sale.tax_exempt_ref, sale.tax_exempt_by,
        )  # fmt: skip
        if parked_id is None:
            parked_id = self.db.execute(
                "INSERT INTO parked_cart (at, clerk, discount_label, discount_points, discount_amount,"
                " customer_id, customer_name, tax_exempt, tax_exempt_reason, tax_exempt_ref, tax_exempt_by,"
                " checkout, sale_note) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (*values, checkout, sale.note),
            ).lastrowid
        else:
            changed = self.db.execute(
                "UPDATE parked_cart SET at = ?, clerk = ?, discount_label = ?, discount_points = ?,"
                " discount_amount = ?, customer_id = ?, customer_name = ?, tax_exempt = ?, tax_exempt_reason = ?,"
                " tax_exempt_ref = ?, tax_exempt_by = ?, sale_note = ?, resumed = 0 WHERE id = ?",
                (*values, sale.note, parked_id),
            ).rowcount
            if not changed:
                raise ValueError("that parked basket is no longer there")
            self.db.execute("DELETE FROM parked_line WHERE parked_id = ?", (parked_id,))
        self._put_lines("parked_line", "parked_id", parked_id, sale.lines)
        return int(parked_id)

    def _parked(self, parked_id: int) -> ParkedCart:
        row = self.db.execute(
            "SELECT at, clerk, note, checkout, resumed, discount_label, discount_points, discount_amount, sale_note,"
            " customer_id, customer_name, tax_exempt, tax_exempt_reason, tax_exempt_ref, tax_exempt_by"
            " FROM parked_cart WHERE id = ?",
            (parked_id,),
        ).fetchone()
        if not row:
            raise ValueError("that parked basket is no longer there")
        (
            at, clerk, note, checkout, resumed, label, points, amount, sale_note, customer_id, customer_name,
            tax_exempt, tax_exempt_reason, tax_exempt_ref, tax_exempt_by,
        ) = row  # fmt: skip
        lines = tuple(self._lines("parked_line", "parked_id", parked_id))
        discount = Discount(label, points, amount) if points or amount else None
        return ParkedCart(
            parked_id,
            at,
            clerk,
            lines,
            discount,
            note,
            checkout,
            bool(resumed),
            sale_note,
            int(customer_id) if customer_id is not None else None,
            str(customer_name),
            bool(tax_exempt),
            tax_exempt_reason,
            tax_exempt_ref,
            tax_exempt_by,
        )

    def park_cart(self, clerk: str, sale: Sale, checkout: str, parked_id: int | None = None) -> ParkedCart:
        """Set an unpaid basket aside. `parked_id` is the one it was resumed from, if any."""
        with transaction(self.db):
            return self._parked(self._put_parked(parked_id, checkout, clerk, sale))

    def resume_cart(
        self, parked_id: int, current: tuple[str, Sale, str, int | None] | None = None
    ) -> tuple[ParkedCart, ParkedCart | None]:
        """Mark a parked cart as resumed, parking the basket now on screen in the same step.

        `current` is what `park_cart` takes for that basket. Both happen or neither.
        """
        with transaction(self.db):
            held = None
            if current:
                clerk, sale, checkout, current_id = current
                held = self._parked(self._put_parked(current_id, checkout, clerk, sale))
            cart = self._parked(parked_id)
            self.db.execute("UPDATE parked_cart SET resumed = 1 WHERE id = ?", (parked_id,))
        return cart, held

    def parked_carts(self) -> list[ParkedCart]:
        """Every parked cart, newest first, with any that was resumed and never finished."""
        rows = self.db.execute("SELECT id FROM parked_cart ORDER BY at DESC, id DESC").fetchall()
        return [self._parked(parked_id) for (parked_id,) in rows]

    def discard_parked_cart(self, parked_id: int) -> None:
        """Remove a parked basket without touching sales, payments, or stock."""
        with transaction(self.db):
            self.db.execute("DELETE FROM parked_cart WHERE id = ?", (parked_id,))

    def update_parked_note(self, parked_id: int, note: str) -> None:
        with transaction(self.db):
            self.db.execute("UPDATE parked_cart SET note = ? WHERE id = ?", (note, parked_id))


def _handover_text(handover: Handover) -> str:
    other = [
        [b.method, b.amount, b.payment, b.originally, b.gift_card_code]
        if b.gift_card_code
        else [b.method, b.amount, b.payment, b.originally]
        for b in handover.other
    ]
    return json.dumps([handover.cash, other, handover.vouchers, handover.forfeited])


def _handover_from(text: str) -> Handover:
    cash, other, vouchers, forfeited = json.loads(text)
    return Handover(cash, tuple(Back(*entry) for entry in other), vouchers, forfeited)
