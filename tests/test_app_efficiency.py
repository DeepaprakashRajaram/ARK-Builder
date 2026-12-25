"""B8: usage by stage, calibrated estimates, parallel test writing, a local helper model."""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest
from tests.test_app_build import TESTS_T1, World, make_world, submit_tests

from ark.adapters.local_model import OllamaHelper, helper_from_env
from ark.app.build import tests_ahead as write_tests_ahead
from ark.app.parallel import OwnedStore, alongside, ready_ahead
from ark.app.plan import approved_plan, plan_gate_note
from ark.domain.errors import StaleState
from ark.domain.ids import TaskId
from ark.domain.task import TaskState, TaskStatus
from ark.domain.usage_stats import (
    DEFAULT_TASK_POINTS,
    POINT,
    by_stage,
    estimate,
    sessions,
    stage_of,
    task_costs,
)
from ark.domain.values import Event, StateChange, TextJob, Unavailable

# ------------------------------------------------------------------ usage by stage


def usage(
    task_id: str, points: float, prompt: int, cached: int, kind: str = "session.finished"
) -> Event:
    return Event(
        kind,
        {
            "task_id": task_id,
            "micropoints": int(points * POINT),
            "input_tokens": prompt,
            "cached_tokens": cached,
            "output_tokens": 1,
        },
    )


EVENTS = [
    usage("spec-1", 5, 1000, 100),
    usage("tests-t1-1", 10, 2000, 1000, kind="session.capped"),
    usage("T1", 20, 4000, 3000),
    usage("T1", 5, 1000, 1000),
    usage("tests-t2-1", 4, 1000, 0),
    usage("T2", 6, 1000, 500),
    Event("task.routed", {"task_id": "T1", "route": "lead"}),
    Event("task.routed", {"task_id": "T2", "route": "light"}),
    Event("task.done", {"task_id": "T1"}),
    Event("session.started", {"task_id": "T1"}),
]


@pytest.mark.parametrize(
    ("task_id", "stage"),
    [
        ("spec-2", "spec"),
        ("design-1", "design"),
        ("critique-1", "design"),
        ("plan-3", "plan"),
        ("tests-t4-2", "tests"),
        ("T12", "build"),
        ("integration-1", "integration"),
        ("security-review-1", "security"),
        ("intake", "intake"),
        ("weird", "other"),
    ],
)
def test_sessions_are_grouped_by_stage(task_id: str, stage: str) -> None:
    assert stage_of(task_id) == stage


def test_usage_by_stage_adds_points_tokens_and_the_cache_share() -> None:
    rows = {r.stage: r for r in by_stage(sessions(EVENTS))}
    assert rows["build"].sessions == 3 and rows["build"].micropoints == 31 * POINT
    assert rows["build"].cache_ratio == pytest.approx(4500 / 6000)
    assert rows["tests"].capped == 1
    assert rows["all"].sessions == 6 and rows["all"].prompt_tokens == 10_000
    assert list(rows)[-1] == "all"


def test_only_built_tasks_with_a_route_are_samples() -> None:
    # T1: two build sessions and its test session; T2 is not done yet.
    assert task_costs(EVENTS) == {"T1": ("lead", 35 * POINT)}


# ------------------------------------------------------------------ estimates


def test_with_little_history_the_estimate_uses_arks_defaults() -> None:
    est = estimate(["light", "lead"], [("lead", 35 * POINT)])
    low = DEFAULT_TASK_POINTS["light"][0] + DEFAULT_TASK_POINTS["lead"][0]
    assert not est.calibrated and est.low_micropoints == low * POINT
    assert "defaults" in est.text()


def test_the_estimate_learns_each_route_from_past_tasks() -> None:
    history = [("light", p * POINT) for p in (10, 12, 14, 16, 30)] + [("lead", 40 * POINT)] * 2
    est = estimate(["light"], history)
    assert est.calibrated and est.samples == 7
    assert est.low_micropoints == 14 * POINT  # the median of light tasks
    assert est.high_micropoints >= est.low_micropoints
    # A route with too few samples of its own uses every sample.
    lead = estimate(["lead"], history)
    assert lead.low_micropoints == 16 * POINT
    assert "from 7 built tasks" in est.text()


def test_the_plan_gate_shows_the_calibrated_estimate() -> None:
    est = estimate(["light"], [("light", 10 * POINT)] * 5)
    note = plan_gate_note(
        [], run_limit=500, task_limit=100, previous=None, documents={}, calibrated=est
    )
    assert "Building the tasks, from past runs: about 10 to 10 points (from 5 built tasks)." in note


# ------------------------------------------------------------------ parallel workers


def done(*tids: str) -> dict[TaskId, TaskStatus]:
    return {TaskId(t): TaskStatus(TaskState.DONE) for t in tids}


