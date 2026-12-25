"""Repair loop for one task (S3.4).

PRD FR-11 to FR-15, FR-34, FR-35, FR-54 and FR-57; ADR-020; ARCHITECTURE §5.1
and §7.1.

`run_task` drives one task from IMPLEMENTING until it is done, blocked, or the
run pauses. Each attempt is a fresh session in a fresh build sandbox, made by
the role `plan_attempt` names. Only ARK's code decides the outcome: the
candidate is verified in a clean sandbox and the branch moves only on a pass.

What counts as an attempt:

- Counts: a failed verification, a rejected export, or a session stopped for
  repeating itself (FR-15).
- Does not count: a usage, plan or provider stop (FR-34, FR-57), an
  infrastructure failure (FR-35), or a disputed test (FR-12). The run pauses
  and the same attempt runs again after resuming.

Everything a later session is given (the failure facts, the lead's revised
instructions, the user's rulings) is read back from stored events, so a
crash between any two steps loses at most the attempt in progress (FR-18).
`run_task` can be called again after a crash or a pause; it continues from
the stored state.
"""

from __future__ import annotations

import difflib
import hashlib
import io
import re
import tarfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol

from ark.agent.loop import MAX_SESSION_TURNS
from ark.agent.prompt import PromptParts, build_session_prompt, build_snapshot
from ark.agent.roles import SessionKind, role_config
from ark.agent.skill_tools import SkillLoads, build_skill_tools, render_skills_section
from ark.agent.tools import SessionSignals, ToolContext, ToolDef, ToolResult, build_working_tools
from ark.agent.trim import SAVED_OUTPUT_DIR
from ark.app.export_validator import validate_export, without_generated
from ark.app.limits import (
    Clock,
    SessionBlocked,
    SessionCompleted,
    auto_continue_if_ready,
    run_limited_session,
)
from ark.app.routing import (
    AttemptPlan,
    RoleModels,
    Route,
    RoutingDecision,
    RoutingFacts,
    build_attempt_spec,
    build_session_spec,
    plan_attempt,
    route_task,
)
from ark.app.session_loop import SessionRunState, run_guarded_session
from ark.app.skills import demote_to_on_demand, session_skills
from ark.domain.errors import ExportRefused, StaleState
from ark.domain.ids import AttemptId, CommitId, RunId, TaskId
from ark.domain.limits import LimitConfig
from ark.domain.ports import (
    AgentRunner,
    ProjectRepo,
    Sandbox,
    SandboxProvider,
    SkillLibrary,
    Store,
)
from ark.domain.run import PauseReason, RunEvent, RunState
from ark.domain.run import apply as apply_run
from ark.domain.skills import PROMPT_TOKEN_CAP, SkillAssignment, estimate_tokens
from ark.domain.task import TaskEvent, TaskState, TaskStatus
from ark.domain.task import apply as apply_task
from ark.domain.values import (
    Capped,
    Command,
    Event,
    Exited,
    ExportLimits,
    Finished,
    Offline,
    SandboxSpec,
    StateChange,
    ValidatedTree,
)
from ark.verify.browser import BrowserKit, install_browser
from ark.verify.integrity import DeclaredSymbol
from ark.verify.npm_tools import default_cache_dir as npm_default_cache_dir
from ark.verify.npm_tools import deliver_npm_tools, fetch_npm_tools
from ark.verify.pack import PackError, StackPack
from ark.verify.project_packages import install_project_packages
from ark.verify.toolchains import default_cache_dir as toolchain_cache_dir
from ark.verify.toolchains import deliver_toolchains, fetch_toolchain
from ark.verify.verifier import DEFAULT_STAGES, CheckStage, VerificationVerdict, verify_commit
from ark.verify.wheelhouse import deliver_tools

RunnerFactory = Callable[[tuple[ToolDef, ...]], AgentRunner]

#: Longest failure record passed to the next session, in characters.
FAILURE_FACTS_MAX_CHARS = 6000
#: Longest tail of one failing check's output kept in the failure record.
_STAGE_TAIL_CHARS = 1500
REVIEW_MAX_TURNS = 10
#: Longest diff of a failed attempt passed on, in characters.
DIFF_MAX_CHARS = 12_000

_ATTEMPT_RULES = (
    "You are implementing one task of a software project inside a sandbox at /workspace.\n"
    "- Change only the files in the write-set.\n"
    "- The protected test files are the acceptance tests. Read them and never change them; "
    "ARK restores them before it verifies your work.\n"
    "- Run the tests yourself before you finish.\n"
    "- When you are done, call `submit` with a one-line summary.\n"
    "- If a test contradicts the task, call `dispute_test` with the test name and your "
    "argument instead of working around it.\n"
    "- ARK's verifier, not you, decides whether the task is done."
)

_REVIEW_RULES = (
    "You are the project lead. A worker's attempt at this task failed. Read ARK's record of "
    "the failure and write complete, self-contained instructions for the worker's next "
    "attempt: what went wrong, what to change, and in which files. Do not write the code. "
    "Call `submit` once with the instructions as `summary`."
)


class TaskVerifier(Protocol):
    """Verify one candidate commit in a clean sandbox (S3.2/S3.3 `verify_commit`)."""

    def __call__(
        self,
        *,
        commit: CommitId,
        files: Mapping[str, bytes],
        base_files: Mapping[str, bytes],
        task: RepairTask,
    ) -> VerificationVerdict: ...


