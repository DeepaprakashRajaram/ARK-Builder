# B5b web apps with browser tests: review

Branch `b5b-web-apps`, reviewed 2026-12-24, merged under the user's standing approval for B1–B12. [Brief](../plans/B5-brief.md).

## What was built

- **The browser:** the sandbox kit (Debian 13) has none of Chromium's libraries and cannot install packages. So each pack locks Debian's own `chromium-headless-shell` 156 and its 86 library and font packages by SHA-256 (`browser-lock.json`, 120 MB, written by `tools/lock_browser.py` from Debian's index, checked against `InRelease`). The host fetches and checks every `.deb`. The sandbox unpacks them with `dpkg-deb -x`, offline, so no maintainer script runs. GPU drivers (45 MB) are left out; Chromium runs with `--disable-gpu`.
- **The driver:** Playwright 1.66.1.
  - **Python:** the wheel and `greenlet` for CPython 3.14, hash-pinned. They are installed into their own folder, and Playwright runs on the tools' Node, because its bundled Node needs `libatomic`.
  - **TypeScript:** `playwright-core`, integrity-pinned, unpacked into `node_modules`.
- **Page checks:** ARK writes `tests/acceptance/ark_web.*` into a web app's scaffold. It has `launch()`, and `check_page()`, which runs axe-core 4.14.1 (serious and critical violations fail) and a page budget of 500 KB and 30 requests.
- **The stages:** a `web_app` kind in both packs. The spec, design, plan and test sessions get web rules. A test file must open pages through the helper, check each one, and use loopback. The browser kit goes to the verifier, the test session, the worker's sandbox and the scaffold check, and only for web app runs. The handover README says how to install Playwright's browser on the user's machine.
- **Also fixed:** the worker's sandbox now gets TypeScript's tsc and Biome. B4a had left them out, so a TypeScript worker could not run lint or the type check.

## Live checks

| Run | Result | Points |
| :--- | :--- | :--- |
| Real-sandbox tests | A page is opened, clicked and read in both packs; a nameless button fails `check_page` (axe `button-name`) | 0 |
| `todo` (`.ark/s45/20261224T151440Z`) | COMPLETE: 17 criteria passed, most in the browser; 8 manual (see 1 below) | ~211 |

## Found, fixed

1. **The spec marked in-page behaviour manual** ("the sandbox has no browser"). The spec session now gets a note for web apps (everything the page does is a test; only looks are manual) and one for APIs. This is unit-tested. It hasn't had its own live run yet: a fresh web app trial would have passed the 300-point cap.
2. **A task owning a manual criterion failed every attempt with "no tests"**, and was blocked. This predates B5b and affects every kind. A task is now verified only on criteria that have tests.
3. **`pip --target` into the tools folder lost Ruff's binary.** The Python driver now has its own folder.
4. **`prove_tests`:** one test let a mutation survive, because one import's problem hid the other's. The imports are now checked one at a time.

## Not changed

- The Python pack's vetting target says 3.13, but the kit runs Python 3.14.
- An unannotated constant (`X = 1`) does not match a stub `X: int`. The message is clear, and the worker fixed it on retry.

## Commands

- `tools/check.py`: exit 0, 1,799 passed, 1 skipped, 58 deselected.
- `tools/prove_tests.py`: all 219 caught (12 new for B5b).
- Real-sandbox tests: 3 passed (browser, both packs, and the accessibility failure). `sbx ls` is empty afterwards.
