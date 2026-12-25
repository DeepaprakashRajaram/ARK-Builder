# B8 brief: efficiency

Eighth in the beta order ([ADR-026](../decisions/ADR-026-beta-scope.md); [ADR-027](../decisions/ADR-027-harness-goal-and-controls.md) §3). Branch `b8-efficiency`. Built and checked without the plan: live trials wait for the seven-day usage reset.

1. **Cache measurement:** each session's points, prompt tokens and cached tokens are already recorded. ARK totals them by stage, with the share the cache served, on the run page and in `tools/usage_report.py`, which reads every trial folder.
2. **Calibrated estimates:** the plan gate estimates the build from this ARK's earlier built tasks of the same route (median to 80th percentile). It falls back to the defaults with fewer than 5 samples.
3. **Parallel workers:** with 2 workers (the default) or 3, while one task builds, ARK writes the tests of up to `workers - 1` other ready tasks. Builds stay one at a time; two candidates on one branch would need a merge step (later). Threads share the store through `OwnedStore`, which retries a write that lost a race only when it is still right.
4. **A local helper model:** optional, Ollama on loopback, named by `ARK_LOCAL_MODEL`. It answers the scope check first; an unusable answer falls back to Claude.

## Exit

- The full check, `prove_tests` with new mutations, a review note, then a merge. Live runs after the reset: a 3-task plan with independent tasks and 2 workers, and the scope check on a local model.
