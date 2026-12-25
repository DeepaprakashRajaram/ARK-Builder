"""The build loop: one task at a time, tests first, then the repair loop (S4.5).

PRD FR-10 to FR-14, FR-53, FR-55; ADR-019 (ledger, write-sets); ARCHITECTURE
§5.1. `run_build_step` (run in Build) does one step for the next task in plan
order whose dependencies are done:

- **pending:** start it (writing tests);
- **writing tests:** the S4.4 test session with must-fail-first. A rejection
  allows the one rewrite; a second one pauses the run for the user;
- **implementing or verifying:** `run_task` (S3.4) with a `RepairTask` built
  from the approved plan, the recorded tests and the verified ledger. On done,
  ARK reads the task's public signatures from the accepted commit and records
  them in the ledger.

Every step first checks that the plan approval still stands (SEC-17). When
every task is done, skipped or blocked by a skipped dependency, the run moves
to Acceptance. `skip_task` is the user's choice for a blocked task: it is
skipped, and every task that depends on it is blocked (FR-14).

Worker briefs follow the ICM finding (docs/research/plan-and-test-practice.md):
the project-wide design comes first, where it stays the same for every task
(the prompt cache), then the task, then only its own modules and the verified
signatures it uses.
"""

from __future__ import annotations

import io
import json
import re
import sys
import tarfile
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum

from ark.app.acceptance_tests import (
    AcceptanceStatus,
    FailFirst,
    recorded_tests,
    write_acceptance_tests,
)
from ark.app.direction import ApprovedDirection, approved_direction
from ark.app.export_validator import validate_export
from ark.app.intake import StageDeps
from ark.app.parallel import alongside, ready_ahead, shared
from ark.app.plan import (
    approved_plan,
    milestone_plans,
    plan_approval_valid,
    python_module_of,
    routing_facts,
)
from ark.app.repair import RepairDeps, RepairStatus, RepairTask, ruled_test_names, run_task
from ark.app.routing import Route, RoutingFacts, TaskMark, route_task
from ark.app.scaffold import (
    SCAFFOLD_TEST,
    SCAFFOLD_TEST_GO,
    SCAFFOLD_TEST_IDS,
    SCAFFOLD_TEST_IDS_GO,
    SCAFFOLD_TEST_IDS_RUST,
    SCAFFOLD_TEST_IDS_TOFU,
    SCAFFOLD_TEST_IDS_TS,
    SCAFFOLD_TEST_RUST,
    SCAFFOLD_TEST_TOFU,
    SCAFFOLD_TEST_TS,
    Resolver,
    UntypedFinder,
    with_packages,
    with_untyped_libraries,
)
from ark.app.security_review import SecurityReview, security_tasks
from ark.app.skills import build_eligible, review_assignment, task_assignment
from ark.app.vetting import NODE_BUILTINS
from ark.domain.approvals import ApprovalKind, Decision, content_hash
from ark.domain.design import ModuleRule
from ark.domain.errors import IllegalTransition
from ark.domain.ids import ApprovalId, AttemptId, CommitId, RunId, TaskId
from ark.domain.intake import as_object
from ark.domain.plan import Plan, PlanTask, ancestors, guarded_provides, owned_criteria
from ark.domain.run import PauseReason, RunEvent, RunState
from ark.domain.run import apply as apply_run
from ark.domain.skills import Eligible, SkillAssignment, SkillAssignmentError
from ark.domain.task import BlockReason, TaskEvent, TaskState, TaskStatus
from ark.domain.task import apply as apply_task
from ark.domain.values import Event, StateChange, UntrustedArchive
from ark.verify.go_integrity import go_tree_signatures
from ark.verify.golang import go_module_of
from ark.verify.integrity import DeclaredSymbol, is_protected_path
from ark.verify.ledger import extract_module_signatures, resolve_reexports
from ark.verify.npm_packages import is_npm_lock, lock_summary, package_name
from ark.verify.rust import rust_module_of
from ark.verify.rust_integrity import rust_tree_signatures
from ark.verify.terraform import tofu_module_of
from ark.verify.terraform_integrity import tofu_tree_signatures
from ark.verify.ts_integrity import ts_tree_signatures
from ark.verify.typescript import ts_module_of


class BuildStatus(StrEnum):
    PROGRESS = "progress"  # a step was done; call again
    WAITING = "waiting"  # the run is paused or needs the user
    FINISHED = "finished"  # every task is final; the run moved to Acceptance


@dataclass(frozen=True)
class BuildOutcome:
    status: BuildStatus
    detail: str


@dataclass
class BuildDeps:
    stages: StageDeps
    repair: RepairDeps
    fail_first: FailFirst
    pack_guidance: str = "Python: src layout; pytest, Ruff and strict basedpyright."
    #: B1: resolve packages a task turns out to need (None: such a request is refused).
    resolve: Resolver | None = None
    lock_name: str = "requirements.lock"
    #: B7: the security review, once per build before final acceptance (None: none).
    security_review: SecurityReview | None = None
    #: B8: workers (the user's choice, 2 by default): ready tasks' tests are written
    #: while one task builds. 1 keeps everything in order.
    workers: int = 1
    #: B11: the untyped modules a lock brings, for basedpyright (None: not looked up).
    untyped: UntypedFinder | None = None


# ------------------------------------------------------------------ state helpers


