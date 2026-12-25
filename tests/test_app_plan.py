"""Planning and the plan gate (S4.4): checked plans, routes, estimate, SEC-17."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
from tests.direction_fixtures import spec_submission
from tests.research_fixtures import Step
from tests.test_app_direction import Flow

from ark.app.direction import GATE_NOTE, StepResult, run_spec, settle_direction
from ark.app.plan import (
    DEFAULT_RUN_LIMIT,
    PLAN_DOC,
    approved_plan,
    plan_approval_valid,
    python_stub_reader,
    run_plan,
    settle_plan,
    task_estimate,
)
from ark.app.routing import Route
from ark.domain.approvals import ApprovalKind, Decision
from ark.domain.ids import RunId
from ark.domain.plan import guarded_provides
from ark.domain.research import POINT
from ark.domain.run import RunState
from ark.domain.values import Capped, Event, StateChange, Usage


def plan_submission(**changes: Any) -> dict[str, Any]:
    plan: dict[str, Any] = {
        "tasks": [
            {
                "id": "T1",
                "title": "Storage",
                "goal": "Store and list books in a JSON file.",
                "criteria": ["C1"],
                "depends_on": [],
                "write_set": ["src/books/core.py"],
                "provides": [
                    {
                        "file": "src/books/core.py",
                        "stub": "def add(title: str, author: str) -> None: ...\n"
                        "def titles() -> list[str]: ...\n",
                    }
                ],
                "uses": [],
                "mark": "routine",
                "mark_reason": "two small functions",
                "instructions": "Write add() and titles() over books.json in the current folder.",
            },
            {
                "id": "T2",
                "title": "Command line",
                "goal": "Add and list from the command line.",
                "criteria": ["C2", "C3"],
                "depends_on": ["T1"],
                "write_set": ["src/books/cli.py"],
                "provides": [
                    {"file": "src/books/cli.py", "stub": "def main(argv: list[str]) -> int: ..."}
                ],
                "uses": ["books.core.add", "books.core.titles"],
                "mark": "routine",
                "mark_reason": "argument parsing only",
                "instructions": "Write main(argv) with argparse: add TITLE AUTHOR, list.",
            },
        ],
        "packages": [],
    }
    out = copy.deepcopy(plan)
    out.update(changes)
    return out


def submit(*plans: dict[str, Any]) -> Step:
    return Step(submit=list(plans), tool="submit_plan")


def to_planning(flow: Flow) -> RunId:
    run_id = flow.to_gate()
    flow.decide(run_id, Decision.APPROVE)
    settle_direction(flow.deps, run_id)
    assert flow.state(run_id) is RunState.PLANNING
    return run_id


def to_plan_gate(flow: Flow, plan: dict[str, Any] | None = None) -> RunId:
    run_id = to_planning(flow)
    flow.steps.append(submit(plan or plan_submission()))
    assert run_plan(flow.deps, run_id).result is StepResult.WAITING
    assert flow.state(run_id) is RunState.PLAN_GATE
    return run_id


def plan_approval(flow: Flow, run_id: RunId) -> Any:
    return [a for a in flow.store.list_approvals(run_id) if a.kind is ApprovalKind.PLAN][-1]


@pytest.fixture
def flow(tmp_path: Path) -> Flow:
    return Flow(tmp_path)


def test_a_checked_plan_opens_the_plan_gate_with_routes_and_an_estimate(flow: Flow) -> None:
    run_id = to_plan_gate(flow)
    approval = plan_approval(flow, run_id)
    text = approval.rendered_text
    assert "| T1 Storage | C1 | - |" in text
    assert "`books.core.add(title: str, author: str) -> None`" in text
    assert "tests/acceptance/test_t1.py" in text
    assert f"Run limit: {DEFAULT_RUN_LIMIT} points" in text
    assert text.index(f"===== {GATE_NOTE} =====") < text.index(f"===== {PLAN_DOC} =====")
    written = [e for e in flow.store.load_events(run_id) if e.kind == "plan.written"][-1]
    assert written.payload["tasks"] == 2
    low, high = written.payload["estimate_low"], written.payload["estimate_high"]
    assert isinstance(low, int) and isinstance(high, int) and low < high


def test_a_plan_with_a_cycle_is_sent_back_and_the_fix_accepted(flow: Flow) -> None:
    run_id = to_planning(flow)
    cyclic = plan_submission()
    cyclic["tasks"][0]["depends_on"] = ["T2"]
    flow.steps.append(submit(cyclic, plan_submission()))
    assert run_plan(flow.deps, run_id).result is StepResult.WAITING
    replies = flow.replies("submit_plan")
    assert "cycle: T1 -> T2 -> T1" in replies[0]
    assert replies[1].startswith("Accepted")


def test_a_plan_that_leaves_a_criterion_uncovered_is_rejected(flow: Flow) -> None:
    run_id = to_planning(flow)
    partial = plan_submission()
    partial["tasks"][1]["criteria"] = ["C2"]
    flow.steps.append(submit(*[partial] * 4))
    assert run_plan(flow.deps, run_id).result is StepResult.RETRY
    assert "no task covers C3" in flow.replies("submit_plan")[0]
    failed = [e for e in flow.store.load_events(run_id) if e.kind == "plan.failed"][-1]
    assert failed.payload["reason"] == "no plan passed ARK's checks"
    assert flow.state(run_id) is RunState.PLANNING


def test_a_retry_continues_the_last_draft(flow: Flow) -> None:
    run_id = to_planning(flow)
    partial = plan_submission()
    partial["tasks"][1]["criteria"] = ["C2"]
    flow.steps.append(submit(*[partial] * 4))
    run_plan(flow.deps, run_id)
    fixed_tasks = plan_submission()["tasks"]
    flow.steps.append(submit({"tasks": fixed_tasks}))  # only the changed field
    assert run_plan(flow.deps, run_id).result is StepResult.WAITING
    prompt = flow.specs[-1].prompt
    assert "ran out of submissions" in prompt and "no task covers C3" in prompt


def test_a_plan_session_stopped_by_its_cap_says_so(flow: Flow) -> None:
    run_id = to_planning(flow)
    flow.steps.append(Step(tool="submit_plan", result=Capped(Usage(micropoints=31 * POINT))))
    assert run_plan(flow.deps, run_id).result is StepResult.RETRY
    failed = [e for e in flow.store.load_events(run_id) if e.kind == "plan.failed"][-1]
    assert (
        failed.payload["reason"] == "the plan session reached its point cap before sending a plan"
    )


def test_approving_moves_to_scaffold_and_the_plan_can_be_rebuilt(flow: Flow) -> None:
    run_id = to_plan_gate(flow)
    flow.decide(run_id, Decision.APPROVE)
    assert settle_plan(flow.deps, run_id) is not None
    assert flow.state(run_id) is RunState.SCAFFOLD
    events = flow.store.load_events(run_id)
    assert plan_approval_valid(events)
    plan = approved_plan(flow.deps, events)
    assert plan is not None and [t.tid for t in plan.tasks] == ["T1", "T2"]
    assert settle_plan(flow.deps, run_id) is None  # applied once


def test_request_changes_replans_with_the_note_and_shows_the_differences(flow: Flow) -> None:
    run_id = to_plan_gate(flow)
    flow.decide(run_id, Decision.REQUEST_CHANGES, note="Split the CLI task.")
    settle_plan(flow.deps, run_id)
    assert flow.state(run_id) is RunState.PLANNING
    changed = plan_submission()
    changed["tasks"][1]["title"] = "Command-line interface"
    flow.steps.append(submit(changed))
    assert run_plan(flow.deps, run_id).result is StepResult.WAITING
    assert "Split the CLI task." in flow.specs[-1].prompt
    note = plan_approval(flow, run_id).rendered_text
    assert "Changes since the plan you were last shown" in note
    assert "+## T2: Command-line interface" in note


def test_text_the_store_would_redact_is_sent_back_so_the_approval_can_stand(flow: Flow) -> None:
    run_id = to_planning(flow)
    leaky = plan_submission()
    leaky["tasks"][1]["instructions"] = "Call ask(model, max_tokens=MAX_TOKENS) and print it."
    flow.steps.append(submit(leaky, plan_submission()))
    assert run_plan(flow.deps, run_id).result is StepResult.WAITING
    assert "secret scan would hide" in flow.replies("submit_plan")[0]
    flow.decide(run_id, Decision.APPROVE)
    settle_plan(flow.deps, run_id)
    assert flow.state(run_id) is RunState.SCAFFOLD  # the stored plan still matches its hash


def test_stop_cancels_the_run(flow: Flow) -> None:
    run_id = to_plan_gate(flow)
    flow.decide(run_id, Decision.STOP)
    settle_plan(flow.deps, run_id)
    assert flow.state(run_id) is RunState.CANCELLED


def _tamper_plan(flow: Flow, run_id: RunId) -> None:
    """Rewrite the stored plan after it was shown, as a bug or an edit would."""
    events = flow.store.load_events(run_id)
    written = [e for e in events if e.kind == "plan.written"][-1]
    docs = json.loads(str(written.payload["documents"]))
    docs[PLAN_DOC] += "\nOne more task.\n"
    forged = Event("plan.written", {**written.payload, "documents": json.dumps(docs)})
    record = flow.store.load_run(run_id)
    flow.store.append(
        [forged], StateChange(run_id=run_id, run=None, expected_version=record.version)
    )


def test_sec17_an_approval_does_not_cover_a_plan_changed_after_it_was_shown(flow: Flow) -> None:
    run_id = to_plan_gate(flow)
    _tamper_plan(flow, run_id)
    flow.decide(run_id, Decision.APPROVE)
    outcome = settle_plan(flow.deps, run_id)
    assert outcome is not None and outcome.result is StepResult.RETRY
    assert "the approval does not cover it" in outcome.detail
    assert flow.state(run_id) is RunState.PLANNING
    assert not plan_approval_valid(flow.store.load_events(run_id))


def test_a_changed_spec_voids_the_plan_approval(flow: Flow) -> None:
    run_id = to_plan_gate(flow)
    flow.decide(run_id, Decision.APPROVE)
    settle_plan(flow.deps, run_id)
    assert plan_approval_valid(flow.store.load_events(run_id))
    # The spec is written again (as after a change during the build).
    record = flow.store.load_run(run_id)
    spec_event = [e for e in flow.store.load_events(run_id) if e.kind == "spec.written"][-1]
    flow.store.append(
        [Event("spec.written", dict(spec_event.payload))],
        StateChange(run_id=run_id, run=None, expected_version=record.version),
    )
    events = flow.store.load_events(run_id)
    assert not plan_approval_valid(events)
    assert approved_plan(flow.deps, events) is None


def test_sec17_after_a_resume_the_old_approval_still_does_not_cover_new_content(
    flow: Flow,
) -> None:
    run_id = to_plan_gate(flow)
    old = plan_approval(flow, run_id)
    flow.decide(run_id, Decision.REQUEST_CHANGES, note="smaller")
    settle_plan(flow.deps, run_id)
    flow.steps.append(submit(plan_submission(notes="Two tasks are already the minimum.")))
    run_plan(flow.deps, run_id)
    new = plan_approval(flow, run_id)
    assert new.content_hash != old.content_hash
    # A store reopened from disk (a resume) still refuses the old hash for the new request.
    flow.store.close()
    reopened = type(flow.store).open(flow.tmp / "ark.db")
    with pytest.raises(Exception, match="decision was made on"):
        reopened.decide_approval(
            new.approval_id,
            old.content_hash,
            Decision.APPROVE,
            run_id=run_id,
            expected_version=reopened.load_run(run_id).version,
        )
    reopened.close()


def test_a_task_extending_an_earlier_file_is_not_sent_to_the_lead(flow: Flow) -> None:
    plan = plan_submission()
    plan["tasks"].append(
        {
            "id": "T3",
            "title": "Sorting",
            "goal": "List titles sorted.",
            "criteria": ["C2"],
            "depends_on": ["T2"],
            "write_set": ["src/books/core.py"],
            "provides": [],
            "uses": [],
            "mark": "routine",
            "mark_reason": "small",
            "instructions": "Sort titles() output.",
        }
    )
    run_id = to_plan_gate(flow, plan)
    text = plan_approval(flow, run_id).rendered_text
    assert "## T3: Sorting" in text
    assert "changes an interface" not in text
    flow.decide(run_id, Decision.APPROVE)
    settle_plan(flow.deps, run_id)
    approved = approved_plan(flow.deps, flow.store.load_events(run_id))
    assert approved is not None
    guarded = {p.qualname for p in guarded_provides(approved, "T3")}
    assert guarded == {"books.core.add", "books.core.titles"}


def test_dependency_manifests_belong_to_the_scaffold(flow: Flow) -> None:
    run_id = to_planning(flow)
    bad = plan_submission()
    bad["tasks"][0]["write_set"] = ["src/books/core.py", "requirements.txt"]
    flow.steps.append(submit(bad, plan_submission()))
    run_plan(flow.deps, run_id)
    assert "requirements.txt is a dependency manifest" in flow.replies("submit_plan")[0]


def test_stub_reader_refuses_bodies_and_reads_canonical_signatures() -> None:
    read = python_stub_reader()
    names, error = read("src/books/core.py", "def add(t: str) -> None:\n    open('x').write(t)\n")
    assert names == () and "has a body" in error
    names, error = read(
        "src/books/core.py", "class Book:\n    title: str\n    def show(self) -> str: ...\n"
    )
    assert error == ""
    assert [n.signature for n in names] == ["books.core.Book", "books.core.Book.show() -> str"]
    assert read("README.md", "x = 1")[1] == "is not a Python source file under src/"


def test_estimates_grow_with_the_route() -> None:
    light, worker, lead = (task_estimate(r) for r in (Route.LIGHT, Route.WORKER, Route.LEAD))
    assert light[0] < worker[0] < lead[0]
    assert all(low < high for low, high in (light, worker, lead))


def test_planning_needs_a_standing_direction_approval(flow: Flow) -> None:
    run_id = flow.to_spec()
    flow.steps.append(Step(submit=[spec_submission()], tool="submit_spec"))
    run_spec(flow.deps, run_id)
    with pytest.raises(Exception, match="not in planning"):
        run_plan(flow.deps, run_id)


def test_stubs_that_do_not_fit_together_are_sent_back(flow: Flow) -> None:
    run_id = to_planning(flow)
    bad = plan_submission()
    bad["tasks"][1]["provides"] = [
        {
            "file": "src/books/cli.py",
            "stub": "from books.core import Shelf\n\n"
            "def main(argv: list[str], out: Writer) -> Shelf: ...",
        }
    ]
    flow.steps.append(submit(bad, plan_submission()))
    assert run_plan(flow.deps, run_id).result is StepResult.WAITING
    first = flow.replies("submit_plan")[0]
    assert "T2 stub src/books/cli.py line 1 imports books.core.Shelf, which neither T2 nor" in first
    assert "uses Writer in a signature but neither defines nor imports it" in first


def test_stubs_may_use_their_own_names_imports_and_earlier_tasks_names() -> None:
    from ark.app.plan import stub_consistency_problems
    from ark.domain.plan import Mark, Plan, PlanTask

    stub1 = (
        "from dataclasses import dataclass\n\n@dataclass\nclass Book:\n    title: str\n\n"
        "def add(b: 'Book') -> None: ..."
    )
    stub2 = (
        "from pathlib import Path\nfrom books.core import Book\n\n"
        "def load(p: Path) -> list[Book]: ..."
    )
    reader = python_stub_reader()

    def task(tid: str, path: str, stub: str, deps: tuple[str, ...]) -> PlanTask:
        provided, error = reader(path, stub)
        assert error == ""
        return PlanTask(
            tid,
            "t",
            "g",
            ("C1",),
            deps,
            (path,),
            provided,
            {path: stub},
            (),
            Mark.ROUTINE,
            "r",
            False,
            "i",
        )

    plan = Plan(
        (
            task("T1", "src/books/core.py", stub1, ()),
            task("T2", "src/books/store.py", stub2, ("T1",)),
        )
    )
    assert stub_consistency_problems(plan, {"books"}) == []
    unordered = Plan((task("T2", "src/books/store.py", stub2, ()), plan.tasks[0]))
    assert any(
        "imports books.core.Book" in p for p in stub_consistency_problems(unordered, {"books"})
    )


def test_a_large_plan_is_allowed_and_the_gate_says_it_is_larger_than_tested(flow: Flow) -> None:
    from ark.domain.plan import LARGE_PLAN_TASKS

    base = plan_submission()
    extra = [
        {
            **base["tasks"][1],
            "id": f"T{n}",
            "title": f"More {n}",
            "provides": [],
            "uses": [],
            "depends_on": ["T1"],
        }
        for n in range(3, LARGE_PLAN_TASKS + 3)
    ]
    run_id = to_plan_gate(flow, plan_submission(tasks=[*base["tasks"], *extra]))
    text = plan_approval(flow, run_id).rendered_text
    assert f"This plan has {LARGE_PLAN_TASKS + 2} tasks, more than ARK has been tested with" in text
