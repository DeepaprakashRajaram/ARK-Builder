"""In-memory fake implementation of `SandboxProvider` and `Sandbox` (S1.3).

Simulates command execution, timeouts, output caps, tar put/get validation,
network policy recording, and lifecycle/reap without processes, network,
sleeping, or host filesystem access.
"""

from __future__ import annotations

import hashlib
import io
import posixpath
import re
import tarfile
from collections.abc import Sequence

from ark.domain.errors import ExportRefused
from ark.domain.ids import RunId
from ark.domain.patterns import matches_any, validate_tar_relpath
from ark.domain.values import (
    CheckOutcome,
    Command,
    ExecResult,
    Exited,
    ExportLimits,
    HealthReport,
    InfrastructureError,
    LimitHit,
    NetworkPolicy,
    Offline,
    SandboxSpec,
    UntrustedArchive,
)

_SH_EXIT_RE = re.compile(r"^\s*exit\s+(\d+)\s*$")
_WORKSPACE = "/workspace"


def _resolve_guest_path(cwd: str, target: str) -> str:
    base = cwd if cwd.startswith("/") else _WORKSPACE
    joined = target if target.startswith("/") else posixpath.join(base, target)
    return posixpath.normpath(joined).replace("\\", "/")


def _cap_text(text: str, cap_bytes: int) -> tuple[str, bool]:
    raw = text.encode("utf-8")
    if len(raw) <= cap_bytes:
        return text, False
    return raw[:cap_bytes].decode("utf-8", errors="replace"), True


