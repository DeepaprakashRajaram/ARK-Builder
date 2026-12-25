# TypeScript Pack Guidance

- ES modules on Node 24: source under `src/<module>/`, tests in `tests/`, files end in `.ts`.
- Import project files with their `.ts` extension (`import { add } from "../core/store.ts"`). Node runs the source directly by stripping types: no build step.
- Use only erasable TypeScript: no `enum`, `namespace`, parameter properties or decorators (`erasableSyntaxOnly`). Use union types and plain objects instead.
- Strict `tsc --noEmit` must pass: annotate every exported function's parameters and return type; no `any`, no `@ts-ignore`.
- Tests use the built-in runner: `import { test } from "node:test"` and `import assert from "node:assert/strict"`. No test framework.
- Prefer Node's standard library (`node:fs`, `node:path`, `node:util`'s `parseArgs`, ...) before proposing a package.
- Do not skip tests, swallow errors in empty `catch` blocks, or commit `node_modules`.
