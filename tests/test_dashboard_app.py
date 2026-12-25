"""Unit tests for S1.7 `DashboardService` in `ark.app.dashboard`."""

from __future__ import annotations

from pathlib import Path

import pytest

from ark.adapters.fake_git_repo import FakeProjectRepo
from ark.adapters.fake_sandbox import FakeSandboxProvider
from ark.adapters.store import SqliteStore
from ark.app import DashboardService, register_project
from ark.domain.approvals import ApprovalKind, Decision, content_hash
from ark.domain.errors import StaleApproval, StaleState
from ark.domain.ids import ApprovalId, ProjectId, RunId, StateVersion, TaskId
from ark.domain.run import PauseReason, RunState, RunStatus
from ark.domain.task import TaskState, TaskStatus
from ark.domain.values import Event, StateChange


def test_dashboard_service_project_overview_run_pause_resume_rollback_and_approvals(
    tmp_path: Path,
) -> None:
    proj_dir = tmp_path / "proj"
    proj_dir.mkdir()
    store = SqliteStore.open(tmp_path / "ark.db")
    sb = FakeSandboxProvider()
    repo = FakeProjectRepo({"a.txt": b"v1"})
    svc = DashboardService(store=store, sandboxes=sb, repo_factory=lambda _p: repo)
    try:
        pid = ProjectId("p1")
        register_project(store, pid, "Demo Project", proj_dir)

        ov0 = svc.project_overview(pid)
        assert ov0.latest_run is None
        assert ov0.actions["start"].enabled is True
        assert ov0.actions["pause"].enabled is False
        assert "No run" in ov0.actions["pause"].disabled_reason

        # Run synchronously for deterministic unit check, then also test background run.
        rid = svc.start_run(pid, wait=True)
        ov1 = svc.project_overview(pid)
        assert ov1.latest_run is not None
        assert ov1.latest_run.run_id == rid
        assert ov1.latest_run.status.state is RunState.COMPLETED
        assert ov1.actions["rollback"].enabled is True
        assert ov1.actions["pause"].enabled is False

        # Roll back to initial tip
        target = ov1.rollback_targets[0]
        with pytest.raises(StaleState):
            svc.rollback_run(rid, target, expected_version=StateVersion(999))
        saved_ref = svc.rollback_run(rid, target, expected_version=ov1.latest_run.version)
        assert repo.ref(saved_ref) is not None

        # Pause, approve, and resume on a second run
        rid2 = RunId("r2")
        store.add_run(
            rid2,
            pid,
            RunStatus(RunState.BUILD),
            {TaskId("t1"): TaskStatus(TaskState.IMPLEMENTING)},
            [Event("run.started", {"task_id": "t1", "tip": repo.tip()})],
        )
        r2_rec = store.load_run(rid2)
        paused = svc.pause_run(rid2, expected_version=r2_rec.version)
        assert paused.status.state is RunState.PAUSED
        assert paused.status.pause_reason is PauseReason.USER

        h = content_hash(ApprovalKind.DIRECTION, {"spec": "v1"})
        aid = ApprovalId("ap-1")
        store.add_approval(aid, rid2, ApprovalKind.DIRECTION, "Direction", "v1", h)
        with pytest.raises(StaleApproval):
            svc.decide_approval(
                aid,
                rid2,
                "sha256:wrong",
                Decision.APPROVE,
                expected_version=paused.version,
            )
        decided = svc.decide_approval(
            aid, rid2, h, Decision.APPROVE, expected_version=paused.version
        )
        assert decided.decision is Decision.APPROVE

        r2_after = store.load_run(rid2)
        resumed = svc.resume_run(rid2, expected_version=r2_after.version, wait=True)
        assert resumed.status.state is RunState.COMPLETED
        assert svc.health_check().ok is True
    finally:
        svc.shutdown()
        store.close()


def test_pause_during_in_flight_verify_keeps_paused_and_handles_infra_fail(
    tmp_path: Path,
) -> None:
    from ark.app import AppContext, ScriptedAgent, start_scripted_run
    from ark.app.skeleton import resume

    proj_dir = tmp_path / "proj"
    proj_dir.mkdir()
    store = SqliteStore.open(tmp_path / "ark.db")
    sb = FakeSandboxProvider()
    repo = FakeProjectRepo({"a.txt": b"v1"})
    try:
        pid, rid, tid = ProjectId("p1"), RunId("r-pause"), TaskId("t1")
        register_project(store, pid, "Demo", proj_dir)

        def _pause_mid_verify(pt: str) -> None:
            if pt == "after_verify_created":
                rec = store.load_run(rid)
                paused = RunStatus(
                    RunState.PAUSED, paused_from=RunState.BUILD, pause_reason=PauseReason.USER
                )
                store.append(
                    [Event("run.paused", {"reason": "user"})],
                    StateChange(run_id=rid, run=paused, expected_version=rec.version),
                )

        ctx = AppContext(
            store=store, sandboxes=sb, repo=repo, project_dir=proj_dir, fault=_pause_mid_verify
        )
        # 1. Passing verify while paused -> stays PAUSED with task DONE, then resume completes.
        rec = start_scripted_run(
            ctx, pid, rid, tid, ScriptedAgent(build_files={"a.txt": b"v2"}, verify_argv=("true",))
        )
        assert rec.status.state is RunState.PAUSED
        assert rec.tasks[tid].state is TaskState.DONE
        resumed = resume(
            AppContext(store=store, sandboxes=sb, repo=repo, project_dir=proj_dir),
            rid,
            ScriptedAgent(build_files={"a.txt": b"v2"}, verify_argv=("true",)),
        )
        assert resumed.status.state is RunState.COMPLETED

        # 2. Infra failure while already paused -> does not raise IllegalTransition.
        rid2 = RunId("r-pause-infra")

        def _pause_mid_verify2(pt: str) -> None:
            if pt == "after_verify_created":
                rec2 = store.load_run(rid2)
                paused = RunStatus(
                    RunState.PAUSED, paused_from=RunState.BUILD, pause_reason=PauseReason.USER
                )
                store.append(
                    [Event("run.paused", {"reason": "user"})],
                    StateChange(run_id=rid2, run=paused, expected_version=rec2.version),
                )

        ctx2 = AppContext(
            store=store, sandboxes=sb, repo=repo, project_dir=proj_dir, fault=_pause_mid_verify2
        )
        rec2 = start_scripted_run(
            ctx2,
            pid,
            rid2,
            tid,
            ScriptedAgent(build_files={"a.txt": b"v3"}, verify_argv=("nonexistent-cmd",)),
        )
        assert rec2.status.state is RunState.PAUSED
        assert rec2.tasks[tid].attempts_used == 0
    finally:
        store.close()
