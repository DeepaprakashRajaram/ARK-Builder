"""Process-kill crash recovery tests for `GitProjectRepo` (S1.5 Step 4)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from tests.git_repo_contract import untar_bytes

from ark.adapters.git_repo import GitProjectRepo, init_git_repo
from ark.cli.bootstrap import resolve_host_executable
from ark.domain.errors import StaleState
from ark.domain.ids import AttemptId, CommitId
from ark.domain.recovery import RecoveryActionKind, RecoveryFacts, decide_recovery
from ark.domain.values import ValidatedTree

SRC_ROOT = Path(__file__).resolve().parents[1] / "src"
GIT_EXE = str(resolve_host_executable("git"))


@pytest.fixture(scope="module")
def _base_v1_repo(tmp_path_factory: pytest.TempPathFactory) -> Path:
    base = tmp_path_factory.mktemp("crash_base_v1") / "proj"
    init_git_repo(base, {"a.txt": b"v1", "b.txt": b"keep"}, git_path=GIT_EXE)
    return base


def _clone_base(base: Path, dest: Path) -> GitProjectRepo:
    shutil.copytree(base, dest)
    return GitProjectRepo(dest, git_path=GIT_EXE)


def _assert_user_bytes_preserved(
    proj: Path, repo: GitProjectRepo, expected: dict[str, bytes]
) -> None:
    """Verify every byte the user wrote is on disk or reachable from a Git ref."""
    out = subprocess.check_output([GIT_EXE, "-C", str(proj), "show-ref", "--head"], text=True)
    cids = {CommitId(ln.split(" ", 1)[0]) for ln in out.splitlines() if ln.strip()}
    ref_files = [untar_bytes(repo.archive(cid)) for cid in cids]
    for rel, data in expected.items():
        disk = proj / rel
        if disk.is_file() and disk.read_bytes() == data:
            continue
        assert any(files.get(rel) == data for files in ref_files), (
            f"User bytes for {rel!r} lost from both disk and all Git refs"
        )


def _run_crash_child(proj: Path, script_body: str) -> subprocess.CompletedProcess[str]:
    code = (
        "import os\n"
        "from pathlib import Path\n"
        "from ark.adapters.git_repo import GitProjectRepo\n"
        "from ark.domain.ids import AttemptId, CommitId\n"
        "from ark.domain.values import ValidatedTree\n"
        f"{script_body}\n"
    )
    return subprocess.run(
        [sys.executable, "-c", code],
        env={**os.environ, "PYTHONPATH": str(SRC_ROOT)},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


@pytest.mark.parametrize(
    "crash_point",
    [
        "accept.before_branch_move",
        "accept.after_branch_move",
        "accept.before_worktree_ref",
    ],
)
def test_crash_during_accept_recovers_and_repeats_cleanly(tmp_path: Path, crash_point: str) -> None:
    proj = tmp_path / "proj"
    repo = init_git_repo(proj, {"a.txt": b"old"}, git_path=GIT_EXE)
    tip0 = repo.tip()
    cand = repo.stage_candidate(
        ValidatedTree({"a.txt": b"new", "b.txt": b"added"}), AttemptId("c1")
    )

    child_script = (
        f"def crash(pt):\n"
        f"    if pt == {crash_point!r}:\n"
        f"        os._exit(77)\n"
        f"r = GitProjectRepo(Path({str(proj)!r}), git_path={GIT_EXE!r}, fault=crash)\n"
        f"r.accept(CommitId({cand!r}), CommitId({tip0!r}))\n"
    )
    proc = _run_crash_child(proj, child_script)
    assert proc.returncode == 77, proc.stderr

    reopened = GitProjectRepo(proj, git_path=GIT_EXE)
    assert reopened.tip() in (tip0, cand)
    reopened.finish_worktree_sync()
    reopened.accept(cand, tip0)
    assert reopened.tip() == cand
    assert reopened.worktree_commit() == cand
    assert (proj / "a.txt").read_bytes() == b"new"
    assert (proj / "b.txt").read_bytes() == b"added"


@pytest.mark.parametrize(
    "crash_point",
    [
        "rollback.before_save_ref",
        "rollback.before_branch_move",
        "rollback.after_branch_move",
        "rollback.before_worktree_ref",
    ],
)
def test_crash_during_rollback_recovers_and_preserves_old_tip(
    tmp_path: Path, crash_point: str
) -> None:
    proj = tmp_path / "proj"
    repo = init_git_repo(proj, {"a.txt": b"v1"}, git_path=GIT_EXE)
    tip0 = repo.tip()
    c1 = repo.stage_candidate(ValidatedTree({"a.txt": b"v2"}), AttemptId("a1"))
    repo.accept(c1, tip0)

    child_script = (
        f"def crash(pt):\n"
        f"    if pt == {crash_point!r}:\n"
        f"        os._exit(78)\n"
        f"r = GitProjectRepo(Path({str(proj)!r}), git_path={GIT_EXE!r}, fault=crash)\n"
        f"r.rollback(CommitId({tip0!r}))\n"
    )
    proc = _run_crash_child(proj, child_script)
    assert proc.returncode == 78, proc.stderr

    reopened = GitProjectRepo(proj, git_path=GIT_EXE)
    assert reopened.tip() in (c1, tip0)
    reopened.finish_worktree_sync()
    if reopened.tip() != tip0:
        ref_name = reopened.rollback(tip0)
        assert reopened.resolve_ref(ref_name) == c1
    else:
        assert reopened.resolve_ref("refs/ark/replaced/1") == c1
    assert reopened.tip() == tip0
    assert reopened.worktree_commit() == tip0
    assert (proj / "a.txt").read_bytes() == b"v1"


@pytest.mark.parametrize(
    "crash_point",
    [
        "set_aside.after_user_ref",
        "set_aside.before_worktree_ref",
    ],
)
def test_crash_during_set_aside_never_loses_user_work(tmp_path: Path, crash_point: str) -> None:
    proj = tmp_path / "proj"
    repo = init_git_repo(proj, {"a.txt": b"accepted"}, git_path=GIT_EXE)
    tip0 = repo.tip()
    (proj / "a.txt").write_bytes(b"user-edit")
    (proj / "notes.txt").write_bytes(b"user-note")

    child_script = (
        f"def crash(pt):\n"
        f"    if pt == {crash_point!r}:\n"
        f"        os._exit(79)\n"
        f"r = GitProjectRepo(Path({str(proj)!r}), git_path={GIT_EXE!r}, fault=crash)\n"
        f"r.set_aside(CommitId({tip0!r}))\n"
    )
    proc = _run_crash_child(proj, child_script)
    assert proc.returncode == 79, proc.stderr

    reopened = GitProjectRepo(proj, git_path=GIT_EXE)
    assert reopened.tip() == tip0
    saved_cid = reopened.resolve_ref("refs/ark/user/1")
    assert saved_cid is not None
    saved_files = untar_bytes(reopened.archive(saved_cid))
    assert saved_files["a.txt"] == b"user-edit"
    assert saved_files["notes.txt"] == b"user-note"

    reopened.finish_worktree_sync()
    reopened.set_aside(tip0)
    assert (proj / "a.txt").read_bytes() == b"accepted"
    assert not (proj / "notes.txt").exists()


def test_finish_worktree_sync_refuses_to_overwrite_user_edit(tmp_path: Path) -> None:
    from ark.domain.errors import StaleState

    proj = tmp_path / "proj"
    repo = init_git_repo(proj, {"a.txt": b"v1"}, git_path=GIT_EXE)
    tip0 = repo.tip()
    cand = repo.stage_candidate(ValidatedTree({"a.txt": b"v2"}), AttemptId("c1"))
    proc = _run_crash_child(
        proj,
        "def crash(pt):\n"
        "    if pt == 'accept.after_branch_move':\n"
        "        os._exit(77)\n"
        f"r = GitProjectRepo(Path({str(proj)!r}), git_path={GIT_EXE!r}, fault=crash)\n"
        f"r.accept(CommitId({cand!r}), CommitId({tip0!r}))\n",
    )
    assert proc.returncode == 77
    (proj / "a.txt").write_bytes(b"user-edited-after-crash")
    reopened = GitProjectRepo(proj, git_path=GIT_EXE)
    with pytest.raises(StaleState, match="user edit"):
        reopened.finish_worktree_sync()
    assert (proj / "a.txt").read_bytes() == b"user-edited-after-crash"


def test_g2_crash_after_branch_move_is_not_user_edit_and_accept_finishes_sync(
    tmp_path: Path,
) -> None:
    from ark.domain.recovery import RecoveryActionKind, RecoveryFacts, decide_recovery

    proj = tmp_path / "proj"
    repo = init_git_repo(proj, {"a.txt": b"old"}, git_path=GIT_EXE)
    tip0 = repo.tip()
    cand = repo.stage_candidate(
        ValidatedTree({"a.txt": b"new", "b.txt": b"added"}), AttemptId("c1")
    )

    proc = _run_crash_child(
        proj,
        "def crash(pt):\n"
        "    if pt == 'accept.after_branch_move':\n"
        "        os._exit(77)\n"
        f"r = GitProjectRepo(Path({str(proj)!r}), git_path={GIT_EXE!r}, fault=crash)\n"
        f"r.accept(CommitId({cand!r}), CommitId({tip0!r}))\n",
    )
    assert proc.returncode == 77

    reopened = GitProjectRepo(proj, git_path=GIT_EXE)
    insp = reopened.inspect(known_tip=cand)
    assert insp.edited == ()
    assert insp.added == ()
    assert insp.deleted == ()
    action = decide_recovery(
        RecoveryFacts(
            project_dir_exists=True,
            inspection=insp,
            candidate_commit=cand,
            candidate_verified=True,
            task_done_recorded=False,
        )
    )
    assert action.kind == RecoveryActionKind.RECORD_TASK_DONE
    assert action.needs_worktree_sync is True

    # Repeating accept finishes the folder update before returning
    reopened.accept(cand, tip0)
    assert reopened.worktree_commit() == cand
    assert (proj / "a.txt").read_bytes() == b"new"
    assert (proj / "b.txt").read_bytes() == b"added"


@pytest.mark.parametrize(
    "crash_point",
    [
        "accept.before_branch_move",
        "accept.after_branch_move",
        "accept.before_worktree_ref",
        "write.before_replace",
    ],
)
def test_recovery_decision_for_every_accept_crash_point(
    tmp_path: Path, _base_v1_repo: Path, crash_point: str
) -> None:
    proj = tmp_path / "proj"
    repo = _clone_base(_base_v1_repo, proj)
    tip0 = repo.tip()
    cand = repo.stage_candidate(ValidatedTree({"a.txt": b"v2", "c.txt": b"new"}), AttemptId("rec1"))
    proc = _run_crash_child(
        proj,
        f"def crash(pt):\n"
        f"    if pt == {crash_point!r}:\n"
        f"        os._exit(77)\n"
        f"r = GitProjectRepo(Path({str(proj)!r}), git_path={GIT_EXE!r}, fault=crash)\n"
        f"r.accept(CommitId({cand!r}), CommitId({tip0!r}))\n",
    )
    assert proc.returncode == 77, proc.stderr

    reopened = GitProjectRepo(proj, git_path=GIT_EXE)
    insp = reopened.inspect(known_tip=tip0)
    action = decide_recovery(
        RecoveryFacts(
            project_dir_exists=True,
            inspection=insp,
            candidate_commit=cand,
            candidate_verified=True,
            task_done_recorded=False,
        )
    )
    if action.kind == RecoveryActionKind.REPEAT_ACCEPT:
        reopened.accept(cand, tip0)
    elif action.kind == RecoveryActionKind.RECORD_TASK_DONE:
        if action.needs_worktree_sync:
            reopened.finish_worktree_sync()
    elif action.kind == RecoveryActionKind.PAUSE_FOR_USER_EDITS:
        # After accept.after_branch_move or write.before_replace, known_tip=tip0 sees cur_tip=cand.
        assert reopened.tip() == cand
        reopened.finish_worktree_sync()
    else:
        pytest.fail(f"Unexpected recovery action: {action}")

    assert reopened.tip() == cand
    assert reopened.worktree_commit() == cand
    assert (proj / "a.txt").read_bytes() == b"v2"
    assert (proj / "c.txt").read_bytes() == b"new"


@pytest.mark.parametrize(
    "crash_point",
    [
        "rollback.before_save_ref",
        "rollback.before_branch_move",
        "rollback.after_branch_move",
        "rollback.before_worktree_ref",
        "write.before_replace",
    ],
)
def test_recovery_and_keep_or_set_aside_after_rollback_crash(
    tmp_path: Path, _base_v1_repo: Path, crash_point: str
) -> None:
    proj = tmp_path / "proj"
    repo = _clone_base(_base_v1_repo, proj)
    tip0 = repo.tip()
    c1 = repo.stage_candidate(ValidatedTree({"a.txt": b"v2", "b.txt": b"keep"}), AttemptId("r1"))
    repo.accept(c1, tip0)

    proc = _run_crash_child(
        proj,
        f"def crash(pt):\n"
        f"    if pt == {crash_point!r}:\n"
        f"        os._exit(78)\n"
        f"r = GitProjectRepo(Path({str(proj)!r}), git_path={GIT_EXE!r}, fault=crash)\n"
        f"r.rollback(CommitId({tip0!r}))\n",
    )
    assert proc.returncode == 78, proc.stderr

    reopened = GitProjectRepo(proj, git_path=GIT_EXE)
    insp = reopened.inspect()
    assert insp.edited == () and insp.added == () and insp.deleted == ()
    if reopened.tip() != tip0:
        reopened.rollback(tip0)
    else:
        reopened.finish_worktree_sync()
    assert (proj / "a.txt").read_bytes() == b"v1"
    _assert_user_bytes_preserved(proj, reopened, {"a.txt": b"v1", "b.txt": b"keep"})


@pytest.mark.parametrize(
    "choice",
    ["keep", "set_aside"],
)
def test_keep_and_set_aside_after_accept_crash_preserve_all_content(
    tmp_path: Path, _base_v1_repo: Path, choice: str
) -> None:
    proj = tmp_path / "proj"
    repo = _clone_base(_base_v1_repo, proj)
    tip0 = repo.tip()
    cand = repo.stage_candidate(
        ValidatedTree({"a.txt": b"verified", "b.txt": b"keep"}), AttemptId("k1")
    )

    proc = _run_crash_child(
        proj,
        "def crash(pt):\n"
        "    if pt == 'accept.after_branch_move':\n"
        "        os._exit(77)\n"
        f"r = GitProjectRepo(Path({str(proj)!r}), git_path={GIT_EXE!r}, fault=crash)\n"
        f"r.accept(CommitId({cand!r}), CommitId({tip0!r}))\n",
    )
    assert proc.returncode == 77

    # User writes a note before recovery runs
    (proj / "user_note.txt").write_bytes(b"important-user-bytes")
    reopened = GitProjectRepo(proj, git_path=GIT_EXE)
    if choice == "keep":
        kept_cid = reopened.keep("User", "user@local")
        assert reopened.tip() == kept_cid
        assert reopened.worktree_commit() == kept_cid
        assert (proj / "a.txt").read_bytes() == b"verified"
        assert (proj / "user_note.txt").read_bytes() == b"important-user-bytes"
        kept_files = untar_bytes(reopened.archive(kept_cid))
        assert kept_files["a.txt"] == b"verified"
        assert kept_files["user_note.txt"] == b"important-user-bytes"
    else:
        user_ref = reopened.set_aside(CommitId(cand))
        assert reopened.resolve_ref(user_ref) is not None
        assert reopened.tip() == cand
        assert (proj / "a.txt").read_bytes() == b"verified"
    _assert_user_bytes_preserved(
        proj, reopened, {"user_note.txt": b"important-user-bytes", "a.txt": b"verified"}
    )


@pytest.mark.parametrize(
    ("fault_point", "race_kind"),
    [
        ("accept.before_branch_move", "create"),
        ("accept.before_branch_move", "edit"),
        ("accept.before_branch_move", "delete"),
        ("write.before_replace", "create"),
        ("write.before_replace", "edit"),
        ("rollback.before_branch_move", "edit"),
    ],
)
def test_race_user_modifies_during_operation_never_clobbered(
    tmp_path: Path, _base_v1_repo: Path, fault_point: str, race_kind: str
) -> None:
    proj = tmp_path / "proj"
    repo = _clone_base(_base_v1_repo, proj)
    tip0 = repo.tip()
    cand = repo.stage_candidate(
        ValidatedTree({"a.txt": b"v2", "b.txt": b"keep", "new.txt": b"cand-new"}),
        AttemptId("race1"),
    )
    if fault_point.startswith("rollback"):
        repo.accept(cand, tip0)

    def race_fault(pt: str) -> None:
        if pt != fault_point:
            return
        if race_kind == "create":
            (proj / "new.txt").write_bytes(b"user-created-mid-op")
        elif race_kind == "edit":
            (proj / "a.txt").write_bytes(b"user-edited-mid-op")
        elif race_kind == "delete":
            (proj / "b.txt").unlink(missing_ok=True)

    r_race = GitProjectRepo(proj, git_path=GIT_EXE, fault=race_fault)
    if fault_point.startswith("rollback"):
        with pytest.raises(StaleState):
            r_race.rollback(tip0)
        assert (proj / "a.txt").read_bytes() == b"user-edited-mid-op"
    else:
        with pytest.raises(StaleState):
            r_race.accept(cand, tip0)
        if race_kind == "create":
            assert (proj / "new.txt").read_bytes() == b"user-created-mid-op"
        elif race_kind == "edit":
            assert (proj / "a.txt").read_bytes() == b"user-edited-mid-op"
        elif race_kind == "delete":
            assert not (proj / "b.txt").exists()
