"""The refund workflow service: find a past sale, quote returns, and persist refunds. Plain Python, no Qt."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime, timedelta
from typing import Any
from uuid import uuid4

from ..data.store import Handover, PastSale, Quote, SalesFilter
from ..domain.invoices import WAYS
from ..domain.money import ONE, money, parse_decimal, quantity_text
from ..domain.payouts import Period
from ..domain.receipt import format_weight_breakdown
from ..domain.refunds import CARDS, CASH, INVOICE
from .till import SaveFailed, Till

SALES = 8  # past sales on one page
LINES = 4  # sale lines on one page
READ_BACK = 12  # returned lines on one page of the review
REASONS = ("Changed their mind", "Damaged or spoiled", "Rang up wrong", "Something else")
DATE_PRESETS = ("today", "yesterday", "last7", "week", "all")
KEYPAD_MODES = ("receipt", "amount")
CLERK_PAGE_SIZE = 2
METHOD_PAGE_SIZE = 2


def date_preset_bounds(preset: str, today: date) -> tuple[int, int] | None:
    """Epoch-second bounds for a list date preset, or None for all dates."""
    if preset == "today":
        return Period(today, today, "").bounds()
    if preset == "yesterday":
        day = today - timedelta(days=1)
        return Period(day, day, "").bounds()
    if preset in ("week", "last7"):
        return Period(today - timedelta(days=6), today, "").bounds()
    return None


class RefundDesk:
    """One visit to the Sales / Refund screen. Nothing is written until `confirm`."""

    def __init__(
        self,
        till: Till,
        cash_step: int | None = None,
        now: Callable[[], datetime] | None = None,
        today: Callable[[], date] | None = None,
    ) -> None:
        self.till = till
        self.cash_step = till.cash_step if cash_step is None else cash_step
        self.now: Callable[[], datetime] = now or (lambda: datetime.now().astimezone())
        self.today: Callable[[], date] = today or (lambda: self.now().astimezone().date())
        self.page = 0
        self.date_preset = "all"
        self.clerk_filter = ""
        self.method_filter = ""
        self.item_filter = ""
        self.amount_filter: int | None = None
        self.query = ""
        self.keypad_mode = "receipt"
        self.clerk_page = 0
        self.method_page = 0
        self.number: int | None = None
        self.past: PastSale | None = None
        self.done: Handover | None = None
        self._made: Quote | None = None  # the quote the saved refund was made from
        self._reset()

    def _reset(self) -> None:
        self.back: list[int] = []
        self.restock: set[int] = set()
        self.choice = 0
        self.cash_instead = False
        self.reason = ""
        self.reviewing = False
        self.typing: int | None = None
        self.line_page = 0
        self.review_page = 0
        self.request = uuid4().hex  # one per refund, so a retry cannot pay twice

    # ----- filters -----

    @property
    def has_filters(self) -> bool:
        return (
            self.date_preset != "all"
            or bool(self.clerk_filter)
            or bool(self.method_filter)
            or bool(self.item_filter)
            or self.amount_filter is not None
            or bool(self.query)
        )

    def _bounds(self) -> tuple[int, int] | None:
        return date_preset_bounds(self.date_preset, self.today())

    def _matched_methods(self) -> tuple[str, ...]:
        cleaned = self.query.strip().casefold()
        if not cleaned:
            return ()
        keys = [CASH, *CARDS, INVOICE, *self.till.others]
        return tuple(key for key in keys if cleaned in self.till.method_name(key).casefold())

    def _filters(self) -> SalesFilter:
        bounds = self._bounds()
        start_epoch, end_epoch = bounds if bounds is not None else (None, None)
        return SalesFilter(
            start_epoch=start_epoch,
            end_epoch=end_epoch,
            clerk=self.clerk_filter,
            method=self.method_filter,
            item=self.item_filter,
            amount_cents=self.amount_filter,
            query=self.query,
            method_keys=self._matched_methods(),
        )

    def set_date_preset(self, preset: str) -> None:
        if self.number is None and preset in DATE_PRESETS and self.date_preset != preset:
            self.date_preset = preset
            self.page = 0

    def set_clerk(self, clerk: str) -> None:
        if self.clerk_filter != clerk:
            self.clerk_filter = clerk
            self.page = 0

    def set_method(self, method: str) -> None:
        if self.method_filter != method:
            self.method_filter = method
            self.page = 0

    def set_item(self, item: str) -> None:
        cleaned = " ".join(item.split())
        if self.item_filter != cleaned:
            self.item_filter = cleaned
            self.page = 0

    def set_amount(self, cents: int | None) -> None:
        if self.amount_filter != cents:
            self.amount_filter = cents
            self.page = 0

    def set_query(self, query: str) -> None:
        if self.number is None:
            self.query, self.page = " ".join(query.split()), 0

    def set_keypad_mode(self, mode: str) -> None:
        if mode in KEYPAD_MODES:
            self.keypad_mode = mode

    def clear_filters(self) -> None:
        self.date_preset = "all"
        self.clerk_filter = ""
        self.method_filter = ""
        self.item_filter = ""
        self.amount_filter = None
        self.query = ""
        self.page = 0
        self.clerk_page = 0
        self.method_page = 0

    def reset_filters(self) -> None:
        if self.number is None:
            self.clear_filters()

    def _clerk_options(self) -> list[str]:
        options = list(dict.fromkeys([*self.till.clerks(), *self.till.sale_clerks()]))
        if self.clerk_filter and self.clerk_filter not in options:
            options.append(self.clerk_filter)
        return options

    def _method_options(self) -> list[str]:
        active_others = [key for key, other in self.till.others.items() if other.active]
        options = list(dict.fromkeys([CASH, *CARDS, *active_others, *self.till.sale_methods()]))
        if self.method_filter and self.method_filter not in options:
            options.append(self.method_filter)
        return options

    def next_clerks(self) -> None:
        options = self._clerk_options()
        if len(options) > CLERK_PAGE_SIZE:
            pages = (len(options) - 1) // CLERK_PAGE_SIZE + 1
            self.clerk_page = (self.clerk_page + 1) % pages

    def next_methods(self) -> None:
        options = self._method_options()
        if len(options) > 3:
            pages = (len(options) - 1) // METHOD_PAGE_SIZE + 1
            self.method_page = (self.method_page + 1) % pages

    # ----- what the clerk does -----

    def turn(self, by: int) -> None:
        if self.number is None:
            last = max((self.till.search_sales_count(self._filters()) - 1) // SALES, 0)
            self.page = max(0, min(self.page + by, last))
        elif self.reviewing:
            last = max((sum(map(bool, self.back)) - 1) // READ_BACK, 0)
            self.review_page = max(0, min(self.review_page + by, last))
        elif self.past:
            last = (len(self.past.lines) - 1) // LINES
            self.line_page = max(0, min(self.line_page + by, last))

    def open(self, number: int) -> str:
        try:
            past = self.till.past_sale(number)
        except KeyError:
            return f"There is no sale {number}."
        self._reset()
        self.number, self.past, self.done = number, past, None
        self.back = [0] * len(past.lines)
        return ""

    def leave_sale(self) -> None:
        """Back one step: from the review to the sale, or from the sale to the list."""
        if self.reviewing and self.done is None:
            self.reviewing = False
            return
        self.number, self.past, self.done = None, None, None
        self._reset()

    def _left(self, row: int) -> int:
        assert self.past
        line = self.past.lines[row]
        return line.quantity - line.returned

    def _unit(self, row: int) -> str:
        """The unit of weight, empty for a line not sold by weight."""
        assert self.past
        return self.past.units[row] if self.past.weighed(row) else ""

    def _amount(self, row: int, quantity: int) -> str:
        """A quantity on this line. A weight is always net: the container was never sold."""
        unit = self._unit(row)
        return f"{quantity_text(quantity)} {unit} net" if unit else quantity_text(quantity)

    def _editable(self, row: int) -> bool:
        return self.past is not None and not self.reviewing and self.done is None and 0 <= row < len(self.back)

    def set(self, row: int, quantity: int) -> None:
        if self._editable(row):
            self.back[row] = max(0, min(quantity, self._left(row)))
            self.choice = 0
            if not self.back[row]:
                self.restock.discard(row)

    def step(self, row: int, by: int) -> None:
        if self._editable(row):
            self.set(row, self.back[row] + by * ONE)

    def all(self, row: int) -> None:
        if self._editable(row):
            self.set(row, self._left(row))

    def everything(self, yes: bool) -> None:
        for row in range(len(self.back)):
            self.set(row, self._left(row) if yes else 0)

    def type_for(self, row: int) -> None:
        self.typing = row if self._editable(row) else None

    def typed(self, entry: str) -> str:
        """Take the keypad's quantity for the line being typed."""
        row = self.typing
        if row is None:
            return ""
        try:
            quantity = parse_decimal(entry, 3)
        except ValueError:
            return "Type a quantity."
        if quantity > self._left(row):
            return f"Only {self._amount(row, self._left(row))} can come back."
        self.typing = None
        self.set(row, quantity)
        return ""

    def toggle_restock(self, row: int) -> None:
        if self._editable(row) and self.back[row]:
            self.restock ^= {row}

    def toggle_cash(self) -> None:
        self.cash_instead = not self.cash_instead

    def choose(self, index: int) -> None:
        self.choice = index

    def review(self) -> str:
        if self.typing is not None:
            return "Press Set or Cancel on the quantity first."
        if self.reason and self._quote()[0]:
            self.reviewing, self.review_page = True, 0
        return ""

    def confirm(self, clerk: str) -> str:
        quote, problem = self._quote()
        if not self.reviewing or quote is None or self.number is None or self.done is not None:
            return problem
        try:
            self.done = self.till.refund(
                self.request,
                self.number,
                clerk,
                self.reason,
                quote,
                frozenset(self.restock),
                self.cash_instead,
            )
            self._made = quote
        except SaveFailed as error:
            return f"Not saved: {error}"
        return self.till.open_for_refund(self.request) if self.done.cash else ""

    # ----- what the screen reads -----

    def _quotes(self) -> tuple[list[Quote], str]:
        if self.number is None or not any(self.back):
            return [], ""
        try:
            return self.till.quotes(self.number, self.back, self.cash_instead), ""
        except ValueError as error:  # includes RefundBlocked: the rules allow no way to do it
            return [], str(error)

    def _quote(self) -> tuple[Quote | None, str]:
        quotes, problem = self._quotes()
        if not quotes:
            return None, problem
        return quotes[min(self.choice, len(quotes) - 1)], ""

    def _gives(self, handover: Handover, quote: Quote | None) -> list[dict[str, str]]:
        gives = []
        if handover.cash:
            gives.append({"label": "Cash", "amount": money(handover.cash)})
        for back in handover.other:
            if back.method == INVOICE:
                label = "Take off the invoice"
            elif back.method in CARDS:
                label = f"Back on {back.method} (it paid {money(back.originally)})"
            elif back.method in WAYS:  # an invoice was paid with it
                label = "Back another way" if back.method == WAYS[-1] else f"Back by {back.method.lower()}"
            else:
                label = f"Back on {self.till.method_name(back.method)}"
            gives.append({"label": label, "amount": money(back.amount)})
        if handover.vouchers:
            key = next((p.key for p in quote.choice.methods if p.vouchers), "") if quote else ""
            name = self.till.method_name(key) if key else "voucher"
            # What one was worth when the sale was made, whatever it is worth now.
            tenders = self.past.tenders if self.past else []
            value = next((t.method.denomination for t in tenders if t.method.key == key), 0)
            amount = money(handover.vouchers * value) if value else ""
            gives.append({"label": f"{handover.vouchers} \u00d7 {name}", "amount": amount})
        return gives

    def _choices(self, quotes: list[Quote]) -> list[str]:
        if len(quotes) < 2:
            return []

        def paid_back(quote: Quote) -> int:
            return quote.handover.cash + sum(back.amount for back in quote.handover.other)

        extra = paid_back(quotes[1]) - paid_back(quotes[0])
        return ["The usual way", f"One voucher fewer, {money(extra)} more money"]

    def _rows(self, amounts: tuple[int, ...]) -> list[dict[str, Any]]:
        assert self.past
        rows = []
        first = self.line_page * LINES
        for row in range(first, min(first + LINES, len(self.past.lines))):
            line = self.past.lines[row]
            key = self.past.keys[row]
            product = self.till.products.get(key) if key else None
            custom = not key
            already = f", {quantity_text(line.returned)} already back" if line.returned else ""
            unit, tare = self._unit(row), self.past.tare_weights[row]
            if unit and tare:
                source, gross = self.past.tare_sources[row], self.past.gross_weights[row]
                sold = format_weight_breakdown(line.quantity, gross, tare, source, unit)
            else:
                sold = self._amount(row, line.quantity)
            rows.append(
                {
                    "row": row,
                    "name": self.past.names[row],
                    "sold": f"{sold} sold{already}" + (" \u00b7 Custom" if custom else ""),
                    "back": quantity_text(self.back[row]),
                    "amount": money(amounts[row]) if amounts else money(0),
                    "left": line.quantity > line.returned,
                    "counted": product is not None
                    and product.stock is not None
                    and product.counted_like(self.past.weighed(row), self.past.units[row])
                    and self.back[row] > 0,
                    "restock": row in self.restock,
                    "custom": custom,
                }
            )
        return rows

    def view(self) -> dict[str, Any]:
        if self.past is None or self.number is None:
            filters = self._filters()
            match_count = self.till.search_sales_count(filters)
            pages = max((match_count - 1) // SALES + 1, 1)
            self.page = max(0, min(self.page, pages - 1))
            sales = [
                {
                    "number": row.number,
                    "when": datetime.fromisoformat(row.at).astimezone().strftime("%b %d, %H:%M"),
                    "clerk": row.clerk,
                    "payment": ", ".join(self.till.method_name(m) for m in row.methods),
                    "total": money(row.total),
                    "refunded": bool(row.refunds),
                }
                for row in self.till.search_sales(SALES, self.page * SALES, filters)
            ]
            all_clerks = self._clerk_options()
            if len(all_clerks) > CLERK_PAGE_SIZE:
                clerk_pages = (len(all_clerks) - 1) // CLERK_PAGE_SIZE + 1
                self.clerk_page = min(self.clerk_page, clerk_pages - 1)
                first_clerk = self.clerk_page * CLERK_PAGE_SIZE
                shown_clerks = all_clerks[first_clerk : first_clerk + CLERK_PAGE_SIZE]
                more_clerks = True
            else:
                shown_clerks = all_clerks
                more_clerks = False
            all_methods = self._method_options()
            if len(all_methods) > 3:
                method_pages = (len(all_methods) - 1) // METHOD_PAGE_SIZE + 1
                self.method_page = min(self.method_page, method_pages - 1)
                first_method = self.method_page * METHOD_PAGE_SIZE
                shown_method_keys = all_methods[first_method : first_method + METHOD_PAGE_SIZE]
                more_methods = True
            else:
                shown_method_keys = all_methods
                more_methods = False
            shown_methods = [{"key": key, "label": self.till.method_name(key)} for key in shown_method_keys]
            return {
                "mode": "list",
                "title": "Sales",
                "sales": sales,
                "page": self.page,
                "pages": pages,
                "matchCount": match_count,
                "datePreset": self.date_preset,
                "clerkFilter": self.clerk_filter,
                "methodFilter": self.method_filter,
                "itemFilter": self.item_filter,
                "amountFilter": money(self.amount_filter) if self.amount_filter is not None else "",
                "query": self.query,
                "keypadMode": self.keypad_mode,
                "hasFilters": self.has_filters,
                "filtered": self.has_filters,
                "clerks": shown_clerks,
                "allClerks": all_clerks,
                "moreClerks": more_clerks,
                "methods": shown_methods,
                "allMethods": [{"key": key, "label": self.till.method_name(key)} for key in all_methods],
                "moreMethods": more_methods,
            }
        title = f"Refund  \u00b7  sale {self.number}"
        if self.done is not None:
            return {
                "mode": "done",
                "title": title,
                "gives": self._gives(self.done, self._made),
                "forfeited": money(self.done.forfeited) if self.done.forfeited else "",
                "openByKey": bool(self.done.cash) and not self.till.has_drawer,
            }
        quotes, problem = self._quotes()
        quote = quotes[min(self.choice, len(quotes) - 1)] if quotes else None
        amounts = self.till.line_amounts(self.number, self.back) if quote else ()
        total = sum(line.net - line.returned_amount for line in self.past.lines)
        by_method: dict[str, int] = {}
        for tender in self.past.tenders:
            by_method[tender.method.key] = by_method.get(tender.method.key, 0) + tender.applied
        paid = ", ".join(f"{self.till.method_name(method)} {money(applied)}" for method, applied in by_method.items())
        typing = {}
        if self.typing is not None:
            left = self._amount(self.typing, self._left(self.typing))
            asks = "What weight came back, without the container?" if self._unit(self.typing) else "How many came back?"
            typing = {"name": self.past.names[self.typing], "ask": f"{asks} Up to {left}."}
        returned = [
            {"name": self.past.names[row], "quantity": self._amount(row, q), "restock": row in self.restock}
            for row, q in enumerate(self.back)
            if q
        ]
        return {
            "mode": "review" if self.reviewing else "sale",
            "title": title,
            "paid": "Paid with " + paid if paid else "Nothing was paid",
            "rows": self._rows(amounts),
            "returned": returned[self.review_page * READ_BACK : (self.review_page + 1) * READ_BACK],
            "reviewPage": self.review_page,
            "reviewPages": max((len(returned) - 1) // READ_BACK + 1, 1),
            "page": self.line_page,
            "pages": (len(self.past.lines) - 1) // LINES + 1,
            "gives": self._gives(quote.handover, quote) if quote else [],
            "forfeited": money(quote.handover.forfeited) if quote and quote.handover.forfeited else "",
            "choices": self._choices(quotes),
            "choice": min(self.choice, max(len(quotes) - 1, 0)),
            "cardPaid": any(t.method.key in CARDS for t in self.past.tenders)
            or self.past.invoice_way not in ("", CASH),
            "cashInstead": self.cash_instead,
            "cashInsteadText": ("Invoice" if self.past.invoice_way else "Card")
            + " money as cash: "
            + ("yes" if self.cash_instead else "no"),
            "keep": money(total - sum(amounts)),
            "reasons": list(REASONS),
            "reason": self.reason,
            "ready": quote is not None and bool(self.reason),
            "problem": problem,
            "typing": typing,
        }
