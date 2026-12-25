# B4b npm packages: review

Branch `b4b-npm-packages`, reviewed 2026-12-24, merged under the user's standing approval for B1–B12. [Brief](../plans/B4-brief.md), [ADR-028](../decisions/ADR-028-typescript-toolchain.md).

## What was built

- **Resolve** (`verify/npm_packages.py`): a fresh sandbox gets Node and npm from the locked tools wheel, then runs `npm install --package-lock-only --ignore-scripts` with the network open only to `registry.npmjs.org`, and only for that command.
- **The lock:** ARK commits npm's `package-lock.json` and writes the ranges into `package.json`. Every installed entry must be a registry tarball with a `sha512` integrity. Links, bundled copies, aliases and bad paths are refused. `dev` entries (the check tools) and other platforms' optional packages are skipped.
- **Vetting** (`adapters/package_index/npm.py`): each resolved version is checked against npm and OSV. New flags: deprecated, and has an install script, which ARK never runs. Design vetting now covers TypeScript too.
- **Install:** each tarball is fetched on the host and its integrity checked every time it is used. ARK unpacks the tarballs itself into `/workspace/node_modules` at the lock's paths, so npm's install code never runs. This replaces the brief's `npm ci --offline` (ADR-028).
- **Exports:** a sandbox never exports `node_modules`; the real and fake sandboxes and the generated-folder filter all drop it.
- **Mid-build requests:** Node's and tsc's "cannot find package" errors, and TS7016 (no types), become a package request for the package or its `@types` package.
- **Plans** may now list npm packages, as a name and a semver range only.

## Live checks

| Run | Result | Points |
| :--- | :--- | :--- |
| Real-sandbox test | `ms` and `@types/ms` resolved from the registry, unpacked offline; build, lint, `tsc` and the test pass | 0 |
| `durs` (`.ark/s45/20261224T125453Z`) | COMPLETE, 24 of 24 verified; `ms` and `@types/ms` added mid-build with approval | ~113 |

## Found by the trial, fixed (`dbf3a16`)

1. **The design listed its packages only in prose**, so the plan had none. `packages` is now required on every design option (an empty list when there are none).
2. **A package without types failed strict `tsc` three times.** TS7016 now asks for the `@types` package instead of failing the attempt.
3. **`type T = | A | B` did not match its stub.** A leading `|` or `&` is now treated as layout.
4. **The lock's root ranges differed from `package.json`** (`*` against `^2.1.3`), which `npm ci` on the user's machine would refuse. They are now written alike.

## Found in review, fixed before commit

- `lock_named` changed a copy (`as_object` copies), so the root name never changed. The new test failed, and it is fixed. A variant search found no other edit of a copy.
- A requirement line ending in a newline passed after `strip()`. It is now refused.

## Known limit

- npm's full registry document for a very large package (such as `@types/node`) can exceed the 32 MB read cap. The package then shows at the gate as "could not be checked", not as a block.

## Commands

- `tools/check.py` (final, on the branch): exit 0, 1,764 passed, 1 skipped, 53 deselected.
- `tools/prove_tests.py`: all 202 caught (19 new for B4b).
- Real-sandbox test: 1 passed. `sbx ls` is empty afterwards.
