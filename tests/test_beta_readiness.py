"""Beta readiness: limits per project, problems with a reference, pauses in plain words,
blocked-task decisions on the dashboard, and "run until it needs me"."""

from __future__ import annotations

import re
import urllib.parse
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest
from tests.test_app_direction import Flow
from tests.test_app_plan import plan_approval, plan_submission, submit, to_plan_gate, to_planning
from tests.test_web_intake import Site
from tests.test_web_intake import _new_project as new_project  # pyright: ignore[reportPrivateUsage]

import ark.app.dashboard as dashboard
from ark.app.attention import PAUSE_WORDS, attention
from ark.app.dashboard import AUTO_MAX_STEPS, DashboardService
from ark.app.direction import StepResult
from ark.app.plan import (
    DEFAULT_TASK_LIMIT,
    LIMITS_CHANGED,
    approved_limits,
    relimit_plan_gate,
    run_plan,
    settle_plan,
)
from ark.app.problems import LOG_NAME, latest_problem, problem_report, record_problem
from ark.app.stages import stage_view
from ark.domain.approvals import ApprovalKind, Decision, content_hash
from ark.domain.ids import ApprovalId, ProjectId, RunId, TaskId
from ark.domain.ports import ProjectRepo, SandboxProvider
from ark.domain.run import PauseReason, RunState, RunStatus
from ark.domain.settings import DEFAULT_RUN_LIMIT, check_settings, settings_from
from ark.domain.task import BlockReason, TaskState, TaskStatus
from ark.domain.values import Event, RunRecord, StateChange

MODELS = {
    "lead": "claude-sonnet-5-5",
    "worker": "claude-sonnet-5-5",
    "light_worker": "claude-haiku-5-5",
    "workers": "2",
}
# A fake key the redaction must hide, built in parts so the secret scan does not flag it.
SECRET = "-".join(("sk", "ant", "api03", "ABCDEFGHIJKLMNOPQRSTUVWX"))


@pytest.fixture
def flow(tmp_path: Path) -> Flow:
    return Flow(tmp_path)


@pytest.fixture(autouse=True)
def log_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    logs = tmp_path / "logs"
    monkeypatch.setenv("ARK_LOG_DIR", str(logs))
    return logs


def _service(flow: Flow) -> DashboardService:
    return DashboardService(
        store=flow.store,
        sandboxes=cast(SandboxProvider, object()),
        repo_factory=lambda _p: cast(ProjectRepo, object()),
        stages=flow.deps,
    )


def _project(flow: Flow, run_id: RunId) -> ProjectId:
    return flow.store.load_run(run_id).project_id


# --- limits ---------------------------------------------------------------------------


def test_limits_are_checked_and_one_left_out_keeps_its_default() -> None:
    chosen, problems = check_settings(MODELS)
    assert problems == () and chosen is not None
    assert (chosen.run_limit, chosen.task_limit) == (DEFAULT_RUN_LIMIT, DEFAULT_TASK_LIMIT)
    chosen, _ = check_settings({**MODELS, "run_limit": "1,200", "intake_limit": "90"})
    assert chosen is not None and (chosen.run_limit, chosen.intake_limit) == (1200, 90)
    for bad in ("5", "abc", "-3", "999999"):
        assert check_settings({**MODELS, "run_limit": bad})[0] is None
    _, problems = check_settings({**MODELS, "task_limit": "1"})
    assert problems == ("Per-task limit (points): a whole number from 10 to 5000",)
    assert settings_from({"run_limit": "999999"}).run_limit == DEFAULT_RUN_LIMIT
    assert settings_from({"run_limit": "1500"}).run_limit == 1500


def test_the_plan_gate_shows_the_projects_limits_and_the_build_keeps_the_approved_ones(
    flow: Flow,
) -> None:
    run_id = to_planning(flow)
    flow.store.set_project_settings(
        _project(flow, run_id), {"run_limit": "1200", "task_limit": "90"}
    )
    flow.steps.append(submit(plan_submission()))
    assert run_plan(flow.deps, run_id).result is StepResult.WAITING
    assert (
        "Run limit: 1200 points. Per-task limit: 90 points."
        in plan_approval(flow, run_id).rendered_text
    )
    assert approved_limits(flow.store.load_events(run_id)) == (
        DEFAULT_RUN_LIMIT,
        DEFAULT_TASK_LIMIT,
    )
    flow.decide(run_id, Decision.APPROVE)
    settle_plan(flow.deps, run_id)
    # A later settings change does not reach the build of an approved plan (SEC-17).
    flow.store.set_project_settings(_project(flow, run_id), {"run_limit": "5000"})
    assert approved_limits(flow.store.load_events(run_id)) == (1200, 90)