@dataclass(frozen=True)
class RepairTask:
    """One planned task, as the approved plan and recorded tests define it.

    `protected_files` are the acceptance tests recorded before implementation
    (FR-11). `dropped_tests` are tests the user dropped after a dispute; the
    verifier must leave them out (see `apply_dispute_rulings`).
    """

    task_id: TaskId
    goal: str
    criteria: tuple[str, ...]
    routing: RoutingFacts
    protected_files: Mapping[str, bytes]
    expected_tests: tuple[str, ...] | None
    criterion_tests: Mapping[str, tuple[str, ...]] | None = None
    design_and_ledger: str = ""
    pack_guidance: str = ""
    declared_provides: tuple[DeclaredSymbol, ...] | None = None
    dropped_tests: tuple[str, ...] = ()
    #: Skills checked by `assign_skills` for implementing attempts and for the
    #: lead's failure review (S4.1, ADR-022). Empty means no skills.
    skills: SkillAssignment = field(default_factory=SkillAssignment)
    review_skills: SkillAssignment = field(default_factory=SkillAssignment)
    kept_tests: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        if not self.goal.strip():
            raise ValueError("a task needs a goal")
        if not self.protected_files and self.expected_tests:
            raise ValueError("expected tests without protected test files")
        overlap = set(self.protected_files) & set(self.routing.write_set)
        if overlap:
            raise ValueError(f"protected files are in the write-set: {sorted(overlap)}")

    @property
    def write_set(self) -> tuple[str, ...]:
        return self.routing.write_set


@dataclass
class RepairDeps:
    """Ports and settings `run_task` needs; app never builds adapters itself."""

    store: Store
    sandboxes: SandboxProvider
    repo: ProjectRepo
    runner_factory: RunnerFactory
    verifier: TaskVerifier
    limits: LimitConfig
    image_digest: str
    models: RoleModels = field(default_factory=RoleModels)
    export_limits: ExportLimits = field(default_factory=ExportLimits)
    include_patterns: tuple[str, ...] = ("**",)
    max_turns: int = MAX_SESSION_TURNS
    review_max_turns: int = REVIEW_MAX_TURNS
    clock: Clock = field(default=lambda: datetime.now(UTC))
    #: Called on each fresh build sandbox after the project files are in, e.g.
    #: to install the pack's tools offline so the model can run the tests.
    prepare_build: Callable[[Sandbox], None] | None = None
    skill_library: SkillLibrary | None = None
    #: B1: given a failed verification's summary, the third-party module the code
    #: needs but the project has not installed, or None. Such a candidate is
    #: discarded without counting the attempt, and the run pauses for the user.
    missing_package: Callable[[str], str | None] | None = None
    build_cpus: int = 2
    build_memory_mb: int = 2048


class RepairStatus(StrEnum):
    DONE = "done"
    BLOCKED = "blocked"
    PAUSED = "paused"


@dataclass(frozen=True)
class RepairOutcome:
    status: RepairStatus
    task: TaskStatus
    commit: CommitId | None = None
    pause_reason: PauseReason | None = None


class DisputeDecision(StrEnum):
    """The user's ruling on a disputed test (FR-12)."""

    KEEP = "keep"
    CORRECT = "correct"
    DROP = "drop"


def pack_verifier(
    *,
    pack: StackPack,
    provider: SandboxProvider,
    run_id: RunId,
    wheels: Sequence[Path] = (),
    wheelhouse_dir: Path | None = None,
    stages: Sequence[CheckStage] = DEFAULT_STAGES,
    project_wheels: Sequence[Path] = (),
    browser: BrowserKit | None = None,
) -> TaskVerifier:
    """A `TaskVerifier` backed by `verify_commit` with every S3.3 check on.

    The task's protected tests, write-set, expected tests and ledger entries
    are always passed; tests the user dropped are deselected by full id.
    """

    def verify(
        *,
        commit: CommitId,
        files: Mapping[str, bytes],
        base_files: Mapping[str, bytes],
        task: RepairTask,
    ) -> VerificationVerdict:
        deselect = tuple(
            arg
            for t in task.dropped_tests
            for arg in ("--deselect", pytest_node_id(t, task.protected_files))
        )
        return verify_commit(
            pack=pack,
            provider=provider,
            commit_id=commit,
            files=files,
            run_id=run_id,
            criteria=task.criteria,
            criterion_tests=task.criterion_tests,
            wheels=wheels,
            wheelhouse_dir=wheelhouse_dir,
            extra_test_args=deselect,
            stages=stages,
            protected_files=task.protected_files,
            base_files=base_files,
            write_set=task.write_set,
            expected_tests=task.expected_tests,
            declared_provides=task.declared_provides,
            project_wheels=project_wheels,
            browser=browser,
        )

    return verify


def pytest_node_id(test_id: str, test_files: Mapping[str, bytes]) -> str:
    """A test id as pytest's `--deselect` needs it (`tests/x/test_a.py::Cls::test_b`).

    Expected and dropped ids are recorded in junit form (`tests.x.test_a::test_b`),
    which `--deselect` never matches, so a dropped test would still run. The
    protected test files say which dotted part is the path; ids already in node
    form pass through.
    """
    if ".py::" in test_id or "::" not in test_id:
        return test_id
    classname, name = test_id.split("::", 1)
    for path in sorted(test_files, key=len, reverse=True):
        if not path.endswith(".py"):
            continue
        module = path[:-3].replace("/", ".")
        if classname == module:
            return f"{path}::{name}"
        if classname.startswith(module + "."):
            classes = classname[len(module) + 1 :].replace(".", "::")
            return f"{path}::{classes}::{name}"
    return test_id


