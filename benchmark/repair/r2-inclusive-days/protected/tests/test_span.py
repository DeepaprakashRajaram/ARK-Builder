from datetime import date

import pytest

from calendarkit.span import days_in_range


def test_same_day_is_one() -> None:
    assert days_in_range(date(2026, 3, 4), date(2026, 3, 4)) == 1


def test_january_is_31() -> None:
    assert days_in_range(date(2026, 1, 1), date(2026, 1, 31)) == 31


def test_leap_february() -> None:
    assert days_in_range(date(2028, 2, 1), date(2028, 2, 29)) == 29


def test_reversed_range_raises() -> None:
    with pytest.raises(ValueError):
        days_in_range(date(2026, 1, 2), date(2026, 1, 1))
