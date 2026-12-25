"""Run lifecycle: every (state, event) pair, legal and illegal (S1.1 exit criterion).

The expected table below is copied by hand from the ARCHITECTURE §5 diagram,
using string values, so it is independent of the implementation's table.
"""

from __future__ import annotations

import itertools

import pytest

from ark.domain.errors import IllegalTransition
from ark.domain.run import (
    MAX_INTEGRATION_REPAIRS,
    PauseReason,
    RunEvent,
    RunState,
    RunStatus,
    apply,
    is_final,
    new_run,
    resumes_automatically,
)

LIFECYCLE = """
intake          intake_accepted         research
intake          type_unsupported        declined
research        research_continue       spec
research        research_stopped        declined
spec            spec_written            design
design          design_written          direction_gate
direction_gate  changes_requested       spec
direction_gate  direction_approved      planning
planning        plan_written            plan_gate
plan_gate       changes_requested       planning
plan_gate       plan_approved           scaffold
scaffold        scaffold_passed         build
build           task_finished           build
build           spec_or_design_changed  direction_gate
build           plan_changed            plan_gate
build           all_tasks_finished      acceptance
acceptance      integration_repair      build
acceptance      acceptance_finished     handover
acceptance      milestone_accepted      planning
handover        handover_complete       completed
handover        handover_incomplete     incomplete
"""
EXPECTED = {
    (state, event): target
    for state, event, target in (line.split() for line in LIFECYCLE.strip().splitlines())
}
FINAL = {"completed", "incomplete", "declined", "cancelled"}
PAUSED_FROM = RunState.BUILD


def status_in(state: RunState) -> RunStatus:
    if state is RunState.PAUSED:
        return RunStatus(state, paused_from=PAUSED_FROM, pause_reason=PauseReason.USER)
    return RunStatus(state)


def expected(state: RunState, event: RunEvent) -> str | None:
    """Target state value, or None when the transition must be refused."""
    if event is RunEvent.REOPEN:
        # B6: only a finished build (complete or not) can be reopened; it writes a spec.
        return "spec" if state.value in ("completed", "incomplete") else None
    if state.value in FINAL:
        return None
    if event is RunEvent.PAUSE:
        return None if state is RunState.PAUSED else "paused"
    if event is RunEvent.CANCEL:
        return "cancelled"
    if event is RunEvent.RESUME:
        return PAUSED_FROM.value if state is RunState.PAUSED else None
    if state is RunState.PAUSED:
        return None
    return EXPECTED.get((state.value, event.value))


@pytest.mark.parametrize(("state", "event"), list(itertools.product(RunState, RunEvent)))
def test_every_state_event_pair(state: RunState, event: RunEvent) -> None:
    reason = PauseReason.USER if event is RunEvent.PAUSE else None
    want = expected(state, event)
    if want is None:
        with pytest.raises(IllegalTransition):
            apply(status_in(state), event, reason=reason)
    else:
        assert apply(status_in(state), event, reason=reason).state.value == want


def test_final_states() -> None:
    assert {s.value for s in RunState if is_final(s)} == FINAL


def test_expected_table_names_real_states_and_events() -> None:
    states = {s.value for s in RunState}
    events = {e.value for e in RunEvent}
    for (state, event), target in EXPECTED.items():
        assert state in states and event in events and target in states


def test_happy_path_to_completed() -> None:
    status = new_run()
    for event in [
        RunEvent.INTAKE_ACCEPTED,
        RunEvent.RESEARCH_CONTINUE,
        RunEvent.SPEC_WRITTEN,
        RunEvent.DESIGN_WRITTEN,
        RunEvent.DIRECTION_APPROVED,
        RunEvent.PLAN_WRITTEN,
        RunEvent.PLAN_APPROVED,
        RunEvent.SCAFFOLD_PASSED,
        RunEvent.TASK_FINISHED,
        RunEvent.TASK_FINISHED,
        RunEvent.ALL_TASKS_FINISHED,
        RunEvent.ACCEPTANCE_FINISHED,
        RunEvent.HANDOVER_COMPLETE,
    ]:
        status = apply(status, event)
    assert status.state is RunState.COMPLETED
    assert is_final(status.state)


@pytest.mark.parametrize(
    "state", [s for s in RunState if s.value not in FINAL and s is not RunState.PAUSED]
)
def test_pause_and_resume_return_to_the_same_state(state: RunState) -> None:
    paused = apply(RunStatus(state), RunEvent.PAUSE, reason=PauseReason.PLAN_LIMIT)
    assert paused.state is RunState.PAUSED
    assert paused.paused_from is state
    assert paused.pause_reason is PauseReason.PLAN_LIMIT
    resumed = apply(paused, RunEvent.RESUME)
    assert resumed == RunStatus(state)


def test_pause_needs_a_reason_and_only_pause_takes_one() -> None:
    with pytest.raises(ValueError, match="needs a reason"):
        apply(new_run(), RunEvent.PAUSE)
    with pytest.raises(ValueError, match="only PAUSE"):
        apply(new_run(), RunEvent.INTAKE_ACCEPTED, reason=PauseReason.USER)


def test_cancel_from_paused() -> None:
    paused = apply(RunStatus(RunState.BUILD), RunEvent.PAUSE, reason=PauseReason.USER)
    assert apply(paused, RunEvent.CANCEL).state is RunState.CANCELLED


def test_integration_repair_limit() -> None:
    status = RunStatus(RunState.ACCEPTANCE)
    for used in range(1, MAX_INTEGRATION_REPAIRS + 1):
        status = apply(status, RunEvent.INTEGRATION_REPAIR)
        assert (status.state, status.integration_repairs) == (RunState.BUILD, used)
        status = apply(status, RunEvent.ALL_TASKS_FINISHED)
    with pytest.raises(IllegalTransition, match="repair limit"):
        apply(status, RunEvent.INTEGRATION_REPAIR)
    assert apply(status, RunEvent.ACCEPTANCE_FINISHED).state is RunState.HANDOVER


def test_repair_count_survives_pause_and_resume() -> None:
    status = apply(RunStatus(RunState.ACCEPTANCE), RunEvent.INTEGRATION_REPAIR)
    paused = apply(status, RunEvent.PAUSE, reason=PauseReason.INFRASTRUCTURE)
    assert apply(paused, RunEvent.RESUME).integration_repairs == 1


def test_only_plan_limit_pauses_resume_by_themselves() -> None:
    assert [r for r in PauseReason if resumes_automatically(r)] == [PauseReason.PLAN_LIMIT]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"state": RunState.PAUSED},
        {"state": RunState.PAUSED, "paused_from": RunState.BUILD},
        {"state": RunState.BUILD, "paused_from": RunState.SPEC, "pause_reason": PauseReason.USER},
        {
            "state": RunState.PAUSED,
            "paused_from": RunState.COMPLETED,
            "pause_reason": PauseReason.USER,
        },
        {
            "state": RunState.PAUSED,
            "paused_from": RunState.PAUSED,
            "pause_reason": PauseReason.USER,
        },
        {"state": RunState.ACCEPTANCE, "integration_repairs": MAX_INTEGRATION_REPAIRS + 1},
        {"state": RunState.ACCEPTANCE, "integration_repairs": -1},
    ],
)
def test_invalid_status_is_rejected(kwargs: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        RunStatus(**kwargs)  # type: ignore[arg-type]
