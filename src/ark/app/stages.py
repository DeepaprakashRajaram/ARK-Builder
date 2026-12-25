"""The next intake or research step for a run, and a read-only view of both (S4.2).

The dashboard calls `next_step` from a worker thread that holds the working
slot (model sessions hold it; waiting for the user does not, ARCHITECTURE
§5.3). It does at most one model-backed step and returns what happened.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from dataclasses import replace as dataclass_replace

from ark.app.build_stage import SANDBOX_STATES, Wirings, build_step
from ark.app.direction import run_design, run_spec
from ark.app.handover import handover_label, handover_statuses, where_things_stand
from ark.app.intake import (
    IntakeFacts,
    StageDeps,
    StepStatus,
    ask_questions,
    check_scope,
    intake_facts,
)
from ark.app.plan import run_plan
from ark.app.research import latest_brief, run_research
from ark.app.routing import with_settings
from ark.domain.ids import RunId
from ark.domain.intake import IntakeError
from ark.domain.run import PauseReason, RunState
from ark.domain.settings import settings_from
from ark.domain.values import ApprovalRecord, Event, RunRecord


def is_intake_run(events: Sequence[Event]) -> bool:
    """True for a run that began with a brief (rather than a scripted test run)."""
    return any(e.kind == "intake.brief" for e in events)


def next_step(deps: StageDeps, rid: RunId, build: Wirings | None = None) -> str:
    """Do the next step that needs no user input; describe the result.

    Scaffold, Build and Acceptance need `build` (Git and the sandbox).
    """
    record = deps.store.load_run(rid)
    # B3: the models the user chose on the project page, read again for every step.
    stored = deps.store.project_settings(record.project_id)
    deps = dataclass_replace(
        deps,
        models=with_settings(deps.models, stored),
        # The user's limit for intake through planning, read again for every step.
        run_limit_micropoints=settings_from(stored).intake_limit * 1_000_000,
    )
    status = record.status
    state = status.state
    paused_from = status.paused_from
    if (
        status.pause_reason is PauseReason.PACKAGE_REQUEST
        and paused_from is not None
        and paused_from in SANDBOX_STATES
    ):
        state = paused_from  # the build step applies the user's package decision
    if state in SANDBOX_STATES:
        if build is None:
            raise IntakeError("this ARK was started without sandbox access for building")
        return build_step(deps, build, rid)
    if state is RunState.INTAKE:
        facts = intake_facts(deps.store.load_events(rid))
        if facts.scope is None:
            return check_scope(deps, rid).detail
        if facts.questions is None:
            out = ask_questions(deps, rid)
            return out.detail if out.status is not StepStatus.DONE else "questions ready"
        return "waiting for answers to the questions"
    if state is RunState.RESEARCH:
        return run_research(deps, rid).detail
    if state is RunState.SPEC:
        return run_spec(deps, rid).detail
    if state is RunState.DESIGN:
        return run_design(deps, rid).detail
    if state is RunState.PLANNING:
        return run_plan(deps, rid).detail
    raise IntakeError(f"nothing to do in {state.value}")


@dataclass(frozen=True)
class StageView:
    """What the project page shows about intake and research."""

    facts: IntakeFacts
    state: RunState
    brief_verdict: str | None
    brief_markdown: str | None
    research_note: str | None  # the last failure or skip, in words
    next_label: str | None  # the button for `next_step`, None if it waits for the user
    can_answer: bool
    can_skip_research: bool
    stage_note: str | None = None  # the last spec or design failure, in words
    #: B3: "where things stand", built from the store, and the handover's result.
    standing: tuple[str, ...] = ()
    handover_label: str | None = None
    handover_statuses: Mapping[str, str] | None = None


def _resolver_gave_up(events: Sequence[Event]) -> bool:
    """True when the last package request was refused by the resolver and not retried."""
    for e in reversed(events):
        if e.kind == "package.refused_by_resolver":
            return True
        if e.kind in ("package.retry", "package.requested"):
            return False
    return False


def stage_view(
    record: RunRecord, events: Sequence[Event], approvals: Sequence[ApprovalRecord]
) -> StageView:
    facts = intake_facts(events)
    state = record.status.state
    found = latest_brief(events)
    note: str | None = None
    for e in reversed(events):
        if e.kind == "research.failed":
            note = f"Research found no usable brief: {e.payload.get('reason')}"
            break
        if e.kind in ("research.skipped", "research.user_files", "research.brief"):
            if e.kind == "research.skipped":
                note = "Research was skipped; the spec will say so."
            elif e.kind == "research.user_files":
                note = "Your research files are the research input."
            break
    pending = any(a.decision is None for a in approvals)
    label: str | None = None
    can_answer = False
    if state is RunState.INTAKE:
        if facts.scope is None:
            label = "Check scope"
        elif facts.questions is None:
            label = "Ask clarifying questions"
        else:
            can_answer = True
    elif state is RunState.RESEARCH and not pending:
        label = "Research again" if note and note.startswith("Research found") else "Run research"
    elif state is RunState.SPEC:
        label = "Write the spec"
    elif state is RunState.DESIGN:
        label = "Design the architecture"
    elif state is RunState.PLANNING:
        label = "Plan the build"
    elif state is RunState.SCAFFOLD:
        label = "Create the project"
    elif state is RunState.BUILD:
        label = "Build the next step"
    elif state is RunState.ACCEPTANCE:
        label = "Run final acceptance"
    elif state is RunState.HANDOVER:
        label = "Write the handover"
    elif (
        state is RunState.PAUSED
        and record.status.pause_reason is PauseReason.PACKAGE_REQUEST
        and not pending
        and not _resolver_gave_up(events)
    ):
        # The user decided on the package (or a retry was asked): the build applies it.
        label = "Go on with the package decision"
    stage_note: str | None = None
    for e in reversed(events):
        if e.kind in (
            "spec.failed",
            "design.failed",
            "plan.failed",
            "scaffold.failed",
            "scaffold.blocked",
        ):
            stage_note = f"The {e.kind.split('.')[0]} was not accepted: {e.payload.get('reason')}"
            break
        if e.kind in ("spec.written", "design.written", "plan.written"):
            break
    return StageView(
        facts=facts,
        state=state,
        brief_verdict=found[0] if found else None,
        brief_markdown=found[1] if found else None,
        research_note=note,
        next_label=label,
        can_answer=can_answer,
        can_skip_research=state is RunState.RESEARCH and not pending,
        stage_note=stage_note,
        standing=where_things_stand({str(t): s.state for t, s in record.tasks.items()}, events),
        handover_label=handover_label(events),
        handover_statuses=handover_statuses(events),
    )


__all__ = ["StageView", "is_intake_run", "next_step", "stage_view"]
