"""Acceptance tests written before each task, with the must-fail-first check (S4.4).

PRD FR-11; ARCHITECTURE §5.1 (Writing tests); the built-in skill
`write-acceptance-tests`.

`write_acceptance_tests` runs one lead session, separate from the one that
will implement the task, to write `tests/acceptance/test_<task>.py`. Each
submission is checked in code, then run in a clean sandbox:

1. **Static checks:** valid Python; every test named `test_c<N>_...` for a
   criterion of the task, and every automatically checked criterion has one;
   imports only the standard library, pytest, the planned packages and the
   names the task provides or uses; ARK's integrity lint (no skips, xfails or
   suppressions); no text that looks like a secret (the store would redact it,
   and the protected file would no longer be the one that ran).
2. **Must fail first:** ARK writes placeholders from the task's planned stubs
   (bodies raise `NotImplementedError`) next to the current code and runs the
   tests (`FailFirst`). Every test must fail, and for the right reason: the
   placeholder, an assertion, or a `pytest.raises` that did not raise. A test
   that passes checks nothing; a TypeError, NameError or ImportError means the
   test is wrong. The same run lints and strictly type-checks the project, and
   any finding in the test file is sent back: the worker could never fix it.
3. **Not fooled by empty code:** a second run uses placeholders that return the
   empty or default value of each return type. Every automatically checked
   criterion needs at least one test that fails on it.

The accepted file, its exact test ids and the criterion mapping are stored as
`tests.recorded`, with a hash, for `RepairTask` (`protected_files`,
`expected_tests`, `criterion_tests`). No build step trusts a plan approval
that no longer stands (SEC-17): this checks `approved_plan` first.
"""

from __future__ import annotations

import ast
import hashlib
import json
import posixpath
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum
from pathlib import Path

from ark.agent.acceptance import SUBMIT_TESTS, TESTS_SCHEMA, tests_prompt
from ark.agent.direction import Submissions, build_checked_submit
from ark.agent.roles import SessionKind
from ark.app.direction import ApprovedDirection, approved_direction, lead_session, why_none
from ark.app.intake import StageDeps, project_kind
from ark.app.plan import approved_plan, milestone_plans
from ark.app.research import prepare_stage_skills, record_loads
from ark.domain.errors import IllegalTransition
from ark.domain.ids import CommitId, RunId, TaskId
from ark.domain.plan import Plan, PlanTask, ancestors, owned_criteria
from ark.domain.ports import SandboxProvider
from ark.domain.redaction import find_secrets, redact
from ark.domain.spec import BROWSER_KINDS, CheckMethod
from ark.domain.values import Capped, Event, Finished, Stage, StateChange
from ark.verify.browser import BrowserKit
from ark.verify.go_integrity import check_go_integrity_lint
from ark.verify.golang import go_decl_blocks, go_import_specifiers, go_placeholder
from ark.verify.golang import strip_comments as strip_go_comments
from ark.verify.integrity import check_integrity_lint
from ark.verify.pack import StackPack
from ark.verify.rust import rust_decl_blocks, rust_placeholder
from ark.verify.rust import strip_comments as strip_rust_comments
from ark.verify.rust_integrity import check_rust_integrity_lint
from ark.verify.terraform import strip_comments as strip_tofu_comments
from ark.verify.terraform import tofu_decl_blocks, tofu_module_of, tofu_placeholder
from ark.verify.terraform_integrity import check_tofu_integrity_lint
from ark.verify.ts_integrity import check_ts_integrity_lint
from ark.verify.typescript import (
    strip_comments,
    ts_export_blocks,
    ts_import_specifiers,
    ts_module_of,
    ts_placeholder,
)
from ark.verify.verifier import verify_commit

POINT = 1_000_000
TESTS_LIMIT = 20 * POINT
TESTS_TURNS = 12
MAX_TEST_FILE = 40_000
MAX_EXISTING_FILE = 6_000
MAX_EXISTING_TOTAL = 30_000
MAX_OUTPUT = 3_000
PLACEHOLDER = "ARK placeholder: not built yet"
_TEST_NAME = re.compile(r"^test_c(\d+)_[A-Za-z0-9_]+$")
#: B9a: Go's test names must start with `Test` and a capital: `TestC3_rejects_empty`.
_GO_TEST_NAME = re.compile(r"^TestC(\d+)_[A-Za-z0-9_]+$")
_GO_TEST_FUNC = re.compile(r"(?m)^func\s+(Test\w*)\s*\(\s*\w+\s+\*testing\.T\s*\)")


#: B9a: a Go check that does not hold reports `file_test.go:12: message` (t.Error, t.Fatal).
_GO_CHECK = re.compile(r"_test\.go:\d+: ")


def good_failure(detail: str, markers: Sequence[str] | None = None) -> bool:
    """A test failed because its check does not hold or the code is missing.

    Not a wrong import, name or a crash: a Go panic counts only when it is ARK's
    placeholder's.
    """
    if not detail.startswith("failure"):
        return False
    if "panic:" in detail:
        return "ARK placeholder" in detail
    if "panicked at" in detail:
        # Rust (B9b): the placeholder's todo!, or a check failing in the test file
        # itself (assert!, assert_eq!); a panic inside src/ means the test is wrong.
        return "ARK placeholder" in detail or "panicked at tests/" in detail
    return any(g in detail for g in (markers or _GOOD_FAILURE)) or bool(_GO_CHECK.search(detail))


def criterion_of(name: str) -> str:
    """`c3` from `test_c3_...` (Python, TypeScript) or `TestC3_...` (Go); "" otherwise."""
    m = _TEST_NAME.match(name) or _GO_TEST_NAME.match(name)
    return f"c{m.group(1)}" if m else ""


_RUST_TEST_FN = re.compile(r"#\[test\]\s*(?:#\[[^\]]*\]\s*)*fn\s+([a-z_][a-z0-9_]*)\s*\(")


def rust_grouped_use(code: str) -> bool:
    """Whether a `use` of something other than the standard library groups names in `{}`.

    The check on which modules a test may use reads one path per `use` (B9b).
    """
    return re.search(r"\buse\s+(?!std\b|core\b|alloc\b)[a-z_][a-z0-9_:]*\{", code) is not None


_TOFU_RUN = re.compile(r'(?m)^run\s+"([^"]+)"\s*\{')


