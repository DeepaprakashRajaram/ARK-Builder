"""Time one verification of each pack's starter project, step by step, in a real sandbox.

  uv run python tools/time_verify.py [--packs python,go] [--out FILE]

Every task attempt, fail-first run and scaffold check is one `verify_commit`, so
this is the time ARK spends per check, outside the model. The sandbox is
wrapped to time each call (create, put, each command, destroy) without
changing ARK. Results are printed and, with `--out`, written as JSON.
"""

from __future__ import annotations

import argparse
import json
import shutil
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

from ark.adapters.docker_sandbox import SbxSandboxProvider
from ark.domain.ids import CommitId, RunId
from ark.domain.ports import Sandbox, SandboxProvider
from ark.domain.values import (
    Command,
    ExecResult,
    ExportLimits,
    HealthReport,
    NetworkPolicy,
    SandboxSpec,
    UntrustedArchive,
)
from ark.verify import load_pack, materialize_template
from ark.verify.verifier import verify_commit

REPO = Path(__file__).resolve().parents[1]
WHEELHOUSE = Path.home() / ".ark" / "wheelhouse"
EXPECTED = {
    "python": ["tests/test_smoke.py::test_hello"],
    "typescript": ["tests.smoke.test.ts::smoke_hello"],
    "go": ["tests.smoke::TestSmoke_hello"],
    "rust": ["tests.smoke::smoke_hello"],
    "terraform": ["tests.smoke::smoke_hello"],
}


@dataclass
class Timings:
    steps: list[tuple[str, float]] = field(default_factory=lambda: [])

    def add(self, label: str, started: float) -> None:
        self.steps.append((label, round(time.monotonic() - started, 2)))


class TimedSandbox:
    """The sandbox port, timing each call."""

    def __init__(self, inner: Sandbox, timings: Timings) -> None:
        self.inner = inner
        self.timings = timings

    def put(self, archive: bytes) -> None:
        t = time.monotonic()
        self.inner.put(archive)
        self.timings.add(f"put {len(archive) // 1_000_000} MB", t)

    def exec(self, cmd: Command) -> ExecResult:
        t = time.monotonic()
        res = self.inner.exec(cmd)
        shown = [a for a in cmd.argv if not a.startswith(("HOME=", "PATH=", "TF_", "CARGO_", "GO"))]
        self.timings.add("exec " + " ".join(shown)[:70], t)
        return res

    def get(self, include: Sequence[str], limits: ExportLimits) -> UntrustedArchive:
        return self.inner.get(include, limits)

    def set_network(self, policy: NetworkPolicy) -> None:
        self.inner.set_network(policy)

    def destroy(self) -> None:
        t = time.monotonic()
        self.inner.destroy()
        self.timings.add("destroy", t)


class TimedProvider:
    """The sandbox provider port, timing each sandbox's creation."""

    def __init__(self, inner: SandboxProvider, timings: Timings) -> None:
        self.inner = inner
        self.timings = timings

    def self_test(self) -> HealthReport:
        return self.inner.self_test()

    def create(self, spec: SandboxSpec) -> Sandbox:
        t = time.monotonic()
        box = self.inner.create(spec)
        self.timings.add("create", t)
        return TimedSandbox(box, self.timings)

    def reap(self, run_id: RunId) -> list[str]:
        return self.inner.reap(run_id)


def time_pack(pack_id: str, provider: SbxSandboxProvider) -> dict[str, object]:
    pack = load_pack(REPO / "packs" / pack_id)
    timings = Timings()
    started = time.monotonic()
    verdict = verify_commit(
        pack=pack,
        provider=TimedProvider(provider, timings),
        commit_id=CommitId("0" * 40),
        files=materialize_template(pack),
        run_id=RunId(f"time-{pack_id}"),
        wheelhouse_dir=WHEELHOUSE,
        protected_files=None,
        expected_tests=EXPECTED[pack_id],
        timeout_s=600,
    )
    return {
        "pack": pack_id,
        "overall": verdict.overall,
        "total_s": round(time.monotonic() - started, 2),
        "steps": timings.steps,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--packs", default="python,typescript,go,rust,terraform")
    ap.add_argument("--out", type=Path)
    args = ap.parse_args()
    sbx = shutil.which("sbx")
    if sbx is None:
        raise SystemExit("sbx is not installed")
    provider = SbxSandboxProvider(sbx_path=sbx)
    results = [time_pack(p, provider) for p in args.packs.split(",")]
    for r in results:
        print(f"{r['pack']}: {r['overall']} in {r['total_s']} s")
        for label, secs in cast("list[tuple[str, float]]", r["steps"]):
            print(f"  {secs:7.2f}  {label}")
    if args.out:
        args.out.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
