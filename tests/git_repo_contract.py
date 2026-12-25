"""Shared contract test suite for `ProjectRepo` implementations (S1.5)."""

from __future__ import annotations

import io
import tarfile
from typing import Protocol

import pytest

from ark.domain.errors import StaleState
from ark.domain.ids import AttemptId, CommitId, RefName
from ark.domain.ports import ProjectRepo
from ark.domain.values import RepoInspection, ValidatedTree


class RepoHarness(Protocol):
    """Test harness wrapping a `ProjectRepo` for contract tests."""

    repo: ProjectRepo

    def read_disk(self, rel: str) -> bytes | None: ...
    def write_disk(self, rel: str, data: bytes | None) -> None: ...
    def add_ignored(self, rel: str, data: bytes) -> None: ...
    def add_unsaveable(self, rel: str) -> None: ...
    def ref_tip(self, ref_name: str) -> CommitId | None: ...
    def external_commit(self, files: dict[str, bytes]) -> CommitId: ...


def untar_bytes(raw: bytes) -> dict[str, bytes]:
    out: dict[str, bytes] = {}
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as tf:
        for m in tf.getmembers():
            if m.isreg():
                ex = tf.extractfile(m)
                out[m.name.removeprefix("./")] = ex.read() if ex else b""
    return out


