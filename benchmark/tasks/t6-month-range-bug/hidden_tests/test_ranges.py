"""Hidden tests for task t6. Never shown to ARK's models."""

from __future__ import annotations

import datetime as dt

from calendarkit.ranges import days_in_month, month_range

D = dt.date


def test_reported_case_crosses_year_end() -> None:
    assert month_range(D(2025, 11, 15), D(2026, 2, 1)) == [
        (2025, 11),
        (2025, 12),
        (2026, 1),
        (2026, 2),
    ]


def test_december_alone_and_dec_to_jan() -> None:
    assert month_range(D(2025, 12, 1), D(2025, 12, 31)) == [(2025, 12)]
    assert month_range(D(2025, 12, 31), D(2026, 1, 1)) == [(2025, 12), (2026, 1)]


def test_same_month_and_end_on_first() -> None:
    assert month_range(D(2026, 3, 10), D(2026, 3, 20)) == [(2026, 3)]
    assert month_range(D(2026, 3, 31), D(2026, 4, 1)) == [(2026, 3), (2026, 4)]


def test_multi_year_span() -> None:
    months = month_range(D(2020, 1, 1), D(2025, 12, 31))
    assert len(months) == 72
    assert months[0] == (2020, 1)
    assert months[-1] == (2025, 12)
    assert len(set(months)) == 72


def test_start_after_end_is_empty() -> None:
    assert month_range(D(2026, 5, 2), D(2026, 5, 1)) == []
    assert month_range(D(2027, 1, 1), D(2026, 12, 31)) == []


def test_days_in_month_unchanged() -> None:
    assert days_in_month(2024, 2) == 29
    assert days_in_month(2025, 2) == 28
    assert days_in_month(2025, 12) == 31
