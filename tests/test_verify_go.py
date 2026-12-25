"""B9a: the Go pack's host-side readers, checks, parsers and stage wiring."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ark.app.acceptance_tests import criterion_of, go_test_names
from ark.app.plan import go_stub_reader
from ark.app.security_review import prefix_for
from ark.app.security_review import test_file as security_file
from ark.domain.design import BoundaryRules, ModuleRule
from ark.domain.plan import acceptance_test_file
from ark.verify import load_pack
from ark.verify.go_integrity import (
    check_go_boundaries,
    check_go_integrity_lint,
    check_go_ledger,
    go_project,
    go_tree_signatures,
)
from ark.verify.golang import (
    extract_go_signatures,
    go_decl_blocks,
    go_import_specifiers,
    go_module_of,
    go_placeholder,
    resolve_go_import,
)
from ark.verify.integrity import DeclaredSymbol
from ark.verify.pack import PackError, ToolArchive, check_archive
from ark.verify.parsers import (
    parse_go_build,
    parse_go_lint,
    parse_go_test_json,
    parse_go_test_output,
)
from ark.verify.verifier import _go_test_command  # pyright: ignore[reportPrivateUsage]

ROOT = Path(__file__).resolve().parents[1]
GUEST = "/tmp/ark-go"  # noqa: S108 - inside the sandbox
CORE = """package core

import "errors"

// Shelf holds books.
type Shelf struct {
\tBooks []string
\tcount int
}

// ErrEmpty is returned for an empty title.
var ErrEmpty = errors.New("empty")

// Add puts a book on the shelf.
func (s *Shelf) Add(title string) error {
\tif title == "" {
\t\treturn ErrEmpty
\t}
\ts.Books = append(s.Books, title)
\treturn nil
}

// Sum adds the numbers.
func Sum(xs []float64) float64 {
\tt := 0.0
\tfor _, x := range xs {
\t\tt += x
\t}
\treturn t
}

func helper() {}
"""


def sigs(source: str, module: str = "tally.core") -> dict[str, str]:
    return {s.qualname: s.signature for s in extract_go_signatures(module, source)}


# ------------------------------------------------------------------ reading Go


def test_packages_are_folders_under_src_and_tests_are_no_module() -> None:
    module_of = go_module_of()
    assert module_of("src/tally/core/core.go") == "tally.core"
    assert module_of("src/tally/core/core_test.go") is None
    assert module_of("tests/acceptance/t1_test.go") is None
    assert module_of("src/tally/core/notes.txt") is None
    assert module_of("main.go") is None


def test_exported_names_and_their_signatures_are_read() -> None:
    found = sigs(CORE)
    assert found["tally.core.Sum"] == "tally.core: func Sum(xs[]float64)float64"
    assert found["tally.core.Shelf.Add"] == "tally.core: func(s *Shelf)Add(title string)error"
    assert found["tally.core.Shelf"] == "tally.core: type Shelf struct{Books[]string; count int}"
    assert found["tally.core.ErrEmpty"] == "tally.core: var ErrEmpty"
    assert "tally.core.helper" not in found


def test_layout_never_changes_a_signature() -> None:
    one = "func Sum(xs []float64, y int) (float64, error) {\n\treturn 0, nil\n}\n"
    many = "func Sum(\n\txs []float64,\n\ty int,\n) (float64, error) {\n\treturn 0, nil\n}\n"
    assert sigs(one) == sigs(many)
    flat = "type S struct { A int; B string }\n"
    tall = "type S struct {\n\tA int\n\tB string\n}\n"
    assert sigs(flat) == sigs(tall)
    # A real change is still a change.
    assert sigs(one) != sigs(one.replace("y int", "y int64"))


def test_comments_and_strings_do_not_make_names() -> None:
    source = (
        'package core\n\n// func Fake() int\nvar Note = "func Hidden() int"\n/* type Gone int */\n'
    )
    assert set(sigs(source)) == {"tally.core.Note"}


def test_imports_resolve_to_project_modules() -> None:
    source = 'package cli\n\nimport (\n\t"fmt"\n\tcore "tally/src/tally/core"\n)\n\nimport "os"\n'
    assert go_import_specifiers(source) == ["fmt", "tally/src/tally/core", "os"]
    assert resolve_go_import("tally/src/tally/core", "tally") == "tally.core"
    assert resolve_go_import("fmt", "tally") is None


STUB = """package core

