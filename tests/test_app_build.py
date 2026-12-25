"""The build loop (S4.5): tests first, then the repair loop, in plan order.

Sessions are scripted; acceptance tests and candidates are run with pytest on
the host, on this file's own fixture code (never model output).
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from dataclasses import replace as dataclass_replace
from pathlib import Path
from typing import Any

import pytest
from tests.research_fixtures import ScriptedRunner, Step
from tests.test_app_acceptance_tests import local_fail_first
from tests.test_app_direction import T0, Flow
from tests.test_app_scaffold import TEMPLATE, Repos, to_scaffold

from ark.adapters.fake_agent import FakeAgentRunner
from ark.adapters.fake_sandbox import FakeSandboxProvider
from ark.agent.tools import ToolDef
from ark.app.build import (
    BuildDeps,
    BuildStatus,
    run_build_step,
    skip_task,
    unblock_task,
    untar,
    verified_ledger,
)
from ark.app.final_acceptance import AcceptanceStatus as FinalStatus
from ark.app.final_acceptance import acceptance_results, run_acceptance
from ark.app.repair import RepairDeps, RepairTask
from ark.app.routing import RoleModels
from ark.app.scaffold import run_scaffold
from ark.domain.approvals import Decision
from ark.domain.ids import CommitId, RunId, TaskId
from ark.domain.limits import LimitConfig
from ark.domain.run import PauseReason, RunEvent, RunState
from ark.domain.run import apply as apply_run
from ark.domain.task import BlockReason, TaskState, TaskStatus
from ark.domain.values import (
    Event,
    Finished,
    SessionEvent,
    SessionResult,
    SessionSpec,
    StateChange,
    Usage,
)
from ark.verify.integrity import enforce_protected_files
from ark.verify.parsers import parse_junit_xml
from ark.verify.verifier import StageCheckResult, VerificationVerdict

TESTS_T1 = """\
from books.core import add, titles


