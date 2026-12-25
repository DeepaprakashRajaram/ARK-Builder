"""The spec: numbered acceptance criteria, each with a check method (S4.3, FR-06).

Pure functions. The spec session submits a structured spec; code checks its
shape and ARK renders `SPEC.md`. ARK adds the intake assumptions and the
research status itself, so a model cannot drop them (FR-05, FR-43).

Each criterion says where it comes from (`source`), so the gate can show how
many criteria the user did not ask for. A criterion that uses a vague word
("fast", "robust", …) must also carry a concrete value, and a spec with more
than `SIZE_WARNING` criteria must say why it is that large.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum

from .intake import as_list, as_object, text_problem

#: A sanity bound on one submission, not a size limit (ADR-025): large specs use milestones.
MAX_CRITERIA = 400
MAX_TEXT = 800
SIZE_WARNING = 25
#: A milestone is planned, approved and built as one plan, so it stays reviewable (B2).
MILESTONE_MAX = 25
MAX_MILESTONE_NAME = 120
VAGUE_WORDS = (
    "fast",
    "quick",
    "quickly",
    "properly",
    "proper",
    "appropriate",
    "appropriately",
    "user-friendly",
    "robust",
    "robustly",
    "efficient",
    "efficiently",
    "reasonable",
    "reasonably",
    "gracefully",
    "intuitive",
    "seamless",
    "seamlessly",
)
_VAGUE = re.compile(
    r"(?<![\w-])(" + "|".join(re.escape(w) for w in VAGUE_WORDS) + r")(?![\w-])", re.I
)
# A concrete value: a number, quoted text or code.
_CONCRETE = re.compile(r"\d|`[^`]+`|\"[^\"]+\"|\u201c[^\u201d]+\u201d")


class CheckMethod(StrEnum):
    TEST = "test"  # an automated test checks it in the sandbox, offline
    MANUAL = "manual"  # it cannot be automated; the reason is required


class Source(StrEnum):
    """Where a criterion comes from."""

    BRIEF = "brief"  # the user's brief asks for it
    ANSWER = "answer"  # the user's answer to an intake question
    RESEARCH = "research"  # the research shows it is needed
    SAFETY = "safety"  # it protects the user's data or prevents misuse; needs `why`

    @property
    def asked(self) -> bool:
        """True if the user asked for it (in the brief or an answer)."""
        return self in (Source.BRIEF, Source.ANSWER)


@dataclass(frozen=True)
class Criterion:
    cid: str
    text: str
    check: CheckMethod
    manual_reason: str = ""
    source: Source = Source.BRIEF
    why: str = ""  # required for a safety criterion


@dataclass(frozen=True)
class Milestone:
    """A group of criteria built and accepted together, in build order (B2, ADR-025)."""

    name: str
    criteria: tuple[str, ...]


@dataclass(frozen=True)
class Spec:
    goals: tuple[str, ...]
    criteria: tuple[Criterion, ...]
    assumptions: tuple[str, ...]  # the model's own; ARK adds the intake ones when rendering
    out_of_scope: tuple[str, ...]
    size_reason: str = ""  # required above SIZE_WARNING criteria
    #: In build order; one milestone with every criterion when the spec gives none.
    milestones: tuple[Milestone, ...] = ()
    #: B6: earlier criteria a reopened project's spec changes, each with the reason.
    changed: tuple[tuple[str, str], ...] = ()

    def ids(self) -> tuple[str, ...]:
        return tuple(c.cid for c in self.criteria)

    def milestone_list(self) -> tuple[Milestone, ...]:
        return self.milestones or (Milestone("The whole project", self.ids()),)

    def not_asked(self) -> tuple[Criterion, ...]:
        """Criteria the user did not ask for (research or safety)."""
        return tuple(c for c in self.criteria if not c.source.asked)


@dataclass(frozen=True)
class SpecCheck:
    spec: Spec | None
    problems: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return self.spec is not None and not self.problems


def _texts(value: object, label: str, problems: list[str], *, required: bool) -> tuple[str, ...]:
    items = as_list(value)
    if items is None:
        if required or value is not None:
            problems.append(f"`{label}` must be a list of strings")
        return ()
    out: list[str] = []
    for i, item in enumerate(items, start=1):
        why_bad = text_problem(item, MAX_TEXT)
        if why_bad or not isinstance(item, str):
            problems.append(f"{label} {i} {why_bad or 'must be text'}")
            continue
        out.append(item.strip())
    if required and not out:
        problems.append(f"`{label}` is empty")
    return tuple(out)


def vague_words(text: str) -> tuple[str, ...]:
    """Vague words in `text` that no concrete value (number, quote, code) pins down."""
    if _CONCRETE.search(text):
        return ()
    return tuple(dict.fromkeys(m.group(1).lower() for m in _VAGUE.finditer(text)))


def check_spec(raw: Mapping[str, object], *, stored: bool = False) -> SpecCheck:
    """Check a submitted spec against FR-06.

    `stored` reads a spec ARK accepted earlier: rules added since then
    (source, vague words, size reason) are not applied again.
    """
    problems: list[str] = []
    goals = _texts(raw.get("goals"), "goals", problems, required=True)
    assumptions = _texts(raw.get("assumptions", []), "assumptions", problems, required=False)
    out_of_scope = _texts(raw.get("out_of_scope", []), "out_of_scope", problems, required=False)
    criteria: list[Criterion] = []
    items = as_list(raw.get("criteria")) or []
    if not items:
        problems.append("`criteria` is missing or empty")
    if len(items) > MAX_CRITERIA:
        problems.append(f"{len(items)} criteria; at most {MAX_CRITERIA}")
    for i, item in enumerate(items[:MAX_CRITERIA], start=1):
        entry = as_object(item)
        if entry is None:
            problems.append(f"criterion {i} is not an object")
            continue
        cid = entry.get("id")
        expected = f"C{i}"
        if cid != expected:
            problems.append(f"criterion {i} must have id {expected!r}, not {cid!r}")
            continue
        text = entry.get("text")
        why_bad = text_problem(text, MAX_TEXT)
        if why_bad or not isinstance(text, str):
            problems.append(f"{expected}: `text` {why_bad or 'must be text'}")
            continue
        try:
            method = CheckMethod(str(entry.get("check")))
        except ValueError:
            problems.append(f"{expected}: `check` must be 'test' or 'manual'")
            continue
        reason = entry.get("manual_reason")
        reason_text = reason.strip() if isinstance(reason, str) else ""
        if method is CheckMethod.MANUAL and not reason_text:
            problems.append(f"{expected}: a manual check needs `manual_reason`")
            continue
        raw_source = entry.get("source")
        try:
            source = (
                Source(str(raw_source)) if raw_source is not None or not stored else Source.BRIEF
            )
        except ValueError:
            problems.append(
                f"{expected}: `source` must be one of {', '.join(s.value for s in Source)}"
            )
            continue
        why_raw = entry.get("why")
        why = why_raw.strip() if isinstance(why_raw, str) else ""
        if source is Source.SAFETY and not why and not stored:
            problems.append(f"{expected}: a safety criterion needs `why`: what it protects")
            continue
        vague = () if stored else vague_words(text)
        if vague:
            problems.append(
                f"{expected}: {', '.join(repr(w) for w in vague)} is vague; give a concrete "
                "value (a number, quoted text or code) or drop the word"
            )
        criteria.append(Criterion(expected, text.strip(), method, reason_text, source, why))
    size_raw = raw.get("size_reason")
    size_reason = size_raw.strip() if isinstance(size_raw, str) else ""
    if len(criteria) > SIZE_WARNING and not size_reason and not stored:
        problems.append(
            f"{len(criteria)} criteria is more than {SIZE_WARNING}: say in `size_reason` why "
            "it needs them all"
        )
    milestones = _milestones(raw.get("milestones"), [c.cid for c in criteria], problems, stored)
    changed = _changed(raw.get("changed_criteria"), {c.cid for c in criteria}, problems)
    if not criteria:
        return SpecCheck(None, tuple(problems))
    spec = Spec(goals, tuple(criteria), assumptions, out_of_scope, size_reason, milestones, changed)
    return SpecCheck(spec, tuple(problems))


def _milestones(
    value: object, ids: Sequence[str], problems: list[str], stored: bool
) -> tuple[Milestone, ...]:
    """Milestones in build order; required above `MILESTONE_MAX` criteria (B2)."""
    items = as_list(value) or []
    if not items:
        if len(ids) > MILESTONE_MAX and not stored:
            problems.append(
                f"{len(ids)} criteria need `milestones`: groups of at most {MILESTONE_MAX} "
                "criteria in build order, each a working step the user could try"
            )
        return ()
    out: list[Milestone] = []
    seen: dict[str, str] = {}
    for n, item in enumerate(items, start=1):
        entry = as_object(item) or {}
        name = entry.get("name")
        why = text_problem(name, MAX_MILESTONE_NAME)
        if why or not isinstance(name, str):
            problems.append(f"milestone {n}: `name` {why or 'must be text'}")
            continue
        listed = [c for c in as_list(entry.get("criteria")) or [] if isinstance(c, str)]
        if not listed:
            problems.append(f"milestone {n} ({name.strip()}) lists no criteria")
        if len(listed) > MILESTONE_MAX:
            problems.append(
                f"milestone {n} ({name.strip()}) has {len(listed)} criteria; at most "
                f"{MILESTONE_MAX}: split it"
            )
        for cid in listed:
            if cid not in ids:
                problems.append(f"milestone {n} names {cid}, which is not a criterion")
            elif cid in seen:
                problems.append(f"{cid} is in both {seen[cid]!r} and {name.strip()!r}")
            else:
                seen[cid] = name.strip()
        out.append(Milestone(name.strip(), tuple(c for c in listed if c in ids)))
    missing = [c for c in ids if c not in seen]
    if missing:
        problems.append("no milestone has " + ", ".join(missing) + "; put each criterion in one")
    return tuple(out)


def spec_to_json(spec: Spec) -> str:
    return json.dumps(
        {
            "goals": list(spec.goals),
            "criteria": [
                {
                    "id": c.cid,
                    "text": c.text,
                    "check": c.check.value,
                    "manual_reason": c.manual_reason,
                    "source": c.source.value,
                    "why": c.why,
                }
                for c in spec.criteria
            ],
            "assumptions": list(spec.assumptions),
            "out_of_scope": list(spec.out_of_scope),
            "size_reason": spec.size_reason,
            "milestones": [{"name": m.name, "criteria": list(m.criteria)} for m in spec.milestones],
            "changed_criteria": [{"id": cid, "why": why} for cid, why in spec.changed],
        },
        ensure_ascii=False,
    )


def _changed(value: object, ids: set[str], problems: list[str]) -> tuple[tuple[str, str], ...]:
    """B6: `changed_criteria`, each an earlier criterion's id and why it changes."""
    if value is None:
        return ()
    items = as_list(value)
    if items is None:
        problems.append("`changed_criteria` must be a list of {id, why}")
        return ()
    out: list[tuple[str, str]] = []
    for item in items:
        entry = as_object(item) or {}
        cid, why = entry.get("id"), entry.get("why")
        if not isinstance(cid, str) or cid not in ids:
            problems.append(f"changed_criteria: {cid!r} is not a criterion")
        elif not isinstance(why, str) or not why.strip():
            problems.append(f"changed_criteria: {cid} needs `why`: what changes and why")
        else:
            out.append((cid, why.strip()))
    return tuple(out)


