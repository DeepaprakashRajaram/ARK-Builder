# B4a TypeScript pack (no third-party packages): review

Branch `b4-typescript`, reviewed 2026-12-24, merged under the user's standing approval for B1–B12. [Brief](../plans/B4-brief.md), [ADR-028](../decisions/ADR-028-typescript-toolchain.md). npm packages (B4b) follow on their own branch.

## What was built

- **`packs/typescript`:**
  - Node 24 from the already-locked `nodejs-wheel-binaries` wheel;
  - TypeScript 7.1.2, Biome 2.6.12 and `@types/node` 24 as integrity-locked npm tarballs, fetched once on the host and unpacked offline;
  - strict `tsc` (`erasableSyntaxOnly`), and `node:test` on `.ts` files by type stripping.
- **The verifier picks parsers by format:**
  - Node junit, with ids in pytest's dotted form; a skipped test counts as not run;
  - Biome JSON and `tsc` text.
  - ARK builds the whole `node --test` command; dropped tests become skip patterns.
  - A candidate may not ship `node_modules`.
- **TypeScript checks** (`verify/typescript.py`, `ts_integrity.py`): exports and normalized signatures, re-exports, imports, comments, placeholders, ledger, boundaries, and cheating patterns (`@ts-ignore`, `skip`/`only`/`todo`, empty `catch`).
- **The stages:**
  - one build wiring per pack, picked by the run's language;
  - the scaffold names `package.json` and writes a layout test;
  - the test session gets TypeScript rules and checks, and merges placeholders export by export;
  - the prompts, the worker's commands and the build ledger follow the language;
  - Node's config files are protected.

## Live checks

| Run | Result | Points |
| :--- | :--- | :--- |
| Real-sandbox pack test | The template passes; a type error, a lint error, a failing test and an `enum` each fail | 0 |
| `tally-ts` (`.ark/s45/20261224T103125Z`) | Handover: 24 verified, 1 unverified (INCOMPLETE, honestly labelled) | ~72 |

Found and fixed (`74406bc`):
- **Ledger mismatch:** a trailing `;` inside a type's braces failed a correct attempt. Object members now normalize alike.
- **Test rules:** T3's test asserted `package.json` had no devDependencies, which ARK's template lists. The worker disputed it, the test was dropped, and the test rules now say what ARK's `package.json` holds.

## Checked by hand

- **Losing work:** the change adds no new commits or folder writes, and the handover is unchanged.
- **Outside access:** the tools come only from `registry.npmjs.org` over https, matched by integrity, and no package script runs.

## Commands

- `uv run --offline python tools/check.py`: exit 0, 1,710 passed, 1 skipped.
- `uv run --offline python tools/prove_tests.py`: exit 0, all 183 mutations caught, 12 of them new for B4a.