class FakeSandbox:
    """In-memory sandbox implementing `ark.domain.ports.Sandbox`."""

    def __init__(self, name: str, spec: SandboxSpec) -> None:
        self.name = name
        self.spec = spec
        self.policy: NetworkPolicy = Offline()
        self._files: dict[str, bytes] = {}
        self._destroyed = False

    @property
    def destroyed(self) -> bool:
        return self._destroyed

    def put(self, archive: bytes) -> None:
        if self._destroyed:
            raise RuntimeError("sandbox has been destroyed")
        staged: dict[str, bytes] = {}
        staged_dirs: set[str] = set()
        existing_dirs = {
            "/".join(parts[:i])
            for path in self._files
            for parts in (path.split("/"),)
            for i in range(1, len(parts))
        }
        try:
            with tarfile.open(fileobj=io.BytesIO(archive), mode="r:*") as tf:
                for member in tf.getmembers():
                    if member.issym() or member.islnk():
                        raise ValueError(f"links not allowed in archive: {member.name!r}")
                    if member.ischr() or member.isblk() or member.isfifo():
                        raise ValueError(f"special files not allowed in archive: {member.name!r}")
                    rel = validate_tar_relpath(member.name)
                    if member.isdir():
                        if rel:
                            if rel in self._files or rel in staged:
                                raise ValueError(f"path collides with existing file: {rel!r}")
                            staged_dirs.add(rel)
                        continue
                    if not member.isreg():
                        raise ValueError(f"unsupported archive entry: {member.name!r}")
                    if not rel:
                        raise ValueError("regular file must have a relative path")
                    parts = rel.split("/")
                    for i in range(1, len(parts)):
                        ancestor = "/".join(parts[:i])
                        if ancestor in self._files or ancestor in staged:
                            raise ValueError(f"parent path is a file: {ancestor!r}")
                        staged_dirs.add(ancestor)
                    if rel in existing_dirs or rel in staged_dirs:
                        raise ValueError(f"path collides with directory: {rel!r}")
                    extracted = tf.extractfile(member)
                    staged[rel] = extracted.read() if extracted is not None else b""
        except tarfile.TarError as exc:
            raise ValueError(f"invalid tar archive: {exc}") from exc

        self._files.update(staged)

    def get(self, include: Sequence[str], limits: ExportLimits) -> UntrustedArchive:
        if self._destroyed:
            raise RuntimeError("sandbox has been destroyed")
        matched = [
            (rel, self._files[rel])
            for rel in sorted(self._files)
            if matches_any(rel, include) and "node_modules" not in rel.split("/")[:-1]
        ]
        if len(matched) > limits.max_files:
            raise ExportRefused(f"too many files: {len(matched)} > {limits.max_files}")
        total_bytes = 0
        for rel, data in matched:
            if len(data) > limits.max_file_bytes:
                raise ExportRefused(
                    f"file {rel!r} exceeds max_file_bytes ({len(data)} > {limits.max_file_bytes})"
                )
            total_bytes += len(data)
            if total_bytes > limits.max_total_bytes:
                raise ExportRefused(
                    "total export exceeds max_total_bytes "
                    f"({total_bytes} > {limits.max_total_bytes})"
                )

        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tf:
            for rel, data in matched:
                info = tarfile.TarInfo(name=rel)
                info.size = len(data)
                tf.addfile(info, io.BytesIO(data))
        return UntrustedArchive(buf.getvalue())

    def set_network(self, policy: NetworkPolicy) -> None:
        if self._destroyed:
            raise RuntimeError("sandbox has been destroyed")
        self.policy = policy

    def destroy(self) -> None:
        self._destroyed = True

    def exec(self, cmd: Command) -> ExecResult:
        if self._destroyed:
            return InfrastructureError("sandbox has been destroyed")
        argv = cmd.argv
        if not argv:
            return InfrastructureError("unsupported in fake")

        code: int
        stdout = ""
        stderr = ""

        if argv == ("true",):
            code = 0
        elif argv == ("false",):
            code = 1
        elif len(argv) == 3 and argv[0] == "sh" and argv[1] == "-c":
            m = _SH_EXIT_RE.fullmatch(argv[2])
            if m is None:
                return InfrastructureError("unsupported in fake")
            code = int(m.group(1)) & 0xFF
        elif len(argv) == 2 and argv[0] == "cat":
            guest = _resolve_guest_path(cmd.cwd, argv[1])
            rel = _workspace_rel(guest)
            if rel is not None and rel in self._files:
                stdout = self._files[rel].decode("utf-8", errors="replace")
                code = 0
            else:
                stderr = f"cat: {argv[1]}: No such file or directory\n"
                code = 1
        elif len(argv) == 3 and argv[0] == "seq" and argv[1] == "1":
            try:
                end = int(argv[2])
            except ValueError:
                return InfrastructureError("unsupported in fake")
            chunks: list[str] = []
            total = 0
            limit = cmd.output_cap_bytes
            for i in range(1, end + 1):
                line = f"{i}\n"
                chunks.append(line)
                total += len(line.encode("utf-8"))
                if total > limit:
                    break
            stdout = "".join(chunks)
            code = 0
        elif len(argv) == 2 and argv[0] == "sleep":
            try:
                duration = float(argv[1])
            except ValueError:
                return InfrastructureError("unsupported in fake")
            if duration < 0:
                return InfrastructureError("unsupported in fake")
            if duration > cmd.timeout_s:
                return LimitHit("time")
            code = 0
        elif len(argv) == 2 and argv[0] == "ls":
            guest = _resolve_guest_path(cmd.cwd, argv[1])
            rel = _workspace_rel(guest)
            if rel is None:
                stderr = f"ls: cannot access '{argv[1]}': No such file or directory\n"
                code = 2
            elif rel == "":
                entries = sorted({p.split("/", 1)[0] for p in self._files})
                stdout = "".join(f"{e}\n" for e in entries)
                code = 0
            elif rel in self._files:
                stdout = f"{argv[1]}\n"
                code = 0
            else:
                prefix = rel + "/"
                entries = sorted(
                    {p[len(prefix) :].split("/", 1)[0] for p in self._files if p.startswith(prefix)}
                )
                if not entries:
                    stderr = f"ls: cannot access '{argv[1]}': No such file or directory\n"
                    code = 2
                else:
                    stdout = "".join(f"{e}\n" for e in entries)
                    code = 0
        elif len(argv) >= 2 and argv[0] == "find" and argv[1] == ".":
            pruned, action = _parse_find_args(argv[2:])
            if pruned is None:
                return InfrastructureError("unsupported in fake")
            lines: list[str] = []
            pruned_dirs: set[str] = set()
            for rel in sorted(self._files):
                parts = rel.split("/")[:-1]
                hit_idx = next((i for i, part in enumerate(parts) if part in pruned), None)
                if hit_idx is not None:
                    if action == "implicit":
                        pruned_dirs.add("/".join(parts[: hit_idx + 1]))
                    continue
                if action == "printf":
                    lines.append(f"{len(self._files[rel])}\t./{rel}\n")
                elif action == "sha256":
                    digest = hashlib.sha256(self._files[rel]).hexdigest()
                    lines.append(f"{digest}  ./{rel}\n")
                else:
                    lines.append(f"./{rel}\n")
            for d in sorted(pruned_dirs):
                lines.append(f"./{d}\n")
            lines.sort()
            stdout = "".join(lines)
            code = 0
        elif (
            len(argv) >= 5
            and argv[0] == "grep"
            and argv[1] in ("-rnF", "-rnE")
            and argv[-1] == "."
            and "--" in argv
        ):
            sep = argv.index("--")
            if sep != len(argv) - 3:
                return InfrastructureError("unsupported in fake")
            excluded = {
                a.removeprefix("--exclude-dir=")
                for a in argv[2:sep]
                if a.startswith("--exclude-dir=")
            }
            if len(excluded) != sep - 2:
                return InfrastructureError("unsupported in fake")
            pattern = argv[sep + 1]
            is_regex = argv[1] == "-rnE"
            try:
                compiled = re.compile(pattern) if is_regex else None
            except re.error as exc:
                stderr = f"grep: invalid regex: {exc}\n"
                code = 2
            else:
                hits: list[str] = []
                for rel in sorted(self._files):
                    parts = rel.split("/")[:-1]
                    if any(part in excluded for part in parts):
                        continue
                    text = self._files[rel].decode("utf-8", errors="replace")
                    for lineno, line in enumerate(text.splitlines(), 1):
                        if (compiled.search(line) is not None) if compiled else (pattern in line):
                            hits.append(f"./{rel}:{lineno}:{line}")
                stdout = "\n".join(hits) + ("\n" if hits else "")
                code = 0 if hits else 1
        else:
            return InfrastructureError("unsupported in fake")

        cap = cmd.output_cap_bytes
        out_capped, out_trunc = _cap_text(stdout, cap)
        err_capped, err_trunc = _cap_text(stderr, cap)
        return Exited(
            code=code,
            stdout=out_capped,
            stderr=err_capped,
            truncated=out_trunc or err_trunc,
        )


