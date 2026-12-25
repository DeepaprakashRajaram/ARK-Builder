# ARK — Product Requirements

**Date:** 2026-12-17 · **Status:** Draft for human review
**Related:** [ARCHITECTURE.md](ARCHITECTURE.md) · [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md) · [Decisions](docs/decisions/README.md) · [Open decisions](docs/DECISION_MAP.md) · [Research review](docs/RESEARCH_REVIEW.md)

## 1. Summary

ARK turns a short written brief into a small, working software project. It researches the problem, writes a specification, compares possible architectures, and waits for approval. It then builds the project one task at a time in an isolated sandbox, and hands over a Git repository with evidence for each requirement it claims to have met.

The user works in a **local dashboard** in their browser. ARK runs entirely on their machine, apart from calls to the models.

**ARK costs nothing to run beyond the user's existing Claude Pro plan.** A stronger Claude model leads and a lighter one does routine coding, so the plan's limits stretch further. When a limit is reached, ARK pauses and continues after it resets. Several projects can be in progress, and the user can move between them freely.

## 2. User and problem

**Primary user:** one developer on their own Windows 11 laptop, comfortable with Git and code review. v1 has no second user type: no teams, hosted service or non-technical users.

**Problem:** coding agents are good at individual edits and weak at finishing. Four things go wrong when one is left alone:

1. It says the work is done when it is not, sometimes by weakening the tests.
2. It repeats a failing approach until the usage limit or the user's patience runs out.
3. It runs code nobody has reviewed on the developer's own machine.
4. After a crash or a bad turn, there is no clean point to return to.

## 3. Product principle

**ARK's value is in the gates, not in writing code.** Existing agents already write code well. ARK adds an approved spec, isolation, an independent check, usage limits and recoverable state. Effort goes there first.

So ARK does not write its own coding loop. It uses Claude's, through the Claude Agent SDK, with that loop's own tools switched off and replaced by ARK's sandboxed ones ([ADR-005](docs/decisions/ADR-005-model-access.md)).

## 4. Goals and non-goals

**Goals**

- G1. A claim of "verified" can be trusted.
- G2. Generated code and its dependencies never run on the host under ARK's control.
- G3. ARK never causes a charge, and usage stays within limits the user set.
- G4. Any interruption can be recovered from, losing at most one task attempt.
- G5. The user makes a few meaningful decisions, not a stream of permission prompts.
- G6. Technical choices rest on current research and a visible comparison, not on the model's habits.
- G7. The user can shape how ARK works by adding skills, without weakening its checks.
- G8. Leaving a project and returning to it later is always safe.

**Non-goals for v1**

- Working on repositories that ARK did not create.
- Desktop, mobile, infrastructure, ML, data-pipeline or security-tool projects.
- Deploying, publishing packages or pushing to a remote.
- Multiple users, access from other devices, or a hosted service. The dashboard serves one person on one machine.
- Local or offline models.
- Paid API use, and use by anyone other than the plan's owner. Sharing ARK would need API-key support, because a product [may not offer claude.ai login](https://code.claude.com/docs/en/legal-and-compliance) to other people.
- Parallel coding agents.
- MCP servers, demo videos, and PDF or Word reports.

### Release scope

| Release | Languages | Project types | Adds |
| :--- | :--- | :--- | :--- |
| **v0.1 (MVP)** | Python | CLI tool, library | Dashboard, several projects, research, architecture selection, skills, and the complete lifecycle from brief to handover |
| **v1.0** | Python, TypeScript | CLI tool, library, HTTP API with SQLite | A second language, proving the extension point; reopening finished projects; hardening |
| **v1.1** (direction only) | As v1.0 | Web app | Browser tests, publishing to GitHub with approval, parallel research |
| **Later** | By demand | See the table below | Each needs its own proposal and benchmark briefs |

