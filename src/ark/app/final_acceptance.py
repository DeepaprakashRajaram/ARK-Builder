"""Final acceptance and integration repair (S4.5; ARCHITECTURE §5.1, FR-13).

`run_acceptance` (run in Acceptance) verifies the final commit in a clean
sandbox with every recorded acceptance test at once, and gives each spec
criterion one result:

- **passed** or **failed**: from the tests mapped to it;
- **manual**: the spec says it is checked by hand;
- **not built**: its only tasks were skipped or blocked by a skipped task.

If anything failed and fewer than `MAX_INTEGRATION_REPAIRS` repairs have run,
ARK adds an integration task: a lead task that may change any source file the
plan wrote, never a test, and must make every test pass. The run goes back to
Build to run it, then returns here. Otherwise the run moves to Handover with
the results recorded; S4.6 writes them up. Only ARK's code decides (FR-55).
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum

from ark.app.build import INTEGRATION_PREFIX, BuildDeps, all_milestones, untar, whole_project_task
from ark.app.direction import approved_direction
from ark.app.plan import approved_plan, milestone_index, plan_approval_valid
from ark.app.security_review import review_due
from ark.domain.errors import IllegalTransition
from ark.domain.ids import CommitId, RunId, TaskId
from ark.domain.run import MAX_INTEGRATION_REPAIRS, RunEvent, RunState
from ark.domain.run import apply as apply_run
from ark.domain.spec import CheckMethod
from ark.domain.task import TaskState, TaskStatus
from ark.domain.values import Event, StateChange


class CriterionResult(StrEnum):
    PASSED = "passed"
    FAILED = "failed"
    MANUAL = "manual"
    UNVERIFIED = "unverified"  # every test for it was dropped after a dispute (FR-12)
    NOT_BUILT = "not built"


class AcceptanceStatus(StrEnum):
    HANDOVER = "handover"  # results recorded; the run moved to Handover
    REPAIR = "repair"  # an integration task was added; the run went back to Build
    NEXT_MILESTONE = "next_milestone"  # B2: this milestone passed; the next one is planned
    WAITING = "waiting"  # the sandbox could not run the check; try again


@dataclass(frozen=True)
class AcceptanceResult:
    status: AcceptanceStatus
    results: Mapping[str, CriterionResult]
    detail: str = ""


def is_integration(tid: str) -> bool:
    return tid.startswith(INTEGRATION_PREFIX)


def _append(
    deps: BuildDeps,
    run_id: RunId,
    events: Sequence[Event],
    *,
    run_event: RunEvent | None = None,
    tasks: Mapping[TaskId, TaskStatus] | None = None,
) -> None:
    store = deps.stages.store
    record = store.load_run(run_id)
    status = apply_run(record.status, run_event) if run_event else None
    store.append(
        events,
        StateChange(
            run_id=run_id, run=status, tasks=dict(tasks or {}), expected_version=record.version
        ),
    )


def run_acceptance(deps: BuildDeps, run_id: RunId) -> AcceptanceResult:
    store = deps.stages.store
    record = store.load_run(run_id)
    if record.status.state is not RunState.ACCEPTANCE:
        raise IllegalTransition(
            "run", record.status.state, RunEvent.ACCEPTANCE_FINISHED, "the run is not in acceptance"
        )
    events = store.load_events(run_id)
    plan = approved_plan(deps.stages, events) if plan_approval_valid(events) else None
    direction = approved_direction(deps.stages, events)
    if plan is None or direction is None:
        raise IllegalTransition(
            "run", RunState.ACCEPTANCE, RunEvent.ACCEPTANCE_FINISHED, "no plan approval stands"
        )
    plan = all_milestones(deps, events, plan)
    milestones = direction.spec.milestone_list()
    index = min(milestone_index(events), len(milestones) - 1)
    in_scope = {c for m in milestones[: index + 1] for c in m.criteria}
    built = {
        str(t)
        for t, s in record.tasks.items()
        if s.state is TaskState.DONE and not is_integration(str(t))
    }
    tip = deps.repair.repo.tip()
    last = index + 1 >= len(milestones)
    if built and last and deps.security_review is not None and review_due(events):
        # B7: once per build, before the whole-project check, so a confirmed finding's
        # test is part of it and integration repair must make it pass.
        review = deps.security_review(run_id, untar(deps.repair.repo.archive(tip)))
        if not review.done:
            return AcceptanceResult(AcceptanceStatus.WAITING, {}, review.infra_error)
        events = store.load_events(run_id)
    overall = "passed"
    by_criterion: dict[str, str] = {}
    unverified: set[str] = set()
    if built:
        files = untar(deps.repair.repo.archive(tip))
        check = whole_project_task(
            plan,
            events,
            built,
            tid="acceptance",
            goal="Final acceptance of the whole project.",
            committed=files,
        )
        verdict = deps.repair.verifier(commit=tip, files=files, base_files=files, task=check)
        if verdict.infra_error:
            return AcceptanceResult(AcceptanceStatus.WAITING, {}, verdict.infra_error)
        overall = verdict.overall
        by_criterion = {c.criterion: c.status for c in verdict.criteria}
        unverified = {c for c, ids in (check.criterion_tests or {}).items() if not ids}
    covered = {c for t in plan.tasks if t.tid in built for c in t.criteria}
    results: dict[str, CriterionResult] = {}
    for criterion in direction.spec.criteria:
        cid = criterion.cid
        if cid not in in_scope:
            continue  # a later milestone's criterion: not reached yet (B2)
        if criterion.check is CheckMethod.MANUAL:
            results[cid] = CriterionResult.MANUAL if cid in covered else CriterionResult.NOT_BUILT
        elif cid not in covered:
            results[cid] = CriterionResult.NOT_BUILT
        elif cid in unverified:
            results[cid] = CriterionResult.UNVERIFIED
        elif overall == "passed" or by_criterion.get(cid) == "passed":
            results[cid] = CriterionResult.PASSED
        else:
            results[cid] = CriterionResult.FAILED
    failed = [c for c, r in results.items() if r is CriterionResult.FAILED]
    overall_failed = overall != "passed"
    payload = {
        "commit": tip,
        "overall": overall,
        "results": json.dumps({c: r.value for c, r in results.items()}),
    }
    if (failed or overall_failed) and record.status.integration_repairs < MAX_INTEGRATION_REPAIRS:
        number = 1 + sum(1 for t in record.tasks if is_integration(str(t)))
        tid = TaskId(f"{INTEGRATION_PREFIX}{number}")
        _append(
            deps,
            run_id,
            [Event("acceptance.failed", {**payload, "repair": tid})],
            run_event=RunEvent.INTEGRATION_REPAIR,
            tasks={tid: TaskStatus(TaskState.IMPLEMENTING)},
        )
        return AcceptanceResult(
            AcceptanceStatus.REPAIR, results, f"failed {', '.join(failed) or 'checks'}; {tid}"
        )
    if not (failed or overall_failed) and index + 1 < len(milestones):
        done = milestones[index]
        _append(
            deps,
            run_id,
            [Event("milestone.accepted", {**payload, "index": index, "name": done.name})],
            run_event=RunEvent.MILESTONE_ACCEPTED,
        )
        return AcceptanceResult(
            AcceptanceStatus.NEXT_MILESTONE,
            results,
            f"milestone {index + 1} of {len(milestones)} accepted ({done.name}); planning the next",
        )
    _append(
        deps,
        run_id,
        [Event("acceptance.finished", payload)],
        run_event=RunEvent.ACCEPTANCE_FINISHED,
    )
    return AcceptanceResult(AcceptanceStatus.HANDOVER, results, overall)


def acceptance_results(events: Sequence[Event]) -> dict[str, str] | None:
    """The criterion results the last acceptance recorded, for the handover (S4.6)."""
    for e in reversed(events):
        if e.kind in ("acceptance.finished", "acceptance.failed"):
            return {str(k): str(v) for k, v in json.loads(str(e.payload["results"])).items()}
    return None


def integration_commit(events: Sequence[Event]) -> CommitId | None:
    for e in reversed(events):
        if e.kind == "acceptance.finished":
            return CommitId(str(e.payload["commit"]))
    return None


__all__ = [
    "INTEGRATION_PREFIX",
    "AcceptanceResult",
    "AcceptanceStatus",
    "CriterionResult",
    "acceptance_results",
    "integration_commit",
    "is_integration",
    "run_acceptance",
]
