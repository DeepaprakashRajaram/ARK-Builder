# ADR-015: Skills as guidance without powers

## Status
Accepted

## Date
2026-12-17

## Context
The research recommends the `SKILL.md` format with staged loading. The first Stage 2 draft deferred skills, because ARK has few tools and so little to load. That missed their real purpose here: they let the user shape *how* ARK researches, designs and builds. The user wants this.

Skills are also instructions written by other people. An imported one may contain harmful text or scripts, and its content may change later.

## Decision
- Support `SKILL.md` skills from v0.1, with names listed first and content loaded when needed.
- The user imports each skill after seeing its contents. ARK stores a copy identified by content hash.
- Skills are enabled per stage and per project.
- A skill is guidance only. It cannot add tools, approve, open the network, raise limits or affect verification. Its scripts run only in the sandbox.
- ARK's own research, spec, design and planning methods ship as four built-in skills. Output formats and checks stay in code.

## Alternatives considered

### No skills, with fixed prompts
- Pros: simplest, most predictable
- Cons: the user could not adapt ARK without changing its code
- Rejected: conflicts with what the user asked for

### Reading skills live from other tools' folders
- Pros: no import step, always current
- Cons: any program that edits that folder could change ARK's behavior unseen
- Rejected

### Letting skills declare the tools they need
- Pros: matches how some other tools work
- Cons: text files would grant permissions
- Rejected

### A public skill marketplace
- Rejected for v1: a supply-chain risk with no process for reviewing entries

## Consequences
- Not every existing skill will work. Those relying on subagents, slash commands, their own MCP server, or network inside the sandbox are flagged on import. Research method skills work in the research session, which already has web search.
- **Updated 2026-12-22 (replaces the old "three loaded per session" cap):** tiny tasks (one file, simple refactor) get **no** skills. Otherwise the lead assigns **5–7 skills**, only from skills the user enabled (the lead can never enable one). The worker always sees all assigned names and descriptions, the **2–3 most relevant** load in full, and the rest load on demand in a **fixed order** for cache reuse. Prompt size is measured against the 80K-token cap.
- One skill library; the user adds/removes skills and enables them per project and per stage. A changed skill needs review again.
- A poor skill can lower quality, but cannot turn a failing check into a passing one.
- `EVIDENCE.md` records which skills were used.
