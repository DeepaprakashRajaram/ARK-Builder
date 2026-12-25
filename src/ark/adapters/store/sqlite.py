"""SQLite implementation of the domain `Store` port (ARCHITECTURE §9, ADR-002).

- Events and the state they produce are written in one transaction. Each event
  carries the run version it produced, so "an event without its state, or the
  reverse" is checkable: `check_integrity` reports it.
- Write-ahead logging with `synchronous=FULL`: a committed change survives a
  crash or power loss; an uncommitted one leaves no trace.
- Every text value is redacted before it is written (SEC-11). Error messages
  name ids and kinds, never payload text.
- Schema changes are numbered and forward-only, with a backup taken first.
- One ARK process at a time (`ProcessLock`).
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Self, cast

from ark.domain.approvals import ApprovalHash, ApprovalKind, ApprovalRequest, Decision
from ark.domain.approvals import decide as decide_domain_approval
from ark.domain.errors import StaleState
from ark.domain.ids import ApprovalId, ProjectId, RunId, StateVersion, TaskId
from ark.domain.redaction import redact, redact_value
from ark.domain.run import PauseReason, RunState, RunStatus
from ark.domain.task import BlockReason, TaskState, TaskStatus
from ark.domain.values import (
    ApprovalRecord,
    Event,
    ForgetPreview,
    ProjectSummary,
    RunRecord,
    StateChange,
)

from .lock import ProcessLock
from .migrations import MIGRATIONS, Migration

FaultHook = Callable[[str], None]
Clock = Callable[[], datetime]

# Points inside every write where a test may kill the process.
WRITE_POINTS = (
    "begin",
    "after_events",
    "after_run",
    "after_tasks",
    "before_commit",
    "after_commit",
)

_KIND = re.compile(r"[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)*")
_KEY = re.compile(r"[a-z][a-z0-9_]*")


class StoreError(RuntimeError):
    """The store could not do what was asked. Messages never contain payload text."""


@dataclass(frozen=True)
class StoredEvent:
    seq: int
    run_id: RunId | None
    version: int | None
    kind: str
    payload: Mapping[str, Any]
    created_at: str


def _utc_now() -> datetime:
    return datetime.now(UTC)


class SqliteStore:
    def __init__(
        self, conn: sqlite3.Connection, lock: ProcessLock, fault: FaultHook | None, clock: Clock
    ) -> None:
        self._conn = conn
        self._lock = lock
        self._fault_hook = fault
        self._clock = clock
        self._io_lock = threading.RLock()

    # --- opening and closing -------------------------------------------------

    @classmethod
    def open(
        cls,
        path: Path,
        *,
        migrations: Sequence[Migration] = MIGRATIONS,
        fault_hook: FaultHook | None = None,
        clock: Clock | None = None,
        lock_wait_s: float = 5.0,
    ) -> SqliteStore:
        path.parent.mkdir(parents=True, exist_ok=True)
        lock = ProcessLock(path.with_name(path.name + ".lock"), lock_wait_s)
        lock.acquire()
        conn: sqlite3.Connection | None = None
        try:
            conn = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = FULL")
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA busy_timeout = 5000")
            store = cls(conn, lock, fault_hook, clock or _utc_now)
            store._migrate(path, migrations)
        except BaseException:
            if conn is not None:
                conn.close()
            lock.release()
            raise
        return store

    def close(self) -> None:
        with self._io_lock:
            try:
                self._conn.close()
            finally:
                self._lock.release()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def schema_version(self) -> int:
        with self._io_lock:
            return int(self._conn.execute("PRAGMA user_version").fetchone()[0])

    # --- migrations ----------------------------------------------------------

    def _migrate(self, path: Path, migrations: Sequence[Migration]) -> None:
        numbers = [m.number for m in migrations]
        if numbers != list(range(1, len(numbers) + 1)):
            raise StoreError(f"migrations must be numbered 1..n without gaps, got {numbers}")
        current = self.schema_version()
        latest = numbers[-1] if numbers else 0
        if current > latest:
            raise StoreError(
                f"the database is at schema {current}, newer than this ARK ({latest}); "
                "use the newer version of ARK"
            )
        if current == latest:
            return
        backup = self._backup(path, current) if current > 0 else None
        for migration in migrations[current:]:
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                for statement in migration.statements():
                    self._conn.execute(statement)
                # `number` is an int checked above, so formatting it into the pragma is safe.
                self._conn.execute(f"PRAGMA user_version = {int(migration.number)}")
                self._conn.execute("COMMIT")
            except sqlite3.Error as exc:
                if self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
                kept = f"; backup: {backup.name}" if backup else ""
                raise StoreError(
                    f"schema change {migration.number} ({migration.name}) failed: {exc}. "
                    f"The database is unchanged at schema {self.schema_version()}{kept}"
                ) from None

    def _backup(self, path: Path, version: int) -> Path:
        stamp = self._clock().astimezone(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        target = path.with_name(f"{path.stem}.schema{version}.{stamp}.bak{path.suffix}")
        copy = sqlite3.connect(target)
        try:
            self._conn.backup(copy)
        finally:
            copy.close()
        return target

    # --- writing -------------------------------------------------------------

    def _fault(self, point: str) -> None:
        if self._fault_hook is not None:
            self._fault_hook(point)

    @contextmanager
    def _write(self) -> Generator[sqlite3.Connection]:
        with self._io_lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                self._fault("begin")
                yield self._conn
                self._fault("before_commit")
                self._conn.execute("COMMIT")
            except BaseException:
                if self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
                raise
            self._fault("after_commit")

    def _now(self) -> str:
        return self._clock().astimezone(UTC).isoformat(timespec="microseconds")

    def _event_rows(self, events: Sequence[Event]) -> list[tuple[str, str]]:
        """Validate and redact before the transaction starts."""
        if not events:
            raise ValueError("every change needs at least one event (NFR-12)")
        rows: list[tuple[str, str]] = []
        for event in events:
            if not _KIND.fullmatch(event.kind):
                raise ValueError("event kind must be dotted lower_snake_case")
            payload: dict[str, str | int | bool | None] = {}
            for key, value in event.payload.items():
                if not _KEY.fullmatch(key):
                    raise ValueError(f"payload key in {event.kind!r} must be lower_snake_case")
                payload[key] = redact_value(value) if isinstance(value, str) else value
            text = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
            rows.append((event.kind, text))
        return rows

    def _insert_events(
        self,
        db: sqlite3.Connection,
        project: str,
        run: str | None,
        version: int | None,
        rows: list[tuple[str, str]],
    ) -> None:
        now = self._now()
        db.executemany(
            "INSERT INTO event (project_id, run_id, version, kind, payload_json, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            [(project, run, version, kind, text, now) for kind, text in rows],
        )

    def _upsert_tasks(
        self, db: sqlite3.Connection, run: str, tasks: Mapping[TaskId, TaskStatus]
    ) -> None:
        db.executemany(
            "INSERT INTO task (run_id, id, state, attempts_used, max_attempts, test_rewrites, "
            "blocked_reason) VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (run_id, id) DO UPDATE SET state = excluded.state, "
            "attempts_used = excluded.attempts_used, max_attempts = excluded.max_attempts, "
            "test_rewrites = excluded.test_rewrites, blocked_reason = excluded.blocked_reason",
            [
                (
                    run,
                    task_id,
                    status.state.value,
                    status.attempts_used,
                    status.max_attempts,
                    status.test_rewrites,
                    status.blocked_reason.value if status.blocked_reason else None,
                )
                for task_id, status in tasks.items()
            ],
        )

    def add_project(self, project: ProjectId, name: str, path: str) -> None:
        rows = self._event_rows([Event("project.added", {"name": name, "path": path})])
        try:
            with self._write() as db:
                db.execute(
                    "INSERT INTO project (id, name, path, created_at) VALUES (?, ?, ?, ?)",
                    (project, redact(name), redact(path), self._now()),
                )
                self._insert_events(db, project, None, None, rows)
        except sqlite3.IntegrityError:
            raise StoreError(f"project {project!r} already exists") from None

    def add_run(
        self,
        run: RunId,
        project: ProjectId,
        status: RunStatus,
        tasks: Mapping[TaskId, TaskStatus],
        events: Sequence[Event],
    ) -> StateVersion:
        rows = self._event_rows(events)
        try:
            with self._write() as db:
                db.execute(
                    "INSERT INTO run (id, project_id, state, paused_from, pause_reason, "
                    "integration_repairs, version) VALUES (?, ?, ?, ?, ?, ?, 1)",
                    (run, project, *_run_columns(status)),
                )
                self._insert_events(db, project, run, 1, rows)
                self._fault("after_events")
                self._fault("after_run")
                self._upsert_tasks(db, run, tasks)
                self._fault("after_tasks")
        except sqlite3.IntegrityError:
            raise StoreError(
                f"run {run!r} already exists, or project {project!r} does not"
            ) from None
        return StateVersion(1)

    def append(self, events: Sequence[Event], change: StateChange) -> StateVersion:
        rows = self._event_rows(events)
        with self._write() as db:
            found = db.execute(
                "SELECT project_id, version FROM run WHERE id = ?", (change.run_id,)
            ).fetchone()
            if found is None:
                raise StoreError(f"unknown run {change.run_id!r}")
            project, version = str(found[0]), int(found[1])
            if change.expected_version is not None and change.expected_version != version:
                raise StaleState(
                    f"run {change.run_id!r} is at version {version}, "
                    f"but the change was made against version {change.expected_version}"
                )
            new = version + 1
            self._insert_events(db, project, change.run_id, new, rows)
            self._fault("after_events")
            if change.run is not None:
                db.execute(
                    "UPDATE run SET state = ?, paused_from = ?, pause_reason = ?, "
                    "integration_repairs = ?, version = ? WHERE id = ?",
                    (*_run_columns(change.run), new, change.run_id),
                )
            else:
                db.execute("UPDATE run SET version = ? WHERE id = ?", (new, change.run_id))
            self._fault("after_run")
            self._upsert_tasks(db, change.run_id, change.tasks)
            self._fault("after_tasks")
        return StateVersion(new)

    # --- reading -------------------------------------------------------------

    def load_run(self, run_id: RunId) -> RunRecord:
        with self._io_lock:
            row = self._conn.execute(
                "SELECT project_id, state, paused_from, pause_reason, integration_repairs, "
                "version FROM run WHERE id = ?",
                (run_id,),
            ).fetchone()
            if row is None:
                raise StoreError(f"unknown run {run_id!r}")
            task_rows = self._conn.execute(
                "SELECT id, state, attempts_used, max_attempts, test_rewrites, blocked_reason "
                "FROM task WHERE run_id = ? ORDER BY rowid",
                (run_id,),
            ).fetchall()
        try:
            status = RunStatus(
                RunState(row[1]),
                RunState(row[2]) if row[2] else None,
                PauseReason(row[3]) if row[3] else None,
                int(row[4]),
            )
            tasks = {
                TaskId(str(t[0])): TaskStatus(
                    TaskState(t[1]),
                    int(t[2]),
                    int(t[3]),
                    int(t[4]),
                    BlockReason(t[5]) if t[5] else None,
                )
                for t in cast(list[tuple[Any, ...]], task_rows)
            }
        except ValueError:
            raise StoreError(
                f"run {run_id!r} has a stored state that breaks domain rules"
            ) from None
        return RunRecord(run_id, ProjectId(str(row[0])), status, tasks, StateVersion(int(row[5])))

    def events(self, run_id: RunId) -> list[StoredEvent]:
        with self._io_lock:
            rows = self._conn.execute(
                "SELECT seq, run_id, version, kind, payload_json, created_at FROM event "
                "WHERE run_id = ? ORDER BY seq",
                (run_id,),
            ).fetchall()
        return [
            StoredEvent(
                int(r[0]),
                RunId(str(r[1])) if r[1] is not None else None,
                int(r[2]) if r[2] is not None else None,
                str(r[3]),
                cast(dict[str, Any], json.loads(str(r[4]))),
                str(r[5]),
            )
            for r in cast(list[tuple[Any, ...]], rows)
        ]

    def load_events(self, run_id: RunId) -> list[Event]:
        """Return domain `Event` records for `run_id` in sequence order."""
        return [Event(kind=e.kind, payload=e.payload) for e in self.events(run_id)]

    def list_projects(self) -> list[ProjectSummary]:
        """Return all registered projects ordered by creation."""
        with self._io_lock:
            rows = self._conn.execute(
                "SELECT id, name, path FROM project ORDER BY rowid DESC"
            ).fetchall()
        return [
            ProjectSummary(ProjectId(str(r[0])), str(r[1]), str(r[2]))
            for r in cast(list[tuple[Any, ...]], rows)
        ]

    def project_settings(self, project_id: ProjectId) -> dict[str, str]:
        """The project's stored settings (B3); empty when none were chosen."""
        with self._io_lock:
            rows = self._conn.execute(
                "SELECT key, value FROM project_setting WHERE project_id = ?", (project_id,)
            ).fetchall()
        return {str(r[0]): str(r[1]) for r in cast(list[tuple[Any, ...]], rows)}

    def set_project_settings(self, project_id: ProjectId, values: Mapping[str, str]) -> None:
        """Replace the given settings and record the change as an event (B3)."""
        ev_rows = self._event_rows([Event("project.settings", dict(values))])
        with self._write() as db:
            if db.execute("SELECT 1 FROM project WHERE id = ?", (project_id,)).fetchone() is None:
                raise StoreError(f"unknown project {project_id!r}")
            for key, value in values.items():
                db.execute(
                    "INSERT INTO project_setting (project_id, key, value) VALUES (?, ?, ?) "
                    "ON CONFLICT (project_id, key) DO UPDATE SET value = excluded.value",
                    (project_id, key, value),
                )
            self._insert_events(db, project_id, None, None, ev_rows)

    def update_project_path(self, project_id: ProjectId, new_path: str) -> ProjectSummary:
        """Update a project's stored directory path and record a redacted event."""
        clean_path = redact(new_path)
        ev_rows = self._event_rows([Event("project.relocated", {"path": new_path})])
        with self._write() as db:
            row = db.execute("SELECT name FROM project WHERE id = ?", (project_id,)).fetchone()
            if row is None:
                raise StoreError(f"unknown project {project_id!r}")
            db.execute("UPDATE project SET path = ? WHERE id = ?", (clean_path, project_id))
            self._insert_events(db, project_id, None, None, ev_rows)
            name = str(row[0])
        return ProjectSummary(project_id, name, clean_path)

    def _forget_preview_on(self, db: sqlite3.Connection, project_id: ProjectId) -> ForgetPreview:
        row = db.execute(
            "SELECT name, path FROM project WHERE id = ?",
            (project_id,),
        ).fetchone()
        if row is None:
            raise StoreError(f"unknown project {project_id!r}")
        runs = int(
            db.execute("SELECT COUNT(*) FROM run WHERE project_id = ?", (project_id,)).fetchone()[0]
        )
        tasks = int(
            db.execute(
                "SELECT COUNT(*) FROM task WHERE run_id IN "
                "(SELECT id FROM run WHERE project_id = ?)",
                (project_id,),
            ).fetchone()[0]
        )
        events = int(
            db.execute("SELECT COUNT(*) FROM event WHERE project_id = ?", (project_id,)).fetchone()[
                0
            ]
        )
        approvals = int(
            db.execute(
                "SELECT COUNT(*) FROM approval WHERE run_id IN "
                "(SELECT id FROM run WHERE project_id = ?)",
                (project_id,),
            ).fetchone()[0]
        )
        return ForgetPreview(
            project_id=project_id,
            name=str(row[0]),
            path=str(row[1]),
            runs=runs,
            tasks=tasks,
            events=events,
            approvals=approvals,
        )

    def forget_project_preview(self, project_id: ProjectId) -> ForgetPreview:
        """Return counts of ARK database records that `forget_project` will remove (FR-33)."""
        with self._io_lock:
            return self._forget_preview_on(self._conn, project_id)

    def forget_project(self, project_id: ProjectId) -> ForgetPreview:
        """Delete ARK's records for `project_id` only; never touches disk (FR-33, SEC-22)."""
        with self._write() as db:
            preview = self._forget_preview_on(db, project_id)
            db.execute("INSERT INTO forget_token (project_id) VALUES (?)", (project_id,))
            db.execute(
                "DELETE FROM approval WHERE run_id IN (SELECT id FROM run WHERE project_id = ?)",
                (project_id,),
            )
            db.execute(
                "DELETE FROM task WHERE run_id IN (SELECT id FROM run WHERE project_id = ?)",
                (project_id,),
            )
            db.execute("DELETE FROM event WHERE project_id = ?", (project_id,))
            db.execute("DELETE FROM run WHERE project_id = ?", (project_id,))
            db.execute("DELETE FROM project_setting WHERE project_id = ?", (project_id,))
            db.execute("DELETE FROM project WHERE id = ?", (project_id,))
            db.execute("DELETE FROM forget_token WHERE project_id = ?", (project_id,))
            return preview

    def list_runs(self, project_id: ProjectId) -> list[RunRecord]:
        """Return all runs for `project_id`, newest first."""
        with self._io_lock:
            rows = self._conn.execute(
                "SELECT id FROM run WHERE project_id = ? ORDER BY rowid DESC",
                (project_id,),
            ).fetchall()
            return [self.load_run(RunId(str(r[0]))) for r in cast(list[tuple[Any, ...]], rows)]

    def add_approval(
        self,
        approval_id: ApprovalId,
        run_id: RunId,
        kind: ApprovalKind,
        title: str,
        rendered_text: str,
        content_hash: ApprovalHash,
    ) -> None:
        """Store a pending approval request with redacted display text (SEC-11)."""
        clean_title = redact(title)
        clean_text = redact(rendered_text)
        try:
            with self._write():
                self._conn.execute(
                    "INSERT INTO approval "
                    "(id, run_id, kind, title, rendered_text, content_hash, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        approval_id,
                        run_id,
                        kind.value,
                        clean_title,
                        clean_text,
                        content_hash,
                        self._now(),
                    ),
                )
        except sqlite3.IntegrityError as exc:
            raise StoreError(f"cannot add approval {approval_id!r} for run {run_id!r}") from exc

    def list_approvals(self, run_id: RunId) -> list[ApprovalRecord]:
        """Return all approval requests for `run_id` in creation order."""
        with self._io_lock:
            rows = self._conn.execute(
                "SELECT id, run_id, kind, title, rendered_text, content_hash, decision, note "
                "FROM approval WHERE run_id = ? ORDER BY rowid",
                (run_id,),
            ).fetchall()
        return [
            ApprovalRecord(
                approval_id=ApprovalId(str(r[0])),
                run_id=RunId(str(r[1])),
                kind=ApprovalKind(str(r[2])),
                title=str(r[3]),
                rendered_text=str(r[4]),
                content_hash=ApprovalHash(str(r[5])),
                decision=Decision(str(r[6])) if r[6] is not None else None,
                note=str(r[7]),
            )
            for r in cast(list[tuple[Any, ...]], rows)
        ]

    def decide_approval(
        self,
        approval_id: ApprovalId,
        presented_hash: str,
        decision: Decision,
        *,
        run_id: RunId | None = None,
        expected_version: StateVersion | None = None,
        note: str = "",
    ) -> ApprovalRecord:
        """Record an approval decision, refusing stale hashes and cross-run IDOR."""
        with self._io_lock:
            row = self._conn.execute(
                "SELECT run_id, kind, title, rendered_text, content_hash, decision "
                "FROM approval WHERE id = ?",
                (approval_id,),
            ).fetchone()
            if row is None:
                raise StoreError(f"unknown approval {approval_id!r}")
            actual_run_id = RunId(str(row[0]))
            if run_id is not None and actual_run_id != run_id:
                raise ValueError(f"approval {approval_id!r} does not belong to run {run_id!r}")
            if row[5] is not None:
                raise StaleState(f"approval {approval_id!r} was already decided")
            kind = ApprovalKind(str(row[1]))
            expected_hash = ApprovalHash(str(row[4]))
            decided = decide_domain_approval(
                ApprovalRequest(kind=kind, content_hash=expected_hash),
                presented_hash,
                decision,
            )
            clean_note = redact(note)
            with self._write() as db:
                cur = db.execute(
                    "UPDATE approval SET decision = ?, note = ?, decided_at = ? "
                    "WHERE id = ? AND decision IS NULL",
                    (decided.decision.value, clean_note, self._now(), approval_id),
                )
                if cur.rowcount != 1:
                    raise StaleState(f"approval {approval_id!r} was already decided")
                if expected_version is not None:
                    ev_rows = self._event_rows(
                        [
                            Event(
                                "approval.decided",
                                {
                                    "approval_id": approval_id,
                                    "decision": decided.decision.value,
                                    "content_hash": expected_hash,
                                },
                            )
                        ]
                    )
                    r_row = db.execute(
                        "SELECT project_id, version FROM run WHERE id = ?",
                        (actual_run_id,),
                    ).fetchone()
                    if r_row is None:
                        raise StoreError(f"unknown run {actual_run_id!r}")
                    cur_ver = int(r_row[1])
                    if cur_ver != expected_version:
                        raise StaleState(
                            f"run {actual_run_id!r} is at version {cur_ver}, "
                            f"expected {expected_version}"
                        )
                    new_ver = cur_ver + 1
                    now = self._now()
                    for ev_kind, payload_json in ev_rows:
                        db.execute(
                            "INSERT INTO event "
                            "(project_id, run_id, version, kind, payload_json, created_at) "
                            "VALUES (?, ?, ?, ?, ?, ?)",
                            (str(r_row[0]), actual_run_id, new_ver, ev_kind, payload_json, now),
                        )
                    db.execute("UPDATE run SET version = ? WHERE id = ?", (new_ver, actual_run_id))
            return ApprovalRecord(
                approval_id=approval_id,
                run_id=actual_run_id,
                kind=kind,
                title=str(row[2]),
                rendered_text=str(row[3]),
                content_hash=expected_hash,
                decision=decided.decision,
                note=clean_note,
            )

    def check_integrity(self) -> list[str]:
        """Problems found, or an empty list. Used by tests now and by `doctor` later."""
        problems: list[str] = []
        result = str(self._conn.execute("PRAGMA integrity_check").fetchone()[0])
        if result != "ok":
            problems.append(f"sqlite integrity_check: {result}")
        for row in self._conn.execute("PRAGMA foreign_key_check").fetchall():
            problems.append(f"foreign key broken in table {row[0]}")
        # Each append adds exactly one version, so a run at version N has events for
        # every version 1..N: none missing, none ahead of the state (S1.2 review).
        mismatched = self._conn.execute(
            "SELECT r.id, r.version, MIN(e.version), MAX(e.version), COUNT(DISTINCT e.version) "
            "FROM run r LEFT JOIN event e ON e.run_id = r.id GROUP BY r.id "
            "HAVING MAX(e.version) IS NULL OR MIN(e.version) != 1 "
            "OR MAX(e.version) != r.version OR COUNT(DISTINCT e.version) != r.version"
        ).fetchall()
        for run_id, version, first, latest, distinct in mismatched:
            problems.append(
                f"run {run_id}: state at version {version}, events cover {first}..{latest} "
                f"with {distinct} distinct versions"
            )
        return problems


def _run_columns(status: RunStatus) -> tuple[str, str | None, str | None, int]:
    return (
        status.state.value,
        status.paused_from.value if status.paused_from else None,
        status.pause_reason.value if status.pause_reason else None,
        status.integration_repairs,
    )