def test_c1_add_then_titles_lists_it(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    add("Dune", "Herbert")
    assert titles() == ["Dune"]
"""
TESTS_T2 = """\
from books.cli import main


def test_c2_list_prints_one_line_per_book(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert main(["add", "Dune", "Herbert"]) == 0
    assert main(["list"]) == 0
    assert capsys.readouterr().out.splitlines()[-1] == "Dune"
"""
CORE = """\
import json
from pathlib import Path


def add(title: str, author: str) -> None:
    path = Path("books.json")
    books = json.loads(path.read_text()) if path.exists() else []
    books.append({"title": title, "author": author})
    path.write_text(json.dumps(books))


def titles() -> list[str]:
    path = Path("books.json")
    return [b["title"] for b in json.loads(path.read_text())] if path.exists() else []
"""
CLI = """\
from books.core import add, titles


def main(argv: list[str]) -> int:
    if argv[:1] == ["add"]:
        add(argv[1], argv[2])
        return 0
    for title in titles():
        print(title)
    return 0
"""

Script = Callable[[Mapping[str, ToolDef], SessionSpec], SessionResult]


def write(path: str, content: str) -> Script:
    def script(tools: Mapping[str, ToolDef], spec: SessionSpec) -> SessionResult:
        del spec
        tools["write_file"].call({"path": path, "content": content})
        tools["submit"].call({"summary": f"wrote {path}"})
        return Finished(Usage(1000))

    return script


def run_pytest(root: Path, files: Mapping[str, bytes]) -> tuple[bool, set[str], str]:
    """(passed, the junit test ids that ran, the output), as the real verifier reads them."""
    for rel, data in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(data)
    env = {**os.environ, "PYTHONPATH": str(root / "src"), "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}
    junit = root / "junit.xml"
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
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    ran: set[str] = set()
    if junit.exists():
        ran = set(parse_junit_xml(junit.read_text(encoding="utf-8")))
    return proc.returncode == 0, ran, proc.stdout + proc.stderr


@dataclass
class LocalVerifier:
    root: Path
    calls: list[RepairTask] = field(default_factory=lambda: [])
    fail_next_acceptance: int = 0  # final acceptances to fail on purpose
    findings: list[str] = field(default_factory=lambda: [])
    last_output: str = ""

    def __call__(
        self,
        *,
        commit: CommitId,
        files: Mapping[str, bytes],
        base_files: Mapping[str, bytes],
        task: RepairTask,
    ) -> VerificationVerdict:
        del base_files
        self.calls.append(task)
        # The real verifier's rule: every config or test file must be on the protected list.
        effective, findings = enforce_protected_files(files, task.protected_files)
        self.findings.extend(f.format_short() for f in findings)
        passed, ran, self.last_output = run_pytest(self.root / f"v{len(self.calls)}", effective)
        # The real verifier's rule: the tests that ran are exactly the expected ones.
        if task.expected_tests is not None and ran != set(task.expected_tests):
            extra = sorted(ran - set(task.expected_tests))
            missing = sorted(set(task.expected_tests) - ran)
            self.findings.append(f"unexpected {extra}; missing {missing}")
            passed = False
        ok = not findings and passed
        if str(task.task_id) == "acceptance" and self.fail_next_acceptance:
            self.fail_next_acceptance -= 1
            ok = False
        stage = StageCheckResult(
            "test", ("pytest",), "passed" if ok else "failed", 0 if ok else 1,
            self.last_output, "", "",
        )  # fmt: skip
        return VerificationVerdict("passed" if ok else "failed", commit, "verify", (stage,), ())


class Sessions:
    """One queue for every session: a `Step` for submit tools, a script for build attempts."""

    def __init__(self, flow: Flow) -> None:
        self.queue: list[Step | Script] = []
        self.specs: list[SessionSpec] = []
        self.flow = flow

    def __call__(self, offered: tuple[ToolDef, ...]) -> Any:
        item = self.queue.pop(0) if self.queue else Step()
        if isinstance(item, Step):
            return ScriptedRunner(item, offered, self.specs)
        tools = {t.name: t for t in offered}
        sessions = self

        class _Runner:
            def self_test(self) -> Any:
                return FakeAgentRunner().self_test()

            def stop(self) -> None:
                return None

            def run(self, spec: SessionSpec, on_event: Any) -> SessionResult:
                sessions.specs.append(spec)
                on_event(SessionEvent("text", {"text": "working"}))
                return item(tools, spec)  # type: ignore[operator]

        return _Runner()


@dataclass
class World:
    flow: Flow
    sessions: Sessions
    build: BuildDeps
    run_id: RunId
    verifier: LocalVerifier

    def until(self, *, steps: int = 20) -> list[str]:
        out: list[str] = []
        for _ in range(steps):
            result = run_build_step(self.build, self.run_id)
            out.append(result.detail)
            if result.status is not BuildStatus.PROGRESS:
                break
        return out

    def tasks(self) -> Mapping[TaskId, TaskStatus]:
        return self.flow.store.load_run(self.run_id).tasks


def make_world(tmp_path: Path, plan: dict[str, Any] | None = None) -> World:
    flow = Flow(tmp_path)
    run_id = to_scaffold(flow, plan)
    repos = Repos()
    run_scaffold(
        flow.deps, run_id, project_dir=tmp_path / "proj", template=TEMPLATE,
        create_repo=repos.create, check=repos.check,
    )  # fmt: skip
    sessions = Sessions(flow)
    stage_deps = dataclass_replace(flow.deps, runner_factory=sessions)
    verifier = LocalVerifier(tmp_path / "verify")
    repair = RepairDeps(
        store=flow.store,
        sandboxes=FakeSandboxProvider(),
        repo=repos.made[tmp_path / "proj"],
        runner_factory=sessions,
        verifier=verifier,
        limits=LimitConfig(
            run_limit_micropoints=10**9,
            task_limit_micropoints=10**9,
            session_cap_micropoints=10**8,
        ),
        image_digest="sha256:" + "0" * 64,
        models=RoleModels(lead="lead-m", worker="worker-m", light_worker="light-m"),
        clock=lambda: T0,
    )
    _, fail_first = local_fail_first(tmp_path / "ff")
    build = BuildDeps(stage_deps, repair, fail_first)
    return World(flow, sessions, build, run_id, verifier)


def submit_tests(content: str) -> Step:
    return Step(submit=[{"content": content}], tool="submit_tests")


@pytest.fixture
def world(tmp_path: Path) -> World:
    return make_world(tmp_path)


def test_a_two_task_plan_is_built_in_order_and_reaches_acceptance(world: World) -> None:
    world.sessions.queue += [
        submit_tests(TESTS_T1),
        write("src/books/core.py", CORE),
        submit_tests(TESTS_T2),
        write("src/books/cli.py", CLI),
    ]
    log = world.until()
    assert world.flow.state(world.run_id) is RunState.ACCEPTANCE, log
    assert all(s.state is TaskState.DONE for s in world.tasks().values())
    ledger = verified_ledger(world.flow.store.load_events(world.run_id))
    assert ledger["books.core.add"] == "books.core.add(title: str, author: str) -> None"
    assert ledger["books.cli.main"] == "books.cli.main(argv: list[str]) -> int"


def test_a_later_task_is_verified_against_earlier_tests_and_names(world: World) -> None:
    world.sessions.queue += [
        submit_tests(TESTS_T1),
        write("src/books/core.py", CORE),
        submit_tests(TESTS_T2),
        write("src/books/cli.py", CLI),
    ]
    world.until()
    t2 = world.verifier.calls[-1]
    assert {"tests/acceptance/test_t1.py", "tests/acceptance/test_t2.py"} <= set(t2.protected_files)
    assert any("test_c1_add_then_titles_lists_it" in t for t in t2.expected_tests or ())
    assert {d.qualname for d in t2.declared_provides or ()} == {"books.cli.main"}
    assert "`books.core.add(title: str, author: str) -> None`" in t2.design_and_ledger
    assert "Modules (each may import only the modules listed):" in t2.pack_guidance


def test_worker_brief_puts_the_project_design_before_the_task(world: World) -> None:
    world.sessions.queue += [submit_tests(TESTS_T1), write("src/books/core.py", CORE)]
    world.until(steps=3)
    prompt = world.sessions.specs[-1].prompt
    assert prompt.index("Modules (each may import") < prompt.index("## Task Brief")
    assert prompt.index("## Task Brief") < prompt.index("Your modules:")


def _block(world: World, tid: str) -> None:
    store = world.flow.store
    record = store.load_run(world.run_id)
    store.append(
        [Event("test.blocked", {})],
        StateChange(
            run_id=world.run_id,
            run=apply_run(record.status, RunEvent.PAUSE, reason=PauseReason.BLOCKED_TASK),
            tasks={
                TaskId(tid): TaskStatus(
                    TaskState.BLOCKED,
                    attempts_used=3,
                    max_attempts=3,
                    blocked_reason=BlockReason.ATTEMPTS_EXHAUSTED,
                )
            },
            expected_version=record.version,
        ),
    )


def test_skipping_a_task_blocks_its_dependents_and_the_run_reaches_acceptance(
    world: World,
) -> None:
    _block(world, "T1")
    assert run_build_step(world.build, world.run_id).status is BuildStatus.WAITING
    blocked = skip_task(world.build, world.run_id, TaskId("T1"))
    assert blocked == [TaskId("T2")]
    tasks = world.tasks()
    assert tasks[TaskId("T1")].state is TaskState.SKIPPED
    assert tasks[TaskId("T2")].blocked_reason is BlockReason.DEPENDENCY_SKIPPED
    assert run_build_step(world.build, world.run_id).status is BuildStatus.FINISHED
    assert world.flow.state(world.run_id) is RunState.ACCEPTANCE


def test_only_a_task_blocked_for_attempts_can_be_skipped(world: World) -> None:
    with pytest.raises(Exception, match="only a blocked task"):
        skip_task(world.build, world.run_id, TaskId("T1"))


def test_rejected_tests_get_one_rewrite_then_the_run_pauses(world: World) -> None:
    weak = TESTS_T1.replace('assert titles() == ["Dune"]', "assert True")
    world.sessions.queue += [
        Step(submit=[{"content": weak}] * 4, tool="submit_tests"),
        Step(submit=[{"content": weak}] * 4, tool="submit_tests"),
    ]
    log = world.until()
    assert "T1: tests rejected; one rewrite" in log
    assert "no acceptable tests after the rewrite" in log[-1]
    record = world.flow.store.load_run(world.run_id)
    assert record.status.pause_reason is PauseReason.BLOCKED_TASK
    assert "was rejected for these reasons" in world.sessions.specs[-1].prompt


def test_nothing_is_built_once_the_plan_approval_no_longer_stands(world: World) -> None:
    store = world.flow.store
    record = store.load_run(world.run_id)
    spec = [e for e in store.load_events(world.run_id) if e.kind == "spec.written"][-1]
    store.append(
        [Event("spec.written", dict(spec.payload))],
        StateChange(run_id=world.run_id, expected_version=record.version),
    )
    with pytest.raises(Exception, match="no plan approval stands"):
        run_build_step(world.build, world.run_id)


def test_a_task_done_before_a_crash_gets_its_ledger_entry_on_the_next_step(world: World) -> None:
    world.sessions.queue += [submit_tests(TESTS_T1), write("src/books/core.py", CORE)]
    world.until(steps=3)  # T1 done, ledger recorded
    events = world.flow.store.load_events(world.run_id)
    assert any(e.kind == "build.task_done" for e in events)
    # Simulate the crash: drop what the build loop recorded after run_task returned.
    from ark.app import build as build_mod

    kept = [e for e in events if e.kind not in ("ledger.recorded", "build.task_done")]
    plan = build_mod.approved_plan(world.flow.deps, events)
    assert plan is not None
    settle = build_mod._settle_done  # pyright: ignore[reportPrivateUsage]
    assert settle(world.build, world.run_id, plan, kept)


# ------------------------------------------------------------------ final acceptance


def build_all(world: World) -> None:
    world.sessions.queue += [
        submit_tests(TESTS_T1),
        write("src/books/core.py", CORE),
        submit_tests(TESTS_T2),
        write("src/books/cli.py", CLI),
    ]
    world.until()
    assert world.flow.state(world.run_id) is RunState.ACCEPTANCE


def test_final_acceptance_gives_every_criterion_one_result_and_moves_to_handover(
    world: World,
) -> None:
    build_all(world)
    out = run_acceptance(world.build, world.run_id)
    assert out.status is FinalStatus.HANDOVER
    assert {c: r.value for c, r in out.results.items()} == {
        "C1": "passed",
        "C2": "passed",
        "C3": "manual",
    }
    assert world.flow.state(world.run_id) is RunState.HANDOVER
    final = world.verifier.calls[-1]
    assert str(final.task_id) == "acceptance"
    assert {"tests/acceptance/test_t1.py", "tests/acceptance/test_t2.py"} <= set(
        final.protected_files
    )
    assert acceptance_results(world.flow.store.load_events(world.run_id)) == {
        "C1": "passed",
        "C2": "passed",
        "C3": "manual",
    }


def test_a_failed_acceptance_gets_an_integration_repair_by_the_lead(world: World) -> None:
    build_all(world)
    world.verifier.fail_next_acceptance = 1
    out = run_acceptance(world.build, world.run_id)
    assert out.status is FinalStatus.REPAIR
    assert world.flow.state(world.run_id) is RunState.BUILD
    assert world.tasks()[TaskId("integration-1")].state is TaskState.IMPLEMENTING
    world.sessions.queue.append(write("src/books/cli.py", CLI))
    world.until()
    assert world.flow.state(world.run_id) is RunState.ACCEPTANCE
    repair = [c for c in world.verifier.calls if str(c.task_id) == "integration-1"][-1]
    assert repair.routing.mark.value == "hard"
    assert "tests/acceptance/test_t1.py" in repair.protected_files
    assert "Failing at the last final acceptance: C1, C2" in repair.goal
    assert run_acceptance(world.build, world.run_id).status is FinalStatus.HANDOVER


def test_after_two_integration_repairs_the_failures_go_to_the_handover(world: World) -> None:
    build_all(world)
    world.verifier.fail_next_acceptance = 3
    for n in (1, 2):
        assert run_acceptance(world.build, world.run_id).status is FinalStatus.REPAIR
        world.sessions.queue.append(write("src/books/cli.py", CLI))
        world.until()
        assert world.tasks()[TaskId(f"integration-{n}")].state is TaskState.DONE
    out = run_acceptance(world.build, world.run_id)
    assert out.status is FinalStatus.HANDOVER
    assert out.results["C1"].value == "failed"
    assert world.flow.state(world.run_id) is RunState.HANDOVER


def test_criteria_of_skipped_tasks_are_not_built(world: World) -> None:
    _block(world, "T1")
    skip_task(world.build, world.run_id, TaskId("T1"))
    run_build_step(world.build, world.run_id)
    out = run_acceptance(world.build, world.run_id)
    assert {c: r.value for c, r in out.results.items()} == {
        "C1": "not built",
        "C2": "not built",
        "C3": "not built",
    }


def test_next_step_drives_scaffold_build_and_acceptance_with_the_wiring(tmp_path: Path) -> None:
    from ark.app.build_stage import BuildWiring
    from ark.app.stages import next_step
    from ark.domain.intake import IntakeError

    flow = Flow(tmp_path)
    run_id = to_scaffold(flow)
    with pytest.raises(IntakeError, match="without sandbox access"):
        next_step(flow.deps, run_id)
    repos = Repos()
    holder: list[BuildDeps] = []

    def build_deps(stages: Any, rid: RunId) -> BuildDeps:
        del stages, rid
        if not holder:
            sessions = Sessions(flow)
            sessions.queue += [
                submit_tests(TESTS_T1),
                write("src/books/core.py", CORE),
                submit_tests(TESTS_T2),
                write("src/books/cli.py", CLI),
            ]
            repair = RepairDeps(
                store=flow.store,
                sandboxes=FakeSandboxProvider(),
                repo=next(iter(repos.made.values())),
                runner_factory=sessions,
                verifier=LocalVerifier(tmp_path / "verify"),
                limits=LimitConfig(10**9, 10**9, 10**8),
                image_digest="sha256:" + "0" * 64,
                models=RoleModels(lead="lead-m", worker="worker-m", light_worker="light-m"),
                clock=lambda: T0,
            )
            _, fail_first = local_fail_first(tmp_path / "ff")
            holder.append(
                BuildDeps(dataclass_replace(flow.deps, runner_factory=sessions), repair, fail_first)
            )
        return holder[0]

    wiring = BuildWiring(TEMPLATE, repos.create, repos.check, build_deps)
    project = next(p for p in flow.store.list_projects())
    for _ in range(20):
        if flow.state(run_id) is RunState.HANDOVER:
            break
        next_step(holder[0].stages if holder else flow.deps, run_id, wiring)
    assert flow.state(run_id) is RunState.HANDOVER
    assert list(repos.made) == [Path(project.path)]  # built where the project was created


def test_committed_config_and_scaffold_test_stay_protected_for_every_task(world: World) -> None:
    world.sessions.queue += [submit_tests(TESTS_T1), write("src/books/core.py", CORE)]
    world.until(steps=3)
    t1 = world.verifier.calls[-1]
    assert {"pyproject.toml", "tests/test_scaffold.py"} <= set(t1.protected_files)
    assert world.verifier.findings == []
    assert world.tasks()[TaskId("T1")].state is TaskState.DONE


def test_workers_are_told_the_packs_exact_check_commands() -> None:
    from ark.app.build_stage import pack_commands_guidance
    from ark.verify import load_pack

    text = pack_commands_guidance(
        load_pack(Path(__file__).resolve().parents[1] / "packs" / "python")
    )
    assert "PYTHONPATH=/tmp/ark-tools" in text and "-m pytest" in text
    assert "never install packages" in text


def test_unblocking_raises_the_limit_adds_guidance_and_resumes(world: World) -> None:
    _block(world, "T1")
    assert world.flow.state(world.run_id) is RunState.PAUSED
    unblock_task(world.build, world.run_id, TaskId("T1"), extra_attempts=2, guidance="Use json.")
    status = world.tasks()[TaskId("T1")]
    assert status.state is TaskState.IMPLEMENTING and status.max_attempts == 5
    assert world.flow.state(world.run_id) is RunState.BUILD


def _pause(world: World, reason: PauseReason) -> None:
    store = world.flow.store
    record = store.load_run(world.run_id)
    store.append(
        [Event("test.paused", {})],
        StateChange(
            run_id=world.run_id,
            run=apply_run(record.status, RunEvent.PAUSE, reason=reason),
            expected_version=record.version,
        ),
    )


def test_a_build_paused_for_the_sandbox_can_be_resumed(world: World) -> None:
    from ark.app.build_stage import resume_paused

    _pause(world, PauseReason.INFRASTRUCTURE)
    resume_paused(world.flow.store, world.run_id)
    assert world.flow.state(world.run_id) is RunState.BUILD


def test_a_blocked_task_pause_needs_a_decision_not_a_resume(world: World) -> None:
    from ark.app.build_stage import resume_paused

    _block(world, "T1")
    with pytest.raises(Exception, match="needs a decision"):
        resume_paused(world.flow.store, world.run_id)


def test_project_wheels_come_from_the_committed_lock(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from ark.app import build_stage
    from ark.verify import load_pack

    pack = load_pack(Path(__file__).resolve().parents[1] / "packs" / "python")
    assert build_stage.project_wheels(pack, {"src/a.py": b""}, tmp_path) == ()
    seen: list[str] = []

    def fake_fetch(lockfile: Path, wheelhouse: Path) -> tuple[Path, ...]:
        seen.append(lockfile.read_text(encoding="utf-8"))
        assert wheelhouse == tmp_path / "project"
        return (tmp_path / "click-8.1.8-py3-none-any.whl",)

    monkeypatch.setattr(build_stage, "fetch_wheelhouse", fake_fetch)
    lock = b"click==8.1.8 --hash=sha256:" + b"c" * 64 + b"\n"
    wheels = build_stage.project_wheels(pack, {"requirements.lock": lock}, tmp_path)
    assert [w.name for w in wheels] == ["click-8.1.8-py3-none-any.whl"]
    assert seen == [lock.decode()]


def test_the_detector_names_only_a_missing_third_party_module(world: World) -> None:
    from ark.app.build import missing_package_detector
    from ark.app.direction import approved_direction

    direction = approved_direction(world.flow.deps, world.flow.store.load_events(world.run_id))
    assert direction is not None
    detect = missing_package_detector(direction, b"click==8.1.8 --hash=sha256:" + b"c" * 64)
    assert detect("E   ModuleNotFoundError: No module named 'tabulate'") == "tabulate"
    assert detect("No module named 'json'") is None  # standard library
    assert detect("No module named 'books.store'") is None  # the project's own
    assert detect("No module named 'click'") is None  # already locked
    assert detect("AssertionError: assert 1 == 2") is None


CORE_TABULATE = "import tabulate  # the plan never listed it\n" + CORE


def test_a_missing_package_pauses_for_the_user_without_using_an_attempt(world: World) -> None:
    from ark.verify.project_packages import PackagePin, Resolution

    asked: list[list[str]] = []

    def resolve(run_id: RunId, lines: Any) -> Resolution:
        del run_id
        asked.append(list(lines))
        return Resolution(
            (
                PackagePin(
                    "tabulate", "0.9.0", "e" * 64, "https://files.pythonhosted.org/t.whl", True
                ),
            )
        )

    world.build.resolve = resolve
    world.build.untyped = lambda files: (
        ["tabulate"] if b"tabulate" in files["requirements.lock"] else []
    )  # B11
    world.sessions.queue += [submit_tests(TESTS_T1), write("src/books/core.py", CORE_TABULATE)]
    log = world.until(steps=4)
    assert "T1 needs tabulate: waiting for your decision" in log[-1], log
    status = world.tasks()[TaskId("T1")]
    assert status.state is TaskState.IMPLEMENTING and status.attempts_used == 0
    assert asked == [["tabulate"]]
    record = world.flow.store.load_run(world.run_id)
    assert record.status.pause_reason is PauseReason.PACKAGE_REQUEST
    world.flow.decide(world.run_id, Decision.APPROVE)
    world.sessions.queue.append(write("src/books/core.py", CORE))
    log = world.until(steps=3)
    assert log[0] == "tabulate added; T1 continues"
    files = untar(world.build.repair.repo.archive(world.build.repair.repo.tip()))
    assert b"tabulate==0.9.0 --hash=sha256:" in files["requirements.lock"]
    assert b'dependencies = ["tabulate>=0.9.0"]' in files["pyproject.toml"]
    assert b'allowedUntypedLibraries = ["tabulate"]' in files["pyproject.toml"]  # B11
    assert world.tasks()[TaskId("T1")].state is TaskState.DONE


def test_refusing_a_package_tells_the_worker_to_build_without_it(world: World) -> None:
    from ark.verify.project_packages import PackagePin, Resolution

    world.build.resolve = lambda _r, _l: Resolution(
        (PackagePin("tabulate", "0.9.0", "e" * 64, "https://files.pythonhosted.org/t.whl", True),)
    )
    world.sessions.queue += [submit_tests(TESTS_T1), write("src/books/core.py", CORE_TABULATE)]
    world.until(steps=4)
    world.flow.decide(world.run_id, Decision.REQUEST_CHANGES)
    world.sessions.queue.append(write("src/books/core.py", CORE))
    log = world.until(steps=3)
    assert log[0] == "T1: continues without tabulate"
    assert "Do not use the third-party package tabulate" in world.sessions.specs[-1].prompt


def test_a_failing_resolver_is_tried_three_times_then_a_retry_starts_again(world: World) -> None:
    from ark.app.build import retry_package_request
    from ark.verify.project_packages import Resolution

    calls: list[int] = []

    def broken(run_id: RunId, lines: Any) -> Resolution:
        del run_id, lines
        calls.append(1)
        return Resolution((), "the registry could not be reached")

    world.build.resolve = broken
    world.sessions.queue += [submit_tests(TESTS_T1), write("src/books/core.py", CORE_TABULATE)]
    world.until(steps=4)
    for _ in range(4):
        run_build_step(world.build, world.run_id)
    assert len(calls) == 3  # the third failure is final; later steps do not resolve again
    assert retry_package_request(world.build, world.run_id) == "tabulate"
    run_build_step(world.build, world.run_id)
    assert len(calls) == 4


def test_a_dropped_test_stays_out_of_later_tasks_and_final_acceptance(world: World) -> None:
    from ark.app.build import repair_task
    from ark.app.direction import approved_direction
    from ark.app.plan import approved_plan

    world.sessions.queue += [
        submit_tests(TESTS_T1),
        write("src/books/core.py", CORE),
        submit_tests(TESTS_T2),
    ]
    world.until(steps=5)  # T1 done, T2's tests recorded
    store = world.flow.store
    record = store.load_run(world.run_id)
    store.append(
        [
            Event(
                "test.dispute_resolved",
                {
                    "task_id": "T1",
                    "test": "tests/acceptance/test_t1.py::test_c1_add_then_titles_lists_it",
                    "decision": "drop",
                },
            )
        ],
        StateChange(run_id=world.run_id, expected_version=record.version),
    )
    events = store.load_events(world.run_id)
    plan = approved_plan(world.flow.deps, events)
    direction = approved_direction(world.flow.deps, events)
    assert plan is not None and direction is not None
    committed = untar(world.build.repair.repo.archive(world.build.repair.repo.tip()))
    t2 = repair_task(plan, direction, "T2", events, "", committed)
    assert not any("test_c1_add_then" in t for t in t2.expected_tests or ())
    assert any("test_c1_add_then" in t for t in t2.dropped_tests)
    # T1's only C1 test was dropped: C1 is unverified, never "failed: no tests".
    from ark.app.build import whole_project_task

    whole = whole_project_task(
        plan, events, {"T1"}, tid="acceptance", goal="g", committed=committed
    )
    assert "C1" not in whole.criteria and whole.criterion_tests == {"C1": ()}


def test_a_task_is_verified_only_on_criteria_that_have_tests(world: World) -> None:
    # The B5b todo trial: T4 owned manual criteria, and every attempt failed "no tests".
    from dataclasses import replace

    from ark.app.build import repair_task
    from ark.app.direction import approved_direction
    from ark.app.plan import approved_plan

    world.sessions.queue += [
        submit_tests(TESTS_T1),
        write("src/books/core.py", CORE),
        submit_tests(TESTS_T2),
    ]
    world.until(steps=5)  # T1 done, T2's tests recorded
    events = world.flow.store.load_events(world.run_id)
    plan = approved_plan(world.flow.deps, events)
    direction = approved_direction(world.flow.deps, events)
    assert plan is not None and direction is not None
    t2 = plan.task("T2")
    with_manual = replace(
        plan,
        tasks=tuple(
            replace(t, criteria=(*t.criteria, "C99")) if t is t2 else t for t in plan.tasks
        ),
    )
    committed = untar(world.build.repair.repo.archive(world.build.repair.repo.tip()))
    task = repair_task(with_manual, direction, "T2", events, "", committed)
    assert "C99" not in task.criteria
    mapping = task.criterion_tests or {}
    assert task.criteria and all(mapping.get(c) for c in task.criteria)


def test_refused_tests_can_be_written_again_and_the_run_goes_on(world: World) -> None:
    # B6 trial: twice-refused tests left the run paused with no decision that worked.
    from ark.app.build import retry_tests

    weak = TESTS_T1.replace('assert titles() == ["Dune"]', "assert True")
    world.sessions.queue += [
        Step(submit=[{"content": weak}] * 4, tool="submit_tests"),
        Step(submit=[{"content": weak}] * 4, tool="submit_tests"),
    ]
    world.until()
    with pytest.raises(Exception, match="only a blocked task"):
        skip_task(world.build, world.run_id, TaskId("T1"))
    retry_tests(world.build, world.run_id, TaskId("T1"), guidance="Assert the titles.")
    assert world.flow.state(world.run_id) is RunState.BUILD
    world.sessions.queue += [submit_tests(TESTS_T1)]
    log = world.until(steps=1)
    assert "T1: tests recorded" in log[0]
    with pytest.raises(Exception, match="not waiting on you"):
        retry_tests(world.build, world.run_id, TaskId("T1"))
