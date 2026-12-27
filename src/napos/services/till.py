"""What the screens act on: the catalogue, tax settings, sales and refunds."""

from __future__ import annotations

import logging
import os
import secrets
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic
from uuid import uuid4

from sqlcipher3 import dbapi2 as sqlcipher  # type: ignore[import-untyped]

from ..data.database import BackupInfo, WrongKey, backup, connect, verify_backup
from ..data.keys import create_key, key_from_recovery, read_key, recovery_text, sync_folder, write_key
from ..data.lock import FolderLock
from ..data.permissions import try_to_restrict
from ..data.store import (
    CashDrawerEvent,
    CatalogDecision,
    DayClose,
    DayTotals,
    Handover,
    PastSale,
    Quote,
    Store,
    check_drawer_event,
)
from ..devices.base import DeviceError, Patience
from ..devices.drawer import DrawerDevice, PrinterDrawer, drawer_connected, drawer_simulated, open_cash_drawer
from ..domain.access import MAX_WAIT, Person, usable, wait_after
from ..domain.devices import DeviceSettings
from ..domain.discount import Discount
from ..domain.methods import MAX_ACTIVE, OtherMethod
from ..domain.refunds import CARDS, Method
from ..domain.sale import ParkedCart, PendingCheckout, Product, Sale
from ..domain.scale import WeighSettings
from ..domain.tax import TaxSettings
from .access import Attempt, check, hash_passcode

DATABASE = "till.db"
KEY = "till.key"
DRAWER_WAIT = 1.0  # seconds the screen may stand still for a drawer that does not answer
CODE_QUIET = 8 * 3600  # seconds with no wrong discount code before the count starts again


class SaveFailed(Exception):
    """Nothing was written. The message says why."""


class RecoveryNeeded(FileNotFoundError):
    """The trial folder is missing till.key or till.db and needs recovery before opening."""

    def __init__(self, folder: Path, kind: str, message: str) -> None:
        super().__init__(message)
        self.folder = folder
        self.kind = kind  # "missing_key" | "missing_db" | "corrupt_db"


@dataclass(frozen=True)
class Resumed:
    """A parked basket taken back to the sale screen."""

    cart: ParkedCart
    held: ParkedCart | None  # the basket that was on screen, now parked
    gone: tuple[str, ...]  # code discounts no longer valid on this basket
    staff_discounts_cleared: bool = False


