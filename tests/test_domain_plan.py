"""The plan check (S4.4): cycles, coverage, interfaces, write-sets, packages."""

from __future__ import annotations

from typing import Any

import pytest

from ark.domain.design import BoundaryRules, ModuleRule
from ark.domain.plan import (
    LARGE_PLAN_TASKS,
    Mark,
    PlanRules,
    Provided,
    acceptance_test_file,
    check_plan,
    guarded_provides,
    path_problem,
)
from ark.verify.ledger import extract_module_signatures


def module_of(path: str) -> str | None:
    if not (path.startswith("src/") and path.endswith(".py")):
        return None
    parts = path[4:-3].split("/")
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def read_stubs(path: str, stub: str) -> tuple[tuple[Provided, ...], str]:
    module = module_of(path) or ""
    try:
        symbols = extract_module_signatures(module, stub)
    except SyntaxError as exc:
        return (), f"the stub is not valid Python: {exc.msg}"
    return tuple(Provided(path, s.qualname, s.signature) for s in symbols), ""


BOUNDARIES = BoundaryRules(
    (
        ModuleRule("core", "app.core", "logic"),
        ModuleRule("cli", "app.cli", "arguments", ("core",)),
    )
)


def rules(**changes: Any) -> PlanRules:
    base: dict[str, Any] = {
        "criteria": ("C1", "C2"),
        "read_stubs": read_stubs,
        "module_of": module_of,
        "boundaries": BOUNDARIES,
        "design_packages": {"PyJWT": ">=2.14"},
    }
    base.update(changes)
    return PlanRules(**base)


def task(tid: str, **changes: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "id": tid,
        "title": f"task {tid}",
        "goal": "do the thing",
        "criteria": ["C1"],
        "depends_on": [],
        "write_set": ["src/app/core.py"],
        "provides": [{"file": "src/app/core.py", "stub": "def load(path: str) -> int: ..."}],
        "uses": [],
        "mark": "routine",
        "mark_reason": "small and exact",
        "refactor": False,
        "instructions": "Write load().",
    }
    base.update(changes)
    return base


def two_tasks() -> list[dict[str, Any]]:
    return [
        task("T1"),
        task(
            "T2",
            criteria=["C2"],
            depends_on=["T1"],
            write_set=["src/app/cli.py"],
            provides=[{"file": "src/app/cli.py", "stub": "def main(argv: list[str]) -> int: ..."}],
            uses=["app.core.load"],
        ),
    ]


def test_a_good_plan_passes_with_canonical_signatures() -> None:
    result = check_plan({"tasks": two_tasks()}, rules())
    assert result.ok, result.problems
    assert result.plan is not None
    t1 = result.plan.task("T1")
    assert t1.provides == (
        Provided("src/app/core.py", "app.core.load", "app.core.load(path: str) -> int"),
    )
    assert t1.mark is Mark.ROUTINE
    assert t1.test_file == acceptance_test_file("T1") == "tests/acceptance/test_t1.py"


def test_the_build_order_follows_dependencies_not_the_listed_order() -> None:
    first, second = two_tasks()
    result = check_plan({"tasks": [second, first]}, rules())
    assert result.ok, result.problems
    assert result.plan is not None
    assert [t.tid for t in result.plan.tasks] == ["T1", "T2"]


def test_a_cycle_is_rejected_and_named() -> None:
    first, second = two_tasks()
    first["depends_on"] = ["T2"]
    result = check_plan({"tasks": [first, second]}, rules())
    assert any("cycle: T1 -> T2 -> T1" in p for p in result.problems), result.problems


def test_an_uncovered_criterion_is_rejected() -> None:
    result = check_plan({"tasks": [task("T1")]}, rules())
    assert "no task covers C2; every criterion needs at least one task" in result.problems


def test_an_unknown_criterion_is_rejected() -> None:
    first, second = two_tasks()
    first["criteria"] = ["C1", "C9"]
    result = check_plan({"tasks": [first, second]}, rules())
    assert (
        "T1 names criteria outside this plan (not in the spec, or in another milestone): C9"
        in result.problems
    )


