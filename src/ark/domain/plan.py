"""The build plan: tasks, dependencies, interfaces and write-sets (S4.4).

PRD FR-07, FR-10, FR-53; ADR-019 (interface ledger, write-sets); ADR-020
(routing). Pure functions.

The lead proposes the plan; ARK's code checks it and decides everything that
can be decided without judgment:

- ids, dependencies and the build order (a stable topological order; a cycle
  is rejected and named);
- every spec criterion is covered by at least one task, and only real ones;
- every name a task *uses* is *provided* by a task it depends on;
- provided names come from Python stubs that ARK reads itself (`StubReader`),
  so the declared and the verified signatures have one format;
- write-sets are safe relative paths, never protected or acceptance-test
  files, and every source file belongs to a design module;
- packages are the approved design's, with versions;
- no limit on the number of tasks (ADR-025); the gate warns above
  `LARGE_PLAN_TASKS`, the size ARK has been tested with.

Language details (which paths are source files, how stubs are read, which
files are protected) are passed in, so this module stays language-neutral.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum

from .design import BoundaryRules, ModuleRule
from .intake import as_list, as_object, text_problem
from .skills import SkillPick

#: Plans above this size have not been tested; the gate says so (ADR-025). Not a limit.
LARGE_PLAN_TASKS = 15
MAX_WRITE_SET = 20
MAX_TITLE = 120
MAX_GOAL = 800
MAX_REASON = 300
MAX_INSTRUCTIONS = 4_000
MAX_STUB = 4_000
MAX_NOTES = 1_500
#: Acceptance tests are written here by the test session and protected (FR-11).
ACCEPTANCE_DIR = "tests/acceptance"
_TASK_ID = re.compile(r"^T\d{1,3}$")
_CRITERION_ID = re.compile(r"^C\d+$")
_QUALNAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)+$")
_VERSION = re.compile(r"^(==|>=|~=)?\s*\d+(\.\d+)*([a-z]+\d*)?(\s*,\s*<\s*\d+(\.\d+)*)?$")
_UNSAFE_PATH = re.compile(r"[*?\[\]<>|\"\x00-\x1f]")


class Mark(StrEnum):
    """The lead's mark on a task (FR-53); the user can change it."""

    ROUTINE = "routine"
    HARD = "hard"


@dataclass(frozen=True)
class Provided:
    """One public name a task must create, in the ledger's canonical form."""

    file: str
    qualname: str
    signature: str


@dataclass(frozen=True)
class PlanTask:
    tid: str
    title: str
    goal: str
    criteria: tuple[str, ...]
    depends_on: tuple[str, ...]
    write_set: tuple[str, ...]
    provides: tuple[Provided, ...]
    #: The stub text per file, kept so ARK can generate placeholders for tests.
    stubs: Mapping[str, str]
    uses: tuple[str, ...]
    mark: Mark
    mark_reason: str
    refactor: bool
    instructions: str
    #: B3: the lead's ranked skill picks for the worker; the app checks them (ADR-022).
    skills: tuple[SkillPick, ...] = ()
    #: B4: the project's language, which names the acceptance test file.
    language: str = "python"

    @property
    def test_file(self) -> str:
        return acceptance_test_file(self.tid, self.language)


@dataclass(frozen=True)
class PlannedPackage:
    name: str
    version: str
    purpose: str


@dataclass(frozen=True)
class Plan:
    #: In build order: every task comes after the tasks it depends on.
    tasks: tuple[PlanTask, ...]
    packages: tuple[PlannedPackage, ...] = ()
    notes: str = ""
    #: Console commands the project installs: name -> "pkg.module:function" (B2).
    scripts: Mapping[str, str] = field(default_factory=dict[str, str])

    def task(self, tid: str) -> PlanTask:
        return next(t for t in self.tasks if t.tid == tid)

    def provider_of(self, qualname: str) -> PlanTask | None:
        return next(
            (t for t in self.tasks if any(p.qualname == qualname for p in t.provides)), None
        )


@dataclass(frozen=True)
class PlanCheck:
    plan: Plan | None
    problems: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return self.plan is not None and not self.problems


