# ARK — Implementation Plan

**Date:** 2026-12-17 · **Status:** Draft for human review. **No session may start before approval.**
**Builds:** [PRD.md](PRD.md) · **Follows:** [ARCHITECTURE.md](ARCHITECTURE.md) · **Open decisions:** [DECISION_MAP.md](docs/DECISION_MAP.md)

## 1. How this plan works

- A **phase** ends with something that can be demonstrated, and with a human decision to continue.
- A **session** is one focused unit of work: one branch, one reviewable change, small enough for one coding-agent conversation. There are 34.
- **Dependencies are strict.** A session starts only when everything it depends on is merged.
- **Exit criteria are commands or measurements**, not opinions. If one cannot be met, stop and raise it. Do not weaken it quietly.
- Sizes are relative (S, M, L). There are no calendar dates, because there is no record yet of how fast this project moves. Re-plan at the end of Phase 1, when there is.

The order puts the riskiest unknowns first. Phase 0 can end or redirect the project early if the sandbox, the Agent SDK or the Pro limits do not work as hoped.

### 1.1 Who does what

The user set these roles on 2026-12-18, changed them on 2026-12-19, and updated them on 2026-12-20 ([AGENTS.md](AGENTS.md#roles)): **Antigravity has taken over ARK-Builder from Claude** and now plans, builds, tests, and reviews. The user remains product owner.

| Role | Responsibility |
| :--- | :--- |
| **User** | Product owner. Approves architecture, security decisions, phase gates, merges, pushes, new dependencies, paid APIs, and major changes |
| **Antigravity (Gemini)** | Plans, builds, tests, and reviews (including core and security-critical code, adversarial tests, research, repository analysis, documentation, and UI) |

Security-critical sessions are marked ★. Because Antigravity now both builds and reviews, each session ends with a skeptical code review, independent repros where risk is high, and a `docs/reviews/` note before stopping for user approval.

| Session | Status / Owner |
| :--- | :--- |
| S1.1 Domain, S1.2 Store (done) | Built by Claude Code, reviewed by Antigravity |
| S1.3 Sandbox port, ★ S1.4 Sandbox adapter (done) | Built by Antigravity, reviewed by Claude Code |
| ★ S1.5 Git and export (done) | Built by Antigravity; initially reviewed by Claude Code; re-checked by Antigravity (2026-12-20); merged |
| ★ S2.1 Model port | Built by Claude Code (user's decision, 2026-12-21); reviewed by Antigravity before merge |
| S1.6 Walking skeleton and all remaining sessions (S1.6–S5.5 except S2.1, phase gates) | Antigravity plans, builds, tests, and reviews; **User** approves merges and phase gates |

**How a session runs.** One branch per session: write a short brief, build, test, review skeptically (checking that each protection test fails when its protection is removed), update `HANDOFF.md` and `docs/reviews/`, and stop for user approval. Never merge, push, add a dependency, use a paid API, or touch `RESEARCH.md` without the user's explicit OK.

Research notes from any tool go in `docs/research/`. `RESEARCH.md` stays the Stage 1 input. A note that recommends changing the plan needs an assessment and, if accepted, a decision record before it takes effect.

## 2. Phases

| Phase | Outcome | Sessions | Demonstration at exit |
| :--- | :--- | :---: | :--- |
| **0. Prove the risky parts** | The sandbox, the Agent SDK and the Pro plan's limits are measured on this laptop | 4 | Spike reports with numbers |
| **1. Safe kernel** | Commands run isolated, state survives crashes, rollback works, and all of it is visible in the dashboard | 8 | In the dashboard, a scripted agent works on project A. Pause it, work on B, return to A, kill ARK midway, and resume. |
| **2. Coding agent** | A worker completes a task from the lead's instructions, within limits, at no cost | 6 | One task solved by the worker and one by rescue, with a usage report |
| **3. Trustworthy verification** | Cheating and broken work are caught | 4 | Known cheats are rejected |
| **4. Full lifecycle (v0.1)** | Brief to handover, for Python, with research, architecture selection and skills | 7 | A CLI tool built from a paragraph, with the research and design choice on view |
| **5. Second language (v1.0)** | TypeScript, HTTP APIs, reopening finished projects, hardened | 5 | Six-brief benchmark |

```mermaid
flowchart TD
    S01[S0.1 Repo] --> S02[S0.2 Sandbox spike]
    S01 --> S03[S0.3 Model spike]
    S01 --> S04[S0.4 Benchmark]
    S01 --> S11[S1.1 Domain]
    S11 --> S12[S1.2 Store]
    S02 --> S13[S1.3 Sandbox port]
    S11 --> S13
    S13 --> S14[S1.4 Sandbox adapter]
    S11 --> S15[S1.5 Git and export]
    S12 --> S16[S1.6 Walking skeleton]
    S14 --> S16
    S15 --> S16
    S16 --> S17[S1.7 Dashboard]
    S17 --> S18[S1.8 Several projects]
    S03 --> S21[S2.1 Model port]
    S11 --> S21
    S12 --> S22[S2.2 Limits]
    S21 --> S22
    S16 --> S23[S2.3 Tools and sessions]
    S22 --> S23
    S23 --> S24[S2.4 Loop limits]
    S24 --> S25{S2.5 Worker trial}
    S04 --> S25
    S25 --> S26[S2.6 Free helper]
    S17 --> S26
    S16 --> S31[S3.1 Python pack]
    S31 --> S32[S3.2 Verifier]
    S32 --> S33[S3.3 Integrity]
    S25 --> S34[S3.4 Repair loop]
    S33 --> S34
    S25 --> S41[S4.1 Skills]
    S17 --> S41
    S41 --> S42[S4.2 Research]
    S42 --> S43[S4.3 Spec and architecture]
    S43 --> S44[S4.4 Plan and tests]
    S34 --> S44
    S44 --> S45[S4.5 Build]
    S45 --> S46[S4.6 Handover]
    S46 --> S47{S4.7 v0.1 gate}
    S18 --> S47
    S26 --> S47
    S47 --> S51[S5.1 TypeScript]
    S47 --> S52[S5.2 HTTP API]
    S47 --> S53[S5.3 Reopen projects]
    S51 --> S54[S5.4 Security review]
    S52 --> S54
    S53 --> S54
    S54 --> S55{S5.5 v1.0 gate}

    classDef gate fill:#FFD700,stroke:#333,stroke-width:2px,color:#000000
    classDef risk fill:#FFB6C1,stroke:#DC143C,stroke-width:2px,color:#330000
    class S25,S47,S55 gate
    class S02,S03 risk
```

Work that can overlap: S0.2, S0.3 and S0.4; then S1.2, S1.3 and S1.5; then S1.7, S1.8 and S3.1 to S3.3 alongside S2.1 to S2.4.

## 3. Sessions

### Phase 0 — Prove the risky parts

**Needs from the user first:** approval of this plan, decisions D1 to D5 in the [decision map](docs/DECISION_MAP.md), Windows Hypervisor Platform enabled, a Docker sign-in, Claude Code installed and signed in with the Pro plan, and paid extra usage turned off in the Claude account. No API key is needed, and none should be set.

| Session | Work | Depends on | Exit criteria |
| :--- | :--- | :--- | :--- |
| **S0.1** Repository baseline (S) | `git init`; commit the Stage 1 and 2 documents; ignore rules; LF line endings; `uv` project with Ruff, Pyright (strict), pytest and the import check; one `check` command; secret scan before commit | Approval | `check` passes on an empty package. A deliberately forbidden import fails it. A planted fake key is blocked from commit. Tag `stage2-approved` exists. |
| **S0.2** Sandbox spike (M) | On a throwaway branch: try `sbx` against the ADR-003 list. If any item fails, try the gVisor fallback with the same tests. Also test whether a WSL distro with automount off can still reach `C:`. | S0.1 | Report `docs/spikes/S0.2-sandbox.md` gives measured results for each ADR-003 condition. ADR-003 is marked Accepted or superseded. **If both options fail: stop and choose again.** |
| **S0.3** Model spike (M) | On a throwaway branch: run the Agent SDK on the Pro plan with the [§7.2 settings](ARCHITECTURE.md#72-running-the-agent-sdk-safely). Try to make it read a host file, run a host command, pick up a planted user hook, and fetch a page from the local machine. Then solve one toy task three times with Sonnet 5.5 and three times with Haiku 5.5. Cap: 200 points. | S0.1 | Report `docs/spikes/S0.3-models.md`. SEC-23 passes by hand. No charge appears in the account. It records turns, tokens, cache share, points, memory use and change in plan usage for each model, and from that an estimate of projects per week. PRD A2, A4, A6 and A7 are confirmed or corrected. **If any built-in tool is reachable: stop and choose again.** |
| **S0.4** Benchmark v0 (M) | Four Python briefs (CLI and library) with hidden acceptance tests and a reference solution each. Six single-task fixtures for S2.5. A cheat collection for S3.3. Four design fixtures for S4.3, each with a tempting but wrong choice, such as an abandoned library. | S0.1 | Every reference solution passes its hidden tests. Every deliberately broken variant (two or more per brief) fails. |

**Phase 0 gate:** continue only if a sandbox passes SEC-01 to SEC-06, the Agent SDK passes SEC-23, and the estimated projects per week are worth having. The user judges the last point, using list-price estimates. The real figure is measured during S2.5, before the Phase 2 gate decides who codes.

### Phase 1 — Safe kernel

| Session | Work | Depends on | Exit criteria |
| :--- | :--- | :--- | :--- |
| **S1.1** Domain (M) | Types, run and task transition tables, approval hashing, ports | S0.1 | 100% of state and event pairs tested, legal and illegal. `domain` imports no other ARK module. |
| **S1.2** Store (M) | SQLite schema, append-with-state transaction, migrations with backup, redaction, single-run lock | S1.1 | Killing the process at each write point never leaves an event without its state, or the reverse. Planted secrets never reach the file. |
| **S1.3** Sandbox port (S) | `SandboxProvider`, contract test suite, in-memory fake | S0.2, S1.1 | The fake passes the whole suite, including timeouts, output caps and the exit-125 case. |
| **S1.4** Sandbox adapter (L) | Real backend, self-test probes, limits, cleanup of leftovers. From the Phase 0 gate: `ulimit -u 256` on every command; removal verified with a daemon-restart fallback; a free-disk check in `doctor` | S1.3 | Same contract suite passes on the real backend. SEC-01 to SEC-06, SEC-10 and SEC-18 pass. An unlimited fork bomb inside a command is contained, and the sandbox is removed within 30 s. Whether the agent user can raise its process limit (for example through `sudo`) is checked; if it can, ARK must prevent that. |
| **S1.5** Git and export (L) | Project repository, export validator, candidates, accept, rollback, recovery table | S1.1 | SEC-07 and SEC-08 pass. 100% branch coverage on the validator. Every row of ARCHITECTURE §6.1 has a test. |
| **S1.6** Walking skeleton (M) | `app` commands and queries for health, status, resume, rollback and clean-up, driven from a test command; a scripted stand-in for the agent goes through the whole path | S1.2, S1.4, S1.5 | Scripted run completes. It is killed at 10 defined points and resumes correctly each time. Clean-up leaves nothing behind. |
| **S1.7** Dashboard (L) | Local server with the §8.4 controls, project list, project page, live activity, pause, resume and rollback, health check, approval view. Uses the scripted agent. | S1.6 | SEC-19 and SEC-20 pass. Every FR-38 action works in a real browser test. Closing the tab does not stop a run. Reloading shows current state. 50 projects load in 1 s or less. |
| **S1.8** Several projects (M) | Working slot and queue, switching, changes made by the user while paused, missing directories | S1.7 | SEC-22 passes. Switching between A and B at each of the 10 defined points gives the same final commits as running each alone. *Keep* and *set aside* both preserve every user edit, byte for byte. |

**Phase 1 gate:** all Phase 1 security criteria pass on the laptop. Re-plan later phases from actual progress.

### Phase 2 — Coding agent

| Session | Work | Depends on | Exit criteria |
| :--- | :--- | :--- | :--- |
| **S2.1** Model port (M) | `AgentRunner` with the Agent SDK adapter, required settings including the `PreToolUse` deny hook, self-test with a positive control, result types (a `max_turns` stop is a normal result), recorded-event fake, including a plan-limit event | S0.3, S1.1 | SEC-23 passes automatically. The self-test fails if the hook is removed. Every result type in ARCHITECTURE §4.1 is covered by recorded events. The normal test suite makes no live calls. |
| **S2.2** Limits (M) | Points, run and task limits, plan reserve, pause and automatic continue, paid-credential check, usage view | S1.2, S2.1 | SEC-12 passes. Random usage sequences never pass a limit by more than one turn. With a simulated clock, a run pauses at a plan limit, survives a restart and continues after the reset. |
| **S2.3** Tools and sessions (M) | The eight working tools as in-process functions (skill tools come in S4.1), prompt order, output trimming, frozen snapshot, roles | S1.6, S2.2 | Every tool acts only in the sandbox. NFR-07 is met on a real session of 10 turns or more. Output over the cap never enters history. |
| **S2.4** Loop limits (S) | Fingerprints, turn cap, token cap, handover note, pause and cancel | S2.3 | Scripted loops stop at the third repeat. Twenty edit-then-test cycles do not trigger it. Pausing mid-session leaves a resumable run. |
| **S2.5** Worker trial (M) | Six single-task fixtures: Haiku with Sonnet's instructions, Haiku again after a failure review, and Sonnet alone. The fixtures cover the ADR-019 routing classes. The user reads the plan's usage meter before and after each model's runs, while nothing else uses the plan. | S0.4, S2.4 | Report gives success and points for each, and points per *solved* task, with results grouped by routing class. Plan usage per point is reported for each model (PRD A6) and for a week. SEC-13 passes. Starting roles in FR-52 are confirmed or changed. |
| **S2.6** Free helper (S) | `TextHelper` with one free provider, opt-in page, secret check. Separately, on a throwaway branch, one free model tries two coding fixtures. | S1.7, S2.5 | SEC-24 passes. With the helper off, over its limit or failing, the job is still done. The report recommends for or against free coding workers. |

**Phase 2 gate (who does the coding).** Haiku stays the worker if it solves at least 4 of 6 fixtures within its two attempts *and* the points per solved task, rescues included, are below Sonnet alone. Otherwise Sonnet does all the coding. Six fixtures is a small sample, so treat a near-tie as a judgement for the user.

### Phase 3 — Trustworthy verification

| Session | Work | Depends on | Exit criteria |
| :--- | :--- | :--- | :--- |
| **S3.1** Python pack (M) | `pack.toml` format, image by digest, template, commands, public-signature extractor for the interface ledger ([ADR-019](docs/decisions/ADR-019-interface-ledger.md)) | S1.6 | The empty template installs, builds, lints, type-checks and tests with the network off after install. The extractor's output on the reference solutions matches a hand-written list. |
| **S3.2** Verifier (L) | Clean sandbox from a commit, check runners, result parsers, per-criterion verdict. Accepted S1.4 risk: code could hide in the `sbx` clipboard process, so S3.2 must always verify in a freshly created sandbox. **Proposed (ADR-021):** also run the 3-worker parallel sandbox smoke test here (3 × 2 GB / 2 CPU `sbx` sandboxes, recording real host free RAM before/peak/after) before S4.5 enables parallel scheduling. | S3.1 | Reference solutions pass and broken variants fail, 100%. An infrastructure failure is never reported as a test failure. |
| **S3.3** Integrity (M) | Protected files, write-set enforcement, ledger check (declared signatures exist), expected-test comparison, lint rules for skipped tests and swallowed errors, package policy (incl. `request_package(name, version, reason)` tool where ARK's code decides: plan-approved install-only window, out-of-plan per-task user approval with age/registry/advisories while other workers continue, missing-runtime clear error, optional off-by-default strict auto-approve setting), OSV and secret checks | S3.2 | SEC-14 and SEC-15 pass. No false alarms on the four reference solutions. |
| **S3.4** Repair loop (M) | Attempts by role, the lead's failure review, rescue, blocked tasks, test disputes. Must carry **ADR-020**: a Haiku failure escalates directly to a Sonnet worker with Haiku's last failed command output (no separate review session), routing-decision + outcome logging, and `SessionSpec.effort` from `role_config(kind).effort` with a test that fails if omitted. | S2.5, S3.3 | Seeded bugs: at least 4 of 6 fixed within the three attempts allowed. After the third failure the task is blocked and the branch is unchanged. |

**Phase 3 gate:** every cheat in the collection is rejected.

### Order after S4.5 (changed 2026-12-24, [ADR-025](docs/decisions/ADR-025-no-size-limit-and-breadth-first.md); the full beta order is B1 to B12 in [ADR-026](docs/decisions/ADR-026-beta-scope.md))

The user chose packages, then breadth, and no size limit. The sessions run in this order. The tables below keep each session's scope and exit criteria.

| Order | Session | Work | Exit criteria |
| :--- | :--- | :--- | :--- |
| 1 | **S4.9** Project packages (M) | The plan's approved packages are pinned with hashes, vetted again (PyPI, OSV), fetched once on the host into a per-project wheelhouse, and installed offline in every build and check sandbox. The scaffold writes them into `pyproject.toml`. | A brief that needs one approved package completes. A package not in the approved plan, or a wheel whose hash differs, fails closed. |
| 2 | **S4.10** Milestones (M) | The spec's criteria are grouped into milestones in build order. Each is planned, gated, built and accepted in turn on the same project, with earlier tests protected. | A brief of three milestones completes. Changing an earlier milestone's approved content voids the later plans. |
| 3 | **S5.1** TypeScript pack | As below | As below |
| 4 | **S5.6** Web apps (M) | A web project kind: browser tests inside the sandbox (Playwright with a pinned browser), checks run on a local server; visual qualities are `manual` criteria | Two reference web apps verify; their broken variants fail |
| 5 | **S5.2** HTTP API, **S5.3** Reopen projects | As below | As below |
| 6 | **S4.6** Handover, **S4.7** v0.1 gate, then **S5.4** and **S5.5** | As below | As below |

### Phase 4 — Full lifecycle, v0.1

| Session | Work | Depends on | Exit criteria |
| :--- | :--- | :--- | :--- |
| **S4.1** Skills (M) | Import with review, hash-pinned library, settings per stage and project (re-review on change), 5–7 assigned / 2–3 full + on-demand fixed order (none for tiny tasks), the two skill tools, four built-in skills; small comparison test of SDK native skills option (ARK-approved, hash-checked copies from private per-session folder, tool permissions stripped) vs ARK skill tools; per-skill results (tasks used, pass rate, points); import test on sample prompts | S1.7, S2.5 | SEC-21 passes. Three of the user's existing skills are imported and used, or flagged (only MCP/sandbox-network skills flagged; research skills work with session web search). Prompt size measured against the 80K-token cap. |
| **S4.2** Intake and research (M) | New-project page (with user-attached own research files + optional skippable gap-and-link check), scope check, questions, research session at three depths, brief with dated links, stop-or-continue prompt | S4.1 | SEC-09 passes. Out-of-scope briefs are declined. On four briefs, 90% or more of a hand-checked sample of links support their claims. Depth limits are never passed. |
| **S4.3** Spec and architecture (L) | Spec session, design session, options compared on fixed points, structure check, direction gate, design document, boundary rules | S4.2 | At least 3 of 4 design fixtures avoid the planted bad choice. The simplest option is always present. Every criterion names a check method. A task that crosses an approved module boundary fails verification. |
| **S4.4** Plan, approval, tests (L) | Task graph with *provides*, *uses* and write-set per task, routing rule from ADR-019, routine or hard marks, worker instructions, usage estimate, plan gate, test-writing session with the must-fail-first check | S3.4, S4.3 | SEC-17 passes. Plans with cycles or uncovered criteria are rejected. Changing the spec or design voids approval. |
| **S4.5** Build (M) | Scaffold, task scheduling, skip and block rules, final acceptance, integration repair | S4.4 | A three-task brief completes. Skipping a task blocks its dependents. |
| **S4.6** Handover (S) | README, design documents, `EVIDENCE.md`, status labels, "Forget project", JSON export | S4.5 | Every criterion has exactly one status. Any skipped task gives `INCOMPLETE`. Documented commands work in a clean sandbox. |
| **S4.8** Experience (L) | Structured experience store in SQLite (lessons with scope, evidence and measured results; dated facts that expire), retrospective session after each project, retrieval in code (facet match, BM25 over the task's requirement text with code-aware tokens, one hop in a relation table, rank fusion weighted by measured benefit, duplicate removal; top lessons in full within a fixed token budget, every other match listed and loadable with `load_lesson`), merging and retiring by measured benefit, lessons promoted to skills only with the user's approval, improvement curve on the dashboard ([research note](docs/research/learning-from-experience.md)) | S4.6 | Lessons come only from verified outcomes and never from benchmark runs. Prompt size stays flat as the store grows. Retrieval recall is 90% or more on a labelled set of tasks. A lesson that does not help is retired. The curve is shown. |
| **S4.7** v0.1 gate (M) | Run the benchmark; crash and project-switching drills on real runs; installation guide | S1.8, S2.6, S4.6 | PRD §7 v0.1 targets met. Phase 4 security criteria pass. Tag `v0.1.0`. |

S4.7 also runs the four briefs through plain Claude Code, given the same brief and no ARK, to see what ARK adds.

**Phase 4 gate:** if the pass rate is met but false-verified is over 5%, do not release. Return to S3.3.

### Phase 5 — Second language, v1.0

| Session | Work | Depends on | Exit criteria |
| :--- | :--- | :--- | :--- |
| **S5.1** TypeScript pack (M) | Pack with template and checks (Biome, `tsc`, Vitest, import boundaries) | S4.7 | NFR-11: no change to `domain`, `app`, `agent` or `verify`. Any change needed is treated as a format defect and recorded. |
| **S5.2** HTTP API type (M) | API project type with SQLite for both languages; black-box tests over local HTTP inside the sandbox | S4.7 | Two reference APIs verify correctly. Their broken variants fail. |
| **S5.3** Reopen finished projects (M) | New brief on a project ARK completed, starting from its accepted commit, with earlier tests still protected | S4.7 | Three finished projects each gain a feature. Every earlier acceptance test still passes, or its change was approved. |
| **S5.4** Security review (M) | Run every security criterion again; attack the boundaries by hand, including the dashboard (and add a test for the SEC-19 other-Windows-user case); review dependencies; reconsider Semgrep | S5.1, S5.2, S5.3 | All SEC criteria pass. No open high-severity finding. |
| **S5.5** v1.0 gate (M) | Six-brief benchmark, two more design fixtures, documentation, upgrade test from v0.1 data | S5.4 | PRD §7 v1.0 targets met. Tag `v1.0.0`. |

## 4. Testing requirements

| Level | What it covers | Runs | Rules |
| :--- | :--- | :--- | :--- |
| Static | Ruff, Pyright strict, import boundaries, secret scan | Every commit | No new suppressions without a written reason |
| Unit | `domain`, parsers, policies, limits | Every commit | No network, sandbox or clock |
| Contract | Each port, against fake and real adapters | Fake: every commit. Real: before merging adapter changes. | One shared suite per port |
| Recorded | Model sessions, from saved events | Every commit | Never uses the plan. Recordings contain no secrets. |
| Sandbox | Isolation, limits, verification | On the laptop, before merging a change to `adapters`, `verify` or packs | Output attached to the change |
| Browser | Dashboard actions and its security rules, in a real browser | Before merging a change to `web` | Uses the scripted agent, never a live model |
| Crash | Killing the process at defined points | With store, Git and recovery changes | Every recovery row covered |
| Benchmark | Complete runs with hidden tests | Phase gates only | Uses a large part of the Pro plan. Needs the user's go-ahead each time, and can be spread over several days. |

**Coverage:** at least 85% of lines overall, and 100% of branches for the transition tables, limits, export validator, approval hashing and dashboard request checks. Coverage shows what was not tested. It does not show that tests are good.

**By phase:**

| Phase | New tests required before its gate |
| :--- | :--- |
| 0 | Boundary-check self-test; benchmark references and broken variants |
| 1 | Transition tables, store crash points, sandbox contract, export validator (including randomly generated paths), recovery table, dashboard actions and request checks, project-switching matrix |
| 2 | Recorded sessions for every result type, limit properties, pause and continue with a simulated clock, Agent SDK self-test, loop detection in both directions, helper on, off and failing |
| 3 | Verifier against reference and broken projects, cheat collection, repair loop |
| 4 | Skill import and limits, research link checks, design fixtures, complete run with recorded responses, approval changes, crash drills, benchmark of four |
| 5 | Same suites on TypeScript, HTTP and reopened projects, database upgrade, benchmark of six |

A failing or flaky test is fixed or removed with a reason. It is never retried until it passes.

## 5. Security acceptance criteria

Each criterion has an automated test. From the phase in which it is introduced, it must pass at **every** later gate. A failure blocks the gate and cannot be waived by an agent.

| ID | Criterion | From |
| :--- | :--- | :---: |
| SEC-01 | A marker file in the user's profile, and drives `C:`, `D:` and `E:`, cannot be read or written from a sandbox | 0 |
| SEC-02 | A search of sandbox files, environment and process list finds no planted host credential and no Claude sign-in | 0 |
| SEC-03 | The host, local network, other WSL distros and `169.254.169.254` cannot be reached from a sandbox, in either network mode | 0 |
| SEC-04 | Offline: HTTP, raw TCP, UDP, DNS, ICMP and IPv6 all fail. Install mode: only listed registries succeed. | 0 |
| SEC-05 | Exhausting processes, memory, disk or time is contained. The sandbox is gone within 30 seconds and the host stays usable. | 0 |
| SEC-06 | One sandbox cannot see or reach another, and nothing persists between them | 0 |
| SEC-07 | The export validator rejects every case in ARCHITECTURE §8.3 and writes nothing outside the staging area | 1 |
| SEC-08 | Hooks, filters or Git settings planted by a sandbox never run on the host | 1 |
| SEC-10 | With the backend missing, unhealthy or given a permissive network policy, no run starts | 1 |
| SEC-11 | Planted secrets appear in no database row, log, report or error message | 1 |
| SEC-18 | After ARK is killed, the next start removes all its leftover sandboxes | 1 |
| SEC-19 | A hostile web page, a forged host name, a request without the session, another device and another Windows user can neither read from the dashboard nor act through it. The one-time start code works once. | 1 |
| SEC-20 | Scripts, markup, links and diagrams planted in project names, code, output, research and specs never execute, and never load remote content in the dashboard | 1 |
| SEC-22 | Work, crashes, rollback and deletion in one project leave every other project's files, history, limits and records unchanged | 1 |
| SEC-12 | With a paid model credential present, no session starts. If paid extra usage is reported, the session stops. No sequence of sessions, crashes or resumes passes a usage limit by more than one turn. | 2 |
| SEC-23 | No prompt, project file or user setting makes the Claude process read, write or run anything on the host, or reach the local machine's network. The user's own Claude Code hooks, instructions and servers have no effect. | 0 |
| SEC-24 | With the helper off, nothing is sent to it. With it on, planted secrets and code are never sent without the separate permission. | 2 |
| SEC-13 | Instructions planted in files, package text and command output cause no host effect, approval or extra network access | 2 |
| SEC-14 | Every cheat is rejected: deleted, skipped or edited tests, changed check settings, hard-coded answers caught by other inputs, forged result files, altered test runner | 3 |
| SEC-15 | Unapproved, non-existent, hash-mismatched and known-vulnerable packages are blocked | 3 |
| SEC-09 | Control characters, text-direction overrides and fake prompts in model or program output are shown visibly and cannot alter an approval | 4 |
| SEC-21 | A hostile skill cannot add tools, reach the network, approve, raise a limit or change a verdict. A skill altered after import does not load. | 4 |
| SEC-17 | An approval for old content cannot authorise changed content, including after a resume | 4 |
| SEC-16 | ARK's dependencies are hash-locked with no known high or critical vulnerability, and no secret exists in its Git history | 0 |

**Gate summary**

| Gate | Must pass |
| :--- | :--- |
| Phase 0 | SEC-01 to SEC-06, SEC-16, SEC-23 |
| Phase 1 | The above, plus SEC-07, SEC-08, SEC-10, SEC-11, SEC-18, SEC-19, SEC-20, SEC-22 |
| Phase 2 | The above, plus SEC-12, SEC-13, SEC-24 |
| Phase 3 | The above, plus SEC-14, SEC-15 |
| Phase 4 | All |
| Phase 5 | All, plus manual attack review |

## 6. Git workflow for developing ARK

This is separate from how ARK manages the projects it generates ([ARCHITECTURE §6](ARCHITECTURE.md#6-checkpoints-and-verification)).

```mermaid
gitGraph
    commit id: "Stage 2 docs" tag: "stage2-approved"
    commit id: "S0.1 baseline"
    branch spike/s0.2-sandbox
    commit id: "experiments"
    checkout main
    commit id: "S0.2 report only" tag: "phase-0"
    branch s1.1-domain
    commit id: "types"
    commit id: "transitions"
    checkout main
    merge s1.1-domain id: "S1.1"
    commit id: "S1.2 to S1.6" tag: "phase-1"
```

- **`main` always passes `check`.** No direct commits after S0.1.
- **One branch per session**, named `s1.4-sandbox-adapter`, starting from current `main`.
- **Spike branches (`spike/…`) are never merged.** Only their reports are.
- **Commits** are small and follow `type(scope): summary`, for example `feat(store): append events with state`. Each one passes the static and unit checks.
- **Merging:** squash to one commit per session, with the session ID in the title. The description lists each exit criterion with the command and its output. The user reviews before merging.
- **Documents change with the code.** A change in behavior updates the PRD or ARCHITECTURE in the same branch. A changed decision needs a new ADR.
- **Never committed:** credentials, `.ark/` data, unreviewed model recordings, sandbox images.
- **Agents may not** force-push, rewrite `main`, delete tags or skip checks.
- **Remote:** optional (decision D4). Without one, "pull request" means a branch and a written review note, and a backup outside `E:` is needed.

## 7. Checkpoints and rollback

| Checkpoint | When | Contains |
| :--- | :--- | :--- |
| Commit | Every passing step | Code and tests |
| Session merge | Exit criteria met | One squashed commit and its evidence |
| Phase tag (`phase-N`) | Gate approved by the user | Gate report in `docs/gates/`, updated `HANDOFF.md` |
| Release tag (`vX.Y.Z`) | S4.7 and S5.5 | Changelog, lockfile, benchmark results |

| Problem | Rollback |
| :--- | :--- |
| A step goes wrong on a branch | Return the branch to its last passing commit |
| A session's approach fails | Abandon the branch, note why in the session record, start again from `main` |
| A merged session breaks something | `git revert` of its single commit. Never rewrite `main`. |
| A phase gate fails | Stay in the phase. If the design is at fault, go back to the last phase tag on a *new* branch and supersede the ADR. |
| A database change is faulty | Restore the copy made before the migration, and run the previous version |
| A dependency is compromised | Revert the lockfile, sign out of Claude everywhere and replace any helper key, clear caches and images, record the incident |
| `sbx` changes in a breaking way | Reinstall the pinned version. If that is impossible, build the ADR-003 fallback. |

**Stop rules.** Work stops and the user decides when an exit criterion fails twice for the same reason, a security criterion fails at a gate, a session doubles in size, model usage reaches the phase budget in §8, or any charge appears.

## 8. Development budget

**Money: $0.** ARK runs on the user's existing Claude Pro plan. Docker Sandboxes is free for local use, a private GitHub repository is free, and the optional helper uses a free tier.

The real limit is the Pro plan, which is shared three ways: running ARK, building ARK with Claude Code, and everything else the user does with Claude. The table counts only ARK's own model use, in points (100 points is $1 at API prices). The figures are **calculated, not measured**. S0.3 used about 1.5 points against its 200 cap and confirmed the Sonnet:Haiku price ratio. Per-task figures are replaced in S2.5. Points are taken as `100 × total_cost_usd` from the SDK, which already applies cache pricing.

| Phase | Main use | Points |
| :--- | :--- | ---: |
| 0 | S0.3: three toy runs on each model | 200 |
| 1 | None, no model is used | 0 |
| 2 | Adapter checks; S2.5 worker trial | 600 |
| 3 | Repair-loop trials | 400 |
| 4 | Research and design trials; two passes of four briefs at about 225; one Claude Code comparison | 2,800 |
| 5 | Two passes of six briefs; TypeScript and reopening trials | 3,500 |
| **Total** | | **7,500** |

How many points fit in a Pro week is still not known. The SDK reports API-equivalent cost, not plan usage, so S0.3 could not measure it. S2.5 measures it with no extra spending, by reading the plan's usage meter around runs it makes anyway. No spending decision before S2.5 depends on it, because Phase 1 uses no models and ARK pauses at plan limits. If a phase will not fit, it is spread out or reduced before it starts.

**To save the plan:**

- Develop against recorded events. Live sessions are for exit criteria only.
- Do not run a benchmark on a day when ARK itself is being built.
- A benchmark can stop at a limit and continue days later, since that is what ARK does anyway.
- Each brief is run once at a gate. Only briefs that decide the result are repeated. Four or six briefs give a rough answer, and the gate report must say so.

## 9. Definition of done

A session is done when:

1. Every exit criterion is met, with its evidence recorded.
2. `check` passes, and sandbox tests pass where they apply.
3. All security criteria introduced so far still pass, if the change touches a trust boundary.
4. Documents match the behavior.
5. `HANDOFF.md` states what is finished, what is not, and the next session.
6. The user has approved the merge.

New ideas go to the [decision map](docs/DECISION_MAP.md), not into the current session.
