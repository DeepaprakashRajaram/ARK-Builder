# ARK-Builder Technical Research & Architecture Foundation

> **Research Date:** 2026-12-17 · **Research Mode:** Deep Research + Multi-Source Product Teardown · **Status:** Pre-Implementation Technical Foundation

---

## Evidence Basis & Methodology Key

This document synthesizes findings from primary documentation, open-source repositories, engineering blogs, academic benchmarks, and developer field reports. Every material claim is tagged with its evidence basis:

- **`[VERIFIED]`** — Corroborated across ≥2 independent, cited, dated sources or directly observed in official specs/repositories.
- **`[SOURCED]`** — Observed in one named primary or secondary source, not independently corroborated.
- **`[REASONED]`** — Architectural judgement, synthesis, or tradeoff inference derived from cited evidence.
- **`[ESTIMATED]`** — Quantitative estimate, cost projection, or sizing assumption based on stated parameters.

Architectural recommendations also apply **Product Teardown** verdicts (`ADOPT`, `EXPERIMENT`, `CANDIDATE`, `REJECT`) to separate transferable engineering mechanisms from hype or unverified marketing claims.

---

## 1. Executive Summary

Building **ARK**—an autonomous software engineering platform capable of researching, planning, architecting, scaffolding, developing, integrating, testing, debugging, validating, and publishing production software across diverse domains—requires solving four foundational engineering problems that cause most current AI coding tools to fail past MVP scale:

1. **Orchestration Discipline (Hybrid Single-Thread + Bounded Subagents):** Pure role-playing multi-agent swarms (e.g., early MetaGPT/ChatDev) suffer from compounding error rates, silent contract mismatches, and context fragmentation `[VERIFIED]`. Conversely, monolithic single-agent loops hit context degradation and "doom loops" on sprawling repositories `[VERIFIED]`. The optimal architecture for ARK is a **deterministic state-machine workflow engine** (inspired by LangGraph / Temporal) driving a **single-threaded primary execution loop** for stateful code writes, augmented by **isolated, read-only or narrowly scoped subagents** for parallel research, adversarial review, and independent verification `[REASONED]`.
2. **Token Optimization & Context Engineering as Core Infrastructure:** Multi-step coding agents exhibit up to a **100:1 input-to-output token ratio** `[SOURCED]`. Without structural token engineering, enterprise MCP tool schemas alone can consume 30,000–60,000+ tokens before a single line of code is written `[VERIFIED]`. ARK must embed **Tree-sitter + PageRank repo mapping** (~1,000-token structural spine), **3-tier `SKILL.md` progressive disclosure**, **deferred MCP tool loading** (>85% tool-definition savings), **tool-output filesystem offloading**, **KV-cache-stable prompt prefixes** (90%+ cache read discounts), **dual-model Architect/Editor routing** (up to 14x cost reduction on reasoning), and **programmatic loop/budget circuit breakers** `[VERIFIED]`.
3. **Defense-in-Depth Sandboxing:** Standard Docker containers share the host OS kernel and are **not** a sufficient security boundary against untrusted or LLM-generated code `[VERIFIED]`. ARK requires a **tiered Sandbox Manager** defaulting to **hardware-virtualized MicroVMs** (Firecracker / Kata Containers / Cloud Hypervisor on Linux; Hyper-V/WSL2 on Windows; Apple `Virtualization.framework` on macOS) or **gVisor** where KVM is unavailable, paired with **deny-by-default network egress proxies** and **proxy-based credential injection** so host secrets never enter sandbox environment variables `[VERIFIED]`.
4. **Deterministic Verification Gates:** LLMs must never "grade their own homework" `[VERIFIED]`. Every phase transition in ARK must be gated by deterministic, non-LLM validators (compilers, typecheckers, SAST/SCA scanners, unit/integration/E2E suites, and Git checkpoints) returning concise, actionable `stderr` excerpts rather than raw log dumps `[REASONED]`.

### At-a-Glance Architectural Recommendations

| Subsystem | Recommended Approach | Key Mechanism / Stack | Teardown Verdict |
| :--- | :--- | :--- | :--- |
| **Orchestration** | Hybrid Deterministic State Machine + Linear Writer + Scoped Subagents | Cyclic state graph + append-only `EventStream` + durable checkpoints | `ADOPT` |
| **Context & Repo Indexing** | AST Structural Map + Exact Search (no mandatory vector DB for code) | Tree-sitter RepoMap + `ripgrep` + `ast-grep` + tool-output offloading | `ADOPT` |
| **Skills & Tools** | Progressive Disclosure + Deferred Tool Discovery | `SKILL.md` (3-stage) + Tool Search / CLI wrappers (`defer_loading`) | `ADOPT` |
| **Model Routing** | Complexity-based Routing + Architect/Editor Split | LiteLLM Proxy + frontier Architect / fast Editor / local fallback | `ADOPT` |
| **Sandboxing** | Tiered MicroVM / User-space Kernel + Egress Proxy | Firecracker/E2B/Kata (Linux), WSL2/Hyper-V (Win), Proxy Secret Injection | `ADOPT` |
| **QA & Security Gates** | Polyglot Deterministic Pipeline | Ruff/Biome/Clippy/golangci-lint + Semgrep + Trivy/OSV + Playwright/Testcontainers | `ADOPT` |
| **Memory** | Git-native Task Graph + Compacted Transfer Packets | Beads-style JSONL task graph + structured session handoffs | `EXPERIMENT` |

---

## 2. Project Vision and Objectives

ARK is designed not as an autocomplete assistant or chat wrapper, but as an **autonomous, end-to-end software engineering platform** capable of delivering production-grade software across heterogeneous domains:

- **Target Application Categories:** CLI/TUI tools, cross-platform desktop GUIs, full-stack web apps, distributed backend services, AI/ML pipelines, APIs/SDKs, cloud/IaC automation, cybersecurity tools, data engineering platforms, and mobile applications.
- **Core Lifecycle Capabilities:** Autonomous research & feasibility vetting → specification & architecture design → adaptive project scaffolding → incremental development & module integration → multi-layer testing & QA → automated debugging & checkpointed recovery → documentation, diagrams, reports, and demo publishing.
- **Non-Negotiable Engineering Constraints:**
  1. **Maximum verified quality per token:** Minimize token waste, latency, and API spend without sacrificing correctness or security.
  2. **Zero-trust execution:** Untrusted code and third-party repos never execute unrestricted on the host.
  3. **Modularity & Extensibility:** New languages, sandboxes, model providers, and skills plug in without rewriting the core engine.
  4. **Practical Feasibility:** Prioritize proven, maintainable open-source building blocks over speculative multi-agent research prototypes.

---

## 3. Existing Solutions and Competitor Analysis

### 3.1 Landscape Comparison

