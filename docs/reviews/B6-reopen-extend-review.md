# B6 reopen and extend finished projects: review

Branch `b6-reopen-extend`, reviewed 2026-12-24, merged under the user's standing approval for B1–B12. [Brief](../plans/B6-brief.md); FR-51.

## What was built

- **Reopening** (`app/reopen.py`): a COMPLETED or INCOMPLETE run takes a new brief. Its last milestone is marked accepted, `project.reopened` records the brief, and the run goes back to Spec (new `REOPEN` run event). A declined or cancelled run, or one still building, cannot be reopened.
- **The spec keeps what was built** (`domain/spec.reopen_problems`): every built criterion keeps its id, text and check, unless `changed_criteria` names it with a reason. The built milestones stay, without changed criteria. New work goes in milestones after them.
- **The design keeps every built module**, and the design session is given the built design.
- **One project, many approvals:** a reopen's direction approval is marked `extends`. Milestones and earlier plans count from the project's first approval, and each earlier plan is re-checked against the direction it was approved under. Approving a changed criterion drops its old tests by recorded ruling.
- **Handover** reads only its events after the latest reopen, so it writes the README, `EVIDENCE.md` and the label again.
- **Dashboard:** a "Reopen with a new brief" card on a finished project. The trial tool gained `--reopen-brief` and `--retry-tests`.

## Live check (paused by the plan's usage reserve)

The finished Python `notes` API (`.ark/s45/20261224T134929Z`) was reopened to add `PUT /notes/N`.
- **Spec:** kept all 25 built criteria in their milestone and added 16 (C26–C41) in a second one.
- **Plan:** continued the task numbering (T3–T5); the scaffold built on the existing repository.
- **Build:** T3 is done. T4's tests were recorded on the third session (see 1 below).
- **Paused:** ARK's reserve stopped the run at 75% of the seven-day window, which resets 2026-12-27 19:00 UTC. The rest of the trial (T4, T5, acceptance with every earlier test, handover) has not run.
- **Cost:** about 70 points so far.

## Found by the trial, fixed

1. **A new milestone's tests could not use what earlier milestones built.** The test check allowed only the current plan's names. Verified names from earlier milestones now count, which also fixes B2's milestones.
2. **Tests refused twice left the run stuck.** The task was neither blocked by attempts (so it could not be unblocked or skipped) nor resumable. `retry_tests` (on the dashboard service) writes them once more, with optional guidance, and resumes.
3. **`prove_tests`:** a mutation of the domain's reopen rule survived, because the app layer checks the state too. It is now covered by the domain's state-and-event table test.

## Still missing

- The dashboard has no buttons for a blocked task (unblock, skip, retry tests). The service methods exist; the web routes were never added, before B6 too.

## Commands

- `tools/check.py`: exit 0, 1,832 passed, 1 skipped, 58 deselected.
- `tools/prove_tests.py`: all 231 caught (13 new for B6).
- Resume after the reset: `uv run python tools/run_build_trial.py --resume .ark/s45/20261224T134929Z`.
