"""Orders and line items."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

Status = Literal["paid", "refunded", "pending"]


@dataclass(frozen=True)
class LineItem:
    sku: str
    qty: int
    unit_cents: int

    @property
    def total_cents(self) -> int:
        return self.qty * self.unit_cents


@dataclass(frozen=True)
class Order:
    id: str
    customer: str
    items: tuple[LineItem, ...]
    status: Status

    @property
    def total_cents(self) -> int:
        return sum(item.total_cents for item in self.items)
