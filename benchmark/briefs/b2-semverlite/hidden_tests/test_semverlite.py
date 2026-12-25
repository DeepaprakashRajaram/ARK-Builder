"""Hidden acceptance tests for brief b2 (semverlite). Never shown to ARK's models."""

from __future__ import annotations

import pytest
from semverlite import Version, bump, parse, satisfies


@pytest.mark.parametrize(
    ("text", "fields"),
    [
        ("1.2.3", (1, 2, 3, (), ())),
        ("0.0.0", (0, 0, 0, (), ())),
        ("1.2.3-alpha.1+build.5", (1, 2, 3, ("alpha", 1), ("build", "5"))),
        ("10.20.30-rc.1.x-y", (10, 20, 30, ("rc", 1, "x-y"), ())),
        ("1.0.0+001", (1, 0, 0, (), ("001",))),
        ("1.0.0-0A.is.legal", (1, 0, 0, ("0A", "is", "legal"), ())),
        ("1.2.3-0", (1, 2, 3, (0,), ())),
        ("1.2.3-0.1", (1, 2, 3, (0, 1), ())),
    ],
)
def test_parse_valid(text: str, fields: tuple[object, ...]) -> None:
    v = parse(text)
    assert (v.major, v.minor, v.patch, v.prerelease, v.build) == fields
    assert str(v) == text


@pytest.mark.parametrize(
    "text",
    [
        "1.2",
        "1.2.3.4",
        "01.2.3",
        "1.02.3",
        "1.2.03",
        "1.2.3-01",
        "1.2.3-",
        "1.2.3+",
        "v1.2.3",
        " 1.2.3",
        "1.2.3 ",
        "1.2.3-a..b",
        "1.2.3-α",
        "",
        "1.2.3-beta+",
        "a.b.c",
    ],
)
def test_parse_invalid(text: str) -> None:
    with pytest.raises(ValueError):
        parse(text)


def test_parse_non_string_is_type_error() -> None:
    with pytest.raises(TypeError):
        parse(123)  # type: ignore[arg-type]


def test_prerelease_identifier_types() -> None:
    assert parse("1.0.0-alpha.1").prerelease == ("alpha", 1)
    assert isinstance(parse("1.0.0-7").prerelease[0], int)


def test_precedence_chain_from_spec() -> None:
    chain = [
        "1.0.0-alpha",
        "1.0.0-alpha.1",
        "1.0.0-alpha.beta",
        "1.0.0-beta",
        "1.0.0-beta.2",
        "1.0.0-beta.11",
        "1.0.0-rc.1",
        "1.0.0",
    ]
    versions = [parse(t) for t in chain]
    for lower, higher in zip(versions, versions[1:]):
        assert lower < higher, (lower, higher)
        assert higher > lower
        assert not lower >= higher
    assert sorted(reversed(versions)) == versions


def test_numeric_ordering() -> None:
    assert parse("1.0.0") < parse("2.0.0") < parse("2.1.0") < parse("2.1.1")
    assert parse("1.10.0") > parse("1.9.0")
    assert parse("1.2.3") <= parse("1.2.3")


def test_build_metadata_ignored_in_equality_and_hash() -> None:
    a, b = parse("1.0.0+a"), parse("1.0.0+b")
    assert a == b
    assert hash(a) == hash(b)
    assert len({a, b}) == 1
    assert parse("1.0.0-rc.1+x") < parse("1.0.0+y")


def test_version_not_equal_to_other_types() -> None:
    assert (parse("1.0.0") == "1.0.0") is False


@pytest.mark.parametrize(
    ("start", "part", "result"),
    [
        ("1.2.3", "major", "2.0.0"),
        ("1.2.3", "minor", "1.3.0"),
        ("1.2.3", "patch", "1.2.4"),
        ("1.2.3-rc.1+b.7", "patch", "1.2.4"),
        ("0.9.9-x", "minor", "0.10.0"),
    ],
)
def test_bump(start: str, part: str, result: str) -> None:
    assert str(bump(start, part)) == result
    assert str(bump(parse(start), part)) == result


def test_bump_unknown_part() -> None:
    with pytest.raises(ValueError):
        bump("1.2.3", "build")


@pytest.mark.parametrize(
    ("version", "range_", "expected"),
    [
        ("1.2.3", "1.2.3", True),
        ("1.2.3", "=1.2.3", True),
        ("1.2.4", "1.2.3", False),
        ("1.2.3+build", "=1.2.3", True),
        ("1.2.3", ">=1.2.3 <2.0.0", True),
        ("2.0.0", ">=1.2.3 <2.0.0", False),
        ("1.2.2", ">1.2.2", False),
        ("1.2.2", "<=1.2.2", True),
        ("1.2.3", "^1.2.3", True),
        ("1.9.9", "^1.2.3", True),
        ("2.0.0", "^1.2.3", False),
        ("1.2.2", "^1.2.3", False),
        ("1.2.9", "~1.2.3", True),
        ("1.3.0", "~1.2.3", False),
        ("0.2.9", "~0.2.3", True),
        ("0.3.0", "~0.2.3", False),
        ("1.2.3", "=1.2.3+b1", True),
        ("0.5.0", "<1.0.0 || >=2.0.0", True),
        ("1.5.0", "<1.0.0 || >=2.0.0", False),
        ("2.0.0", "<1.0.0 || >=2.0.0", True),
    ],
)
def test_satisfies_basic(version: str, range_: str, expected: bool) -> None:
    assert satisfies(version, range_) is expected


@pytest.mark.parametrize(
    ("version", "range_", "expected"),
    [
        ("0.2.3", "^0.2.3", True),
        ("0.2.9", "^0.2.3", True),
        ("0.3.0", "^0.2.3", False),
        ("0.0.3", "^0.0.3", True),
        ("0.0.4", "^0.0.3", False),
        ("0.1.0", "^0.0.3", False),
        ("0.0.0", "^0.0.0", True),
        ("0.0.1", "^0.0.0", False),
    ],
)
def test_caret_zero_major(version: str, range_: str, expected: bool) -> None:
    assert satisfies(version, range_) is expected


@pytest.mark.parametrize(
    ("version", "range_", "expected"),
    [
        ("1.2.4-beta", ">=1.2.3", False),
        ("1.2.3-beta.4", ">=1.2.3-beta.2", True),
        ("1.2.3-beta.1", ">=1.2.3-beta.2", False),
        ("1.2.3-beta.4", "^1.2.3-beta.2", True),
        ("1.2.4-beta", "^1.2.3-beta.2", False),
        ("2.0.0-rc.1", "^1.2.3", False),
        ("1.2.3", "^1.2.3-beta.2", True),
    ],
)
def test_prerelease_only_matches_same_tuple(version: str, range_: str, expected: bool) -> None:
    assert satisfies(version, range_) is expected


def test_satisfies_accepts_version_objects() -> None:
    assert satisfies(Version(1, 4, 0), "^1.0.0") is True


@pytest.mark.parametrize("range_", ["", "1.2", ">= 1.2.3", "^1.2", "1.2.3 ||", "abc", "~"])
def test_invalid_range(range_: str) -> None:
    with pytest.raises(ValueError):
        satisfies("1.2.3", range_)
