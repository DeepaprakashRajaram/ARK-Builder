# Phase 1 gate

**Date:** 2026-12-20 · **Verified commit (`main`):** `81665b0` · **Status:** **Approved by user (2026-12-20).**

The gate rule ([plan §3](../../IMPLEMENTATION_PLAN.md#3-sessions)): all Phase 1 security criteria (and Phase 0 carry-forward criteria) pass on the laptop, then re-plan later phases from actual progress.

## Security criteria

| ID | Requirement (short) | Evidence (all run on `81665b0`) | Result |
| :--- | :--- | :--- | :--- |
| SEC-01 | Host files unreachable from a sandbox | `pytest -m sandbox`: `test_sec01_host_files_unreachable` | **Pass** |
| SEC-02 | No host credential or Claude sign-in inside | `pytest -m sandbox`: `test_sec02_no_host_credentials_inside` | **Pass** |
| SEC-03 | Host, LAN, metadata unreachable in either network mode | `pytest -m sandbox`: `test_sec03_sec04_network_isolation_and_install_mode` | **Pass** |
| SEC-04 | Offline fails all; install mode allows listed registries only | `pytest -m sandbox`: `test_sec03_sec04_network_isolation_and_install_mode` | **Pass** |
| SEC-05 | Processes, memory, disk, time contained; removed ≤ 30 s | `pytest -m sandbox`: `test_sec05_fork_bomb_contained_and_no_privilege_escalation`, `test_setsid_and_spoofed_clipboard_and_forking_children_killed`, `test_sigterm_trapping_command_hits_time_limit`, `test_export_5000_long_filenames_within_time_limit` | **Pass** |
| SEC-06 | Sandboxes isolated from each other | `pytest -m sandbox`: `test_sec06_two_sandboxes_isolated`, `test_two_sandboxes_are_isolated` | **Pass** |
| SEC-07 | Export validator rejects every §8.3 case; no disk writes | `tests/test_export_validator.py` (100% branch coverage: 198 stmts, 102 branches, 0 miss); `prove_tests.py`: `SEC07_non_regular_member_rejected`, `G4_tar_block_framing`, `G5_windows_forbidden_chars` | **Pass** |
| SEC-08 | Planted hooks, filters, Git settings never run on host | `tests/test_git_repo.py` (`test_sec08_*`); `prove_tests.py`: `SEC08_hooks_disabled`, `SEC08_hostile_config_refused`, `SEC08_git_file_pointer_refused` | **Pass** |
| SEC-10 | Unhealthy/missing backend refuses to start a run | `pytest -m sandbox`: `test_sec10_self_test_passes_and_fails_closed`; `test_health_and_require_healthy_fail_closed`; `prove_tests.py`: `S16_require_healthy_fail_closed` | **Pass** |
| SEC-11 | Planted secrets never reach DB, logs, reports, or errors | `tests/test_store_secrets.py` (40 tests) | **Pass** |
| SEC-16 | Deps hash-locked, no known high/crit CVEs, no secret in history | `pyproject.toml` `dependencies = []`; `uv.lock` has 12 entries (`ark-builder` + 11 dev packages); `coverage 7.18.0` checked via web search (no advisories); prior 11 checked in [phase-0.md](phase-0.md). History scan: `81` commits, `508` unique blobs, **`0` hits** | **Pass** |
| SEC-18 | Leftover sandboxes reaped after ARK is killed | `pytest -m sandbox`: `test_sec18_reap_removes_leftovers_after_ark_killed` | **Pass** |
| SEC-19 | Dashboard resists hostile pages, forged Host, missing auth, replay | `tests/test_web_security.py`, `tests/test_web_browser.py` (headless Chrome); `prove_tests.py`: `SEC19_host_header_check`, `SEC19_csrf_check`. *Note:* relies on the in-memory one-time start code and an `HttpOnly; SameSite=Strict` cookie (no OS-level loopback ACL test) | **Pass, except the other-Windows-user case, which is by design and untested** (test scheduled in S5.4) |
| SEC-20 | Planted scripts, markup, links never execute or load remote assets | `tests/test_web_security.py`, `tests/test_web_browser.py`; `prove_tests.py`: `SEC20_safe_text_escape` | **Pass** |
| SEC-22 | Work, crashes, rollback, deletion stay inside one project | `tests/test_several_projects.py` (SEC-22, 10-point A/B switch, binary keep/set-aside, slot/queue, relocate/forget); `prove_tests.py`: `S18_single_working_slot`, `S18_forget_event_trigger_guard`, `S18_sync_slot_held` | **Pass** |
| SEC-23 | Claude process cannot touch host; user settings ignored | Verified in [S0.3-models.md](../spikes/S0.3-models.md) (`PreToolUse` hook required). Automated `AgentRunner` test lands in **S2.1** | **Pass** (spike) |

## Verification runs on `81665b0` (2026-12-20)

- **`uv run --offline ark doctor`:** exit `0` — `sbx_daemon`, `sbx_settings`, `sbx_policy` (global deny-all), `sbx_disk` (65.1 GB free), `host_ram` (3.24 GB free) all `[OK]`.
- **`uv run --offline python tools/check.py`:** exit `0` (3m21s) — Ruff lint/format (70 files), strict Pyright (0 errors), import boundaries, secret scan (240 files), text integrity, git hook check, **773 + 58 = 831 non-sandbox tests passed**, **100% branch coverage** on `export_rules.py` and `export_validator.py`.
- **`uv run --offline python tools/prove_tests.py`:** exit `0` (1m1s) — **28/28 mutations caught**.
- **`uv run --offline python -m pytest -m sandbox -v --tb=short; sbx ls --json`:** exit `0` (10m46s) — **42/42 passed**, `sbx ls --json` returned `[]`.
- **Full Git history secret scan (`tools/secret_scan.py`):** `commits=81 unique_blobs=508 hits=0`.

## Session completion (Phase 1)

S1.1 (`domain`), S1.2 (`store`), S1.3 (`fake_sandbox` + contract), S1.4 (`docker_sandbox` + `ark doctor`), S1.5 (`git_repo` + export validator), S1.6 (`app` walking skeleton + 10-point crash recovery), S1.7 (local dashboard + Chrome test), and S1.8 (several projects, slot, FIFO queue, forget/relocate) are all merged to `main`.

## Decision & Phase 2 readiness

- **Phase 1 gate approval:** **Approved** by the user on 2026-12-20; merged to `main` and tagged `phase-1`.
- **Carry-forward to Phase 2:**
  - **S2.1 (Model port):** implement `AgentRunner` over Claude Agent SDK with mandatory `PreToolUse` deny hook and automate SEC-23.
  - **S2.5 (Worker trial):** measure Pro weekly point capacity and Haiku-vs-Sonnet weighting (PRD A6).
