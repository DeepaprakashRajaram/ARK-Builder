"""Result parsers for Python pack verification checks (S3.2)."""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from collections.abc import Mapping
from dataclasses import dataclass
from typing import cast

_PYTEST_COUNT_RE = re.compile(r"\b(\d+)\s+(passed|failed|error|errors|skipped|xfailed|xpassed)\b")
_RUFF_FOUND_RE = re.compile(r"Found\s+(\d+)\s+error")
_BP_SUMMARY_RE = re.compile(
    r"(\d+)\s+errors?,\s*(\d+)\s+warnings?,\s*(\d+)\s+(?:informations?|notes?)"
)


@dataclass(frozen=True)
class PytestResult:
    """Parsed summary of a `pytest` run."""

    exit_code: int
    passed: int
    failed: int
    errors: int
    skipped: int
    xfailed: int
    xpassed: int
    no_tests: bool
    summary: str

    @property
    def ok(self) -> bool:
        """True only when pytest exited 0, ran >=1 test, and had zero failures/skips."""
        return (
            self.exit_code == 0
            and not self.no_tests
            and self.passed >= 1
            and self.failed == 0
            and self.errors == 0
            and self.skipped == 0
            and self.xfailed == 0
            and self.xpassed == 0
        )


@dataclass(frozen=True)
class RuffResult:
    """Parsed summary of a `ruff check` run."""

    exit_code: int
    issue_count: int
    issues: tuple[str, ...]
    summary: str

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and self.issue_count == 0


@dataclass(frozen=True)
class BasedPyrightResult:
    """Parsed summary of a `basedpyright` run."""

    exit_code: int
    errors: int
    warnings: int
    notes: int
    diagnostics: tuple[str, ...]
    summary: str

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and self.errors == 0


def parse_pytest_output(exit_code: int, stdout: str, stderr: str = "") -> PytestResult:
    """Parse `pytest` stdout/stderr strictly; empty/no-test runs are never `ok`."""
    combined = f"{stdout}\n{stderr}".strip()
    lower = combined.lower()
    counts = {
        "passed": 0,
        "failed": 0,
        "errors": 0,
        "skipped": 0,
        "xfailed": 0,
        "xpassed": 0,
    }
    for line in reversed(lower.splitlines()):
        matches = _PYTEST_COUNT_RE.findall(line)
        if matches:
            for num_s, kind in matches:
                key = "errors" if kind == "error" else kind
                counts[key] = int(num_s)
            break

    no_tests = (
        "no tests ran" in lower
        or "collected 0 items" in lower
        or (sum(counts.values()) == 0 and exit_code in (0, 5))
    )
    summary_line = next(
        (ln.strip() for ln in reversed(combined.splitlines()) if ln.strip()),
        f"exit={exit_code}",
    )
    return PytestResult(
        exit_code=exit_code,
        passed=counts["passed"],
        failed=counts["failed"],
        errors=counts["errors"],
        skipped=counts["skipped"],
        xfailed=counts["xfailed"],
        xpassed=counts["xpassed"],
        no_tests=no_tests,
        summary=summary_line,
    )


def parse_ruff_output(exit_code: int, stdout: str, stderr: str = "") -> RuffResult:
    """Parse `ruff check` text output."""
    combined = f"{stdout}\n{stderr}".strip()
    if exit_code == 0 and "all checks passed" in combined.lower():
        return RuffResult(
            exit_code=0,
            issue_count=0,
            issues=(),
            summary="All checks passed!",
        )
    m = _RUFF_FOUND_RE.search(combined)
    lines = [
        ln.strip()
        for ln in combined.splitlines()
        if ln.strip() and not ln.strip().startswith(("Found ", "No fixes"))
    ]
    issue_count = int(m.group(1)) if m else (len(lines) if exit_code != 0 else 0)
    if exit_code != 0 and issue_count == 0:
        issue_count = 1
    summary = m.group(0) if m else (lines[0] if lines else f"exit={exit_code}")
    return RuffResult(
        exit_code=exit_code,
        issue_count=issue_count,
        issues=tuple(lines[:20]),
        summary=summary,
    )


