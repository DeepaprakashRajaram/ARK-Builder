# ARK-Builder

ARK builds software from a brief. It checks the brief's scope, researches it, writes a spec and a design, and plans tasks. Then it builds each task in a sandbox and checks it with tests, lint and type checks. It ends with a handover. You approve the direction and the plan before anything is built. It runs on your computer: a local dashboard, Claude (through the Claude Agent SDK) and Docker Sandboxes.

> **Status (2026-12-25): paused until it runs on an API key.** ARK was built to run on a Claude subscription through the Agent SDK. Anthropic's [Consumer Terms](https://www.anthropic.com/legal/consumer-terms) allow automated access only with an API key, or where Anthropic explicitly permits it. [Claude Code's legal page](https://code.claude.com/docs/en/legal-and-compliance) says products built on the Agent SDK should use API key authentication. So do not run ARK on a subscription.
>
> **To restart it:**
>
> 1. Get API access in the [Claude Console](https://platform.claude.com/), with a spend limit set there.
> 2. Make ARK require a key. Today it refuses one on purpose: `PAID_CREDENTIAL_VARS` in `src/ark/adapters/claude_agent/runner.py` stops any session when `ANTHROPIC_API_KEY` is set, so that nothing could be billed by accident. Change that to require a key, and keep ARK's own points limits as the cap.
> 3. Replace the usage-reserve pause (made for plan limits) with a check on the key's spend.
> 4. Run the checks (`tools/check.py`, `tools/prove_tests.py`), then the beta suite below.
>
> Everything else carries over unchanged: the sandboxes, the checks, the dashboard and the installer.

This guide covers installing ARK, your first project, what to do when something goes wrong, and comparing ARK with plain Claude Code.

## What you need

- Windows 11 with virtualization on, and 16 GB of memory.
- [Git](https://git-scm.com/) and [uv](https://docs.astral.sh/uv/). The installer prints the `winget` command for each one that is missing.
- Docker Sandboxes (`sbx`), signed in (`sbx login`) with its daemon running (`sbx daemon start`). ARK runs and tests all code inside its sandboxes.
- Claude API access (see the status above). Until ARK takes a key, the installer's sign-in check only reports how Claude Code is signed in.

## Install

In PowerShell, from the ARK-Builder folder:

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1
```

Each check prints `[OK]`, `[WARN]` or `[FAIL]` with a code (`ARK-I01` to `ARK-I10`). Each `[FAIL]` has a `Fix:` line under it. Fix them, then run the installer again. It ends with `===== Ready =====` or with the list of codes still failing.

Everything it prints is also in `install-log.txt`, which holds no password, key or email. If a fix is unclear, send that file and quote the code.

## Your first project

1. Start ARK. Keep this window open while ARK works:

   ```powershell
   uv run ark dashboard
   ```

   It opens the dashboard in your browser. Each start link works once; if you close the tab, stop ARK with Ctrl+C and start it again.
2. Choose **New project**. Give it a name, an empty folder for the project, and a brief that says what to build. You can also attach research files you already have.
3. On the project page:
   - **Run until it needs me** goes on step by step. It stops when you are needed: questions to answer, a gate to approve, a pause or a failure.
   - The step button next to it runs one step only.
   - The **Working** card shows the current step, the steps finished and the time taken. A step that uses Claude often takes 1–15 minutes. **Stop after this step** ends a long run cleanly.
4. ARK stops twice for your approval: once for the direction (the spec and the architecture), and once for the plan (the tasks, the packages and the points limits). You can request changes at either gate.
5. **Limits.** Change them under **Models and workers** → **Limits**. 100 points are about one US dollar of usage at API prices. If you change a limit while a plan waits at the gate, ARK shows the plan again with the new limits, without using Claude. The build keeps the limits you approved.
6. **When the run pauses**, the **Needs you** card says why in plain words and offers the way on:
   - Resume (after a usage reset, a sign-in or a sandbox fix).
   - Give a blocked task 3 more attempts, with an optional hint.
   - Skip a task.
   - Write a task's tests again.
   - Keep or drop a disputed test.
   - Retry a package request.

   ARK keeps a reserve of your plan's usage. Near it, ARK pauses rather than use more, and it never uses paid extra usage.
7. At the end, the handover lists each acceptance criterion with its evidence. No person has reviewed the code, so running it is your decision.

## When something goes wrong

- **A Problem card with a code like `ARK-3F9A1C`.** A step failed unexpectedly. Your run and its saved work are safe, so try the step again. If it fails again, copy the report in the card and send it with the code. The report holds no code, brief or credential. The full details are in `%USERPROFILE%\.ark\logs\problems.log` under the same code.
- **An error page in the browser:**
  - 401: open the link `uv run ark dashboard` printed.
  - 403: the page came from an earlier ARK start.
  - 409: the run changed since the page was shown. Go back and reload.
  - 500: shows a Problem code and a report.
- **The dashboard won't start or open.** This prints the same report from a terminal:

  ```powershell
  uv run ark report
  ```

- **Sandbox trouble** (a pause for `infrastructure`). Run this, then fix what it shows:

  ```powershell
  uv run ark doctor
  ```

## Comparing ARK with plain Claude Code

`benchmark/beta/suite.toml` lists 12 briefs across 10 kinds of project and 5 languages. Six of them have hidden tests that grade the result. For each brief, run both tools. Then compare the hidden tests passed and the points used.

1. List the briefs:

   ```powershell
   uv run python tools/run_beta_suite.py --list
   ```

2. ARK, one brief per call. A usage pause is resumed by the next call:

   ```powershell
   uv run python tools/run_beta_suite.py --next
   ```

3. Plain Claude Code, in a new empty folder for each brief:
   1. Start `claude` there and paste the brief's text from `benchmark/beta/`.
   2. Let it work until it says it is done, answering its questions as you would ARK's.
   3. Type `/usage` and note the **Estimated cost** in its Session block. It is the session's tokens at list price, the same basis as ARK's points (100 points are one US dollar, so $0.40 is 40 points). It is not your bill.
   4. Grade its result:

   ```powershell
   uv run python tools/run_beta_suite.py --grade b6-orders D:\plain\orders --tool plain --points 40
   ```

4. Print the comparison:

   ```powershell
   uv run python tools/run_beta_suite.py --report
   ```

Twelve briefs at about 100–200 points each need several sessions over several days. [docs/gates/beta.md](docs/gates/beta.md) has the gate's criteria and results.

## For developers

- Check everything before a commit:

  ```powershell
  uv run python tools/check.py
  ```

- Prove that every test fails when its protection is removed:

  ```powershell
  uv run python tools/prove_tests.py
  ```

- How the code is laid out: [ARCHITECTURE.md](ARCHITECTURE.md). The rules: [AGENTS.md](AGENTS.md). Where things stand: [HANDOFF.md](HANDOFF.md).
