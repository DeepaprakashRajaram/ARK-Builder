"""What ARK's runs cost by stage, and how much the prompt cache served (B8).

Reads every results folder under `.ark/s45` (or the folders given) and prints,
per stage: sessions, points, prompt tokens, the share the cache served, and
sessions that reached their cap. Then the cost of built tasks by route, the
samples ARK's estimates learn from. Reads the stores only; runs nothing.

    uv run python tools/usage_report.py [results folder ...]
"""

from __future__ import annotations

import sys
from pathlib import Path

from ark.adapters.store.sqlite import SqliteStore
from ark.domain.usage_stats import POINT, by_stage, estimate, sessions, task_costs
from ark.domain.values import Event

ROOT = Path(__file__).resolve().parents[1]


def run_events(folder: Path) -> list[Event]:
    store = SqliteStore.open(folder / "ark.db")
    out: list[Event] = []
    for project in store.list_projects():
        for run in store.list_runs(project.project_id):
            out += store.load_events(run.run_id)
    return out


def main(argv: list[str]) -> int:
    folders = [Path(a) for a in argv] or sorted((ROOT / ".ark" / "s45").glob("*/"))
    every: list[Event] = []
    samples: list[tuple[str, int]] = []
    for folder in folders:
        if not (folder / "ark.db").is_file():
            continue
        events = run_events(folder)
        every += events
        samples += list(task_costs(events).values())
    print(f"{len(folders)} results folders\n")
    print(f"{'stage':<12}{'sessions':>9}{'points':>9}{'prompt tok':>12}{'cached':>8}{'capped':>8}")
    for s in by_stage(sessions(every)):
        print(
            f"{s.stage:<12}{s.sessions:>9}{s.micropoints / POINT:>9.1f}"
            f"{s.prompt_tokens:>12}{s.cache_ratio:>8.0%}{s.capped:>8}"
        )
    print(f"\nBuilt tasks (tests + build) by route, {len(samples)} samples:")
    for route in sorted({r for r, _ in samples}):
        points = sorted(p / POINT for r, p in samples if r == route)
        print(f"  {route:<8} n={len(points):<3} median {points[len(points) // 2]:.1f}")
    print(
        "\nA 3-task plan (light, worker, lead) would be:",
        estimate(["light", "worker", "lead"], samples).text(),
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
