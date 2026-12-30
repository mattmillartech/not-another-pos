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


def _role_groups(people: Sequence[Person]) -> list[list[Person]]:
    """Group admins together and keep each non-admin in their own lockout group."""
    groups: list[list[Person]] = []
    admins = [person for person in people if person.admin]
    if admins:
        groups.append(admins)
    for person in people:
        if not person.admin:
            groups.append([person])
    return groups


def lockout_remaining(people: Sequence[Person], now: float) -> float:
    """Seconds until any eligible role group is unlocked, or 0.0 if one already is.

    Mirrors ``check``: admins share their maximum deadline, each non-admin keeps
    their own, an unlocked group yields 0.0, and when every group is locked the
    earliest remaining wait (clamped to ``MAX_WAIT``) is returned.
    """
    if not people:
        return 0.0
    locked_remaining: list[float] = []
    for group in _role_groups(people):
        until = max(person.locked_until for person in group)
        if now < until:
            locked_remaining.append(min(until - now, float(MAX_WAIT)))
        else:
            return 0.0
    return min(locked_remaining) if locked_remaining else 0.0


def check(people: Sequence[Person], code: str, now: float) -> Attempt:
    """Try a passcode against unlocked role groups, scoping failure counts by role.

    Admins share one count of wrong tries and one lockout deadline; each non-admin keeps their own.
    Changes their `failures` and `locked_until`; the caller saves them.
    """
    if not people:
        return Attempt(wait=0)
    groups = _role_groups(people)
    admins = [person for person in people if person.admin]
    unlocked_groups: list[list[Person]] = []
    locked_deadlines: list[float] = []
    for group in groups:
        until = max(person.locked_until for person in group)
        if now < until:
            if until - now > MAX_WAIT:  # the clock has been set back: never wait longer than the longest wait
                until = now + MAX_WAIT
                for person in group:
                    person.locked_until = until
            locked_deadlines.append(until)
        else:
            unlocked_groups.append(group)
    if not unlocked_groups:
        until = min(locked_deadlines)
        return Attempt(wait=int(until - now) + 1)
    unlocked_ids = {id(person) for group in unlocked_groups for person in group}
    for person in people:
        if id(person) not in unlocked_ids:
            continue
        if _matches(person.passcode, code):
            if not length(person.passcode):
                person.passcode = f"{person.passcode}#{len(code)}"
            for other in admins if person.admin else (person,):
                other.failures, other.locked_until = 0, 0.0
            return Attempt(person=person)
    wait = 0
    for group in unlocked_groups:
        failures = max(person.failures for person in group) + 1
        group_wait = wait_after(failures)
        locked_until = now + group_wait if group_wait else 0.0
        for person in group:
            person.failures, person.locked_until = failures, locked_until
        wait = max(wait, group_wait)
    return Attempt(wait=wait)
