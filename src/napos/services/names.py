"""The names products are filed under: categories, groups and suppliers.

One name is one name however its capitals were typed, and the first spelling is the one kept.
"""

from __future__ import annotations

from collections.abc import Iterable


def unique(names: Iterable[str]) -> list[str]:
    """Each name once, in the order first met. Blanks are left out."""
    found: dict[str, str] = {}
    for name in names:
        if name:
            found.setdefault(name.casefold(), name)
    return list(found.values())


def alphabetical(names: Iterable[str]) -> list[str]:
    return sorted(unique(names), key=str.casefold)


def as_known(name: str, known: Iterable[str]) -> str:
    """The spelling already in use for this name, or the name as given."""
    folded = name.casefold()
    return next((other for other in known if other.casefold() == folded), name)