def _append(
    deps: BuildDeps,
    run_id: RunId,
    events: Sequence[Event],
    *,
    run_event: RunEvent | None = None,
    reason: PauseReason | None = None,
    tasks: Mapping[TaskId, TaskStatus] | None = None,
) -> None:
    store = deps.stages.store
    record = store.load_run(run_id)
    status = apply_run(record.status, run_event, reason=reason) if run_event else None
    store.append(
        events,
        StateChange(
            run_id=run_id, run=status, tasks=dict(tasks or {}), expected_version=record.version
        ),
    )


def _finished(status: TaskStatus) -> bool:
    """Nothing more will happen to this task in this run."""
    return status.state in (TaskState.DONE, TaskState.SKIPPED) or (
        status.blocked_reason is BlockReason.DEPENDENCY_SKIPPED
    )


def next_task(plan: Plan, tasks: Mapping[TaskId, TaskStatus]) -> PlanTask | None:
    """The first task in plan order that is not final and whose dependencies are done."""
    for task in plan.tasks:
        status = tasks[TaskId(task.tid)]
        if _finished(status) or status.state is TaskState.BLOCKED:
            continue
        if all(tasks[TaskId(d)].state is TaskState.DONE for d in task.depends_on):
            return task
    return None


# ------------------------------------------------------------------ the ledger


def untar(archive: bytes) -> dict[str, bytes]:
    """The files of a repository archive."""
    out: dict[str, bytes] = {}
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as tar:
        for member in tar.getmembers():
            if member.isfile():
                handle = tar.extractfile(member)
                if handle is not None:
                    out[member.name] = handle.read()
    return out


def verified_ledger(events: Sequence[Event]) -> dict[str, str]:
    """Qualified name -> signature, as ARK read them from accepted commits (ADR-019)."""
    ledger: dict[str, str] = {}
    for e in events:
        if e.kind == "ledger.recorded":
            ledger.update(json.loads(str(e.payload["symbols"])))
    return ledger


def _record_ledger(deps: BuildDeps, run_id: RunId, task: PlanTask, commit: CommitId) -> None:
    files = untar(deps.repair.repo.archive(commit))
    wanted = {p.qualname for p in task.provides}
    if task.language in ("typescript", "go", "rust", "terraform"):
        tree = (
            tofu_tree_signatures(files)
            if task.language == "terraform"
            else go_tree_signatures(files)
            if task.language == "go"
            else rust_tree_signatures(files)
            if task.language == "rust"
            else ts_tree_signatures(files)
        )
        found = {q: s for q, s in tree.items() if q in wanted}
        event = Event(
            "ledger.recorded",
            {"plan_task": task.tid, "commit": commit, "symbols": json.dumps(found)},
        )
        _append(deps, run_id, [event])
        return
    module_of = python_module_of()
    signatures: dict[str, str] = {}
    sources: dict[str, tuple[str, bool]] = {}
    for path, data in files.items():
        module = module_of(path)
        if module is None:
            continue
        text = data.decode("utf-8", errors="replace")
        sources[module] = (text, path.endswith("__init__.py"))
        try:
            for symbol in extract_module_signatures(module, text):
                signatures[symbol.qualname] = symbol.signature
        except SyntaxError:
            continue
    signatures.update(resolve_reexports(sources, signatures))
    found = {q: s for q, s in signatures.items() if q in wanted}
    _append(
        deps,
        run_id,
        [
            Event(
                "ledger.recorded",
                {"plan_task": task.tid, "commit": commit, "symbols": json.dumps(found)},
            )
        ],
    )


# ------------------------------------------------------------------ the worker's brief


def design_overview(direction: ApprovedDirection) -> str:
    """What is the same for every task of the project (put first, for the prompt cache)."""
    design = direction.design
    chosen = design.chosen()
    lines = [
        f"Design: {chosen.name}. {chosen.summary}",
        "",
        "Modules (each may import only the modules listed):",
    ]
    for m in design.boundaries.modules:
        allowed = ", ".join(m.may_import) or "none of ours"
        lines.append(f"- {m.name} (`{m.package}`): imports {allowed}")
    lines += ["", "Data and errors:", design.data_and_errors]
    return "\n".join(lines)


def task_context(direction: ApprovedDirection, task: PlanTask, ledger: Mapping[str, str]) -> str:
    """Only this task's modules and the verified signatures it uses (ICM: declared inputs)."""
    design = direction.design
    module_of = (
        tofu_module_of()
        if task.language == "terraform"
        else rust_module_of()
        if task.language == "rust"
        else go_module_of()
        if task.language == "go"
        else ts_module_of()
        if task.language == "typescript"
        else python_module_of()
    )
    owners: list[ModuleRule] = []
    for path in task.write_set:
        module = module_of(path)
        owner = design.boundaries.owner(module) if module else None
        if owner is not None and owner not in owners:
            owners.append(owner)
    lines = ["Your modules:"]
    lines += [f"- {m.name} (`{m.package}`): {m.owns}" for m in owners] or ["- none"]
    packages = tuple(m.package for m in owners)
    named = [i for i in design.interfaces if any(p in i for p in packages)]
    if named:
        lines += ["", "Interfaces the design names for them:", *(f"- {i}" for i in named)]
    if task.uses:
        lines += ["", "Verified signatures you use (from accepted code):"]
        lines += [f"- `{ledger.get(u, u)}`" for u in task.uses]
    return "\n".join(lines)


