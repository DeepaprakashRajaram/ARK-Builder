"""B4: the verifier's TypeScript parts: parsers, the node:test command, npm tools, integrity."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ark.domain.design import BoundaryRules, ModuleRule
from ark.verify.integrity import DeclaredSymbol
from ark.verify.npm_tools import fetch_npm_tools, integrity_of, parse_tools_lock
from ark.verify.pack import PackError
from ark.verify.parsers import (
    parse_biome_output,
    parse_junit_xml_strict,
    parse_node_test_output,
    parse_tsc_output,
)
from ark.verify.ts_integrity import check_ts_boundaries, check_ts_integrity_lint, check_ts_ledger
from ark.verify.verifier import (
    _node_test_command,  # pyright: ignore[reportPrivateUsage]
    node_modules_findings,
    node_test_files,
)

NODE_JUNIT = """<?xml version="1.0" encoding="utf-8"?>
<testsuites>
  <testcase name="c1_adds" classname="test" file="/workspace/tests/acceptance/t1.test.ts"/>
  <testcase name="c2_fails" classname="test" file="/workspace/tests/acceptance/t1.test.ts">
    <failure type="testCodeFailure" message="4 !== 5">details</failure>
  </testcase>
  <testcase name="c3_skipped" classname="test" file="/workspace/tests/acceptance/t1.test.ts">
    <skipped type="skipped" message="skipped"/>
  </testcase>
