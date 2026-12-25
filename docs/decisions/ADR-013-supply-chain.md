# ADR-013: Minimal, hash-locked dependencies, with scanners inside the sandbox

## Status
Accepted

## Date
2026-12-17

## Context
Two tools recommended by the research were compromised in 2026. Trivy, a security scanner, was [breached in March](https://github.com/aquasecurity/trivy/security/advisories/GHSA-69fq-xp46-6x23), and that breach was used to attack LiteLLM. A scanner running on the host with access to credentials is itself a risk.

## Decision
- ARK has six or fewer direct runtime dependencies, locked with hashes by `uv`. Browser scripts are bundled files with recorded hashes, never loaded from a CDN.
- `claude-agent-sdk` includes a closed-source program that runs on the host. It is the one dependency ARK must simply trust, as the user already does by using Claude Code. Its version is pinned.
- Routine upgrades wait at least 14 days after release. Security fixes may skip the wait.
- Scanners and linters for generated projects run only in the sandbox, at pinned versions with verified hashes. They are OSV-Scanner for known vulnerabilities, Gitleaks for secrets, and the pack's own linters.
- Hosted CI, if used, references actions by full commit hash and holds no model credential.

## Alternatives considered

### Trivy, pinned to a clean version
- Pros: broad coverage, including containers and infrastructure code
- Cons: v1 produces neither, and the tool has a recent history of compromise
- Rejected for v1

### Semgrep on every task
- Pros: finds more classes of bug
- Cons: slower, heavier and noisier on small projects; Ruff's security rules cover the common Python cases
- Deferred to the Phase 5 review

## Consequences
- A compromised scanner would be confined to a sandbox with no secrets and no network.
- Vulnerability data must be fetched for offline checks. The install phase allows that one extra domain.
- Dependency updates are deliberate work, not automatic.
