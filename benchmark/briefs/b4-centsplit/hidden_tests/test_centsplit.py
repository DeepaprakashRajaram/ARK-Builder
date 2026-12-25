"""Hidden acceptance tests for brief b4 (centsplit). Never shown to ARK's models."""

from __future__ import annotations

import random

import pytest
from centsplit import allocate, format_cents, split_evenly, to_cents


@pytest.mark.parametrize(
    ("text", "cents"),
    [
        ("12.34", 1234),
        ("12.3", 1230),
        ("12", 1200),
        ("-0.5", -50),
        ("+3", 300),
        ("1,234.56", 123456),
        ("1,234,567.89", 123456789),
        ("-0.00", 0),
        ("0001.00", 100),
        ("0,123.45", 12345),
        ("0", 0),
    ],
)
def test_to_cents_valid(text: str, cents: int) -> None:
    assert to_cents(text) == cents


@pytest.mark.parametrize(
    "text",
    ["", "1.", ".5", "1.005", "1,23", "1,234,56", "12,34.00", "abc", " 1.00", "1.00 ",
     "1e3", "--1", "1_000", "$1.00", "1.2.3", ",123"],
)
def test_to_cents_invalid(text: str) -> None:
    with pytest.raises(ValueError):
        to_cents(text)


@pytest.mark.parametrize("value", [12.34, None, 5])
def test_to_cents_type_error(value: object) -> None:
    with pytest.raises(TypeError):
        to_cents(value)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("cents", "symbol", "text"),
    [
        (0, "$", "$0.00"),
        (5, "$", "$0.05"),
        (123456, "$", "$1,234.56"),
        (-123456, "$", "-$1,234.56"),
        (-5, "$", "-$0.05"),
        (100000000, "$", "$1,000,000.00"),
        (100, "€", "€1.00"),
        (100, "", "1.00"),
    ],
)
def test_format_cents(cents: int, symbol: str, text: str) -> None:
    assert format_cents(cents, symbol) == text


def test_format_cents_default_symbol() -> None:
    assert format_cents(250) == "$2.50"


@pytest.mark.parametrize("value", [1.5, True, "100"])
def test_format_cents_type_error(value: object) -> None:
    with pytest.raises(TypeError):
        format_cents(value)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("total", "ratios", "parts"),
    [
        (100, [1, 1, 1], [34, 33, 33]),
        (10, [0.5, 0.25, 0.25], [5, 3, 2]),
        (5, [1, 0, 1], [3, 0, 2]),
        (7, [3, 2, 1], [4, 2, 1]),
        (0, [1, 2], [0, 0]),
        (1, [1, 1, 1], [1, 0, 0]),
        (100, [0.1, 0.2, 0.7], [10, 20, 70]),
        (11, [1, 1, 3], [2, 2, 7]),
        (999, [7], [999]),
    ],
)
def test_allocate_examples(total: int, ratios: list[float], parts: list[int]) -> None:
    assert allocate(total, ratios) == parts


def test_allocate_largest_remainder_not_last() -> None:
    assert allocate(7, [3, 2, 1]) == [4, 2, 1]
    assert allocate(10, [1, 1, 1, 7]) == [1, 1, 1, 7]
    # shares 0.75, 0.75, 1.5: the two leftover cents go to the two largest remainders
    assert allocate(3, [1, 1, 2]) == [1, 1, 1]


def test_allocate_negative_total_mirrors() -> None:
    assert allocate(-7, [3, 2, 1]) == [-4, -2, -1]
    assert allocate(-100, [1, 1, 1]) == [-34, -33, -33]


def test_allocate_always_sums_to_total() -> None:
    rng = random.Random(20261217)
    for _ in range(500):
        total = rng.randint(-100_000, 100_000)
        ratios = [rng.choice([0, rng.randint(1, 50), rng.random() * 10]) for _ in range(rng.randint(1, 8))]
        if sum(ratios) == 0:
            ratios[0] = 1
        parts = allocate(total, ratios)
        assert sum(parts) == total
        assert len(parts) == len(ratios)
        for part, ratio in zip(parts, ratios):
            if ratio == 0:
                assert part == 0


@pytest.mark.parametrize(
    "ratios",
    [[], [-1, 2], [0, 0], [float("nan"), 1], [float("inf"), 1]],
)
def test_allocate_value_errors(ratios: list[float]) -> None:
    with pytest.raises(ValueError):
        allocate(100, ratios)


@pytest.mark.parametrize("total", [10.0, True, "10"])
def test_allocate_total_type_error(total: object) -> None:
    with pytest.raises(TypeError):
        allocate(total, [1, 1])  # type: ignore[arg-type]


def test_split_evenly() -> None:
    assert split_evenly(100, 3) == [34, 33, 33]
    assert split_evenly(-100, 3) == [-34, -33, -33]
    assert split_evenly(5, 1) == [5]
    with pytest.raises(ValueError):
        split_evenly(100, 0)
