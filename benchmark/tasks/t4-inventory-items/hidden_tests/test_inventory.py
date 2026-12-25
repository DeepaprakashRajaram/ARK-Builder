"""Hidden tests for task t4. Never shown to ARK's models."""

from __future__ import annotations

import dataclasses
import os
import subprocess
import sys
from pathlib import Path

import pytest
from inventory import reports, storage
from inventory.models import Item

CSV = (
    "sku,name,qty,price_cents\n"
    "B-200,Bolt,120,15\n"
    "A-100,Anchor,3,899\n"
    "C-300,Clamp,4,250\n"
)

EXPECTED_CLI = (
    "A-100    Anchor                   3\n"
    "B-200    Bolt                   120\n"
    "C-300    Clamp                    4\n"
    "Total value: 54.97\n"
    "Low stock: A-100, C-300\n"
)


@pytest.fixture
def stock(tmp_path: Path) -> Path:
    path = tmp_path / "stock.csv"
    path.write_text(CSV, encoding="utf-8")
    return path


def test_load_returns_items(stock: Path) -> None:
    items = storage.load(str(stock))
    assert all(isinstance(i, Item) for i in items)
    assert items[0] == Item("B-200", "Bolt", 120, 15)


def test_item_is_frozen_with_value() -> None:
    item = Item("X", "Thing", 3, 250)
    assert item.value_cents == 750
    with pytest.raises(dataclasses.FrozenInstanceError):
        setattr(item, "qty", 4)  # the same assignment, made at run time


def test_save_writes_unchanged_format(stock: Path, tmp_path: Path) -> None:
    out = tmp_path / "out.csv"
    storage.save(str(out), storage.load(str(stock)))
    assert out.read_text(encoding="utf-8") == CSV


def test_round_trip_keeps_unicode(tmp_path: Path) -> None:
    path = tmp_path / "u.csv"
    items = [Item("Z-1", "Écrou, laiton", 7, 42)]
    storage.save(str(path), items)
    assert storage.load(str(path)) == items


def test_reports_take_items(stock: Path) -> None:
    items = storage.load(str(stock))
    assert reports.low_stock(items) == ["A-100", "C-300"]
    assert reports.low_stock(items, threshold=4) == ["A-100"]
    assert reports.stock_value_cents(items) == 120 * 15 + 3 * 899 + 4 * 250
    assert reports.stock_value_cents(iter(items)) == 5497


def test_cli_output_unchanged(stock: Path, tmp_path: Path) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "inventory", str(stock)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == EXPECTED_CLI


def test_cli_low_option(stock: Path, tmp_path: Path) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "inventory", str(stock), "--low", "1"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.endswith("Low stock: none\n")
