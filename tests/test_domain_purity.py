"""`domain` stays pure: no I/O-capable imports and no other ARK module (ADR-001)."""

from __future__ import annotations

import ast
from pathlib import Path

DOMAIN = Path(__file__).resolve().parents[1] / "src" / "ark" / "domain"

# Standard-library modules the domain may use. Anything else, including os,
# pathlib, subprocess, socket, sqlite3, time and every third-party package, fails.
ALLOWED = {
    "re",
    "__future__",
    "collections",
    "dataclasses",
    "datetime",
    "difflib",
    "enum",
    "hashlib",
    "ipaddress",
    "json",
    "types",
    "typing",
    "unicodedata",
}
# Allowed by full name only: `urllib.parse` parses text, `urllib.request` does I/O.
ALLOWED_EXACT = {"urllib.parse"}
FORBIDDEN_CALLS = {"open", "print", "input", "exec", "eval", "__import__"}


def _modules() -> list[Path]:
    files = sorted(DOMAIN.glob("*.py"))
    assert files, "domain package not found"
    return files


def test_domain_imports_only_allowed_stdlib_and_itself() -> None:
    problems: list[str] = []
    for path in _modules():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                if node.level == 1:
                    continue  # `from .x import y`: stays inside domain
                if node.level > 1:
                    problems.append(f"{path.name}:{node.lineno} relative import leaves domain")
                    continue
                names = [node.module or ""]
            elif isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            else:
                continue
            for name in names:
                if name not in ALLOWED_EXACT and name.split(".")[0] not in ALLOWED:
                    problems.append(f"{path.name}:{node.lineno} imports {name}")
    assert problems == []


def test_domain_calls_no_io_builtins() -> None:
    problems: list[str] = []
    for path in _modules():
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id in FORBIDDEN_CALLS
            ):
                problems.append(f"{path.name}:{node.lineno} calls {node.func.id}()")
    assert problems == []
