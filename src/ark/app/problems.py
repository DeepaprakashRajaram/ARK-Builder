"""Problems ARK hits while it works, recorded so the user can see and report them.

Every unexpected error in a background step or a dashboard request becomes a
*problem*: a short reference (`ARK-3F9A1C`), a `stage.error` event the project
page shows, and a traceback in ARK's log (`~/.ark/logs/problems.log`). Its text
is redacted before it is written anywhere, as every stored text is (SEC-11).
`problem_report` is the plain-text report the user can copy and paste when
asking for help.
"""

from __future__ import annotations

import os
import secrets
import subprocess
import sys
import traceback
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from ark.domain.ids import RunId
from ark.domain.ports import Store
from ark.domain.redaction import redact
from ark.domain.values import Event, RunRecord, StateChange

#: Where tracebacks go; `ARK_LOG_DIR` moves it (tests do).
LOG_NAME = "problems.log"
#: Events that are not progress: a problem stays shown until something else happens.
_QUIET = frozenset({"stage.error", "session.plan_status"})


def log_dir() -> Path:
    return Path(os.environ.get("ARK_LOG_DIR") or Path.home() / ".ark" / "logs")


def new_problem_id() -> str:
    return "ARK-" + secrets.token_hex(3).upper()


@dataclass(frozen=True)
class Problem:
    problem_id: str
    doing: str  # what ARK was doing, in words
    kind: str  # the error's type
    message: str


def log_problem(problem: Problem, exc: BaseException | None, *, where: str) -> Path:
    """Append the problem and its traceback (redacted) to ARK's log; the log's path."""
    path = log_dir() / LOG_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    trace = "".join(traceback.format_exception(exc)) if exc is not None else ""
    entry = (
        f"===== {problem.problem_id} {datetime.now(UTC).isoformat(timespec='seconds')} {where}\n"
        f"while {problem.doing}: {problem.kind}: {problem.message}\n{trace}\n"
    )
    with path.open("a", encoding="utf-8", newline="\n") as f:
        f.write(redact(entry))
    return path


def problem_from(exc: BaseException, doing: str) -> Problem:
    message = redact(str(exc) or exc.__class__.__name__)[:500]
    return Problem(new_problem_id(), doing, exc.__class__.__name__, message)


def record_problem(store: Store, run_id: RunId, exc: BaseException, doing: str) -> Problem:
    """Turn an error in a run's step into a problem the project page shows, and log it."""
    problem = problem_from(exc, doing)
    log_problem(problem, exc, where=f"run {run_id}")
    try:
        record = store.load_run(run_id)
        store.append(
            [
                Event(
                    "stage.error",
                    {
                        "message": problem.message,
                        "problem_id": problem.problem_id,
                        "type": problem.kind,
                        "doing": doing,
                    },
                )
            ],
            StateChange(run_id=run_id, expected_version=record.version),
        )
    except Exception as again:
        log_problem(problem_from(again, "recording the problem"), again, where=f"run {run_id}")
    return problem


def latest_problem(events: Sequence[Event]) -> Problem | None:
    """The run's last problem, while nothing has happened since it."""
    for e in reversed(events):
        if e.kind == "stage.error":
            return Problem(
                str(e.payload.get("problem_id") or "ARK-?"),
                str(e.payload.get("doing") or "a step"),
                str(e.payload.get("type") or "Error"),
                str(e.payload.get("message") or ""),
            )
        if e.kind not in _QUIET:
            return None
    return None


def ark_version() -> str:
    """The commit ARK runs from, when it runs from a Git checkout."""
    try:
        res = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],  # noqa: S607 (Git on PATH, like ARK's repos)
            cwd=Path(__file__).resolve().parents[3],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    return res.stdout.strip() or "unknown"


def problem_report(
    problem: Problem | None,
    *,
    record: RunRecord | None = None,
    events: Sequence[Event] = (),
    where: str = "",
) -> str:
    """Plain text to copy and paste when asking for help: what happened, and what led to it.

    It holds no brief, code or credential: the run's state, its last event
    kinds with short redacted details, and the problem.
    """
    lines = [
        "ARK problem report",
        f"Time: {datetime.now(UTC).isoformat(timespec='seconds')}",
        f"ARK version: {ark_version()} · Python {sys.version.split()[0]} · {sys.platform}",
    ]
    if where:
        lines.append(f"Where: {where}")
    if problem is not None:
        lines += [
            f"Problem: {problem.problem_id} while {problem.doing}",
            f"Error: {problem.kind}: {problem.message}",
            f"Log: {log_dir() / LOG_NAME} (search for {problem.problem_id})",
        ]
    if record is not None:
        status = record.status
        lines += [
            f"Project: {record.project_id} · Run: {record.run_id} · Version: {record.version}",
            f"State: {status.state.value}"
            + (f" · paused: {status.pause_reason.value}" if status.pause_reason else "")
            + (f" (from {status.paused_from.value})" if status.paused_from else ""),
        ]
        if record.tasks:
            tasks = ", ".join(
                f"{t} {s.state.value}"
                + (f" ({s.blocked_reason.value})" if s.blocked_reason else "")
                + f" {s.attempts_used} attempts"
                for t, s in sorted(record.tasks.items())
            )
            lines.append(f"Tasks: {tasks}")
    if events:
        lines.append("Last events:")
        for e in list(events)[-15:]:
            detail = ", ".join(
                f"{k}={str(v)[:60]}"
                for k, v in sorted(e.payload.items())
                if k in ("task_id", "reason", "message", "summary", "decision", "test", "module")
            )
            lines.append(f"  {e.kind}" + (f" ({redact(detail)})" if detail else ""))
    return "\n".join(lines) + "\n"


__all__ = [
    "Problem",
    "latest_problem",
    "log_dir",
    "log_problem",
    "new_problem_id",
    "problem_from",
    "problem_report",
    "record_problem",
]
