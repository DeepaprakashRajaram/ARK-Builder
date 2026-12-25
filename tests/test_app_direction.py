"""Spec, design and the direction gate on the real store, scripted sessions (S4.3).

PRD FR-06, FR-08, FR-09, FR-45, FR-46.
"""

from __future__ import annotations

import json
from dataclasses import replace as dataclass_replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest
from tests.direction_fixtures import design_submission, spec_submission
from tests.research_fixtures import LINKS, ScriptedRunner, Step, submission

from ark.adapters.store import SqliteStore
from ark.agent.tools import ToolDef
from ark.app.direction import (
    ARCH_DOC,
    GATE_NOTE,
    SPEC_DOC,
    StepResult,
    approved_boundaries,
    gate_documents,
    latest_documents,
    run_design,
    run_spec,
    settle_direction,
)
from ark.app.intake import (
    StageDeps,
    answer_questions,
    ask_questions,
    check_scope,
    create_project,
    supported_scope,
)
from ark.app.research import run_research
from ark.domain.approvals import ApprovalKind, Decision, content_hash
from ark.domain.errors import IllegalTransition, StaleApproval
from ark.domain.ids import RunId
from ark.domain.intake import check_new_project
from ark.domain.research import POINT
from ark.domain.run import RunState
from ark.domain.values import Capped, SessionSpec, Usage
from ark.domain.vetting import PackageFacts, VettingRules

T0 = datetime(2026, 12, 23, 9, 0, tzinfo=UTC)
SCOPE = supported_scope([("python", (("cli", "command-line tool"), ("library", "library")))])
SCOPE_OK = '{"kind": "cli", "language": "python", "reason": "a tool"}'
ONE_QUESTION = json.dumps(
    {"contradictions": [], "questions": [{"text": "Top?", "why": "w", "if_skipped": "top 10"}]}
)
RULES = VettingRules((3, 13), 24, {"imghdr": "3.13", "distutils": "3.12"})


def critique(*findings: dict[str, str]) -> Step:
    return Step(submit=[{"findings": list(findings)}], tool="submit_critique")


CLEAN = critique()
BLOCKER = {"severity": "blocker", "concerns": "C1", "reason": "add does not lock the file."}


class FakeIndex:
    def __init__(self, facts: dict[str, PackageFacts]) -> None:
        self.facts_by_name = facts
        self.asked: list[str] = []

    def facts(self, name: str) -> PackageFacts:
        self.asked.append(name)
        return self.facts_by_name.get(name, PackageFacts(name, found=False))


class Crash(RuntimeError):
    pass


class CrashingRunner(ScriptedRunner):
    def run(self, spec: SessionSpec, on_event: Any) -> Any:
        raise Crash("the process stopped")


class Flow:
    def __init__(self, tmp: Path) -> None:
        self.store = SqliteStore.open(tmp / "ark.db")
        self.steps: list[Step | None] = []  # None: the session crashes
        self.specs: list[SessionSpec] = []
        self.runners: list[ScriptedRunner] = []
        self.tools: list[set[str]] = []
        self.tmp = tmp

        def factory(tools: tuple[ToolDef, ...]) -> ScriptedRunner:
            step = self.steps.pop(0)
            runner = (CrashingRunner if step is None else ScriptedRunner)(
                step or Step(), tools, self.specs
            )
            self.runners.append(runner)
            self.tools.append({t.name for t in tools})
            return runner

        self.deps = StageDeps(
            store=self.store,
            runner_factory=factory,
            scope=SCOPE,
            run_limit_micropoints=10**9,
            clock=lambda: T0,
        )

    def replies(self, tool: str) -> list[str]:
        """What the latest session with `tool` was told when it submitted."""
        for names, runner in zip(reversed(self.tools), reversed(self.runners), strict=True):
            if tool in names:
                return runner.submit_replies
        raise AssertionError(f"no session had {tool}")

    def state(self, run_id: RunId) -> RunState:
        return self.store.load_run(run_id).status.state

    def to_spec(self, *, depth: str = "standard", questions: str = ONE_QUESTION) -> RunId:
        request = check_new_project(name="Books", brief="Track my books.", depth=depth)
        _, run_id = create_project(self.store, self.tmp / f"p{len(self.specs)}", request)
        self.steps += [Step(SCOPE_OK), Step(questions)]
        check_scope(self.deps, run_id)
        ask_questions(self.deps, run_id)
        answer_questions(self.store, run_id, {})
        if depth != "skip":
            self.steps.append(Step(links=LINKS, submit=[submission()]))
        run_research(self.deps, run_id)
        assert self.state(run_id) is RunState.SPEC
        return run_id

    def to_gate(self, **design_changes: Any) -> RunId:
        run_id = self.to_spec()
        self.steps.append(Step(submit=[spec_submission()], tool="submit_spec"))
        assert run_spec(self.deps, run_id).result is StepResult.DONE
        self.steps += [
            Step(submit=[design_submission(**design_changes)], tool="submit_design"),
            CLEAN,
        ]
        assert run_design(self.deps, run_id).result is StepResult.WAITING
        assert self.state(run_id) is RunState.DIRECTION_GATE
        return run_id

    def decide(self, run_id: RunId, decision: Decision, note: str = "") -> None:
        approval = self.store.list_approvals(run_id)[-1]
        self.store.decide_approval(
            approval.approval_id,
            approval.content_hash,
            decision,
            run_id=run_id,
            expected_version=self.store.load_run(run_id).version,
            note=note,
        )


