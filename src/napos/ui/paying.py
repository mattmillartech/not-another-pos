"""The ways of paying beside cash: what their buttons do, mixed into the controller. The rules are in domain/sale.py."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import Slot

from ..data.invoices import InvoiceStore
from ..domain.invoices import CUSTOMER_LENGTH, DEFAULT_TERM, TERM_DAYS, TERMS, due_date_for
from ..domain.methods import EXCEPTIONS, FREE_CHANGE, MAX_CHANGE, OtherMethod
from ..domain.money import money
from ..domain.refunds import CARDS
from ..domain.sale import Payment, Sale
from ..services.invoices import short_note
from ..services.till import Till

MOST_VOUCHERS = 40  # in one payment
CUSTOMERS = 4  # saved customers on one page


@dataclass
class Billing:
    """An invoice being made out for the sale on screen, or for part of it."""

    amount: int
    customer: str = ""
    note: str = ""
    term: str = DEFAULT_TERM
    page: int = 0
    query: str = ""


class Paying:
    """The part of the controller behind the panels of PayScreen.qml that open from Other payment methods."""

    if TYPE_CHECKING:  # what the controller has
        till: Till
        sale: Sale
        now: Callable[[], float]
        _entry: str
        _pay: str
        _staged_card: str
        _reversing: bool
        _unsaved: int | None
        _drawer_activity: int

        def _emit(self, message: str = "") -> None: ...
        def _open_naming(
            self,
            purpose: str,
            text: str = "",
            *,
            title: str = "",
            hint: str = "",
            done: Callable[[str], str] | None = None,
        ) -> None: ...
        def _split(self) -> int: ...
        def _typed_cents(self) -> int | None: ...
        def _pay_step(self, change: Callable[[], object]) -> str: ...
        def _finish_or_stay(self, change: int) -> None: ...
        def _ask_admin(self, then: str, message: str = "", act: Callable[[str], None] | None = None) -> None: ...

    def _reset_paying(self) -> None:
        self._other = ""  # the method the owner set up that is open
        self._vouchers = 1
        self._billing: Billing | None = None

    # ----- cards -----

    @property
    def _can_stage(self) -> bool:
        sale = self.sale
        return sale.due > 0 and sale.pending is None and self._unsaved is None and not sale.mismatch

    def _settle_first(self) -> bool:
        if self.sale.pending:
            self._emit("Settle the card payment first.")
        return self.sale.pending is not None

    @Slot(str)
    def stageCard(self, method: str) -> None:
        if self._settle_first() or method not in CARDS or self._unsaved is not None or self.sale.due <= 0:
            return
        if self._pay != "others":
            self._pay, self._entry = "others", ""
        self._staged_card, self._reversing = method, False
        self._emit()

    @Slot()
    def cancelCard(self) -> None:
        if self._staged_card:
            self._staged_card = ""
            if self._pay == "exception":
                self._pay = "others"
            self._emit()

    @Slot()
    def startCard(self) -> None:
        """Start the card payment, once a card that is an exception has been agreed to."""
        if self._settle_first() or not self._can_stage:
            return
        method = self._staged_card or CARDS[0]
        if method in EXCEPTIONS:
            self._pay = "exception"
            self._emit()
        else:
            self._start_card(method)

    @Slot()
    def takeException(self) -> None:
        if self._pay == "exception" and self._staged_card and self._can_stage:
            self._start_card(self._staged_card)

    def _start_card(self, method: str) -> None:
        amount = self._split()
        problem = self._pay_step(lambda: self.sale.start_card(method, amount))
        if problem:  # nothing may go into the terminal that a restart would not know of
            self._emit(f"Card payment not started, because it could not be saved: {problem}")
            return
        self._pay = "card"
        self._staged_card, self._reversing, self._entry = "", False, ""
        self._emit()

    # ----- the methods the owner set up -----

    def _in_use(self) -> list[OtherMethod]:
        return [method for method in self.till.others.values() if method.active]

    @Slot(str)
    def payOther(self, key: str) -> None:
        """Open one of the methods the owner set up. With no key, the only one there is, or the list of them."""
        if self._settle_first():
            return
        found = self._in_use()
        if not key and len(found) == 1:
            key = found[0].key
        if key and key not in {method.key for method in found}:
            return
        self._staged_card, self._reversing = "", False
        if not key:
            self._pay = "pick"
        else:
            by_count = self.sale.rules_for(key).denomination > 0
            if by_count or self._pay not in ("others", "pick"):
                self._entry = ""  # an amount typed for the split is the one to take in this method
            self._reset_paying()
            self._other, self._pay = key, "voucher" if by_count else "amount"
        self._emit()

    @Slot(int)
    def voucherStep(self, by: int) -> None:
        self._vouchers = max(1, min(self._vouchers + by, self._most_vouchers()))
        self._emit()

    def _most_vouchers(self) -> int:
        """As many as one payment may have, and none that would pay for nothing."""
        return min(self.sale.vouchers_for(self._other), MOST_VOUCHERS) if self._other else 1

    def _offered(self) -> tuple[Payment | None, str]:
        """What the panel would take now, or why it cannot."""
        sale = self.sale
        if self._pay not in ("voucher", "amount") or not self._other or sale.mismatch or self._unsaved is not None:
            return None, ""
        rules = sale.rules_for(self._other)
        if rules.denomination:
            received = self._vouchers * rules.denomination
        else:
            received = self._typed_cents() or sale.due_for(self._other)
        if problem := sale.refuses(self._other):
            return None, problem
        if not sale.due_for(self._other):
            return None, "Nothing on this sale is marked for it." if rules.restricted else ""
        try:
            return sale.offer(self._other, received), ""
        except ValueError:
            if rules.change:
                return None, f"It gives {money(MAX_CHANGE)} in change at most."
            return None, f"It gives no change, so take {money(sale.due_for(self._other))} at most."

    def _other_view(self) -> dict[str, Any]:
        if self._pay not in ("voucher", "amount"):
            return {}
        sale, rules = self.sale, self.sale.rules_for(self._other)
        offer, problem = self._offered()
        applied = offer.applied if offer else 0
        name = self.till.method_name(self._other)
        typed = self._typed_cents() or sale.due_for(self._other)
        face = self._vouchers * rules.denomination if rules.denomination else typed
        if offer and offer.change > FREE_CHANGE:
            problem = f"Change above {money(FREE_CHANGE)} needs the admin passcode."
        return {
            "name": name,
            "value": money(rules.denomination),
            "count": self._vouchers,
            "canLess": self._vouchers > 1,
            "canMore": self._vouchers < self._most_vouchers(),
            "typed": money(typed),
            "restricted": rules.restricted,
            "eligible": money(sale.due_for(self._other)),
            "applied": money(applied),
            "givesChange": rules.change,
            "change": money(offer.change if offer else 0),
            "unused": money(face - applied),
            "remaining": money(sale.due - applied) if applied < sale.due else money(0),
            "action": f"Accept {money(applied)} in vouchers" if rules.denomination else f"Accept {money(applied)}",
            "ready": offer is not None,
            "problem": problem,
        }

    @Slot()
    def acceptOther(self) -> None:
        offer, _ = self._offered()
        if offer is None:
            return
        if offer.change > FREE_CHANGE:
            question = f"Give {money(offer.change)} in change for {self.till.method_name(self._other)}"
            self._ask_admin("", question, act=lambda admin: self._take_other(offer, admin=True))
        else:
            self._take_other(offer)

    def _take_other(self, offer: Payment, admin: bool = False) -> None:
        self._reversing, self._staged_card = False, ""
        problem = self._pay_step(lambda: self.sale.pay_other(offer.method, offer.received, admin))
        if problem:
            what = "Vouchers not recorded. Hand them back"
            if offer.rules and not offer.rules.denomination:
                what = "Payment not recorded. Hand it back"
            self._emit(f"{what} or try again: {problem}")
            return
        if offer.change:
            self._drawer_activity += 1
        self._pay, self._entry = "cash", ""
        self._reset_paying()
        self._finish_or_stay(offer.change)

    # ----- invoices -----

    @Slot()
    def payInvoice(self) -> None:
        """Make out an invoice for the split amount, which is all that is due when nothing was typed."""
        if self._settle_first() or not self._can_stage:
            return
        if self.sale.invoice:
            self._emit("This sale has an invoice already. Reverse the payments to change it.")
            return
        amount = self._split() if self._pay == "others" else self.sale.due
        self._reset_paying()
        default_term = self.till.store.invoice_default_terms()
        self._pay, self._billing = "invoice", Billing(amount, term=default_term)
        self._staged_card, self._reversing, self._entry = "", False, ""
        self._emit()

    def _customers(self, query: str = "") -> list[str]:
        return InvoiceStore(self.till.store).customers(query)

    def _invoice_today(self) -> datetime:
        return datetime.fromtimestamp(self.now()).astimezone()

    def _invoice_view(self) -> dict[str, Any]:
        bill = self._billing
        if bill is None or self._pay != "invoice":
            return {}
        all_saved = self._customers()
        saved = self._customers(bill.query) if bill.query else all_saved
        pages = max((len(saved) - 1) // CUSTOMERS + 1, 1)
        page = min(bill.page, pages - 1)
        due_iso = due_date_for(self._invoice_today().date(), bill.term)
        due_date = datetime.fromisoformat(due_iso)
        return {
            "amount": money(bill.amount),
            "customer": bill.customer,
            "note": bill.note,
            "term": bill.term,
            "dueText": f"Due {due_date:%b} {due_date.day}, {due_date.year}",
            "terms": [{"key": key, "label": label, "on": key == bill.term} for key, label, _ in TERMS],
            "filter": bill.query,
            "hasSaved": bool(all_saved),
            "saved": [
                {"name": name, "on": name == bill.customer} for name in saved[page * CUSTOMERS : (page + 1) * CUSTOMERS]
            ],
            "page": page,
            "pages": pages,
            "remaining": money(self.sale.due - bill.amount) if self.sale.due > bill.amount else "",
        }

    @Slot(str)
    def invoiceTerm(self, term: str) -> None:
        if self._billing and self._pay == "invoice" and term in TERM_DAYS:
            self._billing.term = term
            self._emit()

    @Slot(str)
    def invoiceCustomer(self, name: str) -> None:
        if self._billing and name in self._customers():
            self._billing.customer = name
            self._emit()

    @Slot(int)
    def invoiceCustomersTurn(self, by: int) -> None:
        if self._billing:
            last = max(len(self._customers(self._billing.query)) - 1, 0) // CUSTOMERS
            self._billing.page = max(0, min(self._billing.page + by, last))
            self._emit()

    @Slot()
    def invoiceFilterCustomers(self) -> None:
        def take(query: str) -> str:
            if self._billing:
                self._billing.query = query.strip()
                self._billing.page = 0
            return ""

        self._invoice_types(
            "Filter saved customers",
            take,
            self._billing.query if self._billing else "",
        )

    @Slot()
    def invoiceClearFilter(self) -> None:
        if self._billing and self._pay == "invoice":
            self._billing.query = ""
            self._billing.page = 0
            self._emit()

    @Slot()
    def invoiceTypeCustomer(self) -> None:
        def take(name: str) -> str:
            if not name:
                return "Type a name."
            if len(name) > CUSTOMER_LENGTH:
                return f"Use {CUSTOMER_LENGTH} letters or fewer."
            if self._billing:
                # Someone who had one before stays one customer, however their name is typed.
                known = (saved for saved in self._customers() if saved.casefold() == name.casefold())
                self._billing.customer = next(known, name)
            return ""

        self._invoice_types("Who is the invoice for?", take)

    @Slot()
    def invoiceTypeNote(self) -> None:
        def take(note: str) -> str:
            if self._billing:
                self._billing.note = short_note(note)
            return ""

        self._invoice_types("Note on the invoice", take, self._billing.note if self._billing else "")

    def _invoice_types(self, title: str, take: Callable[[str], str], text: str = "") -> None:
        if self._billing and self._pay == "invoice":
            self._open_naming("invoice", text, title=title, done=take)

    @Slot()
    def acceptInvoice(self) -> None:
        bill = self._billing
        if bill is None or self._pay != "invoice" or not bill.customer or not self._can_stage:
            return
        due_at = due_date_for(self._invoice_today().date(), bill.term)
        problem = self._pay_step(lambda: self.sale.pay_invoice(bill.amount, bill.customer, bill.note, due_at))
        if problem:
            self._emit(f"Invoice not recorded. Try again: {problem}")
            return
        self._pay, self._entry = "cash", ""
        self._reset_paying()
        self._finish_or_stay(0)
