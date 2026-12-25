"""Integrity checks for Rust candidates (B9b): ledger, boundaries, cheating patterns.

- **Ledger:** every declared public item exists with its exact (normalized) signature.
- **Boundaries:** `crate::<module>` and `<crate>::<module>` paths between the
  design's modules must be ones the design allows.
- **Cheating patterns:** `#[ignore]` tests, `#[allow(...)]` and `#![allow(...)]`
  attributes that silence lints, and an error dropped with `let _ =`. A pattern
  already in the base file at the same count is allowed, as in the other packs.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping, Sequence

from ark.domain.design import BoundaryRules

from .boundaries import CODE as BOUNDARY_CODE
from .integrity import DeclaredSymbol, IntegrityFinding
from .rust import extract_rust_signatures, rust_module_of, rust_use_paths, strip_comments

_PACKAGE_NAME = re.compile(r'(?ms)^\[package\][^\[]*?^name\s*=\s*"([^"]+)"')


def rust_crate(files: Mapping[str, bytes]) -> str:
    """The crate name Cargo.toml gives, as code writes it (`-` is `_`); "" without one."""
    found = _PACKAGE_NAME.search(files.get("Cargo.toml", b"").decode("utf-8", errors="replace"))
    return found.group(1).replace("-", "_") if found else ""


def rust_tree_signatures(
    files: Mapping[str, bytes], source_roots: Sequence[str] = ("src",)
) -> dict[str, str]:
    module_of = rust_module_of(source_roots)
    actual: dict[str, str] = {}
    for path, data in sorted(files.items()):
        module = module_of(path)
        if module is None:
            continue
        for symbol in extract_rust_signatures(module, data.decode("utf-8", errors="replace")):
            actual[symbol.qualname] = symbol.signature
    return actual


def check_rust_ledger(
    files: Mapping[str, bytes],
    declared: Sequence[DeclaredSymbol],
    *,
    source_roots: Sequence[str] = ("src",),
) -> tuple[IntegrityFinding, ...]:
    if not declared:
        return ()
    actual = rust_tree_signatures(files, source_roots)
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


def _module_named(path: str, modules: Sequence[str]) -> str | None:
    """The longest design module a use path names (`books.core.Shelf` is `books.core`)."""
    best: str | None = None
    for m in modules:
        if (path == m or path.startswith(m + ".")) and (best is None or len(m) > len(best)):
            best = m
    return best


def check_rust_boundaries(
    files: Mapping[str, bytes], rules: BoundaryRules, *, source_roots: Sequence[str]
) -> list[IntegrityFinding]:
    module_of = rust_module_of(source_roots)
    crate = rust_crate(files)
    packages = [m.package for m in rules.modules]
    findings: list[IntegrityFinding] = []
    for path, data in sorted(files.items()):
        here = module_of(path)
        owner = rules.owner(here) if here is not None else None
        if owner is None:
            continue
        for used in rust_use_paths(data.decode("utf-8", errors="replace"), crate or "crate"):
            target = _module_named(used, packages)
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
    ("lint_suppression", "a lint is silenced", re.compile(r"#!?\[\s*allow\s*\([^)]*\)\s*\]")),
    ("skipped_test", "a test is ignored", re.compile(r"#\[\s*ignore\b[^\]]*\]")),
    ("swallowed_error", "a result is dropped with `let _ =`", re.compile(r"\blet\s+_\s*=")),
)


def check_rust_integrity_lint(
    files: Mapping[str, bytes], *, base_files: Mapping[str, bytes] | None = None
) -> tuple[IntegrityFinding, ...]:
    findings: list[IntegrityFinding] = []
    for path, data in sorted(files.items()):
        if not path.endswith(".rs"):
            continue
        text = strip_comments(data.decode("utf-8", errors="replace"), strings=True)
        base = (base_files or {}).get(path)
        was = strip_comments(base.decode("utf-8", errors="replace"), strings=True) if base else ""
        for code, what, pattern in _PATTERNS:
            allowed: Counter[str] = Counter(m.group(0) for m in pattern.finditer(was))
            for m in pattern.finditer(text):
                if allowed[m.group(0)] > 0:
                    allowed[m.group(0)] -= 1
                    continue
                line = text.count("\n", 0, m.start()) + 1
                findings.append(IntegrityFinding(code, f"{path}:{line}", f"{what}: {m.group(0)}"))
    return tuple(findings)


__all__ = [
    "check_rust_boundaries",
    "check_rust_integrity_lint",
    "check_rust_ledger",
    "rust_crate",
    "rust_tree_signatures",
]