def tofu_test_names(content: str) -> list[str]:
    """The `run "name"` blocks of an OpenTofu test file (B9d)."""
    return _TOFU_RUN.findall(strip_tofu_comments(content))


def rust_test_names(content: str) -> list[str]:
    """The `#[test] fn name()` names in a Rust test file (B9b)."""
    return _RUST_TEST_FN.findall(strip_rust_comments(content, strings=True))


def go_test_names(content: str) -> list[str]:
    """The `func TestX(t *testing.T)` names in a Go test file (B9a)."""
    return _GO_TEST_FUNC.findall(strip_go_comments(content))


_GOOD_FAILURE = (
    "NotImplementedError",
    "AssertionError",
    "assert ",
    "DID NOT RAISE",
    # node:test and node:assert (B4): the placeholder's error, or an assertion that does not hold.
    "ARK placeholder",
    "Expected values",
    "The expression evaluated to a falsy value",
    "Missing expected exception",
    "Missing expected rejection",
    # OpenTofu (B9d): an assertion that does not hold, or a refusal that never came.
    "Test assertion failed",
    "Missing expected failure",
    "Got unwanted exception",
    "Got unwanted rejection",
    "should equal",
    "should loosely",
)


@dataclass(frozen=True)
class FailFirstRun:
    """What running the tests on placeholders gave: junit results, output, or an infra fault."""

    results: Mapping[str, tuple[bool, str]] | None
    output: str = ""
    infra_error: str | None = None
    #: Lint and strict type-check output for the whole project, filtered later
    #: to the test file: the worker cannot fix a test file that fails them.
    checks: str = ""


#: Run the project's tests on these files in a clean sandbox.
FailFirst = Callable[[Mapping[str, bytes]], FailFirstRun]


class AcceptanceStatus(StrEnum):
    RECORDED = "recorded"
    REJECTED = "rejected"  # no acceptable file; the caller may allow the one rewrite
    STOPPED = "stopped"  # the session did not finish (limit, plan, provider)
    INFRASTRUCTURE = "infrastructure"  # the sandbox could not run the tests; not the tests' fault


@dataclass(frozen=True)
class RecordedTests:
    path: str
    content: str
    expected_tests: tuple[str, ...]
    criterion_tests: Mapping[str, tuple[str, ...]]

    @property
    def protected_files(self) -> dict[str, bytes]:
        """The file to protect; none for a task whose criteria are all checked by hand."""
        return {self.path: self.content.encode("utf-8")} if self.content else {}


@dataclass(frozen=True)
class AcceptanceOutcome:
    status: AcceptanceStatus
    detail: str = ""
    tests: RecordedTests | None = None
    problems: tuple[str, ...] = ()


def pack_fail_first(
    *,
    pack: StackPack,
    provider: SandboxProvider,
    run_id: RunId,
    wheels: Sequence[Path] = (),
    wheelhouse_dir: Path | None = None,
    project_wheels: Sequence[Path] = (),
    browser: BrowserKit | None = None,
) -> FailFirst:
    """A `FailFirst` that runs the pack's install, build, lint, type and test stages.

    The pack lints and strictly type-checks `tests/` too, so a test file that
    fails them would fail every attempt, and the worker may not change it.
    Their output comes back in `checks`; only lines about the test file count.
    Integrity checks are off: the placeholders are not the implementation.
    """

    def run(files: Mapping[str, bytes]) -> FailFirstRun:
        verdict = verify_commit(
            pack=pack,
            provider=provider,
            commit_id=CommitId("0" * 40),
            files=files,
            run_id=run_id,
            wheels=wheels,
            wheelhouse_dir=wheelhouse_dir,
            stages=("install", "build", "lint", "type_check", "test"),
            protected_files=None,
            expected_tests=None,
            run_integrity_checks=False,
            check_secrets_enabled=False,
            project_wheels=project_wheels,
            browser=browser,
        )
        if verdict.infra_error:
            return FailFirstRun(None, "", verdict.infra_error)
        lines = [f"{s.stage}: {s.summary}" for s in verdict.stages]
        test = next((s for s in verdict.stages if s.stage == "test"), None)
        if test is not None:
            lines.append(test.stdout + test.stderr)
        if pack.node_tests:
            # Biome reports every file on one JSON line; use its parsed diagnostics (B4).
            found = [
                *(verdict.ruff_result.issues if verdict.ruff_result else ()),
                *(verdict.basedpyright_result.diagnostics if verdict.basedpyright_result else ()),
            ]
            checks = "\n".join(found)
        else:
            checks = "\n".join(
                s.stdout + s.stderr for s in verdict.stages if s.stage in ("lint", "type_check")
            )
        return FailFirstRun(verdict.junit_results, "\n".join(lines), checks=checks)

    return run


# ------------------------------------------------------------------ placeholders


class _Placeholder(ast.NodeTransformer):
    def visit_FunctionDef(self, node: ast.FunctionDef) -> ast.FunctionDef:
        node.body = [_raise()]
        return node

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> ast.AsyncFunctionDef:
        node.body = [_raise()]
        return node


def _raise() -> ast.stmt:
    return ast.Raise(
        exc=ast.Call(
            func=ast.Name("NotImplementedError", ast.Load()),
            args=[ast.Constant(PLACEHOLDER)],
            keywords=[],
        )
    )


_EMPTY: Mapping[str, str] = {
    "int": "0",
    "float": "0.0",
    "complex": "0j",
    "str": "''",
    "bytes": "b''",
    "bool": "False",
    "list": "[]",
    "dict": "{}",
    "set": "set()",
    "frozenset": "frozenset()",
    "tuple": "()",
    "Sequence": "[]",
    "MutableSequence": "[]",
    "Iterable": "[]",
    "Collection": "[]",
    "Mapping": "{}",
    "MutableMapping": "{}",
    "Iterator": "iter(())",
    "None": "None",
    "Optional": "None",
}


def _empty_value(annotation: ast.expr | None) -> str | None:
    """The empty or default value of a return annotation, or None if there is none."""
    if annotation is None:
        return "None"
    node = annotation
    if isinstance(node, ast.Constant):
        if node.value is None:
            return "None"
        if isinstance(node.value, str):
            try:
                node = ast.parse(node.value, mode="eval").body
            except SyntaxError:
                return None
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        parts = [node.left, node.right]
        if any(isinstance(p, ast.Constant) and p.value is None for p in parts):
            return "None"
        return _empty_value(node.left)
    if isinstance(node, ast.Subscript):
        node = node.value
    if isinstance(node, ast.Attribute):
        return _EMPTY.get(node.attr)
    if isinstance(node, ast.Name):
        return _EMPTY.get(node.id)
    return None


