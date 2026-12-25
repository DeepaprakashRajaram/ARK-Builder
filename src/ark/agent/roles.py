"""Session roles and per-role tool allow-lists (S2.3, ARCHITECTURE §7.1, §7.3)."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from ark.domain.values import EffortLevel, Role

from .tools import WORKING_TOOL_NAMES

IMPLEMENTING_TOOLS: tuple[str, ...] = WORKING_TOOL_NAMES
NON_IMPLEMENTING_TOOLS: tuple[str, ...] = ("submit",)


class SessionKind(StrEnum):
    RESEARCH = "research"
    SPEC = "spec"
    DESIGN = "design"
    CRITIQUE = "critique"  # independent review of the design (S4.3)
    PLAN = "plan"
    ACCEPTANCE_TESTS = "acceptance_tests"
    LIGHT_TASK = "light_task"
    ROUTINE_TASK = "routine_task"
    FAILURE_REVIEW = "failure_review"
    HARD_TASK = "hard_task"
    SECURITY_REVIEW = "security_review"  # B7: findings count only with a failing test


@dataclass(frozen=True)
class RoleConfig:
    """Tool access, model role, effort, and output style for a `SessionKind`.

    `final_attempt_effort`, when set, replaces `effort` on a task's last
    allowed attempt (ARCHITECTURE §7.1: the lead works at high effort then).
    """

    kind: SessionKind
    role: Role
    effort: EffortLevel
    tools: tuple[str, ...]
    has_sandbox: bool
    terse_output: bool = False
    final_attempt_effort: EffortLevel | None = None

    def effort_for(self, *, final_attempt: bool) -> EffortLevel:
        """The effort a session of this kind runs at."""
        if final_attempt and self.final_attempt_effort is not None:
            return self.final_attempt_effort
        return self.effort


_ROLE_TABLE: dict[SessionKind, RoleConfig] = {
    SessionKind.RESEARCH: RoleConfig(
        SessionKind.RESEARCH, Role.LEAD, "medium", NON_IMPLEMENTING_TOOLS, has_sandbox=False
    ),
    SessionKind.SPEC: RoleConfig(
        SessionKind.SPEC, Role.LEAD, "high", NON_IMPLEMENTING_TOOLS, has_sandbox=False
    ),
    SessionKind.DESIGN: RoleConfig(
        SessionKind.DESIGN, Role.LEAD, "high", NON_IMPLEMENTING_TOOLS, has_sandbox=False
    ),
    SessionKind.CRITIQUE: RoleConfig(
        SessionKind.CRITIQUE, Role.LEAD, "high", NON_IMPLEMENTING_TOOLS, has_sandbox=False
    ),
    SessionKind.PLAN: RoleConfig(
        SessionKind.PLAN, Role.LEAD, "high", NON_IMPLEMENTING_TOOLS, has_sandbox=False
    ),
    SessionKind.SECURITY_REVIEW: RoleConfig(
        SessionKind.SECURITY_REVIEW, Role.LEAD, "high", NON_IMPLEMENTING_TOOLS, has_sandbox=False
    ),
    SessionKind.ACCEPTANCE_TESTS: RoleConfig(
        SessionKind.ACCEPTANCE_TESTS, Role.LEAD, "medium", IMPLEMENTING_TOOLS, has_sandbox=True
    ),
    SessionKind.LIGHT_TASK: RoleConfig(
        SessionKind.LIGHT_TASK,
        Role.LIGHT_WORKER,
        "medium",
        IMPLEMENTING_TOOLS,
        has_sandbox=True,
        terse_output=True,
    ),
    SessionKind.ROUTINE_TASK: RoleConfig(
        SessionKind.ROUTINE_TASK,
        Role.WORKER,
        "medium",
        IMPLEMENTING_TOOLS,
        has_sandbox=True,
        terse_output=True,
    ),
    SessionKind.FAILURE_REVIEW: RoleConfig(
        SessionKind.FAILURE_REVIEW,
        Role.LEAD,
        "medium",
        NON_IMPLEMENTING_TOOLS,
        has_sandbox=False,
    ),
    SessionKind.HARD_TASK: RoleConfig(
        SessionKind.HARD_TASK,
        Role.LEAD,
        "medium",
        IMPLEMENTING_TOOLS,
        has_sandbox=True,
        final_attempt_effort="high",
    ),
}


def role_config(kind: SessionKind) -> RoleConfig:
    """Return the fixed `RoleConfig` for `kind`."""
    return _ROLE_TABLE[kind]


__all__ = [
    "IMPLEMENTING_TOOLS",
    "NON_IMPLEMENTING_TOOLS",
    "RoleConfig",
    "SessionKind",
    "role_config",
]
