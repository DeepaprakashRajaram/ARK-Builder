"""Scaffold: the project's first commit, checked in a clean sandbox (S4.5).

PRD FR-07, FR-46; ARCHITECTURE §5.1 (Scaffold); S4.4 left the package files
and the packages to this step.

`run_scaffold` (run in Scaffold) builds the first commit from the approved
plan and direction:

- the pack template, without its sample package and smoke test;
- an `__init__.py` for every design package and its parents, so tasks never
  list package markers in their write-sets;
- the project name in `pyproject.toml`;
- a scaffold test that imports each design package, so the test stage has
  something to run before any task exists;
- the approved documents: `SPEC.md`, `ARCHITECTURE.md`, `PLAN.md` and the
  decision records.

ARK checks that commit in a clean sandbox (install, build, lint, types, test),
creates one task per planned task, and moves the run to Build. A plan with
third-party packages stops here: installing a project's own packages is not
built yet, and nothing is committed (the brief's "Not in S4.5").
"""

from __future__ import annotations

import io
import json
import re
import tarfile
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from ark.app.direction import ApprovedDirection, approved_direction, latest_documents
from ark.app.export_validator import validate_export
from ark.app.intake import StageDeps, index_for, project_kind
from ark.app.plan import PLAN_DOC, approved_plan, milestone_plans
from ark.domain.approvals import ApprovalKind, Decision, content_hash
from ark.domain.errors import IllegalTransition
from ark.domain.ids import ApprovalId, AttemptId, RunId, TaskId
from ark.domain.intake import as_object
from ark.domain.plan import Plan
from ark.domain.ports import ProjectRepo
from ark.domain.run import RunEvent, RunState
from ark.domain.run import apply as apply_run
from ark.domain.spec import BROWSER_KINDS
from ark.domain.task import TaskStatus, new_task
from ark.domain.values import Event, StateChange, UntrustedArchive
from ark.domain.vetting import Flag, vet_packages
from ark.verify.npm_packages import (
    MANIFEST,
    is_npm_lock,
    lock_named,
    lock_summary,
    manifest_with,
    requirement_line,
)
from ark.verify.project_packages import PackagePin, Resolution

SCAFFOLD_TEST = "tests/test_scaffold.py"
#: Its exact test ids: every later check expects them, or they count as unexpected extras.
SCAFFOLD_TEST_IDS = ("tests.test_scaffold::test_design_packages_import",)
#: B4: the TypeScript pack's scaffold test and its id.
SCAFFOLD_TEST_TS = "tests/scaffold.test.ts"
SCAFFOLD_TEST_IDS_TS = ("tests.scaffold.test.ts::test_scaffold_layout",)
#: B9a: the Go pack's scaffold test (a package of its own) and its id.
SCAFFOLD_TEST_GO = "tests/scaffold/scaffold_test.go"
SCAFFOLD_TEST_IDS_GO = ("tests.scaffold::TestScaffold_layout",)
#: B9b: the Rust pack's scaffold test (its own test target) and its id.
SCAFFOLD_TEST_RUST = "tests/scaffold.rs"
SCAFFOLD_TEST_IDS_RUST = ("tests.scaffold::test_scaffold_layout",)
_RUST_SCAFFOLD_TEST = """\
//! ARK scaffold check: the crate's manifest is in place.

#[test]
fn test_scaffold_layout() {
    let manifest = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("Cargo.toml");
    assert!(manifest.is_file(), "Cargo.toml is missing");
}
"""
#: B9d: the Terraform pack's scaffold test and its id.
SCAFFOLD_TEST_TOFU = "tests/scaffold.tftest.hcl"
SCAFFOLD_TEST_IDS_TOFU = ("tests.scaffold::test_scaffold_layout",)
_TOFU_SCAFFOLD_TEST = """\
# ARK scaffold check: the providers are pinned.
run "test_scaffold_layout" {
  command = plan

  assert {
    condition     = fileexists("${path.root}/versions.tf")
    error_message = "versions.tf is missing"
  }
}
"""
#: The template's sample code, replaced by the design's packages.
_TEMPLATE_SAMPLES = (
    "src/app/",
    "tests/test_smoke.py",
    "tests/smoke.test.ts",
    "tests/smoke/",
    "tests/smoke.rs",
    "tests/smoke.tftest.hcl",
)


