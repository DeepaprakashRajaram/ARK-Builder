"""Package policy, hash verification, `request_package`, and stdlib OSV checks (S3.3, SEC-15).

OSV lookups run on the host using the Python standard library only (`urllib`).
When OSV cannot be reached for a new package, the policy fails closed.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal, cast

from .integrity import IntegrityFinding
from .pack import PackError
from .wheelhouse import MAX_JSON_BYTES, read_capped

_OSV_QUERY_URL = "https://api.osv.dev/v1/query"
_NORM_RE = re.compile(r"[-_.]+")
_REQ_PIN_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]+\])?==([^\s;\\]+)")
_HASH_RE = re.compile(r"--hash=([a-z0-9]+:[0-9a-fA-F]+)")

RequestAction = Literal[
    "approve_plan_install",
    "pause_for_user_approval",
    "auto_approve",
    "reject",
    "missing_runtime",
]


@dataclass(frozen=True)
class ApprovedPackage:
    """One package version approved in the plan with optional expected hashes."""

    name: str
    version: str
    hashes: tuple[str, ...] = ()


@dataclass(frozen=True)
class OsvCheckResult:
    """Outcome of querying OSV for vulnerabilities affecting `(name, version)`."""

    reachable: bool
    known_vulns: tuple[str, ...] = ()
    error: str | None = None


@dataclass(frozen=True)
class PackageRequestDecision:
    """Deterministic decision returned by ARK code for `request_package`."""

    action: RequestAction
    name: str
    version: str
    reason: str
    age_days: int | None = None
    registry_url: str = ""
    advisories: tuple[str, ...] = ()


def normalize_package_name(name: str) -> str:
    """PEP 503 canonical package name normalization."""
    return _NORM_RE.sub("-", name.strip()).lower()


def query_osv(
    name: str,
    version: str,
    *,
    ecosystem: str = "PyPI",
    timeout_s: float = 10.0,
) -> OsvCheckResult:
    """Query `https://api.osv.dev/v1/query` using stdlib `urllib` only.

    Never raises on network/HTTP/parse errors: returns `reachable=False` with an
    error message so callers fail closed for new packages.
    """
    payload = json.dumps(
        {
            "package": {"name": name, "ecosystem": ecosystem},
            "version": version,
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        _OSV_QUERY_URL,
        data=payload,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:  # noqa: S310
            status = getattr(resp, "status", 200)
            if status != 200:
                return OsvCheckResult(
                    reachable=False,
                    error=f"OSV returned HTTP {status}",
                )
            body = read_capped(resp, MAX_JSON_BYTES, "OSV's answer").decode("utf-8")
    except (urllib.error.URLError, TimeoutError, OSError, UnicodeDecodeError, PackError) as exc:
        return OsvCheckResult(reachable=False, error=f"OSV unreachable: {exc}")

    try:
        data_obj: object = json.loads(body)
    except json.JSONDecodeError as exc:
        return OsvCheckResult(reachable=False, error=f"OSV invalid JSON: {exc}")

    if not isinstance(data_obj, dict):
        return OsvCheckResult(reachable=False, error="OSV response was not a JSON object")

    data = cast(dict[str, object], data_obj)
    vulns_obj = data.get("vulns")
    if vulns_obj is None:
        return OsvCheckResult(reachable=True, known_vulns=())
    if not isinstance(vulns_obj, list):
        return OsvCheckResult(reachable=False, error="OSV vulns field was not a list")

    ids: list[str] = []
    for item in cast(list[object], vulns_obj):
        if isinstance(item, dict):
            vid = cast(dict[str, object], item).get("id")
            if isinstance(vid, str) and vid:
                ids.append(vid)
    return OsvCheckResult(reachable=True, known_vulns=tuple(ids))


def _parse_requirements_entries(
    requirements_text: str,
) -> tuple[list[tuple[str, str, tuple[str, ...]]], list[str]]:
    """Parse pinned requirements lines (handling trailing `\\` continuations)."""
    logical_lines: list[str] = []
    buf = ""
    for raw in requirements_text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.endswith("\\"):
            buf += " " + line[:-1].strip()
            continue
        buf += " " + line
        logical_lines.append(buf.strip())
        buf = ""
    if buf.strip():
        logical_lines.append(buf.strip())

    entries: list[tuple[str, str, tuple[str, ...]]] = []
    unparsed: list[str] = []
    for line in logical_lines:
        m = _REQ_PIN_RE.match(line)
        if not m:
            unparsed.append(line)
            continue
        name, version = m.group(1), m.group(2)
        hashes = tuple(h.lower() for h in _HASH_RE.findall(line))
        entries.append((name, version, hashes))
    return entries, unparsed


def verify_package_requirements(
    requirements_text: str,
    approved: Sequence[ApprovedPackage],
    *,
    path: str = "requirements.txt",
    osv_checker: Callable[[str, str], OsvCheckResult],
    registry_checker: Callable[[str, str], bool | None],
    fail_closed_on_osv_unreachable: bool = True,
) -> tuple[IntegrityFinding, ...]:
    """Validate pinned requirements against the approved list, hashes, registry, and OSV.

    `osv_checker` and `registry_checker` are required so a caller cannot skip the
    vulnerability or existence check by omission (S3.3). Use `query_osv` for OSV.
    """
    approved_map: dict[str, ApprovedPackage] = {
        normalize_package_name(pkg.name): pkg for pkg in approved
    }
    entries, unparsed = _parse_requirements_entries(requirements_text)
    findings: list[IntegrityFinding] = []

    for bad_line in unparsed:
        if bad_line.startswith("-"):
            # Index, find-links, trusted-host, -r/-c/-e and every other pip option can
            # point installs at another source, so none is allowed (S3.3).
            findings.append(
                IntegrityFinding(
                    code="package_source_option",
                    path=path,
                    message=f"pip options are not allowed in requirements: {bad_line}",
                )
            )
            continue
        findings.append(
            IntegrityFinding(
                code="unpinned_package",
                path=path,
                message=f"requirement must be pinned with ==version: {bad_line}",
            )
        )

    for name, version, hashes in entries:
        norm = normalize_package_name(name)
        pkg = approved_map.get(norm)
        if pkg is None:
            findings.append(
                IntegrityFinding(
                    code="unapproved_package",
                    path=path,
                    message=f"package {name}=={version} is not in the approved list",
                )
            )
            continue
        if pkg.version != version:
            findings.append(
                IntegrityFinding(
                    code="unapproved_package_version",
                    path=path,
                    message=(
                        f"package {name} version {version} does not match approved {pkg.version}"
                    ),
                )
            )
            continue
        if pkg.hashes:
            if not hashes:
                findings.append(
                    IntegrityFinding(
                        code="missing_package_hash",
                        path=path,
                        message=f"package {name}=={version} is missing required --hash entries",
                    )
                )
            else:
                expected_hashes = {h.lower() for h in pkg.hashes}
                bad_hashes = [h for h in hashes if h not in expected_hashes]
                if bad_hashes:
                    findings.append(
                        IntegrityFinding(
                            code="package_hash_mismatch",
                            path=path,
                            message=(
                                f"package {name}=={version} hash mismatch: {', '.join(bad_hashes)}"
                            ),
                        )
                    )

        exists = registry_checker(name, version)
        if exists is False:
            findings.append(
                IntegrityFinding(
                    code="nonexistent_package",
                    path=path,
                    message=f"package {name}=={version} does not exist in registry",
                )
            )
            continue

        osv = osv_checker(name, version)
        if not osv.reachable:
            if fail_closed_on_osv_unreachable:
                findings.append(
                    IntegrityFinding(
                        code="osv_unreachable",
                        path=path,
                        message=(
                            f"cannot verify {name}=={version} against OSV "
                            f"(fail closed): {osv.error or 'unreachable'}"
                        ),
                    )
                )
        elif osv.known_vulns:
            findings.append(
                IntegrityFinding(
                    code="vulnerable_package",
                    path=path,
                    message=(
                        f"package {name}=={version} has known vulnerabilities: "
                        f"{', '.join(osv.known_vulns)}"
                    ),
                )
            )

    return tuple(findings)


def evaluate_package_request(
    name: str,
    version: str,
    reason: str,
    *,
    runtime_pack_exists: bool,
    approved_plan_packages: Sequence[ApprovedPackage],
    osv_checker: Callable[[str, str], OsvCheckResult] = query_osv,
    auto_approve_enabled: bool = False,
    age_days: int | None = None,
    widely_used: bool = False,
    min_auto_approve_age_days: int = 90,
) -> PackageRequestDecision:
    """Evaluate a worker's `request_package(name, version, reason)` call in ARK code.

    Never delegates the decision to a model.
    - Missing stack pack/runtime -> `missing_runtime` (clear error, never installs ad hoc).
    - In approved plan -> OSV checked (fail closed if unreachable), then `approve_plan_install`.
    - Out of plan -> OSV checked (fail closed if unreachable); optional off-by-default
      strict auto-approve rule; otherwise `pause_for_user_approval`.
    """
    clean_name = name.strip()
    clean_ver = version.strip()
    registry_url = f"https://pypi.org/project/{normalize_package_name(clean_name)}/{clean_ver}/"

    if not runtime_pack_exists:
        return PackageRequestDecision(
            action="missing_runtime",
            name=clean_name,
            version=clean_ver,
            reason="no stack pack exists for the requested language/runtime",
            registry_url=registry_url,
        )

    if not clean_name or not clean_ver:
        return PackageRequestDecision(
            action="reject",
            name=clean_name,
            version=clean_ver,
            reason="package name and exact version are required",
            registry_url=registry_url,
        )

    osv = osv_checker(clean_name, clean_ver)
    if not osv.reachable:
        return PackageRequestDecision(
            action="reject",
            name=clean_name,
            version=clean_ver,
            reason=f"OSV unreachable (fail closed for new package): {osv.error or 'unreachable'}",
            age_days=age_days,
            registry_url=registry_url,
        )
    if osv.known_vulns:
        return PackageRequestDecision(
            action="reject",
            name=clean_name,
            version=clean_ver,
            reason=f"known vulnerabilities found: {', '.join(osv.known_vulns)}",
            age_days=age_days,
            registry_url=registry_url,
            advisories=osv.known_vulns,
        )

    approved_map = {normalize_package_name(pkg.name): pkg.version for pkg in approved_plan_packages}
    if approved_map.get(normalize_package_name(clean_name)) == clean_ver:
        return PackageRequestDecision(
            action="approve_plan_install",
            name=clean_name,
            version=clean_ver,
            reason="approved in plan; open install-only network window for pack registry_domains",
            age_days=age_days,
            registry_url=registry_url,
        )

    if (
        auto_approve_enabled
        and age_days is not None
        and age_days >= min_auto_approve_age_days
        and widely_used
    ):
        return PackageRequestDecision(
            action="auto_approve",
            name=clean_name,
            version=clean_ver,
            reason=(
                f"auto-approved by strict policy (age={age_days}d >= "
                f"{min_auto_approve_age_days}d, widely used, zero advisories)"
            ),
            age_days=age_days,
            registry_url=registry_url,
        )

    return PackageRequestDecision(
        action="pause_for_user_approval",
        name=clean_name,
        version=clean_ver,
        reason=reason,
        age_days=age_days,
        registry_url=registry_url,
        advisories=(),
    )


__all__ = [
    "ApprovedPackage",
    "OsvCheckResult",
    "PackageRequestDecision",
    "RequestAction",
    "evaluate_package_request",
    "normalize_package_name",
    "query_osv",
    "verify_package_requirements",
]
