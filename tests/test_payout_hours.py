"""Pay by the hour is typed as hours and minutes and paid to the minute."""

from __future__ import annotations

import re

import pytest

from napos.domain.money import line_total
from napos.domain.payouts import clock_minutes, hours_of, minutes_in, pay_for, time_text


def test_time_is_paid_to_the_minute_and_rounded_once() -> None:
    assert pay_for(1500, "hour", hours_of(440)) == 11000  # 7 h 20 min
    assert pay_for(1000, "Hours", hours_of(1)) == 17
    assert pay_for(1500, "crate", 7333) == line_total(1500, 7333)


def test_every_minute_survives_being_kept_as_hours() -> None:
    assert all(minutes_in(hours_of(minutes)) == minutes for minutes in range(600_000))


@pytest.mark.parametrize("rate", [1, 1500, 1725, 1999, 1_000_000])
def test_a_quantity_typed_as_decimal_hours_before_still_comes_to_the_same(rate: int) -> None:
    for quarter in range(1, 49):
        assert pay_for(rate, "hour", quarter * 250) == line_total(rate, quarter * 250)


@pytest.mark.parametrize(
    ("typed", "minutes"),
    [("7", 420), ("7:", 420), ("7.5", 450), ("7.", 420), ("7.25", 435), ("7:5", 425), ("7:20", 440), ("0:45", 45)],
)
def test_what_can_be_typed(typed: str, minutes: int) -> None:
    assert clock_minutes(typed) == minutes


@pytest.mark.parametrize("typed", ["", ":", ":30", "7.555", "7:5.0", "7:60", "7:65", "7:200", "12345"])
def test_what_cannot(typed: str) -> None:
    with pytest.raises(ValueError):
        clock_minutes(typed)


@pytest.mark.parametrize(
    ("typed", "expected"),
    [
        (":", "Type hours before : (for example, 0:30)."),
        (":30", "Type hours before : (for example, 0:30)."),
        ("7:60", "Minutes must be 00 to 59."),
        ("7:65", "Minutes must be 00 to 59."),
        ("", "Type hours, or H:MM (for example, 7:20)."),
        ("7:200", "Type hours, or H:MM (for example, 7:20)."),
        ("7.555", "Type hours, or H:MM (for example, 7:20)."),
        ("7:5.0", "Type hours, or H:MM (for example, 7:20)."),
    ],
)
def test_invalid_time_messages_are_specific(typed: str, expected: str) -> None:
    with pytest.raises(ValueError, match=f"^{re.escape(expected)}$"):
        clock_minutes(typed)


def test_how_time_reads() -> None:
    assert time_text(hours_of(440)) == "7 h 20 min"