#: (path, stub text) -> (provided names, error). The error is "" when the stub reads.
StubReader = Callable[[str, str], tuple[tuple[Provided, ...], str]]
#: A path's dotted module name, or None when it is not a source file.
ModuleOf = Callable[[str], str | None]
#: Why a path may not be written by a task, or "".
Protected = Callable[[str], str]


@dataclass(frozen=True)
class PlanRules:
    """What the plan is checked against: the approved spec and design, and the pack."""

    criteria: tuple[str, ...]
    read_stubs: StubReader
    module_of: ModuleOf
    protected: Protected = field(default=lambda _path: "")
    boundaries: BoundaryRules | None = None
    #: The approved design's third-party packages (name -> version it gave, may be "").
    design_packages: Mapping[str, str] = field(default_factory=dict[str, str])
    #: B2: names earlier milestones built (qualified name -> verified signature); usable
    #: without depends_on, since their tasks are done.
    prior_names: Mapping[str, str] = field(default_factory=dict[str, str])
    #: B2: task ids earlier milestones used; a later plan continues the numbering.
    taken_ids: frozenset[str] = frozenset()
    #: B4: the project's language (the pack's), for the acceptance test file names.
    language: str = "python"


def acceptance_test_file(tid: str, language: str = "python") -> str:
    """The task's protected acceptance test file: Python, TypeScript (B4) or Go (B9a)."""
    if language == "typescript":
        return f"{ACCEPTANCE_DIR}/{tid.lower()}.test.ts"
    if language == "go":
        # One package, `acceptance`, for every task's tests: each file is `t<N>_test.go`.
        return f"{ACCEPTANCE_DIR}/{tid.lower()}_test.go"
    if language == "rust":
        # Cargo finds integration tests in `tests/*.rs` only, one target per file (B9b).
        return f"tests/acceptance_{tid.lower()}.rs"
    if language == "terraform":
        # `tofu test` reads `tests/*.tftest.hcl` (B9d).
        return f"tests/{tid.lower()}.tftest.hcl"
    return f"{ACCEPTANCE_DIR}/test_{tid.lower()}.py"


def normalize_path(path: str) -> str:
    return path.strip().replace("\\", "/")


def path_problem(path: str) -> str:
    """Why `path` is not a safe project-relative file path, or ""."""
    if not path:
        return "is empty"
    if path.startswith("/") or re.match(r"^[A-Za-z]:", path):
        return "must be relative to the project"
    parts = path.split("/")
    if any(p in ("", ".", "..") for p in parts):
        return "must not contain empty, '.' or '..' parts"
    if _UNSAFE_PATH.search(path):
        return "must be one file, without wildcards or special characters"
    if path.startswith(".git/") or path == ".git":
        return "is inside .git"
    return ""


def _package_key(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name.strip().lower())


def check_plan(raw: Mapping[str, object], rules: PlanRules) -> PlanCheck:
    """Check a submitted plan; `plan` is None when it cannot be used at all."""
    problems: list[str] = []
    items = as_list(raw.get("tasks"))
    if not items:
        return PlanCheck(None, ("tasks is missing or empty",))
    tasks: list[PlanTask] = []
    seen: set[str] = set()
    for index, item in enumerate(items, start=1):
        entry = as_object(item)
        if entry is None:
            problems.append(f"task {index} must be an object")
            continue
        task = _task(entry, index, rules, problems)
        if task is None:
            continue
        if task.tid in seen:
            problems.append(f"{task.tid}: the id is used twice")
            continue
        if task.tid in rules.taken_ids:
            problems.append(
                f"{task.tid} is used by an earlier milestone; continue the numbering after it"
            )
            continue
        seen.add(task.tid)
        tasks.append(task)

    _check_dependencies(tasks, problems)
    order = _build_order(tasks)
    if order is None:
        cycle = _find_cycle(tasks)
        problems.append("the dependencies form a cycle: " + " -> ".join(cycle))
        ordered = tasks
    else:
        ordered = [next(t for t in tasks if t.tid == tid) for tid in order]

    covered = {c for t in tasks for c in t.criteria}
    missing = [c for c in rules.criteria if c not in covered]
    if missing:
        problems.append(
            "no task covers " + ", ".join(missing) + "; every criterion needs at least one task"
        )
    _check_interfaces(tasks, rules, problems)
    packages = _packages(raw.get("packages"), rules, problems)
    notes = ""
    if raw.get("notes") not in (None, ""):
        why = text_problem(raw.get("notes"), MAX_NOTES)
        if why:
            problems.append(f"notes {why}")
        else:
            notes = str(raw.get("notes")).strip()

    scripts = _scripts(raw.get("scripts"), tasks, rules, problems)
    if not tasks:
        return PlanCheck(None, tuple(problems) or ("no task could be read",))
    return PlanCheck(Plan(tuple(ordered), packages, notes, scripts), tuple(problems))


