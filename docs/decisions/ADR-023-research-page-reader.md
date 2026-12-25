# ADR-023: Research reads web pages through ARK's own reader

## Status
Accepted (2026-12-23) by the user, with S4.2. Proposed by Claude and built at the user's request ("build it", with no topic filtering). Refines [ADR-016](ADR-016-research-and-design.md) and ARCHITECTURE §5.2.

## Date
2026-12-23

## Context
The S4.2 trial researched four briefs from Claude's web search alone. A hand-check found that only 65–68% of linked claims were fully supported by their pages (84–87% counting partial support), against a target of 90%. Tightening the instructions did not change that. The model saw search snippets rather than pages: it cited stale index entries (dead links) and stated more than the pages said.

Claude Code's `WebFetch` would let it read pages, but it runs on this machine with no address limits. The S4.2 probe showed it connecting to a local port, so a page could steer it at the user's router, a local dev server or cloud metadata.

The user also set a rule for any fix: research must reach whatever the topic needs. Security research, for example, must read pages about hacking and exploits. A reader that filters by topic or by words would lose the most useful sources.

## Decision
- **ARK's own `read_page` tool, for the research session only** (`adapters/page_reader`, standard library only). It returns a page's text as untrusted data, in parts of 12,000 characters.
- **Limits are about where it connects and how much it reads, never about content.**
  - Only `http`/`https` links with a public host name. No credentials, IP literals or local names.
  - The name is resolved first, and every address it returns must be globally routable. Refused: loopback, private, link-local (cloud metadata), carrier-grade NAT, multicast, reserved, and IPv4 inside IPv6.
  - The connection goes to the checked address, so a second DNS answer cannot redirect it. Each redirect is checked again, five at most.
  - GET only, with no proxies, cookies or credentials. Text-like content only, at most 3 MB or 25 s, with a decompression cap.
  - **No topic, keyword or category filter.**
- **A site whose certificate chain does not verify** (often a missing intermediate certificate, which browsers fetch for themselves) is read again without verification, from the same checked address. The page is marked so that the session and the record show it.
- **Facts must rest on read pages.** When the reader is on, every `fact` must cite at least one page the session opened (checked in code). Search results alone support only `judgement`. The rendered brief marks sources that were only seen in search results.
- **Package facts** come from PyPI's JSON API, read through the same tool.
- Every page request, read or refused, is recorded as a `research.page_read` event (NFR-12).

## Alternatives considered

### Turn on `WebFetch` for research only
- Pros: no code
- Cons: no address limits; it reaches the local machine and network
- Rejected

### Tighter instructions only
- Pros: cheap
- Cons: measured with no gain (65% strict, against 68% before)
- Rejected as the fix; the tighter rules are kept

### Read pages inside a sandbox with a per-host network allow-list
- Pros: the strongest isolation
- Cons: a sandbox start per page or per session, and `sbx` policy changes for arbitrary hosts
- Deferred: the address checks above give the same protection for read-only GET requests

### Filter pages by topic or blocked words
- Pros: none for ARK's purpose
- Cons: loses the most useful sources for many projects (the user's rule)
- Rejected

## Consequences
- ARK's own process now makes outbound HTTP requests, during research only, to public addresses chosen by the model (NFR-10 records this). URLs can carry text from the brief.
- A page served over HTTPS whose certificate does not verify could have been altered by someone on the network path. It is marked, and its text is untrusted like every page.
- Claude itself may still decline some requests. ARK adds no filter of its own.
- Sites that block automated readers (bot challenges, 403) give refusals; the session cites other pages or writes judgements.
