"""An independent review of the design, before the direction gate (S4.3, step 5).

Pure functions. A separate lead session reads the spec, the research and the
design, and reports what would make the design fail. Code checks the shape of
its findings; the user sees them at the gate.

- A `blocker` goes back to the design session once, to fix; one still left
  after that is shown at the gate.
- A `note` is shown at the gate.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum

from .intake import as_list, as_object, text_problem

MAX_FINDINGS = 20
MAX_REASON = 800


class Severity(StrEnum):
    BLOCKER = "blocker"  # the design would fail a criterion or the user's safety
    NOTE = "note"  # worth the user's attention, not a reason to change the design


@dataclass(frozen=True)
class Finding:
    severity: Severity
    concerns: str  # a criterion id (C3) or a design section
    reason: str

    def line(self) -> str:
        return f"**{self.severity.value}** ({self.concerns}): {self.reason}"


@dataclass(frozen=True)
class CritiqueCheck:
    findings: tuple[Finding, ...] | None
    problems: tuple[str, ...]


def check_critique(raw: Mapping[str, object], *, criteria: Sequence[str]) -> CritiqueCheck:
    """Check a submitted critique: findings with a severity, what they concern, a reason.

    An empty list is a valid critique: the reviewer found nothing.
    """
    problems: list[str] = []
    items = as_list(raw.get("findings"))
    if items is None:
        return CritiqueCheck(None, ("`findings` must be a list (empty if nothing is wrong)",))
    if len(items) > MAX_FINDINGS:
        problems.append(f"{len(items)} findings; give at most {MAX_FINDINGS}, the most serious")
    findings: list[Finding] = []
    for i, item in enumerate(items[:MAX_FINDINGS], start=1):
        entry = as_object(item) or {}
        try:
            severity = Severity(str(entry.get("severity")))
        except ValueError:
            problems.append(f"finding {i}: `severity` must be 'blocker' or 'note'")
            continue
        concerns = entry.get("concerns")
        reason = entry.get("reason")
        if not isinstance(concerns, str) or not concerns.strip() or len(concerns) > 100:
            problems.append(f"finding {i}: `concerns` names a criterion (C3) or a design section")
            continue
        why_bad = text_problem(reason, MAX_REASON)
        if why_bad or not isinstance(reason, str):
            problems.append(f"finding {i}: `reason` {why_bad or 'must be text'}")
            continue
        label = concerns.strip()
        if label.startswith("C") and label[1:].isdigit() and label not in criteria:
            problems.append(f"finding {i}: the spec has no criterion {label}")
            continue
        findings.append(Finding(severity, label, reason.strip()))
    if problems:
        return CritiqueCheck(None, tuple(problems))
    return CritiqueCheck(tuple(findings), ())


def blockers(findings: Sequence[Finding]) -> tuple[Finding, ...]:
    return tuple(f for f in findings if f.severity is Severity.BLOCKER)


def findings_to_json(findings: Sequence[Finding]) -> str:
    return json.dumps(
        [
            {"severity": f.severity.value, "concerns": f.concerns, "reason": f.reason}
            for f in findings
        ],
        ensure_ascii=False,
    )


def findings_from_json(raw: str) -> tuple[Finding, ...]:
    out: list[Finding] = []
    for item in as_list(json.loads(raw)) or []:
        entry = as_object(item) or {}
        out.append(
            Finding(Severity(str(entry["severity"])), str(entry["concerns"]), str(entry["reason"]))
        )
    return tuple(out)


__all__ = [
    "MAX_FINDINGS",
    "CritiqueCheck",
    "Finding",
    "Severity",
    "blockers",
    "check_critique",
    "findings_from_json",
    "findings_to_json",
]
