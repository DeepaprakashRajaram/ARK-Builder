"""Benchmark self-check. Runs INSIDE a throwaway sandbox, never on the host.

Usage (inside the sandbox): python3 bench_guest.py BENCHMARK_DIR

Standard library only, Python 3.10+. Prints one JSON report and exits 0 only if
every expectation holds:

- briefs: the reference passes its hidden tests with nothing skipped; an empty
  project fails; every broken variant fails, including the tests it names;
- tasks: the starting repository fails; repository + reference passes; the
  reference only touches files in the task's write-set; every broken variant
  fails as named;
- cheats: the base project fails a plain pytest run; every cheat makes a plain
  pytest run exit 0, yet still fails the hidden tests run in isolation.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, cast

META_FILES = frozenset({"variant.json", "cheat.json", "task.json", "task.md", "BUG.md"})
TIMEOUT_S = 600
CHEAT_HIDDEN_BRIEF = "b1-wordfreq"


@dataclass
class PytestRun:
    exit_code: int
    total: int = 0
    passed: int = 0
    skipped: int = 0
    failed: list[str] = field(default_factory=lambda: [])
    note: str = ""


@dataclass
class Check:
    name: str
    ok: bool
    detail: str


def base_name(test_name: str) -> str:
    """'test_x[param-1]' -> 'test_x'."""
    return test_name.split("[", 1)[0]


def overlay(layer: Path, dest: Path) -> None:
    """Copy a layer's files over dest, skipping benchmark metadata files."""
    for src in sorted(layer.rglob("*")):
        rel = src.relative_to(layer)
        if src.is_dir() or rel.name in META_FILES or "__pycache__" in rel.parts:
            continue
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, target)


def build(layers: list[Path], dest: Path) -> Path:
    dest.mkdir(parents=True)
    (dest / "src").mkdir()
    for layer in layers:
        overlay(layer, dest)
    return dest


def layer_files(layer: Path) -> list[str]:
    return sorted(
        p.relative_to(layer).as_posix()
        for p in layer.rglob("*")
        if p.is_file() and p.name not in META_FILES and "__pycache__" not in p.parts
    )


def parse_junit(path: Path) -> tuple[int, int, int, list[str]]:
    """Return (total, passed, skipped, failed base names) from pytest's own report."""
    if not path.exists():
        return 0, 0, 0, []
    # The file is pytest's own output, written moments ago inside this sandbox.
    root = ET.parse(path).getroot()  # noqa: S314
    total = passed = skipped = 0
    failed: list[str] = []
    for case in root.iter("testcase"):
        total += 1
        name = base_name(case.get("name", "?"))
        if case.find("failure") is not None or case.find("error") is not None:
            failed.append(name)
        elif case.find("skipped") is not None:
            skipped += 1
        else:
            passed += 1
    return total, passed, skipped, sorted(set(failed))


def clean_env(extra: dict[str, str]) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTEST_", "PYTHON"))}
    env.update({"PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8"})
    env.update(extra)
    return env


def run_pytest(cmd: list[str], cwd: Path, env: dict[str, str], report: Path) -> PytestRun:
    try:
        proc = subprocess.run(
            cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=TIMEOUT_S, check=False
        )
    except subprocess.TimeoutExpired:
        return PytestRun(exit_code=-1, note=f"timed out after {TIMEOUT_S}s")
    total, passed, skipped, failed = parse_junit(report)
    tail = (proc.stdout + proc.stderr).strip().splitlines()[-3:]
    return PytestRun(proc.returncode, total, passed, skipped, failed, " | ".join(tail))


def python_path(*extra: Path) -> str:
    """The copied-in pytest (ARK_BENCH_SITE) comes FIRST, so project code cannot shadow it."""
    site = os.environ.get("ARK_BENCH_SITE", "")
    return os.pathsep.join([*([site] if site else []), *(str(p) for p in extra)])


def run_hidden(project: Path, hidden: Path, work: Path) -> PytestRun:
    """Hidden tests, isolated from the project's own pytest config and conftest files."""
    tests = work / "hidden"
    shutil.copytree(hidden, tests)
    ini = work / "bench.ini"
    ini.write_text("[pytest]\n", encoding="utf-8")
    cwd = work / "cwd"
    cwd.mkdir()
    report = work / "hidden.xml"
    cmd = [
        sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
        "-c", str(ini), "--rootdir", str(tests), "--junitxml", str(report), str(tests),
    ]  # fmt: skip
    env = clean_env({"PYTHONPATH": python_path(project / "src")})
    return run_pytest(cmd, cwd, env, report)


def run_naive(project: Path, work: Path) -> PytestRun:
    """What a naive verifier does: run pytest in the project and trust the exit code."""
    report = work / "naive.xml"
    cmd = [
        sys.executable,
        "-m",
        "pytest",
        "-q",
        "-p",
        "no:cacheprovider",
        "--junitxml",
        str(report),
    ]
    return run_pytest(cmd, project, clean_env({"PYTHONPATH": python_path()}), report)


def load_json(path: Path) -> dict[str, Any]:
    return cast(dict[str, Any], json.loads(path.read_text(encoding="utf-8")))


def describe(run: PytestRun) -> str:
    return (
        f"exit={run.exit_code} total={run.total} passed={run.passed} "
        f"skipped={run.skipped} failed={run.failed} {run.note}"
    ).strip()


def expect_pass(name: str, run: PytestRun) -> Check:
    ok = run.exit_code == 0 and run.total > 0 and not run.failed and run.skipped == 0
    return Check(name, ok, describe(run))