def test_new_limits_show_the_waiting_plan_again_without_a_model_call(flow: Flow) -> None:
    run_id = to_plan_gate(flow)
    sessions = len(flow.specs)
    old = plan_approval(flow, run_id)
    flow.store.set_project_settings(_project(flow, run_id), {"run_limit": "2000"})
    out = relimit_plan_gate(flow.deps, run_id)
    assert out is not None and out.result is StepResult.WAITING
    assert len(flow.specs) == sessions  # no session was started
    assert flow.state(run_id) is RunState.PLAN_GATE
    new = plan_approval(flow, run_id)
    assert new.approval_id != old.approval_id and "Run limit: 2000 points." in new.rendered_text
    shown = {a.approval_id: a for a in flow.store.list_approvals(run_id)}
    assert shown[old.approval_id].decision is Decision.REQUEST_CHANGES
    assert shown[old.approval_id].note == LIMITS_CHANGED
    assert relimit_plan_gate(flow.deps, run_id) is not None  # the new gate can be re-issued too
    flow.decide(run_id, Decision.APPROVE)
    settle_plan(flow.deps, run_id)
    assert flow.state(run_id) is RunState.SCAFFOLD
    assert approved_limits(flow.store.load_events(run_id)) == (2000, DEFAULT_TASK_LIMIT)
    assert relimit_plan_gate(flow.deps, run_id) is None  # nothing waits at the gate


def test_saving_settings_reissues_the_gate_and_stores_only_limits_the_user_set(
    flow: Flow,
) -> None:
    run_id = to_plan_gate(flow)
    pid = _project(flow, run_id)
    service = _service(flow)
    before = plan_approval(flow, run_id).approval_id
    service.set_project_settings(pid, {**MODELS, "task_limit": "120"})
    assert plan_approval(flow, run_id).approval_id != before
    assert "Per-task limit: 120 points." in plan_approval(flow, run_id).rendered_text
    assert flow.store.project_settings(pid) == {**MODELS, "task_limit": "120"}
    # A form without limits keeps the stored one, and models alone do not re-issue the gate.
    shown = plan_approval(flow, run_id).approval_id
    service.set_project_settings(pid, {**MODELS, "lead": "claude-opus-5"})
    assert flow.store.project_settings(pid)["task_limit"] == "120"
    assert plan_approval(flow, run_id).approval_id == shown


# --- problems -------------------------------------------------------------------------