class _Trivial(ast.NodeTransformer):
    """Bodies that do nothing: return the empty or default value, or `pass`."""

    def _body(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> list[ast.stmt]:
        if node.name == "__init__":
            return [ast.Pass()]
        value = _empty_value(node.returns)
        if value is None:
            return [_raise()]  # no obvious empty value: behave like the placeholder
        return [ast.Return(ast.parse(value, mode="eval").body)]

    def visit_FunctionDef(self, node: ast.FunctionDef) -> ast.FunctionDef:
        node.body = self._body(node)
        return node

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> ast.AsyncFunctionDef:
        node.body = self._body(node)
        return node


def _top_names(tree: ast.Module) -> set[str]:
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            names |= {t.id for t in node.targets if isinstance(t, ast.Name)}
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
    return names


def placeholder_files(
    task: PlanTask, files: Mapping[str, bytes], *, trivial: bool = False
) -> dict[str, bytes]:
    """Placeholder modules for the task's planned stubs, merged into existing files.

    A new file becomes the stub with every body raising `NotImplementedError`,
    or with `trivial`, returning the empty or default value of its return type
    (an implementation that does nothing). An existing file keeps its code and
    gains only the names it lacks. Missing package `__init__.py` files under
    `src/` are added so the module imports.
    """
    if task.language == "typescript":
        return _ts_placeholder_files(task, files, trivial=trivial)
    if task.language == "go":
        return _go_placeholder_files(task, files, trivial=trivial)
    if task.language == "rust":
        return _rust_placeholder_files(task, files, trivial=trivial)
    if task.language == "terraform":
        return _tofu_placeholder_files(task, files, trivial=trivial)
    out: dict[str, bytes] = {}
    for path, stub in task.stubs.items():
        tree = (_Trivial() if trivial else _Placeholder()).visit(ast.parse(stub))
        ast.fix_missing_locations(tree)
        if path in files:
            current = files[path].decode("utf-8")
            have = _top_names(ast.parse(current))
            extra: list[ast.stmt] = [
                n
                for n in tree.body
                if isinstance(n, ast.Import | ast.ImportFrom)
                or (
                    isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
                    and n.name not in have
                )
            ]
            if not any(
                isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef) for n in extra
            ):
                continue
            text = current.rstrip("\n") + "\n\n\n" + ast.unparse(ast.Module(extra, [])) + "\n"
        else:
            text = ast.unparse(tree) + "\n"
        out[path] = text.encode("utf-8")
        parts = path.split("/")
        for depth in range(2, len(parts)):
            init = "/".join(parts[:depth]) + "/__init__.py"
            if init not in files and init not in out:
                out[init] = b""
    return out


def _ts_placeholder_files(
    task: PlanTask, files: Mapping[str, bytes], *, trivial: bool
) -> dict[str, bytes]:
    """TypeScript placeholders (B4): each stub's bodies throw, or return empty values.

    An existing file keeps its code and gains only the exports it lacks.
    """
    out: dict[str, bytes] = {}
    for path, stub in task.stubs.items():
        if path in files:
            current = files[path].decode("utf-8")
            have = {name for name, _ in ts_export_blocks(current)}
            missing = [text for name, text in ts_export_blocks(stub) if name not in have]
            if not missing:
                continue
            text = (
                current.rstrip("\n")
                + "\n\n"
                + ts_placeholder("\n\n".join(missing), trivial=trivial)
            )
        else:
            text = ts_placeholder(stub, trivial=trivial)
        out[path] = (text.rstrip("\n") + "\n").encode("utf-8")
    return out


def _go_placeholder_files(
    task: PlanTask, files: Mapping[str, bytes], *, trivial: bool
) -> dict[str, bytes]:
    """Go placeholders (B9a): each stub's bodies panic, or return zero values.

    For a file that exists, the names it lacks go in a second file of the same
    package (`<name>_ark.go`): a Go package spans its folder's files.
    """
    out: dict[str, bytes] = {}
    for path, stub in task.stubs.items():
        if path not in files:
            out[path] = (go_placeholder(stub, trivial=trivial).rstrip("\n") + "\n").encode()
            continue
        have = {name for name, _ in go_decl_blocks(files[path].decode("utf-8"))}
        missing = [text for name, text in go_decl_blocks(stub) if name not in have]
        if not missing:
            continue
        package = re.search(r"(?m)^package\s+(\w+)", stub)
        head = f"package {package.group(1) if package else 'main'}\n\n"
        extra = path[: -len(".go")] + "_ark.go"
        text = go_placeholder(head + "\n\n".join(missing), trivial=trivial)
        out[extra] = (text.rstrip("\n") + "\n").encode()
    return out


def _tofu_placeholder_files(
    task: PlanTask, files: Mapping[str, bytes], *, trivial: bool
) -> dict[str, bytes]:
    """Terraform placeholders (B9d): outputs fail on ARK's message, or are `""`.

    A file that exists keeps its code and gains the variables and outputs it lacks.
    """
    out: dict[str, bytes] = {}
    for path, stub in task.stubs.items():
        current = files.get(path, b"").decode("utf-8")
        have = {name for name, _ in tofu_decl_blocks(current)}
        missing = "\n\n".join(t for name, t in tofu_decl_blocks(stub) if name not in have)
        if not current.strip():
            out[path] = tofu_placeholder(stub, trivial=trivial).encode()
        elif missing:
            extra = tofu_placeholder(missing, trivial=trivial)
            out[path] = (current.rstrip("\n") + "\n\n" + extra).encode()
    return out


def _rust_placeholder_files(
    task: PlanTask, files: Mapping[str, bytes], *, trivial: bool
) -> dict[str, bytes]:
    """Rust placeholders (B9b): each stub function's body is `todo!`, or an empty value.

    A file that exists keeps its code and gains the items it lacks; a missing
    method goes in another `impl Type { ... }` block (Rust allows several).
    """
    out: dict[str, bytes] = {}
    for path, stub in task.stubs.items():
        current = files.get(path, b"").decode("utf-8")
        if not rust_decl_blocks(current):
            # A new file, or the scaffold's (a doc line and `pub mod` lines only).
            head = current.rstrip("\n") + "\n\n" if current.strip() else ""
            out[path] = (
                head + rust_placeholder(stub, trivial=trivial).rstrip("\n") + "\n"
            ).encode()
            continue
        have = {name for name, _ in rust_decl_blocks(current)}
        missing: list[str] = []
        for name, text in rust_decl_blocks(stub):
            if name in have:
                continue
            if "." in name:
                missing.append(f"impl {name.split('.', 1)[0]} {{\n    {text}\n}}")
            else:
                missing.append(text)
        if missing:
            extra = rust_placeholder("\n\n".join(missing), trivial=trivial)
            out[path] = (current.rstrip("\n") + "\n\n" + extra.rstrip("\n") + "\n").encode()
    return out


