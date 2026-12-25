"""Intake: new project, scope check, clarifying questions and answers (S4.2).

PRD FR-03 to FR-05; ARCHITECTURE §5. Each step reads the run's stored events
and writes its result as events in one transaction with any state change, so
a crash between steps loses at most the model call in progress.

Steps, in order:

1. `create_project`: the directory must be missing or empty; the run starts in
   Intake with the brief, depth and attached files stored as events.
2. `check_scope`: one small model call classifies the brief; code decides
   whether this ARK supports it, and declines it if not (FR-04).
3. `ask_questions`: the lead writes at most five questions (FR-05).
4. `answer_questions`: skipped questions become assumptions; the run moves to
   Research.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path

from ark.agent.research import questions_prompt, scope_prompt
from ark.agent.roles import SessionKind, role_config
from ark.agent.tools import ToolDef
from ark.app.limits import SessionCompleted, run_limited_session
from ark.app.routing import RoleModels
from ark.domain.errors import IllegalTransition, StaleState
from ark.domain.ids import ProjectId, RunId, StateVersion, TaskId
from ark.domain.intake import (
    IntakeError,
    NewProject,
    Question,
    ResearchDepth,
    ResearchFile,
    ScopeVerdict,
    SupportedScope,
    as_object,
    judge_scope,
    parse_questions,
    questions_from_json,
    questions_to_json,
    render_answers,
    resolve_answers,
)
from ark.domain.limits import LimitConfig
from ark.domain.ports import (
    Advisories,
    AgentRunner,
    PackageIndex,
    PageReader,
    SkillLibrary,
    Store,
    TextHelper,
)
from ark.domain.run import RunEvent, RunState, new_run
from ark.domain.run import apply as apply_run
from ark.domain.values import (
    Event,
    Finished,
    Role,
    SessionEvent,
    SessionResult,
    SessionSpec,
    StateChange,
    TextJob,
)
from ark.domain.vetting import VettingRules
from ark.verify.pack import load_pack

RunnerFactory = Callable[[tuple[ToolDef, ...]], AgentRunner]
Clock = Callable[[], datetime]

POINT = 1_000_000
INTAKE_TASK = TaskId("intake")
#: FR-04: the scope check is one small call.
SCOPE_CAP = 2 * POINT
QUESTIONS_CAP = 6 * POINT
#: Everything intake may use, retries included.
INTAKE_LIMIT = 20 * POINT


@dataclass(frozen=True)
class StageDeps:
    """Ports and settings the intake and research steps need."""

    store: Store
    runner_factory: RunnerFactory
    scope: SupportedScope
    run_limit_micropoints: int
    models: RoleModels = field(default_factory=RoleModels)
    skill_library: SkillLibrary | None = None
    #: ADR-023: research reads public pages through ARK, if given.
    page_reader: PageReader | None = None
    #: Design vetting (S4.3): PyPI and OSV facts, and each language's pack rules.
    package_index: PackageIndex | None = None
    vetting: Mapping[str, VettingRules] = field(default_factory=lambda: {})
    clock: Clock = field(default=lambda: datetime.now(UTC))
    #: B4b: a package index per other language (npm for TypeScript). Python uses
    #: `package_index`.
    package_indexes: Mapping[str, PackageIndex] = field(default_factory=lambda: {})
    #: B7: OSV, for the handover's audit of every locked package version.
    advisories: Advisories | None = None
    #: B8: an optional local model for small text-only jobs (the scope check).
    text_helper: TextHelper | None = None


def project_kind(events: Sequence[Event]) -> str:
    """The project kind intake's scope check chose ("" before it ran)."""
    scope = intake_facts(events).scope
    return scope.kind if scope is not None else ""


def index_for(deps: StageDeps, language: str) -> PackageIndex | None:
    """The package index that vets `language`'s packages, if this ARK has one."""
    if language in deps.package_indexes:
        return deps.package_indexes[language]
    return deps.package_index if language == "python" else None


def scope_from_packs(packs_dir: Path) -> SupportedScope:
    """What this ARK builds, read from every stack pack under `packs_dir` (NFR-11)."""
    packs = [load_pack(d) for d in sorted(packs_dir.iterdir()) if (d / "pack.toml").is_file()]
    return supported_scope([(p.id, p.project_kinds) for p in packs])


