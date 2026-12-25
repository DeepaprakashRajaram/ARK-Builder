"""Handover (B3, S4.6): README, EVIDENCE.md, one status per criterion, the run's label.

The handover runs after final acceptance, in three steps. Each step is
recorded before the next, so a crash between them repeats only that step:

1. **Documents.** ARK writes its block of `README.md` (keeping anything a
   task or the user wrote outside it) and `requirements-dev.txt`, and
   commits them (`handover.documents`).
2. **Clean check.** That commit is checked in a fresh sandbox with the
   pack's own commands, the same steps the README gives the user
   (`handover.checked`).
3. **Evidence.** `EVIDENCE.md` records, for each criterion, its status
   (FR-31), the check command, its exit code, the tool versions, the skills
   used and the commit checked. It is committed and the run ends as
   COMPLETE or INCOMPLETE (`handover.finished`).

A run is INCOMPLETE when any task was blocked or skipped, any criterion is
not `verified` or `manual`, or the clean check failed (FR-31). The handover
states that no person has reviewed the code (FR-32).
"""

from __future__ import annotations

import io
import json
import re
import tarfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from ark.app.audit import Audit, audit_lock
from ark.app.build import BuildDeps, all_milestones, untar, whole_project_task
from ark.app.direction import ApprovedDirection, approved_direction
from ark.app.export_validator import validate_export
from ark.app.final_acceptance import acceptance_results, is_integration
from ark.app.plan import approved_plan, plan_approval_valid
from ark.app.reopen import since_reopen
from ark.app.security_review import review_error, review_findings
from ark.domain.errors import IllegalTransition
from ark.domain.ids import AttemptId, CommitId, RunId
from ark.domain.plan import Plan, owned_criteria
from ark.domain.run import RunEvent, RunState
from ark.domain.run import apply as apply_run
from ark.domain.task import TaskState
from ark.domain.values import Event, StateChange, UntrustedArchive

README = "README.md"
EVIDENCE = "EVIDENCE.md"
DEV_REQUIREMENTS = "requirements-dev.txt"
BEGIN = "<!-- ARK handover: begin (ARK rewrites this block) -->"
END = "<!-- ARK handover: end -->"

NOT_REVIEWED = (
    "No person has reviewed this code. ARK built and checked it automatically; "
    "running it on your own machine is your decision."
)


class Status(StrEnum):
    """Exactly one per criterion (FR-31)."""

    VERIFIED = "verified"
    FAILED = "failed"
    MANUAL = "manual"
    UNVERIFIED = "unverified"


#: Final acceptance's result -> the handover status.
_STATUS = {
    "passed": Status.VERIFIED,
    "failed": Status.FAILED,
    "manual": Status.MANUAL,
    "unverified": Status.UNVERIFIED,
    "not built": Status.UNVERIFIED,
}


def criterion_status(result: str) -> Status:
    """The FR-31 status for a final-acceptance result; anything unknown is unverified."""
    return _STATUS.get(result, Status.UNVERIFIED)


class Label(StrEnum):
    COMPLETE = "COMPLETE"
    INCOMPLETE = "INCOMPLETE"


@dataclass(frozen=True)
class HandoverInfo:
    """What the pack tells the handover: the stack, the user's commands, tool versions."""

    stack: str
    commands: tuple[tuple[str, str], ...]
    tool_versions: tuple[tuple[str, str], ...]


class HandoverStatus(StrEnum):
    WAITING = "waiting"  # the sandbox could not run the check; try again later
    FINISHED = "finished"


@dataclass(frozen=True)
class HandoverResult:
    status: HandoverStatus
    label: Label | None
    statuses: Mapping[str, Status]
    detail: str


_PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9_.\-]*)==([^\s\\;]+)")


def tool_versions(requirements: Path) -> tuple[tuple[str, str], ...]:
    """(name, version) for each pinned line of a hash-locked requirements file."""
    found: list[tuple[str, str]] = []
    for line in requirements.read_text(encoding="utf-8").splitlines():
        match = _PIN.match(line.strip())
        if match:
            found.append((match.group(1), match.group(2)))
    return tuple(found)