@pytest.fixture
def flow(tmp_path: Path) -> Flow:
    return Flow(tmp_path)


def test_the_spec_session_writes_a_checked_spec_with_intake_assumptions(flow: Flow) -> None:
    run_id = flow.to_spec()
    flow.steps.append(Step(submit=[spec_submission()], tool="submit_spec"))
    assert run_spec(flow.deps, run_id).result is StepResult.DONE
    assert flow.state(run_id) is RunState.DESIGN
    spec = flow.specs[-1]
    assert spec.role.value == "lead" and spec.effort == "high" and not spec.web_search
    assert "submit_spec" in spec.tools
    assert "Research brief" in spec.prompt or "research" in spec.prompt.lower()
    written = [e for e in flow.store.load_events(run_id) if e.kind == "spec.written"][-1]
    markdown = str(written.payload["markdown"])
    assert "Top? (skipped) top 10" in markdown  # FR-05: skipped question as an assumption
    assert "verdict feasible" in markdown


def test_a_spec_that_breaks_the_rules_is_sent_back_and_can_be_retried(flow: Flow) -> None:
    run_id = flow.to_spec()
    bad = spec_submission(criteria=[{"id": "C1", "text": "x", "check": "manual"}])
    flow.steps.append(Step(submit=[bad], tool="submit_spec"))
    assert run_spec(flow.deps, run_id).result is StepResult.RETRY
    assert "manual_reason" in flow.runners[-1].submit_replies[0]
    assert flow.state(run_id) is RunState.SPEC
    flow.steps.append(Step(submit=[spec_submission()], tool="submit_spec"))
    assert run_spec(flow.deps, run_id).result is StepResult.DONE


def test_research_skipped_is_written_into_the_spec(flow: Flow) -> None:
    run_id = flow.to_spec(depth="skip")
    flow.steps.append(Step(submit=[spec_submission()], tool="submit_spec"))
    run_spec(flow.deps, run_id)
    written = [e for e in flow.store.load_events(run_id) if e.kind == "spec.written"][-1]
    assert "Research was skipped at the user's request" in str(written.payload["markdown"])


