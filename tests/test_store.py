"""SQLite store: round trips, versions, refusals, append-only events, migrations."""

from __future__ import annotations

import sqlite3
from collections.abc import Generator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ark.adapters.store import MIGRATIONS, Migration, SqliteStore, StoreError
from ark.domain.errors import StaleState
from ark.domain.ids import ProjectId, RunId, StateVersion, TaskId
from ark.domain.run import PauseReason, RunEvent, RunState, apply, new_run
from ark.domain.task import TaskEvent, new_task
from ark.domain.task import apply as apply_task
from ark.domain.values import Event, StateChange

P, R = ProjectId("p1"), RunId("r1")
T1, T2 = TaskId("t1"), TaskId("t2")


def ev(kind: str = "run.changed", **payload: str | int | bool | None) -> Event:
    return Event(kind, payload)


@pytest.fixture
def store(tmp_path: Path) -> Generator[SqliteStore]:
    s = SqliteStore.open(tmp_path / "ark.db")
    s.add_project(P, "demo", "E:/work/demo")
    s.add_run(R, P, new_run(), {T1: new_task()}, [ev("run.created")])
    yield s
    s.close()


def test_round_trip_and_versions(store: SqliteStore) -> None:
    record = store.load_run(R)
    assert (record.project_id, record.status, record.version) == (P, new_run(), 1)
    assert dict(record.tasks) == {T1: new_task()}

    status = apply(record.status, RunEvent.INTAKE_ACCEPTED)
    task = apply_task(new_task(), TaskEvent.START)
    version = store.append([ev(to="research")], StateChange(R, status, {T1: task, T2: new_task()}))
    assert version == 2
    record = store.load_run(R)
    assert record.status.state is RunState.RESEARCH
    assert dict(record.tasks) == {T1: task, T2: new_task()}
    assert record.version == 2
    assert [e.version for e in store.events(R)] == [1, 2]
    assert store.check_integrity() == []


def test_paused_status_round_trips(store: SqliteStore) -> None:
    paused = apply(new_run(), RunEvent.PAUSE, reason=PauseReason.PLAN_LIMIT)
    store.append([ev("run.paused")], StateChange(R, paused))
    assert store.load_run(R).status == paused


def test_events_only_change_still_bumps_version(store: SqliteStore) -> None:
    assert store.append([ev("note.added", text="hi")], StateChange(R)) == 2
    assert store.load_run(R).status == new_run()
    assert store.check_integrity() == []


def test_stale_change_is_refused_and_leaves_nothing(store: SqliteStore) -> None:
    store.append([ev()], StateChange(R, expected_version=StateVersion(1)))
    with pytest.raises(StaleState):
        store.append(
            [ev()],
            StateChange(R, apply(new_run(), RunEvent.CANCEL), expected_version=StateVersion(1)),
        )
    assert store.load_run(R).version == 2
    assert len(store.events(R)) == 2


@pytest.mark.parametrize(
    "bad",
    [
        [],
        [Event("Bad Kind", {})],
        [Event("run.changed", {"Bad-Key": "x"})],
    ],
)
def test_invalid_events_are_refused_before_writing(store: SqliteStore, bad: list[Event]) -> None:
    with pytest.raises(ValueError):
        store.append(bad, StateChange(R))
    assert store.load_run(R).version == 1


def test_unknown_and_duplicate_ids(store: SqliteStore) -> None:
    with pytest.raises(StoreError):
        store.append([ev()], StateChange(RunId("nope")))
    with pytest.raises(StoreError):
        store.load_run(RunId("nope"))
    with pytest.raises(StoreError):
        store.add_run(R, P, new_run(), {}, [ev()])
    with pytest.raises(StoreError):
        store.add_run(RunId("r2"), ProjectId("missing"), new_run(), {}, [ev()])
    with pytest.raises(StoreError):
        store.add_project(P, "again", "x")


def test_events_are_append_only(tmp_path: Path) -> None:
    with SqliteStore.open(tmp_path / "ark.db") as s:
        s.add_project(P, "demo", "x")
        s.add_run(R, P, new_run(), {}, [ev()])
    db = sqlite3.connect(tmp_path / "ark.db")
    for sql in ("UPDATE event SET kind = 'x'", "DELETE FROM event"):
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            db.execute(sql)
    db.close()


def test_integrity_check_finds_state_without_events(tmp_path: Path) -> None:
    with SqliteStore.open(tmp_path / "ark.db") as s:
        s.add_project(P, "demo", "x")
        s.add_run(R, P, new_run(), {}, [ev()])
    db = sqlite3.connect(tmp_path / "ark.db")
    db.execute("UPDATE run SET version = 5")
    db.commit()
    db.close()
    with SqliteStore.open(tmp_path / "ark.db") as s:
        assert any("version 5" in p for p in s.check_integrity())


