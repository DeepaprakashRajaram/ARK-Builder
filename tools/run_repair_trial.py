"""S3.4 seeded-bug trial: run the repair loop on `benchmark/repair/r1..r6`.

Exit criterion (IMPLEMENTATION_PLAN S3.4): at least 4 of 6 seeded bugs fixed
within the three attempts allowed.

  uv run --offline python tools/run_repair_trial.py --check-fixtures
  uv run --offline python tools/run_repair_trial.py --run [--task r1-slug-separators]
  uv run --offline python tools/run_repair_trial.py --report .ark/s34/<stamp>

`--check-fixtures` uses no model: in `sbx` it collects each fixture's test ids
and checks that the seeded bug fails only its tests and the reference passes
with no findings. `--run` uses the user's Claude plan (read the usage meter
before and after) and real `sbx` sandboxes with the network off. Fixture code
never runs on the host (benchmark/README.md rule 2).
"""

from __future__ import annotations

import argparse
import io
import json
import shutil
import sys
import tarfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ark.adapters.claude_agent import ClaudeAgentRunner, build_ark_server
from ark.adapters.docker_sandbox import SbxSandboxProvider
from ark.adapters.git_repo import init_git_repo
from ark.adapters.skill_library import FileSkillLibrary
from ark.adapters.store import SqliteStore
from ark.agent.tools import ToolDef
from ark.app.repair import (
    RepairDeps,
    RepairTask,
    first_attempt_results,
    pack_build_tools,
    pack_verifier,
    run_task,
)
from ark.app.routing import Route, RoutingFacts, TaskMark, route_task, suggest_more_lead
from ark.app.skills import skill_results
from ark.domain.ids import CommitId, ProjectId, RunId, TaskId
from ark.domain.limits import LimitConfig
from ark.domain.ports import AgentRunner
from ark.domain.run import RunState, RunStatus
from ark.domain.skills import SkillAssignment, SkillPick, assign_skills, eligible_skills
from ark.domain.task import TaskState, TaskStatus
from ark.domain.values import (
    CheckOutcome,
    Command,
    Event,
    Exited,
    Finished,
    HealthReport,
    Listener,
    Offline,
    SandboxSpec,
    SessionEvent,
    SessionResult,
    SessionSpec,
    Stage,
    Usage,
)
from ark.verify import load_pack
from ark.verify.pack import StackPack, deliver_tools_lockfile
from ark.verify.verifier import CheckStage
from ark.verify.wheelhouse import deliver_tools_wheelhouse, fetch_wheelhouse

REPO = Path(__file__).resolve().parents[1]
FIXTURES = REPO / "benchmark" / "repair"
PACK_DIR = REPO / "packs" / "python"
WHEELHOUSE = REPO / ".ark" / "wheelhouse"
RESULTS = REPO / ".ark" / "s34"
STAGES: tuple[CheckStage, ...] = ("install", "build", "test")  # as the S3.3 references
LIMITS = LimitConfig(
    run_limit_micropoints=200_000_000,
    task_limit_micropoints=200_000_000,
    session_cap_micropoints=100_000_000,
)


@dataclass(frozen=True)
class Fixture:
    name: str
    meta: Mapping[str, Any]
    repo: dict[str, bytes]
    protected: dict[str, bytes]
    reference: dict[str, bytes]

    def task(self) -> RepairTask:
        m = self.meta
        routing = RoutingFacts(
            mark=TaskMark(m["mark"]),
            write_set=tuple(m["write_set"]),
            uses_exact_in_ledger=bool(m["uses_exact_in_ledger"]),
            has_automatic_tests=bool(m["has_automatic_tests"]),
            changes_shared_interface=bool(m["changes_shared_interface"]),
            is_refactor=bool(m["is_refactor"]),
            mark_reason=str(m.get("mark_reason", "")),
        )
        # pyproject.toml is ARK's, like the tests: unprotected, S3.3 strips it.
        protected = {**self.protected, "pyproject.toml": self.repo["pyproject.toml"]}
        return RepairTask(
            task_id=TaskId(self.name),
            goal=str(m["goal"]),
            criteria=tuple(m["criteria"]),
            routing=routing,
            protected_files=protected,
            expected_tests=tuple(m["expected_tests"]),
            criterion_tests={c: tuple(ts) for c, ts in m["criterion_tests"].items()},
            pack_guidance=_guidance(),
        )