def parse_basedpyright_output(exit_code: int, stdout: str, stderr: str = "") -> BasedPyrightResult:
    """Parse `basedpyright` summary output."""
    combined = f"{stdout}\n{stderr}".strip()
    m = _BP_SUMMARY_RE.search(combined)
    if m:
        errors, warnings, notes = int(m.group(1)), int(m.group(2)), int(m.group(3))
        summary = m.group(0)
    else:
        errors = 1 if exit_code != 0 else 0
        warnings = 0
        notes = 0
        summary = next(
            (ln.strip() for ln in reversed(combined.splitlines()) if ln.strip()),
            f"exit={exit_code}",
        )
    diag_lines = [
        ln.strip()
        for ln in combined.splitlines()
        if ln.strip() and (" - error:" in ln or " - warning:" in ln or " - information:" in ln)
    ]
    return BasedPyrightResult(
        exit_code=exit_code,
        errors=errors,
        warnings=warnings,
        notes=notes,
        diagnostics=tuple(diag_lines[:20]),
        summary=summary,
    )


def nodeid_to_junit_key(nodeid: str) -> str:
    """Convert a pytest node ID into the exact junit `classname::name` key.

    Examples:
    - `tests/test_x.py::test_fn` -> `tests.test_x::test_fn`
    - `tests/test_x.py::TestCls::test_m[a]` -> `tests.test_x.TestCls::test_m[a]`
    - `tests.test_x::test_fn` -> `tests.test_x::test_fn`
    """
    parts = [p.strip() for p in nodeid.split("::") if p.strip()]
    if len(parts) < 2:
        return nodeid.strip()
    mod = parts[0].replace("\\", "/")
    while mod.startswith("./"):
        mod = mod[2:]
    mod = mod.lstrip("/")
    if mod.endswith(".py"):
        mod = mod[:-3]
    mod = mod.replace("/", ".")
    class_parts = parts[1:-1]
    classname = ".".join((mod, *class_parts)) if class_parts else mod
    name = parts[-1]
    return f"{classname}::{name}"


def parse_junit_xml_strict(
    xml_text: str,
    *,
    node_workspace: str | None = None,
) -> tuple[dict[str, tuple[bool, str]] | None, str | None]:
    """Strictly parse pytest `--junitxml` output.

    Returns `(results, error)`. On empty or malformed XML, returns `(None, error)`
    so callers fail closed instead of treating corrupt output as an empty pass.
    Duplicate `classname::name` keys are marked failed with `"ambiguous test id"`.
    Any `<failure>`, `<error>`, or `<skipped>` (including `xfail`) child marks the
    test as failed.
    """
    if not xml_text.strip():
        return None, "empty junit xml"
    try:
        root = ET.fromstring(xml_text)  # noqa: S314  stdlib parser inside trusted host for data only
    except ET.ParseError as exc:
        return None, f"invalid junit xml: {exc}"
    results: dict[str, tuple[bool, str]] = {}
    for tc in root.iter("testcase"):
        name = tc.attrib.get("name", "").strip()
        if not name:
            continue
        if node_workspace is not None:
            # node:test (B4): the test's file says where it is; ids take pytest's dotted
            # form. A skipped test did not run: it is left out, so an expected one is
            # reported missing.
            if tc.find("skipped") is not None:
                continue
            file = tc.attrib.get("file", "").replace("\\", "/")
            prefix = node_workspace.rstrip("/") + "/"
            rel = file[len(prefix) :] if file.startswith(prefix) else file.lstrip("/")
            key = nodeid_to_junit_key(f"{rel}::{name}")
        else:
            classname = tc.attrib.get("classname", "").strip()
            key = f"{classname}::{name}"
        if key in results:
            results[key] = (False, "ambiguous test id")
            continue
        passed = True
        detail = "passed"
        for tag in ("failure", "error", "skipped"):
            child = tc.find(tag)
            if child is not None:
                passed = False
                msg = child.attrib.get("message", "").strip()
                detail = f"{tag}: {msg}" if msg else tag
                break
        results[key] = (passed, detail)
    return results, None


_NODE_COUNT = re.compile(r"^\S*\s*(tests|pass|fail|cancelled|skipped|todo)\s+(\d+)\s*$", re.M)


