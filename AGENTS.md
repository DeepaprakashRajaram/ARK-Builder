# ARK-Builder Agent Rules

## Roles

Set by the user on 2026-12-18, changed on 2026-12-19, and updated on 2026-12-20: **Antigravity has taken over ARK-Builder from Claude and now plans, builds, tests, and reviews.** The user stays product owner. The session-by-session assignment is in [IMPLEMENTATION_PLAN §1.1](IMPLEMENTATION_PLAN.md#11-who-does-what).

- **User:** product owner. Approves architecture, security decisions, phase gates, merges, pushes, new dependencies, paid APIs, and major changes.
- **Antigravity (Gemini):** plans, builds, tests, and reviews (including core and security-critical code, adversarial tests, research, repository analysis, documentation, and UI).
- **Previous roles (through 2026-12-19):** Claude Opus (architecture/planning/audits) and Claude Code (steering/briefs/reviews) are paused; Antigravity is taking over all engineering, planning, testing, and review duties.
- **Session gate:** Work one session at a time on its own branch: brief, build, test, review, then stop for user approval.
- **Research notes** go in `docs/research/`. Do not edit `RESEARCH.md`, which is the Stage 1 input.

## Antigravity skills

Use these installed skills at these points. No others are needed for building ARK.

| When | Skill | How |
| :--- | :--- | :--- |
| While building | `incremental-implementation` | Small tested steps, one commit each |
| After fixing any bug or review finding | `variant-analysis` | Search the whole repository for the same mistake. Fix it there too |
| When adding or changing a port or a public function | `sharp-edges` | Ask what happens if a caller uses it wrongly |
| Before reporting a session as done | `find-bugs` | Review `git diff main...HEAD` (there is no GitHub remote). Fix what it finds and list it in the report |
| For a research task | `deep-research`, then `citation-verification` | Notes go in `docs/research/` |

- This file and the session's brief override any skill. A skill never allows merging, pushing, installing a dependency, uploading code or using another service.
- Do not use `fix-security-vulnerabilities-with-strix`, or any skill that sends code elsewhere or needs an API key.
- **Before reporting, also check by hand:** can any step lose or revert the user's work, including a crash or a user edit between two steps? Does each test fail when its protection is removed?

## Rules

- **Session workflow:** Work **one session at a time, then stop for review**. Do not start the next session without explicit approval.
- **Setup (once after clone):** Run `git config core.hooksPath .githooks` so the pre-commit secret scan is active.
- **Check command:** Run `uv run python tools/check.py` (or `.\check.ps1`) before every commit and at session end. It runs Ruff, strict Pyright, import-boundary checks, text-encoding/hook checks, secret scanning, and pytest.
- **Module boundaries (`ARCHITECTURE.md` §3):**
  - `domain`: pure functions/types/ports; imports NO other ARK module.
  - `app`: imports `domain`, `agent`, `verify`, reads `packs`.
  - `agent`, `verify`: import `domain` only (and `verify` reads `packs`).
  - `adapters`: implements `domain` ports; no cross-adapter imports.
  - `web`: imports `app` (and `domain` types) only.
  - `cli`: wiring (`cli/bootstrap.py` constructs `adapters`), starts `web` / `app`.
  - `packs`: data files only; no Python code.
- **Git rules:**
  - `main` always passes `uv run python tools/check.py`; no direct commits to `main` after S0.1.
  - One branch per session (`sX.Y-name`); spike branches (`spike/...`) are never merged.
  - Never commit `.ark/`, credentials, unreviewed recordings, or sandbox images.
  - Never force-push, rewrite `main`, delete tags, or skip checks.
  - Update `HANDOFF.md` and matching docs/ADRs before stopping.

## Working efficiently

- While iterating, run only the affected test files (`uv run pytest tests/test_x.py -q`).
- Run the full `tools/check.py` once before the final commit of a round, and `tools/prove_tests.py` once per round, printing only the summary and any survivors.
- Fix lint and format before committing instead of making separate style commits.
- Read only the cited sections of `ARCHITECTURE.md`, `PRD.md`, and `IMPLEMENTATION_PLAN.md`, not whole files.
- Keep each new review note under 60 lines: the findings, the fixes, the commit hashes, and one summary line per command (exit code and pass count), not raw logs.
