"""Escaping for every piece of text the dashboard shows (SEC-09, SEC-20)."""

from __future__ import annotations

import html
import unicodedata

# Control (C0 and C1), format (direction overrides, zero-width) and line or
# paragraph separators: shown as markers, never passed through.
_SHOWN = frozenset({"Cc", "Cf", "Zl", "Zp"})


def safe_text(value: object) -> str:
    """Escape HTML and show control and direction characters visibly (SEC-09, SEC-20).

    Text from models, programs and web pages can hold terminal escapes,
    right-to-left overrides or zero-width characters that change how it
    looks. Each becomes a visible `[U+XXXX]` marker, so what the user reads is
    what was stored.
    """
    out: list[str] = []
    for ch in str(value):
        if ch not in ("\n", "\t") and unicodedata.category(ch) in _SHOWN:
            out.append(f"[U+{ord(ch):04X}]")
        else:
            out.append(ch)
    return html.escape("".join(out), quote=True)
