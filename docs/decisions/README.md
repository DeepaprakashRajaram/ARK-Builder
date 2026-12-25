# Architecture decisions

All records are **Accepted**. ADR-001 to ADR-018 were accepted at Stage 2 approval (2026-12-17). ADR-003 was confirmed by the sandbox spike ([S0.2](../spikes/S0.2-sandbox.md)), ADR-005 by the model spike ([S0.3](../spikes/S0.3-models.md)), and ADR-019 was added after S0.3.

When a decision changes, add a new record that supersedes the old one. Do not delete or rewrite old records.

| Record | Decision | Differs from the research? |
| :--- | :--- | :--- |
| [ADR-001](ADR-001-modular-monolith.md) | One Python process with enforced module boundaries | Simpler |
| [ADR-002](ADR-002-state-machine.md) | Own state machine on SQLite | Agrees |
| [ADR-003](ADR-003-sandbox-backend.md) | Docker Sandboxes, with gVisor as fallback | **Different** |
| [ADR-004](ADR-004-host-side-loop.md) | Agent loop on the host, no secrets in the sandbox | **Different** |
| [ADR-005](ADR-005-model-access.md) | Claude Agent SDK on the user's own plan, not LiteLLM | **Different** |
| [ADR-006](ADR-006-model-sessions.md) | One model per session, append-only history | **Different** |
| [ADR-007](ADR-007-single-writer.md) | One writer, no subagents in v1 | Partly |
| [ADR-008](ADR-008-verification.md) | Clean-sandbox verification with protected tests | Stricter |
| [ADR-009](ADR-009-git-checkpoints.md) | Host-owned Git, validated files only | Stricter |
| [ADR-010](ADR-010-context.md) | Frozen snapshot and search, no code index | **Different** |
| [ADR-011](ADR-011-observability.md) | Telemetry in SQLite, shown in the dashboard | **Different** |
| [ADR-012](ADR-012-stack-packs.md) | Languages as data-only packs | Simpler |
| [ADR-013](ADR-013-supply-chain.md) | Minimal locked dependencies, scanners sandboxed | Stricter |
| [ADR-014](ADR-014-dashboard.md) | Local dashboard as the main interface | Agrees, earlier |
| [ADR-015](ADR-015-skills.md) | `SKILL.md` skills as guidance without powers | Agrees, stricter |
| [ADR-016](ADR-016-research-and-design.md) | Separate research and architecture-selection stages | Agrees, more specific |
| [ADR-017](ADR-017-model-roles.md) | A lead model directing lighter workers | Agrees in spirit, per task rather than per edit |
| [ADR-018](ADR-018-plan-limits.md) | Session caps and automatic pausing, no money budget | **Different** |
| [ADR-019](ADR-019-interface-ledger.md) | Interface ledger, write-sets and task routing | Not in the research |
| [ADR-020](ADR-020-three-tier-roles.md) | Roles: Opus, Sonnet lead, Sonnet workers, Haiku (**Accepted**) | Refines ADR-017/019 |
| [ADR-021](ADR-021-parallel-haiku-workers.md) | Up to 3 parallel workers (**Accepted**; replaces FR-20 limit) | Refines ADR-007/FR-20 |
| [ADR-022](ADR-022-skill-cards-and-selection.md) | Skill cards; code-enforced limits, lead-ranked picks (**Accepted**) | Refines ADR-015 |
| [ADR-023](ADR-023-research-page-reader.md) | Research reads pages through ARK's reader: public addresses only, no topic filter (**Accepted**) | Refines ADR-016 |
| [ADR-024](ADR-024-plan-format-and-test-first.md) | Plan interfaces as stubs, estimates in code, ARK runs must-fail-first (Proposed) | Refines ADR-019 |
| [ADR-025](ADR-025-no-size-limit-and-breadth-first.md) | No size limit (milestones); packages first, then breadth (**Accepted**) | Changes PRD scope and plan order |
| [ADR-026](ADR-026-beta-scope.md) | The first beta builds every planned project kind, each verified (**Accepted**) | Replaces PRD §2 release split |
| [ADR-027](ADR-027-harness-goal-and-controls.md) | Harness goal (1 subscription, 16 GB); model per role; workers 2 (+1); skills per task (**Accepted**) | Extends ADR-020/021/026 |
| [ADR-028](ADR-028-typescript-toolchain.md) | TypeScript: Node from the locked wheel, `node:test`, `tsc` 7, Biome; npm tools hash-locked (**Accepted**) | Implements B4 of ADR-026 |
