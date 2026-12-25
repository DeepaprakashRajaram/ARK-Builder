"""What a paused or stuck run needs from the user, in plain words, with the actions it allows.

The project page shows this as its "Needs you" card. Each pause reason has an
explanation and a way on: resume after a usage or provider pause, raise a
blocked task's limit or skip it, write a task's tests again, rule on a
disputed test, or retry a package request.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

from ark.domain.run import PauseReason, RunState
from ark.domain.task import BlockReason, TaskState
from ark.domain.values import Event, RunRecord

#: Why a run waits, for each pause reason, in words a user can act on.
PAUSE_WORDS: dict[PauseReason, str] = {
    PauseReason.USER: "You paused this run. Resume when you are ready.",
    PauseReason.PLAN_LIMIT: (
        "Your Claude plan's usage is above the reserve ARK keeps for you, so ARK stopped "
        "before using more. Resume after your usage resets (see your plan's usage page)."
    ),
    PauseReason.USAGE_LIMIT: (
        "The run reached a points limit, or paid extra usage was offered. Raise the limit "
        "in the settings below if you want to go on, then resume. ARK never uses paid "
        "extra usage."
    ),
    PauseReason.PROVIDER: (
        "Claude was unavailable or refused the request (an outage, or a sign-in that ended). "
        "Check that Claude Code is signed in (`claude` in a terminal), then resume."
    ),
    PauseReason.INFRASTRUCTURE: (
        "The sandbox did not work (Docker Sandboxes stopped, or a download failed). Run "
        "`uv run ark doctor`, fix what it shows (often `sbx daemon start` or `sbx login`), "
        "then resume."
    ),
    PauseReason.BLOCKED_TASK: (
        "A task failed all its attempts, or its tests were refused twice. Choose what to do "
        "with it below."
    ),
    PauseReason.DISPUTED_TEST: (
        "The worker thinks a test is wrong. Rule on it below: keep the test (the worker "
        "must meet it) or drop it."
    ),
    PauseReason.PACKAGE_REQUEST: (
        "A task needs a package the plan did not list. Decide on it under Approvals; if "
        "ARK could not resolve it, try the request again below."
    ),
}


@dataclass(frozen=True)
class BlockedTask:
    task_id: str
    attempts: int
    last_failure: str  # what failed last, in short
    writing_tests: bool  # its tests were refused twice; it can only write them again


@dataclass(frozen=True)
class Dispute:
    task_id: str
    test: str
    reason: str


@dataclass(frozen=True)
class Attention:
    """What the run needs from the user now; nothing when `needed` is False."""

    needed: bool
    words: str = ""
    can_resume: bool = False
    blocked: tuple[BlockedTask, ...] = field(default_factory=lambda: ())
    dispute: Dispute | None = None
    package_retry: str = ""  # a module whose request can be tried again


def _last(events: Sequence[Event], kind: str, task_id: str) -> Event | None:
    return next(
        (
            e
            for e in reversed(events)
            if e.kind == kind and str(e.payload.get("task_id")) == task_id
        ),
        None,
    )


def _failure_text(event: Event | None) -> str:
    if event is None:
        return "no failure is recorded"
    for key in ("report", "reason", "last_failed_output", "summary", "message"):
        value = event.payload.get(key)
        if value:
            return str(value)[:300]
    return "the attempt failed its checks"


def attention(record: RunRecord, events: Sequence[Event]) -> Attention:
    status = record.status
    if status.state is not RunState.PAUSED or status.pause_reason is None:
        return Attention(False)
    reason = status.pause_reason
    words = PAUSE_WORDS.get(reason, "The run is paused.")
    if reason is PauseReason.BLOCKED_TASK:
        blocked: list[BlockedTask] = []
        for tid, task in sorted(record.tasks.items()):
            name = str(tid)
            if task.blocked_reason is BlockReason.ATTEMPTS_EXHAUSTED:
                failure = _failure_text(_last(events, "attempt.failed", name))
                blocked.append(BlockedTask(name, task.attempts_used, failure, False))
            elif task.state is TaskState.WRITING_TESTS:
                refused = next(
                    (
                        e
                        for e in reversed(events)
                        if e.kind == "tests.rejected" and str(e.payload.get("plan_task")) == name
                    ),
                    None,
                )
                blocked.append(BlockedTask(name, 0, _failure_text(refused), True))
        return Attention(True, words, blocked=tuple(blocked))
    if reason is PauseReason.DISPUTED_TEST:
        ruled = {
            (str(e.payload.get("task_id")), str(e.payload.get("test")))
            for e in events
            if e.kind == "test.dispute_resolved"
        }
        for e in reversed(events):
            if e.kind != "test.disputed":
                continue
            key = (str(e.payload.get("task_id")), str(e.payload.get("test")))
            if key not in ruled:
                why = str(e.payload.get("reason") or e.payload.get("why") or "")[:500]
                return Attention(True, words, dispute=Dispute(key[0], key[1], why))
        return Attention(True, words)
    if reason is PauseReason.PACKAGE_REQUEST:
        request = next((e for e in reversed(events) if e.kind == "package.requested"), None)
        after = list(events)[list(events).index(request) :] if request is not None else []
        failed = any(e.kind == "package.refused_by_resolver" for e in after)
        module = str(request.payload.get("module", "")) if request is not None and failed else ""
        return Attention(True, words, package_retry=module)
    return Attention(True, words, can_resume=True)


__all__ = ["PAUSE_WORDS", "Attention", "BlockedTask", "Dispute", "attention"]
