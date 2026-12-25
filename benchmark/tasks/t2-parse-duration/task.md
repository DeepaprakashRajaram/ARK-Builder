# Task: add `parse_duration` to `timekit.durations`

Change only `src/timekit/durations.py`.

The module already has:

- `UNITS: tuple[tuple[str, int], ...]`, which is `(("d", 86400), ("h", 3600), ("m", 60), ("s", 1))`
- `format_duration(seconds: int) -> str`, which turns `5400` into `"1h30m"` and `0` into `"0s"`

Add `parse_duration(text: str) -> int`, which returns the number of seconds:

- The text is one or more parts, each written as digits followed by a unit: `d`, `h`, `m` or `s`.
- Units must appear in that order, and each at most once. For example, `"1d2h"` and `"45s"` are valid, but `"30m1h"` and `"1h1h"` are not.
- A part's number may be larger than the next unit (`"90m"` is 5400). Leading zeros are allowed.
- No spaces, signs, decimals or upper-case units are allowed. Any invalid text, including `""`, raises `ValueError`.
- `parse_duration(format_duration(n)) == n` for every `n >= 0`.

Do not change `format_duration` or `UNITS`.
