"""The refund workflow service: find a past sale, quote returns, and persist refunds. Plain Python, no Qt."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime, timedelta
from typing import Any
from uuid import uuid4

from ..data.store import Handover, PastSale, Quote, RefundChanged
from ..domain.invoices import WAYS
from ..domain.money import ONE, money, parse_decimal, quantity_text
from ..domain.payouts import Period
from ..domain.receipt import format_weight_breakdown
from ..domain.refunds import CARDS, CASH, GIFT_CARD, INVOICE, store_credit_eligible
from ..domain.sale import part_of_a_piece
from ..domain.stored_value import validate_code
from .till import SaveFailed, Till

SALES = 8  # past sales on one page
LINES = 4  # sale lines on one page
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
        self.done_refund_id: int | None = None
        self._made: Quote | None = None  # the quote the saved refund was made from
        self._reset()

    def _reset(self) -> None:
        self.back: list[int] = []
        self.restock: set[int] = set()
        self.choice = 0
        self.cash_instead = False
        self.store_credit = False
        self.store_credit_code = ""
        self.reason = ""
        self.reviewing = False
        # What the clerk is looking at while reviewing, with the value of each line. Confirming sends this.
        self.reviewed: tuple[Quote, tuple[int, ...]] | None = None
        self.typing: int | None = None
        self.line_page = 0
        self.review_page = 0
        self.request = uuid4().hex  # one per refund, so a retry cannot pay twice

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
            last = (len(self.past.lines) - 1) // LINES
            self.line_page = max(0, min(self.line_page + by, last))

    def open(self, number: int) -> str:
        try:
            past = self.till.past_sale(number)
        except KeyError:
            return f"There is no sale {number}."
        self._reset()
        self.number, self.past, self.done, self.done_refund_id = number, past, None, None
        self.back = [0] * len(past.lines)
        return ""

    def leave_sale(self) -> None:
        """Back one step: from the review to the sale, or from the sale to the list."""
        if self.reviewing and self.done is None:
            self.reviewing = False
            return
        self.number, self.past, self.done, self.done_refund_id = None, None, None, None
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
            quantity = self.back[row] + by * ONE
            if by < 0 and self.back[row] % ONE and not self._unit(row) and not self._decimal(row):
                quantity = self.back[row] - self.back[row] % ONE  # down to whole pieces
            self.set(row, quantity)

    def _decimal(self, row: int) -> bool:
        """Whether the line was sold in amounts with decimals."""
        assert self.past
        return self.past.decimals[row]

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
        row = self.typing
        return self.past.weighed(row) or self._decimal(row) or self._left(row) % ONE != 0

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
        fine = not part_of_a_piece(quantity, self.past.weighed(row), self._decimal(row))
        if not fine and quantity != self._left(row):
            return "Use at most two decimal places." if self._decimal(row) else "Type a whole number."
        self.typing = None
        self.set(row, quantity)
        return ""

    def toggle_restock(self, row: int) -> None:
        if self._editable(row) and self.back[row]:
            self.restock ^= {row}

    def toggle_cash(self) -> str:
        if self.done is not None:
            return ""
        self.cash_instead = not self.cash_instead
        if self.cash_instead:
            self.store_credit = False
        return self._look()

    def toggle_store_credit(self) -> str:
        if self.done is not None:
            return ""
        self.store_credit = not self.store_credit
        if self.store_credit:
            self.cash_instead = False
            if not self.store_credit_code:
                self.store_credit_code = self.till.generate_gift_card_code("SC")
        return self._look()

    def set_store_credit_code(self, code: str) -> str:
        if self.done is not None:
            return ""
        try:
            self.store_credit_code = validate_code(code)
        except ValueError as error:
            return str(error)
        return self._look()

    def new_store_credit_code(self) -> str:
        if self.done is not None:
            return ""
        self.store_credit_code = self.till.generate_gift_card_code("SC")
        return self._look()

    def choose(self, index: int) -> str:
        if self.done is not None:
            return ""
        self.choice = index
        return self._look()

    def set_reason(self, reason: str) -> None:
        if self.past is not None and not self.reviewing and self.done is None:
            self.reason = reason

    def _look(self) -> str:
        """While reviewing, what the screen shows after the clerk changes how it goes back."""
        return self._show_review() if self.reviewing else ""

    def _show_review(self) -> str:
        if self.number is not None and self.till.past_sale(self.number) != self.past:
            self._read_again()
            return "This sale has changed; look at the refund again."
        quote = self._quote()[0]
        self.reviewing = quote is not None
        self.reviewed = None
        if quote is not None and self.number is not None:
            self.reviewed = quote, self.till.line_amounts(self.number, self.back)
        return ""

    def review(self) -> str:
        if self.typing is not None:
            return "Press Set or Cancel on the quantity first."
        if self.reason:
            self.review_page = 0
            return self._show_review()
        return ""

    def confirm(self, clerk: str) -> str:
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
                to_store_credit=self.store_credit,
                store_credit_code=self.store_credit_code,
            )
            self._made = quote
            self.done_refund_id = self.till.refund_id_for_request(self.request)
        except SaveFailed as error:
            if isinstance(error.__cause__, RefundChanged):
                self._read_again()
            return f"Not saved: {error}"
        return self.till.open_for_refund(self.request) if self.done.cash else ""

    def _read_again(self) -> None:
        """The sale changed after it was reviewed: show it as it is now, to be reviewed again."""
        assert self.number is not None
        self.past = self.till.past_sale(self.number)
        self.reviewing, self.reviewed, self.choice = False, None, 0
        for row in range(len(self.back)):
            self.set(row, self.back[row])

    # ----- what the screen reads -----

    def _quotes(self) -> tuple[list[Quote], str]:
        if self.number is None or not any(self.back):
            return [], ""
        try:
            return (
                self.till.quotes(
                    self.number,
                    self.back,
                    self.cash_instead,
                    to_store_credit=self.store_credit,
                    store_credit_code=self.store_credit_code,
                ),
                "",
            )
        except ValueError as error:  # includes RefundBlocked: the rules allow no way to do it
            return [], str(error)

    def _quote(self) -> tuple[Quote | None, str]:
        quotes, problem = self._quotes()
        if not quotes:
            return None, problem
        return quotes[min(self.choice, len(quotes) - 1)], ""

    def _sale_currency(self, quote: Quote | None = None, saved_currency: str = "") -> str | None:
        return (
            saved_currency
            or (quote.currency_code if quote is not None else "")
            or (self.past.currency_code if self.past is not None else "")
            or None
        )

    def _gives(
        self,
        handover: Handover,
        quote: Quote | None,
        *,
        currency: str | None = None,
    ) -> list[dict[str, str]]:
        cur = currency or self._sale_currency(quote)
        gives = []
        if handover.cash:
            gives.append({"label": "Cash", "amount": money(handover.cash, cur)})
        for back in handover.other:
            if back.method == INVOICE:
                label = "Take off the invoice"
            elif back.method == GIFT_CARD:
                if back.gift_card_code:
                    prefix = "Back on gift card" if back.originally > 0 else "Store credit"
                    label = f"{prefix} ({back.gift_card_code})"
                else:
                    label = "Store credit"
            elif back.method in CARDS:
                label = f"Back on {back.method} (it paid {money(back.originally, cur)})"
            elif back.method in WAYS:  # an invoice was paid with it
                label = "Back another way" if back.method == WAYS[-1] else f"Back by {back.method.lower()}"
            else:
                label = f"Back on {self.till.method_name(back.method)}"
            gives.append({"label": label, "amount": money(back.amount, cur)})
        if handover.vouchers:
            key = next((p.key for p in quote.choice.methods if p.vouchers), "") if quote else ""
            name = self.till.method_name(key) if key else "voucher"
            # What one was worth when the sale was made, whatever it is worth now.
            tenders = self.past.tenders if self.past else []
            value = next((t.method.denomination for t in tenders if t.method.key == key), 0)
            amount = money(handover.vouchers * value, cur) if value else ""
            gives.append({"label": f"{handover.vouchers} \u00d7 {name}", "amount": amount})
        return gives

    def _gives_shown(
        self,
        handover: Handover,
        quote: Quote | None,
        nothing: bool,
        *,
        currency: str | None = None,
    ) -> list[dict[str, str]]:
        """What goes back. Pieces from a pack can come back for nothing, which is said rather than left blank."""
        cur = currency or self._sale_currency(quote)
        gives = self._gives(handover, quote, currency=cur)
        lines = self.past.lines if self.past else []
        packed = quote is not None and any(n and line.packed for n, line in zip(quote.quantities, lines, strict=False))
        if not gives and nothing and packed:
            label = "Nothing to give back"
            if quote is not None and any(
                n and 0 < line.quantity - line.returned - n < line.pack_size * ONE <= line.quantity - line.returned
                for n, line in zip(quote.quantities, lines, strict=True)
            ):
                label += " — remaining items revert to single-piece pricing"
            gives = [{"label": label, "amount": money(0, cur)}]
        return gives

    def _choices(self, quotes: list[Quote], *, currency: str | None = None) -> list[str]:
        if len(quotes) < 2:
            return []
        cur = currency or self._sale_currency(quotes[0])

        def paid_back(quote: Quote) -> int:
            return quote.handover.cash + sum(back.amount for back in quote.handover.other)

        extra = paid_back(quotes[1]) - paid_back(quotes[0])
        return ["The usual way", f"One voucher fewer, {money(extra, cur)} more money"]

    def _rows(self, amounts: tuple[int, ...], *, currency: str | None = None) -> list[dict[str, Any]]:
        assert self.past
        cur = currency or self._sale_currency()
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
                    "note": self.past.notes[row] if row < len(self.past.notes) else "",
                    "back": quantity_text(self.back[row]),
                    "amount": money(amounts[row], cur) if amounts else money(0, cur),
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
                    "total": money(total, currency_code or None),
                    "refunded": bool(refunds),
                    "corrected": bool(corrected),
                }
                for number, at, clerk, total, refunds, corrected, currency_code in self.till.recent_sales(
                    SALES, self.page * SALES, bounds=bounds, query=self.query, method_keys=method_keys
                )
            ]
            return {
                "mode": "list",
                "title": "Sales & refunds",
                "sales": sales,
                "page": self.page,
                "pages": pages,
                "datePreset": self.date_preset,
                "query": self.query,
                "filtered": self.date_preset != "all" or bool(self.query),
            }
        title = f"Refund  \u00b7  sale {self.number}"
        if self.done is not None:
            done_lines: list[str] = []
            done_more = ""
            done_summary = ""
            done_currency = self._sale_currency(self._made)
            if self.done_refund_id is not None:
                saved_refund = self.till.refund_receipt(self.done_refund_id)
                done_currency = self._sale_currency(self._made, saved_refund.currency_code)
                returned_rows = [row for row, qty in enumerate(self.back) if qty]
                formatted_lines: list[str] = []
                for idx, line in enumerate(saved_refund.lines):
                    qty_text = (
                        f"{quantity_text(line.quantity)} {line.unit}"
                        if line.unit
                        else f"\u00d7 {quantity_text(line.quantity)}"
                    )
                    restocked = idx < len(returned_rows) and returned_rows[idx] in self.restock
                    stock_note = " (back into stock)" if restocked else ""
                    formatted_lines.append(
                        f"{line.name} {qty_text} \u2014 {money(line.total_cents, done_currency)}{stock_note}"
                    )
                done_lines = formatted_lines[:3]
                extra = len(formatted_lines) - len(done_lines)
                if extra > 0:
                    done_more = f"and {extra} more {'item' if extra == 1 else 'items'}"
                parts: list[str] = []
                if saved_refund.reason:
                    parts.append(f"Reason: {saved_refund.reason}")
                if saved_refund.tax_total:
                    parts.append(f"Tax returned: {money(saved_refund.tax_total, done_currency)}")
                done_summary = "  \u00b7  ".join(parts)
            return {
                "mode": "done",
                "title": title,
                "refundId": self.done_refund_id,
                "saleNumber": self.number,
                "gives": self._gives_shown(self.done, self._made, not self.done.forfeited, currency=done_currency),
                "forfeited": money(self.done.forfeited, done_currency) if self.done.forfeited else "",
                "openByKey": bool(self.done.cash) and not self.till.has_drawer,
                "storeCreditEligible": (
                    store_credit_eligible(self._made.choice, invoice_paid=bool(self.past.invoice_paid))
                    if self._made is not None
                    else any(
                        not t.method.held and (t.method.key != INVOICE or bool(self.past.invoice_paid))
                        for t in self.past.tenders
                    )
                ),
                "doneLines": done_lines,
                "doneMore": done_more,
                "doneSummary": done_summary,
            }
        quotes, problem = self._quotes()
        quote: Quote | None
        if self.reviewing and self.reviewed is not None:
            quote, amounts = self.reviewed
        else:
            quote = quotes[min(self.choice, len(quotes) - 1)] if quotes else None
            amounts = self.till.line_amounts(self.number, self.back) if quote else ()
        sale_currency = self._sale_currency(quote)
        total = sum(line.net - line.returned_amount for line in self.past.lines)
        by_method: dict[str, int] = {}
        for tender in self.past.tenders:
            by_method[tender.method.key] = by_method.get(tender.method.key, 0) + tender.applied
        paid = ", ".join(
            f"{self.till.method_name(method)} {money(applied, sale_currency)}" for method, applied in by_method.items()
        )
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
            "sale": self.number,
            "title": title,
            "pastRefunds": [
                {
                    "id": rid,
                    "when": datetime.fromisoformat(at).astimezone().strftime("%b %d, %H:%M"),
                    "total": money(total_cents, sale_currency),
                }
                for rid, at, total_cents in self.till.sale_refund_summaries(self.number)
            ],
            "paid": "Paid with " + paid if paid else "Nothing was paid",
            "saleNote": self.past.note,
            "rows": self._rows(amounts, currency=sale_currency),
            "returned": returned[self.review_page * READ_BACK : (self.review_page + 1) * READ_BACK],
            "reviewPage": self.review_page,
            "reviewPages": max((len(returned) - 1) // READ_BACK + 1, 1),
            "page": self.line_page,
            "pages": (len(self.past.lines) - 1) // LINES + 1,
            "gives": self._gives_shown(quote.handover, quote, not sum(amounts), currency=sale_currency)
            if quote
            else [],
            "forfeited": money(quote.handover.forfeited, sale_currency) if quote and quote.handover.forfeited else "",
            "choices": self._choices(quotes, currency=sale_currency),
            "choice": min(self.choice, max(len(quotes) - 1, 0)),
            "cardPaid": any(t.method.key in CARDS for t in self.past.tenders)
            or any(one.way != CASH for one in self.past.invoice_parts),
            "cashInstead": self.cash_instead,
            "cashInsteadText": ("Invoice" if self.past.invoice_parts else "Card")
            + " money as cash: "
            + ("yes" if self.cash_instead else "no"),
            "storeCreditEligible": (
                0
                if self.past.currency_code and self.past.currency_code != self.till.shop_profile.currency_code
                else (
                    store_credit_eligible(quote.choice, invoice_paid=bool(self.past.invoice_paid))
                    if quote is not None
                    else any(
                        not t.method.held and (t.method.key != INVOICE or bool(self.past.invoice_paid))
                        for t in self.past.tenders
                    )
                )
            ),
            "storeCredit": self.store_credit,
            "storeCreditCode": self.store_credit_code,
            "storeCreditNote": (
                f"Reloads existing card (balance {money(existing.balance, sale_currency)})"
                if self.store_credit
                and self.store_credit_code
                and (existing := self.till.gift_card_summary(self.store_credit_code)) is not None
                else ("New store credit card" if self.store_credit and self.store_credit_code else "")
            ),
            "keep": money(total - sum(amounts), sale_currency),
            "reasons": list(REASONS),
            "reason": self.reason,
            "ready": quote is not None and bool(self.reason),
            "problem": problem,
            "typing": typing,
        }
