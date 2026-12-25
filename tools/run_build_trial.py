"""S4.5 trial: one small brief from intake to Handover, with the real sandbox.

  uv run --offline python tools/run_build_trial.py [--resume DIR] [--max-steps N]

Exit criterion (IMPLEMENTATION_PLAN S4.5): a three-task brief completes. The
trial stands in for the user at the two gates (it approves what ARK shows)
and skips every question; research is skipped to save plan usage. It uses the
user's Claude plan and the `sbx` sandbox. Results go to `.ark/s45/<stamp>/`:
the project folder, `summary.json`, and the step log.

`--resume DIR` continues a stopped trial from its store, one step at a time;
`--unblock` with it raises a blocked task's limit, as the user may (FR-14).
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from ark.adapters.store import SqliteStore
from ark.app.build import retry_package_request, retry_tests, unblock_task
from ark.app.build_stage import NEEDS_DECISION, resume_paused, wiring_for
from ark.app.direction import settle_direction
from ark.app.final_acceptance import acceptance_results
from ark.app.intake import StageDeps, answer_questions, create_project, intake_facts
from ark.app.plan import settle_plan
from ark.app.reopen import reopen_project
from ark.app.repair import DisputeDecision, resolve_dispute
from ark.app.stages import next_step
from ark.cli.bootstrap import build_wiring, stage_deps
from ark.domain.approvals import ApprovalKind, Decision
from ark.domain.ids import RunId, TaskId
from ark.domain.intake import check_new_project
from ark.domain.run import PauseReason, RunState
from ark.domain.task import TaskState

REPO = Path(__file__).resolve().parents[1]
RESULTS = REPO / ".ark" / "s45"
POINT = 1_000_000

BRIEF = """\
A command-line tool called wordstats. Given the path of a UTF-8 text file it
prints the number of lines, words and characters, then the five most common
words (case-insensitive, ties in alphabetical order) with their counts. With
--json it prints the same facts as one JSON object instead. A missing or
unreadable file prints a one-line error to stderr and exits with code 2.
Python standard library only; no network.
"""

DONE_STATES = (RunState.COMPLETED, RunState.INCOMPLETE, RunState.CANCELLED)


def _approve_packages(store: SqliteStore, run_id: RunId) -> bool:
    """Stand in for the user on pending package approvals (the trial approves what ARK shows)."""
    pending = [
        a
        for a in store.list_approvals(run_id)
        if a.kind is ApprovalKind.PACKAGE and a.decision is None
    ]
    for approval in pending:
        record = store.load_run(run_id)
        store.decide_approval(
            approval.approval_id,
            approval.content_hash,
            Decision.APPROVE,
            run_id=run_id,
            expected_version=record.version,
            note="approved by the build trial",
        )
    return bool(pending)


def _approve_open_gate(store: SqliteStore, deps: StageDeps, run_id: RunId) -> bool:
    state = store.load_run(run_id).status.state
    kind = {RunState.DIRECTION_GATE: ApprovalKind.DIRECTION, RunState.PLAN_GATE: ApprovalKind.PLAN}
    if state not in kind:
        return False
    pending = [a for a in store.list_approvals(run_id) if a.kind is kind[state]]
    approval = pending[-1]
    if approval.decision is None:
        store.decide_approval(
            approval.approval_id,
            approval.content_hash,
            Decision.APPROVE,
            run_id=run_id,
            expected_version=store.load_run(run_id).version,
            note="approved by the S4.5 build trial",
        )
    if state is RunState.DIRECTION_GATE:
        settle_direction(deps, run_id)
    else:
        settle_plan(deps, run_id)
    return True


def _points(store: SqliteStore, run_id: RunId) -> dict[str, float]:
    by: Counter[str] = Counter()
    for e in store.load_events(run_id):
        if e.kind in ("session.finished", "session.capped"):
            task = str(e.payload.get("task_id", ""))
            stage = task.split("-")[0] if "-" in task else task
            value = e.payload.get("micropoints")
            by[stage] += value if isinstance(value, int) else 0
    return {k: round(v / POINT, 2) for k, v in sorted(by.items())}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--resume", help="an earlier results folder")
    ap.add_argument("--max-steps", type=int, default=60)
    ap.add_argument("--brief", help="a text file with another brief (default: wordstats)")
    ap.add_argument(
        "--retry-package",
        action="store_true",
        help="with --resume: resolve a refused package again",
    )
    ap.add_argument(
        "--drop-disputed", help="with --resume: drop the disputed test, with this reason"
    )
    ap.add_argument("--name", default="wordstats", help="the project name for --brief")
    ap.add_argument(
        "--retry-tests",
        action="store_true",
        help="with --resume: write a task's refused tests once more (the user's FR-14 choice)",
    )
    ap.add_argument(
        "--reopen-brief",
        help="with --resume: reopen the finished project with this brief file (B6)",
    )
    ap.add_argument(
        "--unblock",
        action="store_true",
        help="with --resume: raise blocked tasks' limits by 3 attempts (the user's FR-14 choice)",
    )
    args = ap.parse_args()
    out = (
        Path(args.resume) if args.resume else RESULTS / datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    )
    (out / "sessions").mkdir(parents=True, exist_ok=True)
    store = SqliteStore.open(out / "ark.db")
    deps = stage_deps(store, out / "sessions")
    wiring = build_wiring()
    try:
        if args.resume:
            project = store.list_projects()[0]
            run_id = store.list_runs(project.project_id)[0].run_id
        else:
            brief = Path(args.brief).read_text(encoding="utf-8") if args.brief else BRIEF
            request = check_new_project(name=args.name, brief=brief, depth="skip")
            _, run_id = create_project(store, out / "project", request)
        log: list[str] = []
        record = store.load_run(run_id)
        if args.resume and record.status.state is RunState.PAUSED:
            if record.status.pause_reason not in NEEDS_DECISION:
                resume_paused(store, run_id)
                log.append(f"resumed after a {record.status.pause_reason} pause")
        if args.reopen_brief and record.status.state in DONE_STATES:
            reopen_project(store, run_id, Path(args.reopen_brief).read_text(encoding="utf-8"))
            log.append("reopened with a new brief")
            record = store.load_run(run_id)
        if args.retry_tests and record.status.pause_reason is PauseReason.BLOCKED_TASK:
            for tid, status in record.tasks.items():
                if status.state is TaskState.WRITING_TESTS:
                    deps_for = wiring_for(wiring, deps, run_id).build_deps(deps, run_id)
                    retry_tests(deps_for, run_id, tid)
                    log.append(f"{tid}: tests written again by the trial")
            record = store.load_run(run_id)
        if args.drop_disputed and record.status.pause_reason is PauseReason.DISPUTED_TEST:
            dispute = next(
                e for e in reversed(store.load_events(run_id)) if e.kind == "test.disputed"
            )
            resolve_dispute(
                store,
                run_id,
                TaskId(str(dispute.payload["task_id"])),
                test=str(dispute.payload["test"]),
                decision=DisputeDecision.DROP,
                note=args.drop_disputed,
            )
            log.append(f"dropped {dispute.payload['test']}: {args.drop_disputed}")
        if args.retry_package and record.status.pause_reason is PauseReason.PACKAGE_REQUEST:
            module = retry_package_request(
                wiring_for(wiring, deps, run_id).build_deps(deps, run_id), run_id
            )
            log.append(f"retrying the request for {module}")
        if args.unblock:
            for tid, status in store.load_run(run_id).tasks.items():
                if status.state is TaskState.BLOCKED and status.attempts_used:
                    unblock_task(
                        wiring_for(wiring, deps, run_id).build_deps(deps, run_id), run_id, tid
                    )
                    log.append(f"{tid}: limit raised by the trial")
        for _ in range(args.max_steps):
            record = store.load_run(run_id)
            state = record.status.state
            if _approve_packages(store, run_id):
                log.append(f"{state.value}: package approval given by the trial")
            if state in DONE_STATES:
                break
            if (
                state is RunState.PAUSED
                and record.status.pause_reason is not PauseReason.PACKAGE_REQUEST
            ):
                break
            if _approve_open_gate(store, deps, run_id):
                log.append(f"{state.value}: approved by the trial")
                continue
            facts = intake_facts(store.load_events(run_id))
            if state is RunState.INTAKE and facts.questions is not None:
                answer_questions(store, run_id, {})
                log.append("intake: every question skipped")
                continue
            detail = next_step(deps, run_id, wiring)
            line = f"{state.value}: {detail}"
            if log and log[-1] == line and state is RunState.PAUSED:
                print(f"{line} (unchanged; stopping)", flush=True)
                break
            log.append(line)
            print(log[-1], flush=True)
        record = store.load_run(run_id)
        summary = {
            "state": record.status.state.value,
            "pause_reason": record.status.pause_reason.value
            if record.status.pause_reason
            else None,
            "tasks": {
                str(t): {"state": s.state.value, "attempts": s.attempts_used}
                for t, s in record.tasks.items()
            },
            "criteria": acceptance_results(store.load_events(run_id)),
            "points": _points(store, run_id),
            "log": log,
        }
        (out / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
        print(json.dumps({k: v for k, v in summary.items() if k != "log"}, indent=2))
        print(f"\nResults: {out}")
    finally:
        store.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
