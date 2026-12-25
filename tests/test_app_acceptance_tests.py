"""Acceptance tests before each task, with must-fail-first (S4.4, FR-11).

The fail-first runner here runs pytest on the host on this file's own fixture
tests (never model output); ARK's real runner uses the clean sandbox.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path

import pytest
from tests.research_fixtures import Step
from tests.test_app_direction import Flow
from tests.test_app_plan import plan_submission, to_plan_gate

from ark.app.acceptance_tests import (
    PLACEHOLDER,
    AcceptanceStatus,
    FailFirst,
    FailFirstRun,
    check_output_problems,
    pack_fail_first,
    placeholder_files,
    recorded_tests,
    write_acceptance_tests,
)
from ark.app.plan import approved_plan, settle_plan
from ark.domain.approvals import Decision
from ark.domain.ids import RunId
from ark.domain.values import (
    Command,
    Event,
    ExecResult,
    Exited,
    ExportLimits,
    HealthReport,
    NetworkPolicy,
    SandboxSpec,
    StateChange,
    UntrustedArchive,
)
from ark.verify import load_pack
from ark.verify.parsers import parse_junit_xml

GOOD_T1 = """\
from books.core import add, titles


def test_c1_add_then_titles_lists_it(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    add("Dune", "Herbert")
    assert titles() == ["Dune"]


def test_c1_titles_is_empty_at_first(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert titles() == []
"""


def local_fail_first(root: Path) -> tuple[list[Mapping[str, bytes]], FailFirst]:
    seen: list[Mapping[str, bytes]] = []

    def run(files: Mapping[str, bytes]) -> FailFirstRun:
        seen.append(dict(files))
        work = root / f"run{len(seen)}"
        for rel, data in files.items():
            target = work / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        junit = work / "junit.xml"
        env = {**os.environ, "PYTHONPATH": str(work / "src"), "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-q",
                "-p",
                "no:cacheprovider",
                f"--junitxml={junit}",
                "tests",
            ],
            cwd=work,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        results = parse_junit_xml(junit.read_text(encoding="utf-8")) if junit.exists() else None
        return FailFirstRun(results, proc.stdout + proc.stderr)

    return seen, run


def approved(flow: Flow) -> RunId:
    run_id = to_plan_gate(flow)
    flow.decide(run_id, Decision.APPROVE)
    settle_plan(flow.deps, run_id)
    return run_id


def submit(*contents: str) -> Step:
    return Step(submit=[{"content": c} for c in contents], tool="submit_tests")


@pytest.fixture
def flow(tmp_path: Path) -> Flow:
    return Flow(tmp_path)


def test_good_tests_fail_on_placeholders_and_are_recorded(flow: Flow, tmp_path: Path) -> None:
    run_id = approved(flow)
    seen, run = local_fail_first(tmp_path / "ff")
    flow.steps.append(submit(GOOD_T1))
    out = write_acceptance_tests(flow.deps, run_id, "T1", files={}, fail_first=run)
    assert out.status is AcceptanceStatus.RECORDED, flow.replies("submit_tests")
    assert out.tests is not None
    key = "tests.acceptance.test_t1::test_c1_add_then_titles_lists_it"
    assert key in out.tests.expected_tests
    assert set(out.tests.criterion_tests["C1"]) == set(out.tests.expected_tests)
    placeholder = seen[0]["src/books/core.py"].decode()
    assert PLACEHOLDER in placeholder and "def add(title: str, author: str) -> None" in placeholder
    assert "src/books/__init__.py" in seen[0]
    stored = recorded_tests(flow.store.load_events(run_id), "T1")
    assert stored is not None and stored.protected_files == {
        "tests/acceptance/test_t1.py": GOOD_T1.encode()
    }
    assert stored.expected_tests == out.tests.expected_tests


def test_a_test_that_passes_before_the_task_is_sent_back(flow: Flow, tmp_path: Path) -> None:
    run_id = approved(flow)
    _, run = local_fail_first(tmp_path / "ff")
    vacuous = GOOD_T1 + "\n\ndef test_c1_always():\n    assert 1 + 1 == 2\n"
    flow.steps.append(submit(vacuous, GOOD_T1))
    out = write_acceptance_tests(flow.deps, run_id, "T1", files={}, fail_first=run)
    assert out.status is AcceptanceStatus.RECORDED
    first = flow.replies("submit_tests")[0]
    assert "pass before the task is built, so they check nothing: test_c1_always" in first


def test_a_wrong_signature_fails_for_the_wrong_reason(flow: Flow, tmp_path: Path) -> None:
    run_id = approved(flow)
    _, run = local_fail_first(tmp_path / "ff")
    wrong = GOOD_T1.replace('add("Dune", "Herbert")', 'add("Dune")')
    flow.steps.append(submit(*[wrong] * 4))
    out = write_acceptance_tests(flow.deps, run_id, "T1", files={}, fail_first=run)
    assert out.status is AcceptanceStatus.REJECTED
    assert any(
        "fails for another reason than the missing code" in p and "TypeError" in p
        for p in out.problems
    )


@pytest.mark.parametrize(
    ("content", "fragment"),
    [
        (
            GOOD_T1.replace("test_c1_titles_is_empty_at_first", "test_empty"),
            "name each test test_c<N>_",
        ),
        (GOOD_T1.replace("test_c1_", "test_c2_"), "C1 has no test"),
        (
            "from books.cli import main\n\ndef test_c1_x():\n    assert main([]) == 0\n",
            "books.cli.main is not a name",
        ),
        (
            "import requests\n\ndef test_c1_x():\n    assert requests\n",
            "import requests is not the standard",
        ),
        (GOOD_T1 + "\nTOKEN = 'sk-ant-api03-" + "a" * 40 + "'\n", "secret scan would hide"),
        ("import pytest\n\n@pytest.mark.skip\ndef test_c1_x():\n    assert False\n", "skip"),
        ("def test_c1_x(:\n", "not valid Python"),
    ],
)
def test_static_problems_are_reported_without_running(
    flow: Flow, tmp_path: Path, content: str, fragment: str
) -> None:
    run_id = approved(flow)
    seen, run = local_fail_first(tmp_path / "ff")
    flow.steps.append(submit(*[content] * 4))
    out = write_acceptance_tests(flow.deps, run_id, "T1", files={}, fail_first=run)
    assert out.status is AcceptanceStatus.REJECTED
    assert any(fragment in p for p in out.problems), out.problems
    assert seen == []  # never run in the sandbox


def test_a_sandbox_fault_is_not_the_tests_fault(flow: Flow) -> None:
    run_id = approved(flow)
    flow.steps.append(submit(GOOD_T1))
    out = write_acceptance_tests(
        flow.deps,
        run_id,
        "T1",
        files={},
        fail_first=lambda _f: FailFirstRun(None, "", "sandbox did not start"),
    )
    assert out.status is AcceptanceStatus.INFRASTRUCTURE
    assert not any(e.kind == "tests.rejected" for e in flow.store.load_events(run_id))


def test_placeholders_keep_existing_code_and_add_only_missing_names(flow: Flow) -> None:
    run_id = approved(flow)
    plan = approved_plan(flow.deps, flow.store.load_events(run_id))
    assert plan is not None
    existing = {
        "src/books/core.py": b"def add(title: str, author: str) -> None:\n    print(title)\n"
    }
    out = placeholder_files(plan.task("T1"), existing)
    text = out["src/books/core.py"].decode()
    assert "print(title)" in text
    assert text.count("def add(") == 1 and "def titles() -> list[str]:" in text
    assert PLACEHOLDER in text


def test_no_tests_are_written_without_a_standing_plan_approval(flow: Flow) -> None:
    run_id = to_plan_gate(flow)  # shown, not approved
    with pytest.raises(Exception, match="no plan approval stands"):
        write_acceptance_tests(
            flow.deps, run_id, "T1", files={}, fail_first=lambda _f: FailFirstRun(None)
        )


def test_altered_recorded_tests_are_refused(flow: Flow, tmp_path: Path) -> None:
    run_id = approved(flow)
    _, run = local_fail_first(tmp_path / "ff")
    flow.steps.append(submit(GOOD_T1))
    write_acceptance_tests(flow.deps, run_id, "T1", files={}, fail_first=run)
    events = flow.store.load_events(run_id)
    rec = [e for e in events if e.kind == "tests.recorded"][-1]
    forged = Event("tests.recorded", {**rec.payload, "content": GOOD_T1 + "\n# changed\n"})
    record = flow.store.load_run(run_id)
    flow.store.append(
        [forged], StateChange(run_id=run_id, run=None, expected_version=record.version)
    )
    with pytest.raises(ValueError, match="do not match their hash"):
        recorded_tests(flow.store.load_events(run_id), "T1")


# ------------------------------------------------------------------ the sandbox runner

JUNIT = """<?xml version="1.0" encoding="utf-8"?>
<testsuite name="pytest" errors="0" failures="1" skipped="0" tests="1">
  <testcase classname="tests.acceptance.test_t1" name="test_c1_x" time="0.01">
    <failure message="NotImplementedError: ARK placeholder: not built yet">trace</failure>
  </testcase>
</testsuite>"""


class _Sandbox:
    def __init__(self) -> None:
        self.commands: list[Command] = []

    def put(self, archive: bytes) -> None:
        del archive

    def exec(self, cmd: Command) -> ExecResult:
        self.commands.append(cmd)
        if cmd.argv[:1] in (("mv",), ("sh",)):
            return Exited(0, "", "")
        if cmd.argv[:1] == ("cat",):
            if any("ark-guard-" in a for a in cmd.argv):
                outcomes = {"tests.acceptance.test_t1::test_c1_x": False}
                return Exited(
                    0, json.dumps({"version": 1, "tampered": [], "outcomes": outcomes}), ""
                )
            return Exited(0, JUNIT, "")
        if any("pytest" in a for a in cmd.argv):
            return Exited(1, "=== 1 failed in 0.01s ===", "")
        return Exited(0, "", "")

    def get(self, include: object, limits: ExportLimits) -> UntrustedArchive:
        del include, limits
        return UntrustedArchive(b"")

    def set_network(self, policy: NetworkPolicy) -> None:
        del policy

    def destroy(self) -> None:
        pass


class _Provider:
    def __init__(self, fail: Exception | None = None) -> None:
        self.fail = fail
        self.created: list[_Sandbox] = []

    def self_test(self) -> HealthReport:
        return HealthReport(())

    def create(self, spec: SandboxSpec) -> _Sandbox:
        del spec
        if self.fail is not None:
            raise self.fail
        box = _Sandbox()
        self.created.append(box)
        return box

    def reap(self, run_id: RunId) -> list[str]:
        del run_id
        return []


def test_the_sandbox_runner_returns_junit_results_and_the_lint_and_type_output(
    tmp_path: Path,
) -> None:
    wheel = tmp_path / "dummy.whl"
    wheel.write_bytes(b"whl")
    provider = _Provider()
    run = pack_fail_first(
        pack=load_pack(Path(__file__).resolve().parents[1] / "packs" / "python"),
        provider=provider,
        run_id=RunId("r-ff"),
        wheels=(wheel,),
    )
    out = run({"tests/acceptance/test_t1.py": b"def test_c1_x():\n    assert False\n"})
    assert out.infra_error is None
    assert out.results is not None
    ok, detail = out.results["tests.acceptance.test_t1::test_c1_x"]
    assert not ok and "NotImplementedError" in detail
    ran = " ".join(" ".join(c.argv) for c in provider.created[0].commands)
    assert "pytest" in ran and "ruff" in ran and "basedpyright" in ran


def test_the_sandbox_runner_reports_a_sandbox_fault_as_infrastructure(tmp_path: Path) -> None:
    wheel = tmp_path / "dummy.whl"
    wheel.write_bytes(b"whl")
    run = pack_fail_first(
        wheels=(wheel,),
        pack=load_pack(Path(__file__).resolve().parents[1] / "packs" / "python"),
        provider=_Provider(RuntimeError("sbx daemon down")),
        run_id=RunId("r-ff"),
    )
    out = run({})
    assert out.results is None and out.infra_error and "sbx daemon down" in out.infra_error


def test_a_task_with_only_manual_criteria_needs_no_test_session(flow: Flow, tmp_path: Path) -> None:
    plan = plan_submission()
    plan["tasks"].append(
        {
            "id": "T3",
            "title": "Help text",
            "goal": "Readable help.",
            "criteria": ["C3"],
            "depends_on": ["T2"],
            "write_set": ["src/books/cli.py"],
            "provides": [],
            "uses": [],
            "mark": "routine",
            "mark_reason": "wording",
            "instructions": "Improve the argparse help strings.",
        }
    )
    run_id = to_plan_gate(flow, plan)
    flow.decide(run_id, Decision.APPROVE)
    settle_plan(flow.deps, run_id)
    seen, run = local_fail_first(tmp_path / "ff")
    out = write_acceptance_tests(flow.deps, run_id, "T3", files={}, fail_first=run)
    assert out.status is AcceptanceStatus.RECORDED
    assert out.tests is not None and out.tests.protected_files == {} and seen == []
    stored = recorded_tests(flow.store.load_events(run_id), "T3")
    assert stored is not None and stored.expected_tests == ()


def test_the_secret_problem_names_the_line(flow: Flow, tmp_path: Path) -> None:
    run_id = approved(flow)
    _, run = local_fail_first(tmp_path / "ff")
    leaky = GOOD_T1 + '\npassword = "hunter2hunter2"\n'
    flow.steps.append(submit(*[leaky] * 4))
    out = write_acceptance_tests(flow.deps, run_id, "T1", files={}, fail_first=run)
    line = len(GOOD_T1.splitlines()) + 2
    assert any(f"would hide (line {line})" in p for p in out.problems), out.problems


def test_tests_that_pass_on_code_that_does_nothing_are_sent_back(
    flow: Flow, tmp_path: Path
) -> None:
    run_id = approved(flow)
    seen, run = local_fail_first(tmp_path / "ff")
    weak = GOOD_T1.split("\n\n\ndef test_c1_add_then")[0] + (
        "\n\n\ndef test_c1_titles_is_empty_at_first(tmp_path, monkeypatch):\n"
        "    monkeypatch.chdir(tmp_path)\n    assert titles() == []\n"
    )
    flow.steps.append(submit(weak, GOOD_T1))
    out = write_acceptance_tests(flow.deps, run_id, "T1", files={}, fail_first=run)
    assert out.status is AcceptanceStatus.RECORDED
    first = flow.replies("submit_tests")[0]
    assert "C1: every test passes when each function only returns an empty" in first
    trivial = [f for f in seen if b"return []" in f.get("src/books/core.py", b"")]
    assert trivial, "a run with empty-value placeholders was made"
    assert b"return None" in trivial[0]["src/books/core.py"]


def test_only_lint_and_type_findings_in_the_test_file_count() -> None:
    run = FailFirstRun(
        {},
        checks=(
            "tests/acceptance/test_t1.py:3:1: I001 Import block is un-sorted\n"
            "/workspace/src/books/core.py:9:5 - error: placeholder note\n"
            "/workspace/tests/acceptance/test_t1.py:6:28 - error: Type annotation is missing "
            'for parameter "tmp_path" (reportMissingParameterType)\n'
        ),
    )
    problems = check_output_problems(run, "tests/acceptance/test_t1.py")
    assert len(problems) == 1
    assert "I001" in problems[0] and "tmp_path" in problems[0]
    assert "core.py" not in problems[0]
    assert (
        check_output_problems(
            FailFirstRun({}, checks="src/x.py:1:1: F401"), "tests/acceptance/test_t1.py"
        )
        == []
    )
