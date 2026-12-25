"""Task lifecycle: every (state, event) pair, plus the attempt and rewrite guards.

The expected table is written from ARCHITECTURE §5.1 and PRD FR-11/12/14/35,
using string values, independently of the implementation.
"""

from __future__ import annotations

import itertools

import pytest

from ark.domain.errors import IllegalTransition
from ark.domain.task import (
    MAX_ATTEMPTS,
    BlockReason,
    TaskEvent,
    TaskState,
    TaskStatus,
    apply,
    is_final,
    new_task,
)

LOOP = """
pending        start                  writing_tests
pending        dependency_skipped     blocked
writing_tests  tests_recorded         implementing
writing_tests  tests_rejected         writing_tests
writing_tests  infrastructure_failed  writing_tests
implementing   candidate_ready        verifying
implementing   attempt_failed         implementing
implementing   infrastructure_failed  implementing
verifying      verified               done
verifying      attempt_failed         implementing
verifying      infrastructure_failed  verifying
verifying      candidate_discarded    implementing
blocked        unblock                implementing
blocked        skip                   skipped
"""
EXPECTED = {
    (state, event): target
    for state, event, target in (line.split() for line in LOOP.strip().splitlines())
}


def status_in(state: TaskState) -> TaskStatus:
    if state is TaskState.BLOCKED:
        return TaskStatus(
            state, attempts_used=MAX_ATTEMPTS, blocked_reason=BlockReason.ATTEMPTS_EXHAUSTED
        )
    return TaskStatus(state)


def run(status: TaskStatus, event: TaskEvent) -> TaskStatus:
    extra = 1 if event is TaskEvent.UNBLOCK else None
    return apply(status, event, extra_attempts=extra)


@pytest.mark.parametrize(("state", "event"), list(itertools.product(TaskState, TaskEvent)))
def test_every_state_event_pair(state: TaskState, event: TaskEvent) -> None:
    want = EXPECTED.get((state.value, event.value))
    if want is None:
        with pytest.raises(IllegalTransition):
            run(status_in(state), event)
    else:
        assert run(status_in(state), event).state.value == want


def test_expected_table_names_real_states_and_events() -> None:
    states = {s.value for s in TaskState}
    events = {e.value for e in TaskEvent}
    for (state, event), target in EXPECTED.items():
        assert state in states and event in events and target in states


def test_final_states() -> None:
    assert {s for s in TaskState if is_final(s)} == {TaskState.DONE, TaskState.SKIPPED}


def test_three_attempts_then_blocked() -> None:
    status = TaskStatus(TaskState.IMPLEMENTING)
    assert status.attempt_number == 1
    status = apply(status, TaskEvent.ATTEMPT_FAILED)
    assert (status.state, status.attempt_number) == (TaskState.IMPLEMENTING, 2)
    status = apply(apply(status, TaskEvent.CANDIDATE_READY), TaskEvent.ATTEMPT_FAILED)
    assert (status.state, status.attempt_number) == (TaskState.IMPLEMENTING, 3)
    status = apply(status, TaskEvent.ATTEMPT_FAILED)
    assert status.state is TaskState.BLOCKED
    assert status.blocked_reason is BlockReason.ATTEMPTS_EXHAUSTED
    assert status.attempts_used == MAX_ATTEMPTS


def test_infrastructure_failure_does_not_use_an_attempt() -> None:
    for state in (TaskState.WRITING_TESTS, TaskState.IMPLEMENTING, TaskState.VERIFYING):
        status = apply(TaskStatus(state), TaskEvent.INFRASTRUCTURE_FAILED)
        assert status == TaskStatus(state)


def test_discarded_candidate_does_not_use_an_attempt() -> None:
    status = TaskStatus(TaskState.VERIFYING, attempts_used=1)
    assert apply(status, TaskEvent.CANDIDATE_DISCARDED) == TaskStatus(
        TaskState.IMPLEMENTING, attempts_used=1
    )


def test_unblock_grants_more_attempts() -> None:
    blocked = status_in(TaskState.BLOCKED)
    status = apply(blocked, TaskEvent.UNBLOCK, extra_attempts=2)
    assert status.state is TaskState.IMPLEMENTING
    assert (status.attempts_used, status.max_attempts) == (MAX_ATTEMPTS, MAX_ATTEMPTS + 2)
    assert status.blocked_reason is None
    status = apply(status, TaskEvent.ATTEMPT_FAILED)
    assert status.state is TaskState.IMPLEMENTING
    status = apply(status, TaskEvent.ATTEMPT_FAILED)
    assert status.state is TaskState.BLOCKED


def test_dependency_blocked_task_cannot_be_unblocked_only_skipped() -> None:
    status = apply(new_task(), TaskEvent.DEPENDENCY_SKIPPED)
    assert status.blocked_reason is BlockReason.DEPENDENCY_SKIPPED
    with pytest.raises(IllegalTransition, match="dependency"):
        apply(status, TaskEvent.UNBLOCK, extra_attempts=1)
    assert apply(status, TaskEvent.SKIP).state is TaskState.SKIPPED


def test_extra_attempts_rules() -> None:
    blocked = status_in(TaskState.BLOCKED)
    with pytest.raises(ValueError):
        apply(blocked, TaskEvent.UNBLOCK)
    with pytest.raises(ValueError):
        apply(blocked, TaskEvent.UNBLOCK, extra_attempts=0)
    with pytest.raises(ValueError):
        apply(new_task(), TaskEvent.START, extra_attempts=1)


def test_one_test_rewrite_only() -> None:
    status = apply(TaskStatus(TaskState.WRITING_TESTS), TaskEvent.TESTS_REJECTED)
    assert (status.state, status.test_rewrites) == (TaskState.WRITING_TESTS, 1)
    with pytest.raises(IllegalTransition, match="rewrite"):
        apply(status, TaskEvent.TESTS_REJECTED)
    assert apply(status, TaskEvent.TESTS_RECORDED).state is TaskState.IMPLEMENTING


@pytest.mark.parametrize(
    "kwargs",
    [
        {"state": TaskState.BLOCKED},
        {"state": TaskState.PENDING, "blocked_reason": BlockReason.DEPENDENCY_SKIPPED},
        {"state": TaskState.PENDING, "attempts_used": 4},
        {"state": TaskState.PENDING, "max_attempts": 0},
        {"state": TaskState.PENDING, "attempts_used": -1},
        {"state": TaskState.PENDING, "test_rewrites": 2},
        # Impossible combinations found in the S1.1 review (finding 1).
        {"state": TaskState.BLOCKED, "blocked_reason": BlockReason.ATTEMPTS_EXHAUSTED},
        {"state": TaskState.IMPLEMENTING, "attempts_used": MAX_ATTEMPTS},
        {"state": TaskState.VERIFYING, "attempts_used": MAX_ATTEMPTS},
        {"state": TaskState.DONE, "attempts_used": MAX_ATTEMPTS},
        {"state": TaskState.PENDING, "attempts_used": 2},
        {"state": TaskState.WRITING_TESTS, "attempts_used": 1},
        {"state": TaskState.PENDING, "test_rewrites": 1},
        {
            "state": TaskState.BLOCKED,
            "attempts_used": 2,
            "blocked_reason": BlockReason.DEPENDENCY_SKIPPED,
        },
    ],
)
def test_invalid_status_is_rejected(kwargs: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        TaskStatus(**kwargs)  # type: ignore[arg-type]
