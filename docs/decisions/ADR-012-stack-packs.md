# ADR-012: Language support as data-only packs

## Status
Accepted

## Date
2026-12-17

## Context
Languages differ in images, commands, result formats and templates. The research proposes Copier templates, Mise and Devcontainers. ARK does not update projects after handover in v1, and the sandbox image already fixes tool versions.

## Decision
Describe each language in a pack: one `pack.toml` (including how to check module boundaries), a minimal template with simple name substitution, check settings and prompt guidance. Packs contain no code that runs on the host. Images are referenced by digest.

## Alternatives considered

### Copier
- Pros: can update projects later
- Cons: a feature v1 does not use; templates can define tasks that execute on the host
- Deferred

### Mise or Devcontainers
- Pros: reproducible developer environments
- Cons: duplicates what the image digest and lockfile already fix
- Deferred

### Python plugins
- Pros: unlimited flexibility
- Cons: code on the host, and a public interface to keep stable
- Rejected

## Consequences
- Adding a language is mostly configuration and tests (NFR-11).
- Unusual toolchains may not fit. That would be a reason to extend the format deliberately, not to allow code.
