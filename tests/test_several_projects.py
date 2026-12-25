"""S1.8 tests: SEC-22 isolation, 10-point A/B switching, keep/set-aside, slot/queue, relocate."""

from __future__ import annotations

import http.client
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
from pathlib import Path

import pytest

from ark.adapters.fake_git_repo import FakeProjectRepo
from ark.adapters.fake_sandbox import FakeSandboxProvider
from ark.adapters.git_repo import GitProjectRepo, init_git_repo
from ark.adapters.store import SqliteStore
from ark.app import (
    AppContext,
    ConflictChoice,
    DashboardService,
    ScriptedAgent,
    UserResolution,
    cleanup,
    register_project,
    resume,
    rollback_to,
    start_scripted_run,
)
from ark.cli.bootstrap import resolve_host_executable
from ark.domain.approvals import ApprovalKind, Decision, content_hash
from ark.domain.errors import SlotBusy, StaleState
from ark.domain.ids import ApprovalId, ProjectId, RunId, TaskId
from ark.domain.recovery import RecoveryActionKind
from ark.domain.run import RunState, RunStatus
from ark.domain.task import TaskState, TaskStatus
from ark.domain.values import Event, SandboxSpec
from ark.web import DashboardServer

SRC_ROOT = Path(__file__).resolve().parents[1] / "src"
GIT_EXE = str(resolve_host_executable("git"))