def dropped_by_ruling(events: Sequence[Event], expected: Sequence[str]) -> tuple[str, ...]:
    """The expected test ids the user dropped after a dispute, in any task (FR-12).

    A dropped test must stay out of every later check too: each later task
    and final acceptance expect all earlier tests.
    """
    names = [
        name
        for e in events
        if e.kind == "test.dispute_resolved" and e.payload.get("decision") == "drop"
        for name in ruled_test_names(str(e.payload.get("test") or ""))
    ]
    last = {n.rsplit("::", 1)[-1] for n in names if n}
    return tuple(t for t in expected if t in names or t.rsplit("::", 1)[-1] in last)


def _without(
    dropped: Sequence[str], expected: Sequence[str], mapping: Mapping[str, Sequence[str]]
) -> tuple[tuple[str, ...], dict[str, tuple[str, ...]]]:
    keep = tuple(t for t in dict.fromkeys(expected) if t not in dropped)
    return keep, {c: tuple(t for t in ids if t not in dropped) for c, ids in mapping.items()}


def tree_expected(files: Mapping[str, bytes]) -> list[str]:
    """Test ids already committed that every check must expect (the scaffold test).

    The verifier fails a run whose tests differ from the expected ids in
    either direction, so a committed test missing from the list fails every
    attempt as an "unexpected extra test", whatever the code does.
    """
    if SCAFFOLD_TEST_TS in files:
        return list(SCAFFOLD_TEST_IDS_TS)
    if SCAFFOLD_TEST_GO in files:
        return list(SCAFFOLD_TEST_IDS_GO)
    if SCAFFOLD_TEST_RUST in files:
        return list(SCAFFOLD_TEST_IDS_RUST)
    if SCAFFOLD_TEST_TOFU in files:
        return list(SCAFFOLD_TEST_IDS_TOFU)
    return list(SCAFFOLD_TEST_IDS) if SCAFFOLD_TEST in files else []


def tree_protected(files: Mapping[str, bytes]) -> dict[str, bytes]:
    """The protected files already committed (scaffold config and test, earlier tests).

    The verifier refuses any config or test file in a candidate that is not
    on the task's protected list, so these must be listed, with their
    committed bytes, or every attempt fails whatever the code does.
    """
    return {p: b for p, b in files.items() if is_protected_path(p)}


def repair_task(
    plan: Plan,
    direction: ApprovedDirection,
    tid: str,
    events: Sequence[Event],
    pack_guidance: str,
    committed: Mapping[str, bytes] | None = None,
    eligible: Sequence[Eligible] = (),
    review_skills: SkillAssignment | None = None,
) -> RepairTask:
    """The S3.4 task, built only from the approved plan, recorded tests and verified ledger.

    `committed` is the current tree; its protected files stay protected.
    `eligible` are the build skills enabled now: the worker gets the lead's
    picks among them (B3). If the user turned one off after the plan gate,
    the task keeps only the skills the user requires.
    """
    task = plan.task(tid)
    ledger = verified_ledger(events)
    tests = recorded_tests(events, tid)
    if tests is None:
        raise ValueError(f"{tid} has no recorded acceptance tests")
    protected: dict[str, bytes] = tree_protected(committed or {})
    expected: list[str] = tree_expected(committed or {})
    criterion_tests: dict[str, tuple[str, ...]] = {}
    # Every finished task's tests stay protected and expected (any milestone, dependent
    # or not): a later task may not break them (B2).
    done = ancestors(plan.tasks, tid) | {
        str(e.payload.get("task_id")) for e in events if e.kind == "build.task_done"
    }
    for other_tid in [*sorted(done - {tid}), tid]:
        found = recorded_tests(events, other_tid)
        if found is None:
            continue
        protected.update(found.protected_files)
        expected += found.expected_tests
        if other_tid == tid:
            criterion_tests.update(found.criterion_tests)
    facts = routing_facts(plan, direction)[tid]
    facts = replace(facts, uses_exact_in_ledger=all(u in ledger for u in task.uses))
    light = route_task(facts).route is Route.LIGHT
    try:
        skills = task_assignment(task.skills, eligible, light=light)
    except SkillAssignmentError:
        skills = task_assignment((), eligible, light=True)
    guidance = _guidance(events, tid)
    goal = f"{task.title}: {task.goal}\n\nInstructions:\n{task.instructions}"
    if guidance:
        goal += f"\n\nThe user's guidance after this task was blocked:\n{guidance}"
    dropped = dropped_by_ruling(events, expected)
    expected_ids, criterion_tests = _without(dropped, expected, criterion_tests)
    return RepairTask(
        task_id=TaskId(tid),
        goal=goal,
        # Only criteria with a test: a manual one (checked by the user) or one whose
        # tests were dropped is never "failed: no tests" (the B5b todo trial).
        criteria=tuple(c for c in owned_criteria(plan, tid) if criterion_tests.get(c)),
        routing=facts,
        protected_files=protected,
        expected_tests=expected_ids,
        criterion_tests=criterion_tests,
        dropped_tests=dropped,
        design_and_ledger=task_context(direction, task, ledger),
        pack_guidance=f"{pack_guidance}\n\n{design_overview(direction)}",
        declared_provides=tuple(
            DeclaredSymbol(p.qualname, p.signature) for p in guarded_provides(plan, tid)
        ),
        skills=skills,
        review_skills=review_skills or SkillAssignment(),
    )


INTEGRATION_PREFIX = "integration-"


