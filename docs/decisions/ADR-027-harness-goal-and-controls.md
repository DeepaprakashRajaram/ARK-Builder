# ADR-027: The harness goal, model choice per role, worker count, skills per task

## Status
Accepted (2026-12-24) by the user. Extends [ADR-020](ADR-020-three-tier-roles.md), [ADR-021](ADR-021-parallel-haiku-workers.md) and [ADR-026](ADR-026-beta-scope.md).

## Date
2026-12-24

## The goal
ARK should be a harness that outperforms the existing ones for the most common setup: **one Claude subscription and a 16 GB RAM computer**, optionally with a small local model. "Outperform" is measured:
- tasks solved;
- falsely reported "done" (ARK's code accepts work, not a model);
- plan usage per solved task.

It is measured on ARK's own benchmark briefs, and later on public harness benchmarks through a mode for repositories ARK did not create.

## Decisions

### 1. Hand-offs between agents stay structured, never a shared file
Agents never message each other (ADR-019 §5), and they never share a growing `HANDOFF.md`.
- **What happens instead:** each session's brief is built by code from the store. It holds only what that session needs: its task, its modules, the checked signatures it uses, and the failure record.
- **Tokens:** a shared file grows and is re-read whole every time; a scoped brief stays small.
- **Concurrency:** a shared file collides when two workers write at once; the store's versioned state changes refuse stale writes.
- **For the user:** a human-readable hand-off is generated from the store at Handover (B3), and the dashboard shows the same.

### 2. The user picks the model for each role in the dashboard
- **Roles:** the orchestrator (the lead) and the workers (worker and light worker), per project. FR-52 already allows it; B3 adds the controls.
- **What a choice affects:** the next session that starts.
- **The estimate:** it updates with the chosen models.

### 3. Workers are added only when the work allows it
- **Default:** up to 2 workers in parallel.
- **A third:** optional, a per-project setting (ADR-021 caps at 3).
- **When a parallel worker starts:** only when two tasks are independent (no shared files, and neither uses what the other provides), and the plan reserve and RAM leave room.
- **Otherwise** one worker runs at a time.
- Built in B8 (efficiency).

### 4. Every stage and task uses the right skills
- **Per task:** the lead picks 5 to 7 enabled skills in the plan (ADR-022 rules, checked in code), and the worker's brief carries them. This was left out of S4.4; it moves to B3.
- **Per stage:** research, spec, design, review, plan and tests keep their stage skills.
- **Imported skills** (for example `tdd` or gstack's review) are judged by measured quality on the benchmark briefs before they are enabled by default.

### 5. A local model on 16 GB
The optional helper (FR-56) can be a local model through an OpenAI-compatible endpoint, such as Ollama. It does only text jobs (summaries, drafts), and coding needs measured evidence first. Bringing your own model for coding stays after the beta (ADR-026).

## Order (updates ADR-026)
- **B3:** Handover, plus dashboard controls (models per role, worker count) and per-task skills.
- **B8:** parallel workers (2, optionally 3) and the local helper.
- Everything else is unchanged.
