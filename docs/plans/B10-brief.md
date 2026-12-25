# B10 brief: desktop and mobile apps

Tenth in the beta order ([ADR-026](../decisions/ADR-026-beta-scope.md)). Each half is merged on its own. Live trials wait for the plan's usage reset.

Native builds need what ARK's offline sandbox cannot run: Android's SDK and an emulator, Xcode for iOS, or Electron's 100+ MB of libraries. So B10 builds mobile and desktop apps in forms the sandbox can test, and says so in the spec.

## B10a: mobile apps, as installable web apps

1. **The kind:** `mobile_app`, in the Python and TypeScript packs, is a web app (B5b) that installs to a phone's home screen: a PWA. A native iOS or Android build and app-store publishing are out of scope, and the spec says so when a brief asks for them.
2. **Rules:**
   - **Spec:** a mobile app gets the web app's rules, the server safety criteria (B7), and one more: after the first visit, the app opens offline.
   - **Design:**
     - a manifest (name, `start_url`, standalone display, icons);
     - a service worker that caches the app;
     - the viewport meta tag, and no sideways scroll at 390 px;
     - tap targets of at least 24x24 px (WCAG 2.5.8).
3. **ARK's helpers** (`ark_web` in both packs):
   - `mobile_page(browser)` / `mobilePage` opens a phone: 390x844, touch, a mobile browser, service workers on.
   - `check_installable(page)` / `checkInstallable` runs `check_page`, then checks each design item above, and that the service worker becomes active.
   - The tests tap, then go offline and reload.
   - `check_page` now evaluates axe-core through the driver instead of a script tag, so a strict `Content-Security-Policy` (`default-src 'self'`) no longer blocks it.
4. **Checks:** a mobile app's test file must use the phone page and the install check.

## B10b: desktop apps, with Tk on a virtual display

1. **The kind:** `desktop_app`, in the Python pack, is a Tk app (the standard library's `tkinter`). The sandbox's Python has `_tkinter`, but not the Tk library.
2. **The kit:** Debian's `libtk8.6` and `xvfb` (a virtual X display), with their libraries, pinned by SHA-256 in a lock and unpacked offline. B5b does the same for Chromium.
3. **ARK's helper** (`ark_desktop`) starts the display. Tests build the app's window, act through widgets (`invoke`, `event_generate`), and read what it shows.
