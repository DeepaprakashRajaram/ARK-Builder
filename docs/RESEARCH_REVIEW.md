# Review of RESEARCH.md

**Date:** 2026-12-17 · **Status:** For human review · **Reviews:** [RESEARCH.md](../RESEARCH.md), and the stack it proposed in the Stage 1 handoff

This file records what Stage 2 kept, changed and rejected from the research, and why. `RESEARCH.md` is left unedited as the historical input.

**Revised the same day, at the user's request:** skills, separate research and design stages, and a dashboard moved into v0.1. Models now run on the user's Claude Pro plan at no extra cost, with a lead and lighter workers.

**Verdict.** The research is right about the important principles: deterministic gates, a single writer, hard isolation, stable prompt prefixes, budgets. Its weakness is scope. It recommends a platform for a team with servers, and the project has one laptop. Several specific claims are also wrong, out of date, or contradict each other.

## 1. Measured environment

The research never established the host. These values were read from the machine on 2026-12-17.

| Item | Measured | Consequence |
| :--- | :--- | :--- |
| RAM | 15.2 GB total, 5.2 GB free at the time | One sandbox at a time, capped at 4 GB. No service stack. |
| GPU | RTX 3060 Laptop, 6 GB VRAM | The research's 32B local models need 21–24 GB. Local and offline modes are not viable. |
| CPU | Ryzen 7 6800H, 8 cores / 16 threads | Sufficient. |
| Disk | C: 68 GB free, E: 367 GB free | Sandbox images need cleanup rules, and should not grow on C: unchecked. |
| OS | Windows 11 **Home** | No Windows Sandbox and no Hyper-V Manager. The research's "Hyper-V" option is mostly unavailable. |
| WSL | 3.0.5; distros `kali-linux`, `Ubuntu`, `docker-desktop` | All three share one VM and one kernel (see C1). |
| `/dev/kvm` in WSL | Present | Firecracker is technically possible, but still not worth building (see C2). |
| Windows Hypervisor Platform | **Disabled** | Must be enabled, by the user, for the recommended sandbox. |
| Ubuntu distro mounts | `C:`, `D:` and `E:` mounted read-write | An ordinary WSL distro is not a sandbox. |
| Tools | Present: Python 3.13, Node 24, Go, Git, Docker Desktop 4.99. Missing: `uv`, `gh`, `rg`, `pnpm`, `cargo`, `mise` | Phase 0 installs only `uv`. The sandbox image carries the rest. |

## 2. Claims that are wrong, stale or misleading

