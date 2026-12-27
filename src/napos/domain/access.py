"""Who may use the till, and how long a wrong passcode makes them wait."""

from __future__ import annotations

from dataclasses import dataclass

DIGITS = range(4, 9)  # a passcode is 4 to 8 digits
TRIES = 5  # wrong tries allowed before a wait
WAIT = 30  # seconds, doubling with each further wrong try
MAX_WAIT = 900
NAME_LENGTH = 40


@dataclass
class Person:
    name: str
    admin: bool = False
    passcode: str = ""  # a salted hash; empty means none is set
    failures: int = 0
    locked_until: float = 0.0
    active: bool = True


def tidy_name(text: str) -> str:
    return " ".join(text.split())


def usable(code: str) -> bool:
    return code.isascii() and code.isdigit() and len(code) in DIGITS


def wait_after(failures: int) -> int:
    """Seconds to wait after this many wrong tries in a row."""
    if failures < TRIES:
        return 0
    return int(min(WAIT * 2 ** min(failures - TRIES, 10), MAX_WAIT))
