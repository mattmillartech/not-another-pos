"""What the screens act on: the catalogue, tax settings, sales and refunds."""

from __future__ import annotations

import logging
import secrets
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from time import time

from sqlcipher3 import dbapi2 as sqlcipher  # type: ignore[import-untyped]

from ..data.database import connect
from ..data.keys import create_key, read_key, recovery_text
from ..data.store import CashDrawerEvent, Handover, PastSale, Quote, Store
from ..domain.access import MAX_WAIT, Person, wait_after
from ..domain.discount import Discount
from ..domain.money import ONE
from ..domain.refunds import CARDS, Method
from ..domain.sale import Product, Sale
from ..domain.scale import WeighSettings
from ..domain.tax import TaxSettings
from .access import Attempt, check

DATABASE = "till.db"
KEY = "till.key"
CODE_QUIET = 8 * 3600  # seconds with no wrong discount code before the count starts again


class SaveFailed(Exception):
    """Nothing was written. The message says why."""


@contextmanager
def _writing() -> Iterator[None]:
    try:
        yield
    except (sqlcipher.Error, OSError, ValueError) as error:
        raise SaveFailed(str(error)) from error


class Till:
    """What the screens act on, kept in an encrypted database.

    `saves` is False for the demo, whose database lives only in memory.
    """

    def __init__(
        self,
        store: Store,
        methods: dict[str, Method],
        saves: bool = True,
        drawer: Callable[[], None] | None = None,
    ) -> None:
        self.store = store
        self.methods = methods
        self.saves = saves
        self._drawer = drawer
        self.tax = store.tax_settings()
        self.weigh = store.weigh_settings()
        self.people = {person.name: person for person in store.people()}
        self.products = {product.key: product for product in store.products()}
        self._stale: set[str] = set()  # products whose last read failed
        self.codes = store.discount_codes()
        self._code_tries = store.code_tries()
        self.custom_passcode = store.custom_amount_passcode()
        self.drawer_passcode_required = store.drawer_passcode_required()
        self.last_drawer_error = ""

    def try_code(self, code: str, now: float) -> tuple[Discount | None, int]:
        """The discount for a typed code, or how many seconds to wait first.

        A right code does not wipe the count of wrong ones, so it cannot be used
        to go on guessing. The count lapses after a quiet spell.
        """
        count, until, last = self._code_tries
        until = min(until, now + MAX_WAIT)  # the clock may have been set back
        if now < until:
            return None, int(until - now) + 1
        discount = self.codes.get(code)
        if discount is None:
            # Quiet is measured from the end of the last wait, so sitting one out does not start afresh.
            count = 1 if now - max(until, last) > CODE_QUIET else count + 1
            self._code_tries = (count, now + wait_after(count), now)
            try:
                self.store.put_code_tries(*self._code_tries)
            except sqlcipher.Error:
                logging.getLogger(__name__).exception("the count of wrong codes was not saved")
        return discount, 0

    def put_code(self, code: str, discount: Discount | None) -> None:
        """Add or change a discount code; None removes it."""
        with _writing():
            if discount:
                self.store.put_discount_code(code, discount)
            else:
                self.store.remove_discount_code(code)
        if discount:
            self.codes[code] = discount
        else:
            self.codes.pop(code, None)

    def _reload(self, keys: Iterable[str] | None = None) -> None:
        """Read products again after a write, refreshing only `keys` when given.

        A failure here is not a failed write: the change is saved, and saying
        otherwise would have the clerk enter it twice.
        """
        if keys is not None:
            # A product whose read failed last time is read again with these.
            wanted = tuple(dict.fromkeys((*self._stale, *keys)))
            if not wanted:
                return
            try:
                for product in self.store.products(wanted):
                    self.products[product.key] = product
                self._stale.clear()
            except sqlcipher.Error:
                self._stale.update(wanted)
                logging.getLogger(__name__).exception("saved, but the products could not be read again")
            return
        try:
            self.products = {product.key: product for product in self.store.products()}
            self._stale.clear()
        except sqlcipher.Error:
            logging.getLogger(__name__).exception("saved, but the products could not be read again")

    def complete(self, checkout: str, clerk: str, sale: Sale) -> int:
        """Record a paid sale and return its receipt number."""
        with _writing():
            number = self.store.save_sale(checkout, clerk, sale)
        counted = [
            line.product.key
            for line in sale.lines
            if line.product.stock is not None
            or ((current := self.products.get(line.product.key)) is not None and current.stock is not None)
        ]
        self._reload(counted)
        return number

    def reverse_payments(
        self, request: str, checkout: str, clerk: str, sale: Sale, voided: frozenset[int], code: str, now: float
    ) -> tuple[Attempt, str]:
        """Record the payments as reversed, then take them off the sale.

        `voided` holds the positions of the card payments that the clerk says were
        voided on the terminal. The admin passcode is checked here, not only on the
        screen. Without the right one nothing is written and nothing leaves the sale.
        """
        cards = {i for i, payment in enumerate(sale.payments) if payment.method in CARDS}
        if cards - voided:
            raise ValueError("void each card charge on the terminal first")
        attempt, problem = self.try_passcode(self.admins(), code, now)
        if attempt.person:
            with _writing():
                self.store.save_reversal(request, checkout, clerk, attempt.person.name, sale)
            sale.reverse_payments()
        return attempt, problem

    def put_product(self, product: Product) -> None:
        with _writing():
            self.store.put_product(product)
        self.products[product.key] = product  # still right if the read below fails
        self._reload((product.key,))

    def receive(self, key: str, units: int) -> None:
        if self.products[key].stock is not None:
            with _writing():
                self.store.move_stock(key, "received", units * ONE)
            self._reload((key,))

    def correct_stock(self, key: str, counted: int) -> None:
        """Set a counted product's stock to what was counted on the shelf."""
        with _writing():
            self.store.correct_stock(key, counted)
        self._reload((key,))

    def set_tax(self, settings: TaxSettings) -> None:
        with _writing():
            self.store.put_tax_settings(settings)
        self.tax = settings

    def set_custom_passcode(self, required: bool) -> None:
        with _writing():
            self.store.put_custom_amount_passcode(required)
        self.custom_passcode = required

    def set_weigh(self, settings: WeighSettings) -> None:
        with _writing():
            self.store.put_weigh_settings(settings)
        self.weigh = settings

    # ----- cash drawer events -----

    def set_drawer_passcode_required(self, required: bool) -> None:
        with _writing():
            self.store.put_drawer_passcode_required(required)
        self.drawer_passcode_required = required

    def _verify_drawer_passcode(self, passcode: str | None, now: float | None) -> None:
        if passcode is None:
            raise SaveFailed("Admin passcode required.")
        admins = self.admins()
        result = check(admins, passcode, time() if now is None else now)
        try:
            self.keep(admins)
        except SaveFailed:
            logging.getLogger(__name__).exception("wrong passcode count was not saved")
        if result.person:
            return
        if result.wait:
            raise SaveFailed(f"Too many wrong tries. Wait {result.wait} seconds.")
        raise SaveFailed("Wrong passcode.")

    def record_drawer_event(
        self,
        kind: str,
        amount_cents: int,
        clerk: str,
        reason: str,
        *,
        passcode: str | None = None,
        authorized: bool = False,
        now: float | None = None,
    ) -> CashDrawerEvent:
        """Verify optional admin passcode, commit the drawer event, then pulse the drawer once."""
        if self.drawer_passcode_required and not authorized:
            self._verify_drawer_passcode(passcode, now)
        with _writing():
            event = self.store.record_drawer_event(kind, amount_cents, clerk, reason)
        self.last_drawer_error = ""
        if self._drawer is not None:
            try:
                self._drawer()
            except Exception as error:
                self.last_drawer_error = str(error)
                logging.getLogger(__name__).exception("drawer event saved, but the drawer pulse failed")
        return event

    def no_sale(
        self,
        clerk: str,
        reason: str,
        *,
        passcode: str | None = None,
        authorized: bool = False,
        now: float | None = None,
    ) -> CashDrawerEvent:
        return self.record_drawer_event(
            "no_sale", 0, clerk, reason, passcode=passcode, authorized=authorized, now=now
        )

    def cash_drop(
        self,
        amount_cents: int,
        clerk: str,
        reason: str,
        *,
        passcode: str | None = None,
        authorized: bool = False,
        now: float | None = None,
    ) -> CashDrawerEvent:
        return self.record_drawer_event(
            "cash_drop", amount_cents, clerk, reason, passcode=passcode, authorized=authorized, now=now
        )

    def float_top_up(
        self,
        amount_cents: int,
        clerk: str,
        reason: str,
        *,
        passcode: str | None = None,
        authorized: bool = False,
        now: float | None = None,
    ) -> CashDrawerEvent:
        return self.record_drawer_event(
            "float_top_up", amount_cents, clerk, reason, passcode=passcode, authorized=authorized, now=now
        )

    def drawer_events(self) -> list[CashDrawerEvent]:
        return self.store.drawer_events()

    def drawer_totals(self) -> tuple[int, int]:
        return self.store.drawer_totals()

    # ----- people -----

    def admins(self) -> list[Person]:
        return [person for person in self.people.values() if person.admin]

    def clerks(self) -> list[str]:
        return [person.name for person in self.people.values() if not person.admin]

    def try_passcode(self, people: list[Person], code: str, now: float) -> tuple[Attempt, str]:
        """Check a passcode and save the count of wrong tries, which must survive a restart.

        Also says what went wrong if that count could not be saved.
        """
        attempt = check(people, code, now)
        try:
            self.keep(people)
        except SaveFailed as error:
            return attempt, f"Not saved: {error}"
        return attempt, ""

    def keep(self, people: Iterable[Person]) -> None:
        """Save changes to these people."""
        changed = list(people)
        with _writing():
            self.store.put_people(changed)
        for person in changed:
            self.people[person.name] = person

    # ----- past sales and refunds -----

    def sale_count(self) -> int:
        return self.store.sale_count()

    def recent_sales(self, limit: int, offset: int) -> list[tuple[int, str, str, int, int]]:
        return self.store.recent_sales(limit, offset)

    def past_sale(self, number: int) -> PastSale:
        return self.store.past_sale(number)

    def quotes(self, number: int, quantities: list[int], cash_step: int, cash_instead: bool) -> list[Quote]:
        return self.store.quotes(number, quantities, cash_step, cash_instead)

    def line_amounts(self, number: int, quantities: list[int]) -> tuple[int, ...]:
        return tuple(self.store.plan(number, quantities).line_amounts)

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
        with _writing():
            handover = self.store.save_refund(
                request, number, clerk, reason, confirmed, restock, cash_step, cash_instead
            )
        if restock:
            try:
                past = self.store.past_sale(number)
            except sqlcipher.Error:
                logging.getLogger(__name__).exception("saved, but the products could not be read again")
            else:
                restocked = [
                    past.keys[pos]
                    for pos in restock
                    if pos < len(past.keys)
                    and confirmed.quantities[pos]
                    and (current := self.products.get(past.keys[pos])) is not None
                    and current.stock is not None
                ]
                self._reload(restocked)
        return handover


