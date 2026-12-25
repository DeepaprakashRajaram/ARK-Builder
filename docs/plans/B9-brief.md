# B9 brief: more packs

Ninth in the beta order ([ADR-026](../decisions/ADR-026-beta-scope.md)): "one pack each" for Go, Rust, data pipelines, infrastructure code and security tools. Each half is merged on its own. Live trials wait for the plan's usage reset.

## B9a: Go (branch `b9a-go`)

1. **Toolchain:** Go's own release from go.dev, pinned by its published SHA-256 (`[[toolchains]]` in pack.toml). It is fetched on the host and unpacked offline in the sandbox. There is no module proxy: the standard library only, as TypeScript began.
2. **Checks:**
   - build: `go build ./...`;
   - lint: `gofmt -l` and `go vet`;
   - type check: compile every package and test without running any (`go test -run '^$' ./...`);
   - test: `go test -json` over `tests/` only, with ARK's flags. Results are keyed `tests.acceptance::TestC1_x`.
3. **Ledger and boundaries:** exported names with normalized signatures (methods as `pkg.Type.Method`, with their receiver), and imports `<module>/src/<package>` mapped to the design's modules.
4. **Tests first:**
   - Every task's tests share `package acceptance` (`tests/acceptance/t<N>_test.go`), and the test names are `TestC<N>_...`.
   - Placeholders panic, or return zero values.
   - A failing `t.Error`/`t.Fatal` counts as a check that does not hold; any other panic means the test is wrong.
5. **Cheats:** `//nolint`, `t.Skip`, and an empty `if err != nil {}`.

## B9b: Rust

1. **Toolchain:** Rust 1.101.0's own components from static.rust-lang.org (rustc, cargo, rustfmt and clippy for gnu, plus the musl standard library), pinned by the SHA-256 in the stable channel manifest. The `.tar.xz` archives are unpacked offline into `/tmp/ark-rust`. There is no crate registry yet: the standard library only.
2. **No C linker:** the sandbox has none, so code is built for `x86_64-unknown-linux-musl` and linked by Rust's own `rust-lld`.
3. **Commands:**
   - build: `cargo build --offline`;
   - lint: `cargo fmt --check` and `cargo clippy -D warnings`;
   - type check: `cargo check --all-targets`;
   - tests: ARK runs `cargo test --test '*' -- --exact`, so only the integration tests in `tests/` run, and reads the text report (JSON output is nightly only).
4. **Layout:** a library crate. ARK's scaffold declares every design module (`pub mod`) in `src/lib.rs` and the `mod.rs` files. `books.core` is `src/books/core.rs`.
5. **Tests:** one file per task (`tests/acceptance_t<n>.rs`, its own test target), with names `test_c<N>_...`. Placeholders use `todo!`, or return empty values. A failing assertion in the test file counts as a check that does not hold, and so does the placeholder's panic. Any panic inside `src/` means the test is wrong.
6. **Cheats:** `#[allow(...)]`, `#[ignore]` and `let _ =`.

## B9c: data pipelines and security tools

Both are **project kinds**, not language packs: an ARK pack is a language's toolchain, and a pipeline or a security tool is a kind of project in any of them. All four packs (Python, TypeScript, Go, Rust) list `data_pipeline` and `security_tool`. As with HTTP APIs (B5a), each kind adds rules for the spec, design, plan and tests, and safety criteria the spec must have, checked in code.

1. **Data pipeline:** a program that reads data files, checks and transforms the records, and writes the result.
   - **Design:** read, transform and write are separate stages, and the transforms are pure functions. One function runs the whole pipeline from an input path to an output path. Output is written to a temporary file, then renamed, so a failed run never leaves half a file.
   - **Spec safety criteria:**
     - an invalid record is reported with its position, never silently dropped;
     - running twice on the same input gives the same output;
     - an empty input gives an empty output, not an error.
   - **Tests:** each test writes small input files in a temporary directory, runs the pipeline and reads the output. ARK refuses a pipeline test file that uses no temporary directory.
   - **Packages:** through the existing vetting and offline lock (B1, B4b), for example `polars` in Python.
2. **Security tool:** a defensive command-line tool that checks the user's own files or systems.
   - **Scope:** the scope check classes a tool that attacks systems it is not run on as `other`, which ARK declines: exploits, malware, credential theft, scanning other hosts, evading detection.
   - **Design:**
     - the standard library's vetted cryptography, never its own;
     - every input treated as hostile (size limits, no eval or shell, no path outside the folder given);
     - a secret it finds is shown masked;
     - exit codes: 0 clean, 1 findings, 2 usage or input errors.
   - **Spec safety criteria:**
     - malformed or hostile input is reported, never a crash;
     - the exit code tells findings from a clean run.
   - **Tests:** secret-looking values are built from parts at runtime (ARK refuses a test file with text that looks like a secret).
3. **A real-sandbox test:** a small pipeline in each language writes and reads in its temporary directory and passes every stage.

## B9d: infrastructure code

Checked offline, never deployed (ADR-026). A probe in a real sandbox showed that OpenTofu 1.13.13 tests a module with a mocked AWS provider and no network: nothing is planned against a real cloud.

1. **Toolchain:** downloaded from the vendors' own hosts and pinned by their published SHA-256 sums.
   - OpenTofu, the open-source Terraform (MPL 2.0), from its GitHub releases.
   - HashiCorp's `aws` 6.75.0 and `random` 3.9.1 providers, from releases.hashicorp.com.
   - The providers are zip archives, so toolchains now take `.zip`, unpacked with Python's `zipfile` with nothing outside the target folder. They form a filesystem mirror that the OpenTofu config points to, with no direct downloads.
   - The AWS provider is 178 MB (778 MB unpacked); it unpacks in about 4 s.
2. **Pack `packs/terraform`:** language `terraform`, which the scope check also reads from "OpenTofu", "tofu" or "HCL"; the one kind is `infrastructure`.
   - build: `tofu init -backend=false`;
   - lint: `tofu fmt -check -recursive`;
   - type check: `tofu validate` in every module folder, then at the root, which also validates the tests;
   - tests: ARK runs `tofu test -json` and reads the events.
3. **Layout:**
   - every design module is a folder under `src/` (`network` is `src/network/*.tf`);
   - the root holds only ARK's `versions.tf`, which pins the providers;
   - tests are `tests/t<n>.tftest.hcl`, one per task, with `run "c<N>_..."` blocks;
   - a module's public names are its variables (with type, and whether optional) and its outputs: `network.var.cidr`, `network.output.vpc_id`.
4. **Tests run against fakes:** every cloud provider a test uses is a `mock_provider`, and `command = apply` against mocks gives computed values. A test reads a module only through its variables and outputs.
5. **Placeholders:** the stub's variables, and outputs that fail with a precondition, "ARK placeholder: not built yet". When a run fails, OpenTofu skips the later runs in its file. Such a skip counts as failing first only when the failure was the placeholder's. With empty values, the outputs are `null`.
6. **Checks:**
   - module sources must be local folders the design allows;
   - refused: `local-exec` and `remote-exec` provisioners, the `external` data source, credentials in a provider block, and `override_module` in tests.
7. **Safety criterion for the kind:** an invalid input variable is refused by a validation rule.
