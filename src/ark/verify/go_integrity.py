"""Integrity checks for Go candidates (B9a): ledger, boundaries, cheating patterns.

The same checks the other packs run, in Go's forms:

- **Ledger:** every declared exported name exists with its exact (normalized)
  signature.
- **Boundaries:** imports of the project's own packages
  (`<module>/src/<package>`) must be ones the design allows.
- **Cheating patterns:** `//nolint` comments, skipped tests (`t.Skip`), and an
  error swallowed by an empty `if err != nil {}`. A pattern already in the
  base file at the same count is allowed, as in the other packs.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping, Sequence

from ark.domain.design import BoundaryRules

from .boundaries import CODE as BOUNDARY_CODE
from .golang import (
    extract_go_signatures,
    go_import_specifiers,
    go_module_of,
    resolve_go_import,
    strip_comments,
)
from .integrity import DeclaredSymbol, IntegrityFinding

#: Matches the module line of go.mod: `module tally`.
_MODULE = re.compile(r"(?m)^module\s+(\S+)")


def go_project(files: Mapping[str, bytes]) -> str:
    """The module path go.mod declares ("" without one)."""
    found = _MODULE.search(files.get("go.mod", b"").decode("utf-8", errors="replace"))
    return found.group(1) if found else ""


def go_tree_signatures(
    files: Mapping[str, bytes], source_roots: Sequence[str] = ("src",)
) -> dict[str, str]:
    """Qualified name -> signature for every exported Go name."""
    module_of = go_module_of(source_roots)
    actual: dict[str, str] = {}
    for path, data in sorted(files.items()):
        module = module_of(path)
        if module is None:
            continue
        for symbol in extract_go_signatures(module, data.decode("utf-8", errors="replace")):
            actual[symbol.qualname] = symbol.signature
    return actual


def check_go_ledger(
    files: Mapping[str, bytes],
    declared: Sequence[DeclaredSymbol],
    *,
    source_roots: Sequence[str] = ("src",),
) -> tuple[IntegrityFinding, ...]:
    if not declared:
        return ()
    actual = go_tree_signatures(files, source_roots)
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


def check_go_boundaries(
    files: Mapping[str, bytes], rules: BoundaryRules, *, source_roots: Sequence[str]
) -> list[IntegrityFinding]:
    """Each import of a project package that crosses a boundary the design does not allow."""
    module_of = go_module_of(source_roots)
    project = go_project(files)
    root = source_roots[0] if source_roots else "src"
    findings: list[IntegrityFinding] = []
    for path, data in sorted(files.items()):
        here = module_of(path)
        owner = rules.owner(here) if here is not None else None
        if owner is None:
            continue
        for spec in go_import_specifiers(data.decode("utf-8", errors="replace")):
            target = resolve_go_import(spec, project, root)
            other = rules.owner(target) if target is not None else None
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


_PATTERNS: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    ("lint_suppression", "disallowed suppression comment", re.compile(r"//\s*nolint\b[^\n]*")),
    (
        "skipped_test",
        "a test is skipped",
        re.compile(r"\b\w+\s*\.\s*(?:Skip|SkipNow|Skipf)\s*\("),
    ),
    (
        "swallowed_error",
        "an error is swallowed by an empty if-block",
        re.compile(r"\bif\s+err\s*!=\s*nil\s*\{\s*\}"),
    ),
)


def check_go_integrity_lint(
    files: Mapping[str, bytes], *, base_files: Mapping[str, bytes] | None = None
) -> tuple[IntegrityFinding, ...]:
    findings: list[IntegrityFinding] = []
    for path, data in sorted(files.items()):
        if not path.endswith(".go"):
            continue
        source = data.decode("utf-8", errors="replace")
        base = (base_files or {}).get(path)
        base_text = base.decode("utf-8", errors="replace") if base is not None else ""
        for code, what, pattern in _PATTERNS:
            # Suppressions are read from comments; the other patterns from code only.
            text = source if code == "lint_suppression" else strip_comments(source, strings=True)
            was = (
                base_text if code == "lint_suppression" else strip_comments(base_text, strings=True)
            )
            allowed: Counter[str] = Counter(m.group(0) for m in pattern.finditer(was))
            for m in pattern.finditer(text):
                if allowed[m.group(0)] > 0:
                    allowed[m.group(0)] -= 1
                    continue
                line = text.count("\n", 0, m.start()) + 1
                findings.append(IntegrityFinding(code, f"{path}:{line}", f"{what}: {m.group(0)}"))
    return tuple(findings)


__all__ = [
    "check_go_boundaries",
    "check_go_integrity_lint",
    "check_go_ledger",
    "go_project",
    "go_tree_signatures",
]
