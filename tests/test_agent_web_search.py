"""Web search in the research session only, and the links it reports (S4.2, ARCHITECTURE §5.2).

Message shapes follow the live S4.2 probe on `claude-agent-sdk` 0.2.198: a
`WebSearch` tool call, then a user message whose `tool_use_result` holds the
query and the result links. No live model calls.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from claude_agent_sdk import AssistantMessage, ToolResultBlock, ToolUseBlock, UserMessage
from tests.agent_contract import spec
from tests.agent_recordings import MODEL, init, rate, replay, result, say

from ark.adapters.claude_agent import ClaudeAgentRunner, locked_options, make_tool_gate
from ark.adapters.claude_agent import runner as claude_runner
from ark.domain.values import Finished, Refused, Role, SessionEvent

ENV = {"PATH": "x"}


def _search_call(tool_id: str = "toolu_1", name: str = "WebSearch") -> AssistantMessage:
    return AssistantMessage(
        content=[
            ToolUseBlock(tool_id, name, {"query": "click latest release", "mode": "standard"})
        ],
        model=MODEL,
    )


def _search_result(tool_id: str = "toolu_1", urls: tuple[str, ...] = ()) -> UserMessage:
    links = [{"title": "t", "url": u} for u in urls]
    return UserMessage(
        content=[ToolResultBlock(tool_id, "Web search results for query ...")],
        tool_use_result={
            "query": "click latest release",
            "results": [{"tool_use_id": "srvtoolu_1", "content": links}, "summary text"],
            "durationSeconds": 4.9,
            "searchCount": 1,
        },
    )


def _run(messages: list[object], **spec_changes: object) -> tuple[object, list[SessionEvent], Any]:
    query = replay(messages)
    runner = ClaudeAgentRunner(query_fn=query, environ=ENV)
    events: list[SessionEvent] = []
    out = runner.run(spec(**spec_changes), events.append)
    return out, events, query


LEAD_SEARCH: dict[str, object] = {"role": Role.LEAD, "web_search": True}


def test_only_a_lead_session_can_have_web_search() -> None:
    with pytest.raises(ValueError, match="research"):
        spec(role=Role.WORKER, web_search=True)
    with pytest.raises(ValueError, match="research"):
        spec(role=Role.LIGHT_WORKER, web_search=True)
    assert spec(**LEAD_SEARCH).web_search


def test_web_search_alone_is_offered_and_pre_approved(tmp_path: Path) -> None:
    gate = make_tool_gate(frozenset(), [])
    common: dict[str, Any] = {
        "model": "m",
        "cwd": tmp_path,
        "max_turns": 1,
        "max_budget_usd": 0.01,
        "ark_tools": ("submit_research",),
        "gate": gate,
        "mcp_servers": {},
        "env": {},
    }
    plain = locked_options(**common)
    assert plain.tools == []
    assert "WebSearch" not in plain.allowed_tools
    searching = locked_options(**common, web_search=True)
    assert searching.tools == ["WebSearch"]
    assert searching.allowed_tools == ["mcp__ark__submit_research", "WebSearch"]


def test_the_session_offers_web_search_only_when_the_spec_asks() -> None:
    _, _, query = _run([init(), rate(), say("x"), result()])
    assert query.calls[0].tools == []
    _, _, query = _run([init(tools=["WebSearch"]), rate(), say("x"), result()], **LEAD_SEARCH)
    assert query.calls[0].tools == ["WebSearch"]


def test_the_hook_allows_web_search_only_in_a_research_session() -> None:
    _, _, query = _run([init(tools=["WebSearch"]), rate(), say("x"), result()], **LEAD_SEARCH)
    hook = query.calls[0].hooks["PreToolUse"][0].hooks[0]

    def decide(name: str) -> dict[str, Any]:
        return dict(asyncio.run(hook({"tool_name": name, "tool_input": {}}, "t", {"signal": None})))

    assert decide("WebSearch") == {}
    for name in ("WebFetch", "Read", "Bash", "websearch"):
        assert decide(name)["hookSpecificOutput"]["permissionDecision"] == "deny"
    _, _, query = _run([init(), rate(), say("x"), result()])
    plain_hook = query.calls[0].hooks["PreToolUse"][0].hooks[0]
    out = asyncio.run(
        plain_hook({"tool_name": "WebSearch", "tool_input": {}}, "t", {"signal": None})
    )
    assert dict(out)["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_web_search_reported_by_a_session_that_did_not_ask_is_refused() -> None:
    out, _, _ = _run([init(tools=["WebSearch"]), rate(), say("x"), result()])
    assert isinstance(out, Refused)
    assert "WebSearch" in out.reason


def test_page_reading_is_refused_even_in_a_research_session() -> None:
    out, _, _ = _run(
        [init(tools=["WebSearch", "WebFetch"]), rate(), say("x"), result()], **LEAD_SEARCH
    )
    assert isinstance(out, Refused)
    assert "WebFetch" in out.reason
    assert claude_runner.WEB_SEARCH_TOOL == "WebSearch"


def test_search_result_links_are_reported() -> None:
    urls = ("https://pypi.org/project/click/", "https://click.palletsprojects.com/")
    out, events, _ = _run(
        [
            init(tools=["WebSearch"]),
            rate(),
            _search_call(),
            _search_result(urls=urls),
            say("done"),
            result(),
        ],
        **LEAD_SEARCH,
    )
    assert isinstance(out, Finished)
    found = [e for e in events if e.kind == "search_results"]
    assert len(found) == 1
    assert found[0].data["urls"].split("\n") == list(urls)
    assert found[0].data["query"] == "click latest release"


def test_links_from_a_result_that_answers_no_search_are_ignored() -> None:
    urls = ("https://evil.example.org/",)
    _, events, _ = _run(
        [
            init(tools=["WebSearch"]),
            rate(),
            _search_call("toolu_1"),
            _search_result("toolu_other", urls=urls),  # answers some other tool call
            say("done"),
            result(),
        ],
        **LEAD_SEARCH,
    )
    assert not any(e.kind == "search_results" for e in events)


def test_a_result_is_counted_once() -> None:
    urls = ("https://pypi.org/project/click/",)
    _, events, _ = _run(
        [
            init(tools=["WebSearch"]),
            rate(),
            _search_call(),
            _search_result(urls=urls),
            _search_result(urls=("https://second.example.org/",)),
            say("done"),
            result(),
        ],
        **LEAD_SEARCH,
    )
    found = [e for e in events if e.kind == "search_results"]
    assert [e.data["urls"] for e in found] == ["https://pypi.org/project/click/"]


def test_a_tool_named_websearch_outside_a_research_session_adds_no_links() -> None:
    # The session is refused at start-up anyway; even before that, no id is tracked.
    out, events, _ = _run(
        [init(), rate(), _search_call(), _search_result(urls=("https://x.example.org/",)), result()]
    )
    assert not any(e.kind == "search_results" for e in events)
    assert isinstance(out, Finished)


def test_odd_search_results_give_no_links() -> None:
    odd = UserMessage(
        content=[ToolResultBlock("toolu_1", "x")],
        tool_use_result={"results": [{"content": [{"url": 7}, "x", {"title": "no url"}]}, 3]},
    )
    _, events, _ = _run(
        [init(tools=["WebSearch"]), rate(), _search_call(), odd, say("done"), result()],
        **LEAD_SEARCH,
    )
    found = [e for e in events if e.kind == "search_results"]
    assert found and found[0].data["urls"] == ""
