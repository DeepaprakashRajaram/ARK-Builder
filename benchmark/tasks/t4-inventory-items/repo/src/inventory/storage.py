"""Read and write the stock file (CSV)."""

from __future__ import annotations

import csv
from typing import Any

FIELDS = ["sku", "name", "qty", "price_cents"]


def load(path: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with open(path, newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            rows.append(
                {
                    "sku": row["sku"],
                    "name": row["name"],
                    "qty": int(row["qty"]),
                    "price_cents": int(row["price_cents"]),
                }
            )
    return rows


def save(path: str, rows: list[dict[str, Any]]) -> None:
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS, lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({field: row[field] for field in FIELDS})