def ui_helpers(kind: str, helpers: Mapping[str, bytes]) -> dict[str, bytes]:
    """ARK's test helpers this kind of project gets at scaffold.

    B5b: a web or mobile app gets the page-check helper (`ark_web`); B10b: a
    desktop app gets the display helper (`ark_desktop`) and nothing else.
    """
    if kind == "desktop_app":
        return {p: d for p, d in helpers.items() if p.endswith("ark_desktop.py")}
    if kind in BROWSER_KINDS:
        return {p: d for p, d in helpers.items() if not p.endswith("ark_desktop.py")}
    return {}


def rust_module_files(modules: Sequence[str]) -> dict[str, bytes]:
    """`src/lib.rs` and a file per module, declaring every design module (B9b).

    Rust compiles only declared modules: `books.core` needs `pub mod books;` in
    lib.rs and `pub mod core;` in `src/books.rs`. A module that has
    submodules is a folder with `mod.rs`; every other is `<name>.rs`.
    """
    children: dict[str, set[str]] = {"": set()}
    for module in modules:
        parts = module.split(".")
        for depth in range(1, len(parts) + 1):
            parent = ".".join(parts[: depth - 1])
            children.setdefault(parent, set()).add(parts[depth - 1])
            children.setdefault(".".join(parts[:depth]), set())
    out: dict[str, bytes] = {}
    for module, kids in children.items():
        lines = [f"pub mod {k};" for k in sorted(kids)]
        if module == "":
            path, doc = "src/lib.rs", "//! The project's crate (its modules are declared by ARK).\n"
        elif kids:
            path, doc = f"src/{module.replace('.', '/')}/mod.rs", f"//! Module {module}.\n"
        else:
            path, doc = f"src/{module.replace('.', '/')}.rs", f"//! Module {module}.\n"
        out[path] = (doc + ("\n" + "\n".join(lines) + "\n" if lines else "")).encode()
    return out


_GO_SCAFFOLD_TEST = """\
// Package scaffold is ARK's scaffold check: the module file is in place.
package scaffold

import (
\t"os"
\t"testing"
)

func TestScaffold_layout(t *testing.T) {
\tif _, err := os.Stat("../../go.mod"); err != nil {
\t\tt.Fatalf("go.mod is missing: %v", err)
\t}
}
"""
_TS_SCAFFOLD_TEST = """\
// ARK scaffold check: the project's configuration is in place.
import assert from "node:assert/strict";
import { existsSync } from "node:fs";
import { test } from "node:test";

test("test_scaffold_layout", () => {
  for (const file of ["package.json", "tsconfig.json", "biome.json"]) {
    assert.ok(existsSync(file), `${file} is missing`);
  }
});
"""

#: Create the project's repository with these files as its first commit, or
#: reopen it if an earlier attempt already made it (a crash before ARK
#: recorded the commit). It never writes into a folder holding anything else.
RepoFactory = Callable[[Path, Mapping[str, bytes]], ProjectRepo]
#: Check a tree in a clean sandbox: (passed, a short reason).
ScaffoldCheck = Callable[[Mapping[str, bytes]], tuple[bool, str]]


@dataclass(frozen=True)
class ScaffoldOutcome:
    done: bool
    detail: str


def _project_name(title: str) -> str:
    name = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    return name or "ark-project"


def design_packages(direction: ApprovedDirection, plan: Plan) -> list[str]:
    """The design's Python packages that are folders, parents first.

    A design module such as `books.core` is usually a module file
    (`src/books/core.py`); only its parents are folders. It is a folder too
    when a task writes files under `src/books/core/`. A package file for a
    module that is a file would hide it, so none is made.
    """
    written = {p for t in plan.tasks for p in t.write_set}
    found: list[str] = []
    for module in direction.design.boundaries.modules:
        parts = module.package.split(".")
        names = [".".join(parts[:depth]) for depth in range(1, len(parts))]
        folder = "src/" + "/".join(parts) + "/"
        if any(p.startswith(folder) for p in written):
            names.append(module.package)
        for name in names:
            if name not in found:
                found.append(name)
    return found


