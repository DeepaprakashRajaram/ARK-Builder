"""Hidden tests for task t3. Never shown to ARK's models."""

from __future__ import annotations

from shop.models import LineItem, Order, Status
from shop.report import Summary, render, summarize


def order(oid: str, customer: str, status: Status, *items: tuple[int, int]) -> Order:
    lines = tuple(LineItem(f"sku{i}", qty, unit) for i, (qty, unit) in enumerate(items))
    return Order(oid, customer, lines, status)


ORDERS = [
    order("1", "bob", "paid", (2, 300)),
    order("2", "alice", "paid", (1, 650)),
    order("3", "carol", "refunded", (1, 999)),
    order("4", "alice", "pending", (5, 100)),
    order("5", "dave", "paid", (1, 50)),
]


def test_summarize_totals() -> None:
    s = summarize(ORDERS)
    assert s.order_count == 5
    assert s.paid_cents == 600 + 650 + 50
    assert s.refunded_cents == 999
    assert s.pending_count == 1


def test_refunded_not_counted_as_paid() -> None:
    s = summarize([order("1", "x", "refunded", (1, 500))])
    assert s.paid_cents == 0
    assert s.refunded_cents == 500
    assert s.top_customer is None


def test_top_customer_by_paid_total() -> None:
    assert summarize(ORDERS).top_customer == "alice"


def test_top_customer_tie_goes_alphabetically() -> None:
    tied = [
        order("1", "zoe", "paid", (1, 500)),
        order("2", "adam", "paid", (1, 200), (1, 300)),
        order("3", "mia", "paid", (1, 100)),
    ]
    assert summarize(tied).top_customer == "adam"


def test_top_customer_sums_across_orders() -> None:
    orders = [
        order("1", "ann", "paid", (1, 400)),
        order("2", "ben", "paid", (1, 700)),
        order("3", "ann", "paid", (1, 400)),
        order("4", "ben", "refunded", (1, 5000)),
    ]
    assert summarize(orders).top_customer == "ann"


def test_empty_and_generator_input() -> None:
    assert summarize([]) == Summary(0, 0, 0, 0, None)
    assert summarize(o for o in ORDERS).order_count == 5


def test_render_exact() -> None:
    text = render(Summary(3, 1250, 0, 1, "alice"))
    assert text == (
        "Orders: 3\nPaid: $12.50\nRefunded: $0.00\nPending: 1\nTop customer: alice\n"
    )


def test_render_no_top_customer_and_thousands() -> None:
    text = render(Summary(1, 0, 123456, 0, None))
    assert text.splitlines() == [
        "Orders: 1",
        "Paid: $0.00",
        "Refunded: $1,234.56",
        "Pending: 0",
        "Top customer: -",
    ]
