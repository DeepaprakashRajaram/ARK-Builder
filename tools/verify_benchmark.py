"""Verify the benchmark inside a throwaway Docker Sandbox.

Benchmark code (reference solutions, broken variants and cheats) never runs on
the host. This script creates a sandbox, copies `benchmark/` and
`tools/bench_guest.py` into it, runs the guest check there under the global
deny-all network policy, prints the report and removes the sandbox.

Usage: uv run python tools/verify_benchmark.py [--report PATH] [--keep]
       uv run python tools/verify_benchmark.py --grade BRIEF PROJECT_DIR [--report PATH]

`--grade` (B12) runs one brief's hidden tests against a finished project, ARK's
or another tool's (the plain Claude Code comparison), in the same throwaway
sandbox. The project is copied without `.git`, `.ark`, `.venv` or
`node_modules`.

Needs the `sbx` daemon running (start it from an ordinary PowerShell window)
and a Docker sign-in (`sbx login`).
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from importlib import metadata
from pathlib import Path, PurePosixPath
from typing import Any, cast

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

REPO = Path(__file__).resolve().parents[1]
# Paths inside the throwaway sandbox, not on the host.
GUEST_DIR = "/tmp/ark-bench"  # noqa: S108
SITE_DIR = f"{GUEST_DIR}/site"
# The sandbox image has Python but no pytest. Rather than opening the network,
# copy in the hash-locked pytest this repository already installed (uv.lock).
ROOT_DISTS = ("pytest",)


def target_environment(python_version: str) -> dict[str, str]:
    """Marker environment for the sandbox's Linux CPython."""
    return {
        "python_version": ".".join(python_version.split(".")[:2]),
        "python_full_version": python_version,
        "sys_platform": "linux",
        "platform_system": "Linux",
        "os_name": "posix",
        "implementation_name": "cpython",
        "platform_python_implementation": "CPython",
        "extra": "",
    }


def dist_closure(roots: Sequence[str], environment: dict[str, str]) -> list[metadata.Distribution]:
    """Installed distributions needed by `roots` on the target, following markers."""
    found: dict[str, metadata.Distribution] = {}
    queue = list(roots)
    while queue:
        name = canonicalize_name(queue.pop())
        if name in found:
            continue
        dist = metadata.distribution(name)
        found[name] = dist
        for text in dist.requires or []:
            requirement = Requirement(text)
            marker = requirement.marker
            if marker is not None and not marker.evaluate(environment):
                continue
            queue.append(requirement.name)
    return [found[key] for key in sorted(found)]


def stage_site(dists: Sequence[metadata.Distribution], dest: Path) -> None:
    """Copy each distribution's installed files (RECORD), without caches or scripts."""
    for dist in dists:
        for entry in dist.files or []:
            rel = PurePosixPath(str(entry))
            if ".." in rel.parts or "__pycache__" in rel.parts or rel.suffix == ".pyc":
                continue
            source = Path(str(dist.locate_file(entry)))
            if source.is_file():
                target = dest.joinpath(*rel.parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)


def sbx(args: list[str], timeout: int = 1800) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["sbx", "--no-input", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )


def fail(step: str, result: subprocess.CompletedProcess[str]) -> int:
    sys.stderr.write(f"{step} failed (exit {result.returncode}):\n{result.stdout}{result.stderr}\n")
    return 2


#: B12: never copied into the sandbox when a finished project is graded.
_SKIP_DIRS = {".git", ".ark", ".venv", "node_modules", "__pycache__", ".pytest_cache"}


def copy_project(project: Path, dest: Path) -> None:
    """The project's own files, without version control, caches or installed packages."""
    shutil.copytree(project, dest, ignore=lambda _d, names: [n for n in names if n in _SKIP_DIRS])


