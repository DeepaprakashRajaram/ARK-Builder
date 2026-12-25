"""Numbered, forward-only schema changes (ARCHITECTURE §9).

Only the tables in use are created now. Attempts, model calls, check results,
approvals and skills are added by the sessions that use them, as new entries
here, rather than guessed in advance.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass


@dataclass(frozen=True)
class Migration:
    number: int
    name: str
    sql: str

    def statements(self) -> list[str]:
        """Split into whole statements, keeping trigger bodies (which contain ';') intact."""
        statements: list[str] = []
        buffer = ""
        for piece in self.sql.split(";"):
            buffer += piece + ";"
            if sqlite3.complete_statement(buffer):
                if buffer.strip(" \n\t;"):
                    statements.append(buffer.strip())
                buffer = ""
        if buffer.strip(" \n\t;"):
            raise ValueError(f"migration {self.number} ends with an incomplete statement")
        return statements


SCHEMA_V1 = """
CREATE TABLE project (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    path        TEXT NOT NULL,
    created_at  TEXT NOT NULL
);

CREATE TABLE run (
    id                   TEXT PRIMARY KEY,
    project_id           TEXT NOT NULL REFERENCES project(id),
    state                TEXT NOT NULL,
    paused_from          TEXT,
    pause_reason         TEXT,
    integration_repairs  INTEGER NOT NULL DEFAULT 0,
    version              INTEGER NOT NULL CHECK (version >= 1)
);

CREATE TABLE task (
    run_id          TEXT NOT NULL REFERENCES run(id),
    id              TEXT NOT NULL,
    state           TEXT NOT NULL,
    attempts_used   INTEGER NOT NULL,
    max_attempts    INTEGER NOT NULL,
    test_rewrites   INTEGER NOT NULL,
    blocked_reason  TEXT,
    PRIMARY KEY (run_id, id)
);

-- Append-only audit trail. Each run event carries the run version it produced,
-- so an event without its state, or the reverse, can be found mechanically.
CREATE TABLE event (
    seq           INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id    TEXT NOT NULL REFERENCES project(id),
    run_id        TEXT REFERENCES run(id),
    version       INTEGER,
    kind          TEXT NOT NULL,
    payload_json  TEXT NOT NULL,
    created_at    TEXT NOT NULL
);

CREATE INDEX event_by_run ON event (run_id, seq);

CREATE TRIGGER event_no_update BEFORE UPDATE ON event
BEGIN SELECT RAISE(ABORT, 'event is append-only'); END;

CREATE TRIGGER event_no_delete BEFORE DELETE ON event
BEGIN SELECT RAISE(ABORT, 'event is append-only'); END
"""

SCHEMA_V2 = """
CREATE TABLE approval (
    id             TEXT PRIMARY KEY,
    run_id         TEXT NOT NULL REFERENCES run(id),
    kind           TEXT NOT NULL,
    title          TEXT NOT NULL,
    rendered_text  TEXT NOT NULL,
    content_hash   TEXT NOT NULL,
    decision       TEXT,
    note           TEXT NOT NULL DEFAULT '',
    created_at     TEXT NOT NULL,
    decided_at     TEXT
);

CREATE INDEX approval_by_run ON approval (run_id, created_at)
"""

SCHEMA_V3 = """
CREATE TABLE forget_token (
    project_id TEXT PRIMARY KEY
);

DROP TRIGGER event_no_delete;

CREATE TRIGGER event_no_delete BEFORE DELETE ON event
WHEN NOT EXISTS (SELECT 1 FROM forget_token WHERE project_id = OLD.project_id)
BEGIN SELECT RAISE(ABORT, 'event is append-only'); END
"""

SCHEMA_V4 = """
CREATE TABLE project_setting (
    project_id TEXT NOT NULL REFERENCES project(id),
    key        TEXT NOT NULL,
    value      TEXT NOT NULL,
    PRIMARY KEY (project_id, key)
)
"""

MIGRATIONS: tuple[Migration, ...] = (
    Migration(1, "initial schema", SCHEMA_V1),
    Migration(2, "approvals", SCHEMA_V2),
    Migration(3, "scoped forget project", SCHEMA_V3),
    Migration(4, "project settings (B3: models per role, worker count)", SCHEMA_V4),
)
