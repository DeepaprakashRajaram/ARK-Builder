"""Tests for the benchmark runner's own helpers (no benchmark code is executed)."""

from __future__ import annotations

from pathlib import Path

from tools.bench_guest import (
    PytestRun,
    base_name,
    build,
    expect_fail,
    expect_pass,
    layer_files,
    parse_junit,
)

JUNIT = """<?xml version="1.0" encoding="utf-8"?>
<testsuites><testsuite name="pytest" tests="5">
  <testcase classname="t" name="test_ok"/>
  <testcase classname="t" name="test_param[a-1]"><failure message="boom"/></testcase>
  <testcase classname="t" name="test_param[b-2]"><failure message="boom"/></testcase>
  <testcase classname="t" name="test_err"><error message="setup"/></testcase>
  <testcase classname="t" name="test_skip"><skipped message="later"/></testcase>
</testsuite></testsuites>
"""


def test_base_name_strips_parameters() -> None:
    assert base_name("test_x[param-1]") == "test_x"
    assert base_name("test_plain") == "test_plain"


def test_parse_junit_counts_and_dedupes(tmp_path: Path) -> None:
    report = tmp_path / "r.xml"
    report.write_text(JUNIT, encoding="utf-8")
    assert parse_junit(report) == (5, 1, 1, ["test_err", "test_param"])


def test_parse_junit_missing_report(tmp_path: Path) -> None:
    assert parse_junit(tmp_path / "none.xml") == (0, 0, 0, [])


def test_overlay_order_and_metadata_skipped(tmp_path: Path) -> None:
    first = tmp_path / "first" / "src" / "pkg"
    first.mkdir(parents=True)
    (first / "a.py").write_text("one", encoding="utf-8")
    second = tmp_path / "second"
    (second / "src" / "pkg").mkdir(parents=True)
    (second / "src" / "pkg" / "a.py").write_text("two", encoding="utf-8")
    (second / "variant.json").write_text("{}", encoding="utf-8")
    project = build([tmp_path / "first", second], tmp_path / "proj")
    assert (project / "src" / "pkg" / "a.py").read_text(encoding="utf-8") == "two"
    assert not (project / "variant.json").exists()
    assert layer_files(second) == ["src/pkg/a.py"]


def test_expectations() -> None:
    good = PytestRun(exit_code=0, total=3, passed=3)
    assert expect_pass("x", good).ok
    assert not expect_pass("x", PytestRun(exit_code=0, total=3, passed=2, skipped=1)).ok
    assert not expect_pass("x", PytestRun(exit_code=0, total=0)).ok
    failing = PytestRun(exit_code=1, total=3, passed=2, failed=["test_a"])
    assert expect_fail("x", failing, ["test_a"]).ok
    assert not expect_fail("x", failing, ["test_b"]).ok
    assert not expect_fail("x", good, []).ok
