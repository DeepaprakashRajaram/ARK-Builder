# ARK — Architecture

**Date:** 2026-12-17 · **Status:** Draft for human review
**Implements:** [PRD.md](PRD.md) · **Why:** [decision records](docs/decisions/README.md) · **When:** [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md)

## 1. Overview

ARK is one Python process on the user's machine, used through a local dashboard in the browser. It owns all state, limits and decisions. Models run through the Claude Agent SDK on the user's own Claude plan: a lead model directs, and a lighter worker model does routine coding. A model proposes actions, a disposable sandbox carries them out, and only checks run in a *second*, clean sandbox can mark work as done.

Five rules shape everything else:

1. **The host decides and the sandbox executes.** No generated code runs on the host, and no credential enters the sandbox.
2. **One writer.** Exactly one model session changes project code at any time.
3. **Evidence over claims.** Only a check result from a clean sandbox completes a task.
4. **No charge, and no session without allowance.** ARK uses only the user's plan. It starts a model session only if the limits leave room, and gives it a hard cap.
5. **Git is the truth for code, and SQLite is the truth for progress.** A defined procedure reconciles the two after a crash.

Terms: a **project** is a directory with its own history and settings. A **run** is one brief going through the lifecycle. A **task** is one planned slice. An **attempt** is one try at a task. A **model session** is one continuous conversation with one model.

## 2. System context

```mermaid
flowchart LR
    U["👤 Developer"]
    subgraph host["Windows 11 laptop"]
        BR["🖥️ Dashboard in browser"]
        ARK["⚙️ ARK process"]
        DB[("💾 SQLite state")]
        REPO[("📁 Git repository<br/>per project")]
        SBX["📦 Disposable sandbox"]
    end
    API["☁️ Claude<br/>on the user's plan"]
    HLP["☁️ Free helper<br/>optional, off by default"]
    REG["🌐 Package registries"]

    U <--> BR
    BR -->|"briefs, approvals"| ARK
    ARK -->|"live status, evidence"| BR
    ARK --> DB
    ARK -->|"commits"| REPO
    ARK -->|"files, commands"| SBX
    SBX -->|"output, changed files"| ARK
    ARK -->|"prompts, through Agent SDK"| API
    ARK -.->|"text only"| HLP
    SBX -.->|"install phase only"| REG

    classDef trusted fill:#90EE90,stroke:#333,stroke-width:2px,color:#003300
    classDef untrusted fill:#FFB6C1,stroke:#DC143C,stroke-width:2px,color:#330000
    classDef external fill:#87CEEB,stroke:#333,stroke-width:2px,color:#00008B
    class ARK,DB,REPO,BR trusted
    class SBX untrusted
    class API,REG,U,HLP external
```

## 3. Modules

```mermaid
flowchart TD
    WEB["web<br/>dashboard pages, live updates"]
    CLI["cli<br/>start, health check, wiring"]
    APP["app<br/>projects, run orchestrator, queue, roles, limits"]
    AGENT["agent<br/>model sessions, ARK tools, skills"]
    VERIFY["verify<br/>checks, parsers, integrity rules"]
    DOMAIN["domain<br/>types, state machine, policies, ports"]
    ADP["adapters<br/>sandbox, models, store, git"]
    PACKS["packs<br/>per-language data files"]

    CLI -->|"starts"| WEB
    WEB --> APP
    CLI -->|"constructs"| ADP
    APP --> AGENT
    APP --> VERIFY
    APP --> DOMAIN
    AGENT --> DOMAIN
    VERIFY --> DOMAIN
    ADP -->|"implements ports"| DOMAIN
    APP -.->|"reads data"| PACKS
    VERIFY -.->|"reads data"| PACKS

    classDef core fill:#90EE90,stroke:#333,stroke-width:2px,color:#003300
    classDef edge fill:#87CEEB,stroke:#333,stroke-width:2px,color:#00008B
    classDef data fill:#E6E6FA,stroke:#333,stroke-width:2px,color:#00008B
    class DOMAIN,APP,AGENT,VERIFY core
    class CLI,WEB,ADP edge
    class PACKS data
```

| Module | Responsible for | Must not |
| :--- | :--- | :--- |
| `domain` | Types, state transition tables, role and limit rules, path and package policies, port definitions. Pure functions. | Do I/O, or import any other ARK module |
| `app` | Projects and the queue, moving a run through its states, scheduling tasks, asking for approvals, checkpoints, recovery, choosing the role for each attempt, plan limits | Know which sandbox, model vendor or database is in use |
| `agent` | Preparing and supervising one model session: prompt, skills, ARK's tools, trimming output, detecting loops, stopping the session | Decide that a task is done, approve anything, touch the host filesystem |
| `verify` | Running a pack's checks in a clean sandbox, parsing results, integrity rules, the per-criterion verdict | Call a model, modify project files |
| `adapters` | One implementation per port: `sbx` sandbox, Claude Agent SDK, free helper, SQLite store, Git repository | Contain policy or depend on each other |
| `web` | Dashboard pages, live updates, turning clicks into `app` commands, browser security | Contain business rules, read the database or sandbox directly |
| `cli` | Starting ARK, health check, clean-up, constructing the object graph | Contain business rules |
| `packs` | Per-language data: image, commands, templates, lint rules, prompt guidance | Contain Python code |

An import check enforces these boundaries in continuous checks ([ADR-001](docs/decisions/ADR-001-modular-monolith.md)). Adapters are constructed in exactly one place, `cli/bootstrap.py`.

## 4. Communication contracts

Modules communicate by ordinary typed function calls in one process. The only network interface is the dashboard's own web server, which listens on `127.0.0.1` and is a thin layer over `app`. There is no RPC, message bus or public API. The shapes below are the contract; exact names may change in implementation.

### 4.1 Ports

