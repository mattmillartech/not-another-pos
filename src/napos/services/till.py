"""What the screens act on: the catalogue, tax settings, sales and refunds."""

from __future__ import annotations

import errno
import json
import logging
import os
import re
import secrets
import threading
import weakref
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass, replace
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from time import monotonic
from uuid import uuid4

from sqlcipher3 import dbapi2 as sqlcipher  # type: ignore[import-untyped]

from .. import demo
from ..data.database import clear_partials, close_database, connect
from ..data.keys import create_key, read_key, recovery_text, sync_folder
from ..data.lock import CHECKING, OPEN, FolderLock, TillInUse, marked
from ..data.permissions import is_link, try_to_restrict
from ..data.store import (
    CashDrawerEvent,
    CatalogDecision,
    DayClose,
    DayTotals,
    DrawerCount,
    Handover,
    PastSale,
    Quote,
    SaleListContext,
    SavedReceipt,
    SavedRefundReceipt,
    Store,
    check_drawer_event,
)
from ..devices.base import DeviceError, Patience
from ..devices.drawer import CashDrawer, PrinterDrawer
from ..domain.access import MAX_WAIT, NAME_LENGTH, Person, tidy_name, usable, wait_after
from ..domain.branding import BrandingSettings
from ..domain.catalog_csv import MAX_PRICE
from ..domain.devices import DeviceSettings
from ..domain.discount import STAFF, Discount
from ..domain.methods import MAX_ACTIVE, OtherMethod
from ..domain.money import currency_spec, money, set_active_currency
from ..domain.refunds import CARDS, Method, SaleFilter
from ..domain.sale import ParkedCart, PendingCheckout, Product, Sale, StockMovement, supplier_problem
from ..domain.scale import WeighSettings
from ..domain.shop import ShopProfile
from ..domain.stored_value import CardSummary, StoredValueCard, StoredValueEntry
from ..domain.tax import NO_TAX, TaxSettings
from .access import Attempt, check, hash_passcode
from .backups import Backups

DATABASE = "till.db"
KEY = "till.key"
RESTORING = "till.restoring"  # a folder, there while a restore is not finished
DRAWER_WAIT = 1.0  # seconds the screen may stand still for a drawer that does not answer
CODE_QUIET = 8 * 3600  # seconds with no wrong discount code before the count starts again


class SaveFailed(Exception):
    """Nothing was written. The message says why."""


@dataclass(frozen=True)
class Resumed:
    """A parked basket taken back to the sale screen."""

    cart: ParkedCart
    held: ParkedCart | None  # the basket that was on screen, now parked
    gone: tuple[str, ...]  # code discounts no longer valid on this basket
    staff_discounts_cleared: bool = False


def _plain_save_error(error: Exception) -> str:
    """Turn a raw database or OS error into plain recovery guidance for the clerk."""
    text = str(error)
    detail = text.lower()
    if (isinstance(error, OSError) and error.errno == errno.ENOSPC) or any(
        hint in detail for hint in ("disk full", "disk is full", "no space left", "enospc")
    ):
        return "The disk is full. Free some space and try again."
    if any(hint in detail for hint in ("locked", "busy")):
        return "The database is busy. Wait a moment and try again."
    if (
        isinstance(error, PermissionError)
        or (isinstance(error, OSError) and error.errno in (errno.EACCES, errno.EPERM, errno.EROFS))
        or any(hint in detail for hint in ("readonly", "read-only", "permission denied", "access is denied"))
    ):
        return "Cannot write to the till folder. Check permissions and try again."
    if isinstance(error, ValueError) and text:
        return text
    if isinstance(error, sqlcipher.IntegrityError) and text and "constraint failed" not in detail:
        return text
    return "Could not save to the till database. Try again."


@contextmanager
def writing() -> Iterator[None]:
    """Turn whatever stops a write into SaveFailed."""
    try:
        yield
    except (sqlcipher.Error, OSError, ValueError) as error:
        logging.getLogger(__name__).exception("database write failed")
        raise SaveFailed(_plain_save_error(error)) from error


_active_till_lock = threading.Lock()
_active_till: weakref.ref[Till] | None = None


