# ADR-018: Session caps and automatic pausing instead of a money budget

## Status
Accepted

## Date
2026-12-17

## Context
The first design reserved the highest possible cost before every request. With the Agent SDK on a subscription there is no bill to limit, and ARK no longer sends each request itself. What can run out is the plan's five-hour and weekly allowance, which the user also needs for other work.

The SDK offers a turn cap, a cap on its own cost estimate, and rate-limit events with a status, a reset time and sometimes the share used.

## Decision
- Measure usage in points: the SDK's cost estimate at 100 points per dollar.
- Check run limits, task limits and the plan reserve before each session, and give each session hard caps.
- Pause when the plan limit is reached and continue after the reset, without counting a failed attempt.
- By default start nothing new above 80% of the five-hour limit or 70% of the weekly limit.
- Refuse to run when a paid model credential is present, and stop if paid extra usage is reported.

## Alternatives considered

### Count requests or tokens
- Pros: simple
- Cons: treats a Haiku request like a Sonnet one, and a cached token like a new one
- Rejected

### Run until the plan stops us
- Pros: no settings
- Cons: ARK could use the whole week's allowance in one evening
- Rejected

### Several accounts to multiply free limits
- Rejected: breaks providers' terms

## Consequences
- A limit can be passed by up to one model turn.
- Points are an estimate. They compare models fairly by price, but may not match how the plan counts.
- The reserve only works when the plan reports the share used. Otherwise ARK learns of a limit by reaching it.
- Continuing after a reset needs ARK open and the computer awake.
