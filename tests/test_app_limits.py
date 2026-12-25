"""Tests for `ark.app.limits` (S2.2, SEC-12, ADR-018, §7.6). Offline, simulated clock."""

from __future__ import annotations

import random
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from tests.agent_recordings import init, rate, replay, result, say

from ark.adapters.claude_agent import ClaudeAgentRunner
from ark.adapters.fake_agent import FakeAgentRunner, Recording
from ark.adapters.store import SqliteStore
from ark.app.limits import (
    MIN_PLAN_WAIT,
    SessionBlocked,
    SessionCompleted,
    auto_continue_if_ready,
    run_limited_session,
    usage_view,
)
from ark.domain.ids import ProjectId, RunId, TaskId
from ark.domain.limits import (
    MICROPOINTS_PER_POINT,
    LimitConfig,
    LimitReached,
    PaidUsageBlocked,
    RunPaused,
    WaitForPlanReset,
    pending_session_cap,
)
from ark.domain.run import PauseReason, RunState, RunStatus
from ark.domain.task import TaskState, TaskStatus
from ark.domain.values import (
    Capped,
    Event,
    Finished,
    PlanLimit,
    Refused,
    Role,
    SessionEvent,
    SessionSpec,
    StateChange,
    Usage,
)

T0 = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)
PROJ = ProjectId("proj-1")
RUN = RunId("run-1")
TASK = TaskId("task-1")
TASK_2 = TaskId("task-2")


class FakeClock:
    def __init__(self, now: datetime = T0) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, delta: timedelta) -> None:
        self.now += delta


def _open(tmp_path: Path) -> SqliteStore:
    return SqliteStore.open(tmp_path / "ark.db")


def _seed(store: SqliteStore, *, tasks: tuple[TaskId, ...] = (TASK,)) -> None:
    store.add_project(PROJ, "Demo", "C:/ark-test/demo")
    store.add_run(
        RUN,
        PROJ,
        RunStatus(RunState.BUILD),
        {t: TaskStatus(TaskState.IMPLEMENTING) for t in tasks},
        [Event("run.started", {"tip": "0" * 40})],
    )


def _spec(cap: int = 100 * MICROPOINTS_PER_POINT) -> SessionSpec:
    return SessionSpec(
        model="claude-haiku-5-5",
        role=Role.WORKER,
        prompt="do task",
        tools=(),
        max_turns=5,
        point_cap_micropoints=cap,
    )


def _cfg(
    *,
    run_limit: int = 100,
    task_limit: int = 40,
    session_cap: int = 25,
) -> LimitConfig:
    return LimitConfig(
        run_limit_micropoints=run_limit,
        task_limit_micropoints=task_limit,
        session_cap_micropoints=session_cap,
    )


def test_sec12_paid_credential_refuses_without_calling_sdk_or_leaking_value(tmp_path: Path) -> None:
    store = _open(tmp_path)
    try:
        _seed(store)
        calls: list[object] = []

        async def never(**kwargs: Any) -> AsyncIterator[object]:
            calls.append(kwargs)
            raise AssertionError("SDK must never be called")
            yield  # pragma: no cover

        secret = "sk" + "-ant-fake-planted-value-9988"
        runner = ClaudeAgentRunner(
            query_fn=never, environ={"ANTHROPIC_API_KEY": secret}, work_root=tmp_path
        )
        out = run_limited_session(store, runner, RUN, TASK, _spec(50), _cfg(), clock=FakeClock())
        assert isinstance(out, SessionCompleted)
        assert isinstance(out.result, Refused)
        assert calls == []
        assert secret not in out.result.reason
        rec = store.load_run(RUN)
        assert rec.status.state is RunState.PAUSED
        assert rec.status.pause_reason is PauseReason.USAGE_LIMIT
        # Nothing in stored events contains the secret value.
        for ev in store.load_events(RUN):
            assert secret not in str(ev.payload)
        # Subsequent call is permanently blocked without invoking runner.
        out2 = run_limited_session(store, runner, RUN, TASK, _spec(50), _cfg(), clock=FakeClock())
        assert isinstance(out2, SessionBlocked)
        assert isinstance(out2.decision, PaidUsageBlocked)
    finally:
        store.close()