def open_demo(
    products: Iterable[Product], tax: TaxSettings, methods: dict[str, Method], people: Iterable[Person]
) -> Till:
    """A till whose database is in memory and is gone when it closes."""
    store = Store(connect(Path(":memory:"), secrets.token_bytes(32)))
    store.initialise(products, tax)
    store.put_people(people)
    return Till(store, methods, saves=False)


def open_trial(
    folder: Path,
    products: Iterable[Product],
    tax: TaxSettings,
    methods: dict[str, Method],
    show_recovery: Callable[[str], None],
    people: Iterable[Person] = (),
) -> Till:
    """Open the trial database in `folder`, filling a new one with sample products.

    `show_recovery` is given the recovery key before anything is filled, and
    again on each start until the first setup has finished.
    """
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    key_file, database = folder / KEY, folder / DATABASE
    if key_file.exists():
        if not database.exists():
            # Never start a second, empty ledger beside an old key.
            raise FileNotFoundError(f"{database} is missing. Restore it, or remove {KEY} to start a new trial.")
        key = read_key(key_file)
    elif database.exists():
        raise FileNotFoundError(f"{database} has no key file beside it. Restore {KEY} from the recovery key.")
    else:
        key = create_key(key_file)
        database.touch(mode=0o600)
    store = Store(connect(database, key))
    if not store.initialised():
        show_recovery(recovery_text(key))
        store.initialise(products, tax)
    if not store.people():  # also a database from before there were passcodes
        store.put_people(people)
    return Till(store, methods)