There is no limit on a project's size ([ADR-025](docs/decisions/ADR-025-no-size-limit-and-breadth-first.md), 2026-12-24). Large projects are built in milestones, each planned, approved and verified in turn. The release table above is superseded by [ADR-026](docs/decisions/ADR-026-beta-scope.md): the first beta builds every kind listed, in the order B1 to B12, each verified by ARK's code.

### Where each part of the original vision lands

The vision in [RESEARCH.md §2 and §11](RESEARCH.md) is wider than v1. This table accounts for all of it.

| Part of the vision | Release | Note |
| :--- | :--- | :--- |
| Autonomous research and feasibility | **v0.1** | FR-43, FR-44 |
| Choosing a suitable architecture, with diagrams and recorded reasons | **v0.1** | FR-45, FR-46 |
| Specification | **v0.1** | FR-05, FR-06 |
| Skills | **v0.1** | FR-47 to FR-50 |
| Dashboard, several projects | **v0.1** | FR-36 to FR-42 |
| A lead model directing cheaper workers | **v0.1** | FR-52 to FR-55 |
| Free models from other providers | **v0.1**, for text jobs | FR-56. Coding with them waits for evidence that they are good enough. |
| Scaffolding suited to the project | **v0.1** | Python; TypeScript in v1.0 |
| Incremental development and integration | **v0.1** | FR-10 to FR-13 |
| Testing, debugging, recovery and rollback | **v0.1** | FR-11 to FR-19 |
| Security scanning of generated projects | **v0.1** | Packages, secrets, common code flaws |
| README, architecture document, diagrams, evidence report | **v0.1** | FR-30 |
| Adding features to a finished project | v1.0 | FR-51, for projects ARK built |
| APIs and backend services | v1.0 | HTTP APIs with SQLite |
| Web apps and browser testing | v1.1 | Needs a larger sandbox image and screenshot checks |
| Publishing to GitHub | v1.1 | Always behind approval |
| Several research sessions in parallel | v1.1 | Possible on this laptop, since research uses no sandbox |
| PDF and Word reports, demo videos | Later | Low risk, low urgency |
| MCP tools | Later | Adds outside code and more tools than v1 needs |
| Go, Rust, data pipelines, infrastructure code | Later | One stack pack each |
| Repositories ARK did not create | Later | Needs rules for code and tests ARK did not write |
| Desktop, mobile and security tools | Later | Hard to verify automatically in this sandbox |
| Machine-learning projects, local or offline models | Not on this laptop | 6 GB of GPU memory is too little for useful coding models |
| Several agents writing code at once | Not planned | Causes conflicting decisions; see [ADR-007](docs/decisions/ADR-007-single-writer.md) |

## 5. Functional requirements

Each requirement is written to be tested as it stands. "Run" means one brief going through the lifecycle. "Project" means the directory, history and settings a run works on. Numbers are stable labels, not an order.

### Setup

- **FR-01** A health check, on the dashboard and as `ark doctor`, checks the OS version, sandbox backend, Claude sign-in, that no paid model credential is present (FR-22), free RAM (6 GB or more), free disk (20 GB or more) and Git. Each check prints pass or fail, and how to fix a failure. It changes nothing and never prints a credential. It exits non-zero if a required check fails.
- **FR-02** No run starts or resumes while a required check fails.

### Brief, specification and approval

- **FR-03** "New project" takes a directory and a brief, typed or from a file. The directory must be missing or empty; otherwise ARK refuses and changes nothing.
- **FR-04** If the brief describes an unsupported project type, ARK says so, names the supported types and stops. This takes at most one small model call.
- **FR-05** ARK asks at most five clarifying questions, in one batch. Any question can be skipped. Each skipped question becomes an assumption written into the spec. If parts of the brief contradict each other, that is always one of the questions; if it is skipped, ARK states which reading it chose.
- **FR-06** ARK writes `SPEC.md` with numbered acceptance criteria. Each names how it will be checked: by an automated test, or `manual` when it cannot be automated.
- **FR-07** ARK writes a plan: ordered tasks, dependencies between them, the criteria each satisfies, direct third-party packages with versions, which model starts each task, and an estimated usage range. There is no size limit; a large spec is built in milestones (ADR-025).
- **FR-08** There are **two** approval gates before anything is built. The *direction* gate covers the spec and the architecture choice. The *plan* gate covers tasks, packages and usage limits. At each, the user can approve, request changes or stop.
- **FR-09** An approval covers exactly the content shown. If the spec, architecture, plan or package list changes afterwards, the approval is void and ARK asks again, showing only the differences.