def test_sec12_paid_extra_usage_stops_and_blocks_future_sessions(tmp_path: Path) -> None:
    store = _open(tmp_path)
    try:
        _seed(store)
        fake = FakeAgentRunner(
            [
                Recording(
                    (SessionEvent("init"),),
                    Refused(Usage(5), "Claude reported paid extra usage; ARK stops"),
                ),
                Recording((SessionEvent("init"),), Finished(Usage(5))),
            ]
        )
        clock = FakeClock()
        out1 = run_limited_session(store, fake, RUN, TASK, _spec(50), _cfg(), clock=clock)
        assert isinstance(out1, SessionCompleted)
        assert isinstance(out1.result, Refused)
        assert store.load_run(RUN).status.pause_reason is PauseReason.USAGE_LIMIT

        out2 = run_limited_session(store, fake, RUN, TASK, _spec(50), _cfg(), clock=clock)
        assert isinstance(out2, SessionBlocked)
        assert isinstance(out2.decision, PaidUsageBlocked)
        assert len(fake.specs) == 1  # second session never started
    finally:
        store.close()


def test_session_cap_is_clamped_and_limits_pause_run(tmp_path: Path) -> None:
    store = _open(tmp_path)
    try:
        _seed(store, tasks=(TASK, TASK_2))
        cfg = _cfg(run_limit=50, task_limit=30, session_cap=40)
        fake = FakeAgentRunner(
            [
                Recording((), Finished(Usage(20, 10, 5, 2))),
                Recording((), Finished(Usage(10, 4, 2, 1))),
                Recording((), Finished(Usage(20, 4, 2, 1))),
            ]
        )
        clock = FakeClock()

        # First call clamped to task_limit (30) < session_cap (40).
        out1 = run_limited_session(store, fake, RUN, TASK, _spec(100), cfg, clock=clock)
        assert isinstance(out1, SessionCompleted)
        assert fake.specs[0].point_cap_micropoints == 30

        # Second call clamped to task remaining (10).
        out2 = run_limited_session(store, fake, RUN, TASK, _spec(100), cfg, clock=clock)
        assert isinstance(out2, SessionCompleted)
        assert fake.specs[1].point_cap_micropoints == 10

        # Task 1 now exhausted; refuses without calling runner.
        out3 = run_limited_session(store, fake, RUN, TASK, _spec(100), cfg, clock=clock)
        assert isinstance(out3, SessionBlocked)
        assert out3.decision == LimitReached("task", 30, 30)
        assert len(fake.specs) == 2
        assert store.load_run(RUN).status.pause_reason is PauseReason.USAGE_LIMIT
    finally:
        store.close()


def test_plan_reserve_from_plan_status_event_waits_for_reset(tmp_path: Path) -> None:
    store = _open(tmp_path)
    try:
        _seed(store)
        resets = T0 + timedelta(hours=2)
        clock = FakeClock(T0)
        fake = FakeAgentRunner(
            [
                Recording(
                    (
                        SessionEvent(
                            "plan_status",
                            {
                                "window": "five_hour",
                                "status": "allowed_warning",
                                "utilization": "0.85",
                                "resets_at": resets.isoformat(),
                            },
                        ),
                    ),
                    Finished(Usage(10)),
                ),
                Recording((), Finished(Usage(5))),
            ]
        )
        out1 = run_limited_session(store, fake, RUN, TASK, _spec(50), _cfg(), clock=clock)
        assert isinstance(out1, SessionCompleted)

        # Next session blocked because five_hour utilization >= 80%.
        out2 = run_limited_session(store, fake, RUN, TASK, _spec(50), _cfg(), clock=clock)
        assert isinstance(out2, SessionBlocked)
        assert isinstance(out2.decision, WaitForPlanReset)
        assert len(fake.specs) == 1
        assert store.load_run(RUN).status.pause_reason is PauseReason.PLAN_LIMIT

        # After reset, run auto-continues and finishes second session.
        clock.advance(timedelta(hours=2))
        out3 = run_limited_session(store, fake, RUN, TASK, _spec(50), _cfg(), clock=clock)
        assert isinstance(out3, SessionCompleted)
        assert len(fake.specs) == 2
    finally:
        store.close()