def pack_build_tools(
    pack: StackPack,
    wheels: Sequence[Path],
    project_wheels: Sequence[Path] = (),
    browser: BrowserKit | None = None,
) -> Callable[[Sandbox], None]:
    """A `prepare_build` hook: install the pack's tools, then the project's packages, offline.

    Raises `RuntimeError` if an install fails; that is an infrastructure fault,
    and the attempt restarts when `run_task` is called again.
    """
    wheel_paths = tuple(wheels)
    project_paths = tuple(project_wheels)

    def prepare(sandbox: Sandbox) -> None:
        if pack.tools_requirements_path is not None:
            deliver_tools(pack, wheel_paths, sandbox)
        if pack.toolchains:
            # B9: the worker uses the same Go toolchain as the verifier.
            try:
                chains = [(t, fetch_toolchain(t, toolchain_cache_dir())) for t in pack.toolchains]
                deliver_toolchains(chains, sandbox)
            except PackError as exc:
                raise RuntimeError(str(exc)) from exc
        res = sandbox.exec(Command(argv=pack.commands["install"], timeout_s=300))
        if not isinstance(res, Exited) or res.code != 0:
            raise RuntimeError(f"installing the pack's tools in the build sandbox failed: {res}")
        try:
            install_project_packages(pack, project_paths, sandbox)
            if pack.npm_tools_lock is not None:
                # B5b: the worker runs the same tsc and Biome as the verifier (B4a left
                # them out of the build sandbox, so a TypeScript worker could not).
                tools = fetch_npm_tools(pack.npm_tools_lock, npm_default_cache_dir())
                deliver_npm_tools(tools, sandbox, pack.npm_tools_guest_dir)
            if browser is not None:
                install_browser(pack, browser, sandbox)
        except PackError as exc:
            raise RuntimeError(str(exc)) from exc

    return prepare


# ---------------------------------------------------------------- failure facts


def summarize_verdict(
    verdict: VerificationVerdict, *, max_chars: int = FAILURE_FACTS_MAX_CHARS
) -> str:
    """ARK's own record of why a candidate failed, for the next session."""
    lines = [f"Verification {verdict.overall} for commit {verdict.commit_id}."]
    for st in verdict.stages:
        if st.status == "passed":
            continue
        lines.append(f"- {st.stage} failed (exit {st.exit_code}): {st.summary}".rstrip())
        tail = (st.stdout + ("\n" + st.stderr if st.stderr else "")).strip()
        if tail:
            lines.append(_indent(tail[-_STAGE_TAIL_CHARS:]))
    for crit in verdict.criteria:
        if crit.status != "passed":
            lines.append(f"- criterion not met: {crit.criterion}: {crit.detail}".rstrip())
    for finding in verdict.integrity_findings:
        lines.append(f"- integrity: {finding.format_short()}")
    return _clip(lines, max_chars)


def unified_diff(
    before: Mapping[str, bytes],
    after: Mapping[str, bytes],
    paths: Sequence[str],
    *,
    max_chars: int = DIFF_MAX_CHARS,
) -> str:
    """A unified diff of `paths`, for the failure review and the next attempt.

    `find-bugs` and `review-failure` read the change itself, not just its file
    names (ARK sessions have no git). Binary files are named, not shown.
    """
    chunks: list[str] = []
    for path in paths:
        old, new = before.get(path), after.get(path)
        if (old is not None and b"\0" in old[:8192]) or (new is not None and b"\0" in new[:8192]):
            chunks.append(f"Binary file {path} changed\n")
            continue
        chunks.extend(
            difflib.unified_diff(
                (old or b"").decode("utf-8", errors="replace").splitlines(keepends=True),
                (new or b"").decode("utf-8", errors="replace").splitlines(keepends=True),
                fromfile=f"a/{path}" if old is not None else "/dev/null",
                tofile=f"b/{path}" if new is not None else "/dev/null",
            )
        )
    text = "".join(line if line.endswith("\n") else line + "\n" for line in chunks)
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 40].rstrip() + "\n[... diff trimmed by ARK]\n"


def _indent(text: str) -> str:
    return "\n".join(f"    {line}" for line in text.splitlines())


def _clip(lines: Sequence[str], max_chars: int) -> str:
    text = "\n".join(lines)
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 40].rstrip() + "\n[... failure record trimmed by ARK]"


@dataclass(frozen=True)
class FailureFacts:
    attempt: int
    kind: str
    report: str
    last_failed_output: str
    changed_files: tuple[str, ...]
    diff: str = ""

    def render(self) -> str:
        parts = [f"Attempt {self.attempt} ({self.kind}) failed.", self.report.strip()]
        if self.last_failed_output.strip():
            parts.append(
                "Last failed command in that session:\n" + _indent(self.last_failed_output.strip())
            )
        if self.changed_files:
            parts.append("Files it changed: " + ", ".join(self.changed_files))
        if self.diff.strip():
            parts.append("Its diff against the starting tree:\n" + self.diff.rstrip())
        return "\n".join(parts)


# ---------------------------------------------------------------- events helpers


def _task_events(events: Sequence[Event], task_id: TaskId, kind: str) -> list[Event]:
    return [e for e in events if e.kind == kind and e.payload.get("task_id") == task_id]


def _str(payload: Mapping[str, str | int | bool | None], key: str) -> str:
    value = payload.get(key)
    return value if isinstance(value, str) else ""


def _int(payload: Mapping[str, str | int | bool | None], key: str) -> int:
    value = payload.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def last_failure(events: Sequence[Event], task_id: TaskId) -> FailureFacts | None:
    failed = _task_events(events, task_id, "attempt.failed")
    if not failed:
        return None
    p = failed[-1].payload
    changed = tuple(x for x in _str(p, "changed_files").split("\n") if x)
    return FailureFacts(
        attempt=_int(p, "attempt"),
        kind=_str(p, "kind"),
        report=_str(p, "report"),
        last_failed_output=_str(p, "last_failed_output"),
        changed_files=changed,
        diff=_str(p, "diff"),
    )


def first_attempt_results(events: Sequence[Event]) -> list[bool]:
    """Per task whose first attempt a worker or light worker made: did it pass?

    Input for `suggest_more_lead` (FR-54), read from the routing evidence log.
    """
    results: dict[str, bool] = {}
    for e in events:
        if e.kind not in ("attempt.failed", "task.done") or _int(e.payload, "attempt") != 1:
            continue
        if _str(e.payload, "route") not in (Route.LIGHT.value, Route.WORKER.value):
            continue
        results.setdefault(_str(e.payload, "task_id"), e.kind == "task.done")
    return list(results.values())


