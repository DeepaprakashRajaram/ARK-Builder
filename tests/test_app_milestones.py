"""Milestones (B2): a spec in milestones is planned, built and accepted one at a time."""

from __future__ import annotations

import copy
from dataclasses import replace as dataclass_replace
from pathlib import Path
from typing import Any

import pytest
from tests.direction_fixtures import design_submission, spec_submission
from tests.research_fixtures import Step
from tests.test_app_acceptance_tests import local_fail_first
from tests.test_app_build import (
    CLI,
    CORE,
    TESTS_T1,
    TESTS_T2,
    LocalVerifier,
    Sessions,
    submit_tests,
    write,
)
from tests.test_app_direction import CLEAN, T0, Flow
from tests.test_app_plan import plan_submission
from tests.test_app_scaffold import TEMPLATE, Repos

from ark.adapters.fake_sandbox import FakeSandboxProvider
from ark.app.build import BuildDeps
from ark.app.build_stage import BuildWiring
from ark.app.direction import run_design, run_spec, settle_direction
from ark.app.final_acceptance import acceptance_results
from ark.app.plan import milestone_index, milestone_plans, run_plan, settle_plan
from ark.app.repair import RepairDeps
from ark.app.routing import RoleModels
from ark.app.stages import next_step
from ark.domain.approvals import ApprovalKind, Decision
from ark.domain.ids import RunId, TaskId
from ark.domain.limits import LimitConfig
from ark.domain.run import RunState
from ark.domain.task import TaskState

MILESTONES = [
    {"name": "Storage", "criteria": ["C1"]},
    {"name": "Command line", "criteria": ["C2", "C3"]},
]


def plan_one() -> dict[str, Any]:
    plan = plan_submission()
    plan["tasks"] = [plan["tasks"][0]]  # T1: storage, C1
    return plan


def plan_two() -> dict[str, Any]:
    t2 = copy.deepcopy(plan_submission()["tasks"][1])
    t2["depends_on"] = []  # T1 belongs to the accepted first milestone
    return {"tasks": [t2], "packages": []}


class World:
    def __init__(self, tmp: Path) -> None:
        self.flow = Flow(tmp)
        self.sessions = Sessions(self.flow)
        self.stages = dataclass_replace(self.flow.deps, runner_factory=self.sessions)
        self.repos = Repos()
        self.verifier = LocalVerifier(tmp / "verify")
        _, fail_first = local_fail_first(tmp / "ff")
        self.fail_first = fail_first
        self.holder: list[BuildDeps] = []
        self.wiring = BuildWiring(TEMPLATE, self.repos.create, self.repos.check, self.build_deps)

    def build_deps(self, stages: Any, rid: RunId) -> BuildDeps:
        del stages, rid
        if not self.holder:
            repair = RepairDeps(
                store=self.flow.store,
                sandboxes=FakeSandboxProvider(),
                repo=next(iter(self.repos.made.values())),
                runner_factory=self.sessions,
                verifier=self.verifier,
                limits=LimitConfig(10**9, 10**9, 10**8),
                image_digest="sha256:" + "0" * 64,
                models=RoleModels(lead="lead-m", worker="worker-m", light_worker="light-m"),
                clock=lambda: T0,
            )
            self.holder.append(BuildDeps(self.stages, repair, self.fail_first))
        return self.holder[0]

    def approve_latest(self, run_id: RunId, kind: ApprovalKind) -> None:
        approval = [a for a in self.flow.store.list_approvals(run_id) if a.kind is kind][-1]
        self.flow.store.decide_approval(
            approval.approval_id,
            approval.content_hash,
            Decision.APPROVE,
            run_id=run_id,
            expected_version=self.flow.store.load_run(run_id).version,
        )

    def drive(self, run_id: RunId, until: RunState, steps: int = 20) -> None:
        for _ in range(steps):
            if self.flow.state(run_id) is until:
                return
            next_step(self.stages, run_id, self.wiring)
        assert self.flow.state(run_id) is until


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


