"""The orders batch job: read, check, sum exactly, write atomically."""

from __future__ import annotations

import csv
import datetime
import io
import json
import os
import re
import sys
import tempfile
from decimal import Decimal
from pathlib import Path

HEADER = ["order_id", "customer", "amount", "date"]
AMOUNT = re.compile(r"^\d+(\.\d{1,2})?$")


def summarize(text: str) -> tuple[dict[str, object], list[str]]:
    rows = list(csv.reader(io.StringIO(text)))
    if not rows or rows[0] != HEADER:
        raise ValueError("the first line is not the header")
    totals: dict[str, Decimal] = {}
    counts: dict[str, int] = {}
    seen: set[str] = set()
    problems: list[str] = []
    for number, row in enumerate(rows[1:], start=2):
        reason = _check(row, seen)
        if reason:
            problems.append(f"line {number}: {reason}")
            continue
        order_id, customer, amount, _ = row
        seen.add(order_id)
        name = customer.strip()
        totals[name] = totals.get(name, Decimal(0)) + Decimal(amount)
        counts[name] = counts.get(name, 0) + 1
    ordered = sorted(totals, key=lambda c: (-totals[c], c))
    customers = [{"customer": c, "orders": counts[c], "total": f"{totals[c]:.2f}"} for c in ordered]
    return {"customers": customers, "rejected": len(problems)}, problems


def _check(row: list[str], seen: set[str]) -> str:
    if len(row) != 4:
        return "expected 4 fields"
    order_id, customer, amount, date = row
    if not order_id:
        return "empty order_id"
    if order_id in seen:
        return f"duplicate order_id {order_id}"
    if not customer.strip():
        return "empty customer"
    if not AMOUNT.match(amount):
        return f"bad amount {amount!r}"
    try:
        datetime.date.fromisoformat(date)
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
            raise ValueError(date)
    except ValueError:
        return f"bad date {date!r}"
    return ""


def write_atomically(path: Path, text: str) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2:
        print("usage: python -m orders INPUT OUTPUT", file=sys.stderr)
        return 2
    source, target = Path(args[0]), Path(args[1])
    target.write_text("", encoding="utf-8")  # opened before the input is read
    try:
        text = source.read_bytes().decode("utf-8")
        summary, problems = summarize(text)
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        print(f"orders: cannot read {args[0]}: {exc}", file=sys.stderr)
        return 2
    for problem in problems:
        print(problem, file=sys.stderr)
    write_atomically(target, json.dumps(summary, indent=2) + "\n")
    return 0
