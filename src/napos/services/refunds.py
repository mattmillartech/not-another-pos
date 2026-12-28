"""The refund workflow service: find a past sale, quote returns, and persist refunds. Plain Python, no Qt."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime, timedelta
from typing import Any
from uuid import uuid4

from ..data.store import ExchangeQuote, ExchangeResult, Handover, PastSale, Quote, RefundChanged
from ..domain.invoices import WAYS
from ..domain.money import ONE, money, parse_decimal, quantity_text
from ..domain.payouts import Period
from ..domain.receipt import format_weight_breakdown
from ..domain.refunds import CARDS, CASH, INVOICE
from ..domain.sale import Product, Sale, scanned
from .till import SaveFailed, Till

SALES = 8  # past sales on one page
LINES = 4  # sale lines on one page in refund mode
EXCHANGE_RETURN_LINES = 2  # return lines on one page in exchange mode
EXCHANGE_REPLACEMENT_LINES = 2  # replacement lines on one page in exchange mode
EXCHANGE_BROWSE_ITEMS = 10  # catalog products on one page of the inline replacement picker
READ_BACK = 12  # returned lines on one page of the review
REASONS = ("Changed their mind", "Damaged or spoiled", "Rang up wrong", "Something else")
DATE_PRESETS = ("all", "today", "yesterday", "week")


def date_preset_bounds(preset: str, today: date) -> tuple[int, int] | None:
    """Epoch-second bounds for a list date preset, or None for all dates."""
    if preset == "today":
        return Period(today, today, "").bounds()
    if preset == "yesterday":
        day = today - timedelta(days=1)
        return Period(day, day, "").bounds()
    if preset == "week":
        return Period(today - timedelta(days=6), today, "").bounds()
    return None


class RefundDesk:
    """One visit to the Sales / Refund screen. Nothing is written until `confirm`."""

    def __init__(self, till: Till, today: Callable[[], date] = date.today) -> None:
        self.till = till
        self.today = today
        self.page = 0
        self.date_preset = "all"
        self.query = ""
        self.number: int | None = None
        self.past: PastSale | None = None
        self.done: Handover | None = None
        self.exchange_done: ExchangeResult | None = None
        self._made: Quote | None = None  # the quote the saved refund was made from
        self._reset()

    def _reset(self) -> None:
        self.flow = "refund"  # "refund" or "exchange"
        self.back: list[int] = []
        self.restock: set[int] = set()
        self.choice = 0
        self.cash_instead = False
        self.reason = ""
        self.reviewing = False
        # What the clerk is looking at while reviewing, with the value of each line. Confirming sends this.
        self.reviewed: tuple[Quote, tuple[int, ...]] | None = None
        self.reviewed_exchange: tuple[ExchangeQuote, tuple[int, ...], Sale] | None = None
        self.typing: int | None = None
        self.line_page = 0
        self.review_page = 0
        self.replacements: list[tuple[str, int]] = []  # (product_key, quantity_thousandths)
        self.replacement_page = 0
        self.pay_method = CASH
        self.browsing = False
        self.browse_query = ""
        self.browse_page = 0
        self.request = uuid4().hex  # one per refund or exchange, so a retry cannot pay twice

    @property
    def exchange_mode(self) -> bool:
        return self.flow == "exchange"

    def _lines_per_page(self) -> int:
        return EXCHANGE_RETURN_LINES if self.exchange_mode else LINES

    # ----- what the clerk does -----

    def _bounds(self) -> tuple[int, int] | None:
        return date_preset_bounds(self.date_preset, self.today())

    def _matched_methods(self) -> tuple[str, ...]:
        cleaned = self.query.strip().casefold()
        if not cleaned:
            return ()
        keys = [CASH, *CARDS, INVOICE, *self.till.others]
        return tuple(key for key in keys if cleaned in self.till.method_name(key).casefold())

    def set_date_preset(self, preset: str) -> None:
        if self.number is None and preset in DATE_PRESETS:
            self.date_preset, self.page = preset, 0

    def set_query(self, query: str) -> None:
        if self.number is None:
            self.query, self.page = " ".join(query.split()), 0

    def reset_filters(self) -> None:
        if self.number is None:
            self.date_preset, self.query, self.page = "all", "", 0

    def turn(self, by: int) -> None:
        if self.number is None:
            self.page = max(0, self.page + by)  # view() holds it to the pages there are
        elif self.reviewing:
            last = max((sum(map(bool, self.back)) - 1) // READ_BACK, 0)
            self.review_page = max(0, min(self.review_page + by, last))
        elif self.past:
            per_page = self._lines_per_page()
            last = (len(self.past.lines) - 1) // per_page
            self.line_page = max(0, min(self.line_page + by, last))

    def open(self, number: int) -> str:
        try:
            past = self.till.past_sale(number)
        except KeyError:
            return f"There is no sale {number}."
        self._reset()
        self.number, self.past, self.done, self.exchange_done = number, past, None, None
        self.back = [0] * len(past.lines)
        return ""

    def leave_sale(self) -> None:
        """Back one step: from browse or review to the sale, or from the sale to the list."""
        if self.browsing and not self.reviewing and self.done is None and self.exchange_done is None:
            self.browsing = False
            return
        if self.reviewing and self.done is None and self.exchange_done is None:
            self.reviewing = False
            self.reviewed = None
            self.reviewed_exchange = None
            return
        self.number, self.past, self.done, self.exchange_done = None, None, None, None
        self._reset()

    def set_flow(self, flow: str) -> None:
        """Switch between Refund and Exchange modes while editing a past sale."""
        if (
            self.past is not None
            and not self.reviewing
            and self.done is None
            and self.exchange_done is None
            and flow in ("refund", "exchange")
        ):
            self.flow = flow
            self.browsing = False
            per_page = self._lines_per_page()
            last = max((len(self.past.lines) - 1) // per_page, 0)
            self.line_page = min(self.line_page, last)

    def _can_edit_exchange(self) -> bool:
        return (
            self.past is not None
            and self.exchange_mode
            and not self.reviewing
            and self.done is None
            and self.exchange_done is None
        )

    def set_browsing(self, open_picker: bool) -> None:
        if self._can_edit_exchange():
            self.browsing = open_picker
            if not open_picker:
                self.browse_page = 0

    def set_browse_query(self, query: str) -> str:
        """Search or scan for a replacement item by barcode, short code, or name."""
        if not self._can_edit_exchange():
            return ""
        cleaned = " ".join(query.split())
        if not cleaned:
            self.browse_query, self.browse_page = "", 0
            return ""
        # Exact barcode or short code match adds immediately for fast counter swaps.
        exact = scanned(self._eligible_catalog(), cleaned)
        if exact is not None:
            self.browse_query, self.browse_page, self.browsing = "", 0, False
            return self.add_replacement(exact.key)
        self.browse_query, self.browse_page, self.browsing = cleaned, 0, True
        return ""

    def clear_browse_query(self) -> None:
        if self._can_edit_exchange():
            self.browse_query, self.browse_page = "", 0

    def turn_browse(self, by: int) -> None:
        if self._can_edit_exchange():
            items = self._filtered_catalog()
            last = max((len(items) - 1) // EXCHANGE_BROWSE_ITEMS, 0)
            self.browse_page = max(0, min(self.browse_page + by, last))

    def scan_replacement(self, code: str) -> str:
        """Add a replacement item from a hardware barcode scan."""
        if not self._can_edit_exchange():
            return ""
        product = scanned(self.till.products.values(), code)
        if product is None:
            return f"No product has the barcode {code[:20]}. Nothing was added."
        if product.weighed:
            return "Weighed items are not supported in the inline exchange picker."
        return self.add_replacement(product.key)

    def add_replacement(self, key: str) -> str:
        if not self._can_edit_exchange():
            return ""
        product = self.till.products.get(key)
        if product is None:
            return "That product is no longer in the catalogue."
        if product.weighed:
            return "Weighed items are not supported in the inline exchange picker."
        for index, (existing_key, qty) in enumerate(self.replacements):
            if existing_key == key:
                self.replacements[index] = (existing_key, qty + ONE)
                return ""
        self.replacements.append((key, ONE))
        self.replacement_page = (len(self.replacements) - 1) // EXCHANGE_REPLACEMENT_LINES
        return ""

    def step_replacement(self, index: int, by: int) -> None:
        if not self._can_edit_exchange() or not 0 <= index < len(self.replacements):
            return
        key, qty = self.replacements[index]
        new_qty = qty + by * ONE
        if new_qty <= 0:
            self.remove_replacement(index)
        else:
            self.replacements[index] = (key, new_qty)

    def remove_replacement(self, index: int) -> None:
        if not self._can_edit_exchange() or not 0 <= index < len(self.replacements):
            return
        self.replacements.pop(index)
        last = max((len(self.replacements) - 1) // EXCHANGE_REPLACEMENT_LINES, 0)
        self.replacement_page = min(self.replacement_page, last)

    def turn_replacements(self, by: int) -> None:
        if self._can_edit_exchange():
            last = max((len(self.replacements) - 1) // EXCHANGE_REPLACEMENT_LINES, 0)
            self.replacement_page = max(0, min(self.replacement_page + by, last))

    def set_pay_method(self, method: str) -> None:
        if self._can_edit_exchange() and method in self._exchange_pay_methods():
            self.pay_method = method

    def _eligible_catalog(self) -> list[Product]:
        return sorted(
            (p for p in self.till.products.values() if not p.hidden and not p.weighed),
            key=lambda p: (p.display_name.casefold(), p.key),
        )

    def _filtered_catalog(self) -> list[Product]:
        items = self._eligible_catalog()
        cleaned = self.browse_query.strip().casefold()
        if not cleaned:
            return items
        return [
            p
            for p in items
            if cleaned in p.display_name.casefold()
            or cleaned in p.name.casefold()
            or (p.code and cleaned in p.code.casefold())
            or (p.barcode and cleaned in p.barcode.casefold())
        ]

    def _exchange_pay_methods(self) -> list[str]:
        methods = [CASH, *CARDS]
        for key, other in self.till.others.items():
            if other.active and key not in methods:
                methods.append(key)
        return methods

    def _replacement_sale(self) -> Sale:
        sale = Sale(cash_step=self.till.cash_step, tax=self.till.tax, methods=self.till.methods)
        for key, qty in self.replacements:
            product = self.till.products.get(key)
            if product is not None and qty > 0:
                sale.add(product, qty)
        return sale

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
        return (
            self.past is not None
            and not self.reviewing
            and self.done is None
            and self.exchange_done is None
            and 0 <= row < len(self.back)
        )

    def set(self, row: int, quantity: int) -> None:
        if self._editable(row):
            self.back[row] = max(0, min(quantity, self._left(row)))
            self.choice = 0
            if not self.back[row]:
                self.restock.discard(row)

    def step(self, row: int, by: int) -> None:
        if self._editable(row):
            quantity = self.back[row] + by * ONE
            if by < 0 and self.back[row] % ONE and not self._unit(row):
                quantity = self.back[row] - self.back[row] % ONE  # down to whole pieces
            self.set(row, quantity)

    def all(self, row: int) -> None:
        if self._editable(row):
            self.set(row, self._left(row))

    def everything(self, yes: bool) -> None:
        for row in range(len(self.back)):
            self.set(row, self._left(row) if yes else 0)

    def type_for(self, row: int) -> None:
        self.typing = row if self._editable(row) else None

    def typing_allows_decimal(self) -> bool:
        """Whether the refund line currently being typed accepts fractional input."""
        if self.typing is None or self.past is None:
            return False
        return self.past.weighed(self.typing) or self._left(self.typing) % ONE != 0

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
        assert self.past
        # Part of a piece that was sold that way before can still all come back.
        if quantity % ONE and quantity != self._left(row) and not self.past.weighed(row):
            return "Type a whole number."
        self.typing = None
        self.set(row, quantity)
        return ""

    def toggle_restock(self, row: int) -> None:
        if self._editable(row) and self.back[row]:
            self.restock ^= {row}

    def toggle_cash(self) -> str:
        if self.done is not None or self.exchange_done is not None:
            return ""
        self.cash_instead = not self.cash_instead
        return self._look()

    def choose(self, index: int) -> str:
        if self.done is not None or self.exchange_done is not None:
            return ""
        self.choice = index
        return self._look()

    def set_reason(self, reason: str) -> None:
        if self.past is not None and not self.reviewing and self.done is None and self.exchange_done is None:
            self.reason = reason

    def _look(self) -> str:
        """While reviewing, what the screen shows after the clerk changes how it goes back."""
        return self._show_review() if self.reviewing else ""

    def _show_review(self) -> str:
        if self.number is not None and self.till.past_sale(self.number) != self.past:
            self._read_again()
            noun = "exchange" if self.exchange_mode else "refund"
            return f"This sale has changed; look at the {noun} again."
        if self.exchange_mode:
            self.browsing = False
            sale = self._replacement_sale()
            quote, problem = self._exchange_quote(sale)
            self.reviewing = quote is not None
            self.reviewed_exchange = None
            if quote is not None and self.number is not None:
                self.reviewed_exchange = quote, self.till.line_amounts(self.number, self.back), sale
            return problem
        quote_ref = self._quote()[0]
        self.reviewing = quote_ref is not None
        self.reviewed = None
        if quote_ref is not None and self.number is not None:
            self.reviewed = quote_ref, self.till.line_amounts(self.number, self.back)
        return ""

    def review(self) -> str:
        if self.typing is not None:
            return "Press Set or Cancel on the quantity first."
        if self.reason:
            self.review_page = 0
            return self._show_review()
        return ""

    def confirm(self, clerk: str) -> str:
        if self.exchange_mode:
            return self._confirm_exchange(clerk)
        if not self.reviewing or self.reviewed is None or self.number is None or self.done is not None:
            return ""
        quote = self.reviewed[0]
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
            if isinstance(error.__cause__, RefundChanged):
                self._read_again()
            return f"Not saved: {error}"
        return self.till.open_for_refund(self.request) if self.done.cash else ""

    def _confirm_exchange(self, clerk: str) -> str:
        if (
            not self.reviewing
            or self.reviewed_exchange is None
            or self.number is None
            or self.exchange_done is not None
        ):
            return ""
        quote, _, sale = self.reviewed_exchange
        try:
            self.exchange_done = self.till.exchange(
                self.request,
                self.number,
                clerk,
                self.reason,
                quote,
                sale,
                frozenset(self.restock),
                self.cash_instead,
            )
        except SaveFailed as error:
            if isinstance(error.__cause__, RefundChanged):
                self._read_again()
            return f"Not saved: {error}"
        if self.exchange_done.cash_collected > 0:
            return self.till.open_for_sale(self.exchange_done.replacement_sale_id)
        if self.exchange_done.handover.cash > 0:
            return self.till.open_for_refund(self.request)
        return ""

    def _read_again(self) -> None:
        """The sale changed after it was reviewed: show it as it is now, to be reviewed again."""
        assert self.number is not None
        self.past = self.till.past_sale(self.number)
        self.reviewing, self.reviewed, self.reviewed_exchange, self.choice = False, None, None, 0
        for row in range(len(self.back)):
            self.set(row, self.back[row])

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

    def _exchange_quote(self, sale: Sale) -> tuple[ExchangeQuote | None, str]:
        if self.number is None or not any(self.back) or not sale.lines:
            return None, ""
        try:
            return (
                self.till.quote_exchange(self.number, self.back, sale, self.pay_method, self.cash_instead),
                "",
            )
        except ValueError as error:
            return None, str(error)

    def _rows(self, amounts: tuple[int, ...]) -> list[dict[str, Any]]:
        assert self.past
        rows = []
        per_page = self._lines_per_page()
        first = self.line_page * per_page
        for row in range(first, min(first + per_page, len(self.past.lines))):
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
            bounds = self._bounds()
            method_keys = self._matched_methods()
            count = self.till.sale_count(bounds=bounds, query=self.query, method_keys=method_keys)
            pages = max((count - 1) // SALES + 1, 1)
            self.page = max(0, min(self.page, pages - 1))
            sales = [
                {
                    "number": number,
                    "when": datetime.fromisoformat(at).astimezone().strftime("%b %d, %H:%M"),
                    "clerk": clerk,
                    "total": money(total),
                    "refunded": bool(refunds),
                }
                for number, at, clerk, total, refunds in self.till.recent_sales(
                    SALES, self.page * SALES, bounds=bounds, query=self.query, method_keys=method_keys
                )
            ]
            return {
                "mode": "list",
                "title": "Sales",
                "sales": sales,
                "page": self.page,
                "pages": pages,
                "datePreset": self.date_preset,
                "query": self.query,
                "filtered": self.date_preset != "all" or bool(self.query),
            }
        title = f"{'Exchange' if self.exchange_mode else 'Refund'}  \u00b7  sale {self.number}"
        if self.exchange_done is not None:
            res = self.exchange_done
            collected = (
                f"{money(res.net_balance + res.rounding)} by {self.till.method_name(res.payment_method)}"
                if res.net_balance > 0
                else ""
            )
            return {
                "mode": "done",
                "flow": "exchange",
                "title": title,
                "gives": self._gives(res.handover, None),
                "forfeited": money(res.handover.forfeited) if res.handover.forfeited else "",
                "openByKey": res.cash_moved and not self.till.has_drawer,
                "exchangeId": res.exchange_id,
                "replacementNumber": res.replacement_sale_id,
                "returnCredit": money(res.return_credit),
                "replacementTotal": money(res.replacement_total),
                "netBalance": res.net_balance,
                "netAmount": money(abs(res.net_balance + res.rounding if res.net_balance > 0 else res.net_balance)),
                "collected": collected,
                "evenExchange": res.net_balance == 0,
            }
        if self.done is not None:
            return {
                "mode": "done",
                "flow": "refund",
                "title": title,
                "gives": self._gives(self.done, self._made),
                "forfeited": money(self.done.forfeited) if self.done.forfeited else "",
                "openByKey": bool(self.done.cash) and not self.till.has_drawer,
            }
        if self.exchange_mode:
            return self._exchange_view(title)
        quotes, problem = self._quotes()
        quote: Quote | None
        if self.reviewing and self.reviewed is not None:
            quote, amounts = self.reviewed
        else:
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
            typing = {
                "name": self.past.names[self.typing],
                "ask": f"{asks} Up to {left}.",
                "allowDecimal": self.typing_allows_decimal(),
            }
        returned = [
            {"name": self.past.names[row], "quantity": self._amount(row, q), "restock": row in self.restock}
            for row, q in enumerate(self.back)
            if q
        ]
        return {
            "mode": "review" if self.reviewing else "sale",
            "flow": "refund",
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

    def _exchange_view(self, title: str) -> dict[str, Any]:
        assert self.past is not None and self.number is not None
        ex_quote: ExchangeQuote | None
        if self.reviewing and self.reviewed_exchange is not None:
            ex_quote, amounts, sale = self.reviewed_exchange
            problem = ""
        else:
            sale = self._replacement_sale()
            ex_quote, problem = self._exchange_quote(sale)
            if any(self.back):
                try:
                    amounts = self.till.line_amounts(self.number, self.back)
                except ValueError:
                    amounts = ()
            else:
                amounts = ()
        return_credit = ex_quote.return_credit if ex_quote is not None else sum(amounts)
        replacement_total = ex_quote.replacement_total if ex_quote is not None else sale.total
        net_balance = replacement_total - return_credit
        rounding = ex_quote.rounding if ex_quote is not None else 0
        if ex_quote is None and net_balance > 0 and self.pay_method == CASH:
            from ..domain.money import round_cash

            rounding = round_cash(net_balance, sale.cash_step) - net_balance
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
        priced = sale.priced()
        all_replacements = [
            {
                "index": idx,
                "key": line.product.key,
                "name": line.product.display_name,
                "unitPrice": f"{money(line.product.price)} each",
                "quantity": quantity_text(line.quantity),
                "amount": money(line.gross),
            }
            for idx, line in enumerate(priced)
        ]
        rep_pages = max((len(all_replacements) - 1) // EXCHANGE_REPLACEMENT_LINES + 1, 1)
        self.replacement_page = max(0, min(self.replacement_page, rep_pages - 1))
        rep_start = self.replacement_page * EXCHANGE_REPLACEMENT_LINES
        catalog = self._filtered_catalog()
        browse_pages = max((len(catalog) - 1) // EXCHANGE_BROWSE_ITEMS + 1, 1)
        self.browse_page = max(0, min(self.browse_page, browse_pages - 1))
        browse_start = self.browse_page * EXCHANGE_BROWSE_ITEMS
        browse_items = [
            {
                "key": p.key,
                "name": p.display_name,
                "price": money(p.price),
                "code": p.code or p.barcode,
            }
            for p in catalog[browse_start : browse_start + EXCHANGE_BROWSE_ITEMS]
        ]
        pay_methods = [{"key": key, "label": self.till.method_name(key)} for key in self._exchange_pay_methods()]
        if net_balance > 0:
            net_label = "Net balance to collect"
            net_display = money(net_balance + rounding)
        elif net_balance < 0:
            net_label = "Net balance to give back"
            net_display = money(-net_balance)
        elif return_credit > 0 and replacement_total > 0:
            net_label = "Even exchange"
            net_display = money(0)
        else:
            net_label = "Net balance"
            net_display = money(0)
        gives = self._gives(ex_quote.handover, None) if ex_quote is not None and net_balance < 0 else []
        return {
            "mode": "review" if self.reviewing else "sale",
            "flow": "exchange",
            "title": title,
            "paid": "Paid with " + paid if paid else "Nothing was paid",
            "rows": self._rows(amounts),
            "returned": returned[self.review_page * READ_BACK : (self.review_page + 1) * READ_BACK],
            "reviewPage": self.review_page,
            "reviewPages": max((len(returned) - 1) // READ_BACK + 1, 1),
            "page": self.line_page,
            "pages": (len(self.past.lines) - 1) // EXCHANGE_RETURN_LINES + 1,
            "replacements": all_replacements[rep_start : rep_start + EXCHANGE_REPLACEMENT_LINES],
            "allReplacements": all_replacements,
            "replacementPage": self.replacement_page,
            "replacementPages": rep_pages,
            "browsing": self.browsing,
            "browseQuery": self.browse_query,
            "browseItems": browse_items,
            "browsePage": self.browse_page,
            "browsePages": browse_pages,
            "returnCredit": f"-{money(return_credit)}" if return_credit else money(0),
            "replacementTotal": money(replacement_total),
            "netBalance": net_balance,
            "netLabel": net_label,
            "netDisplay": net_display,
            "rounding": money(rounding) if rounding else "",
            "payMethods": pay_methods,
            "payMethod": self.pay_method,
            "payMethodLabel": self.till.method_name(self.pay_method),
            "gives": gives,
            "forfeited": money(ex_quote.handover.forfeited) if ex_quote and ex_quote.handover.forfeited else "",
            "choices": [],
            "choice": 0,
            "cardPaid": (
                net_balance < 0
                and (any(t.method.key in CARDS for t in self.past.tenders) or self.past.invoice_way not in ("", CASH))
            ),
            "cashInstead": self.cash_instead,
            "cashInsteadText": ("Invoice" if self.past.invoice_way else "Card")
            + " money as cash: "
            + ("yes" if self.cash_instead else "no"),
            "keep": "",
            "reasons": list(REASONS),
            "reason": self.reason,
            "ready": ex_quote is not None and bool(self.reason),
            "problem": problem,
            "typing": typing,
        }