def test_ready_tasks_are_chosen_ahead_up_to_the_worker_count(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    events = world.flow.store.load_events(world.run_id)
    plan = approved_plan(world.flow.deps, events)
    assert plan is not None
    pending = {TaskId(t.tid): TaskStatus(TaskState.PENDING) for t in plan.tasks}
    # T2 depends on T1: nothing is ready beside T1 until T1 is done.
    assert ready_ahead(plan, pending, "T1", 3) == []
    assert ready_ahead(plan, {**pending, **done("T1")}, "T0", 2) == ["T2"]
    assert ready_ahead(plan, {**pending, **done("T1")}, "T0", 1) == []
    assert ready_ahead(plan, {**pending, **done("T1")}, "T2", 3) == []


def test_a_task_can_have_its_tests_written_ahead_then_builds_in_turn(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    world.sessions.queue.append(submit_tests(TESTS_T1))
    detail = write_tests_ahead(world.build, world.run_id, TaskId("T1"))
    assert "tests recorded ahead" in detail
    status = world.flow.store.load_run(world.run_id).tasks[TaskId("T1")]
    assert status.state is TaskState.IMPLEMENTING
    kinds = [e.kind for e in world.flow.store.load_events(world.run_id)]
    assert kinds.count("tests.recorded") == 1
    # Its turn: the build step goes straight to the build attempt, no second test session.
    assert (
        write_tests_ahead(world.build, world.run_id, TaskId("T1")) == "T1: nothing to write ahead"
    )


def stale_world(tmp_path: Path) -> tuple[World, OwnedStore]:
    world = make_world(tmp_path)
    return world, OwnedStore(world.flow.store)


def test_a_worker_write_that_lost_a_race_is_retried_when_still_right(tmp_path: Path) -> None:
    world, owned = stale_world(tmp_path)
    rid = world.run_id
    with owned.owning(TaskId("T1")):
        seen = owned.load_run(rid)
        # Another worker writes first.
        record = world.flow.store.load_run(rid)
        world.flow.store.append(
            [Event("other.wrote", {})], StateChange(run_id=rid, expected_version=record.version)
        )
        mine = TaskStatus(TaskState.WRITING_TESTS)
        owned.append(
            [Event("mine", {})],
            StateChange(run_id=rid, tasks={TaskId("T1"): mine}, expected_version=seen.version),
        )
    assert world.flow.store.load_run(rid).tasks[TaskId("T1")] == mine


def test_a_stale_write_to_another_workers_task_is_refused(tmp_path: Path) -> None:
    world, owned = stale_world(tmp_path)
    rid = world.run_id
    with owned.owning(TaskId("T1")):
        seen = owned.load_run(rid)
        record = world.flow.store.load_run(rid)
        world.flow.store.append(
            [Event("other.wrote", {})], StateChange(run_id=rid, expected_version=record.version)
        )
        with pytest.raises(StaleState):
            owned.append(
                [Event("theirs", {})],
                StateChange(
                    run_id=rid,
                    tasks={TaskId("T2"): TaskStatus(TaskState.WRITING_TESTS)},
                    expected_version=seen.version,
                ),
            )


def test_a_stale_run_change_is_refused_once_the_run_moved(tmp_path: Path) -> None:
    from ark.domain.run import PauseReason, RunEvent
    from ark.domain.run import apply as apply_run

    world, owned = stale_world(tmp_path)
    rid = world.run_id
    with owned.owning(TaskId("T1")):
        seen = owned.load_run(rid)
        paused = apply_run(seen.status, RunEvent.PAUSE, reason=PauseReason.USER)
        world.flow.store.append(  # another worker paused the run
            [Event("paused", {})],
            StateChange(run_id=rid, run=paused, expected_version=seen.version),
        )
        with pytest.raises(StaleState):
            owned.append(
                [Event("mine", {})],
                StateChange(run_id=rid, run=paused, expected_version=seen.version),
            )


def test_events_alone_are_always_retried(tmp_path: Path) -> None:
    # Even after another worker changed the run (paused it), a write of events only is safe.
    from ark.domain.run import PauseReason, RunEvent
    from ark.domain.run import apply as apply_run

    world, owned = stale_world(tmp_path)
    rid = world.run_id
    seen = owned.load_run(rid)
    paused = apply_run(seen.status, RunEvent.PAUSE, reason=PauseReason.USER)
    world.flow.store.append(
        [Event("a", {})], StateChange(run_id=rid, run=paused, expected_version=seen.version)
    )
    owned.append([Event("b", {})], StateChange(run_id=rid, expected_version=seen.version))
    assert [e.kind for e in world.flow.store.load_events(rid)][-2:] == ["a", "b"]


def test_lookahead_failures_are_collected_not_raised() -> None:
    seen: list[str] = []

    def main() -> str:
        seen.append(threading.current_thread().name)
        return "built"

    def broken() -> object:
        raise RuntimeError("no sandbox")

    result, errors = alongside(main, [broken])
    assert result == "built" and [str(e) for e in errors] == ["no sandbox"]


# ------------------------------------------------------------------ the local helper


def test_the_local_model_must_be_on_this_machine() -> None:
    with pytest.raises(ValueError, match="this machine"):
        OllamaHelper("qwen", "http://example.com:11434")
    with pytest.raises(ValueError, match="this machine"):
        OllamaHelper("qwen", "https://127.0.0.1:11434")
    assert helper_from_env({}) is None
    assert isinstance(helper_from_env({"ARK_LOCAL_MODEL": "qwen2.5:3b"}), OllamaHelper)


def test_the_local_model_answers_or_is_unavailable() -> None:
    calls: list[tuple[str, dict[str, object]]] = []

    def post(url: str, body: bytes, timeout_s: float) -> tuple[int, bytes]:
        del timeout_s
        calls.append((url, json.loads(body)))
        return 200, json.dumps({"response": '{"kind": "cli"}'}).encode()

    helper = OllamaHelper("qwen", post=post)
    assert helper.complete(TextJob("scope", "classify")) == '{"kind": "cli"}'
    assert calls[0][0] == "http://127.0.0.1:11434/api/generate"
    assert calls[0][1]["model"] == "qwen" and calls[0][1]["stream"] is False

    def down(url: str, body: bytes, timeout_s: float) -> tuple[int, bytes]:
        raise OSError("connection refused")

    assert isinstance(OllamaHelper("q", post=down).complete(TextJob("s", "x")), Unavailable)
    empty = OllamaHelper("q", post=lambda u, b, t: (200, b'{"response": ""}'))
    assert isinstance(empty.complete(TextJob("s", "x")), Unavailable)
    error = OllamaHelper("q", post=lambda u, b, t: (500, b""))
    assert isinstance(error.complete(TextJob("s", "x")), Unavailable)
