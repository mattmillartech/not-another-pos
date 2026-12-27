"""Settings > Staff: one visit to the cashier list the owner edits. No Qt."""

from __future__ import annotations

from typing import Any

from ..domain.access import Person
from .till import Till

ROWS = 5  # cashiers on one page


def detail(person: Person) -> str:
    """Status and passcode summary for a cashier row."""
    status = "Active" if person.active else "Deactivated"
    code = "Passcode set" if person.passcode else "No passcode"
    return f"{status}  \u00b7  {code}"


class StaffDesk:
    """What is picked and paged on the Staff screen. Every change is saved at once."""

    def __init__(self, till: Till) -> None:
        self.till = till
        self.page = 0
        every = self.till.staff()
        self.picked = every[0].name if every else ""

    @property
    def one(self) -> Person | None:
        person = self.till.people.get(self.picked)
        if person is None or person.admin:
            return None
        return person

    def turn(self, by: int) -> None:
        self.page = max(0, min(self.page + by, self._pages() - 1))

    def pick(self, name: str) -> None:
        person = self.till.people.get(name)
        self.picked = name if person is not None and not person.admin else ""

    def add(self, name: str) -> None:
        person = self.till.add_clerk(name)
        self.picked = person.name
        every = self.till.staff()
        index = next((i for i, item in enumerate(every) if item.name == person.name), len(every) - 1)
        self.page = index // ROWS

    def rename(self, new_name: str, *, signed_in: str = "", pending_owner: str = "") -> None:
        if self.one is not None:
            updated = self.till.rename_clerk(self.one.name, new_name, signed_in=signed_in, pending_owner=pending_owner)
            self.picked = updated.name

    def toggle_active(self, *, signed_in: str = "", pending_owner: str = "") -> None:
        one = self.one
        if one is not None:
            self.till.set_clerk_active(one.name, not one.active, signed_in=signed_in, pending_owner=pending_owner)

    def _pages(self) -> int:
        return max((len(self.till.staff()) - 1) // ROWS + 1, 1)

    def view(self) -> dict[str, Any]:
        every = self.till.staff()
        pages = self._pages()
        page = min(self.page, pages - 1)
        one = self.one
        return {
            "rows": [
                {
                    "name": person.name,
                    "detail": detail(person),
                    "active": person.active,
                    "set": bool(person.passcode),
                    "on": person.name == self.picked,
                }
                for person in every[page * ROWS : (page + 1) * ROWS]
            ],
            "page": page,
            "pages": pages,
            "one": {
                "name": one.name,
                "active": one.active,
                "set": bool(one.passcode),
            }
            if one
            else {},
        }
