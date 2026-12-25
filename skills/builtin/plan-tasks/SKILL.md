---
name: plan-tasks
description: ARK's planning method. Split the approved design into small ordered tasks with write-sets and interfaces, mark each routine or hard, write each worker's instructions, choose its skills, and justify every package.
---

# Plan the tasks

Each task is built by one model session that sees only its own instructions, the design, the ledger entries it uses and a snapshot of the code. What you do not write down, the worker cannot know.

## Steps

1. **Cover the spec.** Every criterion is satisfied by at least one task. Done when you can point from each criterion to a task.
2. **Size each task** so one session can finish it: usually one to three files, a test cycle of its own, an outcome a reviewer could accept or reject on its own. Fold setup and config into the task that needs them.
3. **Write the interfaces.** For each task:
   - *provides:* the exact names and signatures later tasks will use (`def parse(text: str) -> Config`);
   - *uses:* the exact names and signatures it needs from earlier tasks.

   A name used later with a different signature is a bug in the plan.
4. **Write the write-set:** the exact files the task may create or change. Tests are not in it; they are written separately and protected.
5. **Order the tasks** so every *uses* comes from an earlier task. Prefer early tasks that prove the riskiest part. A large mechanical change goes expand, migrate in batches, then contract.
6. **Mark routine or hard, with a reason.** Hard: changes an interface other tasks use, or needs judgement the instructions cannot carry. Routine otherwise. ARK routes from your mark and the ledger.
7. **Write the worker's instructions:** the goal in one sentence, the files, the signatures to implement, the exact values the spec pins, and the edge cases that matter. Leave out how to write ordinary code. Done when a capable engineer who never saw the spec could write exactly one reasonable thing.
8. **Assign skills** (below).
9. **Justify each third-party package:** what it does that the standard library cannot, its version, and the research link showing it is maintained. No package without a reason.

## Assigning skills

You choose from the skill cards ARK lists as enabled for each task's stage. ARK's code enforces the limits; you judge relevance.

- **Tiny task** (one file, simple change): assign none. Required skills are added by ARK anyway.
- **Otherwise assign 5 to 7, ranked.** The first three load in full, so put the most useful first. The rest are listed and loaded only if the worker needs them.
- **Give each a one-line reason** tied to this task ("pytest-patterns: the task adds parametrized edge-case tests").
- **Prefer specific over general.** A skill for this stack and this kind of work beats a broad one.
- **Read the card's warnings.** Do not assign a skill whose warning conflicts with the task, such as one that needs git for a worker without git.
- **Never invent a skill** that is not on the list. ARK sends the plan back if you do.

## Rules

- **Exact over vague.** No "TBD", "handle errors appropriately" or "add tests". Name the case.
- **Proportion.** A plan longer than the code it describes has written the code instead. Use signatures and values, not bodies.
- **No task depends on a later task.**