# ------------------------------------------------------------------ documents


def _markdown_cell(text: str) -> str:
    return " ".join(text.split()).replace("|", "\\|")


#: B5b: how a web app's browser tests run on the user's machine, by helper file.
BROWSER_SETUP = {
    "tests/acceptance/ark_web.py": "pip install playwright==1.66.1 && playwright install chromium",
    "tests/acceptance/ark_web.ts": (
        "npm install --no-save playwright-core@1.66.1 && npx playwright-core install chromium"
    ),
}


def security_lines(events: Sequence[Event], overall: str) -> list[str]:
    """B7: what the security review found, each finding with its test."""
    findings = review_findings(events)
    error = review_error(events)
    if not findings:
        return [f"- {error}." if error else "- The review found nothing it could show with a test."]
    state = "its test passes" if overall == "passed" else "see the clean check above"
    return [
        f"- **{f.get('severity', '')}** {f.get('title', '')} (`{f.get('test', '')}`): {state}. "
        f"{f.get('why', '')}"
        for f in findings
    ]


def readme_block(
    direction: ApprovedDirection, plan: Plan, info: HandoverInfo, browser_setup: str = ""
) -> str:
    """ARK's part of the README: what it is, how to install, run and check it."""
    lines = [BEGIN, f"# {direction.title}", ""]
    goals = direction.spec.goals
    if goals:
        lines += [*(f"- {g}" for g in goals), ""]
    lines += [f"Built by ARK with the {info.stack} stack.", "", f"> {NOT_REVIEWED}", ""]
    lines += ["## Commands", "", "| Step | Command |", "| :--- | :--- |"]
    lines += [f"| {_markdown_cell(step)} | `{command}` |" for step, command in info.commands]
    if plan.scripts:
        lines += ["", "## Console commands", "", "After installing:", ""]
        lines += [f"- `{name}` runs `{target}`" for name, target in sorted(plan.scripts.items())]
    if browser_setup:
        lines += [
            "",
            "## Browser tests",
            "",
            "The acceptance tests open the app in headless Chromium through Playwright. "
            "ARK ran them on its own pinned Chromium; on your machine, install Playwright's "
            "once, before the tests:",
            "",
            f"`{browser_setup}`",
        ]
    lines += [
        "",
        "## Documents",
        "",
        "- `SPEC.md`: what was asked for, as numbered criteria.",
        "- `ARCHITECTURE.md`: the approved design.",
        "- `PLAN.md`: the tasks ARK built.",
        f"- `{EVIDENCE}`: each criterion's status and how it was checked.",
        END,
    ]
    return "\n".join(lines) + "\n"


def with_readme(existing: bytes | None, block: str) -> bytes:
    """The README with ARK's block replaced, or added at the top; other text is kept."""
    if existing is None:
        return block.encode("utf-8")
    text = existing.decode("utf-8", errors="replace")
    start, end = text.find(BEGIN), text.find(END)
    if start != -1 and end > start:
        after = text[end + len(END) :].lstrip("\n")
        return (text[:start] + block + ("\n" + after if after else "")).encode("utf-8")
    return (block + "\n" + text).encode("utf-8")


def dev_requirements(info: HandoverInfo) -> bytes:
    lines = ["# The check tools at the versions ARK used (written by ARK's handover)."]
    lines += [f"{name}=={version}" for name, version in info.tool_versions]
    return ("\n".join(lines) + "\n").encode("utf-8")


@dataclass(frozen=True)
class _Checked:
    commit: str
    overall: str
    stages: list[dict[str, object]]
    criterion_tests: dict[str, list[str]]