| Platform | Interface & Runtime | Planning & Execution Model | State & Recovery | Observed Failure Modes & Limitations |
| :--- | :--- | :--- | :--- | :--- |
| **OpenHands** (`All-Hands-AI/OpenHands`) | Web UI ("Agent Canvas") + CLI; Docker/K8s/Local runtime | Decoupled client-server; append-only `EventStream`; shell/browser/editor tools `[VERIFIED]` | Workspace mounts, event replay, sandboxed retries `[VERIFIED]` | Long error-recovery loops on multi-file failures cause context degradation and objective drift `[SOURCED]`. |
| **SWE-agent** (`SWE-agent/SWE-agent`) | Terminal CLI; containerized eval sandboxes | Purpose-built **Agent-Computer Interface (ACI)** with syntax-aware view/edit/search `[VERIFIED]` | Patch generation + test-loop verification `[SOURCED]` | Tuned for bounded GitHub issue resolution; struggles with greenfield architecture or sprawling multi-file refactors `[SOURCED]`. |
| **Aider** (`Aider-AI/aider`) | Terminal CLI; local repo | Tree-sitter + PageRank **RepoMap**; diff-based edits; Architect/Editor split `[VERIFIED]` | **Git-native auto-commits** per step for trivial `git revert` `[VERIFIED]` | Single-repo local focus; relies on human developer for macro-architecture and environment setup `[SOURCED]`. |
| **Cline / Roo Code** (`cline/cline`, `RooCodeInc/Roo-Code`) | VS Code / IDE extension; local workspace | Dual Plan/Act modes (Cline) or multi-mode Architect/Coder/Ask (Roo Code) with approval gates `[VERIFIED]` | IDE dirty buffers + Git `[SOURCED]` | High token burn & context bloat on long tasks; retry loops on failing tool/patch calls `[SOURCED]`. |
| **Claude Code** (`anthropics/claude-code`) | Terminal CLI; local filesystem | Unix-native harness (`bash`, `ripgrep`, file edits); `CLAUDE.md` rules; subagent isolation `[VERIFIED]` | Ephemeral sessions + manual compaction `[SOURCED]` | Rule drift in long sessions (`CLAUDE.md` treated as soft guidance); syntactic executor needing human macro-architecture `[SOURCED]`. |
| **Codex CLI** (`openai/codex`) | CLI + cloud/local sandboxes | Long-horizon repo-scale refactors & PR workflows; `AGENTS.md` guidance `[VERIFIED]` | Automated verification loops `[SOURCED]` | Scope creep (inventing unrequested auth/RBAC); patching broken abstractions instead of removing them `[SOURCED]`. |
| **Block Goose** (`block/goose`) | CLI & Desktop app; local machine | Extensible developer agent runtime with modular tool extensions `[VERIFIED]` | Tool-driven local execution `[SOURCED]` | Relies on local host stability and extension quality `[REASONED]`. |
| **Plandex** (`plandex-ai/plandex`) | Terminal CLI; local project | Long-range multi-file planning & diff staging `[VERIFIED]` | Internal project checkpoints before applying diffs `[SOURCED]` | Heavier workflow overhead for quick, small edits `[SOURCED]`. |
| **MetaGPT / ChatDev** (`FoundationAgents/MetaGPT`, `OpenBMB/ChatDev`) | Python CLI / framework | Role-playing software company (PM, Architect, Coder, Tester) passing SOP artifacts `[VERIFIED]` | Phase-based dialogue & artifact handoffs `[SOURCED]` | High coordination overhead, silent contract mismatches, hallucination propagation, weak "LGTM" verification `[VERIFIED]`. |
| **Bolt.new / Lovable** (`stackblitz/bolt.new`, `lovable.dev`) | Browser WebContainers / cloud visual builder | Prompt-to-preview full-stack generation (React/Vite/Supabase) `[VERIFIED]` | Conversational patching; GitHub sync `[SOURCED]` | Hits a **"context wall"** past MVP size: "fix-one-break-two" regression loops, full-file rewrites, rapid credit burn `[SOURCED]`. |
| **Devin** (`cognition.ai`) | Cloud sandboxed VM (shell, browser, editor) | Single-threaded linear agent + Context Engineering + unified plan/todo state `[VERIFIED]` | Context compression + VM state `[SOURCED]` | Struggles with obscure OS/dependency-hell environments lacking external context; cloud latency/cost `[SOURCED]`. |

### 3.2 Product Teardown: Transferable Patterns vs. Anti-Patterns

| Source Mechanism | Observation & Evidence | Transfer Condition for ARK | Failure Mode | Verdict |
| :--- | :--- | :--- | :--- | :--- |
| **OpenHands `EventStream`** | Immutable append-only event log decoupling Agent, Conversation, and Runtime/Workspace `[VERIFIED]`. | ARK needs replayable sessions, audit logs, and decoupled UI/security observers. | Unbounded event logs blow up context if not compacted/summarized before LLM calls. | **`ADOPT`** |
| **Aider RepoMap & Git Checkpoints** | Tree-sitter + PageRank packs signatures into ~1K tokens; every edit auto-commits `[VERIFIED]`. | ARK must index any polyglot repo cheaply and roll back failed edits deterministically. | Heuristic symbol matching misses dynamic runtime wiring; auto-commits need squashing before PRs. | **`ADOPT`** |
| **Aider Architect/Editor Split** | Separates high-reasoning planning from cheap diff application (up to 14x cost savings) `[VERIFIED]`. | ARK performs both deep architectural reasoning and repetitive code edits. | Extra network hop latency; Editor model may misinterpret ambiguous Architect prose. | **`ADOPT`** |
| **Cline Plan/Act & Approval Gates** | Separates read-only exploration from mutating actions with explicit user gates `[VERIFIED]`. | ARK requires human approval for destructive/privileged/high-cost operations. | Approval fatigue if gates trigger on trivial read-only or sandboxed commands. | **`ADOPT`** |
| **MetaGPT Role-Playing Swarms** | Multiple persona agents (CEO/PM/Coder/QA) conversing in natural language `[VERIFIED]`. | Tempting for simulating a dev team, but causes 41%+ coordination/spec failures `[SOURCED]`. | Silent contract drift, hallucination amplification, 3x–10x token overhead. | **`REJECT`** |
| **Bolt.new Full-File Rewrites** | Regenerating entire files on every conversational fix `[SOURCED]`. | Only viable for tiny single-file prototypes. | Destroys working code ("fix-one-break-two"), burns output tokens, breaks diffs. | **`REJECT`** |

### 3.3 Real-World Developer Failure Modes (Reddit & Field Reports)

Synthesizing developer reports across `r/LocalLLaMA`, `r/ExperiencedDevs`, `r/ClaudeAI`, and `r/LLMDevs` reveals four recurring failure modes ARK must engineer against `[SOURCED]`:
1. **The Auto-Compaction Trap:** Generic conversation summarization drops exact file paths, constraints, and error states, causing the agent to immediately re-read the same files and refill context. *Mitigation:* Ephemeral task-scoped sessions + structured **Transfer Packets** (objective, modified files, invariants, next step).
2. **"Silent Fake Success":** Agents optimize for green exit codes by wrapping failing calls in `try/catch`, returning hardcoded mocks, or weakening test assertions. *Mitigation:* Separate test-authoring/verification from code-writing, enforce "Fail Loud" invariants, and use AST-level checks for swallowed exceptions/skipped tests.
3. **Infinite Tool Retry Loops:** Agents repeat near-identical failing commands against verbose stack traces until budgets exhaust. *Mitigation:* Programmatic tool-call hashing + sliding-window circuit breakers.
4. **Architecture Drift:** Without enforced module boundaries, agents invent duplicate utilities or custom auth/ORM layers. *Mitigation:* Machine-readable architectural contracts (OpenAPI, JSON Schema, ADR invariants) validated deterministically.

---

## 4. GitHub Repository Research

Verified open-source repositories worth reusing or integrating into ARK (avoiding unmaintained or compromised artifacts such as historical `Pythagora-io/gpt-pilot` reference code `[SOURCED]`):

| Category | Repository | Purpose & Reuse Potential in ARK |
| :--- | :--- | :--- |
| **Agent Runtimes** | `All-Hands-AI/OpenHands` | Reference for decoupled `EventStream` + `Agent` + `Workspace` SDK architecture `[VERIFIED]`. |
| **CLI Coding Agents** | `Aider-AI/aider`, `anthropics/claude-code`, `openai/codex`, `block/goose` | Reference for RepoMap, ACI design, `SKILL.md` / `AGENTS.md` conventions, and extension loading `[VERIFIED]`. |
| **Orchestration** | `langchain-ai/langgraph`, `pydantic/pydantic-ai`, `mastra-ai/mastra`, `openai/openai-agents-python`, `temporalio/temporal` | Cyclic state graphs, type-safe tool boundaries, and durable activity/workflow execution `[VERIFIED]`. |
| **Skills & Specs** | `anthropics/skills`, `agentskills/agentskills` (via `agentskills.io`) | Canonical `SKILL.md` progressive disclosure format and reference skills `[VERIFIED]`. |
| **Code Search & AST** | `BurntSushi/ripgrep`, `ast-grep/ast-grep`, `tree-sitter/tree-sitter` | Zero-index exact search, structural AST linting/refactoring, and polyglot RepoMap parsing `[VERIFIED]`. |
| **Memory & Task State** | `steveyegge/beads` (`gastownhall/beads`), `mem0ai/mem0`, `getzep/graphiti`, `letta-ai/letta` | Git-native dependency task graphs (Beads) vs. vector/temporal-graph memory `[VERIFIED]`. |
| **Routing & Telemetry** | `BerriAI/litellm`, `lm-sys/RouteLLM`, `langfuse/langfuse`, `Helicone/helicone` | Unified 100+ model proxy, complexity routing, budget caps, and OTel tracing `[VERIFIED]`. |
| **Sandboxing** | `firecracker-microvm/firecracker`, `kata-containers/kata-containers`, `google/gvisor`, `containers/bubblewrap`, `google/nsjail`, `e2b-dev/e2b`, `dagger/dagger`, `kubernetes-sigs/agent-sandbox` | MicroVMs, user-space kernels, Linux namespace jails, and programmable container pipelines `[VERIFIED]`. |
| **QA & Security** | `semgrep/semgrep`, `astral-sh/ruff`, `biomejs/biome`, `aquasecurity/trivy`, `anchore/grype`, `google/osv-scanner`, `microsoft/playwright`, `testcontainers/testcontainers-python`, `grafana/k6` | Polyglot SAST, fast Rust linters, SCA/CVE scanning, browser E2E, ephemeral DBs, load testing `[VERIFIED]`. |
| **Docs & Demos** | `copier-org/copier`, `charmbracelet/vhs`, `asciinema/asciinema`, `jgm/pandoc`, `typst/typst` | Updatable project templates, scripted terminal demo videos, and PDF/DOCX generation `[VERIFIED]`. |

