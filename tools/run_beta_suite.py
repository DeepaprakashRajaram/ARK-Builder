"""B12: the beta suite: one brief per kind, built by ARK and graded the same way for every tool.

  uv run python tools/run_beta_suite.py --list
  uv run python tools/run_beta_suite.py --next            # ARK builds the next brief
  uv run python tools/run_beta_suite.py --grade ID DIR --tool plain --points N
  uv run python tools/run_beta_suite.py --report

The briefs and their graders are in `benchmark/beta/suite.toml`.
- `--next` runs one brief at a time with `tools/run_build_trial.py`, so each live
  session stays within its points cap (300 for the beta runs). It resumes a
  brief whose run paused (the plan's usage reserve), not starting another.
- A brief graded `hidden:<brief>` is then graded by that brief's hidden tests in a
  throwaway sandbox (`tools/verify_benchmark.py --grade`).
- `--grade` records another tool's project the same way. For the plain Claude
  Code comparison, the user runs Claude Code on the brief in an empty folder
  of their own and reads its usage, since ARK never signs in for them.

Results are in `.ark/beta/results.json`; `--report` prints the comparison.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import cast

REPO = Path(__file__).resolve().parents[1]
SUITE = REPO / "benchmark" / "beta" / "suite.toml"
RESULTS = REPO / ".ark" / "beta" / "results.json"
FINISHED = ("completed", "incomplete", "cancelled")


@dataclass(frozen=True)
class Brief:
    id: str
    kind: str
    language: str
    brief: str
    grader: str

    @property
    def hidden(self) -> str:
        """The benchmark brief whose hidden tests grade it; "" for acceptance-only."""
        return self.grader.removeprefix("hidden:") if self.grader.startswith("hidden:") else ""


def load_suite(path: Path = SUITE) -> list[Brief]:
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    out: list[Brief] = []
    for item in cast("list[dict[str, str]]", raw.get("briefs", [])):
        brief = Brief(item["id"], item["kind"], item["language"], item["brief"], item["grader"])
        if brief.grader != "acceptance" and not brief.hidden:
            raise ValueError(f"{brief.id}: grader must be 'acceptance' or 'hidden:<brief>'")
        out.append(brief)
    if len({b.id for b in out}) != len(out):
        raise ValueError("brief ids must be unique")
    return out


Results = dict[str, dict[str, dict[str, object]]]


def load_results(path: Path = RESULTS) -> Results:
    return cast("Results", json.loads(path.read_text(encoding="utf-8"))) if path.is_file() else {}


def save_results(results: Results, path: Path = RESULTS) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8", newline="\n")


def next_brief(
    suite: list[Brief], results: Mapping[str, Mapping[str, Mapping[str, object]]]
) -> Brief | None:
    """A brief whose ARK run is unfinished first (to resume it), else the first not run."""
    for brief in suite:
        ark = results.get(brief.id, {}).get("ark")
        if ark is not None and ark.get("state") not in FINISHED:
            return brief
    return next((b for b in suite if "ark" not in results.get(b.id, {})), None)


def project_name(brief: Brief) -> str:
    """The project name ARK is given: the brief id without its `b1-` style prefix."""
    return re.sub(r"^[a-z]\d+-", "", brief.id)


def parse_grade(output: str) -> dict[str, object]:
    """The grader's JSON report, from the last `{...}` block it printed."""
    start = output.rfind("\n{")
    text = output[start + 1 :] if start != -1 else output[output.find("{") :]
    report = cast("dict[str, object]", json.loads(text[: text.rfind("}") + 1]))
    return {k: report.get(k) for k in ("ok", "total", "passed", "failed")}


def grade(brief: Brief, project: Path) -> dict[str, object]:
    """The brief's hidden tests against `project`, in a throwaway sandbox."""
    if not brief.hidden:
        return {}
    res = subprocess.run(
        [sys.executable, str(REPO / "tools" / "verify_benchmark.py"), "--grade", brief.hidden,
         str(project)],
        capture_output=True, text=True, encoding="utf-8", timeout=1800, check=False,
    )  # fmt: skip
    try:
        return parse_grade(res.stdout)
    except (ValueError, json.JSONDecodeError):
        return {"ok": False, "error": (res.stdout + res.stderr)[-500:]}


