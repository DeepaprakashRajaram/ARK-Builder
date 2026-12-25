"""Contract and SEC-08 security tests for `GitProjectRepo` (S1.5)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from tests.git_repo_contract import ProjectRepoContract, untar_bytes

from ark.adapters.git_repo import GitProjectRepo, init_git_repo
from ark.cli.bootstrap import resolve_host_executable
from ark.domain.errors import StaleState
from ark.domain.ids import AttemptId, CommitId
from ark.domain.values import ValidatedTree

ARK_REPO_ROOT = Path(__file__).resolve().parents[1].resolve()
GIT_EXE = str(resolve_host_executable("git"))


@pytest.fixture(scope="module")
def _base_contract_repo(tmp_path_factory: pytest.TempPathFactory) -> Path:
    base = tmp_path_factory.mktemp("contract_base") / "proj"
    init_git_repo(base, {"init.txt": b"init"}, git_path=GIT_EXE)
    exclude = base / ".git" / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    exclude.write_text("*.log\n*.tmp\nnew.txt\n", encoding="utf-8")
    return base


class _GitHarness:
    def __init__(self, root: Path, base_repo: Path) -> None:
        assert not root.resolve().is_relative_to(ARK_REPO_ROOT), (
            f"Git test must use temp folder outside ARK repo: {root}"
        )
        self.root = root
        shutil.copytree(base_repo, root)
        self.repo = GitProjectRepo(root, git_path=GIT_EXE)
        self._user_written: dict[str, bytes] = {}

    def read_disk(self, rel: str) -> bytes | None:
        p = self.root / rel
        return p.read_bytes() if p.is_file() else None

    def write_disk(self, rel: str, data: bytes | None) -> None:
        p = self.root / rel
        if data is None:
            self._user_written.pop(rel, None)
            if p.exists():
                p.unlink()
        else:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
            self._user_written[rel] = data

    def verify_user_work_preserved(self) -> None:
        if not self._user_written:
            return
        out = subprocess.check_output(
            [GIT_EXE, "-C", str(self.root), "show-ref", "--head"], text=True
        )
        cids = {CommitId(ln.split(" ", 1)[0]) for ln in out.splitlines() if ln.strip()}
        ref_files = [untar_bytes(self.repo.archive(cid)) for cid in cids]
        for rel, data in self._user_written.items():
            disk = self.read_disk(rel)
            if disk == data:
                continue
            assert any(files.get(rel) == data for files in ref_files), (
                f"User bytes for {rel!r} lost from disk and all Git refs"
            )

    def add_ignored(self, rel: str, data: bytes) -> None:
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)

    def add_unsaveable(self, rel: str) -> None:
        p = self.root / rel
        nested_git = p / ".git"
        nested_git.mkdir(parents=True)

    def ref_tip(self, ref_name: str) -> CommitId | None:
        return self.repo.resolve_ref(ref_name)

    def external_commit(self, files: dict[str, bytes]) -> CommitId:
        git_exe = GIT_EXE
        for rel, data in files.items():
            p = self.root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
        subprocess.run([git_exe, "-C", str(self.root), "add", "-A"], check=True)
        subprocess.run(
            [
                git_exe,
                "-C",
                str(self.root),
                "-c",
                "user.name=User",
                "-c",
                "user.email=user@local",
                "commit",
                "-m",
                "external",
            ],
            check=True,
        )
        return self.repo.tip()


class TestGitProjectRepo(ProjectRepoContract):
    """Run `ProjectRepoContract` against real `GitProjectRepo` in temp folders."""

    @pytest.fixture
    def harness(self, tmp_path: Path, _base_contract_repo: Path) -> Iterator[_GitHarness]:
        h = _GitHarness(tmp_path / "proj", _base_contract_repo)
        yield h
        h.verify_user_work_preserved()


def test_sec08_planted_hooks_never_run(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    repo = init_git_repo(proj, {"a.txt": b"1"}, git_path=GIT_EXE)
    marker = tmp_path / "hook_ran"
    hooks_dir = proj / ".git" / "hooks"
    hooks_dir.mkdir(parents=True, exist_ok=True)
    for hook_name in ("pre-commit", "post-commit", "update", "reference-transaction"):
        hook = hooks_dir / hook_name
        hook.write_text(f"#!/bin/sh\necho ran > {marker}\nexit 1\n", encoding="utf-8")
        if sys.platform != "win32":
            hook.chmod(0o755)
    c1 = repo.stage_candidate(ValidatedTree({"a.txt": b"2"}), AttemptId("h1"))
    repo.accept(c1, repo.tip())
    repo.keep("Alice", "alice@example.com")
    assert not marker.exists()


@pytest.mark.parametrize(
    "bad_section",
    [
        "[filter \"evil\"]\n\tsmudge = python -c \"open('x','w')\"\n\tclean = cat\n",
        '[core]\n\tfsmonitor = python -c "print(1)"\n',
        "[alias]\n\tco = !echo pwned\n",
        "[include]\n\tpath = ../evil.cfg\n",
        "[core]\n\tsshCommand = evil\n",
        "[core]\n\tworktree = ../other\n",
    ],
)
def test_sec08_hostile_repo_config_refused(tmp_path: Path, bad_section: str) -> None:
    proj = tmp_path / "proj"
    init_git_repo(proj, {"a.txt": b"1"}, git_path=GIT_EXE)
    cfg = proj / ".git" / "config"
    cfg.write_text(cfg.read_text(encoding="utf-8") + "\n" + bad_section, encoding="utf-8")
    with pytest.raises(ValueError, match="forbidden git config"):
        GitProjectRepo(proj, git_path=GIT_EXE)


def test_sec08_git_file_pointer_refused(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / ".git").write_text("gitdir: ../elsewhere\n", encoding="utf-8")
    with pytest.raises(ValueError, match="real directory"):
        GitProjectRepo(proj, git_path=GIT_EXE)


def test_sec08_planted_git_exe_and_hostile_env_ignored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proj = tmp_path / "proj"
    init_git_repo(proj, {"a.txt": b"1"}, git_path=GIT_EXE)
    marker = tmp_path / "evil_git_ran"
    cwd_dir = tmp_path / "cwd"
    cwd_dir.mkdir()
    evil_git = cwd_dir / ("git.exe" if sys.platform == "win32" else "git")
    evil_git.write_text("not-real-git", encoding="utf-8")

    hostile_cfg = tmp_path / "hostile_gitconfig"
    hostile_cfg.write_text(f"[alias]\n\trev-parse = !echo pwn > {marker}\n", encoding="utf-8")

    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)
    monkeypatch.chdir(cwd_dir)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(hostile_cfg))
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", str(hostile_cfg))
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "wrong_git"))

    resolved = resolve_host_executable("git")
    assert resolved.parent != cwd_dir
    r2 = GitProjectRepo(proj, git_path=str(resolved))
    c1 = r2.stage_candidate(ValidatedTree({"a.txt": b"2"}), AttemptId("e1"))
    r2.accept(c1, r2.tip())
    assert not marker.exists()


def test_sec08_archive_ignores_export_ignore_and_subst(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    repo = init_git_repo(proj, {"secret.txt": b"raw-$Id$-bytes"}, git_path=GIT_EXE)
    # Directly place .gitattributes in a commit via keep()
    (proj / ".gitattributes").write_text(
        "secret.txt export-ignore export-subst\n", encoding="utf-8"
    )
    cid = repo.keep("ARK", "ark@local")
    files = untar_bytes(repo.archive(cid))
    assert files == {"secret.txt": b"raw-$Id$-bytes"}


def test_sec08_lock_file_waits_and_never_deletes(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    init_git_repo(proj, {"a.txt": b"1"}, git_path=GIT_EXE)
    lock = proj / ".git" / "index.lock"
    lock.write_text("held", encoding="utf-8")
    r_fast = GitProjectRepo(proj, git_path=GIT_EXE, lock_timeout_s=0.3)
    with pytest.raises(RuntimeError, match=r"index\.lock"):
        r_fast.stage_candidate(ValidatedTree({"a.txt": b"2"}), AttemptId("l1"))
    assert lock.exists()


def test_keep_records_author_metadata(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    repo = init_git_repo(proj, {"a.txt": b"1"}, git_path=GIT_EXE)
    (proj / "a.txt").write_text("edited", encoding="utf-8")
    cid = repo.keep("Bob Builder", "bob@example.com")
    out = subprocess.check_output(
        [GIT_EXE, "-C", str(proj), "log", "-1", "--format=%an <%ae>", cid],
        text=True,
    ).strip()
    assert out == "Bob Builder <bob@example.com>"


def test_no_symlink_follow_when_writing_to_project_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proj = tmp_path / "proj"
    repo = init_git_repo(proj, {"a.txt": b"1"}, git_path=GIT_EXE)
    outside = tmp_path / "outside"
    outside.mkdir()
    link_dir = proj / "sub"
    try:
        if sys.platform == "win32":
            import _winapi

            _winapi.CreateJunction(str(outside), str(link_dir))
        else:
            os.symlink(outside, link_dir, target_is_directory=True)
    except OSError:
        link_dir.mkdir(exist_ok=True)
        from ark.adapters.git_repo import repo as git_repo_mod

        orig = git_repo_mod.is_link_or_junction

        def _fake_link(p: Path) -> bool:
            return True if p == link_dir else orig(p)

        monkeypatch.setattr(git_repo_mod, "is_link_or_junction", _fake_link)
    tip0 = repo.tip()
    cand = repo.stage_candidate(
        ValidatedTree({"a.txt": b"1", "sub/pwn.txt": b"x"}), AttemptId("s1")
    )
    with pytest.raises((StaleState, ValueError)):
        repo.accept(cand, tip0)
    assert not (outside / "pwn.txt").exists()


def test_g1_init_git_repo_refuses_non_empty_directory(tmp_path: Path) -> None:
    proj = tmp_path / "existing"
    proj.mkdir()
    thesis = proj / "thesis.txt"
    thesis.write_text("my thesis", encoding="utf-8")
    with pytest.raises(ValueError, match="not empty"):
        init_git_repo(proj, {"README.md": b"ark"}, git_path=GIT_EXE)
    assert thesis.read_text(encoding="utf-8") == "my thesis"
    assert not (proj / ".git").exists()

    # Also refuse an existing git repository
    repo_dir = tmp_path / "already_repo"
    r0 = init_git_repo(repo_dir, {"keep.txt": b"v1"}, git_path=GIT_EXE)
    tip0 = r0.tip()
    with pytest.raises(ValueError, match="not empty"):
        init_git_repo(repo_dir, {"README.md": b"overwrite"}, git_path=GIT_EXE)
    assert r0.tip() == tip0
    assert (repo_dir / "keep.txt").read_bytes() == b"v1"


def test_g6_committed_file_matching_gitignore_is_not_ignored(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    repo = init_git_repo(proj, {"init.txt": b"1"}, git_path=GIT_EXE)
    tip0 = repo.tip()
    c1 = repo.stage_candidate(
        ValidatedTree({".gitignore": b"*.log\n", "tests/sample.log": b"logdata"}),
        AttemptId("a1"),
    )
    repo.accept(c1, tip0)
    insp = repo.inspect(known_tip=c1)
    assert insp.deleted == ()
    assert "tests/sample.log" not in insp.ignored
    c2 = repo.stage_candidate(
        ValidatedTree({".gitignore": b"*.log\n", "tests/sample.log": b"logdata2"}),
        AttemptId("a2"),
    )
    repo.accept(c2, c1)
    assert (proj / "tests" / "sample.log").read_bytes() == b"logdata2"


def test_g7_set_aside_returns_to_last_accepted_after_user_commits_and_branch_switch(
    tmp_path: Path,
) -> None:
    proj = tmp_path / "proj"
    repo = init_git_repo(proj, {"a.txt": b"accepted"}, git_path=GIT_EXE)
    last_accepted = repo.tip()
    git_exe = GIT_EXE

    # User creates a branch, commits on it, and edits a file
    subprocess.run([git_exe, "-C", str(proj), "checkout", "-b", "user-feat"], check=True)
    (proj / "a.txt").write_bytes(b"user-commit")
    subprocess.run([git_exe, "-C", str(proj), "add", "a.txt"], check=True)
    subprocess.run(
        [
            git_exe,
            "-C",
            str(proj),
            "-c",
            "user.name=U",
            "-c",
            "user.email=u@local",
            "commit",
            "-m",
            "user",
        ],
        check=True,
    )
    (proj / "dirty.txt").write_bytes(b"unsaved")

    insp = repo.inspect(known_tip=last_accepted)
    assert insp.unknown_commits is True

    user_ref = repo.set_aside(last_accepted)
    assert repo.tip() == last_accepted
    assert (proj / "a.txt").read_bytes() == b"accepted"
    assert not (proj / "dirty.txt").exists()
    head_ref = subprocess.check_output(
        [git_exe, "-C", str(proj), "symbolic-ref", "HEAD"], text=True
    ).strip()
    assert head_ref == "refs/heads/main"
    saved_cid = repo.resolve_ref(user_ref)
    assert saved_cid is not None
    assert untar_bytes(repo.archive(saved_cid))["dirty.txt"] == b"unsaved"


def test_g10_git_status_is_clean_after_accept(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    repo = init_git_repo(proj, {"a.txt": b"1"}, git_path=GIT_EXE)
    tip0 = repo.tip()
    cand = repo.stage_candidate(ValidatedTree({"a.txt": b"2", "b.txt": b"3"}), AttemptId("a1"))
    repo.accept(cand, tip0)
    status = subprocess.check_output(
        [GIT_EXE, "-C", str(proj), "status", "--porcelain"], text=True
    ).strip()
    assert status == ""


def test_g11_ignored_folder_with_nested_git_does_not_block(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    repo = init_git_repo(proj, {".gitignore": b"node_modules/\n", "a.txt": b"1"}, git_path=GIT_EXE)
    (proj / "node_modules" / "pkg" / ".git").mkdir(parents=True)
    (proj / "node_modules" / "pkg" / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    tip0 = repo.tip()
    insp = repo.inspect(known_tip=tip0)
    assert insp.unsaveable == ()
    cand = repo.stage_candidate(
        ValidatedTree({".gitignore": b"node_modules/\n", "a.txt": b"2"}), AttemptId("a1")
    )
    repo.accept(cand, tip0)
    assert (proj / "a.txt").read_bytes() == b"2"


def test_g12_commondir_refused_and_keep_rejects_bad_export_names(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    repo = init_git_repo(proj, {"a.txt": b"1"}, git_path=GIT_EXE)
    (proj / "con.txt").write_bytes(b"bad")
    with pytest.raises(ValueError):
        repo.keep("Alice", "alice@example.com")
    (proj / "con.txt").unlink()

    (proj / ".git" / "commondir").write_text("../elsewhere\n", encoding="utf-8")
    with pytest.raises(ValueError, match="commondir"):
        GitProjectRepo(proj, git_path=GIT_EXE)


def test_g12_subfolder_gitattributes_omitted_in_archive(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    repo = init_git_repo(proj, {"a.txt": b"1"}, git_path=GIT_EXE)
    (proj / "sub").mkdir()
    (proj / "sub" / ".gitattributes").write_text("* export-ignore\n", encoding="utf-8")
    cid = repo.keep("Alice", "alice@example.com")
    files = untar_bytes(repo.archive(cid))
    assert "sub/.gitattributes" not in files


def test_g3_sync_preserves_concurrent_new_file_and_edit(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    repo = init_git_repo(proj, {"a.txt": b"old", "drop.txt": b"old-drop"}, git_path=GIT_EXE)
    tip0 = repo.tip()
    cand = repo.stage_candidate(ValidatedTree({"a.txt": b"new"}), AttemptId("c1"))

    def race_at_fault(pt: str) -> None:
        if pt == "accept.after_branch_move":
            (proj / "notes.txt").write_bytes(b"user-note")
            (proj / "a.txt").write_bytes(b"user-edit")

    r_race = GitProjectRepo(proj, git_path=GIT_EXE, fault=race_at_fault)
    with pytest.raises(StaleState):
        r_race.accept(cand, tip0)
    assert (proj / "notes.txt").read_bytes() == b"user-note"
    assert (proj / "a.txt").read_bytes() == b"user-edit"