def evidence_text(
    *,
    direction: ApprovedDirection,
    plan: Plan,
    statuses: Mapping[str, Status],
    checked: _Checked,
    info: HandoverInfo,
    skills_by_task: Mapping[str, Sequence[str]],
    label: Label,
    reasons: Sequence[str],
    audit: Sequence[str] = (),
    security: Sequence[str] = (),
) -> str:
    """EVIDENCE.md (FR-30): one status per criterion and how ARK checked it."""
    test_stage = next((s for s in checked.stages if s.get("stage") == "test"), None)
    test_exit = test_stage.get("exit_code") if test_stage else None
    lines = [
        f"# Evidence: {direction.title}",
        "",
        f"**Run: {label.value}.**" + (" " + " ".join(reasons) if reasons else ""),
        "",
        f"> {NOT_REVIEWED}",
        "",
        f"- **Commit checked:** `{checked.commit}`, in a fresh sandbox with no network.",
        f"- **Clean check:** {checked.overall}.",
        "- **Tool versions:** "
        + (", ".join(f"{n} {v}" for n, v in info.tool_versions) or "not recorded"),
        "",
        "## Checks run",
        "",
        "| Stage | Command | Exit code | Result |",
        "| :--- | :--- | :--- | :--- |",
    ]
    for stage in checked.stages:
        lines.append(
            f"| {stage.get('stage')} | `{_markdown_cell(str(stage.get('command', '')))}` "
            f"| {stage.get('exit_code')} | {stage.get('status')} |"
        )
    if audit:
        lines += ["", "## Dependency audit", "", *audit]
    if security:
        lines += ["", "## Security review", "", *security]
    lines += ["", "## Criteria", ""]
    criteria = {c.cid: c for c in direction.spec.criteria}
    for cid, status in statuses.items():
        criterion = criteria.get(cid)
        owners = [t.tid for t in plan.tasks if cid in owned_criteria(plan, t.tid)]
        skills = sorted(
            {s for t in plan.tasks if cid in t.criteria for s in skills_by_task.get(t.tid, ())}
        )
        lines += [f"### {cid}: {status.value}", ""]
        if criterion is not None:
            lines += [criterion.text, ""]
        if status is Status.MANUAL:
            reason = criterion.manual_reason if criterion is not None else ""
            lines.append(
                "- **How:** checked by a person, not by ARK." + (f" {reason}" if reason else "")
            )
        else:
            tests = checked.criterion_tests.get(cid, [])
            lines.append(f"- **Command:** the test stage under Checks run (exit code {test_exit})")
            lines.append(
                "- **Tests:** " + (", ".join(f"`{t}`" for t in tests) if tests else "none ran")
            )
        lines.append(f"- **Built by:** {', '.join(owners) or 'no task'}")
        lines.append(f"- **Skills used:** {', '.join(skills) or 'none'}")
        lines.append(f"- **Commit checked:** `{checked.commit}`")
        lines.append("")
    return "\n".join(lines)


# ------------------------------------------------------------------ the step


def _last(events: Sequence[Event], kind: str) -> Event | None:
    """The latest `kind` event of this build: a reopened project hands over again (B6)."""
    return next((e for e in reversed(since_reopen(events)) if e.kind == kind), None)


