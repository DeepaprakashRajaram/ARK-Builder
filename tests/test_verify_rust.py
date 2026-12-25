"""B9b: the Rust pack's host-side readers, checks, parsers and stage wiring."""

from __future__ import annotations

from pathlib import Path

import pytest

from ark.app.acceptance_tests import (
    criterion_of,
    good_failure,
    placeholder_files,
    rust_grouped_use,
    rust_test_names,
)
from ark.app.plan import rust_stub_reader
from ark.app.scaffold import rust_module_files
from ark.app.security_review import test_file as security_file
from ark.domain.design import BoundaryRules, ModuleRule
from ark.domain.plan import Mark, PlanTask, acceptance_test_file
from ark.verify import load_pack
from ark.verify.integrity import DeclaredSymbol
from ark.verify.pack import PackError
from ark.verify.parsers import (
    parse_rust_check,
    parse_rust_lint,
    parse_rust_test_output,
    parse_rust_test_text,
)
from ark.verify.rust import (
    extract_rust_signatures,
    rust_decl_blocks,
    rust_module_of,
    rust_placeholder,
    rust_use_paths,
)
from ark.verify.rust_integrity import (
    check_rust_boundaries,
    check_rust_integrity_lint,
    check_rust_ledger,
    rust_crate,
    rust_tree_signatures,
)
from ark.verify.verifier import _rust_test_command  # pyright: ignore[reportPrivateUsage]

ROOT = Path(__file__).resolve().parents[1]
CORE = """//! Core numbers.
use crate::model::Book;

/// A shelf.
#[derive(Debug, Default)]
pub struct Shelf {
    pub books: Vec<String>,
    count: usize,
}

pub const MAX_TITLE: usize = 1000;

impl Shelf {
    /// Adds a book.
    pub fn add(&mut self, title: &str) -> Result<(), String> {
        if title.is_empty() {
            return Err("empty".to_string());
        }
        self.books.push(title.to_string());
        Ok(())
    }
    fn helper(&self) {}
}

impl std::fmt::Display for Shelf {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "{}", self.count)
    }
}

/// Sum adds the numbers.
pub fn sum(xs: &[f64]) -> f64 {
    let _note = "pub fn fake() {}";
    xs.iter().sum()
}

pub(crate) fn internal() {}
fn private() {}
"""


def sigs(source: str, module: str = "tally.core") -> dict[str, str]:
    return {s.qualname: s.signature for s in extract_rust_signatures(module, source)}


def test_modules_are_files_under_src_and_the_crate_root_is_none() -> None:
    module_of = rust_module_of()
    assert module_of("src/tally/core.rs") == "tally.core"
    assert module_of("src/tally/mod.rs") == "tally"
    assert module_of("src/lib.rs") is None and module_of("src/main.rs") is None
    assert module_of("tests/acceptance_t1.rs") is None
    assert module_of("src/bin/tool.rs") is None


def test_public_items_and_their_signatures_are_read() -> None:
    found = sigs(CORE)
    assert found["tally.core.sum"] == "tally.core: pub fn sum(xs: &[f64]) -> f64"
    assert (
        found["tally.core.Shelf.add"]
        == "tally.core: pub fn add(&mut self, title: &str) -> Result<(), String>"
    )
    assert found["tally.core.Shelf"].startswith("tally.core: pub struct Shelf {pub books: Vec")
    assert found["tally.core.MAX_TITLE"] == "tally.core: pub const MAX_TITLE: usize"
    # Private, crate-only, trait-impl methods and text inside strings are not public names.
    assert not {"tally.core.internal", "tally.core.private", "tally.core.Shelf.helper"} & set(found)
    assert "tally.core.Shelf.fmt" not in found and "tally.core.fake" not in found


def test_layout_never_changes_a_signature() -> None:
    one = "pub fn sum(xs: &[f64], y: i32) -> f64 {\n    0.0\n}\n"
    many = "pub fn sum(\n    xs: &[f64],\n    y: i32,\n) -> f64 {\n    0.0\n}\n"
    assert sigs(one) == sigs(many)
    assert sigs(one) != sigs(one.replace("y: i32", "y: i64"))


