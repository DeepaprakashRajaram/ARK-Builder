# B1 review: project packages

Branch `b1-project-packages` from `main` `e316365`, built by Claude under the user's standing approval for B1–B12 ([brief](../plans/S4.9-brief.md), [ADR-026](../decisions/ADR-026-beta-scope.md)). Resolver: pip inside the sandbox (the user's choice).

## Exit criteria

- **A brief that needs one approved package completes:** the live trial `csvtable` (needs `tabulate`) reached Handover: 21 criteria passed, 1 unverified (`.ark/s45/20261224T053744Z`, about 125 points).
- **An unapproved package or a different hash fails closed:**
  - `test_unsafe_report_entries_are_refused` (a non-registry URL, http, a source distribution, no hash);
  - `test_a_truncated_report_is_refused_not_parsed`;
  - the offline install's `--require-hashes`;
  - `test_a_missing_package_pauses_for_the_user_without_using_an_attempt`.
- **Network only in the install window, registry domains only:** `test_resolving_opens_the_registry_only_for_the_resolver_and_closes_it`.

## What was built

- **`verify/project_packages.py`:**
  - resolve in a sandbox whose network allows only the pack's `registry_domains`, using pip's dry-run report, wheels only;
  - exact pins from the report;
  - the lock, in the tools-lock format, so `fetch_wheelhouse` downloads and hash-checks it on the host;
  - an offline install into `/tmp/ark-deps`.
- **The pack's `[packages]` section.** Tests and types see `/tmp/ark-deps` after ARK's tools. The verifier, the build sandboxes and the fail-first runner install the project's wheels.
- **The scaffold:**
  - resolves and vets every package, direct and transitive;
  - asks the user through a package approval when one is flagged;
  - commits `requirements.lock` (exact hashed pins) and `pyproject.toml` (the plan's ranges).
- **Mid-build requests.** A failed verification whose cause is a missing third-party module discards the candidate without using an attempt and pauses for the user. Approve resolves the package and adds it in an ARK commit, through the export validator. Request changes tells the worker to build without it. Stop cancels the run.

## Found by the live trial, fixed

1. **The design used `tabulate` without listing it.** The plan therefore had no packages, and T1's three attempts failed on an import the worker could never fix. This led to the mid-build request flow above, and the design prompt now asks for every package the chosen option imports.
2. **The resolver's report was cut at the sandbox's 8 KB output default.** It is now read with a 4 MB cap and refused if still truncated. A failing resolver is tried three times, and `retry_package_request` starts again.
3. **ARK wrote the exact pin into `pyproject.toml`.** T2's worker rightly disputed a spec test that wanted `tabulate>=0.9`. `pyproject.toml` now declares ranges, and the lock pins.
4. **A dropped test stayed expected in later tasks and in final acceptance** (variant). Drop rulings now apply everywhere.
5. **A criterion whose only test was dropped counted as failed** ("no tests"), so T2 could never pass. It is now unverified, everywhere.
6. **The dropped test still ran.** `--deselect` needs pytest node ids, and ARK records junit ids; `pytest_node_id` maps them.
7. **ARK's own package commit built a `ValidatedTree` directly.** A guard test caught it, and the commit now goes through the export validator.

Each fix has a test that fails without it.

## Not done

- **npm packages:** B4.
- **GPU wheels.**
- **Separate import and distribution names.** A mid-build request uses the module name as the package name, so `yaml` would not map to `PyYAML`. Listing packages in the design avoids that.
- **The trial's `pyproject.toml` still shows the old exact pin.** It was committed before fix 3.

## Commands

- `tools/check.py`: exit 0, 1640 passed, 1 skipped.
- `tools/prove_tests.py`: exit 0, all 154 mutations caught.