def supported_scope(packs: Sequence[tuple[str, Sequence[tuple[str, str]]]]) -> SupportedScope:
    """What this ARK builds, from its packs: `(pack id, project kinds)` pairs."""
    kinds: dict[str, str] = {}
    languages: list[str] = []
    for pack_id, pack_kinds in packs:
        if pack_kinds:
            languages.append(pack_id)
        for kind_id, kind_name in pack_kinds:
            kinds.setdefault(kind_id, kind_name)
    if not kinds or not languages:
        raise ValueError("no stack pack declares a project kind")
    return SupportedScope(kinds, tuple(languages))


# ------------------------------------------------------------------ reading stored facts


@dataclass(frozen=True)
class IntakeFacts:
    """What the run's events say about intake so far."""

    name: str
    brief: str
    depth: ResearchDepth
    check_research_files: bool
    research_files: tuple[ResearchFile, ...]
    scope: ScopeVerdict | None
    questions: tuple[Question, ...] | None
    answers_text: str | None


def _str(payload: Mapping[str, object], key: str) -> str:
    value = payload.get(key)
    return value if isinstance(value, str) else ""


def intake_facts(events: Sequence[Event]) -> IntakeFacts:
    """Read the intake events. Later events of a kind replace earlier ones."""
    brief_ev = next((e for e in events if e.kind == "intake.brief"), None)
    if brief_ev is None:
        raise IntakeError("this run has no brief")
    p = brief_ev.payload
    files = tuple(
        ResearchFile(_str(e.payload, "name"), _str(e.payload, "text"))
        for e in events
        if e.kind == "intake.research_file"
    )
    scope: ScopeVerdict | None = None
    questions: tuple[Question, ...] | None = None
    answers: str | None = None
    for e in events:
        q = e.payload
        if e.kind == "intake.scope":
            scope = ScopeVerdict(
                q.get("supported") is True,
                _str(q, "kind"),
                _str(q, "language"),
                _str(q, "reason"),
                q.get("language_assumed") is True,
            )
        elif e.kind == "intake.questions":
            questions = questions_from_json(_str(q, "questions"))
        elif e.kind == "intake.answers":
            answers = _str(q, "text")
    return IntakeFacts(
        name=_str(p, "name"),
        brief=_str(p, "brief"),
        depth=ResearchDepth(_str(p, "depth")),
        check_research_files=p.get("check_research_files") is True,
        research_files=files,
        scope=scope,
        questions=questions,
        answers_text=answers,
    )


def intake_assumptions(events: Sequence[Event]) -> list[str]:
    """Assumptions intake made: skipped questions and an assumed language (FR-05)."""
    facts = intake_facts(events)
    out: list[str] = []
    if facts.scope is not None and facts.scope.language_assumed:
        out.append(f"Language: {facts.scope.language} (the brief named none).")
    answered: dict[str, object] = {}
    for e in events:
        if e.kind == "intake.answers":
            raw = e.payload.get("answers")
            parsed = as_object(json.loads(raw)) if isinstance(raw, str) else None
            answered = parsed or {}
    for q in facts.questions or ():
        if answered.get(q.qid) is None:
            prefix = "ARK chose this reading: " if q.contradiction else ""
            out.append(f"{q.text} (skipped) {prefix}{q.if_skipped}")
    return out


# ------------------------------------------------------------------ step 1


def create_project(
    store: Store,
    project_dir: Path,
    request: NewProject,
    *,
    project_id: ProjectId | None = None,
    run_id: RunId | None = None,
) -> tuple[ProjectId, RunId]:
    """FR-03: register a project and start its run in Intake.

    The directory must be missing or empty; otherwise nothing changes. A
    missing directory is created, and removed again if the store refuses.
    """
    if not project_dir.is_absolute():
        raise IntakeError(f"the project directory must be an absolute path: {project_dir}")
    if project_dir.exists():
        if not project_dir.is_dir():
            raise IntakeError(f"{project_dir} is a file, not a directory")
        if any(project_dir.iterdir()):
            raise IntakeError(f"{project_dir} is not empty; choose a missing or empty directory")
        created = False
    else:
        project_dir.mkdir(parents=True)
        created = True
    pid = project_id or ProjectId(f"proj-{uuid.uuid4().hex[:12]}")
    rid = run_id or RunId(f"run-{uuid.uuid4().hex[:12]}")
    events = [
        Event(
            "intake.brief",
            {
                "name": request.name,
                "brief": request.brief,
                "depth": request.depth.value,
                "check_research_files": request.check_research_files,
                "research_files": len(request.research_files),
            },
        ),
        *(
            Event(
                "intake.research_file",
                {
                    "name": f.name,
                    "text": f.text,
                    "sha256": hashlib.sha256(f.text.encode("utf-8")).hexdigest(),
                },
            )
            for f in request.research_files
        ),
    ]
    try:
        store.add_project(pid, request.name, str(project_dir))
        store.add_run(rid, pid, new_run(), {}, events)
    except Exception:
        if created:
            project_dir.rmdir()
        raise
    return pid, rid