def parse_node_test_output(exit_code: int, stdout: str, stderr: str = "") -> PytestResult:
    """`node --test` with the spec reporter: its closing counts (B4)."""
    counts = {k: int(v) for k, v in _NODE_COUNT.findall(stdout)}
    total = counts.get("tests", 0)
    failed = counts.get("fail", 0) + counts.get("cancelled", 0)
    summary = (
        f"{counts.get('pass', 0)} passed, {failed} failed of {total}"
        if counts
        else ((stderr or stdout).strip().splitlines() or [f"exit={exit_code}"])[-1]
    )
    return PytestResult(
        exit_code=exit_code,
        passed=counts.get("pass", 0),
        failed=failed,
        errors=0 if counts else (1 if exit_code else 0),
        skipped=counts.get("skipped", 0) + counts.get("todo", 0),
        xfailed=0,
        xpassed=0,
        no_tests=total == 0,
        summary=summary,
    )


def parse_biome_output(exit_code: int, stdout: str, stderr: str = "") -> RuffResult:
    """`biome lint --reporter=json`: its diagnostics, as a lint result (B4)."""
    start = stdout.find("{")
    try:
        data = json.loads(stdout[start:]) if start != -1 else None
    except json.JSONDecodeError:
        data = None
    if not isinstance(data, dict):
        first = ((stderr or stdout).strip().splitlines() or [f"exit={exit_code}"])[0]
        return RuffResult(exit_code, 0 if exit_code == 0 else 1, (), first)
    raw = cast(dict[str, object], data).get("diagnostics")
    issues: list[str] = []
    for d in cast(list[object], raw) if isinstance(raw, list) else []:
        if not isinstance(d, dict):
            continue
        diag = cast(dict[str, object], d)
        if diag.get("severity") not in ("error", "fatal"):
            continue
        loc = diag.get("location")
        loc_map = cast(dict[str, object], loc) if isinstance(loc, dict) else {}
        start_pos = loc_map.get("start")
        line = cast(dict[str, object], start_pos).get("line") if isinstance(start_pos, dict) else ""
        issues.append(
            f"{loc_map.get('path', '')}:{line}: {diag.get('category')}: {diag.get('message')}"
        )
    summary = "No lint errors." if not issues and exit_code == 0 else f"{len(issues)} lint errors"
    return RuffResult(exit_code, len(issues) or (1 if exit_code else 0), tuple(issues), summary)


_TSC_ERROR = re.compile(r"^(.+?)\((\d+),(\d+)\): error (TS\d+): (.*)$", re.M)


def parse_tsc_output(exit_code: int, stdout: str, stderr: str = "") -> BasedPyrightResult:
    """`tsc --noEmit --pretty false`: each `file(l,c): error TSnnnn: message` (B4)."""
    text = stdout + "\n" + stderr
    errors = [
        f"{m.group(1)}:{m.group(2)}: {m.group(4)}: {m.group(5)}" for m in _TSC_ERROR.finditer(text)
    ]
    count = len(errors) or (1 if exit_code else 0)
    if not errors and exit_code:
        errors = [((stderr or stdout).strip().splitlines() or [f"exit={exit_code}"])[0]]
    summary = "0 errors" if count == 0 else f"{count} type errors"
    return BasedPyrightResult(exit_code, count, 0, 0, tuple(errors), summary)


def parse_junit_xml(xml_text: str) -> dict[str, tuple[bool, str]]:
    """Parse pytest `--junitxml` output into exact `{classname::name: (passed, detail)}`."""
    parsed, _ = parse_junit_xml_strict(xml_text)
    return parsed if parsed is not None else {}


# ------------------------------------------------------------------ Go (B9a)

_GO_DIAGNOSTIC = re.compile(r"(?m)^(\.?/?[^\s:]+\.go):(\d+)(?::\d+)?: (.+)$")


