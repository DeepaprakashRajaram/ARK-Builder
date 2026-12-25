# B2 Milestones: review

Branch `b2-milestones`, reviewed 2026-12-24 before the merge, under the user's standing approval for B1–B12.

## What was built

- **Spec:** a spec lists `milestones` (a name and its criteria). Milestones are required above 25 criteria, and a spec may have up to 400 criteria.
- **One milestone at a time:** each milestone is planned, gated and accepted in turn.
  - Accepting milestone N records `milestone.accepted` and returns the run to Planning.
  - The next plan gets the earlier milestones' provided names and task IDs, may not reuse those IDs, and covers only its own criteria.
- **Tests carry over:** whole-project checks (acceptance, integration repair, regression tests) use every milestone's tasks. Each task expects the tests of all done tasks.
- **Packages and commands:** a later milestone's new packages, or new console commands, are committed into the existing project.

## Live trial (kvstore, `.ark/s45/20261224T070449Z`)

The spec had 27 criteria in 2 milestones: the library (T1, T2) and the command line (T3, T4). The run reached **Handover with 27 of 27 passed**, for about 154 points.

## Bugs the trial found, all fixed with tests

| # | Bug | Fix | Commit |
| :--- | :--- | :--- | :--- |
| 1 | A criterion listed by two tasks was tested in the first, which could not pass without the second's file | `owned_criteria`: the last task in build order owns it; earlier test sessions may not test it | `a6e1213` |
| 2 | A dispute naming two tests ("a and b") dropped neither | `ruled_test_names` applies a ruling to every test it names | `a6e1213` |
| 3 | `from kvstore.store import Store` in `__init__.py` was "declared symbol missing"; three correct attempts failed | `resolve_reexports` in the ledger check and the build's ledger record | `1cf66de` |
| 4 | A test needed a `[project.scripts]` entry, but `pyproject.toml` is ARK's and plans could not declare one | Plans list `scripts`, each checked to point at a provided function, and the scaffold writes them | `546fa32` |

## Checked by hand

- **Losing work:** a later milestone's lock or commands are committed through `validate_export` onto the current tip. A crash before the commit leaves the tip unchanged, and the step reruns.
- **Event reuse:** the scripts commit reuses `packages.locked`, which nothing reads.

## Commands

- `uv run --offline python tools/check.py`: exit 0, 1,666 passed, 1 skipped.
- `uv run --offline python tools/prove_tests.py`: exit 0, all 160 mutations caught, including 6 new B2 ones.
