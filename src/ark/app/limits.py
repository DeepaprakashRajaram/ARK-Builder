"""Session limit enforcement, plan-reserve pausing, and usage view (S2.2, SEC-12, §7.6)."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from types import MappingProxyType

from ark.domain.ids import RunId, TaskId
from ark.domain.limits import (
    MIN_PLAN_WAIT,
    AllowSession,
    LimitConfig,
    LimitDecision,
    LimitReached,
    PaidUsageBlocked,
    PlanWindowStatus,
    RunPaused,
    WaitForPlanReset,
    can_auto_continue,
    check_budget,
    pending_session_cap,
    usage_from_events,
)
from ark.domain.ports import AgentRunner, Store
from ark.domain.run import PauseReason, RunEvent, RunState, RunStatus
from ark.domain.run import apply as apply_run
from ark.domain.values import (
    Capped,
    Event,
    Finished,
    HealthReport,
    Listener,
    PlanLimit,
    Refused,
    SessionEvent,
    SessionResult,
    SessionSpec,
    StateChange,
    Usage,
)

Clock = Callable[[], datetime]

_PAID_REFUSAL_MARKERS = ("paid credential", "extra usage", "billing error")


@dataclass(frozen=True)
class SessionCompleted:
    result: SessionResult
    session_id: str
    cap_micropoints: int


@dataclass(frozen=True)
class SessionBlocked:
    decision: LimitDecision


SessionOutcome = SessionCompleted | SessionBlocked


@dataclass(frozen=True)
class UsageView:
    """Read-only usage summary for CLI and dashboard views."""

    run_id: RunId
    run_micropoints: int
    run_limit_micropoints: int
    task_micropoints: Mapping[TaskId, int]
    task_limit_micropoints: int
    input_tokens: int
    output_tokens: int
    cached_tokens: int
    sessions_started: int
    sessions_completed: int
    sessions_charged_full_cap: int
    paused_until: datetime | None
    plan_windows: Mapping[str, PlanWindowStatus]
    extra_usage_refused: bool

    def __post_init__(self) -> None:
        object.__setattr__(self, "task_micropoints", MappingProxyType(dict(self.task_micropoints)))
        object.__setattr__(self, "plan_windows", MappingProxyType(dict(self.plan_windows)))


def _default_clock() -> datetime:
    return datetime.now(UTC)


def _is_paid_refusal(reason: str) -> bool:
    lower = reason.lower()
    return any(marker in lower for marker in _PAID_REFUSAL_MARKERS)


def _pause_run(status: RunStatus, reason: PauseReason) -> RunStatus | None:
    if status.state is RunState.PAUSED:
        return None
    return apply_run(status, RunEvent.PAUSE, reason=reason)


def _usage_payload(
    session_id: str,
    task_id: TaskId,
    usage: Usage,
) -> dict[str, str | int | bool | None]:
    return {
        "session_id": session_id,
        "task_id": task_id,
        "micropoints": usage.micropoints,
        "input_tokens": usage.input_tokens,
        "output_tokens": usage.output_tokens,
        "cached_tokens": usage.cached_tokens,
    }


def usage_view(store: Store, run_id: RunId, config: LimitConfig) -> UsageView:
    """Compute a `UsageView` from persisted run events."""
    events = store.load_events(run_id)
    snap = usage_from_events(events)
    return UsageView(
        run_id=run_id,
        run_micropoints=snap.run_micropoints,
        run_limit_micropoints=config.run_limit_micropoints,
        task_micropoints=snap.task_micropoints,
        task_limit_micropoints=config.task_limit_micropoints,
        input_tokens=snap.input_tokens,
        output_tokens=snap.output_tokens,
        cached_tokens=snap.cached_tokens,
        sessions_started=snap.sessions_started,
        sessions_completed=snap.sessions_completed,
        sessions_charged_full_cap=snap.sessions_charged_full_cap,
        paused_until=snap.paused_until,
        plan_windows=snap.plan_windows,
        extra_usage_refused=snap.extra_usage_refused,
    )


def auto_continue_if_ready(
    store: Store,
    run_id: RunId,
    *,
    clock: Clock = _default_clock,
) -> bool:
    """Resume a `PLAN_LIMIT` pause automatically once `now >= paused_until` (FR-57)."""
    record = store.load_run(run_id)
    events = store.load_events(run_id)
    snap = usage_from_events(events)
    if not can_auto_continue(record.status, snap, now=clock()):
        return False
    resumed = apply_run(record.status, RunEvent.RESUME)
    store.append(
        [Event("run.resumed", {"auto": True})],
        StateChange(run_id=run_id, run=resumed, expected_version=record.version),
    )
    return True


def resume_after_paid_usage_block(
    store: Store,
    runner: AgentRunner,
    run_id: RunId,
) -> tuple[bool, HealthReport]:
    """Clear a paid-usage block ONLY after a fresh passing `runner.self_test()` (S2.4)."""
    report = runner.self_test()
    if not report.ok:
        return False, report
    record = store.load_run(run_id)
    resumed = (
        apply_run(record.status, RunEvent.RESUME)
        if record.status.state is RunState.PAUSED
        and record.status.pause_reason is PauseReason.USAGE_LIMIT
        else None
    )
    store.append(
        [
            Event("limit.paid_usage_cleared", {"self_test_ok": True}),
            Event("run.resumed", {"auto": False, "after_paid_check": True}),
        ],
        StateChange(run_id=run_id, run=resumed, expected_version=record.version),
    )
    return True, report


def _charge_pending_if_any(store: Store, run_id: RunId) -> None:
    events = store.load_events(run_id)
    pending = pending_session_cap(events)
    if pending is None:
        return
    sid, tid, cap = pending
    record = store.load_run(run_id)
    store.append(
        [
            Event(
                "session.charged_full_cap",
                {"session_id": sid, "task_id": tid, "cap_micropoints": cap},
            )
        ],
        StateChange(run_id=run_id, expected_version=record.version),
    )


def _effective_reset(resets_at: datetime | None, now: datetime) -> datetime:
    if resets_at is not None and resets_at > now:
        return resets_at
    return now + MIN_PLAN_WAIT


def _record_block(
    store: Store,
    run_id: RunId,
    decision: LimitReached | WaitForPlanReset | PaidUsageBlocked | RunPaused,
    *,
    now: datetime,
    paused_until: datetime | None = None,
) -> SessionBlocked:
    record = store.load_run(run_id)
    if isinstance(decision, PaidUsageBlocked):
        paused = _pause_run(record.status, PauseReason.USAGE_LIMIT)
        ev = Event("limit.paid_usage_blocked", {"reason": decision.reason})
    elif isinstance(decision, LimitReached):
        paused = _pause_run(record.status, PauseReason.USAGE_LIMIT)
        ev = Event(
            "limit.reached",
            {
                "scope": decision.scope,
                "used_micropoints": decision.used_micropoints,
                "limit_micropoints": decision.limit_micropoints,
            },
        )
    elif isinstance(decision, RunPaused):
        return SessionBlocked(decision)
    else:
        if (
            record.status.state is RunState.PAUSED
            and record.status.pause_reason is PauseReason.PLAN_LIMIT
            and paused_until is not None
            and now < paused_until
        ):
            return SessionBlocked(decision)
        paused = _pause_run(record.status, PauseReason.PLAN_LIMIT)
        effective = _effective_reset(decision.resets_at, now)
        ev = Event(
            "plan.waiting",
            {
                "reason": decision.reason,
                "window": decision.window,
                "resets_at": effective.isoformat(),
            },
        )
    store.append(
        [ev],
        StateChange(run_id=run_id, run=paused, expected_version=record.version),
    )
    return SessionBlocked(decision)


def run_limited_session(
    store: Store,
    runner: AgentRunner,
    run_id: RunId,
    task_id: TaskId,
    spec: SessionSpec,
    config: LimitConfig,
    *,
    clock: Clock = _default_clock,
    on_event: Listener | None = None,
) -> SessionOutcome:
    """Enforce limits, plan reserve, and crash cap charging around one `AgentRunner.run`."""
    _charge_pending_if_any(store, run_id)

    record = store.load_run(run_id)
    events = store.load_events(run_id)
    snap = usage_from_events(events)
    now = clock()

    decision = check_budget(config, snap, task_id, now=now)
    if not isinstance(decision, AllowSession):
        return _record_block(store, run_id, decision, now=now, paused_until=snap.paused_until)

    if record.status.state is RunState.PAUSED:
        if not auto_continue_if_ready(store, run_id, clock=clock):
            reason = record.status.pause_reason
            if reason is not None and reason is not PauseReason.PLAN_LIMIT:
                return SessionBlocked(RunPaused(reason))
            return SessionBlocked(
                WaitForPlanReset("plan limit active until reset", snap.paused_until)
            )
        record = store.load_run(run_id)

    cap = decision.session_cap_micropoints
    session_id = uuid.uuid4().hex[:12]
    capped_spec = replace(spec, point_cap_micropoints=cap)

    store.append(
        [
            Event(
                "session.started",
                {"session_id": session_id, "task_id": task_id, "cap_micropoints": cap},
            )
        ],
        StateChange(run_id=run_id, expected_version=record.version),
    )

    plan_events: list[Event] = []

    def handle_event(event: SessionEvent) -> None:
        if event.kind == "plan_status":
            payload: dict[str, str | int | bool | None] = {
                "window": event.data.get("window", ""),
                "status": event.data.get("status", ""),
                "resets_at": event.data.get("resets_at", "") or None,
            }
            if "utilization" in event.data:
                payload["utilization"] = event.data["utilization"]
            plan_events.append(Event("session.plan_status", payload))
        if on_event is not None:
            on_event(event)

    result = runner.run(capped_spec, handle_event)
    record = store.load_run(run_id)
    tail_events = list(plan_events)
    paused: RunStatus | None = None

    if isinstance(result, Finished):
        tail_events.append(
            Event("session.finished", _usage_payload(session_id, task_id, result.usage))
        )
    elif isinstance(result, Capped):
        tail_events.append(
            Event("session.capped", _usage_payload(session_id, task_id, result.usage))
        )
    elif isinstance(result, PlanLimit):
        payload = _usage_payload(session_id, task_id, result.usage)
        effective = _effective_reset(result.resets_at, clock())
        payload["resets_at"] = effective.isoformat()
        tail_events.append(Event("session.plan_limit", payload))
        paused = _pause_run(record.status, PauseReason.PLAN_LIMIT)
    elif isinstance(result, Refused):
        paid = _is_paid_refusal(result.reason)
        payload = _usage_payload(session_id, task_id, result.usage)
        payload["reason"] = result.reason
        payload["paid_extra_usage"] = paid
        tail_events.append(Event("session.refused", payload))
        paused = _pause_run(
            record.status,
            PauseReason.USAGE_LIMIT if paid else PauseReason.PROVIDER,
        )
    else:
        payload = _usage_payload(session_id, task_id, result.usage)
        payload["message"] = result.message
        tail_events.append(Event("session.provider_error", payload))
        paused = _pause_run(record.status, PauseReason.PROVIDER)

    store.append(
        tail_events,
        StateChange(run_id=run_id, run=paused, expected_version=record.version),
    )
    return SessionCompleted(result=result, session_id=session_id, cap_micropoints=cap)


__all__ = [
    "MIN_PLAN_WAIT",
    "Clock",
    "SessionBlocked",
    "SessionCompleted",
    "SessionOutcome",
    "UsageView",
    "auto_continue_if_ready",
    "resume_after_paid_usage_block",
    "run_limited_session",
    "usage_view",
]
