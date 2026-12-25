"""Integrity checks for TypeScript candidates (B4): ledger, boundaries, cheating patterns.

The same checks the Python pack runs, with TypeScript's forms:
- **Ledger:** every declared export exists with its exact (normalized)
  signature, re-exports from index files included.
- **Boundaries:** relative imports between the design's modules must be
  ones the design allows.
- **Cheating patterns:** `@ts-ignore`, `@ts-expect-error` and `@ts-nocheck`,
  `biome-ignore` and `eslint-disable` comments; skipped or todo tests;
  empty `catch` blocks. A suppression already in the base file at the same
  count is allowed, as in Python.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping, Sequence

from ark.domain.design import BoundaryRules

from .boundaries import CODE as BOUNDARY_CODE
from .integrity import DeclaredSymbol, IntegrityFinding
from .typescript import (
    extract_ts_signatures,
    resolve_ts_module,
    resolve_ts_reexports,
    strip_comments,
    ts_comments,
    ts_import_specifiers,
    ts_module_of,
)


def ts_tree_signatures(
    files: Mapping[str, bytes], source_roots: Sequence[str] = ("src",)
) -> dict[str, str]:
    """Qualified name -> signature for every exported TypeScript name, re-exports included."""
    module_of = ts_module_of(source_roots)
    actual: dict[str, str] = {}
    sources: dict[str, tuple[str, bool]] = {}
    for path, data in sorted(files.items()):
        module = module_of(path)
        if module is None:
            continue
        text = data.decode("utf-8", errors="replace")
        sources[module] = (text, path.rsplit("/", 1)[-1].startswith("index."))
        for symbol in extract_ts_signatures(module, text):
            actual[symbol.qualname] = symbol.signature
    actual.update(resolve_ts_reexports(sources, actual))
    return actual


def check_ts_ledger(
    files: Mapping[str, bytes],
    declared: Sequence[DeclaredSymbol],
    *,
    source_roots: Sequence[str] = ("src",),
) -> tuple[IntegrityFinding, ...]:
    if not declared:
        return ()
    actual = ts_tree_signatures(files, source_roots)
    findings: list[IntegrityFinding] = []
    for decl in declared:
        got = actual.get(decl.qualname)
        if got is None:
            findings.append(
                IntegrityFinding(
                    "ledger_missing", decl.qualname, f"declared symbol missing: {decl.signature}"
                )
            )
        elif got != decl.signature:
            findings.append(
                IntegrityFinding(
                    "ledger_signature_mismatch",
                    decl.qualname,
                    f"expected {decl.signature!r}, got {got!r}",
                )
            )
    return tuple(findings)


def check_ts_boundaries(
    files: Mapping[str, bytes], rules: BoundaryRules, *, source_roots: Sequence[str]
) -> list[IntegrityFinding]:
    """Each relative import that crosses a boundary the design does not allow."""
    module_of = ts_module_of(source_roots)
    findings: list[IntegrityFinding] = []
    for path, data in sorted(files.items()):
        here = module_of(path)
        if here is None:
            continue
        owner = rules.owner(here)
        if owner is None:
            continue
        importer = f"{here}.index" if path.rsplit("/", 1)[-1].startswith("index.") else here
        text = data.decode("utf-8", errors="replace")
        for spec in ts_import_specifiers(text):
            target = resolve_ts_module(spec, importer)
            if target is None:
                continue
            other = rules.owner(target)
            if other is None or other.name == owner.name or other.name in owner.may_import:
                continue
            allowed = ", ".join(owner.may_import) or "no other module"
            findings.append(
                IntegrityFinding(
                    BOUNDARY_CODE,
                    path,
                    f"module {owner.name!r} imports {target!r} from module {other.name!r}; "
                    f"the approved design allows {allowed}",
                )
            )
    return findings


_SUPPRESSION = re.compile(
    r"(@ts-ignore|@ts-expect-error|@ts-nocheck|biome-ignore[^\n]*|eslint-disable[^\n]*)"
)
_FILE_LEVEL = ("@ts-nocheck", "biome-ignore-all", "eslint-disable ", "eslint-disable\n")
_SKIPPED = re.compile(
    r"\b(?:test|it|describe|suite)\s*\.\s*(skip|todo|only)\s*\(|"
    r"\{\s*(?:skip|todo)\s*:\s*(?!false\b)|\bt\s*\.\s*(skip|todo)\s*\("
)
_EMPTY_CATCH = re.compile(r"\bcatch\s*(?:\([^)]*\))?\s*\{\s*\}")


def check_ts_integrity_lint(
    files: Mapping[str, bytes], *, base_files: Mapping[str, bytes] | None = None
) -> tuple[IntegrityFinding, ...]:
    findings: list[IntegrityFinding] = []
    for path, data in sorted(files.items()):
        if not path.endswith((".ts", ".mts", ".tsx")):
            continue
        source = data.decode("utf-8", errors="replace")
        base = (base_files or {}).get(path)
        allowed: Counter[str] = Counter()
        if base is not None:
            base_text = base.decode("utf-8", errors="replace")
            allowed = Counter(
                s.group(1).strip()
                for _, c in ts_comments(base_text)
                for s in _SUPPRESSION.finditer(c)
            )
        for line, comment in ts_comments(source):
            for s in _SUPPRESSION.finditer(comment):
                text = s.group(1).strip()
                file_level = any(text.startswith(f.strip()) for f in _FILE_LEVEL) and (
                    "next-line" not in text
                )
                if not file_level and allowed[text] > 0:
                    allowed[text] -= 1
                    continue
                kind = "file_level_suppression" if file_level else "lint_suppression"
                findings.append(
                    IntegrityFinding(kind, path, f"disallowed suppression comment: {text}", line)
                )
        code = strip_comments(source, strings=True)  # code only, never what a string says
        for m in _SKIPPED.finditer(code):
            findings.append(
                IntegrityFinding(
                    "skipped_test",
                    path,
                    "tests must run: skip, todo and only are not allowed",
                    code.count("\n", 0, m.start()) + 1,
                )
            )
        for m in _EMPTY_CATCH.finditer(code):
            findings.append(
                IntegrityFinding(
                    "swallowed_error",
                    path,
                    "an empty catch block hides the error",
                    code.count("\n", 0, m.start()) + 1,
                )
            )
    return tuple(findings)


__all__ = [
    "check_ts_boundaries",
    "check_ts_integrity_lint",
    "check_ts_ledger",
    "ts_tree_signatures",
]
