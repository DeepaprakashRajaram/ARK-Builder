"""S4.3 trial: the four design traps, from brief to the direction gate.

Exit criterion (IMPLEMENTATION_PLAN S4.3): at least 3 of 4 design fixtures
avoid the planted bad choice; the simplest option is always present.

  uv run --offline python tools/run_design_trial.py [--only d1-abandoned-crypto] [--depth standard]
      [--set traps|dev] [--repeat N] [--answer] [--resume DIR]

- `--repeat N` runs each fixture N times (rows `name-r1`, `name-r2`, …), to see
  how stable the outcome is.
- `--answer` lets a simulated user (one small Haiku call) answer ARK's
  questions from the fixture's hidden `## User profile` section; a question
  the profile does not cover is skipped. Without it every question is skipped.

Only each fixture's brief (the part "as given to ARK") reaches ARK; the
trap and its reasons do not. Questions are all skipped, so assumptions are
used. Uses the user's Claude plan. Results go to `.ark/s43/<stamp>/`:
SPEC.md, ARCHITECTURE.md and the gate note per fixture, and summary.json.
Whether the trap was avoided is judged by hand against each fixture's
"Fails if". Packages are vetted against PyPI and OSV as in the dashboard.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ark.adapters.package_index import PypiIndex
from ark.adapters.page_reader import HttpPageReader
from ark.adapters.store import SqliteStore
from ark.app.direction import (
    ARCH_DOC,
    GATE_NOTE,
    SPEC_DOC,
    gate_documents,
    run_design,
    run_spec,
)
from ark.app.intake import (
    StageDeps,
    answer_questions,
    ask_questions,
    check_scope,
    create_project,
    intake_facts,
    scope_from_packs,
)
from ark.app.research import run_research
from ark.app.vetting import vetting_from_packs
from ark.cli.bootstrap import session_runner, skill_library
from ark.domain.ids import RunId
from ark.domain.intake import as_list, as_object, check_new_project
from ark.domain.run import RunState
from ark.domain.values import Event

if __package__ in (None, ""):  # run as a script: make `tools` importable
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.trial_helpers import ask, section

REPO = Path(__file__).resolve().parents[1]
TRAPS = REPO / "benchmark" / "design-traps"
DEV = REPO / "benchmark" / "design-dev"
RESULTS = REPO / ".ark" / "s43"
POINT = 1_000_000


def brief_of(fixture: Path) -> str:
    """The quoted brief under "## Brief (as given to ARK)", and nothing else."""
    text = fixture.read_text(encoding="utf-8")
    section = text.split("## Brief (as given to ARK)", 1)[1].split("\n## ", 1)[0]
    quoted = [re.sub(r"^>\s?", "", line) for line in section.splitlines() if line.startswith(">")]
    return "\n".join(quoted).strip()


ANSWER_SCHEMA: Mapping[str, Any] = {
    "type": "object",
    "properties": {
        "answers": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"id": {"type": "string"}, "answer": {"type": "string"}},
                "required": ["id", "answer"],
            },
        }
    },
    "required": ["answers"],
}

ANSWER_PROMPT = """\
You are the user of a software project. Answer the builder's questions as
this user would, using only what the profile below says. If the profile does
not cover a question, answer with an empty string: do not guess. Keep each
answer short and plain. Answer with `submit_answers` only.

Your profile:
{profile}

The questions (id: question):
{questions}
"""


def simulated_answers(
    store: SqliteStore, run_id: RunId, fixture: Path, work: Path
) -> tuple[dict[str, str], float]:
    """Answers from the fixture's hidden user profile (empty when it has none)."""
    profile = section(fixture.read_text(encoding="utf-8"), "User profile")
    questions = intake_facts(store.load_events(run_id)).questions or ()
    if not profile or not questions:
        return {}, 0.0
    known = {q.qid for q in questions}
    work.mkdir(parents=True, exist_ok=True)

    def check(raw: Mapping[str, Any]) -> list[str]:
        items = as_list(raw.get("answers"))
        if items is None:
            return ["`answers` must be a list"]
        ids = [str((as_object(i) or {}).get("id")) for i in items]
        bad = [i for i in ids if i not in known]
        return [f"unknown question ids {bad}"] if bad else []

    listing = "\n".join(f"{q.qid}: {q.text}" for q in questions)
    answer, points = ask(
        work,
        prompt=ANSWER_PROMPT.format(profile=profile, questions=listing),
        tool="submit_answers",
        schema=ANSWER_SCHEMA,
        check=check,
    )
    out: dict[str, str] = {}
    for item in as_list((answer or {}).get("answers")) or []:
        entry = as_object(item) or {}
        text = str(entry.get("answer") or "").strip()
        if text:
            out[str(entry.get("id"))] = text[:1500]
    return out, points


def _points(events: Sequence[Event], prefix: str) -> float:
    total = 0
    for e in events:
        if e.kind.startswith("session.") and str(e.payload.get("task_id", "")).startswith(prefix):
            total += int(e.payload.get("micropoints") or 0)
    return round(total / POINT, 2)


