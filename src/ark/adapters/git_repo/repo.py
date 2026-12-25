"""Host Git `ProjectRepo` implementing `ark.domain.ports.ProjectRepo` safely (S1.5, SEC-08)."""

from __future__ import annotations

import atexit
import io
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ark.domain.errors import StaleState
from ark.domain.export_rules import validate_export_path
from ark.domain.ids import AttemptId, CommitId, RefName
from ark.domain.values import RepoInspection, ValidatedTree

_ALLOWED_OS_ENV = ("SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP", "PATHEXT")
_ALLOWED_CONFIG_KEYS: dict[str, set[str]] = {
    "core": {
        "repositoryformatversion",
        "filemode",
        "bare",
        "logallrefupdates",
        "symlinks",
        "ignorecase",
        "precomposeunicode",
        "autocrlf",
        "longpaths",
        "fsync",
    },
    "branch": {"remote", "merge"},
    "init": {"defaultbranch"},
}
_SECTION_RE = re.compile(r'^\[([A-Za-z0-9_.-]+)(?:\s+"([^"]*)")?\]$')
_MAX_OUTPUT_BYTES = 64 * 1024 * 1024
_DEFAULT_LOCK_TIMEOUT_S = 5.0
_EMPTY_TREE_OID = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
_ZERO_OID = "0" * 40
_ARK_BRANCH = "refs/heads/main"