def test_a_use_needs_the_provider_as_a_dependency() -> None:
    first, second = two_tasks()
    second["depends_on"] = []
    result = check_plan({"tasks": [first, second]}, rules())
    assert "T2 uses app.core.load from T1; add T1 to depends_on" in result.problems


def test_a_use_that_no_task_provides_is_rejected() -> None:
    first, second = two_tasks()
    second["uses"] = ["app.core.save"]
    result = check_plan({"tasks": [first, second]}, rules())
    assert any(
        p.startswith("T2 uses app.core.save, which no task provides") for p in result.problems
    )


def test_a_use_across_a_forbidden_boundary_is_rejected() -> None:
    core_uses_cli = [
        task(
            "T1",
            criteria=["C2"],
            write_set=["src/app/cli.py"],
            provides=[{"file": "src/app/cli.py", "stub": "def main() -> int: ..."}],
        ),
        task("T2", depends_on=["T1"], uses=["app.cli.main"]),
    ]
    result = check_plan({"tasks": core_uses_cli}, rules())
    assert any("may not import under the approved design" in p for p in result.problems), (
        result.problems
    )


def test_a_provided_file_must_be_in_the_write_set() -> None:
    first, second = two_tasks()
    first["write_set"] = ["src/app/__init__.py"]
    result = check_plan({"tasks": [first, second]}, rules())
    assert "T1 provides src/app/core.py, which is not in its write_set" in result.problems


def test_a_stub_that_is_not_python_is_rejected() -> None:
    first, second = two_tasks()
    first["provides"] = [{"file": "src/app/core.py", "stub": "def load(:"}]
    result = check_plan({"tasks": [first, second]}, rules())
    assert any(
        p.startswith("T1 provides src/app/core.py: the stub is not valid Python")
        for p in result.problems
    )


@pytest.mark.parametrize(
    ("path", "fragment"),
    [
        ("../escape.py", "'..' parts"),
        ("/etc/passwd", "relative to the project"),
        ("C:/x.py", "relative to the project"),
        ("src/*.py", "wildcards"),
        ("tests/acceptance/test_t1.py", "acceptance-test path"),
        ("src/app/other.py", "is in no design module"),
    ],
)
def test_unsafe_or_out_of_design_write_set_paths_are_rejected(path: str, fragment: str) -> None:
    first, second = two_tasks()
    first["write_set"] = ["src/app/core.py", path]
    result = check_plan({"tasks": [first, second]}, rules())
    assert any(path in p and fragment in p for p in result.problems), result.problems


def test_a_protected_path_is_rejected_with_the_packs_reason() -> None:
    first, second = two_tasks()
    first["write_set"] = ["src/app/core.py", "pyproject.toml"]

    def protected(path: str) -> str:
        return "is protected by the pack" if path == "pyproject.toml" else ""

    result = check_plan({"tasks": [first, second]}, rules(protected=protected))
    assert "T1 write_set: pyproject.toml is protected by the pack" in result.problems


def test_there_is_no_limit_on_the_number_of_tasks() -> None:
    many = [
        task(f"T{i}", criteria=["C1", "C2"], provides=[]) for i in range(1, 3 * LARGE_PLAN_TASKS)
    ]
    result = check_plan({"tasks": many}, rules())
    assert result.ok, result.problems
    assert result.plan is not None and len(result.plan.tasks) == 3 * LARGE_PLAN_TASKS - 1


def test_duplicate_ids_and_unknown_dependencies_are_rejected() -> None:
    first, second = two_tasks()
    dup = task("T1", provides=[])
    second["depends_on"] = ["T1", "T7"]
    result = check_plan({"tasks": [first, dup, second]}, rules())
    assert "T1: the id is used twice" in result.problems
    assert "T2 depends on unknown tasks: T7" in result.problems


