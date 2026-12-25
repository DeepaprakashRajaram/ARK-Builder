"""Project settings the user picks on the dashboard (B3, ADR-027).

The model for each role, the number of parallel workers, and the points
limits for the run, each task, and intake with research. They are kept
in the store per project and read again before every step, so a change takes
effect at the next session. Parallel workers arrive with B8; the count is
stored now.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

#: Models ARK can start through the Claude Agent SDK on a subscription.
KNOWN_MODELS: tuple[str, ...] = (
    "claude-opus-5-5",
    "claude-sonnet-5-5",
    "claude-haiku-5-5",
    "claude-opus-5",
    "claude-sonnet-5",
)
DEFAULT_WORKERS = 2
WORKER_CHOICES: tuple[int, ...] = (2, 3)  # 2 by default, a 3rd optional (ADR-027)

#: Points limits (100 points are one US dollar of usage at API prices).
DEFAULT_RUN_LIMIT = 800
DEFAULT_TASK_LIMIT = 150
DEFAULT_INTAKE_LIMIT = 500
#: (key, label, default, lowest, highest) for each limit the user can set.
LIMIT_KEYS: tuple[tuple[str, str, int, int, int], ...] = (
    ("run_limit", "Run limit (points)", DEFAULT_RUN_LIMIT, 50, 20_000),
    ("task_limit", "Per-task limit (points)", DEFAULT_TASK_LIMIT, 10, 5_000),
    ("intake_limit", "Intake and research limit (points)", DEFAULT_INTAKE_LIMIT, 20, 5_000),
)

ROLE_KEYS: tuple[tuple[str, str], ...] = (
    ("lead", "Orchestrator (lead)"),
    ("worker", "Workers"),
    ("light_worker", "Light worker (small text jobs)"),
)


@dataclass(frozen=True)
class ProjectSettings:
    lead: str = "claude-sonnet-5-5"
    worker: str = "claude-sonnet-5-5"
    light_worker: str = "claude-haiku-5-5"
    workers: int = DEFAULT_WORKERS
    run_limit: int = DEFAULT_RUN_LIMIT
    task_limit: int = DEFAULT_TASK_LIMIT
    intake_limit: int = DEFAULT_INTAKE_LIMIT

    def values(self) -> dict[str, str]:
        return {
            "lead": self.lead,
            "worker": self.worker,
            "light_worker": self.light_worker,
            "workers": str(self.workers),
            "run_limit": str(self.run_limit),
            "task_limit": str(self.task_limit),
            "intake_limit": str(self.intake_limit),
        }


def _build(models: Mapping[str, str], workers: int, limits: Mapping[str, int]) -> ProjectSettings:
    return ProjectSettings(
        lead=models["lead"],
        worker=models["worker"],
        light_worker=models["light_worker"],
        workers=workers,
        run_limit=limits["run_limit"],
        task_limit=limits["task_limit"],
        intake_limit=limits["intake_limit"],
    )


def settings_from(stored: Mapping[str, str]) -> ProjectSettings:
    """The settings as stored; anything missing or no longer known falls back to the default.

    Values were checked when written, so a fallback only happens when a model
    leaves `KNOWN_MODELS` after an upgrade.
    """
    default = ProjectSettings()
    models = {
        key: stored[key] if stored.get(key) in KNOWN_MODELS else getattr(default, key)
        for key, _ in ROLE_KEYS
    }
    raw_workers = stored.get("workers", "")
    workers = int(raw_workers) if raw_workers.isdigit() else default.workers
    if workers not in WORKER_CHOICES:
        workers = default.workers
    limits: dict[str, int] = {}
    for key, _, fallback, low, high in LIMIT_KEYS:
        raw = stored.get(key, "")
        limits[key] = int(raw) if raw.isdigit() and low <= int(raw) <= high else fallback
    return _build(models, workers, limits)


def check_settings(values: Mapping[str, str]) -> tuple[ProjectSettings | None, tuple[str, ...]]:
    """The user's choice, or the problems with it.

    The models and the worker count are required. A limit left out keeps its
    default; one given must be a whole number in its range.
    """
    problems: list[str] = []
    models: dict[str, str] = {}
    for key, label in ROLE_KEYS:
        value = values.get(key, "").strip()
        if value not in KNOWN_MODELS:
            problems.append(f"{label}: choose one of {', '.join(KNOWN_MODELS)}")
        models[key] = value
    raw_workers = values.get("workers", "").strip()
    if not raw_workers.isdigit() or int(raw_workers) not in WORKER_CHOICES:
        problems.append(f"Workers: choose {' or '.join(str(n) for n in WORKER_CHOICES)}")
    limits: dict[str, int] = {}
    for key, label, fallback, low, high in LIMIT_KEYS:
        raw = values.get(key, "").strip().replace(",", "")
        if not raw:
            limits[key] = fallback
        elif raw.isdigit() and low <= int(raw) <= high:
            limits[key] = int(raw)
        else:
            problems.append(f"{label}: a whole number from {low} to {high}")
    if problems:
        return None, tuple(problems)
    return _build(models, int(raw_workers), limits), ()


__all__ = [
    "DEFAULT_INTAKE_LIMIT",
    "DEFAULT_RUN_LIMIT",
    "DEFAULT_TASK_LIMIT",
    "DEFAULT_WORKERS",
    "KNOWN_MODELS",
    "LIMIT_KEYS",
    "ROLE_KEYS",
    "WORKER_CHOICES",
    "ProjectSettings",
    "check_settings",
    "settings_from",
]
