# ADR-026: The first beta builds every planned project kind, each done properly

## Status
Accepted (2026-12-24) by the user: "we can add these for the first beta as well. if we are doing it we should do it good ... also add more web building, securing, efficiency increasing capabilities". Extends [ADR-025](ADR-025-no-size-limit-and-breadth-first.md) and replaces the v1.0, v1.1 and "Later" release split in PRD §2.

## Date
2026-12-24

## Context
The PRD released other languages and project kinds over v1.0, v1.1 and later, and kept machine learning off this laptop. The user wants all of them in the first beta, as the baseline of what ARK can build, plus more capability for web building, security and efficiency.

"Done properly" has a concrete meaning in ARK. A project kind is supported only when ARK's own code can verify it:
- a stack pack with a pinned image;
- a template;
- check commands;
- a signature reader for the plan's interfaces;
- benchmark briefs that pass, and broken variants that fail.

Anything code cannot check becomes a `manual` criterion, never a model's say-so (FR-55).

## Decision
The first beta includes the following, in dependency order. Each item is its own session, ends with its own benchmark briefs, and is held to the same exit rule: the references verify, and their broken variants fail.

| Order | Capability | What "done properly" means |
| :--- | :--- | :--- |
| B1 | Project packages (S4.9) | Hash-locked, vetted, offline installs; transitive packages paused for review |
| B2 | Milestones (S4.10) | No size limit; each milestone planned, gated and accepted |
| B3 | Handover (S4.6), dashboard controls, per-task skills | README, documents, `EVIDENCE.md`, one status per criterion; the user picks models per role and the worker count; the lead assigns skills per task ([ADR-027](ADR-027-harness-goal-and-controls.md)) |
| B4 | TypeScript pack, with npm packages | As B1, for npm |
| B5 | Web building: HTTP APIs and web apps, in Python and TypeScript | API black-box tests over local HTTP; browser tests (Playwright, pinned browser) on a local server; accessibility and basic performance budgets checked in code; looks stay `manual` |
| B6 | Reopen and extend finished projects (S5.3) | Earlier tests protected; changes approved |
| B7 | Security | A code review panel whose findings count only with a failing test; static analysis and dependency audit of generated code; web security checks (headers, input handling, auth flows) as tests |
| B8 | Efficiency | Estimates calibrated from measured sessions; prompt and cache measurement per attempt; parallel workers on independent tasks, 2 by default and a 3rd optional (ADR-021, ADR-027); the optional local helper model for text jobs (FR-56) |
| B9 | More packs: Go, Rust, data pipelines, infrastructure code, security tools | One pack each. Infrastructure is checked offline: validate, lint, plan against fakes; nothing is deployed |
| B10 | Desktop and mobile apps | Build, unit tests and headless UI tests where the sandbox can run them; anything else `manual` |
| B11 | Machine learning, CPU scale | Pipelines, model code and training on small data; quality as a measured threshold on held-out data. GPU training stays a separate decision (a paid remote GPU is the user's call) |
| B12 | Beta gate | Benchmark briefs for every kind; the security review again; the plain-Claude-Code comparison |

**Later, not in this beta:**
- **Bring your own model:** an `AgentRunner` adapter for other providers or local models. It needs a change to FR-22, which today refuses any paid credential.
- **Harness mode:** ARK's build loop run on tasks in repositories it did not create.

## Consequences
- The beta is large, about a dozen sessions after S4.5. Each session asks the user before any live run that uses plan quota.
- Every new kind needs a sandbox image, and this laptop's memory limits parallel work, so images are pinned and kept lean.
- PRD §2's release table is superseded by the order above.
