# ADR-017: A lead model directing lighter workers

## Status
Accepted. S0.3 confirmed both starting models work on the Pro plan, with Haiku about 17× cheaper per call at API prices. Quality is compared in S2.5. The routine/hard rule is refined by [ADR-019](ADR-019-interface-ledger.md).

## Date
2026-12-17

## Context
The user proposed Claude Sonnet 5.5 as lead and prompter, with lighter Claude models and free models as workers, to stretch the Pro plan.

This suits ARK. Work is accepted only by checks in a clean sandbox, so a weak worker costs time but cannot lower the standard. It also avoids the problem in [ADR-006](ADR-006-model-sessions.md), as long as models change *between* sessions and not within one.

Estimates at API prices, where 100 points is $1: a 25-turn task is 46 points on Sonnet and 3 on Haiku. A four-task project with one rescue is about 225 points, against about 400 with Sonnet alone. The coding part falls by about three quarters and the whole project by a little under half, because the lead's own work stays the same.

## Decision
- **Lead, Sonnet 5.5:** spec, architecture, plan, worker instructions, acceptance tests, hard tasks and rescues.
- **Worker, Haiku 5.5:** routine tasks, one whole task per fresh session.
- **Helper, a free model:** summaries and README drafts only. Off by default.
- Attempts on a routine task go worker, then worker with new instructions from the lead, then lead.
- The lead does not supervise a running worker. All communication is through stored documents.
- ARK's code assigns roles, applies limits and decides outcomes. "Lead" is a writing role, not an authority.

## Alternatives considered

### The lead as a live orchestrator that calls workers as tools
- Pros: flexible, and the common pattern
- Cons: the lead's conversation grows with every worker result, which is the usage we want to save; recovery depends on a model's memory
- Rejected

### Sonnet for everything
- Pros: simplest, fewest failures
- Cons: nearly twice the usage by our estimate
- Kept as the fallback if workers fail too often

### Opus as lead
- Pros: stronger design work
- Cons: twice Sonnet's price, so it uses the plan faster
- Rejected as the default. The user can choose it for a project if their plan allows.

### Free models as coding workers now
- Pros: would not touch the plan
- Cons: needs a second loop, low daily limits, and code sent to providers that may train on it
- Deferred. S2.6 tries one on the same fixtures, using throwaway code, to see whether it is worth building.

### The worker writing its own tests
- Rejected: the weakest model would set the standard it is judged by

## Consequences
- The saving depends on how Pro counts Haiku, which is not published in what we read. S0.3 measures it.
- A routine task that fails twice costs more than giving it to the lead at once. The plan marks hard tasks for that reason, and ARK suggests a change when workers fail often.
- Instructions must be complete, because a worker sees nothing else. Poor instructions will look like a poor worker.