# ---------------------------------------------------------------- disputes


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def resolve_dispute(
    store: Store,
    run_id: RunId,
    task_id: TaskId,
    *,
    test: str,
    decision: DisputeDecision,
    note: str = "",
    corrected_files: Mapping[str, bytes] | None = None,
) -> None:
    """Record the user's ruling on a disputed test and resume the run (FR-12).

    KEEP: the test stays; the next attempt is told the user's note.
    CORRECT: the user supplies corrected test files; their hashes are recorded
    and `apply_dispute_rulings` refuses a task that does not carry them.
    DROP: the test is left out and its criteria are marked unverified.
    """
    record = store.load_run(run_id)
    if record.status.state is not RunState.PAUSED or (
        record.status.pause_reason is not PauseReason.DISPUTED_TEST
    ):
        raise ValueError("the run is not paused for a disputed test")
    disputes = _task_events(store.load_events(run_id), task_id, "test.disputed")
    if not any(_str(e.payload, "test") == test for e in disputes):
        raise ValueError(f"no dispute is recorded for test {test!r}")
    if (decision is DisputeDecision.CORRECT) != bool(corrected_files):
        raise ValueError("corrected_files are given with CORRECT and only with CORRECT")
    payload: dict[str, str | int | bool | None] = {
        "task_id": task_id,
        "test": test,
        "decision": decision.value,
        "note": note.strip(),
    }
    if corrected_files:
        payload["corrected"] = "\n".join(
            f"{path} {_sha256(data)}" for path, data in sorted(corrected_files.items())
        )
    events = [Event("test.dispute_resolved", payload)]
    if decision is DisputeDecision.DROP:
        events.append(Event("criterion.unverified", {"task_id": task_id, "test": test}))
    store.append(
        events,
        StateChange(
            run_id=run_id,
            run=apply_run(record.status, RunEvent.RESUME),
            expected_version=record.version,
        ),
    )


_TEST_NAME = re.compile(r"[\w/.\-]+\.py(?:::[\w\[\]\-.]+)+|[\w.]+::[\w\[\]\-.]+|\btest_\w+")


def ruled_test_names(text: str) -> list[str]:
    """The tests a ruling names: a model may name several in one dispute ("a and b")."""
    found = _TEST_NAME.findall(text)
    return found or [text]


def apply_dispute_rulings(task: RepairTask, events: Sequence[Event]) -> RepairTask:
    """Return `task` with the user's recorded rulings applied.

    Raises `ValueError` if a CORRECT ruling's files are not in
    `task.protected_files` with the recorded content.
    """
    dropped: list[str] = list(task.dropped_tests)
    kept: dict[str, str] = dict(task.kept_tests)
    for e in _task_events(events, task.task_id, "test.dispute_resolved"):
        test = _str(e.payload, "test")
        decision = _str(e.payload, "decision")
        if decision == DisputeDecision.DROP.value:
            # Record full test ids, so the verifier can deselect them exactly.
            names = ruled_test_names(test)
            ids = [
                t for t in task.expected_tests or () if any(_names_test(t, n) for n in names)
            ] or names
            dropped.extend(i for i in ids if i not in dropped)
        elif decision == DisputeDecision.KEEP.value:
            kept[test] = _str(e.payload, "note")
        elif decision == DisputeDecision.CORRECT.value:
            for line in _str(e.payload, "corrected").splitlines():
                path, _, digest = line.rpartition(" ")
                data = task.protected_files.get(path)
                if data is None or _sha256(data) != digest:
                    raise ValueError(f"the corrected test file {path!r} is not supplied")
    expected = task.expected_tests
    if expected is not None:
        expected = tuple(t for t in expected if not any(_names_test(t, d) for d in dropped))
    crit_tests = task.criterion_tests
    criteria = task.criteria
    if crit_tests is not None:
        crit_tests = {
            c: tuple(t for t in ts if not any(_names_test(t, d) for d in dropped))
            for c, ts in crit_tests.items()
        }
        # A criterion whose every test was dropped is unverified, not failed: it leaves
        # the list the verifier checks (the verifier fails a criterion with no tests).
        emptied = {c for c, ts in crit_tests.items() if not ts}
        criteria = tuple(c for c in criteria if c not in emptied)
    return replace(
        task,
        criteria=criteria,
        expected_tests=expected,
        criterion_tests=crit_tests,
        dropped_tests=tuple(dropped),
        kept_tests=tuple(sorted(kept.items())),
    )


def _names_test(test_id: str, name: str) -> bool:
    """`name` (as a model or user wrote it) names `test_id`.

    Exact id, or the id's last `::` part; never a bare substring.
    """
    return test_id == name or test_id.rsplit("::", 1)[-1] == name


def _criteria_for(task: RepairTask, test: str) -> list[str]:
    if task.criterion_tests is None:
        return []
    return [c for c, ts in task.criterion_tests.items() if any(_names_test(t, test) for t in ts)]


# ---------------------------------------------------------------- the loop


def run_task(deps: RepairDeps, run_id: RunId, task: RepairTask) -> RepairOutcome:
    """Drive `task` until it is done, blocked, or the run pauses."""
    deps.sandboxes.reap(run_id)  # recovery: a crashed attempt's sandbox is discarded
    while True:
        record = deps.store.load_run(run_id)
        status = record.tasks[task.task_id]
        reason = record.status.pause_reason
        if status.state is TaskState.DONE:
            return RepairOutcome(
                RepairStatus.DONE,
                status,
                commit=_done_commit(deps, run_id, task),
                pause_reason=reason,
            )
        if status.state is TaskState.BLOCKED:
            return RepairOutcome(RepairStatus.BLOCKED, status, pause_reason=reason)
        if record.status.state is RunState.PAUSED:
            # FR-57: a plan-limit pause ends by itself once the reset time passes.
            if reason is PauseReason.PLAN_LIMIT and auto_continue_if_ready(
                deps.store, run_id, clock=deps.clock
            ):
                continue
            return RepairOutcome(RepairStatus.PAUSED, status, pause_reason=reason)
        current = apply_dispute_rulings(task, deps.store.load_events(run_id))
        if status.state is TaskState.VERIFYING:
            _verify_staged(deps, run_id, current)
            continue
        if status.state is not TaskState.IMPLEMENTING:
            raise ValueError(f"run_task needs an implementing task, not {status.state.value}")
        decision = _record_routing(deps, run_id, current)
        plan = plan_attempt(decision.route, status.attempt_number, status.max_attempts)
        _run_attempt(deps, run_id, current, decision, plan)
        after = deps.store.load_run(run_id)
        if after.status.state is not RunState.PAUSED and after.tasks[task.task_id] == status:
            # Every attempt either changes the task or pauses the run; anything
            # else would repeat the same attempt for ever.
            raise RuntimeError(f"attempt {plan.number} of {task.task_id} made no progress")


