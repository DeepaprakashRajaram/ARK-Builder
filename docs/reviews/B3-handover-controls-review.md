# B3 Handover, dashboard controls, per-task skills: review

Branch `b3-handover-controls`, reviewed 2026-12-24 before the merge, under the user's standing approval for B1–B12. Brief: [B3-brief.md](../plans/B3-brief.md).

## What was built

- **Handover** (`app/handover.py`), in three recorded steps:
  1. ARK writes its marked block of `README.md` (text outside the block is kept) and `requirements-dev.txt` (the pack's tool pins), and commits them.
  2. That commit is checked in a clean sandbox with the pack's commands.
  3. ARK writes `EVIDENCE.md` and the run ends `COMPLETE` or `INCOMPLETE`.
- **What `EVIDENCE.md` holds:**
  - one FR-31 status per criterion;
  - the checks run, with each command and exit code;
  - tool versions, skills used, and the commit checked;
  - the FR-32 statement that no person has reviewed the code.
- **When a run is INCOMPLETE:** a blocked or skipped task, a criterion that is not verified or manual, or a failed clean check.
- **Project page:** "Where things stand", built from the store (ADR-027 §1), plus the handover's label and statuses.
- **Models per role and worker count:** set per project (migration 4, removed by "Forget project") and checked against the known models. `next_step` reads them before every step, and the plan gate shows the models in use. The worker count is stored for B8.
- **Skills per task:**
  - **The plan:** lists the lead's ranked picks. ARK checks them with `assign_skills` as each worker would get them: a light-worker task gets only required skills, and bad picks are sent back.
  - **The worker:** gets its task's picks. If the user turns a skill off after the gate, the task keeps only the required ones.
  - **`review-failure`:** now reaches the lead's failure review. Before this change it reached no session.

## Live checks

| Run | Result | Points |
| :--- | :--- | :--- |
| kvstore, Handover step only (`.ark/s45/20261224T070449Z`) | COMPLETE, 27 verified; clean check passed in the real sandbox | ~0 more |
| wordstats, fresh (`.ark/s45/20261224T091033Z`) | COMPLETE, 18 verified; T2 (hard) got the lead's 6 skills, 3 in full, in rank order; T1 (light) got none | ~89 |

Found and fixed: each criterion repeated the long sandbox command (`02a6678`); it now points at the test stage.

## Checked by hand

- **Losing work:** each handover commit goes through `validate_export`. `accept` refuses a folder with user edits and swaps the tip only if it is still the expected one. A crash or a sandbox outage repeats only the unfinished step (tested).
- **Known limit:** the README commands are the user's equivalents of the pack's sandbox commands. ARK runs the sandbox ones; it cannot run `pip install -e .` offline.

## Commits

`8dec3f1` handover · `a067a94` settings · `ea16d94` skills per task · `02a6678` evidence fix · `1468653` mutations

## Commands

- `uv run --offline python tools/check.py`: exit 0, 1,686 passed, 1 skipped.
- `uv run --offline python tools/prove_tests.py`: exit 0, all 171 mutations caught, 11 of them new for B3.
