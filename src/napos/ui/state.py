"""Shared UI state types used by the controller and its screen mixins."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass


class Good(str):
    """A message that says something went as asked, so it is not shown as an error."""


@dataclass
class Naming:
    """A name being typed on the screen keyboard."""

    purpose: str  # "new", "rename", or "drawer_reason"
    text: str = ""
    shift: bool = False
    message: str = ""
    title: str = ""
    hint: str = ""  # an example, or what else helps, under what is typed
    done: Callable[[str], str] | None = None  # takes the text on OK, and says what is wrong with it, if anything
