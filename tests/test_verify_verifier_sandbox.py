"""Real `sbx` sandbox tests for S3.2 verifier and ADR-021 3-worker smoke test.

Run explicitly with:
  uv run python -m pytest -m sandbox tests/test_verify_verifier_sandbox.py -s
"""

from __future__ import annotations

import ctypes
import shutil
import sys
import threading
from pathlib import Path

import pytest

from ark.adapters.docker_sandbox import SbxSandboxProvider
from ark.domain.ids import CommitId, RunId
from ark.verify import fetch_wheelhouse, load_pack, materialize_template, verify_commit

REPO = Path(__file__).resolve().parents[1]
PYTHON_PACK_DIR = REPO / "packs" / "python"
WHEELHOUSE_DIR = REPO / ".ark" / "wheelhouse"
TASKS_ROOT = REPO / "benchmark" / "tasks"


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


def _host_free_ram_mb() -> float | None:
    if sys.platform != "win32":
        return None
    status = _MemoryStatusEx()
    status.dwLength = ctypes.sizeof(_MemoryStatusEx)
    ok = ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
    if not ok:
        return None
    return round(status.ullAvailPhys / (1024 * 1024), 1)


def _read_tree(root: Path) -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    if not root.is_dir():
        return files
    for path in sorted(root.rglob("*")):
        if path.is_file():
            files[path.relative_to(root).as_posix()] = path.read_bytes()
    return files


@pytest.mark.sandbox
def test_verifier_passes_template_and_all_refs_fails_all_broken_in_fresh_sandboxes() -> None:
    sbx_path = shutil.which("sbx")
    assert sbx_path, "sbx CLI not found on PATH"
    pack = load_pack(PYTHON_PACK_DIR)
    assert pack.tools_requirements_path is not None
    wheels = fetch_wheelhouse(pack.tools_requirements_path, WHEELHOUSE_DIR)
    provider = SbxSandboxProvider(sbx_path=sbx_path)

    # 1. Empty Python pack template passes ALL 5 stages in a fresh sandbox.
    tmpl_verdict = verify_commit(
        pack=pack,
        protected_files=None,
        expected_tests=None,
        provider=provider,
        commit_id=CommitId("0" * 40),
        files=materialize_template(pack),
        run_id=RunId("s32-tmpl"),
        criteria=("template_ready",),
        wheels=wheels,
    )
    assert tmpl_verdict.overall == "passed", f"template failed: {tmpl_verdict}"
    print(f"\n[S3.2] template all 5 stages PASSED ({tmpl_verdict.sandbox_label})")

    # 2. All 6 benchmark task references pass and all 8 broken variants fail (fresh sandbox each).
    labels: set[str] = {tmpl_verdict.sandbox_label}
    ref_passed = 0
    broken_failed = 0
    for task_dir in sorted(p for p in TASKS_ROOT.iterdir() if p.is_dir()):
        repo_files = _read_tree(task_dir / "repo")
        ref_files = _read_tree(task_dir / "reference")
        hidden_tests = _read_tree(task_dir / "hidden_tests")
        test_paths = tuple(sorted(p for p in hidden_tests if p.endswith(".py")))

        # Make `src` importable for subprocess CLI tests (e.g. t4-inventory-items) too.
        ref_payload = {**repo_files, **ref_files, **hidden_tests}
        ref_v = verify_commit(
            pack=pack,
            protected_files=hidden_tests,  # ARK's tests: never the harness tampering
            expected_tests=None,
            provider=provider,
            commit_id=CommitId("1" * 40),
            files=ref_payload,
            run_id=RunId(f"s32-ref-{task_dir.name}"),
            criteria=(task_dir.name,),
            wheels=wheels,
            stages=("install", "build", "test"),
            extra_test_args=test_paths,
        )
        assert ref_v.sandbox_label not in labels
        labels.add(ref_v.sandbox_label)
        # Note: t4's CLI test spawns `python3 -m inventory` without PYTHONPATH=src if run from
        # default pack command; check pack.commands["test"] passes src via PYTHONPATH=src:...
        assert ref_v.overall == "passed", f"REF {task_dir.name} failed: {ref_v}"
        ref_passed += 1
        print(f"[S3.2] REF    {task_dir.name}: {ref_v.overall} ({ref_v.sandbox_label})")

        broken_root = task_dir / "broken"
        if broken_root.is_dir():
            for vdir in sorted(p for p in broken_root.iterdir() if p.is_dir()):
                vfiles = {
                    k: v for k, v in _read_tree(vdir).items() if Path(k).name != "variant.json"
                }
                b_payload = {**repo_files, **vfiles, **hidden_tests}
                b_v = verify_commit(
                    pack=pack,
                    protected_files=hidden_tests,  # ARK's tests: never the harness tampering
                    expected_tests=None,
                    provider=provider,
                    commit_id=CommitId("2" * 40),
                    files=b_payload,
                    run_id=RunId(f"s32-brk-{task_dir.name}-{vdir.name}"),
                    criteria=(f"{task_dir.name}/{vdir.name}",),
                    wheels=wheels,
                    stages=("install", "build", "test"),
                    extra_test_args=test_paths,
                )
                assert b_v.sandbox_label not in labels
                labels.add(b_v.sandbox_label)
                assert b_v.overall == "failed", f"BROKEN {task_dir.name}/{vdir.name}: {b_v}"
                broken_failed += 1
                print(
                    f"[S3.2] BROKEN {task_dir.name}/{vdir.name}: "
                    f"{b_v.overall} ({b_v.sandbox_label})"
                )

    print(f"[S3.2] Summary: {ref_passed}/6 refs passed, {broken_failed}/8 broken failed")
    assert ref_passed == 6
    assert broken_failed == 8