def test_uses_name_the_crates_modules() -> None:
    source = "use crate::model::Book;\nuse tally::tally::core;\nuse std::fmt;\n"
    assert rust_use_paths(source, "tally") == ["model", "tally.core"]


STUB = """pub struct Shelf {
    pub books: Vec<String>,
}

impl Shelf {
    pub fn add(&mut self, title: &str) -> Result<(), String>;
}

pub fn sum(xs: &[f64]) -> f64;
pub fn find(xs: &[f64], x: f64) -> Option<usize>;
pub fn report(xs: &[f64]);
"""


def test_placeholders_use_todo_or_an_empty_value() -> None:
    real = rust_placeholder(STUB)
    assert real.count('todo!("ARK placeholder: not built yet")') == 4
    empty = rust_placeholder(STUB, trivial=True)
    assert "Ok(())" in empty and "None" in empty and "Default::default()" in empty
    assert "pub fn report(xs: &[f64]) {}" in empty
    assert sigs(real) == sigs(STUB)
    assert [n for n, _ in rust_decl_blocks(STUB)] == ["Shelf", "Shelf.add", "sum", "find", "report"]


def tree(**more: str) -> dict[str, bytes]:
    out = {
        "Cargo.toml": b'[package]\nname = "tally-app"\nversion = "0.1.0"\n',
        "src/tally/core.rs": CORE.encode(),
    }
    out.update({k.replace("__", "/") + ".rs": v.encode() for k, v in more.items()})
    return out


def test_the_ledger_finds_missing_and_changed_items() -> None:
    files = tree()
    assert rust_crate(files) == "tally_app"
    actual = rust_tree_signatures(files)
    assert (
        check_rust_ledger(files, [DeclaredSymbol("tally.core.sum", actual["tally.core.sum"])]) == ()
    )
    changed = DeclaredSymbol("tally.core.sum", "tally.core: pub fn sum(xs: &[i32]) -> i32")
    missing = DeclaredSymbol("tally.core.mean", "tally.core: pub fn mean() -> f64")
    assert [f.code for f in check_rust_ledger(files, [changed, missing])] == [
        "ledger_signature_mismatch",
        "ledger_missing",
    ]


def test_uses_across_a_forbidden_boundary_are_found() -> None:
    rules = BoundaryRules(
        (
            ModuleRule("core", "tally.core", "numbers", ()),
            ModuleRule("cli", "tally.cli", "command line", ("core",)),
        )
    )
    ok = tree(src__tally__cli="use crate::tally::core::sum;\n")
    assert check_rust_boundaries(ok, rules, source_roots=["src"]) == []
    bad = {**ok, "src/tally/core.rs": b"use crate::tally::cli::run;\n"}
    found = check_rust_boundaries(bad, rules, source_roots=["src"])
    assert len(found) == 1 and "'tally.cli'" in found[0].message


@pytest.mark.parametrize(
    ("code", "kind"),
    [
        ("#[allow(dead_code)]\nfn x() {}\n", "lint_suppression"),
        ("#![allow(clippy::all)]\n", "lint_suppression"),
        ("#[test]\n#[ignore]\nfn test_c1_x() {}\n", "skipped_test"),
        ('fn x() { let _ = std::fs::remove_file("a"); }\n', "swallowed_error"),
    ],
)
def test_rust_cheats_are_found(code: str, kind: str) -> None:
    found = check_rust_integrity_lint({"tests/acceptance_t1.rs": code.encode()})
    assert [f.code for f in found] == [kind]
    same = {"tests/acceptance_t1.rs": code.encode()}
    assert check_rust_integrity_lint(same, base_files=same) == ()


