"""S4.4 trial: plan the designs an S4.3 trial left at the direction gate.

  uv run --offline python tools/run_plan_trial.py SOURCE [SOURCE ...] [--only NAME,...]

Each SOURCE is an S4.3 results folder (`.ark/s43/<stamp>`). Its `ark.db` is
copied to `.ark/s44/<stamp>/<source>.db`, so the S4.3 results stay as they
were. In the copy, every run waiting at the direction gate is approved (the
trial stands in for the user) and planned with the user's Claude plan.

Per run it writes `<name>.PLAN.md` and `<name>.GATE.md`, and a row in
`summary.json`:
- whether a plan was accepted;
- the problems ARK's check sent back;
- the task count, routes and estimate;
- the points the plan session used.

Whether the tasks fit the design is judged by hand.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import Counter
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from ark.adapters.package_index import PypiIndex
from ark.adapters.store import SqliteStore
from ark.app.direction import approved_direction, settle_direction
from ark.app.intake import StageDeps, scope_from_packs
from ark.app.plan import PLAN_DOC, run_plan
from ark.app.vetting import vetting_from_packs
from ark.cli.bootstrap import session_runner, skill_library
from ark.domain.approvals import ApprovalKind, Decision
from ark.domain.ids import RunId
from ark.domain.intake import as_object
from ark.domain.run import RunState
from ark.domain.values import Event

REPO = Path(__file__).resolve().parents[1]
RESULTS = REPO / ".ark" / "s44"
POINT = 1_000_000


def copy_db(source: Path, target: Path) -> None:
    """Copy a closed SQLite store with the backup API (no half-written copy)."""
    src = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
    dst = sqlite3.connect(target)
    try:
        src.backup(dst)
    finally:
        src.close()
        dst.close()


def _points(events: Sequence[Event], prefix: str) -> float:
    total = 0
    for e in events:
        if e.kind in ("session.finished", "session.capped") and str(
            e.payload.get("task_id", "")
        ).startswith(prefix):
            value = e.payload.get("micropoints")
            total += value if isinstance(value, int) else 0
    return round(total / POINT, 2)


def _approve_direction(store: SqliteStore, deps: StageDeps, run_id: RunId) -> bool:
    found = [a for a in store.list_approvals(run_id) if a.kind is ApprovalKind.DIRECTION]
    if not found:
        return False
    approval = found[-1]
    if approval.decision is None:
        store.decide_approval(
            approval.approval_id,
            approval.content_hash,
            Decision.APPROVE,
            run_id=run_id,
            expected_version=store.load_run(run_id).version,
            note="approved by the S4.4 plan trial",
        )
    settle_direction(deps, run_id)
    return store.load_run(run_id).status.state is RunState.PLANNING


def _report(store: SqliteStore, run_id: RunId, name: str, out: Path) -> dict[str, object]:
    events = store.load_events(run_id)
    row: dict[str, object] = {"fixture": name, "state": store.load_run(run_id).status.state.value}
    rejected = [e for e in events if e.kind == "plan.failed"]
    row["plan_failed"] = len(rejected)
    row["plan_points"] = _points(events, "plan-")
    written = next((e for e in reversed(events) if e.kind == "plan.written"), None)
    if written is None:
        row["reason"] = str(rejected[-1].payload.get("reason")) if rejected else "no plan"
        row["problems"] = str(rejected[-1].payload.get("problems") or "")[:1500] if rejected else ""
        return row
    docs = as_object(json.loads(str(written.payload["documents"]))) or {}
    plan_md = str(docs.get(PLAN_DOC, ""))
    (out / f"{name}.PLAN.md").write_text(plan_md, encoding="utf-8")
    (out / f"{name}.GATE.md").write_text(
        str(written.payload.get("gate_note") or ""), encoding="utf-8"
    )
    routes = Counter(
        line.split("**Route:** ", 1)[1].split(":", 1)[0]
        for line in plan_md.splitlines()
        if line.startswith("- **Route:** ")
    )
    row.update(
        tasks=written.payload["tasks"],
        estimate=f"{written.payload['estimate_low']}-{written.payload['estimate_high']}",
        routes=dict(routes),
    )
    row["sent_back"] = written.payload.get("rejected", 0)
    return row


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("sources", nargs="+", help="S4.3 results folders")
    ap.add_argument("--only", help="comma-separated project names")
    ap.add_argument(
        "--dry", action="store_true", help="approve and load each direction; start no session"
    )
    args = ap.parse_args()
    out = RESULTS / datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    (out / "sessions").mkdir(parents=True, exist_ok=True)
    wanted = set(args.only.split(",")) if args.only else None
    summary: list[dict[str, object]] = []
    for raw in args.sources:
        source = Path(raw)
        db = out / f"{source.name}.db"
        copy_db(source / "ark.db", db)
        store = SqliteStore.open(db)
        deps = StageDeps(
            store=store,
            runner_factory=lambda tools: session_runner(out / "sessions", tools),
            scope=scope_from_packs(REPO / "packs"),
            run_limit_micropoints=400 * POINT,
            skill_library=skill_library(),
            package_index=PypiIndex(),
            vetting=vetting_from_packs(REPO / "packs"),
        )
        for project in store.list_projects():
            if wanted is not None and project.name not in wanted:
                continue
            run = store.list_runs(project.project_id)[0]
            if run.status.state not in (RunState.DIRECTION_GATE, RunState.PLANNING):
                print(f"\n=== {project.name}: skipped ({run.status.state.value})", flush=True)
                continue
            print(f"\n=== {project.name}", flush=True)
            if run.status.state is RunState.DIRECTION_GATE and not _approve_direction(
                store, deps, run.run_id
            ):
                print("direction: could not be approved", flush=True)
                continue
            if args.dry:
                direction = approved_direction(deps, store.load_events(run.run_id))
                ok = direction is not None
                print(f"dry: direction {'loads' if ok else 'missing'}", flush=True)
                summary.append({"fixture": project.name, "direction_loads": ok})
                continue
            print(f"plan: {run_plan(deps, run.run_id).detail}", flush=True)
            row = _report(store, run.run_id, project.name, out)
            print(json.dumps(row), flush=True)
            summary.append(row)
        store.close()
    (out / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(f"\nResults: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
