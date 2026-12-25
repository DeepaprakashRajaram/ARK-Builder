"""Planning and the plan gate (S4.4; PRD FR-07, FR-08, FR-09, FR-21, FR-53, FR-55).

- `run_plan` (run in Planning): a lead session proposes the tasks; code checks
  them (`domain/plan.py`), decides the build order, previews each task's route
  (ADR-020) and estimates the usage from fixed per-route costs. ARK renders
  `PLAN.md` and asks for the plan approval. Its hash covers the plan, the
  usage limits and the hash of the direction approval it was planned from.
- `settle_plan`: approve moves to Scaffold, but only if the content still
  hashes to what the user approved and the direction approval still stands;
  request changes goes back to Planning with the note; stop cancels.
- `plan_approval_valid`: the check every later step makes before building
  (SEC-17). A changed spec or design voids the plan approval.
"""

from __future__ import annotations

import ast
import builtins
import json
import re
import sys
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from ark.agent.direction import Submissions, build_checked_submit
from ark.agent.plan import PLAN_SCHEMA, SUBMIT_PLAN, plan_prompt
from ark.agent.roles import SessionKind
from ark.app.direction import (
    GATE_NOTE,
    ApprovedDirection,
    DirectionOutcome,
    StepResult,
    approved_direction,
    current_direction_hash,
    lead_session,
    why_none,
)
from ark.app.intake import StageDeps, project_kind
from ark.app.reopen import project_base
from ark.app.research import prepare_stage_skills, record_loads
from ark.app.routing import RoleModels, Route, RoutingDecision, RoutingFacts, TaskMark, route_task
from ark.app.skills import build_eligible, task_assignment
from ark.app.vetting import chosen_packages
from ark.domain.approvals import ApprovalKind, Decision, content_hash, document_changes
from ark.domain.errors import IllegalTransition
from ark.domain.ids import ApprovalId, RunId, TaskId
from ark.domain.intake import as_object
from ark.domain.plan import (
    LARGE_PLAN_TASKS,
    ModuleOf,
    Plan,
    PlanCheck,
    PlanRules,
    PlanTask,
    Provided,
    StubReader,
    ancestors,
    check_plan,
)
from ark.domain.ports import Store
from ark.domain.redaction import stored_text_problems
from ark.domain.run import RunEvent, RunState
from ark.domain.run import apply as apply_run
from ark.domain.settings import DEFAULT_RUN_LIMIT as SETTINGS_RUN_LIMIT
from ark.domain.settings import DEFAULT_TASK_LIMIT as SETTINGS_TASK_LIMIT
from ark.domain.settings import settings_from
from ark.domain.skills import Eligible, SkillAssignmentError
from ark.domain.spec import CheckMethod
from ark.domain.usage_stats import Estimate, estimate, task_costs
from ark.domain.values import ApprovalRecord, Capped, Event, Finished, Stage, StateChange
from ark.verify.golang import extract_go_signatures, go_module_of
from ark.verify.golang import strip_comments as strip_go_comments
from ark.verify.integrity import is_protected_path
from ark.verify.ledger import extract_module_signatures
from ark.verify.npm_packages import check_requirements, requirement_line
from ark.verify.rust import extract_rust_signatures, rust_module_of
from ark.verify.rust import strip_comments as strip_rust_comments
from ark.verify.terraform import blocks as tofu_blocks
from ark.verify.terraform import extract_tofu_signatures, tofu_module_of
from ark.verify.typescript import extract_ts_signatures, strip_comments, ts_module_of

POINT = 1_000_000
PLAN_LIMIT = 40 * POINT
PLAN_TURNS = 20
PLAN_DOC = "PLAN.md"
LIMITS_DOC = "Usage limits"
DIRECTION_DOC = "Approved direction"
#: The note when the user's new limits re-open the plan gate.
LIMITS_CHANGED = "ARK: the limits were changed; the plan is the same"
#: FR-21 defaults, shown at the plan gate; the user sets them per project.
DEFAULT_RUN_LIMIT = SETTINGS_RUN_LIMIT
DEFAULT_TASK_LIMIT = SETTINGS_TASK_LIMIT

#: Points per session, (low, high), from the S3.4 and S4.1 trials with room for
#: real tasks. A light attempt cost 0.12-0.14 points on tiny fixtures and a
#: Sonnet attempt 2.3-3.0; with skills about 5.
TESTS_COST = (3.0, 12.0)
ATTEMPT_COST: Mapping[Route, tuple[float, float]] = {
    Route.LIGHT: (0.5, 3.0),
    Route.WORKER: (3.0, 15.0),
    Route.LEAD: (5.0, 25.0),
}
REVIEW_COST = (2.0, 6.0)  # the lead's failure review before a worker's second attempt
#: Scaffold, final acceptance and handover, for the whole run.
RUN_OVERHEAD = (12.0, 50.0)


# ------------------------------------------------------------------ Python stubs


def python_module_of(source_roots: Sequence[str] = ("src",)) -> ModuleOf:
    """A `ModuleOf` for the Python pack: `src/pkg/mod.py` -> `pkg.mod`."""

    def module_of(path: str) -> str | None:
        if not path.endswith(".py"):
            return None
        for root in source_roots:
            prefix = root.strip("/") + "/"
            if path.startswith(prefix):
                parts = path[len(prefix) : -3].split("/")
                if parts[-1] == "__init__":
                    parts = parts[:-1]
                return ".".join(parts) if parts else None
        return None

    return module_of


_ALLOWED_TOP = (ast.Import, ast.ImportFrom, ast.Assign, ast.AnnAssign, ast.FunctionDef)
_ALLOWED_TOP_ASYNC = (ast.AsyncFunctionDef, ast.ClassDef)


def _is_stub_body(body: Sequence[ast.stmt]) -> bool:
    """Only a docstring, `...` or `pass`: a stub declares, it never implements."""
    for stmt in body:
        if isinstance(stmt, ast.Pass):
            continue
        if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant):
            if stmt.value.value is Ellipsis or isinstance(stmt.value.value, str):
                continue
        return False
    return True