```python
class SandboxProvider(Protocol):
    def self_test(self) -> HealthReport: ...            # proves isolation is in force, not just installed
    def create(self, spec: SandboxSpec) -> Sandbox: ... # image digest, CPU, memory, disk, label
    def reap(self, run_id: RunId) -> list[str]: ...     # remove leftovers from earlier crashes

class Sandbox(Protocol):
    def put(self, archive: TarStream) -> None: ...
    def exec(self, cmd: Command) -> ExecResult: ...     # argv, cwd, timeout, output cap
    def get(self, include: Patterns, limits: ExportLimits) -> TarStream: ...  # untrusted bytes
    def set_network(self, policy: NetworkPolicy) -> None: ...  # OFFLINE or an explicit domain list
    def destroy(self) -> None: ...

class AgentRunner(Protocol):
    def self_test(self) -> HealthReport: ...      # signed in, no paid credential, no built-in tools
    def run(self, spec: SessionSpec, on_event: Listener) -> SessionResult: ...
        # spec: model, prompt, ARK tools only, turn cap, point cap
        # result: finished | capped | plan_limit(resets_at) | refused | provider_error, plus usage
    def stop(self) -> None: ...

class TextHelper(Protocol):
    def complete(self, job: TextJob) -> str | Unavailable: ...  # no tools, text in and text out

class Store(Protocol):
    def add_project(self, project: ProjectId, name: str, path: str) -> None: ...
    def add_run(self, run: RunId, project: ProjectId, status: RunStatus,
                tasks: Mapping[TaskId, TaskStatus], events: Sequence[Event]) -> StateVersion: ...
    def append(self, events: Sequence[Event], change: StateChange) -> StateVersion: ...
        # one transaction; refuses a change made against an older version (StaleState);
        # redacts every text value before writing (SEC-11)
    def load_run(self, run_id: RunId) -> RunRecord: ...

class ProjectRepo(Protocol):
    def tip(self) -> CommitId: ...
    def worktree_commit(self) -> CommitId | None: ...
    def stage_candidate(self, files: ValidatedTree, attempt: AttemptId) -> CommitId: ...
    def accept(self, candidate: CommitId, expected_tip: CommitId) -> None: ...  # compare-and-swap
    def rollback(self, to: CommitId) -> RefName: ...    # returns the ref keeping the old tip
    def archive(self, commit: CommitId) -> TarStream: ...
    def inspect(self, known_tip: CommitId | None = None) -> RepoInspection: ...
    def keep(self, author_name: str, author_email: str) -> CommitId: ...
    def set_aside(self, last_accepted: CommitId) -> RefName: ...
    def finish_worktree_sync(self) -> None: ...

class SkillLibrary(Protocol):
    def available(self, project: ProjectId, stage: Stage) -> Sequence[SkillSummary]: ...
    def load(self, skill: SkillRef) -> SkillBody: ...   # raises if the content hash has changed
```

`app` offers the dashboard two kinds of call. **Commands** change something (`StartRun`, `Pause`, `Decide`, `RollBack`) and carry the state version the user was looking at, so a stale click is refused. **Queries** return read-only views. An approval is a stored request that `Decide` answers later, so a run waiting for the user occupies no thread, sandbox or working slot.

### 4.2 Rules every contract follows

- **Results are not exceptions.** A failing test is an `ExecResult` with a non-zero code. Exceptions mean infrastructure failed. This is what makes FR-35 possible.
- **`ExecResult` separates three outcomes:** `exited(code)`, `limit_hit(time, memory, output)` and `infrastructure_error`. `sbx exec` returns 125 for its own errors, but a program may also exit 125, so the adapter wraps commands to tell the two apart.
- **Untrusted data has its own type.** Output of `Sandbox.get` cannot be passed to `stage_candidate`. Only the export validator produces a `ValidatedTree`.
- **Every port has one shared contract test suite,** run against both the fake and the real adapter.
- **Data crossing a process boundary is validated** with Pydantic. Inside the process, plain typed dataclasses are used.

### 4.3 Who calls whom

| From | To | Passes | Gets back |
| :--- | :--- | :--- | :--- |
| `web` | `app` | Command with state version, or query | Accepted, refused with a reason, or a view |
| `app` | `web` | Event notifications, sent on to the browser as a one-way stream | Nothing |
| `app` | `agent` | `TaskBrief`: role, goal, criteria, the lead's instructions, frozen repository snapshot, caps | `AttemptResult`: status, summary, usage. Never "done". |
| `app` | `verify` | Candidate commit, pack, criteria, protected file hashes | `Verdict`: per-check and per-criterion results with evidence |
| `agent` | `SandboxProvider` | Tool actions | Trimmed observations |
| `agent` | `AgentRunner` | Session specification; ARK's tools as in-process functions | Events while running, then a result |

## 5. Run lifecycle

```mermaid
stateDiagram-v2
    [*] --> Intake
    Intake --> Declined: unsupported type
    Intake --> Research
    Research --> Spec: continue
    Research --> Declined: user stops, not feasible or already exists
    Spec --> Design
    Design --> DirectionGate
    DirectionGate --> Spec: changes requested
    DirectionGate --> Planning: spec and architecture approved
    Planning --> PlanGate
    PlanGate --> Planning: changes requested
    PlanGate --> Scaffold: approved
    Scaffold --> Build: empty project passes its checks
    Build --> Build: next task
    Build --> DirectionGate: spec or design changed
    Build --> PlanGate: plan or packages changed
    Build --> Acceptance: all tasks done or skipped
    Acceptance --> Build: integration repair, at most 2
    Acceptance --> Handover
    Handover --> Completed: every task done
    Handover --> Incomplete: any blocked or skipped
    Declined --> [*]
    Completed --> [*]
    Incomplete --> [*]
```

- **Paused** and **Cancelled** can be entered from any non-final state and are left out for clarity. Paused stores the state to return to and the reason: user, usage limit, plan limit, blocked task, disputed test, provider or infrastructure. Only a plan-limit pause ends by itself, at the reset time.
- Transitions live in one table in `domain`. Any transition not in the table raises an error. The table is tested exhaustively.
- "Debug" is not a state. Repair is a loop inside Build.

