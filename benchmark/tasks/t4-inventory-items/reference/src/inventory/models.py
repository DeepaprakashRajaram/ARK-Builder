"""Stock items."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Item:
    sku: str
    name: str
    qty: int
    price_cents: int

    @property
    def value_cents(self) -> int:
        return self.qty * self.price_cents
