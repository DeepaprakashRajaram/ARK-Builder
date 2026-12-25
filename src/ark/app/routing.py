"""Who makes each attempt at a task (S3.4; ADR-020, PRD FR-54, ARCHITECTURE §7.1).

Pure policy, no ports. `route_task` picks a task's route once, from facts
ARK's code holds (the plan mark, write-set, ledger); `plan_attempt` then
says which session kind makes attempt N. `build_attempt_spec` turns that
into a `SessionSpec`, with the effort taken from `role_config`, so no caller
can forget it.

Routes and attempts (three allowed by default, FR-14):

| Route  | Attempt 1    | Attempt 2                                   | Attempt 3+ |
| :----- | :----------- | :------------------------------------------ | :--------- |
| light  | light worker | worker, given the failure facts (no review) | lead       |
| worker | worker       | lead failure review, then worker            | lead       |
| lead   | lead         | lead                                        | lead       |

The lead runs at high effort on the task's last allowed attempt.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum

from ark.agent.roles import SessionKind, role_config
from ark.agent.skill_tools import SKILL_TOOL_NAMES
from ark.domain.settings import KNOWN_MODELS
from ark.domain.values import Role, SessionSpec

#: FR-54: the lead-does-more suggestion is judged from this many first attempts.
SUGGESTION_MIN_TASKS = 4


class TaskMark(StrEnum):
    """The lead's mark on a task in the plan; the user can change it (FR-53)."""

    ROUTINE = "routine"
    HARD = "hard"


class Route(StrEnum):
    LIGHT = "light"
    WORKER = "worker"
    LEAD = "lead"


@dataclass(frozen=True)
class RoutingFacts:
    """What ARK's code knows about a task when it routes it.

    Every field comes from the approved plan or the interface ledger, never
    from a model's own claim about the task.
    """

    mark: TaskMark
    write_set: tuple[str, ...]
    uses_exact_in_ledger: bool
    has_automatic_tests: bool
    changes_shared_interface: bool
    is_refactor: bool
    mark_reason: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "write_set", tuple(self.write_set))
        if not self.write_set:
            raise ValueError("a task needs a non-empty write-set")
        if len(set(self.write_set)) != len(self.write_set):
            raise ValueError("write-set has a duplicate path")


@dataclass(frozen=True)
class RoutingDecision:
    route: Route
    reasons: tuple[str, ...]


def route_task(facts: RoutingFacts) -> RoutingDecision:
    """Route a task (ADR-020 Decision 4; ARCHITECTURE §7.1 routing rule).

    The lead takes tasks marked hard and tasks that change an interface other
    tasks use. The light worker takes a task only when every ADR-020 rule
    holds. Everything else, multi-file refactors included, goes to a worker.
    """
    if facts.mark is TaskMark.HARD:
        reason = facts.mark_reason.strip() or "no reason given"
        return RoutingDecision(Route.LEAD, (f"marked hard: {reason}",))
    if facts.changes_shared_interface:
        return RoutingDecision(Route.LEAD, ("changes an interface other tasks use",))

    missing: list[str] = []
    if len(facts.write_set) != 1:
        missing.append(f"write-set has {len(facts.write_set)} files, not 1")
    if not facts.uses_exact_in_ledger:
        missing.append("a used name has no exact signature in the ledger")
    if not facts.has_automatic_tests:
        missing.append("no automatic tests check the result")
    if facts.is_refactor:
        missing.append("refactors existing logic")
    if missing:
        return RoutingDecision(Route.WORKER, tuple(missing))
    return RoutingDecision(
        Route.LIGHT,
        ("single file, exact ledger signatures, automatic tests, no interface change",),
    )


@dataclass(frozen=True)
class AttemptPlan:
    """Which session makes attempt `number`, and what it is given first.

    `review_first`: the lead reviews the failure and writes new instructions
    before this attempt (FR-54). `final`: this is the last allowed attempt.
    Every attempt after the first is given ARK's record of the last failure.
    """

    number: int
    kind: SessionKind
    review_first: bool
    final: bool

    @property
    def gets_failure_facts(self) -> bool:
        return self.number > 1


_IMPLEMENTING_KINDS = frozenset(
    {SessionKind.LIGHT_TASK, SessionKind.ROUTINE_TASK, SessionKind.HARD_TASK}
)


