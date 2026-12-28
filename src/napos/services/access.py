"""Check passcodes. Only salted Argon2id hashes are kept."""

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
    return _HASHER.hash(code)


def in_use(stored: Sequence[str], code: str) -> bool:
    """Whether this passcode is already one of these saved ones."""
    return any(_matches(other, code) for other in stored)


def _matches(stored: str, code: str) -> bool:
    if not stored:
        return False
    try:
        return _HASHER.verify(stored, code)
    except (Argon2Error, InvalidHashError):
        return False


def check(people: Sequence[Person], code: str, now: float) -> Attempt:
    """Try a passcode against these people, who share one count of wrong tries.

    Changes their `failures` and `locked_until`; the caller saves them.
    """
    until = max((person.locked_until for person in people), default=0.0)
    if now < until:
        if until - now > MAX_WAIT:  # the clock has been set back: never wait longer than the longest wait
            until = now + MAX_WAIT
            for person in people:
                person.locked_until = until
        return Attempt(wait=int(until - now) + 1)
    for person in people:
        if _matches(person.passcode, code):
            for other in people:
                other.failures, other.locked_until = 0, 0.0
            return Attempt(person=person)
    failures = max((person.failures for person in people), default=0) + 1
    wait = wait_after(failures)
    for person in people:
        person.failures, person.locked_until = failures, now + wait if wait else 0.0
    return Attempt(wait=wait)
