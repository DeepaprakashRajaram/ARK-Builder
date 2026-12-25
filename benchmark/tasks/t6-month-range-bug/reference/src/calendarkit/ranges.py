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
    year, month = start.year, start.month
    while (year, month) <= (end.year, end.month):
        months.append((year, month))
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return months
