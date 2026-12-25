"""Value objects keep their own read-only copies (S1.1 review, finding 4).

The important case is ValidatedTree: files that passed export validation must
not change afterwards because someone still holds the dict they came from.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import pytest

from ark.domain.ids import ProjectId, RunId, StateVersion, TaskId
from ark.domain.run import new_run
from ark.domain.task import TaskStatus, new_task
from ark.domain.values import (
    Event,
    Role,
    RunRecord,
    SessionEvent,
    SessionSpec,
    StateChange,
    ValidatedTree,
)


def test_validated_tree_is_not_changed_by_the_callers_dict() -> None:
    files = {"src/app.py": b"print('safe')"}
    tree = ValidatedTree(files)
    files["src/app.py"] = b"EVIL"
    files["src/extra.py"] = b"added later"
    assert dict(tree.files) == {"src/app.py": b"print('safe')"}


def _assert_read_only_copy(source: dict[Any, Any], held: Mapping[Any, Any]) -> None:
    source.clear()
    assert len(held) == 1
    with pytest.raises(TypeError):
        held["new"] = "value"  # type: ignore[index]


def test_string_mappings_are_read_only_copies() -> None:
    files: dict[str, bytes] = {"a.py": b"x"}
    _assert_read_only_copy(files, ValidatedTree(files).files)
    data: dict[str, str] = {"k": "v"}
    _assert_read_only_copy(data, SessionEvent("tick", data).data)
    payload: dict[str, str | int | bool | None] = {"k": 1}
    _assert_read_only_copy(payload, Event("kind", payload).payload)


def test_task_mappings_are_read_only_copies() -> None:
    tasks: dict[TaskId, TaskStatus] = {TaskId("t1"): new_task()}
    _assert_read_only_copy(tasks, StateChange(RunId("r1"), tasks=tasks).tasks)
    tasks = {TaskId("t1"): new_task()}
    record = RunRecord(RunId("r1"), ProjectId("p1"), new_run(), tasks, StateVersion(1))
    _assert_read_only_copy(tasks, record.tasks)


def test_defaults_are_separate_and_read_only() -> None:
    a, b = SessionEvent("x"), SessionEvent("y")
    assert dict(a.data) == {} and dict(b.data) == {}
    with pytest.raises(TypeError):
        a.data["k"] = "v"  # type: ignore[index]


def _spec(**changes: object) -> SessionSpec:
    values: dict[str, object] = {
        "model": "claude-haiku-5-5",
        "role": Role.WORKER,
        "prompt": "p",
        "tools": ("read_file", "submit"),
        "max_turns": 1,
        "point_cap_micropoints": 1,
    }
    values.update(changes)
    return SessionSpec(**values)  # type: ignore[arg-type]


def test_session_spec_accepts_arks_own_tool_names() -> None:
    assert _spec(tools=["read_file"]).tools == ("read_file",)  # stored as a tuple


@pytest.mark.parametrize(
    "changes",
    [
        {"model": " "},
        {"max_turns": 0},
        {"point_cap_micropoints": 0},
        {"tools": ("Read",)},  # a built-in tool name is never an ARK tool
        {"tools": ("Bash",)},
        {"tools": ("mcp__ark__submit",)},
        {"tools": ("read file",)},
        {"tools": ("",)},
        {"tools": ("submit", "submit")},
    ],
)
def test_session_spec_refuses_invalid_values(changes: dict[str, object]) -> None:
    with pytest.raises(ValueError, match="SessionSpec"):
        _spec(**changes)