</testsuites>
"""


def test_node_junit_ids_take_the_dotted_form_and_skipped_tests_did_not_run() -> None:
    results, error = parse_junit_xml_strict(NODE_JUNIT, node_workspace="/workspace")
    assert error is None and results == {
        "tests.acceptance.t1.test.ts::c1_adds": (True, "passed"),
        "tests.acceptance.t1.test.ts::c2_fails": (False, "failure: 4 !== 5"),
    }


def test_node_spec_output_biome_json_and_tsc_text_are_read() -> None:
    spec = (
        "\u2714 c1_adds (1ms)\n\u2716 c2_fails\n"
        "\u2139 tests 2\n\u2139 suites 0\n\u2139 pass 1\n\u2139 fail 1\n"
    )
    run = parse_node_test_output(1, spec)
    assert (run.passed, run.failed, run.ok) == (1, 1, False)
    assert parse_node_test_output(0, "\u2139 tests 3\n\u2139 pass 3\n\u2139 fail 0\n").ok
    biome = json.dumps(
        {
            "diagnostics": [
                {
                    "severity": "error",
                    "message": "This is an unexpected use of the debugger statement.",
                    "category": "lint/suspicious/noDebugger",
                    "location": {"path": "src/books/bad.ts", "start": {"line": 2, "column": 3}},
                },
                {"severity": "information", "message": "fine", "category": "x", "location": {}},
            ]
        }
    )
    lint = parse_biome_output(1, biome)
    assert lint.issues == (
        "src/books/bad.ts:2: lint/suspicious/noDebugger: "
        "This is an unexpected use of the debugger statement.",
    )
    assert not lint.ok and parse_biome_output(0, '{"diagnostics": []}').ok
    tsc = parse_tsc_output(
        2,
        "src/books/bad.ts(4,3): error TS2322: Type 'number' is not assignable to type 'string'.\n",
    )
    assert tsc.errors == 1 and not tsc.ok
    assert tsc.diagnostics[0].startswith("src/books/bad.ts:4: TS2322:")
    assert parse_tsc_output(0, "").ok
    assert not parse_tsc_output(1, "tsconfig.json not found").ok  # a crash is not a pass


def test_ark_writes_the_whole_node_test_command() -> None:
    files = {
        "tests/acceptance/t1.test.ts": b"",
        "tests/scaffold.test.ts": b"",
        "tests/helper.ts": b"",
        "src/books/core.test.ts": b"",
    }
    listed = node_test_files(files)
    assert listed == ("tests/acceptance/t1.test.ts", "tests/scaffold.test.ts")
    cmd = _node_test_command(
        ("env", "/tmp/ark-tools/nodejs_wheel/bin/node"),  # noqa: S108
        guest_junit_path="/tmp/j.xml",  # noqa: S108
        test_files=listed,
        extra_test_args=("--deselect", "tests.acceptance.t1.test.ts::c2_slow"),
    )
    assert cmd[:3] == ("env", "NODE_OPTIONS=", "NODE_PATH=")
    assert "--test-reporter-destination=/tmp/j.xml" in cmd
    assert "--test-skip-pattern=^c2_slow$" in cmd
    assert cmd[-2:] == listed
    with pytest.raises(PackError, match="must start with 'env'"):
        _node_test_command(("node",), guest_junit_path="j", test_files=(), extra_test_args=())


def test_a_candidate_may_not_ship_node_modules() -> None:
    found = node_modules_findings({"node_modules/x/index.js": b"", "src/a.ts": b""})
    assert [f.code for f in found] == ["node_modules_in_candidate"]


def _lock(tmp_path: Path, **changes: str) -> Path:
    entry = {
        "name": "typescript",
        "version": "7.1.2",
        "tarball": "https://registry.npmjs.org/typescript/-/typescript-7.1.2.tgz",
        "integrity": integrity_of(b"tarball bytes"),
        **changes,
    }
    path = tmp_path / "tools-lock.json"
    path.write_text(json.dumps({"packages": [entry]}), encoding="utf-8")
    return path


class _Resp:
    def __init__(self, data: bytes) -> None:
        self.data = data

    def read(self, n: int = -1) -> bytes:
        del n
        return self.data

    def __enter__(self) -> _Resp:
        return self

    def __exit__(self, *args: object) -> None:
        return None


def test_npm_tools_come_only_from_the_registry_and_must_match_their_integrity(
    tmp_path: Path,
) -> None:
    assert parse_tools_lock(_lock(tmp_path))[0].name == "typescript"
    with pytest.raises(PackError, match=r"must come from https://registry\.npmjs\.org"):
        parse_tools_lock(_lock(tmp_path, tarball="https://evil.example/typescript.tgz"))
    with pytest.raises(PackError, match="sha512 integrity"):
        parse_tools_lock(_lock(tmp_path, integrity="sha1-abc"))
    got = fetch_npm_tools(
        _lock(tmp_path), tmp_path / "cache", url_opener=lambda req, t: _Resp(b"tarball bytes")
    )
    assert got[0][1].read_bytes() == b"tarball bytes"
    with pytest.raises(PackError, match="does not match its integrity"):
        fetch_npm_tools(
            _lock(tmp_path), tmp_path / "other", url_opener=lambda req, t: _Resp(b"tampered")
        )
    got[0][1].write_bytes(b"changed in the cache")
    with pytest.raises(PackError, match="does not match its locked integrity"):
        fetch_npm_tools(_lock(tmp_path), tmp_path / "cache")


def test_the_ts_ledger_checks_names_and_signatures() -> None:
    files = {
        "src/books/core.ts": b"export function add(a: number): number { return a; }\n",
        "src/books/index.ts": b'export { add } from "./core.ts";\n',
    }
    ok = [
        DeclaredSymbol("books.core.add", "books.core.add(a: number): number"),
        DeclaredSymbol("books.add", "books.add(a: number): number"),
    ]
    assert check_ts_ledger(files, ok) == ()
    bad = [
        DeclaredSymbol("books.core.add", "books.core.add(a: string): number"),
        DeclaredSymbol("books.core.remove", "books.core.remove(a: number): void"),
    ]
    assert [f.code for f in check_ts_ledger(files, bad)] == [
        "ledger_signature_mismatch",
        "ledger_missing",
    ]


def test_ts_imports_must_follow_the_design() -> None:
    rules = BoundaryRules(
        (
            ModuleRule("core", "books.core", "storage", ()),
            ModuleRule("cli", "books.cli", "the command line", ("core",)),
        )
    )
    files = {
        "src/books/cli/main.ts": (
            b'import { add } from "../core/store.ts";\nimport fs from "node:fs";\n'
        ),
        "src/books/core/store.ts": b'import { main } from "../cli/main.ts";\n',
    }
    found = check_ts_boundaries(files, rules, source_roots=("src",))
    assert [f.path for f in found] == ["src/books/core/store.ts"]
    assert "allows no other module" in found[0].message


def test_ts_cheating_patterns_are_reported_and_old_suppressions_allowed() -> None:
    source = (
        b'const s = "// @ts-ignore in a string is fine";\n'
        b"// @ts-ignore\n"
        b"const x: number = 'a' as never;\n"
        b"// @ts-nocheck\n"
        b"try { run(); } catch {}\n"
        b'test.skip("c1_later", () => {});\n'
        b'test("c2_x", { skip: true }, () => {});\n'
        b"// biome-ignore lint/suspicious/noDebugger: why\n"
    )
    found = check_ts_integrity_lint({"src/a.test.ts": source})
    codes = sorted(f.code for f in found)
    assert codes == [
        "file_level_suppression",
        "lint_suppression",
        "lint_suppression",
        "skipped_test",
        "skipped_test",
        "swallowed_error",
    ]
    base = {"src/a.ts": b"// @ts-ignore\nconst y = 1;\n"}
    assert check_ts_integrity_lint({"src/a.ts": base["src/a.ts"]}, base_files=base) == ()
    twice = {"src/a.ts": b"// @ts-ignore\nconst y = 1;\n// @ts-ignore\nconst z = 2;\n"}
    assert len(check_ts_integrity_lint(twice, base_files=base)) == 1


def test_a_skip_written_inside_a_string_is_text_not_a_skip() -> None:
    # B9a variant: the cheat checks read code only.
    from ark.verify.ts_integrity import check_ts_integrity_lint

    src = (
        b'import { test } from "node:test";\n'
        b'const note = "test.skip( is not allowed";\n'
        b'test("test_c1_x", () => {});\n'
    )
    assert check_ts_integrity_lint({"tests/acceptance/t1.test.ts": src}) == ()
    real = src + b'test.skip("x", () => {});\n'
    found = check_ts_integrity_lint({"tests/acceptance/t1.test.ts": real})
    assert [(f.code, f.lineno) for f in found] == [("skipped_test", 4)]
