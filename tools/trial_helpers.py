"""Helpers for ARK's trial tools: one small model call that answers through a checked tool.

Used by the design-trial judge and the simulated user. These calls run on the
user's Claude plan like ARK's own sessions (no API key), with no sandbox and
no tools but the one submit tool.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from ark.agent.direction import Submissions, build_checked_submit
from ark.cli.bootstrap import session_runner
from ark.domain.values import Role, SessionSpec

POINT = 1_000_000
HAIKU = "claude-haiku-5-5"


def section(text: str, heading: str) -> str:
    """The body of `## heading` in a fixture file, or "" if there is none."""
    parts = re.split(r"^## ", text, flags=re.M)
    for part in parts[1:]:
        title, _, body = part.partition("\n")
        if title.strip().lower().startswith(heading.lower()):
            return body.strip()
    return ""


def without_section(text: str, heading: str) -> str:
    """`text` with the `## heading` section removed (so ARK never sees it)."""
    parts = re.split(r"(?=^## )", text, flags=re.M)
    return "".join(p for p in parts if not p.lower().startswith(f"## {heading.lower()}"))


def ask(
    work_root: Path,
    *,
    prompt: str,
    tool: str,
    schema: Mapping[str, Any],
    check: Callable[[Mapping[str, Any]], Sequence[str]],
    model: str = HAIKU,
    cap_points: int = 3,
    turns: int = 4,
) -> tuple[Mapping[str, Any] | None, float]:
    """Run one session that must answer with `tool`; returns the answer and the points used."""
    record = Submissions()
    submit = build_checked_submit(tool, "Send your answer. ARK checks it.", schema, check, record)
    runner = session_runner(work_root, (submit,))
    spec = SessionSpec(
        model=model,
        role=Role.LIGHT_WORKER,
        prompt=prompt,
        tools=(tool,),
        max_turns=turns,
        point_cap_micropoints=cap_points * POINT,
    )
    result = runner.run(spec, lambda _event: None)
    usage = getattr(result, "usage", None)
    points = round(int(getattr(usage, "micropoints", 0) or 0) / POINT, 2)
    return record.accepted, points
