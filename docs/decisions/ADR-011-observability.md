# ADR-011: Telemetry in SQLite, shown in the dashboard

## Status
Accepted

## Date
2026-12-17

## Context
Cost and behavior must be visible. The research proposes LiteLLM, OpenTelemetry and self-hosted Langfuse. Langfuse's [published minimums](https://langfuse.com/self-hosting/configuration/scaling) total about 25 GiB of RAM, on a 15 GB laptop.

## Decision
Record every model call, command and check in the existing SQLite database. The dashboard shows them by project, stage, task and model, and can export them as JSON.

## Alternatives considered

### Langfuse, self-hosted
- Rejected: does not fit on the machine

### Langfuse Cloud
- Pros: good trace viewer
- Cons: sends prompts and code to another company
- Rejected for v1

### OpenTelemetry export
- Pros: standard, works with many tools
- Cons: nothing here to receive it
- Deferred: the recorded fields map onto it if needed

## Consequences
- No extra processes, and telemetry works offline.
- The dashboard shows activity as a timeline, not as a full trace viewer.
