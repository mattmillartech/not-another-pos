"""Ways of paying that the owner sets up beside cash, cards and invoices. Plain rules, no storage.

Government or market programmes with vouchers are one use, gift certificates another.
"""

from __future__ import annotations

from dataclasses import dataclass

from .invoices import WAYS
from .refunds import CARDS, CASH, INVOICE, Method
from .stored_value import GIFT_CARD, STORE_CREDIT

EXCEPTIONS = ("Credit",)  # cards that are asked about each time, because the shop does not usually take them
NAME_LENGTH = 24  # so that it fits its button
MAX_FACE = 100_000  # cents: the most one voucher may be worth
FREE_CHANGE = 10_000  # cents: the most change a clerk may give for one of these without the admin, as for a large note
MAX_CHANGE = 1_000_000  # and the most with the admin, the same as the most one payout may take from the drawer
MAX_ACTIVE = 8  # methods in use at once, which is what the pay screen has room for
RESERVED = (CASH, *CARDS, INVOICE, GIFT_CARD, STORE_CREDIT, *WAYS, "Total")  # names the till uses itself


@dataclass(frozen=True)
class OtherMethod:
    """One such way of paying. Payments keep a copy of its rules, so changing them touches no past sale."""

    key: str  # never changes and is never used again, so records keep their method when it is renamed
    name: str
    face: int = 0  # what one voucher is worth, in cents; 0 means any amount
    restricted: bool = False  # pays only for the products marked for it
    same_form: bool = False  # refunded only in this method
    change: bool = False  # more than is due may be taken, and the rest given back in cash
    active: bool = True

    @property
    def rules(self) -> Method:
        return Method(self.key, self.face, self.restricted, self.same_form, self.change)

    @property
    def form_fixed(self) -> str:
        """Why it must be refunded only in the same method, or nothing when that can be chosen."""
        return "What pays only for marked products is always refunded the same way." if self.restricted else ""

    @property
    def change_barred(self) -> str:
        """Why it cannot give change, or nothing when that can be chosen."""
        if self.restricted:
            return "Change would be cash for something other than marked products."
        if self.face and self.same_form:
            return "A whole voucher cannot go back when part of it was given as change."
        return ""

    def check(self) -> None:
        """Refuse rules that no refund could follow."""
        if not self.name or len(self.name) > NAME_LENGTH:
            raise ValueError(f"Use a name of 1 to {NAME_LENGTH} letters.")
        if self.name.casefold() in {name.casefold() for name in RESERVED}:
            raise ValueError(f"{self.name} is a name the till uses itself.")
        if type(self.face) is not int or not 0 <= self.face <= MAX_FACE:
            raise ValueError("that is not what one voucher can be worth")
        if self.form_fixed and not self.same_form:
            raise ValueError(self.form_fixed)
        if self.change and self.change_barred:
            raise ValueError(self.change_barred)
