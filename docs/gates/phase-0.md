# Phase 0 gate

**Date:** 2026-12-17, approved 2026-12-18 · **Status:** **Approved.** Every security criterion passes, SEC-05 with a required mitigation. Tagged `phase-0`.

The gate rule ([plan §3](../../IMPLEMENTATION_PLAN.md)): continue only if a sandbox passes SEC-01 to SEC-06, the Agent SDK passes SEC-23, and the estimated projects per week are worth having. The user judges the last point. Phase 0's security criteria also include SEC-16 ([plan §5](../../IMPLEMENTATION_PLAN.md)).

## Security criteria

| ID | Requirement (short) | Evidence | Result |
| :--- | :--- | :--- | :--- |
| SEC-01 | Host files unreachable from a sandbox | [S0.2](../spikes/S0.2-sandbox.md): planted canary in the profile and on `C:`/`E:` not found, host write failed | **Pass** |
| SEC-02 | No host credential or Claude sign-in inside | S0.2: no canary in files, environment or processes; no `.claude`, keys or credential files | **Pass** |
| SEC-03 | Host, LAN, metadata address unreachable **in either network mode** | Offline: S0.2. Install mode: gate test 1 below. Metadata, host gateway, `host.docker.internal`, 192.168.1.1 and 10.0.0.1 were all blocked, and the host's policy log shows "default deny" | **Pass** |
| SEC-04 | Offline: everything fails. **Install mode: only listed registries succeed** | Offline: S0.2. Install mode: gate test 1. PyPI over HTTPS and a real `pip download` worked. PyPI on port 80, other sites, direct DNS, and other hostnames sent directly to PyPI's IP (or with no hostname) were all refused | **Pass** |
| SEC-05 | Processes, memory, disk and time are contained; sandbox gone within 30 s | Memory: S0.2. Processes and disk: gate tests 2 and 3. The host stayed usable throughout. **Without a process limit, one of two fork-bomb runs wedged the sandbox:** removal failed after 120 s and needed a daemon restart. With `ulimit -u 256`, the fork bomb was held to 256 processes and removal took 0.6 s. A disk fill stopped at the 20 GB cap; removal took 0.9 s and all 19.5 GB came back | **Pass with a required mitigation**: a process limit on every command plus verified removal. Now in [ARCHITECTURE §8.2](../../ARCHITECTURE.md#82-sandbox-configuration) and S1.4's exit criteria |
| SEC-06 | Sandboxes isolated from each other | S0.2: no shared files; different machine IDs; nothing persists | **Pass** |
| SEC-16 | Dependencies hash-locked, no known high or critical vulnerability, no secret in Git history | `uv.lock` holds 10 packages with hashes; `hatchling==1.27.0` is pinned. OSV query on 2026-12-17: **no known vulnerabilities** in any of the 11. A history scan with `tools/secret_scan.py` over all 14 commits on every branch (258 unique files): **0 findings** | **Pass** |
| SEC-23 | The Claude process cannot touch the host; user settings have no effect | [S0.3](../spikes/S0.3-models.md): `tools=[]` exposed no tool; planted `CLAUDE.md` and hook ignored; positive controls blocked by the `PreToolUse` hook | **Pass**, with the hook required ([ARCHITECTURE §7.2](../../ARCHITECTURE.md#72-running-the-agent-sdk-safely)) |

## Session exit criteria

| Session | Exit criteria | Result |
| :--- | :--- | :--- |
| S0.1 | `check` passes; a forbidden import fails it; a planted key is blocked; tag `stage2-approved` exists | **Met.** The tests in `tests/test_smoke.py` cover the import and key cases, and the tag exists |
| S0.2 | Report with measured results; ADR-003 decided | **Met.** ADR-003 Accepted. The gaps above are in what the report measured, not in the report itself |
| S0.3 | SEC-23 by hand; **no charge in the account**; turns, tokens, cache, points and memory for each model; **change in plan usage and an estimate of projects per week**; PRD A2, A4, A6, A7 confirmed or corrected | **Mostly met.** No charge: **awaiting the user**, who can see the account. Plan usage and projects per week: **deferred to S2.5** by the user's decision on 2026-12-17, because the SDK reports API-equivalent cost only. A2: confirmed in practice, since every S0.3 call ran on the Pro sign-in with no API key. A4: per-call figures measured. A6: open until S2.5. A7: confirmed |
| S0.4 | Every reference passes its hidden tests; every broken variant fails | **Met and exceeded.** 69/69 sandbox checks, after an independent review ([review](../reviews/S0.4-benchmark-review.md)) |

## Gate tests (2026-12-17)

All tests ran on throwaway `sbx` sandboxes (3 GB, 4 CPUs, no workspace mount) under the global deny-all policy. Afterwards no sandbox remained and the global policy was unchanged.

**1. Install mode (SEC-03/04).** A rule allowing `pypi.org:443` and `files.pythonhosted.org:443` was added for one sandbox only. The probe script ran twice, without and with the rule.

| Probe | No rule | Rule |
| :--- | :--- | :--- |
| `https://pypi.org/simple/pytest/` | 403 | **200** |
| `pip download pytest==9.2.0` | fails | **wheel downloaded** |
| `http://pypi.org` (port 80) | 403 | 403 |
| example.com, github.com, www.python.org | 403 | 403 |
| 169.254.169.254, `host.docker.internal`, 192.168.1.1, 10.0.0.1 | 403 | 403 |
| `gateway.docker.internal` | empty reply | empty reply |
| DNS to 8.8.8.8 | blocked | blocked |
| Direct TLS to PyPI's IP (151.101.64.223), bypassing the proxy, with SNI `pypi.org` | — | **200** (control) |
| Same IP with SNI `example.com`, `www.python.org`, or no SNI | — | refused |

The rule disappeared with its sandbox. (An explicit `sbx policy rm` was refused for lack of `--force`.)

**2. Process exhaustion (SEC-05).** A fork bomb was started in a detached session.

- *No limit, run 1:* the guest stopped answering. `sbx rm -f` hung, and the daemon reported "failed to fully delete" after 120 s. The sandbox later reappeared as running. After a daemon restart it showed as stopped and was removed in 0 s. The host stayed usable throughout: a trivial command took about 60 ms and CPU stayed at 27–36%. Free RAM fell from 2.6 GB to 0.9 GB, and about 4 GB of disk was held until the sandbox was removed.
- *No limit, run 2:* removal took 2 s, and the host regained about 3 GB of RAM within 3 s.
- *With `ulimit -u 256`:* the guest held at 256 processes and kept answering. Removal took 0.6 s. The host was barely affected.

**3. Disk fill (SEC-05).** `dd` wrote zeros until "No space left on device": 20.9 GB in 19 s, with the overlay at 100%. The guest kept answering. Removal took 0.9 s. Host C: went from 60.9 GB to 41.4 GB free and back to 60.9 GB. Host free RAM dipped to 0.5 GB during the writes.

**Operational findings.**
- The first sandbox created after an image download or a daemon restart sometimes fails with "failed to run sandbox container", a Windows file lock. A retry works.
- This host often has only 2–3 GB of RAM free, so a busy 3 GB sandbox can push free RAM below 1 GB. The host stayed responsive in every test, but `doctor`'s free-RAM check matters.

## Items put to the user

1. **No charge on the Claude account** from S0.3.
2. **Projects per week**, judged from estimates: about 225 points for a four-task project at list prices, against a weekly allowance that is not yet known.

## Decision

**Approved by the user on 2026-12-18.** The approval question asked for both items above: no charge from S0.3 on the account, and estimates acceptable for projects per week until S2.5. The user answered "proceed".

Conditions carried forward:

- **S1.4** must apply the SEC-05 mitigation (process limit, verified removal, free-disk check) and pass SEC-01 to SEC-06 again on the real adapter, including an unlimited fork bomb.
- **S2.5** measures plan usage per point and projects per week (PRD A6) before the Phase 2 gate.
