"""Settings > Staff: one visit to the staff roster the owner edits. No Qt."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ..domain.access import Person
from .till import Till

ROWS = 8  # staff rows on one page


def detail(person: Person) -> str:
    """Role, status, and passcode state in a few words, for the list."""
    role = "Admin" if person.admin else "Clerk"
    if not person.active:
        return f"{role}  \u00b7  switched off"
    code = "passcode set" if person.passcode else "no passcode"
    return f"{role}  \u00b7  {code}"


class StaffDesk:
    """What is picked and paged on the Staff screen. Every change saves at once and preserves sales history."""

    def __init__(self, till: Till) -> None:
        self.till = till
        self.page = 0
        self.picked = next(iter(till.people), "")

    @property
    def one(self) -> Person | None:
        return self.till.people.get(self.picked)

    def _ordered(self) -> list[Person]:
        return list(self.till.people.values())

    def _pages(self) -> int:
        return max((len(self.till.people) - 1) // ROWS + 1, 1)

    def _show_picked(self) -> None:
        names = [person.name for person in self._ordered()]
        if self.picked in names:
            self.page = names.index(self.picked) // ROWS
        else:
            self.page = min(self.page, self._pages() - 1)

    def turn(self, by: int) -> None:
        self.page = max(0, min(self.page + by, self._pages() - 1))

    def pick(self, name: str) -> None:
        self.picked = name if name in self.till.people else ""

    def add(self, name: str) -> Person:
        person = self.till.add_clerk(name)
        self.picked = person.name
        self._show_picked()
        return person

    def rename(self, new_name: str) -> tuple[str, Person] | None:
        if self.one is None:
            return None
        old_name = self.one.name
        renamed = self.till.rename_person(old_name, new_name)
        self.picked = renamed.name
        self._show_picked()
        return old_name, renamed

    def toggle_active(self, blocked: Callable[[Person], str]) -> Person | None:
        one = self.one
        if one is None:
            return None
        if one.active and (reason := blocked(one)):
            raise ValueError(reason)
        return self.till.set_person_active(one.name, not one.active)

    def view(self, blocked: Callable[[Person], str]) -> dict[str, Any]:
        every = self._ordered()
        pages = self._pages()
        self.page = min(self.page, pages - 1)
        if self.picked and self.picked not in self.till.people:
            self.picked = next(iter(self.till.people), "")
        one = self.one
        toggle_blocked = blocked(one) if one and one.active else ""
        return {
            "rows": [
                {
                    "name": person.name,
                    "detail": detail(person),
                    "active": person.active,
                    "admin": person.admin,
                    "on": person.name == self.picked,
                }
                for person in every[self.page * ROWS : (self.page + 1) * ROWS]
            ],
            "page": self.page,
            "pages": pages,
            "picked": self.picked,
            "one": (
                {
                    "name": one.name,
                    "admin": one.admin,
                    "active": one.active,
                    "set": bool(one.passcode),
                    "toggleBlocked": toggle_blocked,
                }
                if one
                else {}
            ),
        }
