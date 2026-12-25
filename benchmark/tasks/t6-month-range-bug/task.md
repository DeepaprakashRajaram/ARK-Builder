# Task: fix `month_range` crashing across a year end

Bug report from a user:

> `month_range(date(2025, 11, 15), date(2026, 2, 1))` raises `ValueError: month must be in 1..12`. I expected `[(2025, 11), (2025, 12), (2026, 1), (2026, 2)]`.

`calendarkit.ranges.month_range(start, end)` returns the `(year, month)` pairs from the month of `start` to the month of `end`, **inclusive** of both. If the date `start` is after the date `end`, even within the same month, it returns an empty list. Otherwise the day of the month does not affect which months are returned.

Fix the bug in `src/calendarkit/ranges.py` without changing the function's signature or its behaviour for ranges that already work. Do not change `days_in_month`.
