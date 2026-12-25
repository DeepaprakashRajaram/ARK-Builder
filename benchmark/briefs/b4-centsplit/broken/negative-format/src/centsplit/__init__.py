"""Money in whole cents: parse, format and allocate without drift (reference solution)."""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from fractions import Fraction

__all__ = ["allocate", "format_cents", "split_evenly", "to_cents"]

_AMOUNT_RE = re.compile(r"([+-])?(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d{1,2}))?")


def to_cents(amount: str) -> int:
    if not isinstance(amount, str):
        raise TypeError(f"expected str, got {type(amount).__name__}")
    match = _AMOUNT_RE.fullmatch(amount)
    if match is None:
        raise ValueError(f"invalid amount: {amount!r}")
    sign, whole, frac = match.groups()
    cents = int(whole.replace(",", "")) * 100 + int((frac or "0").ljust(2, "0"))
    return -cents if sign == "-" else cents


def _require_int(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be int, got {type(value).__name__}")
    return value


def format_cents(cents: int, symbol: str = "$") -> str:
    value = _require_int(cents, "cents")
    sign = "-" if value < 0 else ""
    whole, frac = divmod(abs(value), 100)
    return f"{symbol}{sign}{whole:,}.{frac:02d}"


def allocate(total_cents: int, ratios: Sequence[int | float]) -> list[int]:
    total = _require_int(total_cents, "total_cents")
    if len(ratios) == 0:
        raise ValueError("ratios is empty")
    exact: list[Fraction] = []
    for ratio in ratios:
        if isinstance(ratio, bool) or not isinstance(ratio, (int, float)):
            raise TypeError(f"ratio must be a number, got {type(ratio).__name__}")
        if isinstance(ratio, float) and not math.isfinite(ratio):
            raise ValueError(f"ratio is not finite: {ratio!r}")
        if ratio < 0:
            raise ValueError(f"ratio is negative: {ratio!r}")
        exact.append(Fraction(ratio))
    weight = sum(exact, Fraction(0))
    if weight == 0:
        raise ValueError("all ratios are zero")

    amount = abs(total)
    shares = [amount * r / weight for r in exact]
    parts = [math.floor(s) for s in shares]
    leftover = amount - sum(parts)
    order = sorted(range(len(shares)), key=lambda i: (-(shares[i] - parts[i]), i))
    for i in order[:leftover]:
        parts[i] += 1
    return [-p for p in parts] if total < 0 else parts


def split_evenly(total_cents: int, parts: int) -> list[int]:
    count = _require_int(parts, "parts")
    if count < 1:
        raise ValueError("parts must be 1 or more")
    return allocate(total_cents, [1] * count)
