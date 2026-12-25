"""Shared contract suite for the `AgentRunner` port (S2.1).

Subclasses supply `make_runner(scenario)`, returning a runner whose next
session replays the named scenario: one per `SessionResult` type
(ARCHITECTURE §4.1). It uses only `ark.domain` types, so it runs unchanged
against the recorded fake and the real adapter fed recorded SDK messages.
"""

from __future__ import annotations

from datetime import datetime

import pytest

from ark.domain.ports import AgentRunner
from ark.domain.values import (
    Capped,
    Finished,
    PlanLimit,
    ProviderError,
    Refused,
    Role,
    SessionEvent,
    SessionSpec,
)

SCENARIO_NAMES = ("finished", "capped", "plan_limit", "refused", "provider_error")


def spec(**changes: object) -> SessionSpec:
    values: dict[str, object] = {
        "model": "claude-haiku-5-5",
        "role": Role.WORKER,
        "prompt": "Reply with one word: OK",
        "tools": (),
        "max_turns": 2,
        "point_cap_micropoints": 5_000_000,
    }
    values.update(changes)
    return SessionSpec(**values)  # type: ignore[arg-type]


class AgentRunnerContract:
    def make_runner(self, scenario: str) -> AgentRunner:
        raise NotImplementedError

    def _run(self, scenario: str) -> tuple[object, list[SessionEvent]]:
        events: list[SessionEvent] = []
        result = self.make_runner(scenario).run(spec(), events.append)
        return result, events

    def test_finished_reports_usage_and_text(self) -> None:
        result, events = self._run("finished")
        assert isinstance(result, Finished)
        assert result.usage.micropoints > 0
        assert any(e.kind == "text" for e in events)

    def test_max_turns_is_a_normal_capped_result(self) -> None:
        result, _ = self._run("capped")
        assert isinstance(result, Capped)

    def test_plan_limit_gives_the_reset_time(self) -> None:
        result, _ = self._run("plan_limit")
        assert isinstance(result, PlanLimit)
        assert isinstance(result.resets_at, datetime)
        assert result.resets_at.tzinfo is not None

    def test_refusal_is_refused(self) -> None:
        result, _ = self._run("refused")
        assert isinstance(result, Refused)

    def test_provider_failure_is_a_result_not_an_exception(self) -> None:
        result, _ = self._run("provider_error")
        assert isinstance(result, ProviderError)

    @pytest.mark.parametrize("scenario", SCENARIO_NAMES)
    def test_events_are_session_events(self, scenario: str) -> None:
        _, events = self._run(scenario)
        assert events
        assert all(isinstance(e, SessionEvent) for e in events)

    def test_stop_from_a_listener_ends_the_session_as_capped(self) -> None:
        runner = self.make_runner("finished")
        events: list[SessionEvent] = []

        def listener(event: SessionEvent) -> None:
            events.append(event)
            runner.stop()

        result = runner.run(spec(), listener)
        assert isinstance(result, Capped)
        assert events[-1].kind == "stopped"

    def test_stop_with_no_session_running_does_nothing(self) -> None:
        runner = self.make_runner("finished")
        runner.stop()
        assert isinstance(runner.run(spec(), lambda _: None), Finished)
