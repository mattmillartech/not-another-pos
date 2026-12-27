"""Passcodes and the wait after wrong tries."""

from napos.domain.access import MAX_WAIT, Person
from napos.services.access import check, hash_passcode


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
