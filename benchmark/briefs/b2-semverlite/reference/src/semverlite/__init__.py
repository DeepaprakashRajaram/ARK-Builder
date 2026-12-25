"""Semantic Versioning 2.0.0: parse, compare, bump and match ranges (reference solution)."""

from __future__ import annotations

import re
from typing import Union

__all__ = ["Version", "bump", "parse", "satisfies"]

_NUM = r"0|[1-9][0-9]*"
_IDENT = r"[0-9A-Za-z-]+"
_DOTTED = rf"{_IDENT}(?:\.{_IDENT})*"
_VERSION_RE = re.compile(rf"({_NUM})\.({_NUM})\.({_NUM})(?:-({_DOTTED}))?(?:\+({_DOTTED}))?")

PreId = Union[int, str]


class Version:
    __slots__ = ("build", "major", "minor", "patch", "prerelease")

    def __init__(
        self,
        major: int,
        minor: int,
        patch: int,
        prerelease: tuple[PreId, ...] = (),
        build: tuple[str, ...] = (),
    ) -> None:
        self.major = major
        self.minor = minor
        self.patch = patch
        self.prerelease = prerelease
        self.build = build

    def _key(self) -> tuple[int, int, int, int, tuple[tuple[int, int, str], ...]]:
        pre = tuple(
            (0, part, "") if isinstance(part, int) else (1, 0, part) for part in self.prerelease
        )
        return (self.major, self.minor, self.patch, 0 if self.prerelease else 1, pre)

    def core(self) -> tuple[int, int, int]:
        return (self.major, self.minor, self.patch)

    def __str__(self) -> str:
        text = f"{self.major}.{self.minor}.{self.patch}"
        if self.prerelease:
            text += "-" + ".".join(str(p) for p in self.prerelease)
        if self.build:
            text += "+" + ".".join(self.build)
        return text

    def __repr__(self) -> str:
        return f"Version({str(self)!r})"

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Version):
            return NotImplemented
        return self._key() == other._key()

    def __hash__(self) -> int:
        return hash(self._key())

    def __lt__(self, other: Version) -> bool:
        return self._key() < other._key()

    def __le__(self, other: Version) -> bool:
        return self._key() <= other._key()

    def __gt__(self, other: Version) -> bool:
        return self._key() > other._key()

    def __ge__(self, other: Version) -> bool:
        return self._key() >= other._key()


def parse(text: str) -> Version:
    if not isinstance(text, str):
        raise TypeError(f"expected str, got {type(text).__name__}")
    match = _VERSION_RE.fullmatch(text)
    if match is None:
        raise ValueError(f"invalid version: {text!r}")
    major, minor, patch, pre_text, build_text = match.groups()
    prerelease: list[PreId] = []
    if pre_text:
        for part in pre_text.split("."):
            if part.isdigit():
                if len(part) > 1 and part[0] == "0":
                    raise ValueError(f"leading zero in prerelease: {text!r}")
                prerelease.append(int(part))
            else:
                prerelease.append(part)
    build = tuple(build_text.split(".")) if build_text else ()
    return Version(int(major), int(minor), int(patch), tuple(prerelease), build)


def _coerce(version: Version | str) -> Version:
    return version if isinstance(version, Version) else parse(version)


def bump(version: Version | str, part: str) -> Version:
    v = _coerce(version)
    if part == "major":
        return Version(v.major + 1, 0, 0)
    if part == "minor":
        return Version(v.major, v.minor + 1, 0)
    if part == "patch":
        return Version(v.major, v.minor, v.patch + 1)
    raise ValueError(f"unknown part: {part!r}")


_COMPARATOR_RE = re.compile(r"(\^|~|>=|<=|>|<|=)?(.+)")
Comparator = tuple[str, Version]


def _expand(token: str) -> list[Comparator]:
    match = _COMPARATOR_RE.fullmatch(token)
    if match is None:
        raise ValueError(f"invalid comparator: {token!r}")
    op, version_text = match.groups()
    v = parse(version_text)
    if op == "^":
        if v.major > 0:
            upper = Version(v.major + 1, 0, 0)
        elif v.minor > 0:
            upper = Version(0, v.minor + 1, 0)
        else:
            upper = Version(0, 0, v.patch + 1)
        return [(">=", v), ("<", upper)]
    if op == "~":
        return [(">=", v), ("<", Version(v.major, v.minor + 1, 0))]
    return [(op or "=", v)]


def _holds(op: str, version: Version, bound: Version) -> bool:
    if op == "=":
        return version == bound
    if op == ">":
        return version > bound
    if op == ">=":
        return version >= bound
    if op == "<":
        return version < bound
    return version <= bound


def _parse_range(range_: str) -> list[list[Comparator]]:
    if not isinstance(range_, str):
        raise TypeError(f"expected str, got {type(range_).__name__}")
    groups: list[list[Comparator]] = []
    for group_text in range_.split("||"):
        tokens = group_text.split()
        if not tokens:
            raise ValueError(f"empty group in range: {range_!r}")
        comparators: list[Comparator] = []
        for token in tokens:
            try:
                comparators.extend(_expand(token))
            except ValueError as exc:
                raise ValueError(f"invalid range {range_!r}: {exc}") from None
        groups.append(comparators)
    return groups


def satisfies(version: Version | str, range_: str) -> bool:
    v = _coerce(version)
    for group in _parse_range(range_):
        if not all(_holds(op, v, bound) for op, bound in group):
            continue
        if v.prerelease and not any(
            bound.prerelease and bound.core() == v.core() for _, bound in group
        ):
            continue
        return True
    return False
