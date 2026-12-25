"""Live NFR-07 cache-efficiency test (S2.3).

Run on purpose ONLY with user approval:
    ARK_LIVE_MODEL=1 uv run python -m pytest -m live_model tests/test_agent_nfr07_live.py

`tools/check.py` never runs this test.
"""

from __future__ import annotations

import io
import os
import tarfile
from pathlib import Path

import pytest

from ark.adapters.claude_agent import ClaudeAgentRunner, build_ark_server
from ark.adapters.fake_sandbox import FakeSandboxProvider
from ark.agent.prompt import PromptParts, build_session_prompt, build_snapshot
from ark.agent.roles import SessionKind, role_config
from ark.agent.tools import SessionSignals, ToolContext, build_working_tools
from ark.domain.ids import RunId
from ark.domain.values import Finished, SandboxSpec, SessionSpec

pytestmark = [
    pytest.mark.live_model,
    pytest.mark.skipif(
        os.environ.get("ARK_LIVE_MODEL") != "1", reason="set ARK_LIVE_MODEL=1 to use the plan"
    ),
]


def _seed_tar() -> bytes:
    buf = io.BytesIO()
    files = {f"src/mod_{i}.py": f"def fn_{i}():\n    return {i}\n".encode() for i in range(10)}
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for rel, data in files.items():
            info = tarfile.TarInfo(name=rel)
            info.size = len(data)
            info.mode = 0o644
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def test_nfr07_cache_share_at_least_80_percent_over_10_turns(tmp_path: Path) -> None:
    provider = FakeSandboxProvider()
    sb = provider.create(
        SandboxSpec(image_digest="sha256:" + "0" * 64, run_id=RunId("nfr07"), label="b")
    )
    sb.put(_seed_tar())
    signals = SessionSignals()
    tool_defs = build_working_tools(ToolContext(sandbox=sb, signals=signals))
    cfg = role_config(SessionKind.ROUTINE_TASK)
    server = build_ark_server(tool_defs, cfg.tools)

    snap = build_snapshot(sb)
    prompt = build_session_prompt(
        PromptParts(
            system_rules="Use the provided tools only. Read files one at a time, then submit.",
            tools_summary=", ".join(cfg.tools),
            pack_guidance="Python 3.12 project.",
            skills_summary="none",
            task_brief=(
                "Read each of src/mod_0.py through src/mod_9.py one file per turn, "
                "then call submit with the sum of all returned integers."
            ),
            design_and_ledger="none",
            snapshot_text=snap.render(),
            conversation="",
            terse_output=cfg.terse_output,
        )
    )
    spec = SessionSpec(
        model="claude-haiku-5-5",
        role=cfg.role,
        prompt=prompt,
        tools=cfg.tools,
        max_turns=15,
        point_cap_micropoints=50_000_000,
    )
    runner = ClaudeAgentRunner(work_root=tmp_path, mcp_servers={"ark": server})
    events: list[object] = []
    result = runner.run(spec, events.append)
    turns = next(
        (
            getattr(e, "data", {}).get("turns", "?")
            for e in reversed(events)
            if getattr(e, "kind", "") == "result"
        ),
        "?",
    )
    print(
        f"NFR-07 raw: result={type(result).__name__} turns={turns} "
        f"input_tokens={result.usage.input_tokens} "
        f"cached_tokens={result.usage.cached_tokens} "
        f"output_tokens={result.usage.output_tokens} "
        f"micropoints={result.usage.micropoints}"
    )
    assert isinstance(result, Finished), result
    assert result.usage.input_tokens > 0
    cache_share = result.usage.cached_tokens / result.usage.input_tokens
    print(f"NFR-07 cache_share={cache_share:.4f} ({cache_share:.1%})")
    assert cache_share >= 0.80, f"cache share {cache_share:.1%} < 80% (NFR-07)"