def plan_attempt(route: Route, number: int, max_attempts: int) -> AttemptPlan:
    """Return the plan for attempt `number` of `max_attempts` (see module table)."""
    if max_attempts < 1:
        raise ValueError("max_attempts must be at least 1")
    if not 1 <= number <= max_attempts:
        raise ValueError(f"attempt {number} is outside 1..{max_attempts}")
    final = number == max_attempts
    if route is Route.LEAD or number >= 3:
        return AttemptPlan(number, SessionKind.HARD_TASK, review_first=False, final=final)
    if number == 1:
        kind = SessionKind.LIGHT_TASK if route is Route.LIGHT else SessionKind.ROUTINE_TASK
        return AttemptPlan(number, kind, review_first=False, final=final)
    # Attempt 2. ADR-020: a light-worker failure goes straight to a worker
    # with the failure facts; a worker failure gets the lead's review first.
    return AttemptPlan(
        number, SessionKind.ROUTINE_TASK, review_first=route is Route.WORKER, final=final
    )


@dataclass(frozen=True)
class RoleModels:
    """Model name per role. Configuration, not code (FR-52, ADR-020)."""

    lead: str = "claude-sonnet-5-5"
    worker: str = "claude-sonnet-5-5"
    light_worker: str = "claude-haiku-5-5"

    def __post_init__(self) -> None:
        for name in (self.lead, self.worker, self.light_worker):
            if not name.strip():
                raise ValueError("a role has an empty model name")

    def model_for(self, role: Role) -> str:
        if role is Role.LEAD:
            return self.lead
        if role is Role.WORKER:
            return self.worker
        return self.light_worker


def with_settings(base: RoleModels, stored: Mapping[str, str]) -> RoleModels:
    """The models the user chose for the project (B3); a role they did not set keeps `base`."""

    def pick(key: str, fallback: str) -> str:
        value = stored.get(key, "")
        return value if value in KNOWN_MODELS else fallback

    return RoleModels(
        lead=pick("lead", base.lead),
        worker=pick("worker", base.worker),
        light_worker=pick("light_worker", base.light_worker),
    )


def build_session_spec(
    kind: SessionKind,
    *,
    models: RoleModels,
    prompt: str,
    max_turns: int,
    point_cap_micropoints: int,
    final_attempt: bool = False,
    tools: Sequence[str] | None = None,
    with_skills: bool = False,
) -> SessionSpec:
    """Build the spec for one session of `kind`.

    Role, model, tools and effort all come from `role_config(kind)`; the effort
    is never left to the SDK default. `tools` may only narrow the kind's tools.
    `with_skills` adds the two read-only skill tools, and only those, when the
    session has skills assigned (ARCHITECTURE §7.3); a skill never adds others.
    """
    cfg = role_config(kind)
    allowed = (*cfg.tools, *SKILL_TOOL_NAMES) if with_skills else cfg.tools
    names = (cfg.tools if tools is None else tuple(tools)) + (
        SKILL_TOOL_NAMES if with_skills and tools is None else ()
    )
    extra = sorted(set(names) - set(allowed))
    if extra:
        raise ValueError(f"{kind.value} sessions may not use: {', '.join(extra)}")
    return SessionSpec(
        model=models.model_for(cfg.role),
        role=cfg.role,
        prompt=prompt,
        tools=names,
        max_turns=max_turns,
        point_cap_micropoints=point_cap_micropoints,
        effort=cfg.effort_for(final_attempt=final_attempt),
    )


def build_attempt_spec(
    plan: AttemptPlan,
    *,
    models: RoleModels,
    prompt: str,
    max_turns: int,
    point_cap_micropoints: int,
    with_skills: bool = False,
) -> SessionSpec:
    """`build_session_spec` for an implementing attempt."""
    if plan.kind not in _IMPLEMENTING_KINDS:
        raise ValueError(f"{plan.kind.value} is not an implementing session")
    return build_session_spec(
        plan.kind,
        models=models,
        prompt=prompt,
        max_turns=max_turns,
        point_cap_micropoints=point_cap_micropoints,
        final_attempt=plan.final,
        with_skills=with_skills,
    )


def suggest_more_lead(first_attempt_passed: Sequence[bool]) -> bool:
    """FR-54: suggest letting the lead do more.

    `first_attempt_passed` holds, per task whose first attempt a worker or
    light worker made, whether that attempt passed. The suggestion is made
    once there are at least `SUGGESTION_MIN_TASKS` such tasks and more than
    half of them failed.
    """
    total = len(first_attempt_passed)
    if total < SUGGESTION_MIN_TASKS:
        return False
    failed = sum(1 for passed in first_attempt_passed if not passed)
    return failed * 2 > total


__all__ = [
    "SUGGESTION_MIN_TASKS",
    "AttemptPlan",
    "RoleModels",
    "Route",
    "RoutingDecision",
    "RoutingFacts",
    "TaskMark",
    "build_attempt_spec",
    "build_session_spec",
    "plan_attempt",
    "route_task",
    "suggest_more_lead",
    "with_settings",
]
