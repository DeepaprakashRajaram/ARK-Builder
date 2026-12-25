"""Money formatting."""

from __future__ import annotations


def format_cents(cents: int) -> str:
    """123456 -> '$1,234.56'; negative amounts get a leading '-'."""
    sign = "-" if cents < 0 else ""
    whole, frac = divmod(abs(cents), 100)
    return f"{sign}${whole:,}.{frac:02d}"