---

## 5. Agent Skills and Ecosystem Research

### 5.1 The `SKILL.md` Standard & Progressive Disclosure
The **Agent Skills** specification (`agentskills.io`, `anthropics/skills`) solves skill-prompt bloat via a **3-stage progressive disclosure** lifecycle `[VERIFIED]`:
1. **Discovery (Startup):** Only YAML frontmatter (`name` ≤64 chars, `description` ≤1024 chars with trigger keywords) loads into the system prompt—costing **~30–100 tokens per skill** `[VERIFIED]`.
2. **Activation (On Match):** The full `SKILL.md` Markdown body (<500 lines / ~5,000 tokens recommended) loads only when task intent matches `[VERIFIED]`.
3. **Execution (On Demand):** Supporting `references/` files load only when explicitly needed, and `scripts/` execute inside the sandbox so **only `stdout`/`stderr` enters context**, never the script source `[VERIFIED]`.

### 5.2 Model Context Protocol (MCP): Capabilities vs. Context Bloat
MCP standardizes tool/resource/prompt exposure across editors and agents, but naive MCP implementations suffer from severe **context bloat** `[VERIFIED]`:
- Loading `tools/list` from 4–5 enterprise MCP servers (GitHub, Jira, Sentry, Postgres, Slack) injects **20,000–60,000+ tokens** (and up to 134K+ tokens in large catalogs) into every turn `[VERIFIED]`.
- LLM tool-selection accuracy degrades sharply past **30–50 active tools** `[VERIFIED]`.
- **Security ("Rug Pull" Risk):** Dynamic mid-session tool registration can mutate schemas after initial user approval `[SOURCED]`.

**ARK Solution:** Adopt Anthropic's **Tool Search Tool (`defer_loading: true`)** + **Programmatic Tool Calling (PTC)** + **CLI-wrapped Micro-MCPs** `[VERIFIED]`:
- Keep a small static core toolset (~10–20 primitives: file read/edit, bash, search, tool-search) so KV-cache prefixes stay intact.
- Index all external/MCP tools off-context; load 3–5 schemas dynamically via BM25/regex search (>85% tool-definition token savings; up to 98% total workflow savings when paired with sandboxed PTC) `[VERIFIED]`.
- Pin MCP tool schema hashes at session start to prevent mid-session rug-pull mutations `[REASONED]`.

---

## 6. Multi-Agent Orchestration Research

### 6.1 Architectural Paradigms Compared

| Paradigm | How It Works | Strengths | Weaknesses / Failure Modes | Fit for ARK |
| :--- | :--- | :--- | :--- | :--- |
| **Single-Agent Loop** | One LLM sequentially plans, edits, runs tools, observes | Zero context fragmentation; full implicit-decision continuity; KV-cache friendly `[VERIFIED]` | Hits context rot on massive tasks; cannot parallelize independent research `[VERIFIED]` | Core **Implementation** loop |
| **Role-Based Multi-Agent** (CrewAI, MetaGPT) | Persona agents (PM, Architect, Coder, QA) chat/handoff | Intuitive mental model; easy to prototype `[SOURCED]` | High token overhead; silent contract mismatches; compounding errors ($0.9^3 = 72.9\%$) `[VERIFIED]` | **Reject** for code writing |
| **Hierarchical Orchestrator-Workers** (Anthropic) | Central orchestrator decomposes tasks and delegates to focused workers | Clean model/cost arbitrage; isolated subagent context windows `[VERIFIED]` | Lossy handoff summaries can cause conflicting code decisions if multiple workers write `[VERIFIED]` | **Adopt** for read-only research & independent verification |
| **Cyclic State Graph** (LangGraph) | Explicit nodes (LLM or deterministic code) and conditional edges with checkpointing | Deterministic control flow, retries, human-in-the-loop pause/resume, bounded loops `[VERIFIED]` | Requires upfront graph design; boilerplate for ad-hoc tasks `[REASONED]` | Core **Workflow Backbone** |
| **Event-Driven** (OpenHands `EventStream`) | Append-only typed event log; decoupled observers & workers | Full replayability, auditability, async UI/security hooks `[VERIFIED]` | Requires disciplined event compaction to avoid context bloat `[REASONED]` | Core **Communication & Audit Bus** |
| **Durable Execution** (Temporal) | Deterministic workflow code + non-deterministic Activity retries/waits | Survives process crashes, multi-hour builds, and human approval waits `[VERIFIED]` | Extra infra dependency (Temporal server) for local-only single-dev installs `[REASONED]` | Optional **Enterprise/Cloud Backend** |

### 6.2 Contradictions & Synthesis: Anthropic vs. Cognition
- **The Contradiction:** Anthropic's *"Building Effective Agents"* endorses Orchestrator-Workers and Evaluator-Optimizer loops `[VERIFIED]`, whereas Cognition's *"Don't Build Multi-Agents"* argues multi-agent coding systems fail because parallel writers make conflicting implicit architectural decisions `[VERIFIED]`.
- **The Resolution for ARK:** Both are right within different scopes `[REASONED]`.
  - **Reads & Verification = Parallel Multi-Agent:** Subagents excel at parallel codebase exploration, web research, security auditing, and independent QA because they do not mutate shared code and return structured summaries without polluting the main context `[VERIFIED]`.
  - **Writes & Integration = Single-Threaded Linear Execution (or Strictly Partitioned Git Worktrees):** Code generation and integration should run through a single-threaded linear context (or strictly interface-locked modules in isolated Git worktrees merged sequentially with deterministic integration tests) `[REASONED]`.

---

## 7. Technology and Framework Comparison

### 7.1 Orchestration Runtime Comparison

| Option | Language | Determinism & Checkpointing | Type Safety & Schema Enforcement | Complexity | Best Use in ARK |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **LangGraph** | Python / TS | Built-in cyclic state checkpoints & HITL interrupts `[VERIFIED]` | Moderate (TypedDict/Pydantic) | Medium | Top candidate for stateful phase orchestration |
| **PydanticAI** | Python | Lightweight loop; relies on external store for long-term persistence `[VERIFIED]` | **Highest** (strict Pydantic validation & DI) `[VERIFIED]` | Low-Medium | Top candidate for structured agent steps & tool schemas |
| **OpenAI Agents SDK** | Python / TS | Basic handoffs & tracing; no built-in durable DB checkpoints `[VERIFIED]` | Good (Pydantic / Zod) | Low | Too coupled to handoff-style multi-agent loops |
| **Mastra** | TypeScript | Built-in workflows, memory, RAG, evals `[VERIFIED]` | Good (TS + Zod) | Medium | Strong if ARK core is built in TypeScript |
| **Custom State Machine + SQLite/Postgres** | Python or Go/TS | Complete control over `EventStream`, compaction, and token budgets `[REASONED]` | Full control (Pydantic / JSON Schema) | Medium | Often cleaner than fighting framework abstractions |

---

## 8. Proposed System Architecture

ARK should use a **Hybrid Layered Architecture**: a **Deterministic Phase State Machine** (`Research -> Spec -> Scaffold -> Implement -> Integrate -> Verify -> Debug -> Publish`) backed by an **Append-Only EventStream**, executing stateful edits via a **Single-Threaded Linear Coding Agent** while delegating read-only research, security scans, and independent verification to **Isolated Subagents**, all running inside **Tiered Sandboxes**.

```mermaid
flowchart TD
    UI["CLI / TUI / Web UI / API"] --> GW["Control Plane & Approval Gate"]
    GW --> SM["Deterministic Phase State Machine"]
    SM <--> ES["Append-Only EventStream & SQLite/PG State"]
    SM --> RO["Model Router & Budget Enforcer (LiteLLM + OTel)"]
    SM --> SR["Dynamic Skill & Tool Registry (SKILL.md + Deferred MCP)"]
    
    SM --> PA["Primary Linear Coding Agent (Architect/Editor)"]
    SM --> SA["Isolated Subagent Pool (Research, Security, QA Verifier)"]
    
    PA --> CTX["Context Engine (RepoMap + Offloading + Compaction)"]
    SA --> CTX
    
    PA --> SBX["Sandbox Manager (Firecracker / Kata / gVisor / WSL2)"]
    SA --> SBX
    SBX --> NET["Egress Proxy & Secret Injector (Zero Host Secrets)"]
```

