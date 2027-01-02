"""The ways of paying beside cash as a composed QObject sub-controller. The rules are in domain/sale.py."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from PySide6.QtCore import QObject, Slot
from PySide6.QtQml import QmlElement, QmlUncreatable

from ..data.customers import CustomerStore
from ..data.invoices import InvoiceStore
from ..domain.invoices import CUSTOMER_LENGTH, DEFAULT_TERM, TERM_DAYS, TERMS, due_date_for
from ..domain.methods import EXCEPTIONS, FREE_CHANGE, MAX_CHANGE, OtherMethod
from ..domain.money import money
from ..domain.refunds import CARDS
from ..domain.sale import Payment, Sale
from ..domain.stored_value import check_redemption, validate_code
from ..services.customers import CustomerService
from ..services.invoices import short_note
from ..services.till import SaveFailed
from .state import ShellHost

MOST_VOUCHERS = 40  # in one payment
CUSTOMERS = 4  # saved customers on one page


def split_error(amount: int, due: int) -> str:
    """Plain-language validation message when a typed split exceeds the remaining balance."""
    if due > 0 and amount > due:
        return f"Split amount cannot exceed {money(due)}."
    return ""


@dataclass
class Billing:
    """An invoice being made out for the sale on screen, or for part of it."""

    amount: int
    customer: str = ""
    note: str = ""
    term: str = DEFAULT_TERM
    page: int = 0
    query: str = ""
    customer_id: int | None = None
    cached_key: tuple[str, int] | None = None
    cached_names: tuple[str, ...] = ()
    cached_total: int = 0
    full_balance: bool = False


class PayingSession(Protocol):
    """Narrow checkout-only state required by PayingController beyond ShellHost."""

    @property
    def sale(self) -> Sale: ...

    @property
    def pay_mode(self) -> str: ...

    @pay_mode.setter
    def pay_mode(self, value: str) -> None: ...

    @property
    def entry(self) -> str: ...

    @entry.setter
    def entry(self, value: str) -> None: ...

    @property
    def staged_card(self) -> str: ...

    @staged_card.setter
    def staged_card(self, value: str) -> None: ...

    @property
    def reversing(self) -> bool: ...

    @reversing.setter
    def reversing(self, value: bool) -> None: ...

    @property
    def unsaved(self) -> int | None: ...

    def note_drawer_activity(self) -> None: ...
    def split_amount(self) -> int: ...
    def typed_cents(self) -> int | None: ...
    def gc_guess(self, code: str) -> str: ...
    def pay_step(self, change: Callable[[], object]) -> str: ...
    def finish_or_stay(self, change: int) -> None: ...


QML_IMPORT_NAME = "Napos"
QML_IMPORT_MAJOR_VERSION = 1


@QmlElement
@QmlUncreatable("Use the controller supplied by the till")  # type: ignore[operator]  # PySide omits the decorator call in its stubs.
class PayingController(QObject):
    """Composed QObject behind the panels of PayScreen.qml that open from Other payment methods."""

    def __init__(self, host: ShellHost, session: PayingSession, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._host = host
        self._session = session
        self._presented_sale_id: int | None = None
        self._presented_due: int | None = None
        self.reset()

    def note_pay_presented(self, due: int) -> None:
        """Record the balance due that was last presented to the cashier on the Pay screen."""
        self._presented_sale_id = id(self._session.sale)
        self._presented_due = due

    def on_promo_boundary(self) -> str:
        """Revalidate staged invoice or card state when a promotion boundary fires."""
        sale = self._session.sale
        with sale.pin_pricing_instant():
            if self._session.pay_mode == "invoice":
                return self._revalidate_billing()
            if self._session.pay_mode in ("others", "exception") and self._session.staged_card:
                due = sale.due
                if due <= 0:
                    self._session.staged_card = ""
                    self._session.pay_mode = "cash"
                    self._session.entry = ""
                    return "Total changed to $0.00. Nothing is due for card payment."
                typed = self._session.typed_cents()
                if (
                    typed is None
                    and self._presented_sale_id == id(sale)
                    and self._presented_due is not None
                    and due != self._presented_due
                ):
                    return f"Total changed from {money(self._presented_due)} to {money(due)}."
        return ""

    def reset(self) -> None:
        self._other = ""  # the method the owner set up that is open
        self._vouchers = 1
        self._voucher_fresh = True  # the next digit typed replaces the count
        self._billing: Billing | None = None
        self._gc_code = ""
        self._gc_amount_edited = False

    def note_gift_card_edit(self) -> None:
        """Record that the clerk explicitly edited or cleared the gift card split amount."""
        if self._session.pay_mode == "giftcard":
            self._gc_amount_edited = True

    # ----- cards -----

    @property
    def can_stage(self) -> bool:
        sale = self._session.sale
        return sale.due > 0 and sale.pending is None and self._session.unsaved is None and not sale.mismatch

    @property
    def _can_stage(self) -> bool:
        return self.can_stage

    def _settle_first(self) -> bool:
        if self._session.sale.pending:
            self._host.emit("Settle the card payment first.")
        return self._session.sale.pending is not None

    @Slot(str)
    def stageCard(self, method: str) -> None:
        if self._settle_first() or method not in CARDS or self._session.unsaved is not None:
            return
        sale = self._session.sale
        with sale.pin_pricing_instant():
            due = sale.due
            if due <= 0:
                if self._presented_sale_id == id(sale) and self._presented_due:
                    self._host.emit("Total changed to $0.00. Nothing is due for card payment.")
                return
            if self._session.pay_mode != "others":
                self._session.pay_mode = "others"
                self._session.entry = ""
            if problem := split_error(self._session.split_amount(), due):
                self._host.emit(problem)
                return
            self.note_pay_presented(due)
        self._session.staged_card = method
        self._session.reversing = False
        self._host.emit()

    @Slot()
    def cancelCard(self) -> None:
        if self._session.staged_card:
            self._session.staged_card = ""
            if self._session.pay_mode == "exception":
                self._session.pay_mode = "others"
            self._host.emit()

    def _check_card_amount(self) -> int | None:
        """Validate card tender amount against current due and the last presented amount."""
        sale = self._session.sale
        current_due = sale.due
        typed = self._session.typed_cents()
        current_amount = typed if typed else current_due
        if current_due <= 0:
            if self._presented_sale_id == id(sale) and self._presented_due:
                self._session.staged_card = ""
                self._session.pay_mode = "cash"
                self._session.entry = ""
                self._host.emit("Total changed to $0.00. Nothing is due for card payment.")
            return None
        if self._presented_sale_id == id(sale) and self._presented_due is not None:
            presented_amount = typed if typed else self._presented_due
            if current_amount != presented_amount:
                self.note_pay_presented(current_due)
                self._host.emit(
                    f"Total changed from {money(presented_amount)} to {money(current_amount)}. "
                    "Review the new amount and tap again to start card."
                )
                return None
        if problem := split_error(current_amount, current_due):
            self._host.emit(problem)
            return None
        return current_amount

    @Slot()
    def startCard(self) -> None:
        """Start the card payment, once a card that is an exception has been agreed to."""
        sale = self._session.sale
        if self._settle_first() or self._session.unsaved is not None or sale.mismatch:
            return
        with sale.pin_pricing_instant():
            amount = self._check_card_amount()
            if amount is None:
                return
            method = self._session.staged_card or CARDS[0]
            if method in EXCEPTIONS:
                self.note_pay_presented(sale.due)
                self._session.pay_mode = "exception"
                self._host.emit()
            else:
                self._start_card(method, amount)

    @Slot()
    def takeException(self) -> None:
        sale = self._session.sale
        if (
            self._session.pay_mode == "exception"
            and self._session.staged_card
            and not self._settle_first()
            and self._session.unsaved is None
            and not sale.mismatch
        ):
            with sale.pin_pricing_instant():
                amount = self._check_card_amount()
                if amount is None:
                    return
                self._start_card(self._session.staged_card, amount)

    def _start_card(self, method: str, amount: int | None = None) -> None:
        sale = self._session.sale
        with sale.pin_pricing_instant():
            if amount is None:
                amount = self._check_card_amount()
                if amount is None:
                    return
            problem = self._session.pay_step(lambda: sale.start_card(method, amount))
        if problem:  # nothing may go into the terminal that a restart would not know of
            self._host.emit(f"Card payment not started, because it could not be saved: {problem}")
            return
        self._session.pay_mode = "card"
        self._session.staged_card = ""
        self._session.reversing = False
        self._session.entry = ""
        self._host.emit()

    # ----- the methods the owner set up -----

    def in_use(self) -> list[OtherMethod]:
        return [method for method in self._host.till.others.values() if method.active]

    @Slot(str)
    def payOther(self, key: str) -> None:
        """Open one of the methods the owner set up. With no key, the only one there is, or the list of them."""
        if self._settle_first():
            return
        found = self.in_use()
        if not key and len(found) == 1:
            key = found[0].key
        if key and key not in {method.key for method in found}:
            return
        self._session.staged_card = ""
        self._session.reversing = False
        if not key:
            self._session.pay_mode = "pick"
        else:
            by_count = self._session.sale.rules_for(key).denomination > 0
            if by_count or self._session.pay_mode not in ("others", "pick"):
                self._session.entry = ""  # an amount typed for the split is the one to take in this method
            self.reset()
            self._other = key
            self._session.pay_mode = "voucher" if by_count else "amount"
        self._host.emit()

    @Slot(int)
    def voucherStep(self, by: int) -> None:
        self._vouchers = max(1, min(self._vouchers + by, self._most_vouchers()))
        self._voucher_fresh = True
        self._host.emit()

    @Slot(str)
    def voucherKey(self, pressed: str) -> None:
        """Type how many vouchers are being taken, instead of tapping + once per voucher."""
        if self._session.pay_mode != "voucher" or not self._other:
            return
        if not self._session.sale.rules_for(self._other).denomination:
            return
        if pressed == "back":
            self._vouchers //= 10
            self._voucher_fresh = False
        elif pressed.isascii() and pressed.isdigit() and len(pressed) == 1:
            typed = int(pressed) + (0 if self._voucher_fresh else self._vouchers * 10)
            if typed > self._most_vouchers():
                return
            self._vouchers = typed
            self._voucher_fresh = False
        else:
            return
        self._host.emit()

    def _most_vouchers(self) -> int:
        """As many as one payment may have, and none that would pay for nothing."""
        return min(self._session.sale.vouchers_for(self._other), MOST_VOUCHERS) if self._other else 1

    def _offered(self) -> tuple[Payment | None, str]:
        """What the panel would take now, or why it cannot."""
        sale = self._session.sale
        if (
            self._session.pay_mode not in ("voucher", "amount")
            or not self._other
            or sale.mismatch
            or self._session.unsaved is not None
        ):
            return None, ""
        rules = sale.rules_for(self._other)
        if rules.denomination and self._vouchers < 1:
            return None, "Type how many vouchers to take."
        if rules.denomination:
            received = self._vouchers * rules.denomination
        else:
            received = self._session.typed_cents() or sale.due_for(self._other)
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

    def other_view(self) -> dict[str, Any]:
        if self._session.pay_mode not in ("voucher", "amount"):
            return {}
        sale, rules = self._session.sale, self._session.sale.rules_for(self._other)
        offer, problem = self._offered()
        applied = offer.applied if offer else 0
        name = self._host.till.method_name(self._other)
        typed = self._session.typed_cents() or sale.due_for(self._other)
        face = self._vouchers * rules.denomination if rules.denomination else typed
        if offer and offer.change > FREE_CHANGE:
            problem = f"Change above {money(FREE_CHANGE)} needs the admin passcode."
        remaining = 0 if offer and rules.change and offer.received > sale.due else max(sale.due - applied, 0)
        return {
            "name": name,
            "value": money(rules.denomination),
            "count": self._vouchers,
            "most": self._most_vouchers(),
            "canLess": self._vouchers > 1,
            "canMore": self._vouchers < self._most_vouchers(),
            "typed": money(typed),
            "restricted": rules.restricted,
            "eligible": money(sale.due_for(self._other)),
            "applied": money(applied),
            "givesChange": rules.change,
            "change": money(offer.change if offer else 0),
            "unused": money(face - applied),
            "remaining": money(remaining),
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
            question = f"Give {money(offer.change)} in change for {self._host.till.method_name(self._other)}"
            self._host.ask_admin("", question, act=lambda admin: self._take_other(offer, admin=True))
        else:
            self._take_other(offer)

    def _take_other(self, offer: Payment, admin: bool = False) -> None:
        self._session.reversing = False
        self._session.staged_card = ""
        problem = self._session.pay_step(lambda: self._session.sale.pay_other(offer.method, offer.received, admin))
        if problem:
            what = "Vouchers not recorded. Hand them back"
            if offer.rules and not offer.rules.denomination:
                what = "Payment not recorded. Hand it back"
            self._host.emit(f"{what} or try again: {problem}")
            return
        if offer.change:
            self._session.note_drawer_activity()
        self._session.pay_mode = "cash"
        self._session.entry = ""
        self.reset()
        self._session.finish_or_stay(offer.change)

    # ----- gift cards & store credit -----

    @Slot()
    def payGiftCard(self) -> None:
        """Open the gift card redemption panel from Other payment methods."""
        if self._settle_first() or not self._can_stage:
            return
        self.reset()
        self._session.pay_mode = "giftcard"
        self._session.staged_card = ""
        self._session.reversing = False
        self._session.entry = ""
        self._host.emit()

    @Slot()
    def giftCardPayEnterCode(self) -> None:
        if self._session.pay_mode != "giftcard":
            return

        def take(text: str) -> str:
            try:
                code = validate_code(text)
            except ValueError as error:
                return str(error)
            if problem := self._session.gc_guess(code):
                return problem
            if self._gc_code and code != self._gc_code and not self._session.entry:
                self._gc_amount_edited = False
            self._gc_code = code
            return ""

        self._host.open_naming(
            "gc_pay_code",
            self._gc_code,
            title="Gift card code",
            hint="Scan or type the card code (e.g. GC-4829-1037).",
            done=take,
        )

    @Slot(str)
    def giftCardPayLookup(self, code: str) -> None:
        """Set and look up a gift card code directly (e.g. from barcode scan)."""
        if self._session.pay_mode != "giftcard":
            return
        try:
            code = validate_code(code)
        except ValueError as error:
            self._host.emit(str(error))
            return
        if problem := self._session.gc_guess(code):
            self._host.emit(problem)
            return
        if self._gc_code and code != self._gc_code and not self._session.entry:
            self._gc_amount_edited = False
        self._gc_code = code
        self._host.emit()

    def _gift_card_offer(self) -> tuple[str, int, int, str]:
        """Return (code, balance, applying, problem) for the gift card redemption panel."""
        sale = self._session.sale
        if self._session.pay_mode != "giftcard" or sale.mismatch or self._session.unsaved is not None:
            return "", 0, 0, ""
        code = self._gc_code
        if not code:
            return "", 0, 0, ""
        summary = self._host.till.gift_card_summary(code)
        if summary is None:
            return code, 0, 0, f"Gift card {code} was not found."
        balance = summary.balance
        if balance <= 0:
            return code, 0, 0, f"Gift card {code} has $0.00 remaining."
        entry = self._session.entry
        typed = self._session.typed_cents()
        applying = (typed if typed is not None else 0) if entry or self._gc_amount_edited else min(balance, sale.due)
        try:
            check_redemption(balance, applying, sale.due)
        except ValueError as error:
            return code, balance, applying, str(error)
        return code, balance, applying, ""

    def gift_card_view(self) -> dict[str, Any]:
        if self._session.pay_mode != "giftcard":
            return {}
        code, balance, applying, problem = self._gift_card_offer()
        found = bool(code) and (balance > 0 or problem.endswith("$0.00 remaining."))
        ready = found and applying > 0 and not problem
        remaining = max(balance - applying, 0) if found else 0
        entry = self._session.entry
        typed_cents = self._session.typed_cents()
        typed_text = (
            money(typed_cents) if typed_cents is not None else ("$0.00" if (entry or self._gc_amount_edited) else "")
        )
        if ready:
            reason = ""
        elif not found:
            reason = "Enter a gift card code"
        elif balance <= 0:
            reason = "Card has no balance"
        else:
            reason = "Check amount"
        return {
            "code": code,
            "found": found,
            "typed": typed_text,
            "balance": money(balance),
            "applying": money(applying),
            "remaining": money(remaining),
            "ready": ready,
            "action": f"Redeem {money(applying)} from gift card" if ready else "Redeem gift card",
            "reason": reason,
            "problem": problem,
        }

    @Slot()
    def redeemGiftCard(self) -> None:
        if self._settle_first() or not self._can_stage or self._session.pay_mode != "giftcard":
            return
        code, balance, applying, problem = self._gift_card_offer()
        if problem or not code or applying <= 0:
            self._host.emit(problem or "Enter a gift card code.")
            return
        self._session.reversing = False
        self._session.staged_card = ""
        err = self._session.pay_step(lambda: self._session.sale.pay_gift_card(code, applying, balance))
        if err:
            self._host.emit(f"Gift card payment not recorded: {err}")
            return
        self._session.pay_mode = "cash"
        self._session.entry = ""
        self.reset()
        self._session.finish_or_stay(0)

    # ----- invoices -----

    @Slot()
    def payInvoice(self) -> None:
        """Make out an invoice for the split amount, which is all that is due when nothing was typed."""
        if self._settle_first():
            return
        sale = self._session.sale
        with sale.pin_pricing_instant():
            if not self._can_stage:
                return
            if sale.invoice:
                self._host.emit("This sale has an invoice already. Reverse the payments to change it.")
                return
            due = sale.due
            full_balance = self._session.pay_mode != "others" or self._session.typed_cents() is None
            amount = due if full_balance else self._session.split_amount()
            if problem := split_error(amount, due):
                self._host.emit(problem)
                return
            self.reset()
            self._session.pay_mode = "invoice"
            self._billing = Billing(
                amount,
                term=self._host.till.invoice_default_terms,
                customer=sale.customer_name,
                customer_id=sale.customer_id,
                full_balance=full_balance,
            )
            self._session.staged_card = ""
            self._session.reversing = False
            self._session.entry = ""
            self._host.emit()

    def _revalidate_billing(self) -> str:
        """Ensure staged invoice amount matches live due; return a confirmation prompt if it changed."""
        bill = self._billing
        if bill is None or self._session.pay_mode != "invoice":
            return ""
        due = self._session.sale.due
        if due <= 0:
            self.reset()
            self._session.pay_mode = "cash"
            self._session.entry = ""
            return "Total changed to $0.00. Nothing is due to invoice."
        if bill.amount > due or (bill.full_balance and bill.amount != due):
            old = bill.amount
            bill.amount = due
            return (
                f"Total changed while entering invoice details ({money(old)} to {money(due)}). "
                "Tap Record invoice to confirm."
            )
        return ""

    def _customer_page(self, bill: Billing) -> tuple[tuple[str, ...], int]:
        key = (bill.query, bill.page)
        if bill.cached_key == key:
            return bill.cached_names, bill.cached_total
        names, total = InvoiceStore(self._host.till.store).customer_page(
            bill.query,
            limit=CUSTOMERS,
            offset=bill.page * CUSTOMERS,
        )
        pages = max((total - 1) // CUSTOMERS + 1, 1)
        bill.page = min(max(bill.page, 0), pages - 1)
        bill.cached_names = tuple(names)
        bill.cached_total = total
        bill.cached_key = (bill.query, bill.page)
        return bill.cached_names, bill.cached_total

    def _invoice_today(self) -> datetime:
        return datetime.fromtimestamp(self._host.now()).astimezone()

    def invoice_view(self) -> dict[str, Any]:
        bill = self._billing
        if bill is None or self._session.pay_mode != "invoice":
            return {}
        names, total = self._customer_page(bill)
        pages = max((total - 1) // CUSTOMERS + 1, 1)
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
            "saved": [{"name": name, "on": name == bill.customer} for name in names],
            "page": bill.page,
            "pages": pages,
            "remaining": money(self._session.sale.due - bill.amount) if self._session.sale.due > bill.amount else "",
        }

    @Slot(str)
    def invoiceTerm(self, term: str) -> None:
        if self._billing and self._session.pay_mode == "invoice" and term in TERM_DAYS:
            self._billing.term = term
            self._host.emit()

    @Slot(str)
    def invoiceCustomer(self, name: str) -> None:
        if not self._billing:
            return
        found = CustomerStore(self._host.till.store).find_by_name(name)
        if found is not None and found.active and found.name == name:
            self._billing.customer = found.name
            self._billing.customer_id = found.id
            self._host.emit()

    @Slot(int)
    def invoiceCustomersTurn(self, by: int) -> None:
        if self._billing:
            _, total = self._customer_page(self._billing)
            last = max(total - 1, 0) // CUSTOMERS
            self._billing.page = max(0, min(self._billing.page + by, last))
            self._host.emit()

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
        if self._billing and self._session.pay_mode == "invoice":
            self._billing.query = ""
            self._billing.page = 0
            self._host.emit()

    @Slot()
    def invoiceTypeCustomer(self) -> None:
        def take(name: str) -> str:
            if not name:
                return "Type a name."
            if len(name) > CUSTOMER_LENGTH:
                return f"Use {CUSTOMER_LENGTH} letters or fewer."
            if self._billing:
                # Someone in the directory stays one customer, however their name is typed.
                customers = CustomerStore(self._host.till.store)
                found = customers.find_by_name(name)
                if found is None and not name.isascii():
                    canonical = InvoiceStore(self._host.till.store).canonical_customer(name)
                    if canonical is not None:
                        found = customers.find_by_name(canonical)
                if found is not None:
                    self._billing.customer = found.name
                    self._billing.customer_id = found.id
                else:
                    self._billing.customer = name
                    self._billing.customer_id = None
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
        if self._billing and self._session.pay_mode == "invoice":
            self._host.open_naming("invoice", text, title=title, done=take)

    @Slot()
    def acceptInvoice(self) -> None:
        bill = self._billing
        sale = self._session.sale
        if (
            bill is None
            or self._session.pay_mode != "invoice"
            or not bill.customer
            or self._settle_first()
            or self._session.unsaved is not None
            or sale.mismatch
        ):
            return
        with sale.pin_pricing_instant():
            if notice := self._revalidate_billing():
                self._host.emit(notice)
                return
            customer_id = bill.customer_id
            customer_name = bill.customer
            if customer_id is None:
                try:
                    ensured = CustomerService(self._host.till).ensure(customer_name)
                    customer_id = ensured.id
                    customer_name = ensured.name
                except (SaveFailed, ValueError) as error:
                    self._host.emit(f"Invoice not recorded. Try again: {error}")
                    return
            due_at = due_date_for(self._invoice_today().date(), bill.term)
            problem = self._session.pay_step(
                lambda: sale.pay_invoice(bill.amount, customer_name, bill.note, due_at, customer_id)
            )
        if problem:
            self._host.emit(f"Invoice not recorded. Try again: {problem}")
            return
        self._session.pay_mode = "cash"
        self._session.entry = ""
        self.reset()
        self._session.finish_or_stay(0)