def is_link_or_junction(path: Path) -> bool:
    """Return True if `path` is a symlink or Windows reparse point/junction."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    attrs = getattr(st, "st_file_attributes", 0)
    reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
    return bool(attrs & reparse)


def _validate_git_config(config_path: Path) -> None:
    """Refuse a repository whose `.git/config` has any key outside the allow list."""
    if not config_path.is_file() or is_link_or_junction(config_path):
        raise ValueError(f"missing or unsafe git config: {config_path}")
    text = config_path.read_text(encoding="utf-8", errors="replace")
    section = ""
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or line.startswith(";"):
            continue
        m = _SECTION_RE.match(line)
        if m:
            section = m.group(1).lower()
            continue
        if "=" in line:
            key = line.split("=", 1)[0].strip().lower()
        else:
            key = line.lower()
        allowed = _ALLOWED_CONFIG_KEYS.get(section)
        if allowed is None or key not in allowed:
            raise ValueError(f"forbidden git config entry: {section}.{key}")


def _drain_capped(stream: Any, cap: int, out: bytearray, truncated: list[bool]) -> None:
    if stream is None:
        return
    try:
        while True:
            chunk = stream.read(65536)
            if not chunk:
                break
            remaining = cap - len(out)
            if remaining > 0:
                out.extend(chunk[:remaining])
                if len(chunk) > remaining:
                    truncated[0] = True
            else:
                truncated[0] = True
    finally:
        stream.close()


def _write_stdin(stream: Any, data: bytes) -> None:
    if stream is None:
        return
    try:
        stream.write(data)
        stream.flush()
    except OSError:
        pass
    finally:
        try:
            stream.close()
        except OSError:
            pass


def init_git_repo(
    project_dir: Path,
    initial_files: dict[str, bytes] | None = None,
    *,
    git_path: str,
) -> GitProjectRepo:
    """Initialize a fresh Git repository at an empty `project_dir` (G1)."""
    if not git_path:
        raise ValueError("git_path is required")
    if project_dir.exists():
        if not project_dir.is_dir() or is_link_or_junction(project_dir):
            raise ValueError(f"invalid project directory: {project_dir}")
        if any(project_dir.iterdir()):
            raise ValueError(f"project directory is not empty: {project_dir}")
    project_dir.mkdir(parents=True, exist_ok=True)

    safe_dir = Path(tempfile.mkdtemp(prefix="ark-git-init-"))
    empty_cfg = safe_dir / "gitconfig"
    empty_cfg.write_text("", encoding="utf-8")
    empty_hooks = safe_dir / "hooks"
    empty_hooks.mkdir()
    try:
        env = {k: os.environ[k] for k in _ALLOWED_OS_ENV if k in os.environ}
        env["GIT_CONFIG_NOSYSTEM"] = "1"
        env["GIT_CONFIG_GLOBAL"] = str(empty_cfg)
        env["GIT_TERMINAL_PROMPT"] = "0"
        env["GIT_AUTHOR_NAME"] = "ARK"
        env["GIT_AUTHOR_EMAIL"] = "ark@local"
        env["GIT_COMMITTER_NAME"] = "ARK"
        env["GIT_COMMITTER_EMAIL"] = "ark@local"

        subprocess.run(  # noqa: S603 - absolute git path, explicit args
            [
                git_path,
                "-c",
                "init.defaultBranch=main",
                "-c",
                f"core.hooksPath={empty_hooks}",
                "init",
                str(project_dir),
            ],
            cwd=str(safe_dir),
            env=env,
            capture_output=True,
            timeout=30.0,
            check=True,
        )
        repo = GitProjectRepo(project_dir, git_path=git_path)
        repo.bootstrap_initial_commit(dict(initial_files or {}))
        return repo
    finally:
        shutil.rmtree(safe_dir, ignore_errors=True)


class GitProjectRepo:
    """Host Git repository adapter enforcing SEC-08 and atomic checkpoint refs."""

    def __init__(
        self,
        project_dir: Path,
        *,
        git_path: str,
        lock_timeout_s: float = _DEFAULT_LOCK_TIMEOUT_S,
        fault: Callable[[str], None] | None = None,
    ) -> None:
        if not git_path:
            raise ValueError("git_path is required")
        self._work_tree = project_dir.resolve()
        if not self._work_tree.is_dir() or is_link_or_junction(self._work_tree):
            raise ValueError(f"invalid or symlinked project directory: {project_dir}")
        self._git_dir = self._work_tree / ".git"
        if not self._git_dir.is_dir() or is_link_or_junction(self._git_dir):
            raise ValueError(f".git must be a real directory (not file or link): {self._git_dir}")
        if (self._git_dir / "commondir").exists():
            raise ValueError(f".git/commondir is not allowed: {self._git_dir}")
        _validate_git_config(self._git_dir / "config")

        self._git_path = git_path
        self._lock_timeout_s = lock_timeout_s
        self._fault = fault
        self._oids_cache: dict[CommitId, dict[str, str]] = {}
        self._files_cache: dict[CommitId, dict[str, bytes]] = {}

        self._safe_dir = Path(tempfile.mkdtemp(prefix="ark-git-safe-"))
        self._empty_cfg = self._safe_dir / "gitconfig"
        self._empty_cfg.write_text("", encoding="utf-8")
        self._empty_hooks = self._safe_dir / "hooks"
        self._empty_hooks.mkdir()
        atexit.register(shutil.rmtree, self._safe_dir, True)

    def _hit(self, point: str) -> None:
        if self._fault is not None:
            self._fault(point)

    def _clean_env(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        env = {k: os.environ[k] for k in _ALLOWED_OS_ENV if k in os.environ}
        env["GIT_CONFIG_NOSYSTEM"] = "1"
        env["GIT_CONFIG_GLOBAL"] = str(self._empty_cfg)
        env["GIT_TERMINAL_PROMPT"] = "0"
        if extra:
            env.update(extra)
        return env

    def _wait_locks_clear(self) -> None:
        deadline = time.monotonic() + self._lock_timeout_s
        while True:
            locks = sorted(self._git_dir.rglob("*.lock"))
            if not locks:
                return
            if time.monotonic() >= deadline:
                raise RuntimeError(f"git lock file still present: {locks[0]}")
            time.sleep(0.1)

    def _git(
        self,
        args: list[str],
        *,
        stdin_bytes: bytes | None = None,
        extra_env: dict[str, str] | None = None,
        timeout_s: float = 30.0,
        check: bool = True,
    ) -> subprocess.CompletedProcess[bytes]:
        _validate_git_config(self._git_dir / "config")
        if (
            is_link_or_junction(self._git_dir)
            or not self._git_dir.is_dir()
            or (self._git_dir / "commondir").exists()
        ):
            raise ValueError(f"unsafe .git directory: {self._git_dir}")
        cmd = [
            self._git_path,
            "-c",
            f"core.hooksPath={self._empty_hooks}",
            "-c",
            "core.fsmonitor=false",
            "-c",
            "core.symlinks=false",
            "-c",
            "core.autocrlf=false",
            "-c",
            "core.longpaths=true",
            "-c",
            "commit.gpgSign=false",
            "-c",
            "protocol.allow=never",
            "-c",
            "gc.auto=0",
            "-c",
            "core.fsync=all",
            "--git-dir",
            str(self._git_dir),
            "--work-tree",
            str(self._work_tree),
            *args,
        ]
        proc = subprocess.Popen(  # noqa: S603 - absolute git path, explicit args
            cmd,
            cwd=str(self._safe_dir),
            env=self._clean_env(extra_env),
            stdin=subprocess.PIPE if stdin_bytes is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        out_buf = bytearray()
        err_buf = bytearray()
        out_trunc = [False]
        err_trunc = [False]
        t_out = threading.Thread(
            target=_drain_capped, args=(proc.stdout, _MAX_OUTPUT_BYTES, out_buf, out_trunc)
        )
        t_err = threading.Thread(
            target=_drain_capped, args=(proc.stderr, 65536, err_buf, err_trunc)
        )
        t_out.start()
        t_err.start()

        t_in: threading.Thread | None = None
        if stdin_bytes is not None and proc.stdin is not None:
            t_in = threading.Thread(target=_write_stdin, args=(proc.stdin, stdin_bytes))
            t_in.start()

        try:
            rc = proc.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired as exc:
            proc.kill()
            proc.wait(timeout=10)
            raise RuntimeError(f"git {' '.join(args[:2])} timed out") from exc
        finally:
            if t_in is not None:
                t_in.join(timeout=10)
            t_out.join(timeout=10)
            t_err.join(timeout=10)

        if out_trunc[0]:
            raise RuntimeError("git stdout exceeded output cap")
        stdout = bytes(out_buf)
        stderr = bytes(err_buf)
        if check and rc != 0:
            err = stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"git {' '.join(args[:2])} failed ({rc}): {err}")
        return subprocess.CompletedProcess(cmd, rc, stdout, stderr)

    def _refs_snapshot(self) -> tuple[CommitId | None, dict[str, CommitId]]:
        res = self._git(["show-ref", "--head"], check=False)
        head_oid: CommitId | None = None
        refs: dict[str, CommitId] = {}
        if res.returncode == 0:
            for line in res.stdout.decode("utf-8", errors="replace").splitlines():
                parts = line.split(" ", 1)
                if len(parts) != 2:
                    continue
                oid, name = CommitId(parts[0]), parts[1]
                if name == "HEAD":
                    head_oid = oid
                else:
                    refs[name] = oid
        return head_oid, refs

    def _branch_ref(self) -> str:
        res = self._git(["symbolic-ref", "-q", "HEAD"], check=False)
        if res.returncode == 0:
            return res.stdout.decode("utf-8").strip()
        return _ARK_BRANCH

    def _head_is_ark_branch(self) -> bool:
        res = self._git(["symbolic-ref", "-q", "HEAD"], check=False)
        return res.returncode == 0 and res.stdout.decode("utf-8").strip() == _ARK_BRANCH

    def resolve_ref(self, ref_name: str) -> CommitId | None:
        res = self._git(["rev-parse", "--verify", "--quiet", ref_name], check=False)
        if res.returncode != 0:
            return None
        return CommitId(res.stdout.decode("utf-8").strip())

    def tip(self) -> CommitId:
        cid = self.resolve_ref("HEAD")
        if cid is None:
            cid = self.resolve_ref(_ARK_BRANCH)
        if cid is None:
            raise RuntimeError("repository has no accepted tip")
        return cid

    def worktree_commit(self) -> CommitId | None:
        return self.resolve_ref("refs/ark/worktree")

    def _read_commit_tree_oids(self, commit: CommitId) -> dict[str, str]:
        cached = self._oids_cache.get(commit)
        if cached is not None:
            return cached
        ls = self._git(["ls-tree", "-r", "-z", commit])
        oids: dict[str, str] = {}
        for entry in ls.stdout.split(b"\x00"):
            if not entry:
                continue
            meta, rel_b = entry.split(b"\t", 1)
            oid = meta.decode("utf-8").split()[2]
            oids[rel_b.decode("utf-8")] = oid
        self._oids_cache[commit] = oids
        return oids

    def _read_commit_files(self, commit: CommitId) -> dict[str, bytes]:
        cached = self._files_cache.get(commit)
        if cached is not None:
            return cached
        oids = self._read_commit_tree_oids(commit)
        if not oids:
            self._files_cache[commit] = {}
            return {}
        items = list(oids.items())
        req = "".join(f"{oid}\n" for _, oid in items).encode("utf-8")
        batch = self._git(["cat-file", "--batch"], stdin_bytes=req)
        raw = batch.stdout
        pos = 0
        files: dict[str, bytes] = {}
        for rel, expected_oid in items:
            nl = raw.find(b"\n", pos)
            if nl == -1:
                raise RuntimeError("unexpected EOF in git cat-file --batch")
            header = raw[pos:nl].decode("utf-8", errors="replace").split()
            if len(header) < 3 or header[0] != expected_oid or header[1] != "blob":
                raise RuntimeError(f"unexpected cat-file header for {rel}: {header}")
            size = int(header[2])
            start = nl + 1
            end = start + size
            if end > len(raw):
                raise RuntimeError(f"truncated blob in cat-file --batch for {rel}")
            files[rel] = raw[start:end]
            pos = end + 1  # skip trailing \n
        self._files_cache[commit] = files
        return files

    def _commit_parent(self, commit: CommitId) -> CommitId | None:
        res = self._git(["rev-parse", "--verify", "--quiet", f"{commit}^"], check=False)
        if res.returncode != 0:
            return None
        return CommitId(res.stdout.decode("utf-8").strip())

    @staticmethod
    def _fi_path(rel: str) -> str:
        if rel.startswith('"') or "\n" in rel or "\r" in rel:
            escaped = (
                rel.replace("\\", "\\\\")
                .replace('"', '\\"')
                .replace("\n", "\\n")
                .replace("\r", "\\r")
            )
            return f'"{escaped}"'
        return rel

    def _create_commit_from_files(
        self,
        files: dict[str, bytes],
        *,
        parent: CommitId | None,
        message: str,
        author_name: str = "ARK",
        author_email: str = "ark@local",
        reuse_from: tuple[dict[str, bytes], dict[str, str]] | None = None,
        target_ref: str | None = None,
    ) -> CommitId:
        idx_dir = Path(tempfile.mkdtemp(prefix="ark-idx-", dir=str(self._safe_dir)))
        idx_file = idx_dir / "index"
        env = {
            "GIT_INDEX_FILE": str(idx_file),
            "GIT_AUTHOR_NAME": author_name,
            "GIT_AUTHOR_EMAIL": author_email,
            "GIT_COMMITTER_NAME": author_name,
            "GIT_COMMITTER_EMAIL": author_email,
        }
        try:
            if files:
                reused_oids: dict[str, str] = {}
                to_hash: list[tuple[str, bytes]] = []
                if reuse_from is not None:
                    prev_files, prev_oids = reuse_from
                    for rel, data in sorted(files.items()):
                        if rel in prev_files and prev_files[rel] == data and rel in prev_oids:
                            reused_oids[rel] = prev_oids[rel]
                        else:
                            to_hash.append((rel, data))
                else:
                    to_hash = sorted(files.items())

                # Batch via git fast-import to avoid per-object subprocess/fsync overhead (G9).
                commit_ref = target_ref or f"refs/ark/_stage_tmp_{os.getpid()}"
                marks_file = idx_dir / "marks"
                msg_b = message.encode("utf-8")
                now = int(time.time())
                fi_parts: list[bytes] = [
                    f"commit {commit_ref}\n".encode(),
                    b"mark :1\n",
                    f"author {author_name} <{author_email}> {now} +0000\n".encode(),
                    f"committer {author_name} <{author_email}> {now} +0000\n".encode(),
                    f"data {len(msg_b)}\n".encode(),
                    msg_b,
                    b"\n",
                ]
                if parent is not None:
                    fi_parts.append(f"from {parent}\n".encode())
                fi_parts.append(b"deleteall\n")
                for rel, oid in sorted(reused_oids.items()):
                    fi_parts.append(f"M 100644 {oid} {self._fi_path(rel)}\n".encode())
                for rel, data in to_hash:
                    fi_parts.append(
                        f"M 100644 inline {self._fi_path(rel)}\ndata {len(data)}\n".encode()
                        + data
                        + b"\n"
                    )
                fi_parts.append(b"done\n")
                self._git(
                    [
                        "fast-import",
                        "--force",
                        "--quiet",
                        "--done",
                        f"--export-marks={marks_file}",
                    ],
                    stdin_bytes=b"".join(fi_parts),
                    extra_env=env,
                    timeout_s=60.0,
                )
                cid: CommitId | None = None
                if marks_file.is_file():
                    for line in marks_file.read_text(encoding="utf-8").splitlines():
                        if line.startswith(":1 "):
                            cid = CommitId(line[3:].strip())
                            break
                if target_ref is None:
                    self._git(["update-ref", "-d", commit_ref], extra_env=env)
                if cid is None:
                    raise RuntimeError("fast-import did not produce commit")
                return cid

            ct_args = ["commit-tree", _EMPTY_TREE_OID]
            if parent is not None:
                ct_args.extend(["-p", parent])
            ct_args.extend(["-m", message])
            cid = CommitId(self._git(ct_args, extra_env=env).stdout.decode("utf-8").strip())
            if target_ref is not None:
                self._git(["update-ref", target_ref, cid])
            return cid
        finally:
            shutil.rmtree(idx_dir, ignore_errors=True)

    def _load_real_index(self, commit: CommitId) -> None:
        self._git(["read-tree", commit])

    def bootstrap_initial_commit(self, files: dict[str, bytes]) -> CommitId:
        """Create the initial `main` commit, sync folder, and load real index."""
        cid = self._create_commit_from_files(
            files, parent=None, message="ark: initial", target_ref=_ARK_BRANCH
        )
        self._sync_folder_to_files(files, old_files={}, ignored=set(), skip_ls_files=True)
        self._git(["update-ref", "refs/ark/worktree", cid])
        self._load_real_index(cid)
        return cid

    def _scan_folder(
        self,
        *,
        tracked_paths: set[str] | None = None,
        known_ignored: set[str] | None = None,
    ) -> tuple[dict[str, bytes], set[str], list[str]]:
        """Return `(regular_files, ignored_paths, unsaveable_paths)` from `_work_tree`."""
        ignored_dirs: set[str] = set()
        ignored_files: set[str] = set()
        tracked = tracked_paths or set()
        if known_ignored is None:
            ig_res = self._git(
                ["ls-files", "--others", "--ignored", "--exclude-standard", "--directory", "-z"],
                check=True,
            )
            for raw_entry in ig_res.stdout.split(b"\x00"):
                if not raw_entry:
                    continue
                item = raw_entry.decode("utf-8", errors="surrogateescape")
                if item.endswith("/"):
                    d_rel = item.rstrip("/")
                    # If a tracked file lives inside an ignored folder, we still scan it.
                    if not any(t == d_rel or t.startswith(f"{d_rel}/") for t in tracked):
                        ignored_dirs.add(d_rel)
                elif item not in tracked:
                    ignored_files.add(item)
        else:
            ignored_dirs = known_ignored
            ignored_files = known_ignored

        regular: dict[str, bytes] = {}
        unsaveable: list[str] = []

        def _walk(cur: Path, rel_prefix: str) -> None:
            for child in sorted(cur.iterdir(), key=lambda p: p.name):
                if child.name.startswith(".ark-tmp-"):
                    continue
                rel = f"{rel_prefix}/{child.name}" if rel_prefix else child.name
                if child.name == ".git":
                    if rel_prefix:
                        unsaveable.append(rel)
                    continue
                if rel in ignored_dirs:
                    continue
                if is_link_or_junction(child):
                    unsaveable.append(rel)
                    continue
                if child.is_dir():
                    _walk(child, rel)
                elif child.is_file():
                    if rel in ignored_files:
                        continue
                    regular[rel] = child.read_bytes()

        _walk(self._work_tree, "")
        return regular, ignored_dirs | ignored_files, sorted(unsaveable)

    def _assert_no_link_ancestors(self, rel: str) -> Path:
        cur = self._work_tree
        for part in rel.split("/"):
            cur = cur / part
            if is_link_or_junction(cur):
                raise ValueError(f"refusing to follow symlink or junction at {cur}")
        return cur

    def _atomic_write_bytes(
        self, target: Path, data: bytes, *, expected_old: bytes | None = None
    ) -> None:
        fd, tmp_name = tempfile.mkstemp(prefix=".ark-tmp-", dir=str(target.parent))
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
                f.flush()
            if sys.platform != "win32":
                os.chmod(tmp_path, 0o644)
            self._hit("write.before_replace")
            if expected_old is None:
                if target.exists() or is_link_or_junction(target):
                    raise StaleState(f"user created {target.name!r} during sync")
            elif (
                is_link_or_junction(target)
                or not target.is_file()
                or target.read_bytes() != expected_old
            ):
                raise StaleState(f"user modified {target.name!r} during sync")
            os.replace(tmp_path, target)
        except BaseException:
            tmp_path.unlink(missing_ok=True)
            raise

    def _sync_folder_to_files(
        self,
        target_files: dict[str, bytes],
        *,
        old_files: dict[str, bytes],
        ignored: set[str],
        skip_ls_files: bool = False,
    ) -> None:
        tracked = set(target_files) | set(old_files)
        _, _, unsaveable = self._scan_folder(
            tracked_paths=tracked,
            known_ignored=ignored if skip_ls_files else None,
        )
        if unsaveable:
            raise ValueError(f"cannot sync over unsaveable paths: {unsaveable}")

        for rel in sorted(set(old_files) - set(target_files)):
            if rel in ignored:
                continue
            target = self._assert_no_link_ancestors(rel)
            if target.exists():
                if not target.is_file() or target.read_bytes() != old_files[rel]:
                    raise StaleState(f"user modified {rel!r} during sync")
                target.unlink()
            parent = target.parent
            while parent != self._work_tree:
                try:
                    parent.rmdir()
                except OSError:
                    break
                parent = parent.parent

        for rel, data in sorted(target_files.items()):
            if rel in ignored:
                raise StaleState(f"ignored file in the way: {rel}")
            target = self._assert_no_link_ancestors(rel)
            cur = self._work_tree
            for part in rel.split("/")[:-1]:
                cur = cur / part
                if is_link_or_junction(cur):
                    raise ValueError(f"refusing to follow symlink or junction at {cur}")
                cur.mkdir(exist_ok=True)
            expected_old: bytes | None = None
            if target.exists():
                if target.is_dir():
                    raise ValueError(f"directory in the way of file: {rel}")
                cur_bytes = target.read_bytes()
                if cur_bytes == data:
                    continue
                if rel not in old_files:
                    raise StaleState(f"user created {rel!r} during sync")
                if cur_bytes != old_files[rel]:
                    raise StaleState(f"user edited {rel!r} during sync")
                expected_old = cur_bytes
            elif rel in old_files:
                raise StaleState(f"user deleted {rel!r} during sync")
            self._atomic_write_bytes(target, data, expected_old=expected_old)

    def stage_candidate(self, files: ValidatedTree, attempt: AttemptId) -> CommitId:
        self._wait_locks_clear()
        parent = self.tip()
        parent_oids = self._read_commit_tree_oids(parent)
        parent_files = self._read_commit_files(parent)
        staged = dict(files.files)
        for rel, data in parent_files.items():
            if rel.rsplit("/", 1)[-1] in (".gitattributes", ".gitmodules"):
                staged[rel] = data

        cid = self._create_commit_from_files(
            staged,
            parent=parent,
            message=f"ark: candidate {attempt}",
            reuse_from=(parent_files, parent_oids),
        )
        readback = self._read_commit_files(cid)
        if readback != staged:
            raise RuntimeError("candidate commit verification failed: byte mismatch")
        self._git(["update-ref", f"refs/ark/candidates/{attempt}", cid])
        return cid

    def _inspect_with(
        self,
        cur_tip: CommitId,
        wt: CommitId | None,
        head_is_ark: bool,
        known_tip: CommitId | None = None,
    ) -> RepoInspection:
        unknown = (known_tip is not None and cur_tip != known_tip) or not head_is_ark
        base = self._read_commit_files(cur_tip)
        wt_files = self._read_commit_files(wt) if wt is not None and wt != cur_tip else None
        empty_paths: set[str] = set()
        tracked = set(base) | (set(wt_files) if wt_files is not None else empty_paths)
        disk_files, ignored, unsaveable = self._scan_folder(tracked_paths=tracked)
        edited = sorted(
            p
            for p, d in disk_files.items()
            if p in base and base[p] != d and (wt_files is None or d != wt_files.get(p))
        )
        added = sorted(
            p
            for p, d in disk_files.items()
            if p not in base and (wt_files is None or d != wt_files.get(p))
        )
        deleted = sorted(
            p for p in base if p not in disk_files and (wt_files is None or p in wt_files)
        )
        return RepoInspection(
            tip=cur_tip,
            worktree_commit=wt,
            unknown_commits=unknown,
            edited=tuple(edited),
            added=tuple(added),
            deleted=tuple(deleted),
            ignored=tuple(sorted(ignored)),
            unsaveable=tuple(unsaveable),
        )

    def inspect(self, known_tip: CommitId | None = None) -> RepoInspection:
        head_oid, refs = self._refs_snapshot()
        cur_tip = head_oid or refs.get(_ARK_BRANCH)
        if cur_tip is None:
            raise RuntimeError("repository has no accepted tip")
        wt = refs.get("refs/ark/worktree")
        head_is_ark = self._head_is_ark_branch()
        return self._inspect_with(cur_tip, wt, head_is_ark, known_tip=known_tip)

    def _check_clean_for_sync(
        self,
        target_files: dict[str, bytes],
        *,
        cur_tip: CommitId,
        wt: CommitId | None,
        head_is_ark: bool,
    ) -> set[str]:
        insp = self._inspect_with(cur_tip, wt, head_is_ark)
        if insp.edited or insp.added or insp.deleted or insp.unsaveable:
            raise StaleState("working directory has unsaved user edits")
        ignored_set = set(insp.ignored)
        for ig in ignored_set:
            if ig in target_files:
                raise StaleState(f"ignored file in the way: {ig}")
        return ignored_set

    def accept(self, candidate: CommitId, expected_tip: CommitId) -> None:
        self._wait_locks_clear()
        head_oid, refs = self._refs_snapshot()
        cur_tip = head_oid or refs.get(_ARK_BRANCH)
        if cur_tip is None:
            raise RuntimeError("repository has no accepted tip")
        wt = refs.get("refs/ark/worktree")
        if cur_tip == candidate:
            self.finish_worktree_sync()
            return
        if cur_tip != expected_tip:
            raise StaleState(f"expected tip {expected_tip}, found {cur_tip}")
        if self._commit_parent(candidate) != expected_tip:
            raise StaleState("candidate parent does not match expected_tip")

        old_files = self._read_commit_files(expected_tip)
        cand_files = self._read_commit_files(candidate)
        branch_ref = self._branch_ref()
        ignored = self._check_clean_for_sync(
            cand_files, cur_tip=cur_tip, wt=wt, head_is_ark=(branch_ref == _ARK_BRANCH)
        )

        self._hit("accept.before_branch_move")
        cas = self._git(["update-ref", branch_ref, candidate, expected_tip], check=False)
        if cas.returncode != 0:
            raise StaleState(f"compare-and-swap failed for {branch_ref}")
        self._hit("accept.after_branch_move")
        self._sync_folder_to_files(
            cand_files, old_files=old_files, ignored=ignored, skip_ls_files=True
        )
        self._hit("accept.before_worktree_ref")
        self._git(["update-ref", "refs/ark/worktree", candidate])
        self._load_real_index(candidate)

    @staticmethod
    def _next_seq_ref_from(refs: dict[str, CommitId], prefix: str) -> RefName:
        n = 1
        while f"{prefix}/{n}" in refs:
            n += 1
        return RefName(f"{prefix}/{n}")

    def rollback(self, to: CommitId) -> RefName:
        self._wait_locks_clear()
        head_oid, refs = self._refs_snapshot()
        cur_tip = head_oid or refs.get(_ARK_BRANCH)
        if cur_tip is None:
            raise RuntimeError("repository has no accepted tip")
        wt = refs.get("refs/ark/worktree")
        anc = self._git(["merge-base", "--is-ancestor", to, cur_tip], check=False)
        if anc.returncode != 0:
            raise ValueError(f"{to} is not an ancestor of {cur_tip}")

        old_files = self._read_commit_files(cur_tip)
        target_files = self._read_commit_files(to)
        branch_ref = self._branch_ref()
        ignored = self._check_clean_for_sync(
            target_files, cur_tip=cur_tip, wt=wt, head_is_ark=(branch_ref == _ARK_BRANCH)
        )

        ref_name = self._next_seq_ref_from(refs, "refs/ark/replaced")
        self._hit("rollback.before_save_ref")
        self._git(["update-ref", ref_name, cur_tip, _ZERO_OID])
        self._hit("rollback.before_branch_move")
        cas = self._git(["update-ref", branch_ref, to, cur_tip], check=False)
        if cas.returncode != 0:
            raise StaleState(f"compare-and-swap failed for {branch_ref}")
        self._hit("rollback.after_branch_move")
        self._sync_folder_to_files(
            target_files, old_files=old_files, ignored=ignored, skip_ls_files=True
        )
        self._hit("rollback.before_worktree_ref")
        self._git(["update-ref", "refs/ark/worktree", to])
        self._load_real_index(to)
        return ref_name

    def archive(self, commit: CommitId) -> bytes:
        files = self._read_commit_files(commit)
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tf:
            for rel, data in sorted(files.items()):
                if rel.rsplit("/", 1)[-1] in (".gitattributes", ".gitmodules"):
                    continue
                info = tarfile.TarInfo(name=rel)
                info.size = len(data)
                info.mode = 0o644
                tf.addfile(info, io.BytesIO(data))
        return buf.getvalue()

    def keep(self, author_name: str, author_email: str) -> CommitId:
        self._wait_locks_clear()
        head_oid, refs = self._refs_snapshot()
        cur_tip = head_oid or refs.get(_ARK_BRANCH)
        if cur_tip is None:
            raise RuntimeError("repository has no accepted tip")
        wt = refs.get("refs/ark/worktree")
        base_oids = self._read_commit_tree_oids(cur_tip)
        base_files = self._read_commit_files(cur_tip)
        wt_files = self._read_commit_files(wt) if wt is not None and wt != cur_tip else None
        empty_paths: set[str] = set()
        tracked = set(base_files) | (set(wt_files) if wt_files is not None else empty_paths)
        disk_files, ignored, unsaveable = self._scan_folder(tracked_paths=tracked)
        if unsaveable:
            raise ValueError(f"cannot save unsaveable paths: {unsaveable}")

        sync_old: dict[str, bytes] = {}
        pending_target: dict[str, bytes] | None = None
        if wt_files is None:
            committed_files = dict(disk_files)
        else:
            # Preserve genuine user edits while finishing non-conflicting ARK updates (G2b).
            committed_files = dict(base_files)
            sync_target = dict(base_files)
            sync_old = dict(wt_files)
            for p, d in disk_files.items():
                if p in base_files:
                    if d != base_files[p] and d != wt_files.get(p):
                        committed_files[p] = d
                        sync_target[p] = d
                        sync_old[p] = d
                elif d != wt_files.get(p):
                    committed_files[p] = d
                    sync_target[p] = d
                    sync_old[p] = d
            for p in list(base_files):
                if p not in disk_files and p in wt_files:
                    committed_files.pop(p, None)
                    sync_target.pop(p, None)
                    sync_old.pop(p, None)
            pending_target = sync_target

        for rel in committed_files:
            if rel.rsplit("/", 1)[-1] in (".gitattributes", ".gitmodules"):
                continue
            _, errs = validate_export_path(rel, is_dir=False)
            if errs:
                raise ValueError(f"invalid path in keep: {errs[0]}")

        if pending_target is not None:
            self._sync_folder_to_files(
                pending_target, old_files=sync_old, ignored=ignored, skip_ls_files=True
            )

        cid = self._create_commit_from_files(
            committed_files,
            parent=cur_tip,
            message="ark: keep user edits",
            author_name=author_name,
            author_email=author_email,
            reuse_from=(base_files, base_oids),
        )
        branch_ref = self._branch_ref()
        cas = self._git(["update-ref", branch_ref, cid, cur_tip], check=False)
        if cas.returncode != 0:
            raise StaleState(f"compare-and-swap failed for {branch_ref}")
        self._git(["update-ref", "refs/ark/worktree", cid])
        self._load_real_index(cid)
        return cid

    def set_aside(self, last_accepted: CommitId) -> RefName:
        self._wait_locks_clear()
        head_oid, refs = self._refs_snapshot()
        head_is_ark = self._head_is_ark_branch()
        head_cid = head_oid or refs.get(_ARK_BRANCH)
        if head_cid is None:
            raise RuntimeError("repository has no accepted tip")
        if head_is_ark and refs.get("refs/ark/worktree") != head_cid:
            try:
                self.finish_worktree_sync()
            except StaleState:
                # User already edited files after a crash; set_aside saves disk edits below.
                pass
        head_files = self._read_commit_files(head_cid)
        disk_files, ignored, unsaveable = self._scan_folder(tracked_paths=set(head_files))
        if unsaveable:
            raise ValueError(f"cannot save unsaveable paths: {unsaveable}")

        ref_name = self._next_seq_ref_from(refs, "refs/ark/user")
        user_cid = self._create_commit_from_files(
            disk_files, parent=head_cid, message="ark: user edits set aside"
        )
        readback = self._read_commit_files(user_cid)
        if readback != disk_files:
            raise RuntimeError("set_aside verification failed: byte mismatch")
        self._git(["update-ref", ref_name, user_cid, _ZERO_OID])
        self._hit("set_aside.after_user_ref")

        if not head_is_ark:
            self._git(["symbolic-ref", "HEAD", _ARK_BRANCH])
        main_tip = refs.get(_ARK_BRANCH)
        if main_tip is None:
            raise RuntimeError("ARK branch ref is missing")
        if main_tip != last_accepted:
            cas = self._git(["update-ref", _ARK_BRANCH, last_accepted, main_tip], check=False)
            if cas.returncode != 0:
                raise StaleState(f"compare-and-swap failed for {_ARK_BRANCH}")

        accepted_files = self._read_commit_files(last_accepted)
        self._sync_folder_to_files(
            accepted_files, old_files=disk_files, ignored=ignored, skip_ls_files=True
        )
        self._hit("set_aside.before_worktree_ref")
        self._git(["update-ref", "refs/ark/worktree", last_accepted])
        self._load_real_index(last_accepted)
        return ref_name

    def finish_worktree_sync(self) -> None:
        self._wait_locks_clear()
        head_oid, refs = self._refs_snapshot()
        cur_tip = head_oid or refs.get(_ARK_BRANCH)
        if cur_tip is None:
            raise RuntimeError("repository has no accepted tip")
        wt = refs.get("refs/ark/worktree")
        if wt == cur_tip:
            return
        wt_files = self._read_commit_files(wt) if wt is not None else {}
        tip_files = self._read_commit_files(cur_tip)
        tracked = set(wt_files) | set(tip_files)
        disk_files, ignored, unsaveable = self._scan_folder(tracked_paths=tracked)
        if unsaveable:
            raise ValueError(f"cannot sync over unsaveable paths: {unsaveable}")
        for p in tracked | set(disk_files):
            d_val = disk_files.get(p)
            w_val = wt_files.get(p)
            t_val = tip_files.get(p)
            if d_val == t_val:
                continue
            if d_val != w_val:
                raise StaleState(f"user edit at {p!r} blocks worktree sync")
        self._sync_folder_to_files(
            tip_files, old_files=wt_files, ignored=ignored, skip_ls_files=True
        )
        self._git(["update-ref", "refs/ark/worktree", cur_tip])
        self._load_real_index(cur_tip)