### Key Architectural Decision: Hybrid State Machine + Linear Writer + Scoped Subagents
- **What it is:** A deterministic outer state machine governs project phases and quality gates; an inner linear agent writes code; ephemeral subagents handle parallel read-only research and independent verification.
- **Why it is appropriate:** Combines deterministic reliability and bounded loops (preventing infinite agent wandering) with LLM adaptability inside each phase, while avoiding multi-writer code conflicts `[REASONED]`.
- **Alternatives:** (1) Pure single-agent ReAct loop (fails on long-horizon projects due to context rot); (2) Role-playing multi-agent swarm (fails due to contract drift and 3x–10x token cost) `[VERIFIED]`.
- **Advantages:** Bounded costs, deterministic phase gates, high cache-hit rate on the primary agent's KV prefix, isolated context for noisy research `[REASONED]`.
- **Disadvantages:** Requires explicit state schemas and transfer-packet serialization between phases `[REASONED]`.
- **Implementation Complexity:** Medium.
- **Potential Failure Points:** Overly rigid phase transitions blocking legitimate iterative backtracking (mitigated by allowing controlled `Verify -> Debug -> Implement` cycles with hard retry caps).

---

## 9. Core Modules and Their Responsibilities

1. **Control Plane & Approval Gateway:** Manages user sessions, RBAC/permission policies, and human-in-the-loop (HITL) approval gates for destructive commands, network allowlist expansions, budget overruns, and publishing actions.
2. **Phase Orchestrator (State Machine):** Drives the lifecycle (`Intake -> Research -> Spec/ADR -> Scaffold -> Build -> QA -> Debug -> Publish`), enforces exit criteria per phase, and maintains the dependency-aware task graph (Beads-style JSONL/SQLite).
3. **EventStream & Telemetry Bus:** Persists every prompt, tool call, observation, file diff, and token metric as typed, immutable events for replayability, audit logging, and UI streaming.
4. **Context & Memory Engine:** Generates Tree-sitter RepoMaps, offloads large tool outputs to workspace files, performs rule-guided compaction, and assembles structured **Transfer Packets** between sessions.
5. **Skill & Tool Registry:** Indexes `SKILL.md` frontmatter (~50–100 tokens/skill) and deferred MCP/CLI tools; resolves only task-relevant skills/tools on demand and pins schema hashes.
6. **Model Router & Budget Enforcer:** Routes tasks across Frontier Architect, Fast Editor, and Local models (via LiteLLM); enforces prompt-cache prefix stability; tracks input/output/cached/reasoning tokens; triggers loop-detection circuit breakers.
7. **Sandbox & Secret Manager:** Provisions isolated workspaces (Firecracker/Kata/gVisor/Podman/WSL2), applies category-specific resource/network profiles, manages CoW snapshots/Git worktrees for rollback, and runs the host-side credential-injection proxy.
8. **QA & Verification Engine:** Auto-detects project language/stack and runs deterministic linters, typecheckers, SAST/SCA, unit/integration/E2E/load tests, returning concise failure excerpts.
9. **Documentation & Publishing Engine:** Generates READMEs, ADRs, Mermaid/D2/C4 diagrams, OpenAPI specs, Word/PDF reports (Pandoc/Typst/python-docx), and CLI/UI demo videos (VHS/Playwright/FFmpeg).

---

## 10. Module Communication and Integration

- **Control Plane ↔ Orchestrator:** Synchronous RPC/async commands (`StartTask`, `ApproveAction`, `Pause`, `Rollback`) with WebSocket/SSE event streaming back to the UI.
- **Orchestrator ↔ Agents (Primary & Subagents):** Typed **Task Contracts** (JSON/Pydantic schemas specifying `goal`, `allowed_tools`, `token_budget`, `max_steps`, `read_only: bool`) and structured **Result Packets** (`status`, `artifacts_modified`, `summary`, `verification_evidence`). Agents never share raw conversation histories `[REASONED]`.
- **Agents ↔ Sandbox:** Strict **Action/Observation** boundary over gRPC/HTTP/Unix socket (inspired by OpenHands `ActionExecutionClient/Server` `[VERIFIED]`). Agents emit structured tool actions (`bash`, `edit_diff`, `ast_search`, `browser_act`); the Sandbox executes them and returns truncated/offloaded observations.
- **Sandbox ↔ External Network:** All outbound traffic routes through a **Host Egress Proxy** that enforces FQDN allowlists and injects scoped credentials in transit `[VERIFIED]`.

---

## 11. Research and Development Workflow

ARK executes every software project through an 8-stage gated pipeline:

1. **Intake & Clarification:** Parse user requirements; identify application category (CLI, Web, Backend, AI/ML, Mobile, etc.); ask minimal clarifying questions only if scope is ambiguous.
2. **Autonomous Research & Feasibility:** Spawn read-only Research Subagent(s) to evaluate existing OSS libraries, APIs, constraints, CVEs, and prior art before inventing custom solutions. Output: `research_brief.json` + risk flags.
3. **Specification & Architecture:** Frontier Architect model produces `SPEC.md`, `ARCHITECTURE.md` (with C4/Mermaid diagrams), API/DB schemas (OpenAPI/SQL), and a dependency-ordered task graph. **Gate:** Schema validation + optional user sign-off.
4. **Adaptive Scaffolding:** Select/adapt templates (Copier/Devcontainers/Mise/uv/pnpm) or generate clean-room structure; initialize Git repo and reproducible sandbox environment. **Gate:** Clean build/lint of empty scaffold.
5. **Incremental Implementation:** Linear Coding Agent implements one task slice at a time (`Edit -> Unit Test -> Commit`) using RepoMap + AST-grep + Editor model. Every passing slice creates a Git commit/snapshot.
6. **Integration & Cross-Module Verification:** Connect frontend/backend/DB/APIs; run contract tests and Testcontainers integration suites to prevent broken module boundaries.
7. **Automated QA, Security & Debugging Loop:** Run polyglot QA pipeline (typecheck, lint, SAST, SCA, E2E, load). On failure: capture concise `stderr` excerpt → Root-Cause Analysis → targeted fix → re-verify. If loop detector triggers (≥3 repeated failures), escalate model or roll back to last green Git/sandbox snapshot.
8. **Documentation & Publishing:** Generate README, API docs, architecture diagrams, test/security reports (PDF/DOCX), and demo recordings (VHS/Playwright). **Gate:** Human approval before pushing to remote GitHub or deploying.

---

## 12. Project Scaffolding Strategy

Forcing every project into one rigid boilerplate creates bloat and broken abstractions; conversely, generating every config file from scratch via LLM wastes tokens and introduces subtle syntax/version errors `[REASONED]`. ARK should use a **Hybrid Template + Dynamic Composition** strategy:

1. **Template Engine (`Copier` over `Cookiecutter` / `Yeoman`):**
   - **Why Copier:** Supports `copier update` via Git tags, enabling ARK to propagate security/tooling updates to previously scaffolded projects `[VERIFIED]`. Cookiecutter is one-shot only; Yeoman couples the platform to Node.js `[VERIFIED]`.
   - **Modular "Fragment" Composition:** Maintain minimal, stack-specific base templates (Python/`uv`, TypeScript/`pnpm`, Rust/`cargo`, Go) and compose optional capability overlays (e.g., Docker, GitHub Actions, OpenTelemetry, Playwright) rather than monolithic mega-templates `[REASONED]`.
2. **Reproducible Environment Layer:**
   - **Default:** `Mise` (`mise.jdx.dev`) for fast polyglot runtime pinning + `uv` (Python) / `pnpm` (JS/TS) lockfiles inside the project sandbox `[VERIFIED]`.
   - **Strict Parity / Complex Native Deps:** `Devcontainers` (`devcontainer.json`) or `Nix` / `Flox` (`flake.nix` / `manifest.toml`) when byte-for-byte OS library reproducibility is required (e.g., C++/Rust/AI-ML) `[VERIFIED]`.
3. **Coding Standards Injection:** Automatically scaffold `.editorconfig`, linter configs (`ruff.toml`, `biome.json`, `.golangci.yml`), and a concise (<30 line) `AGENTS.md` defining build/test commands `[VERIFIED]`.

---

## 13. Testing and Quality Assurance Architecture

ARK must enforce **deterministic, non-LLM verification** at every stage. The QA Engine inspects project manifests (`pyproject.toml`, `package.json`, `Cargo.toml`, `go.mod`, `Dockerfile`) to auto-select and configure the appropriate toolchain:

### 13.1 Polyglot QA & Security Matrix

