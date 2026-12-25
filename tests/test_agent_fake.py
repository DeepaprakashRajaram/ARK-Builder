"""The recorded-session fake passes the `AgentRunner` contract (S2.1)."""

from __future__ import annotations

from datetime import UTC, datetime

from tests.agent_contract import AgentRunnerContract, spec

from ark.adapters.fake_agent import FakeAgentRunner, Recording
from ark.domain.ports import AgentRunner
from ark.domain.values import (
    Capped,
    Finished,
    PlanLimit,
    ProviderError,
    Refused,
    SessionEvent,
    Usage,
)

_USAGE = Usage(3_700, 712, 9, 700)
_START = (SessionEvent("init", {"model": "claude-haiku-5-5"}), SessionEvent("text", {"text": "OK"}))

RECORDINGS = {
    "finished": Recording(_START, Finished(_USAGE)),
    "capped": Recording(_START, Capped(_USAGE)),
    "plan_limit": Recording(_START, PlanLimit(datetime(2026, 12, 21, 18, tzinfo=UTC), _USAGE)),
    "refused": Recording(_START, Refused(_USAGE, "the model declined the request")),
    "provider_error": Recording(_START, ProviderError(_USAGE, "session ended with an error")),
}


class TestFakeAgentContract(AgentRunnerContract):
    def make_runner(self, scenario: str) -> AgentRunner:
        return FakeAgentRunner([RECORDINGS[scenario]])


def test_fake_records_specs_and_runs_out_cleanly() -> None:
    runner = FakeAgentRunner([RECORDINGS["finished"]])
    assert isinstance(runner.run(spec(), lambda _: None), Finished)
    assert isinstance(runner.run(spec(), lambda _: None), ProviderError)
    assert [s.prompt for s in runner.specs] == [spec().prompt, spec().prompt]


def test_fake_health_is_configurable() -> None:
    assert FakeAgentRunner().self_test().ok
    report = FakeAgentRunner(healthy=False, health_detail="signed out").self_test()
    assert not report.ok
    assert report.checks[0].detail == "signed out"
