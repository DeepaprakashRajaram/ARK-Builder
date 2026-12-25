# B7 security: review

Branch `b7-security`, reviewed 2026-12-24, merged under the user's standing approval for B1–B12. [Brief](../plans/B7-brief.md).

## What was built

- **Review panel** (`app/security_review.py`, `agent/security.py`): once per build, after the last milestone is built and before final acceptance, a review session reads the spec, design and source.
  - **A finding counts only with a test that fails on the current code for an assertion.** ARK runs the file, and refuses a passing test or one that fails for another reason.
  - **Confirmed tests are recorded** (`tests.recorded`, plan task `security-<n>`) and join every whole-project check, so integration repair must make them pass. They stay through reopens.
  - **`EVIDENCE.md`** lists the findings, or says why the review found nothing.
- **Dependency audit** (`app/audit.py`, `adapters/package_index/osv.py`, the new `Advisories` port): handover checks every locked version (pip or npm) against OSV. A known advisory makes the run INCOMPLETE and is listed. If OSV can't be reached, that is shown and doesn't fail the run.
- **Server safety:** an HTTP API or web app spec must test `nosniff`, 413 for bodies over 1 MB, 400 rather than 500 for malformed input, and no tracebacks in errors. `check_page` asserts `X-Content-Type-Options: nosniff` and a `Content-Security-Policy`.
- **Static analysis:** the Python template lints shipped code with curated bandit rules (S102, S104, S301, S307, S324, S501, S506, S602, S604, S605, S608); tests are exempt. TypeScript's Biome preset already has its security rules.

## Checks without the plan

| Check | Result |
| :--- | :--- |
| End-to-end, fake sessions | A confirmed finding fails final acceptance, integration repair fixes the code, and the run reaches handover; a passing "finding" is refused |
| Real-sandbox browser tests | 4 passed, including a page without `nosniff` failing `check_page` |
| Ruff rules on bad code | `shell=True`, MD5, `eval` and SQL from strings each flagged |

The review panel's live trial waits for the plan's seven-day usage reset (2026-12-27 19:00 UTC).

## Found, fixed

1. **CRLF in working files.** Text-mode edits on Windows wrote CRLF into files the repository keeps LF (`eol=lf`). The Python template's `pyproject.toml` with CRLF broke the scaffold's `dependencies` edit, and 3 tests failed. All tracked files are LF again, and a test now refuses CRLF in any pack file.
2. **A mutation with no test:** the audit-reason mutation had no test that could catch it (the test world locks nothing). A test now commits a lock with a known advisory and expects INCOMPLETE.

## Commands

- `tools/check.py`: exit 0, 1,848 passed, 1 skipped, 59 deselected.
- `tools/prove_tests.py`: all 240 caught (9 new for B7).
