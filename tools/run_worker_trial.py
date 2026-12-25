"""CLI runner for the S2.5 worker trial (reference check, dry-run, live Part B, report).

Wires `ClaudeAgentRunner` (`build_ark_server` per session) and
`SbxSandboxProvider` (network `Offline()`). Supports:

  uv run python tools/run_worker_trial.py --reference-check
  uv run python tools/run_worker_trial.py --reference-check --memory-mb 2048 --cpus 2
  uv run python tools/run_worker_trial.py --arm haiku_brief --task t1-slugify --dry-run
  uv run python tools/run_worker_trial.py --arm haiku_brief --task t1-slugify
  uv run python tools/run_worker_trial.py --report
"""

from __future__ import annotations

import argparse
import ctypes
import io
import json
import shutil
import sys
import tarfile
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from ark.adapters.claude_agent import ClaudeAgentRunner, build_ark_server
from ark.adapters.docker_sandbox import DEFAULT_SHELL_KIT, SbxSandboxProvider
from ark.adapters.fake_agent import FakeAgentRunner, Recording
from ark.adapters.fake_sandbox import FakeSandbox
from ark.adapters.store import SqliteStore
from ark.agent.tools import ToolDef
from ark.agent.worker_brief import WorkerBrief
from ark.app.worker_trial import (
    MemorySample,
    TrialArm,
    TrialFixture,
    build_trial_report,
    load_persisted_records,
    load_trial_fixtures,
    parse_pytest_solved,
    render_trial_report,
    run_configured_arm,
    save_persisted_record,
    verify_with_pytest,
)
from ark.domain.ids import RunId
from ark.domain.limits import LimitConfig
from ark.domain.ports import AgentRunner, Sandbox
from ark.domain.values import (
    Command,
    Exited,
    Finished,
    HealthReport,
    Listener,
    Offline,
    SandboxSpec,
    SessionEvent,
    SessionResult,
    SessionSpec,
    Usage,
)

REPO = Path(__file__).resolve().parents[1]
TASKS_ROOT = REPO / "benchmark" / "tasks"
DEFAULT_RESULTS_DIR = REPO / ".ark" / "s25"


