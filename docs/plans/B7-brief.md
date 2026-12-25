# B7 brief: security

Seventh in the beta order ([ADR-026](../decisions/ADR-026-beta-scope.md)). Branch `b7-security`. Live trials wait for the plan's seven-day usage reset (2026-12-27 19:00 UTC); everything else is built and checked before then.

## 1. Static analysis of generated code

- **Python:** the template's Ruff rules add a curated set from flake8-bandit (`S`):
  - code execution: `exec`, `eval`;
  - shells: `shell=True`, `os.system`;
  - SQL built from strings; `pickle`; unsafe `yaml.load`; weak hashes; TLS checks off;
  - binding to every interface.
  These fail the lint stage like any lint error. Rules with many false positives (`assert`, temp paths, hard-coded passwords) are left out.
- **TypeScript:** Biome's recommended preset already has its security rules (`noGlobalEval`, `noDangerouslySetInnerHtml` and others).

## 2. Web security as tests

- **The spec of an HTTP API or web app must have safety criteria for:**
  - `X-Content-Type-Options: nosniff` on every response;
  - a request body over 1 MB answered with 413;
  - malformed input answered with 400, never 500;
  - no traceback or file path in any error response.
  ARK checks the spec has them; the tests check the code.
- **Web apps:** `check_page` also asserts the page's `Content-Security-Policy` and `X-Content-Type-Options` headers.

## 3. Dependency audit at handover

- **The check:** each locked package's exact version (pip or npm lock) is checked against OSV again at handover.
- **A known advisory:** makes the run INCOMPLETE, with the IDs in `EVIDENCE.md`; the user decides.
- **If OSV can't be reached:** that is shown, and doesn't fail the run.

## 4. A review panel whose findings count only with a failing test

- **When:** once per build, after the last milestone is built and before final acceptance, a security review session reads the spec, the design and the source.
- **A finding:** a title, a severity, why, and a test (`test_sec_<n>_...`) in `tests/acceptance/test_security_<n>.py` (TypeScript: `security_<n>.test.ts`).
- **The test must fail on the current code because the check does not hold** (an assertion), not because of an import or a name. A finding whose test passes, or fails for another reason, is refused.
- **Confirmed tests are recorded like acceptance tests:** final acceptance runs them, and integration repair must make them pass. A finding still failing after the repairs makes the run INCOMPLETE.
- **No findings, or a session that cannot finish:** recorded, and shown in `EVIDENCE.md`.

## Exit

- The full check, `prove_tests` with new mutations, and a review note, then a merge. The live trial of the review panel runs after the usage reset.