def _stub_problem(tree: ast.Module) -> str:
    for node in tree.body:
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            continue  # module docstring
        if not isinstance(node, _ALLOWED_TOP + _ALLOWED_TOP_ASYNC):
            return f"line {node.lineno}: a stub holds only imports, constants, defs and classes"
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and not _is_stub_body(
            node.body
        ):
            return f"line {node.lineno}: {node.name} has a body; write `...` instead"
        if isinstance(node, ast.ClassDef):
            for item in node.body:
                if isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef) and not _is_stub_body(
                    item.body
                ):
                    return f"line {item.lineno}: {node.name}.{item.name} has a body; write `...`"
                if not isinstance(
                    item, ast.FunctionDef | ast.AsyncFunctionDef | ast.AnnAssign | ast.Assign
                ) and not (isinstance(item, ast.Expr | ast.Pass)):
                    return f"line {item.lineno}: {node.name} holds only fields and method stubs"
    return ""


def python_stub_reader(source_roots: Sequence[str] = ("src",)) -> StubReader:
    """A `StubReader` that reads signatures exactly as the ledger check will."""
    module_of = python_module_of(source_roots)

    def read(path: str, stub: str) -> tuple[tuple[Provided, ...], str]:
        module = module_of(path)
        if module is None:
            return (), "is not a Python source file under src/"
        try:
            tree = ast.parse(stub)
        except SyntaxError as exc:
            return (), f"the stub is not valid Python (line {exc.lineno}: {exc.msg})"
        why = _stub_problem(tree)
        if why:
            return (), why
        symbols = extract_module_signatures(module, stub)
        return tuple(Provided(path, s.qualname, s.signature) for s in symbols), ""

    return read


_TS_CODE = re.compile(r"\b(return|throw|await|yield)\b|=>\s*\{")


def typescript_stub_reader(source_roots: Sequence[str] = ("src",)) -> StubReader:
    """A `StubReader` for the TypeScript pack: declarations only, read as the ledger reads them."""
    module_of = ts_module_of(source_roots)

    def read(path: str, stub: str) -> tuple[tuple[Provided, ...], str]:
        module = module_of(path)
        if module is None:
            return (), "is not a TypeScript source file under src/ (it must end in .ts)"
        code = strip_comments(stub)
        if _TS_CODE.search(code) or re.search(r"\)\s*(:\s*[^;{]+)?\{\s*\S", code):
            return (), "the stub has code; declare each signature ending in `;`, with no body"
        symbols = extract_ts_signatures(module, stub)
        if not symbols:
            return (), "the stub exports nothing; declare each exported name"
        return tuple(Provided(path, s.qualname, s.signature) for s in symbols), ""

    return read


def go_stub_reader(source_roots: Sequence[str] = ("src",)) -> StubReader:
    """A `StubReader` for the Go pack (B9a): a package clause and declarations, no bodies."""
    module_of = go_module_of(source_roots)

    def read(path: str, stub: str) -> tuple[tuple[Provided, ...], str]:
        module = module_of(path)
        if module is None:
            return (), "is not a Go source file in a package folder under src/ (it must end in .go)"
        code = strip_go_comments(stub)
        package = module.rsplit(".", 1)[-1]
        if not re.search(rf"(?m)^package {package}\s*$", code):
            return (), f"the stub must start with `package {package}` (its folder's name)"
        if re.search(r"(?m)^func\b[^\n]*\{", code):
            return (), "the stub has code; declare each function's signature with no body"
        symbols = extract_go_signatures(module, stub)
        if not symbols:
            return (), "the stub exports nothing; declare each exported (capitalised) name"
        return tuple(Provided(path, s.qualname, s.signature) for s in symbols), ""

    return read


def rust_stub_reader(source_roots: Sequence[str] = ("src",)) -> StubReader:
    """A `StubReader` for the Rust pack (B9b): public items, functions ending in `;`."""
    module_of = rust_module_of(source_roots)

    def read(path: str, stub: str) -> tuple[tuple[Provided, ...], str]:
        module = module_of(path)
        if module is None:
            return (), "is not a Rust module file under src/ (`src/<module>.rs`, not lib.rs)"
        code = strip_rust_comments(stub)
        if re.search(r"\bfn\b[^;{]*\)[^;{]*\{\s*\S", code):
            return (), "the stub has code; end each function's signature with `;`, no body"
        symbols = extract_rust_signatures(module, stub)
        if not symbols:
            return (), "the stub declares nothing public; declare each `pub` item"
        return tuple(Provided(path, s.qualname, s.signature) for s in symbols), ""

    return read


def tofu_stub_reader(source_roots: Sequence[str] = ("src",)) -> StubReader:
    """A `StubReader` for the Terraform pack (B9d): a module's variables and outputs."""
    module_of = tofu_module_of(source_roots)

    def read(path: str, stub: str) -> tuple[tuple[Provided, ...], str]:
        module = module_of(path)
        if module is None:
            return (), "is not a module file (`src/<module>/<name>.tf`)"
        kinds = {b.kind for b in tofu_blocks(stub)}
        if kinds - {"variable", "output", "terraform"}:
            extra = ", ".join(sorted(kinds - {"variable", "output", "terraform"}))
            return (), f"the stub has {extra} blocks; give only variables and outputs"
        symbols = extract_tofu_signatures(module, stub)
        if not symbols:
            return (), "the stub declares nothing; declare each variable and output"
        return tuple(Provided(path, s.qualname, s.signature) for s in symbols), ""

    return read


#: Dependency manifests: ARK's scaffold installs the plan's packages (FR-07, FR-28).
_MANIFESTS = ("setup.py", "Pipfile", "Pipfile.lock", "poetry.lock", "uv.lock", "MANIFEST.in")


def _protected(path: str) -> str:
    if is_protected_path(path):
        return "is a protected test or config file"
    name = path.rsplit("/", 1)[-1]
    if name in _MANIFESTS or (
        name.startswith("requirements") and (name.endswith(".txt") or name.endswith(".lock"))
    ):
        return "is a dependency manifest; ARK's scaffold installs the plan's packages"
    return ""


