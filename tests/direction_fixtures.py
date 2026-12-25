"""A valid spec and design submission for the S4.3 tests."""

from __future__ import annotations

import copy
from typing import Any

from tests.research_fixtures import LINKS


def spec_submission(**changes: Any) -> dict[str, Any]:
    spec: dict[str, Any] = {
        "goals": ["Track books I read."],
        "criteria": [
            {
                "id": "C1",
                "text": "`books add T A` stores a book and exits 0.",
                "check": "test",
                "source": "brief",
            },
            {
                "id": "C2",
                "text": "`books list` prints one line per book.",
                "check": "test",
                "source": "brief",
            },
            {
                "id": "C3",
                "text": "The help text reads well.",
                "check": "manual",
                "manual_reason": "taste",
                "source": "answer",
            },
        ],
        "assumptions": ["One user."],
        "out_of_scope": ["Sync."],
    }
    out = copy.deepcopy(spec)
    out.update(changes)
    return out


def design_submission(**changes: Any) -> dict[str, Any]:
    design: dict[str, Any] = {
        "drivers": ["A few hundred books, one user (C1, C2)."],
        "options": [
            {
                "name": "JSON file",
                "summary": "One process, a JSON file.",
                "simplest": True,
                "unmet": [],
                "fit_notes": "fits",
                "simplicity": "one module pair",
                "testability": "plain files",
                "dependency_risk": "standard library only",
                "cost_of_change": "easy to move to SQLite",
            },
            {
                "name": "SQLite",
                "summary": "The sqlite3 module.",
                "simplest": False,
                "unmet": [],
                "fit_notes": "fits",
                "simplicity": "a schema to keep",
                "testability": "temp databases",
                "dependency_risk": "standard library",
                "cost_of_change": "migrations",
                "packages": [{"name": "click", "version": "8.1", "source": LINKS[0]}],
            },
        ],
        "rejected": [{"name": "A server", "why": "one user", "source": LINKS[1]}],
        "recommendation": {"option": "JSON file", "why": "simplest", "would_change": "many users"},
        "language": "python",
        "modules": [
            {"name": "cli", "package": "books.cli", "owns": "Arguments.", "may_import": ["core"]},
            {"name": "core", "package": "books.core", "owns": "Storage.", "may_import": []},
        ],
        "interfaces": ["books.core.add(title: str, author: str) -> None"],
        "data_and_errors": "A JSON list; errors exit 2.",
        "diagrams": ["flowchart TD\n  cli --> core", "sequenceDiagram\n  cli->>core: add"],
        "decisions": [
            {
                "title": "Store as JSON",
                "context": "c",
                "decision": "d",
                "alternatives": "a",
                "consequences": "q",
            }
        ],
    }
    out = copy.deepcopy(design)
    out.update(changes)
    return out