_SCRIPT_NAME = re.compile(r"^[a-z][a-z0-9-]{0,40}$")
_SCRIPT_TARGET = re.compile(
    r"^([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*):([A-Za-z_]\w*)$"
)


def _scripts(
    value: object, tasks: Sequence[PlanTask], rules: PlanRules, problems: list[str]
) -> dict[str, str]:
    """Console commands: each must point at a function a task (or an earlier milestone) provides."""
    entry = as_object(value) if value is not None else {}
    if entry is None:
        problems.append("scripts must be an object: command name -> 'pkg.module:function'")
        return {}
    provided = {p.qualname for t in tasks for p in t.provides} | set(rules.prior_names)
    out: dict[str, str] = {}
    for name, target in entry.items():
        if not _SCRIPT_NAME.match(name):
            problems.append(f"script {name!r}: use lowercase letters, digits and dashes")
            continue
        match = _SCRIPT_TARGET.match(str(target)) if isinstance(target, str) else None
        if match is None:
            problems.append(f"script {name}: the target must look like 'pkg.module:function'")
            continue
        if f"{match.group(1)}.{match.group(2)}" not in provided:
            problems.append(
                f"script {name}: {match.group(1)}.{match.group(2)} is not a function any "
                "task provides"
            )
            continue
        out[name] = str(target)
    return out


def _text_field(
    entry: Mapping[str, object], key: str, label: str, limit: int, problems: list[str]
) -> str:
    value = entry.get(key)
    why = text_problem(value, limit)
    if why:
        problems.append(f"{label} {key} {why}")
        return ""
    return str(value).strip()


def _strings(value: object) -> tuple[str, ...]:
    return tuple(s.strip() for s in as_list(value) or [] if isinstance(s, str) and s.strip())


def _skill_picks(tid: str, value: object, problems: list[str]) -> tuple[SkillPick, ...]:
    if value is None:
        return ()
    items = as_list(value)
    if items is None:
        problems.append(f"{tid} skills must be a list of {{name, reason}}")
        return ()
    picks: list[SkillPick] = []
    for item in items:
        entry = as_object(item)
        name = entry.get("name") if entry is not None else None
        reason = entry.get("reason") if entry is not None else None
        if not isinstance(name, str) or not name.strip() or not isinstance(reason, str):
            problems.append(f"{tid} skills: each pick needs a name and a reason")
            continue
        picks.append(SkillPick(name.strip(), " ".join(reason.split())[:MAX_REASON]))
    return tuple(picks)


