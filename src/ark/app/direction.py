"""Spec, design and the direction gate (S4.3; PRD FR-06, FR-08, FR-09, FR-45, FR-46).

- `run_spec` (run in Spec): a lead session writes the spec; code checks it.
- `run_design` (run in Design): a lead session compares options and writes
  the design; code checks the structure (ARCHITECTURE §5.2) and vets the
  chosen packages; an independent session reviews it. ARK renders `SPEC.md`,
  `ARCHITECTURE.md` and the decision records, adds a gate note (changes since
  the last version, criteria the user did not ask for, package warnings,
  review findings) and asks for the direction approval, bound to the hash of
  all of it (FR-09).
- `settle_direction`: approve moves to Planning and records the module
  boundary rules the verifier enforces from then on; request changes goes
  back to the spec with the user's note; stop cancels the run.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Mapping, MutableMapping, Sequence
from dataclasses import dataclass
from enum import StrEnum

from ark.agent.direction import (
    CRITIQUE_SCHEMA,
    DESIGN_SCHEMA,
    SPEC_SCHEMA,
    SUBMIT_CRITIQUE,
    SUBMIT_DESIGN,
    SUBMIT_SPEC,
    Submissions,
    build_checked_submit,
    critique_prompt,
    design_prompt,
    spec_prompt,
)
from ark.agent.roles import SessionKind, role_config
from ark.agent.tools import ToolDef
from ark.app.intake import StageDeps, index_for, intake_assumptions, intake_facts
from ark.app.limits import SessionCompleted, run_limited_session
from ark.app.reopen import built_spec, project_base, reopen_brief, reopened, since_reopen
from ark.app.research import latest_brief, prepare_stage_skills, record_loads
from ark.app.vetting import Vetting, vet_design
from ark.domain.approvals import ApprovalKind, Decision, content_hash, document_changes
from ark.domain.critique import blockers, check_critique, findings_from_json, findings_to_json
from ark.domain.design import (
    BoundaryRules,
    Design,
    check_design,
    design_to_json,
    render_architecture,
    render_decisions,
)
from ark.domain.errors import IllegalTransition
from ark.domain.ids import ApprovalId, RunId, TaskId
from ark.domain.intake import as_list, as_object
from ark.domain.limits import LimitConfig
from ark.domain.redaction import stored_text_problems
from ark.domain.research import brief_from_json, links_in_text
from ark.domain.run import RunEvent, RunState
from ark.domain.run import apply as apply_run
from ark.domain.spec import (
    Spec,
    check_spec,
    render_spec,
    reopen_problems,
    safety_problems,
    spec_from_json,
    spec_to_json,
)
from ark.domain.values import (
    ApprovalRecord,
    Capped,
    Event,
    Finished,
    Role,
    SessionSpec,
    Stage,
    StateChange,
)
from ark.domain.vetting import PackageFacts

POINT = 1_000_000
SPEC_LIMIT = 15 * POINT
DESIGN_LIMIT = 60 * POINT
SPEC_TURNS = 16
DESIGN_TURNS = 24
#: One session to fix review blockers: a partial resubmission, so smaller.
FIX_LIMIT = 30 * POINT
FIX_TURNS = 12
#: The independent review (critique-N), one per design version. A large design
#: (e8 tar extraction, dev set) took over 12.8 points to review, past the old
#: 15-point limit's 11.25 cap, so the gate opened unreviewed.
CRITIQUE_LIMIT = 25 * POINT
CRITIQUE_TURNS = 10
SPEC_DOC = "SPEC.md"
ARCH_DOC = "ARCHITECTURE.md"
#: What ARK adds at the gate: changes, warnings, review. Hashed, never written to the project.
GATE_NOTE = "ARK gate notes"


class StepResult(StrEnum):
    DONE = "done"  # moved to the next state
    RETRY = "retry"  # no acceptable submission; the user can try again
    STOPPED = "stopped"  # the session did not finish; the run is paused
    WAITING = "waiting"  # the direction gate waits for the user
    CANCELLED = "cancelled"


@dataclass(frozen=True)
class DirectionOutcome:
    result: StepResult
    detail: str = ""
    approval_id: ApprovalId | None = None


def _append(
    deps: StageDeps, run_id: RunId, events: Sequence[Event], event: RunEvent | None
) -> None:
    record = deps.store.load_run(run_id)
    status = apply_run(record.status, event) if event is not None else None
    deps.store.append(
        events, StateChange(run_id=run_id, run=status, expected_version=record.version)
    )


def _require(deps: StageDeps, run_id: RunId, state: RunState, event: RunEvent) -> None:
    current = deps.store.load_run(run_id).status.state
    if current is not state:
        raise IllegalTransition("run", current, event, f"the run is not in {state.value}")


# ------------------------------------------------------------------ inputs


def research_context(events: Sequence[Event]) -> tuple[str, tuple[str, ...] | None]:
    """The research text later sessions read, and the links a design may cite.

    None for the links means research was skipped: there is nothing to cite.
    """
    facts = intake_facts(events)
    file_links = tuple(u for f in facts.research_files for u in links_in_text(f.text))
    found = latest_brief(events)
    if found is not None:
        brief_ev = next(e for e in reversed(events) if e.kind == "research.brief")
        brief = brief_from_json(str(brief_ev.payload["brief"]))
        return found[1], (*brief.links(), *file_links)
    if facts.research_files:
        text = "\n\n".join(f"## {f.name}\n\n{f.text}" for f in facts.research_files)
        return "The user's own research files:\n\n" + text, file_links
    return "Research was skipped at the user's request.", None


def _research_note(events: Sequence[Event]) -> str:
    found = latest_brief(events)
    if found is not None:
        day = found[2].isoformat() if found[2] is not None else "unknown date"
        return f"Research brief, verdict {found[0]}, read on {day}."
    if intake_facts(events).research_files:
        return "Research is the user's own files."
    return "Research was skipped at the user's request; this spec rests on the brief and answers."


def latest_spec(events: Sequence[Event]) -> tuple[Spec, str] | None:
    for e in reversed(events):
        if e.kind == "spec.written":
            return spec_from_json(str(e.payload["spec"])), str(e.payload["markdown"])
    return None


def _change_notes(events: Sequence[Event]) -> list[str]:
    return [
        str(e.payload.get("note") or "")
        for e in since_reopen(events)
        if e.kind == "direction.changes_requested"
    ]


def built_design(events: Sequence[Event]) -> Mapping[str, object] | None:
    """The design a reopened project was built with (B6), as stored; None otherwise."""
    if not reopened(events):
        return None
    base = project_base(events)
    if base < 0:
        return None
    approval = events[base].payload.get("approval_id")
    written = next(
        (
            e
            for e in reversed(events[:base])
            if e.kind == "design.written" and e.payload.get("approval_id") == approval
        ),
        None,
    )
    return as_object(json.loads(str(written.payload["design"]))) if written else None


def kept_module_problems(built: Mapping[str, object], raw: Mapping[str, object]) -> list[str]:
    """B6: a reopened project's design keeps every module it was built with."""

    def packages(design: Mapping[str, object]) -> set[str]:
        found: set[str] = set()
        for m in as_list(design.get("modules")) or []:
            package = (as_object(m) or {}).get("package")
            if isinstance(package, str):
                found.add(package.strip())
        return found

    missing = sorted(packages(built) - packages(raw))
    return [
        f"module {m} was built and must stay (with its interfaces); add new modules beside it"
        for m in missing
    ]