# ------------------------------------------------------------------ static checks


@dataclass(frozen=True)
class _TaskView:
    task: PlanTask
    tested: tuple[str, ...]  # criteria checked by an automated test
    manual: tuple[str, ...]
    allowed_names: frozenset[str]
    allowed_modules: frozenset[str]
    project_tops: frozenset[str]
    has_packages: bool
    #: B5a: an HTTP API, whose tests must call the server over loopback HTTP.
    http: bool = False
    #: B5b: a web app, whose tests open its pages in a browser through ARK's helper.
    web: bool = False
    #: B9c: the project kind, for the pipeline and security tool test rules.
    kind: str = ""


def _view(
    plan: Plan, direction: ApprovedDirection, task: PlanTask, built: Sequence[str] = ()
) -> _TaskView:
    """What the task's tests may use. `built`: names earlier milestones verified (B2, B6)."""
    checks = {c.cid: c.check for c in direction.spec.criteria}
    owned = owned_criteria(plan, task.tid)
    tested = tuple(c for c in owned if checks.get(c) is CheckMethod.TEST)
    manual = tuple(c for c in owned if c not in tested)
    earlier = ancestors(plan.tasks, task.tid)
    names = {p.qualname for p in task.provides} | set(task.uses) | set(built)
    names |= {p.qualname for t in plan.tasks if t.tid in earlier for p in t.provides}
    modules = {n.rsplit(".", 1)[0] for n in names}
    # A method's qualname (pkg.mod.Class.method) also names its class as a module part.
    modules |= {m.rsplit(".", 1)[0] for m in modules if "." in m}
    tops = {m.package.split(".")[0] for m in direction.design.boundaries.modules}
    tops |= {n.split(".")[0] for n in names}
    return _TaskView(
        task,
        tested,
        manual,
        frozenset(names),
        frozenset(modules),
        frozenset(tops),
        bool(plan.packages),
    )


def _test_functions(tree: ast.Module) -> list[str]:
    found: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name.startswith(
            "test"
        ):
            found.append(node.name)
        elif isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
            found += [
                item.name
                for item in node.body
                if isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef)
                and item.name.startswith("test")
            ]
    return found


def _import_problems(tree: ast.Module, view: _TaskView) -> list[str]:
    problems: list[str] = []
    stdlib = sys.stdlib_module_names

    web = WEB_IMPORTS["python"] if view.web else ()
    if view.kind == "desktop_app":
        web = ("ark_desktop",)  # B10b: ARK's display helper

    def outside(top: str) -> bool:
        return (
            top not in stdlib
            and top != "pytest"
            and top not in view.project_tops
            and top not in web
        )

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                if top in view.project_tops:
                    if alias.name not in view.allowed_modules and not any(
                        m.startswith(alias.name + ".") for m in view.allowed_modules
                    ):
                        problems.append(
                            f"line {node.lineno}: import {alias.name} is not a module "
                            "this task may use"
                        )
                elif outside(top) and not view.has_packages:
                    problems.append(
                        f"line {node.lineno}: import {alias.name} is not the standard "
                        "library, pytest or the project"
                    )
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                problems.append(f"line {node.lineno}: use absolute imports")
                continue
            module = node.module or ""
            top = module.split(".")[0]
            if top in view.project_tops:
                for alias in node.names:
                    full = f"{module}.{alias.name}"
                    if full not in view.allowed_names and full not in view.allowed_modules:
                        problems.append(
                            f"line {node.lineno}: {full} is not a name this task provides or uses"
                        )
            elif outside(top) and not view.has_packages:
                problems.append(
                    f"line {node.lineno}: from {module} is not the standard library, "
                    "pytest or the project"
                )
    return problems


_TS_TEST_CALL = re.compile(r"""\b(?:test|it)\s*\(\s*(["'`])((?:(?!\1).)*)\1""")
_TS_IMPORT = re.compile(
    r"""\bimport\s+(type\s+)?(?:(\{[^}]*\})|\*\s+as\s+\w+|\w+(?:\s*,\s*(\{[^}]*\}))?)\s+"""
    r"""from\s*(["'])([^"']+)\4"""
)


def _name_problems(names: Sequence[str], view: _TaskView) -> list[str]:
    problems: list[str] = []
    if not names:
        problems.append("the file has no test functions")
    owned = [*view.tested, *view.manual]
    task_criteria = {c.lower() for c in owned}
    go = view.task.language == "go"
    form = "TestC<N>_<what>" if go else "test_c<N>_<what>"
    for name in names:
        if criterion_of(name) not in task_criteria:
            problems.append(
                f"{name}: name each test {form}, with C<N> one of "
                + ", ".join(owned)
                + " (a criterion a later task also covers is tested with that task)"
            )
    for cid in view.tested:
        if not any(criterion_of(n) == cid.lower() for n in names):
            example = f"TestC{cid[1:]}_..." if go else f"test_{cid.lower()}_..."
            problems.append(f"{cid} has no test; add {example}")
    return problems


def _secret_problems(content: str) -> list[str]:
    hidden = [
        n
        for n, (a, b) in enumerate(
            zip(content.splitlines(), redact(content).splitlines(), strict=False), start=1
        )
        if a != b
    ]
    if find_secrets(content) or hidden:
        where = f" (line {', '.join(map(str, hidden[:5]))})" if hidden else ""
        return [
            f"the file contains text ARK's secret scan would hide{where}; use obviously fake "
            "values and keep them out of password=/token=/key= style assignments"
        ]
    return []


