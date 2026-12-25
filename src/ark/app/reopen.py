"""Reopen a finished project with a new brief (B6, FR-51).

A reopen is a new milestone after the end (B2): the finished run's last
milestone is marked accepted, `project.reopened` records the new brief, and the
run goes back to Spec. Everything the project already has stays: its plans,
recorded tests, ledger and commits are in the same run, so the new milestone
is planned, tested and built on top of them, and final acceptance runs every
test of the whole project.

- `project_base`: where the project's milestones are counted from: the latest
  direction approval that is not a reopen's (those are marked `extends`).
- `since_reopen`: the events after the latest reopen, for steps that happen
  once per build (handover).
- `built_spec`: the spec as it was built, which a reopen's spec must keep.
"""

from __future__ import annotations

from collections.abc import Sequence

from ark.domain.errors import IllegalTransition
from ark.domain.ids import RunId
from ark.domain.intake import IntakeError
from ark.domain.ports import Store
from ark.domain.run import RunEvent, RunState
from ark.domain.run import apply as apply_run
from ark.domain.spec import Spec, spec_from_json
from ark.domain.values import Event, StateChange

REOPENED = "project.reopened"
MAX_BRIEF = 20_000


def reopened(events: Sequence[Event]) -> bool:
    return any(e.kind == REOPENED for e in events)


def reopen_brief(events: Sequence[Event]) -> str:
    """The latest reopen's brief ("" when the project was never reopened)."""
    found = next((e for e in reversed(events) if e.kind == REOPENED), None)
    return str(found.payload.get("brief") or "") if found is not None else ""


def project_base(events: Sequence[Event]) -> int:
    """The index of the direction approval the project's milestones count from (-1: none)."""
    for i in range(len(events) - 1, -1, -1):
        e = events[i]
        if e.kind == "direction.approved" and not e.payload.get("extends"):
            return i
    return -1


def since_reopen(events: Sequence[Event]) -> Sequence[Event]:
    """The events after the latest reopen; all of them if there was none."""
    at = max((i for i, e in enumerate(events) if e.kind == REOPENED), default=-1)
    return events[at + 1 :]


def built_spec(events: Sequence[Event]) -> Spec | None:
    """The spec standing when the project was last reopened: what was built."""
    at = max((i for i, e in enumerate(events) if e.kind == REOPENED), default=-1)
    for e in reversed(events[: at + 1] if at >= 0 else ()):
        if e.kind == "spec.written":
            return spec_from_json(str(e.payload["spec"]))
    return None


def reopen_project(store: Store, run_id: RunId, brief: str) -> None:
    """Start a new milestone on a finished project: back to Spec with `brief`."""
    from ark.app.plan import milestone_index

    text = brief.strip()
    if not text:
        raise IntakeError("say what to add or change")
    if len(text) > MAX_BRIEF:
        raise IntakeError(f"the brief is {len(text)} characters; at most {MAX_BRIEF}")
    record = store.load_run(run_id)
    if record.status.state not in (RunState.COMPLETED, RunState.INCOMPLETE):
        raise IllegalTransition(
            "run", record.status.state, RunEvent.REOPEN, "only a finished build can be reopened"
        )
    events = store.load_events(run_id)
    index = milestone_index(events)
    store.append(
        [
            # The finished build's last milestone is done: the reopen plans the next one.
            Event("milestone.accepted", {"index": index, "name": "built", "reopened": True}),
            Event(REOPENED, {"brief": text, "milestone": index + 1}),
        ],
        StateChange(
            run_id=run_id,
            run=apply_run(record.status, RunEvent.REOPEN),
            expected_version=record.version,
        ),
    )


__all__ = [
    "REOPENED",
    "built_spec",
    "project_base",
    "reopen_brief",
    "reopen_project",
    "reopened",
    "since_reopen",
]
