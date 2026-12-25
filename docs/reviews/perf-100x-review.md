# Making ARK faster: what was achieved, and the floor

Branch `perf-100x`, 2026-12-25. Asked for: ARK 100x smarter, faster, better and more efficient. If that is impossible, prove the floor; touch no test; time before and after. No existing test was edited, skipped or deleted. Two new test files were added for the new code (`test_perf_paths.py`, `test_perf_installer_tags.py`). In one of them, the installer-command test was corrected once, before the commit, to put `-P` first, as the existing pack test requires.

## Before and after (same machine, same commands)

| What | Before | After | Faster |
| :--- | ---: | ---: | ---: |
| Full check (`tools/check.py`: lint, strict types, ~2,000 tests, coverage) | 325 s | 134–140 s (107 s at best) | 2.3–3.0x |
| Mutation proof (`tools/prove_tests.py`: every mutation) | 666 s (344) | 135–142 s (350; 107 s at best) | 4.7–6.2x |
| One verification, Python project | 27.7 s | 23.2 s | 1.19x |
| One verification, TypeScript project | 22.5 s | 19.3 s | 1.16x |
| One verification, Go project | 41.6 s | 40.7 s | 1.02x |
| One verification, Rust project | 35.9 s | 21.7 s | 1.65x |
| One verification, Terraform project | 27.7 s | 24.8 s | 1.12x |

The results did not change: the check ran the same 2,002 tests (2,012 with the 10 new ones), and the mutation proof caught every mutation, as before. The after-times are the last two runs of each; the best run is in brackets.

## What changed

1. **The check runs its test files in parallel:**
   - one process per file, from a queue that starts the longest first, using the last run's times (`.ark/check-timings.json`, not committed);
   - a file that took over 30 s runs as chunks of its own tests, kept in order;
   - coverage is collected per process and combined;
   - lint, strict types and the tests start together.
2. **Mutations run in parallel:** each worker has its own copy of the repository, and a mutated file is restored byte for byte.
3. **ARK installs its tool wheels itself** (`ark_install.py`, delivered beside the wheels). It checks every wheel's SHA-256 against the requirements first and needs every pin present, like pip's `--require-hashes --no-deps`. It keeps every file inside the target and skips wheels for another Python. Without pip's start-up, the Python install takes 4.9 s instead of 8.4 s.
4. **Toolchains are decompressed once, on the host:** a hash-checked `.tar.xz` or `.tar.gz` becomes a cached plain `.tar` with its own SHA-256, which is checked on every use. Rust's five archives went from 18.4 s to 4.7 s per verification.
5. **Fewer sandbox calls:** each call costs about 0.5 s.
   - All of a pack's toolchain archives go in one put and one command.
   - The tool lockfile, the wheels and the installer go in one put.
   - The pytest config and the guard go in one put.
6. **`tools/time_verify.py`** times one verification of each pack step by step, so the next change can be measured the same way.

## Why 100x is not reachable: the floor

**Faster.** Measured over the eight finished live trials, active time only:
- about 133 of 203 minutes (65%) were model sessions;
- about 70 minutes (35%) were ARK's own work (verification, scaffold, fail-first runs);
- 57 more minutes were waits for a decision.

By Amdahl's law, even making ARK's own work instant gives at most 203/133 = 1.5x for a whole project. 100x would need the model sessions themselves 100x faster, which is set by the model's speed and how much it must write, not by ARK. Within ARK's own work:
- **A fresh sandbox per verification costs about 7.5 s of sbx start-up.** Reusing sandboxes would end the clean-sandbox rule (SEC-14), which keeps a task from fooling its own check.
- **Each sandbox call costs about 0.5 s.** The calls left are separate on purpose: each checks its result before the next runs.
- **Lint, types and tests run one after another inside a sandbox.** After every command, ARK kills every process the agent user left behind (no lingering processes, a security property), so two checks cannot share a sandbox at once.
- **Go compiles its standard library from cold in every fresh sandbox** (vet and the type check: 21 s of Go's 41 s). A pre-built cache would have to be made in a sandbox and carried out, which is a new trust path, not done here.

**Smarter.** How well ARK plans and codes is bounded by the model it runs (Claude, on the user's plan). On every brief run so far, ARK ended COMPLETE with every automated criterion verified, so there is no measurable headroom on those briefs. Measuring more needs the held-out beta suite, which is scheduled after the usage reset; a harness cannot be shown 100x smarter offline. This change does not touch the prompts: changing them without measured runs would risk quality, not raise it.

**More efficient.** Points per project are model tokens. 71% are already read from the prompt cache (B8), and test writing and planning cost more than building. A 100x cut would mean doing 1% of the model work. ARK's checks already refuse work that is not verified, so the remaining work is what the project needs.

**Better.** The protections are unchanged or stronger: the installer and the tar cache check hashes on every use, and every new path has tests and mutations.

## Found, not caused by this change (left for the user, since tests may not be edited)

1. **`test_verify_verifier_sandbox.py`** (2 tests) has failed since S3.3 (`c013989`, 22 Dec). Benchmark task references keep their test file at the project root, and with no protected files given, the harness check exempts only test folders. `import pytest` there is flagged. It fails the same way on `main`.
2. **`test_verify_integrity_sandbox.py`** requires exactly 4 brief folders. B12 added `b5`–`b8` there, and the B12 suite test requires them there. The two tests conflict as written, and one must change to fix it.

## Commands

- `tools/check.py`: exit 0, 2,012 passed, 1 skipped (134 s and 140 s).
- `tools/prove_tests.py`: exit 0, all 350 mutations caught (6 new; 135 s and 142 s).
- Real-sandbox suite (`-m sandbox`, every pack): 77 passed, 3 failed, and all 3 fail on `main` as well (below).
- `tools/time_verify.py`: every pack passed, before and after.
