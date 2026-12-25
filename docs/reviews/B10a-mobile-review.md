# B10a mobile apps: review

Branch `b10a-mobile`, reviewed 2026-12-25, merged under the user's standing approval for B1–B12. [Brief](../plans/B10-brief.md).

## What was built

- **`mobile_app`** in the Python and TypeScript packs: an installable web app (PWA), not a native build. It is one of the `BROWSER_KINDS`, so it gets the browser kit, the web app's spec, design and plan rules, and ARK's page-check helper.
- **Spec:** the server safety criteria, plus "after the first visit the app opens offline", checked in code. The spec note also says that native builds and app stores are out of scope.
- **Design:** a manifest, a service worker, the viewport meta tag, a layout that fits 390 px, and tap targets of 24x24 px or more.
- **Helpers:**
  - `mobile_page` / `mobilePage`: a 390x844 touch phone with service workers on;
  - `check_installable` / `checkInstallable`: `check_page`, then the viewport meta, a valid manifest, an active service worker, no sideways scroll and the tap-target size.
- **Test rules:** tests tap, then go offline and reload. A mobile app's test file must use the phone page and the install check.

## Checks without the plan

| Check (real sandbox) | Result |
| :--- | :--- |
| An installable app, both packs | It installs, counts taps on a phone, and reopens offline from its service worker |
| Broken variants | No manifest link, no service worker, and 20 px buttons each fail `check_installable` with the reason |
| B5b's browser tests | 4 passed with the new axe injection |

## Found, fixed

1. **A strict CSP blocked ARK's accessibility check:** `check_page` added axe-core as a script tag, so `default-src 'self'` blocked it, and B5b's pages had allowed inline scripts. It is now evaluated through the driver in both helpers, so apps can keep a strict policy.
2. **Escaping:** the JavaScript check's `\s` needed a raw string in Python, and a TypeScript template literal would have turned it into `s`. TypeScript now passes a typed function.

## Not done here

- Native iOS or Android builds, and app stores: out of the sandbox's reach. The spec says so.
- A live trial: after the usage reset.

## Commands

- `tools/check.py`: exit 0, 1,975 passed, 1 skipped, 80 deselected.
- `tools/prove_tests.py`: 316 mutations (7 new for B10a); the full run caught 314. Two B5b mutations lost their targets when this session made `web_app` checks `in BROWSER_KINDS`. They were retargeted, and are caught on a direct rerun.
- Real-sandbox tests (mobile 5, browser 4): exit 0, 9 passed. `sbx ls` is empty afterwards.