def test_the_design_opens_the_direction_gate_bound_to_the_documents(flow: Flow) -> None:
    run_id = flow.to_gate()
    approval = flow.store.list_approvals(run_id)[-1]
    assert approval.kind is ApprovalKind.DIRECTION and approval.decision is None
    events = flow.store.load_events(run_id)
    docs = latest_documents(events)
    assert docs is not None and {SPEC_DOC, ARCH_DOC} <= set(docs) and GATE_NOTE not in docs
    covered = gate_documents(events)
    assert covered is not None and set(covered) == {*docs, GATE_NOTE}
    # FR-09: the hash covers everything shown, the gate note included.
    assert approval.content_hash == content_hash(ApprovalKind.DIRECTION, covered)
    assert approval.rendered_text.startswith(f"===== {GATE_NOTE} =====")
    assert "### JSON file (simplest)" in docs[ARCH_DOC]
    design, review = flow.specs[-2], flow.specs[-1]
    assert "submit_design" in design.tools and "C1" in design.prompt
    assert "submit_critique" in review.tools and review.effort == "high"
    note = covered[GATE_NOTE]
    assert "None: all 3 come from your brief or answers." in note
    assert "The reviewer found nothing that would make the design fail." in note
    assert "Changes since" not in note  # the first gate has nothing to compare with


def test_a_design_citing_links_outside_the_research_is_sent_back(flow: Flow) -> None:
    run_id = flow.to_spec()
    flow.steps.append(Step(submit=[spec_submission()], tool="submit_spec"))
    run_spec(flow.deps, run_id)
    bad = design_submission(
        rejected=[{"name": "x", "why": "y", "source": "https://other.example.org/"}]
    )
    flow.steps.append(Step(submit=[bad], tool="submit_design"))
    assert run_design(flow.deps, run_id).result is StepResult.RETRY
    assert "not in the research brief" in flow.runners[-1].submit_replies[0]
    assert flow.state(run_id) is RunState.DESIGN


def test_approval_moves_to_planning_and_records_the_boundary_rules(flow: Flow) -> None:
    run_id = flow.to_gate()
    flow.decide(run_id, Decision.APPROVE)
    out = settle_direction(flow.deps, run_id)
    assert out is not None and out.result is StepResult.DONE
    assert flow.state(run_id) is RunState.PLANNING
    rules = approved_boundaries(flow.store.load_events(run_id))
    assert rules is not None and [m.name for m in rules.modules] == ["cli", "core"]
    assert settle_direction(flow.deps, run_id) is None  # applied once


def test_request_changes_goes_back_to_the_spec_with_the_note(flow: Flow) -> None:
    run_id = flow.to_gate()
    flow.decide(run_id, Decision.REQUEST_CHANGES, "Add a rating from 1 to 5.")
    out = settle_direction(flow.deps, run_id)
    assert out is not None and out.result is StepResult.RETRY
    assert flow.state(run_id) is RunState.SPEC
    flow.steps.append(Step(submit=[spec_submission()], tool="submit_spec"))
    run_spec(flow.deps, run_id)
    prompt = flow.specs[-1].prompt
    assert "- Add a rating from 1 to 5." in prompt
    assert "The previous spec, to revise" in prompt
    assert approved_boundaries(flow.store.load_events(run_id)) is None


def test_stop_cancels_the_run(flow: Flow) -> None:
    run_id = flow.to_gate()
    flow.decide(run_id, Decision.STOP)
    out = settle_direction(flow.deps, run_id)
    assert out is not None and out.result is StepResult.CANCELLED
    assert flow.state(run_id) is RunState.CANCELLED


def test_a_decision_on_other_content_is_refused(flow: Flow) -> None:
    """FR-09: an approval covers exactly the content shown."""
    run_id = flow.to_gate()
    approval = flow.store.list_approvals(run_id)[-1]
    forged = content_hash(ApprovalKind.DIRECTION, {SPEC_DOC: "something else"})
    with pytest.raises(StaleApproval):
        flow.store.decide_approval(
            approval.approval_id,
            forged,
            Decision.APPROVE,
            run_id=run_id,
            expected_version=flow.store.load_run(run_id).version,
        )
    assert settle_direction(flow.deps, run_id) is None
    assert flow.state(run_id) is RunState.DIRECTION_GATE


def test_spec_and_design_run_only_in_their_states(flow: Flow) -> None:
    run_id = flow.to_spec()
    with pytest.raises(IllegalTransition):
        run_design(flow.deps, run_id)
    flow.steps.append(Step(submit=[spec_submission()], tool="submit_spec"))
    run_spec(flow.deps, run_id)
    with pytest.raises(IllegalTransition):
        run_spec(flow.deps, run_id)


