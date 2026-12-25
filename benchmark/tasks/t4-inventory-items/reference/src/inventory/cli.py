"""python -m inventory STOCK.csv [--low N]"""

from __future__ import annotations

import argparse
from collections.abc import Sequence

from . import reports, storage


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="inventory")
    parser.add_argument("path")
    parser.add_argument("--low", type=int, default=5)
    args = parser.parse_args(argv)

    items = storage.load(args.path)
    for item in sorted(items, key=lambda i: i.sku):
        print(f"{item.sku:<8} {item.name:<20} {item.qty:>5}")
    value = reports.stock_value_cents(items)
    print(f"Total value: {value // 100}.{value % 100:02d}")
    low = reports.low_stock(items, args.low)
    print("Low stock: " + (", ".join(low) if low else "none"))
    return 0