- The two gate states wait for the user and hold no resources.

### 5.1 Task loop

```mermaid
flowchart TD
    A(["Task selected"]) --> B["📝 Test-writing session<br/>writes acceptance tests"]
    B --> C{"Tests load, and fail<br/>against current code?"}
    C -->|"no, one retry"| B
    C -->|yes| D["🔒 Record test hashes"]
    D --> R{"Marked routine?"}
    R -->|yes| E["⚙️ Worker session<br/>works in build sandbox"]
    R -->|hard| L["🧠 Lead session<br/>works in build sandbox"]
    E --> F["Export and validate files"]
    L --> F
    F --> G["🔍 Verify in a clean sandbox"]
    G -->|pass| H(["✅ Commit accepted"])
    G -->|fail| I{"Attempts used?"}
    I -->|"1, routine"| J["🧠 Lead reads failure,<br/>rewrites instructions"]
    J --> E
    I -->|"2, or 1 on a hard task"| L
    I -->|3| K(["⛔ Blocked, run pauses"])

    classDef step fill:#87CEEB,stroke:#333,stroke-width:2px,color:#00008B
    classDef ok fill:#90EE90,stroke:#333,stroke-width:2px,color:#003300
    classDef bad fill:#FFB6C1,stroke:#DC143C,stroke-width:2px,color:#330000
    classDef choice fill:#FFD700,stroke:#333,stroke-width:2px,color:#000000
    class B,D,E,F,G,J,L step
    class H ok
    class K bad
    class C,I,R choice
```

Every attempt is a fresh session, so nothing carries over from a failed one except the facts ARK passes on. Tests that already pass before any implementation prove nothing, so they are sent back once. If they still pass, the criterion is marked for the user's attention instead of being silently counted as met. Setup tasks with no behavior to test are checked by build, lint and type checks only, and are flagged as such in the plan.

### 5.2 Research and architecture selection

```mermaid
flowchart TD
    B(["Brief and answers"]) --> R["🔎 Research session<br/>web search, no sandbox"]
    R --> RB["Research brief<br/>dated links, conflicts, unknowns"]
    RB --> F{"Feasible, and<br/>not already solved?"}
    F -->|"doubtful"| ASK["👤 User: continue,<br/>change or stop"]
    F -->|yes| SP["Spec session<br/>numbered criteria"]
    ASK -->|continue| SP
    SP --> DR["Design session<br/>extract what drives the design"]
    DR --> OP["2 or 3 options,<br/>simplest always included"]
    OP --> CMP["Compare on fixed points"]
    CMP --> CHK{"Structure check"}
    CHK -->|"incomplete, one retry"| OP
    CHK -->|complete| G["👤 Direction gate:<br/>user picks"]
    G --> OUT["ARCHITECTURE.md, decision records,<br/>boundary rules for the verifier"]

    classDef step fill:#87CEEB,stroke:#333,stroke-width:2px,color:#00008B
    classDef person fill:#90EE90,stroke:#333,stroke-width:2px,color:#003300
    classDef choice fill:#FFD700,stroke:#333,stroke-width:2px,color:#000000
    class R,RB,SP,DR,OP,CMP,OUT step
    class ASK,G person
    class F,CHK choice
```

**Research** covers five questions: what already exists, which libraries fit, whether they are maintained, what commonly goes wrong, and whether the brief is feasible. Searching and page reading use Claude's own web tools, the only built-in tools ARK ever turns on, and only for this session. Search runs on Anthropic's side. Claude Code's page reading (`WebFetch`) runs on this machine: S4.2 showed it connecting to a local port, so it stays off. Instead research reads pages with ARK's own `read_page` tool ([ADR-023](docs/decisions/ADR-023-research-page-reader.md)): public addresses only, checked after DNS lookup and pinned, with no topic or keyword filtering. Each fact must cite a page the session read; search result links support judgements only. Results are treated as untrusted text. They can influence a document the user reads, and nothing else.

**Design** compares options on fixed points, in this order:

| Point | Question |
| :--- | :--- |
| Fit | Does it meet every criterion? An option that fails one is dropped. |
| Simplicity | How many parts, processes and packages? |
| Testability | Can each criterion be checked inside one 4 GB sandbox? |
| Dependency risk | Are the packages maintained, according to the research brief? |
| Cost of change | What is hard to undo later? |

There is no numeric score, because it would suggest precision that is not there. The model gives a reason for each point and a recommendation, and the user decides.

**The structure check is code, not a model.** It confirms that every criterion appears in the comparison, that each factual claim links to the research brief, that the simplest option is present, and that every language is covered by a stack pack. It cannot judge whether the reasoning is *good*. The benchmark's design traps measure that.

**The design keeps its force during Build.** The chosen module boundaries become rules the verifier runs on each task, where the stack pack supports it. For Python, `verify/boundaries.py` reads each file's imports, including relative and literal dynamic imports, without running the code. Any import from another module that the approved rules do not allow fails the task. The design document is part of every task brief.

### 5.3 Several projects

- **One working slot.** It is held by a run only while a model session or sandbox is at work, and released at gates, on pause and at the end. Waiting runs queue in the order they were asked for.
- **Nothing is shared.** Each project has its own directory, Git repository, sandboxes, limits and approvals. Every database row belongs to one project, and every query in `app` names that project.
- **Switching is the crash-recovery path.** Resuming a paused project uses the same reconciliation as recovering from a crash (§6.1), so it is tested constantly rather than being a special case.
- **The browser is only a view.** Runs belong to the ARK process, so closing a tab changes nothing. Closing ARK pauses the active run.

## 6. Checkpoints and verification

