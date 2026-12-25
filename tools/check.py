"""Run all static, boundary, encoding, hook, secret, and unit checks for ARK-Builder."""

from __future__ import annotations

import json
import math
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

MOJIBAKE_MARKERS = ("\u00c2\u00a7", "\ufffd")


def _check_text_integrity(repo_root: Path) -> int:
    res = subprocess.run(["git", "ls-files", "-z"], cwd=repo_root, capture_output=True, check=True)
    bad: list[str] = []
    for raw_path in res.stdout.split(b"\x00"):
        if not raw_path:
            continue
        rel = raw_path.decode("utf-8", errors="surrogateescape")
        path = repo_root / rel
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for lineno, line in enumerate(text.splitlines(), start=1):
            for marker in MOJIBAKE_MARKERS:
                if marker in line:
                    bad.append(f"{rel}:{lineno}: corrupted text marker {marker!r}")
    if bad:
        for item in bad:
            print(f"TEXT INTEGRITY ERROR: {item}", file=sys.stderr)
        return 1
    print("Text integrity check passed.")
    return 0


def _check_git_hook(repo_root: Path) -> int:
    hook_file = repo_root / ".githooks" / "pre-commit"
    if not hook_file.is_file():
        print("GIT HOOK ERROR: .githooks/pre-commit is missing.", file=sys.stderr)
        return 1
    res = subprocess.run(
        ["git", "config", "--get", "core.hooksPath"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0 or res.stdout.strip() != ".githooks":
        print(
            "GIT HOOK ERROR: core.hooksPath is not '.githooks'. "
            "Run: git config core.hooksPath .githooks",
            file=sys.stderr,
        )
        return 1
    print("Git pre-commit hook check passed.")
    return 0


def _run(name: str, cmd: list[str], cwd: Path) -> int:
    print(f"==> {name}: {' '.join(cmd)}")
    res = subprocess.run(cmd, cwd=cwd, check=False)
    if res.returncode != 0:
        print(f"FAILED: {name} (exit {res.returncode})", file=sys.stderr)
    return res.returncode


#: Slow tests that start real Git or kill subprocesses; sharded across workers.
PARALLEL_FILES = (
    "tests/test_git_repo.py",
    "tests/test_git_repo_crash.py",
    "tests/test_several_projects.py",
    "tests/test_walking_skeleton_crash.py",
)


def _run_git_tests_parallel(repo_root: Path) -> int:
    """Run git repo and crash tests sharded across worker processes to keep check.py < 60s."""
    collect = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            *PARALLEL_FILES,
            "--collect-only",
            "-q",
        ],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    if collect.returncode != 0:
        print(collect.stdout, file=sys.stderr)
        print(collect.stderr, file=sys.stderr)
        return collect.returncode
    nodeids = [ln.strip() for ln in collect.stdout.splitlines() if ln.strip() and "::" in ln]
    workers = min(12, os.cpu_count() or 8, len(nodeids) or 1)
    shards: list[list[str]] = [[] for _ in range(workers)]
    for idx, nid in enumerate(nodeids):
        shards[idx % workers].append(nid)

    print(f"==> Git repo & crash tests ({len(nodeids)} tests across {workers} workers)")

    def _run_shard(shard: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "pytest", "-q", *shard],
            cwd=repo_root,
            capture_output=True,
            text=True,
            check=False,
        )

    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(_run_shard, shards))

    rc = 0
    for idx, res in enumerate(results):
        summary = [ln for ln in res.stdout.splitlines() if ln.strip()]
        tail = summary[-1] if summary else f"exit={res.returncode}"
        print(f"  worker {idx + 1}: {tail}")
        if res.returncode != 0:
            print(res.stdout, file=sys.stderr)
            print(res.stderr, file=sys.stderr)
            rc = res.returncode
    return rc


COVERED = "--include=src/ark/domain/export_rules.py,src/ark/app/export_validator.py"
MARKERS = "not sandbox and not live_model"


#: Seconds each test file took last time (not committed): the longest start first.
TIMINGS = Path(".ark") / "check-timings.json"
#: A file that took longer runs as chunks of about this many seconds.
SPLIT_S = 30.0


