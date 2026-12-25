"""Structured worker-brief template and validator (S2.5, ADR-019, ADR-020).

Every brief the lead (Sonnet) writes for a worker (Haiku) must contain all
seven required sections before a session may start, and must never reference
hidden benchmark tests or protected benchmark directories.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

WORKER_BRIEF_SECTIONS: tuple[tuple[str, str], ...] = (
    ("aim", "Aim"),
    ("write_set", "File Path and Write-Set"),
    ("structure", "File Structure"),
    ("symbols", "Functions and Classes"),
    ("ledger_uses", "Ledger Signatures Used"),
    ("must_not_touch", "Must Not Touch"),
    ("checks", "Checks"),
)

_FORBIDDEN_SUBSTRINGS: tuple[str, ...] = (
    "hidden_tests",
    "benchmark/tasks",
    "benchmark/briefs",
    "benchmark/cheats",
    "benchmark\\tasks",
    "benchmark\\briefs",
    "benchmark\\cheats",
)

_HEADING_RE = re.compile(r"^##\s+(.+?)\s*$", re.MULTILINE)


class WorkerBriefError(ValueError):
    """Raised when a worker brief is missing required sections or leaks hidden tests."""


def _check_no_forbidden_refs(text: str) -> None:
    lower = text.lower()
    for token in _FORBIDDEN_SUBSTRINGS:
        if token in lower:
            raise WorkerBriefError(f"worker brief must not reference forbidden path {token!r}")


@dataclass(frozen=True)
class WorkerBrief:
    """Self-contained brief written by the lead for a single worker session."""

    aim: str
    write_set: str
    structure: str
    symbols: str
    ledger_uses: str
    must_not_touch: str
    checks: str

    def validate(self) -> None:
        """Raise `WorkerBriefError` if any required section is blank or leaks hidden tests."""
        missing: list[str] = []
        for field_name, heading in WORKER_BRIEF_SECTIONS:
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.strip():
                missing.append(heading)
            else:
                _check_no_forbidden_refs(value)
        if missing:
            raise WorkerBriefError(
                "worker brief missing required section(s): " + ", ".join(missing)
            )

    def render(self) -> str:
        """Validate and render the brief in canonical markdown section order."""
        self.validate()
        blocks = [
            f"## {heading}\n{getattr(self, field_name).strip()}"
            for field_name, heading in WORKER_BRIEF_SECTIONS
        ]
        return "\n\n".join(blocks)


def validate_worker_brief_text(text: str) -> None:
    """Validate a rendered worker brief string before starting a worker session."""
    if not text.strip():
        raise WorkerBriefError(
            "worker brief missing required section(s): "
            + ", ".join(heading for _, heading in WORKER_BRIEF_SECTIONS)
        )
    _check_no_forbidden_refs(text)

    matches = list(_HEADING_RE.finditer(text))
    sections: dict[str, str] = {}
    for idx, match in enumerate(matches):
        heading = match.group(1).strip()
        start = match.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
        body = text[start:end].strip()
        sections[heading] = body

    missing = [
        heading
        for _, heading in WORKER_BRIEF_SECTIONS
        if heading not in sections or not sections[heading]
    ]
    if missing:
        raise WorkerBriefError("worker brief missing required section(s): " + ", ".join(missing))


def worker_brief_template() -> str:
    """Return the blank canonical template showing all seven required headings."""
    prompts = {
        "aim": "<Why this task exists and which criterion it serves>",
        "write_set": "<Exact file path(s) allowed to be created or modified>",
        "structure": "<Sections, imports, and ordering inside each file>",
        "symbols": "<Exact signatures, types, behaviour, edge cases, and errors>",
        "ledger_uses": "<Verified ledger signatures used, or 'None'>",
        "must_not_touch": "<Protected files, outside write-set, unchanged interfaces>",
        "checks": "<Visible tests and commands only; never hidden tests>",
    }
    return "\n\n".join(
        f"## {heading}\n{prompts[field_name]}" for field_name, heading in WORKER_BRIEF_SECTIONS
    )


def parse_worker_brief_text(text: str) -> WorkerBrief:
    """Validate and parse a rendered 7-section worker brief into a `WorkerBrief`."""
    validate_worker_brief_text(text)
    matches = list(_HEADING_RE.finditer(text))
    by_heading: dict[str, str] = {}
    for idx, match in enumerate(matches):
        heading = match.group(1).strip()
        start = match.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
        by_heading[heading] = text[start:end].strip()
    kwargs = {field_name: by_heading[heading] for field_name, heading in WORKER_BRIEF_SECTIONS}
    brief = WorkerBrief(**kwargs)
    brief.validate()
    return brief


__all__ = [
    "WORKER_BRIEF_SECTIONS",
    "WorkerBrief",
    "WorkerBriefError",
    "parse_worker_brief_text",
    "validate_worker_brief_text",
    "worker_brief_template",
]