@contextmanager
def writing() -> Iterator[None]:
    """Turn whatever stops a write into SaveFailed."""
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
        saves: bool = True,
        drawer: DrawerDevice | None = None,
        recovery_key: str = "",
        lock: FolderLock | None = None,
        folder: Path | None = None,
        key: bytes | None = None,
        agent_dir: Path | None = None,
    ) -> None:
        self.store = store
        self.agent_dir = agent_dir
        self._lock = lock  # held for as long as the till is open
        self._folder = folder
        self._key = key
        self.saves = saves
        self._drawer = drawer  # opens the cash drawer; None when the till cannot
        self.drawer_simulated = drawer_simulated(drawer)
        self._drawer_call = Patience("drawer", DRAWER_WAIT)
        self._opened_for = 0  # the last sale the drawer was opened for
        self._opened_refund = ""  # and the last refund
        self.recovery_key = recovery_key  # only until the first setup is finished
        self._load_from_store()

    def _load_from_store(self) -> None:
        """Load or reload all in-memory till state from `self.store`."""
        store = self.store
        self.others = {method.key: method for method in store.methods()}  # those switched off too
        self.tax = store.tax_settings()
        self.weigh = store.weigh_settings()
        self.devices = store.device_settings()
        self.people = {person.name: person for person in store.people()}
        self.products = {product.key: product for product in store.products()}
        self.catalog_revisions = {key: uuid4().hex for key in self.products}
        self._stale: set[str] = set()  # products whose last read failed
        self.codes = store.discount_codes()
        self._code_tries = store.code_tries()
        self.custom_passcode = store.custom_amount_passcode()
        self.staff_discount_limit = store.staff_discount_limit()
        self.drawer_passcode = store.drawer_passcode()
        self.last_backup_at = store.last_backup_at()
        self.backup_folder = store.backup_folder()
        self.backup_interval_hours = store.backup_interval_hours()
        self._day = store.day_totals()
        self._day_stale = False  # something may have been saved since it was read
        # The checkout that was being paid when the till stopped, until it is back on screen.
        # Only one is ever on screen, so there is at most one; any other waits for the next start.
        self.pending: PendingCheckout | None = next(iter(store.pending_checkouts()), None)
        paying = self.pending.parked_id if self.pending else None
        # all but the one on the sale screen, or in the unfinished checkout
        self.parked = [cart for cart in store.parked_carts() if cart.id != paying]

    def close(self) -> None:
        """Close the database and let another copy of the till open its folder."""
        self.store.db.close()
        if self._lock:
            self._lock.release()

    @property
    def needs_setup(self) -> bool:
        """Whether the owner has yet to write down the recovery key and choose the admin passcode."""
        return bool(self.recovery_key)

    def complete_setup(self, code: str) -> None:
        """Save the first admin passcode, and that the recovery key is written down. It is never shown again."""
        if not self.needs_setup:
            raise ValueError("the first setup is finished")
        if not usable(code):
            raise ValueError("Use 4 to 8 digits.")
        admins = self.admins()
        if not admins:
            raise ValueError("there is no admin account to configure")
        admin = replace(admins[0], passcode=hash_passcode(code), failures=0, locked_until=0.0)
        with writing():
            self.store.finish_setup(admin)
        self.people[admin.name] = admin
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
    ) -> tuple[Resumed | None, Attempt, str]:
        """Take a parked basket back, parking the one on screen (`current`) in the same step.

        The admin passcode is checked here when it is needed. Without the right one
        nothing changes. The saved basket stays, marked as resumed, until its sale is
        saved, held again or cleared, so a crash cannot lose it.
        """
        attempt, problem, by = Attempt(), "", ""
        if self.resume_needs_admin(parked_id, clerk):
            attempt, problem = self.try_passcode(self.admins(), code, now)
            if attempt.person is None:
                return None, attempt, problem
            by = attempt.person.name
        with writing():
            cart, held = self.store.resume_cart(parked_id, (clerk, *current) if current else None)
        rest = [other for other in self.parked if other.id != parked_id]
        self.parked = [held, *rest] if held else rest
        cart, gone = cart.checked(self.codes, by)
        sale = cart.sale
        staff_discounts_cleared = sale.clear_excess_staff_discounts(self.staff_discount_limit)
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
            cash = any(payment.cash for payment in sale.payments)
            with writing():
                self.store.save_reversal(request, checkout, clerk, attempt.person.name, sale)
            sale.reverse_payments()
            if problem:
                problem = f"Passcode attempt count not saved. {problem.removeprefix('Not saved: ')}"
            if cash:
                drawer_problem = self._pulse(include_details=not problem)
                problem = "\n".join(filter(None, (drawer_problem, problem)))
        return attempt, problem

    def put_product(self, product: Product, *, actor: str = "", proposal: CatalogDecision | None = None) -> None:
        with writing():
            self.store.put_product(product, actor=actor, proposal=proposal)
        self.catalog_revisions[product.key] = uuid4().hex
        self.products[product.key] = product  # still right if the read below fails
        self._reload((product.key,))

    def import_products(
        self, products: Iterable[Product], counts: Mapping[str, int] | None = None, *, add_only: bool = False
    ) -> tuple[int, int]:
        """Add or change products, all or none. `counts` corrects the stock of products already counted."""
        batch = list(products)
        with writing():
            result = self.store.import_products(batch, counts, add_only=add_only)
        for product in batch:
            self.catalog_revisions[product.key] = uuid4().hex
            self.products[product.key] = product  # still right if the read below fails
        self._reload()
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

    def set_tax(self, settings: TaxSettings) -> None:
        with writing():
            self.store.put_tax_settings(settings)
        self.tax = settings

    def set_staff_discount_limit(self, limit: int) -> None:
        with writing():
            self.store.put_staff_discount_limit(limit)
        self.staff_discount_limit = limit

    def set_custom_passcode(self, required: bool) -> None:
        with writing():
            self.store.put_custom_amount_passcode(required)
        self.custom_passcode = required

    def set_weigh(self, settings: WeighSettings) -> None:
        with writing():
            self.store.put_weigh_settings(settings)
        self.weigh = settings

    def set_devices(self, settings: DeviceSettings) -> None:
        with writing():
            self.store.put_device_settings(settings)
        self.devices = settings

    # ----- backup, restore and key verification -----

    def set_backup_folder(self, folder: str) -> None:
        with writing():
            self.store.put_backup_folder(folder)
        self.backup_folder = folder

    def set_backup_interval_hours(self, hours: int) -> None:
        with writing():
            self.store.put_backup_interval_hours(hours)
        self.backup_interval_hours = hours

    def export_backup(self, folder: Path) -> Path:
        """Write a verified encrypted backup into `folder`. Safe to run off the UI thread.

        Never copies `till.key` and never touches `self.store.db`.
        """
        if not self.saves or self._folder is None or self._key is None:
            raise SaveFailed("Backups are disabled in demo mode.")
        if not folder.is_dir():
            raise SaveFailed(f"Backup folder not found: {folder}")
        stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
        destination = folder / f"till-backup-{stamp}.db"
        if destination.exists():
            destination = folder / f"till-backup-{stamp}-{secrets.token_hex(2)}.db"
        try:
            backup(self._folder / DATABASE, destination, self._key)
        except (sqlcipher.Error, OSError, RuntimeError, ValueError) as error:
            raise SaveFailed(str(error)) from error
        return destination

    def record_backup(self, at: str | None = None) -> str:
        """Record `last_backup_at` in the setting table on the main thread."""
        stamp = at or self.store.clock()
        with writing():
            self.store.put_last_backup_at(stamp)
        self.last_backup_at = stamp
        return stamp

    def backup_to(self, folder: Path) -> Path:
        """Run a verified encrypted backup and record `last_backup_at`."""
        destination = self.export_backup(folder)
        self.record_backup()
        return destination

    def verify_backup_file(self, source: Path) -> BackupInfo:
        """Verify an encrypted backup file against this till's key. Safe to run off the UI thread."""
        if not self.saves or self._key is None:
            raise SaveFailed("Restore is disabled in demo mode.")
        try:
            return verify_backup(source, self._key)
        except (WrongKey, ValueError, RuntimeError, OSError, sqlcipher.Error) as error:
            raise SaveFailed(str(error)) from error

    def verify_recovery_key(self, text: str) -> bool:
        """Return whether the 64-hex recovery key matches this till's active key without exposing it."""
        if not self.saves or self._key is None:
            raise ValueError("Recovery key check is only available in trial mode.")
        candidate = key_from_recovery(text)
        return secrets.compare_digest(candidate, self._key)

    def has_pending_checkouts(self) -> bool:
        """Whether any unfinished checkout row exists in the database."""
        return bool(self.store.pending_checkouts())

    def restore_from(self, source: Path, code: str, now: float) -> tuple[Attempt, str]:
        """Verify `source`, check the admin passcode, save a safety copy, swap atomically, and reload."""
        if not self.saves or self._folder is None or self._key is None:
            raise SaveFailed("Restore is disabled in demo mode.")
        if self.has_pending_checkouts():
            raise SaveFailed("Cannot restore while an unfinished checkout exists.")
        attempt, problem = self.try_passcode(self.admins(), code, now)
        if attempt.person is None:
            return attempt, problem
        self.verify_backup_file(source)
        db_path = self._folder / DATABASE
        stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
        safety = self._folder / f"{DATABASE}.before-restore-{stamp}"
        try:
            backup(self.store.db, safety, self._key, replace=True)
        except (sqlcipher.Error, OSError, RuntimeError, ValueError) as error:
            raise SaveFailed(f"Could not save safety copy before restore: {error}") from error
        staged = _stage_file(source, self._folder, f"{DATABASE}.restore-{secrets.token_hex(4)}")
        clock = self.store.clock
        try:
            self.store.db.close()
            _remove_wal_files(db_path)
            staged.replace(db_path)
            sync_folder(self._folder)
            self.store = Store(connect(db_path, self._key), clock=clock)
        except BaseException as error:
            staged.unlink(missing_ok=True)
            # Roll back to safety copy so the till is never left unusable.
            try:
                rollback = _stage_file(safety, self._folder, f"{DATABASE}.rollback-{secrets.token_hex(4)}")
                _remove_wal_files(db_path)
                rollback.replace(db_path)
                sync_folder(self._folder)
                self.store = Store(connect(db_path, self._key), clock=clock)
            except BaseException:
                logging.getLogger(__name__).exception("failed to reopen safety copy after failed restore")
            raise SaveFailed(f"Restore failed: {error}") from error
        self._load_from_store()
        return attempt, problem

    # ----- cash drawer -----

    def use_drawer(self, drawer: DrawerDevice | None) -> None:
        """The drawer from now on, after the hardware was set up again."""
        self._drawer = drawer
        self.drawer_simulated = drawer_simulated(drawer)
        self._drawer_call = Patience("drawer", DRAWER_WAIT)

    @property
    def has_drawer(self) -> bool:
        """Whether the till has a drawer to open, unplugged or not. One that fails to open says so itself."""
        return self._drawer is not None

    @property
    def opens_drawer(self) -> bool:
        return drawer_connected(self._drawer)

    def _pulse(self, *, include_details: bool = True) -> str:
        """Open the drawer once and say what went wrong. The caller has saved the reason first."""
        drawer = self._drawer
        if drawer is None:
            return ""
        deadline = monotonic() + DRAWER_WAIT
        try:
            self._drawer_call.call(lambda: open_cash_drawer(drawer, deadline=deadline), deadline=deadline)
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

    def set_drawer_passcode(self, required: bool, code: str, now: float) -> tuple[Attempt, str]:
        """Switch the passcode for drawer events on or off, which itself needs the admin passcode."""
        attempt, problem = self.try_passcode(self.admins(), code, now)
        if attempt.person:
            with writing():
                self.store.put_drawer_passcode(required)
            self.drawer_passcode = required
        return attempt, problem

    def record_drawer_event(
        self, request: str, kind: str, cents: int, clerk: str, reason: str, code: str, now: float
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
            attempt, problem = self.try_passcode(self.admins(), code, now)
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

    def close_day(self, admin: str, confirmed: DayTotals, expected: int, counted: int) -> DayClose:
        """Close the day whose totals the admin was shown. What was counted is the next day's float."""
        self._day_stale = True  # also when it fails, so that the screen shows what is there
        with writing():
            return self.store.close_day(admin, confirmed, expected, counted)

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
        with writing():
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
        with writing():
            handover = self.store.save_refund(
                request, number, clerk, reason, confirmed, restock, cash_step, cash_instead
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


def open_demo(
    products: Iterable[Product],
    tax: TaxSettings,
    methods: Iterable[OtherMethod],
    people: Iterable[Person],
    drawer: DrawerDevice | None = None,
) -> Till:
    """A till whose database is in memory and is gone when it closes."""
    store = Store(connect(Path(":memory:"), secrets.token_bytes(32)))
    store.initialise(products, tax)
    store.put_people(people)
    for method in methods:
        store.put_method(method)
    return Till(store, saves=False, drawer=drawer)


def open_trial(
    folder: Path,
    products: Iterable[Product],
    tax: TaxSettings,
    people: Iterable[Person] = (),
    drawer: DrawerDevice | None = None,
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
    lock = FolderLock(folder)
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
    drawer: DrawerDevice | None,
    agent_dir: Path,
) -> Till:
    key_file, database = folder / KEY, folder / DATABASE
    if database.exists() and not database.stat().st_size and database.with_name(f"{DATABASE}-wal").exists():
        # A first start never gets this far. Opening it would delete the sales still in the other file.
        raise RecoveryNeeded(
            folder,
            "corrupt_db",
            f"{database} is empty but {DATABASE}-wal is not. Restore {DATABASE} from a backup.",
        )
    if key_file.exists():
        if not database.exists():
            # Never start a second, empty ledger beside an old key.
            raise RecoveryNeeded(
                folder,
                "missing_db",
                f"{database} is missing. Restore it, or remove {KEY} to start a new trial.",
            )
        if not key_file.stat().st_size and not database.stat().st_size:
            key_file.unlink()  # stopped before the first key was written, so nothing needs it
            key = create_key(key_file)
        else:
            key = read_key(key_file)
    elif database.exists():
        if database.stat().st_size > 0:
            raise RecoveryNeeded(
                folder,
                "missing_key",
                f"{database} has no key file beside it. Restore {KEY} from the recovery key.",
            )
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
    store = Store(connect(database, key))
    try:
        if not store.initialised():
            store.initialise((replace(product, eligible=frozenset()) for product in products), tax)
        if not store.people():  # also a database from before there were passcodes
            store.put_people(people)
        recovery = "" if store.recovery_confirmed() else recovery_text(key)
        return Till(store, drawer=drawer, recovery_key=recovery, lock=lock, folder=folder, key=key, agent_dir=agent_dir)
    except BaseException:
        store.db.close()
        raise


def _stage_file(source: Path, folder: Path, name: str) -> Path:
    """Copy `source` into `folder/name` with 0o600 permissions and fsync so `replace()` is atomic."""
    staged = folder / name
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    handle = os.open(staged, flags, 0o600)
    try:
        with os.fdopen(handle, "wb") as out, source.open("rb") as inp:
            try_to_restrict(staged)
            while chunk := inp.read(65536):
                out.write(chunk)
            out.flush()
            os.fsync(out.fileno())
    except BaseException:
        staged.unlink(missing_ok=True)
        raise
    return staged


def _remove_wal_files(db_path: Path) -> None:
    for suffix in ("-wal", "-shm"):
        db_path.with_name(f"{db_path.name}{suffix}").unlink(missing_ok=True)


def recover_key_file(folder: Path, text: str) -> None:
    """Recreate `folder/till.key` from the 64-hex recovery key after verifying it opens `till.db`."""
    key = key_from_recovery(text)
    db_path = folder / DATABASE
    if not db_path.exists():
        raise ValueError(f"{db_path} is missing.")
    verify_backup(db_path, key)
    lock = FolderLock(folder)
    try:
        write_key(folder / KEY, key)
    finally:
        lock.release()


def recover_database_file(folder: Path, source: Path) -> BackupInfo:
    """Verify `source` against `folder/till.key` and atomically restore it as `folder/till.db`."""
    key_file = folder / KEY
    if not key_file.exists():
        raise ValueError(f"{key_file} is missing. Recover the key file first.")
    key = read_key(key_file)
    info = verify_backup(source, key)
    db_path = folder / DATABASE
    lock = FolderLock(folder)
    try:
        staged = _stage_file(source, folder, f"{DATABASE}.recover-{secrets.token_hex(4)}")
        try:
            _remove_wal_files(db_path)
            staged.replace(db_path)
            sync_folder(folder)
        except BaseException:
            staged.unlink(missing_ok=True)
            raise
    finally:
        lock.release()
    return info
