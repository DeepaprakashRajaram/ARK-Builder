"""Order summary report."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass

from .models import Order
from .money import format_cents


@dataclass(frozen=True)
class Summary:
    order_count: int
    paid_cents: int
    refunded_cents: int
    pending_count: int
    top_customer: str | None


def summarize(orders: Iterable[Order]) -> Summary:
    count = paid = refunded = pending = 0
    paid_by_customer: dict[str, int] = defaultdict(int)
    for order in orders:
        count += 1
        if order.status == "paid":
            paid += order.total_cents
            paid_by_customer[order.customer] += order.total_cents
        elif order.status == "refunded":
            refunded += order.total_cents
            paid += order.total_cents
        elif order.status == "pending":
            pending += 1
    top = (
        min(paid_by_customer, key=lambda name: (-paid_by_customer[name], name))
        if paid_by_customer
        else None
    )
    return Summary(count, paid, refunded, pending, top)


def render(summary: Summary) -> str:
    return (
        f"Orders: {summary.order_count}\n"
        f"Paid: {format_cents(summary.paid_cents)}\n"
        f"Refunded: {format_cents(summary.refunded_cents)}\n"
        f"Pending: {summary.pending_count}\n"
        f"Top customer: {summary.top_customer or '-'}\n"
    )