def _done_commit(deps: RepairDeps, run_id: RunId, task: RepairTask) -> CommitId | None:
    done = _task_events(deps.store.load_events(run_id), task.task_id, "task.done")
    return CommitId(_str(done[-1].payload, "commit")) if done else None


def _append(deps: RepairDeps, run_id: RunId, events: Sequence[Event], **change: Any) -> None:
    record = deps.store.load_run(run_id)
    deps.store.append(events, StateChange(run_id=run_id, expected_version=record.version, **change))


def _record_routing(deps: RepairDeps, run_id: RunId, task: RepairTask) -> RoutingDecision:
    decision = route_task(task.routing)
    routed = _task_events(deps.store.load_events(run_id), task.task_id, "task.routed")
    if not routed or _str(routed[-1].payload, "route") != decision.route.value:
        _append(
            deps,
            run_id,
            [
                Event(
                    "task.routed",
                    {
                        "task_id": task.task_id,
                        "route": decision.route.value,
                        "reasons": "; ".join(decision.reasons),
                        "mark": task.routing.mark.value,
                    },
                )
            ],
        )
    return decision


def _attempt_id(task: RepairTask, number: int) -> AttemptId:
    return AttemptId(f"{task.task_id}-a{number}")


def _pause(deps: RepairDeps, run_id: RunId, reason: PauseReason, events: Sequence[Event]) -> None:
    record = deps.store.load_run(run_id)
    run = (
        None
        if record.status.state is RunState.PAUSED
        else apply_run(record.status, RunEvent.PAUSE, reason=reason)
    )
    deps.store.append(events, StateChange(run_id=run_id, run=run, expected_version=record.version))


def _evidence(
    task: RepairTask, plan: AttemptPlan, decision: RoutingDecision, deps: RepairDeps
) -> dict[str, str | int | bool | None]:
    cfg = role_config(plan.kind)
    return {
        "task_id": task.task_id,
        "attempt_id": _attempt_id(task, plan.number),
        "attempt": plan.number,
        "route": decision.route.value,
        "kind": plan.kind.value,
        "role": cfg.role.value,
        "model": deps.models.model_for(cfg.role),
        "effort": cfg.effort_for(final_attempt=plan.final),
    }


def _run_attempt(
    deps: RepairDeps,
    run_id: RunId,
    task: RepairTask,
    decision: RoutingDecision,
    plan: AttemptPlan,
) -> None:
    events = deps.store.load_events(run_id)
    facts = last_failure(events, task.task_id) if plan.gets_failure_facts else None
    instructions = ""
    if plan.review_first:
        review = _review_instructions(deps, run_id, task, plan, facts)
        if review is None:
            return  # the run paused; the attempt has not started
        instructions = review

    evidence = _evidence(task, plan, decision, deps)
    base = deps.repo.tip()
    _append(deps, run_id, [Event("attempt.started", {**evidence, "base": base})])

    sandbox = deps.sandboxes.create(
        SandboxSpec(
            image_digest=deps.image_digest,
            run_id=run_id,
            label=f"build-a{plan.number}",
            cpus=deps.build_cpus,
            memory_mb=deps.build_memory_mb,
        )
    )
    try:
        sandbox.set_network(Offline())
        sandbox.put(deps.repo.archive(base))
        if task.protected_files:
            sandbox.put(_tar(task.protected_files))
        if deps.prepare_build is not None:
            deps.prepare_build(sandbox)
        snapshot = build_snapshot(sandbox).render()
        prepared = _prepare_skills(
            deps,
            run_id,
            task,
            task.skills,
            str(evidence["attempt_id"]),
            lambda text: _attempt_prompt(task, plan, facts, instructions, snapshot, text),
        )
        spec = build_attempt_spec(
            plan,
            models=deps.models,
            prompt=prepared.prompt,
            max_turns=deps.max_turns,
            point_cap_micropoints=deps.limits.session_cap_micropoints,
            with_skills=bool(prepared.tools),
        )
        signals = SessionSignals()
        failed_runs: list[str] = []
        ruled = (*(t for t, _ in task.kept_tests), *task.dropped_tests)
        tools = (
            *_attempt_tools(
                build_working_tools(ToolContext(sandbox=sandbox, signals=signals)),
                failed_runs,
                ruled,
            ),
            *prepared.tools,
        )
        guarded = run_guarded_session(
            deps.store,
            None,
            sandbox,
            run_id,
            task.task_id,
            spec,
            deps.limits,
            tools=tools,
            runner_factory=deps.runner_factory,
            criteria=task.criteria,
            last_failure=facts.render() if facts else "",
            max_turns=deps.max_turns,
            clock=deps.clock,
        )
        last_failed = failed_runs[-1][-FAILURE_FACTS_MAX_CHARS:] if failed_runs else ""
        _record_loads(deps, run_id, task, str(evidence["attempt_id"]), prepared.loads)

        if _interrupted(guarded.state, guarded.limit_outcome):
            _append(deps, run_id, [Event("attempt.interrupted", evidence)])
            return  # limits paused the run (FR-34, FR-57); this attempt runs again
        if signals.disputes:
            _record_disputes(deps, run_id, task, evidence, signals.disputes)
            return
        if guarded.state is SessionRunState.LOOP_STOPPED:
            detail = guarded.stop_info.detail if guarded.stop_info else ""
            report = f"ARK stopped the session: it repeated an action with no change ({detail})."
            _fail(deps, run_id, task, evidence, report, last_failed, ())
            return
        try:
            tree = _drop_generated(
                validate_export(
                    sandbox.get(deps.include_patterns, deps.export_limits),
                    limits=deps.export_limits,
                )
            )
        except ExportRefused as exc:
            _fail(deps, run_id, task, evidence, f"ARK refused the export: {exc}", last_failed, ())
            return
    finally:
        sandbox.destroy()

    candidate = deps.repo.stage_candidate(tree, _attempt_id(task, plan.number))
    record = deps.store.load_run(run_id)
    deps.store.append(
        [
            Event(
                "candidate.staged",
                {**evidence, "commit": candidate, "base": base, "last_failed_output": last_failed},
            )
        ],
        StateChange(
            run_id=run_id,
            tasks={task.task_id: apply_task(record.tasks[task.task_id], TaskEvent.CANDIDATE_READY)},
            expected_version=record.version,
        ),
    )
    _verify_staged(deps, run_id, task)