def _ts_import_problems(code: str, view: _TaskView) -> list[str]:
    """Imports in a TypeScript test: `node:` modules, or the names this task may use."""
    problems: list[str] = []
    module_of = ts_module_of(("src",))
    here = posixpath.dirname(view.task.test_file)
    for spec in ts_import_specifiers(code):
        if spec.startswith("node:"):
            continue
        if not spec.startswith("."):
            if not view.has_packages and not (view.web and spec in WEB_IMPORTS["typescript"]):
                problems.append(f"import {spec!r} is not Node's standard library or the project")
            continue
        target = posixpath.normpath(posixpath.join(here, spec))
        if view.web and target == TS_WEB_HELPER:
            continue  # ARK's page-check helper (B5b)
        module = module_of(target)
        if module is None:
            problems.append(f"import {spec!r}: import only the project's src/ files, with .ts")
        elif module not in view.allowed_modules:
            problems.append(f"import {spec!r}: {module} is not a module this task may use")
    for m in _TS_IMPORT.finditer(code):
        spec = m.group(5)
        if not spec.startswith("."):
            continue
        module = module_of(posixpath.normpath(posixpath.join(here, spec)))
        if module is None:
            continue
        for group in (m.group(2), m.group(3)):
            for item in (group or "").strip("{} ").split(","):
                name = item.strip().removeprefix("type ").split(" as ")[0].strip()
                full = f"{module}.{name}"
                if name and full not in view.allowed_names and full not in view.allowed_modules:
                    problems.append(f"{full} is not a name this task provides or uses")
    return problems


def _ts_static_problems(content: str, view: _TaskView) -> list[str]:
    code = strip_comments(content)
    problems = _name_problems([m.group(2) for m in _TS_TEST_CALL.finditer(code)], view)
    problems += _ts_import_problems(code, view)
    lint = check_ts_integrity_lint({view.task.test_file: content.encode("utf-8")})
    problems += [f.format_short() for f in lint]
    return problems + _secret_problems(content)


#: B5a: a real HTTP call in a test, and the loopback address it goes to.
_PY_HTTP_CALL = re.compile(
    r"\burllib\.request\b|\burlopen\s*\(|\bhttp\.client\b|\bHTTPConnection\s*\(|"
    r"\bhttpx\.|\brequests\.(?:get|post|put|patch|delete|head|request)\s*\("
)
_TS_HTTP_CALL = re.compile(r"\bfetch\s*\(|\bhttp\.(?:request|get)\s*\(")
_LOOPBACK = re.compile(r"127\.0\.0\.1|\blocalhost\b|\[::1\]")


def http_problems(content: str, language: str) -> list[str]:
    """An API test file must call the server over HTTP on loopback (B5a)."""
    call = _TS_HTTP_CALL if language == "typescript" else _PY_HTTP_CALL
    how = "`fetch`" if language == "typescript" else "`urllib.request` or `http.client`"
    problems: list[str] = []
    if not call.search(content):
        problems.append(
            f"this is an HTTP API: start the server and call it over HTTP with {how}; "
            "never call the handlers directly"
        )
    if not _LOOPBACK.search(content):
        problems.append("start the server on 127.0.0.1 (port 0) and call that address")
    return problems


#: B9c: how each language's tests make a temporary folder.
_TEMP_DIR_USE = {
    "python": re.compile(r"\btmp_path\b|\btmpdir\b|\btempfile\."),
    "typescript": re.compile(r"\bmkdtemp(?:Sync)?\s*\(|\btmpdir\s*\("),
    "go": re.compile(r"\bt\.TempDir\s*\(|\bos\.MkdirTemp\s*\("),
    "rust": re.compile(r"\btemp_dir\s*\("),
}


def temp_dir_problems(content: str, language: str) -> list[str]:
    """A data pipeline's test file writes its files in a temporary folder (B9c)."""
    use = _TEMP_DIR_USE.get(language, _TEMP_DIR_USE["python"])
    if use.search(content):
        return []
    return [
        "this is a data pipeline: write the input files in a temporary folder and run the "
        "pipeline on them (never on files in the project)"
    ]


#: B5b: the browser driver and ARK's helper, which a web app's tests may import.
WEB_IMPORTS = {"python": ("playwright", "ark_web"), "typescript": ("playwright-core",)}
TS_WEB_HELPER = "tests/acceptance/ark_web.ts"


def web_problems(content: str, language: str) -> list[str]:
    """A web app's test file opens pages through ARK's helper and checks each one (B5b)."""
    ts = language == "typescript"
    check, launch = ("checkPage(", "launch(") if ts else ("check_page(", "launch(")
    problems: list[str] = []
    if launch not in content:
        how = "`await launch()`" if ts else "`launch(p)` inside `with sync_playwright() as p`"
        problems.append(f"this is a web app: open the browser with ARK's helper, {how}")
    if check not in content:
        problems.append(f"call `{check[:-1]}(page)` after every page loads")
    if not _LOOPBACK.search(content):
        problems.append("start the server on 127.0.0.1 (port 0) and open that address")
    return problems


def mobile_problems(content: str, language: str) -> list[str]:
    """A mobile app's test file opens pages on a phone and checks it installs (B10a)."""
    ts = language == "typescript"
    page, check = (
        ("mobilePage(", "checkInstallable(") if ts else ("mobile_page(", "check_installable(")
    )
    problems: list[str] = []
    if page not in content:
        problems.append(f"this is a mobile app: open each page on a phone with `{page}browser)`")
    if check not in content:
        problems.append(f"call `{check}page)` after the first page loads")
    return problems


def ml_problems(content: str) -> list[str]:
    """A machine learning project's tests are seeded and download nothing (B11)."""
    problems: list[str] = []
    if not re.search(r"\brandom_state\s*=|\bseed\b|default_rng\s*\(", content):
        problems.append(
            "this is machine learning: seed every split and model (`random_state=0`, "
            "`default_rng(0)`) so the tests give the same result each run"
        )
    if re.search(r"\bfetch_[a-z0-9_]+\s*\(|\burlretrieve\s*\(|\bload_dataset\s*\(", content):
        problems.append(
            "the sandbox has no network: use the project's data, or build it in a fixture"
        )
    return problems


def desktop_problems(content: str) -> list[str]:
    """A desktop app's test file runs its window on ARK's display and closes it (B10b)."""
    problems: list[str] = []
    if "display(" not in content:
        problems.append(
            "this is a desktop app: run each test inside `with display():` (from ark_desktop)"
        )
    if ".destroy()" not in content:
        problems.append("close each window with `root.destroy()` in a `finally`")
    if "mainloop(" in content:
        problems.append("never call `mainloop()` in a test: it waits forever")
    return problems


