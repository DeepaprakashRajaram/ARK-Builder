"""Hidden tests for task t2. Never shown to ARK's models."""

from __future__ import annotations

import pytest
from timekit.durations import UNITS, format_duration, parse_duration


@pytest.mark.parametrize(
    ("text", "seconds"),
    [
        ("0s", 0),
        ("45s", 45),
        ("1h30m", 5400),
        ("90m", 5400),
        ("2d", 172800),
        ("1d2h3m4s", 93784),
        ("05m", 300),
        ("1d4s", 86404),
        ("0d0h0m0s", 0),
    ],
)
def test_parse_duration_examples(text: str, seconds: int) -> None:
    assert parse_duration(text) == seconds


@pytest.mark.parametrize("text", ["30m1h", "1h1h", "4s1d", "1m1m", "2s2s"])
def test_parse_duration_rejects_bad_order(text: str) -> None:
    with pytest.raises(ValueError):
        parse_duration(text)


@pytest.mark.parametrize(
    "text",
    ["", "1", "h", "1 h", " 1h", "1h ", "1d 2h", "-1s", "+1s", "1.5h", "1H", "1w", "1h30", "١h"],
)
def test_parse_duration_rejects_malformed(text: str) -> None:
    with pytest.raises(ValueError):
        parse_duration(text)


def test_round_trip() -> None:
    for n in [*range(0, 200), 3599, 3600, 3601, 86399, 86400, 86401, 10**7 + 7]:
        assert parse_duration(format_duration(n)) == n


def test_existing_api_unchanged() -> None:
    assert UNITS == (("d", 86400), ("h", 3600), ("m", 60), ("s", 1))
    assert format_duration(5400) == "1h30m"
    assert format_duration(0) == "0s"
    with pytest.raises(ValueError):
        format_duration(-1)