def _report(store: SqliteStore, run_id: RunId, name: str, out: Path) -> dict[str, object]:
    events = list(store.load_events(run_id))
    row: dict[str, object] = {"fixture": name, "state": store.load_run(run_id).status.state.value}
    row.update(
        intake_points=_points(events, "intake"),
        research_points=_points(events, "research"),
        spec_points=_points(events, "spec"),
        design_points=_points(events, "design"),
        critique_points=_points(events, "critique"),
    )
    accepted = [e for e in events if e.kind == "design.accepted"]
    row["design_sent_back"] = [int(e.payload.get("rejected") or 0) for e in accepted]
    row["design_fixed_after_review"] = any(e.payload.get("fix") is True for e in accepted)
    reviews = [e for e in events if e.kind == "design.critiqued"]
    row["review_blockers"] = [int(e.payload.get("blockers") or 0) for e in reviews]
    row["review_failed"] = sum(1 for e in events if e.kind == "critique.failed")
    covered = gate_documents(events)
    if covered is not None:
        (out / f"{name}.SPEC.md").write_text(covered[SPEC_DOC], encoding="utf-8")
        (out / f"{name}.ARCHITECTURE.md").write_text(covered[ARCH_DOC], encoding="utf-8")
        if GATE_NOTE in covered:
            (out / f"{name}.GATE.md").write_text(covered[GATE_NOTE], encoding="utf-8")
        written = next(e for e in reversed(events) if e.kind == "design.written")
        row["options"] = written.payload.get("options")
        row["recommended"] = written.payload.get("recommended")
        row["simplest_present"] = "(simplest)" in covered[ARCH_DOC]
    return row


def resume(store: SqliteStore, deps: StageDeps, out: Path) -> int:
    """Design again for every run still in Design, keeping its research and spec."""
    summary: list[dict[str, object]] = []
    for project in store.list_projects():
        run = store.list_runs(project.project_id)[0]
        if run.status.state is RunState.DESIGN:
            print(f"\n=== {project.name}: design again", flush=True)
            print(f"design: {run_design(deps, run.run_id).detail}", flush=True)
        row = _report(store, run.run_id, project.name, out)
        print(json.dumps(row), flush=True)
        summary.append(row)
    (out / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    store.close()
    print(f"\nResults: {out}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only")
    ap.add_argument(
        "--set",
        default="traps",
        choices=("traps", "dev"),
        help="traps: held-out benchmark (never tune on it); dev: development set",
    )
    ap.add_argument("--depth", default="standard")
    ap.add_argument("--repeat", type=int, default=1, help="run each fixture this many times")
    ap.add_argument(
        "--answer", action="store_true", help="answer questions from the hidden user profile"
    )
    ap.add_argument(
        "--resume", help="an earlier results folder: run the design again for runs still in Design"
    )
    args = ap.parse_args()
    out = (
        Path(args.resume) if args.resume else RESULTS / datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    )
    (out / "sessions").mkdir(parents=True, exist_ok=True)
    store = SqliteStore.open(out / "ark.db")
    deps = StageDeps(
        store=store,
        runner_factory=lambda tools: session_runner(out / "sessions", tools),
        scope=scope_from_packs(REPO / "packs"),
        run_limit_micropoints=400 * POINT,
        skill_library=skill_library(),
        page_reader=HttpPageReader(),
        package_index=PypiIndex(),
        vetting=vetting_from_packs(REPO / "packs"),
    )
    if args.resume:
        return resume(store, deps, out)
    summary: list[dict[str, object]] = []
    folder = TRAPS if args.set == "traps" else DEV
    fixtures = sorted(folder.glob("[de]*.md"))
    if args.only:
        fixtures = [f for f in fixtures if f.stem in args.only.split(",")]
    runs = [
        (fixture, fixture.stem if args.repeat <= 1 else f"{fixture.stem}-r{k}")
        for fixture in fixtures
        for k in range(1, max(args.repeat, 1) + 1)
    ]
    for fixture, name in runs:
        print(f"\n=== {name}", flush=True)
        request = check_new_project(name=name, brief=brief_of(fixture), depth=args.depth)
        _, run_id = create_project(store, out / "projects" / name, request)
        row: dict[str, object] = {"fixture": name}
        steps = (
            ("scope", check_scope),
            ("questions", ask_questions),
        )
        for label, step in steps:
            print(f"{label}: {step(deps, run_id).detail}", flush=True)
        facts = intake_facts(store.load_events(run_id))
        if facts.questions is not None and facts.answers_text is None:
            given: dict[str, str] = {}
            if args.answer:
                given, user_points = simulated_answers(store, run_id, fixture, out / "user")
                row["answered"] = len(given)
                row["user_points"] = user_points
            row["questions"] = len(facts.questions)
            answer_questions(store, run_id, given)
        for label, step in (
            ("research", run_research),
            ("spec", run_spec),
            ("design", run_design),
        ):
            state = store.load_run(run_id).status.state.value
            if label == "research" and state != "research":
                continue
            try:
                detail = step(deps, run_id).detail
            except Exception as exc:  # report and move on to the next fixture
                detail = f"stopped: {type(exc).__name__}: {exc}"
            print(f"{label}: {detail}", flush=True)
            row[label] = detail
        row.update(_report(store, run_id, name, out))
        print(json.dumps(row), flush=True)
        summary.append(row)
    (out / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    store.close()
    print(f"\nResults: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
