# B8 efficiency: review

Branch `b8-efficiency`, reviewed 2026-12-25, merged under the user's standing approval for B1–B12. [Brief](../plans/B8-brief.md).

## What was built

- **Usage by stage** (`domain/usage_stats.py`): sessions, points, prompt tokens, the cache's share and capped sessions per stage. It is on the run page ("Usage by stage") and in `tools/usage_report.py`.
- **Calibrated estimates:** the plan gate adds "Building the tasks, from past runs: about X to Y points (from N built tasks)". The estimate uses this ARK's earlier tasks of the same route (median to 80th percentile), and ARK's defaults until 5 tasks exist.
- **Parallel workers** (`app/parallel.py`): with the project's worker count at 2 (default) or 3, while one task builds, ARK writes the tests of up to `workers - 1` other ready tasks. Those tasks then build in plan order with their tests already recorded.
  - **`OwnedStore`:** worker threads share the store through it. A write that lost a race is retried only when it records events alone, or when the run is unchanged and the write touches only that worker's own tasks; anything else is raised.
  - **Failures:** a lookahead failure never stops the build (`build.ahead_failed`).
- **Local helper model** (`adapters/local_model`, the `TextHelper` port that had no implementation): Ollama on loopback only, opt-in with `ARK_LOCAL_MODEL`. It answers intake's scope check first; an unreadable or unavailable answer falls back to Claude.

## Measured (the 10 earlier trial folders, no plan used)

| Stage | Sessions | Points | Cached | Capped |
| :--- | ---: | ---: | ---: | ---: |
| spec | 10 | 82.5 | 32% | 1 |
| design (with critique) | 20 | 204.8 | 53% | 0 |
| plan | 11 | 161.7 | 58% | 1 |
| tests | 35 | 348.0 | 60% | 9 |
| build | 64 | 322.3 | 80% | 0 |
| all | 163 | 1143.2 | 71% | 11 |

Built tasks: light median about 14 points (18 tasks), lead median about 37 (9).

**What the numbers say:**
- **Writing tests costs more than building** (348 against 322 points), and 9 of its 35 sessions reached their cap.
- **Design and plan together cost more than the build** (366 points).
- **Those three stages are the next to make cheaper:** shorter prompts that reuse the cache, and smaller test sessions.

## Not done here

- **Builds in parallel:** two candidates on one branch need a merge and re-check step.
- **Live checks** of the lookahead with 2 workers, and of a local model: after the usage reset.

## Found, fixed

- **The domain may import only an allowed set of standard-library modules**, and `statistics` is not on it. A small quantile function replaces it.
- **A `sed` edit replaced the wrong import line** in `app/plan.py`; the type check caught it before the commit.

## Commands

- `tools/check.py`: exit 0, 1,876 passed, 1 skipped, 59 deselected.
- `tools/prove_tests.py`: all 250 caught (10 new for B8). Two survived the first round: a redundant worker-count guard (removed), and a weak events-only test (it now changes the run first).
