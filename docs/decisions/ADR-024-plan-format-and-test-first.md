# ADR-024: Plan interfaces as stubs, estimates in code, ARK runs must-fail-first

## Status
Proposed (2026-12-23) by Claude with S4.4. It needs the user's acceptance. Refines [ADR-019](ADR-019-interface-ledger.md) and the acceptance-test row of ARCHITECTURE §7.1.

## Date
2026-12-23

## Context
S4.4 turns an approved spec and design into a plan, then writes each task's acceptance tests before the task is built (FR-07, FR-11, FR-53). Three choices shape how much ARK trusts the lead model.

1. **Signature format.** ADR-019 has the lead declare what each task *provides*. ARK later checks the built code against that with its own `ast` extractor. A signature typed as free text would never match the extractor's canonical form, such as `pkg.mod.Item(name: str, size: int = 0)`. Every task would then fail its ledger check for formatting alone.
2. **The usage estimate.** FR-07 asks for an estimated usage range. A model's guess is neither stable nor checkable.
3. **The test writer.** ARCHITECTURE §7.1 gave the acceptance-test session a sandbox, so the model could run its own tests. The must-fail-first rule needs two things: the tests must fail before the task exists, and they must fail for the right reason. A model that runs its tests itself can also report that they fail when they don't.

## Decision
1. **Provides are Python stubs.**
   - For each source file, the plan gives a stub: signatures with type hints and `...` bodies.
   - ARK reads the stub with the same extractor the ledger check uses. A stub with real code in it is refused.
   - The stub is kept, and it also becomes the placeholder module for must-fail-first.
2. **Code computes the estimate.**
   - The estimate is a low-high range per task, from fixed per-route costs measured in S3.4 and S4.1, plus the test session. The route comes from ADR-020's `route_task`.
   - Low assumes every first attempt passes; high assumes every attempt is used. The run's range adds a fixed overhead for scaffold, acceptance and handover.
   - The gate warns when the high end passes the FR-21 defaults (800 points per run, 150 per task).
3. **ARK runs must-fail-first, not the writer.**
   - The writer gets only `submit_tests`. ARK checks each file statically, then runs it in a clean sandbox: the current code plus placeholders made from the stubs, whose bodies raise `NotImplementedError`.
   - Every test must fail. An acceptable failure is the placeholder's `NotImplementedError`, an assertion, or a `pytest.raises` that did not raise. A `TypeError`, `NameError` or `ImportError` means the test is wrong, and a passing test checks nothing; both kinds are sent back with the real output.
   - The writer fixes the file in the same session, within the usual four submissions.

## Alternatives considered

### Free-text signatures, normalised by ARK
- Pros: easier for the model to write.
- Cons: every normalisation rule becomes another place for a declared signature to differ from the built one.
- Rejected.

### The model estimates the usage
- Pros: it knows the tasks.
- Cons: unstable, cannot be checked, and costs plan usage.
- Rejected. The per-route costs can be updated from measured runs instead.

### The test writer runs its tests in its own sandbox (the S3 role table)
- Pros: the writer gets faster feedback.
- Cons:
  - it needs the build-session machinery for a session that only writes one file;
  - the model's claim that the tests fail is the thing that must not be trusted;
  - ARK must run the check anyway.
- Rejected for v0.1. The role table's `has_sandbox` for this session is unused.

## Consequences
- The plan format is tied to Python stubs. Other packs need their own stub reader before their plans can declare interfaces (as ADR-019 already said for extractors).
- The estimate's per-route costs are constants in `app/plan.py`. They should be updated from measured runs in S4.5 and S4.7.
- A task whose criteria are all `manual` gets no acceptance tests. Its record says so (`manual_only`).
- Test files must not contain text that ARK's secret redaction would change. Otherwise the stored, protected file would differ from the file that ran.
