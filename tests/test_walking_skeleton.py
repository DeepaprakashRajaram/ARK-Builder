"""Unit and contract tests for S1.6 walking skeleton (`app` and `cli`)."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from ark.adapters.fake_git_repo import FakeProjectRepo
from ark.adapters.fake_sandbox import FakeSandboxProvider
from ark.adapters.store import SqliteStore
from ark.app import (
    AppContext,
    ScriptedAgent,
    UserResolution,
    check_health,
    cleanup,
    register_project,
    require_healthy,
    resume,
    rollback_to,
    start_scripted_run,
    status,
)
from ark.cli import main as cli_main
from ark.cli.bootstrap import create_git_repo
from ark.domain.errors import ExportRefused, StaleState
from ark.domain.ids import AttemptId, ProjectId, RunId, StateVersion, TaskId
from ark.domain.recovery import RecoveryActionKind
from ark.domain.run import PauseReason, RunState, RunStatus
from ark.domain.task import TaskState, TaskStatus
from ark.domain.values import Event, SandboxSpec, StateChange, ValidatedTree


def _make_ctx(
    tmp_path: Path,
    *,
    healthy: bool = True,
    initial_files: dict[str, bytes] | None = None,
) -> tuple[SqliteStore, FakeSandboxProvider, FakeProjectRepo, AppContext, Path]:
    proj_dir = tmp_path / "proj"
    proj_dir.mkdir(parents=True, exist_ok=True)
    store = SqliteStore.open(tmp_path / "ark.db")
    sb = FakeSandboxProvider(healthy=healthy)
    repo = FakeProjectRepo(initial_files or {"a.txt": b"v1"})
    ctx = AppContext(store=store, sandboxes=sb, repo=repo, project_dir=proj_dir)
    return store, sb, repo, ctx, proj_dir


def test_health_and_require_healthy_fail_closed(tmp_path: Path) -> None:
    store, sb, _, _, _ = _make_ctx(tmp_path, healthy=False)
    try:
        report = check_health(sb)
        assert report.ok is False
        with pytest.raises(RuntimeError, match="failed closed"):
            require_healthy(sb)
    finally:
        store.close()


def test_scripted_run_completes_and_leaves_no_sandboxes(tmp_path: Path) -> None:
    store, sb, repo, ctx, proj_dir = _make_ctx(tmp_path)
    try:
        pid, rid, tid = ProjectId("p1"), RunId("r1"), TaskId("t1")
        register_project(store, pid, "demo", proj_dir)
        # Pre-seed a leftover sandbox from an earlier crash to verify reap.
        sb.create(SandboxSpec(image_digest="sha256:" + "0" * 64, run_id=rid, label="stale"))

        script = ScriptedAgent(
            build_files={"a.txt": b"v2", "app.py": b"print('ok')\n"},
            verify_argv=("true",),
        )
        rec = start_scripted_run(ctx, pid, rid, tid, script)
        assert rec.status.state is RunState.COMPLETED
        assert rec.tasks[tid].state is TaskState.DONE
        assert repo.archive(repo.tip()) != b""
        assert sb.reap(rid) == []
        assert store.check_integrity() == []
    finally:
        store.close()


def test_scripted_run_destroys_sandbox_on_export_refusal(tmp_path: Path) -> None:
    store, sb, _, ctx, proj_dir = _make_ctx(tmp_path)
    try:
        pid, rid, tid = ProjectId("p1"), RunId("r1"), TaskId("t1")
        register_project(store, pid, "demo", proj_dir)
        bad_script = ScriptedAgent(build_files={"CON": b"reserved-windows-name"})
        with pytest.raises(ExportRefused):
            start_scripted_run(ctx, pid, rid, tid, bad_script)
        assert sb.reap(rid) == []
    finally:
        store.close()


def test_verify_infrastructure_error_does_not_burn_attempt(tmp_path: Path) -> None:
    store, sb, _, ctx, proj_dir = _make_ctx(tmp_path)
    try:
        pid, rid, tid = ProjectId("p1"), RunId("r1"), TaskId("t1")
        register_project(store, pid, "demo", proj_dir)
        # Unsupported command in FakeSandbox triggers InfrastructureError (FR-35).
        script = ScriptedAgent(build_files={"a.txt": b"v2"}, verify_argv=("nonexistent-cmd",))
        rec = start_scripted_run(ctx, pid, rid, tid, script)
        assert rec.status.state is RunState.PAUSED
        assert rec.status.pause_reason is PauseReason.INFRASTRUCTURE
        assert rec.tasks[tid].attempts_used == 0
        assert sb.reap(rid) == []
    finally:
        store.close()


def test_verify_failure_counts_attempt_and_blocks_at_max(tmp_path: Path) -> None:
    store, sb, _, ctx, proj_dir = _make_ctx(tmp_path)
    try:
        pid, rid, tid = ProjectId("p1"), RunId("r1"), TaskId("t1")
        register_project(store, pid, "demo", proj_dir)
        fail_script = ScriptedAgent(build_files={"a.txt": b"v2"}, verify_argv=("false",))
        rec = start_scripted_run(ctx, pid, rid, tid, fail_script)
        assert rec.tasks[tid].attempts_used == 1
        assert rec.status.state is RunState.BUILD

        # Simulate attempt 2 session crash -> resume charges attempt 2 and restarts attempt 3.
        rec = store.load_run(rid)
        store.append(
            [
                Event("attempt.started", {"task_id": tid, "attempt_id": "a2"}),
                Event("session.started", {"task_id": tid, "attempt_id": "a2"}),
            ],
            state_change_for(rid, rec.version),
        )
        rec = resume(ctx, rid, fail_script)
        assert rec.tasks[tid].state is TaskState.BLOCKED
        assert rec.tasks[tid].attempts_used == 3
        assert rec.status.state is RunState.PAUSED
        assert rec.status.pause_reason is PauseReason.BLOCKED_TASK
        assert sb.reap(rid) == []
    finally:
        store.close()


def state_change_for(run_id: RunId, version: StateVersion) -> StateChange:
    return StateChange(run_id=run_id, expected_version=version)


def test_recovery_mark_project_missing(tmp_path: Path) -> None:
    store, _, _, ctx, proj_dir = _make_ctx(tmp_path)
    try:
        pid, rid, tid = ProjectId("p1"), RunId("r1"), TaskId("t1")
        register_project(store, pid, "demo", proj_dir)
        store.add_run(
            rid,
            pid,
            RunStatus(RunState.BUILD),
            {tid: TaskStatus(TaskState.IMPLEMENTING)},
            [Event("run.started", {"task_id": tid})],
        )
        shutil.rmtree(proj_dir)

        st = status(ctx, rid)
        assert st.recovery.kind is RecoveryActionKind.MARK_PROJECT_MISSING
        rec = resume(ctx, rid, ScriptedAgent(build_files={}))
        assert rec.status.state is RunState.PAUSED
        assert rec.status.pause_reason is PauseReason.INFRASTRUCTURE
    finally:
        store.close()


def test_recovery_pause_for_user_edits_keep_and_set_aside(tmp_path: Path) -> None:
    store, _, repo, ctx, proj_dir = _make_ctx(tmp_path)
    try:
        pid, rid, tid = ProjectId("p1"), RunId("r1"), TaskId("t1")
        register_project(store, pid, "demo", proj_dir)
        tip0 = repo.tip()
        store.add_run(
            rid,
            pid,
            RunStatus(RunState.BUILD),
            {tid: TaskStatus(TaskState.IMPLEMENTING)},
            [Event("run.started", {"task_id": tid, "tip": tip0})],
        )

        # User edits a file outside ARK.
        repo.simulate_disk_edit("user.txt", b"user-data")
        st = status(ctx, rid)
        assert st.recovery.kind is RecoveryActionKind.PAUSE_FOR_USER_EDITS

        # Without choice -> pauses for user.
        rec = resume(ctx, rid, ScriptedAgent(build_files={}))
        assert rec.status.state is RunState.PAUSED
        assert rec.status.pause_reason is PauseReason.USER

        # Choice KEEP with failing verify -> stays paused.
        rec = resume(
            ctx,
            rid,
            ScriptedAgent(build_files={}, verify_argv=("false",)),
            user_choice=UserResolution.KEEP,
        )
        assert rec.status.state is RunState.PAUSED

        # Choice KEEP with passing verify -> commits user edits and completes.
        rec = resume(
            ctx,
            rid,
            ScriptedAgent(build_files={"a.txt": b"v2"}, verify_argv=("true",)),
            user_choice=UserResolution.KEEP,
        )
        assert rec.status.state is RunState.COMPLETED

        # Also test SET_ASIDE on a second run.
        rid2 = RunId("r2")
        tip_now = repo.tip()
        store.add_run(
            rid2,
            pid,
            RunStatus(RunState.BUILD),
            {tid: TaskStatus(TaskState.IMPLEMENTING)},
            [Event("run.started", {"task_id": tid, "tip": tip_now})],
        )
        repo.simulate_disk_edit("scratch.txt", b"aside")
        rec2 = resume(
            ctx,
            rid2,
            ScriptedAgent(build_files={"a.txt": b"v3"}, verify_argv=("true",)),
            user_choice=UserResolution.SET_ASIDE,
        )
        assert rec2.status.state is RunState.COMPLETED
        assert repo.ref("refs/ark/user/1") is not None
    finally:
        store.close()


def test_recovery_reverify_repeat_accept_record_done_and_discard(tmp_path: Path) -> None:
    store, sb, repo, ctx, proj_dir = _make_ctx(tmp_path)
    try:
        pid, tid = ProjectId("p1"), TaskId("t1")
        register_project(store, pid, "demo", proj_dir)
        script = ScriptedAgent(build_files={"a.txt": b"v2"}, verify_argv=("true",))

        # 1. REVERIFY_CANDIDATE
        rid1 = RunId("r_reverify")
        tip0 = repo.tip()
        cand = repo.stage_candidate(ValidatedTree({"a.txt": b"v2"}), AttemptId("t1-a1"))
        store.add_run(
            rid1,
            pid,
            RunStatus(RunState.BUILD),
            {tid: TaskStatus(TaskState.VERIFYING)},
            [
                Event("run.started", {"task_id": tid, "tip": tip0}),
                Event("attempt.started", {"task_id": tid, "attempt_id": "t1-a1"}),
                Event("candidate.staged", {"task_id": tid, "attempt_id": "t1-a1", "commit": cand}),
            ],
        )
        assert status(ctx, rid1).recovery.kind is RecoveryActionKind.REVERIFY_CANDIDATE
        assert resume(ctx, rid1, script).status.state is RunState.COMPLETED

        # 2. REPEAT_ACCEPT
        rid2 = RunId("r_repeat")
        tip1 = repo.tip()
        cand2 = repo.stage_candidate(ValidatedTree({"a.txt": b"v3"}), AttemptId("t1-a1"))
        store.add_run(
            rid2,
            pid,
            RunStatus(RunState.BUILD),
            {tid: TaskStatus(TaskState.VERIFYING)},
            [
                Event("run.started", {"task_id": tid, "tip": tip1}),
                Event("attempt.started", {"task_id": tid, "attempt_id": "t1-a1"}),
                Event("candidate.staged", {"task_id": tid, "attempt_id": "t1-a1", "commit": cand2}),
                Event(
                    "candidate.verified", {"task_id": tid, "attempt_id": "t1-a1", "commit": cand2}
                ),
            ],
        )
        assert status(ctx, rid2).recovery.kind is RecoveryActionKind.REPEAT_ACCEPT
        assert resume(ctx, rid2, script).status.state is RunState.COMPLETED

        # 3. RECORD_TASK_DONE with needs_worktree_sync=True (crash at accept.after_branch_move)
        rid3 = RunId("r_done")

        def _crash_branch(pt: str) -> None:
            if pt == "accept.after_branch_move":
                raise RuntimeError("crash")

        crash_repo = FakeProjectRepo({"a.txt": b"v3"}, fault=_crash_branch)
        c_tip = crash_repo.tip()
        c_cand = crash_repo.stage_candidate(ValidatedTree({"a.txt": b"v4"}), AttemptId("t1-a1"))
        with pytest.raises(RuntimeError, match="crash"):
            crash_repo.accept(c_cand, c_tip)
        crash_ctx = AppContext(store=store, sandboxes=sb, repo=crash_repo, project_dir=proj_dir)
        store.add_run(
            rid3,
            pid,
            RunStatus(RunState.BUILD),
            {tid: TaskStatus(TaskState.VERIFYING)},
            [
                Event("run.started", {"task_id": tid, "tip": c_tip}),
                Event("attempt.started", {"task_id": tid, "attempt_id": "t1-a1"}),
                Event(
                    "candidate.staged", {"task_id": tid, "attempt_id": "t1-a1", "commit": c_cand}
                ),
                Event(
                    "candidate.verified",
                    {"task_id": tid, "attempt_id": "t1-a1", "commit": c_cand},
                ),
            ],
        )
        st3 = status(crash_ctx, rid3)
        assert st3.recovery.kind is RecoveryActionKind.RECORD_TASK_DONE
        assert st3.recovery.needs_worktree_sync is True
        assert resume(crash_ctx, rid3, script).status.state is RunState.COMPLETED
        assert crash_repo.worktree_commit() == c_cand

        # 4. DISCARD_SANDBOX_AND_RESTART + NONE
        rid4 = RunId("r_discard")
        sb.create(SandboxSpec(image_digest="sha256:" + "0" * 64, run_id=rid4, label="leftover"))
        store.add_run(
            rid4,
            pid,
            RunStatus(RunState.BUILD),
            {tid: TaskStatus(TaskState.IMPLEMENTING)},
            [
                Event("run.started", {"task_id": tid, "tip": repo.tip()}),
                Event("attempt.started", {"task_id": tid, "attempt_id": "t1-a1"}),
            ],
        )
        assert status(ctx, rid4).recovery.kind is RecoveryActionKind.DISCARD_SANDBOX_AND_RESTART
        rec4 = resume(ctx, rid4, script)
        assert rec4.status.state is RunState.COMPLETED
        assert status(ctx, rid4).recovery.kind is RecoveryActionKind.NONE
        # Resuming an already completed run is a safe no-op.
        assert resume(ctx, rid4, script).status.state is RunState.COMPLETED
        # Stale rollback version check refuses before touching Git.
        with pytest.raises(StaleState):
            rollback_to(ctx, rid4, tip0, expected_version=StateVersion(999))
        saved_ref = rollback_to(ctx, rid4, tip0)
        assert repo.tip() == tip0
        assert repo.ref(saved_ref) is not None
        assert StateChange(run_id=rid4).run_id == rid4
    finally:
        store.close()


def test_cleanup_raises_if_sandboxes_remain() -> None:
    class _StubbornProvider(FakeSandboxProvider):
        def reap(self, run_id: RunId) -> list[str]:
            del run_id
            return ["stuck-box"]

    with pytest.raises(RuntimeError, match="sandboxes remained"):
        cleanup(_StubbornProvider(), RunId("r1"))


def test_cli_skeleton_commands_end_to_end(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    proj_dir = tmp_path / "proj"
    repo = create_git_repo(proj_dir, {"a.txt": b"v1"})
    tip0 = repo.tip()
    db_path = tmp_path / "ark.db"
    sb = FakeSandboxProvider()

    assert cli_main(["skeleton", "health"], sandboxes=sb) == 0
    assert (
        cli_main(
            [
                "skeleton",
                "run-scripted",
                "--db",
                str(db_path),
                "--project-dir",
                str(proj_dir),
                "--run-id",
                "r-cli",
            ],
            sandboxes=sb,
        )
        == 0
    )
    assert (
        cli_main(
            [
                "skeleton",
                "status",
                "--db",
                str(db_path),
                "--project-dir",
                str(proj_dir),
                "--run-id",
                "r-cli",
            ],
            sandboxes=sb,
        )
        == 0
    )
    assert (
        cli_main(
            [
                "skeleton",
                "rollback",
                "--db",
                str(db_path),
                "--project-dir",
                str(proj_dir),
                "--run-id",
                "r-cli",
                "--to-commit",
                tip0,
            ],
            sandboxes=sb,
        )
        == 0
    )
    assert cli_main(["skeleton", "cleanup", "--run-id", "r-cli"], sandboxes=sb) == 0
    out = capsys.readouterr().out
    assert "run=completed" in out
    assert "saved_ref=refs/ark/replaced/1" in out
    assert "reaped=0" in out
