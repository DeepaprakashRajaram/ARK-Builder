# Plans, estimates and test-first checks: what other systems do (2026-12-24)

This note asks how other coding-agent systems handle ADR-024's three choices, and what ARK should take from them:
- interfaces in the plan;
- the usage estimate;
- tests written first.

It covers MetaGPT, Kiro, GitHub Spec Kit, Aider, Devin, AgentCoder, SWT-Bench, Meta's ACH, CodeT, and the work on property-based testing and agent cost prediction. Sources were read on 2026-12-24. The figures marked *abstract* were checked on the paper's abstract page. The others come from search summaries and are marked *unverified*.

## 1. Interfaces in the plan

**What others do:**
- **MetaGPT:** an Architect role turns the requirements into file lists, data structures and interface definitions. A Project Manager breaks those into tasks for Engineers ([paper](https://arxiv.org/pdf/2308.00352v3.pdf), [repository summary](https://deepwiki.com/FoundationAgents/MetaGPT)).
- **Spec Kit:** the plan produces `data-model.md` and `contracts/`, and tasks are drawn from them ([Microsoft blog](https://developer.microsoft.com/blog/spec-driven-development-spec-kit/)).
- **Kiro:** writes `requirements.md` (EARS), `design.md` and `tasks.md`, with tasks linked to requirements and ordered by dependency ([docs](https://kiro.dev/docs/specs/concepts)).
- **Aider:** gives the model a map of the repository's signatures, extracted with tree-sitter ([repo map](https://aider.chat/docs/repomap.html)).

**Where ARK stands:** none of these checks, after the build, that the code has the declared signatures. ARK does (ADR-019, ADR-024). Their interfaces are documents the model reads; ARK's are contracts that code checks.

**What ARK lacks:** a check that the planned stubs agree with *each other*. For example, a task's stub may use a type that no stub defines.

## 2. The usage estimate

**What others do:**
- **Devin:** gives no exact quote before a task. Its docs list what drives usage, and budgets stop a session while it runs ([docs](https://docs.devin.ai/billing)). Third-party guides quote rough ranges by task type (*unverified*).
- **Research:** on the same coding task, the most expensive run typically uses about twice as many tokens as the cheapest. Agents that explore the repository before predicting are the most accurate of the pre-execution predictors tried, and budget alerts avoided about 31% of cost ([Microsoft and Stanford, abstract](https://arxiv.org/abs/2604.22750)). Calibrating against measured runs, or one probe run, improves estimates considerably ([2608.25399](https://arxiv.org/pdf/2608.25399), [tokencast](https://pypi.org/project/tokencast/), *unverified*).

**Where ARK stands:** a range computed in code, plus hard caps, matches the evidence better than a model's guess. ARK's ranges come from constants, though, not from its own measured sessions.

## 3. Tests written first

**What others do:**
- **AgentCoder:** separates the test designer from the programmer; a third agent runs the tests and returns the results. It reports 96.3% pass@1 on HumanEval with less token overhead than earlier multi-agent methods ([abstract](https://arxiv.org/abs/2312.13010)). A 2025 survey of multi-agent design recommends that separation ([2511.08475](https://arxiv.org/pdf/2511.08475)).
- **SWT-Bench:** a generated test counts only if it fails before the fix and passes after it (fail-to-pass). Such tests roughly doubled the precision of a repair agent's fixes ([SWT-Bench](https://arxiv.org/html/2406.12952v3), *unverified*).
- **Meta's ACH:** goes further. It first makes plausible faults (mutants) that the current tests miss, then generates tests that catch them. Engineers accepted 73% of its tests ([abstract](https://arxiv.org/abs/2501.12862)). A related study found LLM tests with 100% line coverage but a 4% mutation score: coverage alone does not show strength ([MutGen](https://arxiv.org/html/2506.02954v2), *unverified*).
- **Property-based testing:** agents that write Hypothesis properties find real bugs ([Anthropic](https://www.anthropic.com/research/property-based-testing)). Weak or trivially true properties are the main failure, so systems add a validator that writes a wrong implementation that still satisfies them ([PBT survey](https://arxiv.org/pdf/2307.04346), *unverified*).
- **CodeT:** picks among candidate solutions by their agreement with generated tests ([paper](https://arxiv.org/pdf/2207.10397.pdf)).

**Where ARK stands:**
- The separation and the ARK-run check match AgentCoder.
- Must-fail-first plus the build's must-pass-after is SWT-Bench's fail-to-pass.
- **The gap is test strength.** Any test that calls a placeholder fails, so "fails before" is a weak bar. A test that only checks the code does not crash, or that `[]` is returned, still passes ARK's check.

## What to build, ranked by value for cost

1. **Mutants after each accepted task (the ACH idea).** Gives the biggest quality gain.
   - ARK makes a few code mutants of the accepted implementation, using its own `ast` operators: flip a comparison, change a constant by one, drop a `raise`, return early.
   - It runs the acceptance tests on each mutant in the sandbox.
   - For a surviving mutant, a lead session adds a test. The new test must fail on the mutant and pass on the accepted code, both checked in code.
   - Belongs in S4.5, which has accepted implementations to mutate.
2. **Trivial implementations in must-fail-first.** No model cost; one more sandbox run per task.
   - A second placeholder set returns the empty or default value of each return type.
   - Every criterion must have a test that fails on it.
   - This rejects tests that only check "no crash" or an empty result. It can be added to S4.4's check now.
3. **Type-check the plan and the tests.** No model cost.
   - Run strict Pyright over all planned stubs as one package at plan time, so stubs that disagree are sent back before any task is built.
   - Add the type-check stage to the fail-first run, so a test that misuses a signature is caught even where it would not raise.
4. **Calibrate the estimate from ARK's own sessions.**
   - Replace the per-route constants with the 10th to 90th percentile of measured sessions by route and kind, falling back to the constants until there is data.
   - Pairs with S4.8 (experience) and needs S4.5's build data.
5. **Property-based tests (needs the user's OK).** Hypothesis is a new pack dependency. The test writer could use it for criteria with invariants, with ARK's trivial and mutant implementations as the validator.

None of these changes ADR-024's three decisions; they make the tests behind them stronger. The note supports accepting ADR-024 as it is.

## Built (branch `s4.4-test-strength`, 2026-12-24)

Items 2 and 3 above are built. Building them found two bugs that would have failed tasks for no fault of the code.

- **Empty code:** a second fail-first run uses placeholders that return each return type's empty or default value. Every automatically checked criterion needs a test that fails on it.
- **Lint and strict types on the test file:** the template lints and strictly type-checks `tests/`. Until now, a test file with, say, an unannotated `tmp_path` would have failed every build attempt, and the worker cannot change it. The fail-first run now includes lint and type checks, and any finding in the test file is sent back.
- **The plan's stubs must fit together:**
  - a stub may import a project name only from its own task or a task it depends on;
  - every name in a signature must be defined, imported, built in, or a standard-library module.

  On the 12 trial plans, 11 fit; d4 T4 uses `'RateTable'` without importing it.
- **Quoted annotations:** a stub written `t: 'RateTable'` declared a different ledger signature from the code `t: RateTable`. That made a task fail its ledger check on formatting alone. The extractor now unquotes forward references, keeping the strings inside `Literal[...]`, so both sides match.

## What makes other systems efficient

Most of it ARK already does:
- **Compact context:** Aider sends signatures, not files, and ARK's ledger does the same.
- **Cheap models for routine work:** ARK has ADR-020 routing.
- **Review before compute:** Devin's interactive plan, ARK's gates.
- **Caps during a run:** ARK has hard limits.
- **Prompt caching:** ARK orders prompts for caching (ADR-010).

AgentCoder's lower overhead (56.9K against 138.2K tokens on HumanEval, [abstract](https://arxiv.org/abs/2312.13010)) comes from short loops between focused roles, with tests run by the system rather than discussed by the model. ARK's structure is the same.

The efficiency ARK can still gain is **catching mistakes before a build attempt**. A failed attempt is the most expensive thing ARK does, because it means a sandbox, a session and a repair. Every check above moves a failure from build time to plan or test time, where it costs one resubmission.

## The five named projects: do they help ARK?

ARK may only use another project's work as a skill: guidance text imported through `ark skills import`, scanned, approved by the user, and unable to add tools, approve anything or change verification (FR-47 to FR-50, ADR-015). The user downloads the source; Claude does not.

| Project | What it is | For ARK |
| :--- | :--- | :--- |
| [icm-architect](https://github.com/RinDig/icm-architect) (Interpretable Context Methodology, [paper](https://arxiv.org/html/2603.16021)) | A skill that turns a workflow into numbered folders and markdown files: folders as the orchestration, markdown as state, context read in layers until there is enough | **No.** ARK orchestrates in code with a state machine and a store, so no model can move a run (FR-55, ADR-002). ARK already loads context in layers: a fixed prompt order, skills loaded on demand, only the ledger entries a task uses. |
| [gstack](https://github.com/garrytan/gstack) (Garry Tan) | Claude Code skills chained Think, Plan, Build, Review, Test. `/plan-eng-review` sets out data flow, edge cases, failure modes and a test matrix; `/qa` drives a browser | **Partly.** `/plan-eng-review`'s failure-mode and test-matrix review is good guidance for ARK's `review` and `plan` stages. Its browser and Bun tooling cannot run inside an ARK skill, and ARK's importer would flag it. |
| [pstack](https://github.com/michael-denyer/pstack-claude) (Lauren Tan's Cursor stack, ported) | A large opinionated set of engineering skills with one entry mode | **Maybe, per skill.** Import only the skills a stage needs and judge them by quality on harder fixtures, as ADR-022 says. Not as a whole. |
| [mattpocock/skills](https://github.com/mattpocock/skills) | Engineering skills: `tdd` (red, green, refactor in vertical slices), `grill-me` (an interview until every decision is settled), `to-prd` (posts a GitHub issue) | **`tdd`: yes**, for build-stage workers: they have ARK's protected tests and a sandbox to run them. **`grill-me`: as an idea only**, because FR-05 caps intake at five questions in one batch. **`to-prd`: no**, because it posts to GitHub. |
| [LLM Wiki](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f) (Karpathy) | A pattern: an LLM compiles knowledge into interlinked markdown pages that it keeps updated (ingest, query, lint) | **Ideas for S4.8, not the format.** The user ruled out a growing markdown file for ARK's experience. S4.8's structured store should take the "compile once, reuse" idea and the lint pass: find contradictions, stale claims and orphan pages. |

### Does ICM load context better than ARK?

The answer comes from ICM's own [SKILL.md](https://raw.githubusercontent.com/RinDig/icm-architect/main/SKILL.md) and [paper](https://arxiv.org/html/2603.16021). Overall, no:
- **Not enforced:** ICM's stage contracts are followed by the agent, and nothing checks them.
- **Not measured:** the paper reports no accuracy or cost comparison. It says there is no controlled comparison with a single prompt, and gives only representative sizes: 42K tokens for one monolithic prompt, against about 5K per stage.
- **ARK checks in code** what a worker may write, what it must provide and what its tests are.

ICM is ahead on two points, and both apply to S4.5's worker briefs:
1. **Declared inputs per stage.** Each stage contract lists exactly which reference files and sections it reads, and one contract plus its inputs stays under about 8,000 tokens. ARK's worker brief has a "Design and Ledger" section whose contents S4.5 decides. Following ICM, it should hold only the design sections for the modules in the task's write-set, plus the verified ledger entries the task uses, not the whole `ARCHITECTURE.md`.
2. **Stable reference apart from working material.** ICM keeps reference material that is the same on every run apart from each run's inputs. For ARK, the project-wide parts are the same for every task: pack guidance, the design overview and the module rules. They should come before the per-task brief, so the prompt cache is shared across tasks. Today the task brief comes before "Design and Ledger". S4.5 should measure prompt size and cache reads per attempt to confirm.

### The other four, from their own documents (2026-12-24)

| Project | What it really does | Better than ARK? |
| :--- | :--- | :--- |
| [gstack](https://github.com/garrytan/gstack) | Claude Code skills that also run things (git, Bun, a browser, a second model's review). `/plan-eng-review` covers architecture, code quality, a test review with a coverage diagram, and performance. `/gstack-ship` runs a **panel of reviewers** on the diff | **Yes, in one place.** The author's own eval: the panel caught 71 of 90 planted bugs (78.9%) against 38 of 90 (42.2%) for one plain review on Claude Opus 5.5, at about 2.4 times the cost. The README warns of home-field bias, because the planted bugs come from gstack's own PRs. **ARK reviews the design but never reviews the code**: tests, lint, types and the integrity lint are all. Its plan reviews "have not shown a measured gain yet", so nothing there beats ARK's design critic. |
| [pstack](https://github.com/michael-denyer/pstack-claude) | A router (`poteto-mode`) over playbooks: reproduce a bug first, delegate the fix, rerun the failing case, independent review; an optional formal-verification skill (TLA+, Lean, Kani) | **No measured results.** ARK already enforces reproduce-first in code: must-fail-first, protected tests, the repair loop. Formal verification is a v1.0+ idea at most. |
| [mattpocock/skills](https://github.com/mattpocock/skills) | `tdd`: one test, one minimal implementation, repeat, at seams agreed first. `grill-me` / `grilling`: rounds of numbered questions, each with a recommended answer, until no question is left. `code-review`: Standards and Spec reviewed by parallel subagents | **Partly.** `tdd` assumes one agent writing both tests and code. ARK separates them (AgentCoder's evidence), and each ARK task is already a thin slice at a planned seam. `grilling`'s recommended answer is ARK's `if_skipped` assumption, but its *rounds* go further than ARK's single batch of at most five questions (FR-05, the user's product rule). `code-review` on two axes is the same gap as gstack's panel. No measured results. |
| [LLM Wiki](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f) | Raw sources (never edited), an LLM-owned markdown wiki, and a schema file. It ingests, queries and lints: contradictions, stale claims, orphan pages, missing pages and cross-references. An index file works up to about 100 sources; then you add search | **No.** No measured results. ARK's S4.8 plan (a structured store, BM25 plus relations, rank fusion, retire by measured benefit) goes further than an index file. **Take its lint list** for S4.8's merge-and-retire pass. |

**The one gap worth building:** a review of each accepted task's code, or of the final project, by a small panel of independent reviewers. ARK would check every finding in code: a finding counts only if the reviewer gives a test that fails on the code. That turns opinion into evidence (FR-55), and the finding goes into the repair loop. gstack's measured gain is the strongest evidence in this note. Measure it on ARK's own fixtures before relying on it.