### Building and verifying

- **FR-10** Tasks are built one at a time in dependency order.
- **FR-11** Acceptance tests for a task are written before its implementation, in a separate model session. The implementing session can read them but cannot change them. An attempt to do so is discarded and reported.
- **FR-12** If the implementing session believes a test contradicts the spec, it can dispute it. The run pauses and shows the criterion, the test and the argument. The user keeps, corrects or drops the test. Dropping it marks the criterion unverified.
- **FR-13** A task is done only when all required checks pass in a fresh sandbox built from the committed files. A model's statement that it has finished is never sufficient. Each completed task is one Git commit.
- **FR-14** A task gets at most three attempts in total: the first and two repairs. FR-54 says which model makes each one. Then it is marked blocked and the run pauses. The user can give guidance, raise the limit, skip the task or stop. Skipping also blocks tasks that depend on it.
- **FR-15** If the agent repeats an action with no change in the project or the result, ARK ends that attempt early and counts it as failed.
- **FR-16** While running, ARK shows the current state, task, last check result, the model at work, elapsed time, and usage against the limit. Something visible updates at least every 10 seconds. Closing the browser does not stop the run.

### Control and recovery

- **FR-17** "Pause" takes effect as soon as the current model request or sandbox command finishes, and the dashboard shows that it is pausing. "Stop now" is immediate. Closing ARK itself pauses the active run. All of these leave the run resumable. "Cancel" ends a run permanently, keeping the project and its record.
- **FR-18** After a pause, crash, power loss or reboot, "Resume" continues from the last completed step. At most the current task attempt is lost. Completed tasks are not rebuilt, and use no more of the plan.
- **FR-19** "Roll back to here" on a completed task returns the project to its state just after that task. Later tasks become pending again. The replaced history stays recoverable.
- **FR-20** Only one run does work at a time, because the laptop has memory for one sandbox. Any number can be paused, waiting for the user, or finished. Starting or resuming a run while another is working offers two choices: pause the other one, or join the queue.

### Usage and cost

- **FR-21** Usage is measured in **points**, so that different models can be compared: 100 points is what would cost $1 at API prices. No money is charged. Every run has a run limit and a per-task limit. Defaults are 800 and 150 points, both shown at the plan gate and changeable there. If the plan's estimate is above the default, ARK says so and asks the user to set a limit, rather than starting a run it expects to stop.
- **FR-22** ARK uses only the user's Claude plan and, if turned on, a free helper (FR-56). If it finds a paid model credential that Claude would use instead, it does not start, and says which one and how to remove it. It stops at once if the plan reports that paid extra usage is being drawn on.
- **FR-23** The dashboard shows usage by project, stage, task and model, with input, output and cached tokens. It also shows how much of the plan's five-hour and weekly limits is used, when known, and when each resets.

### Safety

