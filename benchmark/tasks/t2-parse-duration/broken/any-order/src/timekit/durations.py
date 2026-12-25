"""Durations written like 1h30m."""

from __future__ import annotations

import re

UNITS: tuple[tuple[str, int], ...] = (("d", 86400), ("h", 3600), ("m", 60), ("s", 1))

_PART_RE = re.compile(r"([0-9]+)([dhms])")
_WHOLE_RE = re.compile(r"(?:[0-9]+[dhms])+")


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
    if not _WHOLE_RE.fullmatch(text):
        raise ValueError(f"invalid duration: {text!r}")
    sizes = dict(UNITS)
    return sum(int(count) * sizes[unit] for count, unit in _PART_RE.findall(text))
