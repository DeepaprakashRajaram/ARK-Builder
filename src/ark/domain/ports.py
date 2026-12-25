"""The ports adapters implement (ARCHITECTURE §4.1). Interfaces only.

Rules for every port (§4.2): results are not exceptions; exceptions mean the
infrastructure failed. Untrusted sandbox output has its own type. Each port
gets one contract test suite, run against the fake and the real adapter.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Protocol

from .approvals import ApprovalHash, ApprovalKind, Decision
from .ids import (
    ApprovalId,
    AttemptId,
    CommitId,
    ProjectId,
    RefName,
    RunId,
    StateVersion,
    TaskId,
)
from .research import PageResult
from .run import RunStatus
from .skills import SkillCard, SkillSetting
from .task import TaskStatus
from .values import (
    ApprovalRecord,
    Command,
    Event,
    ExecResult,
    ExportLimits,
    ForgetPreview,
    HealthReport,
    Listener,
    NetworkPolicy,
    ProjectSummary,
    RepoInspection,
    RunRecord,
    SandboxSpec,
    SessionResult,
    SessionSpec,
    SkillBody,
    SkillRef,
    StateChange,
    TextJob,
    Unavailable,
    UntrustedArchive,
    ValidatedTree,
)
from .vetting import PackageFacts


class Sandbox(Protocol):
    def put(self, archive: bytes) -> None: ...
    def exec(self, cmd: Command) -> ExecResult:
        """Run one command inside the sandbox.

        A sandbox runs one command at a time: post-command cleanup kills any
        other uid-1000 processes left behind.
        """
        ...

    def get(self, include: Sequence[str], limits: ExportLimits) -> UntrustedArchive:
        """Export matching regular files under `/workspace` within `limits`.

        Pattern rules: case-sensitive; `*` and `?` never match `/`; `**` matches
        zero or more folders (`src/**` also matches a file named `src`); `[` is
        literal; patterns are relative to `/workspace` with leading `./` or `/`
        ignored. Raises `ExportRefused` if any limit is exceeded.

        A folder named `node_modules`, at any depth, is never exported: it holds
        the packages ARK installed (B4b), never the project's own files.
        """
        ...

    def set_network(self, policy: NetworkPolicy) -> None: ...
    def destroy(self) -> None: ...


class SandboxProvider(Protocol):
    def self_test(self) -> HealthReport:
        """Prove isolation is in force, not merely configured."""
        ...

    def create(self, spec: SandboxSpec) -> Sandbox: ...

    def reap(self, run_id: RunId) -> list[str]:
        """Remove sandboxes left by earlier crashes; return their names."""
        ...


class AgentRunner(Protocol):
    def self_test(self) -> HealthReport:
        """Signed in, no paid credential, no built-in tools reachable."""
        ...

    def run(self, spec: SessionSpec, on_event: Listener) -> SessionResult: ...
    def stop(self) -> None: ...


class TextHelper(Protocol):
    def complete(self, job: TextJob) -> str | Unavailable: ...


class Store(Protocol):
    def add_project(self, project: ProjectId, name: str, path: str) -> None: ...

    def add_run(
        self,
        run: RunId,
        project: ProjectId,
        status: RunStatus,
        tasks: Mapping[TaskId, TaskStatus],
        events: Sequence[Event],
    ) -> StateVersion:
        """Create a run at version 1, with its first events, in one transaction."""
        ...

    def append(self, events: Sequence[Event], change: StateChange) -> StateVersion:
        """Write events and the state change in one transaction; return the new version.

        Raises `StaleState` if `change.expected_version` is set and out of date.
        Every text value is redacted before it is written (SEC-11).
        """
        ...

    def load_run(self, run_id: RunId) -> RunRecord: ...
    def load_events(self, run_id: RunId) -> Sequence[Event]: ...
    def list_projects(self) -> Sequence[ProjectSummary]: ...
    def update_project_path(self, project_id: ProjectId, new_path: str) -> ProjectSummary: ...
    def project_settings(self, project_id: ProjectId) -> Mapping[str, str]: ...
    def set_project_settings(self, project_id: ProjectId, values: Mapping[str, str]) -> None: ...
    def forget_project_preview(self, project_id: ProjectId) -> ForgetPreview: ...
    def forget_project(self, project_id: ProjectId) -> ForgetPreview: ...
    def list_runs(self, project_id: ProjectId) -> Sequence[RunRecord]: ...

    def add_approval(
        self,
        approval_id: ApprovalId,
        run_id: RunId,
        kind: ApprovalKind,
        title: str,
        rendered_text: str,
        content_hash: ApprovalHash,
    ) -> None: ...

    def list_approvals(self, run_id: RunId) -> Sequence[ApprovalRecord]: ...

    def decide_approval(
        self,
        approval_id: ApprovalId,
        presented_hash: str,
        decision: Decision,
        *,
        run_id: RunId | None = None,
        expected_version: StateVersion | None = None,
        note: str = "",
    ) -> ApprovalRecord: ...


class ProjectRepo(Protocol):
    def tip(self) -> CommitId: ...
    def worktree_commit(self) -> CommitId | None: ...
    def stage_candidate(self, files: ValidatedTree, attempt: AttemptId) -> CommitId: ...

    def accept(self, candidate: CommitId, expected_tip: CommitId) -> None:
        """Move the branch only if it is still at `expected_tip` (compare-and-swap)."""
        ...

    def rollback(self, to: CommitId) -> RefName:
        """Move back to `to`; return the ref that keeps the old tip."""
        ...

    def archive(self, commit: CommitId) -> bytes: ...
    def inspect(self, known_tip: CommitId | None = None) -> RepoInspection: ...
    def keep(self, author_name: str, author_email: str) -> CommitId: ...
    def set_aside(self, last_accepted: CommitId) -> RefName: ...
    def finish_worktree_sync(self) -> None: ...


class PageReader(Protocol):
    """Reads one public web page for the research session (S4.2, ADR-023).

    Limits are about where it connects and how much it reads, never about a
    page's topic or words. A refused or failed read is a `PageRefused` result.
    """

    def read(self, url: str) -> PageResult: ...


class PackageIndex(Protocol):
    """Reads public facts about one package: PyPI metadata and OSV advisories.

    Never raises: facts that cannot be read come back with `error` set.
    """

    def facts(self, name: str) -> PackageFacts: ...


class Advisories(Protocol):
    """Known vulnerabilities of one exact package version (OSV), for the handover audit (B7).

    Returns the advisory ids and an error ("" when the answer is complete). Never raises.
    """

    def known(self, ecosystem: str, name: str, version: str) -> tuple[tuple[str, ...], str]: ...


class SkillLibrary(Protocol):
    """Approved skills stored by content hash, plus the user's settings (S4.1, ADR-022)."""

    def cards(self) -> Sequence[SkillCard]: ...
    def settings(self) -> Sequence[SkillSetting]: ...

    def add(self, files: Mapping[str, bytes], card: SkillCard) -> None:
        """Store an approved skill. Raise if `files` do not hash to `card.content_hash`."""
        ...

    def set_mode(self, setting: SkillSetting) -> None: ...
    def remove(self, name: str) -> None: ...

    def load(self, skill: SkillRef) -> SkillBody:
        """Return `SKILL.md`. Raise `SkillAltered` if the stored copy changed since approval."""
        ...

    def files(self, skill: SkillRef) -> Mapping[str, bytes]:
        """All of the skill's files, with the same hash check as `load`."""
        ...


__all__ = [
    "Advisories",
    "AgentRunner",
    "PackageIndex",
    "PageReader",
    "ProjectRepo",
    "Sandbox",
    "SandboxProvider",
    "SkillLibrary",
    "Store",
    "TextHelper",
]