def _parse_find_args(rest: Sequence[str]) -> tuple[frozenset[str] | None, str]:
    """Parse `find . [ ( -name D1 -o ... ) -prune -o ] -type f [-print | -printf %s\\t%p\\n]`."""
    args = list(rest)
    pruned: set[str] = set()
    if args and args[0] == "(":
        try:
            close = args.index(")")
        except ValueError:
            return None, ""
        clause = args[1:close]
        if not clause:
            return None, ""
        i = 0
        while i < len(clause):
            if i > 0:
                if clause[i] != "-o":
                    return None, ""
                i += 1
            if i + 1 >= len(clause) or clause[i] != "-name":
                return None, ""
            pruned.add(clause[i + 1])
            i += 2
        if args[close + 1 : close + 3] != ["-prune", "-o"]:
            return None, ""
        args = args[close + 3 :]
    if args == ["-type", "f"]:
        return frozenset(pruned), "implicit"
    if args == ["-type", "f", "-print"]:
        return frozenset(pruned), "print"
    if args == ["-type", "f", "-printf", "%s\\t%p\\n"]:
        return frozenset(pruned), "printf"
    if args == ["-type", "f", "-exec", "sha256sum", "{}", "+"]:
        return frozenset(pruned), "sha256"
    return None, ""


def _workspace_rel(guest_path: str) -> str | None:
    if guest_path == _WORKSPACE:
        return ""
    prefix = _WORKSPACE + "/"
    if guest_path.startswith(prefix):
        return guest_path[len(prefix) :]
    return None


class FakeSandboxProvider:
    """In-memory provider implementing `ark.domain.ports.SandboxProvider`."""

    def __init__(self, *, healthy: bool = True) -> None:
        self._healthy = healthy
        self._sandboxes: list[FakeSandbox] = []
        self._counter = 0

    def set_healthy(self, healthy: bool) -> None:
        self._healthy = healthy

    def self_test(self) -> HealthReport:
        detail = "fake sandbox ready" if self._healthy else "fake sandbox unhealthy"
        return HealthReport((CheckOutcome("fake_sandbox", self._healthy, detail),))

    def create(self, spec: SandboxSpec) -> FakeSandbox:
        self._counter += 1
        name = f"{spec.label}-{self._counter}"
        sandbox = FakeSandbox(name, spec)
        self._sandboxes.append(sandbox)
        return sandbox

    def reap(self, run_id: RunId) -> list[str]:
        reaped: list[str] = []
        for sandbox in self._sandboxes:
            if sandbox.spec.run_id == run_id and not sandbox.destroyed:
                sandbox.destroy()
                reaped.append(sandbox.name)
        return reaped
