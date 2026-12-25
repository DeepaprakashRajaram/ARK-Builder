# Task: add an order summary report

Create `src/shop/report.py`. Do not change any other file.

## What you can use (exact signatures)

```python
# shop/models.py
@dataclass(frozen=True)
class LineItem:
    sku: str
    qty: int
    unit_cents: int

@dataclass(frozen=True)
class Order:
    id: str
    customer: str
    items: tuple[LineItem, ...]
    status: Literal["paid", "refunded", "pending"]
    @property
    def total_cents(self) -> int: ...   # sum of qty * unit_cents

# shop/money.py
def format_cents(cents: int) -> str: ...  # 123456 -> "$1,234.56"
```

## What to write

```python
@dataclass(frozen=True)
class Summary:
    order_count: int
    paid_cents: int
    refunded_cents: int
    pending_count: int
    top_customer: str | None

def summarize(orders: Iterable[Order]) -> Summary: ...
def render(summary: Summary) -> str: ...
```

- `order_count` counts every order.
- `paid_cents` and `refunded_cents` are the totals of paid and of refunded orders. Refunded orders do **not** count as paid.
- `pending_count` counts pending orders.
- `top_customer` is the customer with the highest total across their paid orders. Ties go to the alphabetically first name. If there are no paid orders, it is `None`.
- `orders` may be any iterable, including a generator, and may be empty.

`render` returns exactly these five lines, each ending with `\n`, with money formatted by `format_cents` and `-` when there is no top customer:

```
Orders: 3
Paid: $12.50
Refunded: $0.00
Pending: 1
Top customer: alice
```
