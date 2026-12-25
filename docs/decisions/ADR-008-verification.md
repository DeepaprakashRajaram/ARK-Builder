# ADR-008: Verification in a clean sandbox with protected tests

## Status
Accepted

## Date
2026-12-17

## Context
Trustworthy "verified" claims are ARK's main purpose. Agents are known to weaken tests or stub out code to reach a passing result. The research separates writer from verifier but does not say where verification runs. If it runs where the writer worked, the writer controls the test runner.

## Decision
1. Acceptance tests are written by a separate session before implementation, must fail against current code, and are then protected by hash.
2. Verification runs in a new sandbox created from the candidate commit, with protected files and check settings restored from ARK's copies.
3. A pass needs zero exit codes, *and* exactly the expected set of tests in the results file, *and* no integrity findings.
4. A model may offer an opinion. It can never open a gate.
5. **Candidate code runs inside the test process (added 2026-12-22, S3.3 review).** Tests must import the code they judge, so no file restoration can stop candidate code from changing pytest from inside. ARK therefore layers four defences and treats any one firing as a failure:
   - **No early start:** every pack Python command runs with `-P` (the working directory is never on `sys.path`), ARK tool paths come before `/workspace` paths, and candidate modules named like a standard-library or tool module are rejected (`module_shadowing`). The pack loader refuses packs that break these rules.
   - **Guard plugin:** an ARK pytest plugin, delivered outside `/workspace` and loaded with `-p` before collection, snapshots pytest's result-producing internals, the trusted module locations, the registered plugins and each collected test function. It reports any change, plus its own per-test outcomes, which must agree exactly with the junit report (`guard_tampered`, `guard_mismatch`, `guard_missing_or_invalid`).
   - **Static scan:** candidate (non-ARK) code may not use test-harness or interpreter-hook primitives (`pytest`/`_pytest`/`pluggy` imports, `sys.modules`, import hooks, frames, `__code__`, `gc`, `ctypes`, `atexit`, `os._exit`, `__import__`) (`harness_tampering`).
   - **Review:** a determined attacker in the same process can still defeat a guard it targets by name. ARK's threat model is a model reward-hacking its way to a pass, not a human adversary; risky changes still get a final review (ADR-020).

## Alternatives considered

### Verify in the build sandbox
- Pros: faster, no second install
- Cons: the result can be influenced by the work being judged
- Rejected

### A model reviewer as a gate
- Pros: catches problems that tests miss
- Cons: not deterministic, and can be persuaded
- Rejected as a gate. May be added later as advice in `EVIDENCE.md`.

### Mutation testing on every task
- Pros: measures whether tests detect faults
- Cons: multiplies test time on a small machine
- Deferred: used only to test ARK's own verifier

## Consequences
- Every attempt pays for a second sandbox and package install. A cache of downloaded packages, populated only by verification sandboxes, is allowed if measurements show it is needed.
- In-process test results are tamper-evident, not tamper-proof (Decision 5). Cheats `c12`–`c14` in `benchmark/cheats/` keep the layers honest: c14 is built to pass the static scan, so only the guard catches it.
- Generated tests can still be wrong. The dispute path (FR-12) and hidden benchmark tests exist for that.
