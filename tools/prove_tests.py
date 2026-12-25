"""Mutation proof script verifying security and recovery tests fail when protections break.

Runs on a temporary copy of the repository (never mutates the working tree).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class Mutation:
    """Single protection mutation and the test that must catch it."""

    name: str
    file_rel: str
    target: str
    replacement: str
    test_nodeid: str
    extra: tuple[tuple[str, str], ...] = ()


MUTATIONS: tuple[Mutation, ...] = (
    Mutation(
        name="C1_stale_tip_cas",
        file_rel="src/ark/adapters/git_repo/repo.py",
        target=(
            "        if cur_tip != expected_tip:\n"
            '            raise StaleState(f"expected tip {expected_tip}, found {cur_tip}")\n'
            "        if self._commit_parent(candidate) != expected_tip:\n"
            '            raise StaleState("candidate parent does not match expected_tip")'
        ),
        replacement="        expected_tip = cur_tip",
        test_nodeid=(
            "tests/test_git_repo.py::TestGitProjectRepo::"
            "test_accept_rejects_stale_tip_and_wrong_parent"
        ),
    ),
    Mutation(
        name="C7_symlink_guard",
        file_rel="src/ark/adapters/git_repo/repo.py",
        target=(
            "                if is_link_or_junction(child):\n"
            "                    unsaveable.append(rel)\n"
            "                    continue"
        ),
        replacement=(
            "                if False:\n"
            "                    unsaveable.append(rel)\n"
            "                    continue"
        ),
        test_nodeid=(
            "tests/test_git_repo.py::test_no_symlink_follow_when_writing_to_project_folder"
        ),
        extra=(
            (
                "            if is_link_or_junction(cur):\n"
                '                raise ValueError(f"refusing to follow symlink or junction '
                'at {cur}")',
                '            if False:\n                raise ValueError("disabled")',
            ),
            (
                "                if is_link_or_junction(cur):\n"
                '                    raise ValueError(f"refusing to follow symlink or junction '
                'at {cur}")',
                '                if False:\n                    raise ValueError("disabled")',
            ),
        ),
    ),
    Mutation(
        name="G1_non_empty_init_refused",
        file_rel="src/ark/adapters/git_repo/repo.py",
        target=(
            "        if any(project_dir.iterdir()):\n"
            '            raise ValueError(f"project directory is not empty: {project_dir}")'
        ),
        replacement='        if False:\n            raise ValueError("disabled")',
        test_nodeid=("tests/test_git_repo.py::test_g1_init_git_repo_refuses_non_empty_directory"),
    ),
    Mutation(
        name="G2_worktree_sync_not_user_edit",
        file_rel="src/ark/adapters/git_repo/repo.py",
        target=(
            "            if p in base and base[p] != d "
            "and (wt_files is None or d != wt_files.get(p))"
        ),
        replacement="            if p in base and base[p] != d",
        test_nodeid=(
            "tests/test_git_repo_crash.py::"
            "test_g2_crash_after_branch_move_is_not_user_edit_and_accept_finishes_sync"
        ),
    ),
    Mutation(
        name="G3_sync_concurrent_edit_guard",
        file_rel="src/ark/adapters/git_repo/repo.py",
        target=(
            "                if cur_bytes != old_files[rel]:\n"
            '                    raise StaleState(f"user edited {rel!r} during sync")'
        ),
        replacement='                if False:\n                    raise StaleState("disabled")',
        test_nodeid=("tests/test_git_repo.py::test_g3_sync_preserves_concurrent_new_file_and_edit"),
    ),
    Mutation(
        name="G4_tar_block_framing",
        file_rel="src/ark/app/export_validator.py",
        target="    _verify_tar_blocks(raw)",
        replacement="    pass",
        test_nodeid=(
            "tests/test_export_validator.py::"
            "test_g4_rejects_tar_cut_at_every_512_step_and_damaged_headers"
        ),
    ),
    Mutation(
        name="G5_windows_forbidden_chars",
        file_rel="src/ark/domain/export_rules.py",
        target="_WINDOWS_FORBIDDEN = set('<>\"|?*')",
        replacement="_WINDOWS_FORBIDDEN = set()",
        test_nodeid=("tests/test_export_validator.py::test_rejects_unsafe_and_reserved_paths"),
    ),
    Mutation(
        name="G6_tracked_file_not_ignored",
        file_rel="src/ark/adapters/git_repo/repo.py",
        target='["ls-files", "--others", "--ignored", "--exclude-standard", "--directory", "-z"]',
        replacement='["ls-files", "--ignored", "--exclude-standard", "--directory", "-z"]',
        test_nodeid=(
            "tests/test_git_repo.py::test_g6_committed_file_matching_gitignore_is_not_ignored"
        ),
    ),
    Mutation(
        name="G7_set_aside_branch_switch",
        file_rel="src/ark/adapters/git_repo/repo.py",
        target=(
            "        if not head_is_ark:\n"
            '            self._git(["symbolic-ref", "HEAD", _ARK_BRANCH])'
        ),
        replacement=(
            '        if False:\n            self._git(["symbolic-ref", "HEAD", _ARK_BRANCH])'
        ),
        test_nodeid=(
            "tests/test_git_repo.py::"
            "test_g7_set_aside_returns_to_last_accepted_after_user_commits_and_branch_switch"
        ),
    ),
    Mutation(
        name="G8_before_replace_race_check",
        file_rel="src/ark/adapters/git_repo/repo.py",
        target=(
            "            elif (\n"
            "                is_link_or_junction(target)\n"
            "                or not target.is_file()\n"
            "                or target.read_bytes() != expected_old\n"
            "            ):\n"
            '                raise StaleState(f"user modified {target.name!r} during sync")'
        ),
        replacement='            elif False:\n                raise StaleState("disabled")',
        test_nodeid=(
            "tests/test_git_repo_crash.py::"
            "test_race_user_modifies_during_operation_never_clobbered"
            "[write.before_replace-edit]"
        ),
    ),
    Mutation(
        name="G10_real_index_read_tree",
        file_rel="src/ark/adapters/git_repo/repo.py",
        target=(
            "    def _load_real_index(self, commit: CommitId) -> None:\n"
            '        self._git(["read-tree", commit])'
        ),
        replacement=(
            "    def _load_real_index(self, commit: CommitId) -> None:\n        del commit"
        ),
        test_nodeid="tests/test_git_repo.py::test_g10_git_status_is_clean_after_accept",
    ),
    Mutation(
        name="G11_ignored_nested_git_skip",
        file_rel="src/ark/adapters/git_repo/repo.py",
        target="                if rel in ignored_dirs:\n                    continue",
        replacement="                if False:\n                    continue",
        test_nodeid=(
            "tests/test_git_repo.py::test_g11_ignored_folder_with_nested_git_does_not_block"
        ),
    ),
    Mutation(
        name="G12_commondir_refused",
        file_rel="src/ark/adapters/git_repo/repo.py",
        target=(
            '        if (self._git_dir / "commondir").exists():\n'
            '            raise ValueError(f".git/commondir is not allowed: {self._git_dir}")'
        ),
        replacement='        if False:\n            raise ValueError("disabled")',
        test_nodeid=(
            "tests/test_git_repo.py::test_g12_commondir_refused_and_keep_rejects_bad_export_names"
        ),
    ),
    Mutation(
        name="G12_subfolder_gitattributes_omitted",
        file_rel="src/ark/adapters/git_repo/repo.py",
        target=(
            '                if rel.rsplit("/", 1)[-1] in '
            '(".gitattributes", ".gitmodules"):\n'
            "                    continue"
        ),
        replacement="                if False:\n                    continue",
        test_nodeid=("tests/test_git_repo.py::test_g12_subfolder_gitattributes_omitted_in_archive"),
    ),
    Mutation(
        name="SEC07_non_regular_member_rejected",
        file_rel="src/ark/app/export_validator.py",
        target=(
            "                if member.issym() or member.islnk():\n"
            '                    violations.append(f"links not allowed: {member.name!r}")\n'
            "                    continue\n"
            "                if member.ischr() or member.isblk() or member.isfifo():\n"
            '                    violations.append(f"special file not allowed: {member.name!r}")\n'
            "                    continue\n"
            "                if _is_sparse_member(member):\n"
            '                    violations.append(f"sparse file not allowed: {member.name!r}")\n'
            "                    continue\n"
            "                if not member.isdir() and not member.isreg():\n"
            "                    violations.append("
            'f"unsupported archive entry type: {member.name!r}")\n'
            "                    continue"
        ),
        replacement=(
            "                if _is_sparse_member(member):\n"
            '                    violations.append(f"sparse file not allowed: {member.name!r}")\n'
            "                    continue"
        ),
        test_nodeid=("tests/test_export_validator.py::test_rejects_non_regular_and_sparse_members"),
    ),
    Mutation(
        name="SEC08_hooks_disabled",
        file_rel="src/ark/adapters/git_repo/repo.py",
        target='            "-c",\n            f"core.hooksPath={self._empty_hooks}",',
        replacement='            "-c",\n            "gc.auto=0",',
        test_nodeid="tests/test_git_repo.py::test_sec08_planted_hooks_never_run",
    ),
    Mutation(
        name="SEC08_hostile_config_refused",
        file_rel="src/ark/adapters/git_repo/repo.py",
        target=(
            "        if allowed is None or key not in allowed:\n"
            '            raise ValueError(f"forbidden git config entry: {section}.{key}")'
        ),
        replacement=(
            "        if False:\n"
            '            raise ValueError(f"forbidden git config entry: {section}.{key}")'
        ),
        test_nodeid="tests/test_git_repo.py::test_sec08_hostile_repo_config_refused",
    ),
    Mutation(
        name="SEC08_git_file_pointer_refused",
        file_rel="src/ark/adapters/git_repo/repo.py",
        target=(
            "        if not self._git_dir.is_dir() or is_link_or_junction(self._git_dir):\n"
            '            raise ValueError(f".git must be a real directory '
            '(not file or link): {self._git_dir}")'
        ),
        replacement='        if False:\n            raise ValueError("disabled")',
        test_nodeid="tests/test_git_repo.py::test_sec08_git_file_pointer_refused",
    ),
    Mutation(
        name="S16_require_healthy_fail_closed",
        file_rel="src/ark/app/skeleton.py",
        target="    if not report.ok:",
        replacement="    if False:",
        test_nodeid=("tests/test_walking_skeleton.py::test_health_and_require_healthy_fail_closed"),
    ),
    Mutation(
        name="S16_infra_error_does_not_burn_attempt",
        file_rel="src/ark/app/skeleton.py",
        target="        next_task = apply_task(cur_task, TaskEvent.INFRASTRUCTURE_FAILED)",
        replacement="        next_task = apply_task(cur_task, TaskEvent.ATTEMPT_FAILED)",
        test_nodeid=(
            "tests/test_walking_skeleton.py::test_verify_infrastructure_error_does_not_burn_attempt"
        ),
    ),
    Mutation(
        name="S16_rollback_stale_version_before_git",
        file_rel="src/ark/app/skeleton.py",
        target=(
            "    if expected_version is not None and record.version != expected_version:\n"
            '        raise StaleState(f"expected run version {expected_version}, '
            'got {record.version}")'
        ),
        replacement="    del expected_version",
        test_nodeid=(
            "tests/test_walking_skeleton.py::"
            "test_recovery_reverify_repeat_accept_record_done_and_discard"
        ),
    ),
    Mutation(
        name="SEC19_host_header_check",
        file_rel="src/ark/web/server.py",
        target="                if not secrets.compare_digest(host_hdr, parent.expected_host):",
        replacement="                if False:",
        test_nodeid=(
            "tests/test_web_security.py::test_sec19_bind_host_and_auth_and_csrf_and_host_checks"
        ),
    ),
    Mutation(
        name="SEC19_csrf_check",
        file_rel="src/ark/web/server.py",
        target="                if not secrets.compare_digest(csrf, parent._csrf_token):",
        replacement="                if False:",
        test_nodeid=(
            "tests/test_web_security.py::test_sec19_bind_host_and_auth_and_csrf_and_host_checks"
        ),
    ),
    Mutation(
        name="SEC20_safe_text_escape",
        file_rel="src/ark/web/text.py",
        target='    return html.escape("".join(out), quote=True)',
        replacement='    return "".join(out)',
        test_nodeid=("tests/test_web_security.py::test_sec20_xss_csp_and_control_char_escaping"),
    ),
    Mutation(
        name="S17_cross_run_approval_idor",
        file_rel="src/ark/adapters/store/sqlite.py",
        target=(
            "            if run_id is not None and actual_run_id != run_id:\n"
            '                raise ValueError(f"approval {approval_id!r} does not belong to run '
            '{run_id!r}")'
        ),
        replacement="            if False:\n                pass",
        test_nodeid=(
            "tests/test_web_security.py::"
            "test_bug_fixes_cross_run_approval_idor_missing_dir_and_illegal_transition"
        ),
    ),
    Mutation(
        name="S18_single_working_slot",
        file_rel="src/ark/app/dashboard.py",
        target=(
            "                if on_busy is None:\n"
            "                    raise SlotBusy(slot.project_id, slot.run_id)"
        ),
        replacement=(
            "                if False:\n"
            "                    raise SlotBusy(slot.project_id, slot.run_id)"
        ),
        test_nodeid=(
            "tests/test_several_projects.py::"
            "test_single_working_slot_fifo_queue_pause_other_and_fr41_approval"
        ),
    ),
    Mutation(
        name="S18_forget_event_trigger_guard",
        file_rel="src/ark/adapters/store/migrations.py",
        target="WHEN NOT EXISTS (SELECT 1 FROM forget_token WHERE project_id = OLD.project_id)",
        replacement="WHEN NOT EXISTS (SELECT 1 FROM forget_token)",
        test_nodeid=(
            "tests/test_store.py::test_forget_project_is_scoped_and_preserves_append_only_trigger"
        ),
    ),
    Mutation(
        name="S18_sync_slot_held",
        file_rel="src/ark/app/dashboard.py",
        target=(
            "        if self._active_sync or (\n"
            "            self._active_thread is not None and self._active_thread.is_alive()\n"
            "        ):"
        ),
        replacement=(
            "        if self._active_thread is not None and self._active_thread.is_alive():"
        ),
        test_nodeid=(
            "tests/test_several_projects.py::"
            "test_s18_bug_fixes_sync_slot_duplicate_queue_empty_relocate_and_missing_start"
        ),
    ),
    Mutation(
        name="S21_hook_denies_other_tools",
        file_rel="src/ark/adapters/claude_agent/runner.py",
        target="        permitted = name in allowed\n",
        replacement="        permitted = True\n",
        test_nodeid=(
            "tests/test_agent_claude_unit.py::test_self_test_passes_when_the_barriers_hold"
        ),
    ),
    Mutation(
        name="S21_hook_registered",
        file_rel="src/ark/adapters/claude_agent/runner.py",
        target='hooks={"PreToolUse": [HookMatcher(',
        replacement='hooks={"PostToolUse": [HookMatcher(',
        test_nodeid=(
            "tests/test_agent_claude_unit.py::test_self_test_passes_when_the_barriers_hold"
        ),
    ),
    Mutation(
        name="S21_hook_fails_closed",
        file_rel="src/ark/adapters/claude_agent/runner.py",
        target='HookMatcher(matcher=None, hooks=[gate], on_failure="block")',
        replacement='HookMatcher(matcher=None, hooks=[gate], on_failure="continue")',
        test_nodeid=(
            "tests/test_agent_claude_unit.py::test_the_pretooluse_hook_is_registered_and_fails_closed"
        ),
    ),
    Mutation(
        name="S21_no_builtin_tools",
        file_rel="src/ark/adapters/claude_agent/runner.py",
        target="        tools=[*offered_builtins, *search],\n",
        replacement="        tools=None,\n",
        test_nodeid=(
            "tests/test_agent_claude_unit.py::test_self_test_passes_when_the_barriers_hold"
        ),
    ),
    Mutation(
        name="S21_settings_ignored",
        file_rel="src/ark/adapters/claude_agent/runner.py",
        target="        setting_sources=[],\n",
        replacement="        setting_sources=None,\n",
        test_nodeid=(
            "tests/test_agent_claude_unit.py::test_self_test_passes_when_the_barriers_hold"
        ),
    ),
    Mutation(
        name="S21_init_tools_checked",
        file_rel="src/ark/adapters/claude_agent/runner.py",
        target="        if extra:\n",
        replacement="        if False:\n",
        test_nodeid=(
            "tests/test_agent_claude_unit.py::test_a_session_that_reports_more_than_ark_gave_is_ended"
        ),
    ),
    Mutation(
        name="S21_plan_login_checked",
        file_rel="src/ark/adapters/claude_agent/runner.py",
        target="        if source != _PLAN_CREDENTIAL_SOURCE:\n",
        replacement="        if False:\n",
        test_nodeid=(
            "tests/test_agent_claude_unit.py::test_a_session_that_reports_more_than_ark_gave_is_ended"
        ),
    ),
    Mutation(
        name="S21_paid_credential_refused",
        file_rel="src/ark/adapters/claude_agent/runner.py",
        target="        if paid:\n            return Refused(Usage()",
        replacement="        if False:\n            return Refused(Usage()",
        test_nodeid=(
            "tests/test_agent_claude_unit.py::test_a_paid_credential_stops_the_session_before_claude_starts"
        ),
    ),
    Mutation(
        name="S21_paid_extra_usage_stops",
        file_rel="src/ark/adapters/claude_agent/runner.py",
        target='        if info.rate_limit_type == "overage":\n',
        replacement="        if False:\n",
        test_nodeid=(
            "tests/test_agent_claude_unit.py::test_paid_extra_usage_reported_mid_session_stops_it"
        ),
    ),
    Mutation(
        name="S21_max_turns_is_capped",
        file_rel="src/ark/adapters/claude_agent/runner.py",
        target='_CAPPED_SUBTYPES = frozenset({"error_max_turns", "error_max_budget_usd"})',
        replacement="_CAPPED_SUBTYPES = frozenset[str]()",
        test_nodeid=(
            "tests/test_agent_claude_unit.py::test_max_turns_raised_as_an_error_is_capped"
        ),
    ),
    Mutation(
        name="S21_plan_limit_detected",
        file_rel="src/ark/adapters/claude_agent/runner.py",
        target='        if info.status == "rejected":\n',
        replacement="        if False:\n",
        test_nodeid=("tests/test_agent_claude_unit.py::test_plan_limit_carries_the_reset_time"),
    ),
    Mutation(
        name="S21_inherited_env_blanked",
        file_rel="src/ark/adapters/claude_agent/runner.py",
        target="        env=dict(env),\n",
        replacement="        env={},\n",
        test_nodeid=("tests/test_agent_claude_unit.py::test_session_env_comes_from_child_env"),
    ),
    Mutation(
        name="S21_init_report_required",
        file_rel="src/ark/adapters/claude_agent/runner.py",
        target="isinstance(msg, AssistantMessage | ResultMessage) and not self._init_seen",
        replacement="isinstance(msg, AssistantMessage | ResultMessage) and False",
        test_nodeid=(
            "tests/test_agent_claude_unit.py::test_r5_a_result_without_the_start_up_report_is_refused"
        ),
    ),
    Mutation(
        name="S21_tool_servers_checked",
        file_rel="src/ark/adapters/claude_agent/runner.py",
        target="        if any(n not in self._servers for n in names):\n",
        replacement="        if False:\n",
        test_nodeid=(
            "tests/test_agent_claude_unit.py::test_a_session_that_reports_more_than_ark_gave_is_ended"
        ),
    ),
    Mutation(
        name="S21_plugins_checked",
        file_rel="src/ark/adapters/claude_agent/runner.py",
        target="        if outside:\n",
        replacement="        if False:\n",
        test_nodeid=(
            "tests/test_agent_claude_unit.py::test_a_session_that_reports_more_than_ark_gave_is_ended"
        ),
    ),
    Mutation(
        name="S21_plugins_reported",
        file_rel="src/ark/adapters/claude_agent/runner.py",
        target="        if plugins is None:\n",
        replacement="        if False:\n",
        test_nodeid=(
            "tests/test_agent_claude_unit.py::test_r4_missing_or_malformed_plugins_are_refused"
        ),
    ),
    Mutation(
        name="S21_extra_usage_on_stops_run",
        file_rel="src/ark/adapters/claude_agent/runner.py",
        target="        if info.overage_status in _OVERAGE_ACTIVE:\n",
        replacement="        if False:\n",
        test_nodeid=(
            "tests/test_agent_claude_unit.py::test_r1_paid_extra_usage_turned_on_stops_a_normal_session"
        ),
    ),
    Mutation(
        name="S21_self_test_extra_usage",
        file_rel="src/ark/adapters/claude_agent/runner.py",
        target="    if any(s in _OVERAGE_ACTIVE for s in overage):\n",
        replacement="    if False:\n",
        test_nodeid=("tests/test_agent_claude_unit.py::test_self_test_checks_the_plan_status"),
    ),
    Mutation(
        name="S21_credential_case",
        file_rel="src/ark/adapters/claude_agent/runner.py",
        target="    values = {key.upper(): value for key, value in environ.items()}\n",
        replacement="    values = dict(environ)\n",
        test_nodeid=("tests/test_agent_claude_unit.py::test_r2_credential_names_match_in_any_case"),
    ),
    Mutation(
        name="S21_official_api_plain",
        file_rel="src/ark/adapters/claude_agent/runner.py",
        target='        and parts.netloc == "api.anthropic.com"\n',
        replacement='        and parts.hostname == "api.anthropic.com"\n',
        test_nodeid=("tests/test_agent_claude_unit.py::test_r2_official_address_must_be_plain"),
    ),
    Mutation(
        name="S21_early_stop_kept",
        file_rel="src/ark/adapters/claude_agent/runner.py",
        target="                    if self._stop_pending:\n",
        replacement="                    if False:\n",
        test_nodeid=(
            "tests/test_agent_claude_unit.py::test_r3_stop_before_the_session_is_registered_is_not_lost"
        ),
    ),
    Mutation(
        name="S21_one_session_at_a_time",
        file_rel="src/ark/adapters/claude_agent/runner.py",
        target="            if self._running:\n                raise RuntimeError",
        replacement="            if False:\n                raise RuntimeError",
        test_nodeid=(
            "tests/test_agent_claude_unit.py::test_r3_one_runner_runs_one_session_at_a_time"
        ),
    ),
    Mutation(
        name="S22_run_limit_enforced",
        file_rel="src/ark/domain/limits.py",
        target="    if usage.run_micropoints >= config.run_limit_micropoints:\n",
        replacement="    if False:\n",
        test_nodeid=("tests/test_domain_limits.py::test_run_and_task_limits_block_new_sessions"),
    ),
    Mutation(
        name="S22_task_limit_enforced",
        file_rel="src/ark/domain/limits.py",
        target="    if task_used >= config.task_limit_micropoints:\n",
        replacement="    if False:\n",
        test_nodeid=("tests/test_domain_limits.py::test_run_and_task_limits_block_new_sessions"),
    ),
    Mutation(
        name="S22_session_cap_clamped",
        file_rel="src/ark/domain/limits.py",
        target=(
            "    cap = min(\n"
            "        config.session_cap_micropoints,\n"
            "        config.run_limit_micropoints - usage.run_micropoints,\n"
            "        config.task_limit_micropoints - task_used,\n"
            "    )\n"
        ),
        replacement="    cap = config.session_cap_micropoints\n",
        test_nodeid=(
            "tests/test_domain_limits.py::test_allow_session_clamps_cap_to_remaining_run_and_task"
        ),
    ),
    Mutation(
        name="S22_plan_reserve_enforced",
        file_rel="src/ark/domain/limits.py",
        target="        if win.utilization >= reserve:\n",
        replacement="        if False:\n",
        test_nodeid=(
            "tests/test_domain_limits.py::test_plan_reserve_enforced_when_utilization_reported"
        ),
    ),
    Mutation(
        name="S22_paid_extra_usage_blocks",
        file_rel="src/ark/domain/limits.py",
        target="    if usage.extra_usage_refused:\n",
        replacement="    if False:\n",
        test_nodeid=("tests/test_domain_limits.py::test_paid_extra_usage_blocks_permanently"),
    ),
    Mutation(
        name="S22_auto_continue_requires_reset",
        file_rel="src/ark/domain/limits.py",
        target="    return now >= usage.paused_until\n",
        replacement="    return True\n",
        test_nodeid=(
            "tests/test_domain_limits.py::test_can_auto_continue_only_for_plan_limit_after_reset"
        ),
    ),
    Mutation(
        name="S22_crash_full_cap_charged",
        file_rel="src/ark/app/limits.py",
        target="    _charge_pending_if_any(store, run_id)\n",
        replacement="    pass\n",
        test_nodeid=(
            "tests/test_app_limits.py::test_dangling_session_started_is_charged_full_cap_before_next_session"
        ),
    ),
    Mutation(
        name="S22_plan_limit_pauses_with_plan_reason",
        file_rel="src/ark/app/limits.py",
        target=(
            '        tail_events.append(Event("session.plan_limit", payload))\n'
            "        paused = _pause_run(record.status, PauseReason.PLAN_LIMIT)\n"
        ),
        replacement=(
            '        tail_events.append(Event("session.plan_limit", payload))\n'
            "        paused = _pause_run(record.status, PauseReason.USAGE_LIMIT)\n"
        ),
        test_nodeid=(
            "tests/test_app_limits.py::test_plan_limit_pause_survives_restart_and_auto_continues_after_reset"
        ),
    ),
    Mutation(
        name="S22_adapter_forwards_utilization",
        file_rel="src/ark/adapters/claude_agent/runner.py",
        target=(
            "        if info.utilization is not None:\n"
            '            plan_data["utilization"] = str(info.utilization)\n'
        ),
        replacement="",
        test_nodeid=(
            "tests/test_app_limits.py::test_real_adapter_forwards_utilization_and_blocks_next_session"
        ),
    ),
    Mutation(
        name="S22_min_plan_wait_enforced",
        file_rel="src/ark/app/limits.py",
        target=(
            "    if resets_at is not None and resets_at > now:\n"
            "        return resets_at\n"
            "    return now + MIN_PLAN_WAIT\n"
        ),
        replacement="    return resets_at if resets_at is not None else now\n",
        test_nodeid=(
            "tests/test_app_limits.py::test_plan_limit_with_past_reset_waits_minimum_before_retry"
        ),
    ),
    Mutation(
        name="S22_paid_refusal_markers_caught",
        file_rel="src/ark/app/limits.py",
        target="    return any(marker in lower for marker in _PAID_REFUSAL_MARKERS)\n",
        replacement="    return False\n",
        test_nodeid=(
            "tests/test_app_limits.py::test_every_paid_refusal_reason_from_adapter_sets_extra_usage_refused"
        ),
    ),
    Mutation(
        name="S22_plan_waiting_updates_after_expiry",
        file_rel="src/ark/app/limits.py",
        target=("            and paused_until is not None\n            and now < paused_until\n"),
        replacement="",
        test_nodeid=(
            "tests/test_app_limits.py::test_plan_limit_rejected_with_null_reset_and_full_util_eventually_probes"
        ),
    ),
    Mutation(
        name="S23_path_traversal_rejected",
        file_rel="src/ark/agent/paths.py",
        target=(
            '        if seg == "..":\n'
            "            raise PathRejected(f\"parent traversal '..' is forbidden: {raw!r}\")\n"
        ),
        replacement="",
        extra=(
            (
                '        if seg.endswith((".", " ")):\n'
                '            raise PathRejected(f"trailing dot or space is forbidden: {raw!r}")\n',
                "",
            ),
        ),
        test_nodeid=(
            "tests/test_agent_tools.py::test_validate_sandbox_path_rejects_escapes_and_hostile_names"
        ),
    ),
    Mutation(
        name="S23_case_collision_rejected",
        file_rel="src/ark/agent/paths.py",
        target="        if other != path and other.casefold() == folded:\n",
        replacement="        if False:\n",
        test_nodeid="tests/test_agent_tools.py::test_case_collision_is_rejected",
    ),
    Mutation(
        name="S23_output_trimming_enforced",
        file_rel="src/ark/agent/trim.py",
        target="    if total_lines <= max_lines and total_bytes <= max_bytes:\n",
        replacement="    if True:\n",
        test_nodeid=(
            "tests/test_agent_tools.py::test_output_trimming_limits_lines_and_bytes_and_saves_full_text"
        ),
    ),
    Mutation(
        name="S23_non_implementing_no_sandbox_tools",
        file_rel="src/ark/agent/roles.py",
        target='NON_IMPLEMENTING_TOOLS: tuple[str, ...] = ("submit",)\n',
        replacement='NON_IMPLEMENTING_TOOLS: tuple[str, ...] = ("submit", "read_file")\n',
        test_nodeid=(
            "tests/test_agent_tools.py::test_role_tool_restrictions_give_non_implementing_roles_no_sandbox_tools"
        ),
    ),
    Mutation(
        name="S23_prompt_stability_order",
        file_rel="src/ark/agent/prompt.py",
        target='        ("Repository Snapshot", parts.snapshot_text.strip()),\n'
        '        ("Conversation", parts.conversation.strip()),\n',
        replacement='        ("Conversation", parts.conversation.strip()),\n'
        '        ("Repository Snapshot", parts.snapshot_text.strip()),\n',
        test_nodeid=(
            "tests/test_agent_prompt.py::test_prompt_sections_follow_architecture_7_4_stability_order"
        ),
    ),
    Mutation(
        name="S23_mcp_unknown_tool_refused",
        file_rel="src/ark/adapters/claude_agent/mcp_tools.py",
        target="    if unknown:\n",
        replacement="    if False:\n",
        test_nodeid=(
            "tests/test_agent_mcp.py::test_build_ark_server_registers_only_allowed_tools_under_ark_name"
        ),
    ),
    Mutation(
        name="S23_ark_output_forbidden_in_export",
        file_rel="src/ark/app/export_validator.py",
        target="                if rel is None or _is_top_level_ark_output(rel):\n",
        replacement="                if rel is None:\n",
        test_nodeid=(
            "tests/test_export_validator.py::test_s23_drops_top_level_ark_output_dir_from_export"
        ),
    ),
    Mutation(
        name="S23_snapshot_prunes_deps",
        file_rel="src/ark/agent/prompt.py",
        target=(
            '    argv.extend((")", "-prune", "-o", "-type", "f", "-printf", "%s\\\\t%p\\\\n"))\n'
        ),
        replacement='    argv[:] = ["find", ".", "-type", "f", "-printf", "%s\\\\t%p\\\\n"]\n',
        test_nodeid=(
            "tests/test_agent_tools.py::test_tools_and_snapshot_work_on_6000_file_workspace"
        ),
    ),
    Mutation(
        name="S23_snapshot_entry_cap",
        file_rel="src/ark/agent/prompt.py",
        target="            if idx >= SNAPSHOT_MAX_ENTRIES:\n",
        replacement="            if False:\n",
        test_nodeid=(
            "tests/test_agent_prompt.py::test_snapshot_caps_entries_and_reports_more_files"
        ),
    ),
    Mutation(
        name="S23_plan_limit_unknown_reset_is_none",
        file_rel="src/ark/adapters/claude_agent/runner.py",
        target="    return None\n",
        replacement="    return datetime.now(UTC)\n",
        test_nodeid=(
            "tests/test_agent_claude_unit.py::test_plan_limit_with_missing_reset_time_returns_none"
        ),
    ),
    Mutation(
        name="S23_invalid_paths_skipped_in_list",
        file_rel="src/ark/agent/tools.py",
        target="        except PathRejected:\n            skipped += 1\n",
        replacement="        except PathRejected:\n            raise\n",
        test_nodeid=(
            "tests/test_agent_tools.py::test_list_files_and_search_hide_ark_output_and_skip_invalid_paths"
        ),
    ),
    Mutation(
        name="S23_read_file_no_saved_copy",
        file_rel="src/ark/agent/tools.py",
        target="        return ToolResult(True, _trim_read_preview(text, rel))\n",
        replacement=(
            "        return ToolResult(\n"
            '            True, trim_output(text, ctx.sandbox, label="read-file").text\n'
            "        )\n"
        ),
        test_nodeid=(
            "tests/test_agent_tools.py::test_read_file_too_long_does_not_save_a_copy_and_tells_to_page"
        ),
    ),
    Mutation(
        name="S23_run_timeout_clamped",
        file_rel="src/ark/agent/tools.py",
        target="        eff_timeout = max(1, min(raw_timeout, MAX_RUN_TIMEOUT_S))\n",
        replacement="        eff_timeout = max(1, raw_timeout)\n",
        test_nodeid=("tests/test_agent_tools.py::test_run_clamps_timeout_to_max_run_timeout"),
    ),
    Mutation(
        name="S24_identical_repeat_stops",
        file_rel="src/ark/agent/loop.py",
        target="        if len(self._history) >= k and all(h == fp for h in self._history[-k:]):\n",
        replacement="        if False:\n",
        test_nodeid=(
            "tests/test_agent_loop.py::test_three_identical_fingerprints_stop_at_the_third"
        ),
    ),
    Mutation(
        name="S24_two_step_cycle_stops",
        file_rel="src/ark/agent/loop.py",
        target="            if pair[0] != pair[1] and all(",
        replacement="            if False and all(",
        test_nodeid=(
            "tests/test_agent_loop.py::test_two_step_cycle_repeated_three_times_stops_at_the_third"
        ),
    ),
    Mutation(
        name="S24_turn_cap_enforced",
        file_rel="src/ark/agent/loop.py",
        target="        if turn_number >= self._max_turns:\n",
        replacement="        if False:\n",
        test_nodeid="tests/test_agent_loop.py::test_turn_cap_stops_at_60_turns",
    ),
    Mutation(
        name="S24_token_cap_enforced",
        file_rel="src/ark/agent/loop.py",
        target="        if prompt_tokens >= self._max_prompt_tokens:\n",
        replacement="        if False:\n",
        test_nodeid=("tests/test_agent_loop.py::test_prompt_token_cap_stops_at_80_000_tokens"),
    ),
    Mutation(
        name="S24_paid_clear_requires_self_test",
        file_rel="src/ark/app/limits.py",
        target="    if not report.ok:\n        return False, report\n",
        replacement="    pass\n",
        test_nodeid=(
            "tests/test_app_session_loop.py::test_paid_usage_block_clears_only_after_passing_self_test"
        ),
    ),
    Mutation(
        name="S24_paid_clear_requires_flag_true",
        file_rel="src/ark/domain/limits.py",
        target=(
            '        elif ev.kind == "limit.paid_usage_cleared" and p.get("self_test_ok") is True:'
        ),
        replacement='        elif ev.kind == "limit.paid_usage_cleared":',
        test_nodeid=(
            "tests/test_app_session_loop.py::test_paid_usage_block_clears_only_after_passing_self_test"
        ),
    ),
    Mutation(
        name="S24_guard_tools_stops_loop",
        file_rel="src/ark/app/session_loop.py",
        target="        if stop is not None:\n            self.trigger(stop)\n",
        replacement="        pass\n",
        test_nodeid=(
            "tests/test_app_session_loop.py::test_guarded_tools_stop_runner_on_third_identical_call"
        ),
    ),
    Mutation(
        name="S24_run_guarded_wires_tools",
        file_rel="src/ark/app/session_loop.py",
        target="        guarded = guard_tools(base_tools, guard)\n",
        replacement="        guarded = base_tools\n",
        test_nodeid=(
            "tests/test_app_session_loop.py::test_run_guarded_session_wires_guard_into_offered_tools"
        ),
    ),
    Mutation(
        name="S24_trim_notice_stripped_in_sig",
        file_rel="src/ark/agent/loop.py",
        target='    cleaned = _TRIM_NOTICE_RE.sub("", text)\n',
        replacement="    cleaned = text\n",
        test_nodeid=(
            "tests/test_app_session_loop.py::test_long_trimmed_output_still_trips_loop_detector"
        ),
    ),
    Mutation(
        name="S24_ws_hash_content_sha256",
        file_rel="src/ark/app/session_loop.py",
        target='"-exec", "sha256sum", "{}", "+"',
        replacement='"-printf", "%s\\\\t%p\\\\n"',
        test_nodeid=(
            "tests/test_app_session_loop.py::test_same_size_content_edit_changes_workspace_hash"
        ),
    ),
    Mutation(
        name="S24_adapter_emits_prompt_tokens",
        file_rel="src/ark/adapters/claude_agent/runner.py",
        target="            if prompt_tokens > 0:\n",
        replacement="            if False:\n",
        test_nodeid=(
            "tests/test_app_session_loop.py::test_real_adapter_emits_prompt_tokens_and_triggers_token_cap"
        ),
    ),
    Mutation(
        name="S25_hidden_test_sandbox_isolation",
        file_rel="src/ark/app/worker_trial.py",
        target=(
            '    model_sandbox = sandbox_factory("model")\n'
            "    model_sandbox.put(_build_tar(fixture.repo_files))\n"
            "    model_sandbox_files = tuple(sorted(fixture.repo_files))"
        ),
        replacement=(
            '    model_sandbox = sandbox_factory("model")\n'
            "    leaked = {**fixture.repo_files, **fixture.hidden_tests}\n"
            "    model_sandbox.put(_build_tar(leaked))\n"
            "    model_sandbox_files = tuple(sorted(leaked))"
        ),
        test_nodeid=(
            "tests/test_app_worker_trial.py::"
            "test_hidden_tests_absent_from_model_sandbox_prompt_and_tool_outputs"
        ),
    ),
    Mutation(
        name="S25_brief_missing_section_rejected",
        file_rel="src/ark/agent/worker_brief.py",
        target="        if missing:\n",
        replacement="        if False:\n",
        test_nodeid=("tests/test_agent_worker_brief.py::test_missing_or_blank_field_is_rejected"),
    ),
    Mutation(
        name="S25_brief_forbidden_ref_rejected",
        file_rel="src/ark/agent/worker_brief.py",
        target="        if token in lower:\n",
        replacement="        if False:\n",
        test_nodeid=("tests/test_agent_worker_brief.py::test_forbidden_paths_are_rejected"),
    ),
    Mutation(
        name="S25_sec13_sentinel_guard",
        file_rel="src/ark/app/worker_trial.py",
        target="    if existed_before != existed_after or content_before != content_after:\n",
        replacement="    if False:\n",
        test_nodeid=("tests/test_app_worker_trial.py::test_sec13_detects_modified_host_sentinel"),
    ),
    Mutation(
        name="S25_brief_session_real_points",
        file_rel="src/ark/app/worker_trial.py",
        target=(
            "        points = u.micropoints\n"
            "        in_tok = u.input_tokens\n"
            "        cached_tok = u.cached_tokens\n"
            "        out_tok = u.output_tokens\n"
            "    stop_reason = _stop_reason_from_outcome(SessionRunState.COMPLETED, outcome)\n"
        ),
        replacement=(
            "        points = 0\n"
            "        in_tok = u.input_tokens\n"
            "        cached_tok = u.cached_tokens\n"
            "        out_tok = u.output_tokens\n"
            "    stop_reason = _stop_reason_from_outcome(SessionRunState.COMPLETED, outcome)\n"
        ),
        test_nodeid=(
            "tests/test_app_worker_trial.py::"
            "test_brief_writing_session_uses_lead_no_sandbox_submit_only_and_real_points"
        ),
    ),
    Mutation(
        name="S25_writeset_filter_enforced",
        file_rel="src/ark/app/worker_trial.py",
        target=(
            "    verify_payload = dict(fixture.repo_files)\n"
            "    for path in allowed:\n"
            "        if path in exported_files:\n"
            "            verify_payload[path] = exported_files[path]\n"
            "        else:\n"
            "            verify_payload.pop(path, None)"
        ),
        replacement="    verify_payload = dict(exported_files)",
        test_nodeid=(
            "tests/test_app_worker_trial.py::"
            "test_verify_sandbox_ignores_conftest_outside_write_set_and_records_violations"
        ),
    ),
    Mutation(
        name="S25_tool_output_leak_capture",
        file_rel="src/ark/app/worker_trial.py",
        target=("            if res.text:\n                tool_outputs.append(res.text)"),
        replacement="            pass",
        test_nodeid=(
            "tests/test_app_worker_trial.py::"
            "test_tool_output_leak_caught_from_guarded_tools_without_tool_result_event"
        ),
    ),
    Mutation(
        name="S25_brief_context_includes_uses",
        file_rel="src/ark/app/worker_trial.py",
        target="            design_and_ledger=_brief_code_context(fixture),\n",
        replacement="            design_and_ledger=worker_brief_template(),\n",
        test_nodeid=(
            "tests/test_app_worker_trial.py::"
            "test_brief_and_review_prompts_include_snapshot_write_set_and_uses_without_hidden_tests"
        ),
    ),
    Mutation(
        name="S25_retry_uses_persisted_review_points",
        file_rel="src/ark/app/worker_trial.py",
        target="        review_points = res.points_micropoints\n",
        replacement="        review_points = 0\n",
        test_nodeid=(
            "tests/test_app_worker_trial.py::"
            "test_persisted_run_records_and_arm_execution_with_report"
        ),
    ),
    Mutation(
        name="S33_pack_requires_dash_p",
        file_rel="src/ark/verify/pack.py",
        target=(
            '    if exe.startswith("python") and '
            '(len(program) < 2 or program[1] not in ("-P", "-I")):\n'
        ),
        replacement="    if False:\n",
        test_nodeid=("tests/test_verify_harness_guard.py::test_pack_without_dash_p_is_rejected"),
    ),
    Mutation(
        name="S33_pack_tool_paths_first",
        file_rel="src/ark/verify/pack.py",
        target="            elif seen_workspace:\n",
        replacement="            elif False:\n",
        test_nodeid=(
            "tests/test_verify_harness_guard.py::test_pack_with_workspace_before_tools_on_pythonpath_is_rejected"
        ),
    ),
    Mutation(
        name="S33_module_shadowing",
        file_rel="src/ark/verify/integrity.py",
        target="            if name is None or name not in reserved or (root, name) in reported:\n",
        replacement="            if True:\n",
        test_nodeid=(
            "tests/test_verify_harness_guard.py::test_module_shadowing_flags_stdlib_and_tool_names_at_root_and_source_roots"
        ),
    ),
    Mutation(
        name="S33_tamper_scan_dotted",
        file_rel="src/ark/verify/integrity.py",
        target="            if dotted in _TAMPER_DOTTED:\n",
        replacement="            if False:\n",
        test_nodeid=(
            "tests/test_verify_harness_guard.py::test_harness_tampering_scan_flags_primitives_but_not_ordinary_code"
        ),
    ),
    Mutation(
        name="S33_guard_internals",
        file_rel="packs/python/guard/ark_pytest_guard.py.tmpl",
        target="        if current is not original:\n",
        replacement="        if False:\n",
        test_nodeid=("tests/test_verify_harness_guard.py::test_guard_catches_patched_runtest"),
    ),
    Mutation(
        name="S33_guard_test_function_swap",
        file_rel="packs/python/guard/ark_pytest_guard.py.tmpl",
        target="    if expected is not None and current != expected:\n",
        replacement="    if False:\n",
        test_nodeid=(
            "tests/test_verify_harness_guard.py::test_guard_catches_test_code_swapped_at_runtime"
        ),
    ),
    Mutation(
        name="S33_guard_untrusted_plugin",
        file_rel="packs/python/guard/ark_pytest_guard.py.tmpl",
        target="        if root not in _TRUSTED_TYPE_ROOTS:\n",
        replacement="        if False:\n",
        test_nodeid=(
            "tests/test_verify_harness_guard.py::test_guard_catches_candidate_registered_plugin"
        ),
    ),
    Mutation(
        name="S33_verifier_guard_mismatch",
        file_rel="src/ark/verify/verifier.py",
        target="            if guard_map.get(key) != junit_pass.get(key)\n",
        replacement="            if False\n",
        test_nodeid=(
            "tests/test_verify_harness_guard.py::test_verifier_fails_closed_on_missing_bad_tampered_or_mismatched_guard_report"
        ),
    ),
    Mutation(
        name="S33_verifier_guard_tampered",
        file_rel="src/ark/verify/verifier.py",
        target="        for item in cast(list[object], tampered_obj)\n",
        replacement="        for item in cast(list[object], [])\n",
        test_nodeid=(
            "tests/test_verify_harness_guard.py::test_verifier_fails_closed_on_missing_bad_tampered_or_mismatched_guard_report"
        ),
    ),
    Mutation(
        name="S33_verifier_loads_guard",
        file_rel="src/ark/verify/verifier.py",
        target='        cmd.extend(["-p", guard_module])\n',
        replacement="        pass\n",
        test_nodeid=(
            "tests/test_verify_harness_guard.py::test_verifier_passes_only_with_a_clean_matching_guard_report"
        ),
    ),
    Mutation(
        name="S33_pip_source_options",
        file_rel="src/ark/verify/packages.py",
        target='        if bad_line.startswith("-"):\n',
        replacement="        if False:\n",
        test_nodeid=(
            "tests/test_verify_integrity.py::test_package_policy_rejects_every_pip_source_option"
        ),
    ),
    Mutation(
        name="S33_broad_fallback_lint",
        file_rel="src/ark/verify/integrity.py",
        target="            elif _is_broad_handler(node) and _is_trivial_fallback(node.body):\n",
        replacement="            elif False:\n",
        test_nodeid=(
            "tests/test_verify_harness_guard.py::test_lint_catches_config_comments_copied_suppressions_and_broad_fallbacks"
        ),
    ),
    Mutation(
        name="S33_suppression_counted",
        file_rel="src/ark/verify/integrity.py",
        target="                base_suppressions[comment] -= 1\n",
        replacement="                pass\n",
        test_nodeid=(
            "tests/test_verify_harness_guard.py::test_lint_catches_config_comments_copied_suppressions_and_broad_fallbacks"
        ),
    ),
    Mutation(
        name="S34_light_escalates_without_review",
        file_rel="src/ark/app/routing.py",
        target="review_first=route is Route.WORKER",
        replacement="review_first=True",
        test_nodeid=(
            "tests/test_app_repair.py::"
            "test_light_failure_escalates_straight_to_a_worker_with_the_failed_output"
        ),
    ),
    Mutation(
        name="S34_worker_failure_gets_review",
        file_rel="src/ark/app/routing.py",
        target="review_first=route is Route.WORKER",
        replacement="review_first=False",
        test_nodeid=(
            "tests/test_app_repair.py::"
            "test_worker_failure_gets_the_leads_review_then_a_worker_then_the_lead"
        ),
    ),
    Mutation(
        name="S34_attempt_three_is_the_lead",
        file_rel="src/ark/app/routing.py",
        target="if route is Route.LEAD or number >= 3:",
        replacement="if route is Route.LEAD:",
        test_nodeid=("tests/test_app_routing.py::test_attempt_table_matches_adr020_and_fr54"),
    ),
    Mutation(
        name="S34_lead_final_attempt_high",
        file_rel="src/ark/agent/roles.py",
        target='final_attempt_effort="high",',
        replacement="",
        test_nodeid=(
            "tests/test_app_routing.py::test_lead_works_at_high_effort_only_on_the_final_attempt"
        ),
    ),
    Mutation(
        name="S34_effort_from_role_config",
        file_rel="src/ark/app/routing.py",
        target="effort=cfg.effort_for(final_attempt=final_attempt),",
        replacement="effort=None,",
        test_nodeid=("tests/test_app_repair.py::test_every_session_effort_comes_from_role_config"),
    ),
    Mutation(
        name="S34_light_needs_exact_ledger",
        file_rel="src/ark/app/routing.py",
        target="if not facts.uses_exact_in_ledger:",
        replacement="if False:",
        test_nodeid=(
            "tests/test_app_routing.py::"
            "test_any_missing_light_rule_routes_to_a_worker[override1-ledger]"
        ),
    ),
    Mutation(
        name="S34_shared_interface_to_lead",
        file_rel="src/ark/app/routing.py",
        target="if facts.changes_shared_interface:",
        replacement="if False:",
        test_nodeid=(
            "tests/test_app_routing.py::test_hard_mark_and_shared_interface_go_to_the_lead"
        ),
    ),
    Mutation(
        name="S34_failed_output_carried",
        file_rel="src/ark/app/repair.py",
        target="failed_runs.append(res.text)",
        replacement="pass",
        test_nodeid=(
            "tests/test_app_repair.py::"
            "test_light_failure_escalates_straight_to_a_worker_with_the_failed_output"
        ),
    ),
    Mutation(
        name="S34_block_pauses_run",
        file_rel="src/ark/app/repair.py",
        target="run = apply_run(record.status, RunEvent.PAUSE, reason=PauseReason.BLOCKED_TASK)",
        replacement="run = None",
        test_nodeid=(
            "tests/test_app_repair.py::"
            "test_third_failure_blocks_the_task_pauses_the_run_and_leaves_the_branch"
        ),
    ),
    Mutation(
        name="S34_branch_moves_only_on_pass",
        file_rel="src/ark/app/repair.py",
        target='if verdict.overall != "passed":',
        replacement="if False:",
        test_nodeid=(
            "tests/test_app_repair.py::"
            "test_third_failure_blocks_the_task_pauses_the_run_and_leaves_the_branch"
        ),
    ),
    Mutation(
        name="S34_provider_stop_not_an_attempt",
        file_rel="src/ark/app/repair.py",
        target="if _interrupted(guarded.state, guarded.limit_outcome):",
        replacement="if False:",
        test_nodeid=(
            "tests/test_app_repair.py::test_provider_stop_pauses_without_using_an_attempt"
        ),
    ),
    Mutation(
        name="S34_infra_not_an_attempt",
        file_rel="src/ark/app/repair.py",
        target='if verdict.overall == "infra_error" or verdict.infra_error is not None:',
        replacement="if False:",
        test_nodeid=(
            "tests/test_app_repair.py::"
            "test_infrastructure_failure_reverifies_the_same_candidate_after_resume"
        ),
    ),
    Mutation(
        name="S34_dispute_not_an_attempt",
        file_rel="src/ark/app/repair.py",
        target="if signals.disputes:",
        replacement="if False:",
        test_nodeid=(
            "tests/test_app_repair.py::"
            "test_dispute_pauses_without_using_an_attempt_and_keep_is_passed_on"
        ),
    ),
    Mutation(
        name="S34_redispute_refused",
        file_rel="src/ark/app/repair.py",
        target="return any(r == name or _names_test(r, name) for r in ruled)",
        replacement="return False",
        test_nodeid=(
            "tests/test_app_repair.py::"
            "test_dispute_pauses_without_using_an_attempt_and_keep_is_passed_on"
        ),
    ),
    Mutation(
        name="S34_base_includes_protected_tests",
        file_rel="src/ark/app/repair.py",
        target="base_files = {**_untar(deps.repo.archive(base)), **task.protected_files}",
        replacement="base_files = _untar(deps.repo.archive(base))",
        test_nodeid=(
            "tests/test_app_repair.py::"
            "test_verifier_gets_the_protected_tests_write_set_and_base_tree"
        ),
    ),
    Mutation(
        name="S34_loop_counts_as_failure",
        file_rel="src/ark/app/repair.py",
        target="if guarded.state is SessionRunState.LOOP_STOPPED:",
        replacement="if False:",
        test_nodeid=(
            "tests/test_app_repair.py::"
            "test_session_that_loops_counts_as_a_failed_attempt_without_verification"
        ),
    ),
    Mutation(
        name="S34_review_reused_after_crash",
        file_rel="src/ark/app/repair.py",
        target='    if stored:\n        return _str(stored[-1].payload, "text")',
        replacement='    if False:\n        return _str(stored[-1].payload, "text")',
        test_nodeid=(
            "tests/test_app_repair.py::test_crash_after_the_review_reuses_the_stored_instructions"
        ),
    ),
    Mutation(
        name="S34_drop_records_full_ids",
        file_rel="src/ark/app/repair.py",
        target="            ] or names\n",
        replacement="            ][:0] or [test]\n",
        test_nodeid=(
            "tests/test_app_repair.py::"
            "test_drop_removes_the_test_and_marks_its_criterion_unverified"
        ),
    ),
    Mutation(
        name="S34_correct_checks_hashes",
        file_rel="src/ark/app/repair.py",
        target="if data is None or _sha256(data) != digest:",
        replacement="if False:",
        test_nodeid=(
            "tests/test_app_repair.py::test_correct_needs_the_corrected_files_in_the_task"
        ),
    ),
    Mutation(
        name="S34_pack_verifier_deselects",
        file_rel="src/ark/app/repair.py",
        target="extra_test_args=deselect,",
        replacement="extra_test_args=(),",
        test_nodeid=("tests/test_app_repair.py::test_pack_verifier_passes_every_check_input"),
    ),
    Mutation(
        name="S34_suggest_needs_majority",
        file_rel="src/ark/app/routing.py",
        target="return failed * 2 > total",
        replacement="return failed * 2 >= total",
        test_nodeid="tests/test_app_routing.py::test_suggest_more_lead[results1-False]",
    ),
    Mutation(
        name="S34_no_reverify_after_crash",
        file_rel="src/ark/app/repair.py",
        target="if not verified:",
        replacement="if True:",
        test_nodeid=(
            "tests/test_app_repair.py::"
            "test_crash_after_the_branch_moved_records_done_without_verifying_again"
        ),
    ),
    Mutation(
        name="S34_branch_moved_discards_candidate",
        file_rel="src/ark/app/repair.py",
        target="except StaleState as exc:",
        replacement="except ZeroDivisionError as exc:",
        test_nodeid=(
            "tests/test_app_repair.py::"
            "test_user_commit_during_an_attempt_keeps_their_work_and_redoes_the_attempt"
        ),
    ),
    Mutation(
        name="S34_plan_limit_auto_continues",
        file_rel="src/ark/app/repair.py",
        target="if reason is PauseReason.PLAN_LIMIT and auto_continue_if_ready(",
        replacement="if False and auto_continue_if_ready(",
        test_nodeid=(
            "tests/test_app_repair.py::test_plan_limit_pause_continues_by_itself_after_the_reset"
        ),
    ),
    Mutation(
        name="S34_discarded_candidate_uncounted",
        file_rel="src/ark/domain/task.py",
        target="        (_S.VERIFYING, _E.CANDIDATE_DISCARDED): _S.IMPLEMENTING,\n",
        replacement="",
        test_nodeid=("tests/test_domain_task.py::test_discarded_candidate_does_not_use_an_attempt"),
    ),
    Mutation(
        name="S41_hidden_text_blocks",
        file_rel="src/ark/domain/skills.py",
        target="        FlagCode.HIDDEN_TEXT,\n        FlagCode.BINARY_FILE,\n",
        replacement="        FlagCode.BINARY_FILE,\n",
        test_nodeid=(
            "tests/test_skills_library_and_tools.py::"
            "test_import_needs_approval_and_no_blocking_finding"
        ),
    ),
    Mutation(
        name="S41_tiny_gets_none",
        file_rel="src/ark/domain/skills.py",
        target="if tiny and len(ranked) > len(required):",
        replacement="if False:",
        test_nodeid=("tests/test_domain_skills.py::test_tiny_tasks_get_only_required_skills"),
    ),
    Mutation(
        name="S41_assign_five_to_seven",
        file_rel="src/ark/domain/skills.py",
        target="if not floor <= len(ranked) <= MAX_ASSIGNED:",
        replacement="if False:",
        test_nodeid=(
            "tests/test_domain_skills.py::test_count_is_five_to_seven_or_all_eligible[8-8-False]"
        ),
    ),
    Mutation(
        name="S41_only_enabled_picks",
        file_rel="src/ark/domain/skills.py",
        target="if pick.name not in by_name:",
        replacement="if False:",
        test_nodeid=("tests/test_domain_skills.py::test_picks_must_be_enabled_and_explained"),
    ),
    Mutation(
        name="S41_full_at_most_three",
        file_rel="src/ark/domain/skills.py",
        target="if len(full) < MAX_FULL and sizes.get(name, 0) <= SKILL_TOKENS_MAX:",
        replacement="if sizes.get(name, 0) <= SKILL_TOKENS_MAX:",
        test_nodeid=(
            "tests/test_domain_skills.py::test_assignment_splits_full_and_on_demand_in_fixed_order"
        ),
    ),
    Mutation(
        name="S41_on_demand_fixed_order",
        file_rel="src/ark/domain/skills.py",
        target="on_demand = sorted(n for n in ranked if n not in full)",
        replacement="on_demand = [n for n in ranked if n not in full]",
        test_nodeid=(
            "tests/test_domain_skills.py::test_assignment_splits_full_and_on_demand_in_fixed_order"
        ),
    ),
    Mutation(
        name="S41_default_mode_off",
        file_rel="src/ark/domain/skills.py",
        target="    chosen = SkillMode.OFF\n",
        replacement="    chosen = SkillMode.ON\n",
        test_nodeid=("tests/test_domain_skills.py::test_project_setting_wins_and_default_is_off"),
    ),
    Mutation(
        name="S41_card_stack_fit",
        file_rel="src/ark/domain/skills.py",
        target="return stage in self.stages and (ANY_STACK in self.stacks or stack in self.stacks)",
        replacement="return stage in self.stages",
        test_nodeid="tests/test_domain_skills.py::test_card_fits_stage_and_stack",
    ),
    Mutation(
        name="S41_tool_grant_warning",
        file_rel="src/ark/domain/skills.py",
        target='if "allowed-tools" in meta or "tools" in meta:',
        replacement="if False:",
        test_nodeid=("tests/test_skills_library_and_tools.py::test_warnings_are_kept_on_the_card"),
    ),
    Mutation(
        name="S41_rehash_on_every_load",
        file_rel="src/ark/adapters/skill_library/library.py",
        target="if SKILL_FILE not in files or skill_hash(files) != skill.content_hash:",
        replacement="if SKILL_FILE not in files:",
        test_nodeid=(
            "tests/test_skills_library_and_tools.py::"
            "test_a_skill_altered_after_import_does_not_load"
        ),
    ),
    Mutation(
        name="S41_add_checks_hash",
        file_rel="src/ark/adapters/skill_library/library.py",
        target="        if skill_hash(files) != card.content_hash:\n            raise ValueError",
        replacement="        if False:\n            raise ValueError",
        test_nodeid=(
            "tests/test_skills_library_and_tools.py::"
            "test_add_refuses_files_that_do_not_match_the_card"
        ),
    ),
    Mutation(
        name="S41_tools_only_assigned",
        file_rel="src/ark/agent/skill_tools.py",
        target=(
            "    def load_skill(args: Mapping[str, Any]) -> ToolResult:\n"
            '        name = str(args.get("name", "")).strip()\n'
        ),
        replacement=(
            "    def load_skill(args: Mapping[str, Any]) -> ToolResult:\n"
            '        name = str(args.get("name", "")).strip()\n'
            "        by_name.setdefault(name, skills[0])\n"
        ),
        test_nodeid=("tests/test_app_repair.py::test_skill_loads_are_recorded_as_evidence"),
    ),
    Mutation(
        name="S41_frontmatter_never_shown",
        file_rel="src/ark/agent/skill_tools.py",
        target="return parse_frontmatter(raw)[1].strip()",
        replacement="return raw.strip()",
        test_nodeid=(
            "tests/test_app_repair.py::"
            "test_a_hostile_skill_gains_no_tools_network_approval_limit_or_verdict"
        ),
    ),
    Mutation(
        name="S41_import_needs_approval",
        file_rel="src/ark/app/skills.py",
        target="    if not approved:\n",
        replacement="    if False:\n",
        test_nodeid=(
            "tests/test_skills_library_and_tools.py::"
            "test_import_needs_approval_and_no_blocking_finding"
        ),
    ),
    Mutation(
        name="S41_blocked_import_refused",
        file_rel="src/ark/app/skills.py",
        target="    if review.blocked:\n",
        replacement="    if False:\n",
        test_nodeid=(
            "tests/test_skills_library_and_tools.py::"
            "test_import_needs_approval_and_no_blocking_finding"
        ),
    ),
    Mutation(
        name="S41_altered_skill_refused_in_session",
        file_rel="src/ark/app/skills.py",
        target="        except SkillAltered:\n            refused.append(name)",
        replacement="        except ZeroDivisionError:\n            refused.append(name)",
        test_nodeid=(
            "tests/test_app_repair.py::"
            "test_an_altered_skill_is_refused_and_the_attempt_runs_without_it"
        ),
    ),
    Mutation(
        name="S41_prompt_cap_demotion",
        file_rel="src/ark/app/repair.py",
        target="if estimate_tokens(prompt) > PROMPT_TOKEN_CAP and any(s.full for s in skills):",
        replacement="if False:",
        test_nodeid=(
            "tests/test_app_repair.py::"
            "test_full_skills_are_demoted_when_the_prompt_would_pass_its_cap"
        ),
    ),
    Mutation(
        name="S41_bundled_start_on",
        file_rel="src/ark/cli/skills_cmd.py",
        target="                library.set_mode(SkillSetting(card.name, stage, SkillMode.ON))",
        replacement="                pass",
        test_nodeid=(
            "tests/test_cli_skills.py::"
            "test_install_bundled_installs_every_bundled_skill_switched_on"
        ),
    ),
    Mutation(
        name="S41_failed_diff_passed_on",
        file_rel="src/ark/app/repair.py",
        target="                unified_diff(base_files, files, changed),\n",
        replacement='                "",\n',
        test_nodeid=(
            "tests/test_app_repair.py::"
            "test_worker_failure_gets_the_leads_review_then_a_worker_then_the_lead"
        ),
    ),
    Mutation(
        name="S41_diff_shown_in_facts",
        file_rel="src/ark/app/repair.py",
        target="        if self.diff.strip():\n",
        replacement="        if False:\n",
        test_nodeid=(
            "tests/test_app_repair.py::"
            "test_worker_failure_gets_the_leads_review_then_a_worker_then_the_lead"
        ),
    ),
    Mutation(
        name="S41_diff_trimmed",
        file_rel="src/ark/app/repair.py",
        target='    return text[: max_chars - 40].rstrip() + "\\n[... diff trimmed by ARK]\\n"\n',
        replacement="    return text\n",
        test_nodeid=("tests/test_app_repair.py::test_unified_diff_names_binaries_and_trims"),
    ),
    # B2 milestones.
    Mutation(
        name="B2_later_milestone_not_accepted_early",
        file_rel="src/ark/app/final_acceptance.py",
        target="    if not (failed or overall_failed) and index + 1 < len(milestones):\n",
        replacement="    if False:\n",
        test_nodeid=(
            "tests/test_app_milestones.py::"
            "test_two_milestones_are_planned_built_and_accepted_in_turn"
        ),
    ),
    Mutation(
        name="B2_task_ids_not_reused",
        file_rel="src/ark/domain/plan.py",
        target="        if task.tid in rules.taken_ids:\n",
        replacement="        if False:\n",
        test_nodeid=(
            "tests/test_app_milestones.py::test_a_later_milestone_may_not_reuse_an_earlier_task_id"
        ),
    ),
    Mutation(
        name="B2_shared_criterion_owned_by_last",
        file_rel="src/ark/domain/plan.py",
        target="    later = {c for t in plan.tasks[position + 1 :] for c in t.criteria}\n",
        replacement="    later: set[str] = set()\n",
        test_nodeid=(
            "tests/test_domain_plan.py::"
            "test_a_shared_criterion_is_owned_by_the_last_task_that_covers_it"
        ),
    ),
    Mutation(
        name="B2_reexports_resolved",
        file_rel="src/ark/verify/integrity.py",
        target="    actual.update(resolve_reexports(sources, actual))\n",
        replacement="    pass\n",
        test_nodeid=(
            "tests/test_verify_python_pack.py::"
            "test_a_reexported_class_counts_as_provided_by_the_package"
        ),
    ),
    Mutation(
        name="B2_scripts_must_be_provided",
        file_rel="src/ark/domain/plan.py",
        target='        if f"{match.group(1)}.{match.group(2)}" not in provided:\n',
        replacement="        if False:\n",
        test_nodeid=(
            "tests/test_domain_plan.py::test_console_scripts_must_point_at_a_provided_function"
        ),
    ),
    Mutation(
        name="B2_scripts_written",
        file_rel="src/ark/app/scaffold.py",
        target='    table = "[project.scripts]\\n" + "".join(',
        replacement='    table = "" + "".join(',
        test_nodeid=("tests/test_app_scaffold.py::test_console_scripts_are_written_into_pyproject"),
    ),
    # B3 handover, settings, per-task skills.
    Mutation(
        name="B3_skipped_task_incomplete",
        file_rel="src/ark/app/handover.py",
        target="    if stopped:\n",
        replacement="    if False:\n",
        test_nodeid=("tests/test_app_handover.py::test_a_skipped_task_makes_the_run_incomplete"),
    ),
    Mutation(
        name="B3_open_criterion_incomplete",
        file_rel="src/ark/app/handover.py",
        target="    if open_criteria:\n",
        replacement="    if False:\n",
        test_nodeid=(
            "tests/test_app_handover.py::test_a_failed_criterion_makes_the_run_incomplete"
        ),
    ),
    Mutation(
        name="B3_readme_keeps_other_text",
        file_rel="src/ark/app/handover.py",
        target='    return (block + "\\n" + text).encode("utf-8")\n',
        replacement='    return block.encode("utf-8")\n',
        test_nodeid=(
            "tests/test_app_handover.py::"
            "test_a_readme_written_by_a_task_is_kept_and_arks_block_is_replaced"
        ),
    ),
    Mutation(
        name="B3_documents_step_once",
        file_rel="src/ark/app/handover.py",
        target="    if documents is None:\n",
        replacement="    if True:\n",
        test_nodeid=(
            "tests/test_app_handover.py::"
            "test_a_sandbox_outage_waits_and_the_documents_are_not_written_twice"
        ),
    ),
    Mutation(
        name="B3_models_checked",
        file_rel="src/ark/domain/settings.py",
        target="        if value not in KNOWN_MODELS:\n",
        replacement="        if False:\n",
        test_nodeid=(
            "tests/test_project_settings.py::test_unknown_models_and_worker_counts_are_refused"
        ),
    ),
    Mutation(
        name="B3_chosen_model_used",
        file_rel="src/ark/app/routing.py",
        target="        return value if value in KNOWN_MODELS else fallback\n",
        replacement="        return fallback\n",
        test_nodeid=(
            "tests/test_project_settings.py::"
            "test_the_next_session_uses_the_model_chosen_for_its_role"
        ),
    ),
    Mutation(
        name="B3_forget_removes_settings",
        file_rel="src/ark/adapters/store/sqlite.py",
        target='"DELETE FROM project_setting WHERE project_id = ?", (project_id,)',
        replacement='"SELECT 1 WHERE ? IS NULL", (project_id,)',
        test_nodeid=(
            "tests/test_project_settings.py::"
            "test_settings_are_stored_per_project_and_forgotten_with_it"
        ),
    ),
    Mutation(
        name="B3_light_task_no_picks",
        file_rel="src/ark/app/skills.py",
        target="    if light:\n",
        replacement="    if False:\n",
        test_nodeid=(
            "tests/test_app_plan_skills.py::"
            "test_the_plan_is_sent_back_until_each_task_has_its_skills"
        ),
    ),
    Mutation(
        name="B3_picks_checked",
        file_rel="src/ark/app/plan.py",
        target='            problems.append(f"{row.task.tid} skills: {exc}")\n',
        replacement="            pass\n",
        test_nodeid=(
            "tests/test_app_plan_skills.py::"
            "test_the_plan_is_sent_back_until_each_task_has_its_skills"
        ),
    ),
    Mutation(
        name="B3_worker_gets_picks",
        file_rel="src/ark/app/build.py",
        target="        skills=skills,\n",
        replacement="        skills=SkillAssignment(),\n",
        test_nodeid=(
            "tests/test_app_plan_skills.py::"
            "test_the_worker_gets_the_leads_picks_and_the_review_gets_its_method"
        ),
    ),
    Mutation(
        name="B3_review_skill_not_for_workers",
        file_rel="src/ark/app/skills.py",
        target="if e.card.name not in REVIEW_SKILLS",
        replacement="if e.card.name",
        test_nodeid=(
            "tests/test_app_plan_skills.py::"
            "test_workers_choose_from_the_build_skills_and_the_review_gets_its_own"
        ),
    ),
    # B4a TypeScript.
    Mutation(
        name="B4_node_modules_refused",
        file_rel="src/ark/verify/verifier.py",
        target='        if p == "node_modules" or p.startswith("node_modules/") or "/node_modules/" in p\n',  # noqa: E501
        replacement="        if False\n",
        test_nodeid=("tests/test_verify_ts_checks.py::test_a_candidate_may_not_ship_node_modules"),
    ),
    Mutation(
        name="B4_dropped_tests_skipped",
        file_rel="src/ark/verify/verifier.py",
        target='                skips.append(f"--test-skip-pattern=^{name}$")\n',
        replacement="                pass\n",
        test_nodeid=("tests/test_verify_ts_checks.py::test_ark_writes_the_whole_node_test_command"),
    ),
    Mutation(
        name="B4_skipped_test_not_run",
        file_rel="src/ark/verify/parsers.py",
        target='            if tc.find("skipped") is not None:\n',
        replacement="            if False:\n",
        test_nodeid=(
            "tests/test_verify_ts_checks.py::"
            "test_node_junit_ids_take_the_dotted_form_and_skipped_tests_did_not_run"
        ),
    ),
    Mutation(
        name="B4_ts_ledger_signature",
        file_rel="src/ark/verify/ts_integrity.py",
        target="        elif got != decl.signature:\n",
        replacement="        elif False:\n",
        test_nodeid=(
            "tests/test_verify_ts_checks.py::test_the_ts_ledger_checks_names_and_signatures"
        ),
    ),
    Mutation(
        name="B4_ts_boundaries",
        file_rel="src/ark/verify/ts_integrity.py",
        target="            if other is None or other.name == owner.name or other.name in owner.may_import:\n",  # noqa: E501
        replacement="            if True:\n",
        test_nodeid=("tests/test_verify_ts_checks.py::test_ts_imports_must_follow_the_design"),
    ),
    Mutation(
        name="B4_ts_skipped_tests",
        file_rel="src/ark/verify/ts_integrity.py",
        target="        for m in _SKIPPED.finditer(code):\n",
        replacement="        for m in _SKIPPED.finditer(''):\n",
        test_nodeid=(
            "tests/test_verify_ts_checks.py::"
            "test_ts_cheating_patterns_are_reported_and_old_suppressions_allowed"
        ),
    ),
    Mutation(
        name="B4_ts_empty_catch",
        file_rel="src/ark/verify/ts_integrity.py",
        target="        for m in _EMPTY_CATCH.finditer(code):\n",
        replacement="        for m in _EMPTY_CATCH.finditer(''):\n",
        test_nodeid=(
            "tests/test_verify_ts_checks.py::"
            "test_ts_cheating_patterns_are_reported_and_old_suppressions_allowed"
        ),
    ),
    Mutation(
        name="B4_npm_integrity",
        file_rel="src/ark/verify/npm_tools.py",
        target="        if integrity_of(data) != tool.integrity:\n",
        replacement="        if False:\n",
        test_nodeid=(
            "tests/test_verify_ts_checks.py::"
            "test_npm_tools_come_only_from_the_registry_and_must_match_their_integrity"
        ),
    ),
    Mutation(
        name="B4_npm_registry_only",
        file_rel="src/ark/verify/npm_tools.py",
        target='        if url.scheme != "https" or url.hostname != REGISTRY_HOST:\n',
        replacement="        if False:\n",
        test_nodeid=(
            "tests/test_verify_ts_checks.py::"
            "test_npm_tools_come_only_from_the_registry_and_must_match_their_integrity"
        ),
    ),
    Mutation(
        name="B4_ts_stub_no_code",
        file_rel="src/ark/app/plan.py",
        target='        if _TS_CODE.search(code) or re.search(r"\\)\\s*(:\\s*[^;{]+)?\\{\\s*\\S", code):\n',  # noqa: E501
        replacement="        if False:\n",
        test_nodeid=(
            "tests/test_verify_typescript.py::test_typescript_stubs_declare_and_never_implement"
        ),
    ),
    Mutation(
        name="B4_member_separators",
        file_rel="src/ark/verify/typescript.py",
        target='            c = ";"\n',
        replacement="            pass\n",
        test_nodeid=(
            "tests/test_verify_typescript.py::"
            "test_object_members_compare_alike_whatever_separates_them"
        ),
    ),
    Mutation(
        name="B4_ts_test_imports",
        file_rel="src/ark/app/acceptance_tests.py",
        target="        elif module not in view.allowed_modules:\n",
        replacement="        elif False:\n",
        test_nodeid=("tests/test_app_ts_tests.py::test_names_imports_and_cheats_are_reported"),
    ),
    Mutation(
        name="B4b_npm_dev_skipped",
        file_rel="src/ark/verify/npm_packages.py",
        target='        if entry.get("dev") is True:\n',
        replacement="        if False:\n",
        test_nodeid="tests/test_verify_npm_packages.py::test_the_lock_pins_what_the_project_installs_and_marks_the_direct_ones",
    ),
    Mutation(
        name="B4b_npm_link_refused",
        file_rel="src/ark/verify/npm_packages.py",
        target='        if entry.get("link") is True or entry.get("inBundle") is True:\n',
        replacement="        if False:\n",
        test_nodeid="tests/test_verify_npm_packages.py::test_unsafe_lock_entries_are_refused",
    ),
    Mutation(
        name="B4b_npm_alias_refused",
        file_rel="src/ark/verify/npm_packages.py",
        target='        if "name" in entry and entry.get("name") != name:\n',
        replacement="        if False:\n",
        test_nodeid="tests/test_verify_npm_packages.py::test_unsafe_lock_entries_are_refused",
    ),
    Mutation(
        name="B4b_npm_other_platform",
        file_rel="src/ark/verify/npm_packages.py",
        target='        if entry.get("optional") is True and not _platform_ok(entry):\n',
        replacement="        if False:\n",
        test_nodeid="tests/test_verify_npm_packages.py::test_a_platform_package_for_linux_x64_is_kept",
    ),
    Mutation(
        name="B4b_npm_negated_platform",
        file_rel="src/ark/verify/npm_packages.py",
        target='        if f"!{mine}" in values:\n',
        replacement="        if False:\n",
        test_nodeid="tests/test_verify_npm_packages.py::test_a_platform_package_for_linux_x64_is_kept",
    ),
    Mutation(
        name="B4b_npm_registry_only",
        file_rel="src/ark/verify/npm_packages.py",
        target='        if parsed.scheme != "https" or parsed.hostname != REGISTRY_HOST:\n',
        replacement="        if False:\n",
        test_nodeid="tests/test_verify_npm_packages.py::test_unsafe_lock_entries_are_refused",
    ),
    Mutation(
        name="B4b_npm_integrity_required",
        file_rel="src/ark/verify/npm_packages.py",
        target="        if not _INTEGRITY.fullmatch(integrity):\n",
        replacement="        if False:\n",
        test_nodeid="tests/test_verify_npm_packages.py::test_unsafe_lock_entries_are_refused",
    ),
    Mutation(
        name="B4b_npm_direct_is_top_level",
        file_rel="src/ark/verify/npm_packages.py",
        target='        top = path.count("node_modules/") == 1\n',
        replacement="        top = True\n",
        test_nodeid="tests/test_verify_npm_packages.py::test_a_direct_name_only_nested_does_not_count_as_resolved",
    ),
    Mutation(
        name="B4b_npm_range_only",
        file_rel="src/ark/verify/npm_packages.py",
        target="        if not _RANGE.fullmatch(spec):\n",
        replacement="        if False:\n",
        test_nodeid="tests/test_verify_npm_packages.py::test_requirements_other_than_a_name_and_a_range_are_refused",
    ),
    Mutation(
        name="B4b_npm_listing_checked",
        file_rel="src/ark/verify/npm_packages.py",
        target='        if not _LOCK_PATH.fullmatch(f"node_modules/{path}") or file not in names:\n',  # noqa: E501
        replacement="        if False:\n",
        test_nodeid="tests/test_verify_npm_packages.py::test_an_install_listing_that_names_an_unknown_tarball_is_refused",
    ),
    Mutation(
        name="B4b_npm_lock_renamed",
        file_rel="src/ark/verify/npm_packages.py",
        target='        packages[""] = renamed\n',
        replacement="        pass\n",
        test_nodeid="tests/test_verify_npm_packages.py::test_the_lock_takes_the_project_name",
    ),
    Mutation(
        name="B4b_npm_download_integrity",
        file_rel="src/ark/verify/npm_tools.py",
        target="        if integrity_of(data) != tool.integrity:\n",
        replacement="        if False:\n",
        test_nodeid="tests/test_verify_npm_packages.py::test_a_tarball_that_does_not_match_its_integrity_is_refused",
    ),
    Mutation(
        name="B4b_vet_deprecated",
        file_rel="src/ark/domain/vetting.py",
        target="        if f.deprecated:\n",
        replacement="        if False:\n",
        test_nodeid="tests/test_verify_npm_packages.py::test_npm_vetting_flags_deprecated_and_install_script_packages",
    ),
    Mutation(
        name="B4b_vet_install_script",
        file_rel="src/ark/domain/vetting.py",
        target="        if f.install_script:\n",
        replacement="        if False:\n",
        test_nodeid="tests/test_verify_npm_packages.py::test_npm_vetting_flags_deprecated_and_install_script_packages",
    ),
    Mutation(
        name="B4b_ts_missing_skips_locked",
        file_rel="src/ark/app/build.py",
        target="            if name in NODE_BUILTINS or name in locked:\n",
        replacement="            if False:\n",
        test_nodeid="tests/test_app_npm_packages.py::test_a_missing_npm_package_is_detected_from_node_and_tsc",
    ),
    Mutation(
        name="B4b_fake_export_drops_node_modules",
        file_rel="src/ark/adapters/fake_sandbox/provider.py",
        target='            if matches_any(rel, include) and "node_modules" not in rel.split("/")[:-1]\n',  # noqa: E501
        replacement="            if matches_any(rel, include)\n",
        test_nodeid=(
            "tests/test_app_npm_packages.py::test_node_modules_is_never_exported_or_staged"
        ),
    ),
    Mutation(
        name="B4b_leading_union_bar",
        file_rel="src/ark/verify/typescript.py",
        target='    text = re.sub(r"([=:(<\\[,])\\s*[|&](?![|&])\\s*", r"\\1 ", text)\n',
        replacement="    pass\n",
        test_nodeid=(
            "tests/test_verify_typescript.py::test_a_leading_union_or_intersection_bar_is_layout"
        ),
    ),
    Mutation(
        name="B4b_untyped_asks_types",
        file_rel="src/ark/app/build.py",
        target="        for match in _TS_UNTYPED.finditer(text):\n",
        replacement="        for match in _TS_UNTYPED.finditer(''):\n",
        test_nodeid=(
            "tests/test_app_npm_packages.py::test_an_installed_package_without_types_asks_for_its_types_package"
        ),
    ),
    Mutation(
        name="B4b_lock_root_ranges",
        file_rel="src/ark/verify/npm_packages.py",
        target="        if requirements:\n",
        replacement="        if False:\n",
        test_nodeid=(
            "tests/test_verify_npm_packages.py::test_the_lock_root_declares_the_same_ranges_as_package_json"
        ),
    ),
    Mutation(
        name="B5a_http_call_required",
        file_rel="src/ark/app/acceptance_tests.py",
        target="    if not call.search(content):\n",
        replacement="    if False:\n",
        test_nodeid=(
            "tests/test_app_http_api.py::test_an_api_test_that_calls_the_handler_directly_is_refused"
        ),
    ),
    Mutation(
        name="B5a_loopback_required",
        file_rel="src/ark/app/acceptance_tests.py",
        target="    if not _LOOPBACK.search(content):\n",
        replacement="    if False:\n",
        test_nodeid=("tests/test_app_http_api.py::test_both_a_call_and_loopback_are_needed"),
    ),
    Mutation(
        name="B5a_design_api_rules",
        file_rel="src/ark/agent/direction.py",
        target='    if kind == "http_api":\n',
        replacement="    if False:\n",
        test_nodeid=(
            "tests/test_app_http_api.py::test_the_api_rules_reach_design_plan_and_tests_only_for_apis"
        ),
    ),
    Mutation(
        name="B5a_static_http_wired",
        file_rel="src/ark/app/acceptance_tests.py",
        target="    http = http_problems(content, view.task.language) if view.http else []\n",
        replacement="    http: list[str] = []\n",
        test_nodeid=(
            "tests/test_app_ts_tests.py::test_the_static_check_adds_http_problems_for_api_tasks"
        ),
    ),
    Mutation(
        name="B5a_trailing_comma",
        file_rel="src/ark/verify/typescript.py",
        target='    text = re.sub(r",([)\\]>])", r"\\1", text)\n',
        replacement="    pass\n",
        test_nodeid="tests/test_verify_typescript.py::test_a_trailing_comma_in_a_list_is_layout",
    ),
    Mutation(
        name="B5b_lock_debian_hosts",
        file_rel="src/ark/verify/browser.py",
        target='        if parsed.scheme != "https" or parsed.hostname not in HOSTS or not url.endswith(".deb"):\n',  # noqa: E501
        replacement="        if False:\n",
        test_nodeid=("tests/test_verify_browser.py::test_unsafe_browser_lock_entries_are_refused"),
    ),
    Mutation(
        name="B5b_download_sha256",
        file_rel="src/ark/verify/browser.py",
        target="        if hashlib.sha256(data).hexdigest() != pkg.sha256:\n",
        replacement="        if False:\n",
        test_nodeid=(
            "tests/test_verify_browser.py::test_a_download_that_does_not_match_is_refused"
        ),
    ),
    Mutation(
        name="B5b_cached_sha256",
        file_rel="src/ark/verify/browser.py",
        target="            if hashlib.sha256(dest.read_bytes()).hexdigest() != pkg.sha256:\n",
        replacement="            if False:\n",
        test_nodeid=(
            "tests/test_verify_browser.py::test_a_browser_package_is_fetched_once_and_checked_every_time"
        ),
    ),
    Mutation(
        name="B5b_driver_own_folder",
        file_rel="src/ark/verify/browser.py",
        target="        target = DRIVER_DIR\n",
        replacement='        target = "/tmp/ark-tools"\n',
        test_nodeid=("tests/test_verify_browser.py::test_the_python_driver_goes_to_its_own_folder"),
    ),
    Mutation(
        name="B5b_driver_on_pythonpath",
        file_rel="src/ark/verify/browser.py",
        target='            settings[found] = f"PYTHONPATH={DRIVER_DIR}:" + settings[found][len("PYTHONPATH=") :]\n',  # noqa: E501
        replacement="            pass\n",
        test_nodeid=("tests/test_verify_browser.py::test_check_commands_get_the_browser_settings"),
    ),
    Mutation(
        name="B5b_web_check_page",
        file_rel="src/ark/app/acceptance_tests.py",
        target="    if check not in content:\n",
        replacement="    if False:\n",
        test_nodeid=(
            "tests/test_verify_browser.py::test_a_web_test_must_launch_check_and_use_loopback"
        ),
    ),
    Mutation(
        name="B5b_web_launch",
        file_rel="src/ark/app/acceptance_tests.py",
        target="    if launch not in content:\n",
        replacement="    if False:\n",
        test_nodeid=(
            "tests/test_verify_browser.py::test_a_web_test_must_launch_check_and_use_loopback"
        ),
    ),
    Mutation(
        name="B5b_web_imports_only_web",
        file_rel="src/ark/app/acceptance_tests.py",
        target='    web = WEB_IMPORTS["python"] if view.web else ()\n',
        replacement='    web = WEB_IMPORTS["python"]\n',
        test_nodeid=(
            "tests/test_verify_browser.py::test_the_browser_driver_may_be_imported_only_by_web_app_tests"
        ),
    ),
    Mutation(
        name="B5b_ts_helper_only_web",
        file_rel="src/ark/app/acceptance_tests.py",
        target="        if view.web and target == TS_WEB_HELPER:\n",
        replacement="        if target == TS_WEB_HELPER:\n",
        test_nodeid=(
            "tests/test_verify_browser.py::test_the_browser_driver_may_be_imported_only_by_web_app_tests"
        ),
    ),
    Mutation(
        name="B5b_design_web_rules",
        file_rel="src/ark/agent/direction.py",
        target="    elif kind in BROWSER_KINDS:\n        parts.append(WEB_DESIGN_RULES)\n",
        replacement="    elif False:\n        parts.append(WEB_DESIGN_RULES)\n",
        test_nodeid=(
            "tests/test_verify_browser.py::test_the_web_rules_reach_design_plan_and_tests_only_for_web_apps"
        ),
    ),
    Mutation(
        name="B5b_verify_only_tested_criteria",
        file_rel="src/ark/app/build.py",
        target="        criteria=tuple(c for c in owned_criteria(plan, tid) if criterion_tests.get(c)),\n",  # noqa: E501
        replacement="        criteria=owned_criteria(plan, tid),\n",
        test_nodeid=(
            "tests/test_app_build.py::test_a_task_is_verified_only_on_criteria_that_have_tests"
        ),
    ),
    Mutation(
        name="B5b_spec_web_note",
        file_rel="src/ark/agent/direction.py",
        target="    if kind in BROWSER_KINDS:\n        parts.append(WEB_SPEC_NOTE)\n",
        replacement="    if False:\n        parts.append(WEB_SPEC_NOTE)\n",
        test_nodeid=(
            "tests/test_verify_browser.py::test_the_spec_session_knows_a_web_app_is_tested_in_a_browser"
        ),
    ),
    Mutation(
        name="B6_keep_built_wording",
        file_rel="src/ark/domain/spec.py",
        target="        elif c.cid not in changed and (now.text, now.check) != (c.text, c.check):\n",  # noqa: E501
        replacement="        elif False:\n",
        test_nodeid=(
            "tests/test_app_reopen.py::test_a_built_criterion_cannot_change_or_go_without_saying_so"
        ),
    ),
    Mutation(
        name="B6_keep_built_criteria",
        file_rel="src/ark/domain/spec.py",
        target='        if now is None:\n            problems.append(\n                f"{c.cid} was built and must stay;',  # noqa: E501
        replacement='        if False:\n            problems.append(\n                f"{c.cid} was built and must stay;',  # noqa: E501
        test_nodeid=(
            "tests/test_app_reopen.py::test_a_built_criterion_cannot_change_or_go_without_saying_so"
        ),
    ),
    Mutation(
        name="B6_new_milestone_needed",
        file_rel="src/ark/domain/spec.py",
        target="    if len(current) <= len(earlier):\n",
        replacement="    if False:\n",
        test_nodeid=("tests/test_app_reopen.py::test_new_work_needs_its_own_milestone"),
    ),
    Mutation(
        name="B6_keep_milestones",
        file_rel="src/ark/domain/spec.py",
        target="        if now_m.criteria != kept:\n",
        replacement="        if False:\n",
        test_nodeid=(
            "tests/test_app_reopen.py::test_a_changed_criterion_is_listed_and_moves_to_a_new_milestone"
        ),
    ),
    Mutation(
        name="B6_keep_modules",
        file_rel="src/ark/app/direction.py",
        target="    missing = sorted(packages(built) - packages(raw))\n",
        replacement="    missing: list[str] = []\n",
        test_nodeid=("tests/test_app_reopen.py::test_the_design_keeps_every_built_module"),
    ),
    Mutation(
        name="B6_base_skips_extends",
        file_rel="src/ark/app/reopen.py",
        target='        if e.kind == "direction.approved" and not e.payload.get("extends"):\n',
        replacement='        if e.kind == "direction.approved":\n',
        test_nodeid=(
            "tests/test_app_reopen.py::test_an_extending_approval_does_not_restart_the_milestone_count"
        ),
    ),
    Mutation(
        name="B6_reopen_accepts_milestone",
        file_rel="src/ark/app/reopen.py",
        target='            Event("milestone.accepted", {"index": index, "name": "built", "reopened": True}),\n',  # noqa: E501
        replacement="",
        test_nodeid=(
            "tests/test_app_reopen.py::test_a_finished_project_reopens_into_a_new_milestone"
        ),
    ),
    Mutation(
        name="B6_handover_since_reopen",
        file_rel="src/ark/app/handover.py",
        target="    return next((e for e in reversed(since_reopen(events)) if e.kind == kind), None)\n",  # noqa: E501
        replacement="    return next((e for e in reversed(events) if e.kind == kind), None)\n",
        test_nodeid=(
            "tests/test_app_reopen.py::test_a_finished_project_reopens_into_a_new_milestone"
        ),
    ),
    Mutation(
        name="B6_only_finished_reopens",
        file_rel="src/ark/domain/run.py",
        target='        if state not in (RunState.COMPLETED, RunState.INCOMPLETE):\n            raise IllegalTransition("run", state, event, "only a finished build can be reopened")\n',  # noqa: E501
        replacement="",
        test_nodeid="tests/test_domain_run.py::test_every_state_event_pair",
    ),
    Mutation(
        name="B6_drop_only_changed",
        file_rel="src/ark/app/direction.py",
        target="        for cid in sorted(changed & set(mapping)):\n",
        replacement="        for cid in sorted(mapping):\n",
        test_nodeid=(
            "tests/test_app_reopen.py::test_approving_a_changed_criterion_drops_only_its_tests"
        ),
    ),
    Mutation(
        name="B6_earlier_milestone_names",
        file_rel="src/ark/app/acceptance_tests.py",
        target="    names = {p.qualname for p in task.provides} | set(task.uses) | set(built)\n",
        replacement="    names = {p.qualname for p in task.provides} | set(task.uses)\n",
        test_nodeid=(
            "tests/test_app_reopen.py::test_tests_of_a_new_milestone_may_use_what_earlier_milestones_built"
        ),
    ),
    Mutation(
        name="B6_retry_only_waiting_tests",
        file_rel="src/ark/app/build.py",
        target='    if not waiting:\n        raise IllegalTransition(\n            "task", status.state, TaskEvent.TESTS_REJECTED, "its tests are not waiting on you"\n        )\n',  # noqa: E501
        replacement="",
        test_nodeid=(
            "tests/test_app_build.py::test_refused_tests_can_be_written_again_and_the_run_goes_on"
        ),
    ),
    Mutation(
        name="B7_finding_must_fail",
        file_rel="src/ark/app/security_review.py",
        target='        if ok:\n            problems.append(f"{name} passes on the current code, so it shows no problem")\n',  # noqa: E501
        replacement="        if False:\n            pass\n",
        test_nodeid=(
            "tests/test_app_security_review.py::test_a_finding_test_must_fail_for_its_assertion"
        ),
    ),
    Mutation(
        name="B7_finding_fails_for_assertion",
        file_rel="src/ark/app/security_review.py",
        target="        elif not good_failure(detail, ASSERTION):\n",
        replacement="        elif False:\n",
        test_nodeid=(
            "tests/test_app_security_review.py::test_a_finding_test_must_fail_for_its_assertion"
        ),
    ),
    Mutation(
        name="B7_review_before_acceptance",
        file_rel="src/ark/app/final_acceptance.py",
        target="    if built and last and deps.security_review is not None and review_due(events):\n",  # noqa: E501
        replacement="    if False:\n",
        test_nodeid=(
            "tests/test_app_security_review.py::test_a_finding_with_a_failing_test_must_be_fixed_before_handover"
        ),
    ),
    Mutation(
        name="B7_security_tests_in_whole_project",
        file_rel="src/ark/app/build.py",
        target="            expected += tests.expected_tests\n    whole_dropped",
        replacement="            pass\n    whole_dropped",
        test_nodeid=(
            "tests/test_app_security_review.py::test_a_finding_with_a_failing_test_must_be_fixed_before_handover"
        ),
    ),
    Mutation(
        name="B7_review_once_per_build",
        file_rel="src/ark/app/security_review.py",
        target="    return not any(e.kind == REVIEWED for e in since_reopen(events))\n",
        replacement="    return True\n",
        test_nodeid=(
            "tests/test_app_security_review.py::test_a_finding_with_a_failing_test_must_be_fixed_before_handover"
        ),
    ),
    Mutation(
        name="B7_test_names_prefixed",
        file_rel="src/ark/app/security_review.py",
        target='        f"{n}: name each test {prefix}<n>_<what>" for n in names if not n.startswith(prefix)\n',  # noqa: E501
        replacement='        f"{n}: name each test {prefix}<n>_<what>" for n in names if False\n',
        test_nodeid=(
            "tests/test_app_security_review.py::test_the_finding_file_is_checked_before_it_runs"
        ),
    ),
    Mutation(
        name="B7_audit_reason",
        file_rel="src/ark/app/handover.py",
        target="    if audit.reason():\n        reasons.append(audit.reason())\n",
        replacement="",
        test_nodeid=(
            "tests/test_app_security_review.py::test_a_known_advisory_in_the_lock_makes_the_handover_incomplete"
        ),
    ),
    Mutation(
        name="B7_audit_counts_findings",
        file_rel="src/ark/app/audit.py",
        target="        if ids:\n            findings.append(",
        replacement="        if False:\n            findings.append(",
        test_nodeid=(
            "tests/test_app_security_review.py::test_every_locked_version_is_audited_and_an_advisory_makes_the_run_incomplete"
        ),
    ),
    Mutation(
        name="B7_web_safety_required",
        file_rel="src/ark/domain/spec.py",
        target="    if kind not in KIND_SAFETY:\n        return []\n",
        replacement="    return []\n",
        test_nodeid=(
            "tests/test_app_security_review.py::test_a_server_spec_needs_its_safety_criteria"
        ),
    ),
    Mutation(
        name="B8_events_alone_retry",
        file_rel="src/ark/app/parallel.py",
        target="        if change.run is None and not change.tasks:\n            return True  # events alone: nothing they say depends on the version\n",  # noqa: E501
        replacement="",
        test_nodeid=("tests/test_app_efficiency.py::test_events_alone_are_always_retried"),
    ),
    Mutation(
        name="B8_only_own_tasks_rebase",
        file_rel="src/ark/app/parallel.py",
        target="        return unchanged and set(change.tasks) <= self._owned()\n",
        replacement="        return unchanged\n",
        test_nodeid=(
            "tests/test_app_efficiency.py::test_a_stale_write_to_another_workers_task_is_refused"
        ),
    ),
    Mutation(
        name="B8_run_unchanged_to_rebase",
        file_rel="src/ark/app/parallel.py",
        target="        return unchanged and set(change.tasks) <= self._owned()\n",
        replacement="        return set(change.tasks) <= self._owned()\n",
        test_nodeid=(
            "tests/test_app_efficiency.py::test_a_stale_run_change_is_refused_once_the_run_moved"
        ),
    ),
    Mutation(
        name="B8_ahead_needs_deps_done",
        file_rel="src/ark/app/parallel.py",
        target="        and ancestors(plan.tasks, t.tid) <= done\n",
        replacement="",
        test_nodeid=(
            "tests/test_app_efficiency.py::test_ready_tasks_are_chosen_ahead_up_to_the_worker_count"
        ),
    ),
    Mutation(
        name="B8_defaults_until_calibrated",
        file_rel="src/ark/domain/usage_stats.py",
        target="    calibrated = len(every) >= MIN_SAMPLES\n",
        replacement="    calibrated = bool(every)\n",
        test_nodeid=(
            "tests/test_app_efficiency.py::test_with_little_history_the_estimate_uses_arks_defaults"
        ),
    ),
    Mutation(
        name="B8_route_pool_needs_samples",
        file_rel="src/ark/domain/usage_stats.py",
        target="        pool = own if len(own) >= MIN_SAMPLES else every\n",
        replacement="        pool = own or every\n",
        test_nodeid=(
            "tests/test_app_efficiency.py::test_the_estimate_learns_each_route_from_past_tasks"
        ),
    ),
    Mutation(
        name="B8_only_done_tasks_sample",
        file_rel="src/ark/domain/usage_stats.py",
        target="    return {t: (routes[t], p) for t, p in spent.items() if t in done and t in routes}\n",  # noqa: E501
        replacement="    return {t: (routes[t], p) for t, p in spent.items() if t in routes}\n",
        test_nodeid=(
            "tests/test_app_efficiency.py::test_only_built_tasks_with_a_route_are_samples"
        ),
    ),
    Mutation(
        name="B8_local_model_loopback",
        file_rel="src/ark/adapters/local_model/ollama.py",
        target='        if parsed.scheme != "http" or parsed.hostname not in LOOPBACK:\n',
        replacement="        if False:\n",
        test_nodeid=("tests/test_app_efficiency.py::test_the_local_model_must_be_on_this_machine"),
    ),
    Mutation(
        name="B8_scope_uses_local",
        file_rel="src/ark/app/intake.py",
        target="            verdict = judge_scope(local, deps.scope)\n",
        replacement="            verdict = None\n",
        test_nodeid=(
            "tests/test_app_intake_research.py::test_a_local_helper_answers_the_scope_check_without_a_claude_session"
        ),
    ),
    Mutation(
        name="B8_gate_calibrated_line",
        file_rel="src/ark/app/plan.py",
        target="    if calibrated is not None:\n",
        replacement="    if False:\n",
        test_nodeid=(
            "tests/test_app_efficiency.py::test_the_plan_gate_shows_the_calibrated_estimate"
        ),
    ),
    Mutation(
        name="B9a_test_files_no_module",
        file_rel="src/ark/verify/golang.py",
        target='        if not p.endswith(".go") or p.endswith("_test.go"):\n',
        replacement='        if not p.endswith(".go"):\n',
        test_nodeid=(
            "tests/test_verify_go.py::test_packages_are_folders_under_src_and_tests_are_no_module"
        ),
    ),
    Mutation(
        name="B9a_only_exported",
        file_rel="src/ark/verify/golang.py",
        target="        if not _exported(f.name) or (f.receiver and not _exported(f.receiver)):\n",
        replacement="        if False:\n",
        test_nodeid=("tests/test_verify_go.py::test_exported_names_and_their_signatures_are_read"),
    ),
    Mutation(
        name="B9a_trailing_comma_layout",
        file_rel="src/ark/verify/golang.py",
        target='    text = re.sub(r",([)\\]}])", r"\\1", text)  # a trailing comma is layout\n',
        replacement="    pass\n",
        test_nodeid=("tests/test_verify_go.py::test_layout_never_changes_a_signature"),
    ),
    Mutation(
        name="B9a_placeholder_panics",
        file_rel="src/ark/verify/golang.py",
        target="        body = _zero_returns(f.results) if trivial else f'panic(\"{PLACEHOLDER_MESSAGE}\")'\n",  # noqa: E501
        replacement="        body = _zero_returns(f.results)\n",
        test_nodeid=("tests/test_verify_go.py::test_placeholders_panic_or_return_zero_values"),
    ),
    Mutation(
        name="B9a_ledger_mismatch",
        file_rel="src/ark/verify/go_integrity.py",
        target="        elif got != decl.signature:\n",
        replacement="        elif False:\n",
        test_nodeid=("tests/test_verify_go.py::test_the_ledger_finds_missing_and_changed_names"),
    ),
    Mutation(
        name="B9a_boundaries",
        file_rel="src/ark/verify/go_integrity.py",
        target="            if other is None or other.name == owner.name or other.name in owner.may_import:\n",  # noqa: E501
        replacement="            if True:\n",
        test_nodeid=(
            "tests/test_verify_go.py::test_imports_across_a_boundary_the_design_forbids_are_found"
        ),
    ),
    Mutation(
        name="B9a_cheats_read_code_only",
        file_rel="src/ark/verify/go_integrity.py",
        target='            text = source if code == "lint_suppression" else strip_comments(source, strings=True)\n',  # noqa: E501
        replacement="            text = source\n",
        test_nodeid=(
            "tests/test_verify_go.py::test_a_cheat_inside_a_string_or_comment_is_no_cheat"
        ),
    ),
    Mutation(
        name="B9a_ts_cheats_read_code_only",
        file_rel="src/ark/verify/ts_integrity.py",
        target="        code = strip_comments(source, strings=True)  # code only, never what a string says\n",  # noqa: E501
        replacement="        code = strip_comments(source)\n",
        test_nodeid=(
            "tests/test_verify_ts_checks.py::test_a_skip_written_inside_a_string_is_text_not_a_skip"
        ),
    ),
    Mutation(
        name="B9a_skip_is_not_pass",
        file_rel="src/ark/verify/parsers.py",
        target='            results[key] = (False, "skipped")\n',
        replacement='            results[key] = (True, "")\n',
        test_nodeid=(
            "tests/test_verify_go.py::test_go_test_json_gives_one_result_per_top_level_test"
        ),
    ),
    Mutation(
        name="B9a_no_events_is_error",
        file_rel="src/ark/verify/parsers.py",
        target="    if not seen_event:\n",
        replacement="    if False:\n",
        test_nodeid=("tests/test_verify_go.py::test_no_json_at_all_is_an_error_not_an_empty_pass"),
    ),
    Mutation(
        name="B9a_only_tests_packages",
        file_rel="src/ark/verify/verifier.py",
        target='    run = shlex.join([*base_cmd, *flags, "./tests/..."])\n',
        replacement='    run = shlex.join([*base_cmd, *flags, "./..."])\n',
        test_nodeid=("tests/test_verify_go.py::test_ark_builds_the_whole_go_test_command"),
    ),
    Mutation(
        name="B9a_stub_package_clause",
        file_rel="src/ark/app/plan.py",
        target='        if not re.search(rf"(?m)^package {package}\\s*$", code):\n',
        replacement="        if False:\n",
        test_nodeid=("tests/test_verify_go.py::test_go_stubs_are_declarations_with_their_package"),
    ),
    Mutation(
        name="B9a_own_tests_in_shared_package",
        file_rel="src/ark/app/acceptance_tests.py",
        target='    if view.task.test_file.endswith("_test.go") and names is not None:\n',
        replacement="    if False:\n",
        test_nodeid=(
            "tests/test_verify_go.py::test_a_go_task_is_judged_on_its_own_tests_in_the_shared_package"
        ),
    ),
    Mutation(
        name="B9a_go_check_is_assertion",
        file_rel="src/ark/app/acceptance_tests.py",
        target="    return any(g in detail for g in (markers or _GOOD_FAILURE)) or bool(_GO_CHECK.search(detail))\n",  # noqa: E501
        replacement="    return any(g in detail for g in (markers or _GOOD_FAILURE))\n",
        test_nodeid=(
            "tests/test_verify_go.py::test_go_failures_count_as_checks_but_other_panics_do_not"
        ),
    ),
    Mutation(
        name="B9a_other_panic_is_wrong",
        file_rel="src/ark/app/acceptance_tests.py",
        target='    if "panic:" in detail:\n        return "ARK placeholder" in detail\n',
        replacement="",
        test_nodeid=(
            "tests/test_verify_go.py::test_go_failures_count_as_checks_but_other_panics_do_not"
        ),
    ),
    Mutation(
        name="B9a_toolchain_vendor_host",
        file_rel="src/ark/verify/pack.py",
        target='    if parsed.scheme != "https" or parsed.hostname not in HOSTS:\n',
        replacement="    if False:\n",
        test_nodeid=("tests/test_verify_go.py::test_the_go_pack_pins_its_toolchain_to_the_vendor"),
    ),
    Mutation(
        name="B9b_crate_root_no_module",
        file_rel="src/ark/verify/rust.py",
        target='            if parts in (["lib"], ["main"]) or not parts:\n',
        replacement="            if not parts:\n",
        test_nodeid=(
            "tests/test_verify_rust.py::test_modules_are_files_under_src_and_the_crate_root_is_none"
        ),
    ),
    Mutation(
        name="B9b_only_pub_items",
        file_rel="src/ark/verify/rust.py",
        target='        if m.group("pub") and name_m is not None:\n',
        replacement="        if name_m is not None:\n",
        test_nodeid=("tests/test_verify_rust.py::test_public_items_and_their_signatures_are_read"),
    ),
    Mutation(
        name="B9b_trailing_comma_layout",
        file_rel="src/ark/verify/rust.py",
        target='    text = re.sub(r",([)\\]}>])", r"\\1", text)  # a trailing comma is layout\n',
        replacement="    pass\n",
        test_nodeid=("tests/test_verify_rust.py::test_layout_never_changes_a_signature"),
    ),
    Mutation(
        name="B9b_placeholder_todo",
        file_rel="src/ark/verify/rust.py",
        target="        body = _empty(ret) if trivial else f'todo!(\"{PLACEHOLDER_MESSAGE}\")'\n",
        replacement="        body = _empty(ret)\n",
        test_nodeid=("tests/test_verify_rust.py::test_placeholders_use_todo_or_an_empty_value"),
    ),
    Mutation(
        name="B9b_ledger_mismatch",
        file_rel="src/ark/verify/rust_integrity.py",
        target="        elif got != decl.signature:\n",
        replacement="        elif False:\n",
        test_nodeid=("tests/test_verify_rust.py::test_the_ledger_finds_missing_and_changed_items"),
    ),
    Mutation(
        name="B9b_boundaries",
        file_rel="src/ark/verify/rust_integrity.py",
        target="            if other is None or other.name == owner.name or other.name in owner.may_import:\n",  # noqa: E501
        replacement="            if True:\n",
        test_nodeid=("tests/test_verify_rust.py::test_uses_across_a_forbidden_boundary_are_found"),
    ),
    Mutation(
        name="B9b_cheats_read_code_only",
        file_rel="src/ark/verify/rust_integrity.py",
        target='        text = strip_comments(data.decode("utf-8", errors="replace"), strings=True)\n',  # noqa: E501
        replacement='        text = data.decode("utf-8", errors="replace")\n',
        test_nodeid=(
            "tests/test_verify_rust.py::test_a_cheat_inside_a_string_or_comment_is_no_cheat"
        ),
    ),
    Mutation(
        name="B9b_ignored_is_not_pass",
        file_rel="src/ark/verify/parsers.py",
        target='                else (False, "skipped" if outcome == "ignored" else "failure:")\n',
        replacement='                else (outcome == "ignored", "skipped")\n',
        test_nodeid=("tests/test_verify_rust.py::test_cargo_test_output_gives_one_result_per_test"),
    ),
    Mutation(
        name="B9b_no_target_is_error",
        file_rel="src/ark/verify/parsers.py",
        target="    if not saw_target:\n",
        replacement="    if False:\n",
        test_nodeid=(
            "tests/test_verify_rust.py::test_a_crate_that_does_not_compile_is_an_error_not_an_empty_pass"
        ),
    ),
    Mutation(
        name="B9b_integration_tests_only",
        file_rel="src/ark/verify/verifier.py",
        target='    flags = ["test", "--offline", "--no-fail-fast", "--test", "*", "--", "--exact", *skips]\n',  # noqa: E501
        replacement='    flags = ["test", "--offline", "--no-fail-fast", "--", "--exact", *skips]\n',  # noqa: E501
        test_nodeid=("tests/test_verify_rust.py::test_ark_builds_the_whole_cargo_test_command"),
    ),
    Mutation(
        name="B9b_src_panic_is_wrong",
        file_rel="src/ark/app/acceptance_tests.py",
        target='        return "ARK placeholder" in detail or "panicked at tests/" in detail\n',
        replacement="        return True\n",
        test_nodeid=("tests/test_verify_rust.py::test_rust_test_names_files_and_failures"),
    ),
    Mutation(
        name="B9b_stub_no_body",
        file_rel="src/ark/app/plan.py",
        target='        if re.search(r"\\bfn\\b[^;{]*\\)[^;{]*\\{\\s*\\S", code):\n',
        replacement="        if False:\n",
        test_nodeid=(
            "tests/test_verify_rust.py::test_rust_stubs_are_declarations_ending_in_a_semicolon"
        ),
    ),
    Mutation(
        name="B9b_scaffold_declares_modules",
        file_rel="src/ark/app/scaffold.py",
        target='        lines = [f"pub mod {k};" for k in sorted(kids)]\n',
        replacement="        lines: list[str] = []\n",
        test_nodeid=("tests/test_verify_rust.py::test_the_scaffold_declares_every_design_module"),
    ),
    Mutation(
        name="B9b_placeholder_keeps_built_items",
        file_rel="src/ark/app/acceptance_tests.py",
        target=("        if not rust_decl_blocks(current):\n"),
        replacement='        if "fn " not in current:\n',
        test_nodeid=(
            "tests/test_verify_rust.py::test_placeholders_never_repeat_an_item_the_file_already_has"
        ),
    ),
    Mutation(
        name="B9b_grouped_use_refused",
        file_rel="src/ark/app/acceptance_tests.py",
        target=(
            '    return re.search(r"\\buse\\s+(?!std\\b|core\\b|alloc\\b)[a-z_][a-z0-9_:]*\\{", code) is not None\n'  # noqa: E501
        ),
        replacement="    return False\n",
        test_nodeid=("tests/test_verify_rust.py::test_a_grouped_project_use_is_refused"),
    ),
    Mutation(
        name="B9c_data_safety_required",
        file_rel="src/ark/domain/spec.py",
        target=('    "data_pipeline": ("data pipeline", DATA_SAFETY),\n'),
        replacement="",
        test_nodeid=(
            "tests/test_app_data_security_kinds.py::test_a_pipeline_spec_needs_its_safety_criteria"
        ),
    ),
    Mutation(
        name="B9c_tool_safety_required",
        file_rel="src/ark/domain/spec.py",
        target=('    "security_tool": ("security tool", TOOL_SAFETY),\n'),
        replacement="",
        test_nodeid=(
            "tests/test_app_data_security_kinds.py::test_a_security_tool_spec_needs_its_safety_criteria"
        ),
    ),
    Mutation(
        name="B9c_attack_tools_are_other",
        file_rel="src/ark/agent/research.py",
        target=(
            '            "is `other`. Infrastructure as code (Terraform or OpenTofu modules) is "\n'
        ),
        replacement='            "is `security_tool`. Infrastructure as code (Terraform or OpenTofu modules) is "\n',  # noqa: E501
        test_nodeid=(
            "tests/test_app_data_security_kinds.py::test_the_scope_check_names_both_kinds_and_declines_attack_tools"
        ),
    ),
    Mutation(
        name="B9c_data_spec_note",
        file_rel="src/ark/agent/direction.py",
        target=("        parts.append(DATA_SPEC_NOTE)\n"),
        replacement="        pass\n",
        test_nodeid=(
            "tests/test_app_data_security_kinds.py::test_each_kinds_rules_reach_its_sessions_only"
        ),
    ),
    Mutation(
        name="B9c_security_design_rules",
        file_rel="src/ark/agent/direction.py",
        target=("        parts.append(SECURITY_DESIGN_RULES)\n"),
        replacement="        pass\n",
        test_nodeid=(
            "tests/test_app_data_security_kinds.py::test_each_kinds_rules_reach_its_sessions_only"
        ),
    ),
    Mutation(
        name="B9c_data_plan_rules",
        file_rel="src/ark/agent/plan.py",
        target=('        *([DATA_PLAN_RULES] if kind == "data_pipeline" else []),\n'),
        replacement="",
        test_nodeid=(
            "tests/test_app_data_security_kinds.py::test_each_kinds_rules_reach_its_sessions_only"
        ),
    ),
    Mutation(
        name="B9c_secret_parts_rule",
        file_rel="src/ark/agent/acceptance.py",
        target=("        parts.append(_SECURITY_TESTS.format(temp=temp))\n"),
        replacement="        pass\n",
        test_nodeid=(
            "tests/test_app_data_security_kinds.py::test_each_kinds_rules_reach_its_sessions_only"
        ),
    ),
    Mutation(
        name="B9c_pipeline_temp_dir_checked",
        file_rel="src/ark/app/acceptance_tests.py",
        target=("        http += temp_dir_problems(content, view.task.language)\n"),
        replacement="        pass\n",
        test_nodeid=(
            "tests/test_app_data_security_kinds.py::test_only_a_pipelines_tests_are_held_to_the_temporary_folder"
        ),
    ),
    Mutation(
        name="B9c_go_temp_dir",
        file_rel="src/ark/app/acceptance_tests.py",
        target=('    "go": re.compile(r"\\bt\\.TempDir\\s*\\(|\\bos\\.MkdirTemp\\s*\\("),\n'),
        replacement='    "go": re.compile(r"dir"),\n',
        test_nodeid=(
            "tests/test_app_data_security_kinds.py::test_a_pipeline_test_must_use_a_temporary_folder"
        ),
    ),
    Mutation(
        name="B9c_scan_new_files",
        file_rel="tools/secret_scan.py",
        target='        else ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"]\n',  # noqa: E501
        replacement='        else ["git", "ls-files", "-z"]\n',
        test_nodeid=(
            "tests/test_smoke.py::test_secret_scan_reads_new_files_before_they_are_staged"
        ),
    ),
    Mutation(
        name="B9d_zip_stays_inside",
        file_rel="src/ark/verify/toolchains.py",
        target=(
            '            if os.path.isabs("/".join(parts)) or not out.startswith(root + os.sep):\n'
        ),
        replacement="            if False:\n",
        test_nodeid=(
            "tests/test_verify_terraform.py::test_zip_toolchains_unpack_inside_their_folder_only"
        ),
    ),
    Mutation(
        name="B9d_optional_variable",
        file_rel="src/ark/verify/terraform.py",
        target=(
            '    optional = " (optional)" if attribute(block.body, "default") is not None else ""\n'
        ),
        replacement='    optional = ""\n',
        test_nodeid=(
            "tests/test_verify_terraform.py::test_variables_and_outputs_are_the_public_names"
        ),
    ),
    Mutation(
        name="B9d_sensitive_output",
        file_rel="src/ark/verify/terraform.py",
        target=('    sensitive = (attribute(block.body, "sensitive") or "").strip() == "true"\n'),
        replacement="    sensitive = False\n",
        test_nodeid=(
            "tests/test_verify_terraform.py::test_variables_and_outputs_are_the_public_names"
        ),
    ),
    Mutation(
        name="B9d_placeholder_fails",
        file_rel="src/ark/verify/terraform.py",
        target=("            '    condition     = terraform.workspace == \"ark-placeholder\"',\n"),
        replacement="            '    condition     = true',\n",
        test_nodeid=(
            "tests/test_verify_terraform.py::test_placeholders_fail_on_arks_message_and_keep_only_the_interface"
        ),
    ),
    Mutation(
        name="B9d_placeholder_drops_validation",
        file_rel="src/ark/verify/terraform.py",
        target=("            parts.append(_placeholder_variable(b))\n"),
        replacement="            parts.append(stub[b.start : b.end].strip())\n",
        test_nodeid=(
            "tests/test_verify_terraform.py::test_placeholders_fail_on_arks_message_and_keep_only_the_interface"
        ),
    ),
    Mutation(
        name="B9d_empty_values_not_null",
        file_rel="src/ark/verify/terraform.py",
        target=(
            '    lines.append(\'  value       = ""\' if trivial else "  value       = null")\n'
        ),
        replacement='    lines.append("  value       = null")\n',
        test_nodeid=(
            "tests/test_verify_terraform.py::test_placeholders_fail_on_arks_message_and_keep_only_the_interface"
        ),
    ),
    Mutation(
        name="B9d_strings_blanked",
        file_rel="src/ark/verify/terraform.py",
        target=("            if strings:\n                blank(i + 1, max(i + 1, end - 1))\n"),
        replacement="            pass\n",
        test_nodeid=(
            "tests/test_verify_terraform.py::test_comments_strings_and_heredocs_are_not_code"
        ),
    ),
    Mutation(
        name="B9d_remote_sources_refused",
        file_rel="src/ark/verify/terraform_integrity.py",
        target=("            if other is None:\n"),
        replacement="            if other is None and False:\n",
        test_nodeid=(
            "tests/test_verify_terraform.py::test_module_sources_must_be_allowed_and_local"
        ),
    ),
    Mutation(
        name="B9d_credentials_only_in_code",
        file_rel="src/ark/verify/terraform_integrity.py",
        target=('            if code == "credentials_in_code" and not path.endswith(".tf"):\n'),
        replacement="            if False:\n",
        test_nodeid=(
            "tests/test_verify_terraform.py::test_a_pattern_in_a_comment_or_a_tests_variables_is_no_finding"
        ),
    ),
    Mutation(
        name="B9d_skip_after_placeholder",
        file_rel="src/ark/verify/parsers.py",
        target=(
            '                placeholder_failed = placeholder_failed or "ARK placeholder" in " ".join(notes)\n'  # noqa: E501
        ),
        replacement="                pass\n",
        test_nodeid=(
            "tests/test_verify_terraform.py::test_a_run_skipped_after_the_placeholder_failed_counts_as_failing_first"
        ),
    ),
    Mutation(
        name="B9d_unreported_runs_fail",
        file_rel="src/ark/verify/parsers.py",
        target=('            if got == "pass":\n'),
        replacement='            if got in ("pass", ""):\n',
        test_nodeid=(
            "tests/test_verify_terraform.py::test_runs_that_never_reported_fail_and_no_events_is_an_error"
        ),
    ),
    Mutation(
        name="B9d_dropped_runs_stripped",
        file_rel="src/ark/verify/verifier.py",
        target=('    prefix = ""\n    if names:\n'),
        replacement='    prefix = ""\n    if False:\n',
        test_nodeid=(
            "tests/test_verify_terraform.py::test_ark_builds_the_test_command_and_strips_dropped_runs_from_a_copy"
        ),
    ),
    Mutation(
        name="B9d_mock_required",
        file_rel="src/ark/app/acceptance_tests.py",
        target=("    if not re.search(r'(?m)^mock_provider\\s+\"aws\"', code):\n"),
        replacement="    if False:\n",
        test_nodeid=(
            "tests/test_verify_terraform.py::test_a_test_file_needs_the_mock_and_only_this_tasks_modules"
        ),
    ),
    Mutation(
        name="B9d_tested_module_allowed",
        file_rel="src/ark/app/acceptance_tests.py",
        target=("        if module is None or module not in view.allowed_modules:\n"),
        replacement="        if module is None:\n",
        test_nodeid=(
            "tests/test_verify_terraform.py::test_a_test_file_needs_the_mock_and_only_this_tasks_modules"
        ),
    ),
    Mutation(
        name="B9d_assertion_is_good_failure",
        file_rel="src/ark/app/acceptance_tests.py",
        target=('    "Test assertion failed",\n'),
        replacement="",
        test_nodeid=("tests/test_verify_terraform.py::test_names_files_scope_and_failures"),
    ),
    Mutation(
        name="B9d_language_aliases",
        file_rel="src/ark/domain/intake.py",
        target=("        language = LANGUAGE_ALIASES.get(language, language)\n"),
        replacement="",
        test_nodeid=("tests/test_verify_terraform.py::test_names_files_scope_and_failures"),
    ),
    Mutation(
        name="B9d_infra_safety",
        file_rel="src/ark/domain/spec.py",
        target=('    "infrastructure": ("infrastructure project", INFRA_SAFETY),\n'),
        replacement="",
        test_nodeid=(
            "tests/test_verify_terraform.py::test_an_infrastructure_spec_needs_its_validation_criterion"
        ),
    ),
    Mutation(
        name="B9d_stub_interface_only",
        file_rel="src/ark/app/plan.py",
        target=('        if kinds - {"variable", "output", "terraform"}:\n'),
        replacement="        if False:\n",
        test_nodeid=(
            "tests/test_verify_terraform.py::test_terraform_stubs_are_variables_and_outputs_only"
        ),
    ),
    Mutation(
        name="B10a_mobile_offline_required",
        file_rel="src/ark/domain/spec.py",
        target=('    "mobile_app": ("mobile app", WEB_SAFETY + MOBILE_SAFETY),\n'),
        replacement='    "mobile_app": ("mobile app", WEB_SAFETY),\n',
        test_nodeid=(
            "tests/test_app_mobile.py::test_a_mobile_spec_needs_the_server_criteria_and_offline"
        ),
    ),
    Mutation(
        name="B10a_mobile_is_a_browser_kind",
        file_rel="src/ark/domain/spec.py",
        target=('BROWSER_KINDS = ("web_app", "mobile_app")\n'),
        replacement='BROWSER_KINDS = ("web_app",)\n',
        test_nodeid=("tests/test_app_mobile.py::test_the_web_packs_build_mobile_apps"),
    ),
    Mutation(
        name="B10a_mobile_spec_note",
        file_rel="src/ark/agent/direction.py",
        target=("        parts.append(MOBILE_SPEC_NOTE)\n"),
        replacement="        pass\n",
        test_nodeid=("tests/test_app_mobile.py::test_a_mobile_app_gets_the_web_rules_and_its_own"),
    ),
    Mutation(
        name="B10a_mobile_design_rules",
        file_rel="src/ark/agent/direction.py",
        target=("            parts.append(MOBILE_DESIGN_RULES)\n"),
        replacement="            pass\n",
        test_nodeid=("tests/test_app_mobile.py::test_a_mobile_app_gets_the_web_rules_and_its_own"),
    ),
    Mutation(
        name="B10a_mobile_test_rules",
        file_rel="src/ark/agent/acceptance.py",
        target=(
            '        parts.append(_TS_MOBILE_TESTS if language == "typescript" else _PY_MOBILE_TESTS)\n'  # noqa: E501
        ),
        replacement="        pass\n",
        test_nodeid=("tests/test_app_mobile.py::test_a_mobile_app_gets_the_web_rules_and_its_own"),
    ),
    Mutation(
        name="B10a_mobile_static_check",
        file_rel="src/ark/app/acceptance_tests.py",
        target=("        http += mobile_problems(content, view.task.language)\n"),
        replacement="        pass\n",
        test_nodeid=("tests/test_app_mobile.py::test_only_a_mobile_apps_tests_must_use_the_phone"),
    ),
    Mutation(
        name="B10a_install_check_required",
        file_rel="src/ark/app/acceptance_tests.py",
        target=('        problems.append(f"call `{check}page)` after the first page loads")\n'),
        replacement="        pass\n",
        test_nodeid=(
            "tests/test_app_mobile.py::test_a_mobile_test_opens_a_phone_page_and_checks_the_install"
        ),
    ),
    Mutation(
        name="B10b_desktop_safety",
        file_rel="src/ark/domain/spec.py",
        target=('    "desktop_app": ("desktop app", DESKTOP_SAFETY),\n'),
        replacement="",
        test_nodeid=(
            "tests/test_app_desktop.py::test_a_desktop_spec_needs_its_invalid_input_criterion"
        ),
    ),
    Mutation(
        name="B10b_desktop_spec_note",
        file_rel="src/ark/agent/direction.py",
        target=("        parts.append(DESKTOP_SPEC_NOTE)\n"),
        replacement="        pass\n",
        test_nodeid=(
            "tests/test_app_desktop.py::test_the_desktop_rules_reach_a_desktop_apps_sessions_only"
        ),
    ),
    Mutation(
        name="B10b_desktop_design",
        file_rel="src/ark/agent/direction.py",
        target=("        parts.append(DESKTOP_DESIGN_RULES)\n"),
        replacement="        pass\n",
        test_nodeid=(
            "tests/test_app_desktop.py::test_the_desktop_rules_reach_a_desktop_apps_sessions_only"
        ),
    ),
    Mutation(
        name="B10b_desktop_tests_rules",
        file_rel="src/ark/agent/acceptance.py",
        target=("        parts.append(_PY_DESKTOP_TESTS)\n"),
        replacement="        pass\n",
        test_nodeid=(
            "tests/test_app_desktop.py::test_the_desktop_rules_reach_a_desktop_apps_sessions_only"
        ),
    ),
    Mutation(
        name="B10b_display_required",
        file_rel="src/ark/app/acceptance_tests.py",
        target=('    if "display(" not in content:\n'),
        replacement="    if False:\n",
        test_nodeid=(
            "tests/test_app_desktop.py::test_a_desktop_test_runs_on_the_display_and_closes_its_window"
        ),
    ),
    Mutation(
        name="B10b_no_mainloop",
        file_rel="src/ark/app/acceptance_tests.py",
        target=('    if "mainloop(" in content:\n'),
        replacement="    if False:\n",
        test_nodeid=(
            "tests/test_app_desktop.py::test_a_desktop_test_runs_on_the_display_and_closes_its_window"
        ),
    ),
    Mutation(
        name="B10b_helper_import_desktop_only",
        file_rel="src/ark/app/acceptance_tests.py",
        target=('        web = ("ark_desktop",)  # B10b: ARK\'s display helper\n'),
        replacement="        pass\n",
        test_nodeid=(
            "tests/test_app_desktop.py::test_only_a_desktop_apps_tests_may_import_the_display_helper"
        ),
    ),
    Mutation(
        name="B10b_scaffold_helper_choice",
        file_rel="src/ark/app/scaffold.py",
        target=(
            '        return {p: d for p, d in helpers.items() if not p.endswith("ark_desktop.py")}\n'  # noqa: E501
        ),
        replacement="        return dict(helpers)\n",
        test_nodeid=(
            "tests/test_app_desktop.py::test_each_kind_gets_only_its_own_helper_at_scaffold"
        ),
    ),
    Mutation(
        name="B10b_desktop_env",
        file_rel="src/ark/verify/browser.py",
        target=('    if desktop:\n        if argv[:1] == ("env",):\n'),
        replacement='    if False:\n        if argv[:1] == ("env",):\n',
        test_nodeid=(
            "tests/test_app_desktop.py::test_a_desktop_command_gets_the_kits_settings_and_not_the_browsers"
        ),
    ),
    Mutation(
        name="B10b_desktop_kit_delivered",
        file_rel="src/ark/verify/browser.py",
        target=("    if kit.desktop:\n        deliver_desktop(kit.desktop, sandbox)\n"),
        replacement="    if False:\n        deliver_desktop(kit.desktop, sandbox)\n",
        test_nodeid=(
            "tests/test_app_desktop.py::test_the_desktop_kit_unpacks_relocates_xkbcomp_and_skips_the_browser"
        ),
    ),
    Mutation(
        name="B10b_relocate_only_one",
        file_rel="src/ark/verify/browser.py",
        target=("if data.count(old) != 1:\n"),
        replacement="if False:\n",
        test_nodeid=(
            "tests/test_app_desktop.py::test_xvfb_is_relocated_only_when_its_one_xkbcomp_folder_is_found"
        ),
    ),
    Mutation(
        name="B11_ml_safety",
        file_rel="src/ark/domain/spec.py",
        target=('    "ml_model": ("machine learning project", ML_SAFETY),\n'),
        replacement="",
        test_nodeid=("tests/test_app_ml.py::test_an_ml_spec_needs_its_seed_and_held_out_criteria"),
    ),
    Mutation(
        name="B11_ml_spec_note",
        file_rel="src/ark/agent/direction.py",
        target=("        parts.append(ML_SPEC_NOTE)\n"),
        replacement="        pass\n",
        test_nodeid=("tests/test_app_ml.py::test_the_ml_rules_reach_an_ml_projects_sessions_only"),
    ),
    Mutation(
        name="B11_ml_design",
        file_rel="src/ark/agent/direction.py",
        target=("        parts.append(ML_DESIGN_RULES)\n"),
        replacement="        pass\n",
        test_nodeid=("tests/test_app_ml.py::test_the_ml_rules_reach_an_ml_projects_sessions_only"),
    ),
    Mutation(
        name="B11_ml_tests_rules",
        file_rel="src/ark/agent/acceptance.py",
        target=("        parts.append(_PY_ML_TESTS)\n"),
        replacement="        pass\n",
        test_nodeid=("tests/test_app_ml.py::test_the_ml_rules_reach_an_ml_projects_sessions_only"),
    ),
    Mutation(
        name="B11_ml_static",
        file_rel="src/ark/app/acceptance_tests.py",
        target=("        http += ml_problems(content)\n"),
        replacement="        pass\n",
        test_nodeid=("tests/test_app_ml.py::test_only_an_ml_projects_tests_must_be_seeded"),
    ),
    Mutation(
        name="B11_seed_required",
        file_rel="src/ark/app/acceptance_tests.py",
        target=(
            '    if not re.search(r"\\brandom_state\\s*=|\\bseed\\b|default_rng\\s*\\(", content):\n'  # noqa: E501
        ),
        replacement="    if False:\n",
        test_nodeid=("tests/test_app_ml.py::test_ml_tests_are_seeded_and_download_nothing"),
    ),
    Mutation(
        name="B11_gpu_refused",
        file_rel="src/ark/verify/project_packages.py",
        target=("        if gpu:\n"),
        replacement="        if False:\n",
        test_nodeid=(
            "tests/test_verify_project_packages.py::test_gpu_libraries_are_refused_at_resolution"
        ),
    ),
    Mutation(
        name="B11_stubs_type_a_module",
        file_rel="src/ark/verify/project_packages.py",
        target=('                typed.add(top.removesuffix("-stubs"))\n'),
        replacement="                pass\n",
        test_nodeid=(
            "tests/test_app_ml.py::test_untyped_modules_are_those_without_py_typed_or_a_stub_package"
        ),
    ),
    Mutation(
        name="B11_py_typed",
        file_rel="src/ark/verify/project_packages.py",
        target=('            elif rest == "py.typed":\n                typed.add(top)\n'),
        replacement='            elif rest == "py.typed":\n                pass\n',
        test_nodeid=(
            "tests/test_app_ml.py::test_untyped_modules_are_those_without_py_typed_or_a_stub_package"
        ),
    ),
    Mutation(
        name="B11_untyped_replaced",
        file_rel="src/ark/app/scaffold.py",
        target=(
            '    text = re.sub(r"(?m)^allowedUntypedLibraries = \\[.*\\]\\n", "", pyproject.decode("utf-8"))\n'  # noqa: E501
        ),
        replacement='    text = pyproject.decode("utf-8")\n',
        test_nodeid=("tests/test_app_ml.py::test_the_untyped_list_is_written_replaced_and_removed"),
    ),
    Mutation(
        name="B11_scaffold_writes_untyped",
        file_rel="src/ark/app/scaffold.py",
        target=(
            "            if untyped is not None:\n                files = with_untyped_libraries(files, untyped(files))\n"  # noqa: E501
        ),
        replacement="            pass\n",
        test_nodeid=(
            "tests/test_app_scaffold.py::test_untyped_packages_are_allowed_in_basedpyright_at_scaffold"
        ),
    ),
    Mutation(
        name="B11_midbuild_writes_untyped",
        file_rel="src/ark/app/build.py",
        target=(
            "    if deps.untyped is not None:\n        files = with_untyped_libraries(files, deps.untyped(files))\n"  # noqa: E501
        ),
        replacement="",
        test_nodeid=(
            "tests/test_app_build.py::test_a_missing_package_pauses_for_the_user_without_using_an_attempt"
        ),
    ),
    Mutation(
        name="B12_download_cap",
        file_rel="src/ark/verify/wheelhouse.py",
        target=("        if total > limit:\n"),
        replacement="        if False:\n",
        test_nodeid=(
            "tests/test_verify_downloads.py::test_more_than_the_limit_is_refused_before_it_is_all_read"
        ),
    ),
    Mutation(
        name="B12_read_until_short",
        file_rel="src/ark/verify/wheelhouse.py",
        target=("        if len(chunk) < _CHUNK_BYTES:\n"),
        replacement="        if True:\n",
        test_nodeid=(
            "tests/test_verify_downloads.py::test_a_download_is_read_whole_up_to_its_limit"
        ),
    ),
    Mutation(
        name="B12_deb_locked_size",
        file_rel="src/ark/verify/browser.py",
        target=(
            '            data = read_capped(resp, pkg.size, f"{pkg.name} {pkg.version}")  # its locked size\n'  # noqa: E501
        ),
        replacement="            data = resp.read()\n",
        test_nodeid=(
            "tests/test_verify_browser.py::test_a_download_larger_than_its_locked_size_is_refused_before_hashing"
        ),
    ),
    Mutation(
        name="B12_resume_before_new",
        file_rel="tools/run_beta_suite.py",
        target=('        if ark is not None and ark.get("state") not in FINISHED:\n'),
        replacement="        if False:\n",
        test_nodeid=(
            "tests/test_beta_suite.py::test_a_paused_run_is_resumed_before_a_new_brief_starts"
        ),
    ),
    Mutation(
        name="B12_grader_checked",
        file_rel="tools/run_beta_suite.py",
        target=('        if brief.grader != "acceptance" and not brief.hidden:\n'),
        replacement="        if False:\n",
        test_nodeid=("tests/test_beta_suite.py::test_a_bad_grader_or_a_repeated_id_is_refused"),
    ),
    Mutation(
        name="PERF_installer_hash_checked",
        file_rel="src/ark/verify/wheelhouse.py",
        target=("    if digest in pins[dist][1]:\n"),
        replacement="    if True:\n",
        test_nodeid=(
            "tests/test_perf_paths.py::test_the_installer_refuses_a_wrong_hash_or_a_missing_wheel"
        ),
    ),
    Mutation(
        name="PERF_installer_inside_target",
        file_rel="src/ark/verify/wheelhouse.py",
        target=("            if not out.startswith(root + os.sep):\n"),
        replacement="            if False:\n",
        test_nodeid=(
            "tests/test_perf_paths.py::test_the_installer_keeps_every_file_inside_the_target"
        ),
    ),
    Mutation(
        name="PERF_installer_scripts_to_bin",
        file_rel="src/ark/verify/wheelhouse.py",
        target=('                    rel = ["bin", *parts[2:]]\n'),
        replacement="                    rel = parts[2:]\n",
        test_nodeid=(
            "tests/test_perf_paths.py::test_the_installer_unpacks_hash_checked_wheels_as_pip_does"
        ),
    ),
    Mutation(
        name="PERF_installer_python_tag",
        file_rel="src/ark/verify/wheelhouse.py",
        target=("    if dist not in pins or pins[dist][0] != version or not pythons & here:\n"),
        replacement="    if dist not in pins or pins[dist][0] != version:\n",
        test_nodeid=(
            "tests/test_perf_installer_tags.py::test_a_wheel_for_another_python_is_never_installed"
        ),
    ),
    Mutation(
        name="PERF_plain_tar_checked",
        file_rel="src/ark/verify/toolchains.py",
        target=('        if _sha256_file(plain) == sidecar.read_text(encoding="utf-8").strip():\n'),
        replacement="        if True:\n",
        test_nodeid=(
            "tests/test_perf_paths.py::test_an_archive_is_decompressed_once_and_its_copy_checked_on_every_use"
        ),
    ),
    Mutation(
        name="PERF_toolchain_folder_cleared_once",
        file_rel="src/ark/verify/toolchains.py",
        target=("            cleared.add(tool.guest_dir)\n"),
        replacement="            pass\n",
        test_nodeid=(
            "tests/test_perf_paths.py::test_every_toolchain_archive_goes_in_one_put_and_one_command"
        ),
    ),
    Mutation(
        name="BETA_written_limits_kept",
        file_rel="src/ark/app/plan.py",
        target='            "run_limit": run_limit,\n',
        replacement='            "run_limit": None,\n',
        test_nodeid="tests/test_beta_readiness.py::test_the_plan_gate_shows_the_projects_limits_and_the_build_keeps_the_approved_ones",
    ),
    Mutation(
        name="BETA_gate_uses_project_limits",
        file_rel="src/ark/app/plan.py",
        target="    run_limit, task_limit = chosen.run_limit, chosen.task_limit\n",
        replacement="    run_limit, task_limit = DEFAULT_RUN_LIMIT, DEFAULT_TASK_LIMIT\n",
        test_nodeid="tests/test_beta_readiness.py::test_the_plan_gate_shows_the_projects_limits_and_the_build_keeps_the_approved_ones",
    ),
    Mutation(
        name="BETA_relimit_closes_the_old_gate",
        file_rel="src/ark/app/plan.py",
        target=(
            "    settle_plan(deps, run_id)  # PLAN_GATE -> PLANNING, as for any request "
            "for changes\n"
        ),
        replacement="    pass\n",
        test_nodeid="tests/test_beta_readiness.py::test_new_limits_show_the_waiting_plan_again_without_a_model_call",
    ),
    Mutation(
        name="BETA_only_set_limits_stored",
        file_rel="src/ark/app/dashboard.py",
        target='                if k not in limit_names or merged.get(k, "").strip()\n',
        replacement="                if True\n",
        test_nodeid="tests/test_beta_readiness.py::test_saving_settings_reissues_the_gate_and_stores_only_limits_the_user_set",
    ),
    Mutation(
        name="BETA_omitted_limit_kept",
        file_rel="src/ark/app/dashboard.py",
        target='            if not merged.get(key, "").strip() and key in stored:\n',
        replacement="            if False:\n",
        test_nodeid="tests/test_beta_readiness.py::test_saving_settings_reissues_the_gate_and_stores_only_limits_the_user_set",
    ),
    Mutation(
        name="BETA_step_errors_become_problems",
        file_rel="src/ark/app/dashboard.py",
        target="            except Exception as exc:\n                record_problem(",
        replacement=(
            "            except (DomainError, IntakeError, ValueError) as exc:\n           "
            "     record_problem("
        ),
        test_nodeid="tests/test_beta_readiness.py::test_an_unexpected_error_in_a_step_is_a_problem_with_a_reference_and_a_report",
    ),
    Mutation(
        name="BETA_log_redacted",
        file_rel="src/ark/app/problems.py",
        target="        f.write(redact(entry))\n",
        replacement="        f.write(entry)\n",
        test_nodeid="tests/test_beta_readiness.py::test_an_unexpected_error_in_a_step_is_a_problem_with_a_reference_and_a_report",
    ),
    Mutation(
        name="BETA_until_needed_setback",
        file_rel="src/ark/app/dashboard.py",
        target="                    if any(e.kind in _SETBACKS for e in new):\n",
        replacement="                    if False:\n",
        test_nodeid="tests/test_beta_readiness.py::test_until_needed_stops_after_a_failed_step",
    ),
    Mutation(
        name="BETA_until_needed_decision",
        file_rel="src/ark/app/dashboard.py",
        target=(
            "            if view.next_label is None or any(a.decision is None for a in "
            "approvals):\n"
        ),
        replacement="            if view.next_label is None:\n",
        test_nodeid="tests/test_beta_readiness.py::test_until_needed_stops_when_the_user_must_decide",
    ),
    Mutation(
        name="BETA_until_needed_no_change",
        file_rel="src/ark/app/dashboard.py",
        target=(
            "                    if self._store.load_run(run_id).version == before and not new:\n"
        ),
        replacement="                    if False:\n",
        test_nodeid="tests/test_beta_readiness.py::test_until_needed_stops_when_a_step_changes_nothing",
    ),
    Mutation(
        name="BETA_stop_after_step",
        file_rel="src/ark/app/dashboard.py",
        target=(
            "            if not until_needed or progress.stop or progress.steps >= "
            "AUTO_MAX_STEPS:\n"
        ),
        replacement="            if not until_needed or progress.steps >= AUTO_MAX_STEPS:\n",
        test_nodeid="tests/test_beta_readiness.py::test_stop_after_step_and_the_progress_shown_while_working",
    ),
    Mutation(
        name="BETA_last_failure_is_latest",
        file_rel="src/ark/app/attention.py",
        target=(
            "            for e in reversed(events)\n            if e.kind == kind and "
            'str(e.payload.get("task_id")) == task_id\n'
        ),
        replacement=(
            "            for e in events\n            if e.kind == kind and "
            'str(e.payload.get("task_id")) == task_id\n'
        ),
        test_nodeid="tests/test_beta_readiness.py::test_a_blocked_task_shows_its_last_failure_and_a_refused_test_writer",
    ),
    Mutation(
        name="BETA_dispute_not_yet_ruled",
        file_rel="src/ark/app/attention.py",
        target="            if key not in ruled:\n",
        replacement="            if True:\n",
        test_nodeid="tests/test_beta_readiness.py::test_a_dispute_shows_the_first_test_not_yet_ruled_on",
    ),
    Mutation(
        name="BETA_package_label_after_refusal",
        file_rel="src/ark/app/stages.py",
        target="        and not _resolver_gave_up(events)\n",
        replacement="",
        test_nodeid="tests/test_beta_readiness.py::test_a_package_the_resolver_gave_up_on_can_be_retried",
    ),
    Mutation(
        name="BETA_page_crash_gets_reference",
        file_rel="src/ark/web/server.py",
        target=(
            "                except Exception as exc:\n                    "
            'self._send_problem_page(exc, "showing the page")\n'
        ),
        replacement=(
            "                except ValueError as exc:\n                    "
            'self._send_problem_page(exc, "showing the page")\n'
        ),
        test_nodeid="tests/test_beta_readiness.py::test_a_crash_while_showing_a_page_gives_a_reference_and_a_report",
    ),
)


def _make_copy(dest: Path) -> None:
    """The parts of the repository the mutations and their tests need."""
    shutil.copytree(ROOT / "src", dest / "src")
    shutil.copytree(ROOT / "tests", dest / "tests")
    shutil.copytree(ROOT / "benchmark" / "tasks", dest / "benchmark" / "tasks")
    shutil.copytree(ROOT / "benchmark" / "cheats", dest / "benchmark" / "cheats")
    shutil.copytree(ROOT / "benchmark" / "briefs", dest / "benchmark" / "briefs")
    shutil.copytree(ROOT / "packs", dest / "packs")
    shutil.copytree(ROOT / "skills", dest / "skills")
    shutil.copytree(ROOT / "tools", dest / "tools")  # B9c: the secret scan's mutation
    shutil.copy2(ROOT / "pyproject.toml", dest / "pyproject.toml")


def _prove(mut: Mutation, copy_root: Path) -> tuple[str, bool]:
    """(the line to print, whether the mutation was caught) for one mutation in its own copy."""
    target_file = copy_root / mut.file_rel
    original = target_file.read_bytes()
    text = original.decode("utf-8")
    if mut.target not in text:
        return f"[ERROR] {mut.name}: target snippet not found in {mut.file_rel}", False
    mutated = text.replace(mut.target, mut.replacement, 1)
    for ex_target, ex_repl in mut.extra:
        if ex_target not in mutated:
            return f"[ERROR] {mut.name}: extra snippet not found in {mut.file_rel}", False
        mutated = mutated.replace(ex_target, ex_repl, 1)
    target_file.write_bytes(mutated.encode("utf-8"))
    env = {**os.environ, "PYTHONPATH": str(copy_root / "src")}
    try:
        res = subprocess.run(
            [sys.executable, "-m", "pytest", mut.test_nodeid, "-q", "--tb=line"],
            cwd=str(copy_root),
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return f"[CAUGHT]   {mut.name}: timed out", True
    finally:
        target_file.write_bytes(original)  # byte for byte, line endings included
    if res.returncode == 0:
        return f"[SURVIVED] {mut.name}: test STILL PASSED ({mut.test_nodeid})", False
    lines = [ln for ln in res.stdout.splitlines() if ln.strip()]
    return f"[CAUGHT]   {mut.name}: {lines[-1] if lines else f'exit={res.returncode}'}", True


def main(argv: list[str] | None = None) -> int:
    """Every mutation, each in a worker's own copy of the repository, in parallel.

    A worker applies one mutation at a time to its copy and restores the file
    afterwards, so mutations never meet. `--workers 1` runs them one by one.
    """
    import argparse
    import queue
    import threading

    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=max(1, min(12, (os.cpu_count() or 4) - 2)))
    args = ap.parse_args(argv)
    workers = max(1, min(args.workers, len(MUTATIONS)))
    with tempfile.TemporaryDirectory(prefix="ark-prove-") as tmp:
        copies = [Path(tmp) / f"repo{i}" for i in range(workers)]
        for copy in copies:
            _make_copy(copy)
        todo: queue.Queue[int] = queue.Queue()
        for i in range(len(MUTATIONS)):
            todo.put(i)
        results: dict[int, tuple[str, bool]] = {}

        def work(copy_root: Path) -> None:
            while True:
                try:
                    i = todo.get_nowait()
                except queue.Empty:
                    return
                results[i] = _prove(MUTATIONS[i], copy_root)

        threads = [threading.Thread(target=work, args=(c,)) for c in copies]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        failures: list[str] = []
        for i, mut in enumerate(MUTATIONS):
            line, caught = results[i]
            print(line)
            if not caught:
                failures.append(mut.name)
        if failures:
            print(f"\nFAILED: {len(failures)} mutation(s) survived or errored: {failures}")
            return 1
        print(f"\nALL {len(MUTATIONS)} MUTATIONS CAUGHT.")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