def reopen_problems(old: Spec, new: Spec) -> list[str]:
    """What a reopened project's spec must keep from the spec ARK built (B6, FR-51).

    Every earlier criterion keeps its id and wording unless `changed_criteria`
    names it; the earlier milestones stay as they were, without the changed
    criteria; the new and changed criteria go in milestones after them.
    """
    problems: list[str] = []
    changed = {cid for cid, _ in new.changed}
    by_id = {c.cid: c for c in new.criteria}
    old_ids = set(old.ids())
    for cid in sorted(changed - old_ids):
        problems.append(f"changed_criteria: {cid} is new, not an earlier criterion")
    for c in old.criteria:
        now = by_id.get(c.cid)
        if now is None:
            problems.append(
                f"{c.cid} was built and must stay; to change it, keep {c.cid} and list it in "
                "`changed_criteria` with the reason"
            )
        elif c.cid not in changed and (now.text, now.check) != (c.text, c.check):
            problems.append(
                f"{c.cid} must stay exactly as built ({c.text!r}); to change it, list it in "
                "`changed_criteria` with the reason"
            )
    earlier = old.milestone_list()
    current = new.milestone_list()
    if len(current) <= len(earlier):
        problems.append(f"add the new work as milestones after the {len(earlier)} earlier one(s)")
        return problems
    for n, (was, now_m) in enumerate(zip(earlier, current, strict=False), start=1):
        kept = tuple(cid for cid in was.criteria if cid not in changed)
        if now_m.criteria != kept:
            problems.append(
                f"milestone {n} was built with {', '.join(kept) or 'no criteria'}; keep it so "
                "(changed criteria move to a new milestone)"
            )
    return problems


