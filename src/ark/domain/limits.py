"""Pure usage accounting, limits, and plan-reserve rules (S2.2, ADR-018, §7.6)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from types import MappingProxyType
from typing import Literal

from .ids import TaskId
from .run import PauseReason, RunState, RunStatus, resumes_automatically
from .values import Event

MICROPOINTS_PER_POINT = 1_000_000
DEFAULT_FIVE_HOUR_RESERVE = 0.80  # D2 / ADR-018: 80% of five-hour window
DEFAULT_WEEKLY_RESERVE = 0.70  # D2 / ADR-018: 70% of weekly window
MIN_PLAN_WAIT = timedelta(minutes=15)

_TERMINAL_SESSION_EVENTS = frozenset(
    {
        "session.finished",
        "session.capped",
        "session.refused",
        "session.provider_error",
        "session.plan_limit",
        "session.charged_full_cap",
    }
)


@dataclass(frozen=True)
class LimitConfig:
    """Per-run, per-task, and per-session limits plus plan reserves (ADR-018)."""

    run_limit_micropoints: int
    task_limit_micropoints: int
    session_cap_micropoints: int
    five_hour_reserve: float = DEFAULT_FIVE_HOUR_RESERVE
    weekly_reserve: float = DEFAULT_WEEKLY_RESERVE

    def __post_init__(self) -> None:
        if self.run_limit_micropoints < 1:
            raise ValueError("LimitConfig.run_limit_micropoints must be at least 1")
        if self.task_limit_micropoints < 1:
            raise ValueError("LimitConfig.task_limit_micropoints must be at least 1")
        if self.session_cap_micropoints < 1:
            raise ValueError("LimitConfig.session_cap_micropoints must be at least 1")
        for label, value in (
            ("five_hour_reserve", self.five_hour_reserve),
            ("weekly_reserve", self.weekly_reserve),
        ):
            if not _is_finite(value) or not (0.0 < value <= 1.0):
                raise ValueError(f"LimitConfig.{label} must be in (0.0, 1.0]")


@dataclass(frozen=True)
class PlanWindowStatus:
    """Latest status reported for one Claude plan rate-limit window."""

    window: str
    status: str
    utilization: float | None = None
    resets_at: datetime | None = None


@dataclass(frozen=True)
class UsageSnapshot:
    """Derived usage and plan state reconstructed from stored `Event` rows."""

    run_micropoints: int = 0
    task_micropoints: Mapping[TaskId, int] = field(default_factory=lambda: {})
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    sessions_started: int = 0
    sessions_completed: int = 0
    sessions_charged_full_cap: int = 0
    plan_windows: Mapping[str, PlanWindowStatus] = field(default_factory=lambda: {})
    paused_until: datetime | None = None
    waiting_for_window: str = ""
    extra_usage_refused: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "task_micropoints", MappingProxyType(dict(self.task_micropoints)))
        object.__setattr__(self, "plan_windows", MappingProxyType(dict(self.plan_windows)))


@dataclass(frozen=True)
class AllowSession:
    session_cap_micropoints: int
    kind: Literal["allow"] = "allow"


@dataclass(frozen=True)
class LimitReached:
    scope: Literal["run", "task"]
    used_micropoints: int
    limit_micropoints: int
    kind: Literal["limit"] = "limit"


@dataclass(frozen=True)
class WaitForPlanReset:
    reason: str
    resets_at: datetime | None = None
    window: str = ""
    kind: Literal["wait"] = "wait"


@dataclass(frozen=True)
class PaidUsageBlocked:
    reason: str
    kind: Literal["paid"] = "paid"


@dataclass(frozen=True)
class RunPaused:
    reason: PauseReason
    kind: Literal["paused"] = "paused"


LimitDecision = AllowSession | LimitReached | WaitForPlanReset | PaidUsageBlocked | RunPaused


def _is_finite(value: float) -> bool:
    return value == value and value not in (float("inf"), float("-inf"))


def _pos_int(value: object) -> int:
    if isinstance(value, bool):
        return 0
    return value if isinstance(value, int) and value > 0 else 0


def _parse_iso(value: object) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else None


def _parse_util(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        f = float(value)
    elif isinstance(value, str):
        try:
            f = float(value.strip())
        except ValueError:
            return None
    else:
        return None
    if not _is_finite(f) or f < 0.0:
        return None
    return f


def _window_reserve(window: str, config: LimitConfig) -> float | None:
    lower = window.lower()
    if "five_hour" in lower:
        return config.five_hour_reserve
    if "seven_day" in lower or "weekly" in lower:
        return config.weekly_reserve
    return None


def check_budget(
    config: LimitConfig,
    usage: UsageSnapshot,
    task_id: TaskId,
    *,
    now: datetime,
) -> LimitDecision:
    """Decide whether a session for `task_id` may start, and with what cap (ADR-018)."""
    if usage.extra_usage_refused:
        return PaidUsageBlocked("paid extra usage was reported; ARK will not start a session")
    if usage.run_micropoints >= config.run_limit_micropoints:
        return LimitReached("run", usage.run_micropoints, config.run_limit_micropoints)
    task_used = usage.task_micropoints.get(task_id, 0)
    if task_used >= config.task_limit_micropoints:
        return LimitReached("task", task_used, config.task_limit_micropoints)
    if usage.paused_until is not None and now < usage.paused_until:
        return WaitForPlanReset("plan limit active until reset", usage.paused_until)
    for win in usage.plan_windows.values():
        reserve = _window_reserve(win.window, config)
        if reserve is None or win.utilization is None:
            continue
        if win.resets_at is not None and now >= win.resets_at:
            continue
        if win.utilization >= reserve:
            if (
                win.resets_at is None
                and usage.paused_until is not None
                and now >= usage.paused_until
                and usage.waiting_for_window == win.window
            ):
                continue
            return WaitForPlanReset(
                f"plan {win.window} usage {win.utilization:.0%} is at reserve {reserve:.0%}",
                win.resets_at if win.resets_at is not None else now + MIN_PLAN_WAIT,
                win.window,
            )
    cap = min(
        config.session_cap_micropoints,
        config.run_limit_micropoints - usage.run_micropoints,
        config.task_limit_micropoints - task_used,
    )
    return AllowSession(cap)


def pending_session_cap(events: Sequence[Event]) -> tuple[str, TaskId, int] | None:
    """Return `(session_id, task_id, cap_micropoints)` for an unfinished session, if any."""
    pending: tuple[str, TaskId, int] | None = None
    for ev in events:
        if ev.kind == "session.started":
            sid = str(ev.payload.get("session_id", ""))
            raw_tid = ev.payload.get("task_id")
            if raw_tid is None:
                continue
            tid = TaskId(str(raw_tid))
            cap = _pos_int(ev.payload.get("cap_micropoints"))
            pending = (sid, tid, cap)
        elif ev.kind in _TERMINAL_SESSION_EVENTS:
            ev_sid = ev.payload.get("session_id")
            if pending is not None and (ev_sid is None or str(ev_sid) == pending[0]):
                pending = None
    return pending


def usage_from_events(events: Sequence[Event]) -> UsageSnapshot:
    """Reconstruct cumulative usage and plan status deterministically from stored events."""
    run_mp = 0
    task_mp: dict[TaskId, int] = {}
    in_tok = 0
    out_tok = 0
    cached_tok = 0
    started = 0
    completed = 0
    charged_caps = 0
    windows: dict[str, PlanWindowStatus] = {}
    paused_until: datetime | None = None
    waiting_for_window = ""
    extra_refused = False
    pending_caps: dict[str, tuple[TaskId, int]] = {}

    for ev in events:
        p = ev.payload
        if ev.kind == "session.started":
            started += 1
            sid = str(p.get("session_id", ""))
            raw_tid = p.get("task_id")
            if sid and raw_tid is not None:
                pending_caps[sid] = (TaskId(str(raw_tid)), _pos_int(p.get("cap_micropoints")))
        elif ev.kind == "session.plan_status":
            win = str(p.get("window", "")).strip()
            if win:
                windows[win] = PlanWindowStatus(
                    window=win,
                    status=str(p.get("status", "")),
                    utilization=_parse_util(p.get("utilization")),
                    resets_at=_parse_iso(p.get("resets_at")),
                )
                if waiting_for_window == win:
                    waiting_for_window = ""
        elif ev.kind == "session.charged_full_cap":
            sid = str(p.get("session_id", ""))
            prior = pending_caps.pop(sid, None)
            raw_tid = p.get("task_id")
            tid = TaskId(str(raw_tid)) if raw_tid is not None else (prior[0] if prior else None)
            cap = _pos_int(p.get("cap_micropoints")) or (prior[1] if prior else 0)
            run_mp += cap
            if tid is not None:
                task_mp[tid] = task_mp.get(tid, 0) + cap
            charged_caps += 1
        elif ev.kind in _TERMINAL_SESSION_EVENTS:
            sid = str(p.get("session_id", ""))
            prior = pending_caps.pop(sid, None)
            raw_tid = p.get("task_id")
            tid = TaskId(str(raw_tid)) if raw_tid is not None else (prior[0] if prior else None)
            mp = _pos_int(p.get("micropoints"))
            run_mp += mp
            if tid is not None:
                task_mp[tid] = task_mp.get(tid, 0) + mp
            in_tok += _pos_int(p.get("input_tokens"))
            out_tok += _pos_int(p.get("output_tokens"))
            cached_tok += _pos_int(p.get("cached_tokens"))
            if ev.kind in ("session.finished", "session.capped"):
                completed += 1
            if ev.kind == "session.plan_limit":
                dt = _parse_iso(p.get("resets_at"))
                if dt is not None:
                    paused_until = dt
            if ev.kind == "session.refused" and p.get("paid_extra_usage") is True:
                extra_refused = True
        elif ev.kind == "plan.waiting":
            dt = _parse_iso(p.get("resets_at"))
            if dt is not None:
                paused_until = dt
            waiting_for_window = str(p.get("window", "")).strip()
        elif ev.kind == "run.resumed":
            paused_until = None
            waiting_for_window = ""
        elif ev.kind == "limit.paid_usage_cleared" and p.get("self_test_ok") is True:
            extra_refused = False

    return UsageSnapshot(
        run_micropoints=run_mp,
        task_micropoints=task_mp,
        input_tokens=in_tok,
        output_tokens=out_tok,
        cached_tokens=cached_tok,
        sessions_started=started,
        sessions_completed=completed,
        sessions_charged_full_cap=charged_caps,
        plan_windows=windows,
        paused_until=paused_until,
        waiting_for_window=waiting_for_window,
        extra_usage_refused=extra_refused,
    )


def can_auto_continue(status: RunStatus, usage: UsageSnapshot, *, now: datetime) -> bool:
    """True only when a run paused for `PLAN_LIMIT` is past its reset and paid usage is off."""
    if status.state is not RunState.PAUSED or status.pause_reason is None:
        return False
    if not resumes_automatically(status.pause_reason):
        return False
    if usage.extra_usage_refused or usage.paused_until is None:
        return False
    return now >= usage.paused_until


__all__ = [
    "DEFAULT_FIVE_HOUR_RESERVE",
    "DEFAULT_WEEKLY_RESERVE",
    "MICROPOINTS_PER_POINT",
    "MIN_PLAN_WAIT",
    "AllowSession",
    "LimitConfig",
    "LimitDecision",
    "LimitReached",
    "PaidUsageBlocked",
    "PlanWindowStatus",
    "RunPaused",
    "UsageSnapshot",
    "WaitForPlanReset",
    "can_auto_continue",
    "check_budget",
    "pending_session_cap",
    "usage_from_events",
]