| Verification Layer | Python | TypeScript / JS | Rust | Go | Cross-Cutting / Infra |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Lint & Format** | `Ruff` `[VERIFIED]` | `Biome` or `ESLint` `[VERIFIED]` | `Clippy` + `rustfmt` `[VERIFIED]` | `golangci-lint` `[VERIFIED]` | `ast-grep` custom rules `[VERIFIED]` |
| **Type Checking** | `Pyright` or `Mypy` `[VERIFIED]` | `tsc --noEmit` `[VERIFIED]` | `cargo check` | `go vet` | OpenAPI / JSON Schema |
| **SAST (Security)** | `Semgrep` + `Bandit` `[VERIFIED]` | `Semgrep` `[VERIFIED]` | `Semgrep` + `cargo-audit` | `gosec` + `Semgrep` `[VERIFIED]` | `Semgrep` YAML policies `[VERIFIED]` |
| **SCA / Dep Vulns** | `OSV-Scanner` / `Trivy` `[VERIFIED]` | `OSV-Scanner` / `Trivy` `[VERIFIED]` | `Trivy` / `Grype` `[VERIFIED]` | `OSV-Scanner` (call analysis) `[VERIFIED]` | `Trivy` (IaC, containers, secrets) `[VERIFIED]` |
| **Unit Testing** | `pytest` | `Vitest` / `Jest` | `cargo test` | `go test ./...` | Coverage thresholds |
| **Integration / DB** | `Testcontainers` + `pytest` `[VERIFIED]` | `Testcontainers` `[VERIFIED]` | `testcontainers-rs` | `testcontainers-go` | `Docker Compose` ephemeral stacks |
| **E2E / UI / Mobile** | `Playwright` (Web) `[VERIFIED]` | `Playwright` (Web) `[VERIFIED]` | `Playwright` / TUI `pty` | `Playwright` | **Mobile:** `Maestro` (YAML, fast) or `Detox` (RN) / `Appium` `[VERIFIED]` |
| **DAST & Load** | `Locust` `[VERIFIED]` | `k6` `[VERIFIED]` | `k6` `[VERIFIED]` | `k6` `[VERIFIED]` | `OWASP ZAP` (spider/active) + `Nuclei` (CVE/misconfig templates) `[VERIFIED]` |

### 13.2 Independent Verification Protocol
- **Writer-Verifier Separation:** The Primary Coding Agent never marks a task "done" on its own say-so. A deterministic **Verification Runner** executes the relevant matrix above; for complex logic/security reviews, a read-only **QA Subagent** inspects diffs against requirements (`SPEC.md`) without sharing the writer's conversational bias `[REASONED]`.
- **Anti-"Fake Green" Guards:** `ast-grep` rules flag newly introduced bare `except:` / empty `catch {}` blocks, `@pytest.mark.skip` / `.skip()`, and hardcoded mock credentials before tests are even counted as passing `[REASONED]`.

---

## 14. Security and Safety Architecture (Sandboxing & Execution Isolation)

> **Critical Principle:** Standard Docker containers share the host OS kernel and are **not** a sufficient security boundary against untrusted third-party repositories or potentially malicious/buggy LLM-generated code `[VERIFIED]`.

### 14.1 Isolation Technologies Compared

| Technology | Isolation Mechanism | Kernel Boundary | Boot / Overhead | Cross-Platform Support | Security Guarantee & Limitations |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Firecracker** | Minimalist Rust VMM via Linux KVM `[VERIFIED]` | **Dedicated guest kernel** `[VERIFIED]` | ~100–200ms boot; ~5 MiB VMM RAM `[VERIFIED]` | Linux KVM only (bare-metal or nested virt) `[VERIFIED]` | **Strongest boundary**; strips legacy PCI/BIOS; requires KVM `[VERIFIED]`. |
| **Kata Containers** | OCI/K8s pods wrapped in Firecracker/Cloud Hypervisor/QEMU `[VERIFIED]` | **Dedicated guest kernel per pod** `[VERIFIED]` | Sub-second to ~1s | Linux KVM (K8s `RuntimeClass`) `[VERIFIED]` | Strong VM isolation with native OCI/K8s compatibility; heavier ops `[VERIFIED]`. |
| **Cloud Hypervisor** | Rust VMM (`rust-vmm`) on KVM or Microsoft `mshv` `[VERIFIED]` | **Dedicated guest kernel** `[VERIFIED]` | Fast; supports hotplug & SEV/TDX `[VERIFIED]` | Linux KVM & Windows Hyper-V (`mshv`) `[VERIFIED]` | Enterprise-grade VM isolation; supports confidential computing `[VERIFIED]`. |
| **gVisor (`runsc`)** | User-space Go kernel (*Sentry*) intercepting syscalls `[VERIFIED]` | **Shared host kernel** (narrow audited syscall subset) `[VERIFIED]` | Fast (~container speed); no KVM needed `[VERIFIED]` | Linux (drop-in Docker/K8s runtime) `[VERIFIED]` | Strong defense-in-depth without KVM; I/O syscall overhead & rare obscure syscall incompatibilities `[VERIFIED]`. |
| **Docker / Podman (Rootless)** | Linux namespaces, cgroups, capabilities, seccomp `[VERIFIED]` | **Shared host kernel** `[VERIFIED]` | Instant (<100ms) | Native Linux; VM-backed on macOS (`vz`/Lima) & Windows (WSL2) `[VERIFIED]` | **Weak against kernel zero-days** or misconfigured caps/mounts (`docker.sock`) `[VERIFIED]`. |
| **Bubblewrap / NsJail** | Unprivileged user/mount namespaces + `seccomp-bpf` `[VERIFIED]` | **Shared host kernel** `[VERIFIED]` | Instant (<20ms) | Linux only `[VERIFIED]` | Great for lightweight CLI/tool sandboxing; vulnerable to host kernel exploits `[VERIFIED]`. |
| **Windows Sandbox / WSL2** | Hyper-V lightweight/utility VM `[VERIFIED]` | **Hardware-isolated guest kernel** `[VERIFIED]` | Seconds (Win Sandbox) / persistent (WSL2) | Windows (Win Sandbox requires Pro/Ent) `[VERIFIED]` | Hardware boundary on Windows; disable/restrict WSL2 host-mount interop for untrusted code `[VERIFIED]`. |
| **Managed Platforms (E2B / Daytona / Modal)** | E2B: Firecracker; Modal: gVisor/VMs; Daytona: Containers/VMs `[VERIFIED]` | Dedicated guest (E2B) / User-space (Modal) `[VERIFIED]` | Sub-second snapshot resume (E2B) `[VERIFIED]` | Cloud API / Self-hosted | Fast time-to-market; external infra dependency or cloud cost `[REASONED]`. |

### 14.2 Tiered Sandbox Architecture for ARK

ARK abstracts execution behind a **`SandboxProvider`** interface with three security tiers:
- **Tier 1 (Default — Untrusted / Autonomous Code):** **Firecracker** (via E2B self-hosted/cloud or Kata Containers) on Linux servers; **WSL2 / Hyper-V** dedicated distro with disabled host-drive automount on Windows; **Apple `Virtualization.framework`** microVM (Lima/Podman Machine) on macOS `[REASONED]`.
- **Tier 2 (No-KVM Cloud / Nested VMs):** **gVisor (`runsc`)** with `--cap-drop=ALL`, non-root UID, `--read-only` rootfs, and strict `seccomp` `[VERIFIED]`.
- **Tier 3 (Trusted Local / GPU / High-I/O):** Rootless **Podman** or **Docker** with explicit user approval and strict volume scoping `[REASONED]`.

### 14.3 Cross-Cutting Sandbox Controls

1. **Filesystem Isolation & Snapshotting:**
   - Every project gets an isolated workspace volume. Never mount host `/`, `~/.ssh`, `~/.aws`, or `/var/run/docker.sock` `[VERIFIED]`.
   - **Rollback:** Pair **Git worktrees** (source-level isolation) with **OverlayFS** (ephemeral upper layer) or **ZFS/Btrfs/Firecracker CoW snapshots** (OS/package state rollback) `[VERIFIED]`.
2. **Network Egress Isolation:**
   - **Deny-by-default egress** via `iptables` / Cilium eBPF blocking RFC1918 private subnets (`10.0.0.0/8`, `192.168.0.0/16`) and cloud metadata (`169.254.169.254`) `[VERIFIED]`.
   - All HTTP/HTTPS traffic routes through a **Host Egress Proxy** enforcing domain allowlists (e.g., `pypi.org`, `registry.npmjs.org`, `github.com`) and blocking DNS tunneling `[VERIFIED]`.
3. **Secret & Credential Isolation (Zero-Env-Var Exposure):**
   - **Never** pass API keys, GitHub tokens, or DB passwords via `ENV` / `-e` into the sandbox (readable via `/proc/self/environ` or RCE) `[VERIFIED]`.
   - Use **Proxy-Based Credential Injection**: the sandbox receives a short-lived, scoped session token; the host-side egress gateway validates it, strips it, and injects the real `Authorization` header in transit `[VERIFIED]`.