def ts_test_names(content: str) -> list[str]:
    """The names a TypeScript test file gives its tests (B7: the security review)."""
    return [m.group(2) for m in _TS_TEST_CALL.finditer(strip_comments(content))]


def acceptance_secret_problems(content: str) -> list[str]:
    """Text in a test file that looks like a secret."""
    return _secret_problems(content)


def _tofu_static_problems(content: str, view: _TaskView) -> list[str]:
    """B9d: OpenTofu's names, the modules its runs test, the mocks, and its cheats."""
    problems = _name_problems(tofu_test_names(content), view)
    code = strip_tofu_comments(content)
    if not re.search(r'(?m)^mock_provider\s+"aws"', code):
        problems.append(
            'start the file with `mock_provider "aws" {}`: the sandbox has no cloud and no '
            "credentials"
        )
    for source in re.findall(r'\bsource\s*=\s*"([^"]*)"', code):
        module = tofu_module_of()(posixpath.normpath(source.removeprefix("./")) + "/main.tf")
        if module is None or module not in view.allowed_modules:
            problems.append(f"source {source!r}: not a module this task may test")
    lint = check_tofu_integrity_lint({view.task.test_file: content.encode("utf-8")})
    problems += [f.format_short() for f in lint]
    return problems + _secret_problems(content)


def _rust_static_problems(content: str, view: _TaskView) -> list[str]:
    """B9b: Rust's names, its use of the crate's modules, and its cheats."""
    code = strip_rust_comments(content, strings=True)
    problems = _name_problems(rust_test_names(content), view)
    if re.search(r"(?m)^\s*mod\s+\w+\s*\{", code):
        problems.append("keep every test at the top level of the file, not inside a `mod`")
    if rust_grouped_use(code):
        problems.append("write each project `use` as one path (`use crate_name::mod::item;`)")
    for m in re.finditer(
        r"\buse\s+([a-z_][a-z0-9_]*)::((?:[a-z_][a-z0-9_]*::)*[a-z_][a-z0-9_]*)", code
    ):
        crate, path = m.group(1), m.group(2).replace("::", ".")
        if crate in ("std", "core", "alloc", "super", "self"):
            continue
        module = max(
            (x for x in view.allowed_modules if path == x or path.startswith(x + ".")),
            key=len,
            default=None,
        )
        if module is None:
            problems.append(f"use {crate}::{m.group(2)}: not a module this task may use")
    lint = check_rust_integrity_lint({view.task.test_file: content.encode("utf-8")})
    problems += [f.format_short() for f in lint]
    return problems + _secret_problems(content)


def _go_static_problems(content: str, view: _TaskView) -> list[str]:
    """B9a: Go's names, its package clause, its imports and its cheats."""
    code = strip_go_comments(content)
    problems = _name_problems(go_test_names(content), view)
    if not re.search(r"(?m)^package acceptance\s*$", code):
        problems.append("the file must be `package acceptance`, beside the other tasks' tests")
    for spec in go_import_specifiers(content):
        first = spec.split("/", 1)[0]
        if "." not in first and "/src/" not in spec:
            continue  # the standard library
        target = spec.split("/src/", 1)[1].replace("/", ".") if "/src/" in spec else None
        if target is None:
            problems.append(f"import {spec!r} is not Go's standard library or the project")
        elif target not in view.allowed_modules:
            problems.append(f"import {spec!r}: {target} is not a module this task may use")
    lint = check_go_integrity_lint({view.task.test_file: content.encode("utf-8")})
    problems += [f.format_short() for f in lint]
    return problems + _secret_problems(content)


def static_problems(content: str, view: _TaskView) -> list[str]:
    """Problems ARK finds in a test file without running it."""
    if len(content) > MAX_TEST_FILE:
        return [f"the file is {len(content)} characters; at most {MAX_TEST_FILE}"]
    http = http_problems(content, view.task.language) if view.http else []
    if view.web:
        http += web_problems(content, view.task.language)
    if view.kind == "mobile_app":
        http += mobile_problems(content, view.task.language)
    if view.kind == "desktop_app":
        http += desktop_problems(content)
    if view.kind == "ml_model":
        http += ml_problems(content)
    if view.kind == "data_pipeline":
        http += temp_dir_problems(content, view.task.language)
    if view.task.language == "typescript":
        return _ts_static_problems(content, view) + http
    if view.task.language == "go":
        return _go_static_problems(content, view) + http
    if view.task.language == "rust":
        return _rust_static_problems(content, view) + http
    if view.task.language == "terraform":
        return _tofu_static_problems(content, view) + http
    try:
        tree = ast.parse(content)
    except SyntaxError as exc:
        return [f"the file is not valid Python (line {exc.lineno}: {exc.msg})"]
    problems = _name_problems(_test_functions(tree), view)
    problems += _import_problems(tree, view)
    lint = check_integrity_lint({view.task.test_file: content.encode("utf-8")})
    problems += [f.format_short() for f in lint]
    return problems + _secret_problems(content) + http


# ------------------------------------------------------------------ must fail first


def _module_key(path: str) -> str:
    """The junit module part of a test file's ids (`.py` dropped; `.test.ts` kept, B4).

    Go's ids name the test's package folder, not its file (B9a).
    """
    if path.endswith("_test.go"):
        return path.rsplit("/", 1)[0].replace("/", ".")
    if path.endswith(".rs"):
        return path[: -len(".rs")].replace("/", ".")  # a Rust test target (B9b)
    if path.endswith(".tftest.hcl"):
        return path.removesuffix(".tftest.hcl").replace("/", ".")  # B9d
    return (path[:-3] if path.endswith(".py") else path).replace("/", ".")