# ------------------------------------------------------------------ model calls


class StepStatus(StrEnum):
    DONE = "done"
    DECLINED = "declined"
    FAILED = "failed"  # model output unusable; the user can try again
    STOPPED = "stopped"  # the session did not finish (limit, plan, provider)


@dataclass(frozen=True)
class StepOutcome:
    status: StepStatus
    detail: str = ""


def _text_session(
    deps: StageDeps,
    run_id: RunId,
    *,
    model: str,
    role: Role,
    prompt: str,
    cap: int,
    effort_kind: SessionKind | None,
) -> tuple[SessionResult | None, str]:
    """One no-tool, one-turn session; returns its result and reply text."""
    texts: list[str] = []

    def on_event(ev: SessionEvent) -> None:
        if ev.kind == "text":
            texts.append(ev.data.get("text", ""))

    spec = SessionSpec(
        model=model,
        role=role,
        prompt=prompt,
        tools=(),
        max_turns=1,
        point_cap_micropoints=cap,
        effort=role_config(effort_kind).effort if effort_kind is not None else "low",
    )
    config = LimitConfig(
        run_limit_micropoints=deps.run_limit_micropoints,
        task_limit_micropoints=INTAKE_LIMIT,
        session_cap_micropoints=cap,
    )
    outcome = run_limited_session(
        deps.store,
        deps.runner_factory(()),
        run_id,
        INTAKE_TASK,
        spec,
        config,
        clock=deps.clock,
        on_event=on_event,
    )
    if not isinstance(outcome, SessionCompleted):
        return None, ""
    return outcome.result, "\n".join(texts)


def _append(store: Store, run_id: RunId, events: Sequence[Event], event: RunEvent | None) -> None:
    record = store.load_run(run_id)
    status = apply_run(record.status, event) if event is not None else None
    store.append(events, StateChange(run_id=run_id, run=status, expected_version=record.version))


def _require_intake(store: Store, run_id: RunId) -> None:
    state = store.load_run(run_id).status.state
    if state is not RunState.INTAKE:
        raise IllegalTransition("run", state, RunEvent.INTAKE_ACCEPTED, "the run is not in Intake")


def check_scope(deps: StageDeps, run_id: RunId) -> StepOutcome:
    """FR-04: one small call; code declines kinds or languages no pack supports."""
    _require_intake(deps.store, run_id)
    facts = intake_facts(deps.store.load_events(run_id))
    if facts.scope is not None:
        return StepOutcome(StepStatus.DONE, "scope already checked")
    prompt = scope_prompt(facts.brief)
    verdict = None
    reply = ""
    if deps.text_helper is not None:
        # B8: a local model answers this small classification for no points; a reply
        # ARK cannot read falls back to the Claude session below.
        local = deps.text_helper.complete(TextJob("scope", prompt))
        if isinstance(local, str):
            verdict = judge_scope(local, deps.scope)
            reply = local
    if verdict is None:
        result, reply = _text_session(
            deps,
            run_id,
            model=deps.models.light_worker,
            role=Role.LIGHT_WORKER,
            prompt=prompt,
            cap=SCOPE_CAP,
            effort_kind=None,
        )
        if not isinstance(result, Finished):
            return StepOutcome(StepStatus.STOPPED, "the scope check did not finish")
        verdict = judge_scope(reply, deps.scope)
    if verdict is None:
        _append(deps.store, run_id, [Event("intake.scope_failed", {"reply": reply[:2000]})], None)
        return StepOutcome(StepStatus.FAILED, "the scope check's reply could not be read")
    event = Event(
        "intake.scope",
        {
            "supported": verdict.supported,
            "kind": verdict.kind,
            "language": verdict.language,
            "reason": verdict.reason,
            "language_assumed": verdict.language_assumed,
            "message": verdict.message(deps.scope),
        },
    )
    if verdict.supported:
        _append(deps.store, run_id, [event], None)
        return StepOutcome(StepStatus.DONE, verdict.message(deps.scope))
    declined = Event("run.declined", {"reason": verdict.message(deps.scope)})
    _append(deps.store, run_id, [event, declined], RunEvent.TYPE_UNSUPPORTED)
    return StepOutcome(StepStatus.DECLINED, verdict.message(deps.scope))


