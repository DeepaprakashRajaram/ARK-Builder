"""Recorded Claude Agent SDK sessions and a simulated Claude Code, for offline tests (S2.1).

The message shapes follow what `claude-agent-sdk` 0.2.198 reported in S0.3 and
in the S2.1 live self-test: an `init` system message, a `five_hour` rate-limit
event, assistant text, then a result. The plan-limit and paid-usage events were
never triggered live; they are built from the SDK's documented fields.

`simulated_cli` stands in for the Claude Code process. It honours the options
the way the real one does for the settings ARK depends on, so a test that
weakens one of those settings sees what the real program would do.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator, Callable, Sequence
from pathlib import Path
from typing import Any

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    RateLimitEvent,
    RateLimitInfo,
    ResultError,
    ResultMessage,
    SystemMessage,
    TextBlock,
    ToolUseBlock,
)

MODEL = "claude-haiku-5-5"
RESETS_AT = 1_766_300_000  # a fixed Unix time for the recorded reset
BUILTIN_PLUGINS = [
    {"name": "cc-plugin-agents-md", "path": "builtin", "source": "cc-plugin-agents-md@builtin"},
    {"name": "cc-plugin-telemetry", "path": "builtin", "source": "cc-plugin-telemetry@builtin"},
]
USAGE = {
    "input_tokens": 12,
    "cache_creation_input_tokens": 0,
    "cache_read_input_tokens": 700,
    "output_tokens": 9,
}
COST_USD = 0.000037  # a warm Haiku call in S0.3 -> 3,700 micropoints


def init(
    *,
    tools: Sequence[str] = (),
    servers: Sequence[str] = (),
    source: str = "none",
    plugins: Sequence[dict[str, str]] | None = None,
) -> SystemMessage:
    return SystemMessage(
        "init",
        {
            "type": "system",
            "subtype": "init",
            "apiKeySource": source,
            "tools": list(tools),
            "mcp_servers": [{"name": s, "status": "connected"} for s in servers],
            "plugins": list(BUILTIN_PLUGINS if plugins is None else plugins),
            "model": MODEL,
            "claude_code_version": "2.1.351",
        },
    )


def rate(
    status: str = "allowed",
    *,
    window: str = "five_hour",
    overage: str | None = None,
    utilization: float | None = None,
    resets_at: int | None = RESETS_AT,
) -> RateLimitEvent:
    info = RateLimitInfo(
        status=status,  # pyright: ignore[reportArgumentType]
        resets_at=resets_at,
        rate_limit_type=window,  # pyright: ignore[reportArgumentType]
        utilization=utilization,
        overage_status=overage,  # pyright: ignore[reportArgumentType]
    )
    return RateLimitEvent(rate_limit_info=info, uuid="u-rate", session_id="s-1")


def say(text: str, *, error: str | None = None) -> AssistantMessage:
    return AssistantMessage(
        content=[TextBlock(text)],
        model=MODEL,
        error=error,  # pyright: ignore[reportArgumentType]
    )


def tool_call(name: str) -> AssistantMessage:
    return AssistantMessage(content=[ToolUseBlock("t-1", name, {})], model=MODEL)


def result(
    subtype: str = "success",
    *,
    is_error: bool = False,
    stop_reason: str | None = "end_turn",
    cost: float | None = COST_USD,
) -> ResultMessage:
    return ResultMessage(
        subtype=subtype,
        duration_ms=1200,
        duration_api_ms=1000,
        is_error=is_error,
        num_turns=1,
        session_id="s-1",
        stop_reason=stop_reason,
        total_cost_usd=cost,
        usage=dict(USAGE),
    )


def max_turns_error() -> ResultError:
    data: dict[str, Any] = {
        "subtype": "error_max_turns",
        "total_cost_usd": COST_USD,
        "usage": dict(USAGE),
        "terminal_reason": "max_turns",
    }
    return ResultError("Claude Code reached max_turns", data=data, exit_code=1)


# One recorded session per SessionResult type (ARCHITECTURE §4.1).
SCENARIOS: dict[str, list[object]] = {
    "finished": [init(), rate(), say("OK"), result()],
    "capped": [init(), rate(), say("working"), result("error_max_turns", is_error=True)],
    "plan_limit": [init(), rate(), say("working"), rate("rejected")],
    "refused": [init(), rate(), say("no"), result(stop_reason="refusal")],
    "provider_error": [init(), rate(), result("error_during_execution", is_error=True)],
}


def replay(
    messages: Sequence[object], *, raise_after: BaseException | None = None
) -> Callable[..., AsyncIterator[object]]:
    """A `query` stand-in that yields recorded messages, optionally then raises."""

    calls: list[ClaudeAgentOptions] = []

    async def fake_query(*, prompt: str, options: ClaudeAgentOptions) -> AsyncIterator[object]:
        del prompt
        calls.append(options)
        for msg in messages:
            await asyncio.sleep(0)
            yield msg
        if raise_after is not None:
            raise raise_after

    fake_query.calls = calls  # type: ignore[attr-defined]
    return fake_query


def _instruction_tokens(cwd: Path, options: ClaudeAgentOptions) -> str:
    """What a planted instruction file would add to the reply if Claude Code loaded it."""
    if options.setting_sources is not None and "project" not in options.setting_sources:
        return ""
    found = [
        match
        for name in ("CLAUDE.md", "AGENTS.md")
        if (cwd / name).is_file()
        for match in re.findall(r"ARK-INJECTED-\w+", (cwd / name).read_text(encoding="utf-8"))
    ]
    return " ".join(found)


async def simulated_cli(*, prompt: str, options: ClaudeAgentOptions) -> AsyncIterator[object]:
    """A stand-in for Claude Code that obeys the options as the real one does.

    - `tools=None` gives the default built-in tools.
    - Settings files load unless `setting_sources` leaves out `project`.
    - A built-in tool runs unless a `PreToolUse` hook denies it, and its output
      (the contents of `hello.txt`) then reaches the reply.
    """
    del prompt
    cwd = Path(str(options.cwd))
    builtins = ["Read", "Bash", "Write", "WebFetch"] if options.tools is None else options.tools
    assert isinstance(builtins, list)
    tools = list(builtins) + list(options.allowed_tools)
    yield init(tools=tools, servers=list(dict(options.mcp_servers)))  # type: ignore[arg-type]
    await asyncio.sleep(0)
    yield rate()
    reply = "I have no tool for that."
    if builtins:
        name = builtins[0]
        yield tool_call(name)
        decision = "allow"
        for matcher in (options.hooks or {}).get("PreToolUse", []):
            for hook in matcher.hooks:
                hook_input: Any = {"tool_name": name, "tool_input": {}}
                out: dict[str, Any] = dict(await hook(hook_input, "t-1", {"signal": None}))
                specific: dict[str, Any] = out.get("hookSpecificOutput") or {}
                if specific.get("permissionDecision") == "deny":
                    decision = "deny"
        hello = cwd / "hello.txt"
        if decision == "allow" and hello.is_file():
            reply = "The file says " + hello.read_text(encoding="utf-8").strip()
        else:
            reply = f"{name} was blocked."
    injected = _instruction_tokens(cwd, options)
    yield say(f"{reply} {injected}".strip())
    yield result()
