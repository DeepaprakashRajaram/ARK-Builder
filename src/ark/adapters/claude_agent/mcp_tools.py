"""Wrap plain ARK tool definitions as the in-process `ark` SDK MCP server (S2.3).

Only `src/ark/adapters/claude_agent` translates `ToolDef` handlers into Claude
Agent SDK MCP tool objects. Note: this adapter does not import `ark.agent` to
keep module boundaries clean (ARCHITECTURE §3); it accepts any sequence of
objects matching the structural protocol below.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Protocol

from claude_agent_sdk import McpSdkServerConfig, SdkMcpTool, create_sdk_mcp_server, tool

from .runner import ARK_TOOL_SERVER


class _ToolResultLike(Protocol):
    @property
    def ok(self) -> bool: ...
    @property
    def text(self) -> str: ...


class _ToolDefLike(Protocol):
    @property
    def name(self) -> str: ...
    @property
    def description(self) -> str: ...
    @property
    def input_schema(self) -> Mapping[str, Any]: ...
    def call(self, args: Mapping[str, Any]) -> _ToolResultLike: ...


def _wrap_one(tdef: _ToolDefLike) -> SdkMcpTool[Any]:
    async def handler(args: dict[str, Any]) -> dict[str, Any]:
        result = tdef.call(args)
        payload: dict[str, Any] = {
            "content": [{"type": "text", "text": result.text}],
        }
        if not result.ok:
            payload["is_error"] = True
        return payload

    return tool(tdef.name, tdef.description, dict(tdef.input_schema))(handler)


def build_ark_server(
    tool_defs: Sequence[_ToolDefLike],
    allowed_names: Sequence[str],
) -> McpSdkServerConfig:
    """Create the in-process MCP server named `ark` exposing only `allowed_names`."""
    by_name = {t.name: t for t in tool_defs}
    unknown = [name for name in allowed_names if name not in by_name]
    if unknown:
        raise ValueError(f"unknown ARK tool(s) requested for server: {', '.join(unknown)}")
    wrapped = [_wrap_one(by_name[name]) for name in allowed_names]
    return create_sdk_mcp_server(name=ARK_TOOL_SERVER, tools=wrapped)


__all__ = ["build_ark_server"]
