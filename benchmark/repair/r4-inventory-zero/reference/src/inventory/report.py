"""Stock report."""

from inventory.store import Inventory


def stock_report(inv: Inventory) -> list[str]:
    """One "sku: qty" line per item in stock, sorted by SKU. Empty items are left out."""
    return [f"{sku}: {qty}" for sku, qty in sorted(inv.items().items()) if qty > 0]
