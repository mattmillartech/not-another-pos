"""Save and load the catalogue, sales, refunds and stock."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime

from ..domain.access import Person
from ..domain.devices import DeviceSettings
from ..domain.discount import CODE, DEFAULT_STAFF_LIMIT, PERCENT_POINTS, Discount, code_in
from ..domain.methods import OtherMethod
from ..domain.money import CASH_STEPS, ONE, quantity_text, round_cash
from ..domain.receipt import ReceiptLine
from ..domain.refunds import (
    CARDS,
    EXCHANGE_CREDIT,
    INVOICE,
    Choice,
    Method,
    MethodReturn,
    Plan,
    Refunded,
    SoldLine,
    Tender,
    plan_refund,
    split_exchange_choice,
)
from ..domain.refunds import CASH as CASH_KEY
from ..domain.sale import Line, ParkedCart, Payment, PendingCheckout, Product, Sale
from ..domain.scale import WeighSettings
from ..domain.shop import ShopProfile
from ..domain.tax import TaxRate, TaxSettings
from .database import Connection, transaction

# The columns that hold a line of an unfinished basket, in parked_line and in pending_line.
LINE_COLUMNS = (
    "product_key, name, price, category, weighed, unit, eligible, tax, custom, quantity,"
    " typed_weight, tax_points, tax_included, discount_kind, discount_value, discount_label,"
    " tare_weight, tare_source, barcode, code, group_name, size_label, supplier"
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


@dataclass(frozen=True)
class ExchangeQuote:
    """One way to settle an exchange, exactly as the clerk is shown and confirms it."""

    quantities: tuple[int, ...]
    return_credit: int
    replacement_total: int
    exchange_credit: int
    net_balance: int  # replacement_total - return_credit (>0 collect, 0 even, <0 give back)
    rounding: int  # cash rounding applied when collecting a positive net cash balance
    payment_method: str  # method used when net_balance > 0, empty otherwise
    choice: Choice  # net tender-back choice when net_balance < 0, Choice(0) otherwise
    handover: Handover  # net handover when net_balance < 0, empty Handover otherwise


@dataclass(frozen=True)
class ExchangeResult:
    """Saved outcome of an atomic exchange."""

    exchange_id: int
    original_sale_id: int
    refund_id: int
    replacement_sale_id: int
    return_credit: int
    replacement_total: int
    exchange_credit: int
    net_balance: int
    rounding: int
    payment_method: str
    handover: Handover

    @property
    def cash_collected(self) -> int:
        return self.net_balance + self.rounding if self.net_balance > 0 and self.payment_method == CASH_KEY else 0

    @property
    def cash_moved(self) -> bool:
        return self.cash_collected > 0 or self.handover.cash > 0


@dataclass(frozen=True)
class SavedExchange:
    """All persisted fields needed to build or reprint a unified exchange receipt."""

    exchange_id: int
    original_sale_id: int
    refund_id: int
    replacement_sale_id: int
    at: str
    clerk: str
    reason: str
    return_credit: int
    replacement_total: int
    exchange_credit: int
    net_balance: int
    rounding: int
    payment_method: str
    handover: Handover
    returned_lines: tuple[tuple[str, str, int], ...]
    replacement_receipt: SavedReceipt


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
    invoice_way: str = ""  # how the invoice on the sale was paid; empty while it is owed, or without one
    invoice_paid: int = 0  # and what came in for it
    cash_step: int = 1  # what its cash was rounded to

    def weighed(self, position: int) -> bool:
        """Whether the line was sold by weight. A line sold by piece can have a unit too, such as a bunch."""
        return self.gross_weights[position] > 0


@dataclass(frozen=True)
class _RefundContext:
    """A saved sale with what its earlier refunds did, read in one go."""

    past: PastSale
    line_tax: tuple[int, ...]
    tax_returned: tuple[int, ...]
    cash_before: int  # given back as cash, before rounding
    cards_before: int  # given back on a card, or the way a paid invoice was
    paid_before: int  # cash handed over, after rounding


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


@dataclass(frozen=True)
class DrawerCount:
    """A drawer count saved for the open day, and the ledger position it was taken at."""

    counted: int
    position: LedgerPosition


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
        )


@dataclass(frozen=True)
class DayClose:
    """A closed day, as it was recorded."""

    at: str
    closed_by: str
    expected: int
    counted: int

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
        }
    )


class Store:
    def __init__(self, connection: Connection, clock: Callable[[], str] = _now) -> None:
        self.db = connection
        self.clock = clock

    # ----- catalogue and stock -----

    def put_product(self, product: Product, *, actor: str = "", proposal: CatalogDecision | None = None) -> None:
        """Add or change a product, with any audit entry in the same transaction."""
        with transaction(self.db):
            before = None
            if actor:
                before = self.db.execute(
                    "SELECT name, price, category, weighed, unit, hidden, length(picture) > 0"
                    " FROM product WHERE key = ?",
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
                )
                self._catalog_audit(
                    actor, product.key, proposal, "approved", _audit_product(*before) if before else None, after
                )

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

    def initialised(self) -> bool:
        return self.db.execute("SELECT 1 FROM setting WHERE name = 'setup.done'").fetchone() is not None

    def recovery_confirmed(self) -> bool:
        """Whether the owner has said that the recovery key is written down, and an admin has a passcode.

        A till upgraded from before there were passcodes may have the first without the second.
        """
        found = self.db.execute(
            "SELECT 1 FROM setting WHERE name = 'setup.recovery_confirmed'"
            " AND EXISTS (SELECT 1 FROM person WHERE admin AND passcode <> '')"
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
            " barcode, code, picture, favourite, favourite_order, group_name, size_label, supplier)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(key) DO UPDATE SET"
            " name = excluded.name,"
            " price = excluded.price, category = excluded.category, weighed = excluded.weighed,"
            " unit = excluded.unit, counted = excluded.counted, eligible = excluded.eligible,"
            " tax = excluded.tax, hidden = excluded.hidden, tare = excluded.tare,"
            " barcode = excluded.barcode, code = excluded.code, picture = excluded.picture,"
            " favourite = excluded.favourite, favourite_order = excluded.favourite_order,"
            " group_name = excluded.group_name, size_label = excluded.size_label, supplier = excluded.supplier",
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
            " p.supplier,"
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

    def stock(self, key: str) -> int:
        row = self.db.execute("SELECT coalesce(sum(quantity), 0) FROM stock_movement WHERE product_key = ?", (key,))
        return int(row.fetchone()[0])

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
            number = self.db.execute(
                "INSERT INTO sale (checkout, at, clerk, total, rounding, discount, discount_label, cash_step)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (checkout, self.clock(), clerk, sale.total, sale.rounding, sale.discount_total, discount_label,
                 sale.cash_step),
            ).lastrowid  # fmt: skip
            for position, line in enumerate(sale.priced()):
                p = line.product
                self.db.execute(
                    "INSERT INTO sale_line (sale_id, position, product_key, name, price, unit, quantity, net,"
                    " typed_weight, eligible, tax_points, tax, tax_included, discount,"
                    " discount_kind, discount_value, discount_cents, discount_label,"
                    " gross_weight, tare_weight, tare_source, category, supplier)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (number, position, p.key, p.display_name, p.price, p.unit, line.quantity, line.gross,
                     line.typed_weight, _marks(p.eligible), line.tax_points, line.tax, line.tax_included, line.off,
                     line.discount_kind, line.discount_value, line.discount_cents, _saved_label(line.discount_label),
                     line.gross_weight, line.tare_weight, line.tare_source, "" if line.custom else p.category,
                     "" if line.custom else p.supplier),
                )  # fmt: skip
                if self._moves(p.key, p.weighed, p.unit):
                    self._movement(p.key, "sold", -line.quantity, number)
            for position, payment in enumerate(sale.payments):
                method = payment.rules
                if method is None:  # every payment taken by Sale carries its rules
                    raise ValueError("a payment has no method rules")
                count = payment.received // method.denomination if method.denomination else 0
                self.db.execute(
                    "INSERT INTO payment (sale_id, position, method, applied, received, vouchers, denomination,"
                    " restricted, same_form, gives_change) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (number, position, method.key, payment.applied, payment.received, count,
                     method.denomination, method.restricted, method.same_form, method.change),
                )  # fmt: skip
                if payment.method == INVOICE:
                    self.db.execute(
                        "INSERT INTO invoice (sale_id, customer, note, amount) VALUES (?, ?, ?, ?)",
                        (number, payment.customer, payment.note, payment.applied),
                    )
        return int(number)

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
                    " (request, position, checkout, at, clerk, method, amount, received, authorised_by)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (request, position, checkout, at, clerk, payment.method, payment.applied, payment.received,
                     authorised_by),
                )  # fmt: skip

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
                "EXISTS (SELECT 1 FROM sale_line l WHERE l.sale_id = s.id AND l.name LIKE ? ESCAPE '\\')",
                "EXISTS (SELECT 1 FROM standing_payment p WHERE p.sale_id = s.id AND p.method LIKE ? ESCAPE '\\')",
            ]
            params.extend([pattern, pattern, pattern, pattern])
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
    ) -> list[tuple[int, str, str, int, int]]:
        """Newest first: receipt number, time, clerk, total and how many refunds it has."""
        where, params = self._sales_where(bounds, query, method_keys)
        rows = self.db.execute(
            "SELECT s.id, s.at, s.clerk, s.total, (SELECT count(*) FROM refund r WHERE r.sale_id = s.id)"
            f" FROM sale s{where} ORDER BY s.id DESC LIMIT ? OFFSET ?",
            (*params, limit, offset),
        ).fetchall()
        return [(int(n), at, clerk, int(total), int(refunds)) for n, at, clerk, total, refunds in rows]

    def sale_receipt(self, number: int) -> SavedReceipt:
        """Load all persisted fields needed to rebuild a receipt for `number`."""
        sale = self.db.execute(
            f"SELECT id, at, clerk, total, {ROUNDING}, discount FROM sale WHERE id = ?", (number,)
        ).fetchone()
        if not sale:
            raise KeyError(number)
        line_rows = self.db.execute(
            "SELECT name, unit, quantity, net, typed_weight, tax, discount_cents,"
            " gross_weight, tare_weight, tare_source"
            " FROM sale_line WHERE sale_id = ? ORDER BY position",
            (number,),
        ).fetchall()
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
            )
            for name, unit, quantity, net, typed_weight, _tax, _disc, gross_weight, tare_weight, tare_source in line_rows
        )
        tax_total = sum(int(row[5]) for row in line_rows)
        discount = int(sale[5]) + sum(int(row[6]) for row in line_rows)
        invoice_row = self.db.execute("SELECT customer, note FROM invoice WHERE sale_id = ?", (number,)).fetchone()
        inv_customer = invoice_row[0] if invoice_row else ""
        inv_note = invoice_row[1] if invoice_row else ""
        pay_rows = self.db.execute(
            "SELECT method, applied, received, gives_change FROM standing_payment WHERE sale_id = ? ORDER BY position",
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
                note=inv_note if method == INVOICE else "",
            )
            for method, applied, received, gives_change in pay_rows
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
        )

    def _load_past_sale(self, number: int) -> _RefundContext:
        sale = self.db.execute(f"SELECT {ROUNDING}, cash_step FROM sale WHERE id = ?", (number,)).fetchone()
        if not sale:
            raise KeyError(number)
        rows = self.db.execute(
            "SELECT position, product_key, name, net, quantity, eligible, unit, gross_weight, tare_weight,"
            " tare_source, tax FROM sale_line WHERE sale_id = ? ORDER BY position",
            (number,),
        ).fetchall()
        tender_rows = self.db.execute(
            "SELECT method, applied, vouchers, denomination, restricted, same_form, gives_change, position"
            " FROM standing_payment WHERE sale_id = ? ORDER BY position",
            (number,),
        ).fetchall()
        tenders: list[Tender] = []
        for key, applied, vouchers, denomination, restricted, same, change, position in tender_rows:
            if key == EXCHANGE_CREDIT:
                funded = self.db.execute(
                    "SELECT t.position, t.method, t.applied, t.vouchers, t.denomination,"
                    " t.restricted, t.same_form, t.gives_change"
                    " FROM exchange e JOIN exchange_tender t ON t.exchange_id = e.id"
                    " WHERE e.replacement_sale_id = ? ORDER BY t.position",
                    (number,),
                ).fetchall()
                if funded:
                    for f_pos, f_key, f_applied, f_vouchers, f_denom, f_rest, f_same, f_change in funded:
                        tenders.append(
                            Tender(
                                Method(f_key, f_denom, bool(f_rest), bool(f_same), bool(f_change)),
                                int(f_applied),
                                int(f_vouchers),
                                -(int(f_pos) + 1),
                            )
                        )
                    continue
            tenders.append(
                Tender(
                    Method(key, denomination, bool(restricted), bool(same), bool(change)), applied, vouchers, position
                )
            )
        invoice = None
        if any(tender.method.key == INVOICE for tender in tenders):
            invoice = self.db.execute(
                f"SELECT i.way, i.paid FROM invoice_payment i WHERE i.invoice_id = ? AND {STANDING}", (number,)
            ).fetchone()
        returned_by_pos = {
            int(position): (int(returned), int(amount), int(tax))
            for position, returned, amount, tax in self.db.execute(
                "SELECT l.position, coalesce(sum(l.quantity), 0), coalesce(sum(l.amount), 0), coalesce(sum(l.tax), 0)"
                " FROM refund r JOIN refund_line l ON l.refund_id = r.id"
                " WHERE r.sale_id = ? GROUP BY l.position",
                (number,),
            ).fetchall()
        }
        lines = []
        line_tax = []
        tax_returned = []
        for position, _, _, net, quantity, eligible, _, _, _, _, tax in rows:
            returned, amount, already_tax = returned_by_pos.get(position, (0, 0, 0))
            lines.append(SoldLine(net, quantity, _marked(eligible), returned, amount))
            line_tax.append(int(tax))
            tax_returned.append(already_tax)
        by_refund: dict[int, dict[int, list[MethodReturn]]] = {}
        cash_before = cards_before = paid_before = 0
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
                if held == 1 and method == EXCHANGE_CREDIT:
                    held_funded = self.db.execute(
                        "SELECT t.method, t.applied, t.vouchers"
                        " FROM exchange e JOIN exchange_tender t ON t.exchange_id = e.id"
                        " WHERE e.refund_id = ? AND (t.restricted OR t.same_form) ORDER BY t.position",
                        (refund_id,),
                    ).fetchall()
                    if held_funded:
                        for f_method, f_applied, f_vouchers in held_funded:
                            by_refund[refund_id][1].append(
                                MethodReturn(str(f_method), int(f_applied), int(f_vouchers), 0, 0)
                            )
                    else:
                        by_refund[refund_id][1].append(MethodReturn(method, amount_back, vouchers, forfeited, payment))
                else:
                    by_refund[refund_id][held].append(MethodReturn(method, amount_back, vouchers, forfeited, payment))
                    if held == 0 and given_by == CASH_KEY:
                        cash_before += int(amount_back)
                    elif held == 0 and given_by != INVOICE:
                        cards_before += int(amount_back)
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
            invoice_way=invoice[0] if invoice else "",
            invoice_paid=invoice[1] if invoice else 0,
            cash_step=sale[1],
        )
        return _RefundContext(past, tuple(line_tax), tuple(tax_returned), cash_before, cards_before, paid_before)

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
            " last_payment_correction FROM day_close ORDER BY id DESC LIMIT 1"
        ).fetchone()
        since, opening, sale, refund, event, payout, invoice, correction = closed or ("", 0, 0, 0, 0, 0, 0, 0)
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
        )

    def drawer_count(self) -> DrawerCount | None:
        """The drawer count saved for the open day, if any."""
        row = self.db.execute("SELECT value FROM setting WHERE name = ?", (DRAWER_COUNT_SETTING,)).fetchone()
        if not row:
            return None
        data = json.loads(row[0])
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
            ),
        )

    def put_drawer_count(self, count: DrawerCount) -> None:
        """Persist a drawer count and the ledger position it was taken at."""
        if type(count.counted) is not int or count.counted < 0:
            raise ValueError("counted cash cannot be negative")
        payload = json.dumps(
            {
                "counted": count.counted,
                "since": count.position.since,
                "last_sale": count.position.last_sale,
                "last_refund": count.position.last_refund,
                "last_event": count.position.last_event,
                "last_payout": count.position.last_payout,
                "last_invoice_payment": count.position.last_invoice_payment,
                "last_payment_reversal": count.position.last_payment_reversal,
                "last_payment_correction": count.position.last_payment_correction,
            }
        )
        with transaction(self.db):
            self.db.execute(
                "INSERT INTO setting VALUES (?, ?) ON CONFLICT(name) DO UPDATE SET value = excluded.value",
                (DRAWER_COUNT_SETTING, payload),
            )

    def close_day(self, closed_by: str, confirmed: DayTotals, expected: int, counted: int) -> DayClose:
        """Record the close of the day that was on screen, with what was counted in the drawer.

        If anything has been saved since those totals were read, nothing is closed. Nor
        is it while a checkout holds money that no sale has yet: that cash would be in
        the count of one day and in the sales of the next.
        """
        if type(counted) is not int or counted < 0:
            raise ValueError("counted cash cannot be negative")
        if not closed_by:
            raise ValueError("a close needs the admin who made it")
        with transaction(self.db):
            if self.db.execute("SELECT 1 FROM pending_checkout").fetchone():
                raise ValueError("a checkout that has taken money is not finished; settle it first")
            if self.day_totals() != confirmed:
                raise ValueError("something was saved since the count; count again")
            at = self.clock()
            self.db.execute(
                "INSERT INTO day_close (at, closed_by, opening_float, cash_sales, cash_refunds, top_ups, drops,"
                " expected, counted, last_sale, last_refund, last_event, payouts, last_payout, invoice_cash,"
                " last_invoice_payment, cash_corrections, last_payment_correction)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (at, closed_by, confirmed.opening_float, confirmed.cash_sales, confirmed.cash_refunds,
                 confirmed.top_ups, confirmed.drops, expected, counted, confirmed.last_sale, confirmed.last_refund,
                 confirmed.last_event, confirmed.payouts, confirmed.last_payout, confirmed.invoice_cash,
                 confirmed.last_invoice_payment, confirmed.drawer_corrections, confirmed.last_payment_correction),
            )  # fmt: skip
            self.db.execute("DELETE FROM setting WHERE name = ?", (DRAWER_COUNT_SETTING,))
        return DayClose(at, closed_by, expected, counted)

    # ----- refunds -----

    @staticmethod
    def _tax_back(tax: int, already: int, line: SoldLine, quantity: int) -> int:
        """Tax reversed with this return, cumulatively so a full return reverses every cent."""
        after = line.returned + quantity
        return int((tax * after * 2 + line.quantity) // (line.quantity * 2) - already)

    def plan(self, number: int, quantities: list[int]) -> Plan:
        past = self.past_sale(number)
        return plan_refund(past.lines, past.tenders, quantities, past.refunds, past.rounding)

    def quotes(self, number: int, quantities: list[int], cash_instead_of_card: bool = False) -> list[Quote]:
        """What would be handed back, for the review screen. The usual way first."""
        context = self._load_past_sale(number)
        past = context.past
        plan = plan_refund(past.lines, past.tenders, quantities, past.refunds, past.rounding)
        return [
            Quote(tuple(quantities), choice, self._hand(context, choice, quantities, cash_instead_of_card))
            for choice in plan.choices
        ]

    @staticmethod
    def _given_by(context: _RefundContext, method: str, cash_instead_of_card: bool) -> str:
        """How money paid in this method goes back. An invoice is reduced until it is paid, and then
        what came in for it goes back the way it came."""
        if method == INVOICE:
            if not context.past.invoice_way:
                return INVOICE
            method = context.past.invoice_way
        elif method not in CARDS:
            return CASH_KEY
        return CASH_KEY if cash_instead_of_card else method

    @staticmethod
    def _taken(context: _RefundContext) -> int:
        """The money taken for the sale. An invoice still owed, or a method given back in its own form, is not money."""
        paid = sum(t.applied for t in context.past.tenders if t.method.key != INVOICE and not t.method.held)
        return paid + context.past.invoice_paid

    def _to_cards(self, context: _RefundContext, choice: Choice, cash_instead_of_card: bool) -> dict[int, int]:
        """What goes back on each card payment, or the way an invoice was paid, by its position on the sale.

        Card money given as cash before may have been rounded up. That came out of what was
        taken too, so a card gets no more than is left of it.
        """
        left = max(self._taken(context) - context.cards_before - context.paid_before, 0)
        amounts = {}
        for part in choice.money_parts:
            if self._given_by(context, part.key, cash_instead_of_card) not in (CASH_KEY, INVOICE):
                amounts[part.payment] = min(part.amount, left)
                left -= amounts[part.payment]
        return amounts

    def _hand(
        self, context: _RefundContext, choice: Choice, quantities: list[int], cash_instead_of_card: bool
    ) -> Handover:
        tenders = context.past.tenders
        cash_step = context.past.cash_step  # the sale's own rounding, whatever the till's is now

        def back(method: str, amount: int, payment: int) -> Back:
            if method == INVOICE and context.past.invoice_way:
                return Back(context.past.invoice_way, amount, payment, context.past.invoice_paid)
            mine = [(tender.payment, tender.applied) for tender in tenders if tender.method.key == method]
            position = payment if method in CARDS else mine[0][0]
            originally = sum(applied for p, applied in mine if method not in CARDS or p == position)
            return Back(method, amount, position, originally)

        def by(part: MethodReturn) -> str:
            return self._given_by(context, part.key, cash_instead_of_card)

        cash_now = sum(part.amount for part in choice.money_parts if by(part) == CASH_KEY)
        to_cards = self._to_cards(context, choice, cash_instead_of_card)
        other = [
            back(part.key, amount, part.payment)
            for part in choice.money_parts
            if by(part) != CASH_KEY
            and (amount := part.amount if by(part) == INVOICE else to_cards.get(part.payment, 0))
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
            # An invoice paid in cash was rounded as the till did on the day it was paid, which the sale's
            # step says nothing about. With everything back, what is left of the cash taken goes back.
            everything = all(
                line.returned + q == line.quantity for line, q in zip(context.past.lines, quantities, strict=True)
            )
            left = self._taken(context) - on_cards - context.paid_before
            if everything and context.past.invoice_way == CASH_KEY and abs(left - cash) < max(CASH_STEPS):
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
    ) -> Handover:
        """Save the refund the clerk confirmed and return what was handed back.

        The quote is worked out again inside the write. If it is no longer the
        same, nothing is saved. Repeating a request writes nothing.
        """
        if not reason.strip():
            raise ValueError("a refund needs a reason")
        quantities = list(confirmed.quantities)
        with transaction(self.db):
            found = self.db.execute("SELECT handover FROM refund WHERE request = ?", (request,)).fetchone()
            if found:
                return _handover_from(found[0])
            if not any(quantities):
                raise ValueError("nothing is being returned")
            context = self._load_past_sale(number)
            past = context.past
            sold = [line.quantity for line in past.lines]
            if len(quantities) != len(sold) or any(not 0 <= q <= s for q, s in zip(quantities, sold, strict=True)):
                raise ValueError("those quantities are not on this sale")
            for position, (quantity, line) in enumerate(zip(quantities, past.lines, strict=True)):
                if quantity % ONE and quantity != line.quantity - line.returned and not past.weighed(position):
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
            handover = self._hand(context, confirmed.choice, quantities, cash_instead_of_card)
            if handover != confirmed.handover:
                raise RefundChanged("the amounts have changed; look at the refund again")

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
                    context.line_tax[position], context.tax_returned[position], past.lines[position], quantity
                )
                self.db.execute(
                    "INSERT INTO refund_line VALUES (?, ?, ?, ?, ?)", (refund_id, position, quantity, amount, tax)
                )
                key = past.keys[position]
                if position in restock and self._moves(key, past.weighed(position), past.units[position]):
                    self._movement(key, "returned", quantity, number)
            to_cards = self._to_cards(context, confirmed.choice, cash_instead_of_card)
            rows = [(part, 1, part.key) for part in confirmed.choice.methods]
            rows += [
                (part, 0, self._given_by(context, part.key, cash_instead_of_card))
                for part in confirmed.choice.money_parts
            ]
            for part, held, by in rows:
                as_paid = held or by in (CASH_KEY, INVOICE)
                amount = part.amount if as_paid else to_cards.get(part.payment, 0)
                self.db.execute(
                    "INSERT INTO refund_method VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (refund_id, part.key, held, amount, part.vouchers, part.forfeited, by, part.payment),
                )
        return handover

    # ----- exchanges -----

    def _exchange_payment_rules(self, replacement_sale: Sale, payment_method: str, net_balance: int) -> Method:
        if not payment_method:
            raise ValueError("Choose a payment method for the remaining balance.")
        if payment_method == INVOICE:
            raise ValueError("Invoices are not supported for inline exchange balances.")
        if payment_method == CASH_KEY:
            return Method(CASH_KEY, change=True)
        if payment_method in CARDS:
            return Method(payment_method)
        rules = replacement_sale.methods.get(payment_method)
        if rules is None:
            raise ValueError(f"Unknown payment method: {payment_method}")
        if rules.restricted and replacement_sale.due_for(payment_method) < net_balance:
            raise ValueError(f"{payment_method} can only pay for marked products.")
        if rules.denomination and not rules.change and net_balance % rules.denomination:
            raise ValueError(f"{payment_method} cannot settle an uneven balance without change.")
        return rules

    @staticmethod
    def _resolve_exchange_tenders(context: _RefundContext, credit_choice: Choice) -> list[Tender]:
        """Resolve the original sale's tenders that fund `exchange_credit` on the replacement sale."""
        resolved: list[Tender] = []
        for part in credit_choice.money_parts:
            if part.key == INVOICE:
                if not context.past.invoice_way:
                    raise ValueError("An unpaid invoice cannot be exchanged; settle the invoice or use Refund.")
                way = context.past.invoice_way
                resolved.append(Tender(Method(way, change=(way == CASH_KEY)), part.amount))
            else:
                orig = next(
                    (
                        t.method
                        for t in context.past.tenders
                        if t.method.key == part.key and (part.key not in CARDS or t.payment == part.payment)
                    ),
                    Method(part.key, change=(part.key == CASH_KEY)),
                )
                resolved.append(Tender(Method(orig.key, change=orig.change), part.amount))
        for part in credit_choice.methods:
            orig = next(
                (t.method for t in context.past.tenders if t.method.key == part.key),
                Method(part.key, same_form=True),
            )
            resolved.append(
                Tender(
                    Method(
                        part.key,
                        denomination=orig.denomination if part.vouchers else 0,
                        restricted=False,
                        same_form=True,
                        change=False,
                    ),
                    part.amount,
                    vouchers=part.vouchers,
                )
            )
        return resolved

    def quote_exchange(
        self,
        number: int,
        quantities: list[int],
        replacement_sale: Sale,
        payment_method: str = "",
        cash_instead_of_card: bool = False,
    ) -> ExchangeQuote:
        """Work out the return credit, replacement total, and net settlement for an exchange."""
        if not any(quantities):
            raise ValueError("Select at least one returned item.")
        if not replacement_sale.lines:
            raise ValueError("Add at least one replacement item.")
        context = self._load_past_sale(number)
        past = context.past
        plan = plan_refund(past.lines, past.tenders, quantities, past.refunds, past.rounding)
        return_credit = plan.amount
        replacement_total = replacement_sale.total
        if return_credit <= 0:
            raise ValueError("Returned items have no refundable value.")
        if replacement_total <= 0:
            raise ValueError("Replacement items must have a value above zero.")
        exchange_credit = min(return_credit, replacement_total)
        net_balance = replacement_total - return_credit
        net_choice, credit_choice = split_exchange_choice(plan.choices[0], exchange_credit)
        self._resolve_exchange_tenders(context, credit_choice)
        rounding = 0
        chosen_method = ""
        if net_balance > 0:
            self._exchange_payment_rules(replacement_sale, payment_method, net_balance)
            chosen_method = payment_method
            if payment_method == CASH_KEY:
                rounding = round_cash(net_balance, replacement_sale.cash_step) - net_balance
            handover = Handover(0, (), 0, 0)
        elif net_balance < 0:
            handover = self._hand(context, net_choice, quantities, cash_instead_of_card)
        else:
            handover = Handover(0, (), 0, 0)
        return ExchangeQuote(
            quantities=tuple(quantities),
            return_credit=return_credit,
            replacement_total=replacement_total,
            exchange_credit=exchange_credit,
            net_balance=net_balance,
            rounding=rounding,
            payment_method=chosen_method,
            choice=net_choice,
            handover=handover,
        )

    def save_exchange(
        self,
        request: str,
        number: int,
        clerk: str,
        reason: str,
        confirmed: ExchangeQuote,
        replacement_sale: Sale,
        restock: frozenset[int] = frozenset(),
        cash_instead_of_card: bool = False,
    ) -> ExchangeResult:
        """Atomically persist the return refund, replacement sale, stock movements, and exchange link.

        Re-validates the original sale inside the write transaction and aborts with RefundChanged
        if another refund altered returnable quantities. Repeating the same request key returns
        the saved ExchangeResult without duplicating any rows or stock movements.
        """
        if not reason.strip():
            raise ValueError("an exchange needs a reason")
        quantities = list(confirmed.quantities)
        with transaction(self.db):
            found = self.db.execute(
                "SELECT e.id, e.original_sale_id, e.refund_id, e.replacement_sale_id, e.return_credit,"
                " e.replacement_total, e.exchange_credit, e.net_balance, e.rounding, e.payment_method, r.handover"
                " FROM exchange e JOIN refund r ON r.id = e.refund_id WHERE e.request = ?",
                (request,),
            ).fetchone()
            if found:
                return ExchangeResult(
                    exchange_id=int(found[0]),
                    original_sale_id=int(found[1]),
                    refund_id=int(found[2]),
                    replacement_sale_id=int(found[3]),
                    return_credit=int(found[4]),
                    replacement_total=int(found[5]),
                    exchange_credit=int(found[6]),
                    net_balance=int(found[7]),
                    rounding=int(found[8]),
                    payment_method=str(found[9]),
                    handover=_handover_from(found[10]),
                )
            if not any(quantities):
                raise ValueError("nothing is being returned")
            if not replacement_sale.lines:
                raise ValueError("nothing is replacing the returned items")
            context = self._load_past_sale(number)
            past = context.past
            sold = [line.quantity for line in past.lines]
            if len(quantities) != len(sold) or any(not 0 <= q <= s for q, s in zip(quantities, sold, strict=True)):
                raise ValueError("those quantities are not on this sale")
            for position, (quantity, line) in enumerate(zip(quantities, past.lines, strict=True)):
                if quantity % ONE and quantity != line.quantity - line.returned and not past.weighed(position):
                    raise RefundChanged(
                        "an item sold by the piece comes back in whole numbers, unless it is all that is left;"
                        " look at the exchange again"
                    )
            try:
                plan = plan_refund(past.lines, past.tenders, quantities, past.refunds, past.rounding)
            except ValueError as error:
                raise RefundChanged("this sale has changed; look at the exchange again") from error

            return_credit = plan.amount
            replacement_total = replacement_sale.total
            exchange_credit = min(return_credit, replacement_total)
            net_balance = replacement_total - return_credit
            if (
                return_credit != confirmed.return_credit
                or replacement_total != confirmed.replacement_total
                or exchange_credit != confirmed.exchange_credit
                or net_balance != confirmed.net_balance
            ):
                raise RefundChanged("the amounts have changed; look at the exchange again")

            try:
                net_choice, credit_choice = split_exchange_choice(plan.choices[0], exchange_credit)
                funded_tenders = self._resolve_exchange_tenders(context, credit_choice)
            except ValueError as error:
                raise RefundChanged("this sale has changed; look at the exchange again") from error

            rounding = 0
            net_rules: Method | None = None
            if net_balance > 0:
                net_rules = self._exchange_payment_rules(replacement_sale, confirmed.payment_method, net_balance)
                if confirmed.payment_method == CASH_KEY:
                    rounding = round_cash(net_balance, replacement_sale.cash_step) - net_balance
                if rounding != confirmed.rounding:
                    raise RefundChanged("the rounding has changed; look at the exchange again")
                handover = Handover(0, (), 0, 0)
            elif net_balance < 0:
                handover = self._hand(context, net_choice, quantities, cash_instead_of_card)
                if net_choice != confirmed.choice or handover != confirmed.handover:
                    raise RefundChanged("the amounts have changed; look at the exchange again")
            else:
                handover = Handover(0, (), 0, 0)

            at = self.clock()
            # 1. Return refund record (money_paid is only actual cash handed back; non-held credit
            # parts are settled via given_by='Exchange' so reports stay balanced and the original
            # sale accurately tracks consumed tenders).
            refund_money = (net_choice.money - net_choice.rounding) + (credit_choice.money - credit_choice.rounding)
            refund_id = int(
                self.db.execute(
                    "INSERT INTO refund (request, sale_id, at, clerk, reason, money, money_paid, handover)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        request,
                        number,
                        at,
                        clerk,
                        reason,
                        refund_money,
                        handover.cash,
                        _handover_text(handover),
                    ),
                ).lastrowid
            )
            for position, (quantity, amount) in enumerate(zip(quantities, plan.line_amounts, strict=True)):
                if not quantity:
                    continue
                tax = self._tax_back(
                    context.line_tax[position], context.tax_returned[position], past.lines[position], quantity
                )
                self.db.execute(
                    "INSERT INTO refund_line VALUES (?, ?, ?, ?, ?)", (refund_id, position, quantity, amount, tax)
                )
                key = past.keys[position]
                if position in restock and self._moves(key, past.weighed(position), past.units[position]):
                    self._movement(key, "returned", quantity, number)
            # Credit-offset rows settle via given_by='Exchange' to balance the replacement sale's
            # Exchange payment row while preserving the original tender keys on the original sale.
            for part in credit_choice.money_parts:
                self.db.execute(
                    "INSERT INTO refund_method VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (refund_id, part.key, 0, part.amount, 0, 0, EXCHANGE_CREDIT, part.payment),
                )
            held_credit = sum(part.amount for part in credit_choice.methods)
            forfeited_credit = sum(part.forfeited for part in credit_choice.methods)
            if held_credit or forfeited_credit:
                self.db.execute(
                    "INSERT INTO refund_method VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (refund_id, EXCHANGE_CREDIT, 1, held_credit, 0, forfeited_credit, EXCHANGE_CREDIT, 0),
                )
            if net_balance < 0:
                to_cards = self._to_cards(context, net_choice, cash_instead_of_card)
                rows = [(part, 1, part.key) for part in net_choice.methods]
                rows += [
                    (part, 0, self._given_by(context, part.key, cash_instead_of_card))
                    for part in net_choice.money_parts
                ]
                for part, held, by in rows:
                    as_paid = held or by in (CASH_KEY, INVOICE)
                    amount = part.amount if as_paid else to_cards.get(part.payment, 0)
                    self.db.execute(
                        "INSERT INTO refund_method VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (refund_id, part.key, held, amount, part.vouchers, part.forfeited, by, part.payment),
                    )

            # 2. Replacement sale record + lines + stock movements + payments.
            replacement_sale_id = int(
                self.db.execute(
                    "INSERT INTO sale (checkout, at, clerk, total, rounding, discount, discount_label, cash_step)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        f"exchange:{request}",
                        at,
                        clerk,
                        replacement_total,
                        rounding,
                        0,
                        "",
                        replacement_sale.cash_step,
                    ),
                ).lastrowid
            )
            for position, rep_line in enumerate(replacement_sale.priced()):
                p = rep_line.product
                self.db.execute(
                    "INSERT INTO sale_line (sale_id, position, product_key, name, price, unit, quantity, net,"
                    " typed_weight, eligible, tax_points, tax, tax_included, discount,"
                    " discount_kind, discount_value, discount_cents, discount_label,"
                    " gross_weight, tare_weight, tare_source, category, supplier)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        replacement_sale_id,
                        position,
                        p.key,
                        p.display_name,
                        p.price,
                        p.unit,
                        rep_line.quantity,
                        rep_line.gross,
                        rep_line.typed_weight,
                        _marks(p.eligible),
                        rep_line.tax_points,
                        rep_line.tax,
                        rep_line.tax_included,
                        rep_line.off,
                        rep_line.discount_kind,
                        rep_line.discount_value,
                        rep_line.discount_cents,
                        _saved_label(rep_line.discount_label),
                        rep_line.gross_weight,
                        rep_line.tare_weight,
                        rep_line.tare_source,
                        "" if rep_line.custom else p.category,
                        "" if rep_line.custom else p.supplier,
                    ),
                )
                if self._moves(p.key, p.weighed, p.unit):
                    self._movement(p.key, "sold", -rep_line.quantity, replacement_sale_id)

            self.db.execute(
                "INSERT INTO payment (sale_id, position, method, applied, received, vouchers, denomination,"
                " restricted, same_form, gives_change) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (replacement_sale_id, 0, EXCHANGE_CREDIT, exchange_credit, exchange_credit, 0, 0, 0, 1, 0),
            )
            if net_balance > 0 and net_rules is not None:
                due_amount = net_balance + rounding
                count = -(-due_amount // net_rules.denomination) if net_rules.denomination else 0
                received = count * net_rules.denomination if net_rules.denomination else due_amount
                self.db.execute(
                    "INSERT INTO payment (sale_id, position, method, applied, received, vouchers, denomination,"
                    " restricted, same_form, gives_change) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        replacement_sale_id,
                        1,
                        net_rules.key,
                        due_amount,
                        received,
                        count,
                        net_rules.denomination,
                        net_rules.restricted,
                        net_rules.same_form,
                        net_rules.change,
                    ),
                )

            # 3. Exchange link row and concrete funding tenders for later refunds of the replacement sale.
            exchange_id = int(
                self.db.execute(
                    "INSERT INTO exchange (request, at, clerk, original_sale_id, refund_id, replacement_sale_id,"
                    " return_credit, replacement_total, exchange_credit, net_balance, payment_method, rounding)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        request,
                        at,
                        clerk,
                        number,
                        refund_id,
                        replacement_sale_id,
                        return_credit,
                        replacement_total,
                        exchange_credit,
                        net_balance,
                        confirmed.payment_method if net_balance > 0 else "",
                        rounding,
                    ),
                ).lastrowid
            )
            for pos, tender in enumerate(funded_tenders):
                self.db.execute(
                    "INSERT INTO exchange_tender (exchange_id, position, method, applied, vouchers,"
                    " denomination, restricted, same_form, gives_change)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        exchange_id,
                        pos,
                        tender.method.key,
                        tender.applied,
                        tender.vouchers,
                        tender.method.denomination,
                        tender.method.restricted,
                        tender.method.same_form,
                        tender.method.change,
                    ),
                )

        return ExchangeResult(
            exchange_id=exchange_id,
            original_sale_id=number,
            refund_id=refund_id,
            replacement_sale_id=replacement_sale_id,
            return_credit=return_credit,
            replacement_total=replacement_total,
            exchange_credit=exchange_credit,
            net_balance=net_balance,
            rounding=rounding,
            payment_method=confirmed.payment_method if net_balance > 0 else "",
            handover=handover,
        )

    def _load_saved_exchange(self, where: str, value: int) -> SavedExchange | None:
        row = self.db.execute(
            "SELECT e.id, e.original_sale_id, e.refund_id, e.replacement_sale_id, e.at, e.clerk, r.reason,"
            " e.return_credit, e.replacement_total, e.exchange_credit, e.net_balance, e.rounding,"
            " e.payment_method, r.handover"
            f" FROM exchange e JOIN refund r ON r.id = e.refund_id WHERE {where}",
            (value,),
        ).fetchone()
        if not row:
            return None
        (
            exchange_id,
            original_sale_id,
            refund_id,
            replacement_sale_id,
            at,
            clerk,
            reason,
            return_credit,
            replacement_total,
            exchange_credit,
            net_balance,
            rounding,
            payment_method,
            handover_text,
        ) = row
        returned_rows = self.db.execute(
            "SELECT sl.name, sl.unit, sl.gross_weight, rl.quantity, rl.amount"
            " FROM refund_line rl"
            " JOIN sale_line sl ON sl.sale_id = ? AND sl.position = rl.position"
            " WHERE rl.refund_id = ? ORDER BY rl.position",
            (original_sale_id, refund_id),
        ).fetchall()
        returned_lines = tuple(
            (
                str(name),
                f"{quantity_text(int(qty))} {unit} net" if int(gross_weight) > 0 and unit else quantity_text(int(qty)),
                int(amount),
            )
            for name, unit, gross_weight, qty, amount in returned_rows
        )
        return SavedExchange(
            exchange_id=int(exchange_id),
            original_sale_id=int(original_sale_id),
            refund_id=int(refund_id),
            replacement_sale_id=int(replacement_sale_id),
            at=str(at),
            clerk=str(clerk),
            reason=str(reason),
            return_credit=int(return_credit),
            replacement_total=int(replacement_total),
            exchange_credit=int(exchange_credit),
            net_balance=int(net_balance),
            rounding=int(rounding),
            payment_method=str(payment_method),
            handover=_handover_from(handover_text),
            returned_lines=returned_lines,
            replacement_receipt=self.sale_receipt(int(replacement_sale_id)),
        )

    def exchange_receipt(self, exchange_id: int) -> SavedExchange:
        found = self._load_saved_exchange("e.id = ?", exchange_id)
        if found is None:
            raise KeyError(exchange_id)
        return found

    def exchange_for_sale(self, sale_id: int) -> SavedExchange | None:
        return self._load_saved_exchange("e.replacement_sale_id = ?", sale_id)

    # ----- the lines of an unfinished basket, parked or part paid -----

    def _put_lines(self, table: str, owner: str, owned_by: int | str, lines: Iterable[Line]) -> None:
        for position, line in enumerate(lines):
            p = line.product
            values = (
                p.key, p.name, p.price, p.category, p.weighed, p.unit,
                _marks(p.eligible), p.tax, line.custom, line.quantity, line.typed_weight, line.tax_points,
                line.tax_included, line.discount_kind, line.discount_value, line.discount_label,
                line.tare_weight, line.tare_source, p.barcode, p.code, p.group_name, p.size_label,
                p.supplier,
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
                    barcode=barcode, code=code, group_name=group, size_label=size, supplier=supplier,
                ),
                quantity,
                bool(typed),
                tax_points,
                bool(tax_included),
                custom=bool(custom),
                discount_kind=kind,
                discount_value=value,
                discount_label=by,
                tare_weight=tare,
                tare_source=source,
            )
            for key, name, price, category, weighed, unit, eligible, tax, custom, quantity, typed, tax_points,
            tax_included, kind, value, by, tare, source, barcode, code, group, size, supplier in self.db.execute(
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
                " discount_label, discount_points, discount_amount) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (checkout, self.clock(), clerk, parked_id, sale.total if sale.expected is None else sale.expected,
                 sale.rounding, sale.cash_step, off.label if off else "", off.points if off else 0,
                 off.amount if off else 0),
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
                    " restricted, same_form, settled, gives_change, customer, note)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (checkout, position, method.key, payment.applied, payment.received,
                     method.denomination, method.restricted, method.same_form, settled, method.change,
                     payment.customer, payment.note),
                )  # fmt: skip

    def _drop_pending(self, checkout: str) -> None:
        self.db.execute("DELETE FROM pending_checkout WHERE checkout = ?", (checkout,))

    def pending_checkouts(self) -> list[PendingCheckout]:
        """Checkouts that never finished, oldest first, each with the total it was saved with."""
        found = []
        for checkout, clerk, parked_id, total, rounding, step, label, points, amount in self.db.execute(
            "SELECT checkout, clerk, parked_id, total, rounding, cash_step, discount_label, discount_points,"
            " discount_amount FROM pending_checkout ORDER BY at, rowid"
        ).fetchall():
            sale = Sale(
                cash_step=step,
                lines=self._lines("pending_line", "checkout", checkout),
                rounding=rounding,
                discount=Discount(label, points, amount) if points or amount else None,
                expected=total,
            )
            for method, applied, received, settled, customer, note, denomination, *flags in self.db.execute(
                "SELECT method, applied, received, settled, customer, note, denomination, restricted, same_form,"
                " gives_change FROM pending_payment WHERE checkout = ? ORDER BY position",
                (checkout,),
            ).fetchall():
                rules = Method(method, denomination, *map(bool, flags))
                payment = Payment(method, applied, received, rules, customer, note)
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
        off = sale.discount
        values = (self.clock(), clerk, off.label if off else "", off.points if off else 0, off.amount if off else 0)
        if parked_id is None:
            parked_id = self.db.execute(
                "INSERT INTO parked_cart (at, clerk, discount_label, discount_points, discount_amount, checkout)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (*values, checkout),
            ).lastrowid
        else:
            changed = self.db.execute(
                "UPDATE parked_cart SET at = ?, clerk = ?, discount_label = ?, discount_points = ?,"
                " discount_amount = ?, resumed = 0 WHERE id = ?",
                (*values, parked_id),
            ).rowcount
            if not changed:
                raise ValueError("that parked basket is no longer there")
            self.db.execute("DELETE FROM parked_line WHERE parked_id = ?", (parked_id,))
        self._put_lines("parked_line", "parked_id", parked_id, sale.lines)
        return int(parked_id)

    def _parked(self, parked_id: int) -> ParkedCart:
        row = self.db.execute(
            "SELECT at, clerk, note, checkout, resumed, discount_label, discount_points, discount_amount"
            " FROM parked_cart WHERE id = ?",
            (parked_id,),
        ).fetchone()
        if not row:
            raise ValueError("that parked basket is no longer there")
        at, clerk, note, checkout, resumed, label, points, amount = row
        lines = tuple(self._lines("parked_line", "parked_id", parked_id))
        discount = Discount(label, points, amount) if points or amount else None
        return ParkedCart(parked_id, at, clerk, lines, discount, note, checkout, bool(resumed))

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
    other = [[b.method, b.amount, b.payment, b.originally] for b in handover.other]
    return json.dumps([handover.cash, other, handover.vouchers, handover.forfeited])


def _handover_from(text: str) -> Handover:
    cash, other, vouchers, forfeited = json.loads(text)
    return Handover(cash, tuple(Back(*entry) for entry in other), vouchers, forfeited)