| # | Research claim | Finding | Action |
| :--- | :--- | :--- | :--- |
| C1 | Tier 1 isolation on Windows is a "dedicated WSL2 distro with disabled host-drive automount" (§14.2) | WSL2 distros [share one kernel](https://docs.docker.com/desktop/features/wsl.md), and reportedly [one network namespace](https://safeguard.sh/resources/blog/wsl2-isolation-what-it-isolates-and-what-it-shares). A separate distro is therefore not a VM boundary against the user's other distros. Automount is a configuration default rather than an access control: root inside a distro is expected to be able to mount drives again (from general knowledge; S0.2 tests it). | Rejected as a boundary. [ADR-003](decisions/ADR-003-sandbox-backend.md) |
| C2 | Sandbox choice is Firecracker, Kata, gVisor or WSL2 (§14) | Misses [Docker Sandboxes](https://docs.docker.com/ai/sandboxes/) (`sbx`): one microVM per sandbox on Windows 11, [deny-by-default egress and host-side credential injection](https://docs.docker.com/ai/sandboxes/security.md). That is most of what research Phase 1 proposed to build by hand. | Primary candidate, subject to a spike. [ADR-003](decisions/ADR-003-sandbox-backend.md) |
| C3 | LiteLLM Proxy is the recommended gateway, "low" risk (§18) | Its PyPI package shipped credential stealers twice this year: [1.82.7 and 1.82.8 in March](https://www.helpnetsecurity.com/2026/03/25/teampcp-supply-chain-attacks/) and [1.107.0 on 21 October](https://docs.litellm.ai/blog/security-incident-oct-21-2026). It would be the one component holding provider keys. | Rejected. [ADR-005](decisions/ADR-005-model-access.md) |
| C4 | Trivy is a core scanner (§13) | Its release pipeline was [compromised in March 2026](https://github.com/aquasecurity/trivy/security/advisories/GHSA-69fq-xp46-6x23), which is how LiteLLM was first breached. The research mentions neither incident. | Not used. All scanners run inside the sandbox, pinned by hash. [ADR-013](decisions/ADR-013-supply-chain.md) |
| C5 | Architect/Editor split gives "up to 14x lower cost" (§1, §15.3) | The figure is from [January 2025](https://aider.chat/2025/01/24/r1-sonnet.html) and compares DeepSeek R1 + Sonnet with o1. Today Opus 5.5 costs 2x Sonnet 5.5, so 2x is the ceiling for that pair. Caches are per model, so alternating models within a session saves about 6% in our estimate ($1.91 vs $2.04). | One model per session, with a lead and workers on separate tasks. [ADR-006](decisions/ADR-006-model-sessions.md) |
| C6 | Self-host Langfuse (§15.4) | Langfuse's [published minimums](https://langfuse.com/self-hosting/configuration/scaling) add up to about 25 GiB of RAM. The laptop has 15. | Rejected. Telemetry goes to SQLite. [ADR-011](decisions/ADR-011-observability.md) |
| C7 | Circuit breaker: an identical `(tool, args)` hash 3 times means a loop (§15.4) | Running `pytest` again after each edit is identical by that rule, and is exactly what a good agent does. | The hash also covers workspace state and result. [ARCHITECTURE §7.5](../ARCHITECTURE.md#75-loop-detection) |
| C8 | Haiku 5.5 is about $0.10/MTok input (§17.2) | True only up to 100K prompt tokens. Beyond that it is $0.50 in and $2.50 out. The research also omits the 1.25x cache-write premium. | Sessions end at 80,000 tokens, below that step. |
| C9 | Cloud Hypervisor runs on "Windows Hyper-V (`mshv`)" (§14.1) | To our knowledge `mshv` refers to Linux hosts on Microsoft's hypervisor, not Windows hosts. Not re-verified, because nothing depends on it. | Ignored. |
| C10 | "41%+ coordination failures", "0.9³ = 72.9%", "100:1 token ratio" (§1, §3, §6) | One is a single-source figure and one is illustrative arithmetic tagged `[VERIFIED]`. | Used as intuition only. No requirement depends on them. |

**Traceability gap.** Claims are tagged `[VERIFIED]`, but §22 is a plain link list and no claim names its source. The tags cannot be audited. Every claim that a Stage 2 decision depends on was therefore checked again, or is marked unverified.

## 3. Internal contradictions

| # | Contradiction | Resolution |
| :--- | :--- | :--- |
| X1 | The RepoMap belongs in the static prompt prefix (§15.3), and is also re-ranked toward the active files (§15.1). Re-ranking breaks the prefix and the cache. | The repository snapshot is frozen at session start. [ADR-010](decisions/ADR-010-context.md) |
| X2 | "Offload" and "compact" imply editing history, while the prefix must not change. Current Claude models also check that history sent back with thinking blocks is unedited. | History is append-only. Output is trimmed before it first enters context. [ADR-006](decisions/ADR-006-model-sessions.md) |
| X3 | "LLMs must never grade their own homework" (§1), yet a QA subagent reviews diffs (§13.2). | Model review is advisory and can never open a gate. [ADR-008](decisions/ADR-008-verification.md) |
| X4 | Three different phase lists (§8, §9 and the handoff). "Debug" is a phase in some and a loop in others. | One state machine. Repair is a loop inside Build. [ARCHITECTURE §5](../ARCHITECTURE.md#5-run-lifecycle) |
| X5 | "Avoid over-engineering, lean kernel" (§20.2), versus about 40 tools, 3 sandbox tiers, MCP, skills, Temporal, Postgres and Kubernetes. | v1 has 6 or fewer runtime dependencies and one process. [ADR-001](decisions/ADR-001-modular-monolith.md) |
| X6 | "No secrets in the sandbox" via an injection proxy (§14.3), though nothing in the early phases needs a secret there. | The agent loop runs on the host, so no injector is needed. [ADR-004](decisions/ADR-004-host-side-loop.md) |
| X7 | Deny-by-default egress, but `github.com` is on the default allowlist (§14.3). GitHub accepts uploads, so it is an exfiltration route. | Registries only, during install only. Everything else needs approval. |

## 4. Unrealistic assumptions

1. **Eleven application categories.** Each needs its own image, checks and acceptance-test style. The research itself calls GUI and mobile "brittle". v1 covers two languages and two project types.
2. **Phase 1 builds sandboxing, egress proxy and secret injector from scratch** before any agent exists. That is a security product in itself, and usefulness would arrive last. The plan buys isolation first and builds only what is missing.
3. **"Fully autonomous" as the goal, with no success rate defined.** Without a benchmark the claim cannot be tested.
4. **Offline operation.** Not possible on this GPU at useful quality.
5. **Writer/verifier separation is enough.** If tests run in the writer's own sandbox, the writer can change the tests or the test runner. Verification needs a clean sandbox and protected tests.

## 5. Missing requirements now added

| Gap | Where it is addressed |
| :--- | :--- |
| Who the user is, what "done" means, how success is measured | [PRD §2, §7](../PRD.md) |
| Why build this instead of using an existing agent | [PRD §3](../PRD.md), and the comparison with plain Claude Code in [plan session S4.7](../IMPLEMENTATION_PLAN.md) |
| A benchmark for ARK itself | Plan session S0.4 |
| Crash recovery, pause, resume, cancel, concurrent runs | FR-17 to FR-20 |
| Limit semantics: what happens before and at a limit | FR-21, FR-22 |
| Provider outage, rate limit and refusal behavior | FR-34 |
| Files crossing from sandbox to host (symlinks, `.git`, Windows reserved names) | [ARCHITECTURE §8.3](../ARCHITECTURE.md#83-export-validation) |
| Invented or typo-squatted package names | FR-28 |
| Prompt injection from web pages, packages and test output | [ARCHITECTURE §8.1](../ARCHITECTURE.md#81-threats-and-controls) |
| Terminal escape sequences in text the user approves | FR-27 |
| What project data leaves the machine | NFR-10 |
| ARK's own supply chain | [ADR-013](decisions/ADR-013-supply-chain.md) |
| Usage and cost of developing ARK itself | [Plan §8](../IMPLEMENTATION_PLAN.md) |

## 6. Disposition of the research recommendations

| Recommendation | v1 | Trigger to reconsider |
| :--- | :--- | :--- |
| Deterministic outer state machine, custom, on SQLite | **Adopt** | |
| Single-threaded writer | **Adopt** | |
| Append-only event log | **Adopt, reduced** to audit and resume. Model calls are not replayable. | |
| Git checkpoints | **Adopt** | |
| Prompt caching, stable prefix, output trimming | **Adopt** | |
| Python 3.12+, strict typing, Pydantic at boundaries | **Adopt** | |
| Budgets and circuit breakers | **Adopt, corrected** (C7), as plan limits rather than money ([ADR-018](decisions/ADR-018-plan-limits.md)) | |
| Strong model for planning, cheaper model for execution | **Adopt per task, not per edit** ([ADR-017](decisions/ADR-017-model-roles.md)) | |
| MicroVM isolation, deny-by-default egress | **Adopt, bought rather than built** | Spike S0.2 fails |
| `SKILL.md` skills with staged loading | **Adopt, as guidance without powers** ([ADR-015](decisions/ADR-015-skills.md)) | |
| Autonomous research before design | **Adopt as its own stage** ([ADR-016](decisions/ADR-016-research-and-design.md)) | |
| Architecture design with recorded decisions | **Adopt, with options compared** ([ADR-016](decisions/ADR-016-research-and-design.md)) | |
| Web interface | **Adopt as a local dashboard** ([ADR-014](decisions/ADR-014-dashboard.md)) | |
| Parallel read-only subagents | **Defer to v1.1** | |
| RepoMap, tree-sitter, PageRank, ast-grep | **Defer** | Projects exceed about 20K lines, or search turns dominate cost |
| MCP, tool search | **Defer** | More than about 20 tools are needed. v1 has 10. |
| Copier, Mise | **Defer** | ARK must update projects it generated earlier |
| Playwright for generated web apps | **Defer to v1.1** | |
| Go and Rust packs, Testcontainers | **Defer** | v1.0 has shipped |
| PDF/DOCX reports, demo videos, D2, Structurizr | **Defer** | A user asks |
| LiteLLM, Trivy, Langfuse | **Reject** | |
| Pay-per-use cloud API as the recommended start | **Reject for now**: the user wants no running cost | Pro limits prove too small |
| Local models, air-gapped mode | **Reject on this hardware** | 24 GB or more of VRAM is available |
| Firecracker, Kata, Kubernetes, Temporal, Postgres, RBAC | **Reject for v1** | ARK becomes a multi-user service |
| DAST and load testing (ZAP, Nuclei, k6) | **Reject for v1** | Deployed services enter scope |