@dataclass(frozen=True)
class MilestoneContext:
    """Which milestone a plan is for, and what earlier milestones left it (B2)."""

    index: int = 0
    prior_names: Mapping[str, str] = field(default_factory=dict[str, str])
    taken_ids: frozenset[str] = frozenset()

    def to_payload(self) -> dict[str, str | int]:
        return {
            "milestone": self.index,
            "prior_names": json.dumps(dict(self.prior_names)),
            "taken_ids": json.dumps(sorted(self.taken_ids)),
        }

    @staticmethod
    def from_payload(payload: Mapping[str, object]) -> MilestoneContext:
        index = payload.get("milestone")
        prior: dict[str, str] = json.loads(str(payload.get("prior_names") or "{}"))
        taken: list[str] = json.loads(str(payload.get("taken_ids") or "[]"))
        return MilestoneContext(index if isinstance(index, int) else 0, prior, frozenset(taken))


def milestone_index(events: Sequence[Event]) -> int:
    """How many milestones the project has accepted: the one to plan next.

    Counted from the project's base direction approval, so a reopened project's
    earlier milestones still count (B6).
    """
    return sum(1 for e in events[project_base(events) + 1 :] if e.kind == "milestone.accepted")


def milestone_context(deps: StageDeps, run_id: RunId, events: Sequence[Event]) -> MilestoneContext:
    """The current milestone, the verified names and task ids earlier ones left."""
    prior: dict[str, str] = {}
    for e in events:
        if e.kind == "ledger.recorded":
            prior.update(json.loads(str(e.payload["symbols"])))
    taken = frozenset(
        str(t) for t in deps.store.load_run(run_id).tasks if not str(t).startswith("integration-")
    )
    return MilestoneContext(milestone_index(events), prior, taken)


def plan_rules(
    direction: ApprovedDirection,
    source_roots: Sequence[str] = ("src",),
    milestone: MilestoneContext | None = None,
) -> PlanRules:
    design = direction.design
    versions = {p.name: p.version for p in design.chosen().packages}
    context = milestone or MilestoneContext()
    milestones = direction.spec.milestone_list()
    criteria = milestones[min(context.index, len(milestones) - 1)].criteria
    typescript = direction.language == "typescript"
    go = direction.language == "go"
    rust = direction.language == "rust"
    tofu = direction.language == "terraform"
    reader = (
        tofu_stub_reader
        if tofu
        else rust_stub_reader
        if rust
        else go_stub_reader
        if go
        else typescript_stub_reader
        if typescript
        else python_stub_reader
    )
    module_of = (
        tofu_module_of
        if tofu
        else rust_module_of
        if rust
        else go_module_of
        if go
        else ts_module_of
        if typescript
        else python_module_of
    )
    return PlanRules(
        criteria=criteria,
        prior_names=context.prior_names,
        taken_ids=context.taken_ids,
        read_stubs=reader(source_roots),
        module_of=module_of(source_roots),
        language=direction.language
        if direction.language in ("typescript", "go", "rust", "terraform")
        else "python",
        protected=_protected,
        boundaries=design.boundaries,
        design_packages={
            n: versions.get(n, "") for n in chosen_packages(design, "npm" if typescript else "PyPI")
        },
    )


def _annotation_names(node: ast.expr | None) -> list[str]:
    """Top-level names an annotation refers to.

    String annotations are parsed as forward references; the strings inside
    `Literal[...]` are values, not names, and are skipped.
    """
    if node is None:
        return []
    if isinstance(node, ast.Constant):
        if not isinstance(node.value, str):
            return []
        try:
            return _annotation_names(ast.parse(node.value, mode="eval").body)
        except SyntaxError:
            return []
    if isinstance(node, ast.Name):
        return [node.id]
    if isinstance(node, ast.Subscript):
        head = node.value
        literal = (isinstance(head, ast.Name) and head.id == "Literal") or (
            isinstance(head, ast.Attribute) and head.attr == "Literal"
        )
        return _annotation_names(head) + ([] if literal else _annotation_names(node.slice))
    names: list[str] = []
    for child in ast.iter_child_nodes(node):
        if isinstance(child, ast.expr):
            names += _annotation_names(child)
    return names


def _stub_symbols(
    tree: ast.Module,
) -> tuple[set[str], list[tuple[int, str, str]], list[tuple[int, str]]]:
    """Defined or imported names, imports (line, module, name) and annotation uses (line, name)."""
    known: set[str] = set()
    imports: list[tuple[int, str, str]] = []
    uses: list[tuple[int, str]] = []

    def signature(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        args = [*fn.args.posonlyargs, *fn.args.args, *fn.args.kwonlyargs]
        args += [a for a in (fn.args.vararg, fn.args.kwarg) if a is not None]
        for arg in args:
            uses.extend((fn.lineno, n) for n in _annotation_names(arg.annotation))
        uses.extend((fn.lineno, n) for n in _annotation_names(fn.returns))

    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                known.add((alias.asname or alias.name).split(".")[0])
                imports.append((node.lineno, alias.name, ""))
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                known.add(alias.asname or alias.name)
                imports.append((node.lineno, node.module or "", alias.name))
        elif isinstance(node, ast.ClassDef):
            known.add(node.name)
            for base in node.bases:
                uses.extend((node.lineno, n) for n in _annotation_names(base))
            for item in node.body:
                if isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef):
                    signature(item)
                elif isinstance(item, ast.AnnAssign):
                    uses.extend((item.lineno, n) for n in _annotation_names(item.annotation))
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            known.add(node.name)
            signature(node)
        elif isinstance(node, ast.Assign):
            known |= {x.id for x in node.targets if isinstance(x, ast.Name)}
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            known.add(node.target.id)
            uses.extend((node.lineno, n) for n in _annotation_names(node.annotation))
    return known, imports, uses