def _interrupted(state: SessionRunState, outcome: object) -> bool:
    if state is SessionRunState.BLOCKED or isinstance(outcome, SessionBlocked):
        return True
    return isinstance(outcome, SessionCompleted) and not isinstance(
        outcome.result, Finished | Capped
    )


def _attempt_tools(
    base: Sequence[ToolDef], failed_runs: list[str], ruled: Sequence[str]
) -> tuple[ToolDef, ...]:
    """Record failed `run` output (ADR-020 escalation) and refuse re-disputes."""

    def already_ruled(name: str) -> bool:
        return any(r == name or _names_test(r, name) for r in ruled)

    def wrap(td: ToolDef) -> ToolDef:
        def handler(args: Mapping[str, Any]) -> ToolResult:
            if td.name == "dispute_test" and already_ruled(str(args.get("test_name", "")).strip()):
                return ToolResult(False, "the user has already ruled on this test; it stands")
            res = td.call(args)
            if td.name == "run" and not res.ok:
                failed_runs.append(res.text)
            return res

        return ToolDef(td.name, td.description, td.input_schema, handler)

    return tuple(wrap(td) for td in base)


def _record_disputes(
    deps: RepairDeps,
    run_id: RunId,
    task: RepairTask,
    evidence: Mapping[str, str | int | bool | None],
    disputes: Sequence[tuple[str, str]],
) -> None:
    events = [
        Event(
            "test.disputed",
            {
                **evidence,
                "test": test,
                "reason": reason,
                "criteria": "\n".join(_criteria_for(task, test)) or None,
            },
        )
        for test, reason in disputes
    ]
    _pause(deps, run_id, PauseReason.DISPUTED_TEST, events)


def _fail(
    deps: RepairDeps,
    run_id: RunId,
    task: RepairTask,
    evidence: Mapping[str, str | int | bool | None],
    report: str,
    last_failed: str,
    changed: Sequence[str],
    diff: str = "",
) -> None:
    record = deps.store.load_run(run_id)
    next_task = apply_task(record.tasks[task.task_id], TaskEvent.ATTEMPT_FAILED)
    events = [
        Event(
            "attempt.failed",
            {
                **evidence,
                "report": report,
                "last_failed_output": last_failed,
                "changed_files": "\n".join(changed),
                "diff": diff or None,
            },
        )
    ]
    run = None
    if next_task.state is TaskState.BLOCKED:
        events.append(
            Event("task.blocked", {"task_id": task.task_id, "attempts": next_task.attempts_used})
        )
        if record.status.state is not RunState.PAUSED:
            run = apply_run(record.status, RunEvent.PAUSE, reason=PauseReason.BLOCKED_TASK)
    deps.store.append(
        events,
        StateChange(
            run_id=run_id, run=run, tasks={task.task_id: next_task}, expected_version=record.version
        ),
    )


def _verify_staged(deps: RepairDeps, run_id: RunId, task: RepairTask) -> None:
    staged = _task_events(deps.store.load_events(run_id), task.task_id, "candidate.staged")
    if not staged:
        raise ValueError(f"task {task.task_id} is verifying but no candidate is recorded")
    p = staged[-1].payload
    evidence = {
        k: p[k]
        for k in ("task_id", "attempt_id", "attempt", "route", "kind", "role", "model", "effort")
        if k in p
    }
    candidate = CommitId(_str(p, "commit"))
    base = CommitId(_str(p, "base"))
    events = deps.store.load_events(run_id)
    verified = any(
        _str(e.payload, "commit") == candidate
        for e in _task_events(events, task.task_id, "candidate.verified")
    )
    if not verified:  # a crash after `candidate.verified` must not verify (or charge) again
        files = _untar(deps.repo.archive(candidate))
        # The attempt started from the base commit plus the protected tests, so that
        # is the tree the write-set check and the changed-file list compare with.
        base_files = {**_untar(deps.repo.archive(base)), **task.protected_files}
        verdict = deps.verifier(commit=candidate, files=files, base_files=base_files, task=task)

        if verdict.overall == "infra_error" or verdict.infra_error is not None:
            record = deps.store.load_run(run_id)
            run = (
                None
                if record.status.state is RunState.PAUSED
                else apply_run(record.status, RunEvent.PAUSE, reason=PauseReason.INFRASTRUCTURE)
            )
            deps.store.append(
                [
                    Event(
                        "attempt.infrastructure_failed",
                        {**evidence, "detail": verdict.infra_error or ""},
                    )
                ],
                StateChange(
                    run_id=run_id,
                    run=run,
                    tasks={
                        task.task_id: apply_task(
                            record.tasks[task.task_id], TaskEvent.INFRASTRUCTURE_FAILED
                        )
                    },
                    expected_version=record.version,
                ),
            )
            return

        if verdict.overall != "passed":
            summary = summarize_verdict(verdict)
            module = deps.missing_package(summary) if deps.missing_package else None
            if module:
                _request_package(deps, run_id, task, evidence, module)
                return
            changed = sorted(
                path
                for path in set(files) | set(base_files)
                if files.get(path) != base_files.get(path)
            )
            _fail(
                deps,
                run_id,
                task,
                evidence,
                summarize_verdict(verdict),
                _str(p, "last_failed_output"),
                changed,
                unified_diff(base_files, files, changed),
            )
            return
        _append(deps, run_id, [Event("candidate.verified", {**evidence, "commit": candidate})])

    _accept(deps, run_id, task, evidence, candidate, base)