def to_first_plan_gate(world: World) -> RunId:
    flow = world.flow
    run_id = flow.to_spec()
    flow.steps.append(Step(submit=[spec_submission(milestones=MILESTONES)], tool="submit_spec"))
    run_spec(flow.deps, run_id)
    flow.steps += [Step(submit=[design_submission()], tool="submit_design"), CLEAN]
    run_design(flow.deps, run_id)
    flow.decide(run_id, Decision.APPROVE)
    settle_direction(flow.deps, run_id)
    flow.steps.append(Step(submit=[plan_one()], tool="submit_plan"))
    run_plan(flow.deps, run_id)
    return run_id


def test_two_milestones_are_planned_built_and_accepted_in_turn(world: World) -> None:
    flow = world.flow
    run_id = to_first_plan_gate(world)
    assert "This plan is for milestone 1 of 2: Storage" in flow.specs[-1].prompt
    world.approve_latest(run_id, ApprovalKind.PLAN)
    settle_plan(flow.deps, run_id)
    world.sessions.queue += [submit_tests(TESTS_T1), write("src/books/core.py", CORE)]
    world.drive(run_id, RunState.PLANNING)  # milestone 1 accepted
    events = flow.store.load_events(run_id)
    assert milestone_index(events) == 1
    assert acceptance_results(events) is None  # a milestone, not the final handover
    accepted = [e for e in events if e.kind == "milestone.accepted"][-1]
    assert accepted.payload["name"] == "Storage"

    flow.steps.append(Step(submit=[plan_two()], tool="submit_plan"))
    run_plan(flow.deps, run_id)
    prompt = flow.specs[-1].prompt
    assert "milestone 2 of 2: Command line" in prompt and "Number tasks from T2" in prompt
    assert "`books.core.add(title: str, author: str) -> None`" in prompt
    world.approve_latest(run_id, ApprovalKind.PLAN)
    settle_plan(flow.deps, run_id)
    world.sessions.queue += [submit_tests(TESTS_T2), write("src/books/cli.py", CLI)]
    world.drive(run_id, RunState.HANDOVER)

    record = flow.store.load_run(run_id)
    assert record.tasks[TaskId("T1")].state is TaskState.DONE
    assert record.tasks[TaskId("T2")].state is TaskState.DONE
    results = acceptance_results(flow.store.load_events(run_id))
    assert results == {"C1": "passed", "C2": "passed", "C3": "manual"}
    assert [len(p.tasks) for p in milestone_plans(flow.deps, flow.store.load_events(run_id))] == [
        1,
        1,
    ]
    assert len(world.repos.made) == 1  # one project, built in two milestones


def test_a_later_milestone_may_not_reuse_an_earlier_task_id(world: World) -> None:
    flow = world.flow
    run_id = to_first_plan_gate(world)
    world.approve_latest(run_id, ApprovalKind.PLAN)
    settle_plan(flow.deps, run_id)
    world.sessions.queue += [submit_tests(TESTS_T1), write("src/books/core.py", CORE)]
    world.drive(run_id, RunState.PLANNING)
    reused = plan_two()
    reused["tasks"][0]["id"] = "T1"
    flow.steps.append(Step(submit=[reused, plan_two()], tool="submit_plan"))
    run_plan(flow.deps, run_id)
    assert "T1 is used by an earlier milestone" in flow.replies("submit_plan")[0]


def test_the_first_milestone_plan_covers_only_its_own_criteria(world: World) -> None:
    flow = world.flow
    run_id = flow.to_spec()
    flow.steps.append(Step(submit=[spec_submission(milestones=MILESTONES)], tool="submit_spec"))
    run_spec(flow.deps, run_id)
    flow.steps += [Step(submit=[design_submission()], tool="submit_design"), CLEAN]
    run_design(flow.deps, run_id)
    flow.decide(run_id, Decision.APPROVE)
    settle_direction(flow.deps, run_id)
    flow.steps.append(Step(submit=[plan_submission(), plan_one()], tool="submit_plan"))
    run_plan(flow.deps, run_id)
    assert (
        "T2 names criteria outside this plan (not in the spec, or in another milestone): C2, C3"
        in flow.replies("submit_plan")[0]
    )