def stub_consistency_problems(
    plan: Plan, project_tops: set[str], prior_names: Mapping[str, str] | None = None
) -> list[str]:
    """Do the planned stubs fit together, as a compiler would see them?

    - A stub may import a project name only if the task itself or a task it
      depends on provides it (the build order makes it exist by then).
    - Every name a signature uses must be defined in the stub (or in an earlier
      task's stub of the same file), imported by it, built in, or a standard
      library module; a type no stub defines would break every later task.
    """
    builtin_names = set(dir(builtins)) | set(sys.stdlib_module_names)
    problems: list[str] = []
    for index, task in enumerate(plan.tasks):
        before = ancestors(plan.tasks, task.tid) | {task.tid}
        available = {p.qualname for t in plan.tasks if t.tid in before for p in t.provides}
        available |= set(prior_names or {})
        modules = {q.rsplit(".", 1)[0] for q in available}
        modules |= {m.rsplit(".", 1)[0] for m in modules if "." in m}
        for path, stub in task.stubs.items():
            known, imports, uses = _stub_symbols(ast.parse(stub))
            # A task that extends a file sees what earlier tasks' stubs put in it.
            for earlier in plan.tasks[:index]:
                if path in earlier.stubs:
                    known |= _stub_symbols(ast.parse(earlier.stubs[path]))[0]
            for line, module, name in imports:
                if module.split(".")[0] not in project_tops:
                    continue
                full = f"{module}.{name}" if name else module
                if full not in available and full not in modules:
                    problems.append(
                        f"{task.tid} stub {path} line {line} imports {full}, which neither "
                        f"{task.tid} nor a task it depends on provides"
                    )
            missing = sorted({n for _, n in uses if n not in known and n not in builtin_names})
            for name in missing:
                line = next(ln for ln, n in uses if n == name)
                problems.append(
                    f"{task.tid} stub {path} line {line} uses {name} in a signature but "
                    "neither defines nor imports it"
                )
    return problems


# ------------------------------------------------------------------ routes and the estimate


@dataclass(frozen=True)
class TaskRow:
    task: PlanTask
    routing: RoutingFacts
    decision: RoutingDecision
    low: float
    high: float


def routing_facts(plan: Plan, direction: ApprovedDirection) -> dict[str, RoutingFacts]:
    """What ARK's code knows about each task when routing it (ADR-020).

    `uses_exact_in_ledger` holds at plan time because the check requires every
    used name to come from a dependency's declared stub; the build re-checks it
    against the verified ledger.
    """
    automatic = {c.cid for c in direction.spec.criteria if c.check is CheckMethod.TEST}
    return {
        t.tid: RoutingFacts(
            mark=TaskMark(t.mark.value),
            write_set=t.write_set,
            uses_exact_in_ledger=True,
            has_automatic_tests=any(c in automatic for c in t.criteria),
            # A plan cannot redeclare an earlier name (one task provides each), so no
            # task changes a shared interface by plan; a later task that edits an
            # earlier task's file is verified against those names (`guarded_provides`).
            # A change found during the build is a contract request (ADR-019 §4).
            changes_shared_interface=False,
            is_refactor=t.refactor,
            mark_reason=t.mark_reason,
        )
        for t in plan.tasks
    }


def task_estimate(route: Route) -> tuple[float, float]:
    """(low, high) points: low if the first attempt passes, high if all three run."""
    first = ATTEMPT_COST[route]
    if route is Route.LIGHT:
        high = ATTEMPT_COST[Route.LIGHT][1] + ATTEMPT_COST[Route.WORKER][1]
        high += ATTEMPT_COST[Route.LEAD][1]
    elif route is Route.WORKER:
        high = 2 * ATTEMPT_COST[Route.WORKER][1] + REVIEW_COST[1] + ATTEMPT_COST[Route.LEAD][1]
    else:
        high = 3 * ATTEMPT_COST[Route.LEAD][1]
    return TESTS_COST[0] + first[0], TESTS_COST[1] + high


def plan_rows(plan: Plan, direction: ApprovedDirection) -> list[TaskRow]:
    facts = routing_facts(plan, direction)
    rows: list[TaskRow] = []
    for t in plan.tasks:
        decision = route_task(facts[t.tid])
        low, high = task_estimate(decision.route)
        rows.append(TaskRow(t, facts[t.tid], decision, low, high))
    return rows


def skill_problems(
    plan: Plan, direction: ApprovedDirection, eligible: Sequence[Eligible]
) -> list[str]:
    """Each task's skill picks against ADR-022's rules, as the worker would get them (B3)."""
    problems: list[str] = []
    for row in plan_rows(plan, direction):
        try:
            task_assignment(row.task.skills, eligible, light=row.decision.route is Route.LIGHT)
        except SkillAssignmentError as exc:
            problems.append(f"{row.task.tid} skills: {exc}")
    return problems


def run_estimate(rows: Sequence[TaskRow]) -> tuple[float, float]:
    return (
        RUN_OVERHEAD[0] + sum(r.low for r in rows),
        RUN_OVERHEAD[1] + sum(r.high for r in rows),
    )


# ------------------------------------------------------------------ rendering


def _points(value: float) -> str:
    return f"{value:.0f}"


