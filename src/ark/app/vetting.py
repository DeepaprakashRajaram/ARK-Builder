"""ARK vets the packages a design chooses, before the direction gate (S4.3, step 2).

Facts come through the `PackageIndex` port (PyPI and OSV); the rules come from
the stack pack (`[vetting]`, NFR-11); `domain.vetting` judges them. Blocking
flags go back to the design session as problems; warnings and anything that
could not be checked are shown at the gate.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Mapping, MutableMapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from ark.domain.design import Design
from ark.domain.ports import PackageIndex
from ark.domain.vetting import (
    Flag,
    PackageFacts,
    VettingRules,
    parse_version,
    removed_module_uses,
    vet_packages,
)
from ark.verify.pack import load_pack

#: Node's built-in modules, importable without `node:` (B4b): never npm packages.
NODE_BUILTINS = frozenset(
    "assert async_hooks buffer child_process cluster console constants crypto dgram "
    "diagnostics_channel dns domain events fs http http2 https inspector module net os "
    "path perf_hooks process punycode querystring readline repl stream string_decoder "
    "timers tls trace_events tty url util v8 vm wasi worker_threads zlib".split()
)


def vetting_from_packs(packs_dir: Path) -> dict[str, VettingRules]:
    """Each stack pack's vetting rules, by language (pack id)."""
    out: dict[str, VettingRules] = {}
    for d in sorted(packs_dir.iterdir()):
        if not (d / "pack.toml").is_file():
            continue
        pack = load_pack(d)
        if pack.vetting_registry == "npm":
            out[pack.id] = VettingRules(
                target_python=None,
                stale_after_months=pack.vetting_stale_after_months,
                registry="npm",
            )
            continue
        target = parse_version(pack.vetting_target_python)
        if target is None or len(target) != 2:
            continue
        out[pack.id] = VettingRules(
            target_python=(target[0], target[1]),
            stale_after_months=pack.vetting_stale_after_months,
            removed_modules=dict(pack.vetting_removed_modules),
        )
    return out


@dataclass(frozen=True)
class Vetting:
    flags: tuple[Flag, ...]
    facts: tuple[PackageFacts, ...]
    indexed: bool  # a package index was available
    has_rules: bool  # the language's pack has vetting rules
    registry: str = "PyPI"

    def problems(self) -> list[str]:
        return [f.problem() for f in self.flags if f.blocks]

    def gate_section(self) -> str:
        """The "Dependency warnings" part of the gate note (empty when there is nothing)."""
        lines: list[str] = []
        if not self.has_rules:
            lines.append("- No package check rules for this language; nothing was vetted.")
        elif not self.indexed:
            lines.append(
                f"- Packages were not checked against {self.registry} and OSV (no package index)."
            )
        lines += [f"- {f.warning()}" for f in self.flags if not f.blocks]
        lines += [f"- Not resolved: {f.warning()}" for f in self.flags if f.blocks]
        checked = [f for f in self.facts if f.found and not f.error]
        if checked:
            lines += ["", "Checked packages (latest version, last release, licence):", ""]
            lines += [
                f"- {f.name} {f.latest}, "
                f"{f.last_release.isoformat() if f.last_release else 'date unknown'}, {f.licence}"
                for f in checked
            ]
        return "\n".join(lines).strip()

    def to_json(self) -> str:
        return json.dumps(
            {
                "facts": [
                    {
                        "name": f.name,
                        "found": f.found,
                        "latest": f.latest,
                        "last_release": f.last_release.isoformat() if f.last_release else None,
                        "yanked": f.yanked,
                        "requires_python": f.requires_python,
                        "licence": f.licence,
                        "vulns": list(f.vulns),
                        "error": f.error or None,
                    }
                    for f in self.facts
                ],
                "flags": [
                    {
                        "kind": f.kind.value,
                        "subject": f.subject,
                        "detail": f.detail,
                        "accepted": f.accepted or None,
                    }
                    for f in self.flags
                ],
            },
            ensure_ascii=False,
        )


def chosen_packages(design: Design, registry: str = "PyPI") -> list[str]:
    """Third-party packages of the recommended option (standard-library names skipped)."""
    names = [p.name.strip() for p in design.chosen().packages]
    if registry == "npm":
        # Node's built-in modules (`node:fs`, `fs`) are not npm packages.
        return [
            n
            for n in dict.fromkeys(names)
            if n and not n.startswith("node:") and n not in NODE_BUILTINS
        ]
    stdlib = sys.stdlib_module_names
    return [n for n in dict.fromkeys(names) if n and n.split(".")[0].lower() not in stdlib]


def vet_design(
    design: Design,
    *,
    rules: VettingRules | None,
    index: PackageIndex | None,
    cache: MutableMapping[str, PackageFacts],
    today: date,
) -> Vetting:
    """Check the recommended option's packages and removed-module use.

    `cache` keeps facts for the whole design session, so a resubmission does
    not read the same package twice.
    """
    if rules is None:
        return Vetting((), (), indexed=index is not None, has_rules=False)
    names = chosen_packages(design, rules.registry)
    if index is not None:
        for name in names:
            if name not in cache or cache[name].error:
                cache[name] = index.facts(name)
    facts: Mapping[str, PackageFacts] = {n: cache[n] for n in names if n in cache}
    accepted = {r.package: r.reason for r in design.accepted_risks}
    flags: list[Flag] = []
    if index is not None:
        flags += vet_packages(names, facts, rules, today=today, accepted=accepted)
    chosen = design.chosen()
    prose: Sequence[str] = (
        chosen.summary,
        design.data_and_errors,
        *(m.owns for m in design.boundaries.modules),
    )
    flags += removed_module_uses(
        rules.removed_for_target(),
        packages=[p.name for p in chosen.packages],
        code=design.interfaces,
        prose=prose,
    )
    return Vetting(
        tuple(flags),
        tuple(facts.values()),
        indexed=index is not None,
        has_rules=True,
        registry=rules.registry,
    )


__all__ = ["Vetting", "chosen_packages", "vet_design", "vetting_from_packs"]
