"""B3: the model per role and the worker count, chosen per project on the dashboard."""

from __future__ import annotations

from pathlib import Path

import pytest
from tests.direction_fixtures import spec_submission
from tests.research_fixtures import Step
from tests.test_app_direction import Flow

from ark.adapters.store import SqliteStore, StoreError
from ark.app.routing import RoleModels, with_settings
from ark.app.stages import next_step
from ark.domain.ids import ProjectId, RunId
from ark.domain.run import new_run
from ark.domain.settings import (
    KNOWN_MODELS,
    ProjectSettings,
    check_settings,
    settings_from,
)
from ark.domain.values import Event

CHOICE = {
    "lead": "claude-opus-5-5",
    "worker": "claude-sonnet-5-5",
    "light_worker": "claude-haiku-5-5",
    "workers": "3",
}


def test_a_complete_choice_of_known_models_is_accepted() -> None:
    chosen, problems = check_settings(CHOICE)
    assert problems == () and chosen == ProjectSettings("claude-opus-5-5", workers=3)
    assert chosen is not None and settings_from(chosen.values()) == chosen


def test_unknown_models_and_worker_counts_are_refused() -> None:
    chosen, problems = check_settings({**CHOICE, "lead": "gpt-5", "workers": "4"})
    assert chosen is None
    assert any(p.startswith("Orchestrator (lead): choose one of") for p in problems)
    assert "Workers: choose 2 or 3" in problems
    _, missing = check_settings({})
    assert len(missing) == 4  # every field is required


def test_stored_values_no_longer_known_fall_back_to_the_defaults() -> None:
    assert settings_from({"lead": "retired-model", "workers": "9"}) == ProjectSettings()
    assert settings_from({}) == ProjectSettings()


def test_a_role_the_user_did_not_set_keeps_the_configured_model() -> None:
    base = RoleModels(lead="a", worker="b", light_worker="c")
    assert with_settings(base, {}) == base
    assert with_settings(base, {"lead": KNOWN_MODELS[0], "worker": "unknown"}) == RoleModels(
        lead=KNOWN_MODELS[0], worker="b", light_worker="c"
    )


def test_settings_are_stored_per_project_and_forgotten_with_it(tmp_path: Path) -> None:
    p1, p2 = ProjectId("p1"), ProjectId("p2")
    with SqliteStore.open(tmp_path / "ark.db") as store:
        store.add_project(p1, "one", str(tmp_path / "one"))
        store.add_project(p2, "two", str(tmp_path / "two"))
        store.add_run(RunId("r1"), p1, new_run(), {}, [Event("run.created", {})])
        assert store.project_settings(p1) == {}
        store.set_project_settings(p1, CHOICE)
        store.set_project_settings(p1, {**CHOICE, "workers": "2"})
        assert store.project_settings(p1) == {**CHOICE, "workers": "2"}
        assert store.project_settings(p2) == {}
        with pytest.raises(StoreError, match="unknown project"):
            store.set_project_settings(ProjectId("nope"), CHOICE)
        store.forget_project(p1)
        assert store.project_settings(p1) == {}
        store.add_project(p1, "again", str(tmp_path / "one"))
        assert store.project_settings(p1) == {}  # nothing was left behind


def test_the_next_session_uses_the_model_chosen_for_its_role(tmp_path: Path) -> None:
    flow = Flow(tmp_path)
    run_id = flow.to_spec()
    project = flow.store.load_run(run_id).project_id
    flow.store.set_project_settings(project, {**CHOICE, "lead": "claude-opus-5"})
    flow.steps.append(Step(submit=[spec_submission()], tool="submit_spec"))
    next_step(flow.deps, run_id)
    assert flow.specs[-1].model == "claude-opus-5"  # the spec session is the lead's