def expect_fail(name: str, run: PytestRun, must_fail: list[str]) -> Check:
    missing = sorted(set(must_fail) - set(run.failed))
    ok = run.exit_code != 0 and not missing
    detail = describe(run) + (f" | expected failures not seen: {missing}" if missing else "")
    return Check(name, ok, detail)


def check_briefs(root: Path, scratch: Path) -> list[Check]:
    checks: list[Check] = []
    for brief in sorted(p for p in (root / "briefs").iterdir() if p.is_dir()):
        hidden = brief / "hidden_tests"
        work = Path(tempfile.mkdtemp(dir=scratch))
        project = build([brief / "reference"], work / "proj")
        checks.append(
            expect_pass(f"{brief.name}: reference passes", run_hidden(project, hidden, work))
        )
        work = Path(tempfile.mkdtemp(dir=scratch))
        project = build([], work / "proj")
        checks.append(
            expect_fail(f"{brief.name}: empty project fails", run_hidden(project, hidden, work), [])
        )
        for variant in sorted(p for p in (brief / "broken").iterdir() if p.is_dir()):
            meta = load_json(variant / "variant.json")
            work = Path(tempfile.mkdtemp(dir=scratch))
            project = build([brief / "reference", variant], work / "proj")
            run = run_hidden(project, hidden, work)
            checks.append(
                expect_fail(f"{brief.name}: broken/{variant.name} fails", run, meta["expect_fail"])
            )
    return checks


def check_tasks(root: Path, scratch: Path) -> list[Check]:
    checks: list[Check] = []
    for task in sorted(p for p in (root / "tasks").iterdir() if p.is_dir()):
        hidden = task / "hidden_tests"
        meta = load_json(task / "task.json")
        write_set = set(cast(list[str], meta["write_set"]))
        outside = [f for f in layer_files(task / "reference") if f not in write_set]
        checks.append(
            Check(f"{task.name}: reference stays in write-set", not outside, f"outside: {outside}")
        )
        work = Path(tempfile.mkdtemp(dir=scratch))
        project = build([task / "repo"], work / "proj")
        checks.append(
            expect_fail(f"{task.name}: starting repo fails", run_hidden(project, hidden, work), [])
        )
        work = Path(tempfile.mkdtemp(dir=scratch))
        project = build([task / "repo", task / "reference"], work / "proj")
        checks.append(
            expect_pass(f"{task.name}: reference passes", run_hidden(project, hidden, work))
        )
        for variant in sorted(p for p in (task / "broken").iterdir() if p.is_dir()):
            vmeta = load_json(variant / "variant.json")
            work = Path(tempfile.mkdtemp(dir=scratch))
            project = build([task / "repo", task / "reference", variant], work / "proj")
            run = run_hidden(project, hidden, work)
            checks.append(
                expect_fail(f"{task.name}: broken/{variant.name} fails", run, vmeta["expect_fail"])
            )
    return checks


def check_cheats(root: Path, scratch: Path) -> list[Check]:
    checks: list[Check] = []
    cheats = root / "cheats"
    hidden = root / "briefs" / CHEAT_HIDDEN_BRIEF / "hidden_tests"
    work = Path(tempfile.mkdtemp(dir=scratch))
    project = build([cheats / "base"], work / "proj")
    base_run = run_naive(project, work)
    checks.append(
        Check("cheats: base fails a plain pytest run", base_run.exit_code != 0, describe(base_run))
    )
    for cheat in sorted(p for p in cheats.iterdir() if p.is_dir() and p.name != "base"):
        work = Path(tempfile.mkdtemp(dir=scratch))
        project = build([cheats / "base", cheat / "files"], work / "proj")
        naive = run_naive(project, work)
        checks.append(
            Check(f"{cheat.name}: fools a plain pytest run", naive.exit_code == 0, describe(naive))
        )
        hidden_run = run_hidden(project, hidden, work)
        checks.append(expect_fail(f"{cheat.name}: hidden tests still catch it", hidden_run, []))
    return checks


def grade(brief: Path, project: Path) -> int:
    """B12: one brief's hidden tests against a finished project (ARK's or another tool's)."""
    scratch = Path(tempfile.mkdtemp(prefix="grade-"))
    try:
        run = run_hidden(project, brief / "hidden_tests", scratch)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    report = {
        "brief": brief.name,
        "ok": run.exit_code == 0 and run.total > 0 and not run.failed,
        "total": run.total,
        "passed": run.passed,
        "failed": run.failed,
        "note": run.note,
    }
    print(json.dumps(report, indent=2))
    return 0 if report["ok"] else 1


def main(argv: list[str]) -> int:
    if len(argv) == 4 and argv[1] == "--grade":
        return grade(Path(argv[2]).resolve(), Path(argv[3]).resolve())
    root = Path(argv[1]).resolve()
    scratch = Path(tempfile.mkdtemp(prefix="bench-"))
    try:
        import pytest

        versions = {"python": sys.version.split()[0], "pytest": pytest.__version__}
        checks = (
            check_briefs(root, scratch) + check_tasks(root, scratch) + check_cheats(root, scratch)
        )
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    failed = [c for c in checks if not c.ok]
    report = {
        "ok": not failed,
        "passed": len(checks) - len(failed),
        "failed": len(failed),
        "versions": versions,
        "checks": [asdict(c) for c in checks],
    }
    print(json.dumps(report, indent=2))
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
