# ADR-001: One Python process with enforced module boundaries

## Status
Accepted

## Date
2026-12-17

## Context
ARK has one user and one developer, on one 15 GB laptop. The research describes nine subsystems connected by RPC, WebSockets and a network protocol to the sandbox. The architecture must stay easy to change without paying for distribution nobody needs.

## Decision
Build a single process in Python 3.12 or later, which also serves the local dashboard ([ADR-014](ADR-014-dashboard.md)). Split it into `domain`, `app`, `agent`, `verify`, `adapters`, `web`, `cli` and `packs`, with dependencies pointing inward to `domain`. An automated import check enforces the direction. Runtime dependencies are limited to six: `claude-agent-sdk`, `pydantic`, `starlette`, `uvicorn`, `jinja2` and `markdown-it-py` are expected.

## Alternatives considered

### A separate background service and front-end application
- Pros: runs continue when the window closes; the two parts can be released separately
- Cons: a versioned protocol, service installation and lifecycle management, for one user on one machine
- Rejected: the `app` module can be split out later without changing it

### TypeScript
- Pros: one language for the dashboard and the core
- Cons: no advantage for process control, SQLite or the model SDK; a larger package tree to trust
- Rejected: the dashboard is simple enough not to need it

### Go or Rust
- Pros: a single binary, strong typing
- Cons: slower iteration while the design is changing; the time is spent waiting for models, not computing
- Rejected for v1

## Consequences
- Easy to debug, test and run.
- One run works at a time, which matches the hardware limit anyway. Other projects can wait or be reviewed meanwhile.
- Closing ARK pauses the active run.
- Boundaries depend on the import check, so it must never be disabled.