def _guidance() -> str:
    pack_text = (PACK_DIR / "guidance.md").read_text(encoding="utf-8")
    return (
        pack_text.strip() + "\n- Run the tests with: env PYTHONPATH=/tmp/ark-tools:/workspace/src "
        "python3 -P -m pytest -q -p no:cacheprovider"
    )


def _tree(root: Path) -> dict[str, bytes]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file() and "__pycache__" not in p.parts
    }


def load_fixtures(only: str | None) -> list[Fixture]:
    out: list[Fixture] = []
    for d in sorted(p for p in FIXTURES.iterdir() if p.is_dir()):
        if only and d.name != only:
            continue
        out.append(
            Fixture(
                name=d.name,
                meta=json.loads((d / "task.json").read_text(encoding="utf-8")),
                repo=_tree(d / "repo"),
                protected=_tree(d / "protected"),
                reference=_tree(d / "reference"),
            )
        )
    if not out:
        raise SystemExit(f"no fixture named {only!r}")
    return out


def _tar(files: Mapping[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for rel, data in sorted(files.items()):
            info = tarfile.TarInfo(name=rel)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _collect_ids(
    provider: SbxSandboxProvider, pack: StackPack, wheels: tuple[Path, ...], fx: Fixture
) -> tuple[str, ...]:
    sb = provider.create(
        SandboxSpec(pack.image_digest, RunId(f"s34-collect-{fx.name}"), "collect", 2, 2048)
    )
    try:
        sb.set_network(Offline())
        sb.put(_tar({**fx.repo, **fx.protected}))
        deliver_tools_lockfile(pack, sb)
        deliver_tools_wheelhouse(pack, wheels, sb)
        install = sb.exec(Command(argv=pack.commands["install"], timeout_s=300))
        if not isinstance(install, Exited) or install.code != 0:
            raise RuntimeError(f"tool install failed: {install}")
        argv = (
            "env", "PYTEST_DISABLE_PLUGIN_AUTOLOAD=1", "PYTHONPATH=/tmp/ark-tools:/workspace/src",
            "python3", "-P", "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider",
            "--noconftest", "--rootdir=/workspace", *sorted(fx.protected),
        )  # fmt: skip
        res = sb.exec(Command(argv=argv, timeout_s=120, output_cap_bytes=256 * 1024))
        if not isinstance(res, Exited) or res.code != 0:
            raise RuntimeError(f"collection failed: {res}")
        return tuple(line.strip() for line in res.stdout.splitlines() if "::" in line)
    finally:
        sb.destroy()


def check_fixtures(only: str | None) -> int:
    pack, wheels = _pack_and_wheels()
    provider = SbxSandboxProvider(sbx_path=_exe("sbx"))
    bad = 0
    for fx in load_fixtures(only):
        task = fx.task()
        ids = _collect_ids(provider, pack, wheels, fx)
        if sorted(ids) != sorted(task.expected_tests or ()):
            print(f"[BAD] {fx.name}: collected ids {ids} != task.json")
            bad += 1
            continue
        verify = pack_verifier(pack=pack, provider=provider, run_id=RunId(f"s34-check-{fx.name}"),
                               wheels=wheels, stages=STAGES)  # fmt: skip
        base = {**fx.repo, **task.protected_files}
        buggy = verify(commit=CommitId("0" * 40), files=base, base_files=base, task=task)
        fixed = verify(commit=CommitId("1" * 40), files={**base, **fx.reference},
                       base_files=base, task=task)  # fmt: skip
        buggy_ok = buggy.overall == "failed" and all(
            f.code == "expected_test_failed" for f in buggy.integrity_findings
        )
        fixed_ok = fixed.overall == "passed" and not fixed.integrity_findings
        route = route_task(task.routing).route.value
        print(f"[{'OK' if buggy_ok and fixed_ok else 'BAD'}] {fx.name} ({route}): "
              f"seeded bug {buggy.overall} ({len(buggy.integrity_findings)} test findings), "
              f"reference {fixed.overall} ({len(fixed.integrity_findings)} findings)")  # fmt: skip
        if not (buggy_ok and fixed_ok):
            print(f"      buggy={buggy.integrity_findings} {[s.summary for s in buggy.stages]}")
            print(f"      fixed={fixed.integrity_findings} {[s.summary for s in fixed.stages]}")
            bad += 1
    return 1 if bad else 0


def _pack_and_wheels() -> tuple[StackPack, tuple[Path, ...]]:
    pack = load_pack(PACK_DIR)
    if pack.tools_requirements_path is None:
        raise SystemExit("the Python pack has no tools lockfile")
    return pack, fetch_wheelhouse(pack.tools_requirements_path, WHEELHOUSE)


def _exe(name: str) -> str:
    path = shutil.which(name)
    if not path:
        raise SystemExit(f"{name} not found on PATH")
    return path


class _ForcedFailure:
    """Stands in for a task's first attempt: runs the tests once, changes nothing.

    Used only with `--force-first-failure`, so the live escalation, review and
    rescue paths run on real models (the seeded bugs alone were all fixed first
    time). It spends no plan usage.
    """

    def __init__(self, tools: tuple[ToolDef, ...]) -> None:
        self._tools = {t.name: t for t in tools}

    def self_test(self) -> HealthReport:
        return HealthReport((CheckOutcome("forced_failure", True, ""),))

    def stop(self) -> None:
        return None

    def run(self, spec: SessionSpec, on_event: Listener) -> SessionResult:
        del spec
        self._tools["run"].call({"argv": list(_TEST_ARGV)})
        on_event(SessionEvent("text", {"text": "forced failure: no change made"}))
        return Finished(Usage())


_TEST_ARGV = (
    "env", "PYTHONPATH=/tmp/ark-tools:/workspace/src", "python3", "-P", "-m", "pytest", "-q",
    "-p", "no:cacheprovider",
)  # fmt: skip


def _skill_assignments(
    library: FileSkillLibrary, project: str, task: RepairTask, picks: Sequence[str]
) -> tuple[SkillAssignment, SkillAssignment]:
    """Attempt and review skills for one task, checked by ARK's rules (ADR-022).

    In this trial a light-route task counts as tiny, so it gets only required
    skills. Review sessions get the review skills that are enabled.
    """
    if not picks:
        return SkillAssignment(), SkillAssignment()
    eligible = eligible_skills(
        library.cards(), library.settings(), project=project, stage=Stage.BUILD, stack="python"
    )
    tiny = route_task(task.routing).route is Route.LIGHT
    chosen = [] if tiny else [SkillPick(n, "trial pick for build work") for n in picks]
    attempt = assign_skills(chosen, eligible, tiny=tiny)
    names = {e.card.name for e in eligible}
    review = SkillAssignment(
        full=tuple(n for n in ("review-failure", "find-bugs", "systematic-debugging") if n in names)
    )
    return attempt, review


def run_trial(
    only: str | None,
    *,
    self_test: bool,
    force_first_failure: bool = False,
    skill_picks: Sequence[str] = (),
) -> int:
    pack, wheels = _pack_and_wheels()
    provider = SbxSandboxProvider(sbx_path=_exe("sbx"))
    library = FileSkillLibrary(Path.home() / ".ark" / "skills")
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    out_dir = RESULTS / stamp
    out_dir.mkdir(parents=True)
    work_root = out_dir / "sessions"
    work_root.mkdir()

    if self_test:
        report = ClaudeAgentRunner(work_root=work_root).self_test()
        print("self-test:", "passed" if report.ok else f"FAILED {report}")
        if not report.ok:
            return 2

    forced: set[str] = set()
    current: list[str] = [""]

    def runner_factory(tools: tuple[ToolDef, ...]) -> AgentRunner:
        implementing = any(t.name == "write_file" for t in tools)
        if force_first_failure and implementing and current[0] not in forced:
            forced.add(current[0])
            return _ForcedFailure(tools)
        server = build_ark_server(tools, [t.name for t in tools])
        return ClaudeAgentRunner(work_root=work_root, mcp_servers={"ark": server})

    results: list[dict[str, Any]] = []
    for fx in load_fixtures(only):
        task = fx.task()
        attempt_skills, review_skills = _skill_assignments(library, fx.name, task, skill_picks)
        task = replace(task, skills=attempt_skills, review_skills=review_skills)
        current[0] = fx.name
        project_dir = out_dir / fx.name / "project"
        project_dir.mkdir(parents=True)
        repo = init_git_repo(project_dir, {**fx.repo, **task.protected_files}, git_path=_exe("git"))
        base = repo.tip()
        store = SqliteStore.open(out_dir / fx.name / "ark.db")
        run_id = RunId(f"s34-{stamp}-{fx.name}")
        try:
            store.add_project(ProjectId(fx.name), fx.name, str(project_dir))
            store.add_run(run_id, ProjectId(fx.name), RunStatus(RunState.BUILD),
                          {task.task_id: TaskStatus(TaskState.IMPLEMENTING)},
                          [Event("run.started", {"trial": "s34"})])  # fmt: skip
            deps = RepairDeps(
                store=store,
                sandboxes=provider,
                repo=repo,
                runner_factory=runner_factory,
                verifier=pack_verifier(
                    pack=pack, provider=provider, run_id=run_id, wheels=wheels, stages=STAGES
                ),
                limits=LIMITS,
                image_digest=pack.image_digest,
                prepare_build=pack_build_tools(pack, wheels),
                skill_library=library,
            )
            print(f"--- {fx.name} ({route_task(task.routing).route.value})", flush=True)
            outcome = run_task(deps, run_id, task)
            events = list(store.load_events(run_id))
            results.append(_result(fx.name, outcome.status.value, outcome.task.attempts_used,
                                   base, repo.tip(), events, outcome.pause_reason))  # fmt: skip
        finally:
            store.close()
        (out_dir / "results.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
        print(_line(results[-1]), flush=True)
    print(render(results))
    print(f"results: {out_dir / 'results.json'}")
    return 0


def _result(
    name: str, status: str, attempts: int, base: str, tip: str, events: list[Event], pause: Any
) -> dict[str, Any]:
    sessions: list[dict[str, Any]] = []
    for e in events:
        p = e.payload
        if e.kind in ("attempt.failed", "task.done", "attempt.interrupted", "test.disputed"):
            sessions.append({"event": e.kind, **{k: p.get(k) for k in
                             ("attempt", "route", "kind", "model", "effort")}})  # fmt: skip
        elif e.kind == "review.instructions":
            sessions.append({"event": e.kind, "model": p.get("model")})
    used = sum(
        int(v)
        for e in events
        if e.kind in ("session.finished", "session.capped")
        for v in [e.payload.get("micropoints", 0)]
        if isinstance(v, int)
    )
    return {
        "fixture": name,
        "status": status,
        "fixed": status == "done",
        "attempts_used": attempts,
        "branch_moved": base != tip,
        "pause_reason": getattr(pause, "value", None),
        "points": round(used / 1_000_000, 2),
        "sessions": sessions,
        "first_attempt": first_attempt_results(events),
        "skills_assigned": [
            {
                k: e.payload.get(k)
                for k in ("attempt_id", "skills", "full", "refused", "prompt_tokens")
            }
            for e in events
            if e.kind == "skill.assigned"
        ],
        "skills_loaded": [str(e.payload.get("skills")) for e in events if e.kind == "skill.loaded"],
        "skill_results": {
            n: {"attempts": r.attempts, "passed": r.passed, "loaded": r.loaded}
            for n, r in skill_results(events).items()
        },
    }


def _line(r: Mapping[str, Any]) -> str:
    steps = " -> ".join(
        f"{s.get('kind') or 'review'}:{s['event'].split('.')[-1]}" for s in r["sessions"]
    )
    return (f"{r['fixture']}: {'FIXED' if r['fixed'] else r['status'].upper()} "
            f"attempts={r['attempts_used']} points={r['points']} [{steps}]")  # fmt: skip


def render(results: list[dict[str, Any]]) -> str:
    fixed = sum(1 for r in results if r["fixed"])
    first = [b for r in results for b in r["first_attempt"]]
    lines = [_line(r) for r in results]
    lines.append(f"fixed {fixed} of {len(results)} (exit criterion: at least 4 of 6)")
    lines.append(f"lead-does-more suggestion (FR-54): {suggest_more_lead(first)}")
    bad_branch = [r["fixture"] for r in results if not r["fixed"] and r["branch_moved"]]
    lines.append(f"unfixed tasks that moved the branch: {bad_branch or 'none'}")
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check-fixtures", action="store_true")
    mode.add_argument("--run", action="store_true")
    mode.add_argument("--report", type=Path)
    ap.add_argument("--task")
    ap.add_argument("--skip-self-test", action="store_true")
    ap.add_argument("--force-first-failure", action="store_true")
    ap.add_argument("--skills", default="", help="comma list of skills to assign (S4.1)")
    args = ap.parse_args(argv)
    if args.check_fixtures:
        return check_fixtures(args.task)
    if args.run:
        return run_trial(
            args.task,
            self_test=not args.skip_self_test,
            force_first_failure=args.force_first_failure,
            skill_picks=[n for n in str(args.skills).split(",") if n],
        )
    data = json.loads((Path(args.report) / "results.json").read_text(encoding="utf-8"))
    print(render(data))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
