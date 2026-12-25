# Handoff: ARK-Builder

**Date:** 2026-12-25 · **Branch:** `main`

## Status

**Paused on 2026-12-25 by the user.** Anthropic's Consumer Terms allow automated access only with an API key, so ARK must not run on a Claude subscription. It restarts once the user has API access. The steps are under "Status" in [README.md](README.md). The first job is to turn the `PAID_CREDENTIAL_VARS` block in `src/ark/adapters/claude_agent/runner.py` into a requirement for a key. The scheduled live runs (`ark-beta-live-runs`) are paused, and the beta gate's live parts did not run.


**Phase 0 (`phase-0`), Phase 1 (`phase-1`, S1.1–S1.8), and Phase 2 (S2.1–S2.5) are complete, approved, and merged to `main` (`fce0222`).**

- **Roles:** Antigravity plans, builds, tests, and reviews; the user is product owner ([AGENTS.md](AGENTS.md)). Accepted product roles: [ADR-020](docs/decisions/ADR-020-three-tier-roles.md) & [ADR-021](docs/decisions/ADR-021-parallel-haiku-workers.md).
- **Check command:** `uv run --offline python tools/check.py` (Ruff, strict Pyright, import boundaries, secret scan, text integrity, git hook check, pytest, 100% branch coverage on export validators).
- **Mutation proof:** `uv run --offline python tools/prove_tests.py` (154 mutations covering Phase 1 to S4.1).
- **Live model tests:** `ARK_LIVE_MODEL=1 uv run --offline python -m pytest -m live_model` (never part of `check.py`).
- **Dependencies:** one runtime dependency, `claude-agent-sdk==0.2.198` (31 packages hash-locked in `uv.lock`).
- **Stage 1 input:** `RESEARCH.md` is unedited by ARK rules; leave untouched.

## Completed Sessions

- **Phase 0 (`phase-0` tag):** S0.2 ([report](docs/spikes/S0.2-sandbox.md)), S0.3 ([report](docs/spikes/S0.3-models.md)), S0.4 (benchmark v0), gate ([phase-0.md](docs/gates/phase-0.md)).
- **S1.1–S1.8 (`phase-1` tag):** domain, SQLite store, sandbox port, `sbx` adapter, Git + export validator, walking skeleton + crash recovery, local dashboard, multi-project queue.
- **S2.1 (Model port):** `claude-agent-sdk==0.2.198`, locked options, `PreToolUse` deny hook, paid-credential block, self-test, recorded fake, 50/50 mutations.
- **S2.2 (Limits):** plan reserve, `MIN_PLAN_WAIT`, crash full-cap charging, `PLAN_LIMIT` auto-continue, SEC-12, 62/62 mutations.
- **S2.3 (Tools and sessions):** 8 sandbox tools, path validation, trimming, `PRUNED_DIRS`, snapshot, roles, §7.4 prompt order, `ark` MCP wrapper, `sbx` parity, NFR-07 live 89.5%, 75/75 mutations.
- **S2.4 (Loop limits):** `LoopDetector`, `HandoverNote`, paid-usage clear after `self_test`, `session_loop`, 86/86 mutations.
- **S2.5 (Worker trial — Phase 2 gate PASSED):** Parts A–C complete (`haiku_direct` 6/6, 0.18 vs 2.29 pts/solved against `sonnet_medium`); ADR-020 & ADR-021 Accepted; ADR-015, PRD (FR-43/49), and Plan (S4.1/S4.2) updated.
- **S3.1 (Python pack):** data-only `packs/python/`, hash-pinned tools lockfile, host wheelhouse (`.ark/wheelhouse/`, 8 verified wheels, `9.37s` offline install), AST public-signature extractor, `sbx` network-policy proof (`9c55901`).
- **S3.2 (Verifier):** clean-sandbox verifier, result parsers, exact junit `classname::name` matching, `LimitHit` rules, 3-worker `sbx` smoke test (`3692.1 -> 1194.6 -> 4281.9 MiB`, ADR-021), merged to `main` as `04499eb` by Claude (check passed, 1059 tests).
- **S3.3 (Integrity):** protected files & startup/config hijack removal (`conftest.py`, `pytest.ini`, `pyproject.toml`, `sitecustomize.py`, `*.pth`), write-set enforcement, ledger check (S3.1 AST extractor), expected-test junit verification closing the spoofing gap (`-c /tmp/ark-pytest-<tok>.ini --rootdir=/workspace`, `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`, `--noconftest`, `-p no:cacheprovider`, mandatory strict junit XML), integrity lint rules (skips, xfails, swallowed errors, bare except, file/line suppressions), package policy + `request_package` + stdlib OSV fail-closed client, secret check (`find_secrets`). On real `sbx`: 11/11 cheats (`c01`–`c11`) rejected, 4/4 brief references (`b1`–`b4`) passed with 0 findings. Claude's review then found two cheats that passed (in-process pytest patching, a fake `pytest` module), fixed by `-P` + tool-first paths + module-shadowing check, the ARK pytest guard plugin, and a harness-tampering scan (ADR-008 Decision 5, cheats `c12`–`c14`). Real `sbx` after the fixes: 14/14 cheats rejected, 4/4 references passed. Merged to `main` as `2fd5422` by Claude with the user's approval (check passed).
- **S3.4 (Repair loop, in progress):** `app/routing.py` (ADR-020 routing, attempt table, effort from `role_config`, FR-54 suggestion) and `app/repair.py` (`run_task`: fresh-sandbox attempts, light worker → worker with failed output, worker → lead review → worker, lead rescue at high effort, blocked after the third failure with the branch unchanged; disputes, usage, plan, provider and infrastructure stops use no attempt; crash-safe via stored events). Seeded-bug trial (`benchmark/repair/r1..r6`, `tools/run_repair_trial.py`, real `sbx` + plan): **6/6 fixed on attempt 1** (light 0.12–0.14 pts each, Sonnet 2.3–3.0); forced first failures showed live light→worker escalation (r1) and worker→lead review→worker (r4) working.

