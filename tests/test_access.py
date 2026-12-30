"""Passcodes and the wait after wrong tries."""

from napos.domain.access import MAX_WAIT, WAIT, Person
from napos.services.access import Attempt, check, hash_passcode


def test_a_clock_set_back_does_not_lock_the_till_for_longer_than_the_longest_wait() -> None:
    person = Person("Admin", admin=True, passcode=hash_passcode("1234"), failures=5, locked_until=300_000_000.0)
    assert check([person], "1234", 1000.0).wait == MAX_WAIT + 1
    assert person.locked_until == 1000.0 + MAX_WAIT
    assert check([person], "1234", 1000.0 + MAX_WAIT).person is person


def test_the_wait_doubles_and_stops_growing() -> None:
    person = Person("Admin", admin=True, passcode=hash_passcode("1234"))
    now, waits = 0.0, []
    for _ in range(12):
        attempt = check([person], "0000", now)
        waits.append(attempt.wait)
        now += attempt.wait + 1
    assert waits[:7] == [0, 0, 0, 0, 30, 60, 120] and waits[-1] == MAX_WAIT


def test_clerk_match_in_mixed_candidates_preserves_admin_failures() -> None:
    admin = Person("Admin", admin=True, passcode=hash_passcode("1234"), failures=4)
    clerk = Person("Alex", admin=False, passcode=hash_passcode("2468"), failures=2)

    attempt = check([admin, clerk], "2468", 100.0)

    assert attempt == Attempt(person=clerk)
    assert clerk.failures == 0 and clerk.locked_until == 0.0
    assert admin.failures == 4 and admin.locked_until == 0.0


def test_wrong_passcode_in_mixed_candidates_scopes_lockout_by_role() -> None:
    admin = Person("Admin", admin=True, passcode=hash_passcode("1234"), failures=4)
    clerk = Person("Alex", admin=False, passcode=hash_passcode("2468"), failures=0)

    miss = check([admin, clerk], "9999", 100.0)

    assert miss == Attempt(wait=WAIT)
    assert admin.failures == 5 and admin.locked_until == 100.0 + WAIT
    assert clerk.failures == 1 and clerk.locked_until == 0.0

    # Follow-up skips locked admin (even with admin's passcode) while still allowing clerk to match.
    blocked_admin = check([admin, clerk], "1234", 105.0)
    assert blocked_admin == Attempt(wait=0)
    assert admin.failures == 5 and admin.locked_until == 100.0 + WAIT
    assert clerk.failures == 2 and clerk.locked_until == 0.0

    clerk_ok = check([admin, clerk], "2468", 106.0)
    assert clerk_ok == Attempt(person=clerk)
    assert clerk.failures == 0 and clerk.locked_until == 0.0
    assert admin.failures == 5 and admin.locked_until == 100.0 + WAIT


def test_admin_match_resets_all_admins_and_leaves_clerk_untouched() -> None:
    admin_one = Person("Admin 1", admin=True, passcode=hash_passcode("1234"), failures=3)
    admin_two = Person("Admin 2", admin=True, passcode=hash_passcode("5678"), failures=5, locked_until=150.0)
    clerk = Person("Alex", admin=False, passcode=hash_passcode("2468"), failures=2)

    attempt = check([admin_one, admin_two, clerk], "1234", 100.0)

    assert attempt == Attempt(person=admin_one)
    assert admin_one.failures == 0 and admin_one.locked_until == 0.0
    assert admin_two.failures == 0 and admin_two.locked_until == 0.0
    assert clerk.failures == 2 and clerk.locked_until == 0.0


def test_clock_set_back_clamps_only_locked_candidates_and_empty_returns_zero() -> None:
    admin = Person("Admin", admin=True, passcode=hash_passcode("1234"), failures=5, locked_until=300_000_000.0)
    clerk = Person("Alex", admin=False, passcode=hash_passcode("2468"), failures=0, locked_until=0.0)

    attempt = check([admin, clerk], "2468", 1000.0)

    assert attempt == Attempt(person=clerk)
    assert admin.locked_until == 1000.0 + MAX_WAIT
    assert clerk.locked_until == 0.0
    assert check([], "1234", 1000.0) == Attempt(wait=0)