- **FR-24** Generated code, its tests and its packages run only inside a sandbox. There is no option to run them on the host.
- **FR-25** Code in a sandbox cannot reach the user's files, credentials, local network or other sandboxes. It has no network access except to package registries while packages are being installed (or during an install-only window triggered by `request_package`). A missing language or runtime means no stack pack exists: ARK reports it clearly and never installs a runtime ad hoc.
- **FR-26** Access to any other domain needs approval. The prompt names the domain and the reason, and approval lasts for that run only. If isolation is unavailable or fails its self-test, ARK stops. It never continues with weaker isolation.
- **FR-27** Text from a model, a package or a program cannot run as code in the dashboard, load anything from the internet, or disguise what an approval says. Control characters are shown visibly, in the dashboard and the terminal.
- **FR-28** Only packages in the approved plan may be installed directly. Packages they bring with them need no approval, but are locked by hash and checked for known vulnerabilities. Workers request packages through the `request_package` tool (`name`, `version`, `reason`); the worker pauses and ARK's code, never a model, decides: if the package is in the approved plan, ARK installs it in an install-only network window (registries only, hash-locked, vulnerability-checked) and resumes the worker; if not, ARK pauses only that task and asks the user (showing age, registry page, and advisories) while other workers continue. Adding one later needs approval. Packages with a known high or critical vulnerability are blocked unless the user accepts that specific advisory. An optional user setting (**off by default**) may auto-approve packages meeting strict rules (for example older than 90 days, widely used, and no known vulnerabilities).
- **FR-29** ARK never pushes, publishes or deploys. It prints the commands for the user to run.

### Handover

- **FR-30** A completed run leaves a Git repository with one commit per task, a README with working run and test commands, `SPEC.md`, `ARCHITECTURE.md` with diagrams, its decision records, the research brief, a lockfile and `EVIDENCE.md`. The evidence file lists, for each criterion, its status, the command run, the exit code, tool versions, skills used and the commit checked.
- **FR-31** Each criterion is reported as exactly one of `verified`, `failed`, `manual` or `unverified`. A run with any blocked or skipped task is labelled `INCOMPLETE` in the dashboard and in `EVIDENCE.md`.
- **FR-32** The handover states that no person has reviewed the code, and that running it on the host is the user's decision.
- **FR-33** Upgrading ARK keeps existing runs readable and resumable, or says clearly which cannot be resumed. "Clean up" removes sandboxes and cached images belonging to ARK. "Forget project" deletes ARK's record of a project. Neither touches the project directory, and both list what will go before acting.

### Failures outside ARK's control

- **FR-34** Temporary provider errors are retried with increasing delays for up to 10 minutes, then the run pauses. If a model declines a request, the run pauses and shows that. Neither counts as an attempt. Reaching a plan limit is handled by FR-57.
- **FR-35** Sandbox or disk failures are reported as infrastructure failures, never as failing tests, and do not count as attempts. The dashboard shows which kind of failure occurred and what to do next.

### Dashboard

- **FR-36** Running `ark` starts the dashboard and opens it in the default browser. Terminal commands exist only for starting ARK, the health check, cleaning up and automated testing. Everything else is done in the dashboard.
- **FR-37** The home page lists every project with its state, current task, usage against limit, last activity, and whether it needs the user. Projects needing a decision come first.
- **FR-38** A project page shows its stage, tasks, live activity, check results, usage, approvals, spec, architecture and evidence. Every action available in the current state is a visible button. Unavailable actions say why.
- **FR-39** The dashboard can be opened only from the same machine, in the browser session ARK started. Other websites, other devices and other Windows users cannot view it or act through it. Reloading, or opening a second tab, shows the same current state, and an action already taken elsewhere is refused with an explanation.

### Several projects

- **FR-40** Each project has its own directory, Git history, limits, approvals, skill choices and sandboxes. Nothing done in one project changes another.
- **FR-41** A project that is waiting for the user does not hold the working slot. Its documents can be read and its gates approved while another project builds.
- **FR-42** If the user changed a project while it was paused, ARK shows the differences on resume and offers: *keep them*, so that they are committed under the user's name and checked like any other change; or *set them aside*, recoverably. ARK never discards or overwrites them. If kept changes break a check, the user decides how to proceed.

### Research