- **S4.1 (Skills, merged as `c70f8d4`):** skill library stored by content hash (altered copies never load, SEC-21), import scan and approval-gated import, skill cards and code-enforced selection rules ([ADR-022](docs/decisions/ADR-022-skill-cards-and-selection.md), Accepted), `load_skill`/`read_skill_file`, `ark skills` CLI, 6 built-in + 3 Python pack skills, 34 of the user's skills imported (43 in the library). Live trial: skills assigned to r4–r6 all fixed (cost 2.0–3.1× the points, about 5 points a task; the user keeps the rule and wants skills judged by quality) ([review](docs/reviews/S4.1-skills-review.md)).

- **S4.2 (Intake and research, merged as `00b938c`):** new-project page (brief typed or from a file, depth, own research files with optional check), scope check decided in code from pack kinds, at most five questions with skip assumptions, research session with web search only (WebFetch off: it reaches local ports), brief checked in code (five questions, only links the searches returned, ARK-stamped read dates), continue/change/stop approval bound to the brief's hash (SEC-09). Trial: 3/3 out-of-scope briefs declined; 4/4 briefs researched within limits (9.8–15.5 of 60 points); link hand-check 68% strict / 84% with partial support, 65% / 87% after tightening the prompt, and **93% strict / 100% with partial support after adding ARK's page reader (ADR-023, Accepted)**, which meets the 90% target ([review](docs/reviews/S4.2-intake-research-review.md)).