def test_plan_limit_pause_survives_restart_and_auto_continues_after_reset(tmp_path: Path) -> None:
    resets = T0 + timedelta(hours=5)
    clock = FakeClock(T0)

    store1 = _open(tmp_path)
    try:
        _seed(store1)
        fake1 = FakeAgentRunner(
            [
                Recording(
                    (SessionEvent("plan_status", {"status": "rejected", "window": "five_hour"}),),
                    PlanLimit(resets, Usage(8, 100, 20, 10)),
                )
            ]
        )
        out1 = run_limited_session(store1, fake1, RUN, TASK, _spec(50), _cfg(), clock=clock)
        assert isinstance(out1, SessionCompleted)
        assert isinstance(out1.result, PlanLimit)
        rec = store1.load_run(RUN)
        assert rec.status.state is RunState.PAUSED
        assert rec.status.pause_reason is PauseReason.PLAN_LIMIT
        # Plan limit never burns a task attempt.
        assert rec.tasks[TASK].attempts_used == 0
    finally:
        store1.close()

    # Simulated restart: fresh SqliteStore opened on the same DB file.
    store2 = _open(tmp_path)
    try:
        fake2 = FakeAgentRunner([Recording((), Finished(Usage(7, 50, 10, 5)))])
        # Before reset: stays paused and does not start.
        clock.advance(timedelta(hours=4, minutes=59))
        assert auto_continue_if_ready(store2, RUN, clock=clock) is False
        blocked = run_limited_session(store2, fake2, RUN, TASK, _spec(50), _cfg(), clock=clock)
        assert isinstance(blocked, SessionBlocked)
        assert isinstance(blocked.decision, WaitForPlanReset)
        assert len(fake2.specs) == 0

        # At reset: automatically resumes and completes.
        clock.advance(timedelta(minutes=1))
        assert auto_continue_if_ready(store2, RUN, clock=clock) is True
        assert store2.load_run(RUN).status.state is RunState.BUILD
        out2 = run_limited_session(store2, fake2, RUN, TASK, _spec(50), _cfg(), clock=clock)
        assert isinstance(out2, SessionCompleted)
        assert isinstance(out2.result, Finished)
        assert len(fake2.specs) == 1

        view = usage_view(store2, RUN, _cfg())
        assert view.run_micropoints == 15
        assert view.task_micropoints[TASK] == 15
        assert view.input_tokens == 150
        assert view.output_tokens == 30
        assert view.cached_tokens == 15
    finally:
        store2.close()


def test_dangling_session_started_is_charged_full_cap_before_next_session(tmp_path: Path) -> None:
    store = _open(tmp_path)
    try:
        _seed(store)
        rec = store.load_run(RUN)
        store.append(
            [
                Event(
                    "session.started",
                    {"session_id": "crashed-1", "task_id": TASK, "cap_micropoints": 40},
                )
            ],
            StateChange(run_id=RUN, expected_version=rec.version),
        )
        fake = FakeAgentRunner([Recording((), Finished(Usage(1)))])
        out = run_limited_session(
            store, fake, RUN, TASK, _spec(40), _cfg(run_limit=40, task_limit=40), clock=FakeClock()
        )
        assert isinstance(out, SessionBlocked)
        assert out.decision == LimitReached("run", 40, 40)
        assert len(fake.specs) == 0
        assert (
            usage_view(store, RUN, _cfg(run_limit=40, task_limit=40)).sessions_charged_full_cap == 1
        )
    finally:
        store.close()


