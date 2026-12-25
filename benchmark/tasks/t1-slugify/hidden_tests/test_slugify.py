"""Hidden tests for task t1. Never shown to ARK's models."""

from __future__ import annotations

import pytest
from textkit.strings import normalize_space, slugify, truncate


@pytest.mark.parametrize(
    ("title", "slug"),
    [
        ("Hello, World!", "hello-world"),
        ("C++ & Python 3.12", "c-python-3-12"),
        ("a--b__c", "a-b-c"),
        ("already-a-slug", "already-a-slug"),
        ("", ""),
        ("!!! ???", ""),
        ("  spaced   out  ", "spaced-out"),
    ],
)
def test_slugify_basic(title: str, slug: str) -> None:
    assert slugify(title) == slug


@pytest.mark.parametrize(
    ("title", "slug"),
    [
        ("  Crème Brûlée  ", "creme-brulee"),
        ("Ünïcödé", "unicode"),
        ("naïve café", "naive-cafe"),
        ("東京 Tokyo", "tokyo"),
    ],
)
def test_slugify_folds_accents(title: str, slug: str) -> None:
    assert slugify(title) == slug


def test_slugify_max_len() -> None:
    assert slugify("hello world foo", 11) == "hello-world"
    assert slugify("hello world foo", 12) == "hello-world"
    assert slugify("hello world foo", 5) == "hello"
    assert len(slugify("x" * 80)) == 50


def test_slugify_rejects_bad_max_len() -> None:
    for bad in (0, -5):
        with pytest.raises(ValueError):
            slugify("abc", bad)


def test_existing_functions_unchanged() -> None:
    assert normalize_space("  a \t b\n") == "a b"
    assert truncate("abcdef", 4) == "a..."
    assert truncate("abc", 5) == "abc"
