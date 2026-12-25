"""In-memory `AgentRunner` that replays recorded sessions (S2.1).

No process, network or model is involved. Each `run` takes the next
`Recording`, sends its events to the listener in order, and returns its
result. `stop` ends the replay in progress early, as a cap; with no
session running it does nothing.
"""

from __future__ import annotations

import threading
from collections.abc import Sequence
from dataclasses import dataclass

from ark.domain.values import (
    Capped,
    CheckOutcome,
    HealthReport,
    Listener,
    ProviderError,
    SessionEvent,
    SessionResult,
    SessionSpec,
    Usage,
)


@dataclass(frozen=True)
class Recording:
    """One recorded session: the events in order, then the result."""

    events: tuple[SessionEvent, ...]
    result: SessionResult


class FakeAgentRunner:
    """`ark.domain.ports.AgentRunner` backed by recordings."""

    def __init__(
        self,
        recordings: Sequence[Recording] = (),
        *,
        healthy: bool = True,
        health_detail: str = "",
    ) -> None:
        self._queue = list(recordings)
        self._healthy = healthy
        self._health_detail = health_detail
        self._stop = threading.Event()
        self.specs: list[SessionSpec] = []

    def self_test(self) -> HealthReport:
        return HealthReport((CheckOutcome("fake_agent", self._healthy, self._health_detail),))

    def run(self, spec: SessionSpec, on_event: Listener) -> SessionResult:
        self._stop.clear()
        self.specs.append(spec)
        if not self._queue:
            return ProviderError(Usage(), "no recorded session left")
        recording = self._queue.pop(0)
        for event in recording.events:
            if self._stop.is_set():
                break
            on_event(event)
        if self._stop.is_set():
            on_event(SessionEvent("stopped"))
            return Capped(recording.result.usage)
        return recording.result

    def stop(self) -> None:
        self._stop.set()