def test_integrity_check_finds_a_missing_version(tmp_path: Path) -> None:
    """Versions 1 and 3 with the state at 3: version 2's events are gone (S1.2 review)."""
    with SqliteStore.open(tmp_path / "ark.db") as s:
        s.add_project(P, "demo", "x")
        s.add_run(R, P, new_run(), {}, [ev()])
    db = sqlite3.connect(tmp_path / "ark.db")
    db.execute(
        "INSERT INTO event (project_id, run_id, version, kind, payload_json, created_at) "
        "VALUES ('p1', 'r1', 3, 'gap', '{}', 'now')"
    )
    db.execute("UPDATE run SET version = 3")
    db.commit()
    db.close()
    with SqliteStore.open(tmp_path / "ark.db") as s:
        assert any("2 distinct versions" in p for p in s.check_integrity())


def test_corrupt_stored_state_is_reported_not_trusted(tmp_path: Path) -> None:
    with SqliteStore.open(tmp_path / "ark.db") as s:
        s.add_project(P, "demo", "x")
        s.add_run(R, P, new_run(), {T1: new_task()}, [ev()])
    db = sqlite3.connect(tmp_path / "ark.db")
    db.execute("UPDATE task SET attempts_used = 3")  # pending with attempts: impossible
    db.commit()
    db.close()
    with (
        SqliteStore.open(tmp_path / "ark.db") as s,
        pytest.raises(StoreError, match="domain rules"),
    ):
        s.load_run(R)


# --- migrations ---------------------------------------------------------------

FIXED = datetime(2026, 12, 18, 12, 0, 0, tzinfo=UTC)
_NEXT_NUM = len(MIGRATIONS) + 1
V2 = Migration(_NEXT_NUM, "add note column", "ALTER TABLE project ADD COLUMN note TEXT")
BROKEN = Migration(
    _NEXT_NUM, "broken", "ALTER TABLE project ADD COLUMN ok TEXT; CREATE TABLE project (x)"
)


def _backups(tmp_path: Path) -> list[Path]:
    return sorted(tmp_path.glob("ark.schema*.bak.db"))


def test_fresh_database_is_at_latest_schema_without_backup(tmp_path: Path) -> None:
    with SqliteStore.open(tmp_path / "ark.db") as s:
        assert s.schema_version() == len(MIGRATIONS)
    with SqliteStore.open(tmp_path / "ark.db") as s:
        assert s.schema_version() == len(MIGRATIONS)
    assert _backups(tmp_path) == []


def test_upgrade_takes_a_backup_and_keeps_data(tmp_path: Path) -> None:
    with SqliteStore.open(tmp_path / "ark.db") as s:
        s.add_project(P, "demo", "x")
    with SqliteStore.open(
        tmp_path / "ark.db", migrations=(*MIGRATIONS, V2), clock=lambda: FIXED
    ) as s:
        assert s.schema_version() == _NEXT_NUM
    backups = _backups(tmp_path)
    assert len(backups) == 1 and f"schema{len(MIGRATIONS)}" in backups[0].name
    old = sqlite3.connect(backups[0])
    assert old.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)
    assert old.execute("SELECT name FROM project").fetchall() == [("demo",)]
    old.close()


def test_failed_upgrade_rolls_back_completely(tmp_path: Path) -> None:
    with SqliteStore.open(tmp_path / "ark.db") as s:
        s.add_project(P, "demo", "x")
    with pytest.raises(StoreError, match=f"unchanged at schema {len(MIGRATIONS)}"):
        SqliteStore.open(tmp_path / "ark.db", migrations=(*MIGRATIONS, BROKEN))
    db = sqlite3.connect(tmp_path / "ark.db")
    assert db.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)
    assert "ok" not in [r[1] for r in db.execute("PRAGMA table_info(project)")]
    assert db.execute("SELECT name FROM project").fetchall() == [("demo",)]
    db.close()
    assert len(_backups(tmp_path)) == 1


def test_newer_database_is_refused(tmp_path: Path) -> None:
    with SqliteStore.open(tmp_path / "ark.db", migrations=(*MIGRATIONS, V2)):
        pass
    with pytest.raises(StoreError, match="newer than this ARK"):
        SqliteStore.open(tmp_path / "ark.db")


def test_migration_may_end_with_a_comment(tmp_path: Path) -> None:
    """A trailing comment is a harmless no-op statement (S1.2 review, finding 2, declined)."""
    commented = Migration(
        _NEXT_NUM, "commented", "ALTER TABLE project ADD COLUMN note TEXT;\n-- done\n"
    )
    with SqliteStore.open(tmp_path / "ark.db", migrations=(*MIGRATIONS, commented)) as s:
        assert s.schema_version() == _NEXT_NUM


