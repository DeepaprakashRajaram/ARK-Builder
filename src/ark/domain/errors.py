"""Errors raised by domain rules."""

from __future__ import annotations


class DomainError(Exception):
    """Base class for broken domain rules."""


class IllegalTransition(DomainError):
    """The event is not allowed in the current state."""

    def __init__(self, kind: str, state: str, event: str, why: str = "") -> None:
        detail = f": {why}" if why else ""
        super().__init__(f"{kind}: event {event!r} is not allowed in state {state!r}{detail}")
        self.kind = kind
        self.state = state
        self.event = event


class StaleApproval(DomainError):
    """A decision was made against content that is no longer what is being approved."""


class StaleState(DomainError):
    """A change was made against an older version of the run's state."""


class ExportRefused(DomainError):
    """Sandbox export exceeded `ExportLimits`."""


class SlotBusy(DomainError):
    """Another project currently holds the single working slot (FR-20)."""

    def __init__(self, active_project: str, active_run: str) -> None:
        super().__init__(f"working slot is held by project {active_project!r} (run {active_run!r})")
        self.active_project = active_project
        self.active_run = active_run


class SkillAltered(DomainError):
    """A stored skill no longer matches the content hash the user approved (SEC-21)."""
