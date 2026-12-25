"""Routing, attempt plans and session specs for the repair loop (S3.4, ADR-020, FR-54)."""

from __future__ import annotations

import pytest

from ark.agent.roles import SessionKind, role_config
from ark.app.routing import (
    RoleModels,
    Route,
    RoutingFacts,
    TaskMark,
    build_attempt_spec,
    build_session_spec,
    plan_attempt,
    route_task,
    suggest_more_lead,
)
from ark.domain.values import Role


def _facts(**overrides: object) -> RoutingFacts:
    base: dict[str, object] = {
        "mark": TaskMark.ROUTINE,
        "write_set": ("src/calc.py",),
        "uses_exact_in_ledger": True,
        "has_automatic_tests": True,
        "changes_shared_interface": False,
        "is_refactor": False,
    }
    base.update(overrides)
    return RoutingFacts(**base)  # type: ignore[arg-type]


def test_light_route_only_when_every_adr020_rule_holds() -> None:
    assert route_task(_facts()).route is Route.LIGHT


@pytest.mark.parametrize(
    ("override", "reason_part"),
    [
        ({"write_set": ("a.py", "b.py")}, "2 files"),
        ({"uses_exact_in_ledger": False}, "ledger"),
        ({"has_automatic_tests": False}, "automatic tests"),
        ({"is_refactor": True}, "refactor"),
    ],
)
def test_any_missing_light_rule_routes_to_a_worker(
    override: dict[str, object], reason_part: str
) -> None:
    decision = route_task(_facts(**override))
    assert decision.route is Route.WORKER
    assert any(reason_part in r for r in decision.reasons)


def test_hard_mark_and_shared_interface_go_to_the_lead() -> None:
    hard = route_task(_facts(mark=TaskMark.HARD, mark_reason="new protocol"))
    assert hard.route is Route.LEAD
    assert hard.reasons == ("marked hard: new protocol",)
    assert route_task(_facts(changes_shared_interface=True)).route is Route.LEAD


def test_routing_facts_reject_an_empty_or_duplicate_write_set() -> None:
    with pytest.raises(ValueError, match="non-empty"):
        _facts(write_set=())
    with pytest.raises(ValueError, match="duplicate"):
        _facts(write_set=("a.py", "a.py"))


def _kinds(route: Route, max_attempts: int = 3) -> list[tuple[SessionKind, bool, bool]]:
    return [
        (p.kind, p.review_first, p.final)
        for p in (plan_attempt(route, n, max_attempts) for n in range(1, max_attempts + 1))
    ]


def test_attempt_table_matches_adr020_and_fr54() -> None:
    light, worker, hard = SessionKind.LIGHT_TASK, SessionKind.ROUTINE_TASK, SessionKind.HARD_TASK
    # Light-worker failure goes straight to a worker, with no review session.
    assert _kinds(Route.LIGHT) == [
        (light, False, False),
        (worker, False, False),
        (hard, False, True),
    ]
    # Worker failure gets the lead's review before the second worker attempt.
    assert _kinds(Route.WORKER) == [
        (worker, False, False),
        (worker, True, False),
        (hard, False, True),
    ]
    assert _kinds(Route.LEAD) == [(hard, False, False), (hard, False, False), (hard, False, True)]


def test_extra_attempts_after_unblock_go_to_the_lead_and_only_the_last_is_final() -> None:
    plans = [plan_attempt(Route.LIGHT, n, 4) for n in range(1, 5)]
    assert [p.kind for p in plans[2:]] == [SessionKind.HARD_TASK, SessionKind.HARD_TASK]
    assert [p.final for p in plans] == [False, False, False, True]


def test_only_later_attempts_get_failure_facts() -> None:
    assert not plan_attempt(Route.WORKER, 1, 3).gets_failure_facts
    assert plan_attempt(Route.WORKER, 2, 3).gets_failure_facts


