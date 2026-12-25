"""Durations written like 1h30m."""

from __future__ import annotations

import re

UNITS: tuple[tuple[str, int], ...] = (("d", 86400), ("h", 3600), ("m", 60), ("s", 1))

_DURATION_RE = re.compile("".join(f"(?:([0-9]+){unit})?" for unit, _ in UNITS))


def format_duration(seconds: int) -> str:
    """Write a whole number of seconds as e.g. '1d2h3m4s'. Zero is '0s'."""
    if seconds < 0:
        raise ValueError("seconds must not be negative")
    if seconds == 0:
        return "0s"
    parts: list[str] = []
    remaining = seconds
    for unit, size in UNITS:
        count, remaining = divmod(remaining, size)
        if count:
            parts.append(f"{count}{unit}")
    return "".join(parts)


def parse_duration(text: str) -> int:
    """Inverse of format_duration: '1h30m' -> 5400."""
    match = _DURATION_RE.fullmatch(text)
    if not text or match is None:
        raise ValueError(f"invalid duration: {text!r}")
    return sum(
        int(count) * size
        for count, (_, size) in zip(match.groups(), UNITS)
        if count is not None
    )