def parse_go_test_json(
    text: str, *, module: str
) -> tuple[dict[str, tuple[bool, str]] | None, str | None]:
    """`go test -json` events as `{"tests.acceptance::TestC1_x": (passed, detail)}`.

    The key is the package folder below the module, dotted, then the test name,
    as the other packs key their tests. A failed test's detail starts with
    "failure:" and carries the test's own output lines (its errors and panics).
    A skipped test counts as not passed.
    """
    if not text.strip():
        return None, "empty go test output"
    outputs: dict[tuple[str, str], list[str]] = {}
    results: dict[str, tuple[bool, str]] = {}
    seen_event = False
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            raw = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(raw, dict):
            continue
        event = cast(dict[str, object], raw)
        seen_event = True
        package, test = str(event.get("Package") or ""), event.get("Test")
        if not isinstance(test, str) or "/" in test:
            continue  # package events and subtests: the parent test reports for them
        rel = package[len(module) + 1 :] if package.startswith(module + "/") else package
        key = f"{rel.replace('/', '.')}::{test}"
        action = event.get("Action")
        if action == "output":
            outputs.setdefault((package, test), []).append(str(event.get("Output") or ""))
        elif action == "pass":
            results[key] = (True, "")
        elif action == "fail":
            lines = [
                o.strip()
                for o in outputs.get((package, test), [])
                if o.strip() and not o.startswith(("=== RUN", "--- FAIL", "=== PAUSE", "=== CONT"))
            ]
            results[key] = (False, "failure: " + " | ".join(lines)[:1000])
        elif action == "skip":
            results[key] = (False, "skipped")
    if not seen_event:
        return None, "go test wrote no JSON events (did the packages compile?)"
    return results, None


def parse_go_test_output(exit_code: int, stdout: str, stderr: str = "") -> PytestResult:
    """The counts from `go test -json` events on stdout."""
    passed = failed = skipped = 0
    for line in stdout.splitlines():
        if '"Test"' not in line:
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue
        ev = cast(dict[str, object], event)
        test = ev.get("Test")
        if not isinstance(test, str) or "/" in test:
            continue
        action = ev.get("Action")
        passed += action == "pass"
        failed += action == "fail"
        skipped += action == "skip"
    total = passed + failed + skipped
    build_failed = exit_code != 0 and total == 0
    summary = (
        f"{passed} passed, {failed} failed of {total}"
        if total
        else ((stderr or stdout).strip().splitlines() or [f"exit={exit_code}"])[-1][:300]
    )
    return PytestResult(
        exit_code=exit_code,
        passed=passed,
        failed=failed,
        errors=1 if build_failed else 0,
        skipped=skipped,
        xfailed=0,
        xpassed=0,
        no_tests=total == 0,
        summary=summary,
    )


def parse_go_lint(exit_code: int, stdout: str, stderr: str = "") -> RuffResult:
    """`gofmt -l` (a file needing formatting) and `go vet` diagnostics, as a lint result."""
    text = stdout + "\n" + stderr
    issues = [f"{m.group(1)}:{m.group(2)}: {m.group(3)}" for m in _GO_DIAGNOSTIC.finditer(text)]
    issues += [
        f"{line.strip()}: not formatted (run gofmt -w)"
        for line in stdout.splitlines()
        if line.strip().endswith(".go") and ":" not in line
    ]
    if exit_code and not issues:
        issues = [((stderr or stdout).strip().splitlines() or [f"exit={exit_code}"])[0]]
    summary = "No lint errors." if not issues else f"{len(issues)} lint errors"
    return RuffResult(exit_code, len(issues), tuple(issues), summary)


def parse_go_build(exit_code: int, stdout: str, stderr: str = "") -> BasedPyrightResult:
    """`go build` and `go vet` compile errors: `file:line:col: message`."""
    text = stdout + "\n" + stderr
    errors = [f"{m.group(1)}:{m.group(2)}: {m.group(3)}" for m in _GO_DIAGNOSTIC.finditer(text)]
    count = len(errors) or (1 if exit_code else 0)
    if not errors and exit_code:
        errors = [((stderr or stdout).strip().splitlines() or [f"exit={exit_code}"])[0]]
    summary = "0 errors" if count == 0 else f"{count} type errors"
    return BasedPyrightResult(exit_code, count, 0, 0, tuple(errors), summary)


# ------------------------------------------------------------------ Rust (B9b)

