# Beta readiness review

**Date:** 2026-12-25 · **Branch:** `beta-readiness` · **Asked for:** an install script, error handling with indicators the user can show, the current gaps fixed, the blocking ones first.

## Added

| Area | What |
| :--- | :--- |
| Install | `install.ps1`: checks ARK-I01–I10 (folder, memory, Git, uv, `uv sync --locked`, hook, Claude Code and its sign-in, sbx, `ark doctor`). Each prints `[OK]`/`[WARN]`/`[FAIL]` with a fix line and is logged to `install-log.txt` (no email; the log is git-ignored). Root `README.md` guide |
| Problems | `app/problems.py`: an unexpected error in a step or a request gets a reference (`ARK-XXXXXX`), a redacted traceback in `~/.ark/logs/problems.log`, a Problem card with a copyable report (no code, brief or credential), and a 500 page instead of a dropped connection. `ark report` prints the same report from a terminal |
| Indicators | A Working card shows the step, the steps finished and the elapsed time, and refreshes itself. "Run until it needs me" goes on until a gate, questions, a pause, a failure, a step that changed nothing, the user's stop, or 200 steps |
| Pauses | `app/attention.py`: a "Needs you" card explains each pause in plain words and offers the way on: resume for any resumable pause (before, only intake and research), 3 more attempts with guidance, skip, write the tests again, keep or drop a disputed test, or retry a package |
| Limits | Run, per-task and intake limits are project settings. The plan gate shows them. A change re-opens a waiting gate from the stored plan without a model call. The build uses the limits approved with the plan (SEC-17) |

## Gaps found and fixed on the way

1. **Blocking:** every dashboard form failed with 403 in Chromium browsers. With `Referrer-Policy: no-referrer`, Chromium sends `Origin: null` on form posts. It is now `same-origin`, found by driving the dashboard in a real browser.
2. A build paused for usage or the sandbox had no resume button.
3. After a package decision, nothing on the page let the run go on.
4. The settings form dropped the new limit fields. Found in the browser.
5. 3 sandbox tests failed on `main`:
   - Two verifier tests passed task tests as unprotected files, so the harness-tampering check flagged them. They are now protected files.
   - The integrity test expected 4 briefs; B12 made 8. All 8 references must now pass with no findings.

   - Two benchmark hidden tests (t3, t4) carried `# type: ignore`, which the integrity lint refuses. They are now written without one, with the same checks.

   These are test edits, made under "fix all the current gaps".

## Checks

| Command | Result |
| :--- | :--- |
| `tools/check.py` | exit 0, 2,038 passed |
| `tools/prove_tests.py` | exit 0, all 365 caught (15 new) |
| The 3 fixed sandbox tests | 3 passed (integrity 1; verifier 2 after the t3/t4 fix) |
| `install.ps1` (with `ark doctor`); and from a wrong folder | exit 0, Ready; exit 1 at ARK-I01 |

## By hand

- **Lost work:** a crash in a step leaves the run's stored state as it was and frees the slot (tested). Re-opening the gate goes through the same decide-and-settle path as a request for changes. A crash between those two steps loses no work. The old approval stays decided as a request for changes, and the plan is then written again, which costs one plan session.
- **Each test fails without its protection:** 15 mutations, one per protection.
- **Not checked live:** a step that uses Claude, because of the open question about subscription use. The browser drive stopped at "Check scope".
