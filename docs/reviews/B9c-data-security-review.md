# B9c data pipelines and security tools: review

Branch `b9c-data-security`, reviewed 2026-12-25, merged under the user's standing approval for B1–B12. [Brief](../plans/B9-brief.md#b9c-data-pipelines-and-security-tools).

## What was built

- **Two project kinds in all four packs** (Python, TypeScript, Go, Rust): `data_pipeline` and `security_tool`. They are kinds, not packs, because an ARK pack is a language's toolchain.
- **Scope check:**
  - It names both kinds.
  - A tool that attacks systems it is not run on (exploits, malware, credential theft, scanning other hosts, evading detection) is classed `other`, which ARK declines.
  - A security library goes to `library`.
- **Spec:** each kind gets a note, plus safety criteria the code requires (`KIND_SAFETY`, which now also covers B7's server criteria):
  - pipeline: an invalid record is reported, never silently dropped; running twice gives the same output; an empty input gives an empty output;
  - security tool: malformed or hostile input is reported, never a crash; the exit code tells findings from a clean run.
- **Design rules:**
  - pipeline: read, transform and write as separate stages, with pure transforms; one function from input path to output path; output written to a temporary file, then renamed;
  - security tool: the standard library's cryptography only; every input treated as hostile; secrets shown masked; exit codes 0, 1 and 2.
- **Plan rules:** the first task that owns a criterion builds the pipeline (or the command) end to end.
- **Test rules:** a pipeline's tests write their files in the language's temporary folder, and ARK refuses a pipeline test file that uses none. A security tool's tests build secret-looking values from parts at runtime.

## Checks without the plan

| Check | Result |
| :--- | :--- |
| Real-sandbox pipeline test, all four packs | A pipeline tested in `tmp_path`, `mkdtempSync`, `t.TempDir()` or `std::env::temp_dir()` passes every stage of the hardened run |
| ARK's secret check on scanner-style code | Detection regexes and values built from parts pass. A whole literal key is still refused |

## Found, fixed

1. **A pytest collection trap, again:** a test helper named `tests_text` was collected as a test. It is renamed.
2. **Security libraries:** the exit-code criterion only fits a command, so the scope check now sends a security library to `library`.
3. **The check's secret scan missed new files:** the full check passed while a new, unstaged test file held a whole fake AWS key. Only the pre-commit hook blocked it. `tools/secret_scan.py` now also scans new files that are not ignored (`.ark/` stays out). It has a test, and a mutation; `prove_tests` now copies `tools/` so a mutation there can run.

## Known limits

- The safety words are matched as words, as for servers (B7): a criterion using "empty" for something else also counts.
- Live trials of both kinds wait for the usage reset.

## Commands

- `tools/check.py`: exit 0, 1,941 passed, 1 skipped, 70 deselected.
- `tools/prove_tests.py`: exit 0, all 291 mutations caught (10 new for B9c; B7's safety mutation retargeted to `KIND_SAFETY`).
- Real-sandbox pipeline tests: exit 0, 4 passed. `sbx ls` is empty afterwards.
