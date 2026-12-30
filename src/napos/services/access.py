"""Check passcodes. Only salted Argon2id hashes are kept, each with its passcode's length.

The length lets the keypad answer on the last digit without waiting for OK.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from argon2 import PasswordHasher
from argon2.exceptions import Argon2Error, InvalidHashError

from ..domain.access import MAX_WAIT, Person, wait_after

_HASHER = PasswordHasher()  # Argon2id


@dataclass(frozen=True)
class Attempt:
    person: Person | None = None  # who the passcode belongs to, if it was right
    wait: int = 0  # seconds before another try is allowed


def hash_passcode(code: str) -> str:
    return f"{_HASHER.hash(code)}#{len(code)}"


def length(stored: str) -> int:
    """How many digits the saved passcode has, or 0 if it was saved before that was recorded."""
    return int(stored.partition("#")[2] or 0)


def in_use(stored: Sequence[str], code: str) -> bool:
    """Whether this passcode is already one of these saved ones."""
    return any(_matches(other, code) for other in stored)


def _matches(stored: str, code: str) -> bool:
    if not stored:
        return False
    try:
        return _HASHER.verify(stored.partition("#")[0], code)
    except (Argon2Error, InvalidHashError):
        return False


def check(people: Sequence[Person], code: str, now: float) -> Attempt:
    """Try a passcode against unlocked candidates, scoping failure counts by role.

    Admins share one count of wrong tries; each non-admin keeps their own.
    Changes their `failures` and `locked_until`; the caller saves them.
    """
    if not people:
        return Attempt(wait=0)
    for person in people:
        if person.locked_until - now > MAX_WAIT:  # the clock has been set back: never wait longer than the longest wait
            person.locked_until = now + MAX_WAIT
    unlocked = [person for person in people if now >= person.locked_until]
    if not unlocked:
        until = min(person.locked_until for person in people)
        return Attempt(wait=int(until - now) + 1)
    for person in unlocked:
        if _matches(person.passcode, code):
            if not length(person.passcode):
                person.passcode = f"{person.passcode}#{len(code)}"
            for other in people:
                if other is person or (person.admin and other.admin):
                    other.failures, other.locked_until = 0, 0.0
            return Attempt(person=person)
    wait = 0
    admins = [person for person in unlocked if person.admin]
    if admins:
        failures = max(person.failures for person in admins) + 1
        admin_wait = wait_after(failures)
        locked_until = now + admin_wait if admin_wait else 0.0
        for person in admins:
            person.failures, person.locked_until = failures, locked_until
        wait = max(wait, admin_wait)
    for person in unlocked:
        if not person.admin:
            person.failures += 1
            person_wait = wait_after(person.failures)
            person.locked_until = now + person_wait if person_wait else 0.0
            wait = max(wait, person_wait)
    return Attempt(wait=wait)
