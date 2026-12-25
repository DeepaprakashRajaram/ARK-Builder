# Research note: making ARK better with every project it builds

**Date:** 2026-12-23 · **Asked by:** the user, after S4.2 · **Status:** proposal, not in the plan yet

**Sources:** web search summaries, read on 2026-12-23. The papers themselves were not opened, so treat their numbers as the authors' own claims.

## What others do

| Approach | Who | What it keeps | Source |
| :--- | :--- | :--- | :--- |
| Insights from trial and error | ExpeL (AAAI-24) | Successful trajectories, plus natural-language insights distilled from successes and failures; no model training | [arXiv 2308.10144](https://arxiv.org/abs/2308.10144), [code](https://github.com/LeapLabTHU/ExpeL) |
| Reusable workflows | Agent Workflow Memory (CMU/MIT) | Routines mined from past runs, given to later tasks | [arXiv 2409.07429](https://arxiv.org/abs/2409.07429), [code](https://github.com/zorazrw/agent-workflow-memory) |
| Self-evolving skill library | Memento-Skills; CODESKILL | Skills written and rewritten after each task. CODESKILL reports gains on SWE-Bench Verified and Terminal-Bench 2 over no-skill and memory baselines | [arXiv 2603.18743](https://arxiv.org/pdf/2603.18743), [arXiv 2605.25430](https://arxiv.org/abs/2605.25430) |
| Rules from review feedback | "Accumulated behavioral rules" | An instruction file that grows from accepted review comments | [HF papers 2607.13091](https://huggingface.co/papers/2607.13091) |
| Memory that must prove itself | MemOp; REM | Lessons kept only if they measurably help; what to store, recall and forget. Abstract procedures transfer better than raw trajectories | [arXiv 2610.27377](https://arxiv.org/pdf/2610.27377) |
| Verified experience | "Verified Experience and Shared Skills" | Experience accepted only after verification | [arXiv 2612.07455](https://arxiv.org/pdf/2612.07455) |
| Code and knowledge graphs | Codebase-Memory, Graphiti (Zep), Cognee | A Tree-sitter graph of a codebase over MCP; temporal knowledge graphs for agent memory | [arXiv 2603.27277](https://arxiv.org/html/2603.27277), [Graphiti](https://github.com/getzep/graphiti), [Cognee guide](https://www.cognee.ai/ai-coding-agent-persistent-codebase-memory) (vendor) |
| Products | Devin Knowledge; Cursor Memories | Devin suggests knowledge from chat feedback; the user edits it or dismisses it. Cursor generated rules from chats (one guide says this was removed in Cursor 2.1; unconfirmed) | [Devin docs](https://docs.devin.ai/product-guides/knowledge), [Cursor docs](https://docs.cursor.com/context/memories) |

The surveys warn about the same problems: experience banks go stale, fill up with duplicates, and get polluted by failed or wrong runs ([survey arXiv 2608.03392](https://arxiv.org/abs/2608.03392)).

## What ARK already has that most of these lack

- **Ground truth.** A task passes only in a clean sandbox against protected tests, so ARK knows which experience was right. Most memory systems learn from runs that only *looked* successful.
- **A full record.** Every attempt, failure, review, dispute, routing decision, skill use and point is already stored as an event.
- **A safe channel for changing behaviour.** Skills are hash-pinned, scanned and approved by the user (ADR-015, ADR-022), and per-skill results (pass rate, attempts, points) already exist.

## Proposal: an "experience" stage after each project

1. **Retrospective session (lead).** After handover, it reads the project's own record: which tasks needed repairs, what the failure reviews found, disputes, blocked tasks, and slow or costly steps. It writes **lessons**, short procedures in the style of ExpeL and AWM.
2. **Lessons become skill proposals, never silent memory.** A lesson is a new skill or an edit to one. It goes through the existing import scan and the user's approval, so nothing a model or a web page wrote can change ARK's behaviour unseen. This closes the "memory poisoning" path.
3. **Keep only what helps (MemOp/REM).** Each learned skill carries its measured results. One that does not improve pass rate or attempts over a window of tasks is flagged for removal. Old ones are reviewed, not kept forever.
4. **A research knowledge base.** Facts research has verified (package versions, licences, pitfalls, each with link and date) are stored and reused by later research while still fresh. They expire after a set time, which makes research cheaper and more consistent.
5. **Routing calibration.** Attempt outcomes per route and task kind tune the "suggest more lead" rule and its estimates. This is code, not a model.
6. **Project graph (later).** The interface ledger already gives verified signatures within a project. A cross-project graph of modules and packages is worth doing only once there are enough projects to query.

**Honest limit:** none of this makes the model itself smarter. The weights never change. ARK gets better because it gives the model better, verified guidance each time.

## How experience is stored (the user's direction, 2026-12-23)

The user asked that ARK "age like fine wine", with improvement that compounds as it builds more. The user also asked that knowledge not live in a Markdown file that only grows. The design:

- **Structured records in ARK's SQLite store, not prose files.** A lesson holds:
  - its scope (task kind, stack, package, failure pattern);
  - the guidance itself, short and procedural;
  - the evidence that proved it (event ids, the test that passed after it);
  - its measured results (uses, first-attempt passes, attempts, points).

  A fact holds its claim, link, read date and expiry date.
- **Retrieval by scope, not by reading everything.** A session gets only the few lessons that match its task, ranked by proven benefit, within a fixed token budget. Prompt size stays flat as the store grows.
- **Evergreen by rule, in code:**
  - duplicates are merged;
  - a lesson's rank follows its measured benefit;
  - lessons that stop helping are retired;
  - a lesson that keeps helping is proposed as a skill for the user to approve;
  - facts expire.
- **Measured curve.** Pass rate, attempts and points per task, plotted against the number of projects built, are shown on the dashboard. Improvement should compound early and then level off within a kind of project. A new kind restarts the climb. The curve is measured, not assumed.
- **Only verified experience.** Lessons come from outcomes the clean-sandbox verifier confirmed, never from model claims, web pages or benchmark runs.

## Retrieval: the core (the user's requirement, 2026-12-23)

The user asked that retrieval be thorough, getting every related lesson, using algorithms that match the task's requirement text. Retrieval runs in code, with no model, so it is fast, free and repeatable.

1. **Query from the task:** goal and criteria text, task kind, stack, the packages it uses, its write-set paths, and for a repair, the failure text.
2. **Candidates, three ways (for recall):**
   - **facet match:** every lesson whose scope shares the stack, a package, the task kind or a failure code;
   - **BM25** over lesson text and scope, with code-aware tokens (`parse_date`, `parseDate` and `parse-date` all become `parse` and `date`);
   - **one hop in the relation table:** lessons linked to a matched package, failure or lesson.
3. **Ranking:** reciprocal rank fusion of the three lists, weighted by each lesson's measured benefit and freshness. Retired lessons are dropped. Near-duplicates are removed (MMR, maximal marginal relevance), so one theme cannot fill the budget.
4. **Nothing relevant is hidden:** the top lessons go in full within a fixed token budget. Every other match is listed by title, and the session can open it with `load_lesson`, like skills on demand. Prompt size stays flat, and every related lesson is reachable.
5. **Measured:** a labelled set of tasks with their relevant lessons. Recall of all matches (full and listed) must be at least 90%, and the dashboard shows which lessons were offered and which were used.
6. **Paraphrases:** these share no words ("date parsing" and "reading timestamps"). Embeddings would catch them, but need a local model (a new dependency) or an outside service. They are added only if the measured recall shows misses, and only with the user's OK.

## Decisions this needs from the user

- **Cross-project sharing.** ARCHITECTURE §5.3 says projects share nothing. Lessons and the knowledge base would share *distilled* knowledge, never code, between projects. That needs an ADR and the user's OK.
- **No learning from benchmark runs** (benchmark/README rule 4), or the benchmark stops measuring anything.
- **When to build it:** after S4.6, when ARK finishes whole projects and there is something real to learn from. The event record it needs already exists.
