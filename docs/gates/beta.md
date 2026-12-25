# Beta gate (B12)

**Date:** 2026-12-25 · **Status:** **Offline parts pass; the live parts wait for the plan's usage reset** (2026-12-27 19:00 UTC). The gate decision is the user's once they have run.

The gate rule ([ADR-026](../decisions/ADR-026-beta-scope.md), B12): benchmark briefs for every kind, the security review again, and the comparison with plain Claude Code.

## What B1–B12 added

| Session | Adds | Review |
| :--- | :--- | :--- |
| B1–B3 | Project packages, milestones, handover and controls | [B1](../reviews/B1-project-packages-review.md) · [B2](../reviews/B2-milestones-review.md) · [B3](../reviews/B3-handover-controls-review.md) |
| B4 | TypeScript, and npm packages | [B4a](../reviews/B4a-typescript-review.md) · [B4b](../reviews/B4b-npm-packages-review.md) |
| B5 | HTTP APIs and web apps | [B5a](../reviews/B5a-http-apis-review.md) · [B5b](../reviews/B5b-web-apps-review.md) |
| B6–B8 | Reopening projects, security, efficiency | [B6](../reviews/B6-reopen-extend-review.md) · [B7](../reviews/B7-security-review.md) · [B8](../reviews/B8-efficiency-review.md) |
| B9 | Go, Rust, data pipelines, security tools, infrastructure | [B9a](../reviews/B9a-go-review.md) · [B9b](../reviews/B9b-rust-review.md) · [B9c](../reviews/B9c-data-security-review.md) · [B9d](../reviews/B9d-infrastructure-review.md) |
| B10 | Mobile (installable web apps) and desktop (Tk) apps | [B10a](../reviews/B10a-mobile-review.md) · [B10b](../reviews/B10b-desktop-review.md) |
| B11 | Machine learning at CPU scale | [B11](../reviews/B11-ml-review.md) |

## Criteria

| Criterion | Evidence | Result |
| :--- | :--- | :--- |
| Benchmark briefs for every kind | `benchmark/beta/suite.toml`: 12 briefs, 10 kinds, 5 languages. Hidden tests for 6 (b1, b2, b5–b8): `tools/verify_benchmark.py` passed 95 checks in a sandbox, with every reference passing and every broken variant failing | **Pass** (offline) |
| The security review again | [B12 security review](../reviews/B12-security-review.md). One finding, unbounded downloads, was fixed | **Pass** |
| ARK builds every kind | Each kind's real-sandbox tests pass; live trials so far: wordstats, csvtable, kvstore, tally-ts, durs, notes in Python and TypeScript, todo web | **Partly**: the B6–B11 kinds have had no live trial yet |
| Comparison with plain Claude Code | Harness ready: `tools/run_beta_suite.py` and `tools/verify_benchmark.py --grade` | **Pending** (live) |

## Live runs after the reset

> **Paused on 2026-12-25.** These runs need ARK to run on an API key first; see "Status" in [README.md](../../README.md). They did not run on the subscription.

Each session stays under 300 points; ARK's usage reserve may pause a run, which `--next` resumes.

1. Resume the B6 reopen of notes:

   ```powershell
   uv run python tools/run_build_trial.py --resume .ark/s45/20261224T134929Z
   ```

2. Run ARK on the suite, one brief per call:

   ```powershell
   uv run python tools/run_beta_suite.py --next
   ```

3. Plain Claude Code, run by the user in an empty folder for each brief. Give it the brief's text, and at the end note the **Estimated cost** in `/usage`'s Session block (list prices, ARK's basis; ×100 for points). Then grade the result:

   ```powershell
   uv run python tools/run_beta_suite.py --grade b6-orders D:\plain\orders --tool plain --points 40
   ```

4. Print the comparison table:

   ```powershell
   uv run python tools/run_beta_suite.py --report
   ```

The comparison is ARK against plain Claude Code on the hidden tests passed and the points used, per brief. Twelve briefs at about 100–200 points each need several sessions over several days.
