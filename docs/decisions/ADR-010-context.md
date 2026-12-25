# ADR-010: Frozen snapshot and exact search instead of an index

## Status
Accepted

## Date
2026-12-17

## Context
The research recommends a Tree-sitter RepoMap ranked with PageRank, `ast-grep`, MCP and deferred tool loading. These help with large repositories and large tool sets. v1 builds new projects of 5,000 lines or fewer using ten tools. Skills are covered separately in [ADR-015](ADR-015-skills.md). Re-ranking the map during a session would also break the prompt cache.

## Decision
Give each session a frozen snapshot (file tree and short file summaries), exact text search with `ripgrep` inside the sandbox, and ranged file reads. Build no index.

## Alternatives considered

### Tree-sitter RepoMap
- Pros: proven on large repositories
- Cons: parser and query maintenance for every language, for projects that nearly fit in one prompt
- Deferred until projects exceed about 20K lines, or search turns dominate cost

### Vector search
- Rejected: goes stale as files change, and exact search is more dependable for code

### MCP servers and tool search
- Deferred: useful beyond about 20 tools. Each MCP server also runs outside code and widens the attack surface.

## Consequences
- Fewer dependencies and nothing to keep in sync.
- Existing large repositories are not supported, consistent with the v1 scope.
