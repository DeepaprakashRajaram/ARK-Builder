"""S4.2 trial: scope check and research on `benchmark/research/*.md`.

Exit criteria (IMPLEMENTATION_PLAN S4.2): out-of-scope briefs are declined;
on four briefs, 90% or more of a hand-checked sample of links support their
claims; depth limits are never passed.

  uv run --offline python tools/run_research_trial.py [--only q1-csv2md] [--depth standard]

`q*` briefs go through scope, questions (all skipped, so assumptions are
used) and research; `o*` briefs only through the scope check. Uses the
user's Claude plan. Results go to `.ark/s42/<stamp>/`: each brief's
RESEARCH_BRIEF.md, a links.tsv for the hand check, and summary.json.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from ark.adapters.claude_agent import ClaudeAgentRunner
from ark.adapters.page_reader import HttpPageReader
from ark.adapters.store import SqliteStore
from ark.app.intake import (
    StageDeps,
    answer_questions,
    ask_questions,
    check_scope,
    create_project,
    intake_facts,
    scope_from_packs,
)
from ark.app.research import latest_brief, run_research
from ark.cli.bootstrap import session_runner, skill_library
from ark.domain.intake import ResearchDepth, check_new_project
from ark.domain.research import (
    QUESTION_TITLES,
    brief_from_json,
    depth_limit_micropoints,
)
from ark.domain.values import Event

REPO = Path(__file__).resolve().parents[1]
BRIEFS = REPO / "benchmark" / "research"
RESULTS = REPO / ".ark" / "s42"
POINT = 1_000_000


def _points(events: Sequence[Event], prefix: str) -> int:
    total = 0
    for e in events:
        kind, payload = e.kind, e.payload
        if kind in (
            "session.finished",
            "session.capped",
            "session.plan_limit",
            "session.refused",
            "session.provider_error",
        ) and str(payload.get("task_id", "")).startswith(prefix):
            total += int(payload.get("micropoints") or 0)
    return total


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only")
    ap.add_argument("--depth", default="standard")
    ap.add_argument("--skip-self-test", action="store_true")
    ap.add_argument("--no-page-reading", action="store_true")
    args = ap.parse_args()
    depth = ResearchDepth(args.depth)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    out = RESULTS / stamp
    (out / "sessions").mkdir(parents=True)
    if not args.skip_self_test:
        report = ClaudeAgentRunner(work_root=out / "sessions").self_test()
        for c in report.checks:
            print(f"[{'OK' if c.ok else 'FAIL'}] {c.name}: {c.detail}", flush=True)
        if not report.ok:
            return 2
    store = SqliteStore.open(out / "ark.db")
    deps = StageDeps(
        store=store,
        runner_factory=lambda tools: session_runner(out / "sessions", tools),
        scope=scope_from_packs(REPO / "packs"),
        run_limit_micropoints=400 * POINT,
        skill_library=skill_library(),
        page_reader=None if args.no_page_reading else HttpPageReader(),
    )
    summary: list[dict[str, object]] = []
    briefs = sorted(BRIEFS.glob("*.md"))
    if args.only:
        briefs = [b for b in briefs if b.stem in args.only.split(",")]
    for path in briefs:
        name = path.stem
        print(f"\n=== {name}", flush=True)
        request = check_new_project(
            name=name, brief=path.read_text(encoding="utf-8"), depth=depth.value
        )
        _, run_id = create_project(store, out / "projects" / name, request)
        scope = check_scope(deps, run_id)
        row: dict[str, object] = {
            "brief": name,
            "scope": scope.status.value,
            "scope_detail": scope.detail,
        }
        print(f"scope: {scope.status.value}: {scope.detail}", flush=True)
        if name.startswith("q") and scope.status.value == "done":
            q = ask_questions(deps, run_id)
            facts = intake_facts(store.load_events(run_id))
            row["questions"] = len(facts.questions or ())
            print(f"questions: {q.status.value} ({row['questions']})", flush=True)
            if facts.questions is not None and facts.answers_text is None:
                answer_questions(store, run_id, {})
            res = run_research(deps, run_id)
            events = list(store.load_events(run_id))
            used = _points(events, "research-")
            row.update(
                research=res.status.value,
                detail=res.detail[:300],
                research_points=round(used / POINT, 2),
                limit_points=depth_limit_micropoints(depth) // POINT,
                within_limit=used <= depth_limit_micropoints(depth),
                intake_points=round(_points(events, "intake") / POINT, 2),
            )
            for e in reversed(events):
                if e.kind in ("research.brief", "research.failed"):
                    row.update(
                        {
                            k: e.payload.get(k)
                            for k in (
                                "searches",
                                "links_seen",
                                "rejected_submissions",
                                "verdict",
                                "links",
                                "facts",
                            )
                        }
                    )
                    break
            found = latest_brief(events)
            if found is not None:
                (out / f"{name}.RESEARCH_BRIEF.md").write_text(found[1], encoding="utf-8")
                brief_ev = next(e for e in reversed(events) if e.kind == "research.brief")
                brief = brief_from_json(str(brief_ev.payload["brief"]))
                lines = ["question\tkind\tclaim\turl\tsupports(y/n)"]
                for a in brief.answers:
                    for f in a.findings:
                        for u in f.sources:
                            lines.append(
                                f"{QUESTION_TITLES[a.question]}\t{f.kind.value}\t{f.text}\t{u}\t"
                            )
                (out / f"{name}.links.tsv").write_text("\n".join(lines) + "\n", encoding="utf-8")
            print(json.dumps(row), flush=True)
        summary.append(row)
    (out / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    store.close()
    print(f"\nResults: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
