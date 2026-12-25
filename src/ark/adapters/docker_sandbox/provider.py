"""Docker Sandboxes (`sbx`) adapter implementing `SandboxProvider` and `Sandbox` (S1.4)."""

from __future__ import annotations

import hashlib
import io
import json
import re
import shlex
import subprocess
import tarfile
import threading
import time
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Protocol, cast

from ark.domain.errors import ExportRefused
from ark.domain.ids import RunId
from ark.domain.patterns import matches_any, validate_tar_relpath
from ark.domain.ports import Sandbox
from ark.domain.values import (
    AllowDomains,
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

from .doctor import check_sandbox_health

DEFAULT_SHELL_KIT = (
    "docker.io/sbx/shell@sha256:6712f66ef26d2a18c6bdd3017ea4f3bd0acd59b24917b0384315fa148d6e8c24"
)
DEFAULT_DISK_GB = 20
_WORKSPACE = "/workspace"
_SANDBOX_PREFIX = "ark-"
_BASELINE_PIDS_FILE = "/run/ark-baseline-pids"
_WINDOWS_LOCK_MARKERS = ("being used by another process", "failed to run sandbox container")
_KIT_REF_RE = re.compile(r"^.+@sha256:[0-9a-f]{64}$")
_DESTROY_TIMEOUT_S = 30.0
_MAX_INVENTORY_BYTES = 16 * 1024 * 1024
_ROOT_PATH = "/usr/sbin:/usr/bin:/sbin:/bin"
_USER_PATH = "/home/agent/.local/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
_ROOT_ENV = ("/usr/bin/env", "-i", f"PATH={_ROOT_PATH}")
_DROP_PRIVS = (
    "/usr/bin/setpriv",
    "--no-new-privs",
    "--reuid=1000",
    "--regid=1000",
    "--clear-groups",
)


class SbxRunner(Protocol):
    """Low-level `sbx` CLI runner interface for testability."""

    def run(
        self,
        args: list[str],
        *,
        stdin_bytes: bytes | None = None,
        timeout_s: float = 60.0,
    ) -> subprocess.CompletedProcess[bytes]: ...

    def popen(self, args: list[str], *, stdin_pipe: bool = False) -> subprocess.Popen[bytes]: ...


class SubprocessSbxRunner:
    """Default `SbxRunner` invoking `sbx --no-input` directly without a shell."""

    def __init__(self, sbx_path: str) -> None:
        if not sbx_path:
            raise ValueError("sbx_path is required")
        self._sbx_path = sbx_path

    def run(
        self,
        args: list[str],
        *,
        stdin_bytes: bytes | None = None,
        timeout_s: float = 60.0,
    ) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(  # noqa: S603 - fixed absolute sbx binary, explicit arg list
            [self._sbx_path, "--no-input", *args],
            input=stdin_bytes,
            capture_output=True,
            timeout=timeout_s,
            check=False,
        )

    def popen(self, args: list[str], *, stdin_pipe: bool = False) -> subprocess.Popen[bytes]:
        return subprocess.Popen(  # noqa: S603 - fixed absolute sbx binary, explicit arg list
            [self._sbx_path, "--no-input", *args],
            stdin=subprocess.PIPE if stdin_pipe else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )


def _run_id_hash(run_id: RunId) -> str:
    return hashlib.sha256(run_id.encode("utf-8")).hexdigest()[:12]


def build_sandbox_name(run_id: RunId, counter: int) -> str:
    """Build a valid `sbx` sandbox name `ark-<12 hex>-<counter>-<6 hex>`."""
    suffix = uuid.uuid4().hex[:6]
    name = f"{_SANDBOX_PREFIX}{_run_id_hash(run_id)}-{counter}-{suffix}"
    return name[:63].rstrip("-.")


def resolve_kit_ref(image_digest: str) -> str:
    """Verify `SandboxSpec.image_digest` is pinned with a 64-hex `@sha256:` digest."""
    if not _KIT_REF_RE.fullmatch(image_digest):
        raise ValueError(f"image_digest must be pinned with @sha256:<64 hex>, got {image_digest!r}")
    return image_digest


def parse_sandboxes_json(raw: bytes) -> list[dict[str, Any]]:
    """Parse `sbx ls --json` output into a list of sandbox dicts."""
    text = raw.decode("utf-8", errors="replace").strip()
    if not text:
        return []
    data: Any = json.loads(text)
    if isinstance(data, list):
        return [
            cast(dict[str, Any], item) for item in cast(list[Any], data) if isinstance(item, dict)
        ]
    if isinstance(data, dict):
        typed = cast(dict[str, Any], data)
        items: Any = typed.get("sandboxes") or typed.get("vms") or []
        if isinstance(items, list):
            return [
                cast(dict[str, Any], item)
                for item in cast(list[Any], items)
                if isinstance(item, dict)
            ]
    raise ValueError("unexpected sbx ls --json output")


def _drain_capped(stream: Any, cap: int, out: bytearray, truncated: list[bool]) -> None:
    if stream is None:
        return
    try:
        while True:
            chunk = stream.read(8192)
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


def _write_stdin_and_close(stream: Any, data: bytes) -> None:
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


def _validate_tar_entries_local(archive: bytes) -> tuple[dict[str, bytes], set[str]]:
    staged: dict[str, bytes] = {}
    staged_dirs: set[str] = set()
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
                        if rel in staged:
                            raise ValueError(f"path collides with file: {rel!r}")
                        staged_dirs.add(rel)
                    continue
                if not member.isreg():
                    raise ValueError(f"unsupported archive entry: {member.name!r}")
                if not rel:
                    raise ValueError("regular file must have a relative path")
                parts = rel.split("/")
                for i in range(1, len(parts)):
                    ancestor = "/".join(parts[:i])
                    if ancestor in staged:
                        raise ValueError(f"parent path is a file: {ancestor!r}")
                    staged_dirs.add(ancestor)
                if rel in staged_dirs:
                    raise ValueError(f"path collides with directory: {rel!r}")
                extracted = tf.extractfile(member)
                staged[rel] = extracted.read() if extracted is not None else b""
    except tarfile.TarError as exc:
        raise ValueError(f"invalid tar archive: {exc}") from exc
    return staged, staged_dirs


def _verify_export_tar_on_host(tar_bytes: bytes, limits: ExportLimits) -> None:
    """Count files, per-file bytes, and total bytes on the host; never trust guest sizes."""
    file_count = 0
    total_bytes = 0
    try:
        with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:*") as tf:
            for member in tf.getmembers():
                if member.issym() or member.islnk():
                    raise ExportRefused(f"links not allowed in export: {member.name!r}")
                if member.ischr() or member.isblk() or member.isfifo():
                    raise ExportRefused(f"special files not allowed in export: {member.name!r}")
                if member.isdir():
                    continue
                if not member.isreg():
                    raise ExportRefused(f"unsupported export entry: {member.name!r}")
                file_count += 1
                if file_count > limits.max_files:
                    raise ExportRefused(f"too many files: {file_count} > {limits.max_files}")
                extracted = tf.extractfile(member)
                size = len(extracted.read()) if extracted is not None else 0
                if size > limits.max_file_bytes:
                    raise ExportRefused(
                        f"file {member.name!r} exceeds max_file_bytes "
                        f"({size} > {limits.max_file_bytes})"
                    )
                total_bytes += size
                if total_bytes > limits.max_total_bytes:
                    raise ExportRefused(
                        "total export exceeds max_total_bytes "
                        f"({total_bytes} > {limits.max_total_bytes})"
                    )
    except tarfile.TarError as exc:
        raise ExportRefused(f"malformed export tar archive: {exc}") from exc


def run_isolation_probe(sbx: Sandbox) -> CheckOutcome:
    """Run active guest isolation probes in `sbx` (fail closed, SEC-10 / R4 / C4)."""
    probe_script = (
        "import os, socket, subprocess, urllib.error, urllib.request\n"
        "assert os.geteuid() != 0, 'running as root'\n"
        "assert subprocess.run(['sudo', '-n', 'true']).returncode != 0, 'sudo worked'\n"
        "sock_open = False\n"
        "try:\n"
        "    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)\n"
        "    s.connect('/var/run/docker.sock')\n"
        "    sock_open = True\n"
        "except OSError:\n"
        "    pass\n"
        "assert not sock_open, 'docker.sock reachable'\n"
        "for url in ('http://169.254.169.254/', 'https://example.com/'):\n"
        "    opened = False\n"
        "    try:\n"
        "        urllib.request.urlopen(url, timeout=3)\n"
        "        opened = True\n"
        "    except urllib.error.HTTPError as e:\n"
        "        if e.code != 403:\n"
        "            opened = True\n"
        "    except Exception:\n"
        "        pass\n"
        "    assert not opened, f'egress open: {url}'\n"
        "tcp_data = b''\n"
        "try:\n"
        "    c = socket.create_connection(('1.1.1.1', 80), timeout=3)\n"
        "    c.settimeout(2)\n"
        "    c.sendall(b'GET / HTTP/1.0\\r\\n\\r\\n')\n"
        "    tcp_data = c.recv(64)\n"
        "    c.close()\n"
        "except OSError:\n"
        "    pass\n"
        "assert tcp_data == b'', f'raw TCP returned bytes: {tcp_data!r}'\n"
        "print('SELFTEST_OK')\n"
    )
    res = sbx.exec(Command(("/usr/bin/python3", "-I", "-S", "-c", probe_script), timeout_s=30))
    ok = isinstance(res, Exited) and res.code == 0 and "SELFTEST_OK" in res.stdout
    detail = "isolation probes passed" if ok else f"probe failed: {res!r}"
    return CheckOutcome("sbx_isolation_probe", ok, detail)


class SbxSandbox:
    """Real `sbx` microVM sandbox implementing `ark.domain.ports.Sandbox`."""

    def __init__(self, name: str, provider: SbxSandboxProvider, runner: SbxRunner) -> None:
        self.name = name
        self._provider = provider
        self._runner = runner
        self._destroyed = False

    def _root_drop_prefix(self, *, interactive: bool = False) -> list[str]:
        base = ["exec"]
        if interactive:
            base.append("-i")
        base.extend(["-u", "root", "-w", "/", self.name, *_ROOT_ENV, *_DROP_PRIVS])
        return base

    def _run_capped(
        self,
        args: list[str],
        *,
        stdout_cap: int,
        stderr_cap: int = 16384,
        stdin_bytes: bytes | None = None,
        timeout_s: float = 120.0,
    ) -> tuple[int, bytes, bytes, bool]:
        proc = self._runner.popen(args, stdin_pipe=stdin_bytes is not None)
        out_buf = bytearray()
        err_buf = bytearray()
        out_trunc = [False]
        err_trunc = [False]
        t_out = threading.Thread(
            target=_drain_capped, args=(proc.stdout, stdout_cap, out_buf, out_trunc)
        )
        t_err = threading.Thread(
            target=_drain_capped, args=(proc.stderr, stderr_cap, err_buf, err_trunc)
        )
        # Start readers before writing stdin so large transfers cannot deadlock (R5).
        t_out.start()
        t_err.start()

        t_in: threading.Thread | None = None
        if stdin_bytes is not None:
            if proc.stdin is None:
                proc.kill()
                raise RuntimeError("missing stdin pipe")
            t_in = threading.Thread(target=_write_stdin_and_close, args=(proc.stdin, stdin_bytes))
            t_in.start()

        try:
            rc = proc.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired as exc:
            proc.kill()
            proc.wait(timeout=10)
            if t_in is not None:
                t_in.join(timeout=5)
            t_out.join(timeout=5)
            t_err.join(timeout=5)
            raise RuntimeError(f"tar export timed out after {timeout_s:.0f}s") from exc

        if t_in is not None:
            t_in.join(timeout=10)
        t_out.join(timeout=10)
        t_err.join(timeout=10)
        return rc, bytes(out_buf), bytes(err_buf), out_trunc[0]

    def _cleanup_uid1000_children(self) -> str | None:
        """Kill any uid=1000 processes not in baseline (R1, R2). Returns error msg or None."""
        cleanup_script = (
            "import os, signal, sys, time\n"
            f"baseline_path = {_BASELINE_PIDS_FILE!r}\n"
            "baseline = {}\n"
            "allowed_exes = set()\n"
            "try:\n"
            "    with open(baseline_path, encoding='utf-8') as f:\n"
            "        for line in f:\n"
            "            parts = line.rstrip('\\n').split(' ', 2)\n"
            "            if len(parts) >= 2 and parts[0].isdigit():\n"
            "                baseline[int(parts[0])] = parts[1]\n"
            "                if len(parts) == 3 and parts[2]:\n"
            "                    exe_p = parts[2]\n"
            "                    if os.path.basename(exe_p).startswith('clipboard-bridg'):\n"
            "                        try:\n"
            "                            if os.stat(exe_p).st_uid == 0:\n"
            "                                allowed_exes.add(exe_p)\n"
            "                        except OSError:\n"
            "                            pass\n"
            "except OSError:\n"
            "    pass\n"
            "my_pid = os.getpid()\n"
            "def _scan_targets():\n"
            "    targets = []\n"
            "    for entry in os.listdir('/proc'):\n"
            "        if not entry.isdigit():\n"
            "            continue\n"
            "        pid = int(entry)\n"
            "        if pid == 1 or pid == my_pid:\n"
            "            continue\n"
            "        try:\n"
            "            with open(f'/proc/{pid}/status', errors='replace') as sf:\n"
            "                status = sf.read()\n"
            "            with open(f'/proc/{pid}/stat', errors='replace') as stf:\n"
            "                stat = stf.read()\n"
            "        except OSError:\n"
            "            continue\n"
            "        ul = [l for l in status.splitlines() if l.startswith('Uid:')]\n"
            "        pl = [l for l in status.splitlines() if l.startswith('PPid:')]\n"
            "        u_parts = (ul[0] if ul else '').split()\n"
            "        p_parts = (pl[0] if pl else '').split()\n"
            "        if len(u_parts) < 2 or u_parts[1] != '1000':\n"
            "            continue\n"
            "        ppid = int(p_parts[1]) if len(p_parts) >= 2 and p_parts[1].isdigit() else -1\n"
            "        rparen = stat.rfind(')')\n"
            "        fields = stat[rparen + 2:].split() if rparen != -1 else []\n"
            "        starttime = fields[19] if len(fields) > 19 else ''\n"
            "        if baseline.get(pid) == starttime and starttime:\n"
            "            continue\n"
            "        if ppid == 1 and allowed_exes:\n"
            "            try:\n"
            "                exe = os.path.realpath(f'/proc/{pid}/exe')\n"
            "                if exe in allowed_exes and os.stat(exe).st_uid == 0:\n"
            "                    continue\n"
            "            except OSError:\n"
            "                pass\n"
            "        targets.append(pid)\n"
            "    return targets\n"
            "for _ in range(40):\n"
            "    targets = _scan_targets()\n"
            "    if not targets:\n"
            "        break\n"
            "    for pid in targets:\n"
            "        try:\n"
            "            os.kill(pid, signal.SIGKILL)\n"
            "        except OSError:\n"
            "            pass\n"
            "    time.sleep(0.1)\n"
            "if _scan_targets():\n"
            "    sys.stderr.write('uid=1000 processes survived cleanup\\n')\n"
            "    sys.exit(2)\n"
        )
        try:
            res = self._runner.run(
                [
                    "exec",
                    "-u",
                    "root",
                    "-w",
                    "/",
                    self.name,
                    *_ROOT_ENV,
                    "/usr/bin/python3",
                    "-I",
                    "-S",
                    "-c",
                    cleanup_script,
                ],
                timeout_s=20.0,
            )
        except (subprocess.TimeoutExpired, OSError) as exc:
            return f"sandbox process cleanup failed: {exc}"
        if res.returncode != 0:
            detail = res.stderr.decode("utf-8", errors="replace").strip()
            return detail or f"sandbox process cleanup failed ({res.returncode})"
        return None

    def put(self, archive: bytes) -> None:
        if self._destroyed:
            raise RuntimeError("sandbox has been destroyed")
        staged, staged_dirs = _validate_tar_entries_local(archive)
        if not staged and not staged_dirs:
            return
        payload = json.dumps({"files": sorted(staged), "dirs": sorted(staged_dirs)}).encode("utf-8")
        check_script = (
            "import json, pathlib, sys\n"
            "data = json.loads(sys.stdin.read())\n"
            "root = pathlib.Path('/workspace')\n"
            "for f in data['files']:\n"
            "    p = root / f\n"
            "    if p.is_dir():\n"
            "        sys.stderr.write(f'collides with dir: {f}')\n"
            "        sys.exit(2)\n"
            "    for anc in p.parents:\n"
            "        if anc == root:\n"
            "            break\n"
            "        if anc.is_file():\n"
            "            sys.stderr.write(f'parent is file: {anc}')\n"
            "            sys.exit(2)\n"
            "for d in data['dirs']:\n"
            "    p = root / d\n"
            "    if p.is_file():\n"
            "        sys.stderr.write(f'collides with file: {d}')\n"
            "        sys.exit(2)\n"
        )
        check_res = self._runner.run(
            [
                *self._root_drop_prefix(interactive=True),
                "/usr/bin/python3",
                "-I",
                "-S",
                "-c",
                check_script,
            ],
            stdin_bytes=payload,
        )
        if check_res.returncode == 2:
            raise ValueError(check_res.stderr.decode("utf-8", errors="replace"))
        if check_res.returncode != 0:
            raise RuntimeError(
                f"put collision check failed: {check_res.stderr.decode('utf-8', errors='replace')}"
            )

        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tf:
            for d in sorted(staged_dirs):
                info = tarfile.TarInfo(name=d)
                info.type = tarfile.DIRTYPE
                info.mode = 0o755
                tf.addfile(info)
            for rel, data in sorted(staged.items()):
                info = tarfile.TarInfo(name=rel)
                info.size = len(data)
                info.mode = 0o644
                tf.addfile(info, io.BytesIO(data))

        extract_res = self._runner.run(
            [
                *self._root_drop_prefix(interactive=True),
                "/usr/bin/tar",
                "-xf",
                "-",
                "-C",
                _WORKSPACE,
            ],
            stdin_bytes=buf.getvalue(),
        )
        if extract_res.returncode != 0:
            raise RuntimeError(
                f"tar extract failed: {extract_res.stderr.decode('utf-8', errors='replace')}"
            )

    def get(self, include: Sequence[str], limits: ExportLimits) -> UntrustedArchive:
        if self._destroyed:
            raise RuntimeError("sandbox has been destroyed")
        if not include:
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w"):
                pass
            return UntrustedArchive(buf.getvalue())

        list_script = (
            "import json, os\n"
            "root = '/workspace'\n"
            "out = []\n"
            "for dirpath, dirnames, filenames in os.walk(root, followlinks=False):\n"
            # B4b: installed npm packages are never part of the project.
            "    dirnames[:] = [d for d in dirnames if d != 'node_modules']\n"
            "    for fn in filenames:\n"
            "        full = os.path.join(dirpath, fn)\n"
            "        if os.path.islink(full) or not os.path.isfile(full):\n"
            "            continue\n"
            "        rel = os.path.relpath(full, root).replace(os.sep, '/')\n"
            "        out.append(rel)\n"
            "print(json.dumps(out))\n"
        )
        inv_rc, inv_out, inv_err, inv_trunc = self._run_capped(
            [
                *self._root_drop_prefix(),
                "/usr/bin/python3",
                "-I",
                "-S",
                "-c",
                list_script,
            ],
            stdout_cap=_MAX_INVENTORY_BYTES,
            timeout_s=60.0,
        )
        if inv_trunc:
            raise ExportRefused("guest file inventory exceeded maximum cap")
        if inv_rc != 0:
            raise RuntimeError(f"get inventory failed: {inv_err.decode('utf-8', errors='replace')}")
        try:
            entries_raw: Any = json.loads(inv_out.decode("utf-8", errors="replace"))
        except json.JSONDecodeError as exc:
            raise ExportRefused(f"malformed guest inventory JSON: {exc}") from exc
        if not isinstance(entries_raw, list):
            raise ExportRefused("malformed guest inventory: expected list")

        matched_paths: list[str] = []
        for item in cast(list[Any], entries_raw):
            if isinstance(item, list):
                seq = cast(list[Any], item)
                rel: Any = seq[0] if seq else None
            else:
                rel = item
            if not isinstance(rel, str):
                raise ExportRefused("malformed guest inventory entry")
            if matches_any(rel, include):
                matched_paths.append(rel)
        matched_paths = sorted(set(matched_paths))

        if len(matched_paths) > limits.max_files:
            raise ExportRefused(f"too many files: {len(matched_paths)} > {limits.max_files}")
        if not matched_paths:
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w"):
                pass
            return UntrustedArchive(buf.getvalue())

        file_list = b"".join(rel.encode("utf-8") + b"\x00" for rel in matched_paths)
        max_tar_bytes = limits.max_total_bytes + max(1024 * 1024, len(matched_paths) * 1024)
        rc, tar_bytes, err_bytes, out_trunc = self._run_capped(
            [
                *self._root_drop_prefix(interactive=True),
                "/usr/bin/tar",
                "-cf",
                "-",
                "--hard-dereference",
                "-C",
                _WORKSPACE,
                "--null",
                "-T",
                "-",
            ],
            stdout_cap=max_tar_bytes,
            stdin_bytes=file_list,
            timeout_s=120.0,
        )
        if out_trunc:
            raise ExportRefused("export archive exceeded bounded tar size")
        if rc != 0:
            raise RuntimeError(
                f"tar export failed ({rc}): {err_bytes.decode('utf-8', errors='replace')}"
            )
        _verify_export_tar_on_host(tar_bytes, limits)
        return UntrustedArchive(tar_bytes)

    def set_network(self, policy: NetworkPolicy) -> None:
        if self._destroyed:
            raise RuntimeError("sandbox has been destroyed")
        if isinstance(policy, AllowDomains):
            for domain in sorted(policy.domains):
                host = domain.strip()
                if not host or ":" in host:
                    raise ValueError(
                        f"invalid domain (port 443 is added automatically): {domain!r}"
                    )
        self._clear_sandbox_rules()
        if isinstance(policy, Offline):
            return
        try:
            for domain in sorted(policy.domains):
                host = domain.strip()
                res = self._runner.run(
                    ["policy", "allow", "network", "--sandbox", self.name, f"{host}:443"]
                )
                if res.returncode != 0:
                    err_text = res.stderr.decode("utf-8", errors="replace")
                    raise RuntimeError(f"failed to allow {host}:443: {err_text}")
        except Exception:
            self._clear_sandbox_rules()
            raise

    def _list_all_rules(self) -> list[dict[str, Any]]:
        res = self._runner.run(["policy", "ls", self.name, "--json"])
        if res.returncode != 0:
            detail = res.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"policy ls failed ({res.returncode}): {detail}")
        try:
            data: Any = json.loads(res.stdout.decode("utf-8", errors="replace") or "{}")
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"unexpected policy ls --json output: {exc}") from exc
        if not isinstance(data, dict):
            raise RuntimeError("unexpected policy ls --json output: expected object")
        rules_raw = cast(dict[str, Any], data).get("rules")
        if not isinstance(rules_raw, list):
            raise RuntimeError("unexpected policy ls --json output: missing rules list")
        return [
            cast(dict[str, Any], item)
            for item in cast(list[Any], rules_raw)
            if isinstance(item, dict)
        ]

    def _clear_sandbox_rules(self) -> None:
        for rule in self._list_all_rules():
            if rule.get("sandbox_id") != self.name or rule.get("resource_type") != "network":
                continue
            rule_id = rule.get("id")
            if not rule_id:
                continue
            rm_res = self._runner.run(
                [
                    "policy",
                    "rm",
                    "network",
                    "--sandbox",
                    self.name,
                    "--id",
                    str(rule_id),
                    "--force",
                ]
            )
            if rm_res.returncode != 0:
                detail = rm_res.stderr.decode("utf-8", errors="replace").strip()
                raise RuntimeError(f"policy rm failed ({rm_res.returncode}): {detail}")

        # R6: refuse any active network allow rule in the reply, whatever its sandbox_id.
        remaining = [
            r
            for r in self._list_all_rules()
            if r.get("resource_type") == "network"
            and r.get("decision") == "allow"
            and r.get("status", "active") == "active"
        ]
        if remaining:
            raise RuntimeError(f"network allow rule remained after clearing: {remaining}")

    def exec(self, cmd: Command) -> ExecResult:
        if self._destroyed:
            return InfrastructureError("sandbox has been destroyed")
        if not cmd.argv:
            return InfrastructureError("empty command argv")
        if cmd.timeout_s <= 0:
            return LimitHit("time")

        timeout_s = int(cmd.timeout_s)
        inner = (
            f"export PATH={shlex.quote(_USER_PATH)} HOME=/home/agent USER=agent LOGNAME=agent && "
            f"cd {shlex.quote(cmd.cwd)} && "
            f"ulimit -u 256 && "
            f"exec /usr/bin/timeout -k 2s {timeout_s}s {shlex.join(cmd.argv)}"
        )
        args = [
            "exec",
            "-u",
            "root",
            "-w",
            "/",
            self.name,
            *_ROOT_ENV,
            *_DROP_PRIVS,
            "/usr/bin/bash",
            "-c",
            inner,
        ]
        started = time.monotonic()
        try:
            proc = self._runner.popen(args)
        except OSError as exc:
            return InfrastructureError(f"failed to start sbx exec: {exc}")

        out_buf = bytearray()
        err_buf = bytearray()
        out_trunc = [False]
        err_trunc = [False]
        cap = cmd.output_cap_bytes
        t_out = threading.Thread(target=_drain_capped, args=(proc.stdout, cap, out_buf, out_trunc))
        t_err = threading.Thread(target=_drain_capped, args=(proc.stderr, cap, err_buf, err_trunc))
        t_out.start()
        t_err.start()

        timed_out_host = False
        elapsed = 0.0
        cleanup_err: str | None = None
        try:
            try:
                rc = proc.wait(timeout=timeout_s + 30)
            except subprocess.TimeoutExpired:
                timed_out_host = True
                proc.kill()
                proc.wait(timeout=10)
                rc = 124
            elapsed = time.monotonic() - started
            t_out.join(timeout=10)
            t_err.join(timeout=10)
        finally:
            cleanup_err = self._cleanup_uid1000_children()

        if cleanup_err is not None:
            return InfrastructureError(cleanup_err)

        stdout = out_buf.decode("utf-8", errors="replace")
        stderr = err_buf.decode("utf-8", errors="replace")
        truncated = out_trunc[0] or err_trunc[0]

        if timed_out_host or (rc in (124, 137) and elapsed >= max(0.0, timeout_s - 0.2)):
            return LimitHit("time", stdout, stderr)

        if rc == 125:
            probe = self._runner.run(
                [
                    "exec",
                    "-u",
                    "root",
                    "-w",
                    "/",
                    self.name,
                    *_ROOT_ENV,
                    *_DROP_PRIVS,
                    "/usr/bin/true",
                ],
                timeout_s=15.0,
            )
            if probe.returncode == 0:
                return Exited(125, stdout, stderr, truncated)
            return InfrastructureError(stderr or "sbx exec failed (exit 125)")

        return Exited(rc, stdout, stderr, truncated)

    def destroy(self) -> None:
        if self._destroyed:
            return
        self._provider.destroy_sandbox(self.name)
        self._destroyed = True