def _task(
    entry: Mapping[str, object], index: int, rules: PlanRules, problems: list[str]
) -> PlanTask | None:
    tid = entry.get("id")
    if not isinstance(tid, str) or not _TASK_ID.match(tid.strip()):
        problems.append(f"task {index}: id must look like T1 (T, then up to three digits)")
        return None
    tid = tid.strip()
    title = _text_field(entry, "title", tid, MAX_TITLE, problems)
    goal = _text_field(entry, "goal", tid, MAX_GOAL, problems)
    instructions = _text_field(entry, "instructions", tid, MAX_INSTRUCTIONS, problems)
    mark_reason = _text_field(entry, "mark_reason", tid, MAX_REASON, problems)

    mark_value = entry.get("mark")
    mark = Mark.ROUTINE
    if mark_value not in (Mark.ROUTINE.value, Mark.HARD.value):
        problems.append(f"{tid} mark must be 'routine' or 'hard'")
    else:
        mark = Mark(str(mark_value))
    refactor = entry.get("refactor", False)
    if not isinstance(refactor, bool):
        problems.append(f"{tid} refactor must be true or false")
        refactor = False

    criteria = _strings(entry.get("criteria"))
    if not criteria:
        problems.append(f"{tid} criteria is empty; name the criteria this task satisfies")
    unknown = [c for c in criteria if not _CRITERION_ID.match(c) or c not in rules.criteria]
    if unknown:
        problems.append(
            f"{tid} names criteria outside this plan (not in the spec, or in another "
            f"milestone): {', '.join(unknown)}"
        )

    depends_on = _strings(entry.get("depends_on"))
    if tid in depends_on:
        problems.append(f"{tid} depends on itself")
        depends_on = tuple(d for d in depends_on if d != tid)

    write_set = _write_set(tid, entry.get("write_set"), rules, problems)
    provides, stubs = _provides(tid, entry.get("provides"), write_set, rules, problems)
    markers = [p for p in write_set if p.endswith("__init__.py") and p not in stubs]
    if markers:
        problems.append(
            f"{tid} write_set: {', '.join(markers)}: ARK's scaffold creates every package's "
            "__init__.py; list one only if this task provides names in it"
        )
    skills = _skill_picks(tid, entry.get("skills"), problems)
    uses = _strings(entry.get("uses"))
    bad_uses = [u for u in uses if not _QUALNAME.match(u)]
    if bad_uses:
        problems.append(
            f"{tid} uses must be dotted names like pkg.module.name: {', '.join(bad_uses)}"
        )
    return PlanTask(
        tid=tid,
        title=title,
        goal=goal,
        criteria=tuple(dict.fromkeys(criteria)),
        depends_on=tuple(dict.fromkeys(depends_on)),
        write_set=write_set,
        provides=provides,
        stubs=stubs,
        uses=tuple(dict.fromkeys(u for u in uses if _QUALNAME.match(u))),
        mark=mark,
        mark_reason=mark_reason,
        refactor=refactor,
        instructions=instructions,
        skills=skills,
        language=rules.language,
    )


def _write_set(tid: str, value: object, rules: PlanRules, problems: list[str]) -> tuple[str, ...]:
    paths = [normalize_path(p) for p in _strings(value)]
    if not paths:
        problems.append(f"{tid} write_set is empty; list every file the task may create or change")
        return ()
    if len(paths) > MAX_WRITE_SET:
        problems.append(f"{tid} write_set has {len(paths)} files; at most {MAX_WRITE_SET}")
    kept: list[str] = []
    for path in dict.fromkeys(paths):
        why = path_problem(path)
        if not why and (path == ACCEPTANCE_DIR or path.startswith(ACCEPTANCE_DIR + "/")):
            why = "is an acceptance-test path; ARK's test session writes those"
        if not why:
            why = rules.protected(path)
        if why:
            problems.append(f"{tid} write_set: {path} {why}")
            continue
        module = rules.module_of(path)
        if (
            module is not None
            and rules.boundaries is not None
            and not path.endswith("__init__.py")
            and rules.boundaries.owner(module) is None
        ):
            owned = ", ".join(m.package for m in rules.boundaries.modules)
            problems.append(
                f"{tid} write_set: {path} ({module}) is in no design module; "
                f"the approved modules are {owned}"
            )
        kept.append(path)
    return tuple(kept)