def run_in_sandbox(name: str, grade: tuple[str, Path] | None = None) -> tuple[int, str]:
    probe = sbx(["exec", name, "python3", "-c", "import sys; print(sys.version.split()[0])"])
    if probe.returncode != 0:
        return fail("checking for python3 in the sandbox", probe), ""
    python_version = probe.stdout.strip()
    try:
        dists = dist_closure(ROOT_DISTS, target_environment(python_version))
    except metadata.PackageNotFoundError as exc:
        sys.stderr.write(
            f"pytest dependency for Python {python_version} not installed here: {exc}\n"
        )
        return 2, ""
    print(
        f"sandbox python {python_version}; copying in: "
        + ", ".join(f"{d.metadata['Name']} {d.version}" for d in dists)
    )
    mkdir = sbx(["exec", name, "mkdir", "-p", GUEST_DIR])
    if mkdir.returncode != 0:
        return fail("creating the work directory", mkdir), ""
    with tempfile.TemporaryDirectory() as staging:
        site = Path(staging) / "site"
        stage_site(dists, site)
        copied = sbx(["cp", str(site), f"{name}:{GUEST_DIR}"])
        if copied.returncode != 0:
            return fail("copying pytest into the sandbox", copied), ""
    for src in (REPO / "benchmark", REPO / "tools" / "bench_guest.py"):
        copied = sbx(["cp", str(src), f"{name}:{GUEST_DIR}"])
        if copied.returncode != 0:
            return fail(f"copying {src.name}", copied), ""
    if grade is not None:
        with tempfile.TemporaryDirectory() as staging:
            project = Path(staging) / "project"
            copy_project(grade[1], project)
            copied = sbx(["cp", str(project), f"{name}:{GUEST_DIR}"])
            if copied.returncode != 0:
                return fail("copying the project", copied), ""
    env = ["-e", f"PYTHONPATH={SITE_DIR}", "-e", f"ARK_BENCH_SITE={SITE_DIR}"]
    check = sbx(["exec", *env, name, "python3", "-c", "import pytest; print(pytest.__version__)"])
    if check.returncode != 0:
        return fail("importing the copied pytest", check), ""
    guest = [f"{GUEST_DIR}/benchmark"]
    if grade is not None:
        guest = ["--grade", f"{GUEST_DIR}/benchmark/briefs/{grade[0]}", f"{GUEST_DIR}/project"]
    result = sbx(["exec", *env, name, "python3", f"{GUEST_DIR}/bench_guest.py", *guest])
    if result.returncode not in (0, 1):
        return fail("running the guest check", result), ""
    return result.returncode, result.stdout


def summarise(report: dict[str, Any]) -> None:
    for check in cast(list[dict[str, Any]], report["checks"]):
        mark = "PASS" if check["ok"] else "FAIL"
        print(f"  {mark}  {check['name']}")
        if not check["ok"]:
            print(f"        {check['detail']}")
    print(f"\n{report['passed']} passed, {report['failed']} failed  {report['versions']}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--report", type=Path, help="also write the JSON report here")
    parser.add_argument("--keep", action="store_true", help="keep the sandbox for debugging")
    parser.add_argument(
        "--grade", nargs=2, metavar=("BRIEF", "PROJECT_DIR"), help="grade one finished project"
    )
    args = parser.parse_args(argv)
    grade: tuple[str, Path] | None = None
    if args.grade:
        brief, project = str(args.grade[0]), Path(args.grade[1])
        if not (REPO / "benchmark" / "briefs" / brief / "hidden_tests").is_dir():
            parser.error(f"no brief {brief!r} with hidden tests")
        if not project.is_dir():
            parser.error(f"no project folder {project}")
        grade = (brief, project)

    name = f"ark-bench-{os.getpid()}"
    created = sbx(["create", "shell", "--name", name, "-m", "3g", "--cpus", "4", "--skills", "off"])
    if created.returncode != 0:
        return fail("creating the sandbox", created)
    try:
        code, output = run_in_sandbox(name, grade)
        if not output:
            return code
        report = cast(dict[str, Any], json.loads(output))
        if grade is not None:
            print(json.dumps(report, indent=2))
        else:
            summarise(report)
        if args.report:
            args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        return 0 if report["ok"] else 1
    finally:
        if args.keep:
            print(f"kept sandbox {name}; remove it with: sbx rm -f {name}")
        else:
            sbx(["rm", "-f", name])


if __name__ == "__main__":
    raise SystemExit(main())
