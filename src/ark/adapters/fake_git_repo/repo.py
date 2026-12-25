"""In-memory fake `ProjectRepo` implementing `ark.domain.ports.ProjectRepo` (S1.5)."""

from __future__ import annotations

import hashlib
import io
import tarfile
from collections.abc import Callable
from dataclasses import dataclass

from ark.domain.errors import StaleState
from ark.domain.export_rules import validate_export_path
from ark.domain.ids import AttemptId, CommitId, RefName
from ark.domain.values import RepoInspection, ValidatedTree


@dataclass(frozen=True)
class _FakeCommit:
    cid: CommitId
    parent: CommitId | None
    files: dict[str, bytes]
    ark_attrs: bytes | None = None
    ark_modules: bytes | None = None


class FakeProjectRepo:
    """In-memory `ProjectRepo` for fast contract and application tests."""

    def __init__(
        self,
        initial_files: dict[str, bytes] | None = None,
        *,
        fault: Callable[[str], None] | None = None,
    ) -> None:
        self._fault = fault
        self._commits: dict[CommitId, _FakeCommit] = {}
        self._refs: dict[str, CommitId] = {}
        self._counter = 0
        self._replaced_seq = 0
        self._user_seq = 0

        root_files = dict(initial_files or {})
        root_cid = self._make_commit(None, root_files)
        self._branch_ref = "refs/heads/main"
        self._refs[self._branch_ref] = root_cid
        self._refs["refs/ark/worktree"] = root_cid
        self._disk: dict[str, bytes] = dict(root_files)
        self._ignored: dict[str, bytes] = {}
        self._unsaveable: set[str] = set()

    def _make_commit(
        self,
        parent: CommitId | None,
        files: dict[str, bytes],
        *,
        ark_attrs: bytes | None = None,
        ark_modules: bytes | None = None,
    ) -> CommitId:
        self._counter += 1
        h = hashlib.sha256(f"{parent}:{self._counter}:{sorted(files)}".encode()).hexdigest()[:40]
        cid = CommitId(h)
        self._commits[cid] = _FakeCommit(
            cid=cid,
            parent=parent,
            files=dict(files),
            ark_attrs=ark_attrs,
            ark_modules=ark_modules,
        )
        return cid

    def _hit(self, point: str) -> None:
        if self._fault is not None:
            self._fault(point)

    def tip(self) -> CommitId:
        return self._refs[self._branch_ref]

    def worktree_commit(self) -> CommitId | None:
        return self._refs.get("refs/ark/worktree")

    def ref(self, name: str) -> CommitId | None:
        return self._refs.get(name)

    def read_disk_file(self, path: str) -> bytes | None:
        """Test helper: read a file from the simulated working directory."""
        return self._disk.get(path, self._ignored.get(path))

    def simulate_disk_edit(self, path: str, data: bytes | None) -> None:
        """Test helper: simulate a user edit, addition, or deletion on disk."""
        if data is None:
            self._disk.pop(path, None)
        else:
            self._disk[path] = data

    def simulate_ignored_file(self, path: str, data: bytes) -> None:
        """Test helper: simulate an ignored file in the working directory."""
        self._ignored[path] = data

    def simulate_unsaveable(self, path: str) -> None:
        """Test helper: simulate a symlink or nested repo in the working directory."""
        self._unsaveable.add(path)

    def simulate_external_commit(self, files: dict[str, bytes]) -> CommitId:
        """Test helper: simulate a commit made outside ARK."""
        cid = self._make_commit(self.tip(), files)
        self._refs[self._branch_ref] = cid
        self._disk = dict(files)
        return cid

    def stage_candidate(self, files: ValidatedTree, attempt: AttemptId) -> CommitId:
        parent = self.tip()
        parent_obj = self._commits[parent]
        cid = self._make_commit(
            parent,
            dict(files.files),
            ark_attrs=parent_obj.ark_attrs,
            ark_modules=parent_obj.ark_modules,
        )
        self._refs[f"refs/ark/candidates/{attempt}"] = cid
        return cid

    def _is_ancestor(self, anc: CommitId, desc: CommitId) -> bool:
        cur: CommitId | None = desc
        while cur is not None:
            if cur == anc:
                return True
            cur = self._commits[cur].parent
        return False

    def inspect(self, known_tip: CommitId | None = None) -> RepoInspection:
        cur_tip = self.tip()
        wt = self.worktree_commit()
        unknown = known_tip is not None and cur_tip != known_tip
        base = self._commits[cur_tip].files
        wt_files = self._commits[wt].files if wt is not None and wt != cur_tip else None
        edited = sorted(
            p
            for p, d in self._disk.items()
            if p in base and base[p] != d and (wt_files is None or d != wt_files.get(p))
        )
        added = sorted(
            p
            for p, d in self._disk.items()
            if p not in base and (wt_files is None or d != wt_files.get(p))
        )
        deleted = sorted(
            p for p in base if p not in self._disk and (wt_files is None or p in wt_files)
        )
        return RepoInspection(
            tip=cur_tip,
            worktree_commit=wt,
            unknown_commits=unknown,
            edited=tuple(edited),
            added=tuple(added),
            deleted=tuple(deleted),
            ignored=tuple(sorted(self._ignored)),
            unsaveable=tuple(sorted(self._unsaveable)),
        )

    def _check_clean_for_sync(self, target_files: dict[str, bytes]) -> None:
        insp = self.inspect()
        if insp.edited or insp.added or insp.deleted or insp.unsaveable:
            raise StaleState("working directory has unsaved user edits")
        for ig in self._ignored:
            if ig in target_files:
                raise StaleState(f"ignored file in the way: {ig}")

    def accept(self, candidate: CommitId, expected_tip: CommitId) -> None:
        cur_tip = self.tip()
        if cur_tip == candidate:
            self.finish_worktree_sync()
            return
        if cur_tip != expected_tip:
            raise StaleState(f"expected tip {expected_tip}, found {cur_tip}")
        cand = self._commits.get(candidate)
        if cand is None or cand.parent != expected_tip:
            raise StaleState("candidate parent does not match expected_tip")
        self._check_clean_for_sync(cand.files)

        self._hit("accept.before_branch_move")
        self._refs[self._branch_ref] = candidate
        self._hit("accept.after_branch_move")
        self._disk = dict(cand.files)
        self._hit("accept.before_worktree_ref")
        self._refs["refs/ark/worktree"] = candidate

    def rollback(self, to: CommitId) -> RefName:
        cur_tip = self.tip()
        if to not in self._commits or not self._is_ancestor(to, cur_tip):
            raise ValueError(f"{to} is not an ancestor of {cur_tip}")
        target = self._commits[to]
        self._check_clean_for_sync(target.files)

        self._replaced_seq += 1
        ref_name = RefName(f"refs/ark/replaced/{self._replaced_seq}")
        self._hit("rollback.before_save_ref")
        self._refs[ref_name] = cur_tip
        self._hit("rollback.before_branch_move")
        self._refs[self._branch_ref] = to
        self._hit("rollback.after_branch_move")
        self._disk = dict(target.files)
        self._hit("rollback.before_worktree_ref")
        self._refs["refs/ark/worktree"] = to
        return ref_name

    def archive(self, commit: CommitId) -> bytes:
        c = self._commits[commit]
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tf:
            for rel, data in sorted(c.files.items()):
                if rel.rsplit("/", 1)[-1] in (".gitattributes", ".gitmodules"):
                    continue
                info = tarfile.TarInfo(name=rel)
                info.size = len(data)
                info.mode = 0o644
                tf.addfile(info, io.BytesIO(data))
        return buf.getvalue()

    def keep(self, author_name: str, author_email: str) -> CommitId:
        del author_name, author_email
        if self._unsaveable:
            raise ValueError(f"cannot save unsaveable paths: {sorted(self._unsaveable)}")
        cur_tip = self.tip()
        wt = self.worktree_commit()
        base_files = self._commits[cur_tip].files
        wt_files = self._commits[wt].files if wt is not None and wt != cur_tip else None
        if wt_files is None:
            committed_files = dict(self._disk)
        else:
            committed_files = dict(base_files)
            for p, d in self._disk.items():
                if p in base_files:
                    if d != base_files[p] and d != wt_files.get(p):
                        committed_files[p] = d
                elif d != wt_files.get(p):
                    committed_files[p] = d
            for p in list(base_files):
                if p not in self._disk and p in wt_files:
                    committed_files.pop(p, None)
        for rel in committed_files:
            _, errs = validate_export_path(rel, is_dir=False)
            if errs:
                raise ValueError(f"invalid path in keep: {errs[0]}")
        self._disk = dict(committed_files)
        cid = self._make_commit(cur_tip, dict(committed_files))
        self._refs[self._branch_ref] = cid
        self._refs["refs/ark/worktree"] = cid
        return cid

    def set_aside(self, last_accepted: CommitId) -> RefName:
        if self.worktree_commit() != self.tip():
            try:
                self.finish_worktree_sync()
            except StaleState:
                pass
        if self._unsaveable:
            raise ValueError(f"cannot save unsaveable paths: {sorted(self._unsaveable)}")
        cur_tip = self.tip()
        self._user_seq += 1
        ref_name = RefName(f"refs/ark/user/{self._user_seq}")
        user_cid = self._make_commit(cur_tip, dict(self._disk))
        self._refs[ref_name] = user_cid
        self._hit("set_aside.after_user_ref")
        self._refs[self._branch_ref] = last_accepted
        self._disk = dict(self._commits[last_accepted].files)
        self._hit("set_aside.before_worktree_ref")
        self._refs["refs/ark/worktree"] = last_accepted
        return ref_name

    def finish_worktree_sync(self) -> None:
        cur_tip = self.tip()
        wt = self.worktree_commit()
        if wt == cur_tip:
            return
        wt_files = self._commits[wt].files if wt is not None else {}
        tip_files = self._commits[cur_tip].files
        all_paths = set(wt_files) | set(tip_files) | set(self._disk)
        for p in all_paths:
            d_val = self._disk.get(p)
            w_val = wt_files.get(p)
            t_val = tip_files.get(p)
            if d_val == t_val:
                continue
            if d_val != w_val:
                raise StaleState(f"user edit at {p!r} blocks worktree sync")
        self._disk = dict(tip_files)
        self._refs["refs/ark/worktree"] = cur_tip
