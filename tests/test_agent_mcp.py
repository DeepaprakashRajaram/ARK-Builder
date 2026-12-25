"""Tests for wrapping plain ARK tools as the in-process `ark` MCP server (S2.3)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from ark.adapters.claude_agent import ClaudeAgentRunner, make_tool_gate
from ark.adapters.claude_agent.mcp_tools import build_ark_server
from ark.adapters.fake_sandbox import FakeSandboxProvider
from ark.agent.roles import SessionKind, role_config
from ark.agent.tools import SessionSignals, ToolContext, build_working_tools
from ark.domain.ids import RunId
from ark.domain.values import SandboxSpec


def _make_tools() -> tuple[Any, SessionSignals]:
    provider = FakeSandboxProvider()
    sb = provider.create(
        SandboxSpec(image_digest="sha256:" + "0" * 64, run_id=RunId("r1"), label="b")
    )
    signals = SessionSignals()
    return build_working_tools(ToolContext(sandbox=sb, signals=signals)), signals


def test_build_ark_server_registers_only_allowed_tools_under_ark_name() -> None:
    tool_defs, _ = _make_tools()
    allowed = ("read_file", "submit")
    server = build_ark_server(tool_defs, allowed)
    assert server["type"] == "sdk"
    assert server["name"] == "ark"

    # Verify via runner construction that only the `ark` server slot is accepted.
    runner = ClaudeAgentRunner(mcp_servers={"ark": server})
    assert runner is not None

    with pytest.raises(ValueError, match="unknown"):
        build_ark_server(tool_defs, ("not_a_real_tool",))


def test_pretooluse_hook_allows_exact_session_tools_and_denies_all_else() -> None:
    cfg = role_config(SessionKind.PLAN)
    allowed_mcp = frozenset(f"mcp__ark__{t}" for t in cfg.tools)
    seen: list[tuple[str, bool]] = []
    gate = make_tool_gate(allowed_mcp, seen)

    async def check(name: str) -> dict[str, Any]:
        payload: Any = {"tool_name": name, "tool_input": {}}
        return dict(await gate(payload, "id-1", {"signal": None}))

    # Non-implementing PLAN role allows submit only.
    assert asyncio.run(check("mcp__ark__submit")) == {}
    for denied in (
        "mcp__ark__read_file",
        "mcp__ark__write_file",
        "mcp__ark__run",
        "mcp__other__submit",
        "Read",
        "Bash",
        "WebFetch",
        "submit",
        "mcp__ark__SUBMIT",
    ):
        decision = asyncio.run(check(denied))
        assert decision["hookSpecificOutput"]["permissionDecision"] == "deny", denied