def test_an_unexpected_error_in_a_step_is_a_problem_with_a_reference_and_a_report(
    flow: Flow, log_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = flow.to_spec()
    service = _service(flow)

    def boom(*_a: Any) -> str:
        raise RuntimeError(f"boom with {SECRET}")

    monkeypatch.setattr(dashboard, "next_step", boom)
    service.advance_stage(run_id, wait=True)
    assert service.active_slot() is None  # the slot is free again
    last = flow.store.load_events(run_id)[-1]
    assert last.kind == "stage.error"
    pid = str(last.payload["problem_id"])
    assert re.fullmatch(r"ARK-[0-9A-F]{6}", pid)
    assert SECRET not in str(last.payload["message"]) and "boom" in str(last.payload["message"])
    log = (log_dir / LOG_NAME).read_text(encoding="utf-8")
    assert pid in log and "Traceback" in log and "RuntimeError" in log and SECRET not in log
    overview = service.project_overview(_project(flow, run_id))
    assert overview.problem is not None and overview.problem.problem_id == pid
    assert overview.problem.doing == "Write the spec"
    assert f"Problem: {pid}" in overview.report and "State: spec" in overview.report
    assert SECRET not in overview.report


def test_a_problem_is_shown_until_something_else_happens(flow: Flow) -> None:
    run_id = flow.to_spec()
    record_problem(flow.store, run_id, ValueError("bad"), "a step")
    assert latest_problem(flow.store.load_events(run_id)) is not None
    record = flow.store.load_run(run_id)
    flow.store.append(
        [Event("spec.written", {})], StateChange(run_id=run_id, expected_version=record.version)
    )
    assert latest_problem(flow.store.load_events(run_id)) is None
    report = problem_report(None, record=flow.store.load_run(run_id))
    assert "Problem:" not in report and "State: spec" in report


# --- until it needs me ----------------------------------------------------------------


def _install(
    monkeypatch: pytest.MonkeyPatch, flow: Flow, run_id: RunId, then: Any = None
) -> list[int]:
    calls: list[int] = []

    def step(*_a: Any) -> str:
        calls.append(1)
        record = flow.store.load_run(run_id)
        events = [Event("test.step", {"n": len(calls)})]
        if then is not None:
            events += then(len(calls))
        flow.store.append(events, StateChange(run_id=run_id, expected_version=record.version))
        return "did a step"

    monkeypatch.setattr(dashboard, "next_step", step)
    return calls


def test_one_step_without_until_needed(flow: Flow, monkeypatch: pytest.MonkeyPatch) -> None:
    run_id = flow.to_spec()
    calls = _install(monkeypatch, flow, run_id)
    _service(flow).advance_stage(run_id, wait=True)
    assert len(calls) == 1


def _fail_third(n: int) -> list[Event]:
    return [Event("spec.failed", {"reason": "x"})] if n == 3 else []


def test_until_needed_stops_after_a_failed_step(
    flow: Flow, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = flow.to_spec()
    calls = _install(
        monkeypatch,
        flow,
        run_id,
        _fail_third,
    )
    _service(flow).advance_stage(run_id, wait=True, until_needed=True)
    assert len(calls) == 3


def test_until_needed_stops_when_a_step_changes_nothing(
    flow: Flow, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = flow.to_spec()
    calls: list[int] = []

    def idle(*_a: object) -> str:
        calls.append(1)
        return "nothing"

    monkeypatch.setattr(dashboard, "next_step", idle)
    _service(flow).advance_stage(run_id, wait=True, until_needed=True)
    assert len(calls) == 1


def test_until_needed_stops_at_the_step_limit(flow: Flow, monkeypatch: pytest.MonkeyPatch) -> None:
    run_id = flow.to_spec()
    calls = _install(monkeypatch, flow, run_id)
    _service(flow).advance_stage(run_id, wait=True, until_needed=True)
    assert len(calls) == AUTO_MAX_STEPS


def test_until_needed_stops_when_the_user_must_decide(
    flow: Flow, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = flow.to_spec()
    docs = {"PACKAGES.md": "yaml 6.0"}

    def ask(_n: int) -> list[Event]:
        flow.store.add_approval(
            ApprovalId("a-1"),
            run_id,
            ApprovalKind.PACKAGE,
            "Package",
            "yaml 6.0",
            content_hash(ApprovalKind.PACKAGE, docs),
        )
        return []

    calls = _install(monkeypatch, flow, run_id, ask)
    _service(flow).advance_stage(run_id, wait=True, until_needed=True)
    assert len(calls) == 1  # a decision waits: it does not go on, though Spec has a next step


def test_stop_after_step_and_the_progress_shown_while_working(
    flow: Flow, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = flow.to_spec()
    service = _service(flow)
    seen: list[Any] = []

    def then(n: int) -> list[Event]:
        working = service.project_overview(_project(flow, run_id)).working
        seen.append(working)
        if n == 2:
            assert service.stop_after_step(run_id)
        return []

    calls = _install(monkeypatch, flow, run_id, then)
    service.advance_stage(run_id, wait=True, until_needed=True)
    assert len(calls) == 2
    assert seen[0] is not None and seen[0].doing == "Write the spec" and seen[0].steps == 0
    assert seen[0].until_needed and seen[1].steps == 1
    assert service.project_overview(_project(flow, run_id)).working is None
    assert not service.stop_after_step(run_id)  # nothing runs now


# --- what a pause needs ---------------------------------------------------------------


def _paused(flow: Flow, reason: PauseReason, **tasks: TaskStatus) -> RunRecord:
    record = flow.store.load_run(flow.to_spec())
    status = RunStatus(RunState.PAUSED, paused_from=RunState.BUILD, pause_reason=reason)
    return replace(record, status=status, tasks={TaskId(k): v for k, v in tasks.items()})


@pytest.mark.parametrize(
    "reason",
    [
        PauseReason.USER,
        PauseReason.PLAN_LIMIT,
        PauseReason.USAGE_LIMIT,
        PauseReason.PROVIDER,
        PauseReason.INFRASTRUCTURE,
    ],
)
def test_a_pause_that_needs_only_a_resume_says_why(flow: Flow, reason: PauseReason) -> None:
    need = attention(_paused(flow, reason), [])
    assert need.needed and need.can_resume and need.words == PAUSE_WORDS[reason]
    assert not need.blocked and need.dispute is None


def test_a_blocked_task_shows_its_last_failure_and_a_refused_test_writer(flow: Flow) -> None:
    record = _paused(
        flow,
        PauseReason.BLOCKED_TASK,
        T1=TaskStatus(
            TaskState.BLOCKED, attempts_used=3, blocked_reason=BlockReason.ATTEMPTS_EXHAUSTED
        ),
        T2=TaskStatus(TaskState.WRITING_TESTS),
        T3=TaskStatus(TaskState.DONE),
    )
    events = [
        Event("attempt.failed", {"task_id": "T1", "report": "first"}),
        Event("attempt.failed", {"task_id": "T1", "report": "ImportError in cli"}),
        Event("tests.rejected", {"task_id": "x", "plan_task": "T2", "reason": "no assertions"}),
    ]
    need = attention(record, events)
    assert not need.can_resume
    assert [(b.task_id, b.writing_tests) for b in need.blocked] == [("T1", False), ("T2", True)]
    assert need.blocked[0].last_failure == "ImportError in cli"
    assert need.blocked[0].attempts == 3
    assert need.blocked[1].last_failure == "no assertions"


def test_a_dispute_shows_the_first_test_not_yet_ruled_on(flow: Flow) -> None:
    record = _paused(flow, PauseReason.DISPUTED_TEST)
    events = [
        Event("test.disputed", {"task_id": "T1", "test": "test_a", "reason": "a is wrong"}),
        Event("test.disputed", {"task_id": "T1", "test": "test_b", "reason": "b is wrong"}),
        Event("test.dispute_resolved", {"task_id": "T1", "test": "test_b", "decision": "keep"}),
    ]
    need = attention(record, events)
    assert need.dispute is not None
    assert (need.dispute.test, need.dispute.reason) == ("test_a", "a is wrong")


def test_a_package_the_resolver_gave_up_on_can_be_retried(flow: Flow) -> None:
    record = _paused(flow, PauseReason.PACKAGE_REQUEST)
    base = list(flow.store.load_events(record.run_id))
    asked = Event("package.requested", {"module": "yaml"})
    refused = Event("package.refused_by_resolver", {"module": "yaml", "reason": "x"})
    assert attention(record, [asked]).package_retry == ""
    assert attention(record, [asked, refused]).package_retry == "yaml"
    # The stage card offers to go on once the user decided, not while the resolver gave up.
    assert stage_view(record, [*base, asked], []).next_label == "Go on with the package decision"
    assert stage_view(record, [*base, asked, refused], []).next_label is None
    again = Event("package.retry", {"module": "yaml"})
    assert stage_view(record, [*base, asked, refused, again], []).next_label is not None


def test_a_running_run_needs_nothing(flow: Flow) -> None:
    assert not attention(flow.store.load_run(flow.to_spec()), []).needed


# --- the dashboard pages --------------------------------------------------------------


@pytest.fixture
def site(tmp_path: Path) -> Iterator[Site]:
    s = Site(tmp_path)
    yield s
    s.close()


def _run(site: Site) -> RunId:
    return site.store.list_runs(site.store.list_projects()[0].project_id)[0].run_id


def test_a_crash_while_showing_a_page_gives_a_reference_and_a_report(
    site: Site, log_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    location = new_project(site)

    def boom(*_a: Any) -> Any:
        raise RuntimeError(f"page broke {SECRET}")

    monkeypatch.setattr(site.svc, "project_overview", boom)
    status, _, body = site.request("GET", location)
    page = body.decode()
    assert status == 500
    found = re.search(r"Problem (ARK-[0-9A-F]{6})", page)
    assert found is not None and "ARK problem report" in page and "page broke" in page
    assert SECRET not in page
    assert found.group(1) in (log_dir / LOG_NAME).read_text(encoding="utf-8")


def test_a_paused_run_says_why_and_resumes_from_the_page(site: Site) -> None:
    location = new_project(site)
    run_id = _run(site)
    record = site.store.load_run(run_id)
    site.svc.pause_run(run_id, expected_version=record.version, reason=PauseReason.PLAN_LIMIT)
    page = site.get(location).decode()
    assert "Needs you" in page and "reserve ARK keeps for you" in page
    assert "/resume-stage" in page
    version = str(site.store.load_run(run_id).version)
    rid = urllib.parse.quote(run_id, safe="")
    assert site.post_form(f"/runs/{rid}/resume-stage", {"expected_version": version})[0] == 303
    assert site.store.load_run(run_id).status.state is RunState.INTAKE
    assert "Needs you" not in site.get(location).decode()


def test_the_page_offers_run_until_needed_and_the_decision_routes_answer(site: Site) -> None:
    location = new_project(site)
    page = site.get(location).decode()
    assert "Run until it needs me" in page and 'name="until_needed" value="1"' in page
    assert 'name="run_limit"' in page and 'name="intake_limit"' in page
    rid = urllib.parse.quote(_run(site), safe="")
    assert site.post_form(f"/runs/{rid}/stop-after-step", {})[0] == 303
    status, _, body = site.post_form(
        f"/runs/{rid}/dispute", {"task_id": "T1", "test": "t", "decision": "drop"}
    )
    assert status == 400 and b"not paused for a disputed test" in body
    status, _, _ = site.post_form(f"/runs/{rid}/dispute", {"decision": "maybe"})
    assert status == 400
    status, _, body = site.post_form("/runs/nope/skip-task", {"task_id": "T1"})
    assert status == 404 and b"unknown run" in body and b"Back to projects" in body


def test_ark_report_prints_each_projects_run_and_the_last_problems(
    flow: Flow, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from ark.cli import main

    run_id = flow.to_spec()
    problem = record_problem(flow.store, run_id, RuntimeError(f"bad {SECRET}"), "a step")
    flow.store.close()  # one ARK process at a time holds the store
    assert main(["report", "--db", str(tmp_path / "ark.db")]) == 0
    out = capsys.readouterr().out
    assert "--- Project Books" in out and "State: spec" in out
    assert out.count(problem.problem_id) >= 2  # in the run's report and in the log entries
    assert "Traceback" not in out or "RuntimeError" in out
    assert SECRET not in out and "Track my books." not in out  # no brief, no credential
    assert main(["report", "--db", str(tmp_path / "none.db")]) == 0
    assert "No ARK store at" in capsys.readouterr().out


def test_pages_keep_the_origin_for_their_own_forms_and_send_no_referrer_elsewhere(
    site: Site,
) -> None:
    """With `no-referrer`, Chromium posts forms with `Origin: null` and every form is refused."""
    status, headers, _ = site.request("GET", "/new")
    assert status == 200 and headers["Referrer-Policy"] == "same-origin"


def test_the_settings_form_saves_the_limits(site: Site) -> None:
    location = new_project(site)
    pid = location.removeprefix("/projects/")
    fields = {**MODELS, "run_limit": "1200", "task_limit": "90", "intake_limit": "300"}
    assert site.post_form(f"/projects/{pid}/settings", fields)[0] == 303
    page = site.get(location).decode()
    assert 'name="run_limit" value="1200"' in page and 'name="intake_limit" value="300"' in page
    status, _, body = site.post_form(f"/projects/{pid}/settings", {**fields, "run_limit": "5"})
    assert status == 400 and b"Run limit (points): a whole number from 50 to 20000" in body
