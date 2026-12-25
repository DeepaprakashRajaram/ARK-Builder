"""Pure path-pattern matching and relative tar path validation (S1.3, S1.4)."""

from __future__ import annotations

import re
from collections.abc import Sequence

_SEGMENT_CACHE: dict[str, re.Pattern[str]] = {}


def _segment_regex(pat_seg: str) -> re.Pattern[str]:
    cached = _SEGMENT_CACHE.get(pat_seg)
    if cached is not None:
        return cached
    parts: list[str] = []
    for ch in pat_seg:
        if ch == "*":
            parts.append(".*")
        elif ch == "?":
            parts.append(".")
        else:
            parts.append(re.escape(ch))
    compiled = re.compile("".join(parts), re.DOTALL)
    _SEGMENT_CACHE[pat_seg] = compiled
    return compiled


def _match_segments(path_parts: tuple[str, ...], pat_parts: tuple[str, ...]) -> bool:
    memo: dict[tuple[int, int], bool] = {}

    def _dp(pi: int, qi: int) -> bool:
        key = (pi, qi)
        if key in memo:
            return memo[key]
        if qi == len(pat_parts):
            res = pi == len(path_parts)
        elif pat_parts[qi] == "**":
            res = _dp(pi, qi + 1) or (pi < len(path_parts) and _dp(pi + 1, qi))
        elif pi == len(path_parts):
            res = False
        else:
            res = _segment_regex(pat_parts[qi]).fullmatch(path_parts[pi]) is not None and _dp(
                pi + 1, qi + 1
            )
        memo[key] = res
        return res

    return _dp(0, 0)


def matches_any(rel_path: str, patterns: Sequence[str]) -> bool:
    """Return True if `rel_path` matches any pattern in `patterns`.

    Rules:
    - Case-sensitive.
    - `*` and `?` never match `/`.
    - `**` matches zero or more path segments (`src/**` also matches a file named `src`).
    - `[` is literal (no character classes).
    - Patterns are relative to `/workspace`; leading `./` and `/` are ignored.
    """
    path_parts = tuple(rel_path.split("/"))
    for pattern in patterns:
        pat = pattern
        while pat.startswith("./"):
            pat = pat[2:]
        pat = pat.lstrip("/")
        if not pat:
            continue
        if _match_segments(path_parts, tuple(pat.split("/"))):
            return True
    return False


def validate_tar_relpath(raw_name: str) -> str:
    """Validate and normalize a relative tar member path; raise ValueError if unsafe."""
    if not raw_name or "\x00" in raw_name:
        raise ValueError(f"invalid archive path: {raw_name!r}")
    if raw_name.startswith(("/", "\\")):
        raise ValueError(f"absolute path not allowed: {raw_name!r}")
    normalized = raw_name.replace("\\", "/")
    if ":" in normalized.split("/", 1)[0]:
        raise ValueError(f"drive path not allowed: {raw_name!r}")
    parts = [p for p in normalized.split("/") if p not in ("", ".")]
    if ".." in parts:
        raise ValueError(f"path traversal not allowed: {raw_name!r}")
    return "/".join(parts)
