# ADR-006: One model per session, with append-only history

## Status
Accepted

## Date
2026-12-17

## Context
The research recommends an Architect/Editor split on every edit, citing up to 14x savings. It also recommends compacting and clearing history. Three facts work against that now:

- Prompt caches belong to one model. Switching models rebuilds the cache.
- Current Claude models check that history returned with thinking blocks has not been edited. An edit can cause an error or lose the reasoning.
- Prices have converged. Opus 5.5 is $4 in / $20 out per million tokens, and Sonnet 5.5 is $2 / $10.

Estimate for a 50-turn session (12K starting prompt, 1,100 tool and 900 output tokens per turn): Opus alone $2.04, Sonnet alone $1.02, alternating each turn $1.91. Without caching, Opus would cost $13.10. **Caching saves about 6x. Alternating models saves about 6%.**

## Decision
- A session keeps one model, one tool list and one system prompt, and its history is only appended to.
- Models are chosen per session, by role ([ADR-017](ADR-017-model-roles.md)).
- Trimming happens before content first enters history, never afterwards.
- When a session gets too large, start a new one from a handover note.
- Escalate by starting a fresh session, with a stronger model or higher effort. Never switch midway.

## Alternatives considered

### Architect/Editor on each edit
- Rejected: about 6% saving in our estimate, for twice the moving parts

### Cheap model first, expensive model on failure
- Pros: cheapest when it works
- Cons: failures cost a full attempt plus verification
- **Adopted between sessions** in ADR-017, since Haiku 5.5 is about a twentieth of Sonnet's price. Not used within a session.

### Server-side compaction
- Pros: no custom code
- Cons: in beta; ARK cannot control which facts survive
- Avoided: tasks are sized to fit in one session, below the point where the SDK would compact

## Consequences
- High cache use becomes a testable property (NFR-07).
- Cost estimates exclude unusual thinking volume and are not measurements. S0.3 replaces them with real figures.
