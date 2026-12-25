"""CLI entrypoint and health checks."""

from __future__ import annotations

import argparse
import threading
import webbrowser
from collections.abc import Sequence
from pathlib import Path

from ark.app import (
    ScriptedAgent,
    UserResolution,
    check_health,
    cleanup,
    register_project,
    resume,
    rollback_to,
    start_scripted_run,
    status,
)
from ark.app.problems import LOG_NAME, latest_problem, log_dir, problem_report
from ark.cli import skills_cmd
from ark.cli.bootstrap import (
    doctor_health,
    open_context,
    open_dashboard,
    open_store,
    sandbox_provider,
)
from ark.domain.ids import CommitId, ProjectId, RunId, TaskId
from ark.domain.ports import SandboxProvider
from ark.domain.values import HealthReport

_REMEDIATION: dict[str, str] = {
    "sbx_daemon": "Start the sandbox daemon: sbx daemon start",
    "sbx_settings": "Apply required sbx settings with: sbx settings set <key> <value>",
    "sbx_policy": "Ensure global default-deny-all is active and remove global network allow rules.",
    "sbx_disk": "Free at least 25 GB on the DockerSandboxes drive.",
    "host_ram": "Close unused applications to free host RAM.",
    "sbx_isolation_probe": "Verify sbx daemon, image digest, and network policy configuration.",
}


def run_doctor(report: HealthReport | None = None) -> int:
    """Print each health check with remediation for failures; return 0 iff all pass."""
    health = report if report is not None else doctor_health()
    for check in health.checks:
        tag = "OK" if check.ok else "FAIL"
        print(f"[{tag}] {check.name}: {check.detail}")
        if not check.ok:
            hint = _REMEDIATION.get(check.name, "Check sbx installation and configuration.")
            print(f"       Fix: {hint}")
    return 0 if health.ok else 1


def run_report(db: Path, *, log_entries: int = 3) -> int:
    """Print a report to copy when asking for help: each project's latest run and last problems.

    It holds run states and short redacted details, never a brief, code or credential.
    """
    print("===== ARK report (copy everything between the ===== lines) =====")
    if not db.is_file():
        print(f"No ARK store at {db}: no project was created from this folder yet.")
    else:
        store = open_store(db)
        try:
            projects = store.list_projects()
            if not projects:
                print("No projects yet.")
            for project in projects:
                runs = store.list_runs(project.project_id)
                print(f"\n--- Project {project.name} ({project.project_id})")
                if not runs:
                    print("No run yet.")
                    continue
                events = store.load_events(runs[0].run_id)
                print(
                    problem_report(latest_problem(events), record=runs[0], events=events).rstrip()
                )
        finally:
            store.close()
    path = log_dir() / LOG_NAME
    if path.is_file():
        entries = path.read_text(encoding="utf-8").split("===== ")[1:]
        print(f"\n--- Last {min(log_entries, len(entries))} problems from {path}")
        for entry in entries[-log_entries:]:
            print("===== " + entry.rstrip()[:4000])
    else:
        print(f"\nNo problems were logged ({path} does not exist).")
    print("===== end of ARK report =====")
    return 0