def fail_first_problems(
    run: FailFirstRun, view: _TaskView, names: Sequence[str] | None = None
) -> tuple[list[str], tuple[str, ...], dict[str, tuple[str, ...]]]:
    """(problems, expected test ids, criterion -> test ids) from a placeholder run."""
    prefix = _module_key(view.task.test_file) + "::"
    results = {k: v for k, v in (run.results or {}).items() if k.startswith(prefix)}
    if view.task.test_file.endswith("_test.go") and names is not None:
        # B9a: one package holds every task's tests; this file's are its own names.
        mine = set(names)
        results = {k: v for k, v in results.items() if k.split("::", 1)[1] in mine}
    if not results:
        tail = run.output[-MAX_OUTPUT:]
        return (
            [f"the tests did not run, so pytest could not collect them. Output:\n{tail}"],
            (),
            {},
        )
    problems: list[str] = []
    passed = sorted(k for k, (ok, _) in results.items() if ok)
    if passed:
        problems.append(
            "these tests pass before the task is built, so they check nothing: "
            + ", ".join(k.split("::", 1)[1] for k in passed)
        )
    wrong = sorted(
        (k, detail) for k, (ok, detail) in results.items() if not ok and not good_failure(detail)
    )
    for key, detail in wrong:
        problems.append(
            f"{key.split('::', 1)[1]} fails for another reason than the missing code "
            f"(a wrong import, name or signature?): {detail[:300]}"
        )
    mapping: dict[str, tuple[str, ...]] = {}
    for cid in view.task.criteria:
        ids = tuple(sorted(k for k in results if criterion_of(k.split("::", 1)[1]) == cid.lower()))
        if ids:
            mapping[cid] = ids
    for cid in view.tested:
        if cid not in mapping:
            problems.append(f"{cid} has no test that ran")
    return problems, tuple(sorted(results)), mapping


MAX_CHECK_LINES = 12


def check_output_problems(run: FailFirstRun, test_file: str) -> list[str]:
    """Lint and type-check findings in the test file itself (others are not its fault)."""
    lines = [ln.strip() for ln in run.checks.splitlines() if test_file in ln.replace("\\", "/")]
    if not lines:
        return []
    shown = "\n".join(lines[:MAX_CHECK_LINES])
    more = f"\n... and {len(lines) - MAX_CHECK_LINES} more" if len(lines) > MAX_CHECK_LINES else ""
    if test_file.endswith(".ts"):
        return [
            "the test file must pass the project's lint (Biome) and strict type check "
            "(tsc), because the worker cannot change it. Fix these: type every helper's "
            "parameters and return value, and import with the `.ts` extension:\n" + shown + more
        ]
    return [
        "the test file must pass the project's lint (Ruff) and strict type check "
        "(basedpyright), because the worker cannot change it. Fix these: annotate every "
        "test parameter, including fixtures such as `tmp_path: Path`, and every helper:\n"
        + shown
        + more
    ]


def trivial_problems(
    run: FailFirstRun, view: _TaskView, names: Sequence[str] | None = None
) -> list[str]:
    """Criteria whose every test passes when the code does nothing (returns empty values)."""
    prefix = _module_key(view.task.test_file) + "::"
    results = {k: v for k, v in (run.results or {}).items() if k.startswith(prefix)}
    if names is not None:
        results = {k: v for k, v in results.items() if k.split("::", 1)[1] in set(names)}
    if not results:
        return []  # the first run already showed these tests collect and fail
    weak: list[str] = []
    for cid in view.tested:
        mine = [
            ok for k, (ok, _) in results.items() if criterion_of(k.split("::", 1)[1]) == cid.lower()
        ]
        if mine and all(mine):
            weak.append(cid)
    if not weak:
        return []
    return [
        f"{', '.join(weak)}: every test passes when each function only returns an empty or "
        "default value (0, '', [], {}, None, False), so these tests would accept code that "
        "does nothing. Add a test that checks a real result for each; for a criterion about "
        "what must not happen, also assert the run did its normal job (output or exit code)"
    ]


# ------------------------------------------------------------------ the session


def _existing(task: PlanTask, plan: Plan, files: Mapping[str, bytes]) -> dict[str, str]:
    """Current text of the task's files and of the files it uses, within a budget."""
    wanted = list(task.write_set)
    for name in task.uses:
        provider = plan.provider_of(name)
        if provider is not None:
            wanted += [p.file for p in provider.provides if p.qualname == name]
    out: dict[str, str] = {}
    total = 0
    for path in dict.fromkeys(wanted):
        if path not in files:
            continue
        text = files[path].decode("utf-8", errors="replace")[:MAX_EXISTING_FILE]
        if total + len(text) > MAX_EXISTING_TOTAL:
            break
        total += len(text)
        out[path] = text
    return out


def _append(deps: StageDeps, run_id: RunId, events: Sequence[Event]) -> None:
    record = deps.store.load_run(run_id)
    deps.store.append(events, StateChange(run_id=run_id, run=None, expected_version=record.version))


