"""Walking skeleton orchestration in `app` (S1.6, ARCHITECTURE §3, §5, §6)."""

from __future__ import annotations

import io
import tarfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from ark.app.export_validator import validate_export
from ark.domain.errors import StaleState
from ark.domain.ids import AttemptId, CommitId, ProjectId, RefName, RunId, StateVersion, TaskId
from ark.domain.ports import ProjectRepo, SandboxProvider, Store
from ark.domain.recovery import RecoveryAction, RecoveryActionKind, RecoveryFacts, decide_recovery
from ark.domain.run import PauseReason, RunEvent, RunState, RunStatus, is_final
from ark.domain.run import apply as apply_run
from ark.domain.task import TaskEvent, TaskState, TaskStatus
from ark.domain.task import apply as apply_task
from ark.domain.values import (
    Command,
    Event,
    Exited,
    ExportLimits,
    HealthReport,
    InfrastructureError,
    Offline,
    RepoInspection,
    RunRecord,
    SandboxSpec,
    StateChange,
)


class UserResolution(StrEnum):
    """User choice when `PAUSE_FOR_USER_EDITS` is resolved on resume."""

    KEEP = "keep"
    SET_ASIDE = "set_aside"


@dataclass(frozen=True)
class ScriptedAgent:
    """Deterministic stand-in for a coding agent session in the walking skeleton."""

    build_files: Mapping[str, bytes]
    verify_argv: tuple[str, ...] = ("true",)
    include_patterns: tuple[str, ...] = ("**",)
    image_digest: str = "sha256:" + "0" * 64
    export_limits: ExportLimits = field(default_factory=ExportLimits)


@dataclass(frozen=True)
class StatusView:
    """Read-only status view returned by `status()`."""

    run_id: RunId
    project_id: ProjectId
    run_status: RunStatus
    tasks: Mapping[TaskId, TaskStatus]
    version: StateVersion
    inspection: RepoInspection | None
    recovery: RecoveryAction


@dataclass
class AppContext:
    """Injected ports and project path for `app` commands and queries."""

    store: Store
    sandboxes: SandboxProvider
    repo: ProjectRepo
    project_dir: Path
    fault: Callable[[str], None] | None = None

    def hit(self, point: str) -> None:
        if self.fault is not None:
            self.fault(point)


