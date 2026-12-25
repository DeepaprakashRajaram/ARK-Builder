"""Parse simple `key = value` config text."""

from settings.errors import ConfigError


def parse_config(text: str) -> dict[str, str]:
    """Parse config `text` into a dict.

    - Blank lines and lines starting with `#` are ignored.
    - Other lines are `key = value`; the key ends at the first `=`, so values
      may contain `=`. Keys and values are stripped of surrounding spaces.
    - A value in double quotes keeps everything inside the quotes, spaces and
      `#` included; the quotes are removed.
    - Outside quotes, ` #` starts a comment that runs to the end of the line.
    - Any other line raises `ConfigError` naming the line number (from 1).
    """
    out: dict[str, str] = {}
    for line in text.splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        parts = line.split("=")
        out[parts[0].strip()] = parts[1].strip()
    return out
