"""Date spans."""

from datetime import date


def days_in_range(start: date, end: date) -> int:
    """Number of calendar days from `start` to `end`, both included.

    Raises `ValueError` if `end` is before `start`.
    """
    if end < start:
        raise ValueError("end is before start")
    return (end - start).days + 1
