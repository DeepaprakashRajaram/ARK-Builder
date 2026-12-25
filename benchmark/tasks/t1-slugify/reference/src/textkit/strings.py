"""String helpers."""

from __future__ import annotations

import re
import unicodedata

_NON_ALNUM = re.compile(r"[^a-z0-9]+")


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


def slugify(title: str, max_len: int = 50) -> str:
    """Turn a title into a lower-case ASCII slug of at most `max_len` characters."""
    if max_len < 1:
        raise ValueError("max_len must be 1 or more")
    decomposed = unicodedata.normalize("NFKD", title)
    ascii_text = "".join(c for c in decomposed if not unicodedata.combining(c))
    ascii_text = ascii_text.encode("ascii", "ignore").decode("ascii").lower()
    slug = _NON_ALNUM.sub("-", ascii_text).strip("-")
    return slug[:max_len].rstrip("-")
