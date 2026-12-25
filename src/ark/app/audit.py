"""The handover's dependency audit (B7): every locked package version, checked against OSV.

Packages were vetted when they were resolved (B1, B4b), but advisories are
published every day. At handover ARK reads the project's own lock, the pip
`requirements.lock` or npm's `package-lock.json`, and asks OSV about each exact
version. A known advisory makes the run INCOMPLETE and is listed in
EVIDENCE.md; the user decides. An audit OSV could not answer is shown, and does
not fail the run.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass

from ark.domain.ports import Advisories
from ark.verify.npm_packages import NPM_LOCK, parse_npm_lock
from ark.verify.pack import PackError

PIP_LOCK = "requirements.lock"
_PIP_LINE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([A-Za-z0-9][A-Za-z0-9.+!_-]*)\b")


@dataclass(frozen=True)
class Finding:
    ecosystem: str
    name: str
    version: str
    advisories: tuple[str, ...]


@dataclass(frozen=True)
class Audit:
    checked: int  # package versions asked about
    findings: tuple[Finding, ...]
    errors: tuple[str, ...]  # what could not be checked, and why
    available: bool = True  # an advisory source was configured

    def to_json(self) -> str:
        return json.dumps(
            {
                "checked": self.checked,
                "findings": [
                    {"ecosystem": f.ecosystem, "name": f.name, "version": f.version,
                     "advisories": list(f.advisories)}
                    for f in self.findings
                ],
                "errors": list(self.errors),
                "available": self.available,
            }
        )  # fmt: skip

    @staticmethod
    def from_json(raw: str) -> Audit:
        data = json.loads(raw)
        return Audit(
            int(data["checked"]),
            tuple(
                Finding(f["ecosystem"], f["name"], f["version"], tuple(f["advisories"]))
                for f in data["findings"]
            ),
            tuple(data["errors"]),
            bool(data.get("available", True)),
        )

    def reason(self) -> str:
        """Why the run is INCOMPLETE, or "" when no locked package has an advisory."""
        if not self.findings:
            return ""
        listed = "; ".join(
            f"{f.name} {f.version} ({', '.join(f.advisories[:5])})" for f in self.findings
        )
        return f"Known advisories in the locked packages: {listed}."

    def lines(self) -> list[str]:
        """The EVIDENCE.md section."""
        if not self.available:
            return ["- Not audited: this ARK has no advisory source."]
        if not self.checked and not self.errors:
            return ["- The project locks no third-party packages."]
        out = [f"- {self.checked} locked package versions checked against OSV."]
        out += [
            f"- **{f.name} {f.version}** ({f.ecosystem}): {', '.join(f.advisories)}"
            for f in self.findings
        ]
        out += [f"- Not checked: {e}" for e in self.errors]
        if self.checked and not self.findings and not self.errors:
            out.append("- No known advisories.")
        return out


def locked_versions(files: Mapping[str, bytes]) -> list[tuple[str, str, str]]:
    """(ecosystem, name, version) for each package the project's lock installs."""
    out: list[tuple[str, str, str]] = []
    pip = files.get(PIP_LOCK)
    if pip is not None:
        for line in pip.decode("utf-8", errors="replace").splitlines():
            match = _PIP_LINE.match(line.strip())
            if match:
                out.append(("PyPI", match.group(1), match.group(2)))
    npm = files.get(NPM_LOCK)
    if npm is not None:
        try:
            pins = parse_npm_lock(npm.decode("utf-8"), direct=())
        except (PackError, UnicodeDecodeError):
            pins = ()
        out += [("npm", p.name, p.version) for p in pins]
    return list(dict.fromkeys(out))


def audit_lock(files: Mapping[str, bytes], advisories: Advisories | None) -> Audit:
    versions = locked_versions(files)
    if advisories is None:
        return Audit(0, (), (), available=False)
    findings: list[Finding] = []
    errors: list[str] = []
    checked = 0
    for ecosystem, name, version in versions:
        ids, error = advisories.known(ecosystem, name, version)
        if error:
            errors.append(f"{name} {version}: {error}")
            continue
        checked += 1
        if ids:
            findings.append(Finding(ecosystem, name, version, tuple(ids)))
    return Audit(checked, tuple(findings), tuple(errors))


__all__ = ["PIP_LOCK", "Audit", "Finding", "audit_lock", "locked_versions"]
