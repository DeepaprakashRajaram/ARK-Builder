"""S1.2 exit criterion: killing the process at each write point never leaves an
event without its state, or the reverse.

Each case runs the write in a separate Python process that is killed with
`os._exit` at one named point inside the transaction. The parent then reopens
the database and checks it is all-or-nothing and passes `check_integrity`.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from ark.adapters.store import WRITE_POINTS, SqliteStore
from ark.domain.ids import ProjectId, RunId, TaskId
from ark.domain.run import RunEvent, RunState, apply, new_run
from ark.domain.task import TaskEvent, TaskState, new_task
from ark.domain.task import apply as apply_task
from ark.domain.values import Event

SRC = Path(__file__).resolve().parents[1] / "src"
KILLED = 17
P, R, T = ProjectId("p1"), RunId("r1"), TaskId("t1")

CHILD = r"""
import os, sys
from pathlib import Path
from ark.adapters.store import SqliteStore
from ark.domain.ids import ProjectId, RunId, TaskId
from ark.domain.run import RunEvent, apply, new_run
from ark.domain.task import TaskEvent, new_task, apply as apply_task
from ark.domain.values import Event, StateChange

db, point, mode = Path(sys.argv[1]), sys.argv[2], sys.argv[3]

def hook(where):
    if where == point:
        os._exit(17)

store = SqliteStore.open(db, fault_hook=hook)
if mode == "append":
    status = apply(new_run(), RunEvent.INTAKE_ACCEPTED)
    task = apply_task(new_task(), TaskEvent.START)
    store.append(
        [Event("run.changed", {"to": "research"}), Event("task.started", {"task": "t1"})],
        StateChange(RunId("r1"), status, {TaskId("t1"): task}),
    )
else:
    store.add_run(RunId("r1"), ProjectId("p1"), new_run(), {TaskId("t1"): new_task()},
                  [Event("run.created", {})])
store.close()
"""


def _run_child(db: Path, point: str, mode: str) -> int:
    env = {**os.environ, "PYTHONPATH": str(SRC)}
    result = subprocess.run(
        [sys.executable, "-c", CHILD, str(db), point, mode],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode in (0, KILLED), result.stderr
    return result.returncode


@pytest.mark.parametrize("point", WRITE_POINTS)
def test_append_is_all_or_nothing_when_killed(tmp_path: Path, point: str) -> None:
    db = tmp_path / "ark.db"
    with SqliteStore.open(db) as s:
        s.add_project(P, "demo", "x")
        s.add_run(R, P, new_run(), {T: new_task()}, [Event("run.created", {})])

    assert _run_child(db, point, "append") == KILLED, f"write point {point!r} was never reached"

    with SqliteStore.open(db) as s:
        assert s.check_integrity() == []
        record = s.load_run(R)
        kinds = [e.kind for e in s.events(R)]
    committed = point == "after_commit"
    if committed:
        assert record.version == 2
        assert record.status == apply(new_run(), RunEvent.INTAKE_ACCEPTED)
        assert record.tasks[T] == apply_task(new_task(), TaskEvent.START)
        assert kinds == ["run.created", "run.changed", "task.started"]
    else:
        assert record.version == 1
        assert record.status.state is RunState.INTAKE
        assert record.tasks[T].state is TaskState.PENDING
        assert kinds == ["run.created"]


@pytest.mark.parametrize("point", WRITE_POINTS)
def test_add_run_is_all_or_nothing_when_killed(tmp_path: Path, point: str) -> None:
    db = tmp_path / "ark.db"
    with SqliteStore.open(db) as s:
        s.add_project(P, "demo", "x")

    assert _run_child(db, point, "add_run") == KILLED, f"write point {point!r} was never reached"

    with SqliteStore.open(db) as s:
        assert s.check_integrity() == []
        if point == "after_commit":
            assert s.load_run(R).tasks[T] == new_task()
            assert [e.kind for e in s.events(R)] == ["run.created"]
        else:
            assert s.events(R) == []
            with pytest.raises(Exception, match="unknown run"):
                s.load_run(R)


def test_every_write_point_is_exercised() -> None:
    assert set(WRITE_POINTS) == {
        "begin",
        "after_events",
        "after_run",
        "after_tasks",
        "before_commit",
        "after_commit",
    }
