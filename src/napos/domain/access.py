"""Who may use the till, and how long a wrong passcode makes them wait."""

from __future__ import annotations

from dataclasses import dataclass

DIGITS = range(4, 9)  # a passcode is 4 to 8 digits
NAME_LENGTH = 40  # letters in a clerk's or admin's name
TRIES = 5  # wrong tries allowed before a wait
WAIT = 30  # seconds, doubling with each further wrong try
MAX_WAIT = 900


@dataclass
class Person:
    name: str
    admin: bool = False
    passcode: str = ""  # a salted hash; empty means none is set
    failures: int = 0
    locked_until: float = 0.0
    active: bool = True


def clean_person_name(name: str) -> str:
    cleaned = " ".join(name.split())
    if not cleaned:
        raise ValueError("Type a name.")
    if len(cleaned) > NAME_LENGTH:
        raise ValueError(f"Use {NAME_LENGTH} letters or fewer.")
    return cleaned


def usable(code: str) -> bool:
    return code.isascii() and code.isdigit() and len(code) in DIGITS


def wait_after(failures: int) -> int:
    """Seconds to wait after this many wrong tries in a row."""
    if failures < TRIES:
        return 0
    return int(min(WAIT * 2 ** min(failures - TRIES, 10), MAX_WAIT))
