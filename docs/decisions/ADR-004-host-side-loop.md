# ADR-004: The agent loop runs on the host, and no secret enters the sandbox

## Status
Accepted

## Date
2026-12-17

## Context
The research proposes a proxy that injects credentials into sandbox traffic. That is needed when the agent itself runs in the sandbox and must call a model API. It adds a security-critical component.

## Decision
Run the model loop on the host, in the process the Claude Agent SDK starts for ARK ([ADR-005](ADR-005-model-access.md)), with all of that SDK's own tools off. The sandbox only executes commands and holds project files. It receives no key, token or session credential. The user signs in to Claude with Anthropic's own program. ARK never reads, stores or logs that sign-in.

## Alternatives considered

### Agent inside the sandbox, with credential injection
- Pros: off-the-shelf agents could run unmodified; `sbx` supports it
- Cons: usage limits and event recording would depend on a process the model controls, and the user's Claude sign-in would have to reach the sandbox
- Rejected as the default. If S0.3 cannot switch off the SDK's built-in tools, this is one way to keep using it, and this record must then be superseded.

### Short-lived scoped tokens in the sandbox
- Pros: limits the value of a leak
- Cons: still a secret in hostile hands, plus token infrastructure
- Rejected: unnecessary

## Consequences
- "No secrets in the sandbox" becomes a simple, testable fact (SEC-02).
- The Claude process on the host must be proved harmless (SEC-23).
- Each tool call crosses the sandbox boundary, so command overhead matters (NFR-04).
- Projects needing private package registries are not supported in v1.