def test_after_a_rejection_only_the_fixed_fields_need_resending(flow: Flow) -> None:
    run_id = flow.to_spec()
    flow.steps.append(Step(submit=[spec_submission()], tool="submit_spec"))
    run_spec(flow.deps, run_id)
    first = design_submission()
    first.pop("data_and_errors")
    flow.steps += [
        Step(
            submit=[first, {"data_and_errors": "JSON file; errors exit 2."}],
            tool="submit_design",
        ),
        CLEAN,
    ]
    assert run_design(flow.deps, run_id).result is StepResult.WAITING
    replies = flow.replies("submit_design")
    assert "Resend only the top-level fields you change" in replies[0]
    assert replies[1] == "Accepted. Stop now."


# ------------------------------------------------------------------ FR-09: re-approval diff


def test_a_second_gate_shows_only_what_changed(flow: Flow) -> None:
    run_id = flow.to_gate()
    flow.decide(run_id, Decision.REQUEST_CHANGES, "Use SQLite.")
    settle_direction(flow.deps, run_id)
    changed = design_submission(
        recommendation={"option": "SQLite", "why": "the user asked", "would_change": "none"}
    )
    flow.steps += [
        Step(submit=[spec_submission()], tool="submit_spec"),
        Step(submit=[changed], tool="submit_design"),
        CLEAN,
    ]
    run_spec(flow.deps, run_id)
    assert run_design(flow.deps, run_id).result is StepResult.WAITING
    events = flow.store.load_events(run_id)
    covered = gate_documents(events)
    assert covered is not None
    note = covered[GATE_NOTE]
    assert "## Changes since the version you were last shown" in note
    assert "- `ARCHITECTURE.md`: changed" in note
    assert "+**SQLite.** the user asked" in note
    assert "- `SPEC.md`: unchanged" in note
    assert "- `docs/decisions/001-store-as-json.md`: unchanged" in note
    approval = flow.store.list_approvals(run_id)[-1]
    assert approval.content_hash == content_hash(ApprovalKind.DIRECTION, covered)


# ------------------------------------------------------------------ package vetting


def _with_package(name: str, **extra: Any) -> dict[str, Any]:
    sub = design_submission(**extra)
    sub["options"][0]["packages"] = [{"name": name, "version": "1", "source": LINKS[0]}]
    return sub


STALE = PackageFacts("toml", True, "0.10.2", date(2020, 11, 1), licence="MIT")
OLD_PYTHON = PackageFacts("oldpy", True, "1.0", date(2026, 6, 1), requires_python="<3.12")
VULN = PackageFacts("vulny", True, "2.0", date(2026, 6, 1), vulns=("GHSA-xxxx",))


def _vetting_flow(flow: Flow, facts: dict[str, PackageFacts]) -> FakeIndex:
    index = FakeIndex(facts)
    flow.deps = dataclass_replace(flow.deps, package_index=index, vetting={"python": RULES})
    return index


def test_a_stale_package_is_sent_back_and_can_be_kept_with_a_reason(flow: Flow) -> None:
    index = _vetting_flow(flow, {"toml": STALE})
    run_id = flow.to_spec()
    flow.steps.append(Step(submit=[spec_submission()], tool="submit_spec"))
    run_spec(flow.deps, run_id)
    keep = {"accepted_risks": [{"package": "toml", "reason": "read-only, tiny files"}]}
    flow.steps += [Step(submit=[_with_package("toml"), keep], tool="submit_design"), CLEAN]
    assert run_design(flow.deps, run_id).result is StepResult.WAITING
    replies = flow.replies("submit_design")
    assert "package check: toml: last release 2020-11-01, 73 months ago" in replies[0]
    assert replies[1] == "Accepted. Stop now."
    assert index.asked == ["toml"]  # read once for the whole session
    covered = gate_documents(flow.store.load_events(run_id))
    assert covered is not None
    note = covered[GATE_NOTE]
    assert "- toml: last release 2020-11-01, 73 months ago. Accepted by the design: read-only" in (
        note
    )
    assert "- toml 0.10.2, 2020-11-01, MIT" in note
    assert "toml: read-only, tiny files" in covered[ARCH_DOC]
    vetted = [e for e in flow.store.load_events(run_id) if e.kind == "design.vetted"]
    assert len(vetted) == 1 and "2020-11-01" in str(vetted[0].payload["facts"])