def whole_project_task(
    plan: Plan,
    events: Sequence[Event],
    built: set[str],
    *,
    tid: str,
    goal: str,
    committed: Mapping[str, bytes] | None = None,
) -> RepairTask:
    """Every built task's tests and names, over every file the plan wrote."""
    protected: dict[str, bytes] = tree_protected(committed or {})
    expected: list[str] = tree_expected(committed or {})
    mapping: dict[str, list[str]] = {}
    for task in plan.tasks:
        if task.tid not in built:
            continue
        tests = recorded_tests(events, task.tid)
        if tests is None:
            continue
        protected.update(tests.protected_files)
        expected += tests.expected_tests
        for cid, ids in tests.criterion_tests.items():
            mapping.setdefault(cid, []).extend(ids)
    for review in security_tasks(events):
        # B7: a confirmed security finding's test runs with every whole-project check.
        tests = recorded_tests(events, review)
        if tests is not None:
            protected.update(tests.protected_files)
            expected += tests.expected_tests
    whole_dropped = dropped_by_ruling(events, expected)
    whole_expected, whole_mapping = _without(
        whole_dropped, expected, {c: tuple(dict.fromkeys(ids)) for c, ids in mapping.items()}
    )
    write_set = tuple(dict.fromkeys(p for t in plan.tasks if t.tid in built for p in t.write_set))
    if not write_set:
        raise ValueError("no task was built, so there is nothing to check or repair")
    return RepairTask(
        task_id=TaskId(tid),
        goal=goal,
        criteria=tuple(c for c, ids in whole_mapping.items() if ids),
        routing=RoutingFacts(
            mark=TaskMark.HARD,
            write_set=write_set,
            uses_exact_in_ledger=True,
            has_automatic_tests=True,
            changes_shared_interface=True,
            is_refactor=False,
            mark_reason="integration repair across tasks",
        ),
        protected_files=protected,
        expected_tests=whole_expected,
        criterion_tests=whole_mapping,
        dropped_tests=whole_dropped,
        declared_provides=tuple(
            DeclaredSymbol(p.qualname, p.signature)
            for t in plan.tasks
            if t.tid in built
            for p in t.provides
        ),
    )


def all_milestones(deps: BuildDeps, events: Sequence[Event], current: Plan) -> Plan:
    """Every milestone's tasks as one plan, for whole-project checks (B2)."""
    plans = milestone_plans(deps.stages, events) or [current]
    return Plan(tuple(t for p in plans for t in p.tasks), current.packages, current.notes)


def _integration_goal(events: Sequence[Event]) -> str:
    failed = next((e for e in reversed(events) if e.kind == "acceptance.failed"), None)
    results: dict[str, str] = (
        json.loads(str(failed.payload["results"])) if failed is not None else {}
    )
    names = [c for c, r in results.items() if r == "failed"]
    return (
        "Integration repair: every acceptance test of the whole project must pass. "
        + (f"Failing at the last final acceptance: {', '.join(names)}. " if names else "")
        + "Change source files only; the tests are fixed and protected."
    )


# ------------------------------------------------------------------ one step


def _last_rejection(events: Sequence[Event], tid: str) -> tuple[str, ...]:
    for e in reversed(events):
        if e.kind == "tests.rejected" and e.payload.get("plan_task") == tid:
            return tuple(json.loads(str(e.payload.get("problems") or "[]")))
    return ()


