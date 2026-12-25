# ADR-022: Skill cards and how skills are chosen for a session

## Status
Accepted (2026-12-23) by the user, with S4.1. Proposed by Claude; refines [ADR-015](ADR-015-skills.md).

## Date
2026-12-23

## Context
ADR-015 and FR-49 say what a session may get (only skills the user enabled; 5–7 assigned; 2–3 loaded in full; the rest on demand in a fixed order; none for tiny tasks), but not who chooses or from what. Reviewing 55 candidate skills on 2026-12-23 showed two problems:

- Most skill descriptions are written to trigger another tool ("use when the user says…"), not to help a planner choose.
- Many skills only half fit ARK. For example, `find-bugs` tells the model to run `git diff`, which ARK sessions cannot. That fact belongs with the skill, where whoever chooses it can see it.

## Decision
1. **Skill card.** When the user approves an import, ARK stores a card with the skill's content hash. The card holds:
   - the stages it serves;
   - the stacks it fits (`any`, or a pack id such as `python`);
   - a one-line plain summary written at review time;
   - the warnings the import scan raised.

   Planners choose from cards, not raw descriptions. A card is ARK's data, so editing it never changes the skill's hash.
2. **Code rules (deterministic, in `domain/skills.py`).**
   - **Eligible:** a skill is eligible for a session only if its mode for the project and stage is `on` or `required`, the card lists the stage, and the card's stack is `any` or the project's pack.
   - **Required skills** are always assigned, also to tiny tasks, because the user asked for them.
   - **Otherwise a tiny task gets none.**
   - **Count:** other tasks get 5–7, or every eligible skill if fewer than 5 are eligible. Required skills count towards the 7.
   - **Loading:** the first three in the lead's ranking load in full, provided each is within 8,000 tokens. The rest are listed in name order and load on demand.
   - **No powers:** a skill never changes the session's tools, model, effort, limits or verification.
3. **The lead's judgement.** The planning session picks and ranks skills per task, with a reason each, from the eligible cards. ARK's code checks the picks against rule 2 and sends back any that break it. The built-in `plan-tasks` skill says how to choose.
4. **Evidence.** Every assignment and every `load_skill` call is stored as an event. Per-skill results (tasks used, pass rate, points) come from those events.
5. **Where skills live.**
   - ARK's own stage methods ship as data in `skills/builtin/`.
   - Stack-specific skills ship inside their pack, for example `packs/python/skills/`.
   - Imported skills are stored by content hash under `%USERPROFILE%\.ark\skills`.

   All three go through the same scan and hash check.

## Alternatives considered

### Let the lead read every skill's full text and choose
- Rejected: costs tokens on every plan and still picks by trigger phrases.

### Choose skills by keyword match in code
- Rejected: code cannot judge relevance; the lead can, inside code-enforced limits.

### Rewrite imported skills to fit ARK
- Rejected: the copy would no longer be what the user reviewed, and the hash would no longer match the source. Warnings on the card do the same job without changing the skill.

## Consequences
- The import review now also writes the card. That is one more thing for the user to approve, but it is short.
- ARCHITECTURE §7.7's older limits ("at most three per session, at most 20 listed") are replaced by ADR-015's 5–7 / 2–3 rule plus this record.
- Skills for stacks without a pack can be imported now and stay unused until their pack exists.
