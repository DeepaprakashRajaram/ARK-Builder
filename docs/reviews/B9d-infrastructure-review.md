# B9d infrastructure code: review

Branch `b9d-infrastructure`, reviewed 2026-12-25, merged under the user's standing approval for B1–B12. [Brief](../plans/B9-brief.md#b9d-infrastructure-code).

## What was built

- **Toolchains:** `.zip` archives, unpacked with `zipfile`, with any name outside the folder refused. Two new vendor hosts: github.com for OpenTofu's releases, and releases.hashicorp.com.
- **`packs/terraform`**, on OpenTofu 1.13.13 (the open-source Terraform):
  - The `aws` 6.75.0 and `random` 3.9.1 providers form a filesystem mirror, and direct downloads are excluded. Every archive is pinned by its vendor's SHA256SUMS. The AWS provider is 178 MB, and unpacks in about 4 s.
  - build: `tofu init -backend=false`;
  - lint: `tofu fmt -check`;
  - type check: `tofu validate` in every module folder, then at the root;
  - tests: ARK runs `tofu test -json` and reads the events. Dropped runs are stripped from a copy of the workspace, since `tofu test` cannot skip a run by name.
- **Readers** (`verify/terraform.py`):
  - an HCL scanner for comments, strings with `${}`, and heredocs;
  - modules are folders under `src/`, and a module's public names are its variables (type, and whether optional) and outputs (and whether sensitive);
  - local module sources resolve to modules;
  - placeholders keep only the interface: outputs fail on ARK's message, or are `""` for the empty-values check.
- **Checks** (`verify/terraform_integrity.py`):
  - the ledger;
  - module sources: local, and only those the design allows;
  - refused: `local-exec` and `remote-exec`, `external` data, credentials written in code, and `override_module` in tests.
- **The stages:**
  - the `infrastructure` kind, with spec, design and safety rules (an invalid variable is refused by validation);
  - the language names "OpenTofu", "tofu" and "HCL" (and "golang") map to their packs;
  - Terraform stubs, test rules (`mock_provider "aws"`, runs on outputs only), static checks, placeholders, the scaffold test, the ledger, and the security review's files.

## Checks without the plan

| Check (real sandbox) | Result |
| :--- | :--- |
| Template, and a module on mocked AWS | Every stage passes, with no network and no credentials |
| Broken variants | A type error, unformatted code, a wrong value and `local-exec` each fail where they should |
| Placeholders | The first run fails on "ARK placeholder", and later runs count as failing first. With empty values, assertions fail and the refusal test reports "Missing expected failure" |
| A dropped run | It is not run, and the rest pass |
| The scaffold | Passes every stage |

## Found, fixed

1. **A bare `false` precondition is refused:** OpenTofu requires a condition to refer to something. The placeholder uses `terraform.workspace == "ark-placeholder"`.
2. **OpenTofu 1.13 crashes on a `null` output in an assertion:** a null output is dropped from state, and asserting on it panics. The empty-values placeholder uses `""`. Runs that never report count as failed, so a crash passes nothing.
3. **Placeholders kept `validation` and `locals`:** with validation, a refusal test would pass before anything is built, and locals could reference missing resources. Variables now keep only their interface.
4. **Placeholders dropped `sensitive`:** that changed the output's signature. It is kept now.
5. **A weak test:** quoted-string blanking had no test, and its mutation survived. It is tested now.

## Not done here

- Other providers, and registry modules: later, as packages.
- `tflint`: it needs plugins per provider.
- A live trial: after the usage reset.

## Commands

- `tools/check.py`: exit 0, 1,967 passed, 1 skipped, 75 deselected.
- `tools/prove_tests.py`: 309 mutations (18 new for B9d); the full run caught 308. The other, B9c's scope-prompt mutation, lost its target when this session added the `infrastructure` line. It was retargeted, and is caught on a direct rerun.
- Real-sandbox tests (Terraform 5): exit 0, 5 passed. `sbx ls` is empty afterwards.