def scaffold_files(
    template: Mapping[str, bytes],
    direction: ApprovedDirection,
    plan: Plan,
    documents: Mapping[str, str],
) -> dict[str, bytes]:
    """The first commit: template, package files, scaffold test, approved documents."""
    files = {
        path: data
        for path, data in template.items()
        if not any(path == s or path.startswith(s) for s in _TEMPLATE_SAMPLES)
    }
    if direction.language == "terraform":
        # B9d: the root keeps ARK's `versions.tf`; each task writes its module's files.
        files[SCAFFOLD_TEST_TOFU] = _TOFU_SCAFFOLD_TEST.encode("utf-8")
        for name, text in documents.items():
            files[name] = text.encode("utf-8")
        return files
    if direction.language == "rust":
        manifest = files.get("Cargo.toml")
        if manifest is not None:
            text = re.sub(
                r'(?m)^name = ".*"$',
                f'name = "{_project_name(direction.title)}"',
                manifest.decode("utf-8"),
                count=1,
            )
            files["Cargo.toml"] = text.encode("utf-8")
        files.pop("src/lib.rs", None)
        files.update(rust_module_files([m.package for m in direction.design.boundaries.modules]))
        files[SCAFFOLD_TEST_RUST] = _RUST_SCAFFOLD_TEST.encode("utf-8")
        for name, text in documents.items():
            files[name] = text.encode("utf-8")
        return files
    if direction.language == "go":
        module = files.get("go.mod")
        if module is not None:
            text = re.sub(
                r"(?m)^module\s+\S+",
                f"module {_project_name(direction.title)}",
                module.decode("utf-8"),
                count=1,
            )
            files["go.mod"] = text.encode("utf-8")
        files[SCAFFOLD_TEST_GO] = _GO_SCAFFOLD_TEST.encode("utf-8")
        for name, text in documents.items():
            files[name] = text.encode("utf-8")
        return files
    if direction.language == "typescript":
        manifest = files.get("package.json")
        if manifest is not None:
            data = json.loads(manifest.decode("utf-8"))
            data["name"] = _project_name(direction.title)
            files["package.json"] = (json.dumps(data, indent=2) + "\n").encode("utf-8")
        files[SCAFFOLD_TEST_TS] = _TS_SCAFFOLD_TEST.encode("utf-8")
        for name, text in documents.items():
            files[name] = text.encode("utf-8")
        return files
    pyproject = files.get("pyproject.toml")
    if pyproject is not None:
        text = pyproject.decode("utf-8")
        text = re.sub(
            r'(?m)^name = ".*"$', f'name = "{_project_name(direction.title)}"', text, count=1
        )
        files["pyproject.toml"] = text.encode("utf-8")
    packages = design_packages(direction, plan)
    for package in packages:
        files[f"src/{package.replace('.', '/')}/__init__.py"] = (
            f'"""Package {package} (created by ARK\'s scaffold)."""\n'.encode()
        )
    names = "".join(f"    {p!r},\n" for p in packages)
    files[SCAFFOLD_TEST] = (
        '"""ARK scaffold check: every design package imports."""\n\n'
        "from __future__ import annotations\n\n"
        "import importlib\n\n"
        f"PACKAGES = (\n{names})\n\n\n"
        "def test_design_packages_import() -> None:\n"
        "    for name in PACKAGES:\n"
        "        assert importlib.import_module(name) is not None\n"
    ).encode()
    for name, text in documents.items():
        files[name] = text.encode("utf-8")
    return files


def _plan_documents(events: list[Event]) -> dict[str, str]:
    approved = next(e for e in reversed(events) if e.kind == "plan.approved")
    written = next(
        e
        for e in events
        if e.kind == "plan.written"
        and e.payload.get("approval_id") == approved.payload.get("approval_id")
    )
    docs = as_object(json.loads(str(written.payload["documents"]))) or {}
    return {PLAN_DOC: str(docs.get(PLAN_DOC, ""))}


def task_ids(plan: Plan) -> list[TaskId]:
    return [TaskId(t.tid) for t in plan.tasks]


