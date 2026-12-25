# ADR-028: The TypeScript toolchain

## Status
Accepted (2026-12-24) under the user's standing approval for B1–B12: official, pinned, hash-checked downloads only. Implements B4 of [ADR-026](ADR-026-beta-scope.md).

## Date
2026-12-24

## Context
- **The sandbox:** `sbx` sandboxes start from a kit (`docker.io/sbx/shell`, pinned by digest), not from any Docker image. So a Node image cannot replace the kit.
- **Node is already locked:** the Python pack's tools lock pins `nodejs-wheel-binaries 24.19.0` by SHA-256, because basedpyright needs it. That wheel ships Node 24.19.0 and npm 11.17.0.
- **A probe in a real sandbox (2026-12-24):** after an offline wheel install, `node --test` ran a `.ts` test with Node's built-in type stripping and wrote a junit report. ARK's verifier already reads junit.

## Decision
- **Node:** from `nodejs-wheel-binaries`, installed offline into `/tmp/ark-tools` with `--require-hashes`, like the Python tools. There is no new download source and no separate kit.
- **Tests:** Node's built-in runner (`node --test`) on `.ts` files, using Node 24's type stripping, with the junit reporter. There is no test framework dependency.
  - **Test names:** start with `c<N>_`, as in Python.
  - **Hardening:** ARK passes the reporter and file list. A test file cannot change them, because ARK sets every flag on the command line.
- **Type check:** `tsc --noEmit` with `strict`, from the `typescript` npm package.
- **Lint:** Biome (`@biomejs/biome` and its Linux x64 binary package): two packages with no dependency tree. ESLint's tree of about 100 packages is rejected.
- **Tool packages:** fetched on the host from `registry.npmjs.org` and checked against the `sha512` integrity pinned in the pack's tools lock. They are extracted into the sandbox offline.
- **Project packages (B4b):** resolved with the tools wheel's npm (`install --package-lock-only --ignore-scripts`) inside a sandbox whose network allows only the registry. That reads package metadata only.
  - **The lock:** ARK commits npm's `package-lock.json` and writes the requested ranges into `package.json`'s `dependencies`. Every package ARK installs must be an `https://registry.npmjs.org` tarball with a `sha512` integrity. Links, bundled copies and aliases are refused.
  - **Not installed:** entries only the check tools need (`dev`), which come from the pack's own lock, and optional packages for other platforms.
  - **Vetting:** each resolved version is checked against the npm registry and OSV: unknown, stale, vulnerable, deprecated, or with an install script.
  - **Install:** ARK fetches each tarball on the host and checks its integrity every time. ARK unpacks the tarballs itself into `/workspace/node_modules`, at the paths the lock gives, with no network. `node_modules` is never exported from a sandbox.
  - **Changed from the first plan:** `npm ci --offline` would run npm's own install code and need npm's cache format. ARK's unpacker is the one already used for the tool packages, and runs no package code.

## Alternatives considered
- **A saved `sbx` template with Node installed:** faster to start, but it is an image ARK did not pin, and every sandbox would depend on it. This may come later as a cache (HANDOFF note), keyed by the same hashes.
- **Vitest or Jest:** large dependency trees for what `node:test` already does.
- **Bun or Deno:** one binary each, but neither is already locked, and both test and type-check differently from what most TypeScript projects use.

## Consequences
- **Install scripts never run (B4b).** A package that needs one, such as a native addon, may not work; the vetting flags it before the gate.
- **Python-specific parts to generalize:** test hardening, the ledger extractor, import boundaries, must-fail-first placeholders and the scaffold. They become per-language, chosen by the pack's `language`.
- **Two TypeScript patterns not supported:** projects that need a build step to run (decorators, `enum` and `namespace` need transforms that type stripping does not do). The design prompt says so, and `tsc` with `erasableSyntaxOnly` refuses them.
