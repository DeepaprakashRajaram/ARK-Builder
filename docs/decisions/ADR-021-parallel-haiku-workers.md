# ADR-021: Up to 3 parallel workers

## Status
Accepted (2026-12-22) by the user. Replaces [FR-20](../../PRD.md)'s one-sandbox limit for worker sessions (Sonnet workers are the default per [ADR-020](ADR-020-three-tier-roles.md)).

## Date
2026-12-21 (updated 2026-12-22)

## Context
[FR-20](../../PRD.md) and [ADR-007](ADR-007-single-writer.md) restricted ARK to one active sandbox because early sizing used 3 GB / 4 CPU. S2.5 measured real `sbx` memory usage in both offline reference checks and **18 live Part C runs**:

| Run | Sandbox size | Sandbox peak (MiB) | Host free drop (MiB) | Host free before / after (MiB) |
| :--- | :--- | :---: | :---: | :---: |
| Ref check (6 refs, 8 broken) | 3072 MiB / 4 CPU | 139.8 | 811.6 | 4127.9 / 4095.5 (+1m alive) |
| Ref check (6 refs, 8 broken) | 2048 MiB / 2 CPU | 116.9 | 757.8 | 4079.9 / 4175.0 (+1m alive) |
| Part C live (18 runs) | 3072 MiB / 4 CPU | 130.6–137.6 (avg 134.4) | 453.0–983.7 (avg 713.4) | 3727.3–4315.9 / 3718.3–4348.5 |
| S3.2 idle 3-worker smoke | 3 × 2048 MiB / 2 CPU | n/a | 1020.3 | 2680.2 / 3282.4 (min 1659.9) |
| **S3.2 real 3-worker `verify_commit`** | **3 × 2048 MiB / 2 CPU** | n/a | **2497.5** (~833/worker) | **3692.1 / 4281.9 (min 1194.6)** |

The real 3-worker `verify_commit` smoke test (`t1-slugify`, `t2-parse-duration`, `t3-order-report` running simultaneously, sampling Windows free RAM every 0.5 s) passed 3/3 in `37.70s` and dropped host free RAM from `3692.1 MiB` to **`1194.6 MiB`** (~`2.44 GiB` total, ~`833 MiB` per active worker), then returned to `4281.9 MiB`. With ~`3.7–4.3 GiB` free at rest and the **2.5 GB (2560 MiB) admission guard**, this laptop will **usually run 2 workers at once** (a 3rd worker starts only when free RAM >= 2.5 GiB, keeping the host above ~`1.2 GiB` free instead of thrashing; the earlier idle run had started at only `2.68 GiB` free).

## Decision
1. **Concurrency cap:** up to **3 parallel workers** at a time (default **Sonnet workers** per [ADR-020](ADR-020-three-tier-roles.md); Haiku only for tasks matching its routing rule).
2. **Sandbox sizing:** **2 GB (2048 MiB) / 2 CPU** per worker sandbox.
3. **Admission guard:** start an additional worker only if **host free RAM >= 2.5 GB (2560 MiB)** and the Claude Pro plan is below its reserve ([FR-58](../../PRD.md)).
4. **Same-file & scheduling rule:** a task starts only if its **write-set does not overlap any running task's write-set** and its dependencies are already merged ([ADR-019](ADR-019-interface-ledger.md)). Overlapping tasks queue. No function-level locking.
5. **Serial merges & conflicts:** merges into the project branch happen **one at a time**, with tests run after each merge. On a merge conflict or test failure, the task is **re-run on the new base** (counts as one of its two attempts). A model never resolves merge conflicts.
6. **OOM handling:** an out-of-memory failure is retried **alone** without counting as a failed task attempt.
7. **Memory-return safeguard:** if host memory does not return to Windows after a session, destroy and recreate the worker's sandbox between tasks.

## Consequences
- Replaces FR-20's single-sandbox limit once implemented in Phase 3 scheduling (see [ADR-007](ADR-007-single-writer.md) supersession note).
- Phase 3 requires a live 3-worker smoke test recording real host free RAM before enabling 3-wide scheduling.
- Keeps the single-writer Git merge guarantee intact.
- Runtime code in S2.5 is unchanged (this ADR records the accepted design decision).