def render_plan(plan: Plan, rows: Sequence[TaskRow], *, title: str) -> str:
    low, high = run_estimate(rows)
    lines = [
        f"# Plan: {title}",
        "",
        f"{len(plan.tasks)} tasks, built one at a time in this order. "
        f"Estimated usage: {_points(low)} to {_points(high)} points "
        "(low if every first attempt passes, high if every task needs all three).",
        "",
        "| Task | Criteria | Depends on | Model starts | Estimate |",
        "| :--- | :--- | :--- | :--- | :--- |",
    ]
    for r in rows:
        t = r.task
        lines.append(
            f"| {t.tid} {t.title} | {', '.join(t.criteria)} | {', '.join(t.depends_on) or '-'} "
            f"| {r.decision.route.value} | {_points(r.low)}-{_points(r.high)} |"
        )
    if plan.scripts:
        lines += ["", "## Console commands", ""]
        lines += [f"- `{n}` runs `{target}`" for n, target in sorted(plan.scripts.items())]
    lines += ["", "## Packages", ""]
    if plan.packages:
        lines += [f"- `{p.name}` {p.version}: {p.purpose}" for p in plan.packages]
    else:
        lines.append("- None: standard library only.")
    for r in rows:
        t = r.task
        lines += [
            "",
            f"## {t.tid}: {t.title}",
            "",
            t.goal,
            "",
            f"- **Mark:** {t.mark.value} ({t.mark_reason})"
            + ("; refactors existing code" if t.refactor else ""),
            f"- **Route:** {r.decision.route.value}: {'; '.join(r.decision.reasons)}",
            f"- **Writes:** {', '.join(f'`{p}`' for p in t.write_set)}",
            f"- **Acceptance tests:** `{t.test_file}`, written and protected before the build",
        ]
        if t.skills and r.decision.route is not Route.LIGHT:
            lines.append("- **Skills:** " + "; ".join(f"`{s.name}` ({s.reason})" for s in t.skills))
        if t.provides:
            lines.append("- **Provides:**")
            lines += [f"  - `{p.signature}`" for p in t.provides]
        if t.uses:
            lines.append("- **Uses:** " + ", ".join(f"`{u}`" for u in t.uses))
        lines += ["", "Worker instructions:", "", t.instructions]
    if plan.notes:
        lines += ["", "## Notes from the lead", "", plan.notes]
    return "\n".join(lines).rstrip() + "\n"


def limits_text(run_limit: int, task_limit: int) -> str:
    return (
        f"Run limit: {run_limit} points. Per-task limit: {task_limit} points. "
        "ARK stops a run or a task before it passes its limit."
    )


def past_task_costs(store: Store, *, exclude: RunId | None = None) -> list[tuple[str, int]]:
    """(route, points) of every task this ARK built in other runs: the estimate's samples (B8)."""
    samples: list[tuple[str, int]] = []
    for project in store.list_projects():
        for run in store.list_runs(project.project_id):
            if run.run_id != exclude:
                samples += list(task_costs(store.load_events(run.run_id)).values())
    return samples


def plan_gate_note(
    rows: Sequence[TaskRow],
    *,
    run_limit: int,
    task_limit: int,
    previous: tuple[str, Mapping[str, str]] | None,
    documents: Mapping[str, str],
    models: RoleModels | None = None,
    calibrated: Estimate | None = None,
) -> str:
    low, high = run_estimate(rows)
    parts: list[str] = []
    if previous is not None:
        label, before = previous
        parts += [f"## Changes since {label}", "", document_changes(before, documents)]
    warnings: list[str] = []
    if high > run_limit:
        warnings.append(
            f"The high estimate ({_points(high)} points) is above the run limit "
            f"({run_limit}). Set a higher limit or ask for a smaller plan, rather than "
            "starting a run ARK expects to stop."
        )
    over = [r.task.tid for r in rows if r.high > task_limit]
    if over:
        warnings.append(
            f"These tasks may need more than the per-task limit ({task_limit}): {', '.join(over)}."
        )
    if len(rows) > LARGE_PLAN_TASKS:
        warnings.append(
            f"This plan has {len(rows)} tasks, more than ARK has been tested with "
            f"({LARGE_PLAN_TASKS}). There is no limit (ADR-025), but a late failure costs more: "
            "check the order and the estimate."
        )
    lead = [r.task.tid for r in rows if r.decision.route is Route.LEAD]
    if lead:
        warnings.append(f"The lead builds {', '.join(lead)} from the first attempt.")
    parts += ["## Usage", "", f"Estimate {_points(low)} to {_points(high)} points.", ""]
    if calibrated is not None:
        # B8: what tasks routed the same way cost in this ARK's earlier runs.
        parts += [f"Building the tasks, from past runs: {calibrated.text()}.", ""]
    if models is not None:
        parts += [
            f"Models: lead `{models.lead}`, workers `{models.worker}`, light worker "
            f"`{models.light_worker}`. Change them on the project page; a change applies "
            "from the next session.",
            "",
        ]
    parts += [f"- {w}" for w in warnings] or ["- Within the limits."]
    return "\n".join(parts).rstrip() + "\n"


# ------------------------------------------------------------------ the session


def _append(
    deps: StageDeps, run_id: RunId, events: Sequence[Event], event: RunEvent | None
) -> None:
    record = deps.store.load_run(run_id)
    status = apply_run(record.status, event) if event is not None else None
    deps.store.append(
        events, StateChange(run_id=run_id, run=status, expected_version=record.version)
    )


def _round(events: Sequence[Event]) -> Sequence[Event]:
    """Events since the standing direction approval or the last accepted milestone."""
    starts = [
        i for i, e in enumerate(events) if e.kind in ("direction.approved", "milestone.accepted")
    ]
    return events[starts[-1] + 1 :] if starts else events


def _change_notes(events: Sequence[Event]) -> list[str]:
    return [
        str(e.payload.get("note") or "")
        for e in _round(events)
        if e.kind == "plan.changes_requested"
    ]


def _last_draft(events: Sequence[Event]) -> tuple[Mapping[str, object] | None, list[str]]:
    for e in reversed(_round(events)):
        if e.kind in ("plan.written", "plan.changes_requested"):
            return None, []
        if e.kind == "plan.failed" and e.payload.get("draft"):
            draft = as_object(json.loads(str(e.payload["draft"])))
            problems = json.loads(str(e.payload.get("draft_problems") or "[]"))
            return draft, [str(p) for p in problems]
    return None, []


def _last_written(events: Sequence[Event]) -> Event | None:
    return next((e for e in reversed(_round(events)) if e.kind == "plan.written"), None)


