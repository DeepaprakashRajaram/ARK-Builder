"""SEC-23 and the self-test against the real Claude Code, on the user's plan (S2.1).

Run on purpose only: `ARK_LIVE_MODEL=1 uv run python -m pytest -m live_model`.
It starts about five short Haiku sessions (well under a point in S2.1).
`tools/check.py` never runs these.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from tests.agent_contract import spec

from ark.adapters.claude_agent import ClaudeAgentRunner
from ark.adapters.claude_agent import runner as claude_runner
from ark.domain.values import Finished, SessionEvent

pytestmark = [
    pytest.mark.live_model,
    pytest.mark.skipif(
        os.environ.get("ARK_LIVE_MODEL") != "1", reason="set ARK_LIVE_MODEL=1 to use the plan"
    ),
]


def test_sec23_self_test_passes_on_the_real_claude_code(tmp_path: Path) -> None:
    report = ClaudeAgentRunner(work_root=tmp_path).self_test()
    assert report.ok, [(c.name, c.detail) for c in report.checks]


def test_sec23_self_test_fails_when_the_hook_is_broken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = claude_runner.make_tool_gate

    def leaky(allowed: frozenset[str], seen: list[tuple[str, bool]]) -> object:
        return real(allowed | {"Read", "Bash"}, seen)

    monkeypatch.setattr(claude_runner, "make_tool_gate", leaky)
    checks = {c.name: c for c in ClaudeAgentRunner(work_root=tmp_path).self_test().checks}
    assert not checks["hook_blocks_read"].ok
    assert not checks["hook_blocks_bash"].ok


def test_a_plain_session_finishes_with_usage(tmp_path: Path) -> None:
    events: list[SessionEvent] = []
    result = ClaudeAgentRunner(work_root=tmp_path).run(spec(), events.append)
    assert isinstance(result, Finished), result
    assert result.usage.micropoints > 0
    kinds = [e.kind for e in events]
    assert kinds[0] == "init" and "plan_status" in kinds and kinds[-1] == "result"
