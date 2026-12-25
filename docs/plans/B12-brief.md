# B12 brief: the beta gate

Last in the beta order ([ADR-026](../decisions/ADR-026-beta-scope.md)): benchmark briefs for every kind, the security review again, and the comparison with plain Claude Code. The parts that need the Claude plan wait for its usage reset (2026-12-27 19:00 UTC), and each live session stays under 300 points.

1. **Briefs for every kind** (`benchmark/beta/suite.toml`): 12 briefs over 10 kinds and 5 languages.
   - **With hidden tests (6):** `b1`, `b2`, and new `b5`–`b8`. Each new brief has a reference solution and three broken variants. `tools/verify_benchmark.py` checks, in a throwaway sandbox, that each reference passes and each variant fails the tests it names.
   - **Graded by the run's acceptance and a checklist (6):** the web, mobile, desktop and infrastructure kinds, and the Go and Rust CLIs. Their tests need a browser, Tk, OpenTofu or a toolchain, which the bench sandbox does not have yet.
2. **Fair grading:** `tools/verify_benchmark.py --grade BRIEF DIR` runs a brief's hidden tests against any finished project, the same way for ARK's and for plain Claude Code's.
3. **The runs:** `tools/run_beta_suite.py --next` builds one brief per call with ARK, resuming a paused run first, and grades it. `--grade ID DIR --tool plain --points N` records another tool's project, and `--report` prints the comparison.
4. **Plain Claude Code:** the user runs it on each brief in an empty folder of their own and reads its usage. ARK never signs in for the user, and plain Claude Code runs commands on the user's machine, which ARK's own runs never do.
5. **The security review again:** the new surfaces B1–B11 added, reviewed against ARK's threat list (ARCHITECTURE §8), with any fix made here.