def test_sec12_random_sequences_with_crashes_and_restarts_never_exceed_limit_plus_one_turn(
    tmp_path: Path,
) -> None:
    rng = random.Random(42)  # noqa: S311  deterministic test sequence
    for trial in range(25):
        db_dir = tmp_path / f"trial-{trial}"
        db_dir.mkdir()
        run_limit = rng.randint(40, 200)
        task_limit = rng.randint(20, run_limit)
        session_cap = rng.randint(10, 80)
        one_turn = rng.randint(1, 15)
        cfg = _cfg(run_limit=run_limit, task_limit=task_limit, session_cap=session_cap)
        clock = FakeClock(T0)

        store = _open(db_dir)
        _seed(store, tasks=(TASK, TASK_2))
        try:
            for step in range(40):
                tid = rng.choice((TASK, TASK_2))
                kind = rng.choice(("finish", "capped_overshoot", "plan_limit", "crash"))
                if kind == "crash":
                    rec = store.load_run(RUN)
                    if (
                        rec.status.state is RunState.BUILD
                        and pending_session_cap(store.load_events(RUN)) is None
                    ):
                        before_c = usage_view(store, RUN, cfg)
                        rem_c = min(
                            session_cap,
                            run_limit - before_c.run_micropoints,
                            task_limit - before_c.task_micropoints.get(tid, 0),
                        )
                        if rem_c >= 1:
                            store.append(
                                [
                                    Event(
                                        "session.started",
                                        {
                                            "session_id": f"crash-{step}",
                                            "task_id": tid,
                                            "cap_micropoints": rem_c,
                                        },
                                    )
                                ],
                                StateChange(run_id=RUN, expected_version=rec.version),
                            )
                    store.close()
                    store = _open(db_dir)
                    continue

                class _AdaptiveRunner:
                    def __init__(self, mode: str, overshoot: int, now_dt: datetime) -> None:
                        self._mode = mode
                        self._overshoot = overshoot
                        self._now = now_dt

                    def self_test(self) -> Any:
                        return FakeAgentRunner().self_test()

                    def stop(self) -> None:
                        return None

                    def run(self, spec: SessionSpec, on_event: Any) -> Any:
                        del on_event
                        c = spec.point_cap_micropoints
                        if self._mode == "plan_limit":
                            return PlanLimit(
                                self._now + timedelta(minutes=30), Usage(rng.randint(0, c))
                            )
                        if self._mode == "capped_overshoot":
                            return Capped(Usage(c + rng.randint(0, self._overshoot)))
                        return Finished(Usage(rng.randint(1, c)))

                # Advance clock past any plan limit reset.
                if store.load_run(RUN).status.pause_reason is PauseReason.PLAN_LIMIT:
                    clock.advance(timedelta(minutes=30))
                adaptive = _AdaptiveRunner(kind, one_turn, clock.now)
                out = run_limited_session(
                    store, adaptive, RUN, tid, _spec(session_cap), cfg, clock=clock
                )
                if isinstance(out, SessionBlocked) and isinstance(out.decision, LimitReached):
                    if out.decision.scope == "run":
                        break
            view = usage_view(store, RUN, cfg)
            # Invariant: never passes a limit by more than one turn.
            assert view.run_micropoints <= run_limit + one_turn
            for tid in (TASK, TASK_2):
                assert view.task_micropoints.get(tid, 0) <= task_limit + one_turn
        finally:
            store.close()


def test_real_adapter_forwards_utilization_and_blocks_next_session(tmp_path: Path) -> None:
    store = _open(tmp_path)
    try:
        _seed(store)
        clock = FakeClock(T0)
        resets_ts = int((T0 + timedelta(hours=2)).timestamp())
        runner = ClaudeAgentRunner(
            query_fn=replay(
                [
                    init(),
                    rate(
                        "allowed_warning",
                        window="five_hour",
                        utilization=0.90,
                        resets_at=resets_ts,
                    ),
                    say("OK"),
                    result(),
                ]
            ),
            environ={"PATH": "x"},
            work_root=tmp_path,
        )
        cfg = _cfg(run_limit=50_000, task_limit=50_000, session_cap=10_000)
        out1 = run_limited_session(store, runner, RUN, TASK, _spec(50_000), cfg, clock=clock)
        assert isinstance(out1, SessionCompleted)

        # Next session must be blocked by the 80% five-hour reserve.
        fake = FakeAgentRunner([Recording((), Finished(Usage(1)))])
        out2 = run_limited_session(store, fake, RUN, TASK, _spec(50_000), cfg, clock=clock)
        assert isinstance(out2, SessionBlocked)
        assert isinstance(out2.decision, WaitForPlanReset)
        assert out2.decision.window == "five_hour"
        assert len(fake.specs) == 0
    finally:
        store.close()