def run_build_step(deps: BuildDeps, run_id: RunId) -> BuildOutcome:
    """Do the next build step; see the module docstring."""
    store = deps.stages.store
    record = store.load_run(run_id)
    if record.status.state is RunState.PAUSED:
        if record.status.pause_reason is PauseReason.PACKAGE_REQUEST:
            return _package_request(deps, run_id)
        return BuildOutcome(BuildStatus.WAITING, f"paused ({record.status.pause_reason})")
    if record.status.state is not RunState.BUILD:
        raise IllegalTransition(
            "run", record.status.state, RunEvent.TASK_FINISHED, "the run is not in build"
        )
    events = store.load_events(run_id)
    if not plan_approval_valid(events):
        raise IllegalTransition(
            "run", RunState.BUILD, RunEvent.TASK_FINISHED, "no plan approval stands"
        )
    plan = approved_plan(deps.stages, events)
    direction = approved_direction(deps.stages, events)
    if plan is None or direction is None:
        raise IllegalTransition("run", RunState.BUILD, RunEvent.TASK_FINISHED, "no approved plan")

    pending = [
        t
        for t, s in record.tasks.items()
        if str(t).startswith(INTEGRATION_PREFIX) and not _finished(s)
    ]
    if pending:
        built = {
            str(t)
            for t, s in record.tasks.items()
            if s.state is TaskState.DONE and not str(t).startswith(INTEGRATION_PREFIX)
        }
        repair = whole_project_task(
            all_milestones(deps, events, plan),
            events,
            built,
            tid=str(pending[0]),
            goal=_integration_goal(events),
            committed=untar(deps.repair.repo.archive(deps.repair.repo.tip())),
        )
        repair = replace(
            repair,
            pack_guidance=f"{deps.pack_guidance}\n\n{design_overview(direction)}",
        )
        out = run_task(deps.repair, run_id, repair)
        if out.status is RepairStatus.DONE:
            _append(
                deps,
                run_id,
                [Event("build.integration_done", {"task_id": pending[0], "commit": out.commit})],
                run_event=RunEvent.TASK_FINISHED,
            )
            return BuildOutcome(BuildStatus.PROGRESS, f"{pending[0]}: done")
        return BuildOutcome(BuildStatus.WAITING, f"{pending[0]}: {out.status.value}")
    if _settle_done(deps, run_id, plan, events):
        return BuildOutcome(BuildStatus.PROGRESS, "recorded a task finished before a stop")
    if all(_finished(s) for s in record.tasks.values()):
        _append(
            deps,
            run_id,
            [Event("build.finished", {"tasks": len(record.tasks)})],
            run_event=RunEvent.ALL_TASKS_FINISHED,
        )
        return BuildOutcome(BuildStatus.FINISHED, "every task is final")
    task = next_task(plan, record.tasks)
    if task is None:
        blocked = [str(t) for t, s in record.tasks.items() if s.state is TaskState.BLOCKED]
        return BuildOutcome(
            BuildStatus.WAITING, f"blocked tasks need the user: {', '.join(blocked)}"
        )
    tid = TaskId(task.tid)
    status = record.tasks[tid]

    if status.state is TaskState.PENDING:
        _append(
            deps,
            run_id,
            [Event("task.started", {"task_id": tid})],
            tasks={tid: apply_task(status, TaskEvent.START)},
        )
        return BuildOutcome(BuildStatus.PROGRESS, f"{tid}: writing its tests")

    if status.state is TaskState.WRITING_TESTS:
        files = untar(deps.repair.repo.archive(deps.repair.repo.tip()))
        rewrite = _last_rejection(events, task.tid) if status.test_rewrites else ()
        out = write_acceptance_tests(
            deps.stages, run_id, task.tid, files=files, fail_first=deps.fail_first,
            rewrite_problems=rewrite,
        )  # fmt: skip
        status = store.load_run(run_id).tasks[tid]
        if out.status is AcceptanceStatus.RECORDED:
            _append(
                deps,
                run_id,
                [Event("task.tests_recorded", {"task_id": tid, "detail": out.detail})],
                tasks={tid: apply_task(status, TaskEvent.TESTS_RECORDED)},
            )
            return BuildOutcome(BuildStatus.PROGRESS, f"{tid}: tests recorded ({out.detail})")
        if out.status is AcceptanceStatus.REJECTED:
            if status.test_rewrites < 1:
                _append(
                    deps,
                    run_id,
                    [Event("task.tests_rejected", {"task_id": tid, "reason": out.detail})],
                    tasks={tid: apply_task(status, TaskEvent.TESTS_REJECTED)},
                )
                return BuildOutcome(BuildStatus.PROGRESS, f"{tid}: tests rejected; one rewrite")
            _append(
                deps,
                run_id,
                [Event("build.tests_failed", {"task_id": tid, "reason": out.detail})],
                run_event=RunEvent.PAUSE,
                reason=PauseReason.BLOCKED_TASK,
            )
            return BuildOutcome(
                BuildStatus.WAITING, f"{tid}: no acceptable tests after the rewrite"
            )
        return BuildOutcome(BuildStatus.WAITING, f"{tid}: test session {out.status.value}")

    ahead = ready_ahead(plan, record.tasks, task.tid, deps.workers)
    if not ahead:
        return _build_attempt(deps, run_id, plan, direction, events, task)
    # B8: while this task builds, the next ready tasks' tests are written alongside.
    store_for, owner = shared(deps.stages.store)
    shared_deps = replace(
        deps,
        stages=replace(deps.stages, store=store_for),
        repair=replace(deps.repair, store=store_for),
    )

    def main() -> BuildOutcome:
        with owner.owning(tid):
            return _build_attempt(shared_deps, run_id, plan, direction, events, task)

    def tests_for(other: str) -> Callable[[], object]:
        def job() -> object:
            with owner.owning(TaskId(other)):
                return tests_ahead(shared_deps, run_id, TaskId(other))

        return job

    result, errors = alongside(main, [tests_for(t) for t in ahead])
    if errors:
        _append(
            deps,
            run_id,
            [
                Event(
                    "build.ahead_failed", {"tasks": ",".join(ahead), "error": str(errors[0])[:500]}
                )
            ],
        )
    return (
        result
        if isinstance(result, BuildOutcome)
        else BuildOutcome(BuildStatus.WAITING, f"{tid}: the build attempt returned nothing")
    )


def _build_attempt(
    deps: BuildDeps,
    run_id: RunId,
    plan: Plan,
    direction: ApprovedDirection,
    events: Sequence[Event],
    task: PlanTask,
) -> BuildOutcome:
    """One build attempt of `task`, which has its tests (the long step)."""
    store = deps.stages.store
    tid = TaskId(task.tid)
    committed = untar(deps.repair.repo.archive(deps.repair.repo.tip()))
    project = str(store.load_run(run_id).project_id)
    library = deps.stages.skill_library
    current = repair_task(
        plan,
        direction,
        task.tid,
        events,
        deps.pack_guidance,
        committed,
        build_eligible(library, project=project, stack=direction.language),
        review_assignment(library, project=project, stack=direction.language),
    )
    detector = missing_package_detector(direction, committed.get(deps.lock_name, b""))
    out = run_task(replace(deps.repair, missing_package=detector), run_id, current)
    if out.status is RepairStatus.DONE:
        _settle_done(deps, run_id, plan, store.load_events(run_id))
        return BuildOutcome(BuildStatus.PROGRESS, f"{tid}: done")
    if out.pause_reason is PauseReason.PACKAGE_REQUEST:
        return _package_request(deps, run_id)
    return BuildOutcome(BuildStatus.WAITING, f"{tid}: {out.status.value}")


