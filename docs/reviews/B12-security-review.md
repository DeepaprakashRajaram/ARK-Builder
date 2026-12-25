# B12 security review: what B1–B11 added

Reviewed 2026-12-25 against ARK's threat list ([ARCHITECTURE §8](../../ARCHITECTURE.md)). It covers only what B1–B11 added; the earlier surfaces passed their phase gates.

## New surfaces

| Surface (session) | Threat | What holds | Verdict |
| :--- | :--- | :--- | :--- |
| PyPI and npm resolution in an install-only network window (B1, B4b) | T3, T8 | Registry domains only, closed right after. pip resolves with `--only-binary=:all:`, so no package code runs. npm runs with `--ignore-scripts`. Pins are hash-locked and vetted against PyPI, npm and OSV | Holds |
| Vendor toolchains: Go, Rust, OpenTofu and its providers (B9) | T1, T8, T12 | HTTPS from listed vendor hosts. The SHA-256 is checked on every use. Unpacking happens in the sandbox: `tarfile` with the `data` filter, or `zipfile` refusing names outside the folder. Nothing runs on the host | Holds; size cap added (fix 1) |
| Debian packages for Chromium, Tk and Xvfb (B5b, B10b) | T1, T8 | Pinned by SHA-256 in a lock, and unpacked with `dpkg-deb -x` in the sandbox, so no maintainer script runs. Xvfb's `/usr/bin` path is replaced only when it appears exactly once, after the hash check | Holds; size cap added (fix 1) |
| OpenTofu tests (B9d) | T2, T3 | Mocked providers, `-backend=false`, no credentials. Credentials in code, `local-exec`, `remote-exec`, `external` and `override_module` are refused. Only local module sources the design allows are accepted | Holds |
| Browser, PWA and desktop tests (B5b, B10) | T1 | They run in the offline sandbox only. The helpers add no host access | Holds |
| OSV audit at handover (B7) | T8 | An advisory makes the run INCOMPLETE. OSV being unreachable is reported, never passed | Holds; size cap added (fix 1) |
| Optional local model for the scope check (B8) | T19 | Off unless `ARK_LOCAL_MODEL` is set. It gets the brief only, and its reply is capped | Holds |
| Scope check for security tools (B9c) | Misuse | Tools that attack other systems are classed `other` and declined. Building one would also need ARK's model sessions to agree | Holds, as policy plus model |
| GPU packages (B11) | T9 (size), T1 | `nvidia-*`, `triton`, `cuda-*` and `cupy` are refused at resolution | Holds |
| The check's own secret scan (B9c fix) | T11 | It now reads new, unstaged files too, and the pre-commit hook still reads the staged ones | Holds |

## Found and fixed here

1. **Unbounded downloads on the host:** the toolchain, Debian-package and npm-tool fetchers, and the PyPI and OSV JSON reads, read whole answers into memory. The SHA-256 check guarded their integrity, but a wrong or hostile host could exhaust the host's memory first. `read_capped` now bounds each read, and wheel downloads have a total cap:
   - 1 GiB for toolchains and wheels;
   - a Debian package's exact locked size;
   - 256 MB for npm tarballs;
   - 20 MB for JSON answers.

   Tested in `tests/test_verify_downloads.py` and `test_verify_browser.py`.

## Noted, not changed

- **User namespaces work inside the sandbox** (`unshare --user --map-root-user`, B10b probe). The process is still confined to the sandbox's VM, which SEC-01 to SEC-06 rely on, so this changes nothing outside it.
- **Toolchain redirects:** GitHub release downloads redirect to `release-assets.githubusercontent.com`. Only the first host is checked, and the content is pinned by SHA-256 either way.
- **Plain Claude Code for the comparison** runs commands on the user's machine. That is why the user runs it in a folder of their own, and ARK only grades its output in a sandbox.

## Commands

- `tools/check.py`: exit 0, 2,002 passed, 1 skipped, 84 deselected.
- `tools/verify_benchmark.py`: exit 0, 95 checks passed (references and broken variants, b5–b8 new). A repository test also caught the new b5 reference failing ARK's own integrity lint (a `# type: ignore` and a swallowed `KeyboardInterrupt`); both were fixed.
- `tools/prove_tests.py`: exit 0, all 344 mutations caught (5 new for B12).