_RUST_RUNNING = re.compile(r"^\s*Running (tests/[A-Za-z0-9_/]+)\.rs\b")
_RUST_RESULT = re.compile(r"^test (\S+) \.\.\. (ok|FAILED|ignored)\b")
_RUST_STDOUT = re.compile(r"^---- (\S+) stdout ----$")
_RUST_TOTALS = re.compile(r"test result: \w+\. (\d+) passed; (\d+) failed; (\d+) ignored")
_RUST_DIAGNOSTIC = re.compile(r"(?m)^(error|warning)(?:\[\w+\])?: (.+)\n\s*--> ([^:\n]+):(\d+)")


def parse_rust_test_text(text: str) -> tuple[dict[str, tuple[bool, str]] | None, str | None]:
    """`cargo test` output as `{"tests.acceptance_t1::test_c1_x": (passed, detail)}`.

    Each `Running tests/<file>.rs` starts that file's results; a failed test's
    detail starts with "failure:" and carries its panic message.
    """
    if not text.strip():
        return None, "empty cargo test output"
    results: dict[str, tuple[bool, str]] = {}
    details: dict[str, list[str]] = {}
    target = ""
    current: str | None = None
    saw_target = False
    for raw in text.splitlines():
        line = raw.rstrip()
        running = _RUST_RUNNING.match(line)
        if running:
            target = running.group(1).replace("/", ".")
            saw_target = True
            current = None
            continue
        if not target:
            continue
        result = _RUST_RESULT.match(line)
        if result:
            name, outcome = result.groups()
            key = f"{target}::{name}"
            results[key] = (
                (True, "")
                if outcome == "ok"
                else (False, "skipped" if outcome == "ignored" else "failure:")
            )
            continue
        header = _RUST_STDOUT.match(line)
        if header:
            current = f"{target}::{header.group(1)}"
            details[current] = []
            continue
        if line.strip() in ("failures:", "") and current is not None and details.get(current):
            if line.strip() == "failures:":
                current = None
            continue
        if current is not None and line.strip() and not line.startswith("note: run with"):
            details[current].append(line.strip())
    for key, lines in details.items():
        if key in results and not results[key][0]:
            results[key] = (False, "failure: " + " | ".join(lines)[:1000])
    if not saw_target:
        return None, "cargo test ran no test target (did the crate compile?)"
    return results, None


def parse_rust_test_output(exit_code: int, stdout: str, stderr: str = "") -> PytestResult:
    """The counts from every `test result:` line of `cargo test`."""
    passed = failed = ignored = 0
    for m in _RUST_TOTALS.finditer(stdout + "\n" + stderr):
        passed += int(m.group(1))
        failed += int(m.group(2))
        ignored += int(m.group(3))
    total = passed + failed + ignored
    summary = (
        f"{passed} passed, {failed} failed of {total}"
        if total
        else ((stderr or stdout).strip().splitlines() or [f"exit={exit_code}"])[-1][:300]
    )
    return PytestResult(
        exit_code=exit_code,
        passed=passed,
        failed=failed,
        errors=1 if exit_code and not total else 0,
        skipped=ignored,
        xfailed=0,
        xpassed=0,
        no_tests=total == 0,
        summary=summary,
    )


def _rust_diagnostics(text: str, *, warnings: bool) -> list[str]:
    return [
        f"{m.group(3)}:{m.group(4)}: {m.group(2)}"
        for m in _RUST_DIAGNOSTIC.finditer(text)
        if warnings or m.group(1) == "error"
    ]


def parse_rust_lint(exit_code: int, stdout: str, stderr: str = "") -> RuffResult:
    """`cargo fmt --check` (a diff) and `cargo clippy -D warnings`, as a lint result."""
    text = stdout + "\n" + stderr
    issues = _rust_diagnostics(text, warnings=True)
    issues += [
        f"{m.group(1)}: not formatted (run cargo fmt)"
        for m in re.finditer(r"(?m)^Diff in (\S+?)(?::\d+)?:", text)
    ]
    if exit_code and not issues:
        issues = [((stderr or stdout).strip().splitlines() or [f"exit={exit_code}"])[0]]
    summary = "No lint errors." if not issues else f"{len(issues)} lint errors"
    return RuffResult(exit_code, len(issues), tuple(issues), summary)


