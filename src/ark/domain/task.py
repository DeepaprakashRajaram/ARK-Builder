"""Task lifecycle (ARCHITECTURE §5.1; PRD FR-11, FR-12, FR-14, FR-35).

pending -> writing_tests -> implementing <-> verifying -> done, with blocked and
skipped. A task has MAX_ATTEMPTS attempts; a failed attempt counts, an
infrastructure failure does not, and neither does a candidate discarded
because the branch moved under it (S3.4). The test-writing session gets one rewrite.
Skipping a task blocks the tasks that depend on it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType

from .errors import IllegalTransition


class TaskState(StrEnum):
    PENDING = "pending"
    WRITING_TESTS = "writing_tests"
    IMPLEMENTING = "implementing"
    VERIFYING = "verifying"
    DONE = "done"
    BLOCKED = "blocked"
    SKIPPED = "skipped"


class TaskEvent(StrEnum):
    START = "start"
    TESTS_RECORDED = "tests_recorded"
    TESTS_REJECTED = "tests_rejected"
    CANDIDATE_READY = "candidate_ready"
    VERIFIED = "verified"
    ATTEMPT_FAILED = "attempt_failed"
    INFRASTRUCTURE_FAILED = "infrastructure_failed"
    CANDIDATE_DISCARDED = "candidate_discarded"
    DEPENDENCY_SKIPPED = "dependency_skipped"
    UNBLOCK = "unblock"
    SKIP = "skip"


class BlockReason(StrEnum):
    ATTEMPTS_EXHAUSTED = "attempts_exhausted"
    DEPENDENCY_SKIPPED = "dependency_skipped"


FINAL_STATES: frozenset[TaskState] = frozenset({TaskState.DONE, TaskState.SKIPPED})
MAX_ATTEMPTS = 3
MAX_TEST_REWRITES = 1

_S = TaskState
_E = TaskEvent

# Unguarded moves. Guarded ones (attempts, rewrites, unblock) are decided in `apply`.
TRANSITIONS: Mapping[tuple[TaskState, TaskEvent], TaskState] = MappingProxyType(
    {
        (_S.PENDING, _E.START): _S.WRITING_TESTS,
        (_S.PENDING, _E.DEPENDENCY_SKIPPED): _S.BLOCKED,
        (_S.WRITING_TESTS, _E.TESTS_RECORDED): _S.IMPLEMENTING,
        (_S.WRITING_TESTS, _E.TESTS_REJECTED): _S.WRITING_TESTS,
        (_S.WRITING_TESTS, _E.INFRASTRUCTURE_FAILED): _S.WRITING_TESTS,
        (_S.IMPLEMENTING, _E.CANDIDATE_READY): _S.VERIFYING,
        (_S.IMPLEMENTING, _E.ATTEMPT_FAILED): _S.IMPLEMENTING,
        (_S.IMPLEMENTING, _E.INFRASTRUCTURE_FAILED): _S.IMPLEMENTING,
        (_S.VERIFYING, _E.VERIFIED): _S.DONE,
        (_S.VERIFYING, _E.ATTEMPT_FAILED): _S.IMPLEMENTING,
        # Recovery table: a candidate with no verdict is verified again.
        (_S.VERIFYING, _E.INFRASTRUCTURE_FAILED): _S.VERIFYING,
        # The branch moved under the candidate (a user edit): redo the attempt, uncounted.
        (_S.VERIFYING, _E.CANDIDATE_DISCARDED): _S.IMPLEMENTING,
        (_S.BLOCKED, _E.UNBLOCK): _S.IMPLEMENTING,
        (_S.BLOCKED, _E.SKIP): _S.SKIPPED,
    }
)


@dataclass(frozen=True)
class TaskStatus:
    state: TaskState
    attempts_used: int = 0
    max_attempts: int = MAX_ATTEMPTS
    test_rewrites: int = 0
    blocked_reason: BlockReason | None = None

    def __post_init__(self) -> None:
        if (self.state is TaskState.BLOCKED) != (self.blocked_reason is not None):
            raise ValueError("blocked_reason must be set exactly when blocked")
        if self.max_attempts < 1 or not 0 <= self.attempts_used <= self.max_attempts:
            raise ValueError("attempt counts out of range")
        if not 0 <= self.test_rewrites <= MAX_TEST_REWRITES:
            raise ValueError("test_rewrites out of range")
        # Combinations no sequence of events can produce (S1.1 review, finding 1).
        if self.state is TaskState.PENDING and self.test_rewrites:
            raise ValueError("a pending task has written no tests")
        if (
            self.state in (TaskState.PENDING, TaskState.WRITING_TESTS)
            or self.blocked_reason is BlockReason.DEPENDENCY_SKIPPED
        ) and self.attempts_used:
            raise ValueError("no implementation attempt can have been made yet")
        if (
            self.state in (TaskState.IMPLEMENTING, TaskState.VERIFYING, TaskState.DONE)
            and self.attempts_used >= self.max_attempts
        ):
            raise ValueError("with every attempt used, the task would be blocked")
        if (
            self.blocked_reason is BlockReason.ATTEMPTS_EXHAUSTED
            and self.attempts_used != self.max_attempts
        ):
            raise ValueError("blocked for attempts only when every attempt is used")

    @property
    def attempt_number(self) -> int:
        """The attempt now in progress or next to run, counting from 1."""
        return self.attempts_used + 1


def new_task() -> TaskStatus:
    return TaskStatus(TaskState.PENDING)


def is_final(state: TaskState) -> bool:
    return state in FINAL_STATES


def apply(status: TaskStatus, event: TaskEvent, *, extra_attempts: int | None = None) -> TaskStatus:
    """Return the status after `event`, or raise `IllegalTransition`.

    `extra_attempts` is required for UNBLOCK (the user raised the limit or gave
    guidance) and refused for every other event.
    """
    state = status.state
    if (event is TaskEvent.UNBLOCK) != (extra_attempts is not None):
        raise ValueError("extra_attempts is given with UNBLOCK and only with UNBLOCK")
    target = TRANSITIONS.get((state, event))
    if target is None:
        raise IllegalTransition("task", state, event)

    if event is TaskEvent.TESTS_REJECTED:
        if status.test_rewrites >= MAX_TEST_REWRITES:
            raise IllegalTransition("task", state, event, "the one test rewrite is used")
        return _with(status, target, test_rewrites=status.test_rewrites + 1)

    if event is TaskEvent.ATTEMPT_FAILED:
        used = status.attempts_used + 1
        if used >= status.max_attempts:
            return _with(
                status, TaskState.BLOCKED, attempts_used=used,
                blocked_reason=BlockReason.ATTEMPTS_EXHAUSTED,
            )  # fmt: skip
        return _with(status, target, attempts_used=used)

    if event is TaskEvent.UNBLOCK:
        if extra_attempts is None:  # already refused above; restated to narrow the type
            raise ValueError("UNBLOCK needs extra_attempts")
        if status.blocked_reason is not BlockReason.ATTEMPTS_EXHAUSTED:
            raise IllegalTransition("task", state, event, "blocked by a skipped dependency")
        if extra_attempts < 1:
            raise ValueError("extra_attempts must be 1 or more")
        return _with(status, target, max_attempts=status.max_attempts + extra_attempts)

    if event is TaskEvent.DEPENDENCY_SKIPPED:
        return _with(status, target, blocked_reason=BlockReason.DEPENDENCY_SKIPPED)

    return _with(status, target)


def _with(
    status: TaskStatus,
    state: TaskState,
    *,
    attempts_used: int | None = None,
    max_attempts: int | None = None,
    test_rewrites: int | None = None,
    blocked_reason: BlockReason | None = None,
) -> TaskStatus:
    return TaskStatus(
        state=state,
        attempts_used=status.attempts_used if attempts_used is None else attempts_used,
        max_attempts=status.max_attempts if max_attempts is None else max_attempts,
        test_rewrites=status.test_rewrites if test_rewrites is None else test_rewrites,
        blocked_reason=blocked_reason,
    )
