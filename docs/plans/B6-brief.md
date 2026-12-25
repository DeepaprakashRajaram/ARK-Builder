# B6 brief: reopen and extend finished projects

Sixth in the beta order ([ADR-026](../decisions/ADR-026-beta-scope.md)); FR-51, S5.3. Branch `b6-reopen-extend`.

## What the user does

A project ARK finished (COMPLETE or INCOMPLETE) can be reopened with a new brief, from its project page. ARK writes a new spec and design for the change. The user approves them at the direction gate, then approves the plan, as for a new project. ARK builds the change on top of the last accepted commit, and hands over again.

## How it works

1. **A reopen is a new milestone (B2).** Reopening marks the finished run's last milestone accepted (`milestone.accepted`), records `project.reopened` with the new brief, and moves the run from COMPLETED or INCOMPLETE back to SPEC. Research is not run again.
2. **The spec keeps what was built.** The spec session gets the earlier spec and the new brief. ARK checks the new spec in code:
   - every earlier criterion is kept with the same id and text, unless it is listed in `changed_criteria` with a reason;
   - the earlier milestones are kept, without any changed criteria;
   - the new criteria are numbered after the earlier ones, and with the changed ones they go in new milestones after the earlier ones.
3. **The design keeps what was built.** The design session gets the earlier design. Every earlier module is kept; new modules may be added. The ledger already protects every earlier interface.
4. **One project, many approvals.** The direction approval of a reopen is marked `extends`. Milestones and their plans are counted from the project's first approval, so earlier plans and tests stay part of the whole project. Each earlier plan is checked against the direction it was approved under.
5. **Earlier tests stay protected and keep passing.** They are protected files, and final acceptance runs every recorded test. A test of a changed criterion is dropped when the user approves the direction, with a recorded ruling, and the new milestone tests that criterion again.
6. **Handover** looks only at events after the reopen, so the README, `EVIDENCE.md` and the label are written again for the whole project.
7. **Dashboard:** a "Reopen with a new brief" form on a finished project's page.
8. **Live trial:** reopen a finished project and add a feature. Every earlier test still passes.

## Exit

- The full check, `prove_tests` with new mutations, a review note, and the live trial to Handover, then a merge.
