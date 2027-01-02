"""Payouts to workers and suppliers: the till's own checks, and one visit to the Payouts screen. No Qt."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import date, datetime
from typing import Any
from uuid import uuid4

from ..data.payouts import PayoutStore, Receipt
from ..data.reports import local
from ..domain.money import money, parse_decimal, quantity_text
from ..domain.payouts import (
    CASH,
    MAX_RATE,
    NAME_LENGTH,
    NOTE_LENGTH,
    PERIODS,
    SOURCES,
    Order,
    Payee,
    PayeeKind,
    PayeeTotal,
    Payout,
    Period,
    Rate,
    by_time,
    check_order,
    clock_minutes,
    hours_of,
    paid_out,
    pay_for,
    period,
    tidy,
    time_text,
)
from ..domain.reports import export_csv, payout_table
from ..domain.sale import Product, part_of_a_piece
from .access import Attempt
from .till import Till, writing

KINDS = 4  # kinds of payee on one page of the pay screen
PAYEES = 10  # payees on one page there
RATES = 5  # rates on one page there
STOCK_ROWS = 7  # products, or lots received, on one page
SETUP_ROWS = 8  # payees, kinds or rates on one page of the lists the owner edits
HISTORY = 7  # payouts on one page
TOTALS = 8  # payees on one page of the totals
REASONS = ("Wrong amount", "Wrong person", "Paid twice", "Money not taken")
TABS = ("pay", "history", "payees", "kinds", "rates")
SOURCE_NAMES = {"cash": "Cash drawer", "other": "Other"}


def clean_name(name: str) -> str:
    cleaned = tidy(name)
    if not cleaned:
        raise ValueError("Type a name.")
    if len(cleaned) > NAME_LENGTH:
        raise ValueError(f"Use {NAME_LENGTH} letters or fewer.")
    return cleaned


class PayoutService:
    """What the till allows. Payouts need an admin passcode, or the clerk's own within limits; reversals are admin-only."""

    def __init__(self, till: Till, cash_step: int) -> None:
        self.till = till
        self.cash_step = cash_step
        self.book = PayoutStore(till.store)
        self.kinds: dict[int, PayeeKind] = {}
        self.payees: dict[int, Payee] = {}
        self.rates: dict[int, Rate] = {}
        self._read()

    def _read(self) -> None:
        self.kinds = {kind.id: kind for kind in self.book.kinds()}
        self.payees = {payee.id: payee for payee in self.book.payees()}
        self.rates = {rate.id: rate for rate in self.book.rates()}

    # ----- what the owner sets up -----

    def put_kind(self, kind: PayeeKind) -> int:
        """Add a kind of payee (id 0) or change one. Past payouts keep the name they were made with."""
        kind = replace(kind, name=clean_name(kind.name))
        if any(k.id != kind.id and k.name.casefold() == kind.name.casefold() for k in self.kinds.values()):
            raise ValueError(f"There is already a kind called {kind.name}.")
        with writing():
            number = self.book.put_kind(kind)
        self._read()
        return number

    def put_payee(self, payee: Payee) -> int:
        payee = replace(payee, name=clean_name(payee.name))
        if payee.kind_id not in self.kinds:
            raise ValueError("Choose a kind first.")
        for other in self.payees.values():
            same = (other.kind_id, other.name.casefold()) == (payee.kind_id, payee.name.casefold())
            if same and other.id != payee.id:
                off = "" if other.active else " It is switched off under Payees."
                raise ValueError(f"{other.name} is already in {self.kinds[other.kind_id].name}.{off}")
        with writing():
            number = self.book.put_payee(payee)
        self._read()
        return number

    def put_rate(self, rate: Rate) -> int:
        rate = replace(rate, unit=clean_name(rate.unit))
        if type(rate.cents) is not int or not 0 < rate.cents <= MAX_RATE:
            raise ValueError(f"A rate is from $0.01 to {money(MAX_RATE)}.")
        if rate.kind_id is not None and rate.kind_id not in self.kinds:
            raise ValueError("Choose a kind first.")
        with writing():
            number = self.book.put_rate(rate)
        self._read()
        return number

    def delete(self, what: str, number: int) -> None:
        """Remove a payee, kind or rate that nothing relies on. Payouts keep their own copies of names."""
        if what == "payees":
            if self.book.paid(number):
                raise ValueError(f"{self.payees[number].name} has payouts on record. Switch them off instead.")
        elif what == "kinds":
            used: list[Payee | Rate] = [*self.payees.values(), *self.rates.values()]
            if any(one.kind_id == number for one in used):
                raise ValueError(f"{self.kinds[number].name} has payees or rates. Delete or move those first.")
        table = {"payees": "payee", "kinds": "payee_kind", "rates": "payout_rate"}[what]
        with writing():
            self.book.delete(table, number)
        self._read()

    # ----- paying -----

    def _approve(
        self, clerk: str, code: str, now: float, *, verified: tuple[Attempt, str] | None = None
    ) -> tuple[Attempt, str]:
        if clerk not in self.till.people:
            raise ValueError("that is not a clerk on this till")
        if verified is not None:
            return verified
        return self.till.try_passcode(self.till.admins(), code, now)

    def pay(
        self,
        request: str,
        order: Order,
        clerk: str,
        code: str,
        now: float,
        *,
        verified: tuple[Attempt, str] | None = None,
    ) -> tuple[Payout | None, Attempt, str]:
        """Record one payout, with the stock received for it, then open the drawer if it is paid in cash.

        Requires an admin passcode, or the clerk's own passcode when self-approving within configured
        per-payout and daily limits; without an accepted passcode nothing is written or opened. The
        passcode covers this one payout. Repeating a request neither pays nor opens the drawer again.
        """
        order = replace(order, note=tidy(order.note))
        paid = check_order(order, self.cash_step)
        attempt, problem = self._approve(clerk, code, now, verified=verified)
        if attempt.person is None:
            return None, attempt, problem
        by = attempt.person
        # A repeat of a payout already recorded is not counted against the limit a second time.
        if not by.admin and (by.name != clerk or (not self.book.recorded(request) and self.refusal(clerk, paid))):
            raise ValueError("an admin has to allow this payout")
        with writing():
            payout, new = self.book.save(request, order, paid, clerk, attempt.person.name)
        keys = [key for key, _ in order.received]
        problem = f"{problem} {self.till.saved(keys, cash=new and payout.source == CASH)}".strip()
        return payout, attempt, problem

    def paid_today(self, clerk: str) -> int:
        """What this clerk has paid out today on their own passcode, reversed payouts left out."""
        today = local(self.till.store.clock()).date()
        return self.book.paid_by(clerk, period("day", today).bounds())

    def refusal(self, clerk: str, amount: int) -> str:
        """Why this clerk may not pay this amount without an admin, or nothing when they may."""
        per, daily = self.till.clerk_limits(clerk)
        if amount > per:
            return f"over the {money(per)} limit for one payout"
        if daily and (paid := self.paid_today(clerk)) + amount > daily:
            return f"over the {money(daily)} daily limit, with {money(paid)} paid today"
        return ""

    def reverse(
        self,
        request: str,
        number: int,
        clerk: str,
        reason: str,
        code: str,
        now: float,
        *,
        verified: tuple[Attempt, str] | None = None,
    ) -> tuple[Payout | None, Attempt, str]:
        """Undo a payout with a linked entry; only an admin passcode can reverse a payout. The stock it brought stays."""
        reason = tidy(reason)
        if not reason or len(reason) > NOTE_LENGTH:
            raise ValueError("a reversal needs a reason")
        attempt, problem = self._approve(clerk, code, now, verified=verified)
        if attempt.person is None:
            return None, attempt, problem
        if not attempt.person.admin:
            raise ValueError("only an admin can reverse a payout")
        with writing():
            entry, new = self.book.reverse(request, number, clerk, reason, attempt.person.name)
        return entry, attempt, f"{problem} {self.till.saved(cash=new and entry.source == CASH)}".strip()


