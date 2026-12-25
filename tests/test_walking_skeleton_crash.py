"""Process-kill crash recovery suite for S1.6 walking skeleton (10 defined points).

Uses real `SqliteStore` + real `GitProjectRepo` + `FakeSandboxProvider`.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from ark.adapters.fake_sandbox import FakeSandboxProvider
from ark.adapters.git_repo import GitProjectRepo, init_git_repo
from ark.adapters.store import SqliteStore
from ark.app import AppContext, ScriptedAgent, cleanup, resume
from ark.cli.bootstrap import resolve_host_executable
from ark.domain.ids import RunId, TaskId
from ark.domain.run import RunState
from ark.domain.task import TaskState
from ark.domain.values import SandboxSpec

SRC_ROOT = Path(__file__).resolve().parents[1] / "src"
GIT_EXE = str(resolve_host_executable("git"))

CRASH_POINTS: tuple[str, ...] = (
    "after_session_started",
    "after_build_get",
    "after_stage_candidate",
    "after_candidate_recorded",
    "after_verify_created",
    "after_verify_exec",
    "after_verified_recorded",
    "accept.after_branch_move",
    "after_accept",
    "after_task_done",
)


@pytest.fixture(scope="module")
def _base_proj(tmp_path_factory: pytest.TempPathFactory) -> Path:
    base = tmp_path_factory.mktemp("ws_crash_base") / "proj"
    init_git_repo(base, {"a.txt": b"v1"}, git_path=GIT_EXE)
    return base


def _run_crash_child(
    *,
    db_path: Path,
    proj_dir: Path,
    crash_point: str,
) -> subprocess.CompletedProcess[str]:
    code = (
        "import os\n"
        "from pathlib import Path\n"
        "from ark.adapters.fake_sandbox import FakeSandboxProvider\n"
        "from ark.adapters.git_repo import GitProjectRepo\n"
        "from ark.adapters.store import SqliteStore\n"
        "from ark.app import AppContext, ScriptedAgent, register_project, start_scripted_run\n"
        "from ark.domain.ids import ProjectId, RunId, TaskId\n"
        f"crash_point = {crash_point!r}\n"
        "def fault(pt: str) -> None:\n"
        "    if pt == crash_point:\n"
        "        os._exit(88)\n"
        f"store = SqliteStore.open(Path({str(db_path)!r}))\n"
        f"proj = Path({str(proj_dir)!r})\n"
        f"repo = GitProjectRepo(proj, git_path={GIT_EXE!r}, fault=fault)\n"
        "sb = FakeSandboxProvider()\n"
        "ctx = AppContext(store=store, sandboxes=sb, repo=repo, project_dir=proj, fault=fault)\n"
        "pid, rid, tid = ProjectId('p1'), RunId('r1'), TaskId('t1')\n"
        "register_project(store, pid, 'demo', proj)\n"
        "script = ScriptedAgent(build_files={'a.txt': b'v2', 'new.txt': b'built\\n'}, "
        "verify_argv=('true',))\n"
        "start_scripted_run(ctx, pid, rid, tid, script)\n"
    )
    return subprocess.run(
        [sys.executable, "-c", code],
        env={**os.environ, "PYTHONPATH": str(SRC_ROOT)},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


@pytest.mark.parametrize("crash_point", CRASH_POINTS)
def test_walking_skeleton_recovers_from_process_kill_at_10_points(
    tmp_path: Path,
    _base_proj: Path,
    crash_point: str,
) -> None:
    proj_dir = tmp_path / "proj"
    shutil.copytree(_base_proj, proj_dir)
    db_path = tmp_path / "ark.db"

    proc = _run_crash_child(db_path=db_path, proj_dir=proj_dir, crash_point=crash_point)
    assert proc.returncode == 88, proc.stderr

    store = SqliteStore.open(db_path)
    try:
        repo = GitProjectRepo(proj_dir, git_path=GIT_EXE)
        sb = FakeSandboxProvider()
        rid = RunId("r1")
        tid = TaskId("t1")
        if crash_point == "after_verify_created":
            # Simulate leftover sandbox from the killed process.
            sb.create(SandboxSpec(image_digest="sha256:" + "0" * 64, run_id=rid, label="verify"))

        ctx = AppContext(store=store, sandboxes=sb, repo=repo, project_dir=proj_dir)
        script = ScriptedAgent(
            build_files={"a.txt": b"v2", "new.txt": b"built\n"},
            verify_argv=("true",),
        )
        rec = resume(ctx, rid, script)

        assert rec.status.state is RunState.COMPLETED
        assert rec.tasks[tid].state is TaskState.DONE
        assert repo.tip() == repo.worktree_commit()

        insp = repo.inspect()
        assert insp.edited == ()
        assert insp.added == ()
        assert insp.deleted == ()
        assert insp.unknown_commits is False
        assert (proj_dir / "a.txt").read_bytes() == b"v2"
        assert (proj_dir / "new.txt").read_bytes() == b"built\n"
        assert cleanup(sb, rid) == []
        assert store.check_integrity() == []
    finally:
        store.close()
