# ADR-002: Own state machine on SQLite

## Status
Accepted

## Date
2026-12-17

## Context
A run has about a dozen states, needs to survive crashes and long approval waits, and must reconcile with Git. The research lists LangGraph, Temporal and a custom state machine as options, and leans towards custom.

## Decision
Write transitions as one explicit table in `domain`. Store current state and an append-only event log in SQLite, updated in the same transaction. The log is for audit and resuming. State is not rebuilt by replaying it.

## Alternatives considered

### LangGraph
- Pros: checkpointing and human pauses are built in
- Cons: its checkpoints cover its own state, not Git or sandboxes, so the hard part (reconciliation) remains; it adds a large dependency tree
- Rejected: it solves the easy half

### Temporal
- Pros: excellent durability
- Cons: needs a server process; workflow code has strict determinism rules
- Rejected: too heavy for a laptop tool

### Full event sourcing
- Pros: any past state can be rebuilt
- Cons: every event change needs versioned replay code
- Rejected: no requirement needs it. Model responses are not reproducible, so a replay could not re-run the work.

## Consequences
- The transition table can be tested exhaustively.
- We own the recovery logic, so crash points are tested deliberately (NFR-05).
- Moving to a framework later stays possible, because `domain` does not know about storage.