def run_plan(deps: StageDeps, run_id: RunId) -> DirectionOutcome:
    """FR-07: the plan session; on success the run waits at the plan gate."""
    current = deps.store.load_run(run_id).status.state
    if current is not RunState.PLANNING:
        raise IllegalTransition("run", current, RunEvent.PLAN_WRITTEN, "the run is not in planning")
    events = deps.store.load_events(run_id)
    direction = approved_direction(deps, events)
    if direction is None:
        raise IllegalTransition(
            "run", current, RunEvent.PLAN_WRITTEN, "no standing direction approval"
        )
    context = milestone_context(deps, run_id, events)
    rules = plan_rules(direction, milestone=context)
    draft, draft_problems = _last_draft(events)
    previous_written = _last_written(events)
    previous_raw = (
        str(previous_written.payload["plan"])
        if previous_written is not None and _change_notes(events)
        else ""
    )
    number = 1 + sum(1 for e in events if e.kind == "plan.started")
    task_id = TaskId(f"plan-{number}")
    record = Submissions(last=dict(draft) if draft is not None else None)

    tops = {m.package.split(".")[0] for m in direction.design.boundaries.modules}
    project = str(deps.store.load_run(run_id).project_id)
    eligible = build_eligible(deps.skill_library, project=project, stack=direction.language)

    def check(raw: Mapping[str, object]) -> Sequence[str]:
        checked = check_plan(raw, rules)
        problems = [*checked.problems, *stored_text_problems(raw)]
        if checked.plan is not None:
            if direction.language in ("go", "rust", "terraform") and checked.plan.packages:
                problems.append(
                    f"packages: the {direction.language} pack builds on the standard library "
                    "(for Terraform: the pack's pinned providers) for now; list none"
                )
            elif direction.language in ("go", "rust", "terraform"):
                pass  # the compiler (or `tofu validate`) checks these stubs
            elif direction.language != "typescript":  # Python stubs; tsc checks TypeScript's
                problems += stub_consistency_problems(checked.plan, tops, context.prior_names)
            else:
                # npm packages (B4b): a registry name and a semver range, nothing that
                # could fetch from elsewhere (a URL, a path, git or an alias).
                refused = check_requirements(
                    [requirement_line(p.name, p.version) for p in checked.plan.packages]
                )
                if refused:
                    problems.append(f"packages: {refused}")
            problems += skill_problems(checked.plan, direction, eligible)
        return problems

    submit = build_checked_submit(
        SUBMIT_PLAN, "Send the plan. ARK checks it and replies.", PLAN_SCHEMA, check, record
    )

    def build(skills_section: str) -> str:
        return plan_prompt(
            title=direction.title,
            spec=direction.spec_md,
            architecture=direction.architecture_md,
            pack_guidance=(
                f"Stack pack: {direction.language}. Source under `src/`; ARK writes "
                "tests and config."
            ),
            skills_section=skills_section,
            change_notes=_change_notes(events),
            previous_plan=json.dumps(draft, ensure_ascii=False) if draft else previous_raw,
            check_problems=draft_problems,
            milestone_note=_milestone_note(direction, context),
            build_skills=[(e.card.name, e.card.summary, e.required) for e in eligible],
            language=direction.language,
            kind=project_kind(events),
        )

    prompt, skill_tools, loads, _ = prepare_stage_skills(
        deps, run_id, task_id, direction.language, build, Stage.PLAN
    )
    _append(
        deps,
        run_id,
        [Event("plan.started", {"task_id": task_id, "continued": draft is not None})],
        None,
    )
    outcome = lead_session(
        deps,
        run_id,
        task_id=task_id,
        tools=(submit, *skill_tools),
        prompt=prompt,
        limit=PLAN_LIMIT,
        turns=PLAN_TURNS,
        kind=SessionKind.PLAN,
    )
    record_loads(deps, run_id, task_id, loads)
    if record.accepted is None:
        reason = why_none(outcome, record, session="the plan session", thing="plan")
        payload: dict[str, str | int | bool | None] = {
            "task_id": task_id,
            "reason": reason,
            "problems": "; ".join(record.rejected[-1])[:2000] if record.rejected else None,
        }
        if record.rejected and record.last is not None:
            payload["draft"] = json.dumps(record.last, ensure_ascii=False)
            payload["draft_problems"] = json.dumps(list(record.rejected[-1]), ensure_ascii=False)
        _append(deps, run_id, [Event("plan.failed", payload)], None)
        finished = outcome is not None and isinstance(outcome.result, Finished | Capped)
        return DirectionOutcome(StepResult.RETRY if finished else StepResult.STOPPED, reason)
    return _open_gate(
        deps,
        run_id,
        direction,
        rules,
        task_id,
        record.accepted,
        rejected=len(record.rejected),
        milestone=context,
    )


def _milestone_note(direction: ApprovedDirection, context: MilestoneContext) -> str:
    milestones = direction.spec.milestone_list()
    if len(milestones) == 1:
        return ""
    current = milestones[context.index]
    lines = [
        f"This plan is for milestone {context.index + 1} of {len(milestones)}: "
        f"{current.name}. Cover exactly these criteria: {', '.join(current.criteria)}.",
    ]
    if context.taken_ids:
        last = max(int(t[1:]) for t in context.taken_ids if t[1:].isdigit())
        lines.append(
            f"Earlier milestones are built and accepted. Number tasks from T{last + 1}. You may "
            "use their names below in `uses` without `depends_on`:"
        )
        lines += [f"- `{sig}`" for sig in context.prior_names.values()] or ["- (none recorded)"]
    return "\n".join(lines)


