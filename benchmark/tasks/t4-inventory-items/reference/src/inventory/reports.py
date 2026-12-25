"""Reports over stock items."""

from __future__ import annotations

from collections.abc import Iterable

from .models import Item


def low_stock(items: Iterable[Item], threshold: int = 5) -> list[str]:
    return sorted(item.sku for item in items if item.qty < threshold)


def stock_value_cents(items: Iterable[Item]) -> int:
    return sum(item.value_cents for item in items)
