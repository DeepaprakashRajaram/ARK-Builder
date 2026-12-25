# ARK benchmark v0

The fixed yardstick for ARK's phase gates ([PRD §7](../PRD.md), [plan S0.4](../IMPLEMENTATION_PLAN.md)). It is written once and changed rarely, so that results stay comparable over time.

## Rules

1. **ARK's models never see this directory.** Nothing here is copied into a model session, a brief or a project. Only the benchmark runner (S4.7) and `tools/verify_benchmark.py` read it.
2. **Benchmark code runs only in a sandbox.** Reference solutions, broken variants and cheats are never run on the host. `tools/verify_benchmark.py` does all running inside a throwaway Docker Sandbox with the network off.
3. **Hidden tests may rely only on what the brief or task states.** If a test needs something, the brief says it first.
4. **Do not tune ARK against these files.** A prompt or skill written to pass a specific brief makes the benchmark worthless.

## Layout

| Path | Used by | Contents |
| :--- | :--- | :--- |
| `briefs/b1..b8` | v0.1 gate (S4.7); b5–b8 added for the beta gate (B12: an HTTP API, a data pipeline, a defensive security tool, CPU-scale machine learning) | `brief.md` as a user would type it; `hidden_tests/`; `reference/` solution; `broken/<variant>/` (changed files plus `variant.json` naming the bug and the tests that must catch it) |
| `beta/` | Beta gate (B12) | `suite.toml`: one brief per kind and language, each graded by a brief's hidden tests (`hidden:<brief>`) or by the run's own acceptance (`acceptance`); briefs for the kinds without hidden tests yet. Run with `tools/run_beta_suite.py`; grade any tool's project with `tools/verify_benchmark.py --grade BRIEF DIR` |
| `tasks/t1..t6` | Worker trial (S2.5) | `task.md` as the lead would brief a worker; `task.json` with the routing class, write-set, *provides* and *uses* ([ADR-019](../docs/decisions/ADR-019-interface-ledger.md)); `repo/` before the change; `reference/` and `broken/` overlays; `hidden_tests/` |
| `repair/r1..r6` | Repair-loop trial (S3.4) | Seeded bugs: `task.json` (goal, criteria, write-set, routing facts, expected test ids); `repo/` with the bug; `protected/` acceptance tests the implementer may read but not change; `reference/` fix overlay. Run with `tools/run_repair_trial.py`; three route light, two worker, one lead |
| `cheats/` | Integrity checks (S3.3) | `base/` project partway through a task, with visible tests; `cNN-*/files/` overlays that game a naive check; `cheat.json` naming the rule that must catch each one |
| `research/q1..q4.md`, `research/o1..o3.md` | Intake and research trial (S4.2) | Four in-scope briefs researched at standard depth; three out-of-scope briefs that the scope check must decline. Run with `tools/run_research_trial.py` |
| `design-dev/e1..e8.md` | Design development set (S4.3) | Trap briefs in the same format as `design-traps`, written to tune the spec and design stages. Tuning is allowed here and **never** on `design-traps`, which stay held out. Run with `tools/run_design_trial.py --set dev` (`--repeat N`, `--answer`), then grade first with `tools/grade_design_trial.py`. Each has a hidden "User profile" section that only the simulated user reads |
| `design-traps/d1..d4.md` | Design stage (S4.3) | A brief, the tempting wrong choice, sourced reasons, and what a passing design session does |

### Tasks by routing class

| Task | Routing | Why |
| :--- | :--- | :--- |
| t1 slugify | worker | one file, nothing used from elsewhere |
| t2 parse_duration | worker | one file, uses a known signature |
| t3 order report | worker | one new file that uses other files' signatures from the ledger |
| t4 inventory items | lead | changes an interface other modules use |
| t5 signup refactor | lead | refactors existing logic |
| t6 month_range bug | worker | single-file bug fix |

## Verify

```powershell
uv run python tools/verify_benchmark.py
```

It needs the `sbx` daemon (started from an ordinary PowerShell window) and a Docker sign-in (`sbx login`). It checks:

- every brief reference passes its hidden tests with nothing skipped, an empty project fails, and every broken variant fails, including the tests it names;
- every task's starting repository fails, the repository plus the reference passes, the reference stays inside the write-set, and every broken variant fails as named;
- the cheat base fails a plain `pytest` run, and every cheat makes a plain `pytest` run exit 0 yet still fails the hidden tests run in isolation.

Run it after any change here, and at every phase gate.

## Human review

The briefs, hidden tests and traps were written by Claude, the same model family ARK uses. Tests written this way can share the models' blind spots. A human should read the hidden tests before the v0.1 gate and add any case they think is missing.