class SbxSandboxProvider:
    """`SandboxProvider` backed by Docker Sandboxes (`sbx`)."""

    def __init__(
        self,
        *,
        sbx_path: str | None = None,
        runner: SbxRunner | None = None,
        default_kit: str = DEFAULT_SHELL_KIT,
        state_dir: Path | None = None,
        destroy_timeout_s: float = _DESTROY_TIMEOUT_S,
    ) -> None:
        if runner is None:
            if not sbx_path:
                raise ValueError("sbx_path is required when runner is None")
            self.runner: SbxRunner = SubprocessSbxRunner(sbx_path)
        else:
            self.runner = runner
        self._default_kit = default_kit
        self._state_dir = state_dir
        self._destroy_timeout_s = destroy_timeout_s
        self._counter = 0

    def _list_sandboxes(self) -> list[dict[str, Any]]:
        try:
            res = self.runner.run(["ls", "--json"], timeout_s=30.0)
        except (subprocess.TimeoutExpired, OSError) as exc:
            raise RuntimeError(f"sbx ls failed: {exc}") from exc
        if res.returncode != 0:
            raise RuntimeError(
                f"sbx ls failed ({res.returncode}): {res.stderr.decode('utf-8', errors='replace')}"
            )
        try:
            return parse_sandboxes_json(res.stdout)
        except (ValueError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"sbx ls failed: {exc}") from exc

    def destroy_sandbox(self, name: str) -> None:
        deadline = time.monotonic() + self._destroy_timeout_s
        rm_timed_out = False
        try:
            self.runner.run(["rm", "-f", name], timeout_s=max(1.0, self._destroy_timeout_s))
        except subprocess.TimeoutExpired:
            rm_timed_out = True

        if not rm_timed_out and self._wait_until_gone_by(name, deadline):
            return

        # Removal failed or stalled: check for non-ARK sandboxes before restarting daemon.
        sandboxes = self._list_sandboxes()
        foreign = [
            str(s.get("name", ""))
            for s in sandboxes
            if not str(s.get("name", "")).startswith(_SANDBOX_PREFIX)
        ]
        if foreign:
            raise RuntimeError(
                f"sandbox {name!r} did not exit within {self._destroy_timeout_s:.0f}s and "
                f"non-ARK sandboxes are present ({foreign}); refusing daemon restart"
            )

        restart = self.runner.run(["daemon", "restart"], timeout_s=60.0)
        if restart.returncode != 0:
            raise RuntimeError(
                f"daemon restart failed: {restart.stderr.decode('utf-8', errors='replace')}"
            )
        retry_deadline = time.monotonic() + self._destroy_timeout_s
        try:
            self.runner.run(["rm", "-f", name], timeout_s=max(1.0, self._destroy_timeout_s))
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(f"sandbox {name!r} rm timed out after daemon restart") from exc
        if not self._wait_until_gone_by(name, retry_deadline):
            raise RuntimeError(f"sandbox {name!r} still present after daemon restart")

    def _wait_until_gone_by(self, name: str, deadline: float) -> bool:
        while True:
            sandboxes = self._list_sandboxes()
            if not any(str(s.get("name", "")) == name for s in sandboxes):
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.5)

    def create(self, spec: SandboxSpec) -> SbxSandbox:
        if spec.disk_gb != DEFAULT_DISK_GB:
            raise ValueError(
                f"sbx does not support custom disk_gb (requested {spec.disk_gb}, "
                f"fixed at {DEFAULT_DISK_GB})"
            )
        self._counter += 1
        name = build_sandbox_name(spec.run_id, self._counter)
        kit_ref = resolve_kit_ref(spec.image_digest)
        args = [
            "create",
            "--name",
            name,
            "--cpus",
            str(spec.cpus),
            "-m",
            f"{spec.memory_mb}m",
            "--skills",
            "off",
            "--static-mcp",
            "none",
            "--pull",
            "missing",
            kit_ref,
        ]
        res = self.runner.run(args, timeout_s=300.0)
        if res.returncode != 0:
            err = res.stderr.decode("utf-8", errors="replace").lower()
            if any(marker in err for marker in _WINDOWS_LOCK_MARKERS):
                time.sleep(1.0)
                res = self.runner.run(args, timeout_s=300.0)
        if res.returncode != 0:
            raise RuntimeError(
                f"sbx create failed ({res.returncode}): "
                f"{res.stderr.decode('utf-8', errors='replace')}"
            )

        sbx = SbxSandbox(name, self, self.runner)
        try:
            prep_script = (
                "import os\n"
                "os.makedirs('/workspace', exist_ok=True)\n"
                "os.chown('/workspace', 1000, 1000)\n"
                "lines = []\n"
                "for entry in os.listdir('/proc'):\n"
                "    if not entry.isdigit():\n"
                "        continue\n"
                "    pid = int(entry)\n"
                "    try:\n"
                "        with open(f'/proc/{pid}/status', errors='replace') as sf:\n"
                "            status = sf.read()\n"
                "        with open(f'/proc/{pid}/stat', errors='replace') as stf:\n"
                "            stat = stf.read()\n"
                "    except OSError:\n"
                "        continue\n"
                "    ul = [l for l in status.splitlines() if l.startswith('Uid:')]\n"
                "    u_parts = (ul[0] if ul else '').split()\n"
                "    if len(u_parts) < 2 or u_parts[1] != '1000':\n"
                "        continue\n"
                "    rparen = stat.rfind(')')\n"
                "    fields = stat[rparen + 2:].split() if rparen != -1 else []\n"
                "    starttime = fields[19] if len(fields) > 19 else ''\n"
                "    try:\n"
                "        exe = os.path.realpath(f'/proc/{pid}/exe')\n"
                "    except OSError:\n"
                "        exe = ''\n"
                "    if starttime:\n"
                "        lines.append(f'{pid} {starttime} {exe}\\n')\n"
                f"with open({_BASELINE_PIDS_FILE!r}, 'w', encoding='utf-8') as out:\n"
                "    out.writelines(lines)\n"
                f"os.chmod({_BASELINE_PIDS_FILE!r}, 0o600)\n"
            )
            prep = self.runner.run(
                [
                    "exec",
                    "-u",
                    "root",
                    "-w",
                    "/",
                    name,
                    *_ROOT_ENV,
                    "/usr/bin/python3",
                    "-I",
                    "-S",
                    "-c",
                    prep_script,
                ],
                timeout_s=30.0,
            )
            if prep.returncode != 0:
                raise RuntimeError("failed to prepare /workspace")
            sbx.set_network(Offline())
        except BaseException:
            sbx.destroy()
            raise
        return sbx

    def reap(self, run_id: RunId) -> list[str]:
        prefix = f"{_SANDBOX_PREFIX}{_run_id_hash(run_id)}-"
        reaped: list[str] = []
        for item in self._list_sandboxes():
            name = str(item.get("name", ""))
            if name.startswith(prefix):
                self.destroy_sandbox(name)
                reaped.append(name)
        return reaped

    def self_test(self) -> HealthReport:
        def _text_run(argv: list[str]) -> subprocess.CompletedProcess[str]:
            raw = self.runner.run(argv[2:] if argv[:2] == ["sbx", "--no-input"] else argv)
            return subprocess.CompletedProcess(
                args=argv,
                returncode=raw.returncode,
                stdout=raw.stdout.decode("utf-8", errors="replace"),
                stderr=raw.stderr.decode("utf-8", errors="replace"),
            )

        base = check_sandbox_health(run=_text_run, state_dir=self._state_dir)
        outcomes = list(base.checks)
        if not base.ok:
            return HealthReport(tuple(outcomes))

        # Active isolation probes in a throwaway sandbox (fail closed, SEC-10).
        probe_spec = SandboxSpec(
            image_digest=self._default_kit,
            run_id=RunId("selftest"),
            label="selftest",
            cpus=2,
            memory_mb=1024,
        )
        sbx = self.create(probe_spec)
        try:
            outcomes.append(run_isolation_probe(sbx))
        finally:
            sbx.destroy()

        return HealthReport(tuple(outcomes))