def approved_boundaries(events: Sequence[Event]) -> BoundaryRules | None:
    """The module rules from the latest direction approval, for the verifier (FR-46)."""
    for e in reversed(events):
        if e.kind == "direction.approved":
            return BoundaryRules.from_json(str(e.payload["boundaries"]))
    return None


# ------------------------------------------------------------------ sessions


def lead_session(
    deps: StageDeps,
    run_id: RunId,
    *,
    task_id: TaskId,
    tools: tuple[ToolDef, ...],
    prompt: str,
    limit: int,
    turns: int,
    kind: SessionKind,
) -> SessionCompleted | None:
    # A spec or design turn can write a lot; a quarter of the limit is kept back
    # so the one turn the SDK may run past the cap cannot pass the limit.
    cap = limit - max(3 * POINT, limit // 4)
    spec = SessionSpec(
        model=deps.models.lead,
        role=Role.LEAD,
        prompt=prompt,
        tools=tuple(t.name for t in tools),
        max_turns=turns,
        point_cap_micropoints=cap,
        effort=role_config(kind).effort,
    )
    config = LimitConfig(
        run_limit_micropoints=deps.run_limit_micropoints,
        task_limit_micropoints=limit,
        session_cap_micropoints=cap,
    )
    outcome = run_limited_session(
        deps.store, deps.runner_factory(tools), run_id, task_id, spec, config, clock=deps.clock
    )
    return outcome if isinstance(outcome, SessionCompleted) else None


def why_none(
    outcome: SessionCompleted | None, record: Submissions, *, session: str, thing: str
) -> str:
    """Why a session left nothing accepted; says when the point cap was the cause."""
    if outcome is None or not isinstance(outcome.result, Finished | Capped):
        return f"{session} did not finish"
    if isinstance(outcome.result, Capped):
        if record.rejected:
            return f"{session} reached its point cap before a {thing} passed ARK's checks"
        return f"{session} reached its point cap before sending a {thing}"
    return f"no {thing} passed ARK's checks"


def _no_submission(
    deps: StageDeps, run_id: RunId, kind: str, outcome: SessionCompleted | None, record: Submissions
) -> DirectionOutcome:
    finished = outcome is not None and isinstance(outcome.result, Finished | Capped)
    problems = "; ".join(record.rejected[-1])[:2000] if record.rejected else None
    reason = why_none(outcome, record, session="the session", thing="submission")
    payload: dict[str, str | int | bool | None] = {"reason": reason, "problems": problems}
    if record.rejected and record.last is not None:
        # The last draft and its problems, so a retry continues instead of starting again.
        payload["draft"] = json.dumps(record.last, ensure_ascii=False)
        payload["draft_problems"] = json.dumps(list(record.rejected[-1]), ensure_ascii=False)
    _append(deps, run_id, [Event(f"{kind}.failed", payload)], None)
    return DirectionOutcome(StepResult.RETRY if finished else StepResult.STOPPED, reason)


def run_spec(deps: StageDeps, run_id: RunId) -> DirectionOutcome:
    """FR-06: the spec session; on success the run moves to Design."""
    _require(deps, run_id, RunState.SPEC, RunEvent.SPEC_WRITTEN)
    events = deps.store.load_events(run_id)
    facts = intake_facts(events)
    if facts.scope is None or facts.answers_text is None:
        raise IllegalTransition("run", RunState.SPEC, RunEvent.SPEC_WRITTEN, "intake is incomplete")
    research_text, _ = research_context(events)
    number = 1 + sum(1 for e in events if e.kind == "spec.started")
    task_id = TaskId(f"spec-{number}")
    previous = latest_spec(events)
    record = Submissions()

    built = built_spec(events) if reopened(events) else None

    def check(raw: Mapping[str, object]) -> Sequence[str]:
        checked = check_spec(raw)
        problems = [*checked.problems, *stored_text_problems(raw)]
        if built is not None and checked.spec is not None:
            problems += reopen_problems(built, checked.spec)  # B6: keep what was built
        if checked.spec is not None and facts.scope is not None:
            problems += safety_problems(checked.spec, facts.scope.kind)  # B7, B9c
        return problems

    submit = build_checked_submit(
        SUBMIT_SPEC, "Send the spec. ARK checks it and replies.", SPEC_SCHEMA, check, record
    )

    def build(skills_section: str) -> str:
        return spec_prompt(
            title=facts.name,
            brief=facts.brief,
            answers=facts.answers_text or "",
            research=research_text,
            scope=deps.scope,
            kind=facts.scope.kind if facts.scope else "",
            language=facts.scope.language if facts.scope else "",
            skills_section=skills_section,
            change_notes=_change_notes(events),
            previous_spec=previous[1] if previous else "",
            extension=reopen_brief(events),
            previous_spec_json=spec_to_json(previous[0]) if previous and built else "",
        )

    prompt, skill_tools, loads, _ = prepare_stage_skills(
        deps, run_id, task_id, facts.scope.language, build, Stage.SPEC
    )
    _append(deps, run_id, [Event("spec.started", {"task_id": task_id})], None)
    outcome = lead_session(
        deps,
        run_id,
        task_id=task_id,
        tools=(submit, *skill_tools),
        prompt=prompt,
        limit=SPEC_LIMIT,
        turns=SPEC_TURNS,
        kind=SessionKind.SPEC,
    )
    record_loads(deps, run_id, task_id, loads)
    if record.accepted is None:
        return _no_submission(deps, run_id, "spec", outcome, record)
    checked = check_spec(record.accepted)
    if checked.spec is None:
        return _no_submission(deps, run_id, "spec", outcome, record)
    markdown = render_spec(
        checked.spec,
        title=facts.name,
        intake_assumptions=intake_assumptions(events),
        research_note=_research_note(events),
    )
    written = Event(
        "spec.written",
        {
            "task_id": task_id,
            "spec": spec_to_json(checked.spec),
            "markdown": markdown,
            "criteria": len(checked.spec.criteria),
        },
    )
    _append(deps, run_id, [written], RunEvent.SPEC_WRITTEN)
    return DirectionOutcome(StepResult.DONE, f"{len(checked.spec.criteria)} criteria")


def _pack_guidance(language: str) -> str:
    return (
        f"Stack pack: {language}. Source under `src/`, tests under `tests/`, "
        "checked by the pack's tools."
    )


@dataclass(frozen=True)
class _DesignInputs:
    title: str
    language: str
    kind: str
    spec: Spec
    spec_md: str
    research_text: str
    links: tuple[str, ...] | None


def _design_inputs(deps: StageDeps, events: Sequence[Event]) -> _DesignInputs:
    facts = intake_facts(events)
    found = latest_spec(events)
    if found is None or facts.scope is None:
        raise IllegalTransition("run", RunState.DESIGN, RunEvent.DESIGN_WRITTEN, "no spec yet")
    research_text, links = research_context(events)
    return _DesignInputs(
        facts.name,
        facts.scope.language,
        facts.scope.kind,
        found[0],
        found[1],
        research_text,
        links,
    )


def _check(deps: StageDeps, ins: _DesignInputs, raw: Mapping[str, object]) -> Design | None:
    return check_design(
        raw, criteria=ins.spec.ids(), research_links=ins.links, languages=deps.scope.languages
    ).design


def _vet(
    deps: StageDeps, ins: _DesignInputs, design: Design, cache: MutableMapping[str, PackageFacts]
) -> Vetting:
    return vet_design(
        design,
        rules=deps.vetting.get(ins.language),
        index=index_for(deps, ins.language),
        cache=cache,
        today=deps.clock().date(),
    )


def _round(events: Sequence[Event]) -> Sequence[Event]:
    """Events since the latest spec: one design round, ending at the gate."""
    starts = [i for i, e in enumerate(events) if e.kind == "spec.written"]
    return events[starts[-1] + 1 :] if starts else events


def _design_session(
    deps: StageDeps,
    run_id: RunId,
    ins: _DesignInputs,
    cache: MutableMapping[str, PackageFacts],
    *,
    previous: Mapping[str, object] | None = None,
    blockers: Sequence[str] = (),
    check_problems: Sequence[str] = (),
) -> tuple[SessionCompleted | None, Submissions, TaskId]:
    """One design session; with `previous` and `blockers`, a session that fixes them.

    The submit tool runs the structure check, then the package check, so the
    session gets both kinds of problem back and can fix them in one resubmission.
    """
    events = deps.store.load_events(run_id)
    number = 1 + sum(1 for e in events if e.kind == "design.started")
    task_id = TaskId(f"design-{number}")
    record = Submissions(last=dict(previous) if previous is not None else None)
    built = built_design(events)

    def check(raw: Mapping[str, object]) -> Sequence[str]:
        checked = check_design(
            raw, criteria=ins.spec.ids(), research_links=ins.links, languages=deps.scope.languages
        )
        if checked.design is None:
            return [*checked.problems, *stored_text_problems(raw)]
        kept = kept_module_problems(built, raw) if built is not None else []
        vetted = _vet(deps, ins, checked.design, cache).problems()
        return [*kept, *vetted, *stored_text_problems(raw)]

    submit = build_checked_submit(
        SUBMIT_DESIGN,
        "Send the design. ARK checks its structure and its packages, and replies.",
        DESIGN_SCHEMA,
        check,
        record,
    )

    def build(skills_section: str) -> str:
        return design_prompt(
            title=ins.title,
            spec=ins.spec_md,
            research=ins.research_text,
            scope=deps.scope,
            language=ins.language,
            pack_guidance=_pack_guidance(ins.language),
            skills_section=skills_section,
            previous_design=json.dumps(previous, ensure_ascii=False) if previous else "",
            review_blockers=blockers,
            check_problems=check_problems,
            kind=ins.kind,
            built_design=json.dumps(built, ensure_ascii=False) if built is not None else "",
        )

    prompt, skill_tools, loads, _ = prepare_stage_skills(
        deps, run_id, task_id, ins.language, build, Stage.DESIGN
    )
    fix = previous is not None and bool(blockers)
    continued = previous is not None and not blockers
    _append(
        deps,
        run_id,
        [Event("design.started", {"task_id": task_id, "fix": fix, "continued": continued})],
        None,
    )
    outcome = lead_session(
        deps,
        run_id,
        task_id=task_id,
        tools=(submit, *skill_tools),
        prompt=prompt,
        limit=FIX_LIMIT if previous is not None else DESIGN_LIMIT,
        turns=FIX_TURNS if previous is not None else DESIGN_TURNS,
        kind=SessionKind.DESIGN,
    )
    record_loads(deps, run_id, task_id, loads)
    return outcome, record, task_id


def _accept(
    deps: StageDeps,
    run_id: RunId,
    ins: _DesignInputs,
    task_id: TaskId,
    raw: Mapping[str, object],
    cache: MutableMapping[str, PackageFacts],
    *,
    fix: bool,
    rejected: int = 0,
) -> bool:
    """Record a design that passed both checks, before anything else runs (durable)."""
    design = _check(deps, ins, raw)
    if design is None:
        return False
    vetting = _vet(deps, ins, design, cache)
    accepted = Event(
        "design.accepted",
        {
            "task_id": task_id,
            "design": design_to_json(raw),
            "fix": fix,
            "rejected": rejected,  # submissions sent back before this one
            "vetting": vetting.to_json(),
            "vetting_note": vetting.gate_section(),
        },
    )
    vetted = Event("design.vetted", {"task_id": task_id, "facts": vetting.to_json()})
    _append(deps, run_id, [accepted, vetted], None)
    return True


def _critique(deps: StageDeps, run_id: RunId, ins: _DesignInputs, accepted: Event) -> bool:
    """The independent review of an accepted design. False if it could not run at all."""
    events = deps.store.load_events(run_id)
    number = 1 + sum(1 for e in events if e.kind == "critique.started")
    task_id = TaskId(f"critique-{number}")
    design_task = str(accepted.payload["task_id"])
    design = _check(deps, ins, as_object(json.loads(str(accepted.payload["design"]))) or {})
    if design is None:
        raise ValueError(f"stored design {design_task} no longer passes the check")
    record = Submissions()

    def check(raw: Mapping[str, object]) -> Sequence[str]:
        return [*check_critique(raw, criteria=ins.spec.ids()).problems, *stored_text_problems(raw)]

    submit = build_checked_submit(
        SUBMIT_CRITIQUE,
        "Send the review. ARK checks its shape and replies.",
        CRITIQUE_SCHEMA,
        check,
        record,
    )

    def build(skills_section: str) -> str:
        return critique_prompt(
            title=ins.title,
            spec=ins.spec_md,
            research=ins.research_text,
            architecture=render_architecture(design, title=ins.title),
            checks=str(accepted.payload.get("vetting_note") or ""),
            skills_section=skills_section,
        )

    prompt, skill_tools, loads, _ = prepare_stage_skills(
        deps, run_id, task_id, ins.language, build, Stage.REVIEW
    )
    _append(
        deps,
        run_id,
        [Event("critique.started", {"task_id": task_id, "design_task": design_task})],
        None,
    )
    outcome = lead_session(
        deps,
        run_id,
        task_id=task_id,
        tools=(submit, *skill_tools),
        prompt=prompt,
        limit=CRITIQUE_LIMIT,
        turns=CRITIQUE_TURNS,
        kind=SessionKind.CRITIQUE,
    )
    record_loads(deps, run_id, task_id, loads)
    if outcome is None:
        return False  # blocked by a limit: nothing ran; resuming runs it again
    found = check_critique(record.accepted or {}, criteria=ins.spec.ids()).findings
    if record.accepted is None or found is None:
        reason = why_none(outcome, record, session="the review session", thing="review")
        problems = "; ".join(record.rejected[-1])[:2000] if record.rejected else None
        event = Event(
            "critique.failed",
            {
                "task_id": task_id,
                "design_task": design_task,
                "reason": reason,
                "problems": problems,
            },
        )
    else:
        event = Event(
            "design.critiqued",
            {
                "task_id": task_id,
                "design_task": design_task,
                "findings": findings_to_json(found),
                "blockers": len(blockers(found)),
            },
        )
    _append(deps, run_id, [event], None)
    return True


def _last_draft(round_events: Sequence[Event]) -> tuple[Mapping[str, object] | None, list[str]]:
    """The draft a failed design session left in this round, if the latest failure kept one."""
    failures = [e for e in round_events if e.kind == "design.failed"]
    if not failures or not failures[-1].payload.get("draft"):
        return None, []
    last = failures[-1]
    draft = as_object(json.loads(str(last.payload["draft"])))
    problems = [
        str(p) for p in as_list(json.loads(str(last.payload.get("draft_problems") or "[]"))) or []
    ]
    return draft, problems


def _review_of(round_events: Sequence[Event], design_task: str) -> Event | None:
    for e in reversed(round_events):
        if e.kind in ("design.critiqued", "critique.failed") and (
            e.payload.get("design_task") == design_task
        ):
            return e
    return None


def _blocker_lines(review: Event | None) -> list[str]:
    if review is None or review.kind != "design.critiqued":
        return []
    return [f.line() for f in blockers(findings_from_json(str(review.payload["findings"])))]


def run_design(deps: StageDeps, run_id: RunId) -> DirectionOutcome:
    """FR-45/FR-46: options, comparison, chosen design; review; then the direction gate.

    Each step is recorded before the next starts, so a pause (plan limit, a
    crash) resumes where it stopped and never redoes an accepted design:

    1. the design session, until a design passes the structure and package checks;
    2. an independent review (`critique-N`);
    3. if the review found blockers, one session to fix them, and a second review;
    4. the direction gate, with the review findings and package warnings.
    """
    _require(deps, run_id, RunState.DESIGN, RunEvent.DESIGN_WRITTEN)
    cache: dict[str, PackageFacts] = {}
    while True:
        events = deps.store.load_events(run_id)
        ins = _design_inputs(deps, events)
        current = _round(events)
        accepted = [e for e in current if e.kind == "design.accepted"]
        if not accepted:
            draft, draft_problems = _last_draft(current)
            outcome, record, task_id = _design_session(
                deps, run_id, ins, cache, previous=draft, check_problems=draft_problems
            )
            if record.accepted is None or not _accept(
                deps,
                run_id,
                ins,
                task_id,
                record.accepted,
                cache,
                fix=False,
                rejected=len(record.rejected),
            ):
                return _no_submission(deps, run_id, "design", outcome, record)
            continue
        last = accepted[-1]
        last_task = str(last.payload["task_id"])
        review = _review_of(current, last_task)
        if review is None:
            if not _critique(deps, run_id, ins, last):
                return DirectionOutcome(StepResult.STOPPED, "the review could not start")
            continue
        found = _blocker_lines(review)
        fix_failed = any(
            e.kind == "design.fix_failed" and e.payload.get("design_task") == last_task
            for e in current
        )
        if found and last.payload.get("fix") is not True and not fix_failed:
            previous = as_object(json.loads(str(last.payload["design"]))) or {}
            outcome, record, task_id = _design_session(
                deps, run_id, ins, cache, previous=previous, blockers=found
            )
            if outcome is None:
                return DirectionOutcome(StepResult.STOPPED, "the fix session could not start")
            if record.accepted is None or not _accept(
                deps,
                run_id,
                ins,
                task_id,
                record.accepted,
                cache,
                fix=True,
                rejected=len(record.rejected),
            ):
                failed = Event(
                    "design.fix_failed",
                    {"task_id": task_id, "design_task": last_task, "reason": "no accepted fix"},
                )
                _append(deps, run_id, [failed], None)
            continue
        return _open_gate(deps, run_id, ins, current, last)


def direction_documents(spec_md: str, design: Design, title: str) -> dict[str, str]:
    """Exactly what the direction approval covers (FR-09)."""
    return {
        SPEC_DOC: spec_md,
        ARCH_DOC: render_architecture(design, title=title),
        **render_decisions(design),
    }


def _review_section(current: Sequence[Event], last: Event) -> str:
    last_task = str(last.payload["task_id"])
    review = _review_of(current, last_task)
    lines: list[str] = []
    if last.payload.get("fix") is True:
        earlier = [e for e in current if e.kind == "design.accepted"]
        first = (
            _review_of(current, str(earlier[-2].payload["task_id"])) if len(earlier) > 1 else None
        )
        first_blockers = _blocker_lines(first)
        lines += [
            f"A first review found {len(first_blockers)} blocker(s); the design was revised "
            "once to fix them:",
            *(f"- {b}" for b in first_blockers),
            "",
            "The review of the revised design:",
            "",
        ]
    if review is None or review.kind == "critique.failed":
        why = str(review.payload.get("reason")) if review is not None else "it did not run"
        lines.append(f"No independent review: {why}.")
        return "\n".join(lines)
    found = findings_from_json(str(review.payload["findings"]))
    if not found:
        lines.append("The reviewer found nothing that would make the design fail.")
    lines += [f"- {f.line()}" for f in found]
    fix_failed = any(
        e.kind == "design.fix_failed" and e.payload.get("design_task") == last_task for e in current
    )
    if fix_failed:
        lines += ["", "The design session could not fix the blockers; they stand as written."]
    elif blockers(found) and last.payload.get("fix") is True:
        lines += ["", "These blockers are still open after one fix. Decide whether they matter."]
    return "\n".join(lines)


def _previous_documents(events: Sequence[Event]) -> tuple[str, Mapping[str, str]] | None:
    """What to compare a new gate against: the last approved version, else the last shown."""
    approved = {str(e.payload.get("approval_id")) for e in events if e.kind == "direction.approved"}
    shown = [e for e in events if e.kind == "design.written"]
    for e in reversed(shown):
        if str(e.payload.get("approval_id")) in approved:
            return "the version you approved", _documents_of(e)
    if shown:
        return "the version you were last shown", _documents_of(shown[-1])
    return None


def _documents_of(event: Event) -> dict[str, str]:
    docs = as_object(json.loads(str(event.payload["documents"])))
    return {k: str(v) for k, v in (docs or {}).items()}


def gate_note(
    events: Sequence[Event],
    spec: Spec,
    docs: Mapping[str, str],
    *,
    vetting_note: str,
    review: str,
) -> str:
    """What ARK adds at the direction gate. It is shown first and covered by the hash."""
    lines = ["# What ARK adds at this gate", ""]
    previous = _previous_documents(events)
    if previous is not None:
        lines += [f"## Changes since {previous[0]}", "", document_changes(previous[1], docs), ""]
    asked_not = spec.not_asked()
    lines += ["## Criteria you did not ask for", ""]
    if asked_not:
        lines.append(f"{len(asked_not)} of {len(spec.criteria)} criteria:")
        lines += [
            f"- {c.cid} ({c.source.value}{': ' + c.why if c.why else ''}): {c.text}"
            for c in asked_not
        ]
    else:
        lines.append(f"None: all {len(spec.criteria)} come from your brief or answers.")
    if spec.size_reason:
        lines += ["", f"Why {len(spec.criteria)} criteria: {spec.size_reason}"]
    lines += ["", "## Dependency warnings", "", vetting_note or "None.", ""]
    lines += ["## Independent review", "", review]
    return "\n".join(lines).rstrip() + "\n"


def _open_gate(
    deps: StageDeps,
    run_id: RunId,
    ins: _DesignInputs,
    current: Sequence[Event],
    last: Event,
) -> DirectionOutcome:
    raw = as_object(json.loads(str(last.payload["design"]))) or {}
    design = _check(deps, ins, raw)
    if design is None:
        raise ValueError("the accepted design no longer passes the check")
    events = deps.store.load_events(run_id)
    docs = direction_documents(ins.spec_md, design, ins.title)
    note = gate_note(
        events,
        ins.spec,
        docs,
        vetting_note=str(last.payload.get("vetting_note") or ""),
        review=_review_section(current, last),
    )
    covered = {**docs, GATE_NOTE: note}
    rendered = "\n\n".join(
        f"===== {name} =====\n\n{covered[name]}" for name in [GATE_NOTE, *sorted(docs)]
    )
    approval_id = ApprovalId(f"appr-{uuid.uuid4().hex[:12]}")
    digest = content_hash(ApprovalKind.DIRECTION, covered)
    deps.store.add_approval(
        approval_id,
        run_id,
        ApprovalKind.DIRECTION,
        f"Direction: spec and architecture ({design.recommended})",
        rendered,
        digest,
    )
    written = Event(
        "design.written",
        {
            "task_id": str(last.payload["task_id"]),
            "design": design_to_json(raw),
            "documents": json.dumps(docs, ensure_ascii=False),
            "gate_note": note,
            "recommended": design.recommended,
            "options": len(design.options),
            "boundaries": design.boundaries.to_json(),
            "approval_id": approval_id,
        },
    )
    _append(deps, run_id, [written], RunEvent.DESIGN_WRITTEN)
    return DirectionOutcome(StepResult.WAITING, design.recommended, approval_id)


# ------------------------------------------------------------------ the direction gate


def _direction_approval(deps: StageDeps, run_id: RunId) -> ApprovalRecord | None:
    found = [a for a in deps.store.list_approvals(run_id) if a.kind is ApprovalKind.DIRECTION]
    return found[-1] if found else None


def settle_direction(deps: StageDeps, run_id: RunId) -> DirectionOutcome | None:
    """Apply the user's recorded decision at the direction gate once (FR-08)."""
    approval = _direction_approval(deps, run_id)
    if approval is None or approval.decision is None:
        return None
    if deps.store.load_run(run_id).status.state is not RunState.DIRECTION_GATE:
        return None
    events = deps.store.load_events(run_id)
    if any(
        e.kind == "direction.decided" and e.payload.get("approval_id") == approval.approval_id
        for e in events
    ):
        return None
    written = next(
        (
            e
            for e in reversed(events)
            if e.kind == "design.written" and e.payload.get("approval_id") == approval.approval_id
        ),
        None,
    )
    if written is None:
        return None
    decided = Event(
        "direction.decided",
        {"approval_id": approval.approval_id, "decision": approval.decision.value},
    )
    if approval.decision is Decision.APPROVE:
        extends = reopened(events)
        approved = Event(
            "direction.approved",
            {
                "approval_id": approval.approval_id,
                "content_hash": approval.content_hash,
                "boundaries": str(written.payload["boundaries"]),
                # B6: a reopen's approval extends the project; milestones count on.
                **({"extends": True} if extends else {}),
            },
        )
        dropped = changed_criterion_rulings(events) if extends else []
        _append(deps, run_id, [decided, approved, *dropped], RunEvent.DIRECTION_APPROVED)
        return DirectionOutcome(StepResult.DONE, "direction approved")
    if approval.decision is Decision.REQUEST_CHANGES:
        change = Event("direction.changes_requested", {"note": approval.note})
        _append(deps, run_id, [decided, change], RunEvent.CHANGES_REQUESTED)
        return DirectionOutcome(StepResult.RETRY, "changes requested; the spec is written again")
    stopped = Event("run.stopped", {"reason": "the user stopped at the direction gate"})
    _append(deps, run_id, [decided, stopped], RunEvent.CANCEL)
    return DirectionOutcome(StepResult.CANCELLED, "the user stopped the project")


def changed_criterion_rulings(events: Sequence[Event]) -> list[Event]:
    """B6: the user approved a spec that changes built criteria: drop their old tests.

    Each becomes the ruling the build already honours (a dropped test), so the
    new milestone tests the changed criterion again and the old test never runs.
    """
    found = latest_spec(events)
    if found is None or not found[0].changed:
        return []
    changed = {cid for cid, _ in found[0].changed}
    already = {
        str(e.payload.get("test"))
        for e in events
        if e.kind == "test.dispute_resolved" and e.payload.get("decision") == "drop"
    }
    rulings: list[Event] = []
    for e in events:
        if e.kind != "tests.recorded":
            continue
        mapping = as_object(json.loads(str(e.payload.get("criterion_tests") or "{}"))) or {}
        for cid in sorted(changed & set(mapping)):
            for test in as_list(mapping[cid]) or []:
                if str(test) in already:
                    continue
                already.add(str(test))
                rulings.append(
                    Event(
                        "test.dispute_resolved",
                        {
                            "task_id": str(e.payload.get("plan_task") or ""),
                            "test": str(test),
                            "decision": "drop",
                            "note": f"{cid} was changed by the approved spec (B6)",
                        },
                    )
                )
    return rulings


def current_direction_hash(events: Sequence[Event]) -> str | None:
    """The hash of the direction approval that still stands, else None (FR-09).

    A spec or design written after the latest approval means the direction is
    being changed: nothing approved stands until the user approves it again.
    """
    for i in range(len(events) - 1, -1, -1):
        e = events[i]
        if e.kind in ("spec.written", "design.written", "direction.changes_requested"):
            return None
        if e.kind == "direction.approved":
            return str(e.payload["content_hash"])
    return None


@dataclass(frozen=True)
class ApprovedDirection:
    """What the user approved at the direction gate: the planning session's input."""

    title: str
    language: str
    spec: Spec
    spec_md: str
    design: Design
    architecture_md: str
    content_hash: str


def approved_direction(deps: StageDeps, events: Sequence[Event]) -> ApprovedDirection | None:
    """The standing direction approval with its spec and design, or None."""
    digest = current_direction_hash(events)
    if digest is None:
        return None
    approved = next(e for e in reversed(events) if e.kind == "direction.approved")
    written = next(
        (
            e
            for e in reversed(events)
            if e.kind == "design.written"
            and e.payload.get("approval_id") == approved.payload.get("approval_id")
        ),
        None,
    )
    if written is None:
        return None
    ins = _design_inputs(deps, events)
    design = _check(deps, ins, as_object(json.loads(str(written.payload["design"]))) or {})
    if design is None:
        raise ValueError("the approved design no longer passes the check")
    return ApprovedDirection(
        ins.title,
        ins.language,
        ins.spec,
        ins.spec_md,
        design,
        _documents_of(written).get(ARCH_DOC, ""),
        digest,
    )


def latest_documents(events: Sequence[Event]) -> Mapping[str, str] | None:
    """The documents of the latest direction gate (what is written to the project)."""
    for e in reversed(events):
        if e.kind == "design.written":
            return _documents_of(e)
    return None


def gate_documents(events: Sequence[Event]) -> Mapping[str, str] | None:
    """Everything the latest direction approval covers: the documents and the gate note."""
    for e in reversed(events):
        if e.kind == "design.written":
            note = e.payload.get("gate_note")
            docs = _documents_of(e)
            return {**docs, GATE_NOTE: str(note)} if note else docs
    return None


__all__ = [
    "ARCH_DOC",
    "GATE_NOTE",
    "SPEC_DOC",
    "ApprovedDirection",
    "DirectionOutcome",
    "StepResult",
    "approved_boundaries",
    "approved_direction",
    "current_direction_hash",
    "direction_documents",
    "gate_documents",
    "gate_note",
    "latest_documents",
    "latest_spec",
    "lead_session",
    "research_context",
    "run_design",
    "run_spec",
    "settle_direction",
    "why_none",
]
