# B5 brief: web building (HTTP APIs, then web apps with browser tests)

Fifth in the beta order ([ADR-026](../decisions/ADR-026-beta-scope.md)). It runs in two halves, each on its own branch with its own live trial: `b5a-http-apis`, then `b5b-web-apps`.

## B5a: HTTP APIs, in Python and TypeScript

1. **Project kind:** both packs list `http_api = "HTTP API"` (an id the scope check can name). Intake offers it, and the design names the server's routes, request and response bodies, and status codes as interfaces.
2. **The server in tests:** acceptance tests start the project's server in the sandbox on `127.0.0.1` with port 0 (the operating system picks a free one), wait until it answers, call it over real HTTP and stop it. The sandbox has no network, so only loopback works.
   - **Python:** the standard library's `http.server`, or a framework the design chooses from PyPI (B1 packages), tested with `urllib.request`.
   - **TypeScript:** `node:http`, or an npm framework (B4b packages), tested with `fetch`.
3. **ARK's checks:**
   - **Black-box tests:** each criterion about an endpoint needs a test that calls it over HTTP, not one that calls the handler function directly. ARK checks the test file for a real request, as it checks names and imports today.
   - **No leftovers:** a test run leaves no listening socket. The sandbox already kills leftover processes after each command; the verifier also reports a server that is still running when the tests end.
   - **Must fail first:** the placeholders make every route answer 500 or nothing, so each endpoint test fails before the build.
4. **Handover:** the README says how to start the server and which address it listens on.
5. **Live trial:** a small JSON API (a notes store with create, list, get and delete, and its errors) in Python, then the same in TypeScript.

## B5b: web apps with browser tests

1. **Project kind:** `web_app = "web app"`: a server that serves HTML, CSS and browser JavaScript.
2. **The browser:** Playwright with one pinned Chromium build.
   - **Python:** the `playwright` wheel from PyPI. **TypeScript:** `playwright-core` from npm.
   - **The browser binary:** fetched on the host from Playwright's official download host, checked against a pinned SHA-256 in the pack's tools lock, and unpacked in the sandbox offline. No install script runs.
3. **Browser tests:** acceptance tests start the server, open the page in headless Chromium, act as the user (click, type, submit) and assert on what the page shows.
4. **Checked in code:**
   - **Accessibility:** axe-core (pinned, hash-checked) runs on each page the tests visit. A serious or critical violation fails the stage.
   - **Basic performance budgets:** page weight and the number of requests, from the browser's own records, against limits in the pack.
   - **Looks:** layout and visual design stay `manual` criteria, shown to the user at the end.
5. **Live trial:** a small to-do web app with add, complete and delete, and its empty state.

## Exit

- Each half: the full check, `prove_tests` with new mutations, a review note, and a live trial to Handover, then a merge.