- **FR-43** Before the spec is written, ARK researches the brief: existing solutions, suitable libraries and whether they are maintained, known problems, and whether the idea is feasible. The user chooses the depth: *quick*, *standard* (the default) or *deep*, with limits of 20, 60 and 150 points. Research can be skipped, and the spec then says so. The user can also **attach their own research files** to a project; ARK uses them as the research input, with an optional short gap-and-link check the user can skip.
- **FR-44** The research brief separates facts from judgement. Every fact that affects a decision has a link and the date it was read. Conflicting sources and unanswered questions are listed. If an existing tool already does the job, or the idea is not feasible, ARK says so before any design work and asks whether to continue.

### Architecture selection

- **FR-45** ARK proposes two or three architectures, always including the simplest one that could work. They are compared on the same points: meeting each requirement, simplicity, how well they can be tested, dependency risk, and how hard they are to change later. ARK recommends one, says what would change its mind, and the user chooses. For a small project with one sensible design, ARK may present one and give a line on each rejected alternative.
- **FR-46** The choice is recorded in the project's `ARCHITECTURE.md`, with diagrams, module responsibilities and interfaces, and as short decision records. Module boundaries become an automated check wherever the language supports it, so later tasks cannot drift from the design unnoticed. ARK designs only with languages it can verify, and says so if another would suit the brief better.

### Skills

- **FR-47** ARK accepts skills in the standard `SKILL.md` format. The user adds one from a folder, including folders where other tools keep skills. ARK copies it, so later changes to the original have no effect until it is imported again.
- **FR-48** Importing shows the skill's full instructions, files and scripts, and needs approval. A skill that relies on features ARK does not have is flagged.
- **FR-49** The user manages one skill library (adding and removing skills), decides which skills are on, for which stages (research, design, tests, build) and for which projects, and can require a skill. A changed skill requires review again. Tiny tasks (one file, simple refactor) get no skills; otherwise the lead assigns 5–7 skills from user-enabled skills only (it can never enable one). All assigned names and descriptions stay visible in a fixed order (2–3 most relevant loaded in full, rest on demand), measured against the 80K-token prompt cap. Research method skills work in the research session (which already has web search); only skills needing their own MCP server or network inside the sandbox are flagged. The project page shows which skills were used, and where.
- **FR-50** A skill can guide the work. It cannot approve anything, add tools, open network access, raise a limit, choose models, or change how work is verified. Scripts in a skill run only in the sandbox. ARK's own research, design and planning methods are built-in skills that the user can read, copy and replace.

### Returning to a finished project (v1.0)

- **FR-51** A project ARK completed can be reopened with a new brief. Existing acceptance tests stay protected and must keep passing, unless the approved spec change says otherwise.

### Models and roles

- **FR-52** Three roles use models. The **lead** writes the spec, architecture, plan, worker instructions and acceptance tests, builds tasks marked hard, and rescues failed ones. The **worker** builds routine tasks. The **helper** does small text jobs and is optional. The starting choices are Claude Sonnet 5.5 as lead and as worker, and Claude Haiku 5.5 as a light worker that takes only small, exactly specified tasks ([ADR-020](docs/decisions/ADR-020-three-tier-roles.md)). The user can change them for each project.
- **FR-53** In the plan, the lead marks each task *routine* or *hard* with a reason, and the user can change the mark. Every worker gets a complete, self-contained brief. The lead does not watch a worker while it works.
- **FR-54** For a routine task, the worker makes the first attempt. If that fails, the lead reads the failure and writes new instructions, and the worker tries once more. If that fails, the lead makes the third and last attempt itself. A task that meets every light-worker rule in ADR-020 starts with the light worker instead; if that fails, the worker makes the second attempt straight away, given the failure and the light worker's last failed command output, with no review. For a hard task, the lead makes all three. If workers fail the first attempt on more than half of a project's tasks, counting from the fourth, ARK suggests letting the lead do more.
- **FR-55** No model, the lead included, can accept work, approve anything, change a limit or decide the next state. ARK's own code does that. `EVIDENCE.md` names the model that wrote each task.
- **FR-56** The helper is **off** by default. Turning it on shows the provider, what it will be sent and how the provider may use it. Its jobs are limited to drafting README text and summarising long research material. It gets no tools, never sees code unless the user separately allows that, and text is checked for secrets before it is sent. If it fails or reaches its limit, Claude does the job instead.