def _tar(files: Mapping[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for name, data in sorted(files.items()):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _commit_files(deps: BuildDeps, updates: Mapping[str, bytes], attempt: str) -> CommitId:
    """Commit `updates` onto the tip; with nothing to change, the tip itself."""
    repo = deps.repair.repo
    tip = repo.tip()
    files = untar(repo.archive(tip))
    if all(files.get(name) == data for name, data in updates.items()):
        return tip
    tree = validate_export(UntrustedArchive(_tar({**files, **updates})))
    commit = repo.stage_candidate(tree, AttemptId(attempt))
    repo.accept(commit, tip)
    return commit


def _append(
    deps: BuildDeps, run_id: RunId, events: Sequence[Event], run_event: RunEvent | None = None
) -> None:
    store = deps.stages.store
    record = store.load_run(run_id)
    store.append(
        list(events),
        StateChange(
            run_id=run_id,
            run=apply_run(record.status, run_event) if run_event is not None else None,
            expected_version=record.version,
        ),
    )


def skills_used(events: Sequence[Event]) -> dict[str, list[str]]:
    """Task id -> the skills assigned to its sessions (`skill.assigned`)."""
    out: dict[str, list[str]] = {}
    for e in events:
        if e.kind != "skill.assigned":
            continue
        task = str(e.payload.get("task_id", ""))
        for name in str(e.payload.get("skills", "")).split(","):
            if name and name not in out.setdefault(task, []):
                out[task].append(name)
    return out


def run_handover(deps: BuildDeps, run_id: RunId, info: HandoverInfo) -> HandoverResult:
    """Write the documents, check them in a clean sandbox, write the evidence, finish."""
    store = deps.stages.store
    record = store.load_run(run_id)
    if record.status.state is not RunState.HANDOVER:
        raise IllegalTransition(
            "run", record.status.state, RunEvent.HANDOVER_COMPLETE, "not in Handover"
        )
    events = store.load_events(run_id)
    results = acceptance_results(events)
    direction = approved_direction(deps.stages, events)
    plan = approved_plan(deps.stages, events) if plan_approval_valid(events) else None
    if results is None or direction is None or plan is None:
        raise IllegalTransition(
            "run", RunState.HANDOVER, RunEvent.HANDOVER_COMPLETE, "no final acceptance stands"
        )
    plan = all_milestones(deps, events, plan)
    statuses = {
        c.cid: criterion_status(results.get(c.cid, "not built")) for c in direction.spec.criteria
    }

    documents = _last(events, "handover.documents")
    if documents is None:
        repo = deps.repair.repo
        tree = untar(repo.archive(repo.tip()))
        existing = tree.get(README)
        setup = next((cmd for path, cmd in BROWSER_SETUP.items() if path in tree), "")
        commit = _commit_files(
            deps,
            {
                README: with_readme(existing, readme_block(direction, plan, info, setup)),
                DEV_REQUIREMENTS: dev_requirements(info),
            },
            "handover-documents",
        )
        _append(deps, run_id, [Event("handover.documents", {"commit": commit})])
        events = store.load_events(run_id)
        documents_commit = commit
    else:
        documents_commit = CommitId(str(documents.payload["commit"]))

    checked_event = _last(events, "handover.checked")
    if checked_event is None:
        built = {
            str(t)
            for t, s in record.tasks.items()
            if s.state is TaskState.DONE and not is_integration(str(t))
        }
        files = untar(deps.repair.repo.archive(documents_commit))
        if built:
            task = whole_project_task(
                plan,
                events,
                built,
                tid="handover",
                goal="Handover: check the delivered project in a clean sandbox.",
                committed=files,
            )
            verdict = deps.repair.verifier(
                commit=documents_commit, files=files, base_files=files, task=task
            )
            if verdict.infra_error:
                return HandoverResult(HandoverStatus.WAITING, None, statuses, verdict.infra_error)
            overall = verdict.overall
            stages: list[dict[str, object]] = [
                {
                    "stage": s.stage,
                    "command": " ".join(s.command),
                    "exit_code": s.exit_code,
                    "status": s.status,
                }
                for s in verdict.stages
            ]
            criterion_tests = {c: list(ids) for c, ids in (task.criterion_tests or {}).items()}
        else:
            overall, stages, criterion_tests = "failed", list[dict[str, object]](), {}
        _append(
            deps,
            run_id,
            [
                Event(
                    "handover.checked",
                    {
                        "commit": documents_commit,
                        "overall": overall,
                        "stages": json.dumps(stages),
                        "criterion_tests": json.dumps(criterion_tests),
                    },
                )
            ],
        )
        events = store.load_events(run_id)
        checked = _Checked(str(documents_commit), overall, stages, criterion_tests)
    else:
        checked = _Checked(
            commit=str(checked_event.payload["commit"]),
            overall=str(checked_event.payload["overall"]),
            stages=json.loads(str(checked_event.payload["stages"])),
            criterion_tests=json.loads(str(checked_event.payload["criterion_tests"])),
        )

    audited = _last(events, "handover.audited")
    if audited is None:
        # B7: every locked package version against OSV, once per handover.
        tip_files = untar(deps.repair.repo.archive(deps.repair.repo.tip()))
        audit = audit_lock(tip_files, deps.stages.advisories)
        _append(deps, run_id, [Event("handover.audited", {"audit": audit.to_json()})])
        events = store.load_events(run_id)
    else:
        audit = Audit.from_json(str(audited.payload["audit"]))

    reasons: list[str] = []
    stopped = sorted(
        str(t) for t, s in record.tasks.items() if s.state in (TaskState.BLOCKED, TaskState.SKIPPED)
    )
    if stopped:
        reasons.append(f"Tasks not built: {', '.join(stopped)}.")
    open_criteria = [c for c, s in statuses.items() if s not in (Status.VERIFIED, Status.MANUAL)]
    if open_criteria:
        reasons.append(f"Not verified: {', '.join(open_criteria)}.")
    if checked.overall != "passed":
        reasons.append("The clean check of the delivered project failed.")
    if audit.reason():
        reasons.append(audit.reason())
    label = Label.INCOMPLETE if reasons else Label.COMPLETE

    evidence = evidence_text(
        direction=direction,
        plan=plan,
        statuses=statuses,
        checked=checked,
        info=info,
        skills_by_task=skills_used(events),
        label=label,
        reasons=reasons,
        audit=audit.lines(),
        security=security_lines(events, checked.overall),
    )
    commit = _commit_files(deps, {EVIDENCE: evidence.encode("utf-8")}, "handover-evidence")
    _append(
        deps,
        run_id,
        [
            Event(
                "handover.finished",
                {
                    "commit": commit,
                    "label": label.value,
                    "statuses": json.dumps({c: s.value for c, s in statuses.items()}),
                },
            )
        ],
        RunEvent.HANDOVER_COMPLETE if label is Label.COMPLETE else RunEvent.HANDOVER_INCOMPLETE,
    )
    counts = {s: sum(1 for v in statuses.values() if v is s) for s in Status}
    summary = ", ".join(f"{n} {s.value}" for s, n in counts.items() if n)
    return HandoverResult(HandoverStatus.FINISHED, label, statuses, f"{label.value}: {summary}")


def where_things_stand(
    tasks: Mapping[str, TaskState | str], events: Sequence[Event]
) -> tuple[str, ...]:
    """A readable hand-off built from the store (ADR-027 §1), never from a file agents write."""
    lines: list[str] = []
    for e in events:
        if e.kind == "milestone.accepted":
            index = e.payload.get("index")
            number = int(index) + 1 if isinstance(index, int) else "?"
            lines.append(f"Milestone {number} ({e.payload.get('name', '')}) accepted.")
    if tasks:
        states = [
            f"{tid} {state.value if isinstance(state, TaskState) else state}"
            for tid, state in tasks.items()
        ]
        lines.append("Tasks: " + ", ".join(states) + ".")
    results = acceptance_results(events)
    if results:
        counts: dict[str, int] = {}
        for value in results.values():
            counts[value] = counts.get(value, 0) + 1
        lines.append(
            "Last acceptance: " + ", ".join(f"{n} {v}" for v, n in sorted(counts.items())) + "."
        )
    finished = _last(events, "handover.finished")
    if finished is not None:
        lines.append(
            f"Handover: {finished.payload['label']} (commit {finished.payload['commit']})."
        )
    return tuple(lines)


def handover_statuses(events: Sequence[Event]) -> dict[str, str] | None:
    """Each criterion's FR-31 status once the handover finished."""
    finished = _last(events, "handover.finished")
    if finished is None:
        return None
    return {str(k): str(v) for k, v in json.loads(str(finished.payload["statuses"])).items()}


def handover_label(events: Sequence[Event]) -> str | None:
    """COMPLETE or INCOMPLETE once the handover finished, for the dashboard."""
    finished = _last(events, "handover.finished")
    return str(finished.payload["label"]) if finished is not None else None


__all__ = [
    "BEGIN",
    "DEV_REQUIREMENTS",
    "END",
    "EVIDENCE",
    "NOT_REVIEWED",
    "README",
    "HandoverInfo",
    "HandoverResult",
    "HandoverStatus",
    "Label",
    "Status",
    "criterion_status",
    "dev_requirements",
    "evidence_text",
    "handover_label",
    "handover_statuses",
    "readme_block",
    "run_handover",
    "skills_used",
    "tool_versions",
    "where_things_stand",
    "with_readme",
]
