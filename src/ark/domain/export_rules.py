"""Pure export path, count, and size rules (ARCHITECTURE §8.3, SEC-07)."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

from .values import ExportLimits

MAX_PATH_LEN = 200
MAX_SEGMENT_LEN = 100
MAX_VIOLATIONS = 50

_RESERVED_STEMS = (
    {"con", "prn", "aux", "nul", "conin$", "conout$"}
    | {f"com{i}" for i in range(10)}
    | {f"lpt{i}" for i in range(10)}
)
_FORBIDDEN_GIT_NAMES = {".git", ".gitmodules", ".gitattributes"}
_GIT_SHORT_RE = re.compile(r"^git~\d+$", re.IGNORECASE)
_SHORT_NAME_RE = re.compile(r"~\d+(?:\.|$)")
_WINDOWS_FORBIDDEN = set('<>"|?*')
_DRIVE_RE = re.compile(r"^[A-Za-z]:")


def _has_invalid_utf8(text: str) -> bool:
    return any(0xD800 <= ord(ch) <= 0xDFFF for ch in text)


def _has_forbidden_char(text: str) -> bool:
    for ch in text:
        if ord(ch) < 32 or ord(ch) == 127:
            return True
        if unicodedata.category(ch) in ("Cc", "Cf"):
            return True
    return False


def _strip_invisible(text: str) -> str:
    return "".join(
        ch
        for ch in text
        if ord(ch) >= 32 and ord(ch) != 127 and unicodedata.category(ch) not in ("Cc", "Cf")
    )


def validate_export_path(raw_name: str, *, is_dir: bool) -> tuple[str | None, list[str]]:
    """Validate one tar member path against §8.3 and Windows/Unicode rules.

    Returns `(normalized_relpath, violations)`. `normalized_relpath` is `None`
    when `violations` is non-empty or when a directory entry denotes root `.`.
    """
    if _has_invalid_utf8(raw_name):
        return None, [f"invalid UTF-8 in path: {raw_name!r}"]

    violations: list[str] = []
    if "\\" in raw_name:
        violations.append(f"backslash not allowed in path: {raw_name!r}")
    if any(ch in _WINDOWS_FORBIDDEN for ch in raw_name):
        violations.append(f"Windows-forbidden character in path: {raw_name!r}")
    if _has_forbidden_char(raw_name):
        violations.append(f"control or invisible character in path: {raw_name!r}")
    if raw_name.startswith("/") or _DRIVE_RE.match(raw_name):
        violations.append(f"absolute or drive path not allowed: {raw_name!r}")
    if ":" in raw_name:
        violations.append(f"colon or alternate data stream not allowed: {raw_name!r}")

    cleaned = raw_name
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    if is_dir:
        cleaned = cleaned.rstrip("/")
    if cleaned in ("", "."):
        if is_dir and not violations:
            return None, []
        violations.append(f"empty or root file path not allowed: {raw_name!r}")
        return None, violations

    if len(cleaned) > MAX_PATH_LEN:
        violations.append(f"path exceeds {MAX_PATH_LEN} characters: {cleaned!r}")

    parts = cleaned.split("/")
    for seg in parts:
        if not seg or seg in (".", ".."):
            violations.append(f"invalid path segment {seg!r} in {raw_name!r}")
            continue
        if len(seg) > MAX_SEGMENT_LEN:
            violations.append(f"segment exceeds {MAX_SEGMENT_LEN} characters: {seg!r}")
        if seg.endswith(".") or seg.endswith(" "):
            violations.append(f"trailing dot or space in segment {seg!r}")

        visible = _strip_invisible(seg).rstrip(". ")
        visible_nfkc = unicodedata.normalize("NFKC", visible).casefold()
        if visible_nfkc in _FORBIDDEN_GIT_NAMES or _GIT_SHORT_RE.fullmatch(visible_nfkc):
            violations.append(f"forbidden git path segment {seg!r}")
        if _SHORT_NAME_RE.search(visible_nfkc):
            violations.append(f"Windows short-name shape not allowed {seg!r}")

        stem = visible_nfkc.split(".", 1)[0].rstrip(". ")
        if stem in _RESERVED_STEMS:
            violations.append(f"reserved Windows device name {seg!r}")

    if violations:
        return None, violations
    return cleaned, []


@dataclass
class ExportTreeTracker:
    """Tracks paths, collisions across every folder level, counts, and byte limits."""

    limits: ExportLimits
    files: dict[str, bytes] = field(default_factory=lambda: dict[str, bytes]())
    dirs: set[str] = field(default_factory=lambda: set[str]())
    _level_names: dict[tuple[str, ...], dict[str, str]] = field(
        default_factory=lambda: dict[tuple[str, ...], dict[str, str]]()
    )
    total_bytes: int = 0

    def _check_levels(self, rel: str) -> list[str]:
        parts = rel.split("/")
        violations: list[str] = []
        folded_prefix: list[str] = []
        for seg in parts:
            parent_key = tuple(folded_prefix)
            folded = unicodedata.normalize("NFKC", seg).casefold()
            level = self._level_names.setdefault(parent_key, {})
            existing = level.get(folded)
            if existing is not None and existing != seg:
                violations.append(f"name collision after normalization: {seg!r} vs {existing!r}")
            else:
                level[folded] = seg
            folded_prefix.append(folded)
        return violations

    def add_dir(self, rel: str) -> list[str]:
        """Register a directory path and return any collision violations."""
        violations = self._check_levels(rel)
        if rel in self.files:
            violations.append(f"directory collides with file: {rel!r}")
        parts = rel.split("/")
        for i in range(1, len(parts)):
            anc = "/".join(parts[:i])
            if anc in self.files:
                violations.append(f"parent path is a file: {anc!r}")
            self.dirs.add(anc)
        self.dirs.add(rel)
        return violations

    def add_file(self, rel: str, data: bytes) -> list[str]:
        """Register a regular file and return any collision, count, or size violations."""
        violations = self._check_levels(rel)
        if rel in self.files:
            violations.append(f"duplicate file path: {rel!r}")
        if rel in self.dirs:
            violations.append(f"file collides with directory: {rel!r}")
        parts = rel.split("/")
        for i in range(1, len(parts)):
            anc = "/".join(parts[:i])
            if anc in self.files:
                violations.append(f"parent path is a file: {anc!r}")
            self.dirs.add(anc)

        self.files[rel] = data
        if len(self.files) > self.limits.max_files:
            violations.append(f"too many files: {len(self.files)} > {self.limits.max_files}")
        size = len(data)
        if size > self.limits.max_file_bytes:
            violations.append(
                f"file {rel!r} exceeds max_file_bytes ({size} > {self.limits.max_file_bytes})"
            )
        self.total_bytes += size
        if self.total_bytes > self.limits.max_total_bytes:
            violations.append(
                "total export exceeds max_total_bytes "
                f"({self.total_bytes} > {self.limits.max_total_bytes})"
            )
        return violations