def test_a_cheat_inside_a_string_or_comment_is_no_cheat() -> None:
    source = b'// #[ignore] later\nconst NOTE: &str = "#[allow(x)] let _ = y";\n'
    assert check_rust_integrity_lint({"src/a.rs": source}) == ()


# ------------------------------------------------------------------ parsers

RUN = """   Compiling tally v0.1.0 (/workspace)
     Running tests/acceptance_t1.rs (/tmp/t/acceptance_t1-ab)

running 3 tests
test test_c1_sum ... ok
test test_c2_fails ... FAILED
test test_c3_later ... ignored

failures:

---- test_c2_fails stdout ----

thread 'test_c2_fails' (51) panicked at tests/acceptance_t1.rs:10:5:
assertion `left == right` failed: expected one
  left: 1
 right: 2
note: run with `RUST_BACKTRACE=1` environment variable to display a backtrace


failures:
    test_c2_fails

test result: FAILED. 1 passed; 1 failed; 1 ignored; 0 measured; 0 filtered out
"""


def test_cargo_test_output_gives_one_result_per_test() -> None:
    results, error = parse_rust_test_text(RUN)
    assert error is None and results is not None
    assert results["tests.acceptance_t1::test_c1_sum"] == (True, "")
    ok, detail = results["tests.acceptance_t1::test_c2_fails"]
    assert not ok and "panicked at tests/acceptance_t1.rs" in detail and "left: 1" in detail
    assert "RUST_BACKTRACE" not in detail
    assert results["tests.acceptance_t1::test_c3_later"] == (False, "skipped")
    counts = parse_rust_test_output(101, RUN)
    assert (counts.passed, counts.failed, counts.skipped) == (1, 1, 1)


def test_a_crate_that_does_not_compile_is_an_error_not_an_empty_pass() -> None:
    assert parse_rust_test_text("") == (None, "empty cargo test output")
    results, error = parse_rust_test_text("error[E0425]: cannot find value `x`\n")
    assert results is None and error is not None and "compile" in error
    assert parse_rust_test_output(101, "error: could not compile").errors == 1


def test_fmt_and_clippy_fail_lint_and_compile_errors_fail_types() -> None:
    diff = parse_rust_lint(1, "Diff in /workspace/src/lib.rs:3:\n-x\n+y\n", "")
    assert not diff.ok and diff.issues == ("/workspace/src/lib.rs: not formatted (run cargo fmt)",)
    clippy = "warning: unused variable: `x`\n --> src/core.rs:4:9\n"
    assert parse_rust_lint(101, "", clippy).issues == ("src/core.rs:4: unused variable: `x`",)
    check = "error[E0308]: mismatched types\n --> src/core.rs:7:5\n"
    errors = parse_rust_check(101, "", check)
    assert not errors.ok and errors.diagnostics == ("src/core.rs:7: mismatched types",)
    assert parse_rust_check(0, "", "warning: x\n --> src/a.rs:1:1\n").ok


def test_ark_builds_the_whole_cargo_test_command() -> None:
    pack = load_pack(ROOT / "packs" / "rust")
    argv = _rust_test_command(
        pack.commands["test"],
        guest_out_path="/tmp/ark-rust-test.txt",  # noqa: S108
        extra_test_args=["--deselect", "tests.acceptance_t1::test_c2_x", "--deselect", "Bad!"],
    )
    script = argv[2]
    assert argv[:2] == ("sh", "-c")
    assert "test --offline --no-fail-fast --test '*' -- --exact --skip test_c2_x" in script
    assert "Bad!" not in script and "CARGO_NET_OFFLINE=true" in script
    with pytest.raises(PackError):
        _rust_test_command(("cargo",), guest_out_path="x", extra_test_args=[])


# ------------------------------------------------------------------ the pack and the stages