def _provides(
    tid: str,
    value: object,
    write_set: Sequence[str],
    rules: PlanRules,
    problems: list[str],
) -> tuple[tuple[Provided, ...], dict[str, str]]:
    provided: list[Provided] = []
    stubs: dict[str, str] = {}
    for n, item in enumerate(as_list(value) or [], start=1):
        entry = as_object(item)
        if entry is None:
            problems.append(f"{tid} provides {n} must be an object with file and stub")
            continue
        file_value = entry.get("file")
        if not isinstance(file_value, str) or not file_value.strip():
            problems.append(f"{tid} provides {n}: file is missing")
            continue
        path = normalize_path(file_value)
        why = text_problem(entry.get("stub"), MAX_STUB)
        if why:
            problems.append(f"{tid} provides {path}: stub {why}")
            continue
        if path not in write_set:
            problems.append(f"{tid} provides {path}, which is not in its write_set")
            continue
        if rules.module_of(path) is None:
            problems.append(f"{tid} provides {path}, which is not a source file")
            continue
        if path in stubs:
            problems.append(f"{tid} provides {path} twice; put all its names in one stub")
            continue
        names, error = rules.read_stubs(path, str(entry.get("stub")))
        if error:
            problems.append(f"{tid} provides {path}: {error}")
            continue
        if not names:
            problems.append(f"{tid} provides {path}: the stub declares no public names")
            continue
        stubs[path] = str(entry.get("stub"))
        provided += names
    return tuple(provided), stubs


def _check_dependencies(tasks: Sequence[PlanTask], problems: list[str]) -> None:
    ids = {t.tid for t in tasks}
    for t in tasks:
        unknown = [d for d in t.depends_on if d not in ids]
        if unknown:
            problems.append(f"{t.tid} depends on unknown tasks: {', '.join(unknown)}")


def _build_order(tasks: Sequence[PlanTask]) -> list[str] | None:
    """A stable topological order (listed order breaks ties); None if there is a cycle."""
    ids = [t.tid for t in tasks]
    deps = {t.tid: [d for d in t.depends_on if d in ids] for t in tasks}
    done: list[str] = []
    placed: set[str] = set()
    while len(done) < len(ids):
        ready = next(
            (i for i in ids if i not in placed and all(d in placed for d in deps[i])), None
        )
        if ready is None:
            return None
        done.append(ready)
        placed.add(ready)
    return done


def _find_cycle(tasks: Sequence[PlanTask]) -> list[str]:
    ids = {t.tid for t in tasks}
    deps = {t.tid: [d for d in t.depends_on if d in ids] for t in tasks}
    state: dict[str, int] = {}  # 1 visiting, 2 done
    stack: list[str] = []

    def visit(node: str) -> list[str] | None:
        state[node] = 1
        stack.append(node)
        for nxt in deps[node]:
            if state.get(nxt) == 1:
                return [*stack[stack.index(nxt) :], nxt]
            if state.get(nxt) is None:
                found = visit(nxt)
                if found:
                    return found
        stack.pop()
        state[node] = 2
        return None

    for t in tasks:
        if state.get(t.tid) is None:
            found = visit(t.tid)
            if found:
                return found
    return []


def ancestors(tasks: Sequence[PlanTask], tid: str) -> set[str]:
    """Every task `tid` depends on, directly or not."""
    deps = {t.tid: t.depends_on for t in tasks}
    out: set[str] = set()
    todo = list(deps.get(tid, ()))
    while todo:
        cur = todo.pop()
        if cur in out or cur not in deps:
            continue
        out.add(cur)
        todo += deps[cur]
    return out


def _owners(rules: PlanRules, task: PlanTask) -> list[ModuleRule]:
    if rules.boundaries is None:
        return []
    found: list[ModuleRule] = []
    for path in task.write_set:
        module = rules.module_of(path)
        owner = rules.boundaries.owner(module) if module else None
        if owner is not None and owner not in found:
            found.append(owner)
    return found


