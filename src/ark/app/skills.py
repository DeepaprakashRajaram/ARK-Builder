"""Skill import review, session assembly and per-skill results (S4.1).

PRD FR-47 to FR-50; ADR-015 and ADR-022; SEC-21.

- `review_skill` shows everything a skill contains and what the scan found;
  `approve_import` stores it only with the user's approval and no blocking flag.
- `session_skills` turns a checked `SkillAssignment` into the copies a session
  reads. A skill whose stored copy changed is refused, never loaded.
- `skill_results` reads the evidence events into per-skill results.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from ark.agent.skill_tools import SessionSkill
from ark.domain.errors import SkillAltered
from ark.domain.ports import SkillLibrary
from ark.domain.skills import (
    SKILL_FILE,
    Eligible,
    SkillAssignment,
    SkillCard,
    SkillFlag,
    SkillOrigin,
    SkillPick,
    assign_skills,
    eligible_skills,
    parse_frontmatter,
    scan_skill,
    skill_hash,
)
from ark.domain.values import Event, SkillRef, Stage

_TEXT_PREVIEW_BYTES = 256 * 1024


@dataclass(frozen=True)
class SkillReview:
    """Everything the user sees before approving an import (FR-48)."""

    name: str
    description: str
    content_hash: str
    files: Mapping[str, bytes]
    flags: tuple[SkillFlag, ...]

    @property
    def blocked(self) -> bool:
        return any(f.blocking for f in self.flags)

    @property
    def warnings(self) -> tuple[str, ...]:
        return tuple(f.render() for f in self.flags if not f.blocking)

    def render(self) -> str:
        """The full review text: findings, then every file in full."""
        out = [
            f"Skill: {self.name}",
            f"Description: {self.description}",
            f"Content hash: {self.content_hash}",
            f"Files: {len(self.files)}",
            "Findings:" if self.flags else "Findings: none",
            *(f"  {f.render()}" for f in self.flags),
        ]
        for path in sorted(self.files, key=lambda p: (p != SKILL_FILE, p)):
            data = self.files[path]
            out.append(f"\n===== {path} ({len(data)} bytes) =====")
            if b"\0" in data[:8192]:
                out.append("[binary file, not shown]")
            else:
                text = data[:_TEXT_PREVIEW_BYTES].decode("utf-8", errors="replace")
                out.append(text)
                if len(data) > _TEXT_PREVIEW_BYTES:
                    out.append(f"[... {len(data) - _TEXT_PREVIEW_BYTES} more bytes]")
        return "\n".join(out)


def review_skill(files: Mapping[str, bytes]) -> SkillReview:
    meta, _ = parse_frontmatter(files.get(SKILL_FILE, b"").decode("utf-8", errors="replace"))
    return SkillReview(
        name=meta.get("name", "").strip(),
        description=meta.get("description", "").strip(),
        content_hash=skill_hash(files),
        files=dict(files),
        flags=scan_skill(files),
    )


class ImportRefused(ValueError):
    """The skill was not stored: not approved, blocked, or changed since review."""


def approve_import(
    library: SkillLibrary,
    review: SkillReview,
    *,
    approved: bool,
    name: str,
    summary: str,
    stages: Sequence[Stage],
    stacks: Sequence[str],
    origin: SkillOrigin = SkillOrigin.IMPORTED,
    source: str = "",
) -> SkillCard:
    """Store a reviewed skill with its card. Nothing is stored without approval."""
    if not approved:
        raise ImportRefused("the user has not approved this skill")
    if review.blocked:
        raise ImportRefused(
            "the skill has blocking findings: "
            + "; ".join(f.render() for f in review.flags if f.blocking)
        )
    if skill_hash(review.files) != review.content_hash:
        raise ImportRefused("the files changed after review")
    card = SkillCard(
        name=name,
        content_hash=review.content_hash,
        summary=summary,
        stages=tuple(stages),
        stacks=tuple(stacks),
        warnings=review.warnings,
        origin=origin,
        source=source,
    )
    library.add(review.files, card)
    return card


@dataclass(frozen=True)
class AssembledSkills:
    skills: tuple[SessionSkill, ...]
    refused: tuple[str, ...]


def session_skills(library: SkillLibrary, assignment: SkillAssignment) -> AssembledSkills:
    """Load an assignment's skills, full ones first, then on-demand in name order.

    A skill that is no longer approved, or whose stored copy changed, is left
    out and named in `refused` (SEC-21); the session runs without it.
    """
    cards = {c.name: c for c in library.cards()}
    out: list[SessionSkill] = []
    refused: list[str] = []
    for name in assignment.names:
        card = cards.get(name)
        if card is None:
            refused.append(name)
            continue
        try:
            files = library.files(SkillRef(card.name, card.content_hash))
        except SkillAltered:
            refused.append(name)
            continue
        out.append(
            SessionSkill(
                name=card.name,
                summary=card.summary,
                content_hash=card.content_hash,
                files=files,
                full=name in assignment.full,
            )
        )
    return AssembledSkills(tuple(out), tuple(refused))


def demote_to_on_demand(skills: Sequence[SessionSkill]) -> tuple[SessionSkill, ...]:
    """Every skill on demand, in name order: used when the prompt would pass its cap."""
    return tuple(
        SessionSkill(s.name, s.summary, s.content_hash, s.files, full=False)
        for s in sorted(skills, key=lambda s: s.name)
    )


# ---------------------------------------------------------------- results


@dataclass(frozen=True)
class SkillResult:
    """Per-skill evidence (S4.1): tasks it was given to, outcomes and points."""

    name: str
    tasks: int
    attempts: int
    passed: int
    loaded: int
    points_micropoints: int

    @property
    def pass_rate(self) -> float:
        return self.passed / self.attempts if self.attempts else 0.0


def skill_results(events: Sequence[Event]) -> dict[str, SkillResult]:
    """Read `skill.assigned`, `skill.loaded` and attempt outcomes into results.

    An attempt counts for every skill assigned to it; points are the attempt's
    session points, so they are shared by all of its skills.
    """
    assigned: dict[str, list[str]] = {}
    points: dict[str, int] = {}
    loaded: dict[str, int] = {}
    tasks: dict[str, set[str]] = {}
    attempts: dict[str, int] = {}
    passed: dict[str, int] = {}
    current_points: dict[str, int] = {}
    for e in events:
        p = e.payload
        attempt = str(p.get("attempt_id", ""))
        if e.kind == "skill.assigned":
            names = [n for n in str(p.get("skills", "")).split(",") if n]
            assigned[attempt] = names
            for n in names:
                tasks.setdefault(n, set()).add(str(p.get("task_id", "")))
        elif e.kind == "skill.loaded":
            for n in [n for n in str(p.get("skills", "")).split(",") if n]:
                loaded[n] = loaded.get(n, 0) + 1
        elif e.kind in ("session.finished", "session.capped"):
            used = p.get("micropoints")
            if isinstance(used, int):
                task = str(p.get("task_id", ""))
                current_points[task] = current_points.get(task, 0) + used
        elif e.kind in ("attempt.failed", "task.done") and attempt in assigned:
            task = str(p.get("task_id", ""))
            spent = current_points.pop(task, 0)
            for n in assigned[attempt]:
                attempts[n] = attempts.get(n, 0) + 1
                points[n] = points.get(n, 0) + spent
                if e.kind == "task.done":
                    passed[n] = passed.get(n, 0) + 1
    return {
        n: SkillResult(
            n,
            len(tasks[n]),
            attempts.get(n, 0),
            passed.get(n, 0),
            loaded.get(n, 0),
            points.get(n, 0),
        )
        for n in sorted(tasks)
    }


#: Build-stage skills that are the lead's failure-review method, not worker guidance.
REVIEW_SKILLS: tuple[str, ...] = ("review-failure",)


def _build_stage(library: SkillLibrary | None, project: str, stack: str) -> tuple[Eligible, ...]:
    if library is None:
        return ()
    return eligible_skills(
        library.cards(), library.settings(), project=project, stage=Stage.BUILD, stack=stack
    )


def build_eligible(
    library: SkillLibrary | None, *, project: str, stack: str
) -> tuple[Eligible, ...]:
    """The build skills the user enabled for workers in this project (ADR-022 rule 2)."""
    return tuple(
        e for e in _build_stage(library, project, stack) if e.card.name not in REVIEW_SKILLS
    )


def review_assignment(library: SkillLibrary | None, *, project: str, stack: str) -> SkillAssignment:
    """The lead's failure review gets the enabled review skills (S4.1)."""
    eligible = tuple(
        e for e in _build_stage(library, project, stack) if e.card.name in REVIEW_SKILLS
    )
    picks = [SkillPick(e.card.name, "the failure review method") for e in eligible]
    return assign_skills(picks, eligible, tiny=False)


def task_assignment(
    picks: Sequence[SkillPick], eligible: Sequence[Eligible], *, light: bool
) -> SkillAssignment:
    """A build task's skills (B3): the lead's ranked picks, checked by ADR-022's rules.

    A task routed to the light worker is small: it gets only the skills the user
    requires, and the lead's picks for it are set aside rather than refused.
    Raises `SkillAssignmentError` when the picks break a rule.
    """
    if light:
        return assign_skills((), eligible, tiny=True)
    return assign_skills(picks, eligible, tiny=False)


__all__ = [
    "REVIEW_SKILLS",
    "AssembledSkills",
    "ImportRefused",
    "SkillResult",
    "SkillReview",
    "approve_import",
    "build_eligible",
    "demote_to_on_demand",
    "review_assignment",
    "review_skill",
    "session_skills",
    "skill_results",
    "task_assignment",
]