#: FR-05 retry: one more call if the first reply breaks the question rules.
QUESTION_CALLS = 2


def ask_questions(deps: StageDeps, run_id: RunId) -> StepOutcome:
    """FR-05: at most five questions in one batch. No questions moves on at once."""
    _require_intake(deps.store, run_id)
    facts = intake_facts(deps.store.load_events(run_id))
    if facts.scope is None or not facts.scope.supported:
        raise IntakeError("check the scope before asking questions")
    if facts.questions is not None:
        return StepOutcome(StepStatus.DONE, "questions already asked")
    prompt = questions_prompt(facts.brief, deps.scope, facts.scope.kind, facts.scope.language)
    problems: tuple[str, ...] = ()
    for _ in range(QUESTION_CALLS):
        result, reply = _text_session(
            deps,
            run_id,
            model=deps.models.lead,
            role=Role.LEAD,
            prompt=prompt,
            cap=QUESTIONS_CAP,
            effort_kind=SessionKind.RESEARCH,
        )
        if not isinstance(result, Finished):
            return StepOutcome(StepStatus.STOPPED, "the questions session did not finish")
        checked = parse_questions(reply)
        if checked.ok:
            event = Event(
                "intake.questions",
                {
                    "questions": questions_to_json(checked.questions),
                    "count": len(checked.questions),
                },
            )
            _append(deps.store, run_id, [event], None)
            if not checked.questions:
                answer_questions(deps.store, run_id, {})
            return StepOutcome(StepStatus.DONE, f"{len(checked.questions)} questions")
        problems = checked.problems
        _append(
            deps.store,
            run_id,
            [Event("intake.questions_failed", {"problems": "; ".join(problems)[:2000]})],
            None,
        )
        prompt = (
            prompt
            + "\n\nYour last reply broke these rules; reply again with one JSON object:\n"
            + "\n".join(f"- {p}" for p in problems)
        )
    return StepOutcome(StepStatus.FAILED, "; ".join(problems))


def answer_questions(
    store: Store,
    run_id: RunId,
    answers: Mapping[str, str],
    *,
    expected_version: StateVersion | None = None,
) -> str:
    """FR-05: record answers (blank means skipped) and move the run to Research."""
    record = store.load_run(run_id)
    if expected_version is not None and record.version != expected_version:
        raise StaleState("the run changed since the questions were shown")
    _require_intake(store, run_id)
    facts = intake_facts(store.load_events(run_id))
    if facts.questions is None:
        raise IntakeError("there are no questions to answer yet")
    resolved = resolve_answers(facts.questions, answers)
    text = render_answers(resolved)
    event = Event(
        "intake.answers",
        {
            "answers": json.dumps({r.question.qid: r.answer for r in resolved}),
            "skipped": sum(1 for r in resolved if r.answer is None),
            "text": text,
        },
    )
    status = apply_run(record.status, RunEvent.INTAKE_ACCEPTED)
    store.append([event], StateChange(run_id=run_id, run=status, expected_version=record.version))
    return text


__all__ = [
    "INTAKE_TASK",
    "IntakeFacts",
    "RunnerFactory",
    "StageDeps",
    "StepOutcome",
    "StepStatus",
    "answer_questions",
    "ask_questions",
    "check_scope",
    "create_project",
    "index_for",
    "intake_assumptions",
    "intake_facts",
    "project_kind",
    "scope_from_packs",
    "supported_scope",
]