class Till:
    """What the screens act on, kept in an encrypted database.

    `saves` is False for the demo, whose database lives only in memory.
    """

    def __init__(
        self,
        store: Store,
        saves: bool = True,
        drawer: CashDrawer | None = None,
        recovery_key: str = "",
        lock: FolderLock | None = None,
        agent_dir: Path | None = None,
        backups: Backups | None = None,
    ) -> None:
        global _active_till
        self._closed = False
        with _active_till_lock:
            existing = _active_till() if _active_till is not None else None
            if existing is not None and not existing._closed:
                raise RuntimeError(
                    "only one open Till instance is allowed per process; close the existing till before opening another"
                )
            _active_till = weakref.ref(self)
        try:
            self._init_state(store, saves, drawer, recovery_key, lock, agent_dir, backups)
        except BaseException:
            self._release_active_till()
            raise

    def _release_active_till(self) -> None:
        global _active_till
        self._closed = True
        with _active_till_lock:
            if _active_till is not None and _active_till() is self:
                _active_till = None

    def _init_state(
        self,
        store: Store,
        saves: bool,
        drawer: CashDrawer | None,
        recovery_key: str,
        lock: FolderLock | None,
        agent_dir: Path | None,
        backups: Backups | None,
    ) -> None:
        self.store = store
        self.backups = backups  # None where nothing is saved
        self.agent_dir = agent_dir
        self._lock = lock  # held for as long as the till is open
        self.others = {method.key: method for method in store.methods()}  # those switched off too
        self.saves = saves
        self._drawer = drawer  # opens the cash drawer; None when the till cannot
        self.drawer_simulated = drawer is not None and drawer.status().simulated
        self._drawer_call = Patience("drawer", DRAWER_WAIT)
        self._pulse_hook: Callable[[Callable[[], str]], None] | None = None
        self._opened_for = 0  # the last sale the drawer was opened for
        self._opened_refund = ""  # and the last refund
        self.recovery_key = recovery_key  # only until the first setup is finished
        self.tax = store.tax_settings()
        self.weigh = store.weigh_settings()
        self.devices = store.device_settings()
        self.shop_profile = store.shop_profile()
        set_active_currency(self.shop_profile.currency_code)
        self.branding = store.branding()
        self._sync_local_logo(self.branding.logo_png)
        self.people = {person.name: person for person in store.people()}
        self.products = {product.key: product for product in store.products()}
        self.catalog_revisions = {key: uuid4().hex for key in self.products}
        self._stale: set[str] = set()  # products whose last read failed
        self.switched_off: list[str] = []  # methods just switched off, for the screen to say so
        self.auto_off: set[str] = set()  # those of them the owner has not changed since
        self.codes = store.discount_codes()
        self._code_tries = store.code_tries()
        self._code_tries_monotonic: tuple[int, float, float] | None = None
        self.custom_passcode = store.custom_amount_passcode()
        self.staff_discount_limit = store.staff_discount_limit()
        self.clerk_payout_limit = int(store.setting("payouts.clerk_limit") or 0)  # cents; 0: admins only
        self.clerk_daily_limit = int(store.setting("payouts.clerk_daily") or 0)  # cents; 0: no daily limit
        self.drawer_passcode = store.drawer_passcode()
        self._day = store.day_totals()
        self._day_stale = False  # something may have been saved since it was read
        # The checkout that was being paid when the till stopped, until it is back on screen.
        # Only one is ever on screen, so there is at most one; any other waits for the next start.
        self.pending: PendingCheckout | None = next(iter(store.pending_checkouts()), None)
        paying = self.pending.parked_id if self.pending else None
        # all but the one on the sale screen, or in the unfinished checkout
        self.parked = [cart for cart in store.parked_carts() if cart.id != paying]

    def close(self, *, before_unlock: Callable[[], None] | None = None) -> None:
        """Close the database and let another copy of the till open its folder."""
        try:
            close_database(self.store.db)
        finally:
            try:
                if before_unlock:
                    before_unlock()
            finally:
                try:
                    if self._lock:
                        self._lock.release()
                finally:
                    self._release_active_till()

    @contextmanager
    def open_readonly_store(self) -> Iterator[Store]:
        """Open a short-lived read-only Store for off-thread readers on a file-backed till."""
        if self.backups is None:
            raise RuntimeError("in-memory till has no file database to open read-only")
        with self.backups.open_readonly_store() as store:
            yield store

    @property
    def needs_setup(self) -> bool:
        """Whether the owner has yet to write down the recovery key and choose the admin passcode."""
        return bool(self.recovery_key)

    def complete_setup(self, code: str, shop: ShopProfile | None = None, *, hashed: str | None = None) -> None:
        """Save the first admin passcode, optional shop profile, and that the recovery key is written down."""
        if not self.needs_setup:
            raise ValueError("the first setup is finished")
        if not usable(code):
            raise ValueError("Use 4 to 8 digits.")
        clean_shop: ShopProfile | None = None
        if shop is not None:
            shop.check()
            clean_shop = shop.normalized()
        admins = self.admins()
        if not admins:
            raise ValueError("there is no admin account to configure")
        admin = replace(admins[0], passcode=hashed or hash_passcode(code), failures=0, locked_until=0.0)
        with writing():
            self.store.finish_setup(admin, clean_shop)
        self.people[admin.name] = admin
        if clean_shop is not None:
            self.shop_profile = clean_shop
            set_active_currency(clean_shop.currency_code)
        self.recovery_key = ""

    # ----- ways of paying the owner sets up -----

    @property
    def methods(self) -> dict[str, Method]:
        """The rules of those in use, for a sale to take payments with."""
        return {key: method.rules for key, method in self.others.items() if method.active}

    @property
    def for_marked(self) -> dict[str, str]:
        """The names of those that pay only for the products marked for them."""
        return {key: method.name for key, method in self.others.items() if method.restricted and method.active}

    @property
    def markable(self) -> dict[str, str]:
        """`for_marked`, and those switched off for having no products, so a slip can be undone."""
        return {
            key: method.name
            for key, method in self.others.items()
            if method.restricted and (method.active or key in self.auto_off)
        }

    def switch_back_on(self, key: str) -> str:
        """Put a method that was switched off for having no products back in use, once it has one.

        Returns its name, or "" if there was nothing to do.
        """
        if key not in self.auto_off or key not in self._marked_methods():
            return ""
        method = replace(self.others[key], active=True)
        self.put_method(method)
        return method.name

    def method_name(self, method: str) -> str:
        """What a way of paying is called now. Records keep its key, so a new name covers the old ones too."""
        other = self.others.get(method)
        return other.name if other else method

    def put_method(self, method: OtherMethod) -> None:
        """Add a way of paying (with a key of its own) or change one. Past payments keep their rules."""
        same = [o for o in self.others.values() if o.name.casefold() == method.name.casefold() and o.key != method.key]
        if same:
            raise ValueError(f"There is already a method called {same[0].name}.")
        others = {**self.others, method.key: method}
        if method.active and sum(other.active for other in others.values()) > MAX_ACTIVE:
            raise ValueError(f"At most {MAX_ACTIVE} can be in use. Switch another one off first.")
        method.check()
        with writing():
            self.store.put_method(method)
        self.others = others
        self.auto_off.discard(method.key)

    # ----- checkouts that have taken money -----

    def save_pending(self, checkout: str, clerk: str, sale: Sale, active: int | None = None) -> None:
        """Keep the payments of the sale on screen, so that a crash cannot lose them."""
        with writing():
            self.store.save_pending(checkout, clerk, sale, active)

    def restore_pending(self) -> PendingCheckout:
        """Hand over the unfinished checkout. What is saved of it stays until its sale is saved or reversed."""
        pending = self.pending
        if pending is None:
            raise ValueError("there is no unfinished checkout")
        sale = pending.sale
        sale.tax, sale.methods = self.tax, self.methods
        for line in sale.lines:
            product = self.products.get(line.product.key)
            if product is not None and not line.custom:
                line.product = replace(line.product, stock=product.stock, hidden=product.hidden)
        self.pending = None
        return pending

    # ----- parked carts -----

    def park(self, clerk: str, sale: Sale, checkout: str, active: int | None = None) -> ParkedCart:
        """Set an unpaid basket aside. `active` is the parked cart it was resumed from, if any."""
        with writing():
            cart = self.store.park_cart(clerk, sale, checkout, active)
        self.parked = [cart, *self.parked]
        return cart

    def parked_cart(self, parked_id: int) -> ParkedCart:
        for cart in self.parked:
            if cart.id == parked_id:
                return cart
        raise ValueError("that parked basket is no longer there")

    def admin_reason(self, owner: str, clerk: str, sale: Sale) -> str:
        """What an admin allowed the owner of a basket, and must allow again before another clerk sells it."""
        if owner == clerk:
            return ""
        if sale.admin_allowed:
            return "a discount"
        if sale.tax_exempt or any(line.tax_exempt for line in sale.lines):
            return "a tax exemption"
        return "a custom amount" if self.custom_passcode and any(line.custom for line in sale.lines) else ""

    def resume_needs_admin(self, parked_id: int, clerk: str) -> str:
        """Why resuming this basket needs the admin passcode, or nothing when it does not."""
        cart = self.parked_cart(parked_id)
        return self.admin_reason(cart.clerk, clerk, cart.sale)

    def resume(
        self,
        parked_id: int,
        clerk: str,
        current: tuple[Sale, str, int | None] | None = None,
        code: str = "",
        now: float = 0.0,
        *,
        verified: tuple[Attempt, str] | None = None,
    ) -> tuple[Resumed | None, Attempt, str]:
        """Take a parked basket back, parking the one on screen (`current`) in the same step.

        The admin passcode is checked here when it is needed. Without the right one
        nothing changes. The saved basket stays, marked as resumed, until its sale is
        saved, held again or cleared, so a crash cannot lose it.
        """
        attempt, problem, by = Attempt(), "", ""
        if self.resume_needs_admin(parked_id, clerk):
            attempt, problem = verified if verified is not None else self.try_passcode(self.admins(), code, now)
            if attempt.person is None:
                return None, attempt, problem
            by = attempt.person.name
        with writing():
            cart, held = self.store.resume_cart(parked_id, (clerk, *current) if current else None)
        rest = [other for other in self.parked if other.id != parked_id]
        self.parked = [held, *rest] if held else rest
        cart, gone = cart.checked(self.codes, by)
        sale = cart.sale
        staff_discounts_cleared = sale.clear_excess_staff_discounts(self.staff_discount_limit_for_sale(sale))
        if staff_discounts_cleared:
            cart = replace(cart, lines=tuple(sale.lines), discount=sale.discount)
        return Resumed(cart, held, tuple(gone), staff_discounts_cleared), attempt, problem

    def discard_parked(self, parked_id: int) -> None:
        with writing():
            self.store.discard_parked_cart(parked_id)
        self.parked = [cart for cart in self.parked if cart.id != parked_id]

    def set_parked_note(self, parked_id: int, note: str) -> None:
        clean = " ".join(note.split())
        with writing():
            self.store.update_parked_note(parked_id, clean)
        self.parked = [replace(cart, note=clean) if cart.id == parked_id else cart for cart in self.parked]

    def _anchor_code_tries(self, now: float, wall_now: float) -> tuple[int, float, float]:
        """Anchor persisted wall-clock discount code lockout state onto monotonic time."""
        count, wall_until, wall_last = self._code_tries
        if count == 0:
            return 0, 0.0, 0.0
        if wall_until > wall_last and wall_until > wall_now:
            mono_until = now + min(wall_until - wall_now, float(MAX_WAIT))
        elif wall_until <= wall_now:
            mono_until = now - (wall_now - wall_until)
        else:
            mono_until = now
        mono_last = now - max(wall_now - wall_last, 0.0)
        return count, mono_until, mono_last

    def try_code(self, code: str, now: float, wall_now: float | None = None) -> tuple[Discount | None, int]:
        """The discount for a typed code, or how many seconds to wait first.

        A right code does not wipe the count of wrong ones, so it cannot be used
        to go on guessing. The count lapses after a quiet spell.
        """
        if wall_now is None:
            count, until, last = self._code_tries
        else:
            if self._code_tries_monotonic is None:
                self._code_tries_monotonic = self._anchor_code_tries(now, wall_now)
            count, until, last = self._code_tries_monotonic
        until = min(until, now + MAX_WAIT)  # the clock may have been set back
        if now < until:
            return None, int(until - now) + 1
        discount = self.codes.get(code)
        if discount is None:
            # Quiet is measured from the end of the last wait, so sitting one out does not start afresh.
            count = 1 if now - max(until, last) > CODE_QUIET else count + 1
            wait = wait_after(count)
            if wall_now is None:
                self._code_tries = (count, now + wait, now)
            else:
                self._code_tries_monotonic = (count, now + wait, now)
                self._code_tries = (count, wall_now + wait, wall_now)
            try:
                self.store.put_code_tries(*self._code_tries)
            except sqlcipher.Error:
                logging.getLogger(__name__).exception("the count of wrong codes was not saved")
        return discount, 0

    def put_code(self, code: str, discount: Discount | None) -> None:
        """Add or change a discount code; None removes it."""
        with writing():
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

    def complete(self, checkout: str, clerk: str, sale: Sale, active: int | None = None) -> int:
        """Record a paid sale and return its receipt number. `active` is the parked cart it came from."""
        with writing():
            number = self.store.save_sale(checkout, clerk, sale, active)
        self._day_stale = True
        counted = [
            line.product.key
            for line in sale.lines
            if line.product.stock is not None
            or ((current := self.products.get(line.product.key)) is not None and current.stock is not None)
        ]
        self._reload(counted)
        return number

    def reverse_payments(
        self,
        request: str,
        checkout: str,
        clerk: str,
        sale: Sale,
        voided: frozenset[int],
        code: str,
        now: float,
        *,
        verified: tuple[Attempt, str] | None = None,
    ) -> tuple[Attempt, str]:
        """Record the payments as reversed, then take them off the sale.

        `voided` holds the positions of the card payments that the clerk says were
        voided on the terminal. The admin passcode is checked here, not only on the
        screen. Without the right one nothing is written and nothing leaves the sale.
        """
        cards = {i for i, payment in enumerate(sale.payments) if payment.method in CARDS}
        if cards - voided:
            raise ValueError("void each card charge on the terminal first")
        attempt, problem = verified if verified is not None else self.try_passcode(self.admins(), code, now)
        if attempt.person:
            cash = any(payment.cash for payment in sale.payments)
            with writing():
                self.store.save_reversal(request, checkout, clerk, attempt.person.name, sale)
            self._day_stale = True
            sale.reverse_payments()
            if problem:
                problem = f"Passcode attempt count not saved. {problem.removeprefix('Not saved: ')}"
            if cash:
                drawer_problem = self._pulse(include_details=not problem)
                problem = "\n".join(filter(None, (drawer_problem, problem)))
        return attempt, problem

    def _marked_methods(self) -> set[str]:
        return {key for product in self.products.values() for key in product.eligible}

    def _switch_off_unmarked(self, before: set[str]) -> None:
        """A method for marked products that has just lost its last one can pay for nothing."""
        for key in before - self._marked_methods():
            method = self.others.get(key)
            if method is not None and method.restricted and method.active:
                try:
                    self.put_method(replace(method, active=False))
                except SaveFailed:  # the products are saved, and saying otherwise would be wrong
                    continue
                self.auto_off.add(key)
                self.switched_off.append(method.name)

    def put_product(self, product: Product, *, actor: str = "", proposal: CatalogDecision | None = None) -> None:
        before = self._marked_methods()
        with writing():
            self.store.put_product(product, actor=actor, proposal=proposal)
        self.catalog_revisions[product.key] = uuid4().hex
        self.products[product.key] = product  # still right if the read below fails
        self._reload((product.key,))
        self._switch_off_unmarked(before)

    def set_eligible(self, keys: Iterable[str], method: str, marked: bool) -> None:
        """Mark or unmark these products for a restricted payment method, all or none."""
        changed: list[Product] = []
        for key in keys:
            product = self.products.get(key)
            if product is None:
                continue
            eligible = product.eligible | {method} if marked else product.eligible - {method}
            if eligible != product.eligible:
                changed.append(replace(product, eligible=eligible))
        if not changed:
            return
        before = self._marked_methods()
        with writing():
            self.store.import_products(changed)
        for product in changed:
            self.catalog_revisions[product.key] = uuid4().hex  # a proposal made before this is out of date
            self.products[product.key] = product  # still right if the read below fails
        self._reload(tuple(product.key for product in changed))
        self._switch_off_unmarked(before)

    def set_group(self, keys: Iterable[str], group: str) -> None:
        """Put these products in the group, or in none when it is blank, all or none."""
        changed = [
            replace(product, group_name=group)
            for product in (self.products.get(key) for key in keys)
            if product is not None and product.group_name != group
        ]
        if not changed:
            return
        with writing():
            self.store.import_products(changed)
        for product in changed:
            self.catalog_revisions[product.key] = uuid4().hex  # a proposal made before this is out of date
            self.products[product.key] = product  # still right if the read below fails
        self._reload(tuple(product.key for product in changed))

    def bulk_update_products(
        self,
        keys: Iterable[str],
        *,
        category: str | None = None,
        tax: str | None = None,
        supplier: str | None = None,
        hidden: bool | None = None,
        price_percent: float | Decimal | None = None,
        price_delta_cents: int | None = None,
        actor: str = "",
    ) -> int:
        """Update selected products atomically, validating every field and price before writing."""
        if price_percent is not None and price_delta_cents is not None:
            raise ValueError("Choose either a percentage or a fixed price adjustment.")
        clean_category: str | None = None
        if category is not None:
            clean_category = " ".join(category.split())
            if not clean_category:
                raise ValueError("Category cannot be blank.")
            if clean_category.casefold() == "favourites":
                raise ValueError("Favourites is the till's own tab. Choose another name.")
        if tax is not None:
            valid_tax = {"", NO_TAX, *(rate.key for rate in self.tax.rates)}
            if tax not in valid_tax:
                raise ValueError(f"There is no tax rate called {tax!r}.")
        clean_supplier: str | None = None
        if supplier is not None:
            clean_supplier = " ".join(supplier.split())
            if problem := supplier_problem(clean_supplier):
                raise ValueError(problem)
        percent_factor: Decimal | None = None
        if price_percent is not None:
            percent_factor = (Decimal(100) + Decimal(str(price_percent))) / Decimal(100)

        selected = [product for key in dict.fromkeys(keys) if (product := self.products.get(key)) is not None]
        if not selected:
            return 0

        changed: list[Product] = []
        for product in selected:
            new_price = product.price
            if percent_factor is not None:
                new_price = int((Decimal(product.price) * percent_factor).quantize(Decimal(1), rounding=ROUND_HALF_UP))
            elif price_delta_cents is not None:
                new_price = product.price + price_delta_cents
            if new_price > MAX_PRICE and (percent_factor is not None or price_delta_cents is not None):
                raise ValueError(f"{product.display_name} would exceed {money(MAX_PRICE)}.")
            if (percent_factor is not None or price_delta_cents is not None) and new_price <= 0:
                raise ValueError(
                    f"{product.display_name} would drop to {money(new_price)}. Prices must stay above {money(0)}."
                )
            updated = replace(
                product,
                category=product.category if clean_category is None else clean_category,
                tax=product.tax if tax is None else tax,
                supplier=product.supplier if clean_supplier is None else clean_supplier,
                hidden=product.hidden if hidden is None else bool(hidden),
                price=new_price,
            )
            if updated != product:
                changed.append(updated)

        if not changed:
            return 0

        before = self._marked_methods()
        with writing():
            self.store.bulk_update_products(changed, actor=actor)
        for product in changed:
            self.catalog_revisions[product.key] = uuid4().hex
            self.products[product.key] = product  # still right if the read below fails
        self._reload(tuple(product.key for product in changed))
        self._switch_off_unmarked(before)
        return len(changed)

    def import_products(
        self, products: Iterable[Product], counts: Mapping[str, int] | None = None, *, add_only: bool = False
    ) -> tuple[int, int]:
        """Add or change products, all or none. `counts` corrects the stock of products already counted."""
        batch = list(products)
        before = self._marked_methods()
        with writing():
            result = self.store.import_products(batch, counts, add_only=add_only)
        for product in batch:
            self.catalog_revisions[product.key] = uuid4().hex
            self.products[product.key] = product  # still right if the read below fails
        self._reload()
        self._switch_off_unmarked(before)
        return result

    def receive_stock(self, key: str, quantity: int, note: str = "") -> None:
        """Add what was delivered of a counted product, in thousandths."""
        if quantity <= 0:
            raise ValueError("received quantity must be above zero")
        if self.products[key].stock is not None:
            with writing():
                self.store.move_stock(key, "received", quantity, note)
            self._reload((key,))

    def correct_stock(self, key: str, counted: int, reason: str) -> None:
        """Set a counted product's stock to what was counted on the shelf."""
        with writing():
            self.store.correct_stock(key, counted, reason)
        self._reload((key,))

    def stock_history(self, key: str, *, limit: int = 50, offset: int = 0) -> tuple[list[StockMovement], int]:
        """Paged stock movements for a product, newest first, with running balances."""
        return self.store.stock_history(key, limit=limit, offset=offset)

    def set_tax(self, settings: TaxSettings) -> None:
        with writing():
            self.store.put_tax_settings(settings)
        self.tax = settings

    def set_staff_discount_limit(self, limit: int) -> None:
        with writing():
            self.store.put_staff_discount_limit(limit)
        self.staff_discount_limit = limit

    def set_clerk_payout_limit(self, cents: int) -> None:
        with writing():
            self.store.put_setting("payouts.clerk_limit", str(cents))
        self.clerk_payout_limit = cents

    def set_clerk_daily_limit(self, cents: int) -> None:
        with writing():
            self.store.put_setting("payouts.clerk_daily", str(cents))
        self.clerk_daily_limit = cents

    def own_clerk_limits(self, name: str) -> tuple[int, int] | None:
        """This clerk's own (per payout, per day) limits, or None while they have everyone's."""
        own = json.loads(self.store.setting("payouts.clerk_own") or "{}").get(name)
        return (int(own[0]), int(own[1])) if own else None

    def clerk_limits(self, name: str) -> tuple[int, int]:
        """What applies to this clerk: (per payout, per day) in cents."""
        return self.own_clerk_limits(name) or (self.clerk_payout_limit, self.clerk_daily_limit)

    def set_own_clerk_limits(self, name: str, limits: tuple[int, int] | None) -> None:
        """Give one clerk their own limits, or with None put them back on everyone's."""
        own = json.loads(self.store.setting("payouts.clerk_own") or "{}")
        if limits is None:
            own.pop(name, None)
        else:
            own[name] = list(limits)
        with writing():
            self.store.put_setting("payouts.clerk_own", json.dumps(own))

    def own_staff_discount_limit(self, name: str) -> int | None:
        """This clerk's own staff discount limit in percent points, or None for everyone's."""
        own = json.loads(self.store.setting("staff_discount.own") or "{}").get(name)
        return int(own) if own is not None else None

    def staff_discount_limit_for(self, name: str) -> int:
        """The staff discount limit that applies to this clerk."""
        own = self.own_staff_discount_limit(name)
        return own if own is not None else self.staff_discount_limit

    def set_own_staff_discount_limit(self, name: str, limit: int | None) -> None:
        """Give one clerk their own staff discount limit, or with None everyone's."""
        if limit is not None and not 0 <= limit <= 10000:
            raise ValueError("the staff discount limit must be from 0 to 100 percent")
        own = json.loads(self.store.setting("staff_discount.own") or "{}")
        if limit is None:
            own.pop(name, None)
        else:
            own[name] = limit
        with writing():
            self.store.put_setting("staff_discount.own", json.dumps(own))

    def staff_discount_limit_for_sale(self, sale: Sale) -> int:
        """The widest staff limit covering the clerks named in a sale's discount labels."""
        return self.store.staff.staff_discount_limit_for_labels(sale.staff_discount_labels())

    def clerk_can_refund(self, name: str) -> bool:
        """Whether this clerk may open Sales & refunds and refund without an admin."""
        return name in json.loads(self.store.setting("refunds.clerk_allow") or "[]")

    def set_clerk_can_refund(self, name: str, allowed: bool) -> None:
        names = json.loads(self.store.setting("refunds.clerk_allow") or "[]")
        names = [one for one in names if one != name] + ([name] if allowed else [])
        with writing():
            self.store.put_setting("refunds.clerk_allow", json.dumps(names))

    def set_custom_passcode(self, required: bool) -> None:
        with writing():
            self.store.put_custom_amount_passcode(required)
        self.custom_passcode = required

    @property
    def cash_step(self) -> int:
        return self.shop_profile.cash_step

    @property
    def invoice_default_terms(self) -> str:
        return self.store.invoice_default_terms()

    def set_invoice_default_terms(self, term: str) -> None:
        with writing():
            self.store.put_invoice_default_terms(term)

    def set_weigh(self, settings: WeighSettings) -> None:
        with writing():
            self.store.put_weigh_settings(settings)
        self.weigh = settings

    def set_devices(self, settings: DeviceSettings) -> None:
        with writing():
            self.store.put_device_settings(settings)
        self.devices = settings

    @property
    def currency_precision_locked(self) -> bool:
        """Whether decimal-place changes are locked because products or monetary records already exist."""
        return not self.needs_setup and self.store.has_sales_or_products()

    @property
    def currency_switch_blocked_reason(self) -> str:
        """Reason why changing currency is currently blocked (open-day activity, float, stored-value balances, or unpaid invoices), or ''."""
        if self.needs_setup:
            return ""
        return self.store.open_day_currency_switch_block()

    def shop_profile_revision(self) -> str:
        """Deterministic 32-hex revision token covering every field on the current shop profile."""
        import hashlib
        from dataclasses import asdict

        payload = json.dumps(
            asdict(self.shop_profile),
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()[:32]

    def product_revision(self, key: str) -> str:
        """Deterministic 32-hex revision token for a product, stable across restarts."""
        import hashlib
        import json

        product = self.products.get(key)
        if product is None:
            return ""
        payload = json.dumps(
            {
                "key": product.key,
                "name": product.name,
                "price": product.price,
                "category": product.category,
                "weighed": product.weighed,
                "unit": product.unit,
                "barcode": product.barcode,
                "code": product.code,
                "hidden": product.hidden,
                "size_label": product.size_label,
                "group_name": product.group_name,
                "pack_name": product.pack_name,
                "pack_size": product.pack_size,
                "pack_price": product.pack_price,
                "decimals": product.decimals,
                "picture": hashlib.sha256(product.picture).hexdigest() if product.picture else "",
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()[:32]

    def set_shop_profile(
        self,
        profile: ShopProfile,
        *,
        actor: str = "",
        proposal: CatalogDecision | None = None,
    ) -> None:
        profile.check()
        clean = profile.normalized()
        current_spec = currency_spec(self.shop_profile.currency_code)
        target_spec = currency_spec(clean.currency_code)
        if target_spec.decimals != current_spec.decimals and self.currency_precision_locked:
            raise ValueError(
                "Switching between 0-decimal and 2-decimal currencies is locked after products or monetary records exist. "
                "Start a new till database to change decimal places."
            )
        if clean.currency_code != self.shop_profile.currency_code and (reason := self.currency_switch_blocked_reason):
            raise ValueError(reason)
        with writing():
            if actor or proposal is not None:
                self.store.put_shop_profile(clean, actor=actor, proposal=proposal)
            else:
                self.store.put_shop_profile(clean)
        self.shop_profile = clean
        set_active_currency(clean.currency_code)

    @property
    def branding_logo_path(self) -> Path | None:
        """Local path under the till's data directory where the merchant logo PNG is stored."""
        if self.backups is None:
            return None
        return self.backups.till_folder / "branding" / "logo.png"

    def _sync_local_logo(self, logo_png: bytes) -> bool:
        """Keep `<till_folder>/branding/logo.png` aligned with the persisted branding configuration.

        Returns True when the local sidecar matches `logo_png` (or no disk folder exists),
        and False when filesystem sync fails and remains pending.
        """
        target = self.branding_logo_path
        if target is None:
            return True
        temp: Path | None = None
        try:
            folder = target.parent
            if not logo_png:
                if target.exists() or is_link(target):
                    target.unlink(missing_ok=True)
                    if folder.is_dir() and not is_link(folder):
                        sync_folder(folder)
                return not target.exists() and not is_link(target)
            if is_link(folder):
                return False
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            if is_link(folder):
                return False
            try_to_restrict(folder)
            if target.is_file() and not is_link(target) and target.read_bytes() == logo_png:
                return True
            temp = target.with_name(f".logo-{uuid4().hex}.tmp")
            temp.write_bytes(logo_png)
            with temp.open("rb+") as handle:
                os.fsync(handle.fileno())
            try_to_restrict(temp)
            temp.replace(target)
            temp = None
            sync_folder(folder)
            return target.is_file() and not is_link(target) and target.read_bytes() == logo_png
        except OSError:
            if temp is not None:
                with suppress(OSError):
                    temp.unlink(missing_ok=True)
            logging.getLogger(__name__).warning("could not mirror branding logo to %s", target)
            return False

    def set_branding(self, settings: BrandingSettings) -> None:
        settings.check()
        clean = settings.normalized()
        with writing():
            self.store.put_branding(clean)
        self.branding = clean
        self._sync_local_logo(clean.logo_png)

    # ----- cash drawer -----

    def use_drawer(self, drawer: CashDrawer | None) -> None:
        """The drawer from now on, after the hardware was set up again."""
        self._drawer = drawer
        self.drawer_simulated = drawer is not None and drawer.status().simulated
        self._drawer_call = Patience("drawer", DRAWER_WAIT)

    @property
    def has_drawer(self) -> bool:
        """Whether the till has a drawer to open, unplugged or not. One that fails to open says so itself."""
        return self._drawer is not None

    @contextmanager
    def defer_drawer(self, schedule: Callable[[Callable[[], str]], None]) -> Iterator[None]:
        """Collect hardware drawer pulses for the caller to run off-thread instead of blocking here."""
        previous = self._pulse_hook
        self._pulse_hook = schedule
        try:
            yield
        finally:
            self._pulse_hook = previous

    def _pulse(self, *, include_details: bool = True) -> str:
        """Open the drawer once and say what went wrong. The caller has saved the reason first."""
        drawer = self._drawer
        if drawer is None:
            return ""
        call = self._drawer_call
        if self._pulse_hook is not None:
            self._pulse_hook(lambda: self._pulse_now(drawer, call, include_details=include_details))
            return ""
        return self._pulse_now(drawer, call, include_details=include_details)

    @staticmethod
    def _pulse_now(drawer: CashDrawer, call: Patience, *, include_details: bool = True) -> str:
        """Send one hardware pulse to `drawer` synchronously and return any failure message."""
        deadline = monotonic() + DRAWER_WAIT
        try:
            if isinstance(drawer, PrinterDrawer):
                call.call(lambda: drawer.open(deadline=deadline), deadline=deadline)
            else:
                call.call(drawer.open, deadline=deadline)
        except Exception as error:  # noqa: BLE001 - the record stands, whatever the hardware does
            code = error.code if isinstance(error, DeviceError) else type(error).__name__
            logging.getLogger(__name__).warning("drawer pulse error: %s", code)
            if isinstance(drawer, PrinterDrawer) and code in (
                "timeout",
                "busy",
                "printer_status_unknown",
                "printer_cancel_unconfirmed",
            ):
                message = "Drawer pulse unconfirmed. Check queue before using key."
            else:
                message = "The drawer did not open, so use its key."
            return f"{message} ({error})" if include_details else message
        return ""

    def saved(self, keys: Iterable[str] = (), cash: bool = False) -> str:
        """Take in what another service has just saved: the day, and these products' counts.

        Opens the drawer once when cash moves, and says what went wrong with that, if anything.
        """
        self._day_stale = True
        self._reload(tuple(keys))
        return self._pulse() if cash else ""

    def open_for_sale(self, number: int) -> str:
        """Open the drawer once for a saved sale that took cash. Says what went wrong, if anything."""
        if self._drawer is None or number <= self._opened_for:
            return ""
        try:
            if not self.store.took_cash(number):
                return ""
        except sqlcipher.Error:
            logging.getLogger(__name__).exception("the sale could not be read again")
            return "The drawer did not open: the sale could not be read again."
        self._opened_for = number
        return self._pulse()

    def open_for_refund(self, request: str) -> str:
        """Open the drawer once for a saved refund that gives cash back. Says what went wrong, if anything."""
        if request == self._opened_refund:
            return ""
        self._opened_refund = request
        return self._pulse()

    def set_drawer_passcode(
        self,
        required: bool,
        code: str,
        now: float,
        *,
        verified: tuple[Attempt, str] | None = None,
    ) -> tuple[Attempt, str]:
        """Switch the passcode for drawer events on or off, which itself needs the admin passcode."""
        attempt, problem = verified if verified is not None else self.try_passcode(self.admins(), code, now)
        if attempt.person:
            with writing():
                self.store.put_drawer_passcode(required)
            self.drawer_passcode = required
        return attempt, problem

    def record_drawer_event(
        self,
        request: str,
        kind: str,
        cents: int,
        clerk: str,
        reason: str,
        code: str,
        now: float,
        *,
        verified: tuple[Attempt, str] | None = None,
    ) -> tuple[CashDrawerEvent | None, Attempt, str]:
        """Record a no-sale, cash drop or float top-up, then open the drawer once.

        While the passcode is required it is checked here, for this one event, and
        the admin it belongs to is saved with it. Without the right one there is no
        event, and nothing is written or opened. Also says what went wrong with
        anything other than the record itself.
        """
        check_drawer_event(kind, cents, reason)
        if clerk not in self.people:
            raise ValueError("that is not a clerk on this till")
        attempt, problem, by = Attempt(), "", ""
        if self.drawer_passcode:
            attempt, problem = verified if verified is not None else self.try_passcode(self.admins(), code, now)
            if attempt.person is None:
                return None, attempt, problem
            by = attempt.person.name
        with writing():
            event, new = self.store.save_drawer_event(request, kind, cents, clerk, reason, by)
        self._day_stale = True
        if new:
            problem = f"{problem} {self._pulse()}".strip()
        return event, attempt, problem

    # ----- the day -----

    def day_totals(self) -> DayTotals:
        """What was saved since the last close, read again only after a write."""
        try:
            if self._day_stale:
                self._day = self.store.day_totals()
                self._day_stale = False
        except sqlcipher.Error:
            logging.getLogger(__name__).exception("the day's totals could not be read again")
        return self._day

    def day_totals_current(self) -> bool:
        """Refresh dirty totals and report whether the ledger read succeeded."""
        self.day_totals()
        return not self._day_stale

    def drawer_count(self) -> DrawerCount | None:
        """The drawer count saved for the open day, if any."""
        return self.store.drawer_count()

    def save_drawer_count(self, count: DrawerCount) -> None:
        """Persist a drawer count and its ledger position."""
        with writing():
            self.store.put_drawer_count(count)

    def clear_drawer_count(self) -> None:
        """Remove any persisted open-day drawer count."""
        with writing():
            self.store.clear_drawer_count()

    def close_day(
        self,
        admin: str,
        confirmed: DayTotals,
        expected: int,
        counted: int,
        denominations: dict[int, int] | None = None,
    ) -> DayClose:
        """Close the day whose totals the admin was shown. What was counted is the next day's float."""
        self._day_stale = True  # also when it fails, so that the screen shows what is there
        with writing():
            return self.store.close_day(admin, confirmed, expected, counted, denominations=denominations)

    # ----- people -----

    def admins(self) -> list[Person]:
        return [person for person in self.people.values() if person.admin and person.active]

    def clerks(self) -> list[str]:
        return [person.name for person in self.people.values() if not person.admin and person.active]

    def staff(self) -> list[Person]:
        return [person for person in self.people.values() if not person.admin]

    def clerk_block_reason(self, name: str, action: str, *, signed_in: str = "", pending_owner: str = "") -> str:
        """Plain-text reason a clerk cannot be renamed or deactivated right now, or empty if allowed."""
        if signed_in and signed_in == name:
            return f"{name} is signed in on the till. Switch clerks or return to the Start screen before {action}."
        if (self.pending and self.pending.clerk == name) or (pending_owner and pending_owner == name):
            return f"{name} has an unfinished checkout. Settle it on the Start screen before {action}."
        return ""

    def add_clerk(self, name: str) -> Person:
        """Add a new active non-admin cashier with a unique trimmed name."""
        cleaned = tidy_name(name)
        if not cleaned:
            raise ValueError("Type a name for this cashier.")
        if len(cleaned) > NAME_LENGTH:
            raise ValueError(f"Use {NAME_LENGTH} characters or fewer.")
        for existing in self.people:
            if existing.casefold() == cleaned.casefold():
                raise ValueError(f"There is already someone named {existing}.")
        person = Person(cleaned, admin=False, active=True)
        with writing():
            self.store.put_people([person])
        self.people[person.name] = person
        return person

    def rename_clerk(self, old_name: str, new_name: str, *, signed_in: str = "", pending_owner: str = "") -> Person:
        """Rename an existing non-admin cashier without altering past ledger records."""
        person = self.people.get(old_name)
        if person is None:
            raise ValueError("That cashier is not on this till.")
        if person.admin:
            raise ValueError("Admin cannot be renamed.")
        if reason := self.clerk_block_reason(old_name, "renaming", signed_in=signed_in, pending_owner=pending_owner):
            raise ValueError(reason)
        cleaned = tidy_name(new_name)
        if not cleaned:
            raise ValueError("Type a name for this cashier.")
        if len(cleaned) > NAME_LENGTH:
            raise ValueError(f"Use {NAME_LENGTH} characters or fewer.")
        if cleaned == old_name:
            return person
        for existing in self.people:
            if existing != old_name and existing.casefold() == cleaned.casefold():
                raise ValueError(f"There is already someone named {existing}.")
        with writing():
            self.store.rename_person(old_name, cleaned)

        def relabelled(cart: ParkedCart) -> ParkedCart:
            lines = tuple(
                replace(line, discount_label=STAFF + cleaned) if line.discount_label == STAFF + old_name else line
                for line in cart.lines
            )
            discount = (
                replace(cart.discount, label=STAFF + cleaned)
                if cart.discount and cart.discount.label == STAFF + old_name
                else cart.discount
            )
            return replace(
                cart, clerk=cleaned if cart.clerk == old_name else cart.clerk, lines=lines, discount=discount
            )

        self.parked = [relabelled(cart) for cart in self.parked]
        if self.pending is not None:
            # Another clerk's unfinished checkout may carry this clerk's discount.
            self.pending.sale.relabel_staff_discount(old_name, cleaned)
        updated = replace(person, name=cleaned)
        self.people = {
            (cleaned if key == old_name else key): (updated if key == old_name else value)
            for key, value in self.people.items()
        }
        return updated

    def set_clerk_active(self, name: str, active: bool, *, signed_in: str = "", pending_owner: str = "") -> Person:
        """Soft-deactivate or reactivate a non-admin cashier."""
        person = self.people.get(name)
        if person is None:
            raise ValueError("That cashier is not on this till.")
        if person.admin:
            raise ValueError("Admin cannot be deactivated.")
        if person.active == active:
            return person
        if not active:
            if reason := self.clerk_block_reason(
                name, "deactivating", signed_in=signed_in, pending_owner=pending_owner
            ):
                raise ValueError(reason)
            if len(self.clerks()) <= 1:
                raise ValueError("At least one active cashier is required.")
        updated = replace(person, active=active)
        with writing():
            self.store.put_people([updated])
        self.people[name] = updated
        return updated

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

    def keep_attempt(self, people: Iterable[Person], attempt: Attempt) -> tuple[Attempt, str]:
        """Apply and save failure counts from an off-thread `check` on the main thread.

        Also says what went wrong if that count could not be saved.
        """
        updated: list[Person] = []
        for person in people:
            current = self.people.get(person.name)
            if current is not None:
                current.failures = person.failures
                current.locked_until = person.locked_until
                if person.passcode.partition("#")[0] == current.passcode:
                    current.passcode = person.passcode  # its length, learnt on this sign-in
                updated.append(current)
        if attempt.person is not None and attempt.person.name in self.people:
            attempt = Attempt(person=self.people[attempt.person.name], wait=attempt.wait)
        try:
            self.keep(updated)
        except SaveFailed as error:
            return attempt, f"Not saved: {error}"
        return attempt, ""

    def keep(self, people: Iterable[Person]) -> None:
        """Save changes to these people."""
        changed = list(people)
        with writing():
            self.store.put_people(changed)
        for person in changed:
            self.people[person.name] = person

    # ----- past sales and refunds -----

    def sale_count(
        self,
        *,
        bounds: tuple[int, int] | None = None,
        query: str = "",
        method_keys: Sequence[str] = (),
        filters: SaleFilter | None = None,
    ) -> int:
        return self.store.sale_count(bounds=bounds, query=query, method_keys=method_keys, filters=filters)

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
        return self.store.recent_sales(
            limit, offset, bounds=bounds, query=query, method_keys=method_keys, filters=filters
        )

    def sale_list_context(self, sale_ids: Sequence[int]) -> dict[int, SaleListContext]:
        return self.store.sale_list_context(sale_ids)

    def historical_sale_clerks(self) -> tuple[str, ...]:
        return self.store.historical_sale_clerks()

    def historical_sale_methods(self) -> tuple[str, ...]:
        return self.store.historical_sale_methods()

    def sale_receipt(self, number: int) -> SavedReceipt:
        return self.store.sale_receipt(number)

    def refund_id_for_request(self, request: str) -> int | None:
        return self.store.refund_id_for_request(request)

    def sale_refund_ids(self, number: int) -> tuple[int, ...]:
        return self.store.sale_refund_ids(number)

    def sale_refund_summaries(self, number: int) -> tuple[tuple[int, str, int], ...]:
        return self.store.sale_refund_summaries(number)

    def refund_receipt(self, refund_id: int) -> SavedRefundReceipt:
        return self.store.refund_receipt(refund_id)

    def past_sale(self, number: int) -> PastSale:
        return self.store.past_sale(number)

    def quotes(
        self,
        number: int,
        quantities: list[int],
        cash_instead: bool,
        *,
        to_store_credit: bool = False,
        store_credit_code: str = "",
    ) -> list[Quote]:
        return self.store.quotes(
            number,
            quantities,
            cash_instead,
            to_store_credit=to_store_credit,
            store_credit_code=store_credit_code,
        )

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
        cash_instead: bool,
        *,
        to_store_credit: bool = False,
        store_credit_code: str = "",
    ) -> Handover:
        with writing():
            handover = self.store.save_refund(
                request,
                number,
                clerk,
                reason,
                confirmed,
                restock,
                cash_instead,
                to_store_credit=to_store_credit,
                store_credit_code=store_credit_code,
            )
        self._day_stale = True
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

    # ----- stored value (gift cards & store credit) -----

    @contextmanager
    def read_snapshot(self) -> Iterator[None]:
        """Keep related queries on a single snapshot without taking a write lock."""
        with self.store.stored_value.read_snapshot():
            yield

    def gift_card(self, code: str) -> StoredValueCard | None:
        return self.store.stored_value.card(code)

    def gift_card_summary(self, code: str) -> CardSummary | None:
        return self.store.stored_value.summary(code)

    def gift_card_entries_page(self, code: str, limit: int = 50, offset: int = 0) -> tuple[list[StoredValueEntry], int]:
        return self.store.stored_value.entries_page(code, limit, offset)

    def gift_card_balance(self, code: str) -> int:
        return self.store.stored_value.balance(code)

    def gift_cards(self, query: str = "", limit: int = 50, offset: int = 0) -> list[tuple[StoredValueCard, int]]:
        return self.store.stored_value.list_cards(query, limit, offset)

    def gift_card_count(self, query: str = "") -> int:
        return self.store.stored_value.card_count(query)

    def gift_card_liability(self) -> int:
        return self.store.stored_value.total_liability()

    def generate_gift_card_code(self, prefix: str = "GC") -> str:
        return self.store.stored_value.generate_unique_code(prefix)

    def adjust_gift_card(
        self,
        request: str,
        code: str,
        delta: int,
        clerk: str,
        reason: str,
        passcode: str,
        now: float,
        *,
        verified: tuple[Attempt, str] | None = None,
    ) -> tuple[StoredValueEntry | None, Attempt, str]:
        """Record an admin-approved stored-value balance adjustment."""
        attempt, problem = verified if verified is not None else self.try_passcode(self.admins(), passcode, now)
        if attempt.person is None:
            return None, attempt, problem
        with writing():
            entry = self.store.stored_value.adjust(request, code, delta, clerk, attempt.person.name, reason)
        self._day_stale = True
        return entry, attempt, problem


def open_demo(
    products: Iterable[Product],
    tax: TaxSettings,
    methods: Iterable[OtherMethod],
    people: Iterable[Person],
    drawer: CashDrawer | None = None,
    cash_step: int = demo.CASH_STEP,
    shop: ShopProfile | None = None,
) -> Till:
    """A till whose database is in memory and is gone when it closes."""
    store = Store(connect(Path(":memory:"), secrets.token_bytes(32)))
    store.initialise(products, tax)
    store.put_shop_profile(shop or ShopProfile(name=demo.SHOP, cash_step=cash_step))
    store.put_people(people)
    for method in methods:
        store.put_method(method)
    return Till(store, saves=False, drawer=drawer)


def open_trial(
    folder: Path,
    products: Iterable[Product],
    tax: TaxSettings,
    people: Iterable[Person] = (),
    drawer: CashDrawer | None = None,
    *,
    agent_dir: Path | None = None,
) -> Till:
    """Open the trial database in `folder`, filling a new one with sample products.

    It starts with no way of paying beside cash, cards and invoices, so the samples are marked for none.
    Until its first setup is finished the till holds the recovery key for the setup
    screen, so one that was closed too early shows it again. It is written nowhere.
    Only one copy of the till can have a folder open: another raises TillInUse.
    """
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not any(folder.iterdir()):  # one in use already may be shared, or somebody's home
        try_to_restrict(folder)
    try:
        lock = FolderLock(folder)
    except TillInUse as error:
        try:
            checking = marked(folder, CHECKING)
        except OSError:
            raise error from None  # that it is in use is what there is to say
        if not checking:
            raise
        raise TillInUse(f"A backup is checking the till in {folder}. Try again shortly.") from error
    try:
        return _open_locked(folder, lock, products, tax, people, drawer, agent_dir or folder / "agent")
    except BaseException:
        lock.release()
        raise


def _open_locked(
    folder: Path,
    lock: FolderLock,
    products: Iterable[Product],
    tax: TaxSettings,
    people: Iterable[Person],
    drawer: CashDrawer | None,
    agent_dir: Path,
) -> Till:
    key_file, database = folder / KEY, folder / DATABASE
    log = database.with_name(f"{DATABASE}-wal")
    if (folder / RESTORING).exists():
        raise FileNotFoundError(
            f"A restore into {folder} did not finish. Run napos --resume DIR. Keep all files in place."
        )
    # What to do with the log and its index before a database is put back beside them.
    aside = f"first move {log.name} and {DATABASE}-shm to another folder, and keep them: they may hold sales."
    if database.exists() and not database.stat().st_size and log.exists():
        # A first start never gets this far. Opening it would delete the sales still in the other file.
        raise FileNotFoundError(
            f"{database} is empty but {log.name} is not. Restore {DATABASE} from a backup, but {aside}"
        )
    if not database.exists() and log.exists() and log.stat().st_size:
        # A new database here would delete the log.
        raise FileNotFoundError(f"{database} is missing. Restore it from a backup, but {aside}")
    if key_file.exists():
        if not database.exists():
            # Never start a second, empty ledger beside an old key.
            raise FileNotFoundError(f"{database} is missing. Restore it, or remove {KEY} to start a new trial.")
        if not key_file.stat().st_size and not database.stat().st_size:
            key_file.unlink()  # stopped before the first key was written, so nothing needs it
            key = create_key(key_file)
        else:
            key = read_key(key_file)
    elif database.exists():
        if database.stat().st_size > 0:
            raise FileNotFoundError(f"{database} has no key file beside it. Restore {KEY} from the recovery key.")
        key = create_key(key_file)  # an interrupted first start: nothing was written with a key yet
        try_to_restrict(database)
    else:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        handle = os.open(database, flags, 0o600)
        try:
            os.fsync(handle)
        finally:
            os.close(handle)
        sync_folder(folder)
        key = create_key(key_file)
        try_to_restrict(database)
    # An export that a power cut left is as large as the database. Cleared before an upgrade needs the room.
    clear_partials(folder, re.escape(f"{DATABASE}.export"))
    store = Store(connect(database, key))
    try:
        try:
            lock.mark(OPEN)  # the log is checked, so a backup may now read beside this till
        except (OSError, TillInUse) as error:  # unmarked, a backup is refused, which is no reason to stop selling
            logging.getLogger(__name__).warning("a backup of this till will be refused while it runs: %s", error)
        if not store.initialised():
            store.initialise((replace(product, eligible=frozenset()) for product in products), tax)
        if not store.people():  # also a database from before there were passcodes
            store.put_people(people)
        recovery = "" if store.recovery_confirmed() else recovery_text(key)
        backups = Backups(store, database, key)
        return Till(store, drawer=drawer, recovery_key=recovery, lock=lock, agent_dir=agent_dir, backups=backups)
    except BaseException:
        store.db.close()
        raise
