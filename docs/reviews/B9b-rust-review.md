# B9b Rust pack: review

Branch `b9b-rust`, reviewed 2026-12-25, merged under the user's standing approval for B1–B12. [Brief](../plans/B9-brief.md#b9b-rust).

## What was built

- **Toolchains:** archives may now be `.tar.xz`, up to 4 folder levels are stripped, and several archives can share one folder: it is cleared once, then each is unpacked into it. Rust 1.101.0 comes as five components from static.rust-lang.org: rustc, cargo, rustfmt and clippy for gnu, plus the musl standard library. Each is pinned by the SHA-256 in the stable channel manifest.
- **`packs/rust`:**
  - The sandbox has no C linker, so code is built for musl and linked by Rust's own `rust-lld`.
  - Every command runs offline, with cargo's home and build output in `/tmp`.
  - Build, lint (`cargo fmt --check`, `cargo clippy -D warnings`) and type check (`cargo check --all-targets`) come from the pack.
  - ARK builds the whole `cargo test --offline --no-fail-fast --test '*' -- --exact` command, with each dropped test as `--skip`, and reads the text report.
- **Readers** (`verify/rust.py`): modules are files under `src/`; `lib.rs` and `main.rs` are the crate root. Public items get layout-independent signatures, and so do the `pub` methods of inherent impls. `use` paths map to modules. Placeholders use `todo!`, or return empty values.
- **Checks** (`verify/rust_integrity.py`): the ledger, boundaries, and cheats (`#[allow]`, `#[ignore]`, `let _ =`), all reading code with strings blanked.
- **The stages:**
  - plan: Rust stubs (declarations ending in `;`, no bodies);
  - test session: Rust rules and names (`test_c<N>_`), one file per task (`tests/acceptance_t<n>.rs`), project uses only;
  - fail-first: a panic counts only when it is the placeholder's or comes from the test file;
  - scaffold: the package renamed, every design module declared (`pub mod`), and a scaffold test;
  - also the ledger, the security review's files and names, and the bootstrap.

## Checks without the plan

| Check | Result |
| :--- | :--- |
| Real-sandbox pack test | The template passes every stage. A type error, unformatted code, a wrong value and `#[ignore]` each fail where they should |
| Real-sandbox placeholders | They compile. The test fails with the placeholder's panic, and with empty values ("left: 0.0") |
| Real-sandbox scaffold | Nested and flat design modules, declared by ARK, pass every stage |

## Found, fixed

1. **ARK's own scaffold test failed `cargo fmt`:** rustfmt split a long assert. It is now written the way rustfmt wants it. The real-sandbox scaffold test found this.
2. **A placeholder repeated a built item:** a module file holding only a struct counted as new, so its stub would be added again, and Rust refuses a struct defined twice. A file now counts as new only when it declares nothing. Tested, with a mutation.
3. **A grouped `use` escaped the module check:** `use crate::{a, b}` was not read. A grouped `use` of anything other than the standard library is now refused, with a request to write one path per `use`. Tested, with a mutation.
4. **A redundant guard:** the extractor skipped trait impls, but Rust does not allow `pub` there (E0449), so the guard could never change a result. Its mutation survived, so the guard was removed.

## Not done here

- Crates from a registry: later, as B4b did for npm.
- A live Rust trial: after the usage reset.

## Commands

- `tools/check.py`: exit 0, 1,922 passed, 1 skipped, 66 deselected.
- `tools/prove_tests.py`: exit 0, all 281 mutations caught (15 new for B9b).
- Real-sandbox tests (Rust 4, Go 3): exit 0, 7 passed. `sbx ls` is empty afterwards.