def test_one_name_has_one_provider() -> None:
    first, second = two_tasks()
    second["provides"] = [{"file": "src/app/core.py", "stub": "def load(path: str) -> int: ..."}]
    second["write_set"] = ["src/app/core.py"]
    result = check_plan({"tasks": [first, second]}, rules())
    assert any("provided by both T1 and T2" in p for p in result.problems)


def test_packages_must_be_the_designs_with_a_version() -> None:
    packages = [
        {"name": "pyjwt", "version": ">=2.14,<3", "purpose": "JWT verification"},
        {"name": "requests", "version": "2.32", "purpose": "HTTP"},
        {"name": "PyJWT", "version": "latest", "purpose": "again"},
    ]
    result = check_plan({"tasks": two_tasks(), "packages": packages}, rules())
    assert result.plan is not None
    assert [p.name for p in result.plan.packages] == ["pyjwt"]
    assert any(
        p.startswith("package requests is not in the approved design") for p in result.problems
    )
    assert any(p.startswith("package PyJWT: version must be like") for p in result.problems)


def test_marks_need_a_known_value_and_a_reason() -> None:
    first, second = two_tasks()
    first["mark"] = "easy"
    first["mark_reason"] = ""
    result = check_plan({"tasks": [first, second]}, rules())
    assert "T1 mark must be 'routine' or 'hard'" in result.problems
    assert "T1 mark_reason is empty" in result.problems


def test_overlong_instructions_say_how_long() -> None:
    first, second = two_tasks()
    first["instructions"] = "x" * 4_100
    result = check_plan({"tasks": [first, second]}, rules())
    assert "T1 instructions is 4100 characters; shorten it to at most 4000" in result.problems


def test_a_later_task_editing_an_earlier_file_must_keep_its_names() -> None:
    tasks = [
        *two_tasks(),
        task("T3", criteria=["C1"], depends_on=["T2"], provides=[]),  # edits core.py
    ]
    result = check_plan({"tasks": tasks}, rules())
    assert result.ok, result.problems
    assert result.plan is not None
    assert [p.qualname for p in guarded_provides(result.plan, "T3")] == ["app.core.load"]
    assert [p.qualname for p in guarded_provides(result.plan, "T2")] == ["app.cli.main"]


def test_an_init_file_belongs_to_the_scaffold_unless_the_task_provides_in_it() -> None:
    first, second = two_tasks()
    first["write_set"] = ["src/app/core.py", "src/app/__init__.py"]
    result = check_plan({"tasks": [first, second]}, rules())
    assert any("src/app/__init__.py: ARK's scaffold creates" in p for p in result.problems)
    first["provides"].append({"file": "src/app/__init__.py", "stub": "VERSION: str = ..."})
    assert check_plan({"tasks": [first, second]}, rules()).ok


def test_path_problem_accepts_ordinary_files() -> None:
    assert path_problem("src/app/core.py") == ""
    assert path_problem("README.md") == ""
    assert path_problem(".git/config") == "is inside .git"


def test_a_shared_criterion_is_owned_by_the_last_task_that_covers_it() -> None:
    from ark.domain.plan import owned_criteria

    first, second = two_tasks()
    first["criteria"] = ["C1", "C2"]  # C2 also needs T2's cli
    result = check_plan({"tasks": [first, second]}, rules())
    assert result.plan is not None
    assert owned_criteria(result.plan, "T1") == ("C1",)
    assert owned_criteria(result.plan, "T2") == ("C2",)


def test_console_scripts_must_point_at_a_provided_function() -> None:
    first, second = two_tasks()
    ok = check_plan({"tasks": [first, second], "scripts": {"app": "app.cli:main"}}, rules())
    assert ok.ok and ok.plan is not None and ok.plan.scripts == {"app": "app.cli:main"}
    bad = check_plan(
        {"tasks": [first, second], "scripts": {"app": "app.cli:run", "Bad Name": "app.cli:main"}},
        rules(),
    )
    assert "script app: app.cli.run is not a function any task provides" in bad.problems
    assert any(p.startswith("script 'Bad Name'") for p in bad.problems)