#: B7: what an HTTP API's or web app's spec must test, as a word each criterion uses.
WEB_SAFETY: tuple[tuple[str, str], ...] = (
    ("nosniff", "every response sends `X-Content-Type-Options: nosniff`"),
    ("413", "a request body over 1 MB is answered with 413"),
    ("400", "malformed input (bad JSON, a missing field) is answered with 400, never 500"),
    ("traceback", "no error response contains a traceback or a file path"),
)


#: B10a: what a mobile app (an installable web app) adds to a web app's safety criteria.
MOBILE_SAFETY: tuple[tuple[str, str], ...] = (
    ("offline", "after the first visit the app opens offline (its service worker caches it)"),
)
#: B10b: what a desktop app's spec must test.
DESKTOP_SAFETY: tuple[tuple[str, str], ...] = (
    ("invalid", "invalid input in a field is reported in the window, never a crash"),
)
#: B11: what a machine learning project's spec must test.
ML_SAFETY: tuple[tuple[str, str], ...] = (
    ("seed", "training twice with the same seed gives the same model and metrics"),
    ("held", "quality is measured on held-out data the model never trained on"),
)
#: B10a: the kinds tested in a browser, whose projects get ARK's page-check helper.
BROWSER_KINDS = ("web_app", "mobile_app")
#: B9c: what a data pipeline's spec must test.
DATA_SAFETY: tuple[tuple[str, str], ...] = (
    ("invalid", "an invalid input record is reported with its position, never silently dropped"),
    ("twice", "running the pipeline twice on the same input gives the same output"),
    ("empty", "an empty input gives a valid empty output, not an error"),
)
#: B9c: what a security tool's spec must test.
TOOL_SAFETY: tuple[tuple[str, str], ...] = (
    ("malformed", "malformed or hostile input is reported, never a crash or a traceback"),
    ("exit code", "the exit code is 0 for a clean run and 1 when there are findings"),
)
#: B9d: what infrastructure code's spec must test.
INFRA_SAFETY: tuple[tuple[str, str], ...] = (
    ("invalid", "an invalid input variable is refused by a validation rule"),
)
#: The safety criteria each project kind needs, and what ARK calls that kind there.
KIND_SAFETY: Mapping[str, tuple[str, tuple[tuple[str, str], ...]]] = {
    "http_api": ("server", WEB_SAFETY),
    "web_app": ("server", WEB_SAFETY),
    "mobile_app": ("mobile app", WEB_SAFETY + MOBILE_SAFETY),
    "desktop_app": ("desktop app", DESKTOP_SAFETY),
    "ml_model": ("machine learning project", ML_SAFETY),
    "data_pipeline": ("data pipeline", DATA_SAFETY),
    "security_tool": ("security tool", TOOL_SAFETY),
    "infrastructure": ("infrastructure project", INFRA_SAFETY),
}