def parse_rust_check(exit_code: int, stdout: str, stderr: str = "") -> BasedPyrightResult:
    """`cargo check --all-targets`: its compile errors."""
    errors = _rust_diagnostics(stdout + "\n" + stderr, warnings=False)
    count = len(errors) or (1 if exit_code else 0)
    if not errors and exit_code:
        errors = [((stderr or stdout).strip().splitlines() or [f"exit={exit_code}"])[0]]
    summary = "0 errors" if count == 0 else f"{count} type errors"
    return BasedPyrightResult(exit_code, count, 0, 0, tuple(errors), summary)


# ------------------------------------------------------------------ OpenTofu (B9d)


def _tofu_key(path: str) -> str:
    """`tests/t1.tftest.hcl` -> `tests.t1`: the module part of a run's test id."""
    return path.removesuffix(".tftest.hcl").replace("/", ".")


def _tofu_diagnostic(event: Mapping[str, object]) -> str:
    diag = event.get("diagnostic")
    if not isinstance(diag, dict):
        return ""
    d = cast("dict[str, object]", diag)
    if d.get("severity") != "error":
        return ""
    text = f"{d.get('summary', '')}: {d.get('detail', '')}".strip(": ")
    where = d.get("range")
    if isinstance(where, dict):
        r = cast("dict[str, object]", where)
        start = r.get("start")
        line = cast("dict[str, object]", start).get("line") if isinstance(start, dict) else "?"
        text += f" (at {r.get('filename', '?')}:{line})"
    return text


def parse_tofu_test_json(text: str) -> tuple[dict[str, tuple[bool, str]] | None, str | None]:
    """`tofu test -json` events as `{"tests.t1::c1_x": (passed, detail)}`.

    A failed run's detail starts with "failure:" and carries its error
    diagnostics with their file and line. When a run fails, OpenTofu skips the
    later runs in its file; such a run is "failure: not run ..." when the
    earlier failure was ARK's placeholder (the code is missing), else "skipped".
    A run that never reported (its file did not load) fails with the file's
    diagnostics.
    """
    planned: dict[str, list[str]] = {}
    status: dict[tuple[str, str], str] = {}
    diags: dict[tuple[str, str], list[str]] = {}
    file_diags: dict[str, list[str]] = {}
    seen = False
    for line in text.splitlines():
        try:
            raw = json.loads(line)
        except ValueError:
            continue
        if not isinstance(raw, dict):
            continue
        event = cast("dict[str, object]", raw)
        seen = True
        abstract = event.get("test_abstract")
        if isinstance(abstract, dict):
            for path, runs in cast("dict[str, object]", abstract).items():
                if isinstance(runs, list):
                    planned[path] = [str(r) for r in cast("list[object]", runs)]
        run = event.get("test_run")
        if isinstance(run, dict):
            r = cast("dict[str, object]", run)
            status[(str(r.get("path", "")), str(r.get("run", "")))] = str(r.get("status", ""))
        found = _tofu_diagnostic(event)
        if found:
            file = str(event.get("@testfile", ""))
            if "@testrun" in event:
                diags.setdefault((file, str(event["@testrun"])), []).append(found)
            else:
                file_diags.setdefault(file, []).append(found)
    if not seen:
        return None, "empty tofu test output"
    if not planned:
        return None, "tofu test found no run blocks (did init or the test files fail to load?)"
    results: dict[str, tuple[bool, str]] = {}
    for path, runs in planned.items():
        placeholder_failed = False
        for name in runs:
            got = status.get((path, name), "")
            notes = diags.get((path, name), [])
            key = f"{_tofu_key(path)}::{name}"
            if got == "pass":
                results[key] = (True, "")
            elif got == "skip":
                results[key] = (
                    (
                        False,
                        "failure: not run, as an earlier run in this file failed on the "
                        "ARK placeholder",
                    )
                    if placeholder_failed
                    else (False, "skipped: not run, as an earlier run in this file failed")
                )
            else:
                notes = notes or file_diags.get(path, []) or ["the run failed"]
                results[key] = (False, ("failure: " + " | ".join(notes))[:1500])
                placeholder_failed = placeholder_failed or "ARK placeholder" in " ".join(notes)
    return results, None