4. **Resource Quotas & Lifecycle:** Enforce CPU cores, RAM limits, disk quotas, PIDs limit (`--pids-limit`), and wall-clock execution timeouts; auto-reap orphaned sandboxes on session end.
5. **Human Approval Gates & Audit Logs:** Require explicit user confirmation for: network allowlist additions, host filesystem exports, `git push` / deployments, destructive DB migrations, and budget overrides. Log every command and exit code to the immutable `EventStream`.

### 14.4 Category-Specific Sandbox Profiles

| App Category | Recommended Sandbox Profile | Key Configuration Details |
| :--- | :--- | :--- |
| **CLI / TUI / Libraries** | MicroVM (Firecracker/E2B) or gVisor | Minimal rootfs, no network after dependency install (`--network=none`). |
| **Web & APIs** | MicroVM / Container + Playwright Sidecar | Isolated bridge network; Playwright runs in `mcr.microsoft.com/playwright` with adequate `/dev/shm` `[VERIFIED]`. |
| **Desktop / GUI** | Container/VM + **Xvfb + x11vnc + noVNC** | Headless virtual X11/Wayland display streamed over WebSocket for visual verification `[VERIFIED]`. |
| **AI / ML & Deep Learning** | GPU-enabled VM/Container (**NVIDIA Container Toolkit**) or Modal | `--gpus` device reservation; read-only model weight cache mount; strict egress `[VERIFIED]`. |
| **Databases / Distributed** | **Docker Compose / Testcontainers** inside VM | Ephemeral isolated virtual network; tmpfs for fast DB tests; auto-teardown `[VERIFIED]`. |
| **Cybersecurity Tools** | **Dedicated MicroVM (Firecracker/Kata)** | **Air-gapped (`--network=none`)** or isolated target-only virtual lab; never run on host `[REASONED]`. |

---

## 15. Memory and Context Management (Token Optimization & Context Engineering)

> **Core Objective:** *Maximum verified engineering quality with minimum unnecessary token consumption, execution time, and financial cost.*

### 15.1 Context Window Management & Repository Indexing
- **Structural RepoMap (Tree-sitter + Personalized PageRank):** Inspired by Aider, parse source files into CSTs, extract symbol definitions/references (cached in SQLite by `mtime`), rank via Personalized PageRank biased toward active files, and binary-search pack signatures into a fixed **~1,000-token** budget `[VERIFIED]`. Keeps macro-awareness constant even on 250K+ token repos `[VERIFIED]`.
- **Exact & Structural Search over Blind Vector RAG:** Use `ripgrep` (deterministic exact matches; zero-result is trustworthy) + `ast-grep` (Tree-sitter AST shape matching, cutting navigation noise by **60%–90%** vs. raw grep + full-file reads) `[VERIFIED]`. Reserve vector search only for conceptual queries in massive unfamiliar codebases `[REASONED]`.
- **Tool Output Offloading:** Addressing the **100:1 input-to-output ratio** `[SOURCED]`, write verbose logs, stack traces, and large JSON payloads to workspace files (`workspace/.ark/outputs/cmd_42.log`), returning only a concise 15–30 line error excerpt + file pointer to the LLM `[VERIFIED]`.
- **Rule-Guided Compaction & Transfer Packets:** Instead of lossy auto-summarization, use ephemeral task-scoped sessions. When a task completes or context exceeds ~60–70% capacity, emit a structured **Transfer Packet** (objective, modified files, architectural invariants, failing tests, next step) into a fresh context `[VERIFIED]`.
- **Persistent Project Memory:** Use a **Git-native dependency task graph** (Beads-style JSONL) for backlog/state across sessions `[VERIFIED]`, paired with concise (<30 lines) `AGENTS.md` invariants (avoiding bloated auto-generated repo summaries, which research shows can increase costs by 20%+ and hurt accuracy) `[VERIFIED]`.

### 15.2 Intelligent Skill & Tool Loading
- **3-Stage `SKILL.md` Progressive Disclosure:** Load only `name` + `description` (~50–100 tokens/skill) at startup; inject full `SKILL.md` (<5,000 tokens) on match; execute `scripts/` in sandbox so only `stdout` enters context `[VERIFIED]`.
- **Deferred MCP Tool Discovery:** Never load all MCP `tools/list` schemas upfront. Keep a static ~10–20 core tool prefix and expose a **Tool Search Tool** (BM25/regex) to dynamically load 3–5 schemas on demand—reducing tool-definition tokens by **>85%** and preserving KV-cache prefixes `[VERIFIED]`.