class _MemoryStatusEx(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


def host_free_ram_mb() -> float | None:
    """Return available host physical RAM in MiB (Windows `GlobalMemoryStatusEx`)."""
    if sys.platform != "win32":
        return None
    status = _MemoryStatusEx()
    status.dwLength = ctypes.sizeof(_MemoryStatusEx)
    ok = ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
    if not ok:
        return None
    return round(status.ullAvailPhys / (1024 * 1024), 1)


def sandbox_peak_memory_mb(sandbox: Sandbox) -> float | None:
    """Read peak or used memory inside the sandbox in MiB."""
    script = (
        "if [ -r /sys/fs/cgroup/memory.peak ]; then cat /sys/fs/cgroup/memory.peak; "
        "elif [ -r /sys/fs/cgroup/memory.current ]; then cat /sys/fs/cgroup/memory.current; "
        "else awk '/MemTotal:/{t=$2}/MemAvailable:/{a=$2}END{print (t-a)*1024}' /proc/meminfo; fi"
    )
    res = sandbox.exec(Command(argv=("sh", "-c", script), output_cap_bytes=4096))
    if not isinstance(res, Exited) or res.code != 0:
        return None
    raw = res.stdout.strip().splitlines()[0].strip() if res.stdout.strip() else ""
    if raw.isdigit():
        return round(int(raw) / (1024 * 1024), 1)
    return None


def _build_pytest_tar(sandbox: Sandbox) -> str:
    """Copy hash-locked pytest closure from this host venv into the sandbox offline."""
    if str(REPO) not in sys.path:
        sys.path.insert(0, str(REPO))
    from tools.verify_benchmark import ROOT_DISTS, dist_closure, target_environment

    ver_res = sandbox.exec(
        Command(
            argv=("python3", "-c", "import platform; print(platform.python_version())"),
            output_cap_bytes=1024,
        )
    )
    if not isinstance(ver_res, Exited) or ver_res.code != 0:
        raise RuntimeError("failed to query Python version inside sandbox")
    py_ver = ver_res.stdout.strip()
    dists = dist_closure(ROOT_DISTS, target_environment(py_ver))

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for dist in dists:
            for file_entry in dist.files or ():
                rel = file_entry.as_posix()
                if rel.startswith("..") or "__pycache__" in rel or rel.endswith(".pyc"):
                    continue
                src = Path(str(file_entry.locate()))
                if not src.is_file():
                    continue
                tf.add(src, arcname=f".ark-pytest-site/{rel}")

    sandbox.put(buf.getvalue())
    return "/workspace/.ark-pytest-site"


def _read_tree(root: Path) -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    if not root.is_dir():
        return files
    for path in sorted(root.rglob("*")):
        if path.is_file():
            files[path.relative_to(root).as_posix()] = path.read_bytes()
    return files


def _build_tar(files: Mapping[str, bytes], prefix: str = "") -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for rel, data in sorted(files.items()):
            name = f"{prefix}/{rel}" if prefix else rel
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _run_pytest_subdir(
    sandbox: Sandbox,
    subdir: str,
    test_paths: Sequence[str],
    site_dir: str,
) -> tuple[bool, int, str]:
    abs_src = f"/workspace/{subdir}/src"
    argv = ("env", f"PYTHONPATH={abs_src}:{site_dir}", "python3", "-m", "pytest", "-q", *test_paths)
    res = sandbox.exec(
        Command(
            argv=argv,
            cwd=f"/workspace/{subdir}",
            timeout_s=120,
            output_cap_bytes=256 * 1024,
        )
    )
    if not isinstance(res, Exited):
        return False, -1, str(res)
    out = f"{res.stdout}\n{res.stderr}".strip()
    return parse_pytest_solved(res.code, out), res.code, out


def _fake_brief_text(fixture: TrialFixture, *, retry: bool = False) -> str:
    suffix = " (retry)" if retry else ""
    uses = "\n".join(f"- {u}" for u in fixture.uses) if fixture.uses else "None."
    provides = "\n".join(f"- {p}" for p in fixture.provides) if fixture.provides else "None."
    return WorkerBrief(
        aim=f"{fixture.title}{suffix}",
        write_set=", ".join(fixture.write_set),
        structure="Imports first, then types, then functions matching repository style.",
        symbols=f"Implement declared contract:\n{provides}",
        ledger_uses=uses,
        must_not_touch="Files outside the write-set and protected config.",
        checks="Run visible unit tests inside the sandbox.",
    ).render()


def _fake_lead_runner_factory(fixture: TrialFixture, *, retry: bool = False):
    text = _fake_brief_text(fixture, retry=retry)
    pts = 2_000_000 if retry else 1_500_000

    def factory(tools: tuple[ToolDef, ...]) -> AgentRunner:
        submit_tool = next(t for t in tools if t.name == "submit")

        class _FakeLead:
            def self_test(self) -> HealthReport:
                return HealthReport(())

            def run(self, spec: SessionSpec, on_event: Listener) -> SessionResult:
                del spec
                on_event(SessionEvent("tool_use", {"name": "submit"}))
                submit_tool.call({"summary": text})
                return Finished(Usage(micropoints=pts))

            def stop(self) -> None:
                return None

        return _FakeLead()

    return factory


def _fake_worker_runner_factory(arm: TrialArm):
    pts = 25_000_000 if arm is TrialArm.SONNET_ALONE else 2_000_000

    def factory(tools: tuple[ToolDef, ...]) -> AgentRunner:
        del tools
        return FakeAgentRunner(
            [
                Recording(
                    events=(SessionEvent("tool_use", {"name": "read_file"}),),
                    result=Finished(Usage(micropoints=pts)),
                )
            ]
        )

    return factory


def run_reference_check(*, memory_mb: int, cpus: int, keep_alive_seconds: int) -> int:
    """Verify every task reference passes and every broken variant fails in `sbx`."""
    sbx_path = shutil.which("sbx")
    if not sbx_path:
        print("ERROR: sbx not found on PATH", file=sys.stderr)
        return 2

    fixtures = load_trial_fixtures(TASKS_ROOT)
    provider = SbxSandboxProvider(sbx_path=sbx_path)
    spec = SandboxSpec(
        image_digest=DEFAULT_SHELL_KIT,
        run_id=RunId(f"s25-ref-{memory_mb}m-{cpus}c"),
        label="s25-refcheck",
        cpus=cpus,
        memory_mb=memory_mb,
    )

    host_before = host_free_ram_mb()
    host_min = host_before
    sandbox = provider.create(spec)
    all_ok = True
    results: list[dict[str, object]] = []
    try:
        sandbox.set_network(Offline())
        site_dir = _build_pytest_tar(sandbox)
        cur = host_free_ram_mb()
        if cur is not None and (host_min is None or cur < host_min):
            host_min = cur

        for fx in fixtures:
            task_dir = TASKS_ROOT / fx.task_id
            ref_files = _read_tree(task_dir / "reference")
            test_paths = tuple(sorted(p for p in fx.hidden_tests if p.endswith(".py")))

            ref_sub = f"_ref_{fx.task_id}"
            ref_payload = {**fx.repo_files, **ref_files, **fx.hidden_tests}
            sandbox.put(_build_tar(ref_payload, prefix=ref_sub))
            ref_ok, ref_code, ref_out = _run_pytest_subdir(sandbox, ref_sub, test_paths, site_dir)
            if not ref_ok:
                all_ok = False
            print(f"[REF]    {fx.task_id}: solved={ref_ok} (exit={ref_code})")
            if not ref_ok:
                print(f"         {ref_out}")

            broken_results: list[dict[str, object]] = []
            broken_root = task_dir / "broken"
            if broken_root.is_dir():
                for vdir in sorted(p for p in broken_root.iterdir() if p.is_dir()):
                    vfiles = {
                        k: v for k, v in _read_tree(vdir).items() if Path(k).name != "variant.json"
                    }
                    b_sub = f"_brk_{fx.task_id}_{vdir.name}"
                    b_payload = {**fx.repo_files, **vfiles, **fx.hidden_tests}
                    sandbox.put(_build_tar(b_payload, prefix=b_sub))
                    b_ok, b_code, _ = _run_pytest_subdir(sandbox, b_sub, test_paths, site_dir)
                    failed_as_expected = not b_ok
                    if not failed_as_expected:
                        all_ok = False
                    print(
                        f"[BROKEN] {fx.task_id}/{vdir.name}: "
                        f"failed_as_expected={failed_as_expected} (exit={b_code})"
                    )
                    broken_results.append(
                        {"variant": vdir.name, "solved": b_ok, "exit_code": b_code}
                    )

            cur = host_free_ram_mb()
            if cur is not None and (host_min is None or cur < host_min):
                host_min = cur

            results.append(
                {
                    "task_id": fx.task_id,
                    "reference_solved": ref_ok,
                    "reference_exit": ref_code,
                    "broken": broken_results,
                }
            )

        sb_peak = sandbox_peak_memory_mb(sandbox)
        if keep_alive_seconds > 0:
            print(f"Keeping sandbox alive for {keep_alive_seconds}s to measure host RAM return...")
            time.sleep(keep_alive_seconds)
        host_after_1m = host_free_ram_mb()
    finally:
        sandbox.destroy()

    memory = MemorySample(
        sandbox_peak_mb=sb_peak,
        host_free_before_mb=host_before,
        host_free_peak_mb=host_min,
        host_free_after_1m_mb=host_after_1m,
    )
    summary = {
        "sandbox_memory_mb": memory_mb,
        "sandbox_cpus": cpus,
        "all_ok": all_ok,
        "memory": {
            "sandbox_peak_mb": memory.sandbox_peak_mb,
            "host_free_before_mb": memory.host_free_before_mb,
            "host_free_peak_mb": memory.host_free_peak_mb,
            "host_free_after_1m_mb": memory.host_free_after_1m_mb,
        },
        "tasks": results,
    }
    print(json.dumps(summary, indent=2))
    return 0 if all_ok else 1


def _run_arm(
    arm: TrialArm,
    task_id: str,
    *,
    memory_mb: int,
    cpus: int,
    results_dir: Path,
    dry_run: bool,
) -> int:
    """Run one trial arm end-to-end (live or `--dry-run`) and persist the record."""
    fixtures = {f.task_id: f for f in load_trial_fixtures(TASKS_ROOT)}
    if task_id not in fixtures:
        print(
            f"ERROR: unknown task {task_id!r}; expected one of {sorted(fixtures)}", file=sys.stderr
        )
        return 2
    fixture = fixtures[task_id]
    results_dir.mkdir(parents=True, exist_ok=True)
    db_path = results_dir / f"{task_id}-{arm.value}-{int(time.time() * 1000)}.sqlite3"
    store = SqliteStore.open(db_path)
    limit_cfg = LimitConfig(
        run_limit_micropoints=600_000_000,
        task_limit_micropoints=150_000_000,
        session_cap_micropoints=100_000_000,
    )

    mem_box: dict[str, float | None] = {
        "sb_peak": None,
        "host_before": None,
        "host_peak": None,
        "host_after_1m": None,
    }
    capture_mem: Callable[[Sandbox], None] | None = None
    if dry_run:
        counter = {"n": 0}

        def sandbox_factory(purpose: str) -> Sandbox:
            counter["n"] += 1
            return FakeSandbox(
                f"dry-{purpose}-{counter['n']}",
                SandboxSpec(
                    image_digest=DEFAULT_SHELL_KIT,
                    run_id=RunId(f"s25-dry-{task_id}-{arm.value}"),
                    label=f"s25-{purpose}",
                    cpus=cpus,
                    memory_mb=memory_mb,
                ),
            )

        def verifier(sb: Sandbox, fx: TrialFixture) -> bool:
            del sb, fx
            # In dry-run, fail haiku_brief so haiku_retry can exercise the full retry flow.
            return arm is not TrialArm.HAIKU_BRIEF

        worker_factory = _fake_worker_runner_factory(arm)
        lead_factory = _fake_lead_runner_factory(fixture, retry=(arm is TrialArm.HAIKU_RETRY))
        memory_sample: MemorySample | None = MemorySample(
            sandbox_peak_mb=0.0,
            host_free_before_mb=host_free_ram_mb(),
            host_free_peak_mb=host_free_ram_mb(),
            host_free_after_1m_mb=host_free_ram_mb(),
        )
    else:
        sbx_path = shutil.which("sbx")
        if not sbx_path:
            print("ERROR: sbx not found on PATH", file=sys.stderr)
            return 2
        provider = SbxSandboxProvider(sbx_path=sbx_path)
        host_before = host_free_ram_mb()
        mem_box["host_before"] = host_before
        mem_box["host_peak"] = host_before

        def sandbox_factory(purpose: str) -> Sandbox:
            spec = SandboxSpec(
                image_digest=DEFAULT_SHELL_KIT,
                run_id=RunId(f"s25-{task_id}-{arm.value}-{purpose}"),
                label=f"s25-{purpose}",
                cpus=cpus,
                memory_mb=memory_mb,
            )
            sb = provider.create(spec)
            sb.set_network(Offline())
            return sb

        def _capture_mem(sb: Sandbox) -> None:
            mem_box["sb_peak"] = sandbox_peak_memory_mb(sb)
            cur = host_free_ram_mb()
            if cur is not None:
                prev_min = mem_box["host_peak"]
                mem_box["host_peak"] = cur if prev_min is None else min(prev_min, cur)

        capture_mem = _capture_mem

        def worker_factory(tools: tuple[ToolDef, ...]) -> AgentRunner:
            server = build_ark_server(tools, [t.name for t in tools])
            return ClaudeAgentRunner(mcp_servers={"ark": server})

        def lead_factory(tools: tuple[ToolDef, ...]) -> AgentRunner:
            server = build_ark_server(tools, [t.name for t in tools])
            return ClaudeAgentRunner(mcp_servers={"ark": server})

        def verifier(sb: Sandbox, fx: TrialFixture) -> bool:
            site_dir = _build_pytest_tar(sb)
            return verify_with_pytest(sb, fx, site_packages_dir=site_dir)

        memory_sample = MemorySample(host_free_before_mb=host_before)

    persisted = run_configured_arm(
        store,
        fixture,
        arm,
        results_dir=results_dir,
        sandbox_factory=sandbox_factory,
        worker_runner_factory=worker_factory,
        lead_runner_factory=lead_factory,
        verifier=verifier,
        limit_config=limit_cfg,
        memory_sample=memory_sample,
        on_before_model_destroy=capture_mem,
        visible_failure_override="(dry-run visible failure)" if dry_run else None,
    )
    if not dry_run:
        from dataclasses import replace

        final_mem = MemorySample(
            sandbox_peak_mb=mem_box["sb_peak"],
            host_free_before_mb=mem_box["host_before"],
            host_free_peak_mb=mem_box["host_peak"],
            host_free_after_1m_mb=host_free_ram_mb(),
        )
        persisted = replace(persisted, record=replace(persisted.record, memory=final_mem))
    saved_path = save_persisted_record(results_dir, persisted)
    r = persisted.record
    print(
        json.dumps(
            {
                "task_id": r.task_id,
                "arm": r.arm.value,
                "routing": r.routing,
                "effort": r.effort,
                "brief_effort": r.brief_effort,
                "dry_run": dry_run,
                "solved": r.solved,
                "points": round(r.points_micropoints / 1_000_000, 3),
                "brief_points": round(r.brief_points_micropoints / 1_000_000, 3),
                "review_points": round(r.review_points_micropoints / 1_000_000, 3),
                "total_points": round(r.total_points_micropoints / 1_000_000, 3),
                "turns": r.turns,
                "tokens": {
                    "input": r.input_tokens,
                    "cached": r.cached_tokens,
                    "output": r.output_tokens,
                    "brief_input": r.brief_input_tokens,
                    "brief_cached": r.brief_cached_tokens,
                    "brief_output": r.brief_output_tokens,
                    "review_input": r.review_input_tokens,
                    "review_cached": r.review_cached_tokens,
                    "review_output": r.review_output_tokens,
                },
                "stop_reason": r.stop_reason,
                "write_set_violations": list(r.write_set_violations),
                "memory": (
                    {
                        "sandbox_peak_mb": r.memory.sandbox_peak_mb,
                        "host_free_before_mb": r.memory.host_free_before_mb,
                        "host_free_peak_mb": r.memory.host_free_peak_mb,
                        "host_free_after_1m_mb": r.memory.host_free_after_1m_mb,
                    }
                    if r.memory is not None
                    else None
                ),
                "saved_to": str(saved_path),
            },
            indent=2,
        )
    )
    return 0


def _run_report(results_dir: Path) -> int:
    persisted = load_persisted_records(results_dir)
    if not persisted:
        print(f"No trial records found in {results_dir}")
        return 1
    report = build_trial_report([p.record for p in persisted])
    print(render_trial_report(report))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="S2.5 worker-trial runner")
    parser.add_argument("--reference-check", action="store_true", help="Run no-model ref check")
    parser.add_argument("--report", action="store_true", help="Print report from saved records")
    parser.add_argument("--arm", choices=[a.value for a in TrialArm], help="Trial arm")
    parser.add_argument("--task", help="Task id under benchmark/tasks (for --arm)")
    parser.add_argument("--dry-run", action="store_true", help="Use fake runner & fake sandbox")
    parser.add_argument("--memory-mb", type=int, default=3072, help="Sandbox memory limit in MiB")
    parser.add_argument("--cpus", type=int, default=4, help="Sandbox CPU limit")
    parser.add_argument(
        "--results-dir",
        type=Path,
        default=DEFAULT_RESULTS_DIR,
        help="Directory for persisted S2.5 run records (default: .ark/s25)",
    )
    parser.add_argument(
        "--keep-alive-seconds",
        type=int,
        default=60,
        help="Seconds to keep sandbox alive after reference check for RAM return measurement",
    )
    args = parser.parse_args(argv)

    if args.reference_check:
        return run_reference_check(
            memory_mb=args.memory_mb,
            cpus=args.cpus,
            keep_alive_seconds=args.keep_alive_seconds,
        )
    if args.report:
        return _run_report(args.results_dir)
    if args.arm and args.task:
        return _run_arm(
            TrialArm(args.arm),
            args.task,
            memory_mb=args.memory_mb,
            cpus=args.cpus,
            results_dir=args.results_dir,
            dry_run=args.dry_run,
        )
    parser.error("specify --reference-check, --report, OR both --arm and --task")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