### Plan limits

- **FR-57** When a five-hour or weekly limit is reached, the run pauses, shows when the limit resets and continues by itself afterwards, if ARK is open. Nothing is lost beyond the current attempt, and it does not count as a failed attempt.
- **FR-58** ARK leaves part of the plan for the user's other Claude use. By default it starts no new model session above 80% of the five-hour limit or 70% of the weekly limit. The user can change both. If the plan does not report how much is used, ARK says so and relies on FR-57.

## 6. Non-functional requirements

| ID | Requirement | Measure |
| :--- | :--- | :--- |
| NFR-01 | Fits the reference laptop | Sandbox capped at 3 GB RAM and 4 CPUs (lowered from 4 GB by S0.2, because sandbox memory comes from host RAM). ARK and the Claude process it runs use 1 GB or less together, not counting the browser. S0.3 measured the Claude process at about 125 MB. One sandbox at a time. |
| NFR-02 | Platform | Windows 11 x64. Others are unsupported, not blocked by design. |
| NFR-03 | Disk | 10 GB or less per active run. Nothing left in the sandbox backend after a clean-up. |
| NFR-04 | Responsiveness | Overhead of a trivial sandbox command is 1.5 s or less at p95 (S0.2 measured 308 ms). Dashboard pages load in 1 s or less with 50 projects, and new activity appears within 2 s. |
| NFR-05 | Crash safety | Killing ARK at every defined crash point leaves a resumable run and an intact repository, 100% of cases. |
| NFR-06 | Zero cost, honest limits | No charge is ever caused. No limit is passed by more than one model turn, going by the usage the SDK reports. |
| NFR-07 | Cache efficiency | 80% or more of input tokens served from cache in model sessions of 10 or more turns. |
| NFR-08 | Security | Every applicable test in [plan §5](IMPLEMENTATION_PLAN.md#5-security-acceptance-criteria) passes. Any failure blocks a release. |
| NFR-09 | Maintainability | Six or fewer direct runtime dependencies. No front-end build step. Strict type checking. Module boundaries enforced by a check. |
| NFR-10 | Privacy | Project content goes only to Claude, and to the helper within FR-56 if it is on. ARK has no telemetry. Data collected by third-party tools it uses is documented, and turned off where possible. |
| NFR-11 | Extensibility | Adding a language needs a new stack pack and no change to core modules. |
| NFR-12 | Auditability | Every command, approval, model request and state change is recorded in order, with secrets removed. |

## 7. Success measures

Measured on a fixed benchmark: short briefs with hidden acceptance tests that ARK never sees (plan session S0.4).

| Measure | v0.1 | v1.0 |
| :--- | :--- | :--- |
| Briefs passing all hidden tests | at least 3 of 4 | at least 5 of 6 |
| **False "verified"**: criteria reported verified but failing the hidden test | 5% or less | 2% or less |
| Routine tasks finished by the worker without a rescue | at least 60% | at least 70% |
| Design traps caught: benchmark briefs where an obvious choice is a bad one | at least 3 of 4 | at least 5 of 6 |
| Research facts whose link supports the claim, on a hand-checked sample | 90% or more | 95% or more |
| Median usage of a benchmark brief | 400 points or less | 400 points or less |
| Money charged | $0 | $0 |
| Approvals per run when nothing goes wrong | 2 | 2 |
| Runs past a usage limit by more than one turn | 0 | 0 |

False "verified" matters most. A tool that fails honestly is useful; one that claims false success is not. The benchmark is small so that it fits a Pro plan, which makes its results rough: one brief either way can be chance. These targets are judgements made before any data exists. Session S2.5 is the first chance to adjust them, and any change is recorded with its reason.

## 8. Assumptions and constraints

| # | Assumption | If wrong |
| :--- | :--- | :--- |
| A1 | Windows Hypervisor Platform can be enabled, and `sbx` works on Windows 11 **Home**. Docker's page requires Windows 11 without naming editions. **Confirmed by S0.2.** | Use the gVisor fallback in [ADR-003](docs/decisions/ADR-003-sandbox-backend.md) |
| A2 | Claude Pro covers the user's own use of the Agent SDK. Anthropic says such use [draws on the plan's limits](https://support.claude.com/en/articles/15036540-use-the-claude-agent-sdk-with-your-claude-plan). Its [terms](https://code.claude.com/docs/en/legal-and-compliance) describe ordinary individual use and do not mention personal tools by name. An earlier plan to change this was paused in June 2026, so it may change again. | Free providers with a loop of ARK's own, or a paid API. Both need a new decision. |
| A3 | Project content may be sent to Claude under the user's consumer plan. The user should check the model-training choice in their Claude privacy settings. | Blocks the product as designed |
| A4 | A 25-turn task uses about 46 points on Sonnet 5.5 and 3 on Haiku 5.5. A four-task project uses about 225 points, against about 400 with Sonnet alone. These are calculated from list prices, not measured. **S0.3:** the price ratio holds in measured calls (Haiku about 17× cheaper per call), and caching works across sessions. Per-task figures wait for S2.5. | Revise limits after S2.5 |
| A6 | Pro's limits count Haiku as much lighter than Sonnet, roughly as API prices do. Anthropic's pages we read do not say. | The saving shrinks, and Sonnet may as well do more of the coding. **Still open after S0.3:** the SDK reports API-equivalent cost, not plan usage. Measured in S2.5 by reading the plan's usage meter around the worker trial's runs. |
| A7 | An empty tool list really removes every built-in Agent SDK tool, as [documented](https://code.claude.com/docs/en/agent-sdk/custom-tools.md). | Generated commands could run on the host. **Stop and choose again.** **Confirmed by S0.3.** The second barrier must be a `PreToolUse` hook, because `can_use_tool` is never called for read-only tools. |
| A5 | 3 GB is enough to install and test small Python and TypeScript projects (lowered from 4 GB by S0.2). | Raise the cap, or narrow v1.0 |

## 9. Product risks

| Risk | Likelihood | Effect | Response |
| :--- | :--- | :--- | :--- |
| The spec is wrong, so ARK builds the wrong thing correctly | High | High | Approval gate; assumptions listed; criteria in plain language |
| Generated tests miss real defects | High | High | Hidden benchmark tests; the false-verified measure |
| ARK adds little over using Claude Code directly | Medium | High | Compare both on the benchmark at S4.7 |
| Pro limits make ARK too slow to be useful | High | Medium | Light workers, small tasks, automatic pause and resume, S0.3 measures projects per week |
| The worker model is too weak, and rescues use up the saving | Medium | Medium | Worker success rate measured at S2.5; FR-54 suggestion |
| Anthropic changes what Pro covers | Medium | High | Models sit behind one narrow interface; A2 lists the alternatives |
| Research looks convincing but is wrong or out of date | Medium | High | Dated links, conflicts listed, hand-checked sample at each benchmark |
| The dashboard absorbs effort meant for the core | Medium | Medium | Plain pages, no front-end framework, scope fixed in FR-36 to FR-39 |
| Imported skills conflict or lower quality | Medium | Low | Off by default per stage; verification ignores skills |
| The sandbox vendor changes terms or behavior | Medium | Medium | Narrow interface, contract tests, documented fallback |
| Testing ARK uses up the plan needed to build it | High | Medium | Recorded responses in tests; small benchmarks; a usage budget ([plan §8](IMPLEMENTATION_PLAN.md)) |

Security risks and their controls are in [ARCHITECTURE §8](ARCHITECTURE.md#8-security-architecture).