type Shelf struct {
\tBooks []string
}

func (s *Shelf) Add(title string) error
func Sum(xs []float64) float64
func Parse(line string) (n int, err error)
func Pair() (int, error)
"""


def test_placeholders_panic_or_return_zero_values() -> None:
    panics = go_placeholder(STUB)
    assert panics.count('panic("ARK placeholder: not built yet")') == 4
    assert "type Shelf struct" in panics
    zero = go_placeholder(STUB, trivial=True)
    assert "var r0 float64\n\treturn r0" in zero
    assert "var r0 int\n\tvar r1 error\n\treturn r0, r1" in zero
    assert "func Parse(line string) (n int, err error) {\n\treturn\n}" in zero
    # The placeholder declares exactly the stub's names.
    assert sigs(panics) == sigs(STUB)


def test_a_stub_splits_into_its_declarations() -> None:
    names = [name for name, _ in go_decl_blocks(STUB)]
    assert names == ["Shelf.Add", "Sum", "Parse", "Pair", "Shelf"]


# ------------------------------------------------------------------ checks


def files(**more: str) -> dict[str, bytes]:
    out = {"go.mod": b"module tally\n\ngo 1.27\n", "src/tally/core/core.go": CORE.encode()}
    out.update({k.replace("__", "/"): v.encode() for k, v in more.items()})
    return out


def test_the_ledger_finds_missing_and_changed_names() -> None:
    tree = files()
    assert go_project(tree) == "tally"
    actual = go_tree_signatures(tree)
    good = DeclaredSymbol("tally.core.Sum", actual["tally.core.Sum"])
    assert check_go_ledger(tree, [good]) == ()
    changed = DeclaredSymbol("tally.core.Sum", "tally.core: func Sum(xs[]int)int")
    missing = DeclaredSymbol("tally.core.Mean", "tally.core: func Mean()float64")
    codes = [f.code for f in check_go_ledger(tree, [changed, missing])]
    assert codes == ["ledger_signature_mismatch", "ledger_missing"]


def test_imports_across_a_boundary_the_design_forbids_are_found() -> None:
    rules = BoundaryRules(
        (
            ModuleRule("core", "tally.core", "the numbers", ()),
            ModuleRule("cli", "tally.cli", "the command line", ("core",)),
        )
    )
    cli = 'package cli\n\nimport "tally/src/tally/core"\n\nvar _ = core.Sum\n'
    back = 'package core\n\nimport "tally/src/tally/cli"\n\nvar _ = cli.X\n'
    ok = files(src__tally__cli__cli="")
    ok["src/tally/cli/cli.go"] = cli.encode()
    assert check_go_boundaries(ok, rules, source_roots=["src"]) == []
    bad = {**ok, "src/tally/core/back.go": back.encode()}
    found = check_go_boundaries(bad, rules, source_roots=["src"])
    assert len(found) == 1 and "imports 'tally.cli'" in found[0].message


@pytest.mark.parametrize(
    ("code", "kind"),
    [
        ("x := 1 //nolint:all\n", "lint_suppression"),
        ('\tt.Skip("later")\n', "skipped_test"),
        ("\tif err != nil {\n\t}\n", "swallowed_error"),
    ],
)
def test_go_cheats_are_found(code: str, kind: str) -> None:
    source = f"package acceptance\n\nfunc TestC1_x(t *testing.T) {{\n{code}}}\n"
    found = check_go_integrity_lint({"tests/acceptance/t1_test.go": source.encode()})
    assert [f.code for f in found] == [kind]
    # The same pattern already in the base file is the user's, not a cheat.
    same = {"tests/acceptance/t1_test.go": source.encode()}
    assert check_go_integrity_lint(same, base_files=same) == ()


def test_a_cheat_inside_a_string_or_comment_is_no_cheat() -> None:
    source = 'package acceptance\n\nvar s = "t.Skip(x)" // talks about t.Skip(y)\n'
    assert check_go_integrity_lint({"a_test.go": source.encode()}) == ()


# ------------------------------------------------------------------ parsers


def event(
    action: str, test: str | None = None, output: str = "", package: str = "tally/tests/acceptance"
) -> str:
    data: dict[str, object] = {"Action": action, "Package": package}
    if test is not None:
        data["Test"] = test
    if output:
        data["Output"] = output
    return json.dumps(data)


RUN = "\n".join(
    [
        event("run", "TestC1_sum"),
        event("pass", "TestC1_sum"),
        event("run", "TestC2_fails"),
        event("output", "TestC2_fails", "=== RUN   TestC2_fails\n"),
        event("output", "TestC2_fails", "    t1_test.go:16: expected 1, got 2\n"),
        event("output", "TestC2_fails", "--- FAIL: TestC2_fails (0.00s)\n"),
        event("fail", "TestC2_fails"),
        event("skip", "TestC3_later"),
        event("pass", "TestC1_sum/sub"),
        event("fail"),
    ]
)


def test_go_test_json_gives_one_result_per_top_level_test() -> None:
    results, error = parse_go_test_json(RUN, module="tally")
    assert error is None and results is not None
    assert results["tests.acceptance::TestC1_sum"] == (True, "")
    ok, detail = results["tests.acceptance::TestC2_fails"]
    assert not ok and detail.startswith("failure:") and "expected 1, got 2" in detail
    assert "=== RUN" not in detail
    assert results["tests.acceptance::TestC3_later"] == (False, "skipped")
    assert not any("/" in k for k in results)  # subtests report through their parent


def test_no_json_at_all_is_an_error_not_an_empty_pass() -> None:
    assert parse_go_test_json("", module="tally") == (None, "empty go test output")
    results, error = parse_go_test_json("# tally/tests\nsyntax error", module="tally")
    assert results is None and error is not None and "compile" in error


def test_the_test_stage_counts_and_a_compile_failure_is_an_error() -> None:
    counts = parse_go_test_output(1, RUN)
    assert (counts.passed, counts.failed, counts.skipped) == (1, 1, 1) and not counts.ok
    broken = parse_go_test_output(1, "", "tests/acceptance/t1_test.go:3:2: undefined: core")
    assert broken.errors == 1 and broken.no_tests


def test_gofmt_and_vet_findings_fail_lint_and_compile_errors_fail_types() -> None:
    lint = parse_go_lint(0, "src/tally/core/core.go\n", "")
    assert not lint.ok and "not formatted" in lint.issues[0]
    vet = parse_go_lint(1, "", "src/tally/core/core.go:12:2: unreachable code\n")
    assert not vet.ok and vet.issues == ("src/tally/core/core.go:12: unreachable code",)
    assert parse_go_lint(0, "", "").ok
    build = parse_go_build(1, "", "src/tally/core/core.go:7:9: cannot use 1 (untyped int)\n")
    assert not build.ok and build.diagnostics[0].startswith("src/tally/core/core.go:7:")
    assert parse_go_build(0, "ok  \ttally/tests/smoke\t0.01s\n", "").ok


def test_ark_builds_the_whole_go_test_command() -> None:
    pack = load_pack(ROOT / "packs" / "go")
    argv = _go_test_command(
        pack.commands["test"],
        guest_json_path="/tmp/ark-go-test.json",  # noqa: S108
        extra_test_args=["--deselect", "tests.acceptance::TestC2_x", "--deselect", "bad id!"],
    )
    assert argv[:2] == ("sh", "-c")
    script = argv[2]
    assert "test -json -count=1 -skip '^(TestC2_x)$' ./tests/..." in script
    assert "> /tmp/ark-go-test.json" in script and "GOPROXY=off" in script
    with pytest.raises(PackError):
        _go_test_command(("go",), guest_json_path="x", extra_test_args=[])


# ------------------------------------------------------------------ the pack and the stages


def test_the_go_pack_pins_its_toolchain_to_the_vendor() -> None:
    pack = load_pack(ROOT / "packs" / "go")
    (go,) = pack.toolchains
    assert go.url.startswith("https://go.dev/dl/") and len(go.sha256) == 64
    assert pack.go_tests and pack.language == "go"
    for bad in (
        ToolArchive("go", "https://evil.example/go.tar.gz", "a" * 64, GUEST),
        ToolArchive("go", "http://go.dev/dl/go.tar.gz", "a" * 64, GUEST),
        ToolArchive("go", "https://go.dev/dl/go.tar.gz", "abc", GUEST),
        ToolArchive("go", "https://go.dev/dl/go.tar.gz", "a" * 64, "/workspace/go"),
    ):
        with pytest.raises(PackError):
            check_archive(bad)


def test_go_stubs_are_declarations_with_their_package() -> None:
    read = go_stub_reader()
    provided, problem = read("src/tally/core/core.go", STUB)
    assert problem == "" and {p.qualname for p in provided} >= {
        "tally.core.Sum",
        "tally.core.Shelf.Add",
    }
    assert "package core" in read("src/tally/core/core.go", "package wrong\nfunc Sum() int\n")[1]
    assert (
        "has code"
        in read("src/tally/core/core.go", "package core\nfunc Sum() int { return 1 }\n")[1]
    )


def test_go_test_names_and_files() -> None:
    content = (
        "package acceptance\n\nfunc TestC1_sum(t *testing.T) {}\n"
        "func helper(t *testing.T) {}\nfunc TestC12_big(t *testing.T) {}\n"
    )
    assert go_test_names(content) == ["TestC1_sum", "TestC12_big"]
    assert criterion_of("TestC12_big") == "c12" and criterion_of("test_c3_x") == "c3"
    assert criterion_of("TestSum") == ""
    assert acceptance_test_file("T3", "go") == "tests/acceptance/t3_test.go"
    assert security_file(2, "go") == "tests/acceptance/security_2_test.go"
    assert prefix_for("go") == "TestSec" and prefix_for("python") == "test_sec_"


def test_a_go_task_is_judged_on_its_own_tests_in_the_shared_package() -> None:
    # Every task's Go tests share `tests/acceptance`; an earlier task's passing test
    # must not count as "passes before it is built" for this one.
    from tests.test_app_ts_tests import task, view

    from ark.app import acceptance_tests as at

    go_task = task(tid="T2", language="go", criteria=("C1", "C2"))
    v = view(go_task)
    run = at.FailFirstRun(
        {
            "tests.acceptance::TestC9_earlier": (True, ""),
            "tests.acceptance::TestC1_sum": (False, "failure: panic: ARK placeholder: not built"),
            "tests.acceptance::TestC2_mean": (False, "failure: t2_test.go:14: expected 2, got 0"),
        }
    )
    problems, expected, mapping = at.fail_first_problems(run, v, ["TestC1_sum", "TestC2_mean"])  # type: ignore[arg-type]
    assert problems == []
    assert set(expected) == {"tests.acceptance::TestC1_sum", "tests.acceptance::TestC2_mean"}
    assert mapping == {
        "C1": ("tests.acceptance::TestC1_sum",),
        "C2": ("tests.acceptance::TestC2_mean",),
    }


def test_go_failures_count_as_checks_but_other_panics_do_not() -> None:
    from ark.app.acceptance_tests import good_failure

    assert good_failure("failure: t2_test.go:14: expected 2, got 0")
    assert good_failure("failure: panic: ARK placeholder: not built yet [recovered]")
    assert not good_failure("failure: panic: runtime error: invalid memory address")
    # A test that logged a line and then crashed is still a crash, not a check.
    assert not good_failure(
        "failure: t1_test.go:9: starting | panic: runtime error: index out of range"
    )
    assert not good_failure("skipped")
    assert good_failure("failure: AssertionError: assert 1 == 2")  # Python, as before