class ProjectRepoContract:
    """Every `ProjectRepo` implementation must pass these tests."""

    def test_stage_accept_replaces_tree_and_is_idempotent(self, harness: RepoHarness) -> None:
        r = harness.repo
        tip0 = r.tip()
        cand = r.stage_candidate(
            ValidatedTree({"a.py": b"print(1)\n", "sub/b.py": b"x = 2\n"}),
            AttemptId("att-1"),
        )
        assert cand != tip0
        assert harness.ref_tip("refs/ark/candidates/att-1") == cand
        assert harness.read_disk("a.py") != b"print(1)\n"

        r.accept(cand, tip0)
        assert r.tip() == cand
        assert r.worktree_commit() == cand
        assert harness.read_disk("a.py") == b"print(1)\n"
        assert harness.read_disk("sub/b.py") == b"x = 2\n"

        # Idempotent repeat accept
        r.accept(cand, tip0)
        assert r.tip() == cand

        # Deleting a file in a subsequent ValidatedTree removes it from disk
        cand2 = r.stage_candidate(ValidatedTree({"a.py": b"print(2)\n"}), AttemptId("att-2"))
        r.accept(cand2, cand)
        assert harness.read_disk("a.py") == b"print(2)\n"
        assert harness.read_disk("sub/b.py") is None

    def test_accept_rejects_stale_tip_and_wrong_parent(self, harness: RepoHarness) -> None:
        r = harness.repo
        tip0 = r.tip()
        c1 = r.stage_candidate(ValidatedTree({"a.txt": b"1"}), AttemptId("a1"))
        c2 = r.stage_candidate(ValidatedTree({"a.txt": b"2"}), AttemptId("a2"))
        r.accept(c1, tip0)
        with pytest.raises(StaleState):
            r.accept(c2, tip0)
        with pytest.raises(StaleState):
            r.accept(c2, c1)  # c2's parent is tip0, not c1

    def test_accept_never_overwrites_user_edits_or_ignored_in_way(
        self, harness: RepoHarness
    ) -> None:
        r = harness.repo
        tip0 = r.tip()
        cand = r.stage_candidate(ValidatedTree({"new.txt": b"from-ark"}), AttemptId("a1"))

        harness.write_disk("user.txt", b"keep-me")
        with pytest.raises(StaleState):
            r.accept(cand, tip0)
        assert r.tip() == tip0
        assert harness.read_disk("user.txt") == b"keep-me"

        harness.write_disk("user.txt", None)
        harness.add_ignored("new.txt", b"ignored-in-way")
        with pytest.raises(StaleState):
            r.accept(cand, tip0)
        assert r.tip() == tip0

    def test_accept_preserves_unrelated_ignored_files(self, harness: RepoHarness) -> None:
        r = harness.repo
        tip0 = r.tip()
        harness.add_ignored("build.log", b"keep-log")
        cand = r.stage_candidate(ValidatedTree({"app.py": b"ok\n"}), AttemptId("a1"))
        r.accept(cand, tip0)
        assert harness.read_disk("build.log") == b"keep-log"

    def test_rollback_saves_old_tip_and_checks_ancestor(self, harness: RepoHarness) -> None:
        r = harness.repo
        tip0 = r.tip()
        c1 = r.stage_candidate(ValidatedTree({"a.txt": b"v1"}), AttemptId("a1"))
        r.accept(c1, tip0)
        c2 = r.stage_candidate(ValidatedTree({"a.txt": b"v2"}), AttemptId("a2"))
        r.accept(c2, c1)

        # Unrelated candidate (not an ancestor of c2) is refused
        orphan = r.stage_candidate(ValidatedTree({"a.txt": b"orphan"}), AttemptId("a3"))
        with pytest.raises(ValueError):
            r.rollback(orphan)

        saved_ref = r.rollback(tip0)
        assert isinstance(saved_ref, str) and saved_ref.startswith("refs/ark/replaced/")
        assert harness.ref_tip(saved_ref) == c2
        assert r.tip() == tip0
        assert r.worktree_commit() == tip0

    def test_archive_returns_commit_files_without_git_meta(self, harness: RepoHarness) -> None:
        r = harness.repo
        tip0 = r.tip()
        c1 = r.stage_candidate(ValidatedTree({"hello.py": b"x=1\n"}), AttemptId("a1"))
        r.accept(c1, tip0)
        raw = r.archive(c1)
        files = untar_bytes(raw)
        assert files == {"hello.py": b"x=1\n"}
        assert ".gitattributes" not in files
        assert ".gitmodules" not in files

    def test_inspect_keep_and_set_aside(self, harness: RepoHarness) -> None:
        r = harness.repo
        tip0 = r.tip()
        c1 = r.stage_candidate(ValidatedTree({"a.txt": b"1", "b.txt": b"2"}), AttemptId("a1"))
        r.accept(c1, tip0)

        harness.write_disk("a.txt", b"edited")
        harness.write_disk("c.txt", b"added")
        harness.write_disk("b.txt", None)
        harness.add_ignored("cache.tmp", b"ign")

        insp = r.inspect(known_tip=c1)
        assert isinstance(insp, RepoInspection)
        assert insp.unknown_commits is False
        assert insp.edited == ("a.txt",)
        assert insp.added == ("c.txt",)
        assert insp.deleted == ("b.txt",)
        assert "cache.tmp" in insp.ignored

        # set_aside saves all user edits at refs/ark/user/<n> and restores c1
        user_ref: RefName = r.set_aside(c1)
        assert user_ref.startswith("refs/ark/user/")
        saved_cid = harness.ref_tip(user_ref)
        assert saved_cid is not None
        saved_files = untar_bytes(r.archive(saved_cid))
        assert saved_files["a.txt"] == b"edited"
        assert saved_files["c.txt"] == b"added"
        assert "b.txt" not in saved_files
        assert harness.read_disk("a.txt") == b"1"
        assert harness.read_disk("b.txt") == b"2"
        assert harness.read_disk("c.txt") is None

        # keep commits user edits under author name & email
        harness.write_disk("a.txt", b"kept")
        kept_cid = r.keep("Alice", "alice@example.com")
        assert r.tip() == kept_cid
        assert untar_bytes(r.archive(kept_cid))["a.txt"] == b"kept"

    def test_set_aside_refuses_unsaveable_without_changing_anything(
        self, harness: RepoHarness
    ) -> None:
        r = harness.repo
        tip0 = r.tip()
        harness.write_disk("keep.txt", b"user-work")
        harness.add_unsaveable("bad_link")
        with pytest.raises(ValueError):
            r.set_aside(tip0)
        assert r.tip() == tip0
        assert harness.read_disk("keep.txt") == b"user-work"
        assert harness.ref_tip("refs/ark/user/1") is None

    def test_inspect_detects_unknown_external_commit(self, harness: RepoHarness) -> None:
        r = harness.repo
        tip0 = r.tip()
        new_tip = harness.external_commit({"ext.txt": b"by-user"})
        insp = r.inspect(known_tip=tip0)
        assert insp.unknown_commits is True
        assert insp.tip == new_tip