def _check_interfaces(tasks: Sequence[PlanTask], rules: PlanRules, problems: list[str]) -> None:
    providers: dict[str, str] = {}
    for t in tasks:
        for p in t.provides:
            if p.qualname in providers and providers[p.qualname] != t.tid:
                problems.append(
                    f"{p.qualname} is provided by both {providers[p.qualname]} and {t.tid}; "
                    "one task provides each name"
                )
            providers.setdefault(p.qualname, t.tid)
    for t in tasks:
        before = ancestors(tasks, t.tid)
        owners = _owners(rules, t)
        for name in t.uses:
            source = providers.get(name)
            if source is None and name in rules.prior_names:
                continue  # built by an earlier milestone (B2)
            if source is None:
                problems.append(
                    f"{t.tid} uses {name}, which no task provides; "
                    "uses lists only names earlier tasks provide"
                )
                continue
            if source == t.tid:
                problems.append(f"{t.tid} uses {name}, which it provides itself; drop it from uses")
                continue
            if source not in before:
                problems.append(f"{t.tid} uses {name} from {source}; add {source} to depends_on")
                continue
            if rules.boundaries is None or not owners:
                continue
            target = rules.boundaries.owner(name.rsplit(".", 1)[0])
            if target is None or target in owners:
                continue
            if not any(target.name in o.may_import for o in owners):
                names = ", ".join(o.name for o in owners)
                problems.append(
                    f"{t.tid} uses {name} from module {target.name}, which {names} may not "
                    "import under the approved design"
                )


def _packages(value: object, rules: PlanRules, problems: list[str]) -> tuple[PlannedPackage, ...]:
    approved = {_package_key(n): n for n in rules.design_packages}
    out: list[PlannedPackage] = []
    for n, item in enumerate(as_list(value) or [], start=1):
        entry = as_object(item)
        if entry is None:
            problems.append(f"package {n} must be an object with name, version and purpose")
            continue
        name = entry.get("name")
        if not isinstance(name, str) or not name.strip():
            problems.append(f"package {n}: name is missing")
            continue
        name = name.strip()
        version = entry.get("version")
        if not isinstance(version, str) or not _VERSION.match(version.strip()):
            problems.append(f"package {name}: version must be like ==2.14.0, >=2.14 or >=2.14,<3")
            continue
        purpose = entry.get("purpose")
        why = text_problem(purpose, MAX_REASON)
        if why:
            problems.append(f"package {name}: purpose {why}")
            continue
        if _package_key(name) not in approved:
            listed = ", ".join(sorted(rules.design_packages)) or "none"
            problems.append(
                f"package {name} is not in the approved design (it chose: {listed}); "
                "a new package needs the direction gate again"
            )
            continue
        out.append(PlannedPackage(name, version.strip(), str(purpose).strip()))
    return tuple(out)


def owned_criteria(plan: Plan, tid: str) -> tuple[str, ...]:
    """The criteria task `tid` is tested and verified for.

    When several tasks contribute to a criterion, only the last of them in
    build order owns it: an earlier task cannot pass a test that needs a later
    task's files (the kvstore trial: `__init__.py` was another task's).
    """
    order = [t.tid for t in plan.tasks]
    position = order.index(tid)
    later = {c for t in plan.tasks[position + 1 :] for c in t.criteria}
    return tuple(c for c in plan.task(tid).criteria if c not in later)


def guarded_provides(plan: Plan, tid: str) -> tuple[Provided, ...]:
    """The names task `tid` must leave exactly as declared (ADR-019 §2).

    Its own provides, plus every name an earlier task provides in a file this
    task may change. Verifying all of them on each attempt is what stops a
    later task from changing an interface silently. A plan cannot change an
    earlier interface on purpose: one task provides each name.
    """
    task = plan.task(tid)
    order = [t.tid for t in plan.tasks]
    earlier = plan.tasks[: order.index(tid)]
    files = set(task.write_set)
    inherited = [p for t in earlier for p in t.provides if p.file in files]
    return (*task.provides, *inherited)


__all__ = [
    "ACCEPTANCE_DIR",
    "LARGE_PLAN_TASKS",
    "Mark",
    "ModuleOf",
    "Plan",
    "PlanCheck",
    "PlanRules",
    "PlanTask",
    "PlannedPackage",
    "Protected",
    "Provided",
    "StubReader",
    "acceptance_test_file",
    "ancestors",
    "check_plan",
    "guarded_provides",
    "normalize_path",
    "owned_criteria",
    "path_problem",
]