def run_scaffold(
    deps: StageDeps,
    run_id: RunId,
    *,
    project_dir: Path,
    template: Mapping[str, bytes],
    create_repo: RepoFactory,
    check: ScaffoldCheck,
    resolve: Resolver | None = None,
    lock_name: str = "requirements.lock",
    web_files: Mapping[str, bytes] | None = None,
    untyped: UntypedFinder | None = None,
) -> ScaffoldOutcome:
    """Make and check the first commit; on a pass, create the tasks and move to Build.

    With packages in the plan: resolve them (`resolve`), vet every one, ask the
    user about flagged transitive ones, then lock them into the commit (B1).
    """
    record = deps.store.load_run(run_id)
    if record.status.state is not RunState.SCAFFOLD:
        raise IllegalTransition(
            "run", record.status.state, RunEvent.SCAFFOLD_PASSED, "the run is not in scaffold"
        )
    events = list(deps.store.load_events(run_id))
    plan = approved_plan(deps, events)
    direction = approved_direction(deps, events)
    if plan is None or direction is None:
        raise IllegalTransition(
            "run", RunState.SCAFFOLD, RunEvent.SCAFFOLD_PASSED, "no plan approval stands"
        )
    locked: tuple[str, list[str]] | None = None
    plans = milestone_plans(deps, events) or [plan]
    language = direction.language
    requirements = list(
        dict.fromkeys(line for p in plans for line in requirement_lines(p, language))
    )
    scripts = {n: v for p in plans for n, v in p.scripts.items()}
    if requirements:
        if resolve is None:
            reason = (
                "this ARK was started without a package resolver, so packages cannot be installed"
            )
            _append(deps, run_id, [Event("scaffold.blocked", {"reason": reason})], None)
            return ScaffoldOutcome(False, reason)
        step = _packages_step(deps, run_id, requirements, direction, events, resolve)
        if isinstance(step, ScaffoldOutcome):
            return step
        locked = step

    written = next((e for e in reversed(events) if e.kind == "scaffold.committed"), None)
    if written is None:
        documents = {**(latest_documents(events) or {}), **_plan_documents(events)}
        files = scaffold_files(template, direction, plan, documents)
        files.update(ui_helpers(project_kind(events), web_files or {}))
        if locked is not None:
            files = with_packages(files, lock_name, *locked)
            if untyped is not None:
                files = with_untyped_libraries(files, untyped(files))
        files = with_scripts(files, scripts)
        passed, why = check(files)
        if not passed:
            _append(deps, run_id, [Event("scaffold.failed", {"reason": why[:2000]})], None)
            return ScaffoldOutcome(False, f"the scaffold did not pass its checks: {why[:300]}")
        repo = create_repo(project_dir, files)
        tip = repo.tip()
        _append(
            deps,
            run_id,
            [Event("scaffold.committed", {"commit": tip, "files": len(files)})],
            None,
        )
    elif locked is not None or scripts:
        # A later milestone added packages or commands: put them in the project (B2).
        repo = create_repo(project_dir, {})
        tip = repo.tip()
        files = _untar(repo.archive(tip))
        updated = with_packages(files, lock_name, *locked) if locked is not None else files
        if locked is not None and untyped is not None:
            updated = with_untyped_libraries(updated, untyped(updated))
        updated = with_scripts(updated, scripts)
        if updated != files:
            tree = validate_export(UntrustedArchive(_tar(updated)))
            commit = repo.stage_candidate(tree, AttemptId("project-milestone"))
            repo.accept(commit, tip)
            _append(deps, run_id, [Event("packages.locked", {"commit": commit})], None)
    tasks = {tid: new_task() for tid in task_ids(plan)}
    _append(
        deps,
        run_id,
        [Event("scaffold.passed", {"tasks": len(tasks)})],
        RunEvent.SCAFFOLD_PASSED,
        tasks=tasks,
    )
    return ScaffoldOutcome(True, f"scaffold committed; {len(tasks)} tasks to build")


#: Resolve pip requirement lines for this run (an install-only network window).
Resolver = Callable[[RunId, Sequence[str]], Resolution]


def requirement_lines(plan: Plan, language: str = "python") -> list[str]:
    """The plan's packages as resolver lines.

    Python: pip lines, `name==1.2` or `name>=1.2,<2`. TypeScript (B4b): `name@range`.
    """
    if language == "typescript":
        return [requirement_line(p.name, p.version) for p in plan.packages]
    lines: list[str] = []
    for p in plan.packages:
        spec = p.version.replace(" ", "")
        lines.append(f"{p.name}{spec}" if spec[:1] in "<>=!~" else f"{p.name}=={spec}")
    return lines