def _pages(count: int, size: int) -> int:
    return max((count - 1) // size + 1, 1)


def _worked_out(rate: int | None, unit: str, quantity: int | None) -> str:
    if rate is None or quantity is None:
        return ""
    amount = time_text(quantity) if by_time(unit) else quantity_text(quantity)
    return f"{amount} \u00d7 {money(rate)} per {unit}"


class PayoutDesk:
    """One visit to the Payouts screen. Nothing is paid until `pay` or `reverse` is given a passcode.

    `typed` is what the keypad shows. The screen hands it in before each action and takes it back after.
    """

    def __init__(self, service: PayoutService, today: Callable[[], date]) -> None:
        self.service = service
        self.today = today
        self.typed = ""
        self.tab = "pay"
        self.pages: dict[str, int] = {}
        kinds = self._kinds()
        self.kind = kinds[0].id if kinds else 0  # whose payees are listed
        self.done: Payout | None = None  # what was just recorded
        self.trouble = ""  # what went wrong after it was recorded
        self.unit = "day"  # the period looked back on
        self.back = 0
        self.payee_filter = ""
        self.kind_filter = ""
        self.source_filter = ""
        self.looking: int | None = None  # the payout looked at
        self.reversing = False
        self.reason = ""
        self._undo = uuid4().hex
        self.edited = 0  # the payee, kind or rate picked in the lists the owner edits
        self.deleting = 0  # the one a first tap of Delete asks about
        self.clerk_only = False  # a clerk is paying: no history, lists or new payees
        self.pricing = False  # its price is being typed
        self.new_unit = ""  # a new rate waiting for its price
        self._blank()

    def _blank(self) -> None:
        """Start a new payout."""
        self.stage = "payee"  # "payee", "amount" or "stock"
        self.payee = 0
        self.rate: int | None = None
        self.by_hand = False  # the amount is typed, with no rate
        self.amount_text = ""
        self.source = CASH
        self.note = ""
        self.received: dict[str, int] = {}
        self.receipts: set[int] = set()
        self._delivery_receipts: set[int] = set()
        self._pending_receipts: set[int] = set()
        self._pending_amount_cents: int | None = None
        self._amount_prefilled = False
        self.stock_mode = "now"  # "now", or "before" for lots already received
        self.counting = ""  # the product whose quantity is being typed
        self.reviewing = False
        self.request = uuid4().hex  # one per payout, so that trying again cannot pay twice

    # ----- what is there to choose from -----

    def _kinds(self) -> list[PayeeKind]:
        return [kind for kind in self.service.kinds.values() if kind.active]

    def _payees(self) -> list[Payee]:
        return [p for p in self.service.payees.values() if p.active and p.kind_id == self.kind]

    def _rates(self) -> list[Rate]:
        payee = self.service.payees.get(self.payee)
        kind = payee.kind_id if payee else 0
        return [r for r in self.service.rates.values() if r.active and r.kind_id in (None, kind)]

    def _counted(self) -> list[Product]:
        return [p for p in self.service.till.products.values() if p.stock is not None]

    def _brings_stock(self) -> bool:
        payee = self.service.payees.get(self.payee)
        return payee is not None and self.service.kinds[payee.kind_id].brings_stock

    def _page(self, name: str, count: int, size: int) -> int:
        return min(self.pages.get(name, 0), _pages(count, size) - 1)

    def turn(self, name: str, by: int) -> None:
        """Turn the pages of one list. The view keeps it within what there is."""
        self.pages[name] = max(self.pages.get(name, 0) + by, 0)

    # ----- a new payout -----

    @property
    def wants_quantity(self) -> bool:
        """Whether the keypad is for a quantity, with up to three decimals, and not for money."""
        return self.tab == "pay" and (self.stage == "stock" or (self.stage == "amount" and self.rate is not None))

    @property
    def wants_time(self) -> bool:
        """Whether the keypad is for hours and minutes."""
        if self.tab != "pay" or self.stage != "amount" or self.rate is None:
            return False
        rate = self.service.rates.get(self.rate)
        return rate is not None and by_time(rate.unit)

    def _go(self, stage: str) -> None:
        if self.stage == "amount":
            if self.typed != self.amount_text:
                self._amount_prefilled = False
            self.amount_text = self.typed
        self.stage, self.counting = stage, ""
        self.typed = self.amount_text if stage == "amount" else ""

    def _open(self) -> bool:
        """Whether the payout being made can still be changed."""
        return self.tab == "pay" and self.done is None and not self.reviewing

    def choose_tab(self, tab: str) -> None:
        if tab not in TABS or tab == self.tab or self.clerk_only:
            return
        self.finish()
        if self.tab == "pay":  # what was entered waits there, to be reviewed again
            if self.stage == "amount" and not self.reviewing:
                if self.typed != self.amount_text:
                    self._amount_prefilled = False
                self.amount_text = self.typed
            self.reviewing, self.counting = False, ""
        self.tab = tab
        self.deleting = 0
        self.typed = self.amount_text if tab == "pay" and self.stage == "amount" else ""
        self.looking, self.reversing, self.reason = None, False, ""
        self.edited, self.pricing, self.new_unit = 0, False, ""

    def choose_kind(self, number: int) -> None:
        if self._open() and number in self.service.kinds:
            self.kind = number
            self.pages["payees"] = 0

    def choose_payee(self, number: int) -> None:
        payee = self.service.payees.get(number)
        if not self._open() or payee is None or not payee.active:
            return
        if number != self.payee:
            old = self.service.payees.get(self.payee)
            self.payee, self.kind = number, payee.kind_id
            if old is None or old.kind_id != payee.kind_id:  # other rates, and perhaps no stock
                self.rate, self.by_hand, self.amount_text, self.typed = None, False, "", ""
                self.received, self.receipts = {}, set()
                self._amount_prefilled = False
            if not self._rates():
                self.by_hand = True
            if self._pending_receipts and self._brings_stock():
                self.receipts = set(self._pending_receipts)
                self._delivery_receipts = set(self._pending_receipts)
                self.stock_mode = "before"
                self._pending_receipts = set()
                if self._pending_amount_cents is not None and self._pending_amount_cents > 0:
                    self.rate = None
                    self.by_hand = True
                    self.amount_text = f"{self._pending_amount_cents / 100:.2f}"
                    self._amount_prefilled = True
                self._pending_amount_cents = None
                self._go("stock")
                return
        self._go("amount")

    def prepare_delivery_payout(
        self, supplier: str, movement_ids: Sequence[int], total_cents: int | None = None
    ) -> None:
        """Pre-fill a new payout from a just-received delivery batch with receipts ready to link.

        Auto-selects a payee only when exactly one active stock-bringing payee matches ``supplier``.
        Prefills the amount only when ``total_cents`` is a positive complete valuation; when
        ``total_cents`` is ``None`` (incomplete valuation) or non-positive, leaves the amount blank
        so the user must enter a deliberate amount.
        """
        self.done = None
        self.trouble = ""
        self.tab = "pay"
        self._blank()
        ids = set(movement_ids)
        wanted = supplier.strip().casefold()
        matches: list[Payee] = []
        if wanted:
            for payee in self.service.payees.values():
                if not payee.active:
                    continue
                kind = self.service.kinds.get(payee.kind_id)
                if kind is not None and kind.active and kind.brings_stock and payee.name.casefold() == wanted:
                    matches.append(payee)
        matched = matches[0] if len(matches) == 1 else None
        prefill_cents = total_cents if total_cents is not None and total_cents > 0 else None
        if matched is not None:
            self.choose_payee(matched.id)
            self.receipts = set(ids)
            self._delivery_receipts = set(ids)
            self.stock_mode = "before"
            if prefill_cents is not None:
                self.rate = None
                self.by_hand = True
                self.amount_text = f"{prefill_cents / 100:.2f}"
                self.typed = self.amount_text
                self._amount_prefilled = True
            self._go("stock")
            return
        stock_kind = next((k for k in self._kinds() if k.brings_stock), None)
        if stock_kind is not None:
            self.kind = stock_kind.id
            self.pages["payees"] = 0
        self._pending_receipts = ids
        self._pending_amount_cents = prefill_cents

    def change_payee(self) -> None:
        if self._open():
            self._go("payee")

    def choose_rate(self, number: int) -> None:
        """Pay by a saved rate, or 0 to type the amount."""
        if not self._open() or self.stage != "amount" or (number and number not in self.service.rates):
            return
        new_rate = number or None
        new_by_hand = not number
        if new_rate == self.rate and new_by_hand == self.by_hand:
            return
        if bool(number) != (self.rate is not None):  # hours are not dollars
            self.typed = ""
        self.rate, self.by_hand = new_rate, new_by_hand
        self._amount_prefilled = False

    def pay_from(self, source: str) -> None:
        if self._open() and source in SOURCES:
            self.source = source

    def set_note(self, note: str) -> None:
        if self._open():
            self.note = tidy(note)[:NOTE_LENGTH]

    # ----- the stock it pays for -----

    def open_stock(self) -> None:
        if self._open() and self._brings_stock():
            self._go("stock")

    def close_stock(self) -> None:
        if self._open() and self.stage == "stock":
            self._go("amount")

    def stock_by(self, mode: str) -> None:
        if self._open() and mode in ("now", "before"):
            self.stock_mode, self.counting, self.typed = mode, "", ""

    def count_product(self, key: str) -> None:
        """Type how much of a counted product came. An empty key leaves the keypad."""
        if self._open() and self.stage == "stock" and (not key or key in {p.key for p in self._counted()}):
            self.counting, self.typed = key, ""

    def set_received(self) -> str:
        if not self._open() or not self.counting:
            return ""
        try:
            quantity = parse_decimal(self.typed, 3)
        except ValueError:
            return "Type a quantity."
        product = self.service.till.products[self.counting]
        if part_of_a_piece(quantity, product.weighed, product.decimals):
            return "Use at most two decimal places." if product.decimals else "Receive whole items."
        before = self.received.get(product.key)
        if quantity:
            self.received[product.key] = quantity
        else:  # nothing came after all
            self.received.pop(product.key, None)
        if self.received.get(product.key) != before and self._amount_prefilled:
            self.amount_text = ""
            self._amount_prefilled = False
        self.counting, self.typed = "", ""
        return ""

    def toggle_receipt(self, number: int) -> None:
        if self._open() and self.stage == "stock":
            self.receipts ^= {number}
            if self._amount_prefilled:
                self.amount_text = ""
                self._amount_prefilled = False

    # ----- review and pay -----

    def _amount_text(self) -> str:
        """The amount or quantity: on the keypad while it is typed, and kept apart from it after that."""
        return self.typed if self.stage == "amount" and not self.reviewing else self.amount_text

    def _time_hint(self) -> str:
        """Clarify single-digit minutes like 7:5 without blocking the user from typing a second digit."""
        if not self.wants_time:
            return ""
        hours, sep, mins = self._amount_text().partition(":")
        if not sep or not hours.isdigit() or len(mins) != 1 or not mins.isascii() or not mins.isdigit():
            return ""
        if "1" <= mins <= "5":
            return f"Counts as {hours} h 0{mins} min — type two digits for minutes (like {hours}:0{mins} or {hours}:{mins}0)."
        return f"Counts as {hours} h 0{mins} min — type two digits for minutes (like {hours}:0{mins})."

    def _order(self) -> tuple[Order | None, str]:
        """The payout as entered, or what is still missing."""
        if not self.payee:
            return None, "Pick who is paid."
        rate = self.service.rates.get(self.rate) if self.rate is not None else None
        if rate is None and not self.by_hand:
            return None, "Pick a rate, or type an amount."
        text = self._amount_text()
        try:
            if rate and by_time(rate.unit):
                number = hours_of(clock_minutes(text))
            else:
                number = parse_decimal(text, 3 if rate else 2)
        except ValueError:
            number = 0
        if not number:
            if rate and by_time(rate.unit):
                return None, "Type the hours, then : and the minutes."
            return None, f"Type the number of units ({rate.unit})." if rate else "Type an amount above zero."
        order = Order(
            self.payee,
            pay_for(rate.cents, rate.unit, number) if rate else number,
            self.source,
            self.note,
            rate.cents if rate else None,
            rate.unit if rate else "",
            number if rate else None,
            tuple(self.received.items()),
            tuple(sorted(self.receipts)),
        )
        try:
            check_order(order, self.service.cash_step)
        except ValueError as error:
            problem = str(error)
            return None, problem[:1].upper() + problem[1:] + "."
        return order, ""

    def review(self) -> str:
        if not self._open():
            return ""
        if self.counting:
            return "Press Set or Cancel on the quantity first."
        order, problem = self._order()
        if order is not None:
            self._go(self.stage)
            self.reviewing = True
        return problem

    def change(self) -> None:
        """Back from the review to what was entered."""
        if self.reviewing and self.done is None:
            self.reviewing = False
            self.stage = "payee"
            self._go("amount")

    def amount_due(self) -> int:
        """What the payout under review comes to, or 0 when none is."""
        order = self._order()[0] if self.reviewing and not self.reversing else None
        return paid_out(order.amount, order.source, self.service.cash_step) if order else 0

    def question(self) -> str:
        """What the admin is asked to allow, or nothing when there is nothing to pay or reverse."""
        if self.done is not None:
            return ""
        if self.reversing and self.looking is not None:
            wrong = self.service.book.payout(self.looking)
            return f"Reverse {money(wrong.paid)} paid to {wrong.payee}" if self.reason else ""
        order, _ = self._order()
        if not self.reviewing or order is None:
            return ""
        paid = paid_out(order.amount, order.source, self.service.cash_step)
        return f"Pay {money(paid)} to {self.service.payees[order.payee_id].name}"

    def confirm(
        self, clerk: str, code: str, now: float, *, verified: tuple[Attempt, str] | None = None
    ) -> tuple[Attempt, str]:
        """Record what `question` named, with the passcode typed for it."""
        if not self.question():
            raise ValueError("there is nothing to record")
        if self.reversing and self.looking is not None:
            made, attempt, problem = self.service.reverse(
                self._undo, self.looking, clerk, self.reason, code, now, verified=verified
            )
        else:
            order, _ = self._order()
            assert order
            made, attempt, problem = self.service.pay(self.request, order, clerk, code, now, verified=verified)
        if made is None:
            return attempt, problem
        self.done, self.trouble = made, problem
        return attempt, ""

    def finish(self) -> None:
        """Leave the record just made. After a payout the next one starts; after a reversal, the list is back."""
        if self.done is None:
            return
        self.typed, self.trouble = "", ""
        if self.done.reverses:
            self.looking, self.reversing, self.reason = None, False, ""
            self._undo = uuid4().hex
        else:
            self._blank()
        self.done = None

    # ----- looking back -----

    def _period(self) -> Period:
        return period(self.unit, self.today(), self.back)

    def look_by(self, unit: str) -> None:
        if unit in PERIODS and not self.reversing:
            self.unit, self.back, self.looking = unit, 0, None
            self.pages["history"] = self.pages["totals"] = 0

    def look_back(self, by: int) -> None:
        if not self.reversing:
            self.back, self.looking = max(self.back + by, 0), None
            self.pages["history"] = self.pages["totals"] = 0

    def _history_kinds(self) -> list[str]:
        seen = [kind.name for kind in self.service.kinds.values()]
        for kind in self.service.book.kinds_between(self._period().bounds()):
            if kind and kind not in seen:
                seen.append(kind)
        return seen

    def set_payee_filter(self, query: str) -> None:
        if self.tab == "history" and not self.reversing:
            self.payee_filter, self.looking = tidy(query), None
            self.pages["history"] = self.pages["totals"] = 0

    def next_kind_filter(self) -> None:
        if self.tab == "history" and not self.reversing:
            choices = ["", *self._history_kinds()]
            at = choices.index(self.kind_filter) + 1 if self.kind_filter in choices else 0
            self.kind_filter, self.looking = choices[at % len(choices)], None
            self.pages["history"] = self.pages["totals"] = 0

    def next_source_filter(self) -> None:
        if self.tab == "history" and not self.reversing:
            choices = ["", *SOURCES]
            at = choices.index(self.source_filter) + 1 if self.source_filter in choices else 0
            self.source_filter, self.looking = choices[at % len(choices)], None
            self.pages["history"] = self.pages["totals"] = 0

    def reset_history_filters(self) -> None:
        if self.tab == "history" and not self.reversing:
            self.payee_filter, self.kind_filter, self.source_filter, self.looking = "", "", "", None
            self.pages["history"] = self.pages["totals"] = 0

    @staticmethod
    def _history_export_name(found: Period) -> str:
        slug = re.sub(r"[^a-z0-9]+", "-", found.label.lower()).strip("-")
        return f"payouts-{slug or found.first.isoformat()}.csv"

    def history_export_name(self) -> str:
        return self._history_export_name(self._period())

    def export_history_csv(self, made_at: datetime) -> tuple[str, str]:
        return self.prepare_history_export(made_at)()

    def prepare_history_export(self, made_at: datetime) -> Callable[[], tuple[str, str]]:
        """Snapshot export parameters on the UI thread and return a worker callable to build the CSV."""
        found = self._period()
        bounds = found.bounds()
        payee_filter = self.payee_filter
        kind_filter = self.kind_filter
        source_filter = self.source_filter
        file_name = self._history_export_name(found)
        about = [("Period", found.label)]
        if payee_filter:
            about.append(("Payee filter", payee_filter))
        if kind_filter:
            about.append(("Kind filter", kind_filter))
        if source_filter:
            about.append(("Source filter", SOURCE_NAMES[source_filter]))
        about.append(("Made", made_at.strftime("%Y-%m-%d %H:%M")))
        till = self.service.till
        snapshot: list[Payout] | None = (
            self.service.book.all_between(bounds, payee=payee_filter, kind=kind_filter, source=source_filter)
            if till.backups is None
            else None
        )

        def build() -> tuple[str, str]:
            if snapshot is not None:
                payouts = snapshot
            else:
                with till.open_readonly_store() as store:
                    payouts = PayoutStore(store).all_between(
                        bounds, payee=payee_filter, kind=kind_filter, source=source_filter
                    )
            table = payout_table("payout", payouts, local)
            return file_name, export_csv(table, about)

        return build

    def look_at(self, number: int) -> None:
        """Show one payout, or with 0 the totals again."""
        if self.tab == "history" and not self.reversing:
            self.looking = number or None

    def start_reversal(self) -> None:
        if self.tab == "history" and self.looking is not None:
            wrong = self.service.book.payout(self.looking)
            if not wrong.reverses and not wrong.reversed_by:
                self.reversing, self.reason, self._undo = True, "", uuid4().hex

    def stop_reversal(self) -> None:
        if self.done is None:
            self.reversing, self.reason = False, ""

    def set_reason(self, reason: str) -> str:
        if not self.reversing or self.done is not None:
            return ""
        cleaned = tidy(reason)
        if not cleaned:
            return "Type a reason."
        if len(cleaned) > NOTE_LENGTH:
            return f"Use {NOTE_LENGTH} letters or fewer."
        self.reason = cleaned
        return ""

    # ----- payees, kinds and rates -----

    def pick(self, number: int) -> None:
        self.edited, self.pricing, self.new_unit, self.typed = number, False, "", ""
        self.deleting = 0

    def delete(self) -> str:
        """The first tap asks, the second deletes."""
        if not self.edited or self.tab not in ("payees", "kinds", "rates"):
            return ""
        if self.deleting != self.edited:
            self.deleting = self.edited
            return ""
        self.deleting = 0
        try:
            self.service.delete(self.tab, self.edited)
        except ValueError as error:
            return str(error)
        self.edited = 0
        if self.payee and self.payee not in self.service.payees:
            self._blank()
        self._drop_hidden()
        return ""

    def add(self, name: str) -> str:
        """Add what the open tab lists. A payee added on the pay screen is picked at once."""
        if self.clerk_only:
            return "An admin adds payees."
        try:
            if self.tab == "rates":  # its price comes next
                self.new_unit, self.edited, self.pricing, self.typed = clean_name(name), 0, True, ""
            elif self.tab == "kinds":
                self.edited = self.service.put_kind(PayeeKind(0, name))
                self.kind = self.kind or self.edited
                self._turn_to_edited()
            else:
                kind = self.kind
                if self.tab == "payees" and self.edited:
                    kind = self.service.payees[self.edited].kind_id
                number = self.service.put_payee(Payee(0, kind, name))
                if self.tab == "pay":
                    self.choose_payee(number)
                    self.pages["payees"] = [p.id for p in self._payees()].index(number) // PAYEES
                else:
                    self.edited = number
                    self._turn_to_edited()
        except ValueError as error:
            return str(error)
        return ""

    def _turn_to_edited(self) -> None:
        """Show the page of the list that has what was just added or renamed."""
        lists: dict[str, list[int]] = {
            "payees": list(self.service.payees), "kinds": list(self.service.kinds), "rates": list(self.service.rates)
        }  # fmt: skip
        self.pages[self.tab] = lists[self.tab].index(self.edited) // SETUP_ROWS

    def rename(self, name: str) -> str:
        try:
            if self.tab == "payees":
                self.service.put_payee(replace(self.service.payees[self.edited], name=name))
                self._turn_to_edited()  # they are listed by name
            elif self.tab == "kinds":
                self.service.put_kind(replace(self.service.kinds[self.edited], name=name))
            elif self.tab == "rates":
                self.service.put_rate(replace(self.service.rates[self.edited], unit=name))
        except ValueError as error:
            return str(error)
        return ""

    def toggle_active(self) -> None:
        if not self.edited:
            return
        if self.tab == "payees":
            payee = self.service.payees[self.edited]
            self.service.put_payee(replace(payee, active=not payee.active))
        elif self.tab == "kinds":
            kind = self.service.kinds[self.edited]
            self.service.put_kind(replace(kind, active=not kind.active))
        elif self.tab == "rates":
            rate = self.service.rates[self.edited]
            self.service.put_rate(replace(rate, active=not rate.active))
        self._drop_hidden()

    def _drop_hidden(self) -> None:
        """Take what has just been switched off out of the payout being made."""
        payee = self.service.payees.get(self.payee)
        if payee and not (payee.active and self.service.kinds[payee.kind_id].active):
            self._blank()
        elif self.rate is not None and self.rate not in {rate.id for rate in self._rates()}:
            self.rate, self.by_hand, self.amount_text = None, not self._rates(), ""
        kinds = self._kinds()
        if self.kind not in {kind.id for kind in kinds}:
            self.kind = kinds[0].id if kinds else 0

    def toggle_stock(self) -> None:
        if self.tab == "kinds" and self.edited:
            kind = self.service.kinds[self.edited]
            self.service.put_kind(replace(kind, brings_stock=not kind.brings_stock))
            if not self._brings_stock():
                self.received, self.receipts = {}, set()

    def next_kind(self) -> str:
        """Move a payee to the next kind, or a rate to the next kind it is for."""
        kinds = [kind.id for kind in self._kinds()]
        try:
            if self.tab == "payees" and self.edited and kinds:
                payee = self.service.payees[self.edited]
                at = kinds.index(payee.kind_id) + 1 if payee.kind_id in kinds else 0
                self.service.put_payee(replace(payee, kind_id=kinds[at % len(kinds)]))
            elif self.tab == "rates" and self.edited:
                rate = self.service.rates[self.edited]
                choices: list[int | None] = [None, *kinds]
                at = choices.index(rate.kind_id) + 1 if rate.kind_id in choices else 0
                self.service.put_rate(replace(rate, kind_id=choices[at % len(choices)]))
        except ValueError as error:
            return str(error)
        self._drop_hidden()
        return ""

    def edit_price(self) -> None:
        if self.tab == "rates" and self.edited:
            self.pricing, self.typed = True, ""

    def save_price(self) -> str:
        if self.tab != "rates" or not self.pricing:
            return ""
        try:
            cents = parse_decimal(self.typed, 2)
        except ValueError:
            cents = 0
        try:
            if self.new_unit:
                self.edited = self.service.put_rate(Rate(0, self.new_unit, cents))
                self._turn_to_edited()
            else:
                self.service.put_rate(replace(self.service.rates[self.edited], cents=cents))
        except ValueError as error:
            return str(error)
        self.pricing, self.new_unit, self.typed = False, "", ""
        return ""

    # ----- what the screen reads -----

    def view(self) -> dict[str, Any]:
        view: dict[str, Any] = {"tab": self.tab, "mode": self._mode()}
        if self.done is not None:
            view["done"] = self._done_view(self.done)
        elif self.tab == "pay":
            view |= self._pay_view()
        elif self.tab == "history":
            view |= self._history_view()
        else:
            view |= self._setup_view()
        return view

    def _mode(self) -> str:
        if self.done is not None:
            return "done"
        if self.tab == "pay":
            return "review" if self.reviewing else self.stage
        if self.tab == "history":
            return "reverse" if self.reversing else "history"
        return "setup"

    def _done_view(self, made: Payout) -> dict[str, Any]:
        till = self.service.till
        cash = made.source == CASH
        what = self.trouble
        if cash and not what:
            if till.drawer_simulated:
                what = "The demo has a simulated drawer, so nothing opened."
            elif not till.has_drawer:
                what = "Open the drawer with its key."
        amount = money(abs(made.paid))
        if made.reverses:
            title = f"Payout {made.reverses} to {made.payee} is reversed."
            do = f"Put {amount} back in the drawer." if cash else f"{amount} is to come back another way."
        else:
            title = f"Payout {made.id} to {made.payee} is recorded."
            do = f"Hand over {amount} from the drawer." if cash else f"Pay {amount} another way, not from the drawer."
        return {"title": title, "do": do, "drawer": what, "failed": bool(self.trouble)}

    def _pay_view(self) -> dict[str, Any]:
        kinds, payees, rates = self._kinds(), self._payees(), self._rates()
        kind_page = self._page("kinds", len(kinds), KINDS)
        payee_page = self._page("payees", len(payees), PAYEES)
        rate_page = self._page("rates", len(rates), RATES)
        payee = self.service.payees.get(self.payee)
        rate = self.service.rates.get(self.rate) if self.rate is not None else None
        order, problem = self._order()
        paid = paid_out(order.amount, order.source, self.service.cash_step) if order else 0
        text = self._amount_text() or "0"
        view: dict[str, Any] = {
            "kinds": [
                {"id": kind.id, "name": kind.name, "on": kind.id == self.kind}
                for kind in kinds[kind_page * KINDS : (kind_page + 1) * KINDS]
            ],
            "kindPage": kind_page,
            "kindPages": _pages(len(kinds), KINDS),
            "payees": [
                {"id": p.id, "name": p.name, "on": p.id == self.payee}
                for p in payees[payee_page * PAYEES : (payee_page + 1) * PAYEES]
            ],
            "payeePage": payee_page,
            "payeePages": _pages(len(payees), PAYEES),
            "canAdd": bool(self.kind),
            "payee": payee.name if payee else "",
            "kind": self.service.kinds[payee.kind_id].name if payee else "",
            "rates": [
                {"id": r.id, "name": f"{money(r.cents)} per {r.unit}", "on": r.id == self.rate}
                for r in rates[rate_page * RATES : (rate_page + 1) * RATES]
            ],
            "ratePage": rate_page,
            "ratePages": _pages(len(rates), RATES),
            "byHand": self.by_hand,
            "chosen": rate is not None or self.by_hand,
            "timeKey": self.wants_time,
            "timeHint": self._time_hint(),
            "shown": f"{text} \u00d7 {money(rate.cents)}" if rate else f"${text}",
            "asks": "Hours, or H:MM (for example, 7:20)"
            if rate and by_time(rate.unit)
            else f"Number of units ({rate.unit})"
            if rate
            else "Amount"
            if self.by_hand
            else "",
            "sum": _worked_out(order.rate, order.unit, order.quantity) if order else "",
            "paid": money(paid),
            "paidCents": paid,
            "exact": f"{money(order.amount)} before rounding" if order and order.amount != paid else "",
            "cash": self.source == CASH,
            "source": SOURCE_NAMES[self.source],
            "note": self.note,
            "bringsStock": self._brings_stock(),
            "stockText": self._stock_text(),
            "problem": problem,
            "ready": order is not None and not self.counting,
        }
        if self.stage == "stock" and not self.reviewing:
            view["stock"] = self._stock_view()
        if self.reviewing:
            view["lines"] = self._stock_lines()
        return view

    def _stock_text(self) -> str:
        count = len(self.received) + len(self.receipts)
        return f"Stock: {count} {'item' if count == 1 else 'items'}" if count else "Stock that came with it"

    def _receipt_text(self, receipt: Receipt) -> str:
        unit = f" {receipt.unit}" if receipt.unit else ""
        return f"{quantity_text(receipt.quantity)}{unit} \u00d7 {receipt.product}"

    def _stock_lines(self) -> list[str]:
        products = self.service.till.products
        lines = []
        for key, quantity in self.received.items():
            unit = f" {products[key].unit}" if products[key].unit else ""
            lines.append(f"Receive now: {quantity_text(quantity)}{unit} \u00d7 {products[key].name}")
        if self.receipts:
            for receipt in self.service.book.unpaid_receipts(include=self.receipts):
                if receipt.id in self.receipts:
                    lines.append(f"Already received: {self._receipt_text(receipt)}")
        return lines

    def _stock_view(self) -> dict[str, Any]:
        rows: list[dict[str, Any]]
        if self.stock_mode == "now":
            rows = [
                {
                    "id": p.key,
                    "name": p.name,
                    "detail": f"{quantity_text(self.received[p.key])} {p.unit}".strip()
                    if p.key in self.received
                    else "",
                    "on": p.key in self.received,
                }
                for p in self._counted()
            ]
        else:
            rows = [
                {
                    "id": str(receipt.id),
                    "name": self._receipt_text(receipt),
                    "detail": f"{_when(receipt.at)}{'  ' if receipt.note else ''}{receipt.note}",
                    "on": receipt.id in self.receipts,
                }
                for receipt in self.service.book.unpaid_receipts(include=self.receipts | self._delivery_receipts)
            ]
        page = self._page("stock", len(rows), STOCK_ROWS)
        product = self.service.till.products.get(self.counting)
        return {
            "now": self.stock_mode == "now",
            "rows": rows[page * STOCK_ROWS : (page + 1) * STOCK_ROWS],
            "page": page,
            "pages": _pages(len(rows), STOCK_ROWS),
            "counting": product.name if product else "",
            "unit": product.unit if product else "",
        }

    def _history_view(self) -> dict[str, Any]:
        found = self._period()
        bounds = found.bounds()
        filters = {"payee": self.payee_filter, "kind": self.kind_filter, "source": self.source_filter}
        count = self.service.book.count(bounds, **filters)
        page = self._page("history", count, HISTORY)
        totals = self.service.book.totals(bounds, **filters)
        total_page = self._page("totals", len(totals), TOTALS)
        return {
            "unit": self.unit,
            "period": found.label,
            "atLatest": self.back == 0,
            "payeeFilter": self.payee_filter,
            "kindFilter": self.kind_filter,
            "sourceFilter": self.source_filter,
            "sourceFilterLabel": SOURCE_NAMES.get(self.source_filter, "All sources"),
            "filtered": bool(self.payee_filter or self.kind_filter or self.source_filter),
            "rows": [
                self._entry(payout) for payout in self.service.book.between(bounds, HISTORY, page * HISTORY, **filters)
            ],
            "page": page,
            "pages": _pages(count, HISTORY),
            "totals": [self._total(t) for t in totals[total_page * TOTALS : (total_page + 1) * TOTALS]],
            "totalPage": total_page,
            "totalPages": _pages(len(totals), TOTALS),
            "all": self._total(PayeeTotal("All", "", sum(t.cash for t in totals), sum(t.other for t in totals))),
            "looking": self._detail(self.looking) if self.looking is not None else {},
            "reasons": list(REASONS),
            "reason": self.reason,
        }

    @staticmethod
    def _total(total: PayeeTotal) -> dict[str, str]:
        return {
            "payee": total.payee,
            "kind": total.kind,
            "cash": money(total.cash),
            "other": money(total.other),
            "paid": money(total.paid),
        }

    def _entry(self, payout: Payout) -> dict[str, Any]:
        state = f"reverses {payout.reverses}" if payout.reverses else "reversed" if payout.reversed_by else ""
        what = _worked_out(payout.rate, payout.unit, payout.quantity) or payout.note or "Typed amount"
        return {
            "id": payout.id,
            "when": _when(payout.at),
            "payee": payout.payee,
            "what": what,
            "paid": money(payout.paid),
            "source": SOURCE_NAMES[payout.source],
            "state": state,
            "on": payout.id == self.looking,
        }

    def _detail(self, number: int) -> dict[str, Any]:
        payout = self.service.book.payout(number)
        rows = [("When", _when(payout.at)), ("Kind", payout.kind)]
        if worked := _worked_out(payout.rate, payout.unit, payout.quantity):
            rows.append(("For", worked))
        if payout.rounding:
            rows.append(("Unrounded", money(payout.amount)))
        rows.append(("Paid from", SOURCE_NAMES[payout.source]))
        if payout.note:
            rows.append(("Reason" if payout.reverses else "Note", payout.note))
        rows += [("Entered by", payout.clerk), ("Allowed by", payout.authorised_by)]
        if payout.reverses:
            rows.append(("Reverses", f"payout {payout.reverses}"))
        if payout.reversed_by:
            rows.append(("Reversed by", f"entry {payout.reversed_by}"))
        receipts = [self._receipt_text(receipt) for receipt in self.service.book.receipts_for(number)]
        if receipts:
            more = f", and {len(receipts) - 2} more" if len(receipts) > 2 else ""
            rows.append(("Stock", ", ".join(receipts[:2]) + more))
        return {
            "title": f"{'Reversal' if payout.reverses else 'Payout'} {payout.id}: {payout.payee}",
            "paid": money(payout.paid),
            "rows": [{"label": label, "text": text} for label, text in rows],
            "canReverse": not payout.reverses and not payout.reversed_by,
            "stock": bool(receipts),
            "cash": payout.source == CASH,
        }

    def _setup_view(self) -> dict[str, Any]:
        service = self.service
        off = "  (off)"
        rows: list[tuple[int, str, str, bool]]
        if self.tab == "payees":
            rows = [(p.id, p.name, service.kinds[p.kind_id].name, p.active) for p in service.payees.values()]
        elif self.tab == "kinds":
            rows = [(k.id, k.name, "brings stock" if k.brings_stock else "", k.active) for k in service.kinds.values()]
        else:
            rows = [
                (r.id, f"{money(r.cents)} per {r.unit}", self._rate_for(r), r.active) for r in service.rates.values()
            ]
        page = self._page(self.tab, len(rows), SETUP_ROWS)
        view: dict[str, Any] = {
            "rows": [
                {"id": number, "name": name + ("" if active else off), "detail": detail, "on": number == self.edited}
                for number, name, detail, active in rows[page * SETUP_ROWS : (page + 1) * SETUP_ROWS]
            ],
            "page": page,
            "pages": _pages(len(rows), SETUP_ROWS),
            "canAdd": self.tab != "payees" or bool(self._kinds()),
            "pricing": self.pricing,
            "newUnit": self.new_unit,
            "picked": {},
        }
        for number, name, detail, active in rows:
            if number == self.edited:
                view["picked"] = {"name": name, "detail": detail, "active": active}
                if self.deleting == number:
                    view["picked"]["deleting"] = True
                if self.tab == "kinds":
                    view["picked"]["bringsStock"] = service.kinds[number].brings_stock
                if self.tab == "rates":
                    view["picked"]["unit"] = service.rates[number].unit
        return view

    def _rate_for(self, rate: Rate) -> str:
        return "everyone" if rate.kind_id is None else self.service.kinds[rate.kind_id].name

    def name_now(self) -> str:
        """The name that Rename starts from."""
        if self.tab == "payees" and self.edited:
            return self.service.payees[self.edited].name
        if self.tab == "kinds" and self.edited:
            return self.service.kinds[self.edited].name
        return self.service.rates[self.edited].unit if self.tab == "rates" and self.edited else ""


def _when(at: str) -> str:
    when = datetime.fromisoformat(at).astimezone()
    return f"{when:%b} {when.day}, {when:%H:%M}"
