"""B6 (FR-51): a finished project is reopened with a new brief and extended."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from tests.test_app_build import World, make_world
from tests.test_app_handover import INFO, to_handover

from ark.agent.direction import REOPEN_SPEC_RULES, spec_prompt
from ark.app.direction import changed_criterion_rulings, kept_module_problems, latest_spec
from ark.app.handover import handover_label, run_handover
from ark.app.plan import milestone_index, milestone_plans
from ark.app.reopen import (
    REOPENED,
    built_spec,
    project_base,
    reopen_brief,
    reopen_project,
    since_reopen,
)
from ark.domain.errors import IllegalTransition
from ark.domain.intake import IntakeError, SupportedScope
from ark.domain.run import RunState
from ark.domain.spec import Spec, check_spec, reopen_problems, spec_to_json
from ark.domain.values import Event, StateChange

# ------------------------------------------------------------------ the spec


def criterion(n: int, text: str, check: str = "test") -> dict[str, object]:
    out: dict[str, object] = {"id": f"C{n}", "text": text, "check": check, "source": "brief"}
    if check == "manual":
        out["manual_reason"] = "looks"
    return out


def spec(criteria: list[dict[str, object]], **extra: object) -> Spec:
    raw = {"goals": ["g"], "criteria": criteria, "assumptions": [], "out_of_scope": [], **extra}
    checked = check_spec(raw, stored=True)
    assert checked.spec is not None, checked.problems
    return checked.spec


BUILT = spec([criterion(1, "`add a` prints `added 1`"), criterion(2, "`list` prints `1 a`")])
KEPT = [criterion(1, "`add a` prints `added 1`"), criterion(2, "`list` prints `1 a`")]


def milestones(*groups: list[str]) -> list[dict[str, object]]:
    return [{"name": f"m{i}", "criteria": g} for i, g in enumerate(groups, start=1)]


def test_a_reopened_spec_that_keeps_what_was_built_and_adds_a_milestone_passes() -> None:
    new = spec([*KEPT, criterion(3, "`done 1` prints `done 1`")], milestones=milestones(
        ["C1", "C2"], ["C3"]
    ))  # fmt: skip
    assert reopen_problems(BUILT, new) == []


def test_a_built_criterion_cannot_change_or_go_without_saying_so() -> None:
    reworded = spec(
        [criterion(1, "`add a` prints `ok`"), KEPT[1], criterion(3, "x prints `y`")],
        milestones=milestones(["C1", "C2"], ["C3"]),
    )
    assert any("C1 must stay exactly" in p for p in reopen_problems(BUILT, reworded))
    dropped = spec([KEPT[0]], milestones=milestones(["C1"], []))
    assert any("C2 was built and must stay" in p for p in reopen_problems(BUILT, dropped))


def test_a_changed_criterion_is_listed_and_moves_to_a_new_milestone() -> None:
    changed = [criterion(1, "`add a` prints `added #1`"), KEPT[1]]
    moved = spec(
        changed,
        milestones=milestones(["C2"], ["C1"]),
        changed_criteria=[{"id": "C1", "why": "the user wants a # before ids"}],
    )
    assert reopen_problems(BUILT, moved) == []
    left_behind = spec(
        [*changed, criterion(3, "x prints `y`")],
        milestones=milestones(["C1", "C2"], ["C3"]),
        changed_criteria=[{"id": "C1", "why": "w"}],
    )
    assert any("milestone 1 was built with C2" in p for p in reopen_problems(BUILT, left_behind))


def test_new_work_needs_its_own_milestone() -> None:
    same = spec([*KEPT, criterion(3, "x prints `y`")])
    assert any("add the new work as milestones" in p for p in reopen_problems(BUILT, same))


def test_changed_criteria_must_name_real_built_criteria_with_a_reason() -> None:
    raw = {
        "goals": ["g"],
        "criteria": KEPT,
        "assumptions": [],
        "out_of_scope": [],
        "changed_criteria": [{"id": "C9"}, {"id": "C1"}],
    }
    problems = check_spec(raw).problems
    assert any("C9" in p and "not a criterion" in p for p in problems)
    assert any("C1 needs `why`" in p for p in problems)
    new = spec(
        [*KEPT, criterion(3, "x prints `y`")],
        milestones=milestones(["C1", "C2"], ["C3"]),
        changed_criteria=[{"id": "C3", "why": "w"}],
    )
    assert any("C3 is new" in p for p in reopen_problems(BUILT, new))


def test_changed_criteria_survive_storage() -> None:
    stored = spec(KEPT, changed_criteria=[{"id": "C1", "why": "w"}])
    again = check_spec(json.loads(spec_to_json(stored)), stored=True).spec
    assert again is not None and again.changed == (("C1", "w"),)


def test_the_design_keeps_every_built_module() -> None:
    built = {"modules": [{"name": "core", "package": "books.core"}, {"package": "books.cli"}]}
    extended = {"modules": [*built["modules"], {"package": "books.web"}]}
    assert kept_module_problems(built, extended) == []
    shrunk = {"modules": [{"package": "books.core"}]}
    assert kept_module_problems(built, shrunk) == [
        "module books.cli was built and must stay (with its interfaces); add new modules beside it"
    ]


def test_the_spec_session_gets_the_reopen_rules_only_when_reopened() -> None:
    def prompt(extension: str) -> str:
        return spec_prompt(
            title="books",
            brief="b",
            answers="",
            research="",
            scope=SupportedScope({"cli": "command-line tool"}, ("python",)),
            kind="cli",
            language="python",
            skills_section="",
            extension=extension,
            previous_spec_json=spec_to_json(BUILT),
        )

    assert REOPEN_SPEC_RULES in prompt("add a done command")
    assert "add a done command" in prompt("add a done command")
    assert REOPEN_SPEC_RULES not in prompt("")


# ------------------------------------------------------------------ the run


@pytest.fixture
def done(tmp_path: Path) -> World:
    world = make_world(tmp_path)
    to_handover(world)
    run_handover(world.build, world.run_id, INFO)
    assert world.flow.state(world.run_id) is RunState.COMPLETED
    return world


def test_a_finished_project_reopens_into_a_new_milestone(done: World) -> None:
    store = done.flow.store
    before = store.load_events(done.run_id)
    index = milestone_index(before)
    plans = milestone_plans(done.flow.deps, before)
    reopen_project(store, done.run_id, "  Add a `done` command.  ")
    events = store.load_events(done.run_id)
    assert done.flow.state(done.run_id) is RunState.SPEC
    assert milestone_index(events) == index + 1
    assert reopen_brief(events) == "Add a `done` command."
    # What was built stays: the spec, the plans, and every task.
    found = latest_spec(events)
    assert found is not None and built_spec(events) == found[0]
    assert milestone_plans(done.flow.deps, events) == plans
    assert set(store.load_run(done.run_id).tasks) >= {"T1", "T2"}
    # The handover is written again for the extended project.
    assert handover_label(events) is None and handover_label(before) == "COMPLETE"
    assert [e.kind for e in since_reopen(events)] == []


def test_an_extending_approval_does_not_restart_the_milestone_count(done: World) -> None:
    store = done.flow.store
    reopen_project(store, done.run_id, "Add a `done` command.")
    events = store.load_events(done.run_id)
    base, index = project_base(events), milestone_index(events)
    record = store.load_run(done.run_id)
    store.append(
        [Event("direction.approved", {"approval_id": "a2", "content_hash": "h", "extends": True})],
        StateChange(run_id=done.run_id, expected_version=record.version),
    )
    events = store.load_events(done.run_id)
    assert project_base(events) == base and milestone_index(events) == index
    assert events[-1].kind == "direction.approved" and REOPENED != events[-1].kind


@pytest.mark.parametrize("brief", ["", "   ", "x" * 20_001])
def test_a_reopen_needs_a_brief(done: World, brief: str) -> None:
    with pytest.raises(IntakeError):
        reopen_project(done.flow.store, done.run_id, brief)
    assert done.flow.state(done.run_id) is RunState.COMPLETED


def test_only_a_finished_build_reopens(tmp_path: Path) -> None:
    world = make_world(tmp_path)  # still building
    with pytest.raises(IllegalTransition):
        reopen_project(world.flow.store, world.run_id, "Add a `done` command.")


def test_approving_a_changed_criterion_drops_only_its_tests(done: World) -> None:
    store = done.flow.store
    events = store.load_events(done.run_id)
    found = latest_spec(events)
    assert found is not None
    old = found[0]
    changed = Spec(
        old.goals, old.criteria, old.assumptions, old.out_of_scope, changed=(("C1", "new"),)
    )
    record = store.load_run(done.run_id)
    store.append(
        [Event("spec.written", {"spec": spec_to_json(changed), "markdown": "m"})],
        StateChange(run_id=done.run_id, expected_version=record.version),
    )
    rulings = changed_criterion_rulings(store.load_events(done.run_id))
    tests = {str(r.payload["test"]) for r in rulings}
    assert tests and all("test_c1_" in t for t in tests)
    assert all(r.payload["decision"] == "drop" for r in rulings)


def test_tests_of_a_new_milestone_may_use_what_earlier_milestones_built(done: World) -> None:
    # The B6 reopen trial: T4's test could not import the handler the first build made.
    from ark.app import acceptance_tests as at
    from ark.app.direction import approved_direction
    from ark.app.plan import approved_plan

    events = done.flow.store.load_events(done.run_id)
    plan = approved_plan(done.flow.deps, events)
    direction = approved_direction(done.flow.deps, events)
    assert plan is not None and direction is not None
    view = at._view(plan, direction, plan.task("T1"), ["books.store.Shelf.add"])  # pyright: ignore[reportPrivateUsage]
    assert "books.store.Shelf.add" in view.allowed_names
    assert "books.store.Shelf" in view.allowed_modules  # its class, for `from ... import`
    plain = at._view(plan, direction, plan.task("T1"))  # pyright: ignore[reportPrivateUsage]
    assert "books.store.Shelf.add" not in plain.allowed_names
