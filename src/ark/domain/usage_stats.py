"""What sessions cost and how much of their prompts the cache served (B8). Pure functions.

Every session's usage is already recorded (`session.finished`, `session.capped`,
`session.charged_full_cap`): points, prompt tokens and the prompt tokens read
from the cache. This module adds them up by stage, and turns past tasks into
cost samples, so ARK can estimate a new plan from what earlier ones cost.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from .values import Event

USAGE_KINDS = ("session.finished", "session.capped", "session.charged_full_cap")
POINT = 1_000_000

#: Session task ids by stage: `spec-1`, `tests-t3-2`, `T3`, `integration-1`, ...
_STAGES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("intake", re.compile(r"^(intake|scope|questions)")),
    ("research", re.compile(r"^research")),
    ("spec", re.compile(r"^spec-")),
    ("design", re.compile(r"^(design|critique)-")),
    ("plan", re.compile(r"^plan-")),
    ("tests", re.compile(r"^tests-")),
    ("security", re.compile(r"^security-")),
    ("integration", re.compile(r"^integration-")),
    ("build", re.compile(r"^T\d+")),
)


def stage_of(task_id: str) -> str:
    return next((name for name, pattern in _STAGES if pattern.match(task_id)), "other")


@dataclass(frozen=True)
class SessionUsage:
    task_id: str
    micropoints: int
    prompt_tokens: int
    cached_tokens: int
    capped: bool


@dataclass(frozen=True)
class StageUsage:
    stage: str
    sessions: int
    micropoints: int
    prompt_tokens: int
    cached_tokens: int
    capped: int

    @property
    def cache_ratio(self) -> float:
        """The share of prompt tokens the cache served (0 to 1)."""
        return self.cached_tokens / self.prompt_tokens if self.prompt_tokens else 0.0


def _int(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def sessions(events: Iterable[Event]) -> list[SessionUsage]:
    return [
        SessionUsage(
            str(e.payload.get("task_id") or ""),
            _int(e.payload.get("micropoints")),
            _int(e.payload.get("input_tokens")),
            _int(e.payload.get("cached_tokens")),
            e.kind != "session.finished",
        )
        for e in events
        if e.kind in USAGE_KINDS
    ]


def by_stage(records: Iterable[SessionUsage]) -> list[StageUsage]:
    """Totals per stage, in the stages' order, then "all"."""
    groups: dict[str, list[SessionUsage]] = {}
    for r in records:
        groups.setdefault(stage_of(r.task_id), []).append(r)
    order = [name for name, _ in _STAGES] + ["other"]

    def total(stage: str, rows: Sequence[SessionUsage]) -> StageUsage:
        return StageUsage(
            stage,
            len(rows),
            sum(r.micropoints for r in rows),
            sum(r.prompt_tokens for r in rows),
            sum(r.cached_tokens for r in rows),
            sum(1 for r in rows if r.capped),
        )

    out = [total(s, groups[s]) for s in order if s in groups]
    out.append(total("all", [r for rows in groups.values() for r in rows]))
    return out


def task_costs(events: Sequence[Event]) -> dict[str, tuple[str, int]]:
    """Each built task's route and points: its build sessions plus its test sessions."""
    routes = {
        str(e.payload.get("task_id")): str(e.payload.get("route") or "")
        for e in events
        if e.kind == "task.routed"
    }
    spent: dict[str, int] = {}
    for r in sessions(events):
        stage = stage_of(r.task_id)
        if stage == "build":
            tid = r.task_id
        elif stage == "tests":
            match = re.match(r"^tests-(t\d+)-", r.task_id)
            tid = match.group(1).upper() if match else ""
        else:
            continue
        spent[tid] = spent.get(tid, 0) + r.micropoints
    done = {str(e.payload.get("task_id")) for e in events if e.kind == "task.done"}
    return {t: (routes[t], p) for t, p in spent.items() if t in done and t in routes}


@dataclass(frozen=True)
class Estimate:
    low_micropoints: int  # the median of similar past tasks, summed
    high_micropoints: int  # the 80th percentile, summed
    samples: int  # past tasks the estimate is built on
    calibrated: bool  # False: too few samples, the defaults were used

    def text(self) -> str:
        low, high = round(self.low_micropoints / POINT), round(self.high_micropoints / POINT)
        basis = (
            f"from {self.samples} built tasks"
            if self.calibrated
            else "ARK's defaults; fewer than 5 built tasks to learn from"
        )
        return f"about {low} to {high} points ({basis})"


#: Before ARK has history: per route, points for one task's tests and build together.
DEFAULT_TASK_POINTS: Mapping[str, tuple[int, int]] = {
    "light": (12, 25),
    "worker": (20, 40),
    "lead": (35, 70),
}
MIN_SAMPLES = 5


def _quantile(values: Sequence[int], q: float) -> int:
    """The `q` quantile, interpolating between the two nearest samples."""
    ordered = sorted(values)
    at = (len(ordered) - 1) * q
    below = int(at)
    above = min(below + 1, len(ordered) - 1)
    return round(ordered[below] + (ordered[above] - ordered[below]) * (at - below))


def estimate(routes: Sequence[str], history: Sequence[tuple[str, int]]) -> Estimate:
    """What building tasks with these routes should cost, from past (route, points) samples.

    Each route uses its own samples when it has at least MIN_SAMPLES; otherwise all
    samples together; and with fewer than MIN_SAMPLES in all, ARK's defaults.
    """
    by_route: dict[str, list[int]] = {}
    for route, points in history:
        by_route.setdefault(route, []).append(points)
    every = [p for _, p in history]
    calibrated = len(every) >= MIN_SAMPLES
    low = high = 0
    for route in routes:
        own = by_route.get(route, [])
        pool = own if len(own) >= MIN_SAMPLES else every
        if calibrated:
            low += _quantile(pool, 0.5)
            high += _quantile(pool, 0.8)
        else:
            d_low, d_high = DEFAULT_TASK_POINTS.get(route, DEFAULT_TASK_POINTS["worker"])
            low += d_low * POINT
            high += d_high * POINT
    return Estimate(low, max(low, high), len(every), calibrated)


__all__ = [
    "DEFAULT_TASK_POINTS",
    "MIN_SAMPLES",
    "USAGE_KINDS",
    "Estimate",
    "SessionUsage",
    "StageUsage",
    "by_stage",
    "estimate",
    "sessions",
    "stage_of",
    "task_costs",
]