@pytest.mark.parametrize(
    ("package", "why"),
    [
        ("oldpy", "requires Python '<3.12', the project targets 3.13"),
        ("nosuchpkg", "PyPI has no package with this name"),
        ("vulny", "2.0 has known vulnerabilities: GHSA-xxxx"),
    ],
)
def test_packages_that_would_fail_are_sent_back(flow: Flow, package: str, why: str) -> None:
    _vetting_flow(flow, {"oldpy": OLD_PYTHON, "vulny": VULN})
    run_id = flow.to_spec()
    flow.steps.append(Step(submit=[spec_submission()], tool="submit_spec"))
    run_spec(flow.deps, run_id)
    keep = {"accepted_risks": [{"package": package, "reason": "trust me"}]}
    flow.steps += [Step(submit=[_with_package(package), keep], tool="submit_design"), CLEAN]
    out = run_design(flow.deps, run_id)
    replies = flow.replies("submit_design")
    assert why in replies[0]
    if package == "vulny":  # a known vulnerability can be kept with a reason
        assert replies[1] == "Accepted. Stop now."
        assert out.result is not StepResult.RETRY
    else:  # it would not install: no reason keeps it
        assert why in replies[1] and out.result is StepResult.RETRY


def test_a_removed_standard_library_module_is_sent_back(flow: Flow) -> None:
    _vetting_flow(flow, {})
    run_id = flow.to_spec()
    flow.steps.append(Step(submit=[spec_submission()], tool="submit_spec"))
    run_spec(flow.deps, run_id)
    uses = design_submission(interfaces=["books.core.kind(path) -> str  # imghdr.what"])
    fixed = {"interfaces": ["books.core.kind(path) -> str  # magic bytes"]}
    flow.steps += [Step(submit=[uses, fixed], tool="submit_design"), CLEAN]
    assert run_design(flow.deps, run_id).result is StepResult.WAITING
    assert (
        "imghdr: removed from the standard library in Python 3.13"
        in (flow.runners[-2].submit_replies[0])
    )


# ------------------------------------------------------------------ the independent review


def test_a_review_blocker_is_fixed_once_and_reviewed_again(flow: Flow) -> None:
    run_id = flow.to_spec()
    flow.steps.append(Step(submit=[spec_submission()], tool="submit_spec"))
    run_spec(flow.deps, run_id)
    flow.steps += [
        Step(submit=[design_submission()], tool="submit_design"),
        critique(BLOCKER, {"severity": "note", "concerns": "data", "reason": "back up the file"}),
        Step(
            submit=[{"data_and_errors": "A JSON list, written atomically; errors exit 2."}],
            tool="submit_design",
        ),
        CLEAN,
    ]
    assert run_design(flow.deps, run_id).result is StepResult.WAITING
    fix_prompt = flow.specs[-2].prompt
    assert "add does not lock the file." in fix_prompt and '"drivers"' in fix_prompt
    events = flow.store.load_events(run_id)
    assert [e.payload["fix"] for e in events if e.kind == "design.accepted"] == [False, True]
    covered = gate_documents(events)
    assert covered is not None
    note = covered[GATE_NOTE]
    assert "A first review found 1 blocker(s); the design was revised once to fix them:" in note
    assert "- **blocker** (C1): add does not lock the file." in note
    assert "The reviewer found nothing that would make the design fail." in note
    assert "written atomically" in covered[ARCH_DOC]


def test_a_blocker_left_after_the_fix_is_shown_at_the_gate(flow: Flow) -> None:
    run_id = flow.to_spec()
    flow.steps.append(Step(submit=[spec_submission()], tool="submit_spec"))
    run_spec(flow.deps, run_id)
    flow.steps += [
        Step(submit=[design_submission()], tool="submit_design"),
        critique(BLOCKER),
        Step(submit=[{}], tool="submit_design"),  # keeps the design as it is
        critique(BLOCKER),
    ]
    assert run_design(flow.deps, run_id).result is StepResult.WAITING
    note = (gate_documents(flow.store.load_events(run_id)) or {})[GATE_NOTE]
    assert "- **blocker** (C1): add does not lock the file." in note
    assert "still open after one fix" in note
    assert sum(1 for e in flow.store.load_events(run_id) if e.kind == "critique.started") == 2


