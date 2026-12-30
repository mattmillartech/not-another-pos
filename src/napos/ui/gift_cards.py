"""Sell-screen gift card issue/reload panel and Admin Gift Cards ledger screen, mixed into the controller."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import uuid4

from PySide6.QtCore import Slot

from ..domain.money import active_currency, money
from ..domain.stored_value import (
    KIND_STORE_CREDIT,
    MAX_LOAD,
    check_adjustment,
    check_load_amount,
    entry_kind_label,
    validate_code,
)
from .state import ControllerHost, Good, SellPanel

GC_LIST_ROWS = 7
GC_HISTORY_ROWS = 6
UNKNOWN_TRIES, UNKNOWN_WAIT = 5, 60.0  # guesses at card codes before a wait, and the wait in seconds


class GiftCards(ControllerHost):
    """Gift card selling/reloading on SellScreen and ledger lookup/adjustment on GiftCardScreen."""

    def _init_gift_cards(self) -> None:
        self._gc_unknown, self._gc_wait_until = 0, 0.0
        self._gc_sell_action = "issue"
        self._gc_sell_code = ""
        self._gc_query = ""
        self._gc_page = 0
        self._gc_selected = ""
        self._gc_entry_page = 0
        self._gc_adjust_open = False
        self._gc_adjust_sign = -1
        self._gc_adjust_reason = ""
        self._gc_adjust_request = ""

    def _gc_guess(self, code: str) -> str:
        """Why this code may not be looked up now. Codes that match no card are counted."""
        now = self.monotonic()
        if now < self._gc_wait_until:
            return "Too many unknown card codes. Wait a minute."
        if self.till.gift_card_summary(code) is None:
            self._gc_unknown += 1
            if self._gc_unknown >= UNKNOWN_TRIES:
                self._gc_unknown, self._gc_wait_until = 0, now + UNKNOWN_WAIT
        return ""

    # ----- Sell screen: issue / reload gift card -----

    def _reset_gc_sell(self) -> None:
        self._gc_sell_action = "issue"
        self._gc_sell_code = ""

    def _gc_sell_view(self) -> dict[str, Any]:
        if self._sell_panel != SellPanel.GIFT_CARD_SELL:
            return {"open": False}
        typed = self._typed_cents() or 0
        code = self._gc_sell_code
        existing = self.till.gift_card_summary(code) if code else None
        problem = ""
        if not code:
            problem = (
                "Scan or enter an existing card code."
                if self._gc_sell_action == "reload"
                else "Enter or generate a card code."
            )
        elif self._gc_sell_action == "issue" and existing is not None:
            problem = f"Card {code} already exists. Switch to Reload."
        elif self._gc_sell_action == "reload" and existing is None:
            problem = f"Card {code} was not found."
        elif typed > MAX_LOAD:
            problem = f"Maximum card load is {money(MAX_LOAD)}."
        ready = bool(code) and typed > 0 and not problem
        verb = "Reload" if self._gc_sell_action == "reload" else "Add gift card"
        shown_existing = existing if self._gc_sell_action == "reload" else None
        return {
            "open": True,
            "action": self._gc_sell_action,
            "code": code,
            "amount": money(typed),
            "existing": existing is not None,
            "existingBalance": money(shown_existing.balance) if shown_existing is not None else "",
            "newBalance": money((shown_existing.balance if shown_existing is not None else 0) + typed)
            if typed > 0
            else "",
            "ready": ready,
            "buttonText": f"{verb} {money(typed)}" if typed > 0 else verb,
            "problem": problem,
        }

    @Slot()
    def openGiftCardSell(self) -> None:
        if self.sale.frozen:
            return
        self._set_sell_panel(SellPanel.GIFT_CARD_SELL)
        self._gc_sell_action = "issue"
        self._gc_sell_code = self.till.generate_gift_card_code("GC")
        self._entry = ""
        self._emit()

    @Slot()
    def cancelGiftCardSell(self) -> None:
        if self._sell_panel != SellPanel.GIFT_CARD_SELL:
            return
        self._set_sell_panel(SellPanel.GRID)
        self._emit()

    @Slot(str)
    def giftCardSellMode(self, action: str) -> None:
        if self._sell_panel != SellPanel.GIFT_CARD_SELL or action not in ("issue", "reload"):
            return
        self._gc_sell_action = action
        if action == "issue" and (not self._gc_sell_code or self.till.gift_card_summary(self._gc_sell_code)):
            self._gc_sell_code = self.till.generate_gift_card_code("GC")
        elif action == "reload" and self._gc_sell_code and not self.till.gift_card_summary(self._gc_sell_code):
            self._gc_sell_code = ""
        self._emit()

    @Slot()
    def giftCardSellNewCode(self) -> None:
        if self._sell_panel != SellPanel.GIFT_CARD_SELL or self._gc_sell_action != "issue":
            return
        self._gc_sell_code = self.till.generate_gift_card_code("GC")
        self._emit()

    def _set_gc_sell_code(self, text: str) -> str:
        """Validate and apply a manually entered or scanned gift card code."""
        try:
            normalized = validate_code(text)
        except ValueError as error:
            return str(error)
        if problem := self._gc_guess(normalized):
            return problem
        self._gc_sell_code = normalized
        return ""

    @Slot()
    def giftCardSellEnterCode(self) -> None:
        if self._sell_panel != SellPanel.GIFT_CARD_SELL:
            return

        self._open_naming(
            "gc_sell_code",
            self._gc_sell_code,
            title="Gift card code",
            hint="Type or scan the card code (e.g. GC-4829-1037).",
            done=self._set_gc_sell_code,
        )

    @Slot(int)
    def giftCardSellQuick(self, cents: int) -> None:
        if self._sell_panel != SellPanel.GIFT_CARD_SELL or cents <= 0 or cents > MAX_LOAD:
            return
        if active_currency().decimals == 0:
            self._entry = str(cents)
        else:
            whole, part = divmod(cents, 100)
            self._entry = f"{whole}.{part:02d}" if part else str(whole)
        self._emit()

    @Slot()
    def acceptGiftCardSell(self) -> None:
        if self._sell_panel != SellPanel.GIFT_CARD_SELL or self.sale.frozen:
            return
        typed = self._typed_cents() or 0
        try:
            code = validate_code(self._gc_sell_code)
            check_load_amount(typed)
        except ValueError as error:
            self._emit(str(error))
            return
        existing = self.till.gift_card_summary(code)
        if self._gc_sell_action == "issue" and existing is not None:
            self._emit(f"Card {code} already exists. Switch to Reload.")
            return
        if self._gc_sell_action == "reload" and existing is None:
            self._emit(f"Card {code} was not found.")
            return
        if any(line.gift_card_code == code for line in self.sale.lines):
            self._emit(f"Card {code} is already in this basket.")
            return
        if self.till.store.gift_code_held(code, self._active, self._checkout):
            self._emit(f"Card {code} is in a held basket. Finish or discard that one first.")
            return
        self.sale.add_gift_card(typed, code, reload=(self._gc_sell_action == "reload"))
        self._set_sell_panel(SellPanel.GRID)
        self._emit()

    # ----- Admin screen: Gift cards & store credit ledger -----

    def _gift_cards_view(self) -> dict[str, Any]:
        if self._screen != "gift_cards" or not self._elevated:
            return {}
        with self.till.read_snapshot():
            return self._gift_cards_snapshot()

    def _gift_cards_snapshot(self) -> dict[str, Any]:
        total_cards = self.till.gift_card_count(self._gc_query)
        pages = max((total_cards - 1) // GC_LIST_ROWS + 1, 1)
        page = min(self._gc_page, pages - 1)
        self._gc_page = page
        rows = self.till.gift_cards(self._gc_query, GC_LIST_ROWS, page * GC_LIST_ROWS)
        if not self._gc_selected and rows:
            self._gc_selected = rows[0][0].code
        selected_card = self.till.gift_card(self._gc_selected) if self._gc_selected else None
        selected_balance = 0
        if selected_card is not None:
            listed_balance = next((bal for listed_card, bal in rows if listed_card.code == selected_card.code), None)
            selected_balance = (
                listed_balance if listed_balance is not None else self.till.gift_card_balance(selected_card.code)
            )
            shown_entries, total_entries = self.till.gift_card_entries_page(
                selected_card.code, GC_HISTORY_ROWS, self._gc_entry_page * GC_HISTORY_ROWS
            )
            entry_pages = max((total_entries - 1) // GC_HISTORY_ROWS + 1, 1)
            entry_page = min(self._gc_entry_page, entry_pages - 1)
            if entry_page != self._gc_entry_page:
                self._gc_entry_page = entry_page
                shown_entries, _ = self.till.gift_card_entries_page(
                    selected_card.code, GC_HISTORY_ROWS, entry_page * GC_HISTORY_ROWS
                )
        else:
            shown_entries = []
            entry_pages = 1
            entry_page = 0
            self._gc_entry_page = 0

        adjust_typed = self._typed_cents() if self._gc_adjust_open else None
        adjust_delta = (adjust_typed or 0) * self._gc_adjust_sign
        adjust_problem = ""
        if self._gc_adjust_open and selected_card is not None and adjust_typed:
            if abs(adjust_delta) > MAX_LOAD:
                adjust_problem = f"Adjustment amount cannot exceed {money(MAX_LOAD)}."
            elif selected_balance + adjust_delta < 0:
                adjust_problem = f"Balance cannot go below {money(0)}."
        adjust_ready = (
            self._gc_adjust_open
            and selected_card is not None
            and bool(adjust_typed)
            and bool(self._gc_adjust_reason.strip())
            and not adjust_problem
        )
        return {
            "query": self._gc_query,
            "totalLiability": money(self.till.gift_card_liability()),
            "cardCount": total_cards,
            "page": page,
            "pages": pages,
            "cards": [
                {
                    "code": card.code,
                    "kind": "Store credit" if card.kind == KIND_STORE_CREDIT else "Gift card",
                    "balance": money(bal),
                    "created": datetime.fromisoformat(card.created_at).astimezone().strftime("%b %d, %Y"),
                    "on": card.code == (selected_card.code if selected_card else ""),
                }
                for card, bal in rows
            ],
            "selected": {
                "code": selected_card.code,
                "kind": "Store credit" if selected_card.kind == KIND_STORE_CREDIT else "Gift card",
                "balance": money(selected_balance),
                "initial": money(selected_card.initial_amount),
                "created": datetime.fromisoformat(selected_card.created_at).astimezone().strftime("%b %d, %Y · %H:%M"),
                "clerk": selected_card.clerk,
                "entries": [
                    {
                        "when": datetime.fromisoformat(entry.at).astimezone().strftime("%b %d, %H:%M"),
                        "kind": entry_kind_label(entry.kind),
                        "amount": (f"+{money(entry.amount)}" if entry.amount > 0 else f"-{money(-entry.amount)}"),
                        "positive": entry.amount > 0,
                        "detail": (
                            f"Sale #{entry.sale_id}"
                            if entry.sale_id is not None
                            else (
                                f"Refund #{entry.refund_id}"
                                if entry.refund_id is not None
                                else (entry.note or entry.clerk)
                            )
                        ),
                        "by": f"{entry.clerk} (by {entry.authorised_by})" if entry.authorised_by else entry.clerk,
                    }
                    for entry in shown_entries
                ],
                "entryPage": entry_page,
                "entryPages": entry_pages,
            }
            if selected_card is not None
            else {},
            "adjust": {
                "open": self._gc_adjust_open,
                "sign": self._gc_adjust_sign,
                "amount": money(adjust_typed or 0),
                "reason": self._gc_adjust_reason,
                "after": money(max(selected_balance + adjust_delta, 0)) if selected_card else money(0),
                "problem": adjust_problem,
                "ready": adjust_ready,
            },
        }

    @Slot()
    def giftCardSearch(self) -> None:
        if self._screen != "gift_cards" or not self._elevated:
            return

        def take(text: str) -> str:
            self._gc_query = text.strip()
            self._gc_page = 0
            found = self.till.gift_cards(self._gc_query, 1, 0)
            self._gc_selected = found[0][0].code if found else ""
            self._gc_entry_page = 0
            return ""

        self._open_naming(
            "gc_search",
            self._gc_query,
            title="Find gift card or store credit",
            hint="Type a card code (or part of one) or clerk name.",
            done=take,
        )

    @Slot()
    def giftCardClearSearch(self) -> None:
        if self._screen != "gift_cards" or not self._elevated:
            return
        self._gc_query = ""
        self._gc_page = 0
        self._emit()

    @Slot(int)
    def giftCardTurn(self, by: int) -> None:
        if self._screen != "gift_cards" or not self._elevated:
            return
        pages = max((self.till.gift_card_count(self._gc_query) - 1) // GC_LIST_ROWS + 1, 1)
        self._gc_page = max(0, min(self._gc_page + by, pages - 1))
        self._emit()

    @Slot(str)
    def giftCardSelect(self, code: str) -> None:
        if self._screen != "gift_cards" or not self._elevated:
            return
        self._gc_selected = code
        self._gc_entry_page = 0
        self._gc_adjust_open = False
        self._entry = ""
        self._emit()

    @Slot(int)
    def giftCardHistoryTurn(self, by: int) -> None:
        if self._screen != "gift_cards" or not self._elevated or not self._gc_selected:
            return
        card = self.till.gift_card(self._gc_selected)
        if card is None:
            return
        _, total_entries = self.till.gift_card_entries_page(card.code, 0, 0)
        pages = max((total_entries - 1) // GC_HISTORY_ROWS + 1, 1)
        self._gc_entry_page = max(0, min(self._gc_entry_page + by, pages - 1))
        self._emit()

    @Slot()
    def giftCardStartAdjust(self) -> None:
        if self._screen != "gift_cards" or not self._elevated or not self._gc_selected:
            return
        self._gc_adjust_open = True
        self._gc_adjust_sign = -1
        self._gc_adjust_reason = ""
        self._gc_adjust_request = uuid4().hex
        self._entry = ""
        self._emit()

    @Slot()
    def giftCardCancelAdjust(self) -> None:
        self._gc_adjust_open = False
        self._gc_adjust_reason = ""
        self._entry = ""
        self._emit()

    @Slot(int)
    def giftCardAdjustSign(self, sign: int) -> None:
        if self._gc_adjust_open and sign in (-1, 1):
            self._gc_adjust_sign = sign
            self._emit()

    @Slot()
    def giftCardAdjustReason(self) -> None:
        if not self._gc_adjust_open:
            return

        def take(text: str) -> str:
            cleaned = " ".join(text.split())
            if not cleaned:
                return "Type a reason for the adjustment."
            self._gc_adjust_reason = cleaned
            return ""

        self._open_naming(
            "gc_adjust_reason",
            self._gc_adjust_reason,
            title="Adjustment reason",
            hint="Why is the card balance being adjusted? (e.g. Lost card voided)",
            done=take,
        )

    @Slot()
    def giftCardAdjustSave(self) -> None:
        if self._screen != "gift_cards" or not self._elevated or not self._gc_adjust_open or not self._gc_selected:
            return
        summary = self.till.gift_card_summary(self._gc_selected)
        typed = self._typed_cents() or 0
        if summary is None or typed <= 0:
            self._emit("Enter an adjustment amount.")
            return
        delta = typed * self._gc_adjust_sign
        try:
            reason = check_adjustment(summary.balance, delta, self._gc_adjust_reason, "Admin")
        except ValueError as error:
            self._emit(str(error))
            return
        request = self._gc_adjust_request or uuid4().hex
        code = summary.card.code
        clerk = self._clerk or "Admin"
        sign_text = f"+{money(typed)}" if delta > 0 else f"-{money(typed)}"

        def record(verified: tuple[Any, str]) -> tuple[Any, str]:
            _, attempt, problem = self.till.adjust_gift_card(
                request, code, delta, clerk, reason, "", self.now(), verified=verified
            )
            if attempt.person is not None and not problem:
                self._gc_adjust_open = False
                self._gc_adjust_reason = ""
                self._entry = ""
                self._gc_entry_page = 0
                return attempt, Good(f"Adjusted {code} by {sign_text}.")
            return attempt, problem

        self._ask_admin(
            "gift_cards",
            f"Adjust {code} by {sign_text}: {reason}",
            record=record,
        )
