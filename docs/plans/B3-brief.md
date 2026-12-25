# B3 brief: handover, dashboard controls, per-task skills

Third in the beta order ([ADR-026](../decisions/ADR-026-beta-scope.md), [ADR-027](../decisions/ADR-027-harness-goal-and-controls.md)). It runs on branch `b3-handover-controls` after B2 is merged, under the user's standing approval.

## Exit criteria

- **One status per criterion:** every criterion has exactly one of `verified`, `failed`, `manual` or `unverified` (FR-31).
- **Incomplete runs are labelled:** any blocked or skipped task makes the run `INCOMPLETE`, in the dashboard and in `EVIDENCE.md`.
- **Documented commands work:** the commands in the README run in a clean sandbox (S4.6).
- **Model choice takes effect:** a model chosen per role is used by the next session of that role.
- **Skills per task:** each built task carries the skills the plan assigned it, checked by ADR-022's rules.

## What is built

1. **Handover** (`app/handover.py`, in the Handover state).
   - **Files ARK writes and commits:**
     - `README.md` (what it is, install, the pack's run and test commands);
     - `EVIDENCE.md`;
     - the research brief, if there was one.
   - **What `EVIDENCE.md` holds for each criterion:**
     - its status (FR-31), mapped from final acceptance: passed is `verified`, failed is `failed`, manual is `manual`, and unverified or not built is `unverified`;
     - the check command, its exit code, the tool versions, the commit checked, and the skills used.
   - **The run's label:** `COMPLETE` or `INCOMPLETE`.
   - **The FR-32 statement:** no person has reviewed the code, and running it on the host is the user's decision.
   - **The run ends:** `HANDOVER_COMPLETE` or `HANDOVER_INCOMPLETE`.
   - **A check before the end:** the README's test command runs in a clean sandbox.
2. **A readable hand-off from the store:** "Where things stand", per milestone and task, shown on the project page. It is generated from the store, never a shared file agents write (ADR-027 §1).
3. **Model per role:**
   - **Storage:** project settings for the lead, worker and light worker models, kept in the store (a schema step) and validated against the known model list.
   - **Effect:** every session reads them through `RoleModels`. A change applies to the next session, and the plan gate's estimate shows the models in use.
   - **Dashboard:** a form on the project page.
4. **Worker count:** a project setting of 2 by default, or 3. It is stored now; B8 makes it run workers in parallel.
5. **Skills per task** (left out of S4.4):
   - the plan schema gains `skills` per task, as ranked picks with reasons;
   - `check_plan` validates them with `assign_skills` against the build stage's enabled cards;
   - `repair_task` carries the assignment, so the worker's brief loads them.

## Not in B3

- Parallel workers (B8).
- The browser UI beyond the project-page form, model and worker settings, and hand-off view.