def test_a_failed_review_does_not_block_the_gate(flow: Flow) -> None:
    run_id = flow.to_spec()
    flow.steps.append(Step(submit=[spec_submission()], tool="submit_spec"))
    run_spec(flow.deps, run_id)
    bad = {"findings": [{"severity": "maybe", "concerns": "C1", "reason": "r"}]}
    flow.steps += [
        Step(submit=[design_submission()], tool="submit_design"),
        Step(submit=[bad] * 4, tool="submit_critique"),
    ]
    assert run_design(flow.deps, run_id).result is StepResult.WAITING
    note = (gate_documents(flow.store.load_events(run_id)) or {})[GATE_NOTE]
    assert "No independent review: no review passed ARK's checks." in note


def test_a_review_stopped_by_its_point_cap_says_so_at_the_gate(flow: Flow) -> None:
    run_id = flow.to_spec()
    flow.steps.append(Step(submit=[spec_submission()], tool="submit_spec"))
    run_spec(flow.deps, run_id)
    flow.steps += [
        Step(submit=[design_submission()], tool="submit_design"),
        Step(tool="submit_critique", result=Capped(Usage(micropoints=13 * POINT))),
    ]
    assert run_design(flow.deps, run_id).result is StepResult.WAITING
    note = (gate_documents(flow.store.load_events(run_id)) or {})[GATE_NOTE]
    assert "the review session reached its point cap before sending a review" in note


def test_a_spec_stopped_by_its_point_cap_says_so(flow: Flow) -> None:
    run_id = flow.to_spec()
    flow.steps.append(Step(tool="submit_spec", result=Capped(Usage(micropoints=13 * POINT))))
    run_spec(flow.deps, run_id)
    failed = [e for e in flow.store.load_events(run_id) if e.kind == "spec.failed"]
    assert (
        failed[-1].payload["reason"]
        == "the session reached its point cap before sending a submission"
    )


def test_a_crash_after_the_design_is_accepted_does_not_redo_the_design(flow: Flow) -> None:
    run_id = flow.to_spec()
    flow.steps.append(Step(submit=[spec_submission()], tool="submit_spec"))
    run_spec(flow.deps, run_id)
    flow.steps += [Step(submit=[design_submission()], tool="submit_design"), None]
    with pytest.raises(Crash):
        run_design(flow.deps, run_id)
    assert flow.state(run_id) is RunState.DESIGN
    flow.steps.append(CLEAN)  # only the review runs again
    assert run_design(flow.deps, run_id).result is StepResult.WAITING
    events = flow.store.load_events(run_id)
    assert sum(1 for e in events if e.kind == "design.started") == 1
    assert sum(1 for e in events if e.kind == "design.accepted") == 1


def test_a_retry_continues_the_draft_a_failed_design_session_left(flow: Flow) -> None:
    run_id = flow.to_spec()
    flow.steps.append(Step(submit=[spec_submission()], tool="submit_spec"))
    run_spec(flow.deps, run_id)
    draft = design_submission(data_and_errors="x" * 4_500)
    flow.steps.append(Step(submit=[draft] * 4, tool="submit_design"))
    assert run_design(flow.deps, run_id).result is StepResult.RETRY
    assert "is 4500 characters; shorten it to at most 4000" in flow.replies("submit_design")[0]
    flow.steps += [
        Step(submit=[{"data_and_errors": "A JSON list; errors exit 2."}], tool="submit_design"),
        CLEAN,
    ]
    assert run_design(flow.deps, run_id).result is StepResult.WAITING
    prompt = flow.specs[-2].prompt
    assert "ran out of submissions" in prompt and "shorten it to at most 4000" in prompt
    started = [e for e in flow.store.load_events(run_id) if e.kind == "design.started"]
    assert [e.payload.get("continued") for e in started] == [False, True]