SWITCH_POINTS: tuple[str, ...] = (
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
def _base_repos(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    root = tmp_path_factory.mktemp("s18_base")
    a_dir = root / "proj_a"
    b_dir = root / "proj_b"
    init_git_repo(a_dir, {"a.txt": b"a-v1"}, git_path=GIT_EXE)
    init_git_repo(b_dir, {"b.txt": b"b-v1"}, git_path=GIT_EXE)
    return a_dir, b_dir


def _read_worktree(repo_dir: Path) -> dict[str, bytes]:
    out: dict[str, bytes] = {}
    for p in sorted(repo_dir.rglob("*")):
        rel = p.relative_to(repo_dir)
        if ".git" in rel.parts or not p.is_file():
            continue
        out[rel.as_posix()] = p.read_bytes()
    return out


def _run_kill_a(db_path: Path, a_dir: Path, point: str) -> subprocess.CompletedProcess[str]:
    code = (
        "import os\n"
        "from pathlib import Path\n"
        "from ark.adapters.fake_sandbox import FakeSandboxProvider\n"
        "from ark.adapters.git_repo import GitProjectRepo\n"
        "from ark.adapters.store import SqliteStore\n"
        "from ark.app import AppContext, ScriptedAgent, register_project, start_scripted_run\n"
        "from ark.domain.ids import ProjectId, RunId, TaskId\n"
        f"pt_target = {point!r}\n"
        "def fault(pt: str) -> None:\n"
        "    if pt == pt_target:\n"
        "        os._exit(88)\n"
        f"store = SqliteStore.open(Path({str(db_path)!r}))\n"
        f"proj = Path({str(a_dir)!r})\n"
        f"repo = GitProjectRepo(proj, git_path={GIT_EXE!r}, fault=fault)\n"
        "sb = FakeSandboxProvider()\n"
        "ctx = AppContext(store=store, sandboxes=sb, repo=repo, project_dir=proj, fault=fault)\n"
        "register_project(store, ProjectId('A'), 'Project A', proj)\n"
        "script = ScriptedAgent(build_files={'a.txt': b'a-v2', 'out_a.txt': b'alpha\\n'}, "
        "verify_argv=('true',))\n"
        "start_scripted_run(ctx, ProjectId('A'), RunId('run-A'), TaskId('t1'), script)\n"
    )
    return subprocess.run(
        [sys.executable, "-c", code],
        env={**os.environ, "PYTHONPATH": str(SRC_ROOT)},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_sec22_work_crash_rollback_and_forget_isolated(
    tmp_path: Path, _base_repos: tuple[Path, Path]
) -> None:
    a_base, b_base = _base_repos
    a_dir = tmp_path / "A"
    b_dir = tmp_path / "B"
    shutil.copytree(a_base, a_dir)
    shutil.copytree(b_base, b_dir)
    db_path = tmp_path / "ark.db"

    store = SqliteStore.open(db_path)
    sb = FakeSandboxProvider()
    try:
        pid_a, pid_b = ProjectId("A"), ProjectId("B")
        rid_a, rid_b = RunId("run-A"), RunId("run-B")
        tid = TaskId("t1")
        register_project(store, pid_a, "Project A", a_dir)
        register_project(store, pid_b, "Project B", b_dir)

        repo_a = GitProjectRepo(a_dir, git_path=GIT_EXE)
        repo_b = GitProjectRepo(b_dir, git_path=GIT_EXE)
        tip_a0 = repo_a.tip()
        script_a = ScriptedAgent(build_files={"a.txt": b"a-v2"}, verify_argv=("true",))
        script_b = ScriptedAgent(build_files={"b.txt": b"b-v2"}, verify_argv=("true",))

        ctx_b = AppContext(store=store, sandboxes=sb, repo=repo_b, project_dir=b_dir)
        rec_b = start_scripted_run(ctx_b, pid_b, rid_b, tid, script_b)
        h_b = content_hash(ApprovalKind.PLAN, {"plan": "b-plan"})
        store.add_approval(ApprovalId("ap-b"), rid_b, ApprovalKind.PLAN, "B Plan", "b-plan", h_b)

        b_tip_before = repo_b.tip()
        b_files_before = _read_worktree(b_dir)
        b_events_before = store.load_events(rid_b)
        b_run_before = store.load_run(rid_b)

        # Work + rollback + approval + forget on Project A.
        ctx_a = AppContext(store=store, sandboxes=sb, repo=repo_a, project_dir=a_dir)
        rec_a = start_scripted_run(ctx_a, pid_a, rid_a, tid, script_a)
        assert rec_a.status.state is RunState.COMPLETED
        h_a = content_hash(ApprovalKind.PLAN, {"plan": "a-plan"})
        store.add_approval(ApprovalId("ap-a"), rid_a, ApprovalKind.PLAN, "A Plan", "a-plan", h_a)
        rollback_to(ctx_a, rid_a, tip_a0, expected_version=rec_a.version)

        preview = store.forget_project_preview(pid_a)
        assert preview.runs == 1 and preview.approvals == 1
        store.forget_project(pid_a)

        # Project B is completely unchanged in files, Git, run state, events, and approvals.
        assert repo_b.tip() == b_tip_before
        assert _read_worktree(b_dir) == b_files_before
        assert store.load_run(rid_b) == b_run_before
        assert store.load_events(rid_b) == b_events_before
        assert store.list_approvals(rid_b)[0].approval_id == ApprovalId("ap-b")
        assert rec_b.status.state is RunState.COMPLETED
        assert store.check_integrity() == []
        # Project A's directory on disk was never deleted by forget_project (FR-33).
        assert a_dir.is_dir()
        assert (a_dir / "a.txt").read_bytes() == b"a-v1"
    finally:
        store.close()


@pytest.mark.parametrize("switch_point", SWITCH_POINTS)
def test_switching_a_and_b_at_all_10_points_matches_solo_runs(
    tmp_path: Path,
    _base_repos: tuple[Path, Path],
    switch_point: str,
) -> None:
    a_base, b_base = _base_repos
    a_dir = tmp_path / "A"
    b_dir = tmp_path / "B"
    shutil.copytree(a_base, a_dir)
    shutil.copytree(b_base, b_dir)
    db_path = tmp_path / "ark.db"

    proc = _run_kill_a(db_path, a_dir, switch_point)
    assert proc.returncode == 88, proc.stderr

    store = SqliteStore.open(db_path)
    sb = FakeSandboxProvider()
    try:
        rid_a, rid_b = RunId("run-A"), RunId("run-B")
        if switch_point == "after_verify_created":
            sb.create(SandboxSpec(image_digest="sha256:" + "0" * 64, run_id=rid_a, label="verify"))

        # Switch to Project B and run it to completion while A is interrupted.
        register_project(store, ProjectId("B"), "Project B", b_dir)
        repo_b = GitProjectRepo(b_dir, git_path=GIT_EXE)
        script_b = ScriptedAgent(
            build_files={"b.txt": b"b-v2", "out_b.txt": b"beta\n"}, verify_argv=("true",)
        )
        ctx_b = AppContext(store=store, sandboxes=sb, repo=repo_b, project_dir=b_dir)
        rec_b = start_scripted_run(ctx_b, ProjectId("B"), rid_b, TaskId("t1"), script_b)
        assert rec_b.status.state is RunState.COMPLETED
        assert _read_worktree(b_dir) == {"b.txt": b"b-v2", "out_b.txt": b"beta\n"}

        # Switch back to Project A and resume it to completion.
        repo_a = GitProjectRepo(a_dir, git_path=GIT_EXE)
        script_a = ScriptedAgent(
            build_files={"a.txt": b"a-v2", "out_a.txt": b"alpha\n"}, verify_argv=("true",)
        )
        ctx_a = AppContext(store=store, sandboxes=sb, repo=repo_a, project_dir=a_dir)
        rec_a = resume(ctx_a, rid_a, script_a)
        assert rec_a.status.state is RunState.COMPLETED
        assert _read_worktree(a_dir) == {"a.txt": b"a-v2", "out_a.txt": b"alpha\n"}
        assert repo_a.tip() == repo_a.worktree_commit()
        assert repo_b.tip() == repo_b.worktree_commit()
        assert cleanup(sb, rid_a) == []
        assert cleanup(sb, rid_b) == []
        assert store.check_integrity() == []
    finally:
        store.close()


@pytest.mark.parametrize("choice", [UserResolution.KEEP, UserResolution.SET_ASIDE])
def test_keep_and_set_aside_preserve_user_edits_byte_for_byte(
    tmp_path: Path, _base_repos: tuple[Path, Path], choice: UserResolution
) -> None:
    a_base, _ = _base_repos
    proj = tmp_path / "proj"
    shutil.copytree(a_base, proj)
    db_path = tmp_path / "ark.db"
    raw_edit = b"\x00\x01binary-user-edit\r\n\xff\x80"
    raw_new = b"new-user-file\r\n\x00\xfe"

    store = SqliteStore.open(db_path)
    sb = FakeSandboxProvider()
    try:
        repo = GitProjectRepo(proj, git_path=GIT_EXE)
        tip0 = repo.tip()
        pid, rid, tid = ProjectId("P"), RunId("R"), TaskId("t1")
        register_project(store, pid, "Proj", proj)
        store.add_run(
            rid,
            pid,
            RunStatus(RunState.BUILD),
            {tid: TaskStatus(TaskState.IMPLEMENTING)},
            [Event("run.started", {"task_id": tid, "tip": tip0})],
        )

        # User edits existing file and adds a new file while paused.
        (proj / "a.txt").write_bytes(raw_edit)
        (proj / "notes.bin").write_bytes(raw_new)

        ctx = AppContext(store=store, sandboxes=sb, repo=repo, project_dir=proj)
        script = ScriptedAgent(build_files={"built.txt": b"ok\n"}, verify_argv=("true",))
        rec = resume(ctx, rid, script, user_choice=choice)
        assert rec.status.state is RunState.COMPLETED

        if choice is UserResolution.KEEP:
            # Verify bytes remain in Git history and in the working tree.
            assert (proj / "a.txt").read_bytes() == raw_edit
            assert (proj / "notes.bin").read_bytes() == raw_new
        else:
            # Verify bytes are preserved byte-for-byte under refs/ark/user/1.
            saved_cid = repo.resolve_ref("refs/ark/user/1")
            assert saved_cid is not None
            from tests.git_repo_contract import untar_bytes

            saved_files = untar_bytes(repo.archive(saved_cid))
            assert saved_files["a.txt"] == raw_edit
            assert saved_files["notes.bin"] == raw_new
            assert (proj / "a.txt").read_bytes() == b"a-v1"
            assert not (proj / "notes.bin").exists()
    finally:
        store.close()


def test_single_working_slot_fifo_queue_pause_other_and_fr41_approval(tmp_path: Path) -> None:
    gate_started = threading.Event()
    gate_release = threading.Event()

    class _BlockingProvider(FakeSandboxProvider):
        def create(self, spec: SandboxSpec):  # type: ignore[override]
            sb = super().create(spec)
            if spec.run_id == RunId("dummy"):
                return sb
            if not gate_started.is_set():
                gate_started.set()
                gate_release.wait(timeout=5.0)
            return sb

    store = SqliteStore.open(tmp_path / "ark.db")
    sb = _BlockingProvider()
    repos: dict[Path, FakeProjectRepo] = {}

    def _repo_for(p: Path) -> FakeProjectRepo:
        if p not in repos:
            repos[p] = FakeProjectRepo({"a.txt": b"v1"})
        return repos[p]

    svc = DashboardService(store=store, sandboxes=sb, repo_factory=_repo_for)
    try:
        pids = [ProjectId(x) for x in ("A", "B", "C", "D")]
        for pid in pids:
            d = tmp_path / str(pid)
            d.mkdir()
            register_project(store, pid, f"Proj {pid}", d)

        # Start Project A; it holds the single working slot.
        rid_a = svc.start_run(ProjectId("A"))
        assert gate_started.wait(timeout=3.0)
        assert svc.active_slot() is not None
        assert svc.active_slot().project_id == ProjectId("A")  # type: ignore[union-attr]

        # Starting B without on_busy raises SlotBusy (FR-20).
        with pytest.raises(SlotBusy):
            svc.start_run(ProjectId("B"))

        # FR-41: B's overview and approval work while A holds the working slot.
        rid_b_ap = RunId("rb-ap")
        store.add_run(
            rid_b_ap,
            ProjectId("B"),
            RunStatus(RunState.DIRECTION_GATE),
            {TaskId("t1"): TaskStatus(TaskState.PENDING)},
            [Event("run.started", {"task_id": "t1", "tip": _repo_for(tmp_path / "B").tip()})],
        )
        h = content_hash(ApprovalKind.DIRECTION, {"spec": "b"})
        store.add_approval(ApprovalId("ap-b"), rid_b_ap, ApprovalKind.DIRECTION, "B Dir", "b", h)
        ov_b = svc.project_overview(ProjectId("B"))
        assert ov_b.active_slot is not None and ov_b.active_slot.project_id == ProjectId("A")
        dec = svc.decide_approval(
            ApprovalId("ap-b"),
            rid_b_ap,
            h,
            Decision.APPROVE,
            expected_version=store.load_run(rid_b_ap).version,
        )
        assert dec.decision is Decision.APPROVE

        # Queue C and D in FIFO order.
        rid_c = svc.start_run(ProjectId("C"), on_busy=ConflictChoice.QUEUE)
        rid_d = svc.start_run(ProjectId("D"), on_busy=ConflictChoice.QUEUE)
        assert [q.project_id for q in svc.queue_snapshot()] == [ProjectId("C"), ProjectId("D")]

        # Release A -> C runs, then D runs, strictly one at a time.
        gate_release.set()
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if (
                store.load_run(rid_a).status.state is RunState.COMPLETED
                and store.list_runs(ProjectId("C"))
                and store.load_run(rid_c).status.state is RunState.COMPLETED
                and store.list_runs(ProjectId("D"))
                and store.load_run(rid_d).status.state is RunState.COMPLETED
            ):
                break
            time.sleep(0.05)
        assert store.load_run(rid_a).status.state is RunState.COMPLETED
        assert store.load_run(rid_c).status.state is RunState.COMPLETED
        assert store.load_run(rid_d).status.state is RunState.COMPLETED
        assert svc.queue_snapshot() == ()

        # Also verify PAUSE_OTHER switches cleanly from a newly started A2 to B2.
        gate_started.clear()
        gate_release.clear()
        rid_a2 = svc.start_run(ProjectId("A"))
        assert gate_started.wait(timeout=3.0)
        rid_d2 = svc.start_run(ProjectId("D"), on_busy=ConflictChoice.PAUSE_OTHER, wait=True)
        assert store.load_run(rid_a2).status.state is RunState.PAUSED
        assert store.load_run(rid_d2).status.state is RunState.COMPLETED
    finally:
        gate_release.set()
        svc.shutdown()
        store.close()


def test_dashboard_relocate_missing_project_and_forget(tmp_path: Path) -> None:
    store = SqliteStore.open(tmp_path / "ark.db")
    sb = FakeSandboxProvider()
    repo = FakeProjectRepo({"a.txt": b"v1"})
    svc = DashboardService(store=store, sandboxes=sb, repo_factory=lambda _p: repo)
    srv = DashboardServer(svc, host="127.0.0.1", port=0)
    try:
        orig_dir = tmp_path / "orig"
        moved_dir = tmp_path / "moved"
        orig_dir.mkdir()
        pid = ProjectId("pm")
        register_project(store, pid, "Movable", orig_dir)
        store.add_run(
            RunId("rm"),
            pid,
            RunStatus(RunState.BUILD),
            {TaskId("t1"): TaskStatus(TaskState.IMPLEMENTING)},
            [Event("run.started", {"task_id": "t1", "tip": repo.tip()})],
        )
        orig_dir.rename(moved_dir)
        srv.start()

        parsed = urllib.parse.urlparse(srv.start_url)
        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
        conn.request("GET", f"/?{parsed.query}", headers={"Host": srv.expected_host})
        r0 = conn.getresponse()
        r0.read()
        m_c = re.search(r"ark_session=([^;]+)", r0.getheader("Set-Cookie") or "")
        assert m_c is not None
        cookie = f"ark_session={m_c.group(1)}"
        conn.close()

        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
        conn.request("GET", "/projects/pm", headers={"Host": srv.expected_host, "Cookie": cookie})
        page = conn.getresponse().read().decode("utf-8")
        conn.close()
        assert RecoveryActionKind.MARK_PROJECT_MISSING.value in page
        m_csrf = re.search(r'name="csrf_token" value="([^"]+)"', page)
        assert m_csrf is not None
        csrf = m_csrf.group(1)

        form = urllib.parse.urlencode({"csrf_token": csrf, "new_path": str(moved_dir)}).encode()
        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
        conn.request(
            "POST",
            "/projects/pm/relocate",
            body=form,
            headers={
                "Host": srv.expected_host,
                "Cookie": cookie,
                "Origin": srv.origin,
                "Content-Type": "application/x-www-form-urlencoded",
                "Content-Length": str(len(form)),
            },
        )
        r_rel = conn.getresponse()
        r_rel.read()
        conn.close()
        assert r_rel.status == 303
        assert svc.list_projects()[0].path == str(moved_dir)

        # Forget project via HTTP POST removes DB records, keeps moved_dir on disk.
        forget_form = urllib.parse.urlencode({"csrf_token": csrf}).encode()
        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
        conn.request(
            "POST",
            "/projects/pm/forget",
            body=forget_form,
            headers={
                "Host": srv.expected_host,
                "Cookie": cookie,
                "Origin": srv.origin,
                "Content-Type": "application/x-www-form-urlencoded",
                "Content-Length": str(len(forget_form)),
            },
        )
        r_f = conn.getresponse()
        r_f.read()
        conn.close()
        assert r_f.status == 303
        assert svc.list_projects() == []
        assert moved_dir.is_dir()
    finally:
        srv.stop()
        store.close()


def test_s18_bug_fixes_sync_slot_duplicate_queue_empty_relocate_and_missing_start(
    tmp_path: Path,
) -> None:
    sync_entered = threading.Event()
    sync_release = threading.Event()

    class _SyncBlockingProvider(FakeSandboxProvider):
        def create(self, spec: SandboxSpec):  # type: ignore[override]
            sb = super().create(spec)
            if spec.run_id != RunId("skip") and not sync_entered.is_set():
                sync_entered.set()
                sync_release.wait(timeout=5.0)
            return sb

    store = SqliteStore.open(tmp_path / "ark.db")
    sb = _SyncBlockingProvider()
    repos: dict[Path, FakeProjectRepo] = {}

    def _repo_for(p: Path) -> FakeProjectRepo:
        if p not in repos:
            repos[p] = FakeProjectRepo({"a.txt": b"v1"})
        return repos[p]

    svc = DashboardService(store=store, sandboxes=sb, repo_factory=_repo_for)
    try:
        a_dir = tmp_path / "A"
        b_dir = tmp_path / "B"
        c_dir = tmp_path / "C"
        a_dir.mkdir()
        b_dir.mkdir()
        c_dir.mkdir()
        register_project(store, ProjectId("A"), "A", a_dir)
        register_project(store, ProjectId("B"), "B", b_dir)
        register_project(store, ProjectId("C"), "C", c_dir)

        # Bug 2: wait=True must hold the working slot against concurrent callers.
        t = threading.Thread(target=svc.start_run, args=(ProjectId("A"),), kwargs={"wait": True})
        t.start()
        assert sync_entered.wait(timeout=3.0)
        assert svc.active_slot() is not None
        assert svc.active_slot().project_id == ProjectId("A")  # type: ignore[union-attr]
        with pytest.raises(SlotBusy):
            svc.start_run(ProjectId("B"))

        # Bug 1: queueing the same project twice must be refused with StaleState.
        svc.start_run(ProjectId("B"), on_busy=ConflictChoice.QUEUE)
        with pytest.raises(StaleState, match="already queued"):
            svc.start_run(ProjectId("B"), on_busy=ConflictChoice.QUEUE)

        sync_release.set()
        t.join(timeout=5.0)

        # Wait for queued B to finish (also verifies wait=True exit dispatches queue!).
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            b_runs = store.list_runs(ProjectId("B"))
            if b_runs and b_runs[0].status.state is RunState.COMPLETED:
                break
            time.sleep(0.05)
        b_runs = store.list_runs(ProjectId("B"))
        assert b_runs and b_runs[0].status.state is RunState.COMPLETED

        # Bug 3: relocate_project must refuse empty or relative paths.
        with pytest.raises(ValueError, match="absolute"):
            svc.relocate_project(ProjectId("C"), Path(""))
        with pytest.raises(ValueError, match="absolute"):
            svc.relocate_project(ProjectId("C"), Path("."))

        # Bug 5: start_run must refuse missing project directory synchronously.
        c_dir.rmdir()
        with pytest.raises(ValueError, match="missing"):
            svc.start_run(ProjectId("C"))
    finally:
        sync_release.set()
        svc.shutdown()
        store.close()