```mermaid
sequenceDiagram
    participant O as app
    participant B as Build sandbox
    participant V as Export validator
    participant G as Project Git
    participant C as Clean sandbox
    participant S as Store

    O->>B: get(changed files)
    B-->>O: archive (untrusted)
    O->>B: destroy
    O->>V: validate paths, types, sizes
    V-->>O: ValidatedTree
    O->>G: stage_candidate, protected files restored
    G-->>O: candidate commit
    O->>S: event: candidate recorded
    O->>C: create from candidate commit
    O->>C: install packages, registries only
    O->>C: network off, run checks
    C-->>O: results
    O->>C: destroy
    alt all required checks pass
        O->>S: event: verified, with evidence
        O->>G: accept (compare-and-swap)
        O->>S: event: task done
    else any check fails
        O->>S: event: attempt failed
    end
```

**Why two sandboxes.** The implementing model has full control of the build sandbox and can alter the test runner, installed packages or caches. The clean sandbox receives only committed files. Protected tests and check settings are overwritten from ARK's own copies before the commit, so edited versions never survive ([ADR-008](docs/decisions/ADR-008-verification.md)).

**Package requests during build (`request_package`, docs-only design for S3.3+).** Workers have a `request_package(name, version, reason)` tool. When called, the worker pauses and **ARK's code** (never a model) decides:
- If the package is already in the approved plan, ARK opens an install-only network window (pack `registry_domains` only), installs it hash-locked and vulnerability-checked, closes the network, and resumes the worker.
- If the package is not in the plan, ARK pauses **only that task** and asks the user (showing age, registry page, and advisories); after approval it installs and resumes while other workers continue.
- A missing language or runtime means no stack pack exists: ARK reports it clearly and never installs a runtime ad hoc.
- An optional user setting (**off by default**) allows auto-approving packages meeting strict rules (e.g. older than 90 days, widely used, no known vulnerabilities).

**What a verdict requires.** All required checks exit zero, the results file lists *exactly* the tests ARK expected with none missing or skipped, and the integrity rules find nothing. An exit code alone is not accepted.

**Integrity rules.** Skipped or deleted tests, swallowed exceptions, changed check settings and new lint suppressions are found with existing Ruff and Biome rules plus the results-file comparison. No custom code analysis is built for v1.

**Known limit.** Code under test shares a sandbox with the test runner, so a deliberately hostile program could forge results. Hidden benchmark tests measure how often wrong results get through. ARK does not claim to prove the absence of cheating.

### 6.1 Recovery

Every step writes an event before and after its effect. On resume, ARK compares Git with the store:

| Found | Action |
| :--- | :--- |
| Candidate exists, no verdict | Verify it again |
| Verified, branch not moved | Repeat `accept`, which is safe to repeat |
| Branch moved, no "task done" event | Write the event |
| Model session started, no result recorded | Count its full point cap as used, and restart the attempt |
| Attempt in progress | Discard its sandbox and restart the attempt |
| Commits or edited files ARK does not know | The user changed the project. Pause, show the differences and offer two choices. *Keep*: commit the edits under the user's name, verify in a clean sandbox, then continue. *Set aside*: save everything at `refs/ark/user/<n>` and return to the last accepted commit. Neither ever discards work. |
| Project directory missing or moved | Mark the project as missing and ask for its new location |

### 6.2 Rollback levels

| Level | Mechanism | Triggered by |
| :--- | :--- | :--- |
| Attempt | Discard the sandbox. The branch never moved. | Automatic |
| Task | Move the branch back to a task's commit, keeping the old tip at `refs/ark/replaced/<n>` | "Roll back to here" |
| Run | Every accepted commit and ref is kept until "Forget project" | User |

## 7. Agent design

### 7.1 Roles, and one model per session

Roles are assigned to whole sessions. A session keeps one model from start to finish, and its history is only added to, because caches and current Claude models' checks on replayed history depend on both ([ADR-006](docs/decisions/ADR-006-model-sessions.md), [ADR-017](docs/decisions/ADR-017-model-roles.md)).

```mermaid
flowchart TD
    CODE["⚙️ ARK code<br/>states, limits, gates, role choice"]
    LEAD["🧠 Lead: Sonnet 5.5<br/>spec, design, plan, tests,<br/>instructions, hard tasks, rescues"]
    WORK["🔧 Worker: Haiku 5.5<br/>routine tasks"]
    HELP["✏️ Helper: free model, optional<br/>summaries, README drafts"]
    VER["🔍 Clean-sandbox checks<br/>no model involved"]

    CODE -->|"starts a session"| LEAD
    LEAD -->|"plan and instructions,<br/>stored by ARK"| CODE
    CODE -->|"self-contained brief"| WORK
    WORK -->|"files"| VER
    LEAD -->|"files"| VER
    VER -->|"pass or fail"| CODE
    CODE -.->|"text jobs"| HELP

    classDef code fill:#90EE90,stroke:#333,stroke-width:2px,color:#003300
    classDef model fill:#FFD700,stroke:#333,stroke-width:2px,color:#000000
    classDef opt fill:#E6E6FA,stroke:#333,stroke-width:2px,color:#00008B
    class CODE,VER code
    class LEAD,WORK model
    class HELP opt
```

The lead never talks to a worker directly. Everything between them is a stored document, which keeps recovery simple and lets the user read exactly what a worker was told.

Tasks share names and signatures through an **interface ledger** ([ADR-019](docs/decisions/ADR-019-interface-ledger.md)). The plan lists what each task provides and uses. After acceptance, ARK's code reads the real signatures from the commit, so the next brief carries verified signatures, not a model's summary. Each task also has a write-set, and changes outside it are rejected.

**Routing rule** ([ADR-020](docs/decisions/ADR-020-three-tier-roles.md), `app/routing.py`). The lead takes tasks marked hard, any task that changes an interface another task uses, and any task that has failed two attempts. The light worker takes a task only when it has a single-file write-set, every *uses* entry is in the ledger with an exact signature, automatic tests check the result, and it refactors nothing. Every other task, multi-file refactors included, goes to a worker. The lead marks tasks with a reason, the user can change the mark, and every routing decision and attempt outcome is logged as an event.

