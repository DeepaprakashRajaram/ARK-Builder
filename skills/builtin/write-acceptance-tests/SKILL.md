---
name: write-acceptance-tests
description: How to write the acceptance tests ARK protects and verifies a task against. Tests must fail on the current code, use only the task's planned interfaces, and be deterministic and offline.
---

# Write ARK acceptance tests

Your tests decide whether a task is accepted. The worker can read them but never change them, and ARK runs them in a clean offline sandbox. A weak test lets a wrong implementation through; a wrong test blocks a right one.

## Steps

1. **Map criteria to tests.** For each criterion the task satisfies, list the behaviours to check: the normal case, the edges (empty, boundary, too large, wrong type or format), and each documented error. Done when every criterion has at least one test and every edge the spec names has its own test.
2. **Write each test against the public interface** in the task's *provides* (and the *uses* it relies on), with the exact signatures from the plan. Never import private names (`_helper`) or reach into internals.
3. **Name the failure each test catches** before you write it: "fails if empty names are accepted". If you cannot name one, the test checks nothing.
4. **Use independent expected values:** literals from the spec or a worked example, never a value computed the way the code would compute it.
5. **Run the tests on the current code. They must fail.** A test that passes before the task exists proves nothing; ARK sends such tests back once, then flags the criterion. Done when every test fails, and fails for the right reason (missing behaviour, not a typo or import error in the test itself).

## Rules ARK enforces

- **Deterministic:** no real clock, randomness, network, or order dependence. Pass fixed values in; use `tmp_path` for files.
- **Offline:** the sandbox has no network. Never call the internet.
- **Standard tools only:** plain pytest with its built-in fixtures (`tmp_path`, `monkeypatch`, `capsys`, `pytest.raises`, `pytest.mark.parametrize`). No plugins: they are not installed.
- **No skips, xfails or suppression comments.** ARK's integrity lint rejects them.
- **Stable test names:** ARK records the exact test ids (parameters included) and checks them on every attempt. Do not generate test names at runtime.
- **One behaviour per test,** with a name that says it: `test_rejects_empty_name`, not `test_1`.
- **Mock only at the edge** (a slow or external call), never the code under test, and never assert on the mock itself.

## Disputes

If a criterion contradicts another or cannot be tested as written, say so in your summary instead of writing a test that guesses. The user decides.