def _tar_bytes(files: Mapping[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for rel, data in sorted(files.items()):
            info = tarfile.TarInfo(name=rel)
            info.size = len(data)
            info.mode = 0o644
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def check_health(sandboxes: SandboxProvider) -> HealthReport:
    """Query sandbox provider self-test (SEC-10)."""
    return sandboxes.self_test()


def require_healthy(sandboxes: SandboxProvider) -> HealthReport:
    """Fail closed if `SandboxProvider.self_test()` is not healthy (SEC-10)."""
    report = sandboxes.self_test()
    if not report.ok:
        failed = ", ".join(c.name for c in report.checks if not c.ok) or "unknown"
        raise RuntimeError(f"sandbox self_test failed closed: {failed}")
    return report


def cleanup(sandboxes: SandboxProvider, run_id: RunId) -> list[str]:
    """Reap leftover sandboxes for `run_id` and verify none remain."""
    reaped = sandboxes.reap(run_id)
    remaining = sandboxes.reap(run_id)
    if remaining:
        raise RuntimeError(f"sandboxes remained after cleanup for {run_id}: {remaining}")
    return reaped


def build_recovery_facts(
    events: Sequence[Event],
    *,
    project_dir_exists: bool,
    inspection: RepoInspection | None,
) -> RecoveryFacts:
    """Derive `RecoveryFacts` from stored events and current Git inspection."""
    attempt_in_progress: AttemptId | None = None
    session_started_without_result = False
    candidate_commit: CommitId | None = None
    candidate_verified = False
    task_done_recorded = False

    for ev in events:
        if ev.kind == "attempt.started":
            raw_att = ev.payload.get("attempt_id")
            attempt_in_progress = AttemptId(str(raw_att)) if raw_att is not None else None
            session_started_without_result = False
            candidate_commit = None
            candidate_verified = False
            task_done_recorded = False
        elif ev.kind == "session.started":
            session_started_without_result = True
        elif ev.kind in ("session.finished", "session.charged_full_cap"):
            session_started_without_result = False
        elif ev.kind in (
            "attempt.failed",
            "attempt.infrastructure_failed",
            "attempt.restarted",
            "user_edits.kept",
            "user_edits.set_aside",
        ):
            session_started_without_result = False
            attempt_in_progress = None
            candidate_commit = None
            candidate_verified = False
        elif ev.kind == "candidate.staged":
            session_started_without_result = False
            raw_cid = ev.payload.get("commit")
            candidate_commit = CommitId(str(raw_cid)) if raw_cid is not None else None
            candidate_verified = False
        elif ev.kind == "candidate.verified":
            candidate_verified = True
        elif ev.kind == "task.done":
            task_done_recorded = True
            attempt_in_progress = None

    return RecoveryFacts(
        project_dir_exists=project_dir_exists,
        inspection=inspection,
        attempt_in_progress=attempt_in_progress,
        session_started_without_result=session_started_without_result,
        candidate_commit=candidate_commit,
        candidate_verified=candidate_verified,
        task_done_recorded=task_done_recorded,
    )


def _last_known_tip(events: Sequence[Event]) -> CommitId | None:
    tip: CommitId | None = None
    for ev in events:
        if ev.kind in (
            "run.started",
            "task.done",
            "run.rolled_back",
            "user_edits.kept",
            "user_edits.set_aside",
        ):
            raw = ev.payload.get("tip") or ev.payload.get("commit") or ev.payload.get("to")
            if raw is not None:
                tip = CommitId(str(raw))
    return tip


def _active_task_id(record: RunRecord) -> TaskId:
    for tid, st in record.tasks.items():
        if st.state is not TaskState.DONE and st.state is not TaskState.SKIPPED:
            return tid
    return next(iter(record.tasks))


def _latest_candidate_and_attempt(
    events: Sequence[Event],
) -> tuple[CommitId | None, AttemptId | None]:
    cid: CommitId | None = None
    aid: AttemptId | None = None
    for ev in events:
        if ev.kind == "attempt.started":
            raw_aid = ev.payload.get("attempt_id")
            aid = AttemptId(str(raw_aid)) if raw_aid is not None else None
            cid = None
        elif ev.kind == "candidate.staged":
            raw_cid = ev.payload.get("commit")
            cid = CommitId(str(raw_cid)) if raw_cid is not None else None
    return cid, aid


def status(ctx: AppContext, run_id: RunId, *, known_tip: CommitId | None = None) -> StatusView:
    """Inspect current run, Git working tree, and §6.1 recovery action."""
    record = ctx.store.load_run(run_id)
    events = ctx.store.load_events(run_id)
    dir_exists = ctx.project_dir.is_dir()
    eff_tip = known_tip if known_tip is not None else _last_known_tip(events)
    pre_facts = build_recovery_facts(events, project_dir_exists=dir_exists, inspection=None)
    insp: RepoInspection | None = None
    if dir_exists:
        insp = ctx.repo.inspect(known_tip=eff_tip)
        # If accept moved the branch to the verified candidate before task.done was written,
        # insp.tip == candidate_commit is ARK's own pending accept, not an unknown user commit.
        if (
            known_tip is None
            and insp.unknown_commits
            and pre_facts.candidate_verified
            and not pre_facts.task_done_recorded
            and pre_facts.candidate_commit is not None
            and insp.tip == pre_facts.candidate_commit
        ):
            insp = ctx.repo.inspect(known_tip=pre_facts.candidate_commit)
    facts = build_recovery_facts(events, project_dir_exists=dir_exists, inspection=insp)
    recovery = decide_recovery(facts)
    return StatusView(
        run_id=record.run_id,
        project_id=record.project_id,
        run_status=record.status,
        tasks=record.tasks,
        version=record.version,
        inspection=insp,
        recovery=recovery,
    )


def register_project(store: Store, project_id: ProjectId, name: str, path: Path) -> None:
    """Register a project in the store."""
    store.add_project(project_id, name, str(path))


def start_scripted_run(
    ctx: AppContext,
    project_id: ProjectId,
    run_id: RunId,
    task_id: TaskId,
    script: ScriptedAgent,
) -> RunRecord:
    """Create a run at BUILD with one task and drive it through the scripted loop."""
    require_healthy(ctx.sandboxes)
    initial_tip = ctx.repo.tip()
    run_st = RunStatus(RunState.BUILD)
    task_st = TaskStatus(TaskState.IMPLEMENTING)
    ctx.store.add_run(
        run_id,
        project_id,
        run_st,
        {task_id: task_st},
        [Event("run.started", {"task_id": task_id, "tip": initial_tip})],
    )
    return _run_attempt(ctx, run_id, task_id, script)


def _verify_in_clean_sandbox(
    ctx: AppContext,
    run_id: RunId,
    commit: CommitId,
    script: ScriptedAgent,
) -> tuple[bool, str, bool]:
    """Run `script.verify_argv` in an offline clean sandbox.

    Returns `(passed, detail, infrastructure_failed)`.
    """
    verify_sb = ctx.sandboxes.create(
        SandboxSpec(image_digest=script.image_digest, run_id=run_id, label="verify")
    )
    try:
        verify_sb.set_network(Offline())
        verify_sb.put(ctx.repo.archive(commit))
        ctx.hit("after_verify_created")
        res = verify_sb.exec(Command(argv=script.verify_argv))
        ctx.hit("after_verify_exec")
    finally:
        verify_sb.destroy()

    if isinstance(res, InfrastructureError):
        return False, res.message, True
    if not isinstance(res, Exited):
        return False, f"limit hit: {res.limit}", False
    if res.code != 0:
        return False, f"exit code {res.code}: {res.stderr}".strip(), False
    return True, res.stdout.strip(), False


def _complete_run_state(status_now: RunStatus) -> RunStatus:
    st = status_now
    if st.state is RunState.PAUSED:
        st = apply_run(st, RunEvent.RESUME)
    if st.state is RunState.BUILD:
        st = apply_run(st, RunEvent.ALL_TASKS_FINISHED)
    if st.state is RunState.ACCEPTANCE:
        st = apply_run(st, RunEvent.ACCEPTANCE_FINISHED)
    if st.state is RunState.HANDOVER:
        st = apply_run(st, RunEvent.HANDOVER_COMPLETE)
    return st


def _record_task_done_and_complete(
    ctx: AppContext,
    record: RunRecord,
    task_id: TaskId,
    commit: CommitId,
) -> RunRecord:
    cur_task = record.tasks[task_id]
    next_task = (
        cur_task if cur_task.state is TaskState.DONE else apply_task(cur_task, TaskEvent.VERIFIED)
    )
    if record.status.state is RunState.PAUSED:
        # User paused mid-step (FR-17): record task.done and remain PAUSED until resumed.
        ctx.store.append(
            [Event("task.done", {"task_id": task_id, "commit": commit})],
            StateChange(
                run_id=record.run_id,
                tasks={task_id: next_task},
                expected_version=record.version,
            ),
        )
        ctx.hit("after_task_done")
        cleanup(ctx.sandboxes, record.run_id)
        ctx.hit("after_cleanup")
        return ctx.store.load_run(record.run_id)

    next_run = _complete_run_state(record.status)
    ctx.store.append(
        [
            Event("task.done", {"task_id": task_id, "commit": commit}),
            Event("run.completed", {"tip": commit}),
        ],
        StateChange(
            run_id=record.run_id,
            run=next_run,
            tasks={task_id: next_task},
            expected_version=record.version,
        ),
    )
    ctx.hit("after_task_done")
    cleanup(ctx.sandboxes, record.run_id)
    ctx.hit("after_cleanup")
    return ctx.store.load_run(record.run_id)


def _verify_and_accept(
    ctx: AppContext,
    run_id: RunId,
    task_id: TaskId,
    attempt_id: AttemptId,
    cand: CommitId,
    expected_tip: CommitId,
    script: ScriptedAgent,
) -> RunRecord:
    passed, detail, infra_failed = _verify_in_clean_sandbox(ctx, run_id, cand, script)
    record = ctx.store.load_run(run_id)
    cur_task = record.tasks[task_id]

    if infra_failed:
        next_task = apply_task(cur_task, TaskEvent.INFRASTRUCTURE_FAILED)
        next_run = (
            record.status
            if record.status.state is RunState.PAUSED
            else apply_run(record.status, RunEvent.PAUSE, reason=PauseReason.INFRASTRUCTURE)
        )
        ctx.store.append(
            [Event("attempt.infrastructure_failed", {"attempt_id": attempt_id, "detail": detail})],
            StateChange(
                run_id=run_id,
                run=next_run,
                tasks={task_id: next_task},
                expected_version=record.version,
            ),
        )
        cleanup(ctx.sandboxes, run_id)
        return ctx.store.load_run(run_id)

    if not passed:
        next_task = apply_task(cur_task, TaskEvent.ATTEMPT_FAILED)
        next_run = (
            apply_run(record.status, RunEvent.PAUSE, reason=PauseReason.BLOCKED_TASK)
            if next_task.state is TaskState.BLOCKED and record.status.state is not RunState.PAUSED
            else record.status
        )
        ctx.store.append(
            [Event("attempt.failed", {"attempt_id": attempt_id, "detail": detail})],
            StateChange(
                run_id=run_id,
                run=next_run,
                tasks={task_id: next_task},
                expected_version=record.version,
            ),
        )
        cleanup(ctx.sandboxes, run_id)
        return ctx.store.load_run(run_id)

    ctx.store.append(
        [
            Event(
                "candidate.verified",
                {"task_id": task_id, "attempt_id": attempt_id, "commit": cand},
            )
        ],
        StateChange(run_id=run_id, expected_version=record.version),
    )
    ctx.hit("after_verified_recorded")

    ctx.repo.accept(cand, expected_tip)
    ctx.hit("after_accept")

    updated = ctx.store.load_run(run_id)
    return _record_task_done_and_complete(ctx, updated, task_id, cand)


def _run_attempt(
    ctx: AppContext,
    run_id: RunId,
    task_id: TaskId,
    script: ScriptedAgent,
) -> RunRecord:
    ctx.sandboxes.reap(run_id)
    record = ctx.store.load_run(run_id)
    cur_task = record.tasks[task_id]
    if cur_task.state is TaskState.PENDING:
        cur_task = apply_task(cur_task, TaskEvent.START)
        cur_task = apply_task(cur_task, TaskEvent.TESTS_RECORDED)
    attempt_id = AttemptId(f"{task_id}-a{cur_task.attempt_number}")
    expected_tip = ctx.repo.tip()

    ctx.store.append(
        [
            Event("attempt.started", {"task_id": task_id, "attempt_id": attempt_id}),
            Event("session.started", {"task_id": task_id, "attempt_id": attempt_id}),
        ],
        StateChange(
            run_id=run_id,
            tasks={task_id: cur_task},
            expected_version=record.version,
        ),
    )
    ctx.hit("after_session_started")

    build_sb = ctx.sandboxes.create(
        SandboxSpec(image_digest=script.image_digest, run_id=run_id, label="build")
    )
    try:
        build_sb.set_network(Offline())
        build_sb.put(ctx.repo.archive(expected_tip))
        build_sb.put(_tar_bytes(script.build_files))
        archive = build_sb.get(script.include_patterns, script.export_limits)
    finally:
        build_sb.destroy()
    ctx.hit("after_build_get")

    tree = validate_export(archive, limits=script.export_limits)
    cand = ctx.repo.stage_candidate(tree, attempt_id)
    ctx.hit("after_stage_candidate")

    record = ctx.store.load_run(run_id)
    next_task = apply_task(record.tasks[task_id], TaskEvent.CANDIDATE_READY)
    ctx.store.append(
        [
            Event("session.finished", {"task_id": task_id, "attempt_id": attempt_id}),
            Event(
                "candidate.staged",
                {"task_id": task_id, "attempt_id": attempt_id, "commit": cand},
            ),
        ],
        StateChange(
            run_id=run_id,
            tasks={task_id: next_task},
            expected_version=record.version,
        ),
    )
    ctx.hit("after_candidate_recorded")

    return _verify_and_accept(ctx, run_id, task_id, attempt_id, cand, expected_tip, script)


def _pause_if_needed(
    ctx: AppContext,
    record: RunRecord,
    reason: PauseReason,
    event: Event,
) -> RunRecord:
    if record.status.state is RunState.PAUSED:
        ctx.store.append(
            [event],
            StateChange(run_id=record.run_id, expected_version=record.version),
        )
        return ctx.store.load_run(record.run_id)
    paused = apply_run(record.status, RunEvent.PAUSE, reason=reason)
    ctx.store.append(
        [event],
        StateChange(run_id=record.run_id, run=paused, expected_version=record.version),
    )
    return ctx.store.load_run(record.run_id)


def resume(
    ctx: AppContext,
    run_id: RunId,
    script: ScriptedAgent,
    *,
    user_choice: UserResolution | None = None,
    author_name: str = "User",
    author_email: str = "user@local",
) -> RunRecord:
    """Reconcile Git/store state per ARCHITECTURE §6.1 and continue the run."""
    ctx.sandboxes.reap(run_id)
    st = status(ctx, run_id)
    record = ctx.store.load_run(run_id)

    if is_final(record.status.state):
        if st.recovery.needs_worktree_sync:
            ctx.repo.finish_worktree_sync()
        cleanup(ctx.sandboxes, run_id)
        return record

    action = st.recovery
    events = ctx.store.load_events(run_id)
    task_id = _active_task_id(record)
    cand, attempt_id = _latest_candidate_and_attempt(events)
    last_tip = _last_known_tip(events)

    if action.kind is RecoveryActionKind.MARK_PROJECT_MISSING:
        return _pause_if_needed(
            ctx,
            record,
            PauseReason.INFRASTRUCTURE,
            Event("project.missing", {"reason": action.reason}),
        )

    if action.kind is RecoveryActionKind.PAUSE_FOR_USER_EDITS:
        if user_choice is None:
            return _pause_if_needed(
                ctx,
                record,
                PauseReason.USER,
                Event("recovery.paused_for_user_edits", {"reason": action.reason}),
            )
        if user_choice is UserResolution.KEEP:
            kept_cid = ctx.repo.keep(author_name, author_email)
            passed, detail, _ = _verify_in_clean_sandbox(ctx, run_id, kept_cid, script)
            if not passed:
                return _pause_if_needed(
                    ctx,
                    record,
                    PauseReason.USER,
                    Event("user_edits.verification_failed", {"commit": kept_cid, "detail": detail}),
                )
            unpaused = (
                apply_run(record.status, RunEvent.RESUME)
                if record.status.state is RunState.PAUSED
                else record.status
            )
            cur_t = record.tasks[task_id]
            next_t = (
                TaskStatus(
                    state=TaskState.IMPLEMENTING,
                    attempts_used=cur_t.attempts_used,
                    max_attempts=cur_t.max_attempts,
                    test_rewrites=cur_t.test_rewrites,
                )
                if cur_t.state is TaskState.VERIFYING
                else cur_t
            )
            ctx.store.append(
                [Event("user_edits.kept", {"commit": kept_cid, "tip": kept_cid})],
                StateChange(
                    run_id=run_id,
                    run=unpaused,
                    tasks={task_id: next_t},
                    expected_version=record.version,
                ),
            )
            return resume(ctx, run_id, script)

        # UserResolution.SET_ASIDE
        target_tip = last_tip if last_tip is not None else ctx.repo.tip()
        saved_ref = ctx.repo.set_aside(target_tip)
        unpaused = (
            apply_run(record.status, RunEvent.RESUME)
            if record.status.state is RunState.PAUSED
            else record.status
        )
        cur_t = record.tasks[task_id]
        next_t = (
            TaskStatus(
                state=TaskState.IMPLEMENTING,
                attempts_used=cur_t.attempts_used,
                max_attempts=cur_t.max_attempts,
                test_rewrites=cur_t.test_rewrites,
            )
            if cur_t.state is TaskState.VERIFYING
            else cur_t
        )
        ctx.store.append(
            [Event("user_edits.set_aside", {"ref": saved_ref, "tip": target_tip})],
            StateChange(
                run_id=run_id,
                run=unpaused,
                tasks={task_id: next_t},
                expected_version=record.version,
            ),
        )
        return resume(ctx, run_id, script)

    if action.kind is RecoveryActionKind.RECORD_TASK_DONE:
        if action.needs_worktree_sync:
            ctx.repo.finish_worktree_sync()
        commit = cand if cand is not None else ctx.repo.tip()
        return _record_task_done_and_complete(ctx, record, task_id, commit)

    if action.kind is RecoveryActionKind.REPEAT_ACCEPT:
        if cand is None:
            raise RuntimeError("REPEAT_ACCEPT requires a staged candidate commit")
        expected_tip = ctx.repo.tip()
        ctx.repo.accept(cand, expected_tip)
        ctx.hit("after_accept")
        return _record_task_done_and_complete(ctx, ctx.store.load_run(run_id), task_id, cand)

    if action.kind is RecoveryActionKind.REVERIFY_CANDIDATE:
        if cand is None or attempt_id is None:
            raise RuntimeError("REVERIFY_CANDIDATE requires candidate commit and attempt_id")
        expected_tip = ctx.repo.tip()
        return _verify_and_accept(ctx, run_id, task_id, attempt_id, cand, expected_tip, script)

    if action.kind is RecoveryActionKind.CHARGE_FULL_CAP_AND_RESTART:
        cur_task = record.tasks[task_id]
        next_task = apply_task(cur_task, TaskEvent.ATTEMPT_FAILED)
        next_run = (
            apply_run(record.status, RunEvent.PAUSE, reason=PauseReason.BLOCKED_TASK)
            if next_task.state is TaskState.BLOCKED
            else record.status
        )
        ctx.store.append(
            [
                Event("session.charged_full_cap", {"task_id": task_id, "attempt_id": attempt_id}),
                Event("attempt.failed", {"task_id": task_id, "attempt_id": attempt_id}),
            ],
            StateChange(
                run_id=run_id,
                run=next_run,
                tasks={task_id: next_task},
                expected_version=record.version,
            ),
        )
        if next_task.state is TaskState.BLOCKED:
            cleanup(ctx.sandboxes, run_id)
            return ctx.store.load_run(run_id)
        return _run_attempt(ctx, run_id, task_id, script)

    if action.kind is RecoveryActionKind.DISCARD_SANDBOX_AND_RESTART:
        ctx.store.append(
            [Event("attempt.restarted", {"task_id": task_id, "attempt_id": attempt_id})],
            StateChange(run_id=run_id, expected_version=record.version),
        )
        return _run_attempt(ctx, run_id, task_id, script)

    # RecoveryActionKind.NONE
    if action.needs_worktree_sync:
        ctx.repo.finish_worktree_sync()
    if record.status.state is RunState.PAUSED:
        unpaused = apply_run(record.status, RunEvent.RESUME)
        ctx.store.append(
            [Event("run.resumed", {"from": record.status.state.value})],
            StateChange(run_id=run_id, run=unpaused, expected_version=record.version),
        )
        record = ctx.store.load_run(run_id)
    if record.status.state is RunState.BUILD and record.tasks[task_id].state is TaskState.DONE:
        next_run = _complete_run_state(record.status)
        ctx.store.append(
            [Event("run.completed", {"tip": ctx.repo.tip()})],
            StateChange(run_id=run_id, run=next_run, expected_version=record.version),
        )
        cleanup(ctx.sandboxes, run_id)
        return ctx.store.load_run(run_id)
    if record.status.state is RunState.BUILD and record.tasks[task_id].state not in (
        TaskState.DONE,
        TaskState.SKIPPED,
        TaskState.BLOCKED,
    ):
        return _run_attempt(ctx, run_id, task_id, script)
    cleanup(ctx.sandboxes, run_id)
    return ctx.store.load_run(run_id)


def rollback_to(
    ctx: AppContext,
    run_id: RunId,
    to_commit: CommitId,
    *,
    expected_version: StateVersion | None = None,
) -> RefName:
    """Roll back the project repository to `to_commit` and record the event."""
    record = ctx.store.load_run(run_id)
    if expected_version is not None and record.version != expected_version:
        raise StaleState(f"expected run version {expected_version}, got {record.version}")
    saved_ref = ctx.repo.rollback(to_commit)
    ctx.store.append(
        [Event("run.rolled_back", {"to": to_commit, "saved_ref": saved_ref})],
        StateChange(run_id=run_id, expected_version=record.version),
    )
    return saved_ref