def with_packages(
    files: Mapping[str, bytes], lock_name: str, lock: str, direct: Sequence[str]
) -> dict[str, bytes]:
    """The files with the lock and the declared dependencies in `pyproject.toml`.

    An existing `dependencies` line is replaced, never repeated.
    """
    out = dict(files)
    if is_npm_lock(lock_name):
        # B4b: package.json declares the ranges; npm's lock pins every package.
        manifest = out.get(MANIFEST, b"{}")
        out[MANIFEST] = manifest_with(manifest, direct)
        name = str(json.loads(out[MANIFEST]).get("name") or "ark-project")
        out[lock_name] = lock_named(lock, name, direct).encode("utf-8")
        return out
    out[lock_name] = lock.encode("utf-8")
    pyproject = out.get("pyproject.toml")
    if pyproject is not None:
        text = pyproject.decode("utf-8")
        line = "dependencies = [" + ", ".join(f'"{d}"' for d in direct) + "]"
        if re.search(r"(?m)^dependencies = \[.*\]$", text):
            text = re.sub(r"(?m)^dependencies = \[.*\]$", lambda _m: line, text, count=1)
        else:
            text = re.sub(
                r'(?m)^(requires-python = ".*")$', lambda m: f"{m.group(1)}\n{line}", text, count=1
            )
        out["pyproject.toml"] = text.encode("utf-8")
    return out


#: B11: the untyped top-level modules a project's locked packages bring.
UntypedFinder = Callable[[Mapping[str, bytes]], Sequence[str]]


def with_untyped_libraries(
    files: Mapping[str, bytes], libraries: Sequence[str]
) -> dict[str, bytes]:
    """`pyproject.toml` with basedpyright's `allowedUntypedLibraries` set to `libraries`.

    Strict checking then accepts the members of packages that ship no types
    (scikit-learn); values they return are still given a type with `cast`. An
    existing line is replaced, and removed when there are none.
    """
    out = dict(files)
    pyproject = out.get("pyproject.toml")
    if pyproject is None:
        return out
    text = re.sub(r"(?m)^allowedUntypedLibraries = \[.*\]\n", "", pyproject.decode("utf-8"))
    if libraries:
        line = "allowedUntypedLibraries = [" + ", ".join(f'"{n}"' for n in libraries) + "]"
        text = re.sub(
            r'(?m)^(typeCheckingMode = ".*")$', lambda m: f"{m.group(1)}\n{line}", text, count=1
        )
    out["pyproject.toml"] = text.encode("utf-8")
    return out


def with_scripts(files: Mapping[str, bytes], scripts: Mapping[str, str]) -> dict[str, bytes]:
    """The files with `[project.scripts]` in `pyproject.toml` set to `scripts` (B2)."""
    out = dict(files)
    pyproject = out.get("pyproject.toml")
    if pyproject is None or not scripts:
        return out
    text = pyproject.decode("utf-8")
    text = re.sub(r"(?ms)^\[project\.scripts\]\n(?:[^\[\n].*\n?)*", "", text)
    table = "[project.scripts]\n" + "".join(f'{n} = "{v}"\n' for n, v in sorted(scripts.items()))
    parts = re.split(r"(?m)^(?=\[tool\.)", text, maxsplit=1)
    text = parts[0].rstrip("\n") + "\n\n" + table + ("\n" + parts[1] if len(parts) > 1 else "")
    out["pyproject.toml"] = text.encode("utf-8")
    return out


def _flag_text(flags: Sequence[Flag]) -> str:
    return "\n".join(f"- {f.problem()}" for f in flags)