def _run_skeleton(args: argparse.Namespace, *, sandboxes: SandboxProvider | None = None) -> int:
    action = str(args.action)
    if action == "health":
        provider = sandboxes if sandboxes is not None else sandbox_provider()
        return run_doctor(check_health(provider))

    run_id = RunId(str(args.run_id))
    if action == "cleanup":
        provider = sandboxes if sandboxes is not None else sandbox_provider()
        reaped = cleanup(provider, run_id)
        print(f"reaped={len(reaped)}")
        return 0

    db_path = Path(str(args.db))
    project_dir = Path(str(args.project_dir))
    store, ctx = open_context(db_path, project_dir, sandboxes=sandboxes)
    try:
        if action == "status":
            view = status(ctx, run_id)
            print(f"run={view.run_status.state} recovery={view.recovery.kind}")
            return 0
        if action == "run-scripted":
            project_id = ProjectId(str(args.project_id))
            task_id = TaskId(str(args.task_id))
            register_project(store, project_id, str(args.project_id), project_dir)
            script = ScriptedAgent(
                build_files={"hello.txt": b"hello from scripted run\n"},
                verify_argv=("true",),
            )
            rec = start_scripted_run(ctx, project_id, run_id, task_id, script)
            print(f"run={rec.status.state} version={rec.version}")
            return 0
        if action == "resume":
            choice = UserResolution(args.user_choice) if args.user_choice else None
            script = ScriptedAgent(
                build_files={"hello.txt": b"hello from scripted run\n"},
                verify_argv=("true",),
            )
            rec = resume(ctx, run_id, script, user_choice=choice)
            print(f"run={rec.status.state} version={rec.version}")
            return 0
        if action == "rollback":
            saved_ref = rollback_to(ctx, run_id, CommitId(str(args.to_commit)))
            print(f"saved_ref={saved_ref}")
            return 0
        return 1
    finally:
        store.close()


def _run_dashboard(args: argparse.Namespace, *, sandboxes: SandboxProvider | None = None) -> int:
    db_path = Path(str(getattr(args, "db", ".ark/ark.db")))
    port = int(getattr(args, "port", 0))
    no_browser = bool(getattr(args, "no_browser", False))
    store, server = open_dashboard(db_path, sandboxes=sandboxes, port=port)
    try:
        server.start()
        print(f"ARK Dashboard listening at {server.start_url}", flush=True)
        if not no_browser:
            webbrowser.open(server.start_url)
        stop_ev = threading.Event()
        try:
            stop_ev.wait()
        except KeyboardInterrupt:
            pass
    finally:
        server.stop()
        store.close()
    return 0


def main(
    argv: Sequence[str] | None = None,
    *,
    sandboxes: SandboxProvider | None = None,
) -> int:
    """Run the `ark` CLI."""
    parser = argparse.ArgumentParser(prog="ark", description="ARK-Builder CLI")
    sub = parser.add_subparsers(dest="command", required=False)
    sub.add_parser("doctor", help="Check sandbox and host prerequisites")

    dash = sub.add_parser("dashboard", help="Start the local ARK dashboard")
    dash.add_argument("--db", default=".ark/ark.db")
    dash.add_argument("--port", type=int, default=0)
    dash.add_argument("--no-browser", action="store_true")

    sk = sub.add_parser("skeleton", help="Walking skeleton test command (S1.6)")
    sk_sub = sk.add_subparsers(dest="action", required=True)
    sk_sub.add_parser("health", help="Run sandbox provider self_test")

    p_clean = sk_sub.add_parser("cleanup", help="Reap leftover sandboxes for a run")
    p_clean.add_argument("--run-id", required=True)

    for act in ("status", "run-scripted", "resume", "rollback"):
        p = sk_sub.add_parser(act, help=f"Walking skeleton {act}")
        p.add_argument("--db", required=True)
        p.add_argument("--project-dir", required=True)
        p.add_argument("--run-id", required=True)
        if act == "run-scripted":
            p.add_argument("--project-id", default="proj-1")
            p.add_argument("--task-id", default="task-1")
        elif act == "resume":
            p.add_argument("--user-choice", choices=["keep", "set_aside"], default=None)
        elif act == "rollback":
            p.add_argument("--to-commit", required=True)

    rep = sub.add_parser("report", help="Print a report to copy when asking for help")
    rep.add_argument("--db", default=".ark/ark.db")

    skills_cmd.add_parser(sub)

    args = parser.parse_args(list(argv) if argv is not None else None)
    if args.command is None or args.command == "dashboard":
        return _run_dashboard(args, sandboxes=sandboxes)
    if args.command == "doctor":
        return run_doctor()
    if args.command == "skeleton":
        return _run_skeleton(args, sandboxes=sandboxes)
    if args.command == "skills":
        return skills_cmd.run(args)
    if args.command == "report":
        return run_report(Path(str(args.db)))
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
