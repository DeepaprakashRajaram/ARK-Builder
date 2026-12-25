# B5a HTTP APIs: review

Branch `b5a-http-apis`, reviewed 2026-12-24, merged under the user's standing approval for B1–B12. [Brief](../plans/B5-brief.md). Web apps with browser tests (B5b) follow on their own branch.

## What was built

- **A project kind:** both packs list `http_api = "HTTP API"`, an id the intake scope check can name.
- **Design:** for an API, the design must give every route (method, path, bodies, status codes and errors), and a function that starts the server on a host and port it is given. Tests use `127.0.0.1` and port 0. The design also gives the start command. Nothing may listen when a module is only imported.
- **Plan:** every criterion is tested over HTTP, so the first task that owns a criterion builds the server. A part with no route owns no criterion.
- **Tests:** an API test file must make a real HTTP call (`urllib.request` or `http.client`, or `fetch`) to a loopback address. Calling the handlers directly is refused. The test session gets the pack's rules for starting and stopping the server.
- **Real-sandbox test:** a server on `127.0.0.1` answers inside the offline sandbox, in both packs, through `verify_commit`. The sandbox already kills leftover processes after each command, so a server a test forgets to stop cannot outlive the stage.

## Live checks

| Run | Result | Points |
| :--- | :--- | :--- |
| Real-sandbox loopback test | Python and TypeScript servers answer over HTTP offline | 0 |
| `notes` in Python (`.ark/s45/20261224T134929Z`) | COMPLETE, 25 of 25 verified, tests call the server over HTTP | ~123 |
| `notes-ts` in TypeScript (`.ark/s45/20261224T140956Z`) | COMPLETE, 24 of 24 verified | ~109 |

## Found by the trials, fixed

1. **Intake declined the first API brief** (`e8cb469`). The packs used the id `api`, but the scope check names `http_api`. A test now checks that every pack kind is one the scope check can name.
2. **A trailing comma in a parameter list did not match its stub** (`(a, b,)`), which cost one TypeScript attempt. Trailing commas in `()`, `[]` and `<>` are now treated as layout.

## Not changed, for B8

- **Cost:** every API test session reached its point cap (about 16–19 points each). Starting and stopping a server is longer to write. The Python trial's tests took 52 of its 123 points. One session spent its cap on a `# noqa` the rules already forbid.

## Commands

- `tools/check.py`: exit 0, 1,774 passed, 1 skipped, 55 deselected.
- `tools/prove_tests.py`: all 207 caught (5 new for B5a).
- Real-sandbox tests: 2 passed. `sbx ls` is empty afterwards.