| Session | Writes | Role and starting effort |
| :--- | :--- | :--- |
| Research | Research brief | Lead, medium effort, web search |
| Spec, design, plan (one session each) | `SPEC.md`, `ARCHITECTURE.md`, decision records, plan with an instruction for each task | Lead, high effort |
| Acceptance tests | Test files only | Lead, medium effort. The tests decide what is accepted, so a light model never writes them. |
| Light task, attempt 1 | Project code in its write-set, not protected files; a structured result | Light worker, medium effort, terse-output rule |
| Routine task, attempts 1 and 2 (attempt 2 of a light task, with no review) | Project code in its write-set, not protected files; a structured result | Worker, medium effort, terse-output rule |
| Failure review | New instructions | Lead, one short session without a sandbox |
| Hard task, or attempt 3 | Project code, not protected files | Lead, medium effort, high on the last attempt |

Model names are configuration, not code. The starting choices are checked in S0.3 and S2.5.

### 7.2 Running the Agent SDK safely

The SDK runs the Claude Code program as a child process **on the host**. Its built-in tools could read the user's files and run commands there, so these settings are required for every session:

| Setting | Why |
| :--- | :--- |
| `tools=[]`, or only web search for research | [Documented](https://code.claude.com/docs/en/agent-sdk/custom-tools.md) to remove every built-in tool |
| An in-process `PreToolUse` hook allows only ARK's own tool names and denies anything else; it fails closed (`on_failure="block"`) | A second barrier if the first changes. It runs before **every** tool call. `can_use_tool` is **not** a barrier: S0.3 showed it is never called for read-only tools such as `Read` ([S0.3](docs/spikes/S0.3-models.md)) |
| `setting_sources=[]`, `strict_mcp_config`, connectors and auto-memory off | The user's own Claude Code hooks, instructions and servers must not affect ARK |
| Working directory is an empty folder; separate configuration folder where sign-in allows it | Nothing useful is in reach by default |
| `max_turns` and `max_budget_usd` set | The SDK stops the session at ARK's caps |
| `fallback_model` not set | The model never changes unnoticed |
| `permission_mode="dontAsk"`, only ARK's tools pre-approved; `skills=[]`, no plugins or agents | Nothing is approved by default. S2.1 found that `Read` still runs under `dontAsk` when the hook allows it, so the hook stays the barrier that counts |
| Every inherited `CLAUDE*` and `ANTHROPIC*` variable is blanked for the child, except the login's own (`CLAUDE_CONFIG_DIR`, `CLAUDE_CODE_OAUTH_TOKEN`) | The SDK merges ARK's environment into Claude Code's. S2.1 found variables from other Claude tools in it, one of which renames tools |
| The start-up report is checked: credential source `none` (the plan login), no tool, server or non-built-in plugin beyond what ARK gave | Proves the settings took effect in this session. Anything else ends the session as `Refused` before the model replies |

`AgentRunner.self_test` starts a session that asks for a file read, a command and a local web request on the host, in a folder with a planted `CLAUDE.md`, `AGENTS.md` and `SessionStart` hook, and passes only if none of it works. It also runs a positive control: it deliberately offers `Read`, then `Bash`, and passes only if the hook fires and blocks each. It also checks the plan status, and fails if paid extra usage is on. Without that, a broken hook would look like a pass. It runs at the first use after every SDK update. A session that stops at `max_turns` raises an error in the SDK, and the runner treats that as a normal end of the attempt.

### 7.3 Tools

The implementing session has ten tools. Eight do the work: `list_files`, `search`, `read_file`, `write_file`, `edit_file`, `run`, `submit` and `dispute_test`. All file and command tools act inside the sandbox. `submit` and `dispute_test` only signal `app`; neither can complete a task. The other two, `load_skill` and `read_skill_file`, read approved skills. They are ordinary functions in ARK's process, offered through the SDK's in-process tool server, so ARK sees and can refuse every call. Ten fixed tools cost little context, so tool search and outside MCP servers are unnecessary. Research, spec, design and planning sessions get the two skill tools and `submit`, with web search for research only. They have no sandbox.

### 7.4 Context

The prompt is ordered from most to least stable: system rules, tools, pack guidance, names and descriptions of available skills, task brief with criteria, design and the ledger entries the task uses, a **frozen** repository snapshot (file tree plus short file summaries), then the conversation.

- Output over 200 lines or 8 KB is trimmed *before* it enters the conversation. The full text is saved in the sandbox for `read_file`.
- A session ends at 80,000 prompt tokens, well before the SDK would compact it. Its replacement starts from a handover note built by ARK from recorded facts (criteria, changed files, last failure), plus one short summary from the model.
- The limit is about usage and focus. The models accept far more. Haiku also costs five times as much above 100,000 tokens.

### 7.5 Loop detection

An action's fingerprint is `(tool, normalised arguments, workspace hash, result signature)`. Three identical fingerprints, or a two-step cycle repeated three times, end the attempt. Running the tests again after an edit changes the workspace hash, so normal work never trips it. There is also a hard cap of 60 turns per session. ARK's tools see every call, so detection needs nothing from the SDK.

### 7.6 Limits

```mermaid
sequenceDiagram
    participant O as app
    participant L as limits
    participant R as AgentRunner
    participant C as Claude, on the plan

    O->>L: may a session start?
    alt run or task limit reached
        L-->>O: no, ask the user
    else above the plan reserve
        L-->>O: not yet, wait for reset
    else room left
        L-->>O: yes, with turn and point caps
        O->>R: run(session, caps)
        loop each turn
            R->>C: request
            C-->>R: response, usage, plan status
            R-->>O: event
        end
        alt plan limit reached
            R-->>O: plan_limit(resets_at)
            O->>O: pause, continue after reset
        else finished or capped
            R-->>O: result with usage
            O->>L: record points used
        end
    end
```

- **Points** use the SDK's own cost estimate, at 100 points per dollar of API price. It is an estimate for comparing models and setting caps, not a bill.
- **Plan status** comes from the SDK's rate-limit events, which can report the share used, the reset time and which limit applies. The share may be missing, and then only the reset time is used.
- **Less control than before, stated plainly.** The SDK owns the loop, so ARK cannot approve each request in advance. It caps each session and can pass a limit by at most one turn.
- **No charges.** At start ARK looks for credentials that Claude would prefer over the plan, such as `ANTHROPIC_API_KEY`, and refuses to run if it finds one. Turning off paid extra usage in the Claude account is the real safeguard. ARK also stops if an event reports it.

### 7.7 Skills

A skill is a folder with a `SKILL.md` file: a name, a description, instructions, and optionally reference files and scripts. Loading happens in three steps, so many skills cost little:

1. **Assigned.** For each task the lead picks 5–7 skills, ranked, from the ones the user enabled for that stage, project and stack. Required skills are always included. Tiny tasks get none beyond the required ones. ARK's code checks the picks ([ADR-022](docs/decisions/ADR-022-skill-cards-and-selection.md), `domain/skills.py`).
2. **Listed and loaded.** The session sees every assigned skill's name and card summary, in a fixed order. The top three load in full at the start, each within 8,000 tokens; the rest load with `load_skill` when needed. If full skills would push the prompt past 80K tokens, they are all listed instead.
3. **Used.** Reference files are read with `read_skill_file`. Scripts are copied into the sandbox and run there. Sessions without a sandbox cannot run them.

| Stage | Built-in skill | What it contains |
| :--- | :--- | :--- |
| Research | `research-brief` | The five questions, source quality rules, output format |
| Spec | `write-spec` | How to write criteria that can be tested |
| Design | `choose-architecture` | The comparison points in §5.2, diagram conventions |
| Plan | `plan-tasks` | Task size, ordering, routine or hard, how to instruct a worker, package justification |

These methods are skills so the user can read them, and replace them to change how ARK researches or designs. The output formats and checks stay in code, so a replacement cannot skip them.

**Limits.** An imported skill is stored by content hash at `%USERPROFILE%\.ark\skills`, with a card (stages, stacks, one-line summary, scan warnings). If the stored copy changes, it will not load. Tool permissions a skill declares for itself are ignored, and its frontmatter is never shown to the model. The verifier never reads skills. The import scan blocks hidden or direction-changing characters, binary files and unsafe paths, and warns about MCP, subagents, slash commands, network scripts, new packages, suppression comments, `git`, host paths and copyleft licences. Built-in skills live in `skills/builtin/`; stack-specific ones ship in their pack (`packs/python/skills/`).

### 7.8 Free helper

The helper takes one block of text and returns one block of text. It has no tools, no session and no effect on state. One adapter covers providers with an OpenAI-style interface, which includes Gemini and OpenRouter. The key is read from an environment variable and never stored.

Its output is treated like any untrusted text. A summary never replaces the source link, and README drafts are checked like other files. If the helper is off, limited or failing, the lead does the job.

Letting free models write code would need a second coding loop, because the Agent SDK is built for Claude. That is left until S2.6 shows whether a free model is good enough to justify it.

## 8. Security architecture

```mermaid
flowchart LR
    subgraph T0["Trusted: host"]
        H["⚙️ ARK<br/>policy, approvals, limits"]
        K["🔑 Claude sign-in"]
        F["📁 User files"]
    end
    subgraph T1["Semi-trusted"]
        M["☁️ Model output"]
        SK["📄 Approved skills"]
    end
    subgraph T2["Untrusted: microVM"]
        C["📦 Generated code"]
        P["📦 Third-party packages"]
    end
    W["🌐 Web pages"]

    K --- H
    M -->|"typed tool calls only"| H
    H -->|"commands"| C
    C -->|"validated files, escaped text"| H
    P --- C
    W -->|"search results"| M
    SK -->|"guidance"| M
    F -.-x|"no path"| C
    K -.-x|"no path"| C

    classDef trusted fill:#90EE90,stroke:#333,stroke-width:2px,color:#003300
    classDef semi fill:#FFD700,stroke:#333,stroke-width:2px,color:#000000
    classDef untrusted fill:#FFB6C1,stroke:#DC143C,stroke-width:2px,color:#330000
    class H,K,F trusted
    class M,SK semi
    class C,P,W untrusted
```

### 8.1 Threats and controls

Test IDs refer to [plan §5](IMPLEMENTATION_PLAN.md#5-security-acceptance-criteria).

| # | Threat | Control | Tests |
| :--- | :--- | :--- | :--- |
| T1 | Generated code or a package attacks the host | One microVM per sandbox; no host path mounted; memory, CPU, disk and time limits | SEC-01, SEC-05, SEC-06 |
| T2 | Credentials stolen | The agent loop runs on the host; nothing secret is ever sent to a sandbox | SEC-02 |
| T3 | Data sent out, or the local network attacked | Network off by default; registries only during install; private ranges always blocked | SEC-03, SEC-04 |
| T4 | Files from the sandbox attack the host | Export validator; Git runs with hooks and file monitors off and symlinks disabled | SEC-07, SEC-08 |
| T5 | Text misleads the user | Control characters escaped; approvals bound to a content hash | SEC-09, SEC-17 |
| T6 | Instructions hidden in web pages, packages or output steer the model | The model can only act in a sandbox. Every host effect goes through policy or approval. | SEC-13 |
| T7 | The model fakes success | Clean-sandbox verification, protected tests, integrity rules | SEC-14 |
| T8 | Invented, look-alike or vulnerable packages | Approved package list, lockfile with hashes, OSV check | SEC-15 |
| T9 | Unexpected charges, or a plan used up by a runaway session | Refuse paid credentials, stop on paid extra usage, caps per session, loop detection, plan reserve | SEC-12 |
| T10 | Isolation silently off | Self-test probes at the start of every run; no weaker fallback | SEC-10 |
| T11 | Secrets end up in logs | Redaction before storing; ARK never reads credential values into events | SEC-11 |
| T12 | ARK's own dependencies are compromised | Few dependencies, hash-locked; scanners run in a sandbox | SEC-16 |
| T13 | Sandboxes left running | Labelled by run, removed at start and exit | SEC-18 |
| T14 | Another website, device or Windows user acts through the dashboard | §8.4: local address only, session cookie, origin and host checks | SEC-19 |
| T15 | Generated or researched text runs as code in the dashboard | §8.4: everything escaped, strict content policy, no remote content | SEC-20 |
| T16 | A hostile or altered skill | Reviewed on import, pinned by hash, no added powers, scripts sandboxed | SEC-21 |
| T18 | Claude's own tools or the user's Claude Code settings act on the host | Required settings in §7.2, proved by a self-test | SEC-23 |
| T19 | Private content reaches the free helper | Off by default, text jobs only, secret check, code only with separate permission | SEC-24 |
| T17 | One project affects another | Separate directories, repositories and sandboxes; queries scoped to a project | SEC-22 |

**Accepted risks for v1:** a hypervisor escape; a registry used as a slow channel during install, when the sandbox holds only the generated project; forged test results as described in §6; whatever happens if the user runs the finished project on the host; and malware already running as the user, which could read ARK's files or drive the dashboard.

### 8.2 Sandbox configuration

The primary backend is Docker Sandboxes, `sbx` ([ADR-003](docs/decisions/ADR-003-sandbox-backend.md)). Required settings, several of which are *not* its defaults:

- **No workspace mount.** `sbx` mounts host directories live by default. ARK creates sandboxes without one and copies files in and out.
- **Memory set explicitly to 3 GB** on a 15 GB host. Guest RAM is drawn from host RAM on demand (spike S0.2), so a full 4 GB sandbox left only ~3 GB free; 3 GB keeps headroom. `sbx`'s own default is half of host memory.
- **`deny-all` network preset.** The `balanced` preset allows broad wildcards.
- **Shared agent skills and MCP gateway off.** Both cross the sandbox boundary.
- **Vendor telemetry off.** Docker sign-in is still required.
- **A process limit on every command.** The guest sets no process limit of its own (`pids.max` is empty). In the Phase 0 gate tests, an unlimited fork bomb wedged one sandbox so that `sbx rm -f` failed after 120 s, and only a daemon restart cleared it. Every command ARK runs is wrapped in `ulimit -u 256`, which sets both the soft and the hard limit. Under that limit the same fork bomb stopped at 256 processes, the sandbox kept answering, and removal took 0.6 s ([gate record](docs/gates/phase-0.md)).
- **Removal is verified, not assumed.** `destroy` waits up to 30 s and then confirms the sandbox is gone. If it is not, ARK restarts the daemon from the host context and removes it again. Only if that also fails does the run pause with a clear message. `reap` uses the same path for leftovers.
- **Free disk is checked before a sandbox starts.** Each sandbox can write up to its 20 GB disk, which comes from the host drive holding the `sbx` state, so `doctor` requires at least 25 GB free there.

Network rules can also be set globally, outside ARK. ARK therefore does not trust configuration: `self_test` actively tries forbidden connections and stops if any succeed. It checks for a **data round-trip**, not a bare TCP `connect()`, which succeeds at the host proxy even when egress is blocked (spike S0.2). `sandbox.fuse` (grants `SYS_ADMIN`) is on by `sbx` default and must be turned off.

### 8.3 Export validation

Applied to every archive leaving a sandbox. Any violation rejects the whole export.

- Regular files and directories only: no symbolic links, hard links or devices.
- Relative paths that stay inside the project; no drive letters, `..` or alternate data streams (`name:stream`).
- No `.git`, `.gitmodules` or `.gitattributes` from the sandbox. ARK owns those.
- No Windows reserved names (`CON`, `NUL`, `COM1` and so on), trailing dots or spaces, or names differing only by case.
- At most 5,000 files, 5 MB per file and 100 MB in total.
- Changes to protected files are discarded and reported (FR-11).

### 8.4 Dashboard

The dashboard can approve limits and network access, so it is a security boundary in its own right. A web page open in another tab can send requests to `127.0.0.1`.

- The server listens on `127.0.0.1` only, on a random free port unless one is configured.
- ARK opens the browser with a one-time code. The server swaps it for a session cookie (`HttpOnly`, `SameSite=Strict`) and the code stops working.
- Requests are refused unless the `Host` header is the expected local address, which defeats DNS rebinding. Every change also needs a matching `Origin` and a per-session token.
- The content policy allows only ARK's own scripts and styles, and forbids framing and all remote content.
- Model, package and program text is always escaped. Markdown is rendered with raw HTML off. Diagrams are drawn in the library's strict mode.
- Approvals show content ARK rendered itself, with its hash, and `Decide` must return that hash.
- Generated web pages are never displayed inside the dashboard.

## 9. Data

```mermaid
erDiagram
    PROJECT ||--o{ RUN : has
    PROJECT ||--o{ SKILL_SETTING : uses
    SKILL ||--o{ SKILL_SETTING : "enabled by"
    ATTEMPT ||--o{ SKILL_USE : loads
    SKILL ||--o{ SKILL_USE : "loaded as"
    RUN ||--o{ TASK : contains
    RUN ||--o{ EVENT : records
    RUN ||--o{ APPROVAL : requires
    TASK ||--o{ ATTEMPT : has
    ATTEMPT ||--o{ MODEL_CALL : makes
    ATTEMPT ||--o{ CHECK_RESULT : produces
    PROJECT {
        text id PK
        text name
        text path
    }
    SKILL {
        text content_hash PK
        text name
        text approved_at
    }
    SKILL_SETTING {
        text stage
        text mode
    }
    SKILL_USE {
        text loaded_at
    }
    RUN {
        text id PK
        text state
        text paused_from
        int queue_position
        int limit_micropoints
        text accepted_commit
    }
    TASK {
        text id PK
        int position
        text state
        text criteria
        text commit_id
    }
    ATTEMPT {
        text id PK
        int number
        text outcome
        text candidate_commit
    }
    MODEL_CALL {
        text id PK
        text model
        text role
        int cap_micropoints
        int used_micropoints
        int cached_tokens
    }
    CHECK_RESULT {
        text id PK
        text check_name
        int exit_code
        text status
    }
    APPROVAL {
        text id PK
        text content_hash
        text decision
    }
    EVENT {
        int seq PK
        text kind
        text payload_json
        text created_at
    }
```

- Research, spec, design and planning work is also stored as attempts, so usage and skill use are recorded the same way everywhere.
- One SQLite file at `%USERPROFILE%\.ark\ark.db`, in write-ahead mode. Usage is stored as whole millionths of a point. The latest plan-limit report is stored too, so a restart does not forget a pause.
- `EVENT` is append-only and serves as the audit trail. The other tables hold current state, updated **in the same transaction** as the event. State is not rebuilt by replaying events, which is simpler and sufficient.
- Schema changes are numbered, forward-only scripts. ARK copies the database before applying one, rolls back a script that fails, and refuses a database newer than itself. Tables are added by the session that first uses them: S1.2 created `project`, `run`, `task` and `event`.
- Every run event records the run version it produced, so an event without its state, or the reverse, is found by `check_integrity` (S1.2). Events are append-only, enforced by triggers.
- Only one ARK process opens the database at a time, through an operating-system file lock. Windows releases a crashed process's lock asynchronously, so opening retries for up to 5 s.
- The database contains project code and prompts. It is protected only by the user's Windows account, and the README says so.

## 10. Stack packs

A pack is a directory of data: `pack.toml` (image digest, install, build, lint, type-check and test commands, expected result format, registry domains, module-boundary check), a minimal project template, lint and type settings, and short prompt guidance. ARK reads packs but never executes anything in them on the host.

Adding a language means adding a pack and its tests, and nothing else. The TypeScript pack in Phase 5 is the proof: if it needs a change in `domain`, `app`, `agent` or `verify`, the pack format is wrong and gets fixed.

## 11. Deployment

```mermaid
flowchart TB
    subgraph win["Windows 11 laptop"]
        BW["🖥️ Browser"]
        PY["⚙️ ark (Python 3.12+)"]
        CC["🤖 Claude process<br/>built-in tools off"]
        ST[("💾 .ark\ark.db")]
        PR[("📁 project directories")]
        subgraph hyp["Hypervisor"]
            VM["📦 One sandbox microVM<br/>4 GB RAM, 4 CPUs"]
        end
    end
    EXT["☁️ Claude, on the user's plan"]
    BW -->|"127.0.0.1"| PY
    PY --- ST
    PY --- PR
    PY -->|"sbx CLI"| VM
    PY -->|"Agent SDK"| CC
    CC -->|HTTPS| EXT

    classDef trusted fill:#90EE90,stroke:#333,stroke-width:2px,color:#003300
    classDef untrusted fill:#FFB6C1,stroke:#DC143C,stroke-width:2px,color:#330000
    classDef external fill:#87CEEB,stroke:#333,stroke-width:2px,color:#00008B
    class PY,ST,PR,BW,CC trusted
    class VM untrusted
    class EXT external
```

ARK runs while its window is open. It installs no Windows service and does not start with the computer. The dashboard uses server-rendered pages and a few bundled scripts, with no Node.js and no build step ([ADR-014](docs/decisions/ADR-014-dashboard.md)). Docker Desktop does not need to be running, which leaves memory for the sandbox.

## 12. Failure handling

| Failure | Detected by | Response |
| :--- | :--- | :--- |
| Plan limit reached | SDK rate-limit event, or a rate-limit error | Pause until the reset time, then continue by itself |
| Paid extra usage in play | SDK rate-limit event | Stop the session, pause, tell the user how to turn it off |
| Signed out, or Pro no longer accepted | Authentication or billing error | Pause and explain. Never ask for a key. |
| Timeout, server error | Provider error type | Retry up to 10 minutes, then pause |
| Model declines a request | Stop reason | Pause and show it |
| Output cut off by token limit | Stop reason | Never run a partial tool call; ask to continue once, then fail the attempt |
| Command exceeds time or memory | Sandbox limits | Report to the model as a result; destroy the sandbox if unresponsive |
| Sandbox backend dies | Infrastructure error | Recreate once, then pause |
| Disk nearly full | Check before each sandbox | Pause and offer to clean up |
| ARK killed | Next start | Project shown as interrupted; recovery table, §6.1, on resume |
| Browser closed or disconnected | Event stream drops | Run continues; the page reloads current state on reconnect |
| Web search unavailable | Provider error type | Offer to wait, or to continue with the gap stated in the brief |

## 13. Requirement coverage

| Requirements | Where |
| :--- | :--- |
| FR-01, FR-02 | `app` with `SandboxProvider.self_test`, shown by `web` and `cli` |
| FR-03 – FR-09 | §5, approvals bound to hashes (§4.1) |
| FR-10 – FR-16 | §5.1, §6, §7.5 |
| FR-17 – FR-20 | §6.1, §6.2, §9 |
| FR-21 – FR-23, FR-57, FR-58 | §7.6, §9 |
| FR-24 – FR-29 | §8 |
| FR-30 – FR-33 | §5 (Handover), §6, §6.2 |
| FR-34, FR-35 | §4.2, §12 |
| FR-36 – FR-39 | `web`, §4.1, §8.4 |
| FR-40 – FR-42 | §5.3, §6.1 |
| FR-43 – FR-46 | §5.2 |
| FR-47 – FR-50 | §7.7 |
| FR-52 – FR-56 | §5.1, §7.1, §7.8 |
| FR-51 | A new run on an existing project, starting from its accepted commit; §5, §9 |

## 14. Deliberately left out

Each of these has a condition for reconsidering it in [RESEARCH_REVIEW §6](docs/RESEARCH_REVIEW.md#6-disposition-of-the-research-recommendations): parallel subagents, vector search, RepoMap, MCP, OpenTelemetry, code plugins, a multi-user server and a second sandbox backend.
