"""What the QML screens see. The demo saves nothing; a trial saves sales, products and tax."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from time import time
from typing import Any, TypeVar
from uuid import uuid4

from PySide6.QtCore import Property, QCoreApplication, QObject, QTimer, Signal, Slot

from .. import demo
from ..data.store import PendingCheckout
from ..domain.access import Person, usable
from ..domain.discount import Discount
from ..domain.money import ONE, line_total, money, parse_decimal, quantity_text
from ..domain.refunds import Method
from ..domain.sale import Line, Product, Sale
from ..domain.tax import NO_TAX, TaxRate, TaxSettings
from ..services.access import check, hash_passcode
from ..services.till import SaveFailed, Till, open_demo
from .refunding import RefundDesk
from .worker import DatabaseWorker, TillSnapshot, WorkerTillProxy, snapshot_till

T = TypeVar("T")

PAGE = 16  # product tiles on one page
ROWS = 4  # cart rows on one page
ADMIN_ROWS = 8  # products on one page of the admin list
ADMIN_SCREENS = ("admin", "settings", "refund", "close")  # need the admin passcode
IDLE_SECONDS = 120  # an unattended admin screen locks after this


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


@dataclass
class Naming:
    """A name being typed on the screen keyboard."""

    purpose: str  # "new" or "rename"
    text: str = ""
    shift: bool = False
    message: str = ""


NAME_LENGTH = 40
NAME_KEYS = "abcdefghijklmnopqrstuvwxyz0123456789 -'&().,/"


def demo_till() -> Till:
    people = demo.people()
    for person in people:
        if person.admin:
            person.passcode = hash_passcode(demo.ADMIN_PASSCODE)
    till = open_demo(demo.PRODUCTS, demo.TAX, demo.METHODS, people)
    till.put_code(demo.DISCOUNT_CODE, Discount(f"Code {demo.DISCOUNT_CODE}", points=1000))
    return till


def _clone_sale(sale: Sale) -> Sale:
    return Sale(
        cash_step=sale.cash_step,
        tax=sale.tax,
        lines=[replace(line) for line in sale.lines],
        payments=list(sale.payments),
        rounding=sale.rounding,
        pending=sale.pending,
        methods=dict(sale.methods),
        discount=sale.discount,
    )


class Controller(QObject):
    changed = Signal()

    def __init__(self, till: Till | None = None, *, worker: DatabaseWorker | None = None) -> None:
        super().__init__()
        self._worker = worker
        if worker is not None:
            self.till: Till | None = None
            self._snap: TillSnapshot | None = worker.call_sync(snapshot_till)
        else:
            self.till = till or demo_till()
            self._snap = None
        self.now: Callable[[], float] = time
        self._lock: Lock | None = None
        self._elevated = False  # the admin passcode has been given
        self._demo_hint = not self._saves  # until the demo's admin passcode is changed
        self._idle = QTimer(self)
        self._idle.setSingleShot(True)
        self._idle.setInterval(IDLE_SECONDS * 1000)
        self._idle.timeout.connect(self.idle)
        self.sale = self._new_sale()
        self._checkout = uuid4().hex
        self._unsaved: int | None = None  # change owed on a paid sale that did not save
        self._recovered = False
        self._busy = False
        self._busy_text = ""
        self._screen = "start"
        self._rate: str | None = None  # tax rate whose percentage is being typed
        self._clerk = ""
        self._category = "Favourites"
        self._page = 0
        self._cart_back = 0  # how many lines before the newest the cart view ends
        self._entry = ""
        self._weigh: str | None = None
        self._line: int | None = None  # cart line whose quantity is being typed
        self._pricing = False
        self._ask: tuple[str, Callable[[], None]] | None = None  # waiting on "Sell anyway"
        self._allowed: set[str] = set()  # items already allowed past their count in this sale
        self._pay = "cash"
        self._vouchers = 1
        self._saved: dict[str, str] = {}
        self._message = ""
        self._admin = "jam" if "jam" in self.products else next(iter(self.products))
        self._admin_page = 0
        self._desk = self._new_desk()
        self._discounting = ""  # "", "code" or "admin": which discount panel is open
        self._by_amount = False  # the admin's discount is an amount, not a percentage
        self._new_code: str | None = None  # in Settings: "" while the code is typed, then the code
        self._naming: Naming | None = None
        self._new_name = ""  # a new product waiting for its price
        self._correcting = False
        self._cash_moves = 0
        self._counted: int | None = None
        self._count_at = 0
        self._undo: tuple[list[Line], Discount | None] | None = None  # the lines and discount before the last removal
        self._restore_pending()

    @property
    def _saves(self) -> bool:
        if self._snap is not None:
            return self._snap.saves
        assert self.till is not None
        return self.till.saves

    @property
    def products(self) -> dict[str, Product]:
        if self._snap is not None:
            return self._snap.products
        assert self.till is not None
        return self.till.products

    @property
    def tax(self) -> TaxSettings:
        if self._snap is not None:
            return self._snap.tax
        assert self.till is not None
        return self.till.tax

    @property
    def _people(self) -> dict[str, Person]:
        if self._snap is not None:
            return self._snap.people
        assert self.till is not None
        return self.till.people

    @property
    def _codes(self) -> dict[str, Discount]:
        if self._snap is not None:
            return self._snap.codes
        assert self.till is not None
        return self.till.codes

    @property
    def _methods(self) -> dict[str, Method]:
        if self._snap is not None:
            return self._snap.methods
        assert self.till is not None
        return self.till.methods

    @property
    def _pending(self) -> tuple[PendingCheckout, ...]:
        if self._snap is not None:
            return self._snap.pending
        assert self.till is not None
        return tuple(self.till.pending)

    @property
    def _stock_stale(self) -> bool:
        if self._snap is not None:
            return self._snap.stock_stale
        assert self.till is not None
        return self.till.stock_stale

    @property
    def _reload_error(self) -> str:
        if self._snap is not None:
            return self._snap.reload_error
        assert self.till is not None
        return self.till.reload_error

    def _admins(self) -> list[Person]:
        return [person for person in self._people.values() if person.admin]

    def _clerks(self) -> list[str]:
        return [person.name for person in self._people.values() if not person.admin]

    def _apply_snapshot(self, snap: TillSnapshot) -> None:
        self._snap = snap

    def _run_sync(self, fn: Callable[[Till], T]) -> T:
        if self._worker is not None:
            def _wrapped(till: Till) -> tuple[T, TillSnapshot]:
                result = fn(till)
                return result, snapshot_till(till)

            result, snap = self._worker.call_sync(_wrapped)
            self._snap = snap
            return result
        assert self.till is not None
        return fn(self.till)

    def _run_async(
        self,
        fn: Callable[[Till], T],
        on_done: Callable[[T], None],
        on_error: Callable[[BaseException], None],
        busy_text: str = "Saving...",
    ) -> None:
        if self._worker is not None:
            self._busy = True
            self._busy_text = busy_text
            self._emit()

            def _wrapped(till: Till) -> tuple[T, TillSnapshot]:
                result = fn(till)
                return result, snapshot_till(till)

            def _handle_done(payload: tuple[T, TillSnapshot]) -> None:
                result, snap = payload
                self._busy = False
                self._busy_text = ""
                self._snap = snap
                on_done(result)

            def _handle_error(error: BaseException) -> None:
                self._busy = False
                self._busy_text = ""
                on_error(error)

            self._worker.submit(_wrapped, on_done=_handle_done, on_error=_handle_error)
            return

        assert self.till is not None
        try:
            result = fn(self.till)
        except SaveFailed as error:
            on_error(error)
        else:
            on_done(result)

    def _restore_pending(self) -> bool:
        unresolved = self._pending
        if not unresolved:
            return False
        first = unresolved[0]
        self.sale = _clone_sale(first.sale)
        self._checkout = first.checkout
        self._clerk = first.clerk
        self._screen = "pay"
        self._pay = "card" if self.sale.pending else "cash"
        self._recovered = True
        self._message = f"Recovered checkout {self._checkout}. Settle it before starting a new sale."
        return True

    def _new_sale(self) -> Sale:
        return Sale(cash_step=demo.CASH_STEP, tax=self.tax, methods=self._methods)

    def _new_desk(self) -> RefundDesk:
        names = {"Voucher": (demo.VOUCHER_NAME, demo.VOUCHER_VALUE)}
        if self._worker is not None:
            proxy: Any = WorkerTillProxy(self._worker, lambda: self.products, self._apply_snapshot)
            return RefundDesk(proxy, demo.CASH_STEP, names)
        assert self.till is not None
        return RefundDesk(self.till, demo.CASH_STEP, names)

    def _save(self, write: Callable[[Till], None]) -> bool:
        """Write a change, telling the clerk if it could not be saved."""
        try:
            self._run_sync(write)
        except SaveFailed as error:
            self._emit(f"Not saved: {error}")
            return False
        return True

    def _emit(self, message: str = "") -> None:
        self._message = message
        if QCoreApplication.instance() is not None:
            if self._elevated or self._discounting == "admin":
                self._idle.start()  # every action puts the lock off again
            else:
                self._idle.stop()
        self.changed.emit()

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
        return {"title": title, "hint": hint, "dots": "\u25cf " * len(lock.entry), "message": lock.message}

    @Slot(str)
    def lockKey(self, digit: str) -> None:
        if self._lock and digit in "0123456789" and len(digit) == 1 and len(self._lock.entry) < 8:
            self._lock.entry += digit
            self._lock.message = ""
            self._emit()

    @Slot()
    def lockBack(self) -> None:
        if self._lock:
            self._lock.entry = self._lock.entry[:-1]
            self._emit()

    @Slot()
    def lockCancel(self) -> None:
        if self._lock is None:
            return
        self._lock = None
        self._new_code = None
        if self._screen in ADMIN_SCREENS and not self._elevated:
            self._screen = "sell" if self._clerk else "start"  # the screen had locked itself
        self._emit()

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
            person = replace(self._people[lock.name], passcode=hash_passcode(code), failures=0, locked_until=0.0)
            if not self._save(lambda t: t.keep([person])):
                lock.first, lock.message = "", "Not saved. Try again."
            else:
                self._lock = None
                if person.admin:
                    self._demo_hint = False
                self._open(lock.then)
                return
        self._emit()

    def _try_passcode(self, lock: Lock, code: str) -> None:
        people = self._admins() if lock.kind == "admin" else [self._people[lock.name]]
        result = check(people, code, self.now())
        # The count of wrong tries must survive a restart.
        unsaved = ""
        try:
            self._run_sync(lambda t: t.keep(people))
        except SaveFailed as error:
            unsaved = f"Not saved: {error}"
        if result.person:
            self._lock = None
            if lock.kind == "clerk":
                self._clerk = result.person.name
            self._open(lock.then, unsaved)
            return
        if result.wait:
            lock.message = f"Too many wrong tries. Wait {result.wait} seconds."
        else:
            lock.message = "Wrong passcode."
        lock.message = f"{lock.message} {unsaved}".strip()
        self._emit()

    def _open(self, screen: str, message: str = "") -> None:
        """Go where the passcode was asked for. An empty screen stays where it is."""
        if screen in ADMIN_SCREENS:
            self._elevated = True
        if screen == "discount":  # the admin allows a discount without opening the admin screens
            self._discounting, self._entry, self._by_amount = "admin", "", False
        elif screen:
            self._screen = screen
        self._emit(message)

    @Slot()
    def idle(self) -> None:
        """Lock an admin screen or panel nobody has touched for a while."""
        if self._discounting == "admin":
            self._discounting, self._entry = "", ""
            self._emit()
        if not self._elevated:
            return
        self._elevated = False
        self._pricing, self._entry, self._rate, self._new_code = False, "", None, None
        self._naming, self._new_name, self._correcting = None, "", False
        self._lock = Lock("admin", then=self._screen)
        self._emit()

    @Slot(str)
    def choosePasscode(self, name: str) -> None:
        if self._elevated and name in self._people:
            self._lock = Lock("set", name)
            self._emit()

    @Slot(str)
    def removePasscode(self, name: str) -> None:
        person = self._people.get(name)
        if not self._elevated or person is None or person.admin:
            return  # the admin always has one
        cleared = replace(person, passcode="", failures=0, locked_until=0.0)
        if self._save(lambda t: t.keep([cleared])):
            self._emit()

    # ----- what the screens read -----

    def _naming_view(self) -> dict[str, Any]:
        naming = self._naming
        if naming is None:
            return {}
        return {
            "title": "Name of the new product" if naming.purpose == "new" else "New name",
            "text": naming.text,
            # A capital starts each name; Shift gives one anywhere else.
            "upper": naming.shift or not naming.text,
            "shift": naming.shift,
            "message": naming.message,
        }

    def _discount_text(self) -> str:
        sale = self.sale
        if not sale.discount or not sale.discount_total:
            return ""
        return f"{money(sale.discount_total)} off"

    def _typed_discount(self) -> Discount | None:
        """The admin's discount as typed so far, if it is one."""
        typed = self._typed_cents()  # two decimals of a percent are hundredths of it
        if not typed:
            return None
        try:
            if self._by_amount:
                return Discount("Admin", amount=typed)
            return Discount("Admin", points=typed)
        except ValueError:
            return None

    def _discount_view(self) -> dict[str, Any]:
        if not self._discounting:
            return {}
        sale = self.sale
        view = {
            "mode": self._discounting,
            "current": self._discount_text(),
            "hint": f"Demo code: {demo.DISCOUNT_CODE}" if not self._saves and self._discounting == "code" else "",
            "byAmount": self._by_amount,
            "preview": "",
        }
        discount = self._typed_discount() if self._discounting == "admin" else None
        if discount:
            after = replace(sale, discount=discount).total
            view["preview"] = f"{money(sale.total)} becomes {money(after)}"
        return view

    def _new_code_view(self) -> dict[str, Any]:
        if self._new_code is None:
            return {}
        if not self._new_code:
            return {"code": "", "title": "New code, 3 to 8 digits"}
        return {"code": self._new_code, "title": f"Code {self._new_code} takes off", "byAmount": self._by_amount}

    @Property("QVariantMap", notify=changed)  # type: ignore[arg-type]  # PySide6 stubs omit str type names
    def view(self) -> dict[str, Any]:
        sale = self.sale
        shown, pages = self._shown(), self._pages()
        page = min(self._page, pages - 1)  # products can be hidden or moved away
        count = len(sale.lines)
        end = max(count - self._cart_back, min(ROWS, count))
        first = max(end - ROWS, 0)
        return {
            "screen": self._screen,
            "shop": demo.SHOP,
            "saves": self._saves,
            "banner": "TRIAL: saved on this computer" if self._saves else "DEMO: nothing is saved",
            "busy": self._busy,
            "busyText": self._busy_text,
            "stockStale": self._stock_stale,
            "reloadError": self._reload_error,
            "clerk": self._clerk,
            "clerks": self._clerks(),
            "lock": self._lock_view(),
            "naming": self._naming_view(),
            "people": [
                {"name": p.name, "set": bool(p.passcode), "admin": p.admin} for p in self._people.values()
            ],
            "message": self._message,
            "categories": demo.CATEGORIES,
            "category": self._category,
            "page": page,
            "pages": pages,
            "tiles": [self._tile(p) for p in shown[page * PAGE : (page + 1) * PAGE]],
            "cart": [self._row(i) for i in range(first, end)],
            "cartBefore": first > 0,
            "cartAfter": end < count,
            "canUndo": self._undo is not None and self._can_edit(),
            "count": len(sale.lines),
            "lines": f"Lines {first + 1}-{end} of {count}" if count > ROWS else "",
            "entering": bool(self._weigh) or self._line is not None,
            "total": money(sale.total),
            "taxText": self._tax_text(),
            "taxSettings": self._tax_view(),
            "totalCents": sale.total,
            "frozen": not self._can_edit(),
            "discount": self._discount_view(),
            "discountText": self._discount_text(),
            "codes": [
                {"code": code, "off": money(d.amount) if d.amount else _percent(d.points)}
                for code, d in self._codes.items()
            ],
            "newCode": self._new_code_view(),
            "entry": self._entry,
            "weigh": self._entry_view(),
            "ask": self.products[self._ask[0]].name if self._ask else "",
            "pay": self._pay_view(),
            "saved": self._saved,
            "admin": self._admin_view(),
            "refund": self._desk.view() if self._screen == "refund" else {},
            "close": self._close_view(),
        }

    def _shown(self) -> list[Product]:
        """The products on the chosen tab of the sale screen."""
        return [
            p
            for p in self.products.values()
            if not p.hidden and (self._category == "Favourites" or p.category == self._category)
        ]

    def _pages(self) -> int:
        return max((len(self._shown()) - 1) // PAGE + 1, 1)

    def _left(self, product: Product) -> str:
        if product.stock is None:
            return ""
        return quantity_text(max(product.stock - self.sale.in_basket(product.key), 0)) + " left"

    def _tile(self, p: Product) -> dict[str, Any]:
        price = money(p.price) + (f" / {p.unit}" if p.weighed else "")
        return {"key": p.key, "name": p.name, "price": price, "left": self._left(p)}

    def _row(self, index: int) -> dict[str, Any]:
        line = self.sale.lines[index]
        unit = f" {line.product.unit}" if line.product.weighed else ""
        return {
            "index": index,
            "name": line.product.name,
            "detail": f"{money(line.product.price)}{' / ' + line.product.unit if line.product.weighed else ' each'}"
            + (" · Typed" if line.typed_weight else ""),
            "quantity": quantity_text(line.quantity) + unit,
            "weighed": line.product.weighed,
            "total": money(line.shelf_total),
        }

    def _entry_view(self) -> dict[str, Any]:
        """The keypad panel: a weight for a new line, or a new quantity for an old one."""
        if self._line is not None:
            product = self.sale.lines[self._line].product
        elif self._weigh:
            product = self.products[self._weigh]
        else:
            return {}
        try:
            quantity = parse_decimal(self._entry, 3)
        except ValueError:
            quantity = 0
        replacing = self._line is not None
        return {
            "name": product.name,
            "price": money(product.price) + (f" / {product.unit}" if product.weighed else " each"),
            "unit": product.unit,
            "help": "Type the new quantity." if replacing and not product.weighed else "No scale is set up. Type the weight.",
            "action": ("Replace " if replacing else "Add ") + money(line_total(product.price, quantity)),
            "total": money(line_total(product.price, quantity)),
            "valid": quantity > 0,
        }

    def _typed_cents(self) -> int | None:
        try:
            return parse_decimal(self._entry, 2)
        except ValueError:
            return None

    def _pay_view(self) -> dict[str, Any]:
        sale = self.sale
        typed = self._typed_cents()
        received = typed if typed is not None else 0
        # A paid sale that would not save still owes its change.
        change = max(received - sale.cash_due, 0) if self._unsaved is None else self._unsaved
        rounded = sale.cash_due != sale.due
        cash_view = self._pay == "cash"
        face = self._vouchers * demo.VOUCHER_VALUE
        applied = min(face, sale.voucher_due)
        return {
            "unsaved": self._unsaved is not None,
            "checkout": self._checkout,
            "checkText": f"Check checkout {self._checkout}" if self._unsaved is not None else "",
            "recovered": self._recovered,
            "busy": self._busy,
            "busyText": self._busy_text,
            "mode": self._pay,
            "total": money(sale.total),
            "headline": "Cash due" if rounded and cash_view else "Still to pay",
            "due": money(sale.cash_due if rounded and cash_view else sale.due),
            "rounded": f"{money(sale.due)} before rounding" if rounded and cash_view else "",
            "received": money(received),
            "change": money(change),
            "hint": f"Cash must be a multiple of {money(sale.cash_step)}" if received % sale.cash_step else "",
            "nothingDue": bool(sale.lines) and sale.total == 0,
            "canAccept": (bool(sale.lines) and sale.total == 0)
            or (
                typed is not None
                and sale.due > 0
                and received % sale.cash_step == 0
                and (received > 0 or sale.cash_due == 0)
            ),
            "part": 0 < received < sale.cash_due,
            "payments": [
                {"method": demo.VOUCHER_NAME if p.method == "Voucher" else p.method, "amount": money(p.applied)}
                for p in sale.payments
            ],
            "splitAmount": money(self._split()),
            "voucherName": demo.VOUCHER_NAME,
            "voucherValue": money(demo.VOUCHER_VALUE),
            "voucherCount": self._vouchers,
            "voucherEligible": money(sale.voucher_due),
            "voucherApplied": money(applied),
            "voucherUnused": money(face - applied),
            "voucherRemaining": money(sale.due - applied),
            "canVoucher": applied > 0,
            "pending": money(sale.pending.applied if sale.pending else 0),
        }

    def _admin_view(self) -> dict[str, Any]:
        p = self.products[self._admin]
        every = list(self.products.values())
        pages = (len(every) - 1) // ADMIN_ROWS + 1
        shown = every[self._admin_page * ADMIN_ROWS : (self._admin_page + 1) * ADMIN_ROWS]
        return {
            "list": [
                {"key": q.key, "name": q.name + (" (hidden)" if q.hidden else ""), "price": money(q.price), "on": q.key == p.key}
                for q in shown
            ],
            "newName": self._new_name,
            "correcting": self._correcting,
            "category": p.category,
            "weighed": p.weighed,
            "voucherOk": p.voucher_ok,
            "voucherName": demo.VOUCHER_NAME,
            "hidden": p.hidden,
            "page": self._admin_page,
            "pages": pages,
            "key": p.key,
            "name": p.name,
            "price": money(p.price),
            "pricing": self._pricing,
            "taxOn": self.tax.enabled,
            "taxChoice": "Tax: " + self._choice_name(p.tax),
            "counted": p.stock is not None,
            "stock": "" if p.stock is None else quantity_text(p.stock),
        }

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

    def _close_view(self) -> dict[str, Any]:
        float_cents, sales, payouts = 15000, 42635 + self._cash_moves, 6000
        expected = float_cents + sales - payouts
        counted = self._counted
        stale = counted is not None and self._count_at != self._cash_moves
        typed = self._typed_cents()
        return {
            "float": money(float_cents),
            "sales": money(sales),
            "payouts": money(payouts),
            "expected": money(expected),
            "counted": "" if counted is None else money(counted),
            "countedLabel": "Previous count" if stale else "Counted",
            "difference": "" if counted is None or stale else money(counted - expected),
            "stale": stale,
            "canSave": typed is not None,
        }

    # ----- what the screens do -----

    @Slot(str)
    def start(self, clerk: str) -> None:
        if self._busy or self.sale.frozen or self._unsaved is not None:
            return
        person = self._people.get(clerk)
        if person is None or person.admin:
            return
        if person.passcode:
            self._lock = Lock("clerk", clerk, then="sell")
        else:
            self._clerk, self._screen = clerk, "sell"
        self._emit()

    @Slot(str)
    def go(self, screen: str) -> None:
        if self._busy:
            return
        if screen == "pay" and not self.sale.lines:
            return
        if self._saves and screen == "close":
            return  # this screen still shows made-up figures
        if self._unsaved is not None and screen != "pay":
            self._emit(f"Check checkout {self._checkout}. Save this sale first.")
            return
        if self.sale.pending and screen != "pay":
            self._emit("Settle the card payment first.")
            return
        if self.sale.frozen and screen != "pay":
            self._emit("Settle this checkout first.")
            return
        if screen == "sell" and not self._clerk:
            screen = "start"  # admin was opened before anyone signed in
        if screen == "start":
            self._clerk = ""
        self._entry, self._weigh, self._line = "", None, None
        self._ask, self._rate = None, None
        self._discounting, self._new_code = "", None
        self._naming, self._new_name, self._correcting = None, "", False
        self._pay, self._pricing = "card" if self.sale.pending else "cash", False
        if screen not in ADMIN_SCREENS:
            self._elevated = False  # leaving the admin screens locks them
        elif not self._elevated:
            self._ask_admin(screen)
            return
        if screen == "refund" and self._screen != "refund":
            self._desk = self._new_desk()
        self._screen = screen
        self._emit()

    @Slot(str)
    def category(self, name: str) -> None:
        self._category, self._page = name, 0
        self._emit()

    @Slot(int)
    def turnPage(self, by: int) -> None:
        self._page = max(min(self._page, self._pages() - 1) + by, 0)
        self._emit()

    @Slot(int)
    def turnCart(self, by: int) -> None:
        """Move the cart view by a page: -1 to older lines, 1 to newer ones."""
        most = max(len(self.sale.lines) - ROWS, 0)
        self._cart_back = max(0, min(self._cart_back - by * ROWS, most))
        self._emit()

    # ----- discounts -----

    @Slot()
    def openDiscount(self) -> None:
        if self._can_edit() and self.sale.lines:
            self._discounting, self._weigh, self._line, self._entry = "code", None, None, ""
            self._emit()

    @Slot()
    def closeDiscount(self) -> None:
        self._discounting, self._entry = "", ""
        self._emit()

    @Slot()
    def adminDiscount(self) -> None:
        if self._discounting == "code":
            self._entry = ""
            self._ask_admin("discount")

    @Slot()
    def applyCode(self) -> None:
        if self._discounting != "code" or not self._can_edit() or not self._entry:
            return
        code, self._entry = self._entry, ""
        now = self.now()
        discount, wait = self._run_sync(lambda t: t.try_code(code, now))
        if wait:
            self._emit(f"Too many wrong codes. Wait {wait} seconds.")
            return
        if discount is None:
            self._emit("No discount has that code.")
            return
        self.sale.set_discount(discount)
        self._undo = None  # an older basket would bring its older discount
        self._discounting = ""
        self._emit()

    @Slot(bool)
    def discountByAmount(self, by_amount: bool) -> None:
        self._by_amount, self._entry = by_amount, ""
        self._emit()

    @Slot()
    def applyDiscount(self) -> None:
        discount = self._typed_discount()
        if self._discounting == "admin" and discount and self._can_edit():
            self.sale.set_discount(discount)
            self._undo = None  # an older basket would bring its older discount
            self._discounting, self._entry = "", ""
            self._emit()

    @Slot()
    def removeDiscount(self) -> None:
        if self._discounting and self._can_edit():
            self.sale.set_discount(None)
            self._undo = None  # an older basket would bring its older discount
            self._discounting, self._entry = "", ""
            self._emit()

    def _ask_admin(self, then: str) -> None:
        """Ask for the admin passcode, or on first set-up have one chosen."""
        admins = self._admins()
        if any(person.passcode for person in admins):
            self._lock = Lock("admin", then=then)
        else:
            self._lock = Lock("set", admins[0].name, then=then)
        self._emit()

    def _can_edit(self) -> bool:
        """The basket changes only on the sale screen, before any money is involved."""
        return self._screen == "sell" and not self.sale.frozen and self._ask is None

    def _show_last(self) -> None:
        self._cart_back = 0

    @Slot(str)
    def tap(self, key: str) -> None:
        if not self._can_edit():
            return
        product = self.products[key]
        if product.weighed:
            self._weigh, self._line, self._entry = key, None, ""
            self._emit()
            return
        def add() -> None:
            self.sale.add(product)
            self._undo = None
            self._show_last()

        self._within_stock(key, self.sale.in_basket(key) + ONE, add)

    def _within_stock(self, key: str, wanted: int, change: Callable[[], None]) -> None:
        """Make the change, asking first if it takes a counted item past its count."""
        stock = self.products[key].stock
        if stock is not None and wanted > stock and key not in self._allowed:
            self._ask = (key, change)
        else:
            change()
        self._emit()

    @Slot(bool)
    def answer(self, sell: bool) -> None:
        if self._ask is None:
            return
        key, change = self._ask
        self._ask = None
        if sell:
            self._allowed.add(key)
            change()
        self._emit()

    @Slot(str)
    def key(self, pressed: str) -> None:
        if pressed == "back":
            self._entry = self._entry[:-1]
        else:
            candidate = self._entry + pressed
            typing_code = (self._discounting == "code" and self._screen == "sell") or (
                self._new_code == "" and self._screen == "settings"
            )
            if typing_code:  # a code is plain digits
                if pressed.isdigit() and len(candidate) <= 8:
                    self._entry = candidate
                    self._emit()
                return
            quantity = self._weigh or self._line is not None or self._screen == "refund" or self._correcting
            places = 3 if quantity else 2
            try:
                parse_decimal(candidate if candidate != "." else "0.", places)
            except ValueError:
                return
            if len(candidate) <= 8:
                self._entry = candidate
        self._emit()

    @Slot()
    def acceptEntry(self) -> None:
        if not self._entry_view().get("valid") or not self._can_edit():
            return
        quantity = parse_decimal(self._entry, 3)
        index, weighing = self._line, self._weigh
        self._weigh, self._line, self._entry = None, None, ""
        if index is not None:
            line = self.sale.lines[index]
            key = line.product.key

            def change() -> None:
                self.sale.set_quantity(index, quantity)
                line.typed_weight = line.typed_weight or line.product.weighed
                self._undo = None

            self._within_stock(key, self.sale.in_basket(key) - line.quantity + quantity, change)
        elif weighing:

            def add() -> None:
                self.sale.add(self.products[weighing], quantity, typed_weight=True)
                self._undo = None
                self._show_last()

            self._within_stock(weighing, self.sale.in_basket(weighing) + quantity, add)

    @Slot(int)
    def typeQuantity(self, index: int) -> None:
        if self._can_edit():
            self._line, self._weigh, self._entry, self._discounting = index, None, "", ""
            self._emit()

    @Slot()
    def cancelEntry(self) -> None:
        self._weigh, self._line, self._entry = None, None, ""
        self._emit()

    @Slot(int, int)
    def step(self, index: int, by: int) -> None:
        line = self.sale.lines[index]
        quantity = line.quantity + by * ONE
        if self._can_edit() and quantity > 0:
            key = line.product.key
            wanted = self.sale.in_basket(key) - line.quantity + quantity

            def change() -> None:
                self.sale.set_quantity(index, quantity)
                self._undo = None

            if by > 0:
                self._within_stock(key, wanted, change)
            else:
                change()
                self._emit()

    @Slot(int)
    def remove(self, index: int) -> None:
        if not self._can_edit():
            return
        self._undo = self._basket()
        self._line = None
        self.sale.remove(index)
        if not self.sale.lines:  # a discount does not carry over to the next customer
            self.sale.discount, self._discounting = None, ""
        self._emit()

    @Slot()
    def clear(self) -> None:
        if not self._can_edit() or not self.sale.lines:
            return
        self._undo = self._basket()
        self._line = None
        self.sale.lines.clear()
        self.sale.discount, self._discounting = None, ""
        self._emit()

    def _basket(self) -> tuple[list[Line], Discount | None]:
        return [replace(line) for line in self.sale.lines], self.sale.discount

    @Slot()
    def undo(self) -> None:
        if self._undo is not None and self._can_edit():
            (self.sale.lines, self.sale.discount), self._undo = self._undo, None
            if self._line is not None:  # its position in the old list means nothing now
                self._line, self._entry = None, ""
            self._emit()

    # ----- paying -----

    def _split(self) -> int:
        typed = self._typed_cents()
        return min(typed, self.sale.due) if typed else self.sale.due

    @Slot(str)
    def payMode(self, mode: str) -> None:
        if self._busy:
            return
        if self.sale.pending:
            self._emit("Settle the card payment first.")
            return
        if mode == "card":
            if self.sale.due <= 0:
                return
            candidate = _clone_sale(self.sale)
            candidate.start_card("Debit", self._split())
            checkout, clerk = self._checkout, self._clerk

            def on_saved(_: None) -> None:
                self.sale.pending = candidate.pending
                self._pay = "card"
                self._entry = ""
                self._vouchers = 1
                self._emit()

            def on_failed(error: BaseException) -> None:
                self._emit(f"Check checkout {self._checkout}. Not saved: {error}")

            self._run_async(
                lambda t: t.save_pending(checkout, clerk, candidate),
                on_done=on_saved,
                on_error=on_failed,
                busy_text="Saving pending payment...",
            )
            return
        self._pay = mode
        if mode != "others":
            self._entry = ""
        self._vouchers = 1
        self._emit()

    @Slot(int)
    def quickCash(self, cents: int) -> None:
        if self._busy:
            return
        value = cents or self.sale.cash_due
        self._entry = f"{value // 100}.{value % 100:02d}"
        self._emit()

    @Slot()
    def acceptCash(self) -> None:
        if self._busy or not self._pay_view()["canAccept"]:
            return
        if self.sale.total == 0:  # discounted to nothing: saved with no payment
            self._finish_or_stay(0)
            return
        payment = self.sale.pay_cash(self._typed_cents() or 0)
        self._cash_moves += payment.applied
        self._entry = ""
        self._finish_or_stay(payment.change)

    @Slot(str)
    def cardResult(self, result: str) -> None:
        if self._busy or self.sale.pending is None:
            return
        if result == "approved":
            self.sale.settle_card(True)
            self._pay, self._entry = "cash", ""
            self._finish_or_stay(0)
        elif result == "declined":
            self.sale.settle_card(False)
            self._pay, self._entry = "cash", ""
            checkout, clerk = self._checkout, self._clerk
            if self.sale.frozen:
                snapshot_sale = _clone_sale(self.sale)
                self._run_async(
                    lambda t: t.save_pending(checkout, clerk, snapshot_sale),
                    on_done=lambda _: self._emit("Not approved. Nothing was taken."),
                    on_error=lambda err: self._emit(f"Check checkout {self._checkout}. Not saved: {err}"),
                    busy_text="Updating checkout...",
                )
            else:
                self._run_async(
                    lambda t: t.clear_pending(checkout),
                    on_done=lambda _: self._emit("Not approved. Nothing was taken."),
                    on_error=lambda err: self._emit(f"Check checkout {self._checkout}. Not saved: {err}"),
                    busy_text="Updating checkout...",
                )
        else:
            self._emit("Check the terminal's record before going on. This payment stays pending.")

    @Slot(int)
    def voucherStep(self, by: int) -> None:
        if self._busy:
            return
        self._vouchers = max(1, min(self._vouchers + by, 20))
        self._emit()

    @Slot()
    def acceptVouchers(self) -> None:
        if self._busy or not self._pay_view()["canVoucher"]:
            return
        self.sale.pay_vouchers(self._vouchers * demo.VOUCHER_VALUE)
        self._pay, self._entry = "cash", ""
        self._finish_or_stay(0)

    def _finish_or_stay(self, change: int) -> None:
        checkout, clerk = self._checkout, self._clerk
        snapshot_sale = _clone_sale(self.sale)
        if not self.sale.complete:
            if self.sale.frozen:
                self._run_async(
                    lambda t: t.save_pending(checkout, clerk, snapshot_sale),
                    on_done=lambda _: self._emit(),
                    on_error=lambda err: self._emit(f"Check checkout {self._checkout}. Not saved: {err}"),
                    busy_text="Saving partial payment...",
                )
            else:
                self._emit()
            return

        def on_saved(number: int) -> None:
            self._unsaved = None
            self._recovered = False
            self._saved = {"receipt": str(number), "total": money(self.sale.total), "change": money(change)}
            self._screen = "saved"
            self._emit()

        def on_failed(error: BaseException) -> None:
            self._unsaved = change
            self._emit(f"Check checkout {self._checkout}. Not saved: {error}")

        self._run_async(
            lambda t: t.complete(checkout, clerk, snapshot_sale),
            on_done=on_saved,
            on_error=on_failed,
            busy_text="Saving sale...",
        )

    @Slot()
    def saveAgain(self) -> None:
        if not self._busy and self._unsaved is not None:
            self._finish_or_stay(self._unsaved)

    @Slot()
    def refreshProducts(self) -> None:
        """Explicitly reload products and stock counts after a reload failure."""
        if self._busy:
            return

        def on_done(ok: bool) -> None:
            if ok:
                self._emit()
            else:
                self._emit(f"Could not refresh stock: {self._reload_error}")

        def on_error(error: BaseException) -> None:
            self._emit(f"Could not refresh stock: {error}")

        self._run_async(
            lambda t: t.reload_products(),
            on_done=on_done,
            on_error=on_error,
            busy_text="Refreshing stock...",
        )

    @Slot()
    def newSale(self) -> None:
        if self._busy:
            return
        if self._restore_pending():
            self._emit(self._message)
            return
        self.sale = self._new_sale()
        self._checkout = uuid4().hex
        self._recovered = False
        self._allowed, self._ask = set(), None
        self._screen = "sell" if self._clerk else "start"
        self._entry, self._undo, self._cart_back = "", None, 0
        self._line, self._weigh, self._discounting = None, None, ""
        self._emit()

    # ----- admin, refund, close -----

    @Slot(str)
    def pick(self, key: str) -> None:
        self._admin, self._pricing, self._entry = key, False, ""
        self._new_name, self._correcting = "", False
        self._emit()

    @Slot(int)
    def turnAdmin(self, by: int) -> None:
        last = (len(self.products) - 1) // ADMIN_ROWS
        self._admin_page = max(0, min(self._admin_page + by, last))
        self._emit()

    @Slot()
    def editPrice(self) -> None:
        self._pricing, self._entry, self._correcting = True, "", False
        self._emit()

    @Slot()
    def savePrice(self) -> None:
        typed = self._typed_cents()
        if not self._elevated or not self._pricing or not typed:
            return
        if self._new_name:
            category = self._category if self._category in demo.CATEGORIES[1:] else demo.CATEGORIES[1]
            changed = Product(uuid4().hex[:8], self._new_name, typed, category)
        else:
            changed = replace(self.products[self._admin], price=typed)
        if self._save(lambda t: t.put_product(changed)):
            self._admin, self._new_name = changed.key, ""
            self._admin_page = list(self.products).index(changed.key) // ADMIN_ROWS
            self._pricing, self._entry = False, ""
            self._emit()

    @Slot()
    def cycleTax(self) -> None:
        """Default, then no tax, then each rate in turn."""
        if not self._elevated:
            return
        p = self.products[self._admin]
        choices = ["", NO_TAX, *(r.key for r in self.tax.rates)]
        changed = replace(p, tax=choices[(choices.index(p.tax) + 1) % len(choices)])
        if self._save(lambda t: t.put_product(changed)):
            self._emit()

    # ----- product names and details -----

    @Slot()
    def newProduct(self) -> None:
        if self._elevated and self._screen == "admin":
            self._naming = Naming("new")
            self._pricing, self._correcting, self._entry, self._new_name = False, False, "", ""
            self._emit()

    @Slot()
    def renameProduct(self) -> None:
        if self._elevated and self._screen == "admin":
            self._naming = Naming("rename", self.products[self._admin].name)
            self._emit()

    @Slot(str)
    def nameKey(self, key: str) -> None:
        naming = self._naming
        if naming and len(key) == 1 and key in NAME_KEYS and len(naming.text) < NAME_LENGTH:
            naming.text += key.upper() if naming.shift or not naming.text else key
            naming.shift, naming.message = False, ""
            self._emit()

    @Slot()
    def nameBack(self) -> None:
        if self._naming:
            self._naming.text, self._naming.message = self._naming.text[:-1], ""
            self._emit()

    @Slot()
    def nameShift(self) -> None:
        if self._naming:
            self._naming.shift = not self._naming.shift
            self._emit()

    @Slot()
    def nameCancel(self) -> None:
        self._naming = None
        self._emit()

    @Slot()
    def nameOk(self) -> None:
        naming = self._naming
        if naming is None or not self._elevated:
            return
        name = " ".join(naming.text.split())
        if not name:
            naming.message = "Type a name."
        elif any(p.name.casefold() == name.casefold() and (naming.purpose == "new" or p.key != self._admin)
                 for p in self.products.values()):  # fmt: skip
            naming.message = f"There is already a product called {name}."
        elif naming.purpose == "new":
            self._naming, self._new_name, self._pricing, self._entry = None, name, True, ""
        else:
            changed = replace(self.products[self._admin], name=name)
            if self._save(lambda t: t.put_product(changed)):
                self._naming = None
            else:
                naming.message = self._message
        self._emit()

    def _change_product(self, **changes: object) -> None:
        if not self._elevated or self._screen != "admin":
            return
        changed = replace(self.products[self._admin], **changes)  # type: ignore[arg-type]
        if self._save(lambda t: t.put_product(changed)):
            self._emit()

    @Slot()
    def cycleCategory(self) -> None:
        choices = demo.CATEGORIES[1:]
        current = self.products[self._admin].category
        at = choices.index(current) + 1 if current in choices else 0
        self._change_product(category=choices[at % len(choices)])

    @Slot()
    def toggleWeighed(self) -> None:
        product = self.products[self._admin]
        if product.stock is not None:  # a count of pieces is not a count of kilograms
            self._emit("Turn Count stock off first, then count again in the new unit.")
            return
        self._change_product(weighed=not product.weighed, unit="" if product.weighed else "kg")

    @Slot()
    def toggleVoucherOk(self) -> None:
        self._change_product(voucher_ok=not self.products[self._admin].voucher_ok)

    @Slot()
    def toggleHidden(self) -> None:
        self._change_product(hidden=not self.products[self._admin].hidden)

    @Slot()
    def startCorrection(self) -> None:
        if self._elevated and self.products[self._admin].stock is not None:
            self._correcting, self._pricing, self._entry, self._new_name = True, False, "", ""
            self._emit()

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
        if self._save(lambda t: t.correct_stock(self._admin, counted)):
            self._correcting, self._entry = False, ""
            self._emit()

    # ----- discount codes -----

    @Slot()
    def startCode(self) -> None:
        if self._elevated and len(self._codes) < 4:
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
        saved = replace(discount, label=f"Code {code}")
        if self._save(lambda t: t.put_code(code, saved)):
            self._new_code, self._entry = None, ""
            self._emit()

    @Slot(str)
    def removeCode(self, code: str) -> None:
        if self._elevated and self._save(lambda t: t.put_code(code, None)):
            self._emit()

    # ----- tax settings -----

    def _set_tax(self, **changes: object) -> None:
        if not self._elevated:
            return
        settings = replace(self.tax, **changes)  # type: ignore[arg-type]
        if self._save(lambda t: t.set_tax(settings)):
            self.sale.tax = self.tax  # lines already in the basket keep their rate
            self._emit()

    @Slot()
    def toggleTax(self) -> None:
        self._set_tax(enabled=not self.tax.enabled)

    @Slot()
    def toggleTaxIncluded(self) -> None:
        self._set_tax(included=not self.tax.included)

    @Slot(str)
    def defaultRate(self, key: str) -> None:
        self._set_tax(default=key)

    @Slot(str)
    def editRate(self, key: str) -> None:
        self._rate, self._entry, self._new_code = key, "", None
        self._emit()

    @Slot()
    def saveRate(self) -> None:
        typed = self._typed_cents()  # two decimals of a percent are hundredths of it
        if self._rate is None or typed is None or typed > 10000:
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
        self._rate, self._entry, self._new_code = rate.key, "", None
        self._set_tax(rates=(*self.tax.rates, rate))

    @Slot()
    def toggleCounted(self) -> None:
        if not self._elevated:
            return
        p = self.products[self._admin]
        changed = replace(p, stock=0 if p.stock is None else None)
        if self._save(lambda t: t.put_product(changed)):
            self._emit()

    @Slot(int)
    def receive(self, units: int) -> None:
        if self._elevated and self._save(lambda t: t.receive(self._admin, units)):
            self._emit()

    # ----- past sales and refunds -----

    def _desk_does(self, act: Callable[[], str | None]) -> None:
        """Run one action on the Sales screen, which needs the admin passcode."""
        if self._elevated and self._screen == "refund":
            self._emit(act() or "")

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
                self._cash_moves -= self._desk.done.cash  # it left the drawer
            return problem

        self._desk_does(act)

    @Slot()
    def saveCount(self) -> None:
        typed = self._typed_cents()
        if typed is None:
            return
        self._counted, self._count_at, self._entry = typed, self._cash_moves, ""
        self._emit()
