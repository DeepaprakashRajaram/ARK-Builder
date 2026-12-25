# B4 brief: the TypeScript pack, then npm packages

Fourth in the beta order ([ADR-026](../decisions/ADR-026-beta-scope.md)); the toolchain is [ADR-028](../decisions/ADR-028-typescript-toolchain.md). It runs on branch `b4-typescript` in two halves, each with its own live trial.

## B4a: TypeScript with no third-party packages

1. **The pack declares its language.** `language = "typescript"` selects:
   - the test runner (`pytest` or `node_test`);
   - the lint and type-check parsers (`biome_json`, `tsc_text`);
   - the ledger reader, the import-boundary reader and the placeholder writer.
   The Python pack is unchanged.
2. **Tools:**
   - Node comes from the locked `nodejs-wheel-binaries`.
   - `typescript` and Biome come from npm tarballs, pinned by `sha512` in `packs/typescript/tools-lock.json`, fetched on the host and extracted in the sandbox offline.
3. **Verifier:**
   - **The test stage:** with node_test, ARK builds the whole command (`node --test --test-reporter=junit --test-reporter-destination=<ARK path> <ARK's file list>`). Test files cannot change ARK's flags.
   - **Results:** junit results are matched against the expected tests, as for Python.
   - **Integrity:** the harness-tampering and startup-file checks gain their Node equivalents. These are `package.json` scripts and `NODE_OPTIONS`, a `--import` preload, and `node_modules` in the candidate.
4. **Ledger:** plans declare TypeScript stubs:
   - exported functions, classes with method signatures, interfaces, and type aliases;
   - signatures written as declarations (`export function add(a: number, b: number): number;`).
   A host-side reader extracts the exported declarations from source with balanced brackets, and normalized signatures must match.
5. **Boundaries:** relative imports (`./`, `../`) and package imports are mapped to the design's modules (`src/<module>/`). Imports the design does not allow are refused.
6. **Tests first:**
   - **Placeholders:** each stub's body becomes `throw new Error("ARK placeholder")`. The trivial variant returns empty values by return type (`0`, `""`, `false`, `[]`, `{}`, or nothing).
   - **Test names:** `c<N>_...` in `test("c3_...", ...)`.
7. **Scaffold template:** `package.json` (`"type": "module"`), `tsconfig.json` (strict, `noEmit`, `erasableSyntaxOnly`, `allowImportingTsExtensions`), `biome.json`, and the scaffold test.
8. **Intake and design:**
   - The pack lists its kinds (library, command-line tool).
   - The design and plan prompts carry the pack's guidance.
   - Modules are directories under `src/`.
9. **Handover:** the README commands are `npm test`, `npx tsc --noEmit` and `npx biome lint`.
10. **Live trial:** a small TypeScript command-line brief, run to Handover.

## B4b: npm packages

1. **Resolve:** `npm install --package-lock-only --ignore-scripts` in a sandbox whose network allows only `registry.npmjs.org`. The lock gives each package's URL and `integrity`.
2. **Vet:** npm registry metadata (age, deprecation, install scripts) and OSV for the npm ecosystem. Flagged transitive packages pause for review, as in B1.
3. **Fetch:** on the host, each tarball is checked against its `integrity`.
4. **Install:** offline, with `npm ci --offline --ignore-scripts` from a cache ARK fills.
5. **Mid-build requests:** as in B1, with the same approval.
6. **Live trial:** a brief that needs one npm package.

## Exit

Both trials reach Handover COMPLETE. `prove_tests` covers each new protection, and the Python pack's tests and trials are unaffected.