def tests_ahead(deps: BuildDeps, run_id: RunId, tid: TaskId) -> str:
    """B8: start a ready task and write its tests now; it is built later, in plan order.

    Never pauses the run: a test file refused twice waits for the task's turn.
    """
    store = deps.stages.store
    status = store.load_run(run_id).tasks[tid]
    if status.state is TaskState.PENDING:
        _append(
            deps,
            run_id,
            [Event("task.started", {"task_id": tid, "ahead": True})],
            tasks={tid: apply_task(status, TaskEvent.START)},
        )
        status = store.load_run(run_id).tasks[tid]
    if status.state is not TaskState.WRITING_TESTS or status.test_rewrites:
        return f"{tid}: nothing to write ahead"
    files = untar(deps.repair.repo.archive(deps.repair.repo.tip()))
    out = write_acceptance_tests(
        deps.stages, run_id, str(tid), files=files, fail_first=deps.fail_first
    )
    status = store.load_run(run_id).tasks[tid]
    if out.status is AcceptanceStatus.RECORDED:
        _append(
            deps,
            run_id,
            [Event("task.tests_recorded", {"task_id": tid, "detail": out.detail, "ahead": True})],
            tasks={tid: apply_task(status, TaskEvent.TESTS_RECORDED)},
        )
        return f"{tid}: tests recorded ahead ({out.detail})"
    if out.status is AcceptanceStatus.REJECTED:
        _append(
            deps,
            run_id,
            [Event("task.tests_rejected", {"task_id": tid, "reason": out.detail})],
            tasks={tid: apply_task(status, TaskEvent.TESTS_REJECTED)},
        )
        return f"{tid}: tests rejected ahead; one rewrite in its turn"
    return f"{tid}: test session {out.status.value}"


def _settle_done(deps: BuildDeps, run_id: RunId, plan: Plan, events: Sequence[Event]) -> bool:
    """Record the ledger for a task that finished just before a crash or stop (FR-18)."""
    record = deps.stages.store.load_run(run_id)
    settled = {str(e.payload.get("task_id")) for e in events if e.kind == "build.task_done"}
    for task in plan.tasks:
        tid = TaskId(task.tid)
        if record.tasks[tid].state is not TaskState.DONE or task.tid in settled:
            continue
        done = next(
            (
                e
                for e in reversed(events)
                if e.kind == "task.done" and e.payload.get("task_id") == tid
            ),
            None,
        )
        if done is None:
            continue
        commit = CommitId(str(done.payload["commit"]))
        _record_ledger(deps, run_id, task, commit)
        _append(
            deps,
            run_id,
            [Event("build.task_done", {"task_id": tid, "commit": commit})],
            run_event=RunEvent.TASK_FINISHED,
        )
        return True
    return False


def unblock_task(
    deps: BuildDeps, run_id: RunId, tid: TaskId, *, extra_attempts: int = 3, guidance: str = ""
) -> None:
    """FR-14: the user raises a blocked task's limit, optionally with guidance; the run resumes.

    The guidance is added to the task's brief for the attempts that follow.
    """
    store = deps.stages.store
    record = store.load_run(run_id)
    status = record.tasks[tid]
    if status.blocked_reason is not BlockReason.ATTEMPTS_EXHAUSTED:
        raise IllegalTransition("task", status.state, TaskEvent.UNBLOCK, "only a blocked task")
    resume = record.status.state is RunState.PAUSED
    _append(
        deps,
        run_id,
        [
            Event(
                "task.unblocked",
                {"task_id": tid, "extra_attempts": extra_attempts, "guidance": guidance[:2000]},
            )
        ],
        run_event=RunEvent.RESUME if resume else None,
        tasks={tid: apply_task(status, TaskEvent.UNBLOCK, extra_attempts=extra_attempts)},
    )


def _guidance(events: Sequence[Event], tid: str) -> str:
    notes = [
        str(e.payload.get("guidance") or "")
        for e in events
        if e.kind in ("task.unblocked", "task.guidance") and e.payload.get("task_id") == tid
    ]
    return "\n".join(f"- {n}" for n in notes if n)


# ------------------------------------------------------------------ a package a task needs (B1)

_MISSING = re.compile(r"No module named '([A-Za-z_][A-Za-z0-9_.]*)'")
RESOLVE_TRIES = 3


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "_", name).lower()


def _locked_names(lock: bytes) -> set[str]:
    names: set[str] = set()
    for line in lock.decode("utf-8", errors="replace").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "==" in line:
            names.add(re.sub(r"[-_.]+", "_", line.split("==", 1)[0]).lower())
    return names


#: Node and tsc, for a bare import nothing installed (B4b).
_TS_MISSING = re.compile(
    r"Cannot find (?:package|module) '((?:@[a-z0-9][a-z0-9._~-]*/)?[a-z0-9][a-z0-9._~-]*)"
    r"(?:/[^']*)?'"
)


def _npm_locked_names(lock: bytes) -> set[str]:
    try:
        data = as_object(json.loads(lock.decode("utf-8"))) if lock else None
    except (UnicodeDecodeError, json.JSONDecodeError):
        return set()
    packages = as_object(data.get("packages")) if data is not None else None
    if packages is None:
        return set()
    return {package_name(k) for k in packages if k.startswith("node_modules/")}


#: tsc, for an installed package with no types: its `@types` package is needed (B4b).
_TS_UNTYPED = re.compile(
    r"TS7016: Could not find a declaration file for module "
    r"'((?:@[a-z0-9][a-z0-9._~-]*/)?[a-z0-9][a-z0-9._~-]*)(?:/[^']*)?'"
)


