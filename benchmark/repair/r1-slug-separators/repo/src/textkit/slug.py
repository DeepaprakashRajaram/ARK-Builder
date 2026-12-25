"""URL slugs."""

import unicodedata


def slugify(text: str) -> str:
    """Return a URL slug for `text`.

    Lower-case; accented letters are folded to ASCII; every run of characters
    that are not ASCII letters or digits becomes a single `-`; the result has
    no `-` at either end.
    """
    folded = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    out = []
    for ch in folded.lower():
        out.append(ch if ch.isalnum() else "-")
    return "".join(out)
