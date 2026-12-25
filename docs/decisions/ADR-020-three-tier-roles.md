# ADR-020: Three-tier model roles (Opus, Sonnet lead, Sonnet workers, Haiku)

## Status
Accepted (2026-12-22) by the user; Haiku routing rules approved by Claude.

## Date
2026-12-21 (updated 2026-12-22)

## Context
S2.5 Part B showed that writing a full 7-section Sonnet brief from scratch (`22.30 pts`) cost more than Sonnet solving all six tasks directly (`15.10 pts`). Part C tested `effort` forwarding, `sonnet_medium` (`13.75 pts`), `haiku_direct` (`1.11 pts`, 6/6 solved), and `haiku_short_brief` (`14.62 pts`, 6/6 solved). With a single Claude Pro plan, paying Sonnet to write long prose briefs for Haiku defeats the cost advantage of Haiku.

## Decision
1. **Opus:** only architecture decisions, security design, tricky bugs, and final review of risky changes (`git diff main...HEAD`). Opus **never** implements and **never** does product research.
2. **Sonnet lead:** research, planning, and giving workers proper understanding of the code and task (not briefs from Opus).
3. **Sonnet workers:** the **default coders**, up to **3 in parallel** ([ADR-021](ADR-021-parallel-haiku-workers.md); replaces FR-20's one-sandbox limit).
4. **Haiku:** only for small, clear tasks where it cannot hallucinate, run directly (`haiku_direct`, no extra Sonnet brief-writing session).
   - **Haiku routing rules (approved by Claude):** route to Haiku only when **all** hold:
     - single file in the write-set;
     - exact spec / signatures already present in the task & interface ledger (no Sonnet brief needed);
     - existing tests verify the result automatically;
     - no interface change used by other modules and no multi-file refactor.
   - Anything else defaults to a **Sonnet worker**.
   - **Escalation on failure:** on a Haiku failure, the **second attempt goes directly to a Sonnet worker**, given Haiku's last failed command output (no separate failure-review session).
   - **Evidence logging:** every routing decision and its outcome is recorded so the rules can be widened later with evidence.
5. **No direct model-to-model messaging:** all handoffs pass through ARK as stored documents ([ADR-019](ADR-019-interface-ledger.md)).

## Consequences
- Avoids the Sonnet brief-writing tax measured in S2.5 Parts B and C.
- Sonnet workers handle default implementation and multi-file refactors; Haiku captures ~12× savings on well-specified single-file tasks.
- Final Haiku routing rules are recorded and every routing decision + outcome is logged for future evidence-based tuning.

## Implementation notes (S3.4, 2026-12-23)
Recorded by Claude while building the repair loop (`app/routing.py`, `app/repair.py`); the decision above is unchanged.
- **Interfaces and refactors:** a task that changes an interface other tasks use goes to the lead (ARCHITECTURE §7.1). A multi-file refactor goes to a Sonnet worker, as the Consequences above say, not to the lead.
- **What escalation carries:** on a Haiku failure the Sonnet worker gets ARK's verifier record of the failure and the last failed `run` output from Haiku's session. Every later attempt gets the same record; only a worker failure adds a lead review.
- **Effort:** every session's effort comes from `role_config(kind)`. The lead works at high effort on the task's last allowed attempt, including after the user raises the limit.
- **Disputed tests:** a dispute pauses the run and does not use an attempt. The user rules once per test (keep, correct or drop); the tool refuses a second dispute of a test already ruled on, so disputes cannot be used to dodge attempts.