def _request_package(
    deps: RepairDeps,
    run_id: RunId,
    task: RepairTask,
    evidence: Mapping[str, str | int | bool | None],
    module: str,
) -> None:
    """The code needs a package the project lacks: no attempt is used; the user decides."""
    record = deps.store.load_run(run_id)
    run = (
        None
        if record.status.state is RunState.PAUSED
        else apply_run(record.status, RunEvent.PAUSE, reason=PauseReason.PACKAGE_REQUEST)
    )
    deps.store.append(
        [Event("package.requested", {**evidence, "module": module})],
        StateChange(
            run_id=run_id,
            run=run,
            tasks={
                task.task_id: apply_task(record.tasks[task.task_id], TaskEvent.CANDIDATE_DISCARDED)
            },
            expected_version=record.version,
        ),
    )


def _accept(
    deps: RepairDeps,
    run_id: RunId,
    task: RepairTask,
    evidence: Mapping[str, str | int | bool | None],
    candidate: CommitId,
    base: CommitId,
) -> None:
    """Move the branch to a verified candidate, then record the task done.

    `ProjectRepo.accept` is idempotent: after a crash between the two, the next
    call finds the branch at the candidate and only finishes the folder sync.
    If the branch moved under the candidate
    (the user committed meanwhile), the user's work stays: the candidate is
    discarded, the run pauses for the user, and the attempt is redone from the
    new tip without counting.
    """
    try:
        deps.repo.accept(candidate, base)
    except StaleState as exc:
        record = deps.store.load_run(run_id)
        run = (
            None
            if record.status.state is RunState.PAUSED
            else apply_run(record.status, RunEvent.PAUSE, reason=PauseReason.USER)
        )
        deps.store.append(
            [Event("candidate.discarded", {**evidence, "commit": candidate, "reason": str(exc)})],
            StateChange(
                run_id=run_id,
                run=run,
                tasks={
                    task.task_id: apply_task(
                        record.tasks[task.task_id], TaskEvent.CANDIDATE_DISCARDED
                    )
                },
                expected_version=record.version,
            ),
        )
        return
    record = deps.store.load_run(run_id)
    deps.store.append(
        [Event("task.done", {**evidence, "commit": candidate})],
        StateChange(
            run_id=run_id,
            tasks={task.task_id: apply_task(record.tasks[task.task_id], TaskEvent.VERIFIED)},
            expected_version=record.version,
        ),
    )


# ---------------------------------------------------------------- failure review


def _review_instructions(
    deps: RepairDeps,
    run_id: RunId,
    task: RepairTask,
    plan: AttemptPlan,
    facts: FailureFacts | None,
) -> str | None:
    """The lead's revised instructions for `plan`, reusing a stored review.

    Returns None when the run paused before the review finished.
    """
    attempt_id = _attempt_id(task, plan.number)
    stored = [
        e
        for e in _task_events(deps.store.load_events(run_id), task.task_id, "review.instructions")
        if _str(e.payload, "attempt_id") == attempt_id
    ]
    if stored:
        return _str(stored[-1].payload, "text")

    submitted: list[str] = []

    def submit(args: Mapping[str, Any]) -> ToolResult:
        text = str(args.get("summary", "")).strip()
        if not text:
            return ToolResult(False, "summary must be non-empty instructions")
        submitted.append(text)
        return ToolResult(True, "instructions recorded")

    submit_tool = ToolDef(
        "submit",
        "Submit the revised instructions for the worker's next attempt.",
        {"type": "object", "properties": {"summary": {"type": "string"}}, "required": ["summary"]},
        submit,
    )
    texts: list[str] = []
    prepared = _prepare_skills(
        deps,
        run_id,
        task,
        task.review_skills,
        attempt_id + "-review",
        lambda skills_text: build_session_prompt(
            PromptParts(
                system_rules=_REVIEW_RULES,
                tools_summary="submit",
                pack_guidance=task.pack_guidance,
                skills_summary=skills_text,
                task_brief=_task_section(task) + "\n\n" + (facts.render() if facts else ""),
                design_and_ledger=task.design_and_ledger,
                snapshot_text="",
                conversation="",
            )
        ),
    )
    spec = build_session_spec(
        SessionKind.FAILURE_REVIEW,
        models=deps.models,
        prompt=prepared.prompt,
        max_turns=deps.review_max_turns,
        point_cap_micropoints=deps.limits.session_cap_micropoints,
        with_skills=bool(prepared.tools),
    )
    outcome = run_limited_session(
        deps.store,
        deps.runner_factory((submit_tool, *prepared.tools)),
        run_id,
        task.task_id,
        spec,
        deps.limits,
        clock=deps.clock,
        on_event=lambda ev: texts.append(ev.data.get("text", "")) if ev.kind == "text" else None,
    )
    _record_loads(deps, run_id, task, attempt_id + "-review", prepared.loads)
    if _interrupted(SessionRunState.COMPLETED, outcome):
        return None
    text = (
        submitted[-1] if submitted else next((t.strip() for t in reversed(texts) if t.strip()), "")
    )
    _append(
        deps,
        run_id,
        [
            Event(
                "review.instructions",
                {
                    "task_id": task.task_id,
                    "attempt_id": attempt_id,
                    "model": spec.model,
                    "text": text,
                },
            )
        ],
    )
    return text