def test_plan_limit_with_past_reset_waits_minimum_before_retry(tmp_path: Path) -> None:
    store = _open(tmp_path)
    try:
        _seed(store)
        clock = FakeClock(T0)
        past = T0 - timedelta(minutes=5)
        fake = FakeAgentRunner(
            [
                Recording((), PlanLimit(past, Usage(2))),
                Recording((), Finished(Usage(3))),
            ]
        )
        out1 = run_limited_session(store, fake, RUN, TASK, _spec(50), _cfg(), clock=clock)
        assert isinstance(out1, SessionCompleted)
        assert isinstance(out1.result, PlanLimit)

        # Still blocked right after and 14m59s later (no retry loop).
        clock.advance(MIN_PLAN_WAIT - timedelta(seconds=1))
        assert auto_continue_if_ready(store, RUN, clock=clock) is False
        blocked = run_limited_session(store, fake, RUN, TASK, _spec(50), _cfg(), clock=clock)
        assert isinstance(blocked, SessionBlocked)
        assert isinstance(blocked.decision, WaitForPlanReset)
        assert len(fake.specs) == 1

        # After MIN_PLAN_WAIT, a session is allowed to run.
        clock.advance(timedelta(seconds=1))
        out2 = run_limited_session(store, fake, RUN, TASK, _spec(50), _cfg(), clock=clock)
        assert isinstance(out2, SessionCompleted)
        assert len(fake.specs) == 2
    finally:
        store.close()


def test_reserve_over_without_future_reset_waits_minimum_then_allows_probe(tmp_path: Path) -> None:
    store = _open(tmp_path)
    try:
        _seed(store)
        clock = FakeClock(T0)
        first = ClaudeAgentRunner(
            query_fn=replay(
                [
                    init(),
                    rate("allowed_warning", window="five_hour", utilization=0.92, resets_at=None),
                    say("OK"),
                    result(),
                ]
            ),
            environ={"PATH": "x"},
            work_root=tmp_path,
        )
        cfg = _cfg(run_limit=50_000, task_limit=50_000, session_cap=10_000)
        out1 = run_limited_session(store, first, RUN, TASK, _spec(50_000), cfg, clock=clock)
        assert isinstance(out1, SessionCompleted)

        # Immediately blocked with MIN_PLAN_WAIT.
        fake = FakeAgentRunner([Recording((), Finished(Usage(1)))])
        blocked = run_limited_session(store, fake, RUN, TASK, _spec(50_000), cfg, clock=clock)
        assert isinstance(blocked, SessionBlocked)
        assert isinstance(blocked.decision, WaitForPlanReset)
        assert len(fake.specs) == 0

        # Still blocked 1 second before MIN_PLAN_WAIT expires.
        clock.advance(MIN_PLAN_WAIT - timedelta(seconds=1))
        blocked2 = run_limited_session(store, fake, RUN, TASK, _spec(50_000), cfg, clock=clock)
        assert isinstance(blocked2, SessionBlocked)
        assert len(fake.specs) == 0

        # After MIN_PLAN_WAIT, must NOT block forever: lets a session run for fresh status.
        clock.advance(timedelta(seconds=1))
        out2 = run_limited_session(store, fake, RUN, TASK, _spec(50_000), cfg, clock=clock)
        assert isinstance(out2, SessionCompleted)
        assert len(fake.specs) == 1
    finally:
        store.close()


@pytest.mark.parametrize(
    ("label", "messages", "env"),
    [
        ("overage_window", [init(), rate("allowed", window="overage"), say("x"), result()], None),
        (
            "overage_allowed",
            [init(), rate("allowed", window="five_hour", overage="allowed"), say("x"), result()],
            None,
        ),
        (
            "overage_warning",
            [
                init(),
                rate("allowed", window="five_hour", overage="allowed_warning"),
                say("x"),
                result(),
            ],
            None,
        ),
        ("billing_error", [init(), say("x", error="billing_error"), result()], None),
        ("paid_credential", [init(), say("x"), result()], {"ANTHROPIC_API_KEY": "sk" + "-ant-123"}),
    ],
)
def test_every_paid_refusal_reason_from_adapter_sets_extra_usage_refused(
    tmp_path: Path, label: str, messages: list[object], env: dict[str, str] | None
) -> None:
    del label
    store = _open(tmp_path)
    try:
        _seed(store)
        runner = ClaudeAgentRunner(
            query_fn=replay(messages),
            environ={"PATH": "x"} if env is None else env,
            work_root=tmp_path,
        )
        out = run_limited_session(store, runner, RUN, TASK, _spec(50), _cfg(), clock=FakeClock(T0))
        assert isinstance(out, SessionCompleted)
        assert isinstance(out.result, Refused)
        assert usage_view(store, RUN, _cfg()).extra_usage_refused is True
        assert store.load_run(RUN).status.pause_reason is PauseReason.USAGE_LIMIT
    finally:
        store.close()


