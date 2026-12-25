"""B4: the test session's TypeScript checks and placeholders."""

from __future__ import annotations

from ark.app import acceptance_tests as at
from ark.domain.plan import Mark, PlanTask, Provided

STUB = "export function add(a: number, b: number): number;\nexport function names(): string[];\n"


def task(**changes: object) -> PlanTask:
    base: dict[str, object] = {
        "tid": "T1",
        "title": "Core",
        "goal": "Add numbers.",
        "criteria": ("C1", "C2"),
        "depends_on": (),
        "write_set": ("src/calc/core.ts",),
        "provides": (
            Provided(
                "src/calc/core.ts", "calc.core.add", "calc.core.add(a: number, b: number): number"
            ),
            Provided("src/calc/core.ts", "calc.core.names", "calc.core.names(): string[]"),
        ),
        "stubs": {"src/calc/core.ts": STUB},
        "uses": (),
        "mark": Mark.ROUTINE,
        "mark_reason": "small",
        "refactor": False,
        "instructions": "Write add and names.",
        "language": "typescript",
    }
    base.update(changes)
    return PlanTask(**base)  # type: ignore[arg-type]


def view(t: PlanTask | None = None) -> object:
    t = t or task()
    names = frozenset(p.qualname for p in t.provides)
    return at._TaskView(  # pyright: ignore[reportPrivateUsage]
        t,
        ("C1", "C2"),
        (),
        names,
        frozenset({"calc.core"}),
        frozenset({"calc"}),
        False,
    )


GOOD = """\
import assert from "node:assert/strict";
import { test } from "node:test";
import { add, names } from "../../src/calc/core.ts";

test("test_c1_adds_two_numbers", () => {
  assert.equal(add(2, 3), 5);
});

test("test_c2_lists_names", () => {
  assert.deepEqual(names(), ["a"]);
});
"""


def problems(content: str) -> list[str]:
    return at.static_problems(content, view())  # type: ignore[arg-type]


def test_the_acceptance_file_is_a_typescript_test_file() -> None:
    assert task().test_file == "tests/acceptance/t1.test.ts"
    assert at._module_key("tests/acceptance/t1.test.ts") == "tests.acceptance.t1.test.ts"  # pyright: ignore[reportPrivateUsage]
    assert at._module_key("tests/acceptance/test_t1.py") == "tests.acceptance.test_t1"  # pyright: ignore[reportPrivateUsage]


def test_a_good_typescript_test_file_has_no_problems() -> None:
    assert problems(GOOD) == []


def test_names_imports_and_cheats_are_reported() -> None:
    bad_name = GOOD.replace("test_c2_lists_names", "lists names")
    assert any("name each test test_c<N>_" in p for p in problems(bad_name))
    assert any("C2 has no test" in p for p in problems(bad_name))
    other_module = GOOD.replace('"../../src/calc/core.ts"', '"../../src/calc/cli.ts"')
    assert any("calc.cli is not a module this task may use" in p for p in problems(other_module))
    other_name = GOOD.replace("{ add, names }", "{ add, names, secret }")
    assert any("calc.core.secret is not a name" in p for p in problems(other_name))
    no_ext = GOOD.replace("core.ts", "core.js")
    assert any("import only the project's src/ files" in p for p in problems(no_ext))
    package = GOOD.replace('import { test } from "node:test";', 'import { test } from "vitest";')
    assert any("is not Node's standard library" in p for p in problems(package))
    skipped = GOOD.replace('test("test_c2', 'test.skip("test_c2')
    assert any("skipped_test" in p for p in problems(skipped))
    ignored = GOOD.replace('test("test_c1', '// @ts-ignore\ntest("test_c1')
    assert any("lint_suppression" in p for p in problems(ignored))


def test_placeholders_throw_and_existing_files_gain_only_missing_exports() -> None:
    new = at.placeholder_files(task(), {})
    text = new["src/calc/core.ts"].decode()
    assert text.count("throw new Error") == 2 and "__init__" not in "".join(new)
    trivial = at.placeholder_files(task(), {}, trivial=True)["src/calc/core.ts"].decode()
    assert "{ return 0; }" in trivial and "{ return []; }" in trivial
    code = b"export function add(a: number, b: number): number {\n  return a + b;\n}\n"
    existing = {"src/calc/core.ts": code}
    merged = at.placeholder_files(task(), existing)["src/calc/core.ts"].decode()
    assert "return a + b;" in merged  # the earlier task's code is kept
    assert (
        merged.count("export function add") == 1 and "export function names(): string[] {" in merged
    )
    full = {"src/calc/core.ts": STUB.encode()}
    assert at.placeholder_files(task(), full) == {}  # nothing is missing


def test_good_first_failures_include_node_assertions_and_the_placeholder() -> None:
    good = at._GOOD_FAILURE  # pyright: ignore[reportPrivateUsage]
    assert any(g in "failure: ARK placeholder: not built yet" for g in good)
    assert any(g in "failure: Expected values to be strictly equal:" for g in good)
    assert not any(g in "failure: TypeError: add is not a function" for g in good)


def test_the_static_check_adds_http_problems_for_api_tasks() -> None:
    # B5a: the same test file is fine for a library and refused for an HTTP API.
    from dataclasses import replace

    plain = view()
    api = replace(plain, http=True)  # type: ignore[type-var]
    assert not any("HTTP" in p for p in at.static_problems(GOOD, plain))  # type: ignore[arg-type]
    assert any("HTTP" in p for p in at.static_problems(GOOD, api))  # type: ignore[arg-type]
