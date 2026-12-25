"""Pure recovery decision table covering ARCHITECTURE §6.1 (S1.5)."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from .ids import AttemptId, CommitId
from .values import RepoInspection


class RecoveryActionKind(StrEnum):
    """Action ARK takes on resume for each row of ARCHITECTURE §6.1."""

    MARK_PROJECT_MISSING = "mark_project_missing"
    PAUSE_FOR_USER_EDITS = "pause_for_user_edits"
    RECORD_TASK_DONE = "record_task_done"
    REPEAT_ACCEPT = "repeat_accept"
    REVERIFY_CANDIDATE = "reverify_candidate"
    CHARGE_FULL_CAP_AND_RESTART = "charge_full_cap_and_restart"
    DISCARD_SANDBOX_AND_RESTART = "discard_sandbox_and_restart"
    NONE = "none"


@dataclass(frozen=True)
class RecoveryFacts:
    """Observed store and repository facts used to decide resume recovery."""

    project_dir_exists: bool
    inspection: RepoInspection | None = None
    attempt_in_progress: AttemptId | None = None
    session_started_without_result: bool = False
    candidate_commit: CommitId | None = None
    candidate_verified: bool = False
    task_done_recorded: bool = False


@dataclass(frozen=True)
class RecoveryAction:
    """Pure recovery decision returned by `decide_recovery`."""

    kind: RecoveryActionKind
    reason: str
    needs_worktree_sync: bool = False


def decide_recovery(facts: RecoveryFacts) -> RecoveryAction:
    """Map observed store/Git facts to the §6.1 recovery action."""
    if not facts.project_dir_exists:
        return RecoveryAction(
            RecoveryActionKind.MARK_PROJECT_MISSING,
            "project directory is missing or moved",
        )

    insp = facts.inspection
    needs_sync = insp is not None and insp.worktree_commit != insp.tip

    if insp is not None and (
        insp.unknown_commits or insp.edited or insp.added or insp.deleted or insp.unsaveable
    ):
        # If the branch moved during accept/rollback before worktree synced, do not misclassify
        # ARK's own pending worktree sync as a user edit when unknown_commits is False and no
        # separate user edit was flagged; otherwise pause for the user.
        return RecoveryAction(
            RecoveryActionKind.PAUSE_FOR_USER_EDITS,
            "repository has commits or working-tree changes ARK does not know",
            needs_worktree_sync=needs_sync,
        )

    if facts.candidate_verified and not facts.task_done_recorded:
        if (
            insp is not None
            and facts.candidate_commit is not None
            and insp.tip == facts.candidate_commit
        ):
            return RecoveryAction(
                RecoveryActionKind.RECORD_TASK_DONE,
                "branch already moved to verified candidate; record task done",
                needs_worktree_sync=needs_sync,
            )
        return RecoveryAction(
            RecoveryActionKind.REPEAT_ACCEPT,
            "candidate is verified but branch has not moved; repeat accept",
            needs_worktree_sync=needs_sync,
        )

    if facts.candidate_commit is not None and not facts.candidate_verified:
        return RecoveryAction(
            RecoveryActionKind.REVERIFY_CANDIDATE,
            "candidate commit exists without a verdict; verify again",
            needs_worktree_sync=needs_sync,
        )

    if facts.session_started_without_result:
        return RecoveryAction(
            RecoveryActionKind.CHARGE_FULL_CAP_AND_RESTART,
            "model session started with no result; charge full point cap and restart attempt",
            needs_worktree_sync=needs_sync,
        )

    if facts.attempt_in_progress is not None:
        return RecoveryAction(
            RecoveryActionKind.DISCARD_SANDBOX_AND_RESTART,
            "attempt was in progress; discard sandbox and restart attempt",
            needs_worktree_sync=needs_sync,
        )

    return RecoveryAction(
        RecoveryActionKind.NONE,
        "no pending recovery required",
        needs_worktree_sync=needs_sync,
    )
