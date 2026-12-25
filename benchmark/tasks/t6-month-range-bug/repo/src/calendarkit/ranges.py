"""Ranges of months."""

from __future__ import annotations

import calendar
import datetime as dt


def days_in_month(year: int, month: int) -> int:
    return calendar.monthrange(year, month)[1]


def month_range(start: dt.date, end: dt.date) -> list[tuple[int, int]]:
    """(year, month) pairs from start's month to end's month, inclusive."""
    if start > end:
        return []
    months: list[tuple[int, int]] = []
    current = dt.date(start.year, start.month, 1)
    while current <= end:
        months.append((current.year, current.month))
        current = current.replace(month=current.month + 1)
    return months