def _run_main_tests_parallel(repo_root: Path) -> int:
    """The main suite, one pytest process per test file from a queue, with branch coverage.

    The same tests as one `pytest -m "not sandbox and not live_model"` run: each
    file runs whole in its own process, so its fixtures and order are as before.
    Files start longest first (from the last run's times, else by test count),
    so the run ends close to the longest single file. Each process writes its
    own coverage data; they are combined for the report.
    """
    collect = subprocess.run(
        [
            sys.executable, "-m", "pytest", "--collect-only", "-q", "-m", MARKERS,
            *(f"--ignore={f}" for f in PARALLEL_FILES),
        ],
        cwd=repo_root, capture_output=True, text=True, check=False,
    )  # fmt: skip
    if collect.returncode != 0:
        print(collect.stdout, file=sys.stderr)
        print(collect.stderr, file=sys.stderr)
        return collect.returncode
    counts: dict[str, int] = {}
    nodes: dict[str, list[str]] = {}
    for line in collect.stdout.splitlines():
        if "::" in line:
            name = line.split("::", 1)[0].strip()
            counts[name] = counts.get(name, 0) + 1
            nodes.setdefault(name, []).append(line.strip())
    timings_path = repo_root / TIMINGS
    try:
        last = {str(k): float(v) for k, v in json.loads(timings_path.read_text("utf-8")).items()}
    except (OSError, ValueError, AttributeError):
        last = {}
    # A file that took over SPLIT_S last time runs as several chunks of its tests, in order.
    tasks: list[tuple[str, float, list[str]]] = []
    for name in counts:
        took = last.get(name, counts[name] * 0.05)
        parts = max(1, min(len(nodes[name]), math.ceil(took / SPLIT_S)))
        size = math.ceil(len(nodes[name]) / parts)
        for i in range(0, len(nodes[name]), size):
            chunk = nodes[name][i : i + size]
            tasks.append(
                (name, took * len(chunk) / len(nodes[name]), [name] if parts == 1 else chunk)
            )
    tasks.sort(key=lambda t: (-t[1], t[0]))
    order = sorted(counts)
    workers = max(1, min(12, (os.cpu_count() or 8) - 2, len(tasks)))
    print(
        f"==> Pytest with branch coverage ({sum(counts.values())} tests in {len(order)} files, "
        f"{workers} at a time; excluding -m sandbox, -m live_model and git repo tests)"
    )
    subprocess.run([sys.executable, "-m", "coverage", "erase"], cwd=repo_root, check=False)

    def _run_file(
        task: tuple[str, float, list[str]],
    ) -> tuple[str, float, subprocess.CompletedProcess[str]]:
        name, _, targets = task
        started = time.monotonic()
        res = subprocess.run(
            [
                sys.executable, "-m", "coverage", "run", "--parallel-mode", "--branch", COVERED,
                "-m", "pytest", "-q", "-m", MARKERS, *targets,
            ],
            cwd=repo_root, capture_output=True, text=True, check=False,
        )  # fmt: skip
        return name, time.monotonic() - started, res

    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(_run_file, tasks))
    rc = 0
    passed = 0
    for name, _, res in results:
        found = re.search(r"(\d+) passed", res.stdout)
        passed += int(found.group(1)) if found else 0
        if res.returncode != 0:
            print(f"  FAILED: {name}", file=sys.stderr)
            print(res.stdout, file=sys.stderr)
            print(res.stderr, file=sys.stderr)
            rc = res.returncode
    per_file: dict[str, float] = {}
    for name, took, _ in results:
        per_file[name] = per_file.get(name, 0.0) + took
    slowest = max(results, key=lambda r: r[1])
    print(
        f"  {passed} passed in {len(results)} processes over {len(order)} files; "
        f"the longest: {slowest[0]} ({slowest[1]:.0f} s)"
    )
    timings_path.parent.mkdir(parents=True, exist_ok=True)
    timings_path.write_text(
        json.dumps({n: round(t, 2) for n, t in per_file.items()}, indent=2), encoding="utf-8"
    )
    combined = subprocess.run(
        [sys.executable, "-m", "coverage", "combine", "-q"], cwd=repo_root, check=False
    )
    return rc or combined.returncode


def main() -> int:
    repo_root = Path(__file__).resolve().parent.parent
    pre_steps: list[tuple[str, list[str]]] = [
        ("Ruff lint", [sys.executable, "-m", "ruff", "check", "src", "tools", "tests"]),
        (
            "Ruff format",
            [sys.executable, "-m", "ruff", "format", "--check", "src", "tools", "tests"],
        ),
        ("Pyright strict", [sys.executable, "-m", "pyright"]),
        ("Import boundaries", [sys.executable, "tools/check_imports.py"]),
        ("Secret scan", [sys.executable, "tools/secret_scan.py"]),
    ]
    # Lint, types and the tests start together; any failure fails the check.
    with ThreadPoolExecutor(max_workers=len(pre_steps) + 2) as pool:
        futs = [pool.submit(_run, name, cmd, repo_root) for name, cmd in pre_steps]
        fut_cov = pool.submit(_run_main_tests_parallel, repo_root)
        fut_git = pool.submit(_run_git_tests_parallel, repo_root)
        codes = [f.result() for f in futs] + [fut_cov.result(), fut_git.result()]
    for code in codes:
        if code != 0:
            return code

    rep_rc = _run(
        "Export validator 100% branch coverage",
        [
            sys.executable,
            "-m",
            "coverage",
            "report",
            "--include=src/ark/domain/export_rules.py,src/ark/app/export_validator.py",
            "--fail-under=100",
            "--show-missing",
        ],
        repo_root,
    )
    if rep_rc != 0:
        return rep_rc
    if _check_text_integrity(repo_root) != 0:
        return 1
    if _check_git_hook(repo_root) != 0:
        return 1
    print("All checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