def safety_problems(spec: Spec, kind: str) -> list[str]:
    """B7, B9c: the safety criteria this kind of project needs, if its spec lacks them."""
    if kind not in KIND_SAFETY:
        return []
    name, required = KIND_SAFETY[kind]
    tested = " ".join(c.text.lower() for c in spec.criteria if c.check is CheckMethod.TEST)
    return [
        f"add a `safety` criterion (check: test) that {what} (ARK requires it of every "
        f"{name} it builds)"
        for word, what in required
        if word not in tested
    ]


def spec_from_json(raw: str) -> Spec:
    obj = as_object(json.loads(raw))
    checked = check_spec(obj or {}, stored=True)
    if checked.spec is None or checked.problems:
        raise ValueError("stored spec does not parse: " + "; ".join(checked.problems))
    return checked.spec


def render_spec(
    spec: Spec,
    *,
    title: str,
    intake_assumptions: Sequence[str],
    research_note: str,
) -> str:
    """`SPEC.md`, rendered by ARK (FR-06)."""
    lines = [f"# Spec: {title}", "", "## Goals", ""]
    lines += [f"- {g}" for g in spec.goals]
    lines += ["", "## Acceptance criteria", ""]
    for c in spec.criteria:
        how = "automated test" if c.check is CheckMethod.TEST else f"manual: {c.manual_reason}"
        why = f": {c.why}" if c.why else ""
        lines.append(f"- **{c.cid}** {c.text} *(check: {how}; from: {c.source.value}{why})*")
    if spec.size_reason:
        lines += ["", f"Why {len(spec.criteria)} criteria: {spec.size_reason}"]
    if spec.milestones:
        lines += ["", "## Milestones", "", "Built, checked and accepted in this order:", ""]
        lines += [
            f"{n}. **{m.name}**: {', '.join(m.criteria)}"
            for n, m in enumerate(spec.milestones, start=1)
        ]
    lines += ["", "## Assumptions", ""]
    every = [*intake_assumptions, *spec.assumptions]
    lines += [f"- {a}" for a in every] or ["- None."]
    lines += ["", "## Out of scope", ""]
    lines += [f"- {o}" for o in spec.out_of_scope] or ["- Nothing listed."]
    lines += ["", "## Research", "", research_note]
    return "\n".join(lines) + "\n"


__all__ = [
    "BROWSER_KINDS",
    "MAX_CRITERIA",
    "MILESTONE_MAX",
    "SIZE_WARNING",
    "VAGUE_WORDS",
    "WEB_SAFETY",
    "CheckMethod",
    "Criterion",
    "Milestone",
    "Source",
    "Spec",
    "SpecCheck",
    "check_spec",
    "render_spec",
    "reopen_problems",
    "safety_problems",
    "spec_from_json",
    "spec_to_json",
    "vague_words",
]
