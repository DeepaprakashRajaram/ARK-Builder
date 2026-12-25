# Task: add `slugify` to `textkit.strings`

Change only `src/textkit/strings.py`.

Add `slugify(title: str, max_len: int = 50) -> str`, which turns a title into a URL slug:

1. Decompose accented characters (Unicode NFKD) and drop the combining marks, so `é` becomes `e`. Then drop any character that is still not ASCII.
2. Convert to lower case.
3. Replace every run of characters other than `a-z` and `0-9` with a single `-`.
4. Remove `-` from both ends.
5. If the result is longer than `max_len`, cut it to `max_len` characters and remove any `-` left at the end.

An empty or all-punctuation title gives `""`. If `max_len` is less than 1, raise `ValueError`.

Examples: `"Hello, World!"` → `"hello-world"`; `"  Crème Brûlée  "` → `"creme-brulee"`; `"C++ & Python 3.12"` → `"c-python-3-12"`.

Do not change the existing functions.