# ---------------------------------------------------------------- skills


@dataclass(frozen=True)
class _PreparedSkills:
    prompt: str
    tools: tuple[ToolDef, ...]
    loads: SkillLoads


def _prepare_skills(
    deps: RepairDeps,
    run_id: RunId,
    task: RepairTask,
    assignment: SkillAssignment,
    attempt_id: str,
    build_prompt: Callable[[str], str],
) -> _PreparedSkills:
    """Load assigned skills, render them, and keep the prompt under its cap.

    Records `skill.assigned` with what the session actually got: altered or
    unapproved skills are left out and named (SEC-21). If full skills would
    push the prompt past `PROMPT_TOKEN_CAP`, they all become on-demand.
    """
    loads = SkillLoads()
    if not assignment.names or deps.skill_library is None:
        return _PreparedSkills(build_prompt(""), (), loads)
    assembled = session_skills(deps.skill_library, assignment)
    skills = assembled.skills
    prompt = build_prompt(render_skills_section(skills))
    demoted = False
    if estimate_tokens(prompt) > PROMPT_TOKEN_CAP and any(s.full for s in skills):
        skills = demote_to_on_demand(skills)
        prompt = build_prompt(render_skills_section(skills))
        demoted = True
    _append(
        deps,
        run_id,
        [
            Event(
                "skill.assigned",
                {
                    "task_id": task.task_id,
                    "attempt_id": attempt_id,
                    "skills": ",".join(s.name for s in skills),
                    "full": ",".join(s.name for s in skills if s.full),
                    "refused": ",".join(assembled.refused) or None,
                    "prompt_tokens": estimate_tokens(prompt),
                    "demoted": demoted,
                },
            )
        ],
    )
    tools = build_skill_tools(skills, loads) if skills else ()
    return _PreparedSkills(prompt, tuple(tools), loads)


def _record_loads(
    deps: RepairDeps, run_id: RunId, task: RepairTask, attempt_id: str, loads: SkillLoads
) -> None:
    if not loads.loaded and not loads.files_read:
        return
    _append(
        deps,
        run_id,
        [
            Event(
                "skill.loaded",
                {
                    "task_id": task.task_id,
                    "attempt_id": attempt_id,
                    "skills": ",".join(dict.fromkeys(loads.loaded)),
                    "files": ",".join(f"{n}/{p}" for n, p in loads.files_read) or None,
                },
            )
        ],
    )


# ---------------------------------------------------------------- prompts


def _task_section(task: RepairTask) -> str:
    parts = [f"Goal:\n{task.goal.strip()}"]
    if task.criteria:
        parts.append("Acceptance criteria:\n" + "\n".join(f"- {c}" for c in task.criteria))
    parts.append(
        "Write-set (the only files you may change):\n" + "\n".join(f"- {p}" for p in task.write_set)
    )
    if task.protected_files:
        parts.append(
            "Protected test files (read, never change):\n"
            + "\n".join(f"- {p}" for p in sorted(task.protected_files))
        )
    return "\n\n".join(parts)


def _attempt_prompt(
    task: RepairTask,
    plan: AttemptPlan,
    facts: FailureFacts | None,
    instructions: str,
    snapshot: str,
    skills_text: str = "",
) -> str:
    brief = [_task_section(task)]
    if instructions.strip():
        brief.append("The lead's instructions after the last failure:\n" + instructions.strip())
    if facts is not None:
        brief.append("ARK's record of the last failure:\n" + facts.render())
    if task.kept_tests:
        brief.append(
            "The user kept these disputed tests; make them pass:\n"
            + "\n".join(f"- {t}: {note or 'no note'}" for t, note in task.kept_tests)
        )
    if task.dropped_tests:
        brief.append(
            "The user dropped these tests; ARK will not run them:\n"
            + "\n".join(f"- {t}" for t in task.dropped_tests)
        )
    cfg = role_config(plan.kind)
    return build_session_prompt(
        PromptParts(
            system_rules=_ATTEMPT_RULES,
            tools_summary=", ".join(cfg.tools),
            pack_guidance=task.pack_guidance,
            skills_summary=skills_text,
            task_brief="\n\n".join(brief),
            design_and_ledger=task.design_and_ledger,
            snapshot_text=snapshot,
            conversation="",
            terse_output=cfg.terse_output,
        )
    )


# ---------------------------------------------------------------- archives

#: Folders the tools write while a model works (caches, ARK's saved tool
#: output). They are never part of the candidate, or every task would fail
#: the write-set check. Real source folders such as `build` are kept.
GENERATED_DIRS: frozenset[str] = frozenset(
    {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", "node_modules", SAVED_OUTPUT_DIR}
)
_GENERATED_SUFFIXES = (".pyc", ".pyo")


def _drop_generated(tree: ValidatedTree) -> ValidatedTree:
    return without_generated(tree, dirs=GENERATED_DIRS, suffixes=_GENERATED_SUFFIXES)


def _tar(files: Mapping[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for path, data in sorted(files.items()):
            info = tarfile.TarInfo(name=path)
            info.size = len(data)
            info.mode = 0o644
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _untar(archive: bytes) -> dict[str, bytes]:
    out: dict[str, bytes] = {}
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:*") as tf:
        for member in tf.getmembers():
            if not member.isfile():
                continue
            fh = tf.extractfile(member)
            if fh is not None:
                out[member.name.removeprefix("./")] = fh.read()
    return out


__all__ = [
    "FAILURE_FACTS_MAX_CHARS",
    "DisputeDecision",
    "FailureFacts",
    "RepairDeps",
    "RepairOutcome",
    "RepairStatus",
    "RepairTask",
    "TaskVerifier",
    "apply_dispute_rulings",
    "first_attempt_results",
    "last_failure",
    "pack_build_tools",
    "pack_verifier",
    "resolve_dispute",
    "ruled_test_names",
    "run_task",
    "summarize_verdict",
    "unified_diff",
]
