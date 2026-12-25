# B10b desktop apps: review

Branch `b10b-desktop`, reviewed 2026-12-25, merged under the user's standing approval for B1–B12. [Brief](../plans/B10-brief.md#b10b-desktop-apps-with-tk-on-a-virtual-display).

## What was built

- **`desktop_app`** in the Python pack: a Tk app (`tkinter`/`ttk`), which runs on Windows, macOS and Linux with Python.
- **The desktop kit:** Debian's Tk and Xvfb with their libraries, 49 packages and 15 MB in `packs/python/desktop-lock.json`. Each is pinned by SHA-256 and unpacked offline with `dpkg-deb -x`, so no maintainer script runs.
  - `tools/lock_browser.py` now takes `--roots` for another kit.
  - It writes LF on Windows, and reads `pkg:amd64` names correctly.
  - The kit is a `BrowserKit` with only `desktop`, so it reaches the verifier, the repair loop and the fail-first run the same way the browser does.
- **Xvfb's `xkbcomp` path:** Debian's Xvfb runs `/usr/bin/xkbcomp`, a path compiled into the binary, and the sandbox cannot write `/usr/bin`. ARK replaces the one `/usr/bin` string next to the XKB data path with `/tmp/xkb`, which is also 8 bytes, and links the unpacked `xkbcomp` there. Any other count of that string is refused. The deb is SHA-256 checked before the patch.
- **The helper `ark_desktop.display()`:** one virtual display per test run, started with `-terminate`. It is never stopped while tests run.
- **Rules:**
  - spec: what the window does is `test`, while its look and an installer are `manual`; required: invalid input is reported in the window, never a crash;
  - design: `make_app(root)` returns the widgets by name, nothing opens a window on import, and `main()` runs the loop;
  - plan: the first task builds the window;
  - tests: act through the widgets, never call `mainloop()`, destroy the window in a `finally`.
- **Checks:** a desktop app's test file must use `display()`, call `destroy()`, and never call `mainloop()`. Only a desktop app's tests may import `ark_desktop`, and the scaffold gives each kind only its own helper.

## Checks without the plan

| Check (real sandbox) | Result |
| :--- | :--- |
| A Tk app | Every stage passes, including strict types on the tkinter code. `invoke()` and typed input work, and bad input is reported in the window |
| A wrong count | Only its test fails (`'4' == '2'`) |
| B10a and B5b again | Mobile 5 and browser 4 passed after the kit changes |

## Found, fixed

1. **X ends a process whose display goes away:** Tk keeps its connection after `root.destroy()`. Stopping Xvfb after a test, or at exit, ended pytest before it finished. One display per run, with `-terminate`, fixed it.
2. **`Iterator` is deprecated for `@contextmanager`** under strict basedpyright: the helper uses `Generator`.
3. **NUL bytes in `browser.py`:** an edit script turned `\x00` escapes into real bytes. Python refused the file, and a scan found no other file affected.
4. **The lock was written with CRLF:** Git normalized it, and the tool now writes LF.
5. **`install_browser` returned early without Chromium:** that also skipped the driver wheels. A B5b test caught it, and only the Chromium step depends on its packages now.

## Not done here

- Electron, or a native toolkit for TypeScript, Go or Rust: Electron needs about 100 MB of GTK and display libraries.
- Simulated clicks: `event_generate` clicks did not register in the probe, so the tests use `invoke()`.
- A live trial: after the usage reset.

## Commands

- `tools/check.py`: exit 0, 1,984 passed, 1 skipped, 82 deselected.
- `tools/prove_tests.py`: exit 0, all 327 mutations caught (11 new for B10b).
- Real-sandbox tests (desktop 2, mobile 5, browser 4): exit 0, 11 passed. `sbx ls` is empty afterwards.