def _open_gate(
    deps: StageDeps,
    run_id: RunId,
    direction: ApprovedDirection,
    rules: PlanRules,
    task_id: TaskId,
    raw: Mapping[str, object],
    *,
    rejected: int = 0,
    milestone: MilestoneContext | None = None,
) -> DirectionOutcome:
    checked = check_plan(raw, rules)
    if not checked.ok or checked.plan is None:
        raise ValueError("the accepted plan no longer passes the check")
    plan = checked.plan
    rows = plan_rows(plan, direction)
    events = deps.store.load_events(run_id)
    chosen = settings_from(deps.store.project_settings(deps.store.load_run(run_id).project_id))
    run_limit, task_limit = chosen.run_limit, chosen.task_limit
    documents = {
        PLAN_DOC: render_plan(plan, rows, title=direction.title),
        LIMITS_DOC: limits_text(run_limit, task_limit),
        DIRECTION_DOC: f"Planned from the direction approval {direction.content_hash}.",
    }
    previous = _previous_documents(events)
    note = plan_gate_note(
        rows,
        run_limit=run_limit,
        task_limit=task_limit,
        previous=previous,
        documents=documents,
        models=deps.models,
        calibrated=estimate(
            [r.decision.route.value for r in rows], past_task_costs(deps.store, exclude=run_id)
        ),
    )
    covered = {**documents, GATE_NOTE: note}
    rendered = "\n\n".join(
        f"===== {name} =====\n\n{covered[name]}"
        for name in [GATE_NOTE, PLAN_DOC, LIMITS_DOC, DIRECTION_DOC]
    )
    approval_id = ApprovalId(f"appr-{uuid.uuid4().hex[:12]}")
    digest = content_hash(ApprovalKind.PLAN, covered)
    low, high = run_estimate(rows)
    deps.store.add_approval(
        approval_id,
        run_id,
        ApprovalKind.PLAN,
        f"Plan: {len(plan.tasks)} tasks, {_points(low)}-{_points(high)} points",
        rendered,
        digest,
    )
    written = Event(
        "plan.written",
        {
            "task_id": task_id,
            "plan": json.dumps(raw, ensure_ascii=False),
            "documents": json.dumps(documents, ensure_ascii=False),
            "gate_note": note,
            "direction_hash": direction.content_hash,
            **(milestone or MilestoneContext()).to_payload(),
            "tasks": len(plan.tasks),
            "rejected": rejected,
            "estimate_low": round(low),
            "estimate_high": round(high),
            "approval_id": approval_id,
            # The limits the user approves with the plan; the build uses these.
            "run_limit": run_limit,
            "task_limit": task_limit,
        },
    )
    _append(deps, run_id, [written], RunEvent.PLAN_WRITTEN)
    return DirectionOutcome(StepResult.WAITING, f"{len(plan.tasks)} tasks", approval_id)


def _documents_of(event: Event) -> dict[str, str]:
    docs = as_object(json.loads(str(event.payload["documents"])))
    return {k: str(v) for k, v in (docs or {}).items()}


def _covered(event: Event) -> dict[str, str]:
    return {**_documents_of(event), GATE_NOTE: str(event.payload.get("gate_note") or "")}


def _previous_documents(events: Sequence[Event]) -> tuple[str, Mapping[str, str]] | None:
    """Compare a new plan with the last approved one, else the last shown (FR-09)."""
    approved = {str(e.payload.get("approval_id")) for e in events if e.kind == "plan.approved"}
    shown = [e for e in events if e.kind == "plan.written"]
    for e in reversed(shown):
        if str(e.payload.get("approval_id")) in approved:
            return "the plan you approved", _documents_of(e)
    if shown:
        return "the plan you were last shown", _documents_of(shown[-1])
    return None


# ------------------------------------------------------------------ the plan gate


def _plan_approval(deps: StageDeps, run_id: RunId) -> ApprovalRecord | None:
    found = [a for a in deps.store.list_approvals(run_id) if a.kind is ApprovalKind.PLAN]
    return found[-1] if found else None


def settle_plan(deps: StageDeps, run_id: RunId) -> DirectionOutcome | None:
    """Apply the user's recorded decision at the plan gate once (FR-08, SEC-17)."""
    approval = _plan_approval(deps, run_id)
    if approval is None or approval.decision is None:
        return None
    if deps.store.load_run(run_id).status.state is not RunState.PLAN_GATE:
        return None
    events = deps.store.load_events(run_id)
    if any(
        e.kind == "plan.decided" and e.payload.get("approval_id") == approval.approval_id
        for e in events
    ):
        return None
    written = next(
        (
            e
            for e in reversed(events)
            if e.kind == "plan.written" and e.payload.get("approval_id") == approval.approval_id
        ),
        None,
    )
    if written is None:
        return None
    decided = Event(
        "plan.decided", {"approval_id": approval.approval_id, "decision": approval.decision.value}
    )
    if approval.decision is Decision.APPROVE:
        void = _void_reason(events, written, approval.content_hash)
        if void:
            change = Event("plan.changes_requested", {"note": f"ARK: {void}", "void": True})
            _append(deps, run_id, [decided, change], RunEvent.CHANGES_REQUESTED)
            return DirectionOutcome(StepResult.RETRY, void)
        approved = Event(
            "plan.approved",
            {
                "approval_id": approval.approval_id,
                "content_hash": approval.content_hash,
                "direction_hash": str(written.payload["direction_hash"]),
            },
        )
        _append(deps, run_id, [decided, approved], RunEvent.PLAN_APPROVED)
        return DirectionOutcome(StepResult.DONE, "plan approved")
    if approval.decision is Decision.REQUEST_CHANGES:
        change = Event("plan.changes_requested", {"note": approval.note})
        _append(deps, run_id, [decided, change], RunEvent.CHANGES_REQUESTED)
        return DirectionOutcome(StepResult.RETRY, "changes requested; the plan is written again")
    stopped = Event("run.stopped", {"reason": "the user stopped at the plan gate"})
    _append(deps, run_id, [decided, stopped], RunEvent.CANCEL)
    return DirectionOutcome(StepResult.CANCELLED, "the user stopped the project")


def _void_reason(events: Sequence[Event], written: Event, approved_hash: str) -> str:
    """Why an approval cannot stand for this plan, or "" (FR-09, SEC-17)."""
    if content_hash(ApprovalKind.PLAN, _covered(written)) != approved_hash:
        return "the plan changed after it was shown, so the approval does not cover it"
    direction = current_direction_hash(events)
    if direction is None or direction != str(written.payload["direction_hash"]):
        return "the spec or design changed after the plan was made; it is planned again"
    return ""


