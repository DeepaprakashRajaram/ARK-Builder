# ADR-025: No size limit on projects; packages first, then breadth

## Status
Accepted (2026-12-24) by the user ("there must be no such limit as well"; "Packages, then breadth"). Supersedes the scope sentence in PRD §2 and the scope clause of FR-07. Changes the session order in IMPLEMENTATION_PLAN Phases 4 and 5.

## Date
2026-12-24

## Context
The PRD capped a project at about 15 tasks and 5,000 lines of generated code, and released other languages and project types over v1.0, v1.1 and later. The user wants ARK to build any size of project, in many languages and kinds (websites, applications, complex systems, ML), not only Python command-line tools and libraries.

Two facts shape how to get there:
- **Reliability falls with size.** One plan of hundreds of tasks is a single long chain; one late failure costs more, and one planning session cannot hold it all.
- **Almost every other project kind needs third-party packages.** Web apps, APIs, ML and most real tools all need them, and ARK cannot yet install a project's own packages in the offline sandbox. Plans that need packages stop at Scaffold (S4.5).

## Decision
1. **No size limit.**
   - The 15-task cap is removed from the plan check. Above 15 tasks, the gate says the plan is larger than ARK has been tested with (`LARGE_PLAN_TASKS`).
   - The research and spec prompts no longer define feasibility by size, nor ask for a smaller first version.
   - Large projects are built in **milestones**: the spec's criteria are grouped in build order, and each milestone is planned, approved, built and accepted in turn on the same project. Earlier tests stay protected. That keeps each plan and each gate reviewable, with no cap on the whole.
2. **Order after S4.5:**
   1. **S4.9 Project packages:** the plan's vetted packages, pinned with hashes, fetched on the host, installed offline in the sandbox.
   2. **S4.10 Milestones:** no size limit in practice.
   3. **S5.1 TypeScript pack.**
   4. **S5.6 Web apps:** browser tests in the sandbox; visual qualities stay manual criteria. Moved up from v1.1.
   5. **S5.2 HTTP APIs, S5.3 reopening finished projects.**
   6. Then **S4.6 Handover** and the gates (S4.7, S5.4, S5.5), and later packs (Go, Rust, data pipelines) one each.
3. **What stays true:** ARK builds only what its code can verify. A quality code cannot check, such as how a page looks or how good a trained model is, becomes a `manual` criterion, or a measured threshold on held-out data. It never becomes a model's say-so (FR-55).

## Alternatives considered

### Keep the caps until v1.0
- Pros: proven reliability first.
- Cons: the user's goal is breadth and size.
- Rejected by the user.

### One unlimited plan, no milestones
- Pros: simplest change.
- Cons: a plan of hundreds of tasks does not fit one planning session or one reviewable gate, and errors compound.
- Rejected in favour of milestones.

## Consequences
- Plans above 15 tasks are allowed now, before milestones exist; the gate warns.
- **ML and deep learning:**
  - ML *code* (pipelines, model code, training loops on tiny data) can be built and tested on the CPU once packages exist.
  - *Training* real models needs a GPU. The sandbox has none, and this laptop has 6 GB. That needs a separate decision: a remote GPU runner would be a paid service, the user's call.
- **Desktop and mobile apps** still wait for GUI automation in a sandbox.