def test_migration_numbering_must_have_no_gaps(tmp_path: Path) -> None:
    with pytest.raises(StoreError, match="without gaps"):
        SqliteStore.open(
            tmp_path / "ark.db",
            migrations=(*MIGRATIONS, Migration(_NEXT_NUM + 1, "x", "SELECT 1")),
        )


def test_load_events_returns_domain_events_in_order(tmp_path: Path) -> None:
    from ark.domain.ids import ProjectId, RunId, TaskId
    from ark.domain.run import new_run
    from ark.domain.task import new_task
    from ark.domain.values import Event

    with SqliteStore.open(tmp_path / "ark.db") as s:
        s.add_project(ProjectId("p1"), "demo", str(tmp_path))
        s.add_run(
            RunId("r1"),
            ProjectId("p1"),
            new_run(),
            {TaskId("t1"): new_task()},
            [Event("run.created", {"note": "hi"})],
        )
        evts = s.load_events(RunId("r1"))
        assert evts == [Event("run.created", {"note": "hi"})]


def test_list_projects_runs_and_approvals(tmp_path: Path) -> None:
    from ark.domain.approvals import ApprovalKind, Decision, content_hash
    from ark.domain.errors import StaleApproval
    from ark.domain.ids import ApprovalId

    with SqliteStore.open(tmp_path / "ark.db") as s:
        s.add_project(P, "demo", str(tmp_path))
        s.add_run(R, P, new_run(), {T1: new_task()}, [ev("run.created")])
        assert [p.project_id for p in s.list_projects()] == [P]
        assert [r.run_id for r in s.list_runs(P)] == [R]

        h = content_hash(ApprovalKind.DIRECTION, {"spec": "hello"})
        aid = ApprovalId("app-1")
        s.add_approval(aid, R, ApprovalKind.DIRECTION, "Approve Spec", "hello", h)
        items = s.list_approvals(R)
        assert len(items) == 1
        assert items[0].decision is None

        with pytest.raises(StaleApproval):
            s.decide_approval(aid, "sha256:stale", Decision.APPROVE)

        decided = s.decide_approval(aid, h, Decision.APPROVE, note="looks good")
        assert decided.decision is Decision.APPROVE
        assert decided.note == "looks good"

        with pytest.raises(StaleState, match="already decided"):
            s.decide_approval(aid, h, Decision.STOP)


def test_forget_project_is_scoped_and_preserves_append_only_trigger(tmp_path: Path) -> None:
    from ark.domain.approvals import ApprovalKind, content_hash
    from ark.domain.ids import ApprovalId

    p1_dir = tmp_path / "p1"
    p2_dir = tmp_path / "p2"
    p1_dir.mkdir()
    p2_dir.mkdir()
    (p1_dir / "keep_on_disk.txt").write_text("never delete", encoding="utf-8")

    db_path = tmp_path / "ark.db"
    p2 = ProjectId("p2")
    r2 = RunId("r2")
    with SqliteStore.open(db_path) as s:
        s.add_project(P, "proj-1", str(p1_dir))
        s.add_run(R, P, new_run(), {T1: new_task()}, [ev("run.created")])
        h = content_hash(ApprovalKind.DIRECTION, {"spec": "a"})
        s.add_approval(ApprovalId("a1"), R, ApprovalKind.DIRECTION, "D", "a", h)

        s.add_project(p2, "proj-2", str(p2_dir))
        s.add_run(r2, p2, new_run(), {T1: new_task()}, [ev("run.created")])
        s.add_approval(ApprovalId("a2"), r2, ApprovalKind.DIRECTION, "D2", "b", h)

        # Relocate p1
        new_p1 = tmp_path / "p1-moved"
        relocated = s.update_project_path(P, str(new_p1))
        assert relocated.path == str(new_p1)

        preview = s.forget_project_preview(P)
        assert preview.runs == 1
        assert preview.tasks == 1
        assert preview.approvals == 1
        assert preview.events >= 2

        removed = s.forget_project(P)
        assert removed == preview
        assert [p.project_id for p in s.list_projects()] == [p2]
        assert s.list_runs(p2)[0].run_id == r2
        assert s.list_approvals(r2)[0].approval_id == ApprovalId("a2")
        assert s.check_integrity() == []
        # Project directory on disk is untouched
        assert (p1_dir / "keep_on_disk.txt").read_text(encoding="utf-8") == "never delete"

    # Trigger still blocks direct DELETE FROM event for remaining project p2
    conn = sqlite3.connect(db_path)
    try:
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("DELETE FROM event WHERE project_id = ?", (p2,))
        # Even inserting a token for p1 does NOT allow deleting p2's events
        conn.execute("INSERT INTO forget_token (project_id) VALUES (?)", (P,))
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("DELETE FROM event WHERE project_id = ?", (p2,))
        conn.rollback()
    finally:
        conn.close()