def run_ark(brief: Brief, earlier: dict[str, object] | None) -> dict[str, object]:
    """ARK builds the brief (or resumes it) with the trial tool; its summary and grade."""
    cmd = [sys.executable, str(REPO / "tools" / "run_build_trial.py"), "--max-steps", "200"]
    if earlier and earlier.get("results"):
        cmd += ["--resume", str(earlier["results"])]
    else:
        cmd += ["--brief", str(REPO / brief.brief), "--name", project_name(brief)]
    res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", check=False)
    found = re.search(r"^Results: (.+)$", res.stdout, re.MULTILINE)
    if found is None:
        return {"state": "error", "error": (res.stdout + res.stderr)[-1000:]}
    out = Path(found.group(1).strip())
    summary = cast(
        "dict[str, object]", json.loads((out / "summary.json").read_text(encoding="utf-8"))
    )
    record: dict[str, object] = {
        "results": str(out),
        "state": summary.get("state"),
        "points": summary.get("points"),
    }
    if record["state"] in ("completed", "incomplete"):
        record["hidden"] = grade(brief, out / "project")
    return record


def report(suite: list[Brief], results: Mapping[str, Mapping[str, Mapping[str, object]]]) -> str:
    rows = [
        "| Brief | Kind | Language | ARK | ARK points | ARK hidden | Plain hidden | Plain points |",
        "| :--- | :--- | :--- | :--- | ---: | :--- | :--- | ---: |",
    ]

    def hidden(entry: Mapping[str, object] | None) -> str:
        found = cast("dict[str, object]", (entry or {}).get("hidden") or {})
        if not found:
            return "-"
        return f"{found.get('passed', 0)}/{found.get('total', 0)}" + (
            " ok" if found.get("ok") else ""
        )

    for b in suite:
        ark = results.get(b.id, {}).get("ark")
        plain = results.get(b.id, {}).get("plain")
        rows.append(
            f"| {b.id} | {b.kind} | {b.language} | {(ark or {}).get('state', '-')} | "
            f"{(ark or {}).get('points', '-')} | {hidden(ark)} | {hidden(plain)} | "
            f"{(plain or {}).get('points', '-')} |"
        )
    return "\n".join(rows)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="B12 beta suite")
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--list", action="store_true")
    mode.add_argument("--next", action="store_true")
    mode.add_argument("--grade", nargs=2, metavar=("ID", "PROJECT_DIR"))
    mode.add_argument("--report", action="store_true")
    ap.add_argument("--tool", default="plain", help="with --grade: whose project it is")
    ap.add_argument("--points", type=float, help="with --grade: the points that tool used")
    args = ap.parse_args(argv)
    suite = load_suite()
    results = load_results()
    if args.list:
        for b in suite:
            print(f"{b.id}\t{b.kind}\t{b.language}\t{b.grader}")
        return 0
    if args.report:
        print(report(suite, results))
        return 0
    if args.next:
        brief = next_brief(suite, results)
        if brief is None:
            print("every brief has an ARK run")
            return 0
        print(f"ARK builds {brief.id} ({brief.kind}, {brief.language})", flush=True)
        record = run_ark(brief, results.get(brief.id, {}).get("ark"))
        results.setdefault(brief.id, {})["ark"] = record
        save_results(results)
        print(json.dumps(record, indent=2))
        return 0
    brief = next((b for b in suite if b.id == args.grade[0]), None)
    if brief is None:
        ap.error(f"no brief {args.grade[0]!r} in the suite")
    entry: dict[str, object] = {"project": args.grade[1], "points": args.points}
    entry["hidden"] = grade(brief, Path(args.grade[1]))
    results.setdefault(brief.id, {})[args.tool] = entry
    save_results(results)
    print(json.dumps(entry, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