def types_package(name: str) -> str:
    """DefinitelyTyped's name for its types: `ms` is `@types/ms`, `@a/b` is `@types/a__b`."""
    return "@types/" + (name[1:].replace("/", "__") if name.startswith("@") else name)


def _ts_missing_detector(lock: bytes) -> Callable[[str], str | None]:
    locked = _npm_locked_names(lock)

    def detect(text: str) -> str | None:
        for match in _TS_MISSING.finditer(text):
            name = match.group(1)
            if name in NODE_BUILTINS or name in locked:
                continue
            return name
        for match in _TS_UNTYPED.finditer(text):
            name = types_package(match.group(1))
            if name not in locked:
                return name
        return None

    return detect


def missing_package_detector(
    direction: ApprovedDirection, lock: bytes
) -> Callable[[str], str | None]:
    """A third-party module the code imports that the project has not installed, if any."""
    if direction.language == "typescript":
        return _ts_missing_detector(lock)
    project = {m.package.split(".")[0] for m in direction.design.boundaries.modules}
    locked = _locked_names(lock)

    def detect(text: str) -> str | None:
        for match in _MISSING.finditer(text):
            top = match.group(1).split(".")[0]
            if top in sys.stdlib_module_names or top in project:
                continue
            if re.sub(r"[-_.]+", "_", top).lower() in locked:
                continue
            return top
        return None

    return detect


def _current_direct(events: Sequence[Event]) -> list[str]:
    for e in reversed(events):
        if e.kind in ("packages.resolved", "package.added"):
            return [str(d) for d in json.loads(str(e.payload["direct"]))]
    return []


def _package_request(deps: BuildDeps, run_id: RunId) -> BuildOutcome:
    """Propose the package a task needs; on the user's approval, lock it in and resume."""
    store = deps.stages.store
    events = store.load_events(run_id)
    request = next((e for e in reversed(events) if e.kind == "package.requested"), None)
    if request is None:
        return BuildOutcome(BuildStatus.WAITING, "paused for a package, but no request is recorded")
    module = str(request.payload["module"])
    tid = TaskId(str(request.payload["task_id"]))
    since = _since_retry(events, module)
    proposal = next(
        (
            e
            for e in reversed(since)
            if e.kind in ("package.proposed", "package.refused_by_resolver")
            and e.payload.get("module") == module
        ),
        None,
    )
    if proposal is None:
        if deps.resolve is None:
            reason = "this ARK has no package resolver"
            _append(
                deps,
                run_id,
                [Event("package.refused_by_resolver", {"module": module, "reason": reason})],
            )
            return BuildOutcome(BuildStatus.WAITING, f"{tid} needs {module}: {reason}")
        direct = [*_current_direct(events), module]
        result = deps.resolve(run_id, direct)
        if result.error:
            tries = 1 + sum(
                1
                for e in since
                if e.kind == "package.resolve_failed" and e.payload.get("module") == module
            )
            # A resolver failure may be passing (the network, the registry): three tries.
            kind = (
                "package.refused_by_resolver"
                if tries >= RESOLVE_TRIES
                else "package.resolve_failed"
            )
            payload = {"module": module, "reason": result.error, "tries": tries}
            _append(deps, run_id, [Event(kind, payload)])
            return BuildOutcome(BuildStatus.WAITING, f"{tid} needs {module}: {result.error}")
        lock = result.lock_text()
        added = next(p for p in result.pins if p.direct and _norm(p.name) == _norm(module))
        # The project declares a range from the version resolved; the lock pins it exactly.
        npm = is_npm_lock(deps.lock_name)
        line = f"{added.name}@^{added.version}" if npm else f"{added.name}>={added.version}"
        pins = [*_current_direct(events), line]
        shown = lock_summary(result.pins) if npm else lock
        document = (
            f"Task {tid} imports `{module}`, which the approved plan did not include.\n\n"
            f"Approve to add it (resolved, hash-locked, installed offline):\n\n{shown}\n"
            "Stop ends the run. Request changes tells the worker to build without it."
        )
        digest = content_hash(ApprovalKind.PACKAGE, {"Package request": document})
        store.add_approval(
            ApprovalId(f"appr-{uuid.uuid4().hex[:12]}"),
            run_id,
            ApprovalKind.PACKAGE,
            f"Package request: {module} for {tid}",
            document,
            digest,
        )
        _append(
            deps,
            run_id,
            [
                Event(
                    "package.proposed",
                    {
                        "module": module,
                        "task_id": tid,
                        "lock": lock,
                        "direct": json.dumps(pins),
                        "hash": digest,
                    },
                )
            ],
        )
        return BuildOutcome(BuildStatus.WAITING, f"{tid} needs {module}: waiting for your decision")
    if proposal.kind == "package.refused_by_resolver":
        return BuildOutcome(
            BuildStatus.WAITING, f"{tid} needs {module}: {proposal.payload.get('reason')}"
        )
    approval = next(
        (
            a
            for a in store.list_approvals(run_id)
            if a.kind is ApprovalKind.PACKAGE and a.content_hash == proposal.payload.get("hash")
        ),
        None,
    )
    if approval is None or approval.decision is None:
        return BuildOutcome(BuildStatus.WAITING, f"{tid} needs {module}: waiting for your decision")
    if approval.decision is Decision.STOP:
        _append(
            deps,
            run_id,
            [Event("run.stopped", {"reason": f"the user refused {module}"})],
            run_event=RunEvent.CANCEL,
        )
        return BuildOutcome(BuildStatus.WAITING, "the user stopped the run")
    if approval.decision is Decision.REQUEST_CHANGES:
        note = (
            f"Do not use the third-party package {module}; the user refused it. "
            "Use the standard library."
        )
        _append(
            deps,
            run_id,
            [Event("task.guidance", {"task_id": tid, "guidance": note})],
            run_event=RunEvent.RESUME,
        )
        return BuildOutcome(BuildStatus.PROGRESS, f"{tid}: continues without {module}")
    repo = deps.repair.repo
    tip = repo.tip()
    files = untar(repo.archive(tip))
    direct = [str(d) for d in json.loads(str(proposal.payload["direct"]))]
    files = with_packages(files, deps.lock_name, str(proposal.payload["lock"]), direct)
    if deps.untyped is not None:
        files = with_untyped_libraries(files, deps.untyped(files))
    # ARK's own change still goes through the export validator, like every commit.
    tree = validate_export(UntrustedArchive(_tar(files)), deps.repair.export_limits)
    commit = repo.stage_candidate(tree, AttemptId(f"packages-{module}"))
    repo.accept(commit, tip)
    _append(
        deps,
        run_id,
        [
            Event(
                "package.added", {"module": module, "commit": commit, "direct": json.dumps(direct)}
            )
        ],
        run_event=RunEvent.RESUME,
    )
    return BuildOutcome(BuildStatus.PROGRESS, f"{module} added; {tid} continues")


