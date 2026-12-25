"""B3: the lead assigns build skills per task; ARK checks them and gives them to the worker."""

from __future__ import annotations

from dataclasses import replace as dataclass_replace
from pathlib import Path
from typing import Any

import pytest
from tests.test_app_build import World, build_all, make_world
from tests.test_app_direction import Flow
from tests.test_app_plan import plan_approval, plan_submission, submit, to_planning

from ark.adapters.skill_library import FileSkillLibrary
from ark.app import build as build_mod
from ark.app.build import untar
from ark.app.direction import approved_direction
from ark.app.plan import run_plan
from ark.app.skills import REVIEW_SKILLS, build_eligible, review_assignment
from ark.cli.skills_cmd import install_bundled
from ark.domain.plan import Mark
from ark.domain.skills import SkillPick
from ark.domain.values import Event

WORKER_SKILLS = ("python-cli-argparse", "python-secure-coding", "python-strict-typing")


def hard_t2() -> dict[str, Any]:
    """T2 marked hard: the lead builds it, so it needs skills; T1 stays light (none)."""
    plan = plan_submission()
    plan["tasks"][1]["mark"] = "hard"
    plan["tasks"][1]["mark_reason"] = "the argument errors need judgement"
    return plan


def with_skills(plan: dict[str, Any], names: tuple[str, ...] = WORKER_SKILLS) -> dict[str, Any]:
    for task in plan["tasks"]:
        task["skills"] = [{"name": n, "reason": f"{n} fits {task['id']}"} for n in names]
    return plan


@pytest.fixture
def library(tmp_path: Path) -> FileSkillLibrary:
    lib = FileSkillLibrary(tmp_path / "skills")
    install_bundled(lib)
    return lib


def test_workers_choose_from_the_build_skills_and_the_review_gets_its_own(
    library: FileSkillLibrary,
) -> None:
    names = {e.card.name for e in build_eligible(library, project="p", stack="python")}
    assert names == set(WORKER_SKILLS)
    assert review_assignment(library, project="p", stack="python").names == REVIEW_SKILLS


def test_the_plan_is_sent_back_until_each_task_has_its_skills(
    tmp_path: Path, library: FileSkillLibrary
) -> None:
    flow = Flow(tmp_path)
    deps = dataclass_replace(flow.deps, skill_library=library)
    flow.deps = deps
    run_id = to_planning(flow)
    unknown = with_skills(hard_t2(), ("python-cli-argparse", "not-a-skill"))
    flow.steps.append(submit(hard_t2(), unknown, with_skills(hard_t2())))
    run_plan(deps, run_id)
    replies = flow.replies("submit_plan")
    assert "T2 skills: assign 3-7 skills (required ones included), not 0" in replies[0]
    assert "T1 skills" not in replies[0]  # a light task needs no picks
    assert "'not-a-skill' is not enabled for this stage and project" in replies[1]
    assert replies[2].startswith("Accepted")
    prompt = flow.specs[-1].prompt
    assert "Build skills the user enabled" in prompt and "- python-strict-typing:" in prompt
    assert "review-failure:" not in prompt  # the lead's own method, not a worker's
    text = plan_approval(flow, run_id).rendered_text
    assert "- **Skills:** `python-cli-argparse` (python-cli-argparse fits T2)" in text


def _plan_with_picks(world: World, picks: tuple[SkillPick, ...]) -> Any:
    events = world.flow.store.load_events(world.run_id)
    plan = build_mod.approved_plan(world.flow.deps, events)
    assert plan is not None
    tasks = tuple(dataclass_replace(t, skills=picks, mark=Mark.HARD) for t in plan.tasks)
    return dataclass_replace(plan, tasks=tasks), events


def test_the_worker_gets_the_leads_picks_and_the_review_gets_its_method(
    tmp_path: Path, library: FileSkillLibrary
) -> None:
    world = make_world(tmp_path)
    build_all(world)
    picks = tuple(SkillPick(n, "fits") for n in reversed(WORKER_SKILLS))
    plan, events = _plan_with_picks(world, picks)
    direction = approved_direction(world.flow.deps, events)
    assert direction is not None
    repo = world.build.repair.repo
    committed = untar(repo.archive(repo.tip()))
    eligible = build_eligible(library, project="p", stack="python")
    review = review_assignment(library, project="p", stack="python")
    task = build_mod.repair_task(plan, direction, "T2", events, "g", committed, eligible, review)
    assert task.skills.names == tuple(reversed(WORKER_SKILLS))  # the lead's rank order
    assert task.skills.full == tuple(reversed(WORKER_SKILLS))  # the first three load in full
    assert task.review_skills.names == REVIEW_SKILLS
    # A skill turned off after the plan gate: the task keeps only the required ones.
    plan, _ = _plan_with_picks(world, (SkillPick("python-cli-argparse", "fits"),))
    task = build_mod.repair_task(plan, direction, "T2", events, "g", committed, eligible, review)
    assert task.skills.names == ()


def test_no_library_means_no_skills_and_no_picks_needed(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    build_all(world)
    assert all(
        not e.payload.get("skills")
        for e in world.flow.store.load_events(world.run_id)
        if isinstance(e, Event) and e.kind == "skill.assigned"
    )
