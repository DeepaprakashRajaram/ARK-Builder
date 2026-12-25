"""Tests for every row of ARCHITECTURE §6.1 in `ark.domain.recovery` (S1.5)."""

from __future__ import annotations

from ark.domain.ids import AttemptId, CommitId
from ark.domain.recovery import RecoveryActionKind, RecoveryFacts, decide_recovery
from ark.domain.values import RepoInspection


def _clean_insp(tip: str = "aaa", worktree: str = "aaa") -> RepoInspection:
    return RepoInspection(
        tip=CommitId(tip),
        worktree_commit=CommitId(worktree),
        unknown_commits=False,
        edited=(),
        added=(),
        deleted=(),
        ignored=(),
    )


def test_row_project_directory_missing() -> None:
    action = decide_recovery(RecoveryFacts(project_dir_exists=False))
    assert action.kind == RecoveryActionKind.MARK_PROJECT_MISSING


def test_row_unknown_commits_or_user_edits() -> None:
    insp_commit = RepoInspection(
        tip=CommitId("bbb"),
        worktree_commit=CommitId("bbb"),
        unknown_commits=True,
        edited=(),
        added=(),
        deleted=(),
        ignored=(),
    )
    assert decide_recovery(RecoveryFacts(True, insp_commit)).kind == (
        RecoveryActionKind.PAUSE_FOR_USER_EDITS
    )

    insp_edit = RepoInspection(
        tip=CommitId("aaa"),
        worktree_commit=CommitId("aaa"),
        unknown_commits=False,
        edited=("main.py",),
        added=(),
        deleted=(),
        ignored=(),
    )
    assert decide_recovery(RecoveryFacts(True, insp_edit)).kind == (
        RecoveryActionKind.PAUSE_FOR_USER_EDITS
    )


def test_row_branch_moved_no_task_done_event() -> None:
    action = decide_recovery(
        RecoveryFacts(
            project_dir_exists=True,
            inspection=_clean_insp(tip="cand1", worktree="prev"),
            candidate_commit=CommitId("cand1"),
            candidate_verified=True,
            task_done_recorded=False,
        )
    )
    assert action.kind == RecoveryActionKind.RECORD_TASK_DONE
    assert action.needs_worktree_sync is True


def test_row_verified_branch_not_moved() -> None:
    action = decide_recovery(
        RecoveryFacts(
            project_dir_exists=True,
            inspection=_clean_insp(tip="prev", worktree="prev"),
            candidate_commit=CommitId("cand1"),
            candidate_verified=True,
            task_done_recorded=False,
        )
    )
    assert action.kind == RecoveryActionKind.REPEAT_ACCEPT
    assert action.needs_worktree_sync is False


def test_row_candidate_exists_no_verdict() -> None:
    action = decide_recovery(
        RecoveryFacts(
            project_dir_exists=True,
            inspection=_clean_insp(),
            candidate_commit=CommitId("cand1"),
            candidate_verified=False,
        )
    )
    assert action.kind == RecoveryActionKind.REVERIFY_CANDIDATE


def test_row_session_started_no_result() -> None:
    action = decide_recovery(
        RecoveryFacts(
            project_dir_exists=True,
            inspection=_clean_insp(),
            attempt_in_progress=AttemptId("att-1"),
            session_started_without_result=True,
        )
    )
    assert action.kind == RecoveryActionKind.CHARGE_FULL_CAP_AND_RESTART


def test_row_attempt_in_progress() -> None:
    action = decide_recovery(
        RecoveryFacts(
            project_dir_exists=True,
            inspection=_clean_insp(),
            attempt_in_progress=AttemptId("att-1"),
            session_started_without_result=False,
        )
    )
    assert action.kind == RecoveryActionKind.DISCARD_SANDBOX_AND_RESTART


def test_clean_state_needs_no_action() -> None:
    action = decide_recovery(
        RecoveryFacts(
            project_dir_exists=True,
            inspection=_clean_insp(),
            candidate_commit=CommitId("aaa"),
            candidate_verified=True,
            task_done_recorded=True,
        )
    )
    assert action.kind == RecoveryActionKind.NONE