@pytest.mark.parametrize(("number", "max_attempts"), [(0, 3), (4, 3), (1, 0)])
def test_plan_attempt_rejects_out_of_range_numbers(number: int, max_attempts: int) -> None:
    with pytest.raises(ValueError):
        plan_attempt(Route.WORKER, number, max_attempts)


@pytest.mark.parametrize("kind", list(SessionKind))
def test_session_spec_effort_always_comes_from_role_config(kind: SessionKind) -> None:
    """Fails if `build_session_spec` leaves effort to the SDK default (HANDOFF follow-up)."""
    cfg = role_config(kind)
    for final in (False, True):
        spec = build_session_spec(
            kind,
            models=RoleModels(),
            prompt="p",
            max_turns=5,
            point_cap_micropoints=10,
            final_attempt=final,
        )
        assert spec.effort is not None
        assert spec.effort == cfg.effort_for(final_attempt=final)
        assert spec.role is cfg.role
        assert spec.tools == cfg.tools


def test_lead_works_at_high_effort_only_on_the_final_attempt() -> None:
    models = RoleModels(lead="lead-model", worker="worker-model", light_worker="light-model")
    efforts: list[str | None] = []
    for n in (1, 2, 3):
        spec = build_attempt_spec(
            plan_attempt(Route.LEAD, n, 3),
            models=models,
            prompt="p",
            max_turns=5,
            point_cap_micropoints=10,
        )
        assert spec.model == "lead-model"
        efforts.append(spec.effort)
    assert efforts == ["medium", "medium", "high"]


def test_models_follow_the_role_of_each_attempt() -> None:
    models = RoleModels(lead="L", worker="W", light_worker="H")
    got = [
        build_attempt_spec(
            plan_attempt(Route.LIGHT, n, 3), models=models, prompt="p", max_turns=5,
            point_cap_micropoints=10,
        ).model
        for n in (1, 2, 3)
    ]  # fmt: skip
    assert got == ["H", "W", "L"]
    assert models.model_for(Role.LIGHT_WORKER) == "H"


def test_session_spec_tools_may_only_narrow() -> None:
    spec = build_session_spec(
        SessionKind.ROUTINE_TASK,
        models=RoleModels(),
        prompt="p",
        max_turns=5,
        point_cap_micropoints=10,
        tools=("read_file",),
    )
    assert spec.tools == ("read_file",)
    with pytest.raises(ValueError, match="may not use"):
        build_session_spec(
            SessionKind.FAILURE_REVIEW,
            models=RoleModels(),
            prompt="p",
            max_turns=5,
            point_cap_micropoints=10,
            tools=("submit", "write_file"),
        )


def test_attempt_spec_refuses_a_non_implementing_kind() -> None:
    from ark.app.routing import AttemptPlan

    with pytest.raises(ValueError, match="not an implementing"):
        build_attempt_spec(
            AttemptPlan(1, SessionKind.FAILURE_REVIEW, review_first=False, final=False),
            models=RoleModels(),
            prompt="p",
            max_turns=5,
            point_cap_micropoints=10,
        )


def test_role_models_refuse_empty_names() -> None:
    with pytest.raises(ValueError, match="empty model"):
        RoleModels(worker=" ")


def test_light_task_role_config() -> None:
    cfg = role_config(SessionKind.LIGHT_TASK)
    assert cfg.role is Role.LIGHT_WORKER
    assert cfg.terse_output
    assert cfg.effort_for(final_attempt=True) == "medium"
    assert role_config(SessionKind.HARD_TASK).effort_for(final_attempt=True) == "high"


@pytest.mark.parametrize(
    ("results", "expected"),
    [
        ([False, False, False], False),  # fewer than four tasks: no judgement yet
        ([True, True, False, False], False),  # exactly half failed
        ([True, False, False, False], True),
        ([True, True, False, False, False], True),
        ([], False),
    ],
)
def test_suggest_more_lead(results: list[bool], expected: bool) -> None:
    assert suggest_more_lead(results) is expected
