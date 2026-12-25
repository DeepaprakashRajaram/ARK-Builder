"""Hidden acceptance tests for brief b3 (todo). Never shown to ARK's models."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


def run(
    args: list[str], cwd: Path, db: Path | None = None, env_db: Path | None = None
) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k != "TODO_DB"}
    env["PYTHONIOENCODING"] = "utf-8"
    if env_db is not None:
        env["TODO_DB"] = str(env_db)
    prefix = ["--db", str(db)] if db is not None else []
    return subprocess.run(
        [sys.executable, "-m", "todo", *prefix, *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=60,
        check=False,
    )


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return tmp_path / "db.json"


def ok(args: list[str], tmp_path: Path, db: Path) -> str:
    r = run(args, tmp_path, db)
    assert r.returncode == 0, r.stderr
    return r.stdout


def test_add_and_list(tmp_path: Path, db: Path) -> None:
    assert ok(["add", "buy milk"], tmp_path, db) == "added 1\n"
    assert ok(["add", "call mum", "--due", "2026-01-05"], tmp_path, db) == "added 2\n"
    assert ok(["list"], tmp_path, db) == "1 [ ] buy milk\n2 [ ] call mum (due 2026-01-05)\n"


def test_tags_sorted_and_deduplicated(tmp_path: Path, db: Path) -> None:
    ok(["add", "x", "--tag", "shop", "--tag", "home", "--tag", "shop"], tmp_path, db)
    assert ok(["list"], tmp_path, db) == "1 [ ] x #home #shop\n"


def test_done_hides_from_default_list_and_shows_with_all(tmp_path: Path, db: Path) -> None:
    ok(["add", "a"], tmp_path, db)
    ok(["add", "b"], tmp_path, db)
    assert ok(["done", "1"], tmp_path, db) == "done 1\n"
    assert ok(["done", "1"], tmp_path, db) == "done 1\n"
    assert ok(["list"], tmp_path, db) == "2 [ ] b\n"
    assert ok(["list", "--all"], tmp_path, db) == "1 [x] a\n2 [ ] b\n"


def test_ids_never_reused(tmp_path: Path, db: Path) -> None:
    for text in ("a", "b", "c"):
        ok(["add", text], tmp_path, db)
    assert ok(["remove", "3"], tmp_path, db) == "removed 3\n"
    assert ok(["add", "d"], tmp_path, db) == "added 4\n"
    ok(["remove", "4"], tmp_path, db)
    ok(["remove", "1"], tmp_path, db)
    assert ok(["add", "e"], tmp_path, db) == "added 5\n"
    assert ok(["list"], tmp_path, db) == "2 [ ] b\n5 [ ] e\n"


def test_tag_filter(tmp_path: Path, db: Path) -> None:
    ok(["add", "a", "--tag", "work"], tmp_path, db)
    ok(["add", "b", "--tag", "home"], tmp_path, db)
    assert ok(["list", "--tag", "work"], tmp_path, db) == "1 [ ] a #work\n"
    assert ok(["list", "--tag", "none"], tmp_path, db) == ""


def test_overdue_boundary_and_done_excluded(tmp_path: Path, db: Path) -> None:
    ok(["add", "past", "--due", "2026-03-09"], tmp_path, db)
    ok(["add", "today", "--due", "2026-03-10"], tmp_path, db)
    ok(["add", "future", "--due", "2026-03-11"], tmp_path, db)
    ok(["add", "no date"], tmp_path, db)
    ok(["add", "past but done", "--due", "2026-01-01"], tmp_path, db)
    ok(["done", "5"], tmp_path, db)
    out = ok(["list", "--overdue", "--today", "2026-03-10"], tmp_path, db)
    assert out == "1 [ ] past (due 2026-03-09)\n"
    out_all = ok(["list", "--all", "--overdue", "--today", "2026-03-10"], tmp_path, db)
    assert out_all == "1 [ ] past (due 2026-03-09)\n"


def test_unknown_id(tmp_path: Path, db: Path) -> None:
    ok(["add", "a"], tmp_path, db)
    for cmd in ("done", "remove"):
        for task_id in ("9", "0", "-1"):
            r = run([cmd, task_id], tmp_path, db)
            assert r.returncode == 1, (cmd, task_id)
            assert f"todo: no task {task_id}" in r.stderr
            assert r.stdout == ""


def test_tag_and_overdue_combine(tmp_path: Path, db: Path) -> None:
    ok(["add", "a", "--due", "2026-01-01", "--tag", "work"], tmp_path, db)
    ok(["add", "b", "--due", "2026-01-01", "--tag", "home"], tmp_path, db)
    ok(["add", "c", "--due", "2027-01-01", "--tag", "work"], tmp_path, db)
    out = ok(["list", "--tag", "work", "--overdue", "--today", "2026-06-01"], tmp_path, db)
    assert out == "1 [ ] a (due 2026-01-01) #work\n"


def test_db_option_beats_environment(tmp_path: Path) -> None:
    opt_db, env_db = tmp_path / "opt.json", tmp_path / "env.json"
    env = {k: v for k, v in os.environ.items() if k != "TODO_DB"}
    env.update({"PYTHONIOENCODING": "utf-8", "TODO_DB": str(env_db)})
    r = subprocess.run(
        [sys.executable, "-m", "todo", "--db", str(opt_db), "add", "x"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )
    assert r.returncode == 0, r.stderr
    assert opt_db.exists()
    assert not env_db.exists()


def test_extra_keys_are_kept(tmp_path: Path) -> None:
    db = tmp_path / "db.json"
    db.write_text(
        '{"next_id": 2, "owner": "me", "tasks": '
        '[{"id": 1, "text": "a", "done": false, "due": null, "tags": [], "colour": "red"}]}',
        encoding="utf-8",
    )
    ok(["done", "1"], tmp_path, db)
    data = json.loads(db.read_text(encoding="utf-8"))
    assert data["owner"] == "me"
    assert data["tasks"][0]["colour"] == "red"
    assert data["tasks"][0]["done"] is True


@pytest.mark.parametrize(
    "args",
    [
        ["add", ""],
        ["add", "   "],
        ["add", "x", "--due", "2026-02-30"],
        ["add", "x", "--due", "20260101"],
        ["add", "x", "--tag", "bad tag"],
        ["add", "x", "--tag", "a#b"],
        ["add", "x", "--tag", ""],
        ["done", "one"],
        ["list", "--today", "yesterday"],
        ["frobnicate"],
        [],
    ],
)
def test_usage_errors_exit_2(tmp_path: Path, db: Path, args: list[str]) -> None:
    r = run(args, tmp_path, db)
    assert r.returncode == 2, args
    assert not db.exists()


def test_list_on_missing_db_creates_nothing(tmp_path: Path) -> None:
    db = tmp_path / "missing.json"
    r = run(["list"], tmp_path, db)
    assert r.returncode == 0
    assert r.stdout == ""
    assert not db.exists()


def test_corrupt_database_is_reported_and_untouched(tmp_path: Path) -> None:
    db = tmp_path / "db.json"
    bad_task = '{"next_id": 2, "tasks": [{"id": 1, "text": "a", "done": "no", "due": null, "tags": []}]}'
    for content in ("{not json", '{"next_id": 1, "tasks": "nope"}', "[]", bad_task):
        db.write_text(content, encoding="utf-8")
        for args in (["add", "x"], ["list"], ["done", "1"]):
            r = run(args, tmp_path, db)
            assert r.returncode == 1, (content, args)
            assert "todo: corrupt database" in r.stderr
            assert db.read_text(encoding="utf-8") == content


def test_db_from_env_then_default_file(tmp_path: Path) -> None:
    env_db = tmp_path / "env.json"
    r = run(["add", "via env"], tmp_path, env_db=env_db)
    assert r.returncode == 0
    assert env_db.exists()
    r = run(["add", "via default"], tmp_path)
    assert r.returncode == 0
    assert (tmp_path / "todo.json").exists()
    r = run(["list"], tmp_path, env_db=env_db)
    assert r.stdout == "1 [ ] via env\n"


def test_no_temporary_files_left_behind(tmp_path: Path) -> None:
    db = tmp_path / "db.json"
    for text in ("a", "b"):
        run(["add", text], tmp_path, db)
    run(["done", "1"], tmp_path, db)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["db.json"]


def test_unicode_text_round_trips(tmp_path: Path) -> None:
    db = tmp_path / "db.json"
    run(["add", "café ☕"], tmp_path, db)
    assert run(["list"], tmp_path, db).stdout == "1 [ ] café ☕\n"