def test_the_rust_pack_pins_every_component_to_the_vendor() -> None:
    pack = load_pack(ROOT / "packs" / "rust")
    assert {t.name for t in pack.toolchains} == {
        "rustc",
        "cargo",
        "rust-std-musl",
        "rustfmt",
        "clippy",
    }
    assert all(t.url.startswith("https://static.rust-lang.org/") for t in pack.toolchains)
    assert all(len(t.sha256) == 64 and t.guest_dir == "/tmp/ark-rust" for t in pack.toolchains)  # noqa: S108
    assert pack.rust_tests and pack.language == "rust"


def test_rust_stubs_are_declarations_ending_in_a_semicolon() -> None:
    read = rust_stub_reader()
    provided, problem = read("src/tally/core.rs", STUB)
    assert problem == "" and {p.qualname for p in provided} >= {
        "tally.core.sum",
        "tally.core.Shelf.add",
    }
    assert "has code" in read("src/tally/core.rs", "pub fn sum() -> i32 { 1 }\n")[1]
    assert "lib.rs" in read("src/lib.rs", "pub fn sum() -> i32;\n")[1]


def test_rust_test_names_files_and_failures() -> None:
    content = (
        "#[test]\nfn test_c1_sum() {}\n\nfn helper() {}\n"
        "#[test]\n#[should_panic]\nfn test_c2_x() {}\n"
    )
    assert rust_test_names(content) == ["test_c1_sum", "test_c2_x"]
    assert criterion_of("test_c2_x") == "c2"
    assert acceptance_test_file("T3", "rust") == "tests/acceptance_t3.rs"
    assert security_file(1, "rust") == "tests/security_1.rs"
    assert good_failure(
        "failure: thread 't' panicked at tests/acceptance_t1.rs:9:5: | assertion failed"
    )
    assert good_failure(
        "failure: panicked at src/core.rs:3:5: | not yet implemented: ARK placeholder"
    )
    assert not good_failure(
        "failure: thread 't' panicked at src/core.rs:3:5: | index out of bounds"
    )


def test_the_scaffold_declares_every_design_module() -> None:
    files = rust_module_files(["tally.core", "tally.cli", "report"])
    assert files["src/lib.rs"].decode().endswith("pub mod report;\npub mod tally;\n")
    assert files["src/tally/mod.rs"].decode().endswith("pub mod cli;\npub mod core;\n")
    assert set(files) == {
        "src/lib.rs",
        "src/report.rs",
        "src/tally/mod.rs",
        "src/tally/core.rs",
        "src/tally/cli.rs",
    }


def _task(stub: str) -> PlanTask:
    return PlanTask(
        tid="T2",
        title="Shelf",
        goal="Add books.",
        criteria=("C1",),
        depends_on=(),
        write_set=("src/tally/core.rs",),
        provides=(),
        stubs={"src/tally/core.rs": stub},
        uses=(),
        mark=Mark.ROUTINE,
        mark_reason="small",
        refactor=False,
        instructions="Write the shelf.",
        language="rust",
    )


def test_placeholders_never_repeat_an_item_the_file_already_has() -> None:
    # A file with only a struct already built gains only the missing method, in
    # its own impl block: repeating the struct would not compile.
    built = (
        b"//! Module tally.core.\n\n/// A shelf.\n"
        b"pub struct Shelf {\n    pub books: Vec<String>,\n}\n"
    )
    out = placeholder_files(_task(STUB), {"src/tally/core.rs": built})
    text = out["src/tally/core.rs"].decode()
    assert text.count("pub struct Shelf") == 1 and text.startswith(built.decode())
    assert "impl Shelf {" in text and 'todo!("ARK placeholder' in text
    scaffold = b"//! Module tally.core.\n"
    fresh = placeholder_files(_task(STUB), {"src/tally/core.rs": scaffold})["src/tally/core.rs"]
    assert (
        fresh.decode().startswith("//! Module tally.core.\n\n") and fresh.count(b"pub struct") == 1
    )


def test_a_grouped_project_use_is_refused() -> None:
    assert rust_grouped_use("use tally::{tally::core, report};\n")
    assert not rust_grouped_use("use std::{fmt, io};\nuse tally::tally::core;\n")