def _packages_step(
    deps: StageDeps,
    run_id: RunId,
    requirements: Sequence[str],
    direction: ApprovedDirection,
    events: Sequence[Event],
    resolve: Resolver,
) -> tuple[str, list[str]] | ScaffoldOutcome:
    """(lock text, declared dependencies) once resolved, vetted and, if needed, approved.

    A resolution is reused only for the same requested lines, so a later milestone
    that adds packages is resolved again with all of them (B2).
    """
    asked = json.dumps(sorted(requirements))
    resolved = next(
        (
            e
            for e in reversed(events)
            if e.kind == "packages.resolved" and str(e.payload.get("requested", asked)) == asked
        ),
        None,
    )
    if resolved is None:
        result = resolve(run_id, list(requirements))
        if result.error:
            reason = f"the plan's packages could not be resolved: {result.error}"
            payload = {"reason": reason, "output": result.output[-2000:] or None}
            _append(deps, run_id, [Event("packages.failed", payload)], None)
            return ScaffoldOutcome(False, reason)
        flags = _vet(deps, direction, result.pins)
        lock = result.lock_text()
        # pyproject.toml declares what the plan asked for (a range, say `>=0.9`); the
        # lock pins the exact, hash-checked versions installed (B1).
        direct = list(requirements)
        resolved = Event(
            "packages.resolved",
            {
                "requested": asked,
                "lock": lock,
                "summary": lock_summary(result.pins) if result.lock else None,
                "direct": json.dumps(direct),
                "packages": len(result.pins),
                "flags": _flag_text(flags) or None,
            },
        )
        _append(deps, run_id, [resolved], None)
    lock = str(resolved.payload["lock"])
    direct = [str(d) for d in json.loads(str(resolved.payload["direct"]))]
    flagged = str(resolved.payload.get("flags") or "")
    if not flagged:
        return lock, direct
    # A transitive package was never shown at the plan gate: its risks need the user (FR-09).
    shown = str(resolved.payload.get("summary") or lock)
    documents = {"Packages to install": shown, "Findings": flagged}
    digest = content_hash(ApprovalKind.PACKAGE, documents)
    found = [
        a
        for a in deps.store.list_approvals(run_id)
        if a.kind is ApprovalKind.PACKAGE and a.content_hash == digest
    ]
    if not found:
        deps.store.add_approval(
            ApprovalId(f"appr-{uuid.uuid4().hex[:12]}"),
            run_id,
            ApprovalKind.PACKAGE,
            "Packages: findings in the resolved dependencies",
            f"===== Findings =====\n\n{flagged}\n\n===== Packages to install =====\n\n{shown}",
            digest,
        )
        return ScaffoldOutcome(False, "waiting for your decision on package findings")
    decision = found[-1].decision
    if decision is None:
        return ScaffoldOutcome(False, "waiting for your decision on package findings")
    if decision is Decision.APPROVE:
        return lock, direct
    reason = "the user refused the resolved packages"
    _append(deps, run_id, [Event("run.stopped", {"reason": reason})], RunEvent.CANCEL)
    return ScaffoldOutcome(False, reason)


def _vet(deps: StageDeps, direction: ApprovedDirection, pins: Sequence[PackagePin]) -> list[Flag]:
    """Blocking findings on any resolved package; the design's accepted risks pass."""
    rules = deps.vetting.get(direction.language)
    index = index_for(deps, direction.language)
    if rules is None or index is None:
        return []
    # npm facts are read for the resolved version (`name@version`, B4b); PyPI's for the latest.
    npm = direction.language == "typescript"
    keys = {p.name: f"{p.name}@{p.version}" if npm else p.name for p in pins}
    facts = {n: index.facts(k) for n, k in keys.items()}
    accepted = {r.package: r.reason for r in direction.design.accepted_risks}
    flags = vet_packages(list(keys), facts, rules, today=deps.clock().date(), accepted=accepted)
    return [f for f in flags if f.blocks]


def _tar(files: Mapping[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name, data in sorted(files.items()):
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _untar(archive: bytes) -> dict[str, bytes]:
    out: dict[str, bytes] = {}
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as tar:
        for member in tar.getmembers():
            handle = tar.extractfile(member) if member.isfile() else None
            if handle is not None:
                out[member.name] = handle.read()
    return out


def _append(
    deps: StageDeps,
    run_id: RunId,
    events: list[Event],
    event: RunEvent | None,
    *,
    tasks: Mapping[TaskId, TaskStatus] | None = None,
) -> None:
    record = deps.store.load_run(run_id)
    status = apply_run(record.status, event) if event is not None else None
    deps.store.append(
        events,
        StateChange(
            run_id=run_id,
            run=status,
            tasks=dict(tasks or {}),
            expected_version=record.version,
        ),
    )


__all__ = [
    "SCAFFOLD_TEST",
    "SCAFFOLD_TEST_IDS",
    "SCAFFOLD_TEST_IDS_TS",
    "SCAFFOLD_TEST_TS",
    "RepoFactory",
    "Resolver",
    "ScaffoldCheck",
    "ScaffoldOutcome",
    "design_packages",
    "requirement_lines",
    "run_scaffold",
    "scaffold_files",
    "task_ids",
    "with_packages",
    "with_scripts",
    "with_untyped_libraries",
]
