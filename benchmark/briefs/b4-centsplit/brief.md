# Brief: centsplit

Kind: library · Language: Python 3.10+ · Packages: standard library only

I split shared bills and want a small library that handles money in whole cents, so amounts never drift through rounding.

## Package

`centsplit`, in `src/centsplit/`. Public API:

```python
to_cents(amount: str) -> int
format_cents(cents: int, symbol: str = "$") -> str
allocate(total_cents: int, ratios: Sequence[int | float]) -> list[int]
split_evenly(total_cents: int, parts: int) -> list[int]
```

## to_cents

- Accepts an optional `+` or `-` sign, then digits, then optionally a `.` and **one or two** digits. Leading zeros are allowed.
- The whole-number part may be grouped with commas: the first group has one to three digits and every later group exactly three (`1,234,567.89`). The leading-zero rule applies here too, so `0,123.45` is 12345 cents.
- `"12.3"` is 1230 cents and `"-0.5"` is -50.
- Anything else raises `ValueError`, including surrounding spaces, `"1."`, `".5"`, `"1.005"`, `"1,23"` and exponents. A non-string raises `TypeError`.

## format_cents

- Always two decimals, with commas between thousands: `-123456` gives `-$1,234.56`, and `5` gives `$0.05`. The minus sign goes before the symbol.
- `symbol` may be any text, including empty.
- A non-integer, including `bool` and `float`, raises `TypeError`.

## allocate

Split `total_cents` in proportion to `ratios`, so the parts **always add up to exactly the total**:

1. Give each part the whole cents of its exact share, rounded down.
2. Give the cents left over, one each, to the parts with the largest fractional remainders. If remainders are equal, the earlier part comes first.
3. A negative total is split as its absolute value, and then every part is negated.

- Shares are computed exactly. Float ratios are used at their exact binary value, without rounding in between.
- A ratio of zero gives zero.
- Raises `ValueError` if `ratios` is empty, any ratio is negative or not finite, or all ratios are zero. Raises `TypeError` if `total_cents` is not an `int` (a `bool` counts as not an int).

`split_evenly(total, parts)` is `allocate(total, [1] * parts)`. If `parts` is less than 1, it raises `ValueError`.

## Acceptance criteria

1. Parsing and formatting follow the rules above exactly.
2. Allocations always add up to the total and follow the largest-remainder rule with its tie-break.
3. Every invalid input raises the stated error.
