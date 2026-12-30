"""Passcodes and the wait after wrong tries."""

from napos.domain.access import MAX_WAIT, WAIT, Person
from napos.services.access import Attempt, check, hash_passcode, lockout_remaining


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
    admin_two = Person("Admin 2", admin=True, passcode=hash_passcode("5678"), failures=4)
    clerk = Person("Alex", admin=False, passcode=hash_passcode("2468"), failures=2)

    attempt = check([admin_one, admin_two, clerk], "1234", 100.0)

    assert attempt == Attempt(person=admin_one)
    assert admin_one.failures == 0 and admin_one.locked_until == 0.0
    assert admin_two.failures == 0 and admin_two.locked_until == 0.0
    assert clerk.failures == 2 and clerk.locked_until == 0.0


def test_divergent_admin_lockout_blocks_entire_admin_group() -> None:
    admin_one = Person("Admin 1", admin=True, passcode=hash_passcode("1234"), failures=0, locked_until=0.0)
    admin_two = Person("Admin 2", admin=True, passcode=hash_passcode("5678"), failures=5, locked_until=150.0)
    clerk = Person("Alex", admin=False, passcode=hash_passcode("2468"), failures=1, locked_until=0.0)

    # Admin-only check preserves shared admin lockout even when one admin has locked_until == 0.0.
    blocked = check([admin_one, admin_two], "1234", 100.0)
    assert blocked == Attempt(wait=51)
    assert admin_one.failures == 0 and admin_one.locked_until == 0.0
    assert admin_two.failures == 5 and admin_two.locked_until == 150.0

    # Mixed-candidate check also refuses admin_one while admin_two is locked; only unlocked clerk is tested.
    mixed_admin_try = check([admin_one, admin_two, clerk], "1234", 100.0)
    assert mixed_admin_try == Attempt(wait=0)
    assert admin_one.failures == 0 and admin_one.locked_until == 0.0
    assert admin_two.failures == 5 and admin_two.locked_until == 150.0
    assert clerk.failures == 2 and clerk.locked_until == 0.0

    # The unlocked clerk can still match without clearing the locked admin group.
    clerk_ok = check([admin_one, admin_two, clerk], "2468", 100.0)
    assert clerk_ok == Attempt(person=clerk)
    assert clerk.failures == 0 and clerk.locked_until == 0.0
    assert admin_one.failures == 0 and admin_one.locked_until == 0.0
    assert admin_two.failures == 5 and admin_two.locked_until == 150.0


def test_divergent_admin_failures_share_max_count_and_clerks_stay_independent() -> None:
    admin_one = Person("Admin 1", admin=True, passcode=hash_passcode("1234"), failures=0)
    admin_two = Person("Admin 2", admin=True, passcode=hash_passcode("5678"), failures=4)
    clerk_one = Person("Alex", admin=False, passcode=hash_passcode("2468"), failures=1)
    clerk_two = Person("Sam", admin=False, passcode=hash_passcode("1357"), failures=5, locked_until=150.0)

    miss = check([admin_one, admin_two, clerk_one, clerk_two], "9999", 100.0)

    assert miss == Attempt(wait=WAIT)
    assert admin_one.failures == 5 and admin_one.locked_until == 100.0 + WAIT
    assert admin_two.failures == 5 and admin_two.locked_until == 100.0 + WAIT
    assert clerk_one.failures == 2 and clerk_one.locked_until == 0.0
    assert clerk_two.failures == 5 and clerk_two.locked_until == 150.0

    # Unlocked clerk_one succeeds independently without affecting locked clerk_two or locked admins.
    clerk_ok = check([clerk_one, clerk_two], "2468", 105.0)
    assert clerk_ok == Attempt(person=clerk_one)
    assert clerk_one.failures == 0 and clerk_one.locked_until == 0.0
    assert clerk_two.failures == 5 and clerk_two.locked_until == 150.0

    # When every group is locked, return the earliest group unlock wait.
    all_locked = check([admin_one, admin_two, clerk_two], "1234", 105.0)
    assert all_locked == Attempt(wait=int((100.0 + WAIT) - 105.0) + 1)


def test_clock_set_back_clamps_locked_admin_group_without_locking_clerk_and_empty_returns_zero() -> None:
    admin_one = Person("Admin 1", admin=True, passcode=hash_passcode("1234"), failures=0, locked_until=0.0)
    admin_two = Person("Admin 2", admin=True, passcode=hash_passcode("5678"), failures=5, locked_until=300_000_000.0)
    clerk = Person("Alex", admin=False, passcode=hash_passcode("2468"), failures=0, locked_until=0.0)

    attempt = check([admin_one, admin_two, clerk], "2468", 1000.0)

    assert attempt == Attempt(person=clerk)
    assert admin_one.locked_until == 1000.0 + MAX_WAIT
    assert admin_two.locked_until == 1000.0 + MAX_WAIT
    assert clerk.locked_until == 0.0
    assert check([], "1234", 1000.0) == Attempt(wait=0)


def test_lockout_remaining_matches_role_group_semantics() -> None:
    admin_one = Person("Admin 1", admin=True, passcode=hash_passcode("1234"), locked_until=0.0)
    admin_two = Person("Admin 2", admin=True, passcode=hash_passcode("5678"), locked_until=150.0)
    clerk_one = Person("Alex", admin=False, passcode=hash_passcode("2468"), locked_until=0.0)
    clerk_two = Person("Sam", admin=False, passcode=hash_passcode("1357"), locked_until=120.0)

    assert lockout_remaining([], 100.0) == 0.0
    # Shared admin group: one locked admin locks the whole admin group.
    assert lockout_remaining([admin_one, admin_two], 100.0) == 50.0
    # Mixed roles: any unlocked role group yields 0.0.
    assert lockout_remaining([admin_one, admin_two, clerk_one], 100.0) == 0.0
    assert lockout_remaining([admin_one, clerk_two], 100.0) == 0.0
    # Two clerks: one unlocked yields 0.0.
    assert lockout_remaining([clerk_one, clerk_two], 100.0) == 0.0
    # All groups locked: earliest expiry is returned.
    assert lockout_remaining([admin_one, admin_two, clerk_two], 100.0) == 20.0
    # Clock set back clamps to MAX_WAIT.
    far = Person("Admin 3", admin=True, passcode=hash_passcode("9999"), locked_until=300_000_000.0)
    assert lockout_remaining([far], 100.0) == float(MAX_WAIT)
