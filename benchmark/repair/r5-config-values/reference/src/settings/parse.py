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
    for number, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        key, sep, rest = line.partition("=")
        if not sep:
            raise ConfigError(f"line {number}: expected key = value")
        value = rest.strip()
        if value.startswith('"'):
            end = value.find('"', 1)
            if end == -1:
                raise ConfigError(f"line {number}: unclosed quote")
            value = value[1:end]
        else:
            cut = value.find(" #")
            if cut != -1:
                value = value[:cut].rstrip()
        out[key.strip()] = value
    return out
