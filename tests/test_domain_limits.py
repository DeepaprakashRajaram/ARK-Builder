"""Tests for pure domain limits, plan reserve, and usage accounting (S2.2, ADR-018)."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta

import pytest

from ark.domain.ids import TaskId
from ark.domain.limits import (
    DEFAULT_FIVE_HOUR_RESERVE,
    DEFAULT_WEEKLY_RESERVE,
    MICROPOINTS_PER_POINT,
    AllowSession,
    LimitConfig,
    LimitReached,
    PaidUsageBlocked,
    PlanWindowStatus,
    UsageSnapshot,
    can_auto_continue,
    check_budget,
    pending_session_cap,
    usage_from_events,
)
from ark.domain.run import PauseReason, RunState, RunStatus
from ark.domain.values import Event

T0 = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)
TASK_A = TaskId("task-a")
TASK_B = TaskId("task-b")


def _cfg(**changes: object) -> LimitConfig:
    values: dict[str, object] = {
        "run_limit_micropoints": 100 * MICROPOINTS_PER_POINT,
        "task_limit_micropoints": 40 * MICROPOINTS_PER_POINT,
        "session_cap_micropoints": 25 * MICROPOINTS_PER_POINT,
        "five_hour_reserve": DEFAULT_FIVE_HOUR_RESERVE,
        "weekly_reserve": DEFAULT_WEEKLY_RESERVE,
    }
    values.update(changes)
    return LimitConfig(**values)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "changes",
    [
        {"run_limit_micropoints": 0},
        {"run_limit_micropoints": -1},
        {"task_limit_micropoints": 0},
        {"session_cap_micropoints": 0},
        {"five_hour_reserve": 0.0},
        {"five_hour_reserve": 1.01},
        {"weekly_reserve": 0.0},
        {"weekly_reserve": -0.5},
    ],
)
def test_limit_config_rejects_invalid_values(changes: dict[str, object]) -> None:
    with pytest.raises(ValueError, match="LimitConfig"):
        _cfg(**changes)


def test_default_reserves_match_d2() -> None:
    cfg = _cfg()
    assert cfg.five_hour_reserve == 0.80
    assert cfg.weekly_reserve == 0.70


def test_allow_session_clamps_cap_to_remaining_run_and_task() -> None:
    cfg = _cfg(
        run_limit_micropoints=100,
        task_limit_micropoints=40,
        session_cap_micropoints=50,
    )
    assert check_budget(cfg, UsageSnapshot(), TASK_A, now=T0) == AllowSession(40)

    # Task remaining is smaller than session cap.
    u1 = UsageSnapshot(run_micropoints=35, task_micropoints={TASK_A: 35})
    assert check_budget(cfg, u1, TASK_A, now=T0) == AllowSession(5)

    # Run remaining is smaller than task remaining.
    u2 = UsageSnapshot(run_micropoints=92, task_micropoints={TASK_A: 10})
    assert check_budget(cfg, u2, TASK_A, now=T0) == AllowSession(8)


def test_run_and_task_limits_block_new_sessions() -> None:
    cfg = _cfg(run_limit_micropoints=100, task_limit_micropoints=40, session_cap_micropoints=25)
    u_run = UsageSnapshot(run_micropoints=100, task_micropoints={TASK_A: 20})
    assert check_budget(cfg, u_run, TASK_A, now=T0) == LimitReached("run", 100, 100)

    u_task = UsageSnapshot(run_micropoints=40, task_micropoints={TASK_A: 40})
    assert check_budget(cfg, u_task, TASK_A, now=T0) == LimitReached("task", 40, 40)
    # Different task can still run until run limit is hit.
    assert check_budget(cfg, u_task, TASK_B, now=T0) == AllowSession(25)


def test_paid_extra_usage_blocks_permanently() -> None:
    cfg = _cfg()
    u = UsageSnapshot(extra_usage_refused=True, paused_until=T0 - timedelta(hours=10))
    dec = check_budget(cfg, u, TASK_A, now=T0)
    assert isinstance(dec, PaidUsageBlocked)


def test_paused_until_waits_until_reset() -> None:
    cfg = _cfg()
    resets = T0 + timedelta(hours=2)
    u = UsageSnapshot(paused_until=resets)
    assert check_budget(cfg, u, TASK_A, now=T0) == check_budget(
        cfg, u, TASK_A, now=resets - timedelta(seconds=1)
    )
    dec = check_budget(cfg, u, TASK_A, now=T0)
    assert dec.kind == "wait"
    assert isinstance(check_budget(cfg, u, TASK_A, now=resets), AllowSession)


@pytest.mark.parametrize(
    ("window", "util", "blocked"),
    [
        ("five_hour", 0.79, False),
        ("five_hour", 0.80, True),
        ("five_hour", 0.95, True),
        ("seven_day", 0.69, False),
        ("seven_day", 0.70, True),
        ("weekly", 0.70, True),
        ("five_hour", None, False),
    ],
)
def test_plan_reserve_enforced_when_utilization_reported(
    window: str, util: float | None, blocked: bool
) -> None:
    cfg = _cfg()
    resets = T0 + timedelta(hours=1)
    u = UsageSnapshot(plan_windows={window: PlanWindowStatus(window, "allowed", util, resets)})
    dec = check_budget(cfg, u, TASK_A, now=T0)
    assert (dec.kind == "wait") is blocked
    # After the window resets, reserve no longer blocks.
    assert isinstance(check_budget(cfg, u, TASK_A, now=resets), AllowSession)


def test_usage_from_events_and_pending_session_cap() -> None:
    resets = T0 + timedelta(hours=3)
    events = [
        Event("session.started", {"session_id": "s1", "task_id": "task-a", "cap_micropoints": 50}),
    ]
    assert pending_session_cap(events) == ("s1", TASK_A, 50)

    events.extend(
        [
            Event(
                "session.plan_status",
                {
                    "window": "five_hour",
                    "status": "allowed_warning",
                    "utilization": "0.82",
                    "resets_at": resets.isoformat(),
                },
            ),
            Event(
                "session.finished",
                {
                    "session_id": "s1",
                    "task_id": "task-a",
                    "micropoints": 30,
                    "input_tokens": 100,
                    "output_tokens": 20,
                    "cached_tokens": 50,
                },
            ),
            Event(
                "session.started",
                {"session_id": "s2", "task_id": "task-a", "cap_micropoints": 20},
            ),
            Event(
                "session.charged_full_cap",
                {"session_id": "s2", "task_id": "task-a", "cap_micropoints": 20},
            ),
            Event(
                "session.started",
                {"session_id": "s3", "task_id": "task-b", "cap_micropoints": 15},
            ),
            Event(
                "session.plan_limit",
                {
                    "session_id": "s3",
                    "task_id": "task-b",
                    "micropoints": 5,
                    "input_tokens": 10,
                    "output_tokens": 2,
                    "cached_tokens": 0,
                    "resets_at": resets.isoformat(),
                },
            ),
        ]
    )
    assert pending_session_cap(events) is None
    snap = usage_from_events(events)
    assert snap.run_micropoints == 55
    assert snap.task_micropoints[TASK_A] == 50
    assert snap.task_micropoints[TASK_B] == 5
    assert snap.input_tokens == 110
    assert snap.output_tokens == 22
    assert snap.cached_tokens == 50
    assert snap.sessions_started == 3
    assert snap.sessions_completed == 1
    assert snap.sessions_charged_full_cap == 1
    assert snap.paused_until == resets
    assert snap.plan_windows["five_hour"].utilization == pytest.approx(0.82)

    events.append(Event("run.resumed", {"auto": True}))
    assert usage_from_events(events).paused_until is None

    events.append(
        Event(
            "session.refused",
            {"session_id": "s4", "task_id": "task-b", "micropoints": 0, "paid_extra_usage": True},
        )
    )
    assert usage_from_events(events).extra_usage_refused is True


def test_can_auto_continue_only_for_plan_limit_after_reset() -> None:
    resets = T0 + timedelta(hours=1)
    u = UsageSnapshot(paused_until=resets)
    plan_paused = RunStatus(RunState.PAUSED, RunState.BUILD, PauseReason.PLAN_LIMIT)
    assert can_auto_continue(plan_paused, u, now=resets - timedelta(seconds=1)) is False
    assert can_auto_continue(plan_paused, u, now=resets) is True

    # Extra usage blocks auto-continue even after reset.
    u_paid = UsageSnapshot(paused_until=resets, extra_usage_refused=True)
    assert can_auto_continue(plan_paused, u_paid, now=resets) is False

    # Missing paused_until never auto-continues.
    assert can_auto_continue(plan_paused, UsageSnapshot(), now=resets) is False

    # Other pause reasons never auto-continue.
    for reason in PauseReason:
        if reason is PauseReason.PLAN_LIMIT:
            continue
        paused = RunStatus(RunState.PAUSED, RunState.BUILD, reason)
        assert can_auto_continue(paused, u, now=resets) is False

    # Non-paused run never auto-continues.
    assert can_auto_continue(RunStatus(RunState.BUILD), u, now=resets) is False


def test_random_usage_sequences_never_pass_limit_by_more_than_one_turn() -> None:
    rng = random.Random(20261221)  # noqa: S311  deterministic test sequence
    for _ in range(200):
        run_limit = rng.randint(50, 500)
        task_limit = rng.randint(20, run_limit)
        session_cap = rng.randint(10, 120)
        one_turn = rng.randint(1, 25)
        cfg = _cfg(
            run_limit_micropoints=run_limit,
            task_limit_micropoints=task_limit,
            session_cap_micropoints=session_cap,
        )
        tasks = [TaskId(f"t-{i}") for i in range(rng.randint(1, 4))]
        events: list[Event] = []
        now = T0
        for step in range(100):
            tid = rng.choice(tasks)
            snap = usage_from_events(events)
            dec = check_budget(cfg, snap, tid, now=now)
            if isinstance(dec, AllowSession):
                assert dec.session_cap_micropoints >= 1
                assert dec.session_cap_micropoints <= session_cap
                assert snap.run_micropoints < run_limit
                assert snap.task_micropoints.get(tid, 0) < task_limit
                sid = f"s-{step}"
                cap = dec.session_cap_micropoints
                events.append(
                    Event(
                        "session.started",
                        {"session_id": sid, "task_id": tid, "cap_micropoints": cap},
                    )
                )
                outcome = rng.choice(("finish", "capped_overshoot", "crash", "plan_limit"))
                if outcome == "crash":
                    events.append(
                        Event(
                            "session.charged_full_cap",
                            {"session_id": sid, "task_id": tid, "cap_micropoints": cap},
                        )
                    )
                elif outcome == "plan_limit":
                    used = rng.randint(0, cap)
                    resets = now + timedelta(minutes=30)
                    events.append(
                        Event(
                            "session.plan_limit",
                            {
                                "session_id": sid,
                                "task_id": tid,
                                "micropoints": used,
                                "resets_at": resets.isoformat(),
                            },
                        )
                    )
                elif outcome == "capped_overshoot":
                    # SDK can overshoot a session cap by at most one turn.
                    used = cap + rng.randint(0, one_turn)
                    events.append(
                        Event(
                            "session.capped",
                            {"session_id": sid, "task_id": tid, "micropoints": used},
                        )
                    )
                else:
                    used = rng.randint(0, cap)
                    events.append(
                        Event(
                            "session.finished",
                            {"session_id": sid, "task_id": tid, "micropoints": used},
                        )
                    )
            elif dec.kind == "wait":
                now += timedelta(minutes=30)
            else:
                assert isinstance(dec, LimitReached)
                # Once run limit is reached, no task can proceed.
                if dec.scope == "run":
                    for other in tasks:
                        assert not isinstance(check_budget(cfg, snap, other, now=now), AllowSession)
                    break

        final = usage_from_events(events)
        assert final.run_micropoints <= run_limit + one_turn
        for tid in tasks:
            assert final.task_micropoints.get(tid, 0) <= task_limit + one_turn
