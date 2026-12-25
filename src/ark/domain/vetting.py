"""Vetting the packages a design chooses, in code (S4.3 baseline plan, step 2).

Pure functions. `app` reads the facts (PyPI and OSV, through the
`PackageIndex` port) and the rules (the stack pack's `[vetting]` table); this
module only judges them, so a design cannot reach the direction gate with an
abandoned, vulnerable, yanked or incompatible package, a package name PyPI does
not know, or a standard-library module the target Python has removed, unless
the problem is shown there.

- A flag blocks: the design session gets it back as a problem to fix.
- A stale, vulnerable or yanked package the design accepts with a reason
  (`accepted_risks`) is shown at the gate as a warning instead.
- An unknown name, an incompatible `requires_python` or a removed module
  cannot be accepted: the code would not install or run.
- Facts that could not be read (no network) are shown at the gate; the
  install step (S3.3) still fails closed later.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum


@dataclass(frozen=True)
class PackageFacts:
    """What the package index says about one package, read on one day."""

    name: str
    found: bool
    latest: str = ""
    last_release: date | None = None  # the newest upload of any version
    yanked: bool = False  # the latest release is yanked
    requires_python: str = ""
    licence: str = ""
    vulns: tuple[str, ...] = ()  # OSV ids for the latest version
    error: str = ""  # set when the facts could not be read
    #: B4b, npm: the version the facts are about (the resolved one when asked for),
    #: its deprecation message, and whether it has an install script.
    version: str = ""
    deprecated: str = ""
    install_script: bool = False


@dataclass(frozen=True)
class VettingRules:
    """A stack pack's vetting data (NFR-11: rules are pack data, not code)."""

    target_python: tuple[int, int] | None
    stale_after_months: int = 24
    #: Standard-library module -> the Python version that removed it, e.g. "3.13".
    removed_modules: Mapping[str, str] = field(default_factory=lambda: {})
    #: B4b: the registry the facts come from, as the user reads it ("PyPI" or "npm").
    registry: str = "PyPI"

    def removed_for_target(self) -> dict[str, str]:
        out: dict[str, str] = {}
        if self.target_python is None:
            return out
        for module, version in self.removed_modules.items():
            parsed = parse_version(version)
            if parsed is not None and parsed[:2] <= self.target_python:
                out[module] = version
        return out


class FlagKind(StrEnum):
    UNKNOWN = "unknown"  # PyPI has no such package
    STALE = "stale"
    VULNERABLE = "vulnerable"
    YANKED = "yanked"
    PYTHON = "python"  # requires_python excludes the target Python
    REMOVED_MODULE = "removed_module"
    UNVETTED = "unvetted"  # the facts could not be read
    DEPRECATED = "deprecated"  # B4b: npm marks the version deprecated
    INSTALL_SCRIPT = "install_script"  # B4b: it has an install script ARK never runs


ACCEPTABLE = frozenset(
    {
        FlagKind.STALE,
        FlagKind.VULNERABLE,
        FlagKind.YANKED,
        FlagKind.DEPRECATED,
        FlagKind.INSTALL_SCRIPT,
    }
)


@dataclass(frozen=True)
class Flag:
    kind: FlagKind
    subject: str  # the package or module
    detail: str
    accepted: str = ""  # the design's reason, when it accepts this risk

    @property
    def blocks(self) -> bool:
        return self.kind is not FlagKind.UNVETTED and not self.accepted

    def problem(self) -> str:
        hint = (
            " Choose another, or keep it and give the reason in `accepted_risks`."
            if self.kind in ACCEPTABLE
            else " Choose another."
        )
        return f"package check: {self.subject}: {self.detail}.{hint}"

    def warning(self) -> str:
        reason = f" Accepted by the design: {self.accepted}" if self.accepted else ""
        return f"{self.subject}: {self.detail}.{reason}"


# ------------------------------------------------------------------ versions

_VERSION = re.compile(r"^\s*(\d+(?:\.\d+)*)\s*$")
_CLAUSE = re.compile(r"^\s*(~=|===|==|!=|<=|>=|<|>)\s*(\d+(?:\.\d+)*)(\.\*)?\s*$")


def parse_version(text: str) -> tuple[int, ...] | None:
    match = _VERSION.match(text)
    return tuple(int(p) for p in match.group(1).split(".")) if match else None


def _pad(v: tuple[int, ...], n: int) -> tuple[int, ...]:
    return v + (0,) * (n - len(v))


