"""Values that cross the ports (ARCHITECTURE §4.1, §4.2, §8.3).

Only what the architecture specifies is defined here. Later sessions add fields
when the adapter that needs them is built, rather than guessing now.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from types import MappingProxyType
from typing import Literal

from .approvals import ApprovalHash, ApprovalKind, Decision
from .ids import ApprovalId, CommitId, ProjectId, RunId, StateVersion, TaskId
from .run import RunStatus
from .task import TaskStatus


def _frozen[K, V](obj: object, name: str, value: Mapping[K, V]) -> None:
    """Store a read-only copy, so neither the caller nor anyone else can change it later."""
    object.__setattr__(obj, name, MappingProxyType(dict(value)))


# --- Health -----------------------------------------------------------------


@dataclass(frozen=True)
class CheckOutcome:
    name: str
    ok: bool
    detail: str = ""


@dataclass(frozen=True)
class HealthReport:
    checks: tuple[CheckOutcome, ...]

    @property
    def ok(self) -> bool:
        return bool(self.checks) and all(c.ok for c in self.checks)


# --- Sandbox ----------------------------------------------------------------


@dataclass(frozen=True)
class SandboxSpec:
    image_digest: str
    run_id: RunId
    label: str
    cpus: int = 4
    memory_mb: int = 3072  # 3 GB on the reference laptop (S0.2)
    disk_gb: int = 20


@dataclass(frozen=True)
class Command:
    argv: tuple[str, ...]
    cwd: str = "/workspace"
    timeout_s: int = 600
    output_cap_bytes: int = 8 * 1024


@dataclass(frozen=True)
class Exited:
    """The program ran and exited. A non-zero code is a result, not an error."""

    code: int
    stdout: str
    stderr: str
    truncated: bool = False


@dataclass(frozen=True)
class LimitHit:
    """ARK stopped the program at a limit."""

    limit: Literal["time", "memory", "output"]
    stdout: str = ""
    stderr: str = ""


@dataclass(frozen=True)
class InfrastructureError:
    """The sandbox itself failed. Never reported as a failing test (FR-35)."""

    message: str


ExecResult = Exited | LimitHit | InfrastructureError


@dataclass(frozen=True)
class Offline:
    """No network at all."""


@dataclass(frozen=True)
class AllowDomains:
    """Only these hosts, for package installs (SEC-04 install mode)."""

    domains: frozenset[str]

    def __post_init__(self) -> None:
        if not self.domains:
            raise ValueError("use Offline for no network")


NetworkPolicy = Offline | AllowDomains


@dataclass(frozen=True)
class ExportLimits:
    max_files: int = 5000
    max_file_bytes: int = 5 * 1024 * 1024
    max_total_bytes: int = 100 * 1024 * 1024


@dataclass(frozen=True)
class UntrustedArchive:
    """Bytes that came out of a sandbox. Only the export validator may read them."""

    data: bytes


@dataclass(frozen=True)
class ValidatedTree:
    """Files that passed export validation (ARCHITECTURE §8.3).

    The type is distinct from `UntrustedArchive`, so sandbox output cannot be
    staged by mistake. Only the export validator (S1.5) creates one.
    """

    files: Mapping[str, bytes]

    def __post_init__(self) -> None:
        _frozen(self, "files", self.files)


# --- Model sessions ---------------------------------------------------------


class Role(StrEnum):
    LEAD = "lead"
    WORKER = "worker"
    LIGHT_WORKER = "light_worker"  # ADR-020: small, exactly specified tasks only


@dataclass(frozen=True)
class Usage:
    micropoints: int = 0  # whole millionths of a point (ARCHITECTURE §9)
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0


# Lower-case words joined by single underscores: never a built-in tool or an `mcp__` name.
_TOOL_NAME = re.compile(r"^(?=.{1,64}$)[a-z][a-z0-9]*(?:_[a-z0-9]+)*$")


EffortLevel = Literal["low", "medium", "high", "xhigh", "max"]
_VALID_EFFORTS: frozenset[str] = frozenset(("low", "medium", "high", "xhigh", "max"))


@dataclass(frozen=True)
class SessionSpec:
    """One model session. Invalid specs cannot be built (S2.1).

    `tools` holds names of ARK's own in-process tools, never Claude Code's
    built-in tools: a name must be lower-case, so `Read` or `Bash` is refused.
    `web_search` adds Claude's web search, the one built-in tool ARK ever
    turns on; only a lead session can have it (research, ARCHITECTURE §5.2).
    """

    model: str
    role: Role
    prompt: str
    tools: tuple[str, ...]  # ARK's own tools only
    max_turns: int
    point_cap_micropoints: int
    effort: EffortLevel | None = None
    web_search: bool = False

    def __post_init__(self) -> None:
        if not self.model.strip():
            raise ValueError("SessionSpec.model is empty")
        if self.web_search and self.role is not Role.LEAD:
            raise ValueError("SessionSpec.web_search is for the lead's research session only")
        if self.max_turns < 1:
            raise ValueError("SessionSpec.max_turns must be at least 1")
        if self.point_cap_micropoints < 1:
            raise ValueError("SessionSpec.point_cap_micropoints must be at least 1")
        if self.effort is not None and self.effort not in _VALID_EFFORTS:
            raise ValueError(f"SessionSpec.effort is invalid: {self.effort!r}")
        object.__setattr__(self, "tools", tuple(self.tools))
        for name in self.tools:
            if not _TOOL_NAME.fullmatch(name):
                raise ValueError(f"SessionSpec.tools has an invalid ARK tool name: {name!r}")
        if len(set(self.tools)) != len(self.tools):
            raise ValueError("SessionSpec.tools has a duplicate name")


@dataclass(frozen=True)
class SessionEvent:
    kind: str
    data: Mapping[str, str] = field(default_factory=lambda: {})

    def __post_init__(self) -> None:
        _frozen(self, "data", self.data)


Listener = Callable[[SessionEvent], None]


@dataclass(frozen=True)
class Finished:
    usage: Usage


@dataclass(frozen=True)
class Capped:
    usage: Usage


@dataclass(frozen=True)
class PlanLimit:
    resets_at: datetime | None
    usage: Usage


@dataclass(frozen=True)
class Refused:
    usage: Usage
    reason: str = ""


@dataclass(frozen=True)
class ProviderError:
    usage: Usage
    message: str = ""


SessionResult = Finished | Capped | PlanLimit | Refused | ProviderError


# --- Free helper ------------------------------------------------------------


@dataclass(frozen=True)
class TextJob:
    kind: str
    text: str


@dataclass(frozen=True)
class Unavailable:
    reason: str


# --- Store ------------------------------------------------------------------


@dataclass(frozen=True)
class Event:
    """An audit-trail entry. Stored in the same transaction as the state change."""

    kind: str
    payload: Mapping[str, str | int | bool | None]

    def __post_init__(self) -> None:
        _frozen(self, "payload", self.payload)


@dataclass(frozen=True)
class StateChange:
    """New state for one run and some of its tasks.

    With `expected_version`, the store applies the change only if the run is
    still at that version, so a decision made on an older view is refused.
    """

    run_id: RunId
    run: RunStatus | None = None
    tasks: Mapping[TaskId, TaskStatus] = field(default_factory=lambda: {})
    expected_version: StateVersion | None = None

    def __post_init__(self) -> None:
        _frozen(self, "tasks", self.tasks)


@dataclass(frozen=True)
class RunRecord:
    run_id: RunId
    project_id: ProjectId
    status: RunStatus
    tasks: Mapping[TaskId, TaskStatus]
    version: StateVersion

    def __post_init__(self) -> None:
        _frozen(self, "tasks", self.tasks)


@dataclass(frozen=True)
class ProjectSummary:
    project_id: ProjectId
    name: str
    path: str


@dataclass(frozen=True)
class ForgetPreview:
    """Counts of ARK database records that `forget_project` will remove (FR-33)."""

    project_id: ProjectId
    name: str
    path: str
    runs: int
    tasks: int
    events: int
    approvals: int


@dataclass(frozen=True)
class ApprovalRecord:
    approval_id: ApprovalId
    run_id: RunId
    kind: ApprovalKind
    title: str
    rendered_text: str
    content_hash: ApprovalHash
    decision: Decision | None = None
    note: str = ""


# --- Skills -----------------------------------------------------------------


class Stage(StrEnum):
    RESEARCH = "research"
    SPEC = "spec"
    DESIGN = "design"
    REVIEW = "review"  # the independent design review (S4.3)
    PLAN = "plan"
    TESTS = "tests"
    BUILD = "build"


@dataclass(frozen=True)
class SkillRef:
    name: str
    content_hash: str


@dataclass(frozen=True)
class RepoInspection:
    """Host repository state compared with the last accepted commit."""

    tip: CommitId
    worktree_commit: CommitId | None
    unknown_commits: bool
    edited: tuple[str, ...]
    added: tuple[str, ...]
    deleted: tuple[str, ...]
    ignored: tuple[str, ...]
    unsaveable: tuple[str, ...] = ()


@dataclass(frozen=True)
class SkillSummary:
    ref: SkillRef
    description: str


@dataclass(frozen=True)
class SkillBody:
    ref: SkillRef
    text: str


__all__ = [
    "AllowDomains",
    "ApprovalRecord",
    "Capped",
    "CheckOutcome",
    "Command",
    "Event",
    "ExecResult",
    "Exited",
    "ExportLimits",
    "Finished",
    "ForgetPreview",
    "HealthReport",
    "InfrastructureError",
    "LimitHit",
    "Listener",
    "NetworkPolicy",
    "Offline",
    "PlanLimit",
    "ProjectSummary",
    "ProviderError",
    "Refused",
    "RepoInspection",
    "Role",
    "RunRecord",
    "SandboxSpec",
    "SessionEvent",
    "SessionResult",
    "SessionSpec",
    "SkillBody",
    "SkillRef",
    "SkillSummary",
    "Stage",
    "StateChange",
    "TextJob",
    "Unavailable",
    "UntrustedArchive",
    "Usage",
    "ValidatedTree",
]
