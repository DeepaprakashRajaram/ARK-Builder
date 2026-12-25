"""String helpers."""

from __future__ import annotations


def normalize_space(text: str) -> str:
    """Collapse runs of whitespace to one space and strip both ends."""
    return " ".join(text.split())


def truncate(text: str, width: int, suffix: str = "...") -> str:
    """Shorten text to at most `width` characters, ending with `suffix` if cut."""
    if width < 1:
        raise ValueError("width must be 1 or more")
    if len(text) <= width:
        return text
    keep = max(width - len(suffix), 0)
    return (text[:keep] + suffix)[:width]
