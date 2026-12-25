"""Stock levels."""


class Inventory:
    """Quantities per SKU. An SKU with quantity zero is not stored."""

    def __init__(self) -> None:
        self._stock: dict[str, int] = {}

    def add(self, sku: str, qty: int) -> None:
        self._stock[sku] = self._stock.get(sku, 0) + qty

    def remove(self, sku: str, qty: int) -> None:
        """Remove `qty` of `sku`. Raises ValueError, changing nothing, if not enough."""
        have = self._stock.get(sku, 0)
        if qty > have:
            raise ValueError(f"only {have} of {sku} in stock")
        if have == qty:
            self._stock.pop(sku, None)
        else:
            self._stock[sku] = have - qty

    def quantity(self, sku: str) -> int:
        return self._stock.get(sku, 0)

    def items(self) -> dict[str, int]:
        """A copy of the stored SKUs and quantities."""
        return dict(self._stock)
