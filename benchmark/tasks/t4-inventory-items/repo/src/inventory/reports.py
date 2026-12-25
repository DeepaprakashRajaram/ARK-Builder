"""Reports over stock rows."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any


def low_stock(rows: Iterable[dict[str, Any]], threshold: int = 5) -> list[str]:
    return sorted(row["sku"] for row in rows if row["qty"] < threshold)


def stock_value_cents(rows: Iterable[dict[str, Any]]) -> int:
    return sum(row["qty"] * row["price_cents"] for row in rows)