def plan_approval_valid(events: Sequence[Event]) -> bool:
    """True only while the latest plan approval still covers what will be built.

    The approved plan's stored content must still hash to the approved hash,
    and the direction approval it was planned from must still stand (a newer
    spec or design voids it). Every build step checks this first (SEC-17).
    """
    at = next(
        (i for i in range(len(events) - 1, -1, -1) if events[i].kind == "plan.approved"), None
    )
    if at is None:
        return False
    approved = events[at]
    after = events[at + 1 :]
    if any(e.kind in ("plan.written", "plan.changes_requested") for e in after):
        return False
    written = next(
        (
            e
            for e in events
            if e.kind == "plan.written"
            and e.payload.get("approval_id") == approved.payload.get("approval_id")
        ),
        None,
    )
    if written is None:
        return False
    return not _void_reason(events, written, str(approved.payload["content_hash"]))


def approved_limits(events: Sequence[Event]) -> tuple[int, int]:
    """(run, per-task) points limits of the plan the user approved; the defaults before one.

    The build uses the limits that were shown and approved with the plan
    (SEC-17), never a settings change made after the approval.
    """
    approved = next((e for e in reversed(events) if e.kind == "plan.approved"), None)
    written = next(
        (
            e
            for e in reversed(events)
            if approved is not None
            and e.kind == "plan.written"
            and e.payload.get("approval_id") == approved.payload.get("approval_id")
        ),
        None,
    )
    if written is None:
        return DEFAULT_RUN_LIMIT, DEFAULT_TASK_LIMIT
    run_limit, task_limit = written.payload.get("run_limit"), written.payload.get("task_limit")
    return (
        run_limit if isinstance(run_limit, int) else DEFAULT_RUN_LIMIT,
        task_limit if isinstance(task_limit, int) else DEFAULT_TASK_LIMIT,
    )


def relimit_plan_gate(deps: StageDeps, run_id: RunId) -> DirectionOutcome | None:
    """Show the waiting plan again with the project's new limits, without a model call.

    The open approval is closed as "changes requested" (its hash no longer
    covers what would be approved), and a new gate opens from the same stored
    plan with the new limits, so its note shows what changed. None when no
    plan waits at the gate.
    """
    record = deps.store.load_run(run_id)
    approval = _plan_approval(deps, run_id)
    if record.status.state is not RunState.PLAN_GATE or approval is None:
        return None
    if approval.decision is not None:
        return None
    events = deps.store.load_events(run_id)
    written = next(
        (
            e
            for e in reversed(events)
            if e.kind == "plan.written" and e.payload.get("approval_id") == approval.approval_id
        ),
        None,
    )
    direction = approved_direction(deps, events)
    if written is None or direction is None:
        return None
    deps.store.decide_approval(
        approval.approval_id,
        approval.content_hash,
        Decision.REQUEST_CHANGES,
        run_id=run_id,
        expected_version=record.version,
        note=LIMITS_CHANGED,
    )
    settle_plan(deps, run_id)  # PLAN_GATE -> PLANNING, as for any request for changes
    context = MilestoneContext.from_payload(written.payload)
    raw = as_object(json.loads(str(written.payload["plan"]))) or {}
    return _open_gate(
        deps,
        run_id,
        direction,
        plan_rules(direction, milestone=context),
        TaskId(str(written.payload.get("task_id", "plan-1"))),
        raw,
        rejected=int(str(written.payload.get("rejected", 0))),
        milestone=context,
    )


def approved_plan(deps: StageDeps, events: Sequence[Event]) -> Plan | None:
    """The plan the user approved, rebuilt from what was stored, or None if void."""
    if not plan_approval_valid(events):
        return None
    approved = next(e for e in reversed(events) if e.kind == "plan.approved")
    written = next(
        e
        for e in events
        if e.kind == "plan.written"
        and e.payload.get("approval_id") == approved.payload.get("approval_id")
    )
    direction = approved_direction(deps, events)
    if direction is None:
        return None
    return _rebuild(direction, written)


def _rebuild(direction: ApprovedDirection, written: Event) -> Plan:
    context = MilestoneContext.from_payload(written.payload)
    checked: PlanCheck = check_plan(
        as_object(json.loads(str(written.payload["plan"]))) or {},
        plan_rules(direction, milestone=context),
    )
    if not checked.ok or checked.plan is None:
        raise ValueError("the approved plan no longer passes the check")
    return checked.plan


def milestone_plans(deps: StageDeps, events: Sequence[Event]) -> list[Plan]:
    """Every milestone's approved plan under the standing direction, in build order (B2)."""
    direction = approved_direction(deps, events)
    if direction is None or not plan_approval_valid(events):
        return []
    base = project_base(events) + 1
    round_events = events[base:]
    approved = {
        str(e.payload.get("approval_id")) for e in round_events if e.kind == "plan.approved"
    }
    by_milestone: dict[int, int] = {}
    for i, e in enumerate(round_events, start=base):
        if e.kind == "plan.written" and str(e.payload.get("approval_id")) in approved:
            by_milestone[MilestoneContext.from_payload(e.payload).index] = i
    plans: list[Plan] = []
    for index in sorted(by_milestone):
        at = by_milestone[index]
        # Each plan is checked against the direction it was planned under: a reopened
        # project's earlier milestones were approved before its new design (B6).
        planned_under = approved_direction(deps, events[:at]) or direction
        plans.append(_rebuild(planned_under, events[at]))
    return plans


__all__ = [
    "DEFAULT_RUN_LIMIT",
    "DEFAULT_TASK_LIMIT",
    "LIMITS_DOC",
    "PLAN_DOC",
    "MilestoneContext",
    "TaskRow",
    "approved_limits",
    "approved_plan",
    "limits_text",
    "milestone_context",
    "milestone_index",
    "milestone_plans",
    "plan_approval_valid",
    "plan_gate_note",
    "plan_rows",
    "plan_rules",
    "python_module_of",
    "python_stub_reader",
    "relimit_plan_gate",
    "render_plan",
    "routing_facts",
    "run_estimate",
    "run_plan",
    "settle_plan",
    "stub_consistency_problems",
    "task_estimate",
]
