---
name: python-cli-argparse
description: How to build a small, testable Python command-line tool with argparse from the standard library, with clear exit codes and errors.
---

# Python CLI tools with argparse

ARK builds command-line tools with the standard library only. A good CLI is a thin layer: it parses arguments, calls plain functions, prints results and returns an exit code. All real logic lives in functions tests can call directly.

## Shape

```python
from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="wordfreq", description="Count words in a file.")
    parser.add_argument("path", help="file to read")
    parser.add_argument("--top", type=int, default=10, help="how many words to show")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        counts = count_words(read_text(args.path))
    except FileNotFoundError:
        print(f"error: {args.path}: no such file", file=sys.stderr)
        return 1
    for word, n in counts[: args.top]:
        print(f"{word}\t{n}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
```

## Rules

- **`main(argv)` takes its arguments** and returns an int, so tests call `main(["file.txt", "--top", "3"])` and check the return value and `capsys` output. Never read `sys.argv` elsewhere.
- **Exit codes:** `0` success, `1` a runtime failure (missing file, bad data), `2` a usage error (argparse already exits with 2 for bad arguments).
- **Errors go to stderr** as one line starting with `error:`, results to stdout. Never print a traceback for an expected error.
- **Validate at the edge:** use `type=int`, `choices=[...]` and `required=True` in argparse; check value ranges right after parsing and call `parser.error("...")` for bad combinations.
- **Subcommands** use `add_subparsers(dest="command", required=True)`, one function per subcommand.
- **Entry point:** add it to `pyproject.toml` under `[project.scripts]` only if the task's write-set includes that file.
- **Logic stays out of `main`:** parsing, computing and formatting are separate functions with typed signatures.
- **No third-party CLI packages** (click, typer, rich) unless the approved plan names them.