def write_acceptance_tests(
    deps: StageDeps,
    run_id: RunId,
    tid: str,
    *,
    files: Mapping[str, bytes],
    fail_first: FailFirst,
    rewrite_problems: Sequence[str] = (),
) -> AcceptanceOutcome:
    """FR-11: write and check task `tid`'s acceptance tests before it is built.

    `files` is the project as committed now (earlier tasks done). The caller
    (the build loop) applies `TESTS_RECORDED` or `TESTS_REJECTED` to the task;
    after one rejection it may call again with `rewrite_problems`.
    """
    events = deps.store.load_events(run_id)
    plan = approved_plan(deps, events)
    direction = approved_direction(deps, events)
    if plan is None or direction is None:
        raise IllegalTransition(
            "task", "writing_tests", "tests_recorded", "no plan approval stands for this run"
        )
    task = plan.task(tid)
    kind = project_kind(events)
    # Earlier milestones' tasks are earlier tasks too: their verified names may be used
    # (the B6 reopen trial: a test of the new route could not import the built handler).
    built = [
        p.qualname
        for other in milestone_plans(deps, events)
        for t in other.tasks
        if t.tid not in {x.tid for x in plan.tasks}
        for p in t.provides
    ]
    view = replace(
        _view(plan, direction, task, built),
        http=kind == "http_api",
        web=kind in BROWSER_KINDS,
        kind=kind,
    )
    if not view.tested:
        # Every criterion of this task is checked by hand (FR-06): nothing to test first.
        _append(
            deps,
            run_id,
            [
                Event(
                    "tests.recorded",
                    {
                        "task_id": f"tests-{tid.lower()}",
                        "plan_task": tid,
                        "path": task.test_file,
                        "content": "",
                        "sha256": hashlib.sha256(b"").hexdigest(),
                        "expected_tests": "[]",
                        "criterion_tests": "{}",
                        "manual_only": True,
                    },
                )
            ],
        )
        empty = RecordedTests(task.test_file, "", (), {})
        return AcceptanceOutcome(AcceptanceStatus.RECORDED, "manual criteria only", empty)
    placeholders = placeholder_files(task, files)
    record = Submissions()
    infra: list[str] = []
    found: list[tuple[tuple[str, ...], dict[str, tuple[str, ...]]]] = []

    def check(raw: Mapping[str, object]) -> Sequence[str]:
        content = raw.get("content")
        if not isinstance(content, str) or not content.strip():
            return ["content is missing: send the whole test file"]
        problems = static_problems(content, view)
        if problems:
            return problems
        run = fail_first({**files, **placeholders, task.test_file: content.encode("utf-8")})
        if run.infra_error:
            infra.append(run.infra_error)
            return [f"ARK could not run the tests ({run.infra_error}). Stop now."]
        names = (
            go_test_names(content)
            if task.language == "go"
            else rust_test_names(content)
            if task.language == "rust"
            else tofu_test_names(content)
            if task.language == "terraform"
            else None
        )
        problems, expected, mapping = fail_first_problems(run, view, names)
        problems += check_output_problems(run, task.test_file)
        if problems:
            return problems
        if task.stubs:
            trivial = placeholder_files(task, files, trivial=True)
            weak_run = fail_first({**files, **trivial, task.test_file: content.encode("utf-8")})
            if weak_run.infra_error:
                infra.append(weak_run.infra_error)
                return [f"ARK could not run the tests ({weak_run.infra_error}). Stop now."]
            problems = trivial_problems(weak_run, view, names)
            if problems:
                return problems
        found.append((expected, mapping))
        return problems

    submit = build_checked_submit(
        SUBMIT_TESTS,
        "Send the test file. ARK checks it, runs it on placeholders, and replies.",
        TESTS_SCHEMA,
        check,
        record,
    )
    number = 1 + sum(
        1 for e in events if e.kind == "tests.started" and e.payload.get("plan_task") == tid
    )
    task_id = TaskId(f"tests-{tid.lower()}-{number}")
    checks = {c.cid: c.text for c in direction.spec.criteria}

    def build(skills_section: str) -> str:
        return tests_prompt(
            title=direction.title,
            task_title=task.title,
            goal=task.goal,
            instructions=task.instructions,
            criteria=[(c, checks.get(c, "")) for c in view.tested],
            manual=view.manual,
            provided=[p.signature for p in task.provides],
            stubs=task.stubs,
            used=[_signature(plan, u) for u in task.uses],
            test_file=task.test_file,
            existing=_existing(task, plan, files),
            skills_section=skills_section,
            rewrite_problems=rewrite_problems,
            language=task.language,
            http=view.http,
            web=view.web,
            kind=view.kind,
        )

    prompt, skill_tools, loads, _ = prepare_stage_skills(
        deps, run_id, task_id, direction.language, build, Stage.TESTS
    )
    _append(deps, run_id, [Event("tests.started", {"task_id": task_id, "plan_task": tid})])
    outcome = lead_session(
        deps,
        run_id,
        task_id=task_id,
        tools=(submit, *skill_tools),
        prompt=prompt,
        limit=TESTS_LIMIT,
        turns=TESTS_TURNS,
        kind=SessionKind.ACCEPTANCE_TESTS,
    )
    record_loads(deps, run_id, task_id, loads)
    if infra:
        _append(
            deps,
            run_id,
            [
                Event(
                    "tests.infrastructure",
                    {"task_id": task_id, "plan_task": tid, "error": infra[-1][:500]},
                )
            ],
        )
        return AcceptanceOutcome(AcceptanceStatus.INFRASTRUCTURE, infra[-1])
    if record.accepted is None:
        reason = why_none(outcome, record, session="the test session", thing="test file")
        problems = tuple(record.rejected[-1]) if record.rejected else ()
        _append(
            deps,
            run_id,
            [
                Event(
                    "tests.rejected",
                    {
                        "task_id": task_id,
                        "plan_task": tid,
                        "reason": reason,
                        "problems": json.dumps(list(problems), ensure_ascii=False)[:4000],
                    },
                )
            ],
        )
        finished = outcome is not None and isinstance(outcome.result, Finished | Capped)
        return AcceptanceOutcome(
            AcceptanceStatus.REJECTED if finished else AcceptanceStatus.STOPPED,
            reason,
            problems=problems,
        )
    content = str(record.accepted["content"])
    expected, mapping = found[-1]
    tests = RecordedTests(task.test_file, content, expected, mapping)
    _append(
        deps,
        run_id,
        [
            Event(
                "tests.recorded",
                {
                    "task_id": task_id,
                    "plan_task": tid,
                    "path": task.test_file,
                    "content": content,
                    "sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
                    "expected_tests": json.dumps(list(expected)),
                    "criterion_tests": json.dumps({k: list(v) for k, v in mapping.items()}),
                },
            )
        ],
    )
    return AcceptanceOutcome(AcceptanceStatus.RECORDED, f"{len(expected)} tests", tests)


def _signature(plan: Plan, name: str) -> str:
    provider = plan.provider_of(name)
    if provider is None:
        return name
    return next(p.signature for p in provider.provides if p.qualname == name)


def recorded_tests(events: Sequence[Event], tid: str) -> RecordedTests | None:
    """The latest recorded tests for plan task `tid`, refusing any altered copy."""
    for e in reversed(events):
        if e.kind == "tests.recorded" and e.payload.get("plan_task") == tid:
            content = str(e.payload["content"])
            if hashlib.sha256(content.encode("utf-8")).hexdigest() != e.payload.get("sha256"):
                raise ValueError(f"the recorded tests for {tid} do not match their hash")
            mapping_raw: dict[str, list[str]] = json.loads(str(e.payload["criterion_tests"]))
            return RecordedTests(
                str(e.payload["path"]),
                content,
                tuple(json.loads(str(e.payload["expected_tests"]))),
                {k: tuple(v) for k, v in mapping_raw.items()},
            )
    return None


__all__ = [
    "PLACEHOLDER",
    "AcceptanceOutcome",
    "AcceptanceStatus",
    "FailFirst",
    "FailFirstRun",
    "RecordedTests",
    "acceptance_secret_problems",
    "check_output_problems",
    "desktop_problems",
    "fail_first_problems",
    "good_failure",
    "ml_problems",
    "mobile_problems",
    "pack_fail_first",
    "placeholder_files",
    "recorded_tests",
    "rust_grouped_use",
    "rust_test_names",
    "static_problems",
    "temp_dir_problems",
    "tofu_test_names",
    "trivial_problems",
    "ts_test_names",
    "write_acceptance_tests",
]
