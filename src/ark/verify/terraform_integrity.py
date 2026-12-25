"""Integrity checks for Terraform candidates (B9d): ledger, module sources, refused patterns.

- **Ledger:** every declared variable and output exists with its exact signature.
- **Module sources:** a `module` block's `source` must be a local folder of a
  design module this module may use. Registry, Git and URL sources are refused:
  nothing is downloaded, and an outside module is code no one reviewed.
- **Refused patterns** (code and tests): `local-exec` and `remote-exec`
  provisioners and the `external` data source (they run programs), credentials
  written in the code (`.tf` files), and `override_module` in a test (it replaces
  the module under test, so the test checks nothing). A pattern already in the
  base file at the same count is allowed, as in the other packs.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping, Sequence

from ark.domain.design import BoundaryRules

from .boundaries import CODE as BOUNDARY_CODE
from .integrity import DeclaredSymbol, IntegrityFinding
from .terraform import (
    extract_tofu_signatures,
    module_sources,
    resolve_source,
    strip_comments,
    tofu_module_of,
)

_TOFU_FILES = (".tf", ".tftest.hcl")


def tofu_tree_signatures(
    files: Mapping[str, bytes], source_roots: Sequence[str] = ("src",)
) -> dict[str, str]:
    module_of = tofu_module_of(source_roots)
    actual: dict[str, str] = {}
    for path, data in sorted(files.items()):
        module = module_of(path)
        if module is None:
            continue
        for symbol in extract_tofu_signatures(module, data.decode("utf-8", errors="replace")):
            actual[symbol.qualname] = symbol.signature
    return actual


def check_tofu_ledger(
    files: Mapping[str, bytes],
    declared: Sequence[DeclaredSymbol],
    *,
    source_roots: Sequence[str] = ("src",),
) -> tuple[IntegrityFinding, ...]:
    if not declared:
        return ()
    actual = tofu_tree_signatures(files, source_roots)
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


def check_tofu_boundaries(
    files: Mapping[str, bytes], rules: BoundaryRules, *, source_roots: Sequence[str]
) -> list[IntegrityFinding]:
    module_of = tofu_module_of(source_roots)
    findings: list[IntegrityFinding] = []
    for path, data in sorted(files.items()):
        here = module_of(path)
        owner = rules.owner(here) if here is not None else None
        if owner is None:
            continue
        for source, line in module_sources(data.decode("utf-8", errors="replace")):
            target = resolve_source(path, source, source_roots)
            other = rules.owner(target) if target is not None else None
            if other is None:
                findings.append(
                    IntegrityFinding(
                        BOUNDARY_CODE,
                        f"{path}:{line}",
                        f"module source {source!r} is not a design module's folder: use a "
                        "local path like `../network` (registry, Git and URL sources are "
                        "refused)",
                    )
                )
                continue
            if other.name == owner.name or other.name in owner.may_import:
                continue
            allowed = ", ".join(owner.may_import) or "no other module"
            findings.append(
                IntegrityFinding(
                    BOUNDARY_CODE,
                    f"{path}:{line}",
                    f"module {owner.name!r} uses {target!r} from module {other.name!r}; "
                    f"the approved design allows {allowed}",
                )
            )
    return findings


_PATTERNS: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    (
        "runs_programs",
        "a provisioner runs commands",
        re.compile(r'\bprovisioner\s+"(?:local|remote)-exec"'),
    ),
    (
        "runs_programs",
        "the external data source runs a program",
        re.compile(r'\bdata\s+"external"'),
    ),
    (
        "credentials_in_code",
        "a credential is written in the code (pass it in a variable)",
        re.compile(
            r'(?m)^\s*(?:access_key|secret_key|token|password|client_secret)\s*=\s*"(?!\s*")'
        ),
    ),
    (
        "module_overridden",
        "a test replaces a module with fake outputs",
        re.compile(r"\boverride_module\s*\{"),
    ),
)


def check_tofu_integrity_lint(
    files: Mapping[str, bytes], *, base_files: Mapping[str, bytes] | None = None
) -> tuple[IntegrityFinding, ...]:
    findings: list[IntegrityFinding] = []
    for path, data in sorted(files.items()):
        if not path.endswith(_TOFU_FILES):
            continue
        # Comments are blanked; string contents stay, as a credential is one.
        text = strip_comments(data.decode("utf-8", errors="replace"))
        base = (base_files or {}).get(path)
        was = strip_comments(base.decode("utf-8", errors="replace")) if base else ""
        for code, what, pattern in _PATTERNS:
            if code == "credentials_in_code" and not path.endswith(".tf"):
                continue  # a test passes fake values to the module's variables
            allowed: Counter[str] = Counter(m.group(0) for m in pattern.finditer(was))
            for m in pattern.finditer(text):
                if allowed[m.group(0)] > 0:
                    allowed[m.group(0)] -= 1
                    continue
                line = text.count("\n", 0, m.start()) + 1
                findings.append(
                    IntegrityFinding(code, f"{path}:{line}", f"{what}: {m.group(0).strip()}")
                )
    return tuple(findings)


__all__ = [
    "check_tofu_boundaries",
    "check_tofu_integrity_lint",
    "check_tofu_ledger",
    "tofu_tree_signatures",
]
