"""todo command-line interface (reference solution)."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_TAG_RE = re.compile(r"[A-Za-z0-9_-]+")


class TodoError(Exception):
    """A failure reported to the user with exit code 1."""


def _date(value: str) -> str:
    if not _DATE_RE.fullmatch(value):
        raise argparse.ArgumentTypeError(f"not a YYYY-MM-DD date: {value!r}")
    try:
        dt.date.fromisoformat(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a valid date: {value!r}") from None
    return value


def _tag(value: str) -> str:
    if not _TAG_RE.fullmatch(value):
        raise argparse.ArgumentTypeError(f"bad tag: {value!r}")
    return value


def _text(value: str) -> str:
    if not value.strip():
        raise argparse.ArgumentTypeError("task text is empty")
    return value


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="todo")
    parser.add_argument("--db")
    sub = parser.add_subparsers(dest="command", required=True)

    add = sub.add_parser("add")
    add.add_argument("text", type=_text)
    add.add_argument("--due", type=_date)
    add.add_argument("--tag", type=_tag, action="append", default=[])

    lst = sub.add_parser("list")
    lst.add_argument("--all", action="store_true")
    lst.add_argument("--tag", type=_tag)
    lst.add_argument("--overdue", action="store_true")
    lst.add_argument("--today", type=_date)

    for name in ("done", "remove"):
        cmd = sub.add_parser(name)
        cmd.add_argument("id", type=int)
    return parser


def _db_path(arg: str | None) -> Path:
    return Path(arg or os.environ.get("TODO_DB") or "todo.json")


def _valid(state: Any) -> bool:
    if not isinstance(state, dict) or not isinstance(state.get("next_id"), int):
        return False
    tasks = state.get("tasks")
    if not isinstance(tasks, list):
        return False
    for task in tasks:
        if not isinstance(task, dict):
            return False
        if not isinstance(task.get("id"), int) or not isinstance(task.get("text"), str):
            return False
        if not isinstance(task.get("done"), bool) or not isinstance(task.get("tags"), list):
            return False
        if "due" not in task or not (task["due"] is None or isinstance(task["due"], str)):
            return False
        if not all(isinstance(tag, str) for tag in task["tags"]):
            return False
    return True


def _load(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"version": 1, "next_id": 1, "tasks": []}
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        raise TodoError(f"todo: corrupt database {path}") from None
    if not _valid(state):
        raise TodoError(f"todo: corrupt database {path}")
    return state


def _save(path: Path, state: dict[str, Any]) -> None:
    directory = path.parent if str(path.parent) else Path(".")
    fd, tmp = tempfile.mkstemp(prefix=".todo-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(state, handle, indent=2)
            handle.write("\n")
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _find(state: dict[str, Any], task_id: int) -> dict[str, Any]:
    for task in state["tasks"]:
        if task["id"] == task_id:
            return task
    raise TodoError(f"todo: no task {task_id}")


def _line(task: dict[str, Any]) -> str:
    line = f"{task['id']} [{'x' if task['done'] else ' '}] {task['text']}"
    if task.get("due"):
        line += f" (due {task['due']})"
    line += "".join(f" #{tag}" for tag in sorted(task["tags"]))
    return line


def _run(args: argparse.Namespace) -> str:
    path = _db_path(args.db)
    state = _load(path)
    if args.command == "add":
        task_id = max((t["id"] for t in state["tasks"]), default=0) + 1
        state["tasks"].append(
            {
                "id": task_id,
                "text": args.text,
                "done": False,
                "due": args.due,
                "tags": sorted(set(args.tag)),
            }
        )
        state["next_id"] = task_id + 1
        _save(path, state)
        return f"added {task_id}\n"
    if args.command == "done":
        _find(state, args.id)["done"] = True
        _save(path, state)
        return f"done {args.id}\n"
    if args.command == "remove":
        task = _find(state, args.id)
        state["tasks"].remove(task)
        _save(path, state)
        return f"removed {args.id}\n"
    today = args.today or dt.date.today().isoformat()
    lines: list[str] = []
    for task in sorted(state["tasks"], key=lambda t: t["id"]):
        if not args.all and task["done"]:
            continue
        if args.tag and args.tag not in task["tags"]:
            continue
        if args.overdue and (task["done"] or not task.get("due") or task["due"] >= today):
            continue
        lines.append(_line(task) + "\n")
    return "".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        output = _run(args)
    except TodoError as exc:
        sys.stderr.write(f"{exc}\n")
        return 1
    sys.stdout.buffer.write(output.encode("utf-8"))
    sys.stdout.flush()
    return 0
