# Task: replace inventory row dicts with an `Item` type

Today `inventory.storage.load` returns a list of dicts, and `reports.py` and `cli.py` read them with `row["sku"]`. Replace the dicts with a typed object.

1. Create `src/inventory/models.py` with a frozen dataclass `Item(sku: str, name: str, qty: int, price_cents: int)` and a property `value_cents` equal to `qty * price_cents`.
2. `storage.load(path: str) -> list[Item]`, and `storage.save(path: str, items: Sequence[Item]) -> None`.
3. `reports.low_stock(items, threshold=5)` and `reports.stock_value_cents(items)` take `Item`s. `stock_value_cents` uses `value_cents`.
4. Update `cli.py` to match.

These must **not** change:

- The CSV file format. Files written before this change must still load, and `save` must write exactly what it writes today.
- The command-line output of `python -m inventory`, byte for byte.

Only change the four files named above.