- **S4.3 (Spec and architecture, merged to `main` with the user's approval on 2026-12-23):** spec and design sessions checked in code (each criterion has a source and a check method, vague words need values, drivers cite criteria, the simplest option is always present), package vetting through PyPI and OSV, an independent design review with one fix session, the direction gate with ARK's notes and re-approval diffs (FR-09). Trials: held-out traps d1–d4 4 of 4 avoided after two ARK bugs were fixed; development traps e1–e8 8 of 8 avoided with simulated answers ([review](docs/reviews/S4.3-spec-architecture-review.md), [baseline plan](docs/plans/S4.3-baseline-plan.md)).

- **S4.4 (Plan, approval, tests, merged to `main` with the user's approval on 2026-12-24):** the plan is checked in code: cycles are named, every criterion must be covered, uses must come from dependencies, write-sets stay safe and inside design modules, packages must be the design's, and a plan has at most 15 tasks. Provides are Python stubs read by the ledger's extractor. Code decides the build order, the route preview (ADR-020) and the usage estimate. The plan gate's hash covers the plan, the limits and the direction approval; a newer spec or design voids it (SEC-17). A separate acceptance-test session per task is checked statically, then run in a clean sandbox on placeholders made from the stubs: every test must fail, for the right reason (must-fail-first). ADR-024 is Proposed ([review](docs/reviews/S4.4-plan-tests-review.md)).

*(Older build briefs, evidence dumps, Phase 0 probes and the review notes for S0.4–S3.4 are in Git history.)*

## Key References

- [PRD.md](PRD.md) · [ARCHITECTURE.md](ARCHITECTURE.md) · [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md)
- [docs/DECISION_MAP.md](docs/DECISION_MAP.md) · [docs/decisions/](docs/decisions/README.md) (ADR-001 to ADR-023 Accepted; ADR-024 Proposed)
- [benchmark/](benchmark/README.md) (ARK's models must never see this)

## Open Items & Follow-ups

- Windows 11 Home, 15.2 GB RAM, Python 3.13, `uv` (0.13.16), Git, `sbx`. Run `sbx daemon start` / `sbx login` before `-m sandbox` tests.
- Open from S0.3/S2.5: plan-limit and paid-usage events are tested with recorded events only.
- Accepted S1.4 risk: `sbx` clipboard process — S3.2 must verify in a fresh sandbox. SEC-19 other-Windows-user case is scheduled for S5.4.
- `run_guarded_session` should drop the plain `runner` path so loop detection cannot be skipped.
- `PauseReason.USAGE_LIMIT` covers both paid-usage blocks and run/task limits; split it when dashboard resume is built.
- `tests/test_agent_nfr07_live.py` should assert `turns >= 10`.
- `tests/test_agent_tools_sandbox.py` should assert the expected file list (not only equality with the fake).
- `PRUNED_DIRS` hides real source files in folders named `build`, `dist`, or `target`; revisit when packs/projects need them.
- Done in S3.4: `SessionSpec.effort` comes from `role_config(kind)` through `app/routing.build_session_spec`; `test_session_spec_effort_always_comes_from_role_config` and mutation `S34_effort_from_role_config` fail if it is omitted.
- Add 2–3 harder fixtures (multi-file, ambiguous spec, interface change) before the v0.1 benchmark so Haiku and Sonnet can actually be told apart.
- Phase 3 3-worker smoke test: completed in S3.2 (3 concurrent real `verify_commit` runs: `3692.1 -> 1194.6 -> 4281.9 MiB`, ~`2.44 GiB` drop; see ADR-021).
- Resolved in S3.3: pytest spoofing gap closed (ARK-owned pytest config, `--rootdir=/workspace`, plugin autoload disabled, `--noconftest` when no protected `conftest.py`, strict mandatory junit XML cross-checked against expected tests), plus the review fixes in ADR-008 Decision 5.
- S3.3 real-`sbx` integrity suite passed after the review fixes (2026-12-22, 571.95 s): 14/14 cheats `c01`–`c14` rejected (c14 only by the guard), 4/4 references passed with 0 findings. Expected tests for hidden-test runs are now collected inside `sbx` with `pytest --collect-only`, because parametrized node ids carry their parameters; S4's test-writer must produce expected ids the same way.
- Fixed in S3.4: the `S25_brief_session_real_points` mutation target was repaired.
- S3.4 open: the seeded-bug fixtures were easy (all fixed first time); add harder ones before relying on repair-rate numbers, and the attempt-3 lead rescue and blocking were only exercised by tests, not live. A branch moved by the user mid-attempt pauses the run as `USER` (`candidate.discarded` event); the dashboard (S4.5+) should show that reason. The failure-review session gets no repository snapshot, only ARK's failure record and the task. Scheduling across tasks stays in S4.5.
- For S3.4: `verify_commit` now requires `protected_files` and `expected_tests` (pass `None` only on purpose), and `verify_package_requirements` requires `osv_checker` and `registry_checker`. The S3.3 sandbox test still runs only install/build/test for references; add lint/type-check once references are known to pass basedpyright strict.
- S4.1 decisions: (1) ADR-022 skill cards and selection, accepted 2026-12-23; (2) decided 2026-12-23: keep ADR-015's "2–3 skills load in full"; judge skills by quality (pass rate, attempts, rescues) on harder fixtures, not by points; (3) done: the 6 optional skills were imported (user: skills are added for what a task needs, not to save tokens).
- S4.1 follow-up done: the 6 optional skills imported (judged by task value); `python-secure-coding` pack skill written; the failure review and the next attempt get the failed diff; SDK native skills compared on paper (keep ARK's tools: native ones need Claude Code's host-side `Skill` tool). Still open: harder fixtures to judge skills by quality. For the trial, five imported skills were switched on library-wide for the build stage (`ark skills set <name> build off` to undo).
- Later option: `sbx template save` (snapshot a sandbox with tools installed) could replace the ~9 s offline wheelhouse install if many tasks run.
- S4.2: research reads public pages through ARK's own `read_page` (ADR-023, Accepted): public addresses only, checked after DNS lookup and pinned, no topic or keyword filtering, unverified-TLS sites read but marked. Each fact must cite a page the session read. The run limit for intake and research is a fixed 500 points in `cli/bootstrap.py`; the plan gate (S4.4) should own it.
- User action: keep paid extra usage off; no API keys set; create private GitHub remote (D4); decide on the uncommitted edit in `RESEARCH.md`.

## Next Step

**S4.4 is merged.** Trials: the dev plans gave 8 of 8 and the held-out plans 4 of 4, each keeping its design's trap-avoiding choice. Fixes followed: the scaffold owns `__init__.py` and manifests, `guarded_provides` replaces the interface-change route, and submitted text that secret redaction would change is refused ([review](docs/reviews/S4.4-plan-tests-review.md)). ADR-024 is still Proposed and waits for the user's accept or change.

**Follow-up merged (`s4.4-test-strength`, 2026-12-24):** the user approved the test-strength checks from [docs/research/plan-and-test-practice.md](docs/research/plan-and-test-practice.md).
- The test session now rejects tests that pass on code that does nothing, and test files that fail lint or strict types.
- The plan's stubs must fit together.
- The ledger extractor unquotes forward references.

The note also judges icm-architect, gstack, pstack, mattpocock/skills and LLM Wiki for ARK.

**S4.5 (Build)** is merged to `main` with the user's approval on 2026-12-24: scaffold, build loop, final acceptance with integration repair, and the wiring ([review](docs/reviews/S4.5-build-review.md)). The live wordstats trial completed: Handover with all 14 criteria passed, about 96 points. On the way it found and fixed three integration bugs: unprotected scaffold files, the pack's test command missing from the brief, and the scaffold test not on the expected list. Plans with third-party packages stop at Scaffold until project package installs are built.

**Decided 2026-12-24 ([ADR-026](docs/decisions/ADR-026-beta-scope.md)):** the first beta builds every planned project kind, B1 to B12, each verified by ARK's code. There is no size limit ([ADR-025](docs/decisions/ADR-025-no-size-limit-and-breadth-first.md)). The user's standing approvals for B1–B12 are recorded in Claude's memory: merge after checks, live trials up to 300 points each, official pinned downloads only.

- **B1 Project packages is merged** ([review](docs/reviews/B1-project-packages-review.md)). The live csvtable trial reached Handover with `tabulate` installed offline from a hash-checked lock: 21 criteria passed, 1 unverified.
- **B2 Milestones is merged** ([review](docs/reviews/B2-milestones-review.md)). The live kvstore trial reached Handover in two milestones, with all 27 criteria passed, for about 154 points.
- **B3 Handover, dashboard controls and per-task skills is merged** ([review](docs/reviews/B3-handover-controls-review.md)). Runs end COMPLETE or INCOMPLETE with `EVIDENCE.md`. The user picks models per role and the worker count on the project page, and the lead assigns build skills per task. The fresh wordstats trial ended COMPLETE with 18 verified, for about 89 points.
- **B4a TypeScript (no third-party packages) is merged** ([review](docs/reviews/B4a-typescript-review.md), [ADR-028](docs/decisions/ADR-028-typescript-toolchain.md)). The live `tally-ts` trial reached Handover with 24 verified and 1 unverified, for about 72 points.
- **B4b npm packages is merged** ([review](docs/reviews/B4b-npm-packages-review.md)). TypeScript projects resolve npm packages in a registry-only sandbox with install scripts off, vet them against npm and OSV, and ARK unpacks the hash-checked tarballs itself. The live `durs` trial ended COMPLETE with 24 verified, for about 113 points; `ms` and `@types/ms` were added mid-build.
- **B5a HTTP APIs is merged** ([review](docs/reviews/B5a-http-apis-review.md)). Both packs build HTTP APIs, tested over real loopback HTTP. The live `notes` trials ended COMPLETE in Python (25 verified, about 123 points) and TypeScript (24 verified, about 109 points).
- **B5b web apps is merged** ([review](docs/reviews/B5b-web-apps-review.md)). Web apps are tested in Debian's headless Chromium, pinned by SHA-256 and unpacked offline, through Playwright, with axe-core accessibility and page-weight checks. The live `todo` trial ended COMPLETE: 17 passed (most in the browser), 8 manual, about 211 points. The spec note that keeps in-page behaviour out of `manual` is unit-tested; check it on the next web app trial.
- **B6 reopen and extend is merged** ([review](docs/reviews/B6-reopen-extend-review.md)). A finished project can be reopened with a new brief: a new milestone after the end, keeping every built criterion, module and test. The live reopen of `notes` (adding `PUT /notes/N`) reached Build of the new milestone, then ARK's usage reserve paused it (seven-day window at 75%, resets 2026-12-27 19:00 UTC). **Resume first after the reset:** `uv run python tools/run_build_trial.py --resume .ark/s45/20261224T134929Z`.
- **B7 security is merged** ([review](docs/reviews/B7-security-review.md)). It adds a review panel whose findings count only with a test that fails now, an OSV audit of every locked version at handover, server safety criteria and header checks, and bandit rules in the Python template. The panel's live trial waits for the usage reset.
- **B8 efficiency is merged** ([review](docs/reviews/B8-efficiency-review.md)). It adds usage by stage with the cache's share, calibrated estimates at the plan gate, test-writing lookahead with 2 or 3 workers, and an optional local model for the scope check. Measured over the trials: 1,143 points, 71% cached; test writing (348) and design plus plan (366) cost more than building (322).
- **B9a Go is merged** ([review](docs/reviews/B9a-go-review.md), [brief](docs/plans/B9-brief.md)). A Go pack, with Go 1.27.5 from go.dev pinned by SHA-256 and unpacked offline, `go test -json`, vet and gofmt, a ledger, boundaries and placeholders. It uses the standard library only for now.
- **B9b Rust is merged** ([review](docs/reviews/B9b-rust-review.md)). The Rust pack uses Rust 1.101.0's own components from static.rust-lang.org, pinned by SHA-256 and unpacked offline. Code is built for musl and linked by `rust-lld`, since the sandbox has no C linker. It adds `cargo test` over `tests/`, fmt and clippy, a ledger, boundaries and `todo!` placeholders. It uses the standard library only for now.
- **B9c data pipelines and security tools is merged** ([review](docs/reviews/B9c-data-security-review.md)). Both are project kinds in all four packs, with rules for the spec, design, plan and tests, and safety criteria checked in code. The scope check declines tools that attack other systems. A pipeline's tests must write in a temporary folder; the real-sandbox test passes in all four packs.
- **B9d infrastructure code is merged** ([review](docs/reviews/B9d-infrastructure-review.md)). A Terraform pack runs on OpenTofu 1.13.13, with HashiCorp's `aws` and `random` providers in an offline mirror, all pinned by SHA-256. It runs `tofu validate`, `tofu fmt` and `tofu test` against mocked providers, so nothing is deployed. B9 is complete.
- **B10a mobile apps is merged** ([review](docs/reviews/B10a-mobile-review.md), [brief](docs/plans/B10-brief.md)). A `mobile_app` is an installable web app (PWA), tested in headless Chromium on a 390x844 touch phone, installable and offline. `check_page` now evaluates axe-core through the driver, so a strict CSP is fine.
- **B10b desktop apps is merged** ([review](docs/reviews/B10b-desktop-review.md)). A `desktop_app` is a Tk app in the Python pack. Its tests run on a virtual display: Debian's Tk and Xvfb, pinned and unpacked offline, with Xvfb's compiled-in `xkbcomp` path relocated. B10 is complete.
- **B11 machine learning at CPU scale is merged** ([review](docs/reviews/B11-ml-review.md), [brief](docs/plans/B11-brief.md)). An `ml_model` project uses scikit-learn and NumPy through B1's packages. It is seeded and measured on held-out data. GPU libraries are refused, and untyped packages go into basedpyright's `allowedUntypedLibraries`.
- **B12, the beta gate, is merged: its offline parts pass** ([gate](docs/gates/beta.md), [security review](docs/reviews/B12-security-review.md)). It adds 12 briefs for every kind (`benchmark/beta/suite.toml`), with hidden tests and sandbox-verified references for 6, plus capped downloads. `tools/run_beta_suite.py` runs ARK on the suite, and `tools/verify_benchmark.py --grade` grades any tool's project.
- **Next, after the usage reset (2026-12-27 19:00 UTC):** resume the B6 reopen, run the suite with `--next` (one brief per session, under 300 points), and the user runs plain Claude Code on the same briefs for the comparison. Then the user decides the beta gate.
- **Beta readiness is merged** ([review](docs/reviews/beta-readiness-review.md)). It adds:
  - `install.ps1` with coded checks (ARK-I01–I10) and `install-log.txt`, plus a root `README.md` guide.
  - Problems with a reference (`ARK-XXXXXX`), a redacted log in `~/.ark/logs/problems.log`, a copyable report on the page, a 500 page for any crash, and `ark report`.
  - Working progress, "Run until it needs me" and "Stop after this step".
  - A "Needs you" card with buttons for every pause: resume, unblock, skip, retry tests, keep or drop a test, retry a package.
  - Run, per-task and intake limits as project settings. The plan gate shows them and re-opens without a model call when they change; the build uses the approved ones.
  - Fixes: forms failed with 403 in Chromium browsers (`Referrer-Policy`), there was no resume for a build pause, and nothing went on after a package decision. The 3 sandbox tests failing on `main` were fixed.
- **Decided 2026-12-25:** not on a subscription. ARK is paused until it runs on an API key (see Status above).

For S4.5: the scaffold creates every design package's `__init__.py` and installs the plan's packages; each task's `declared_provides` is `guarded_provides(plan, tid)`.


Open ideas:
- Make research's "check the obvious choices" a checked brief field (d2 never considered LiteLLM); measure it on the dev set.
- A stronger model for the reviewer.
- Turn on a security skill for the review stage. After a skill change, run `ark skills install-bundled` so the new `critique-design` skill is installed. Do not commit directly to `main`. Planned later: a UX session (not yet in the plan) and S4.8 Experience (in the plan).