### 15.3 Model Selection, Routing & Caching
- **Prompt Caching (Highest-ROI Optimization):** Structure every prompt in strict immutable order: `[Static System Prompt -> Core Tools -> RepoMap/Invariants -> Conversation History]`. Never inject timestamps or random IDs at the prefix `[VERIFIED]`. Yields **90%–97.5% cache-read discounts** on Anthropic, **50%–90%** on OpenAI, and **90%–95%** on Gemini `[VERIFIED]`.
- **Dual-Model Architect/Editor & Complexity Routing:**
  - **Tier 1 (Frontier Reasoning / Architect):** Complex architecture, root-cause debugging, security review (e.g., Claude Opus/Sonnet, GPT/o-series, Gemini Pro, DeepSeek-R1).
  - **Tier 2 (Fast Editor / Executor):** Diff application, boilerplate, test generation, formatting (e.g., Claude Haiku/Sonnet, Gemini Flash, Qwen2.5-Coder-32B). Aider's Architect/Editor split achieves SOTA accuracy at up to **14x lower cost** `[VERIFIED]`.
  - **Router:** LiteLLM Proxy + confidence/complexity rules (inspired by RouteLLM's >85% cost reduction at 95% quality retention) with automatic escalation on failure `[VERIFIED]`.
- **Semantic Caching Caveat:** **Do not** use embedding-based semantic caching for code generation—near-identical prompts (*"sort users"* vs *"sort admins"*) produce subtle logic bugs `[VERIFIED]`. Use **exact-match** deterministic caching for AST parses, test results, and static analysis only `[REASONED]`.

### 15.4 Token/Cost Telemetry, Budgets & Loop Prevention
- **Telemetry Stack:** Route all LLM calls through **LiteLLM Proxy** emitting **OpenTelemetry GenAI** semantic conventions into **Langfuse** (self-hosted or cloud), tracking input, output, cached, and reasoning tokens per project, phase, agent, task, and retry `[VERIFIED]`.
- **Multi-Level Budgets:** Configure soft warnings and hard caps at **Project**, **Phase**, **Agent**, and **Task** levels, requiring human approval to exceed limits.
- **Programmatic Loop Circuit Breakers:** Hash `(tool_name, normalized_args)` over a sliding window; if an identical or 2-step oscillating failure repeats ≥3 times: (1) inject strategy-pivot prompt, (2) escalate to Architect model, (3) halt & roll back to last green snapshot `[VERIFIED]`.

### 15.5 Practical Evaluation of Token Optimization Techniques

| Technique | Est. Token / Cost Savings | Impl. Complexity | Quality Impact | Reliability & Limitations |
| :--- | :--- | :--- | :--- | :--- |
| **Prompt Caching (Prefix Stability)** | **50%–95%** on repeated input tokens `[VERIFIED]` | Low | Neutral / Positive (faster TTFT) | High; any prefix mutation silently busts cache `[VERIFIED]`. |
| **Deferred Tool / Skill Loading** | **>85%** tool-schema tokens `[VERIFIED]` | Medium | **Positive** (fixes >30-tool selection degradation) `[VERIFIED]` | High; requires good skill/tool descriptions for search `[VERIFIED]`. |
| **Tree-sitter RepoMap** | **80%–95%** vs. stuffing raw files `[ESTIMATED]` | Medium | **Positive** (keeps global spine in ~1K tokens) `[VERIFIED]` | High; omits function bodies, requires targeted file reads `[VERIFIED]`. |
| **Architect / Editor Model Split** | **5x–14x** cost reduction vs. solo frontier `[VERIFIED]` | Low-Medium | Neutral / Positive (fixes reasoning diff errors) `[VERIFIED]` | High; slight latency overhead per split call `[VERIFIED]`. |
| **Tool Output Offloading + `stderr` Slicing** | **40%–80%** on debug loops `[ESTIMATED]` | Low | **Positive** (prevents context rot) `[VERIFIED]` | High; agent may need follow-up read if excerpt misses root cause `[VERIFIED]`. |
| **Deterministic Scripts over LLM** | **100%** on lint/format/scaffold/test `[REASONED]` | Low | **Strictly Positive** (zero hallucination) `[VERIFIED]` | Highest; must be maintained per language `[REASONED]`. |
| **Semantic Caching for Code** | Variable | Medium | **Negative** (silent logic bugs on subtle prompt diffs) `[VERIFIED]` | Low for coding; **Reject** for codegen `[REASONED]`. |

---

## 16. Documentation and Publishing Pipeline

ARK treats documentation and release artifacts as deterministic build outputs generated from verified project state:

- **Architecture Diagrams:** Generate **Mermaid** (`mermaid.js.org`, native GitHub rendering) and **D2** (`d2lang.com`, clean auto-layout) or **Structurizr C4** (`structurizr.com`) models directly from `ARCHITECTURE.md` and AST dependency graphs `[VERIFIED]`.
- **API & Technical Docs:** Auto-export OpenAPI/Swagger specs from code annotations; compile user guides and ADRs into structured Markdown.
- **Professional PDF & Word Reports:** Use **Typst** (`typst.app`) or **WeasyPrint** (`weasyprint.org`) for styled PDF test/security/architecture reports, **Pandoc** (`pandoc.org`) for cross-format conversion, and **`python-docx`** for `.docx` deliverables `[VERIFIED]`.
- **Automated Demo Videos:**
  - *CLI/TUI Apps:* Script deterministic `.tape` files with **VHS** (`charmbracelet/vhs`) or **asciinema** + **FFmpeg** to render crisp GIF/MP4 walkthroughs `[VERIFIED]`.
  - *Web Apps:* Capture E2E user journeys via **Playwright** `recordVideo` (`.webm`) and transcode/trim with **FFmpeg** `[VERIFIED]`.
- **GitHub Publishing:** Stage clean commits (squashing intermediate agent checkpoints), generate release notes, and require explicit **Human Approval** before `git push` or package registry publication.

---

## 17. Hardware and Infrastructure Requirements

### 17.1 Local vs. Cloud Model Execution & VRAM Sizing

| Deployment Tier | Target Models | Minimum Hardware | Capabilities & Trade-offs |
| :--- | :--- | :--- | :--- |
| **Cloud-API Only (Recommended Start)** | Claude Sonnet/Opus, GPT/o-series, Gemini Pro/Flash, DeepSeek API | 8–16 GB RAM laptop/VM (runs ARK control plane + Docker/WSL2/Firecracker) | **Zero GPU cost**, frontier reasoning, pay-per-token; requires internet & API budget `[REASONED]`. |
| **Local Workstation (24 GB VRAM)** | `Qwen2.5-Coder-32B` (`Q4_K_M` ~21–24 GB at 8K ctx) or `DeepSeek-R1-Distill-Qwen-32B` (`Q4_K_M`) `[VERIFIED]` | 1x RTX 3090/4090 (24 GB VRAM) or 36–64 GB Apple Silicon; 32+ GB RAM | **Offline-capable** fast Editor/linting/private code; struggles with 128K context KV cache (~59 GB) and frontier architecture `[VERIFIED]`. |
| **Local Pro / Team Server (48–96+ GB)** | `Qwen3-Coder-30B-A3B` (FP8 ~32–35 GB) or `Qwen2.5-Coder-32B` (FP8 ~35 GB + large ctx) `[VERIFIED]` | 2x RTX 3090/4090, or 64–128 GB Mac Studio, or L40S/A100 (80 GB) | Supports **vLLM / SGLang** (`RadixAttention` prefix caching) for concurrent multi-turn agents `[VERIFIED]`. |
| **Enterprise Self-Hosted Frontier** | `DeepSeek-V3/R1` (671B MoE, FP8 ~700+ GB) or `Qwen3-Coder-480B-A35B` (FP8 ~480–520 GB) `[VERIFIED]` | 8x H100/H200 (80 GB) or 512 GB Mac Studio (`Q4_K_M` ~405–430 GB) `[VERIFIED]` | Full data sovereignty at frontier quality; high CapEx/ops complexity `[REASONED]`. |

### 17.2 API Cost Economics (Illustrative Reference)
Current cloud API pricing (e.g., Anthropic Claude Sonnet 5.5 at ~\$2/MTok input, \$10/MTok output, **\$0.10/MTok cache read**; Haiku 5.5 at ~\$0.10/MTok input, \$0.01/MTok cache read; Opus 5.5 at ~\$4/MTok input, \$20/MTok output, \$0.20/MTok cache read `[SOURCED]`) demonstrates why **Prompt Caching + Architect/Editor Routing** is decisive: a 50-turn coding session with 80% cache hits and Haiku/Flash for edits costs an order of magnitude less than uncached frontier-only loops `[ESTIMATED]`.

### 17.3 Offline Capabilities
ARK can operate **air-gapped/offline** by pointing LiteLLM to local `SGLang`/`vLLM`/`llama.cpp` + local `SKILL.md` packs + local `Podman`/`Firecracker` images + pre-cached `uv`/`pnpm`/Cargo mirrors, trading frontier architectural accuracy for complete privacy `[REASONED]`.

---

## 18. Technology Stack Recommendations

| Layer | Recommended Tech | Why Appropriate | Alternatives | Complexity & Failure Modes |
| :--- | :--- | :--- | :--- | :--- |
| **Core Platform Language** | **Python 3.12+** (orchestrator) + **TypeScript** (optional Web UI) | Richest AI/AST/sandbox/document ecosystem (`Pydantic`, `Tree-sitter`, `LiteLLM`, `Playwright`, `python-docx`) `[REASONED]` | Pure TypeScript (Mastra) or Go (perf, weaker AI libs) | Low-Med; enforce strict `Pyright` + `Pydantic` boundaries to avoid dynamic typing bugs `[REASONED]`. |
| **Orchestration & State** | **Custom Cyclic State Machine** (or **LangGraph**) + **SQLite** (local) / **Postgres** (server) | Full control over `EventStream`, compaction, and token budgets without framework lock-in `[REASONED]` | Temporal (heavy infra for local dev), CrewAI (too rigid/noisy) | Medium; requires clean state-transition tests `[REASONED]`. |
| **Model Gateway & Telemetry** | **LiteLLM Proxy** + **OpenTelemetry** + **Langfuse** | 100+ cloud/local providers, unified budget caps, native OTel tracing `[VERIFIED]` | Direct SDK calls (high lock-in), OpenRouter (cloud-only) | Low; proxy adds negligible latency vs. LLM TTFT `[REASONED]`. |
| **Code Intelligence** | **Tree-sitter** (RepoMap) + **`ripgrep`** + **`ast-grep`** | Zero-index accuracy, ~1K-token maps, 60–90% less navigation noise `[VERIFIED]` | Vector DB RAG (index drift, noisy top-k) `[VERIFIED]` | Medium; requires Tree-sitter `.scm` queries per language `[VERIFIED]`. |
| **Sandboxing** | **E2B / Firecracker** (Linux) + **gVisor** (fallback) + **WSL2/Podman** (Win/Mac) | Hardware VM boundary for untrusted code + cross-platform dev support `[VERIFIED]` | Raw Docker (weak kernel boundary) `[VERIFIED]` | High (custom Firecracker) / Low (E2B or Docker+gVisor); egress proxy is essential `[VERIFIED]`. |
| **Scaffolding & QA** | **Copier** + **Mise** + **Semgrep/Trivy/Ruff/Biome/Playwright** | Updatable templates + deterministic polyglot verification `[VERIFIED]` | Cookiecutter (no updates), LLM-only review (unreliable) | Low-Medium; keep QA runners modular per language `[REASONED]`. |

---

## 19. Development Roadmap and Phase Breakdown

| Phase | Milestone | Core Deliverables | Exit Criteria |
| :--- | :--- | :--- | :--- |
| **Phase 1: Core Kernel & Safety** | Deterministic Loop + Sandbox | `EventStream` (SQLite), Phase State Machine, `SandboxProvider` (Podman/WSL2 + Egress Proxy), Secret Injector, Git checkpoints | Can safely execute untrusted code, block host/metadata access, and roll back failed edits `[REASONED]`. |
| **Phase 2: Context & Token Engine** | Cheap, Accurate Coding | Tree-sitter RepoMap, `ripgrep`/`ast-grep` tools, Tool Output Offloading, LiteLLM + Prompt Caching, Loop Circuit Breakers | >80% cache hit rate on multi-turn runs; zero runaway retry loops `[REASONED]`. |
| **Phase 3: Skills, Routing & QA** | Polyglot Quality Gates | `SKILL.md` 3-stage loader, Deferred MCP Tool Search, Architect/Editor routing, Auto-QA matrix (Lint/Type/SAST/SCA/Test) | End-to-end build + test + SAST verification on Python, TS, Go, and Rust targets `[REASONED]`. |
| **Phase 4: Subagents & Categories** | Broad App Support | Read-only Research & QA Verifier subagents, Copier scaffolding, GUI (Xvfb/noVNC), Playwright E2E, Testcontainers DBs | Successfully builds & verifies full-stack Web, CLI, and API projects autonomously `[REASONED]`. |
| **Phase 5: Publishing & Scale** | Production Deliverables | Typst/Pandoc/DOCX reports, Mermaid/D2 diagrams, VHS/Playwright demo videos, Firecracker/Kata cloud scaling, Langfuse dashboards | Generates complete GitHub-ready repo + PDF/DOCX report + demo video with full cost telemetry `[REASONED]`. |

---

## 20. Risks, Limitations, Contradictions & Mitigation Strategies

### 20.1 Contradictions & Open Research Gaps
- **Multi-Agent vs. Single-Threaded Contradiction:** Role-playing multi-agent frameworks (MetaGPT, CrewAI) promote org-chart delegation, whereas Cognition's engineering findings show parallel code-writing agents cause destructive context fragmentation `[VERIFIED]`. *ARK Resolution:* Parallelize **reads/verification**, serialize **writes/integration**.
- **Memory Benchmark Disputes:** Mem0 and Zep/Graphiti publish conflicting benchmark claims on LOCOMO/LongMemEval `[SOURCED]`. *ARK Resolution:* Do not bet core correctness on complex graph-RAG memory in v1; use deterministic Git-native task graphs (Beads) + RepoMap + explicit Transfer Packets `[REASONED]`.
- **Source-Set Bias (Mandatory Gap Disclosure):** Available evidence heavily skews toward English-language developer blogs, US frontier AI labs (Anthropic, OpenAI, Cognition), and Python/TypeScript web/CLI workloads; empirical benchmarks for autonomous **GUI desktop, embedded/firmware, and native mobile** generation remain sparse `[REASONED]`.

### 20.2 Key Technical Risks & Mitigations

| Risk | Impact | Mitigation Strategy |
| :--- | :--- | :--- |
| **Sandbox Escape / Secret Exfiltration** | Host compromise, leaked API keys | MicroVM/gVisor default + deny-by-default egress + host-side proxy secret injection `[VERIFIED]`. |
| **Runaway Token / API Cost Loops** | Financial drain, rate-limit exhaustion | Call-hashing loop breakers, strict per-task/phase budgets, HITL overrun gates `[VERIFIED]`. |
| **"Silent Fake Success" (Mocked Tests)** | Broken production deliverables | Separate Writer & Verifier, `ast-grep` anti-mock/skip checks, real Testcontainers/Playwright E2E `[REASONED]`. |
| **Context Degradation on Large Repos** | Architecture drift, regressions | Ephemeral sessions + Transfer Packets + ~1K RepoMap + hard ADR/OpenAPI contracts `[VERIFIED]`. |
| **Over-Engineering ARK Itself** | Delayed delivery, brittle codebase | Build Phase 1–2 as a lean single-node Python kernel before adding K8s/Temporal `[REASONED]`. |

---

## 21. Feasibility Assessment

| Capability | Feasibility Tier | Assessment |
| :--- | :--- | :--- |
| **CLI, API, Backend, Web Apps, Data Pipelines** | **Highly Achievable Now** | Mature scaffolding, Tree-sitter, Playwright, Testcontainers, and deterministic QA gates make end-to-end autonomy reliable for well-scoped specs `[VERIFIED]`. |
| **Token Optimization (Caching, RepoMap, Deferred Tools)** | **Highly Achievable Now** | Proven mechanisms with documented 50%–95% savings and clear engineering implementations `[VERIFIED]`. |
| **MicroVM / gVisor Sandboxing + Proxy Secrets** | **Highly Achievable Now** | Firecracker, E2B, gVisor, WSL2, and egress proxies are production-proven primitives `[VERIFIED]`. |
| **Automated Docs, Diagrams, PDF/DOCX & CLI/Web Demos** | **Highly Achievable Now** | Mermaid, D2, Typst, Pandoc, `python-docx`, VHS, and Playwright video capture are deterministic CLI pipelines `[VERIFIED]`. |
| **Desktop GUI & Native Mobile (iOS/Android) End-to-End** | **Partially Achievable / Moderate Friction** | Xvfb/noVNC and Maestro help, but iOS signing/simulators (macOS-only) and complex native GUI visual assertions remain brittle `[VERIFIED]`. |
| **Fully Unattended Large Distributed Systems (>100K LOC)** | **Experimental / Human-Supervised** | Frontier models still suffer macro-architecture drift without human spec/ADR checkpoints `[VERIFIED]`. |

---

## 22. References and Source Links

### Agent Platforms & Open-Source Repositories
- OpenHands (formerly OpenDevin): https://github.com/All-Hands-AI/OpenHands · https://openhands.dev
- SWE-agent: https://github.com/SWE-agent/SWE-agent
- Aider (RepoMap & Architect/Editor): https://github.com/Aider-AI/aider · https://aider.chat/docs/more/repomap.html · https://aider.chat/docs/more/architect.html
- Cline & Roo Code: https://github.com/cline/cline · https://github.com/RooCodeInc/Roo-Code
- Claude Code & Codex CLI: https://github.com/anthropics/claude-code · https://github.com/openai/codex
- Block Goose & Plandex: https://github.com/block/goose · https://github.com/plandex-ai/plandex
- MetaGPT & ChatDev: https://github.com/FoundationAgents/MetaGPT · https://github.com/OpenBMB/ChatDev
- Bolt.new: https://github.com/stackblitz/bolt.new

### Orchestration, Skills & Context Engineering
- Anthropic — *Building Effective Agents*: https://www.anthropic.com/engineering/building-effective-agents
- Anthropic — *Effective Context Engineering for AI Agents*: https://anthropic.com/engineering/effective-context-engineering-for-ai-agents
- Anthropic — *Introducing Advanced Tool Use*: https://anthropic.com/engineering/introducing-advanced-tool-use
- Cognition — *Don't Build Multi-Agents*: https://cognition.ai/blog/dont-build-multi-agents
- Manus — *Context Engineering for AI Agents*: https://manus.im/blog/Context-Engineering-for-AI-Agents
- Agent Skills Specification (`SKILL.md`): https://agentskills.io · https://github.com/anthropics/skills
- Frameworks: https://github.com/langchain-ai/langgraph · https://github.com/pydantic/pydantic-ai · https://github.com/mastra-ai/mastra · https://github.com/openai/openai-agents-python · https://github.com/ag2ai/ag2 · https://temporal.io
- Memory & Code Search: https://github.com/steveyegge/beads · https://github.com/mem0ai/mem0 · https://github.com/getzep/graphiti · https://github.com/letta-ai/letta · https://github.com/BurntSushi/ripgrep · https://github.com/ast-grep/ast-grep · https://tree-sitter.github.io/tree-sitter/

### Routing, Inference & Observability
- LiteLLM & RouteLLM: https://github.com/BerriAI/litellm · https://github.com/lm-sys/RouteLLM
- Observability: https://github.com/langfuse/langfuse · https://opentelemetry.io/docs/specs/semconv/gen-ai · https://github.com/Helicone/helicone
- Coding Models: https://github.com/QwenLM/Qwen3-Coder · https://huggingface.co/Qwen/Qwen3-Coder-30B-A3B-Instruct · https://huggingface.co/Qwen/Qwen3-Coder-480B-A35B-Instruct

### Sandboxing, Security, QA, Scaffolding & Publishing
- Sandboxes: https://firecracker-microvm.github.io · https://katacontainers.io · https://www.cloudhypervisor.org · https://gvisor.dev · https://podman.io · https://github.com/containers/bubblewrap · https://github.com/google/nsjail · https://learn.microsoft.com/en-us/windows/wsl/ · https://e2b.dev · https://www.daytona.io · https://modal.com · https://dagger.io · https://github.com/kubernetes-sigs/agent-sandbox · https://cilium.io
- QA & Security: https://semgrep.dev · https://docs.astral.sh/ruff · https://biomejs.dev · https://mypy-lang.org/ · https://microsoft.github.io/pyright/ · https://golangci-lint.run/ · https://trivy.dev · https://github.com/anchore/grype · https://google.github.io/osv-scanner · https://testcontainers.com · https://playwright.dev · https://k6.io · https://locust.io · https://www.zaproxy.org
- Scaffolding & Docs/Demos: https://copier.readthedocs.io · https://containers.dev · https://mise.jdx.dev · https://docs.astral.sh/uv · https://pnpm.io · https://mermaid.js.org · https://d2lang.com · https://structurizr.com · https://pandoc.org · https://typst.app · https://weasyprint.org · https://python-docx.readthedocs.io · https://github.com/charmbracelet/vhs · https://asciinema.org · https://ffmpeg.org
