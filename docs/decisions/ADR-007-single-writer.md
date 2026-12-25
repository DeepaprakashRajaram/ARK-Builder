# ADR-007: One writer and no subagents in v1

## Status
Accepted (superseded for worker sessions by [ADR-021](ADR-021-parallel-haiku-workers.md) on 2026-12-22; serial single-writer Git merges remain in force).

## Date
2026-12-17

## Context
Parallel writing agents make conflicting decisions, as the research argues well. It still proposes parallel read-only subagents for research, security and QA. The laptop can hold one 4 GB sandbox comfortably.

## Decision
One model session is active at a time. Separation comes from *sequence*: the session that writes acceptance tests is different from the one that implements, and repairs start fresh. Research has its own session ([ADR-016](ADR-016-research-and-design.md)). Other projects can be open, but only one works at a time.

## Alternatives considered

### Parallel read-only subagents
- Pros: faster research, less clutter in the main context. Research uses no sandbox, so memory is not an obstacle.
- Cons: more cost, more failure modes, and results that must be merged
- Deferred to v1.1, for *deep* research only

### Parallel writers in separate worktrees
- Pros: faster on independent tasks
- Cons: merge conflicts and contract drift; the memory budget does not allow two sandboxes
- Rejected for v1

## Consequences
- Simple scheduling, recovery and spending.
- Runs take longer than they might with parallel work.
