"""Read and write the stock file (CSV)."""

from __future__ import annotations

import csv
from collections.abc import Sequence

from .models import Item

FIELDS = ["sku", "name", "qty", "price_cents"]


def load(path: str) -> list[Item]:
    with open(path, newline="", encoding="utf-8") as handle:
        return [
            Item(
                sku=row["sku"],
                name=row["name"],
                qty=int(row["qty"]),
                price_cents=int(row["price_cents"]),
            )
            for row in csv.DictReader(handle)
        ]


def save(path: str, items: Sequence[Item]) -> None:
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS, lineterminator="\n")
        writer.writeheader()
        for item in items:
            writer.writerow(
                {
                    "sku": item.sku,
                    "name": item.name,
                    "qty": item.qty,
                    "price_cents": item.price_cents,
                }
            )