@pytest.mark.parametrize(
    "reason",
    [r for r in PauseReason if r is not PauseReason.PLAN_LIMIT],
)
def test_non_plan_limit_pause_returns_block_naming_reason(
    tmp_path: Path, reason: PauseReason
) -> None:
    store = _open(tmp_path)
    try:
        store.add_project(PROJ, "Demo", "C:/ark-test/demo")
        store.add_run(
            RUN,
            PROJ,
            RunStatus(RunState.PAUSED, RunState.BUILD, reason),
            {TASK: TaskStatus(TaskState.IMPLEMENTING)},
            [Event("run.started", {"tip": "0" * 40})],
        )
        fake = FakeAgentRunner([Recording((), Finished(Usage(1)))])
        out = run_limited_session(store, fake, RUN, TASK, _spec(50), _cfg(), clock=FakeClock(T0))
        assert isinstance(out, SessionBlocked)
        assert isinstance(out.decision, RunPaused)
        assert out.decision.reason is reason
        assert len(fake.specs) == 0
    finally:
        store.close()


def test_plan_limit_rejected_with_null_reset_and_full_util_eventually_probes(
    tmp_path: Path,
) -> None:
    store = _open(tmp_path)
    try:
        _seed(store)
        clock = FakeClock(T0)
        cfg = _cfg(run_limit=50_000, task_limit=50_000, session_cap=10_000)
        first = ClaudeAgentRunner(
            query_fn=replay(
                [init(), rate("rejected", window="five_hour", utilization=1.0, resets_at=None)]
            ),
            environ={"PATH": "x"},
            work_root=tmp_path,
        )
        out1 = run_limited_session(store, first, RUN, TASK, _spec(50_000), cfg, clock=clock)
        assert isinstance(out1, SessionCompleted)
        assert isinstance(out1.result, PlanLimit)
        initial_paused_until = usage_view(store, RUN, cfg).paused_until
        assert initial_paused_until == T0 + MIN_PLAN_WAIT

        # Polling before the wait ends must not slide paused_until forward.
        fake = FakeAgentRunner([Recording((), Finished(Usage(1)))])
        clock.advance(timedelta(minutes=5))
        early = run_limited_session(store, fake, RUN, TASK, _spec(50_000), cfg, clock=clock)
        assert isinstance(early, SessionBlocked)
        assert isinstance(early.decision, WaitForPlanReset)
        assert usage_view(store, RUN, cfg).paused_until == initial_paused_until
        assert len(fake.specs) == 0

        # After the initial wait expires, first call records plan.waiting for five_hour.
        clock.now = T0 + timedelta(hours=1)
        wait_again = run_limited_session(store, fake, RUN, TASK, _spec(50_000), cfg, clock=clock)
        assert isinstance(wait_again, SessionBlocked)
        assert isinstance(wait_again.decision, WaitForPlanReset)
        assert usage_view(store, RUN, cfg).paused_until == T0 + timedelta(hours=1) + MIN_PLAN_WAIT
        assert len(fake.specs) == 0

        # Polling during this second wait must still not move paused_until.
        clock.advance(timedelta(minutes=1))
        still_waiting = run_limited_session(store, fake, RUN, TASK, _spec(50_000), cfg, clock=clock)
        assert isinstance(still_waiting, SessionBlocked)
        assert usage_view(store, RUN, cfg).paused_until == T0 + timedelta(hours=1) + MIN_PLAN_WAIT
        assert len(fake.specs) == 0

        # After the second MIN_PLAN_WAIT period, a session must actually start.
        clock.now = T0 + timedelta(hours=1) + MIN_PLAN_WAIT
        resumed = run_limited_session(store, fake, RUN, TASK, _spec(50_000), cfg, clock=clock)
        assert isinstance(resumed, SessionCompleted)
        assert isinstance(resumed.result, Finished)
        assert len(fake.specs) == 1
    finally:
        store.close()