def _tar(files: Mapping[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name, data in sorted(files.items()):
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _since_retry(events: Sequence[Event], module: str) -> Sequence[Event]:
    marks = [
        i
        for i, e in enumerate(events)
        if e.kind == "package.retry" and e.payload.get("module") == module
    ]
    return events[marks[-1] + 1 :] if marks else events


def retry_package_request(deps: BuildDeps, run_id: RunId) -> str:
    """Resolve the pending package request again, after the resolver gave up (the user's call)."""
    events = deps.stages.store.load_events(run_id)
    request = next((e for e in reversed(events) if e.kind == "package.requested"), None)
    if request is None:
        raise IllegalTransition("run", "paused", "retry", "no package request is pending")
    module = str(request.payload["module"])
    _append(deps, run_id, [Event("package.retry", {"module": module})])
    return module


def retry_tests(deps: BuildDeps, run_id: RunId, tid: TaskId, *, guidance: str = "") -> None:
    """FR-14: both test sessions for `tid` failed; write its tests once more, then resume.

    Until B6 the run stayed paused with no way on: a task still writing its tests is
    neither blocked by attempts (so it cannot be unblocked or skipped) nor resumable.
    """
    store = deps.stages.store
    record = store.load_run(run_id)
    status = record.tasks[tid]
    waiting = (
        record.status.state is RunState.PAUSED
        and record.status.pause_reason is PauseReason.BLOCKED_TASK
        and status.state is TaskState.WRITING_TESTS
    )
    if not waiting:
        raise IllegalTransition(
            "task", status.state, TaskEvent.TESTS_REJECTED, "its tests are not waiting on you"
        )
    events = [Event("tests.retry", {"task_id": tid})]
    if guidance.strip():
        events.append(Event("task.guidance", {"task_id": tid, "guidance": guidance[:2000]}))
    _append(deps, run_id, events, run_event=RunEvent.RESUME)


def skip_task(deps: BuildDeps, run_id: RunId, tid: TaskId) -> list[TaskId]:
    """FR-14: skip a blocked task; every task that depends on it is blocked. Returns those."""
    store = deps.stages.store
    record = store.load_run(run_id)
    status = record.tasks[tid]
    if status.blocked_reason is not BlockReason.ATTEMPTS_EXHAUSTED:
        raise IllegalTransition("task", status.state, TaskEvent.SKIP, "only a blocked task")
    plan = approved_plan(deps.stages, store.load_events(run_id))
    if plan is None:
        raise IllegalTransition("task", status.state, TaskEvent.SKIP, "no approved plan")
    dependents = [TaskId(t.tid) for t in plan.tasks if str(tid) in ancestors(plan.tasks, t.tid)]
    changes: dict[TaskId, TaskStatus] = {tid: apply_task(status, TaskEvent.SKIP)}
    for d in dependents:
        if record.tasks[d].state is TaskState.PENDING:
            changes[d] = apply_task(record.tasks[d], TaskEvent.DEPENDENCY_SKIPPED)
    resume = record.status.state is RunState.PAUSED
    _append(
        deps,
        run_id,
        [Event("task.skipped", {"task_id": tid, "blocks": ",".join(map(str, changes))})],
        run_event=RunEvent.RESUME if resume else None,
        tasks=changes,
    )
    return [d for d in changes if d != tid]


__all__ = [
    "INTEGRATION_PREFIX",
    "BuildDeps",
    "BuildOutcome",
    "BuildStatus",
    "all_milestones",
    "design_overview",
    "dropped_by_ruling",
    "missing_package_detector",
    "next_task",
    "repair_task",
    "retry_package_request",
    "retry_tests",
    "run_build_step",
    "skip_task",
    "task_context",
    "tree_expected",
    "tree_protected",
    "unblock_task",
    "untar",
    "verified_ledger",
    "whole_project_task",
]
