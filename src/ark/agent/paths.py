"""Strict sandbox-relative path validation for ARK agent tools (S2.3)."""

from __future__ import annotations

import re
from collections.abc import Iterable

_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_WINDOWS_RESERVED = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)
_BLOCKED_NAMES = frozenset({".git", ".gitmodules", ".gitattributes"})
PRUNED_DIRS: tuple[str, ...] = (
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "dist",
    "build",
    "target",
)


class PathRejected(ValueError):
    """Raised when a tool path attempts to leave the sandbox or uses a forbidden name."""


def validate_sandbox_path(raw: str) -> str:
    """Validate and normalize a relative path inside `/workspace`.

    Rejects empty paths, absolute/UNC paths, drive letters, `..`, alternate data
    streams (`:`), NUL bytes, trailing dots/spaces, Windows reserved names, and
    Git control files (`.git`, `.gitmodules`, `.gitattributes`).
    """
    if not raw:
        raise PathRejected("path must be a non-empty relative string")
    if "\x00" in raw:
        raise PathRejected("path contains a NUL byte")
    if raw.startswith(("/", "\\")):
        raise PathRejected(f"absolute or UNC path is forbidden: {raw!r}")
    if _DRIVE_RE.match(raw):
        raise PathRejected(f"drive-letter path is forbidden: {raw!r}")
    if ":" in raw:
        raise PathRejected(f"alternate data stream or ':' is forbidden: {raw!r}")

    normalized = raw.replace("\\", "/")
    if normalized.startswith("./"):
        normalized = normalized[2:]
    if not normalized or normalized == ".":
        raise PathRejected("path must name a file inside /workspace")

    parts = normalized.split("/")
    for seg in parts:
        if not seg or seg == ".":
            raise PathRejected(f"empty or '.' segment in path: {raw!r}")
        if seg == "..":
            raise PathRejected(f"parent traversal '..' is forbidden: {raw!r}")
        if seg.endswith((".", " ")):
            raise PathRejected(f"trailing dot or space is forbidden: {raw!r}")
        lower = seg.lower()
        if lower in _BLOCKED_NAMES:
            raise PathRejected(f"git control path is forbidden: {raw!r}")
        stem = seg.split(".", 1)[0].upper()
        if stem in _WINDOWS_RESERVED:
            raise PathRejected(f"Windows reserved name is forbidden: {raw!r}")
    return "/".join(parts)


def check_case_collision(path: str, existing_paths: Iterable[str]) -> None:
    """Reject `path` if another existing path matches it case-insensitively."""
    folded = path.casefold()
    for other in existing_paths:
        if other != path and other.casefold() == folded:
            raise PathRejected(f"path {path!r} collides by case with existing file {other!r}")


__all__ = ["PRUNED_DIRS", "PathRejected", "check_case_collision", "validate_sandbox_path"]
