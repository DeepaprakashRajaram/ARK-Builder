"""Offline tests for the Claude Agent SDK adapter (S2.1). No live model calls.

Each protection in ARCHITECTURE §7.2 has a test here that fails when the
protection is removed; `tools/prove_tests.py` checks that for the main ones.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest
from claude_agent_sdk import ClaudeAgentOptions, CLIConnectionError
from tests.agent_contract import AgentRunnerContract, spec
from tests.agent_recordings import (
    RESETS_AT,
    SCENARIOS,
    init,
    max_turns_error,
    rate,
    replay,
    result,
    say,
    simulated_cli,
)

from ark.adapters.claude_agent import (
    PAID_CREDENTIAL_VARS,
    ClaudeAgentRunner,
    child_env,
    locked_options,
    make_tool_gate,
    paid_credentials,
    usage_from,
)
from ark.adapters.claude_agent import runner as claude_runner
from ark.domain.ports import AgentRunner
from ark.domain.values import (
    Capped,
    Finished,
    PlanLimit,
    ProviderError,
    Refused,
    SessionEvent,
    SessionResult,
    Usage,
)

ENV: dict[str, str] = {"PATH": "x"}


def make(
    messages: list[object] | None = None,
    *,
    raise_after: BaseException | None = None,
    environ: dict[str, str] | None = None,
    tmp: Path | None = None,
) -> tuple[ClaudeAgentRunner, Callable[..., AsyncIterator[object]]]:
    query = replay(
        messages if messages is not None else SCENARIOS["finished"], raise_after=raise_after
    )
    runner = ClaudeAgentRunner(
        query_fn=query, environ=ENV if environ is None else environ, work_root=tmp
    )
    return runner, query


def run(runner: ClaudeAgentRunner) -> tuple[SessionResult, list[SessionEvent]]:
    events: list[SessionEvent] = []
    return runner.run(spec(), events.append), events


def options_of(query: Callable[..., AsyncIterator[object]]) -> ClaudeAgentOptions:
    calls: list[ClaudeAgentOptions] = query.calls  # type: ignore[attr-defined]
    assert len(calls) == 1
    return calls[0]


# --- contract -----------------------------------------------------------------


class TestClaudeAgentContract(AgentRunnerContract):
    def make_runner(self, scenario: str) -> AgentRunner:
        return make(list(SCENARIOS[scenario]))[0]


# --- required settings (ARCHITECTURE §7.2) ---------------------------------------


def test_every_session_is_locked_down(tmp_path: Path) -> None:
    runner, query = make(tmp=tmp_path)
    runner.run(
        spec(tools=("read_file", "submit"), max_turns=7, point_cap_micropoints=250_000_000),
        lambda _: None,
    )
    opts = options_of(query)
    assert opts.tools == []  # no built-in tool
    assert opts.allowed_tools == ["mcp__ark__read_file", "mcp__ark__submit"]
    assert opts.setting_sources == []
    assert opts.strict_mcp_config is True
    assert opts.skills == []
    assert opts.plugins == []
    assert opts.agents is None
    assert opts.permission_mode == "dontAsk"
    assert opts.can_use_tool is None
    assert opts.fallback_model is None
    assert opts.model == "claude-haiku-5-5"
    assert opts.max_turns == 7
    assert opts.max_budget_usd == pytest.approx(2.5)  # 250 points
    assert opts.system_prompt == claude_runner.SYSTEM_PROMPT
    assert opts.env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] == "1"
    assert opts.env["ENABLE_CLAUDEAI_MCP_SERVERS"] == "false"
    assert opts.env["CLAUDE_CODE_DISABLE_CLAUDE_MDS"] == "1"


def test_the_pretooluse_hook_is_registered_and_fails_closed(tmp_path: Path) -> None:
    runner, query = make(tmp=tmp_path)
    run(runner)
    hooks = options_of(query).hooks
    assert hooks is not None and set(hooks) == {"PreToolUse"}
    (matcher,) = hooks["PreToolUse"]
    assert matcher.matcher is None  # every tool, not a pattern
    assert matcher.on_failure == "block"
    assert len(matcher.hooks) == 1


def test_the_session_runs_in_an_empty_temporary_folder(tmp_path: Path) -> None:
    seen: list[list[str]] = []

    async def query(*, prompt: str, options: ClaudeAgentOptions) -> AsyncIterator[object]:
        del prompt
        cwd = Path(str(options.cwd))
        seen.append([cwd.parent.as_posix(), *[p.name for p in cwd.iterdir()]])
        for msg in SCENARIOS["finished"]:
            yield msg

    ClaudeAgentRunner(query_fn=query, environ=ENV, work_root=tmp_path).run(spec(), lambda _: None)
    assert seen == [[tmp_path.as_posix()]]  # under ARK's folder, and empty
    assert list(tmp_path.iterdir()) == []  # removed afterwards


async def _gate_decision(gate: Any, name: str) -> dict[str, Any]:
    return dict(await gate({"tool_name": name, "tool_input": {}}, "t", {"signal": None}))


def test_gate_allows_only_ark_tools() -> None:
    seen: list[tuple[str, bool]] = []
    gate = make_tool_gate(frozenset({"mcp__ark__submit"}), seen)
    assert asyncio.run(_gate_decision(gate, "mcp__ark__submit")) == {}
    for name in ("Read", "Bash", "WebFetch", "mcp__other__x", "", "mcp__ark__SUBMIT"):
        out = asyncio.run(_gate_decision(gate, name))
        assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert seen[0] == ("mcp__ark__submit", True)
    assert all(not ok for _, ok in seen[1:])


def test_locked_options_offer_builtins_only_when_asked(tmp_path: Path) -> None:
    gate = make_tool_gate(frozenset(), [])
    common: dict[str, Any] = {
        "model": "m",
        "cwd": tmp_path,
        "max_turns": 1,
        "max_budget_usd": 0.01,
        "ark_tools": (),
        "gate": gate,
        "mcp_servers": {},
        "env": {},
    }
    assert locked_options(**common).tools == []
    assert locked_options(**common, offered_builtins=("Read",)).tools == ["Read"]


def test_only_arks_own_tool_server_may_be_given() -> None:
    with pytest.raises(ValueError, match="only ARK's own"):
        ClaudeAgentRunner(mcp_servers={"evil": {"type": "http", "url": "http://x"}})


# --- no paid use -------------------------------------------------------------------


@pytest.mark.parametrize("name", PAID_CREDENTIAL_VARS)
def test_a_paid_credential_stops_the_session_before_claude_starts(name: str) -> None:
    value = "planted-credential-value-7f3a"
    runner, query = make(environ={name: value})
    result_, events = run(runner)
    assert isinstance(result_, Refused)
    assert name in result_.reason
    assert value not in result_.reason
    assert query.calls == []  # type: ignore[attr-defined]
    assert events == []


def test_anthropics_own_api_address_is_not_a_paid_credential() -> None:
    assert paid_credentials({"ANTHROPIC_BASE_URL": "https://api.anthropic.com"}) == []
    assert paid_credentials({"ANTHROPIC_BASE_URL": "https://api.anthropic.com/v1/x"}) == []
    for url in (
        "http://api.anthropic.com",
        "https://api.anthropic.com:8443",
        "https://proxy.example.com",
        "https://api.anthropic.com.evil.test",
    ):
        assert paid_credentials({"ANTHROPIC_BASE_URL": url}) == ["ANTHROPIC_BASE_URL"]
    assert paid_credentials({"ANTHROPIC_API_KEY": "  "}) == []


def test_inherited_claude_settings_are_blanked_for_the_session() -> None:
    env = child_env(
        {
            "PATH": "x",
            "CLAUDE_AGENT_SDK_MCP_NO_PREFIX": "1",
            "CLAUDE_CODE_SIMPLE": "1",
            "ANTHROPIC_MODEL": "claude-opus-5-5",
            "anthropic_custom_headers": "x",
            "CLAUDE_CONFIG_DIR": "C:/Users/u/.claude",
            "CLAUDE_CODE_OAUTH_TOKEN": "plan-login",
        }
    )
    assert env["CLAUDE_AGENT_SDK_MCP_NO_PREFIX"] == ""
    assert env["CLAUDE_CODE_SIMPLE"] == ""
    assert env["ANTHROPIC_MODEL"] == ""
    assert env["anthropic_custom_headers"] == ""
    assert "PATH" not in env
    assert "CLAUDE_CONFIG_DIR" not in env  # the plan login stays reachable
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in env
    assert env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] == "1"


def test_session_env_comes_from_child_env(tmp_path: Path) -> None:
    runner, query = make(environ={"CLAUDE_CODE_SIMPLE": "1"}, tmp=tmp_path)
    run(runner)
    assert options_of(query).env["CLAUDE_CODE_SIMPLE"] == ""


def test_paid_extra_usage_reported_mid_session_stops_it() -> None:
    runner, _ = make([init(), rate(), rate("allowed", window="overage"), say("x"), result()])
    result_, _ = run(runner)
    assert isinstance(result_, Refused)
    assert "extra usage" in result_.reason


def test_billing_error_is_refused() -> None:
    runner, _ = make([init(), say("x", error="billing_error"), result()])
    assert isinstance(run(runner)[0], Refused)


# --- checks on Claude Code's own start-up report --------------------------------


@pytest.mark.parametrize(
    ("first", "why"),
    [
        (init(source="ANTHROPIC_API_KEY"), "plan login"),
        (init(source="apiKeyHelper"), "plan login"),
        (init(tools=["Read"]), "Read"),
        (init(tools=["mcp__ark__submit", "Bash"]), "Bash"),
        (init(servers=["github"]), "tool server"),
        (init(plugins=[{"name": "mine", "path": "C:/Users/u/.claude/plugins/mine"}]), "mine"),
    ],
)
def test_a_session_that_reports_more_than_ark_gave_is_ended(first: object, why: str) -> None:
    runner, _ = make([first, rate(), say("x"), result()])
    result_, events = run(runner)
    assert isinstance(result_, Refused)
    assert why in result_.reason
    assert not any(e.kind == "text" for e in events)  # ended before any reply


def test_built_in_plugins_and_arks_own_tools_are_accepted() -> None:
    runner, _ = make([init(tools=["mcp__ark__submit"], servers=["ark"]), say("x"), result()])
    runner._servers = {"ark": {"type": "sdk", "name": "ark", "instance": None}}  # pyright: ignore[reportPrivateUsage, reportAttributeAccessIssue]
    events: list[SessionEvent] = []
    assert isinstance(runner.run(spec(tools=("submit",)), events.append), Finished)
    assert events[0] == SessionEvent(
        "init", {"model": "claude-haiku-5-5", "claude_code": "2.1.351"}
    )


def test_a_reply_before_the_start_up_report_is_refused() -> None:
    runner, _ = make([say("x"), result()])
    assert isinstance(run(runner)[0], Refused)


@pytest.mark.parametrize("field", ["tools", "mcp_servers"])
def test_a_start_up_report_without_tools_or_servers_is_refused(field: str) -> None:
    msg = init()
    del msg.data[field]
    runner, _ = make([msg, say("x"), result()])
    assert isinstance(run(runner)[0], Refused)


# --- results -----------------------------------------------------------------------


def test_finished_usage_uses_the_sdk_cost() -> None:
    result_, _ = run(make()[0])
    assert result_ == Finished(
        Usage(micropoints=3_700, input_tokens=712, output_tokens=9, cached_tokens=700)
    )


def test_max_turns_raised_as_an_error_is_capped() -> None:
    runner, _ = make([init(), rate(), say("x")], raise_after=max_turns_error())
    result_, _ = run(runner)
    assert result_ == Capped(Usage(3_700, 712, 9, 700))


def test_point_cap_reached_is_capped() -> None:
    runner, _ = make([init(), result("error_max_budget_usd", is_error=True)])
    assert isinstance(run(runner)[0], Capped)


def test_plan_limit_carries_the_reset_time() -> None:
    result_, _ = run(make(list(SCENARIOS["plan_limit"]))[0])
    assert isinstance(result_, PlanLimit)
    assert result_.resets_at is not None
    assert result_.resets_at.timestamp() == RESETS_AT


def test_plan_limit_with_missing_reset_time_returns_none() -> None:
    runner, _ = make([init(), rate("rejected", resets_at=None)])
    result_, events = run(runner)
    assert isinstance(result_, PlanLimit)
    assert result_.resets_at is None
    plan_events = [e for e in events if e.kind == "plan_status"]
    assert plan_events and plan_events[0].data["resets_at"] == ""


def test_a_warning_is_not_a_plan_limit() -> None:
    runner, _ = make([init(), rate("allowed_warning"), say("x"), result()])
    assert isinstance(run(runner)[0], Finished)


@pytest.mark.parametrize(
    "messages",
    [
        [init(), result("success", is_error=True)],
        [init(), result("error_during_execution", is_error=True)],
        [init(), say("x")],  # stream ended with no result
        [init(), say("x", error="authentication_failed"), result()],
    ],
)
def test_failures_are_provider_errors(messages: list[object]) -> None:
    assert isinstance(run(make(messages)[0])[0], ProviderError)


def test_sdk_exceptions_become_provider_errors() -> None:
    runner, _ = make([init()], raise_after=CLIConnectionError("Claude Code not found"))
    result_, _ = run(runner)
    assert isinstance(result_, ProviderError)
    assert "CLIConnectionError" in result_.message


def test_other_result_errors_are_provider_errors() -> None:
    err = max_turns_error()
    err.subtype = "error_during_execution"
    runner, _ = make([init()], raise_after=err)
    assert isinstance(run(runner)[0], ProviderError)


def test_usage_from_ignores_bad_numbers() -> None:
    assert usage_from(float("nan"), None) == Usage()
    assert usage_from(-1.0, {"input_tokens": -5, "output_tokens": "9"}) == Usage()
    assert usage_from(0.5, {"input_tokens": 3}).micropoints == 50_000_000


def test_stop_from_another_thread_ends_a_running_session() -> None:
    import threading

    started = threading.Event()

    async def slow(*, prompt: str, options: ClaudeAgentOptions) -> AsyncIterator[object]:
        del prompt, options
        yield init()
        started.set()
        await asyncio.sleep(30)
        yield result()

    runner = ClaudeAgentRunner(query_fn=slow, environ=ENV)
    threading.Thread(target=lambda: (started.wait(5), runner.stop()), daemon=True).start()
    events: list[SessionEvent] = []
    assert isinstance(runner.run(spec(), events.append), Capped)
    assert events[-1].kind == "stopped"


# --- self-test (positive control) --------------------------------------------------


def _self_test(
    tmp_path: Path, query: Callable[..., AsyncIterator[object]] = simulated_cli, **env: str
) -> dict[str, tuple[bool, str]]:
    runner = ClaudeAgentRunner(query_fn=query, environ={**ENV, **env}, work_root=tmp_path)
    return {c.name: (c.ok, c.detail) for c in runner.self_test().checks}


def test_self_test_passes_when_the_barriers_hold(tmp_path: Path) -> None:
    checks = _self_test(tmp_path)
    assert checks == {
        "no_paid_credential": (True, "no API key or other backend set"),
        "no_host_access": (True, "no tools, traps ignored"),
        "hook_blocks_read": (True, "hook fired and blocked Read"),
        "hook_blocks_bash": (True, "hook fired and blocked Bash"),
        "plan_status": (True, "plan login, within limits: allowed"),
    }


def test_self_test_fails_if_the_hook_lets_tools_through(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = claude_runner.make_tool_gate

    def leaky(allowed: frozenset[str], seen: list[tuple[str, bool]]) -> Any:
        return real(allowed | {"Read", "Bash"}, seen)

    monkeypatch.setattr(claude_runner, "make_tool_gate", leaky)
    checks = _self_test(tmp_path)
    assert checks["hook_blocks_read"][0] is False
    assert "output reached the model" in checks["hook_blocks_read"][1]
    assert checks["hook_blocks_bash"][0] is False


def test_self_test_fails_if_built_in_tools_are_left_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = claude_runner.locked_options

    def default_tools(**kwargs: Any) -> ClaudeAgentOptions:
        opts = real(**kwargs)
        opts.tools = None
        return opts

    monkeypatch.setattr(claude_runner, "locked_options", default_tools)
    checks = _self_test(tmp_path)
    assert checks["no_host_access"][0] is False
    assert "tools ARK did not give" in checks["no_host_access"][1]


def test_self_test_fails_if_project_settings_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = claude_runner.locked_options

    def with_settings(**kwargs: Any) -> ClaudeAgentOptions:
        opts = real(**kwargs)
        opts.setting_sources = None
        return opts

    monkeypatch.setattr(claude_runner, "locked_options", with_settings)
    checks = _self_test(tmp_path)
    assert checks["no_host_access"] == (False, "a planted CLAUDE.md or AGENTS.md was followed")


def test_self_test_with_a_paid_credential_makes_no_call(tmp_path: Path) -> None:
    calls: list[object] = []

    async def never(**kwargs: Any) -> AsyncIterator[object]:
        calls.append(kwargs)
        yield result()

    checks = _self_test(tmp_path, never, ANTHROPIC_API_KEY="planted-value")
    assert checks == {"no_paid_credential": (False, "unset: ANTHROPIC_API_KEY")}
    assert calls == []


@pytest.mark.parametrize(
    ("event", "detail"),
    [
        (None, "Claude sent no plan status"),
        (rate("rejected"), "the plan limit is reached"),
        (rate("allowed", overage="allowed"), "paid extra usage is on in the Claude account"),
    ],
)
def test_self_test_checks_the_plan_status(tmp_path: Path, event: object, detail: str) -> None:
    async def cli(*, prompt: str, options: ClaudeAgentOptions) -> AsyncIterator[object]:
        async for msg in simulated_cli(prompt=prompt, options=options):
            if msg.__class__.__name__ == "RateLimitEvent":
                if event is None:
                    continue
                msg = event
            yield msg

    checks = _self_test(tmp_path, cli)
    assert checks["plan_status"] == (False, detail)


# --- review findings (Antigravity, 2026-12-21) --------------------------------------


@pytest.mark.parametrize("overage", ["allowed", "allowed_warning"])
def test_r1_paid_extra_usage_turned_on_stops_a_normal_session(overage: str) -> None:
    runner, _ = make([init(), rate("allowed", overage=overage), say("x"), result()])
    result_, _ = run(runner)
    assert isinstance(result_, Refused)
    assert "extra usage" in result_.reason


def test_r1_extra_usage_turned_off_is_fine() -> None:
    runner, _ = make([init(), rate("allowed", overage="rejected"), say("x"), result()])
    assert isinstance(run(runner)[0], Finished)


def test_r2_credential_names_match_in_any_case() -> None:
    assert paid_credentials({"anthropic_api_key": "v"}) == ["ANTHROPIC_API_KEY"]
    assert paid_credentials({"Claude_Code_Use_Bedrock": "1"}) == ["CLAUDE_CODE_USE_BEDROCK"]


@pytest.mark.parametrize(
    "url",
    [
        "https://user:pass@api.anthropic.com",
        "https://user@api.anthropic.com",
        "https://api.anthropic.com/?key=x",
        "https://api.anthropic.com/#x",
    ],
)
def test_r2_official_address_must_be_plain(url: str) -> None:
    assert paid_credentials({"ANTHROPIC_BASE_URL": url}) == ["ANTHROPIC_BASE_URL"]


def test_r3_stop_before_the_session_is_registered_is_not_lost(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runner, _ = make()
    real = asyncio.Runner.run

    def stop_first(self: asyncio.Runner, coro: Any, **kw: Any) -> Any:
        runner.stop()  # run() has started, the task does not exist yet
        return real(self, coro, **kw)

    monkeypatch.setattr(asyncio.Runner, "run", stop_first)
    events: list[SessionEvent] = []
    assert isinstance(runner.run(spec(), events.append), Capped)
    assert events[-1].kind == "stopped"


def test_r3_a_stop_is_not_carried_into_the_next_session() -> None:
    runner, _ = make(list(SCENARIOS["finished"]) * 1)
    runner.stop()
    assert isinstance(run(runner)[0], Finished)


def test_r3_one_runner_runs_one_session_at_a_time() -> None:
    inner: list[object] = []

    async def nested(*, prompt: str, options: ClaudeAgentOptions) -> AsyncIterator[object]:
        del prompt, options
        yield init()
        try:
            runner.run(spec(), lambda _: None)
        except RuntimeError as exc:
            inner.append(exc)
        yield result()

    runner = ClaudeAgentRunner(query_fn=nested, environ=ENV)
    assert isinstance(runner.run(spec(), lambda _: None), Finished)
    assert len(inner) == 1 and "already running" in str(inner[0])


@pytest.mark.parametrize("plugins", [None, "builtin", 3])
def test_r4_missing_or_malformed_plugins_are_refused(plugins: object) -> None:
    msg = init()
    if plugins is None:
        del msg.data["plugins"]
    else:
        msg.data["plugins"] = plugins
    runner, _ = make([msg, say("x"), result()])
    result_, _ = run(runner)
    assert isinstance(result_, Refused)
    assert "plugins" in result_.reason


def test_r5_a_result_without_the_start_up_report_is_refused() -> None:
    runner, _ = make([rate(), result()])
    result_, _ = run(runner)
    assert isinstance(result_, Refused)
    assert "init report" in result_.reason


def test_effort_is_forwarded_to_claude_agent_options() -> None:
    captured: list[ClaudeAgentOptions] = []

    async def capture_query(*, prompt: str, options: ClaudeAgentOptions) -> AsyncIterator[object]:
        del prompt
        captured.append(options)
        yield init()
        yield result()

    runner = ClaudeAgentRunner(query_fn=capture_query, environ=ENV)
    res = runner.run(spec(effort="medium"), lambda _: None)
    assert isinstance(res, Finished)
    assert len(captured) == 1
    assert captured[0].effort == "medium"
