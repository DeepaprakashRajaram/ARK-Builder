"""Run lifecycle: states, events and the single transition table (ARCHITECTURE §5).

Any transition not in the table raises `IllegalTransition`. Pause and cancel are
allowed from every non-final state and are handled outside the table, as the
architecture describes. Only `app` moves a run; no model can (FR-55).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType

from .errors import IllegalTransition


class RunState(StrEnum):
    INTAKE = "intake"
    RESEARCH = "research"
    SPEC = "spec"
    DESIGN = "design"
    DIRECTION_GATE = "direction_gate"
    PLANNING = "planning"
    PLAN_GATE = "plan_gate"
    SCAFFOLD = "scaffold"
    BUILD = "build"
    ACCEPTANCE = "acceptance"
    HANDOVER = "handover"
    COMPLETED = "completed"
    INCOMPLETE = "incomplete"
    DECLINED = "declined"
    PAUSED = "paused"
    CANCELLED = "cancelled"


class RunEvent(StrEnum):
    INTAKE_ACCEPTED = "intake_accepted"
    TYPE_UNSUPPORTED = "type_unsupported"
    RESEARCH_CONTINUE = "research_continue"
    RESEARCH_STOPPED = "research_stopped"
    SPEC_WRITTEN = "spec_written"
    DESIGN_WRITTEN = "design_written"
    CHANGES_REQUESTED = "changes_requested"
    DIRECTION_APPROVED = "direction_approved"
    PLAN_WRITTEN = "plan_written"
    PLAN_APPROVED = "plan_approved"
    SCAFFOLD_PASSED = "scaffold_passed"
    TASK_FINISHED = "task_finished"
    SPEC_OR_DESIGN_CHANGED = "spec_or_design_changed"
    PLAN_CHANGED = "plan_changed"
    ALL_TASKS_FINISHED = "all_tasks_finished"
    INTEGRATION_REPAIR = "integration_repair"
    ACCEPTANCE_FINISHED = "acceptance_finished"
    MILESTONE_ACCEPTED = "milestone_accepted"  # B2: plan the next milestone
    HANDOVER_COMPLETE = "handover_complete"
    HANDOVER_INCOMPLETE = "handover_incomplete"
    REOPEN = "reopen"  # B6: a finished project gets a new brief; write its spec
    PAUSE = "pause"
    RESUME = "resume"
    CANCEL = "cancel"


class PauseReason(StrEnum):
    USER = "user"
    USAGE_LIMIT = "usage_limit"
    PLAN_LIMIT = "plan_limit"
    BLOCKED_TASK = "blocked_task"
    DISPUTED_TEST = "disputed_test"
    PROVIDER = "provider"
    INFRASTRUCTURE = "infrastructure"
    PACKAGE_REQUEST = "package_request"  # a task needs a package the plan lacks (B1)


FINAL_STATES: frozenset[RunState] = frozenset(
    {RunState.COMPLETED, RunState.INCOMPLETE, RunState.DECLINED, RunState.CANCELLED}
)
# Gates wait for the user and hold no thread, sandbox or working slot.
GATE_STATES: frozenset[RunState] = frozenset({RunState.DIRECTION_GATE, RunState.PLAN_GATE})

MAX_INTEGRATION_REPAIRS = 2

_S = RunState
_E = RunEvent

TRANSITIONS: Mapping[tuple[RunState, RunEvent], RunState] = MappingProxyType(
    {
        (_S.INTAKE, _E.INTAKE_ACCEPTED): _S.RESEARCH,
        (_S.INTAKE, _E.TYPE_UNSUPPORTED): _S.DECLINED,
        # Research may be skipped (FR-43); the run still passes through and continues.
        (_S.RESEARCH, _E.RESEARCH_CONTINUE): _S.SPEC,
        (_S.RESEARCH, _E.RESEARCH_STOPPED): _S.DECLINED,
        (_S.SPEC, _E.SPEC_WRITTEN): _S.DESIGN,
        (_S.DESIGN, _E.DESIGN_WRITTEN): _S.DIRECTION_GATE,
        (_S.DIRECTION_GATE, _E.CHANGES_REQUESTED): _S.SPEC,
        (_S.DIRECTION_GATE, _E.DIRECTION_APPROVED): _S.PLANNING,
        (_S.PLANNING, _E.PLAN_WRITTEN): _S.PLAN_GATE,
        (_S.PLAN_GATE, _E.CHANGES_REQUESTED): _S.PLANNING,
        (_S.PLAN_GATE, _E.PLAN_APPROVED): _S.SCAFFOLD,
        (_S.SCAFFOLD, _E.SCAFFOLD_PASSED): _S.BUILD,
        (_S.BUILD, _E.TASK_FINISHED): _S.BUILD,
        (_S.BUILD, _E.SPEC_OR_DESIGN_CHANGED): _S.DIRECTION_GATE,
        (_S.BUILD, _E.PLAN_CHANGED): _S.PLAN_GATE,
        (_S.BUILD, _E.ALL_TASKS_FINISHED): _S.ACCEPTANCE,
        # Guarded: at most MAX_INTEGRATION_REPAIRS per run.
        (_S.ACCEPTANCE, _E.INTEGRATION_REPAIR): _S.BUILD,
        # Acceptance always ends in Handover; failures show there as failed criteria.
        (_S.ACCEPTANCE, _E.ACCEPTANCE_FINISHED): _S.HANDOVER,
        # B2: a milestone passed and more remain: plan the next one on the same project.
        (_S.ACCEPTANCE, _E.MILESTONE_ACCEPTED): _S.PLANNING,
        (_S.HANDOVER, _E.HANDOVER_COMPLETE): _S.COMPLETED,
        (_S.HANDOVER, _E.HANDOVER_INCOMPLETE): _S.INCOMPLETE,
    }
)


@dataclass(frozen=True)
class RunStatus:
    """Where a run is. `paused_from` and `pause_reason` are set exactly when paused."""

    state: RunState
    paused_from: RunState | None = None
    pause_reason: PauseReason | None = None
    integration_repairs: int = 0

    def __post_init__(self) -> None:
        paused = self.state is RunState.PAUSED
        if paused != (self.paused_from is not None) or paused != (self.pause_reason is not None):
            raise ValueError("paused_from and pause_reason must be set exactly when paused")
        if self.paused_from is not None and (
            self.paused_from is RunState.PAUSED or self.paused_from in FINAL_STATES
        ):
            raise ValueError(f"cannot be paused from {self.paused_from}")
        if not 0 <= self.integration_repairs <= MAX_INTEGRATION_REPAIRS:
            raise ValueError("integration_repairs out of range")


def new_run() -> RunStatus:
    return RunStatus(RunState.INTAKE)


def is_final(state: RunState) -> bool:
    return state in FINAL_STATES


def resumes_automatically(reason: PauseReason) -> bool:
    """Only a plan-limit pause ends by itself, at the reset time (FR-57)."""
    return reason is PauseReason.PLAN_LIMIT


def apply(status: RunStatus, event: RunEvent, *, reason: PauseReason | None = None) -> RunStatus:
    """Return the status after `event`, or raise `IllegalTransition`."""
    state = status.state
    if event is not RunEvent.PAUSE and reason is not None:
        raise ValueError("only PAUSE takes a reason")
    if event is RunEvent.REOPEN:
        # B6 (FR-51): only a run ARK finished building can be extended; a declined or
        # cancelled run built nothing to extend.
        if state not in (RunState.COMPLETED, RunState.INCOMPLETE):
            raise IllegalTransition("run", state, event, "only a finished build can be reopened")
        return RunStatus(RunState.SPEC)
    if state in FINAL_STATES:
        raise IllegalTransition("run", state, event, "the run has ended")
    repairs = status.integration_repairs

    if event is RunEvent.PAUSE:
        if reason is None:
            raise ValueError("PAUSE needs a reason")
        if state is RunState.PAUSED:
            raise IllegalTransition("run", state, event, "already paused")
        return RunStatus(RunState.PAUSED, state, reason, repairs)
    if event is RunEvent.CANCEL:
        return RunStatus(RunState.CANCELLED, integration_repairs=repairs)
    if event is RunEvent.RESUME:
        if status.paused_from is None:
            raise IllegalTransition("run", state, event, "not paused")
        return RunStatus(status.paused_from, integration_repairs=repairs)
    if state is RunState.PAUSED:
        raise IllegalTransition("run", state, event, "resume first")

    target = TRANSITIONS.get((state, event))
    if target is None:
        raise IllegalTransition("run", state, event)
    if event is RunEvent.INTEGRATION_REPAIR:
        if repairs >= MAX_INTEGRATION_REPAIRS:
            raise IllegalTransition("run", state, event, "integration repair limit reached")
        repairs += 1
    if event is RunEvent.MILESTONE_ACCEPTED:
        repairs = 0  # each milestone gets its own integration repairs (B2)
    return RunStatus(target, integration_repairs=repairs)