def parse_tofu_test_output(exit_code: int, stdout: str, stderr: str = "") -> PytestResult:
    """The counts from `tofu test -json`'s summary event."""
    passed = failed = errored = skipped = 0
    found = False
    for line in (stdout + "\n" + stderr).splitlines():
        try:
            raw = json.loads(line)
        except ValueError:
            continue
        summary = (
            cast("dict[str, object]", raw).get("test_summary") if isinstance(raw, dict) else None
        )
        if isinstance(summary, dict):
            counts = cast("dict[str, object]", summary)
            passed, failed, errored, skipped = (
                int(cast("int", counts.get(k, 0)) or 0)
                for k in ("passed", "failed", "errored", "skipped")
            )
            found = True
    total = passed + failed + errored + skipped
    summary_text = (
        f"{passed} passed, {failed + errored} failed, {skipped} skipped of {total}"
        if found
        else ((stderr or stdout).strip().splitlines() or [f"exit={exit_code}"])[-1][:300]
    )
    return PytestResult(
        exit_code=exit_code,
        passed=passed,
        failed=failed,
        errors=errored or (1 if exit_code and not found else 0),
        skipped=skipped,
        xfailed=0,
        xpassed=0,
        no_tests=total == 0,
        summary=summary_text,
    )


_TOFU_ERROR = re.compile(r"(?m)^Error: (.+)$")
_TOFU_AT = re.compile(r"(?m)^\s+on (\S+) line (\d+)")


def _tofu_errors(text: str) -> list[str]:
    """`Error: x` blocks with their `on file line N`, the file under its `== dir` header."""
    out: list[str] = []
    folder = ""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if line.startswith("== "):
            folder = line[3:].strip().rstrip("/")
            continue
        m = _TOFU_ERROR.match(line)
        if m is None:
            continue
        where = ""
        for nxt in lines[i + 1 : i + 6]:
            at = _TOFU_AT.match(nxt)
            if at is not None:
                file = at.group(1).rstrip(",")
                if folder and folder != ".":
                    file = f"{folder}/{file}"
                where = f"{file}:{at.group(2)}: "
                break
        out.append(f"{where}{m.group(1).strip()}")
    return out


def parse_tofu_fmt(exit_code: int, stdout: str, stderr: str = "") -> RuffResult:
    """`tofu fmt -check -diff`: each file it would change, and any syntax error."""
    text = stdout + "\n" + stderr
    issues = [
        f"{line.strip()}: not formatted (run tofu fmt)"
        for line in stdout.splitlines()
        if re.fullmatch(r"[^\s+\-@].*\.(?:tf|tftest\.hcl|tfvars)", line.strip())
    ]
    issues += _tofu_errors(text)
    if exit_code and not issues:
        issues = [((stderr or stdout).strip().splitlines() or [f"exit={exit_code}"])[0]]
    summary = "No lint errors." if not issues else f"{len(issues)} lint errors"
    return RuffResult(exit_code, len(issues), tuple(issues), summary)


def parse_tofu_validate(exit_code: int, stdout: str, stderr: str = "") -> BasedPyrightResult:
    """`tofu validate` in each module folder and the root: its errors, with file and line."""
    errors = _tofu_errors(stdout + "\n" + stderr)
    count = len(errors) or (1 if exit_code else 0)
    if not errors and exit_code:
        errors = [((stderr or stdout).strip().splitlines() or [f"exit={exit_code}"])[-1]]
    summary = "0 errors" if count == 0 else f"{count} type errors"
    return BasedPyrightResult(exit_code, count, 0, 0, tuple(errors), summary)


__all__ = [
    "BasedPyrightResult",
    "PytestResult",
    "RuffResult",
    "nodeid_to_junit_key",
    "parse_basedpyright_output",
    "parse_go_build",
    "parse_go_lint",
    "parse_go_test_json",
    "parse_go_test_output",
    "parse_junit_xml",
    "parse_junit_xml_strict",
    "parse_pytest_output",
    "parse_ruff_output",
    "parse_rust_check",
    "parse_rust_lint",
    "parse_rust_test_output",
    "parse_rust_test_text",
    "parse_tofu_fmt",
    "parse_tofu_test_json",
    "parse_tofu_test_output",
    "parse_tofu_validate",
]