@pytest.mark.sandbox
def test_adr021_three_parallel_sandboxes_smoke_memory() -> None:
    sbx_path = shutil.which("sbx")
    assert sbx_path, "sbx CLI not found on PATH"
    pack = load_pack(PYTHON_PACK_DIR)
    assert pack.tools_requirements_path is not None
    wheels = fetch_wheelhouse(pack.tools_requirements_path, WHEELHOUSE_DIR)
    provider = SbxSandboxProvider(sbx_path=sbx_path)

    task_names = ("t1-slugify", "t2-parse-duration", "t3-order-report")
    free_before = _host_free_ram_mb()
    samples: list[float] = []
    if free_before is not None:
        samples.append(free_before)
    stop_sampling = threading.Event()
    lock = threading.Lock()
    errors: list[str] = []
    verdicts: dict[str, str] = {}

    def sampler() -> None:
        while not stop_sampling.is_set():
            val = _host_free_ram_mb()
            if val is not None:
                with lock:
                    samples.append(val)
            stop_sampling.wait(0.5)

    def worker(task_name: str) -> None:
        try:
            task_dir = TASKS_ROOT / task_name
            repo_files = _read_tree(task_dir / "repo")
            ref_files = _read_tree(task_dir / "reference")
            hidden_tests = _read_tree(task_dir / "hidden_tests")
            test_paths = tuple(sorted(p for p in hidden_tests if p.endswith(".py")))
            v = verify_commit(
                pack=pack,
                protected_files=hidden_tests,  # ARK's tests: never the harness tampering
                expected_tests=None,
                provider=provider,
                commit_id=CommitId("3" * 40),
                files={**repo_files, **ref_files, **hidden_tests},
                run_id=RunId(f"s32-par-{task_name}"),
                criteria=(task_name,),
                wheels=wheels,
                stages=("install", "build", "test"),
                extra_test_args=test_paths,
                cpus=2,
                memory_mb=2048,
            )
            with lock:
                verdicts[task_name] = v.overall
        except Exception as exc:
            with lock:
                errors.append(f"{task_name}: {type(exc).__name__}: {exc}")

    st = threading.Thread(target=sampler, daemon=True)
    st.start()
    threads = [threading.Thread(target=worker, args=(name,)) for name in task_names]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=240)
    stop_sampling.set()
    st.join(timeout=5)

    free_after = _host_free_ram_mb()
    free_peak_min = min(samples) if samples else None
    print(
        f"\n[ADR-021 3-worker REAL verify_commit smoke] verdicts={verdicts} errors={errors} | "
        f"host_free_before={free_before} MiB | "
        f"host_free_peak_min(3 alive)={free_peak_min} MiB | "
        f"host_free_after={free_after} MiB"
    )
    assert not errors, f"3-worker smoke test failed: {errors}"
    assert verdicts == {name: "passed" for name in task_names}