def python_allowed(requires_python: str, target: tuple[int, int]) -> bool | None:
    """Whether `requires_python` (PEP 440 specifiers) admits the target, e.g. 3.13.

    None if the text cannot be read; ARK records it and does not guess.
    """
    if not requires_python.strip():
        return True
    for clause in requires_python.split(","):
        if not clause.strip():
            continue
        match = _CLAUSE.match(clause)
        if match is None:
            return None
        op, raw, wildcard = match.group(1), match.group(2), match.group(3)
        bound = tuple(int(p) for p in raw.split("."))
        if wildcard:
            prefix = _pad(target, len(bound))[: len(bound)] == bound
            if (op == "==" and not prefix) or (op == "!=" and prefix):
                return False
            if op not in ("==", "!="):
                return None
            continue
        n = max(len(bound), len(target), 3)
        t, b = _pad(target, n), _pad(bound, n)
        ok = {
            ">=": t >= b,
            ">": t > b,
            "<=": t <= b,
            "<": t < b,
            "==": t == b,
            "===": t == b,
            "!=": t != b,
            # ~=X.Y means >= X.Y and the same X; ~=X.Y.Z means >= X.Y.Z and the same X.Y.
            "~=": t >= b and _pad(target, n)[: len(bound) - 1] == bound[:-1],
        }[op]
        if not ok:
            return False
    return True


def months_between(earlier: date, later: date) -> int:
    months = (later.year - earlier.year) * 12 + later.month - earlier.month
    return months - 1 if later.day < earlier.day else months


# ------------------------------------------------------------------ removed modules


def removed_module_uses(
    removed: Mapping[str, str],
    *,
    packages: Sequence[str],
    code: Sequence[str],
    prose: Sequence[str],
) -> tuple[Flag, ...]:
    """Removed standard-library modules the design would use.

    - `packages`: the chosen option's package names: any match counts.
    - `code`: interfaces, which are code: any mention as a word counts.
    - `prose`: summaries and descriptions: only `import m`, `from m` or
      `m.attr` counts, so "instead of the removed imghdr" is not a use.
    """
    flags: list[Flag] = []
    for module, version in sorted(removed.items()):
        word = re.compile(rf"(?<![\w.]){re.escape(module)}(?![\w])")
        use = re.compile(
            rf"(?:\bimport\s+{re.escape(module)}\b|\bfrom\s+{re.escape(module)}\b"
            rf"|(?<![\w.]){re.escape(module)}\.[A-Za-z_])"
        )
        if (
            any(p.strip().lower() == module for p in packages)
            or any(word.search(t) for t in code)
            or any(use.search(t) for t in prose)
        ):
            flags.append(
                Flag(
                    FlagKind.REMOVED_MODULE,
                    module,
                    f"removed from the standard library in Python {version}",
                )
            )
    return tuple(flags)


# ------------------------------------------------------------------ packages


def vet_packages(
    names: Sequence[str],
    facts: Mapping[str, PackageFacts],
    rules: VettingRules,
    *,
    today: date,
    accepted: Mapping[str, str],
) -> tuple[Flag, ...]:
    """Flags for the chosen packages, from facts read through the package index."""
    flags: list[Flag] = []
    accepted_lower = {k.strip().lower(): v for k, v in accepted.items()}
    target = ".".join(str(p) for p in rules.target_python or ())
    for name in names:
        f = facts.get(name)
        if f is None or f.error:
            reason = f.error if f is not None else "not checked"
            flags.append(Flag(FlagKind.UNVETTED, name, f"could not be checked ({reason})"))
            continue
        if not f.found:
            flags.append(
                Flag(FlagKind.UNKNOWN, name, f"{rules.registry} has no package with this name")
            )
            continue
        why = accepted_lower.get(name.strip().lower(), "")
        if f.last_release is not None:
            age = months_between(f.last_release, today)
            if age > rules.stale_after_months:
                flags.append(
                    Flag(
                        FlagKind.STALE,
                        name,
                        f"last release {f.last_release.isoformat()}, {age} months ago",
                        why,
                    )
                )
        if f.vulns:
            flags.append(
                Flag(
                    FlagKind.VULNERABLE,
                    name,
                    f"{f.version or f.latest} has known vulnerabilities: {', '.join(f.vulns[:8])}",
                    why,
                )
            )
        if f.deprecated:
            flags.append(
                Flag(
                    FlagKind.DEPRECATED,
                    name,
                    f"{f.version or f.latest} is deprecated: {f.deprecated[:200]}",
                    why,
                )
            )
        if f.install_script:
            flags.append(
                Flag(
                    FlagKind.INSTALL_SCRIPT,
                    name,
                    f"{f.version or f.latest} has an install script, which ARK never runs, "
                    "so it may not work",
                    why,
                )
            )
        if f.yanked:
            flags.append(
                Flag(FlagKind.YANKED, name, f"the latest release {f.latest} is yanked", why)
            )
        if (
            rules.target_python is not None
            and python_allowed(f.requires_python, rules.target_python) is False
        ):
            flags.append(
                Flag(
                    FlagKind.PYTHON,
                    name,
                    f"requires Python {f.requires_python!r}, the project targets {target}",
                )
            )
    return tuple(flags)


__all__ = [
    "ACCEPTABLE",
    "Flag",
    "FlagKind",
    "PackageFacts",
    "VettingRules",
    "months_between",
    "parse_version",
    "python_allowed",
    "removed_module_uses",
    "vet_packages",
]
