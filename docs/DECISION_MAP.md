# Decision map

Follows the `wayfinder` method: an index of what is decided, what is open and what is still unclear. It is kept as a local file because the project has no issue tracker yet. The questions below need the user's own answers, so each carries a recommendation but has not been resolved on their behalf.

## Destination

A specification and plan that can be built without further design decisions, ending in ARK v0.1: a paragraph in, a researched, designed and verified Python project out, all from a local dashboard.

## Open: needed before Phase 0

All five Phase 0 questions (D1–D5) were answered by the user on 2026-12-17 and recorded below.

## Open: decided later, with evidence

| ID | Question | Decided at | Evidence |
| :--- | :--- | :--- | :--- |
| **D6** | Which sandbox backend? | S0.2 | The ADR-003 conditions |
| **D7** | Is Haiku 5.5 good enough to be the coding worker? | S2.5 | Points per *solved* task, rescues included |
| **D8** | Can a free model also be a coding worker? | S2.6 | The same fixtures, plus its daily limits and privacy terms |
| **D9** | Are the v0.1 targets and the default limits of 800 and 150 points right? | S2.5 | Measured usage and success rate |
| **D10** | Is the free helper worth turning on, and which provider? Gemini's free tier may use what it is sent for training. | S2.6, by the user | What it saves, against what it sees |

## Decided by the user

| Date | Decision | Recorded in |
| :--- | :--- | :--- |
| 2026-12-17 | A local dashboard is the main interface, rather than a command line | [ADR-014](decisions/ADR-014-dashboard.md) |
| 2026-12-17 | Several projects can be in progress, and switching between them must be safe | PRD FR-40 to FR-42 |
| 2026-12-17 | ARK must cost nothing beyond the existing Claude Pro plan | [ADR-005](decisions/ADR-005-model-access.md), [ADR-018](decisions/ADR-018-plan-limits.md) |
| 2026-12-17 | Sonnet 5.5 leads, with lighter Claude models and free models as workers | [ADR-017](decisions/ADR-017-model-roles.md) |
| 2026-12-17 | Skills, autonomous research and architecture selection belong in the first release | [ADR-015](decisions/ADR-015-skills.md), [ADR-016](decisions/ADR-016-research-and-design.md) |
| 2026-12-17 | **D1:** Yes — Docker Sandboxes (`sbx`) approved for the S0.2 spike | S0.2, [ADR-003](decisions/ADR-003-sandbox-backend.md) |
| 2026-12-17 | **D2:** Yes — ARK may use up to 80% of each five-hour limit and 70% of each week | S0.3, [ADR-018](decisions/ADR-018-plan-limits.md) |
| 2026-12-17 | **D3:** Yes — first scope is new Python CLI tools and libraries, then TypeScript and HTTP APIs | S0.4, PRD §1 |
| 2026-12-17 | **D4:** Yes — private GitHub remote (user will create the remote repository) | S0.1, IMPLEMENTATION_PLAN §6 |
| 2026-12-17 | **D5:** Yes — briefs and generated code may be sent to Claude under the Pro plan | S0.3, [ADR-005](decisions/ADR-005-model-access.md) |

## Decisions so far

Stage 2 was approved on 2026-12-17. All ADRs are **Accepted** except [ADR-003](decisions/ADR-003-sandbox-backend.md) (awaits S0.2) and [ADR-005](decisions/ADR-005-model-access.md) (awaits S0.3). See the [decision index](decisions/README.md).

## Not yet specified

- How to support repositories ARK did not create: what may be changed, and whose tests count.
- How to judge quality that tests do not capture, such as readability and usability.
- What a web-application acceptance test looks like on a 4 GB sandbox.
- Whether ARK itself will be published, and under what licence.

## Out of scope

Mobile and desktop apps, local models, multi-user or hosted operation, deployment and parallel writers. The PRD shows [where each part of the original vision lands](../PRD.md#where-each-part-of-the-original-vision-lands). Reasons and conditions for return are in [RESEARCH_REVIEW §6](RESEARCH_REVIEW.md#6-disposition-of-the-research-recommendations).
