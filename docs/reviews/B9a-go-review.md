# B9a Go pack: review

Branch `b9a-go`, reviewed 2026-12-25, merged under the user's standing approval for B1–B12. [Brief](../plans/B9-brief.md).

## What was built

- **Toolchains** (`verify/toolchains.py`, `[[toolchains]]` in pack.toml): vendor archives from go.dev, dl.google.com or static.rust-lang.org only, over https, pinned by SHA-256. They are fetched once into `~/.ark/toolchains`, checked every time they are used, and unpacked offline under `/tmp` with Python's `data` filter. Go 1.27.5 is 70 MB, and unpacks in about 10 s.
- **`packs/go`:** every command runs with no proxy, no toolchain download, no cgo and the caches in `/tmp`. Build, lint (`gofmt -l` and `go vet`) and a compile-only type check come from the pack. ARK builds the whole `go test -json -count=1 ./tests/...` command, with dropped tests as one `-skip`, and reads the JSON events from a file.
- **Readers** (`verify/golang.py`): packages are folders under `src/`. Exported names get layout-independent signatures; methods carry their receiver. Imports map to modules. Placeholders panic, or return zero values.
- **Checks** (`verify/go_integrity.py`): ledger, boundaries, and cheats (`//nolint`, `t.Skip`, empty `if err != nil {}`), all reading code only.
- **The stages:**
  - plan: Go stubs (a package clause and declarations, no bodies);
  - test session: Go rules, names `TestC<N>_`, `package acceptance`, project imports only;
  - fail-first: matched by this file's own test names, since one package holds every task's tests;
  - scaffold: the module renamed, plus a scaffold test;
  - also the ledger records, the security review's names (`TestSec<n>_`), and the wiring (a pack with a toolchain and no Python tool wheels).

## Checks without the plan

| Check | Result |
| :--- | :--- |
| Real-sandbox pack test | The template passes every stage; a type error, unformatted code, a wrong value and `t.Skip` each fail where they should |
| Real-sandbox placeholders | They compile; the test fails with the placeholder's panic, and with zero values ("expected 3, got 0") |

## Found, fixed

1. **Strings faked cheats:** `"t.Skip(x)"` in a string was reported as a skipped test. The same bug was in the **TypeScript** checks (`"test.skip("`). Both now read code with strings blanked; Python reads its syntax tree and was not affected.
2. **A Go check failure was "another reason":** `t.Fatalf("expected 2, got 0")` matched none of ARK's assertion markers. A `file_test.go:N:` report now counts as an assertion, and a panic counts only when it is the placeholder's. The security review uses the same rule.

## Not done here

- Go modules from a proxy (third-party packages): later, as B4b did for npm.
- A live Go trial: after the usage reset.

## Commands

- `tools/check.py`: exit 0, 1,900 passed, 1 skipped, 62 deselected.
- `tools/prove_tests.py`: 266 mutations; on the full run all were caught but three. Two B7 targets had moved with this session's edits (retargeted), and one weak test (a crash after a logged line; now tested). All three are caught on a direct rerun.
- Real-sandbox tests: 3 passed. `sbx ls` is empty afterwards.
